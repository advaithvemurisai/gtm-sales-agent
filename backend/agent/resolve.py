"""Identify which company the user means before any research runs.

Names collide ("Mercury" the fintech vs Mercury Systems) and get misspelled ("Rippleing"), and research on the
wrong company produces a confident verdict about someone else. This step pins the input to one company and
its domain:

- With a website, the domain is checked (it must exist and load) and becomes the identity.
- Without one, two searches for the official site and probes of the name as a domain (name.com, name.ai,
  ...) yield candidate domains, which code scores by how closely they match the typed name, allowing for
  typos. When nothing matches the typed spelling exactly, the spelling the search results themselves use
  ("Databricks" for "Databriks") is probed as a domain too. One clear match is used; several close matches are
  returned to the user to choose from; no match leaves the identity unconfirmed (research still runs, so a
  fictional company finds nothing, but the verdict is marked unconfirmed).
"""
import difflib
import html
import ipaddress
import logging
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urljoin, urlparse

import httpx

from backend.domains import domain_label, domain_of, registrable_domain
from backend.llm import tavily_search

logger = logging.getLogger("gtm_agent.resolve")

MATCH_SCORE = 0.8  # a candidate below this isn't the company the user typed
RIVAL_MARGIN = 0.06  # candidates this close to the best one make the input ambiguous
MAX_CANDIDATES = 3
DOMINANT_MENTIONS = 2  # search results naming a domain before it can win over equally close namesakes
FETCH_TIMEOUT_SECONDS = 8
PROBE_TIMEOUT_SECONDS = 5
_PROBE_TLDS = ("com", "ai", "io", "app", "co", "so")
# TLDs companies use worldwide. A same-name site on a country's own TLD (vanta.co.jp) is a regional namesake,
# not a rival to the global company the results point to; one on these (apollo.io vs apollo.com) is.
_GLOBAL_TLDS = {*_PROBE_TLDS, "net", "org", "dev", "tech", "xyz", "inc", "us"}
SPELLING_MIN_TITLES = 2  # search-result titles that must use a near spelling before it is probed
SPELLING_PENALTY = 0.05  # a match on the results' spelling ranks just below one on the typed spelling
# Page titles of parked, for-sale, blocked or broken sites; a probed domain showing one isn't a company.
_DEAD_SITE_MARKERS = (
    "for sale", "buy this domain", "domain is", "parked", "something went wrong", "access denied", "just a moment",
    "attention required", "phished", "ssl handshake", "not found", "403", "404", "coming soon",
    "under construction", "index of", "account suspended", "default web page", "welcome to nginx",
)
_MAX_REDIRECTS = 3
_TITLE_SEARCH_CHARS = 2_000_000

# Sites that describe companies rather than being one; they are never a company's own domain.
_DIRECTORY_DOMAINS = {
    "wikipedia.org", "linkedin.com", "crunchbase.com", "bloomberg.com", "techcrunch.com", "forbes.com",
    "glassdoor.com", "pitchbook.com", "tracxn.com", "x.com", "twitter.com", "facebook.com", "instagram.com",
    "youtube.com", "github.com", "reddit.com", "medium.com", "g2.com", "capterra.com", "zoominfo.com",
    "cbinsights.com", "indeed.com", "builtin.com", "wellfound.com", "producthunt.com", "apple.com",
    "play.google.com", "google.com", "yahoo.com", "reuters.com", "cnbc.com", "wsj.com", "nytimes.com",
    "sec.gov", "craft.co", "owler.com", "dnb.com", "rocketreach.co", "trustpilot.com", "tavily.com",
    "cutestat.com", "siterate.org", "webcatalog.io",
}
_QUERY_SUFFIXES = ("homepage", "official site")
_NAME_FILLER = {"inc", "llc", "ltd", "limited", "corp", "corporation", "co", "company", "the", "gmbh", "plc", "sa", "ag"}


class CompanyChoiceNeeded(Exception):
    """Several companies match the typed name; the user has to pick one."""

    def __init__(self, name: str, candidates: list[dict]):
        super().__init__(f"Several companies match {name!r}")
        self.name, self.candidates = name, candidates


