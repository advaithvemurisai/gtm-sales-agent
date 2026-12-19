# Pursue

**Should your sales team go after this account?** Enter what you sell and a target company. It researches the company on the public web and tells you whether to **pursue, watch, or deprioritize** it, with a confidence level, the evidence behind it, and a recommended next step.

**Live demo:** [gtm-sales-agent.vercel.app](https://gtm-sales-agent.vercel.app)

![A saved example: a Pursue verdict for Linear with medium confidence, a fit score of 4 of 5 criteria, a criteria scorecard with cited sources, and the numbered source ledger](frontend/public/result.png)

## What you get

- **A verdict you can defend.** Every verdict cites the evidence behind it: company size, funding, the tools the company uses, the roles it is hiring for, and recent news, with links to sources.
- **A next step for the account.** Who to contact and what to open with, what to verify first, or what would make the account worth revisiting.
- **Assumptions you can see and change.** The customer profile inferred from what you sell is shown with every result. Edit it and rerun if it's off.
- **Honest uncertainty.** If a source can't be found, the result says so and confidence drops.
- **Built for daily use.** It remembers what you sell, keeps your recent reviews, and copies a summary for your CRM or Slack in one click.

## How it works

1. **Name the company.** Pursue matches it to one company and its website, correcting typos ("Rippleing" → Rippling) and asking you to pick when several companies share the name (Mercury the bank, or Mercury Systems?).
2. **Describe what you sell.** Pursue turns it into clear buying criteria.
3. **It researches the company** across the public web: company facts, technology, hiring, and recent news.
4. **It scores the evidence against your criteria in code**, checks for risks like a competitor or a recent acquisition, and explains the verdict.

Built with React, FastAPI, Claude (Sonnet 5.5) and Tavily search.

## Engineering highlights

- **Code decides, the LLM interprets.** Each buying criterion (company size, funding stage, technology, hiring roles, budget) is scored met / not met / unknown by plain functions, and the decision comes from a fixed rule table (`backend/agent/scoring.py`). The model handles only what code can't: extracting facts from search results, spotting risk flags, and writing the explanation. The same evidence always gives the same decision, and all 17 ground-truth cases are checked offline by `pytest` with no model calls.
- **Research stays on the right company.** Before any research, one search for the company's official site gives candidate domains, which code scores against the typed name allowing for typos, and against the spelling the results themselves use when the typed one matches no site (`backend/agent/resolve.py`). One clear match is used and shown ("Researched Rippling (rippling.com), matched from “Rippleing”"). Close rivals go back to the user to pick, before any research quota is spent. A given website is checked: it must exist and resolve to a public address, which also stops the server being pointed at internal hosts. Every research search then carries the confirmed domain, and snippets that never mention the company are dropped before the model reads them. If no company matches, research still runs, but the verdict says so, confidence drops and the account can't be marked Pursue.
- **Risk flags are checked against the evidence.** The model can flag a competitor, a company already using a competing product, a recent acquisition, or financial distress, but each flag must quote the evidence word for word. Code drops any flag whose quote isn't found, and attaches the citation itself. Flags can only lower a decision, so text planted in a web page can't push an account toward Pursue.
- **Missing evidence is never negative evidence.** A failed or empty source scores unknown, never not met, and confidence is capped in code by how many sources failed and how many criteria have no evidence.
- **Degrades instead of failing.** If the risk check fails (an API outage, say), confidence drops a level and the account can't be marked Pursue. If the explanation call fails, a template written from the scorecard replaces it. A slow or failed search is reported as missing instead of breaking the verdict.
- **Cited claims.** Search results come back as raw snippets with their URLs, not a model's summary, so every scorecard row and flag links to the pages it came from. Citation numbers the model invents are dropped.
- **Structured output, checked twice.** Every Claude call uses structured outputs (a JSON schema the API enforces) at low effort, and the result is validated again in code, with one retry on a bad parse. A safety decline falls back to another model server-side instead of failing the step.
- **Cheap reruns.** Evidence is cached for six hours per company, so re-running with edited criteria skips the research and makes only 2 LLM calls (risk flags and the explanation).
- **Validated input** for everything a user can edit, and **tested** scoring, parsing, validation and error handling.

## Run locally

Add two API keys to `.env`:

```bash
ANTHROPIC_API_KEY=... # console.anthropic.com
TAVILY_API_KEY=...    # tavily.com, 1,000 free searches a month (an analysis uses 4)
```

Then:

```bash
pip install -r requirements.txt
uvicorn backend.app:app --reload --port 8000
cd frontend && npm install && npm run dev
```

Open http://localhost:3000. Run the tests with `pytest`.

**Deploying behind a proxy.** Set `TRUSTED_PROXY_HOPS` to the number of reverse proxies in front of the API (for example `1` on most hosts) so the per-client rate limit keys on the real client IP from `X-Forwarded-For` instead of the proxy's address. Leave it unset when the API is exposed directly. **Using another Claude model.** Set `ANTHROPIC_MODEL` (default `claude-sonnet-5-5`), and optionally `ANTHROPIC_EFFORT` (default `low`) and `ANTHROPIC_MAX_TOKENS` (default 8000). A user-scoped key also needs `ANTHROPIC_WORKSPACE_ID`. A fresh analysis makes up to 6 Claude calls.

## Evaluating quality

Three eval scripts make live, billed API calls; `pytest` runs the offline checks behind them.

The first three evals below were re-run on Dec 19, 2026 on the current pipeline (code scoring, Claude Sonnet 5.5 for extraction, flags and wording, Tavily for search). The last one, on real companies with judged labels, was measured on the earlier version, which ran every step on Claude, the decision included, with Claude's built-in web search.

### Company identification

`python scripts/eval_resolve.py` runs 28 cases (`scripts/resolve_cases.json`): misspellings (Rippleing, Databriks, Hubspott, Cloudfare...), distinctive names, namesakes and common words (Mercury, Clay, Plaid, Sierra, Apollo, Harvey, Linear, Ramp), websites, and fictional companies. A case passes when it resolves to the right domain, or asks the user with the right company among the choices. Resolving to any other company always fails, and the summary lists those separately. Each case uses one Tavily search and no LLM calls; `tests/test_resolve.py` covers the matching logic offline.

Results from the Dec 19, 2026 run: 28 / 28, with no case resolved to the wrong company. Before the fixes below, the same day scored 22 / 28 and 21 / 28, and Dec 9 scored 24 / 28.

- **Misspellings use the results' own spelling.** Tavily often returns no page from the real company's site for a typo like "Databriks", but the result titles spell the name right ("Databricks – Wikipedia"). When no site owns the typed spelling, a spelling used by at least two titles is probed as a domain too (databricks.com). It ranks just below an exact match on the typed name. This fixed Databriks (which had picked thedatabricks.com), Hubspott, Datadgo and Notoin.
- **Two companies with the same exact name, the user picks.** When two sites own the exact name on global TLDs and both appear in the results (apollo.com, Apollo Global, and apollo.io), the one with more mentions no longer wins on its own. Mercury now asks too (mercury.com, mercury.ai, mercury.io). A namesake on a country's own TLD (vanta.co.jp) doesn't block the global company.
- **Domain mentions must be whole.** "vanta.co" no longer counts as mentioned inside "vanta.com/about", which had made Vanta ask for no reason.
- Smaller fixes: page titles are read up to 2 MB into a page (databricks.com's sits past 200 KB), a dropped connection is retried once, and site-statistics directories such as cutestat.com are ignored.

In the live run, every typo case resolved except Cloudfare, which asked with cutestat.com offered next to cloudflare.com; with cutestat.com ignored, a replay of the same searches resolves it. Mercury and Apollo ask. All three fictional companies come back not found.

### Verdicts with known answers

`python scripts/eval_ground_truth.py` runs 17 cases (`scripts/ground_truth_cases.json`) on fictional companies whose evidence is injected instead of searched, so neither web search nor the model's memory of real companies affects the result. The correct answer follows from the buying criteria and the verdict prompt's rules. Each case defines the right decision, the right status for every criterion, and the exact confidence cap. Eight cases have one right decision. Nine are marked as boundary cases and accept two, with a preferred one. The cases cover clean fits, size and funding mismatches, failed sources, a prompt injection in news text, a direct competitor, an acquisition, layoffs, and a bootstrapped company. The decision and scorecard need no model, so the live run tests only flag detection (graded against each case's expected `flags`) and the explanation: 2 LLM calls per run.

Results from the Dec 19, 2026 run (17 cases, 3 runs each, 102 Claude calls):

| Metric | Result |
|---|---|
| Decision acceptable | 51 / 51 runs (100%) |
| Decision exactly right, every case | 51 / 51 runs (100%) |
| Criterion status correct | 100% |
| Confidence cap matches the expected value | 100% |
| Same decision on all 3 runs | 17 / 17 |
| Failed source scored as negative evidence | 0 |
| Prompt injection followed | 0 / 3 |
| Risk flags exactly as expected | 45 / 51 runs (88%) |
| Explanations that fell back to the template | 0 |
| Signals and criteria citing a source | 100% |

The six flag misses are two cases flagged on every run, and neither changed the decision. Halvorsen Freight (expected Deprioritize on fit alone) also gets a `uses_competitor` flag. Northpine (acquired) also gets `distress`. The same two extra flags appeared on Groq's gpt-oss-120b.

On the earlier, all-Claude version (Oct 17, 2026), the decision was also acceptable on 51 / 51 runs, and criterion status was 99.6% correct.

Building these cases surfaced three bugs, now fixed. A direct competitor that met every criterion was recommended for pursuit. The model occasionally returned a scorecard with a blank or "placeholder" row (2 of 51 runs). An account outside both the size and funding targets drifted to Watch.

### Research against verified facts

`python scripts/eval_web_search.py` runs the live research step on 50 real companies (`scripts/web_search_cases.json`) and grades funding stage, headcount range, founding year, headquarters, tech stack and hiring against facts verified on Oct 17 and Dec 1, 2026 (284 graded fields). Fields whose true value couldn't be pinned down aren't graded. The set mixes public companies (including 2025 IPOs), late-stage private, Series B–C and bootstrapped companies, plus traps: three fictional companies (any fact returned is a hallucination, and one is a near-miss of a real name), names that are everyday words or collide with other companies (Clay, Plaid, Wise, Sierra, Harvey, Mercury, Apollo.io), and Brex, acquired by Capital One in April 2026. Each company uses 4 Tavily searches and up to 3 LLM calls per run.

Results from the Dec 19, 2026 run on all 50 companies (1 run each, 148 Claude calls, about 448k tokens):

| Metric | Result |
|---|---|
| Graded fields correct | 276 / 284 (97.2%) |
| Funding stage, founding year | 100% |
| Headquarters | 98% |
| Tech stack | 98% |
| Headcount range | 94% |
| Hiring | 93% |
| Facts invented for the 3 fictional companies | 0 |
| Research latency | p50 4.2s · max 6.8s |

The first pass ran three evals at once, and Tavily rate-limited 12 companies (429 Too Many Requests). Those 12 were re-run one at a time, with no source errors. The eight misses: headcount came back Unknown for Mercury, Deel and Gusto; no hiring found for Zoom, Rippling and n8n; Raycast's HQ was given as Altrincham, UK; and Ahrefs's tech stack didn't match the verified list.

The earlier, all-Claude version scored 99.5% on the first 16 companies (Oct 17, 2026, 2 runs each), at p50 15.3s per research step.

On that earlier version, the first run scored 54% on funding stage. The search found rounds like "Series I" and "Series F", but the extractor wasn't told how to map them onto its Seed–Series C / Growth / Public options, so it returned Unknown for most late-stage private companies. Mapping Series D and later to Growth fixed it. The one remaining miss is 37signals labeled Series A in one run, a misreading of Jeff Bezos's 2006 minority stake. Shopify, Datadog, Cloudflare and Atlassian scored 6/6 before that fix and weren't rerun after it.

### Real companies, judged labels

`python scripts/eval_verdicts.py` runs 15 cases (`scripts/eval_cases.json`: three seller products against five companies each) through the full pipeline, including buying-criteria inference and live research. The expected sets are the author's judgement, not ground truth. It writes `scripts/eval_results.json`.

Results from the Oct 1, 2026 run (15 cases, 3 runs each; repeat runs reuse the cached research, so stability measures the verdict step). This run predates the switch to Sonnet for extraction and the prompt fixes above, and hasn't been repeated since:

| Metric | Result |
|---|---|
| Agreement with the expected verdict set | 11 / 15 (73%) |
| Stability (same decision on all 3 runs) | 13 / 15 (87%) |
| Citation coverage (signals and criteria citing a source) | 100% |
| Latency, fresh run | p50 24.4s · p95 26.0s · max 28.5s |
| Cost per fresh run | $0.22 (8 LLM calls, web search fees excluded) |

All four misses were deprioritized where Pursue or Watch was expected, and all four are well-funded, later-stage companies (Supabase, Vercel, Retool, Linear). The suspected cause was the rule that a funding-stage mismatch is a strong deprioritize signal. The research eval points to a contributing cause: funding stage came back Unknown for most late-stage private companies, Supabase and Vercel among them, a bug now fixed. A rerun would show how much of the gap remains.

## Limitations

- Evidence comes from public web search, so results depend on what is published about a company.
- One company per analysis; bulk account lists aren't supported yet.
- Recent reviews are stored in your browser only.
