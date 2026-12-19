import json
import logging
import os
import time

import httpx
import jsonschema
from anthropic import Anthropic

from backend.config import (
    CLAUDE_MODEL,
    EXTRACTION_EFFORT,
    EXTRACTION_MAX_TOKENS,
    MAX_RETRIES,
    REQUEST_TIMEOUT_SECONDS,
    SEARCH_MAX_RESULTS,
    SEARCH_TIMEOUT_SECONDS,
    TAVILY_SEARCH_URL,
)
from backend.domains import mentions_company
from backend.telemetry import log_llm_usage, log_search_usage

# Structured outputs constrain the JSON, but the result is still checked in code; one retry covers a bad parse.
_JSON_ATTEMPTS = 2
# On a safety decline the API re-runs the request on a fallback model chosen by refusal category.
_FALLBACK_BETA = "server-side-fallback-2026-07-01"


def get_client() -> Anthropic:
    if not os.getenv("ANTHROPIC_API_KEY"):
        raise RuntimeError("Set ANTHROPIC_API_KEY to call Claude.")
    # User-scoped keys (sk-ant-usr-...) aren't tied to a workspace, so the API needs it named.
    workspace_id = os.getenv("ANTHROPIC_WORKSPACE_ID")
    return Anthropic(
        api_key=os.getenv("ANTHROPIC_API_KEY"),
        timeout=REQUEST_TIMEOUT_SECONDS,
        max_retries=MAX_RETRIES,
        default_headers={"anthropic-workspace-id": workspace_id} if workspace_id else None,
    )


def load_prompt(prompt_file: str) -> str:
    """Load a prompt from the prompts directory."""
    prompt_path = os.path.join(os.path.dirname(__file__), "prompts", prompt_file)
    with open(prompt_path, "r") as f:
        return f.read()


def response_text(response) -> str:
    """Join the text blocks of a response, skipping thinking and fallback blocks."""
    return "".join(block.text for block in response.content if getattr(block, "type", None) == "text").strip()


def parse_json_object(text: str) -> dict:
    """Parse a JSON object from model output that may be wrapped in code fences."""
    cleaned = text.replace("```json", "").replace("```", "").strip()
    return json.loads(cleaned)


def generate_json(
    client: Anthropic,
    *,
    prompt: str,
    schema: dict,
    operation: str,
    logger: logging.Logger,
    system: str | None = None,
    max_tokens: int = EXTRACTION_MAX_TOKENS,
    model: str | None = None,
) -> dict:
    """Call Claude for a JSON object and return it once it validates against the schema.

    Raises if the model refuses, is cut off, or returns JSON that doesn't match the schema, so callers can
    report the source as failed instead of treating a bad parse as real evidence.
    """
    model = model or CLAUDE_MODEL
    kwargs: dict = {"system": system} if system else {}
    error: Exception | None = None
    for _ in range(_JSON_ATTEMPTS):
        started_at = time.perf_counter()
        response = client.beta.messages.create(
            model=model,
            max_tokens=max_tokens,
            output_config={"effort": EXTRACTION_EFFORT, "format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": prompt}],
            betas=[_FALLBACK_BETA],
            fallbacks="default",
            **kwargs,
        )
        log_llm_usage(logger, operation=operation, model=response.model, started_at=started_at, response=response)
        if response.stop_reason in ("refusal", "max_tokens"):
            raise ValueError(f"{operation} returned no usable output (stop_reason={response.stop_reason})")
        try:
            result = parse_json_object(response_text(response))
            jsonschema.validate(result, schema)
            return result
        except (json.JSONDecodeError, jsonschema.ValidationError) as exc:
            error = exc
            logger.warning("%s returned invalid JSON; retrying: %s", operation, str(exc)[:200])
    raise ValueError(f"{operation} returned invalid JSON: {error}")


def tavily_search(query: str, logger: logging.Logger, operation: str, *, topic: str = "general") -> list[dict]:
    """Search the web with Tavily and return its results ({title, url, content}) in rank order."""
    api_key = os.getenv("TAVILY_API_KEY")
    if not api_key:
        raise RuntimeError("Set TAVILY_API_KEY to run web searches.")
    payload: dict = {"query": query, "search_depth": "basic", "max_results": SEARCH_MAX_RESULTS, "topic": topic}
    if topic == "news":
        payload["time_range"] = "year"
    started_at = time.perf_counter()
    # A timed-out search rarely succeeds on retry; fail fast and let the caller report the source as unavailable.
    response = httpx.post(
        TAVILY_SEARCH_URL,
        json=payload,
        headers={"Authorization": f"Bearer {api_key}"},
        timeout=SEARCH_TIMEOUT_SECONDS,
    )
    response.raise_for_status()
    results = [r for r in response.json().get("results") or [] if r.get("url")]
    log_search_usage(logger, operation=operation, started_at=started_at, results=len(results))
    return results


def run_web_search(
    query: str,
    logger: logging.Logger,
    operation: str,
    *,
    topic: str = "general",
    about: tuple[str, str | None] | None = None,
) -> tuple[str, list[str]]:
    """Search the web; return the numbered result snippets as text plus their URLs.

    The text is the search engine's own snippets, not a model's summary of them, so every claim downstream
    can be traced to a page. With `about=(name, domain)`, results that never mention the company or its domain
    are dropped before any model reads them, so a namesake's facts can't leak in. No results is an empty
    string, not an error.
    """
    results = tavily_search(query, logger, operation, topic=topic)
    if about:
        kept = [r for r in results if mentions_company(r, *about)]
        if len(kept) < len(results):
            logger.info("%s dropped %d results not about %s", operation, len(results) - len(kept), about[0])
        results = kept
    text = "\n\n".join(
        f"[{i}] {(r.get('title') or '').strip()} ({r['url']})\n{(r.get('content') or '').strip()}"
        for i, r in enumerate(results, 1)
    )
    return text, list(dict.fromkeys(r["url"] for r in results))