class WebsiteUnreachable(Exception):
    """The website the user gave doesn't exist or isn't a public address."""


def _words(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", (text or "").lower())
    return [w for w in words if w not in _NAME_FILLER] or words


def similarity(typed: str, candidate: str) -> float:
    """How closely a candidate name matches what the user typed (1.0 = same name, ~0.9 = one typo).

    The typed name appearing as whole words of a longer name ("Mercury" in "Mercury Systems") scores 0.95, so
    namesakes count as rivals; appearing inside a longer word ("toast" in "toasttab") scores 0.9.
    """
    typed_words, cand_words = _words(typed), _words(candidate)
    a, b = "".join(typed_words), "".join(cand_words)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    score = max(difflib.SequenceMatcher(None, a, b).ratio(), 1 - _typo_distance(a, b) / max(len(a), len(b)))
    if len(a) >= 3 and all(word in cand_words for word in typed_words):
        score = max(score, 0.95)
    # The candidate may add a little ("datadog" -> "datadoghq") or drop a suffix ("linearapp" -> "linear"), but
    # dropping a whole word of the name ("Lumetric Fieldworks" -> "lumetric") is a different company.
    elif len(a) >= 4 and (a in b or (b in a and len(a) - len(b) <= 3)):
        score = max(score, 0.9)
    return round(score, 3)


def _typo_distance(a: str, b: str) -> float:
    """Edit distance where swapping two adjacent letters ("notoin" for "notion") costs half an edit: it is the
    most common typo, and plain edit distance or difflib rate it worse than dropping a letter ("notin")."""
    rows = [[float(j) for j in range(len(b) + 1)]]
    for i in range(1, len(a) + 1):
        row = [float(i)] + [0.0] * len(b)
        for j in range(1, len(b) + 1):
            row[j] = min(rows[i - 1][j] + 1, row[j - 1] + 1, rows[i - 1][j - 1] + (a[i - 1] != b[j - 1]))
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                row[j] = min(row[j], rows[i - 2][j - 2] + 0.5)
        rows.append(row)
    return rows[-1][-1]


def _title_name(title: str) -> str:
    """The company-name part of a page title: "Rippling: HR, IT & Finance" -> "Rippling"."""
    head = re.split(r"\s+[|\-–—·:]\s+|:\s+|\s+\|\s*", (title or "").strip(), maxsplit=1)[0].strip()
    return head if 0 < len(head.split()) <= 4 else ""


def _mentions(domain: str, results: list[dict]) -> int:
    """How many search results are on the domain or name it: the famous namesake is the one results point to.

    The domain has to appear whole: "vanta.co" inside "vanta.com/about" or "vanta.co.jp" isn't a mention.
    """
    named = re.compile(rf"(?<![a-z0-9.-]){re.escape(domain)}(?![a-z0-9-]|\.[a-z0-9])")
    return sum(
        1 for r in results
        if domain_of(r.get("url")) == domain or named.search(f"{r.get('title') or ''} {r.get('content') or ''}".lower())
    )


def _is_global(domain: str) -> bool:
    return domain.rsplit(".", 1)[-1] in _GLOBAL_TLDS and domain.count(".") == 1


def spellings_in_results(typed: str, results: list[dict]) -> list[str]:
    """Near spellings of the typed name that search-result titles use, most common first ("Databriks" ->
    ["databricks"]). Search engines correct typos, so the titles usually carry the real name even when no
    result is the company's own site; directory and encyclopedia titles count here. The typed spelling itself
    is left out."""
    size = len(_words(typed))
    typed_key = "".join(_words(typed))
    counts: dict[str, int] = {}
    for result in results:
        words = _words(result.get("title") or "")
        found = {"".join(words[i:i + size]) for i in range(len(words) - size + 1)}
        for key in found:
            if key != typed_key and similarity(typed_key, key) >= MATCH_SCORE:
                counts[key] = counts.get(key, 0) + 1
    ranked = sorted(counts, key=lambda key: (-counts[key], -similarity(typed_key, key)))
    return [key for key in ranked if counts[key] >= SPELLING_MIN_TITLES]


def _candidates(typed: str, results: list[dict], probes: list[dict] = (), spelling: str | None = None) -> list[dict]:
    """One scored candidate per company domain, best first.

    Candidates come from search results and from probed domains (typed-name.com/.ai/...; see probe_domains).
    A domain that redirects (klavyio.com -> klaviyo.com) counts as where it lands. With a spelling taken from
    the results (see spellings_in_results), a name is scored against it as well, just below the typed name.
    """
    def score(name: str) -> float:
        typed_score = similarity(typed, name)
        if not spelling:
            return typed_score
        return max(typed_score, round(similarity(spelling, name) - SPELLING_PENALTY, 3))

    redirects = {p["probed"]: p["domain"] for p in probes}
    by_domain: dict[str, dict] = {}

    titles: dict[str, list[tuple[bool, str]]] = {}  # (is the homepage, title) per domain, for descriptions

    def add(domain: str, title: str, score: float, rank: int, homepage: bool = False) -> None:
        label = domain_label(domain)
        title_name = _title_name(title)
        name = title_name if title_name and similarity(title_name, label) >= 0.6 else label.capitalize()
        if title.strip():
            titles.setdefault(domain, []).append((homepage, title))
        current = by_domain.get(domain)
        if current is None or score > current["score"]:
            by_domain[domain] = {"name": name, "domain": domain, "score": score,
                                 "rank": rank if current is None else min(rank, current["rank"])}

    for rank, result in enumerate(results):
        domain = domain_of(result.get("url"))
        if not domain or domain in _DIRECTORY_DOMAINS:
            continue
        if redirects.get(domain, domain) != domain:
            continue  # a page on a domain that redirects elsewhere; its probe stands for where it lands
        label = domain_label(domain)
        title_name = _title_name(result.get("title") or "")
        # Profile and directory sites title deep pages with the company's name ("Datadog" on
        # officialpedia.com/directory/datadog), so a title only counts on a site's homepage (Mercury Systems at
        # mrcy.com) or when the domain itself names the same thing. A domain that doesn't spell the name is
        # never an exact match, so it can't outrank one that does.
        is_homepage = urlparse(result.get("url") or "").path.strip("/") == ""
        title_score = score(title_name) if title_name and (is_homepage or similarity(title_name, label) >= MATCH_SCORE) else 0
        if similarity(typed, label) < 1.0:
            title_score = min(title_score, 0.95)
        add(domain, result.get("title") or "", max(score(label), title_score), rank, homepage=is_homepage)

    for probe in probes:
        if probe["domain"] not in _DIRECTORY_DOMAINS:
            add(probe["domain"], probe["title"], score(domain_label(probe["domain"])), len(results) + probe["order"],
                homepage=True)

    for candidate in by_domain.values():
        ordered = sorted(titles.get(candidate["domain"], []), key=lambda item: not item[0])  # homepages first
        candidate["description"] = _description([title for _, title in ordered], candidate["name"], candidate["domain"])
        candidate["mentions"] = _mentions(candidate["domain"], results)
        candidate["exact"] = similarity(typed, domain_label(candidate["domain"])) == 1.0
    return sorted(by_domain.values(), key=lambda c: (-c["score"], not c["exact"], -c["mentions"], c["rank"]))


def choose(typed: str, results: list[dict], probes: list[dict] = (), spelling: str | None = None) -> dict:
    """Decide from search results and probed domains: {"status": "resolved" | "ambiguous" | "not_found", ...}.

    One clear best match resolves. When several match about as well, the one the search results point to far
    more often (at least DOMINANT_MENTIONS, and twice any rival) is the company people mean; otherwise the
    user picks. Popularity never settles a clash between two sites that both own the exact name on a global
    TLD and both appear in the results (apollo.com, Apollo Global, vs apollo.io): those are two real
    companies, and the user picks.
    """
    strong = [c for c in _candidates(typed, results, probes, spelling) if c["score"] >= MATCH_SCORE]
    if not strong:
        return {"status": "not_found", "candidates": []}
    close = [c for c in strong if c["score"] >= strong[0]["score"] - RIVAL_MARGIN]
    if len(close) == 1:
        return {"status": "resolved", "company": _public(close[0])}
    leader = max(close, key=lambda c: c["mentions"])
    same_name_rival = leader["exact"] and any(
        c["exact"] and c["mentions"] and _is_global(c["domain"]) for c in close if c is not leader
    )
    if (not same_name_rival and leader["mentions"] >= DOMINANT_MENTIONS
            and all(leader["mentions"] >= 2 * c["mentions"] for c in close if c is not leader)):
        return {"status": "resolved", "company": _public(leader)}
    return {"status": "ambiguous", "candidates": [
        {**_public(c), "description": c["description"]} for c in strong[:MAX_CANDIDATES]
    ]}


def _public(candidate: dict) -> dict:
    return {"name": candidate["name"], "domain": candidate["domain"]}


_GENERIC_TITLE_PARTS = {"home", "homepage", "home page", "welcome", "official site", "official website", "404",
                        "not found", "page not found"}


def _description(titles: list[str], name: str, domain: str) -> str:
    """A one-line hint of what a company does, from its page titles, for telling same-name companies apart in
    the pick-list ("Apollo Global Management", "The AI GTM System for Go-to-Market Teams").

    Title parts that only repeat the company's name or domain, or say "Home", are dropped; the first title with
    anything left wins. Empty when no title says more than the name.
    """
    own = {"".join(_words(name)), domain_label(domain), "".join(_words(domain))}
    for title in titles:
        parts = re.split(r"\s+[|\-–—·:]\s+|\s*\|\s*|:\s+", re.sub(r"\s+", " ", html.unescape(title)).strip())
        kept = [part.strip() for part in parts
                if part.strip() and "".join(_words(part)) not in own and part.strip().lower() not in _GENERIC_TITLE_PARTS]
        if kept:
            text = " · ".join(kept)
            return text if len(text) <= 80 else text[:79].rsplit(" ", 1)[0] + "…"
    return ""


def _assert_public_host(host: str) -> None:
    """Refuse hosts that resolve to private, loopback or link-local addresses (no fetching internal services)."""
    try:
        addresses = {info[4][0] for info in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)}
    except socket.gaierror as error:
        raise WebsiteUnreachable(f"{host} doesn't exist") from error
    for address in addresses:
        ip = ipaddress.ip_address(address.split("%")[0])
        if not ip.is_global:
            raise WebsiteUnreachable(f"{host} isn't a public website")


