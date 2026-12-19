"""Evaluate company identification: misspellings, namesakes, websites and fictional names.

Run from the repo root: python scripts/eval_resolve.py [--only R01,R15]

Each case in scripts/resolve_cases.json makes one Tavily search (none when a website is given) and no LLM
calls. Reports per case whether the outcome is acceptable, and overall:
  accuracy       share of cases with an acceptable outcome
  wrong_company  cases resolved to a domain the case doesn't accept (the failure that matters most)
  asked          cases that asked the user to choose
"""

import argparse
import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
CASES_PATH = REPO_ROOT / "scripts" / "resolve_cases.json"
sys.path.insert(0, str(REPO_ROOT))


def load_cases() -> dict:
    return json.loads(CASES_PATH.read_text())


def grade(case: dict, outcome: dict) -> dict:
    """outcome is {"status": resolved | ambiguous | not_found | unreachable, "domain"?, "candidates"?}."""
    accept = case["accept"]
    status = outcome["status"]
    if status == "resolved":
        ok = outcome["domain"] in accept.get("resolved", [])
        wrong = not ok
    elif status == "ambiguous":
        offered = {c["domain"] for c in outcome.get("candidates", [])}
        wanted = accept.get("ask_including", [])
        ok, wrong = bool(wanted) and set(wanted) <= offered, False
    elif status == "not_found":
        ok, wrong = bool(accept.get("not_found")), False
    else:
        ok, wrong = False, False
    return {"ok": ok, "wrong_company": wrong}


def run_case(case: dict) -> dict:
    from backend.agent.resolve import CompanyChoiceNeeded, WebsiteUnreachable, resolve_company

    try:
        identity = resolve_company(case["company"], case.get("website"))
        outcome = ({"status": "not_found"} if identity["match"] == "unconfirmed"
                   else {"status": "resolved", "domain": identity["domain"], "name": identity["name"], "match": identity["match"]})
    except CompanyChoiceNeeded as choice:
        outcome = {"status": "ambiguous", "candidates": choice.candidates}
    except WebsiteUnreachable as error:
        outcome = {"status": "unreachable", "error": str(error)}
    return {"id": case["id"], "company": case["company"], "outcome": outcome, **grade(case, outcome)}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--only", default="", help="comma-separated case ids")
    parser.add_argument("--output", default=str(REPO_ROOT / "scripts" / "resolve_results.json"))
    args = parser.parse_args()

    from dotenv import load_dotenv

    load_dotenv(REPO_ROOT / ".env")
    wanted = {i.strip() for i in args.only.split(",") if i.strip()}
    cases = [c for c in load_cases()["cases"] if not wanted or c["id"] in wanted]
    rows = [run_case(case) for case in cases]

    for row in rows:
        out = row["outcome"]
        got = out.get("domain") or ", ".join(c["domain"] for c in out.get("candidates", [])) or out.get("error", "")
        mark = "ok  " if row["ok"] else ("WRONG" if row["wrong_company"] else "MISS")
        print(f"{row['id']} {row['company']:<22} {out['status']:<11} {got:<50} {mark}")

    summary = {
        "cases": len(rows),
        "accuracy": round(sum(r["ok"] for r in rows) / len(rows), 3) if rows else None,
        "wrong_company": [r["id"] for r in rows if r["wrong_company"]],
        "asked": sum(1 for r in rows if r["outcome"]["status"] == "ambiguous"),
    }
    Path(args.output).write_text(json.dumps({"summary": summary, "rows": rows}, indent=2) + "\n")
    print("\n" + json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
