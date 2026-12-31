"""Persistence. Postgres in production, SQLite for local runs and tests; same code for both.

companies  one row per company, keyed by domain (this is what makes reruns idempotent)
signals    latest result per (company, source), including failures
verdicts   append-only history; synced_at is null until the sheet has the verdict
runs       one row per pipeline run
locks      a lease, so two runners never process at the same time
"""
import time
import uuid

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql, sqlite

from . import config

meta = sa.MetaData()
F = sa.Float(53)  # epoch seconds

companies = sa.Table(
    "companies", meta,
    sa.Column("key", sa.String, primary_key=True),
    sa.Column("name", sa.String, nullable=False),
    sa.Column("website", sa.String, nullable=False),
    sa.Column("status", sa.String, nullable=False, default="pending"),
    sa.Column("attempts", sa.Integer, nullable=False, default=0),
    sa.Column("next_attempt_at", F, nullable=False, default=0),
    sa.Column("last_error", sa.Text),
    sa.Column("created_at", F, nullable=False),
    sa.Column("updated_at", F, nullable=False),
)
signals = sa.Table(
    "signals", meta,
    sa.Column("company_key", sa.ForeignKey("companies.key"), primary_key=True),
    sa.Column("source", sa.String, primary_key=True),
    sa.Column("status", sa.String, nullable=False),  # ok | empty | blocked | failed
    sa.Column("facts", sa.JSON, nullable=False),
    sa.Column("error", sa.Text),
    sa.Column("collected_at", F, nullable=False),
)
runs = sa.Table(
    "runs", meta,
    sa.Column("id", sa.String, primary_key=True),
    sa.Column("trigger", sa.String, nullable=False),
    sa.Column("status", sa.String, nullable=False),  # queued | running | done | failed | expired
    sa.Column("stats", sa.JSON, nullable=False),
    sa.Column("error", sa.Text),
    sa.Column("created_at", F, nullable=False),
    sa.Column("started_at", F),
    sa.Column("finished_at", F),
)
verdicts = sa.Table(
    "verdicts", meta,
    sa.Column("id", sa.String, primary_key=True),
    sa.Column("company_key", sa.ForeignKey("companies.key"), nullable=False, index=True),
    sa.Column("run_id", sa.String, nullable=False),
    sa.Column("fit", sa.String, nullable=False),
    sa.Column("track", sa.String, nullable=False),
    sa.Column("confidence", F, nullable=False),
    sa.Column("body", sa.JSON, nullable=False),  # full verdict plus the facts it was based on
    sa.Column("model", sa.String, nullable=False),
    sa.Column("created_at", F, nullable=False),
    sa.Column("synced_at", F),
    sa.UniqueConstraint("company_key", "run_id"),
)
locks = sa.Table(
    "locks", meta,
    sa.Column("name", sa.String, primary_key=True),
    sa.Column("owner", sa.String, nullable=False),
    sa.Column("until", F, nullable=False),
)


