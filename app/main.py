"""Web app: dashboard, query API, on-demand trigger and the in-process scheduler."""
import logging
import re
import threading
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import sqlalchemy as sa
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, JSONResponse

from . import config, db, pipeline
from . import sheet as sheets

log = logging.getLogger("app")
logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
_start = threading.Lock()


def start_run(trigger: str) -> tuple[dict, bool]:
    """Start a run unless one is active. Returns (run, started)."""
    with _start:
        active = db.active_run()
        if active:
            return active, False
        run_id = db.create_run(trigger)
        if config.EXECUTION == "github":
            try:
                r = httpx.post(
                    f"https://api.github.com/repos/{config.GITHUB_REPO}/actions/workflows/"
                    "pipeline.yml/dispatches", timeout=20,
                    headers={"Authorization": f"Bearer {config.GITHUB_DISPATCH_TOKEN}",
                             "Accept": "application/vnd.github+json"},
                    json={"ref": "main", "inputs": {"run_id": run_id, "trigger": trigger}})
                r.raise_for_status()
            except httpx.HTTPError as e:
                code = getattr(getattr(e, "response", None), "status_code", type(e).__name__)
                db.set_run(run_id, status="failed", error=f"could not start the worker: {code}")
                raise HTTPException(502, "Could not start the worker; the 15-minute schedule will "
                                         "still pick up new rows.") from e
        else:
            threading.Thread(target=pipeline.execute, args=(trigger, run_id), daemon=True).start()
        return db.one(sa.select(db.runs).where(db.runs.c.id == run_id)), True


def _watch(stop: threading.Event) -> None:
    """Poll the sheet and start a run when there is something to do."""
    sheet = None
    while not stop.wait(config.WATCH_SECONDS):
        try:
            sheet = sheet or sheets.open_sheet()
            if pipeline.has_work(sheet):
                start_run("scheduler")
        except Exception as e:  # noqa: BLE001 - the scheduler must outlive any single failure
            log.warning("sheet check failed: %s", getattr(e, "detail", e))


@asynccontextmanager
async def lifespan(_: FastAPI):
    db.engine()
    stop = threading.Event()
    if config.WATCH_SECONDS > 0:
        threading.Thread(target=_watch, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(title="Company intelligence agent", lifespan=lifespan)


@app.get("/", include_in_schema=False)
def home():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/healthz")
def health():
    db.rows(sa.select(sa.literal(1)))
    return {"ok": True}


def _brief(company: dict, verdict: dict | None) -> dict:
    out = {k: company[k] for k in ("key", "name", "website", "status", "last_error", "updated_at")}
    out["verdict"] = verdict and {
        k: verdict["body"][k] for k in ("fit", "track", "confidence", "rationale")
    } | {"at": verdict["created_at"]}
    return out


@app.get("/api/companies")
def list_companies(fit: str | None = None):
    """Every company with its latest verdict. Filter with ?fit=strong_fit."""
    v = db.verdicts
    newest = sa.select(v.c.company_key, sa.func.max(v.c.created_at).label("at")).group_by(
        v.c.company_key).subquery()
    latest = {r["company_key"]: r for r in db.rows(sa.select(v).join(
        newest, sa.and_(v.c.company_key == newest.c.company_key, v.c.created_at == newest.c.at)))}
    out = [_brief(c, latest.get(c["key"]))
           for c in db.rows(sa.select(db.companies).order_by(db.companies.c.created_at.desc()))]
    return [c for c in out if not fit or (c["verdict"] and c["verdict"]["fit"] == fit)]


@app.get("/api/companies/{key}")
def get_company(key: str):
    """One company: verdict with cited facts, the state of each signal source, and past verdicts."""
    company = db.one(sa.select(db.companies).where(db.companies.c.key == key.lower()))
    if not company:
        raise HTTPException(404, "Unknown company")
    v = db.verdicts.c
    history = db.rows(sa.select(db.verdicts).where(v.company_key == company["key"])
                      .order_by(v.created_at.desc()).limit(10))
    return company | {
        "verdict": history[0]["body"] | {"at": history[0]["created_at"]} if history else None,
        "signals": db.signals_for(company["key"]),
        "history": [{k: h[k] for k in ("fit", "track", "confidence", "model", "created_at")}
                    for h in history]}


@app.get("/api/runs")
def list_runs():
    db.active_run()  # expires dead runs first
    return db.rows(sa.select(db.runs).order_by(db.runs.c.created_at.desc()).limit(15))


@app.post("/api/run")
def trigger_run():
    """Start the pipeline now. Safe to call repeatedly: it only processes rows that need work."""
    run, started = start_run("on demand")
    return JSONResponse({"started": started, "run": run}, status_code=202 if started else 200)


@app.get("/api/config")
def public_config():
    sheet = re.fullmatch(r"[\w-]+", config.SHEET_ID)
    return {"sheet_url": f"https://docs.google.com/spreadsheets/d/{config.SHEET_ID}/edit"
            if sheet else None}
