"""One run: read the sheet, collect signals, judge, write back.

Each step saves before the next begins, so a crash or quota error costs at most the step in flight:
signals are reused on retry, and a verdict the sheet has not received yet is sent on the next run.
"""
import logging
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

import httpx
import sqlalchemy as sa

from . import config, db, resolve
from . import judge as judging
from . import sheet as sheets
from .signals import jobs, news, opensource, website

log = logging.getLogger("pipeline")
SOURCES = ("jobs", "news", "opensource", "website")


# --- enrich ---------------------------------------------------------------------------------

def _collect(key: str, source: str, fn, *args) -> dict:
    """Run one collector. Whatever goes wrong is recorded as that source's result, never raised."""
    try:
        status, facts, context = fn(*args)
        error = context.get("note") or None
    except Exception as e:  # noqa: BLE001 - isolation is the point
        status, facts, context = "failed", [], {}
        error = f"{type(e).__name__}: {str(e).splitlines()[0] if str(e) else ''}"[:300]
        log.warning("%s: %s failed: %s", key, source, error)
    db.save_signal(key, source, status, facts, error)
    return context


def enrich(company: dict, fresh: bool) -> list[dict]:
    key, cutoff = company["key"], time.time() - config.SIGNAL_TTL_HOURS * 3600
    if not fresh:
        saved = db.signals_for(key)
        if len(saved) == len(SOURCES) and all(s["collected_at"] > cutoff for s in saved):
            return saved
    # The browser goes first: links on the site identify the right job board and accounts.
    links = _collect(key, "website", website.collect, company).get("links", [])
    with ThreadPoolExecutor(3) as pool:
        pool.submit(_collect, key, "jobs", jobs.collect, company, links)
        pool.submit(_collect, key, "opensource", opensource.collect, company, links)
        pool.submit(_collect, key, "news", news.collect, company)
    return db.signals_for(key)


# --- sync back --------------------------------------------------------------------------------

def sheet_fields(verdict: dict, when: float) -> dict[str, str]:
    body = verdict
    cited = {f["id"]: f for f in body["facts"]}
    evidence = "\n".join(
        f"• {e['claim']} → {e['why_it_matters']} ["
        + ", ".join(f"{i} {cited[i]['source']}" for i in e["fact_ids"]) + "]"
        for e in body["evidence"])
    return {
        "Status": "done", "Fit": body["fit"].replace("_", " "),
        "Track": body["track"].replace("_", " "), "Confidence": f"{body['confidence']:.0%}",
        "Why": body["rationale"], "Evidence": evidence[:4000] or "none",
        "Follow-up question": body["follow_up_question"],
        "Last checked (UTC)": f"{datetime.fromtimestamp(when, timezone.utc):%Y-%m-%d %H:%M}",
    }


def sync(sheet) -> int:
    """Send every verdict the sheet has not received yet. Only the newest per company is written."""
    v = db.verdicts.c
    done = 0
    for item in db.rows(sa.select(db.verdicts).where(v.synced_at.is_(None)).order_by(v.created_at)):
        newest = db.latest_verdict(item["company_key"])
        if newest["id"] == item["id"]:
            fields = sheet_fields(item["body"], item["created_at"])
            sheets.write_fields(sheet, lambda r, k=item["company_key"]: r["key"] == k, fields)
            done += 1
        db.run(db.verdicts.update().where(v.id == item["id"]).values(synced_at=time.time()))
    return done


def _mark(sheet, key: str, text: str) -> None:
    """Progress in the Status column. Cosmetic, so a Sheets hiccup here must not cost the run."""
    try:
        sheets.write_fields(sheet, lambda r: r["key"] == key, {"Status": text})
    except Exception as e:  # noqa: BLE001
        log.warning("could not update status for %s: %s", key, e)


# --- source -----------------------------------------------------------------------------------

def intake(sheet) -> tuple[list[str], set[str]]:
    """Register every row; return (domains in the sheet, domains someone asked to rerun)."""
    for row in sheets.read_rows(sheet):
        if row["key"] or row["status"].startswith("needs a website"):
            continue
        try:
            found = resolve.find_website(row["name"]) if not row["website"] else None
        except (httpx.HTTPError, ValueError):
            continue  # try again next run
        fields = {"Website": found} if found else {"Status": "needs a website: add its URL"}
        sheets.write_fields(
            sheet, lambda r, w=row: r["name"] == w["name"] and r["website"] == w["website"], fields)

    keys, rerun = [], set()
    for row in sheets.read_rows(sheet):
        if row["key"]:
            if row["key"] not in keys:
                keys.append(row["key"])
                db.register(row["key"], row["name"], row["website"])
            if row["status"].lower() == "rerun":
                rerun.add(row["key"])
    for key in rerun:
        db.set_company(key, status="pending", attempts=0, next_attempt_at=0)
    return keys, rerun


