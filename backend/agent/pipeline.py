import json
import re
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from backend.telemetry import timed_operation
from backend.tools.tech_signals import get_tech_signals
from backend.tools.hiring_signals import get_hiring_signals
from backend.tools.web_search import get_web_search_data
from backend.agent import evidence_cache
from backend.agent.confidence import assess_coverage, cap_confidence
from backend.agent.flags import detect_flags
from backend.agent.narrative import template_narrative, write_narrative
from backend.agent.scoring import FIRMOGRAPHIC, MET, NOT_MET, decide, score_criteria
from backend.config import MAX_EVIDENCE_CHARS

logger = logging.getLogger("gtm_agent.pipeline")
_LEVELS = ("low", "medium", "high")


def _gather_evidence(company_name: str, company_website: str | None) -> dict:
    """Run the three independent evidence sources in parallel."""
    with ThreadPoolExecutor(max_workers=3) as executor:
        technology = executor.submit(get_tech_signals, company_name, company_website)
        hiring = executor.submit(get_hiring_signals, company_name, company_website)
        web_search = executor.submit(get_web_search_data, company_name, company_website)
        return {
            "technology": technology.result(),
            "hiring": hiring.result(),
            "web_search": web_search.result(),
        }


def _has_failure(evidence: dict) -> bool:
    return any(
        evidence[source]["raw_data"].get(key)
        for source, keys in (
            ("technology", ("error",)),
            ("hiring", ("error",)),
            ("web_search", ("error", "fundamentals_error", "news_error")),
        )
        for key in keys
    )


def run_evaluation_pipeline(
    company_name: str,
    icp_profile: dict = None,
    company_website: str | None = None,
    use_cache: bool = True,
    on_progress: Callable[[str], None] | None = None,
    identity_confirmed: bool = True,
) -> dict:
    """
    Gather evidence (cached per company), score it against the ICP in code, and build a cited verdict.

    Args:
        company_name: The company name
        icp_profile: Structured ICP dict inferred from what the seller sells
        use_cache: Reuse evidence gathered for this company in the last few hours
        on_progress: Called with "research" then "verdict" as each stage starts
        identity_confirmed: False when no company matching the name could be identified (resolve.py)

    Returns:
        Dict with the three evidence sources, the numbered sources, and the final verdict
    """
    logger.info("Starting evaluation pipeline for company=%s", company_name)
    icp_profile = icp_profile or {}

    progress = on_progress or (lambda stage: None)
    key = evidence_cache.cache_key(company_name, company_website)
    evidence = evidence_cache.get(key) if use_cache else None
    if evidence:
        logger.info("Evidence cache hit for company=%s", company_name)
    else:
        progress("research")
        evidence = _gather_evidence(company_name, company_website)
        # Failed sources aren't cached, so a rerun retries them.
        if not _has_failure(evidence):
            evidence_cache.put(key, evidence)

    technology_result = evidence["technology"]
    hiring_result = evidence["hiring"]
    web_search_result = evidence["web_search"]
    sources = _number_sources(technology_result, hiring_result, web_search_result)

    progress("verdict")
    with timed_operation(logger, "generate_verdict", company=company_name):
        verdict = _build_verdict(company_name, icp_profile, evidence, sources, identity_confirmed)

    logger.info(
        "Evaluation pipeline completed for %s with decision=%s",
        company_name,
        verdict.get("decision"),
    )

    return {
        "company_name": company_name,
        "icp_profile": icp_profile,
        "technology": technology_result,
        "hiring": hiring_result,
        "web_search": web_search_result,
        "sources": sources,
        "verdict": verdict,
    }


def _number_sources(technology: dict, hiring: dict, web_search: dict) -> list[dict]:
    """One numbered list of every cited URL, so the verdict can cite [n] and the UI can link it."""
    groups = (
        ("technology", technology["raw_data"].get("source_urls", [])),
        ("hiring", hiring["raw_data"].get("source_urls", [])),
        ("web search", web_search["raw_data"].get("source_urls", [])),
    )
    sources: list[dict] = []
    seen: set[str] = set()
    for group, urls in groups:
        for url in urls:
            if url not in seen:
                seen.add(url)
                sources.append({"id": len(sources) + 1, "url": url, "group": group})
    return sources


def _validate_source_ids(verdict: dict, source_count: int) -> None:
    """Drop citation ids the model invented."""
    valid = set(range(1, source_count + 1))
    for item in [*verdict.get("signals", []), *verdict.get("criteria", [])]:
        item["source_ids"] = sorted({i for i in item.get("source_ids", []) if i in valid})


def _trim(text: str) -> str:
    text = (text or "").strip()
    return text if len(text) <= MAX_EVIDENCE_CHARS else text[:MAX_EVIDENCE_CHARS] + " [truncated]"


def _evidence_section(title: str, error: str | None, extract: object, notes: str) -> str:
    if error:
        return f"### {title}\nSOURCE FAILED: no evidence was available from this source."
    return f"### {title}\nExtracted: {json.dumps(extract)}\nSearch notes: {_trim(notes) or 'none'}"


