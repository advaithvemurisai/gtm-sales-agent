import json
from types import SimpleNamespace

import httpx
import pytest

from backend import llm
from backend.agent import evidence_cache
from backend.agent.pipeline import run_evaluation_pipeline
from backend.llm import generate_json, run_web_search
from backend.tools import hiring_signals, tech_signals, web_search

LOG = SimpleNamespace(info=lambda *a, **k: None, warning=lambda *a, **k: None)
SCHEMA = {"type": "object", "properties": {"a": {"type": "integer"}}, "required": ["a"], "additionalProperties": False}


class FakeClient:
    """Mimics client.beta.messages.create, returning queued responses (or raising queued errors)."""

    def __init__(self, responses):
        self.responses = iter(responses)
        self.calls = []
        self.beta = SimpleNamespace(messages=self)

    def create(self, **kwargs):
        self.calls.append(kwargs)
        item = next(self.responses)
        if isinstance(item, Exception):
            raise item
        return item


def completion(content, stop_reason="end_turn"):
    blocks = [SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=content)]
    return SimpleNamespace(content=blocks, stop_reason=stop_reason, model="claude-sonnet-5-5", usage=None)


def test_generate_json_uses_structured_output_with_fallbacks_and_validates():
    client = FakeClient([completion('{"a": 1}')])

    assert generate_json(client, prompt="p", schema=SCHEMA, operation="op", logger=LOG) == {"a": 1}
    call = client.calls[0]
    assert call["output_config"]["format"] == {"type": "json_schema", "schema": SCHEMA}
    assert call["output_config"]["effort"] == "low"
    assert call["fallbacks"] == "default" and call["betas"] == ["server-side-fallback-2026-07-01"]


def test_generate_json_retries_once_on_schema_mismatch_then_raises():
    retried = FakeClient([completion('{"a": "x"}'), completion('{"a": 3}')])
    assert generate_json(retried, prompt="p", schema=SCHEMA, operation="op", logger=LOG) == {"a": 3}

    broken = FakeClient([completion("not json"), completion('{"b": 1}')])
    with pytest.raises(ValueError, match="invalid JSON"):
        generate_json(broken, prompt="p", schema=SCHEMA, operation="op", logger=LOG)


@pytest.mark.parametrize("stop_reason", ["max_tokens", "refusal"])
def test_generate_json_rejects_truncated_or_refused_output(stop_reason):
    client = FakeClient([completion('{"a": ', stop_reason=stop_reason)])

    with pytest.raises(ValueError, match=stop_reason):
        generate_json(client, prompt="p", schema=SCHEMA, operation="op", logger=LOG)


def test_web_search_returns_snippets_and_urls(monkeypatch):
    sent = {}

    def fake_post(url, json, headers, timeout):
        sent.update(json=json, headers=headers)
        body = {"results": [
            {"title": "Acme raises Series B", "url": "https://example.com/a", "content": "Acme has 250 employees."},
            {"title": "Dup", "url": "https://example.com/a", "content": "Again."},
            {"title": "No url", "content": "dropped"},
        ]}
        return httpx.Response(200, json=body, request=httpx.Request("POST", url))

    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test")
    monkeypatch.setattr(llm.httpx, "post", fake_post)
    text, urls = run_web_search("acme funding", LOG, "test", topic="news")

    assert "[1] Acme raises Series B (https://example.com/a)\nAcme has 250 employees." in text
    assert urls == ["https://example.com/a"]
    assert sent["headers"]["Authorization"] == "Bearer tvly-test"
    assert sent["json"]["topic"] == "news" and sent["json"]["time_range"] == "year"


def test_web_search_requires_a_key(monkeypatch):
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)

    with pytest.raises(RuntimeError, match="TAVILY_API_KEY"):
        run_web_search("q", LOG, "test")


def test_empty_search_results_skip_extraction(monkeypatch):
    def no_extraction(*args, **kwargs):
        raise AssertionError("extraction should not run on empty results")

    for module in (tech_signals, hiring_signals, web_search):
        monkeypatch.setattr(module, "run_web_search", lambda *a, **k: ("", []))
        monkeypatch.setattr(module, "generate_json", no_extraction)

    assert tech_signals.get_tech_signals("Ghost")["raw_data"]["error"] is None
    assert hiring_signals.get_hiring_signals("Ghost")["raw_data"]["open_positions"] == []
    web = web_search.get_web_search_data("Ghost")["raw_data"]
    assert web["error"] is None and web["company_signals"]["funding_stage"] == "Unknown"


