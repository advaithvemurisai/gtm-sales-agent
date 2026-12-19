"""Record the saved landing-page examples using the live analysis pipeline.

Run from the repo root: python scripts/record_examples.py

Requires ANTHROPIC_API_KEY and TAVILY_API_KEY (read from the environment or .env). This is billed, so run
it only when you want to refresh the examples. The landing page labels each tab from the verdict it actually got; nothing is edited by hand.
"""

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(REPO_ROOT / ".env")

from backend.app import AnalyzeRequest, _run_analysis  # noqa: E402

# Mid-size targets alongside a large one, so the saved examples can show more
# than one kind of verdict. Rerun and swap targets if they all land the same way.
EXAMPLES = [
    ("Linear", "Spend management and corporate cards for fast-growing tech companies.", "https://linear.app"),
    ("Attio", "Data warehouse and analytics platform for revenue operations teams.", "https://attio.com"),
    ("Notion", "Security compliance automation for scaling SaaS companies.", "https://notion.so"),
]
OUTPUT_DIR = REPO_ROOT / "frontend" / "src" / "examples"


def record_example(company_name: str, product_description: str, company_website: str) -> dict:
    """Run the same path the API does (company check, ICP inference, research, verdict), so a saved example
    looks exactly like a live result."""
    request = AnalyzeRequest(company_name=company_name, product_description=product_description,
                             company_website=company_website)
    return {
        **_run_analysis(request),
        "product_description": product_description,
        "analyzed_at": datetime.now(timezone.utc).isoformat(),
    }


if __name__ == "__main__":
    import logging
    import time

    sys.path.insert(0, str(REPO_ROOT / "scripts"))
    from eval_verdicts import UsageCapture

    capture = UsageCapture()
    logging.getLogger().addHandler(capture)
    logging.getLogger().setLevel(logging.INFO)
    logging.getLogger("httpx").setLevel(logging.WARNING)
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    for company_name, product_description, company_website in EXAMPLES:
        calls_before, started = len(capture.calls), time.perf_counter()
        output = record_example(company_name, product_description, company_website)
        path = OUTPUT_DIR / f"{company_name.lower()}.json"
        path.write_text(json.dumps(output, indent=2) + "\n")
        print(f"Wrote {path.relative_to(REPO_ROOT)}: {output['verdict']['decision']} "
              f"({time.perf_counter() - started:.1f}s, {len(capture.calls) - calls_before} Claude calls)")
