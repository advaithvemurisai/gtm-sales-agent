"""Verdict assembly in the pipeline: the scorecard and decision come from code, citations are attached by code,
and a failed LLM step degrades the verdict instead of failing it."""

import pytest

from backend.agent import evidence_cache
from backend.agent.pipeline import run_evaluation_pipeline

ICP = {"target_company_size": "51-500", "funding_stage": ["Series A"], "tech_signals": ["NetSuite"],
       "hiring_signals": ["Controller"], "budget_indicator": "mid-market", "raw_description": "spend management"}
NARRATIVE = {"reasoning": "Strong fit.", "signals": [{"text": "Hiring a Controller", "source_ids": [2, 42]}], "next_step": "Call the CFO."}


def _evidence():
    return {
        "technology": {"raw_data": {"technologies": {"other": ["NetSuite"]}, "search_text": "Uses NetSuite.",
                                    "source_urls": ["https://a.example/stack"]}, "summary": ""},
        "hiring": {"raw_data": {"open_positions": ["Controller"], "search_text": "Hiring a Controller.",
                                "source_urls": ["https://a.example/careers"]}, "summary": ""},
        "web_search": {"raw_data": {
            "company_signals": {"funding_stage": "Series A", "headcount_range": "51-200", "revenue_estimate": "$10M"},
            "fundamentals": "Acme raised a Series A.", "news": "Acme was acquired by MegaCorp in 2026.",
            "source_urls": ["https://b.example/about", "https://c.example/news"],
            "fundamentals_urls": ["https://b.example/about"], "news_urls": ["https://c.example/news"],
        }, "summary": ""},
    }


@pytest.fixture
def run(monkeypatch):
    def _run(flags=None, flags_error=None, narrative_error=None):
        def fake_flags(*args, **kwargs):
            if flags_error:
                raise flags_error
            return [dict(f) for f in flags or []]

        def fake_narrative(**kwargs):
            if narrative_error:
                raise narrative_error
            return dict(NARRATIVE)

        monkeypatch.setattr("backend.agent.pipeline.detect_flags", fake_flags)
        monkeypatch.setattr("backend.agent.pipeline.write_narrative", fake_narrative)
        evidence_cache.clear()
        evidence_cache.put(evidence_cache.cache_key("Acme", None), _evidence())
        return run_evaluation_pipeline("Acme", ICP)["verdict"]
    return _run


def test_strong_fit_is_pursued_with_code_attached_citations(run):
    verdict = run()

    assert verdict["decision"] == "PURSUE"
    assert verdict["confidence"] == "high"
    assert [c["status"] for c in verdict["criteria"]] == ["met"] * 5
    # Firmographics cite the fundamentals page only; technology and hiring cite their own sources.
    by_name = {c["criterion"]: c["source_ids"] for c in verdict["criteria"]}
    assert by_name["Company size"] == [3] and by_name["Technology"] == [1] and by_name["Hiring roles"] == [2]
    # Source 42 doesn't exist, so the narrative's citation to it is dropped.
    assert verdict["signals"][0]["source_ids"] == [2]
    assert verdict["narrative_source"] == "llm"


def test_validated_flag_downgrades_and_cites_its_section(run):
    verdict = run(flags=[{"type": "acquired", "quote": "acquired by MegaCorp", "explanation": "x", "section": "news"}])

    assert verdict["decision"] == "DEPRIORITIZE"
    assert verdict["flags"][0]["source_ids"] == [4]
    assert "section" not in verdict["flags"][0]


def test_failed_flag_check_lowers_confidence_and_blocks_pursue(run):
    verdict = run(flags_error=RuntimeError("rate limited"))

    assert verdict["flags_checked"] is False
    assert verdict["confidence"] == "medium"
    assert verdict["decision"] == "WATCH"
    assert "competitor and acquisition check" in verdict["confidence_note"]


def test_failed_narrative_falls_back_to_template(run):
    verdict = run(narrative_error=ValueError("bad json"))

    assert verdict["decision"] == "PURSUE"
    assert verdict["narrative_source"] == "template"
    assert verdict["reasoning"].startswith("Pursue:")
    assert verdict["signals"] and verdict["next_step"]