def _get(url: str, timeout: float) -> httpx.Response:
    """GET without following redirects; a dropped connection is retried once, since a blip shouldn't make a real
    website read as unreachable."""
    headers = {"User-Agent": "Mozilla/5.0 (compatible; research-bot)"}
    try:
        return httpx.get(url, timeout=timeout, follow_redirects=False, headers=headers)
    except (httpx.ConnectError, httpx.ReadError, httpx.RemoteProtocolError):
        return httpx.get(url, timeout=timeout, follow_redirects=False, headers=headers)


def check_website(domain: str, timeout: float = FETCH_TIMEOUT_SECONDS) -> dict:
    """Confirm a domain exists and is public; return its final domain (after redirects) and page title.

    A site that blocks bots (403) or times out still counts as existing: only a domain that doesn't resolve,
    or resolves to a private address, is rejected.
    """
    url = f"https://{domain}"
    for _ in range(_MAX_REDIRECTS + 1):
        host = urlparse(url).hostname or ""
        _assert_public_host(host)
        try:
            response = _get(url, timeout)
        except httpx.TimeoutException:
            return {"domain": registrable_domain(host), "title": ""}
        except httpx.HTTPError as error:
            raise WebsiteUnreachable(f"{domain} didn't respond") from error
        if response.is_redirect and response.headers.get("location"):
            url = urljoin(url, response.headers["location"])
            continue
        # Some homepages inline a lot of script before the title (databricks.com's sits past 200 KB).
        match = re.search(r"<title[^>]*>(.*?)</title>", response.text[:_TITLE_SEARCH_CHARS], re.I | re.S)
        return {"domain": registrable_domain(host), "title": re.sub(r"\s+", " ", match.group(1)).strip() if match else ""}
    return {"domain": registrable_domain(urlparse(url).hostname or domain), "title": ""}


