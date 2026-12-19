"""Risk flags: the semantic judgments code can't make (is this company a competitor? was it acquired?).

The model raises flags, but each one must quote the evidence verbatim; code drops any flag whose quote isn't
found, and attaches the citation itself from where the quote was found. Flags can only lower a decision
(see scoring.FLAG_RULES), so text injected into a web page can't push an account toward PURSUE.
"""
import logging
import re

from backend.agent.scoring import FLAG_RULES
from backend.llm import generate_json, get_client, load_prompt

logger = logging.getLogger("gtm_agent.flags")

MIN_QUOTE_CHARS = 12
FLAG_TYPES = tuple(FLAG_RULES)
_FLAGS_SCHEMA = {
    "type": "object",
    "properties": {
        "flags": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "type": {"type": "string", "enum": list(FLAG_TYPES)},
                    "quote": {"type": "string"},
                    "explanation": {"type": "string"},
                },
                "required": ["type", "quote", "explanation"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["flags"],
    "additionalProperties": False,
}


def _normalize(text: str) -> str:
    text = text.lower().replace("’", "'").replace("“", '"').replace("”", '"')
    return re.sub(r"\s+", " ", text).strip(" .\"'…")


def evidence_sections(evidence: dict) -> dict[str, str]:
    """The evidence text each flag quote is checked against, keyed by the source group that backs it."""
    tech = evidence["technology"]["raw_data"]
    hiring = evidence["hiring"]["raw_data"]
    web = evidence["web_search"]["raw_data"]
    return {
        "fundamentals": web.get("fundamentals") or "",
        "news": web.get("news") or "",
        "technology": tech.get("search_text") or "",
        "hiring": hiring.get("search_text") or "",
    }


def validate_flags(raw_flags: list[dict], evidence: dict) -> list[dict]:
    """Keep flags whose quote appears in the evidence (or names a detected tool); one flag per type."""
    sections = {name: _normalize(text) for name, text in evidence_sections(evidence).items()}
    tools = {
        _normalize(tool): "technology"
        for group in (evidence["technology"]["raw_data"].get("technologies") or {}).values()
        for tool in group or []
    }
    kept: dict[str, dict] = {}
    for flag in raw_flags:
        if flag.get("type") not in FLAG_TYPES or flag["type"] in kept:
            continue
        quote = _normalize(flag.get("quote") or "")
        found_in = tools.get(quote) if flag["type"] == "uses_competitor" else None
        if not found_in and len(quote) >= MIN_QUOTE_CHARS:
            found_in = next((name for name, text in sections.items() if quote in text), None)
        if not found_in:
            logger.warning("Dropped %s flag: quote not found in evidence: %r", flag["type"], flag.get("quote"))
            continue
        kept[flag["type"]] = {
            "type": flag["type"],
            "quote": (flag.get("quote") or "").strip(),
            "explanation": (flag.get("explanation") or "").strip(),
            "section": found_in,
        }
    return list(kept.values())


def _format_sections(evidence: dict, trim) -> str:
    sections = evidence_sections(evidence)
    tools = [t for group in (evidence["technology"]["raw_data"].get("technologies") or {}).values() for t in group or []]
    parts = [f"### {name.title()}\n{trim(text) or '(none)'}" for name, text in sections.items()]
    parts.append(f"### Detected tools\n{', '.join(tools) or '(none)'}")
    return "\n\n".join(parts)


def detect_flags(company_name: str, seller_product: str, evidence: dict, trim) -> list[dict]:
    """Ask the model for risk flags and keep only the ones the evidence supports. Raises on LLM failure."""
    prompt = load_prompt("flags_prompt.txt").format(
        company_name=company_name,
        seller_product=seller_product or "not specified",
        evidence=_format_sections(evidence, trim),
    )
    result = generate_json(
        get_client(),
        prompt=prompt,
        schema=_FLAGS_SCHEMA,
        operation="detect_flags",
        logger=logger,
        system=load_prompt("evaluation_system_prompt.txt"),
    )
    return validate_flags(result.get("flags") or [], evidence)