def test_news_failure_keeps_fundamentals(monkeypatch):
    def fake_search(query, logger, operation, topic="general", about=None):
        if operation == "web_search.news":
            raise TimeoutError("news timed out")
        return "Acme has 120 employees.", ["https://example.com/a"]

    monkeypatch.setattr(web_search, "run_web_search", fake_search)
    monkeypatch.setattr(web_search, "parse_company_signals", lambda *args: {"funding_stage": "Series A"})

    data = web_search.get_web_search_data("Acme")["raw_data"]

    assert data["fundamentals"] == "Acme has 120 employees."
    assert data["fundamentals_urls"] == ["https://example.com/a"]
    assert data["company_signals"] == {"funding_stage": "Series A"}
    assert data["news_error"] == "news timed out"
    assert data["fundamentals_error"] is None
    assert data["error"] is None


def test_extractor_failure_reports_source_error(monkeypatch):
    def failing_extraction(*args, **kwargs):
        raise ValueError("invalid JSON")

    for module in (tech_signals, hiring_signals):
        monkeypatch.setattr(module, "run_web_search", lambda *a, **k: ("Some text.", ["https://x.example"]))
        monkeypatch.setattr(module, "generate_json", failing_extraction)

    hiring = hiring_signals.get_hiring_signals("Example")["raw_data"]
    tech = tech_signals.get_tech_signals("Example")["raw_data"]

    assert hiring["error"] and hiring["hiring_active"] is False
    assert tech["error"] and tech["technologies"] == {}


def _stub_sources(monkeypatch, calls=None, web_error=None):
    def source(name, result):
        def fn(company, website=None):
            if calls is not None:
                calls.append(name)
            return result
        return fn

    monkeypatch.setattr("backend.agent.pipeline.get_tech_signals", source("tech", {
        "raw_data": {"technologies": {}, "source_urls": ["https://a.example/stack"], "error": None}, "summary": None,
    }))
    monkeypatch.setattr("backend.agent.pipeline.get_hiring_signals", source("hiring", {
        "raw_data": {"open_positions": [], "source_urls": [], "error": None}, "summary": None,
    }))
    monkeypatch.setattr("backend.agent.pipeline.get_web_search_data", source("web", {
        "raw_data": {
            "fundamentals": "fundamentals text", "news": "news text", "company_signals": {},
            "source_urls": ["https://b.example/about"], "error": web_error,
        },
        "summary": None,
    }))


@pytest.fixture
def llm_steps(monkeypatch):
    """Route the verdict's two LLM calls (flags, then narrative) through one fake client."""
    client = FakeClient([
        completion(json.dumps({"flags": []})),
        completion(json.dumps({"reasoning": "Evidence is incomplete.", "signals": [], "next_step": "Verify funding."})),
    ] * 3)
    monkeypatch.setattr("backend.agent.flags.get_client", lambda: client)
    monkeypatch.setattr("backend.agent.narrative.get_client", lambda: client)
    return client


@pytest.fixture(autouse=True)
def _clear_cache():
    evidence_cache.clear()


def test_pipeline_caps_confidence_and_marks_failed_source(monkeypatch, llm_steps):
    _stub_sources(monkeypatch, web_error="web search unavailable")

    result = run_evaluation_pipeline("Example", {"raw_description": "analytics", "target_company_size": "50-500"})

    assert result["verdict"]["decision"] == "WATCH"
    assert result["verdict"]["confidence"] == "low"
    assert "Confidence capped" in result["verdict"]["confidence_note"]
    assert result["verdict"]["criteria"][0]["status"] == "unknown"
    assert [s["id"] for s in result["sources"]] == [1, 2]
    # Two LLM calls per verdict: flags, then the narrative.
    assert [c["output_config"]["format"]["schema"]["required"][0] for c in llm_steps.calls] == ["flags", "reasoning"]


def test_rerun_reuses_cached_evidence_and_only_rebuilds_the_verdict(monkeypatch, llm_steps):
    calls = []
    _stub_sources(monkeypatch, calls)

    run_evaluation_pipeline("Example Inc", {"raw_description": "a"}, "https://www.example.com/")
    run_evaluation_pipeline("  example inc", {"raw_description": "a", "funding_stage": ["Seed"]}, "example.com")

    assert sorted(calls) == ["hiring", "tech", "web"]
    assert len(llm_steps.calls) == 4


def test_failed_evidence_is_not_cached(monkeypatch, llm_steps):
    calls = []
    _stub_sources(monkeypatch, calls, web_error="boom")

    run_evaluation_pipeline("Example", {"raw_description": "a"})
    run_evaluation_pipeline("Example", {"raw_description": "a"})

    assert calls.count("web") == 2