def _is_live_site(title: str, host: str) -> bool:
    """A probed site counts only if it shows a real page: not blank, parked, for sale, blocked or erroring."""
    lowered = title.lower().strip()
    return bool(lowered) and lowered != host and not any(marker in lowered for marker in _DEAD_SITE_MARKERS)


def probe_domains(typed: str) -> list[dict]:
    """Try the typed name as a domain on common company TLDs (harvey -> harvey.ai, linear -> linear.app).

    Search often misses a company whose name is a common word, and a misspelled domain usually redirects to
    the real company (cloudfare.com -> cloudflare.com). Returns live sites as {"probed", "domain", "title",
    "order"}; a redirect to an unrelated name (linear.com -> analog.com) is dropped. Costs no search quota.
    """
    label = "".join(_words(typed))
    if not re.fullmatch(r"[a-z0-9]{2,30}", label):
        return []

    def probe(order_tld: tuple[int, str]) -> dict | None:
        order, tld = order_tld
        probed = f"{label}.{tld}"
        try:
            site = check_website(probed, timeout=PROBE_TIMEOUT_SECONDS)
        except (WebsiteUnreachable, httpx.HTTPError, OSError, ValueError):
            return None
        if not _is_live_site(site["title"], site["domain"]) or similarity(typed, domain_label(site["domain"])) < MATCH_SCORE:
            return None
        return {"probed": probed, "domain": site["domain"], "title": site["title"], "order": order}

    with ThreadPoolExecutor(max_workers=len(_PROBE_TLDS)) as pool:
        return [found for found in pool.map(probe, enumerate(_PROBE_TLDS)) if found]


