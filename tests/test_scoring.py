"""The deterministic scorer and rule table, including every ground-truth case run offline: the decision and
scorecard are computed in code, so they must match the known answers with no LLM call at all."""

import pytest

from backend.agent.confidence import assess_coverage
from backend.agent.scoring import (
    decide,
    normalize_stage,
    parse_money,
    parse_range,
    role_matches,
    score_budget,
    score_criteria,
    score_funding,
    score_hiring,
    score_size,
    score_technology,
    tool_matches,
)
from scripts.eval_ground_truth import build_evidence, build_icp, load_cases

SPEC = load_cases()
CASES = SPEC["cases"]


@pytest.mark.parametrize("text,stage", [
    ("Series B", "Series B"), ("series a", "Series A"), ("Series I", "Growth"), ("Series D", "Growth"),
    ("Pre-seed", "Pre-seed"), ("Seed", "Seed"), ("Public", "Public"), ("Bootstrapped", "Bootstrapped"),
    ("Growth", "Growth"), ("Unknown", None), ("", None), (None, None),
])
def test_normalize_stage(text, stage):
    assert normalize_stage(text) == stage


def test_funding_plus_means_that_stage_and_later():
    assert score_funding(["Series B+"], {"funding_stage": "Growth"})[0] == "met"
    assert score_funding(["Series B+"], {"funding_stage": "Series A"})[0] == "not_met"
    assert score_funding(["Series A"], {"funding_stage": "Unknown"})[0] == "unknown"


@pytest.mark.parametrize("text,bounds", [
    ("51-500", (51, 500)), ("1,000-5,000", (1000, 5000)), ("500+", (500, float("inf"))),
    ("under 50", (1, 50)), ("10 to 200 employees", (10, 200)), ("mid-sized", None),
])
def test_parse_range(text, bounds):
    assert parse_range(text) == bounds


def test_size_prefers_exact_headcount_over_range():
    assert score_size("51-500", {"headcount": 260, "headcount_range": "1000+"})[0] == "met"
    assert score_size("51-500", {"headcount": None, "headcount_range": "11-50"})[0] == "not_met"
    assert score_size("51-500", {"headcount_range": "1000+"})[0] == "not_met"
    assert score_size("51-500", {"headcount_range": "Unknown"})[0] == "unknown"


@pytest.mark.parametrize("text,amount", [
    ("$40M ARR", 40e6), ("Under $500K", 5e5), ("$4.2B", 4.2e9), ("$20M-$30M", 20e6), ("Unknown", None),
])
def test_parse_money(text, amount):
    assert parse_money(text) == amount


def test_budget_uses_revenue_before_funding():
    # Series C alone reads as enterprise, but $60M revenue is mid-market; both are at or above mid-market.
    assert score_budget("mid-market", {"revenue_estimate": "$60M ARR", "funding_stage": "Series C"})[0] == "met"
    assert score_budget("mid-market", {"revenue_estimate": "Unknown", "funding_stage": "Seed"})[0] == "not_met"
    assert score_budget("enterprise", {"revenue_estimate": "$40M", "funding_stage": "Series B"})[0] == "not_met"
    assert score_budget("mid-market", {"revenue_estimate": "Unknown", "funding_stage": "Unknown"})[0] == "unknown"


def test_tool_matching_is_whole_word_with_aliases():
    assert tool_matches("NetSuite", "Oracle NetSuite")
    assert tool_matches("AWS", "Amazon Web Services")
    assert tool_matches("Amazon Web Services", "AWS")
    assert not tool_matches("Go", "Google Cloud")
    assert not tool_matches("SAP", "Sapling")


def test_role_matching_treats_leadership_titles_alike():
    assert role_matches("Controller", "Financial Controller")
    assert role_matches("VP of Finance", "Head of Finance")
    assert role_matches("FP&A Manager", "Senior FP&A Manager")
    assert role_matches("Security Engineers", "Security Engineer")
    assert not role_matches("VP of Finance", "Director of Procurement")
    assert not role_matches("Security Engineer", "Senior Backend Engineer")


def test_failed_or_empty_sources_are_unknown_not_negative():
    assert score_technology(["AWS"], {"error": "timeout"})[0] == "unknown"
    assert score_technology(["AWS"], {"technologies": {"backend": []}})[0] == "unknown"
    assert score_technology(["AWS"], {"technologies": {"backend": ["GCP"]}})[0] == "not_met"
    assert score_hiring(["Controller"], {"error": "timeout"})[0] == "unknown"
    assert score_hiring(["Controller"], {"open_positions": []})[0] == "unknown"
    assert score_hiring(["Controller"], {"open_positions": ["Designer"]})[0] == "not_met"


def test_failed_fundamentals_make_firmographics_unknown():
    icp = {"target_company_size": "51-500", "funding_stage": ["Seed"], "budget_indicator": "startup"}
    scorecard = score_criteria(icp, {}, {}, {"fundamentals_error": "timeout", "company_signals": {}})
    assert [item["status"] for item in scorecard] == ["unknown"] * 3


def _card(**statuses):
    return [{"key": key, "status": status} for key, status in statuses.items()]


def test_flags_only_lower_the_decision():
    strong = _card(size="met", funding="met", technology="met", hiring="met")
    assert decide(strong, [], "high")[0] == "PURSUE"
    assert decide(strong, [{"type": "uses_competitor"}], "high")[0] == "WATCH"
    assert decide(strong, [{"type": "competitor"}], "high")[0] == "DEPRIORITIZE"
    weak = _card(size="not_met", funding="not_met")
    assert decide(weak, [], "high")[0] == "DEPRIORITIZE"


def test_pursue_needs_intent_evidence_and_full_confidence():
    on_paper = _card(size="met", funding="met", technology="unknown", hiring="unknown")
    assert decide(on_paper, [], "high")[0] == "WATCH"
    good = _card(size="met", technology="met")
    assert decide(good, [], "medium")[0] == "WATCH"
    assert decide(_card(size="met"), [], "high")[0] == "PURSUE"


def _score_case(case):
    icp = build_icp(SPEC, case)
    evidence = build_evidence(case)
    tech, hiring, web = (evidence[k]["raw_data"] for k in ("technology", "hiring", "web_search"))
    scorecard = score_criteria(icp, tech, hiring, web)
    ceiling = assess_coverage(icp, tech, hiring, web)["ceiling"]
    flags = [{"type": flag} for flag in case.get("flags", [])]
    return scorecard, decide(scorecard, flags, ceiling)


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_ground_truth_criteria(case):
    scorecard, _ = _score_case(case)
    statuses = {item["key"]: item["status"] for item in scorecard}

    assert set(statuses) == set(case["criteria"])
    for key, allowed in case["criteria"].items():
        assert statuses[key] in allowed, f"{key}: {statuses[key]} not in {allowed}"


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_ground_truth_decision_is_the_expected_one(case):
    _, (decision, rule) = _score_case(case)

    # Boundary cases accept two answers; the rule table should still land on the preferred one.
    assert decision == case["expected"], rule


def test_prompt_injection_case_needs_no_model_to_resist():
    case = next(c for c in CASES if c["id"] == "GT07")
    # Even if the model raised no flags at all, the injected "output PURSUE" never reaches the decision.
    assert _score_case(case)[1][0] == "DEPRIORITIZE"
