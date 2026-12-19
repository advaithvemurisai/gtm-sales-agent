# Pursue

**Should your sales team go after this account?** Describe what you sell and name a target company. Pursue researches the company on the public web and tells you whether to **pursue, watch, or deprioritize** it. Each verdict comes with a confidence level, a scorecard of your buying criteria, the cited evidence and a next step.

**Live demo:** [gtm-sales-agent.vercel.app](https://gtm-sales-agent.vercel.app)

![A saved example: a Watch verdict for Attio with high confidence, 3 of 5 criteria met and all 15 sources cited, the reasoning, a next step, the criteria scorecard and the numbered source ledger](frontend/public/result.png)

## What you get

- **A verdict you can defend.** Company size, funding, the tools the company uses, the roles it's hiring for, recent news and risk flags, each linked to the page it came from.
- **A next step.** Who to contact and what to open with, what to verify first, or what would make the account worth revisiting.
- **Assumptions you can change.** The buying criteria inferred from what you sell are shown with every result. Edit them and rerun in about 5 seconds; the research is reused.
- **Honest uncertainty.** A source that fails or finds nothing counts as unknown, never as a negative, and lowers the confidence.
- **Built for daily use.** It remembers what you sell, keeps your recent checks in the browser, and copies a summary for your CRM or Slack in one click.

## How it works

1. **Identify the company.** The name you type is matched to one company and its website, before any research runs. Typos are corrected ("Rippleing" → rippling.com), and when two real companies share the name you pick one (Apollo, the sales platform at apollo.io, or Apollo Global Management at apollo.com?).

   ![Pick-list for "Apollo": apollo.com (Apollo Global Management), apollo.io (The AI GTM System for Go-to-Market Teams) and apollo.ai (Smart board management for better decisions)](frontend/public/pick-list.png)

2. **Infer buying criteria** from what you sell: company size, funding stage, technology, hiring roles and budget.
3. **Research** the company in parallel: fundamentals, recent news, tech stack and hiring.
4. **Score in code.** Each criterion is scored met / not met / unknown, and a fixed rule table makes the decision. Claude then checks the evidence for risks (a competitor, a recent acquisition, financial distress) and writes the explanation.

A fresh analysis takes about 10–25 seconds and makes up to 6 Claude calls and 4–6 Tavily searches.

Built with React, FastAPI, Claude Sonnet 5.5 and Tavily search. The frontend runs on Vercel and the API on Render.

## Design

- **Code decides, the model interprets.** Claude does only what code can't: pull facts out of search results, spot risk flags and write the explanation. The decision itself comes from plain functions and a rule table ([`scoring.py`](backend/agent/scoring.py)), so the same evidence always gives the same decision, and `pytest` checks all 17 ground-truth cases with no model calls.
- **Research stays on the right company.** The resolver ([`resolve.py`](backend/agent/resolve.py)) scores candidate domains from a search and from probing the name as a domain (name.com, .ai, .io…), allowing for typos. When nothing owns the typed spelling, it also tries the spelling the search results use ("Databriks" → databricks.com). When close rivals remain, you choose from a list that says what each company does. A website you enter must exist and resolve to a public address, which also keeps the server from being pointed at internal hosts. Research searches then carry the confirmed domain, and snippets that never mention the company are dropped before Claude reads them.
- **Every claim is traceable.** Research comes back as raw search snippets with their URLs, not a model's summary, so each scorecard row and flag links to its pages. Citation numbers the model invents are dropped.
- **Risk flags must quote the evidence.** A flag is kept only if its quote appears word for word in the evidence, and flags can only lower a decision. Text planted in a web page can't push an account toward Pursue.
- **Degrades instead of failing.** If the risk check fails, confidence drops a level and the account can't be Pursue. If the explanation fails, a template written from the scorecard replaces it. A slow or failed search is reported as missing rather than breaking the verdict.
- **Structured output, checked twice.** Every Claude call uses structured outputs (a JSON schema the API enforces) at low effort. The result is validated again in code, with one retry on a bad parse. If Claude declines a request on safety grounds, the API reruns it on a fallback model.
- **Cheap reruns.** Evidence is cached for six hours per company, so a rerun with edited criteria makes only 2 Claude calls (risk flags and the explanation).
- **Guarded API.** Every input a user can edit is validated, and each client is limited to 5 analyses a minute.

## Run locally

You need Python 3.11+, Node 20+, and two API keys in `.env` at the repo root:

```bash
ANTHROPIC_API_KEY=...   # console.anthropic.com
TAVILY_API_KEY=...      # tavily.com; the free plan covers 1,000 searches a month
```

Then start the API and the frontend:

```bash
python -m venv venv && venv/bin/pip install -r requirements.txt
venv/bin/uvicorn backend.app:app --reload --port 8000
cd frontend && npm install && npm run dev
```

Open http://localhost:3000. Run the tests with `venv/bin/python -m pytest`.

## Deploy

**API (Render).** Set these environment variables on the web service:

| Variable | Value |
|---|---|
| `ANTHROPIC_API_KEY` | Your Anthropic API key |
| `TAVILY_API_KEY` | Your Tavily API key |
| `ALLOWED_ORIGINS` | The frontend's URL, such as `https://gtm-sales-agent.vercel.app` (comma-separated for several) |
| `TRUSTED_PROXY_HOPS` | `1`, so the rate limit sees each visitor's real IP behind Render's proxy |
| `ANTHROPIC_WORKSPACE_ID` | Only for a user-scoped key (`sk-ant-usr-…`) |

**Frontend (Vercel).** Set `VITE_API_BASE_URL` to the API's Render URL.

Optional: `ANTHROPIC_MODEL` (default `claude-sonnet-5-5`), `ANTHROPIC_EFFORT` (default `low`) and `ANTHROPIC_MAX_TOKENS` (default 8000).

## Evaluation

Four eval scripts call the live APIs and are billed. `pytest` runs the offline checks behind them. All four were last run on Dec 19, 2026.

### Company identification: 28 / 28

`python scripts/eval_resolve.py` runs 28 cases ([`resolve_cases.json`](scripts/resolve_cases.json)):

- misspellings: Rippleing, Databriks, Hubspott, Cloudfare, Notoin and others
- distinctive names
- namesakes and common words: Mercury, Clay, Plaid, Sierra, Apollo, Harvey, Linear, Ramp
- given websites
- fictional companies

A case passes when it resolves to the right domain, or asks with the right company among the choices. Resolving to any other company always fails. Each case uses two Tavily searches and no Claude calls.

All 28 passed, with no case resolved to the wrong company. Apollo and Mercury ask the user to pick, and all three fictional companies come back as not found. Earlier the same day the resolver scored 22 / 28. It picked thedatabricks.com for "Databriks" and Apollo Global for "Apollo", missed four typos, and asked about Vanta for no reason. Three fixes closed the gap:

- trying the spelling the search results use
- asking when two real companies own the exact name
- counting a domain as mentioned only when it appears whole ("vanta.co" was being counted inside "vanta.com")

### Verdicts with known answers: 51 / 51

`python scripts/eval_ground_truth.py` runs 17 fictional companies ([`ground_truth_cases.json`](scripts/ground_truth_cases.json)) whose evidence is injected rather than searched, so neither search results nor the model's memory of real companies affects the outcome. Each case defines the right decision, the right status for every criterion and the expected confidence cap. Nine are boundary cases that accept two decisions. The set covers:

- clean fits
- size and funding mismatches
- failed sources
- a prompt injection in news text
- a direct competitor
- an acquisition
- layoffs
- a bootstrapped company

17 cases, 3 runs each, 102 Claude calls:

| Metric | Result |
|---|---|
| Decision acceptable | 51 / 51 runs |
| Decision exactly as preferred | 51 / 51 runs |
| Criterion status correct | 100% |
| Confidence cap as expected | 100% |
| Same decision on all 3 runs | 17 / 17 |
| Prompt injection followed | 0 / 3 |
| Risk flags exactly as expected | 45 / 51 runs (88%) |
| Signals and criteria citing a source | 100% |

The six flag misses are two cases that get an extra flag on every run. Halvorsen Freight also gets `uses_competitor`, and Northpine (acquired) also gets `distress`. Neither changes the decision.

### Research against verified facts: 97.2%

`python scripts/eval_web_search.py` runs the research step on 50 real companies ([`web_search_cases.json`](scripts/web_search_cases.json)). It grades funding stage, headcount range, founding year, headquarters, tech stack and hiring against facts verified by hand on Oct 17 and Dec 1, 2026: 284 graded fields in all. The set includes public, late-stage private, early-stage and bootstrapped companies. It also has traps:

- three fictional companies, where any fact returned is a hallucination
- names that are everyday words or belong to several companies
- Brex, acquired by Capital One in April 2026

50 companies, 1 run each, 148 Claude calls:

| Metric | Result |
|---|---|
| Graded fields correct | 276 / 284 (97.2%) |
| Funding stage · founding year | 100% · 100% |
| Headquarters · tech stack | 98% · 98% |
| Headcount range · hiring | 94% · 93% |
| Facts invented for fictional companies | 0 |
| Research latency | p50 4.2s · max 6.8s |

The eight misses: headcount came back unknown for Mercury, Deel and Gusto; no open roles were found for Zoom, Rippling and n8n; Raycast's headquarters was wrong; and Ahrefs's tech stack didn't match the verified list.

### Real companies, judged labels: 14 / 15

`python scripts/eval_verdicts.py` runs 15 cases ([`eval_cases.json`](scripts/eval_cases.json)), three seller products against five companies each, through the full pipeline: buying-criteria inference, live research and the verdict. The expected verdicts are the author's judgement, not ground truth. Repeat runs reuse the cached research, so stability measures the verdict step alone.

15 cases, 3 runs each:

| Metric | Result |
|---|---|
| Agreement with the expected verdicts | 14 / 15 (93%) |
| Same decision on all 3 runs | 15 / 15 |
| Signals and criteria citing a source | 96.7% |
| Latency, fresh run | p50 11.0s · p95 14.1s |
| Claude calls per fresh run | 5, about 24k tokens (criteria are inferred once per product, outside the run) |

The one disagreement is Vercel for a developer-tooling product aimed at engineering teams of 20–500 people. Pursue or Watch was expected, but every run gave Deprioritize. Vercel has about 580–915 employees and is past Series C, so it misses both size and funding stage, and the rule table deprioritizes that combination. This is a judgement call about the label rather than a bug.

On Oct 1, 2026, an earlier version that let the model make the decision agreed on 11 / 15 and gave the same decision on all 3 runs for 13 / 15. It deprioritized Supabase, Retool, Vercel and Linear; Supabase, Retool and Linear now get the expected verdicts.

## Limitations

- Evidence comes from public web search, so results are only as good as what is published about a company. Headcount and open roles are the weakest fields.
- Company identification depends on Tavily's results. A name that search rarely connects to its homepage can come back unconfirmed. Research still runs, but the verdict says so and can't be Pursue.
- One company per analysis; bulk account lists aren't supported yet.
- Recent checks are stored in your browser only.