def search_official_sites(typed: str) -> list[dict]:
    """Results from two searches that surface a company's own site, interleaved by rank and deduplicated.

    "X company official website" returns mostly profile directories; "X homepage" and "X official site" return
    the company's own domain far more often, and each finds sites the other misses.
    """
    runs = [tavily_search(f"{typed} {suffix}", logger, "resolve.company") for suffix in _QUERY_SUFFIXES]
    merged, seen = [], set()
    for rank in range(max((len(run) for run in runs), default=0)):
        for run in runs:
            if rank < len(run) and run[rank]["url"] not in seen:
                seen.add(run[rank]["url"])
                merged.append(run[rank])
    return merged


def resolve_company(name: str, website: str | None) -> dict:
    """Return the identity research should use: {"name", "domain", "match", "typed"}.

    match is "website" (the user's site, checked), "exact" (search found it under the typed name),
    "corrected" (found under a near-miss spelling), or "unconfirmed" (no matching company; domain is None).
    Raises CompanyChoiceNeeded when several companies match, WebsiteUnreachable for a bad website.
    """
    typed = " ".join(name.split())
    if website:
        domain = domain_of(website)
        if not domain or "." not in domain:
            raise WebsiteUnreachable(f"{website} isn't a website address")
        site = check_website(domain)
        title_name = _title_name(site["title"])
        display = title_name if title_name and similarity(typed, title_name) >= MATCH_SCORE else typed
        return {"name": display, "domain": site["domain"], "match": "website", "typed": typed}

    with ThreadPoolExecutor(max_workers=1) as pool:
        probing = pool.submit(probe_domains, typed)
        results = search_official_sites(typed)
        probes = probing.result()
    decision = choose(typed, results, probes)
    exact_hit = decision["status"] == "resolved" and domain_label(decision["company"]["domain"]) == "".join(_words(typed))
    spellings = [] if exact_hit else spellings_in_results(typed, results)
    if spellings:
        # No site owns the typed spelling; probe the one the results use (databricks.com for "Databriks").
        decision = choose(typed, results, probes + probe_domains(spellings[0]), spelling=spellings[0])
    if decision["status"] == "ambiguous":
        raise CompanyChoiceNeeded(typed, decision["candidates"])
    if decision["status"] == "not_found":
        return {"name": typed, "domain": None, "match": "unconfirmed", "typed": typed}
    company = decision["company"]
    exact = "".join(_words(company["name"])) == "".join(_words(typed)) or domain_label(company["domain"]) == "".join(_words(typed))
    return {**company, "match": "exact" if exact else "corrected", "typed": typed}
