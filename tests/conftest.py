import os

import pytest

os.environ["WATCH_SECONDS"] = "0"
os.environ["EXECUTION"] = "inline"
for name in ("SHEET_CSV", "SHEET_ID", "GEMINI_API_KEY", "GROQ_API_KEY"):
    os.environ[name] = ""

from app import config, db, pipeline  # noqa: E402
from app.sheet import CsvSheet  # noqa: E402
from app.signals import fact  # noqa: E402


@pytest.fixture
def database(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DATABASE_URL",
                        os.environ.get("TEST_DATABASE_URL") or f"sqlite:///{tmp_path}/t.db")
    monkeypatch.setattr(db, "_engine", None)
    db.meta.drop_all(db.engine())
    db.meta.create_all(db.engine())
    yield
    db.engine().dispose()


@pytest.fixture
def make_sheet(tmp_path):
    def make(*rows):
        path = tmp_path / "sheet.csv"
        path.write_text("Company,Website\n" + "\n".join(",".join(r) for r in rows) + "\n")
        return CsvSheet(str(path))
    return make


def table(sheet):
    head, *lines = sheet.grid()
    return [dict(zip(head, line + [""] * len(head), strict=False)) for line in lines]


def llm_answer(**changes):
    answer = {
        "criteria": [
            {"criterion": "trains_models", "assessment": "supports", "reasoning": "r", "fact_ids": ["O1"]},
            {"criterion": "momentum", "assessment": "supports", "reasoning": "r", "fact_ids": ["J1"]}],
        "evidence": [{"claim": "Published 12 models", "why_it_matters": "buyer", "fact_ids": ["O1"]},
                     {"claim": "Hiring for 40 roles", "why_it_matters": "budget", "fact_ids": ["J1"]}],
        "fit": "strong_fit", "track": "buyer", "confidence": 0.99, "rationale": "Trains models.",
        "follow_up_question": "Who owns post-training data?"}
    return answer | changes


@pytest.fixture
def world(monkeypatch):
    """Fake internet and LLM. Tests flip entries in the returned dict to cause failures."""
    state = {"calls": [], "llm": lambda user: (llm_answer(), "fake"), "site_error": set()}

    def site(company):
        state["calls"].append(company["key"])
        if company["key"] in state["site_error"]:
            raise RuntimeError("ERR_CONNECTION_RESET")
        return "ok", [fact("We train foundation models", "https://x.test")], {"links": []}

    monkeypatch.setattr(pipeline.website, "collect", site)
    monkeypatch.setattr(pipeline.jobs, "collect",
                        lambda c, links: ("ok", [fact("40 open roles", "https://j.test")], {}))
    monkeypatch.setattr(pipeline.opensource, "collect",
                        lambda c, links: ("ok", [fact("published 12 models", "https://h.test")], {}))
    monkeypatch.setattr(pipeline.news, "collect", lambda c: ("empty", [], {}))
    monkeypatch.setattr(pipeline.judging, "ask_llm", lambda user: state["llm"](user))
    monkeypatch.setattr(pipeline.resolve, "find_website", lambda name: None)
    return state