def _format_evidence(evidence: dict, sources: list[dict]) -> str:
    tech = evidence["technology"]["raw_data"]
    hiring = evidence["hiring"]["raw_data"]
    web = evidence["web_search"]["raw_data"]
    hiring_extract = {k: hiring.get(k) for k in ("open_positions", "hiring_departments", "hiring_active", "headcount_signal")}
    sections = [
        _evidence_section("Technology signals", tech.get("error"), tech.get("technologies"), tech.get("search_text")),
        _evidence_section("Hiring signals", hiring.get("error"), hiring_extract, hiring.get("search_text")),
        _evidence_section(
            "Company fundamentals",
            web.get("fundamentals_error") or web.get("error"),
            web.get("company_signals"),
            web.get("fundamentals"),
        ),
        _evidence_section("Recent news", web.get("news_error") or web.get("error"), None, web.get("news")),
    ]
    source_lines = "\n".join(f"[{s['id']}] {s['url']} ({s['group']})" for s in sources) or "(no sources were cited)"
    return "\n\n".join(sections) + "\n\nNUMBERED SOURCES:\n" + source_lines


def _group_ids(sources: list[dict], group: str, urls: list[str] | None = None) -> list[int]:
    """Source ids in a group, narrowed to the given URLs when that leaves any."""
    ids = [s["id"] for s in sources if s["group"] == group]
    narrowed = [s["id"] for s in sources if s["group"] == group and s["url"] in (urls or [])]
    return narrowed or ids


def _section_ids(evidence: dict, sources: list[dict]) -> dict[str, list[int]]:
    """Which numbered sources back each evidence section, so code (not the model) attaches citations."""
    web = evidence["web_search"]["raw_data"]
    return {
        "fundamentals": _group_ids(sources, "web search", web.get("fundamentals_urls")),
        "news": _group_ids(sources, "web search", web.get("news_urls")),
        "technology": _group_ids(sources, "technology"),
        "hiring": _group_ids(sources, "hiring"),
    }


def _lower(level: str) -> str:
    return _LEVELS[max(0, _LEVELS.index(level) - 1)]


def _with_note(confidence_note: str | None, confidence: str, note: str) -> str:
    if not confidence_note:
        return f"Confidence lowered to {confidence}: {note}."
    # Keep the stated level in step with the confidence actually shown.
    return re.sub(r"^Confidence (capped at|lowered to) \w+", f"Confidence lowered to {confidence}", confidence_note[:-1]) + f"; {note}."


def _build_verdict(
    company_name: str, icp_profile: dict, evidence: dict, sources: list[dict], identity_confirmed: bool = True
) -> dict:
    """Score the criteria, check risk flags, decide by rule, then have the model explain the decision."""
    tech = evidence["technology"]["raw_data"]
    hiring = evidence["hiring"]["raw_data"]
    web = evidence["web_search"]["raw_data"]
    seller_product = icp_profile.get("raw_description", "")
    section_ids = _section_ids(evidence, sources)

    scorecard = score_criteria(icp_profile, tech, hiring, web)
    for item in scorecard:
        section = "fundamentals" if item["key"] in FIRMOGRAPHIC else item["key"]
        item["source_ids"] = section_ids[section] if item["status"] in (MET, NOT_MET) else []

    coverage = assess_coverage(icp_profile, tech, hiring, web)
    confidence, confidence_note = cap_confidence("high", coverage)
    try:
        flags = detect_flags(company_name, seller_product, evidence, _trim)
        flags_checked = True
    except Exception:
        logger.exception("Risk flag check failed for company=%s", company_name)
        flags, flags_checked = [], False
        # Competitor and acquisition risks went unchecked, so the verdict can't be fully trusted.
        confidence = _lower(confidence)
        confidence_note = _with_note(confidence_note, confidence, "the competitor and acquisition check couldn't run")
    if not identity_confirmed:
        # The evidence may be about a namesake, so the account can't be pursued on it.
        confidence = _lower(confidence)
        confidence_note = _with_note(confidence_note, confidence, f"no company matching \"{company_name}\" could be confirmed")
    for flag in flags:
        flag["source_ids"] = section_ids[flag.pop("section")]

    decision, rule = decide(scorecard, flags, confidence)

    try:
        narrative = write_narrative(
            company_name=company_name, seller_product=seller_product, decision=decision, rule=rule,
            scorecard=scorecard, flags=flags, evidence_text=_format_evidence(evidence, sources), sources=sources,
        )
        narrative_source = "llm"
    except Exception:
        logger.exception("Narrative generation failed for company=%s; using the template", company_name)
        narrative, narrative_source = template_narrative(decision, rule, scorecard, flags), "template"

    verdict = {
        "decision": decision,
        "decision_rule": rule,
        "confidence": confidence,
        "confidence_note": confidence_note,
        "reasoning": narrative["reasoning"],
        "signals": narrative["signals"],
        "next_step": narrative["next_step"],
        "criteria": scorecard,
        "flags": flags,
        "flags_checked": flags_checked,
        "coverage": coverage,
        "narrative_source": narrative_source,
    }
    _validate_source_ids(verdict, len(sources))
    return verdict
