import json

import httpx
import pytest
from conftest import llm_answer

from app import config, judge
from app.signals import fact

SIGNALS = [
    {"source": "jobs", "status": "ok", "facts": [fact("40 open roles", "u")]},
    {"source": "opensource", "status": "ok", "facts": [fact("published 12 models", "u")]},
    {"source": "website", "status": "ok", "facts": [fact("We train models", "u")]},
    {"source": "news", "status": "ok", "facts": [fact("Raised $5M", "u", "name_match")]}]
FACTS = judge.number_facts(SIGNALS)


def ground(**changes):
    return judge.ground(llm_answer(**changes), FACTS, SIGNALS)


def test_confidence_is_capped_by_the_sources_cited():
    v = ground()
    assert v["fit"] == "strong_fit"
    assert v["confidence"] == 0.75 and v["model_confidence"] == 0.99  # two sources cited


def test_a_modest_model_confidence_is_kept():
    assert ground(confidence=0.4)["confidence"] == 0.4


@pytest.mark.parametrize("claim,ids", [
    ("Published 12 models", ["O9"]),    # citation does not exist
    ("Published 12 models", []),        # no citation
    ("Published 500 models", ["O1"]),   # number is not in the cited fact
    ("Has 40 roles", ["O1"]),           # number is real but the wrong fact is cited
])
def test_ungrounded_claims_are_removed_and_cost_confidence(claim, ids):
    good = llm_answer()["evidence"]
    v = ground(evidence=[*good, {"claim": claim, "why_it_matters": "x", "fact_ids": ids}])
    assert v["evidence"] == good
    assert v["confidence"] == 0.65 and v["notes"]


def test_strong_fit_needs_two_independent_sources():
    c = [{"criterion": k, "assessment": "supports", "reasoning": "r", "fact_ids": ["O1"]}
         for k in ("trains_models", "momentum")]
    assert ground(criteria=c)["fit"] == "possible_fit"


def test_fit_without_any_supported_criterion_becomes_insufficient():
    c = [{"criterion": "trains_models", "assessment": "supports", "reasoning": "r", "fact_ids": ["Z1"]}]
    v = ground(criteria=c)
    assert v["fit"] == "insufficient_evidence" and v["track"] == "none" and v["confidence"] <= 0.3


def test_a_competitor_is_never_a_fit():
    c = llm_answer()["criteria"] + [
        {"criterion": "competes_with_lh2", "assessment": "supports", "reasoning": "r", "fact_ids": ["W1"]}]
    assert ground(criteria=c)["fit"] == "not_fit"


def test_name_only_evidence_caps_confidence():
    c = [{"criterion": "momentum", "assessment": "supports", "reasoning": "r", "fact_ids": ["N1"]}]
    e = [{"claim": "Raised 5M", "why_it_matters": "x", "fact_ids": ["N1"]}]
    # "$5M" and "5M" share the number 5
    assert ground(criteria=c, evidence=e, fit="possible_fit")["confidence"] == 0.4


def test_no_facts_means_no_llm_call(monkeypatch):
    monkeypatch.setattr(judge, "ask_llm", lambda u: pytest.fail("LLM was called"))
    v = judge.judge({"name": "X", "key": "x.com"}, [{"source": "news", "status": "failed", "facts": []}])
    assert v["fit"] == "insufficient_evidence" and v["confidence"] == 0.05


def test_falls_through_to_the_next_provider_on_quota_or_bad_json(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "a")
    monkeypatch.setattr(config, "GEMINI_MODELS", ["one", "two"])
    monkeypatch.setattr(config, "GROQ_API_KEY", "b")
    monkeypatch.setattr(config, "GROQ_MODELS", ["three"])
    monkeypatch.setattr(judge.time, "sleep", lambda s: None)
    asked = []

    def post(url, json=None, **kw):  # noqa: A002
        asked.append(json["model"])
        request = httpx.Request("POST", url)
        if json["model"] == "one":
            return httpx.Response(429, request=request)
        text = "not json" if json["model"] == "two" else dumps(llm_answer())
        return httpx.Response(200, request=request, json={"choices": [{"message": {"content": text}}]})

    dumps = json.dumps
    monkeypatch.setattr(judge.httpx, "post", post)
    assert judge.ask_llm("x")[1] == "three"
    assert asked == ["one", "one", "two", "two", "three"]
