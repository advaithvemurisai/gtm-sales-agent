"""The verdict's wording: reasoning, signals and next step for a decision code has already made.

The model only writes prose here; it sees the decision as fixed and can't change it. If the call fails (a
rate limit, a malformed response) a template takes over, so a verdict never depends on it.
"""
import logging

from backend.llm import generate_json, get_client, load_prompt

logger = logging.getLogger("gtm_agent.narrative")

_SOURCE_IDS = {"type": "array", "items": {"type": "integer"}}
_NARRATIVE_SCHEMA = {
    "type": "object",
    "properties": {
        "reasoning": {"type": "string"},
        "signals": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"text": {"type": "string"}, "source_ids": _SOURCE_IDS},
                "required": ["text", "source_ids"],
                "additionalProperties": False,
            },
        },
        "next_step": {"type": "string"},
    },
    "required": ["reasoning", "signals", "next_step"],
    "additionalProperties": False,
}


def write_narrative(
    *, company_name: str, seller_product: str, decision: str, rule: str, scorecard: list[dict],
    flags: list[dict], evidence_text: str, sources: list[dict],
) -> dict:
    """Ask the model to explain the decision. Raises on LLM failure; callers fall back to template_narrative."""
    scorecard_lines = "\n".join(
        f"- {item['criterion']}: {item['status']} ({item['evidence']}) sources={item['source_ids']}" for item in scorecard
    ) or "- (no criteria specified)"
    flag_lines = "\n".join(f"- {f['type']}: \"{f['quote']}\" sources={f['source_ids']}" for f in flags) or "- none"
    source_lines = "\n".join(f"[{s['id']}] {s['url']} ({s['group']})" for s in sources) or "(no sources)"
    prompt = load_prompt("narrative_prompt.txt").format(
        company_name=company_name,
        seller_product=seller_product or "not specified",
        decision=decision,
        rule=rule,
        scorecard=scorecard_lines,
        flags=flag_lines,
        evidence=evidence_text,
        sources=source_lines,
    )
    return generate_json(
        get_client(),
        prompt=prompt,
        schema=_NARRATIVE_SCHEMA,
        operation="write_narrative",
        logger=logger,
        system=load_prompt("evaluation_system_prompt.txt"),
    )


_NEXT_STEPS = {
    "PURSUE": "Reach out to the team behind the strongest signal above, opening with that evidence.",
    "WATCH": "Verify the criteria marked unknown before reaching out, and revisit when new evidence appears.",
    "DEPRIORITIZE": "Revisit only if the blocking criteria above change.",
}


def template_narrative(decision: str, rule: str, scorecard: list[dict], flags: list[dict]) -> dict:
    """A plain verdict built from the scorecard alone, used when the model is unavailable."""
    graded = [item for item in scorecard if item["status"] != "unknown"]
    summary = "; ".join(f"{item['criterion'].lower()} {item['status'].replace('_', ' ')}" for item in graded)
    signals = [{"text": f"{flag['explanation'] or flag['type']}: \"{flag['quote']}\"", "source_ids": flag["source_ids"]} for flag in flags]
    signals += [{"text": f"{item['criterion']}: {item['evidence']}", "source_ids": item["source_ids"]} for item in graded]
    return {
        "reasoning": rule + (f" Scorecard: {summary}." if summary else ""),
        "signals": signals[:3],
        "next_step": _NEXT_STEPS[decision],
    }