def _url(url: str) -> str:
    for prefix in ("postgresql://", "postgres://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url.removeprefix(prefix)
    return url


_engine: sa.Engine | None = None


def engine() -> sa.Engine:
    global _engine
    if _engine is None:
        _engine = sa.create_engine(_url(config.DATABASE_URL), pool_pre_ping=True)
        meta.create_all(_engine)
    return _engine


def upsert(conn, table: sa.Table, values: dict, update: list[str]) -> None:
    dialect = postgresql if conn.dialect.name == "postgresql" else sqlite
    stmt = dialect.insert(table).values(**values)
    pk = [c.name for c in table.primary_key]
    if update:
        stmt = stmt.on_conflict_do_update(
            index_elements=pk, set_={c: stmt.excluded[c] for c in update})
    else:
        stmt = stmt.on_conflict_do_nothing(index_elements=pk)
    conn.execute(stmt)


def rows(stmt) -> list[dict]:
    with engine().connect() as conn:
        return [dict(r) for r in conn.execute(stmt).mappings()]


def one(stmt) -> dict | None:
    found = rows(stmt)
    return found[0] if found else None


def run(stmt) -> int:
    with engine().begin() as conn:
        return conn.execute(stmt).rowcount


# --- companies -----------------------------------------------------------------------------

def register(key: str, name: str, website: str) -> None:
    now = time.time()
    with engine().begin() as conn:
        upsert(conn, companies, dict(
            key=key, name=name, website=website, status="pending", attempts=0,
            next_attempt_at=0, created_at=now, updated_at=now), ["name", "website"])


def set_company(key: str, **values) -> None:
    run(companies.update().where(companies.c.key == key).values(updated_at=time.time(), **values))


def due(keys: list[str]) -> list[dict]:
    """Companies in the sheet that need work now, never-judged ones first."""
    c = companies.c
    return rows(sa.select(companies).where(
        c.key.in_(keys), c.status != "parked", c.next_attempt_at <= time.time(),
    ).order_by(sa.case((c.status == "pending", 0), else_=1), c.next_attempt_at, c.created_at))


# --- signals and verdicts --------------------------------------------------------------------

def save_signal(key: str, source: str, status: str, facts: list, error: str | None) -> None:
    with engine().begin() as conn:
        upsert(conn, signals, dict(
            company_key=key, source=source, status=status, facts=facts, error=error,
            collected_at=time.time()), ["status", "facts", "error", "collected_at"])


def signals_for(key: str) -> list[dict]:
    return rows(sa.select(signals).where(signals.c.company_key == key).order_by(signals.c.source))


def save_verdict(key: str, run_id: str, verdict: dict) -> None:
    with engine().begin() as conn:
        conn.execute(verdicts.delete().where(
            verdicts.c.company_key == key, verdicts.c.run_id == run_id))
        conn.execute(verdicts.insert().values(
            id=uuid.uuid4().hex, company_key=key, run_id=run_id, fit=verdict["fit"],
            track=verdict["track"], confidence=verdict["confidence"], body=verdict,
            model=verdict["model"], created_at=time.time()))


def latest_verdict(key: str) -> dict | None:
    return one(sa.select(verdicts).where(verdicts.c.company_key == key)
               .order_by(verdicts.c.created_at.desc()).limit(1))


# --- runs and the lock -------------------------------------------------------------------------

def create_run(trigger: str, status: str = "queued", run_id: str | None = None) -> str:
    run_id = run_id or uuid.uuid4().hex[:12]
    with engine().begin() as conn:
        upsert(conn, runs, dict(id=run_id, trigger=trigger, status=status, stats={},
                                created_at=time.time()), [])
    return run_id


def set_run(run_id: str, **values) -> None:
    run(runs.update().where(runs.c.id == run_id).values(**values))


def active_run() -> dict | None:
    """The queued or running run, after expiring any whose worker died or never started."""
    now, r = time.time(), runs.c
    run(runs.update().where(r.status == "queued", r.created_at < now - 600)
        .values(status="expired", finished_at=now, error="worker never started"))
    held = one(sa.select(locks).where(locks.c.name == "pipeline", locks.c.until > now))
    stale = runs.update().where(r.status == "running", r.started_at < now - 5)
    if held:
        stale = stale.where(r.id != held["owner"])
    run(stale.values(status="expired", finished_at=now, error="worker stopped responding"))
    return one(sa.select(runs).where(r.status.in_(["queued", "running"]))
               .order_by(r.created_at.desc()).limit(1))


def acquire(owner: str, seconds: int = 300) -> bool:
    """Take or renew the pipeline lease. A crashed worker's lease simply runs out."""
    now = time.time()
    with engine().begin() as conn:
        upsert(conn, locks, dict(name="pipeline", owner="", until=0), [])
        got = conn.execute(locks.update().where(
            locks.c.name == "pipeline",
            sa.or_(locks.c.until <= now, locks.c.owner == owner),
        ).values(owner=owner, until=now + seconds))
        return got.rowcount == 1


def release(owner: str) -> None:
    run(locks.update().where(locks.c.name == "pipeline", locks.c.owner == owner).values(until=0))