def unfilled(rows: list[dict]) -> set[str]:
    """Judged companies with a blank row: a duplicate entry, or someone cleared the cells."""
    blank = {r["key"] for r in rows if r["key"] and not r["status"]}
    return {c["key"] for c in db.rows(sa.select(db.companies).where(
        db.companies.c.key.in_(blank), db.companies.c.status == "judged"))}


def fill_blanks(sheet) -> None:
    for key in unfilled(sheets.read_rows(sheet)):
        verdict = db.latest_verdict(key)
        sheets.write_fields(sheet, lambda r, k=key: r["key"] == k,
                            sheet_fields(verdict["body"], verdict["created_at"]))


def has_work(sheet) -> bool:
    """Cheap check used by the scheduler: a sheet read and one query, no browser, no LLM."""
    rows = sheets.read_rows(sheet)
    keys = {r["key"] for r in rows if r["key"]}
    known = {c["key"] for c in db.rows(sa.select(db.companies.c.key))}
    return (bool(keys - known)
            or any(r["status"].lower() == "rerun" for r in rows if r["key"])
            or any(not r["key"] and not r["status"].startswith("needs a website") for r in rows)
            or bool(db.due(sorted(keys)))
            or bool(unfilled(rows))
            or db.one(sa.select(db.verdicts.c.id).where(db.verdicts.c.synced_at.is_(None))) is not None)


# --- run ----------------------------------------------------------------------------------------

def process(company: dict, run_id: str, sheet, fresh: bool) -> str:
    key = company["key"]
    _mark(sheet, key, "collecting signals")
    signals = enrich(company, fresh)
    _mark(sheet, key, "judging")
    try:
        verdict = judging.judge(company, signals)
    except judging.JudgeUnavailable as e:
        # Not this company's fault: no attempt is counted, and its signals are kept.
        db.set_company(key, status="awaiting_judgment", last_error=str(e),
                       next_attempt_at=time.time() + 900)
        _mark(sheet, key, "waiting for the LLM, will retry")
        return "waiting"
    db.save_verdict(key, run_id, verdict)
    db.set_company(key, status="judged", attempts=0, last_error=None,
                   next_attempt_at=time.time() + config.REFRESH_DAYS * 86400)
    return "judged"


def _keep_lease(owner: str, stop: threading.Event) -> None:
    while not stop.wait(60):
        try:
            db.acquire(owner)
        except Exception as e:  # noqa: BLE001
            log.warning("lease renewal failed: %s", e)


def execute(trigger: str, run_id: str | None = None, sheet=None) -> dict:
    """Run the pipeline once. Returns the run row. A second concurrent call does nothing."""
    run_id = db.create_run(trigger, run_id=run_id)
    if not db.acquire(run_id):
        db.set_run(run_id, status="done", finished_at=time.time(),
                   stats={"skipped": "another run is in progress"})
        return db.one(sa.select(db.runs).where(db.runs.c.id == run_id))
    db.set_run(run_id, status="running", started_at=time.time())
    stop = threading.Event()
    threading.Thread(target=_keep_lease, args=(run_id, stop), daemon=True).start()
    stats = {"judged": 0, "waiting": 0, "failed": 0, "synced": 0}
    status, error, seen = "done", None, set()
    try:
        sheet = sheet or sheets.open_sheet()
        sheets.ensure_headers(sheet)
        while len(seen) < config.MAX_PER_RUN:
            # Re-read each time round, so rows added during the run are picked up by it.
            keys, rerun = intake(sheet)
            todo = [c for c in db.due(keys) if c["key"] not in seen]
            if not todo:
                break
            company = todo[0]
            key = company["key"]
            seen.add(key)
            try:
                refresh = key in rerun or company["status"] == "judged"
                stats[process(company, run_id, sheet, refresh)] += 1
            except Exception as e:  # noqa: BLE001 - one company must not stop the others
                log.exception("%s failed", key)
                stats["failed"] += 1
                attempts = company["attempts"] + 1
                parked = attempts >= config.MAX_ATTEMPTS
                db.set_company(key, status="parked" if parked else "failed", attempts=attempts,
                               last_error=f"{type(e).__name__}: {e}"[:500],
                               next_attempt_at=time.time() + 300 * 4 ** (attempts - 1))
                _mark(sheet, key, 'failed: type "rerun" to retry' if parked
                      else "failed, will retry")
            try:
                stats["synced"] += sync(sheet)
            except Exception as e:  # noqa: BLE001 - the verdict is in the database; retried later
                log.warning("sync failed, will retry: %s", e)
        stats["synced"] += sync(sheet)
        fill_blanks(sheet)
    except Exception as e:  # noqa: BLE001
        log.exception("run failed")
        status, error = "failed", f"{type(e).__name__}: {e}"[:500]
    finally:
        stop.set()
        db.set_run(run_id, status=status, error=error, stats=stats, finished_at=time.time())
        db.release(run_id)
    return db.one(sa.select(db.runs).where(db.runs.c.id == run_id))
