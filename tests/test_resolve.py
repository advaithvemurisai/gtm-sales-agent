"""Company identification: typos resolve to the right company, namesakes ask the user, unknown names stay
unconfirmed, and research results that aren't about the company are dropped."""

import socket

import httpx
import pytest

from backend.agent import resolve
from backend.agent.resolve import CompanyChoiceNeeded, WebsiteUnreachable, choose, resolve_company, similarity
from backend.domains import domain_of, mentions_company, registrable_domain


def r(url, title, content=""):
    return {"url": url, "title": title, "content": content}


RIPPLING = [
    r("https://www.rippling.com/", "Rippling: HR, IT & Finance Platform"),
    r("https://en.wikipedia.org/wiki/Rippling", "Rippling - Wikipedia"),
    r("https://www.linkedin.com/company/rippling", "Rippling | LinkedIn"),
]
HUBSPOT = [
    r("https://www.hubspot.com/", "HubSpot | Software & Tools for your Business"),
    r("https://blog.hubspot.com/marketing", "HubSpot Blog | Marketing"),
    r("https://www.hubspot.de/", "HubSpot | Software und Tools"),
    r("https://www.crunchbase.com/organization/hubspot", "HubSpot - Crunchbase"),
]
MERCURY = [
    r("https://mercury.com/", "Mercury | Banking for ambitious companies"),
    r("https://www.mrcy.com/", "Mercury Systems | Innovation That Matters"),
    r("https://www.mercuryinsurance.com/", "Mercury Insurance: Auto, Home & Business"),
]
CLAY = [
    r("https://www.clay.com/", "Clay | Go to market with unique data"),
    r("https://www.claystudio.co/", "Pottery classes in Brooklyn | The Studio"),
]
FICTIONAL = [
    r("https://www.quvapharma.com/leadership", "Leadership & History | QuVa Pharma"),
    r("https://pitchbook.com/profiles/company/158357-17", "Quorics Overview | PitchBook"),
]


@pytest.mark.parametrize("typed,candidate,low,high", [
    ("Rippling", "rippling", 1.0, 1.0),
    ("Rippleing", "rippling", 0.9, 0.99),
    ("Databriks", "databricks", 0.9, 0.99),
    ("Hubspott", "HubSpot", 0.9, 0.99),
    ("Mercury", "Mercury Systems", 0.95, 0.95),
    ("Toast", "toasttab", 0.9, 0.9),
    ("Plaid", "Palantir", 0.0, 0.79),
    ("Acme Inc.", "acme", 1.0, 1.0),
    ("Notoin", "notion", 0.91, 0.92),
    ("Notoin", "notin", 0.9, 0.91),
    ("Lumetric Fieldworks", "lumetric", 0.0, 0.79),
    ("Linear App", "linear", 0.9, 0.9),
])
def test_similarity(typed, candidate, low, high):
    assert low <= similarity(typed, candidate) <= high


def test_typo_resolves_to_the_company():
    assert choose("Rippleing", RIPPLING) == {"status": "resolved", "company": {"name": "Rippling", "domain": "rippling.com"}}


def test_same_company_on_several_domains_is_one_candidate():
    decision = choose("Hubspott", HUBSPOT)
    assert decision["status"] == "resolved" and decision["company"]["domain"] == "hubspot.com"


def test_namesakes_ask_the_user():
    decision = choose("Mercury", MERCURY)
    assert decision["status"] == "ambiguous"
    assert [c["domain"] for c in decision["candidates"]] == ["mercury.com", "mrcy.com", "mercuryinsurance.com"]


def test_unrelated_result_with_the_word_doesnt_make_it_ambiguous():
    assert choose("Clay", CLAY)["company"]["domain"] == "clay.com"


def test_unknown_company_and_directory_sites_are_not_found():
    assert choose("Quorvane Systems", FICTIONAL)["status"] == "not_found"
    assert choose("Rippling", RIPPLING[1:])["status"] == "not_found"


def test_resolve_marks_exact_corrected_and_unconfirmed(monkeypatch):
    pages = {"Rippling": RIPPLING, "Rippleing": RIPPLING, "Quorvane Systems": FICTIONAL, "Mercury": MERCURY}
    monkeypatch.setattr(resolve, "tavily_search", lambda query, *a, **k: pages[query.removesuffix(" homepage").removesuffix(" official site")])
    monkeypatch.setattr(resolve, "probe_domains", lambda typed: [])

    assert resolve_company("Rippling", None)["match"] == "exact"
    corrected = resolve_company("Rippleing", None)
    assert (corrected["name"], corrected["domain"], corrected["match"], corrected["typed"]) == ("Rippling", "rippling.com", "corrected", "Rippleing")
    assert resolve_company("Quorvane Systems", None) == {"name": "Quorvane Systems", "domain": None, "match": "unconfirmed", "typed": "Quorvane Systems"}
    with pytest.raises(CompanyChoiceNeeded) as choice:
        resolve_company("Mercury", None)
    assert len(choice.value.candidates) == 3


def _public_dns(monkeypatch, address="93.184.216.34"):
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: [(None, None, None, None, (address, 443))])


def test_website_follows_redirects_and_reads_the_title(monkeypatch):
    _public_dns(monkeypatch)
    pages = {
        "https://notion.so": httpx.Response(301, headers={"location": "https://www.notion.com/"}),
        "https://www.notion.com/": httpx.Response(200, text="<html><title>Notion – The AI workspace</title></html>"),
    }
    monkeypatch.setattr(resolve.httpx, "get", lambda url, **k: pages[url])

    identity = resolve_company("notion", "https://notion.so/product")
    assert (identity["name"], identity["domain"], identity["match"]) == ("Notion", "notion.com", "website")


def test_website_that_blocks_bots_or_times_out_still_counts(monkeypatch):
    _public_dns(monkeypatch)
    monkeypatch.setattr(resolve.httpx, "get", lambda url, **k: httpx.Response(403, text="denied"))
    assert resolve_company("Acme", "acme.com")["domain"] == "acme.com"

    def timeout(url, **k):
        raise httpx.ReadTimeout("slow")
    monkeypatch.setattr(resolve.httpx, "get", timeout)
    assert resolve_company("Acme", "acme.com")["name"] == "Acme"


def test_website_that_doesnt_exist_or_is_private_is_refused(monkeypatch):
    def no_dns(host, *a, **k):
        raise socket.gaierror("not found")
    monkeypatch.setattr(socket, "getaddrinfo", no_dns)
    with pytest.raises(WebsiteUnreachable):
        resolve_company("Rippling", "rippleing-not-real.com")

    _public_dns(monkeypatch, "169.254.169.254")
    monkeypatch.setattr(resolve.httpx, "get", lambda url, **k: pytest.fail("must not fetch internal addresses"))
    with pytest.raises(WebsiteUnreachable):
        resolve_company("Metadata", "metadata.internal.example")


def test_domain_helpers():
    assert registrable_domain("blog.hubspot.com") == "hubspot.com"
    assert registrable_domain("www.acme.co.uk") == "acme.co.uk"
    assert domain_of("https://www.Example.com/path?q=1") == "example.com"
    assert domain_of("") is None


def test_research_results_must_mention_the_company():
    assert mentions_company(r("https://www.mercury.com/blog", "Blog"), "Mercury", "mercury.com")
    assert mentions_company(r("https://news.example/x", "Mercury raises $300M", "The fintech..."), "Mercury", "mercury.com")
    assert not mentions_company(r("https://news.example/y", "Fed holds rates", "Banks..."), "Mercury", "mercury.com")
    assert not mentions_company(r("https://x.example", "Ripplingwave launches"), "Rippling", "rippling.com")


def test_resolve_eval_grader():
    from scripts.eval_resolve import grade, load_cases

    cases = load_cases()["cases"]
    assert len({c["id"] for c in cases}) == len(cases) >= 25
    mercury = next(c for c in cases if c["company"] == "Mercury" and "website" not in c)
    ask = {"status": "ambiguous", "candidates": [{"domain": "mercury.com"}, {"domain": "mrcy.com"}]}

    assert grade(mercury, {"status": "resolved", "domain": "mercury.com"})["ok"]
    assert grade(mercury, ask)["ok"]
    assert grade(mercury, {"status": "resolved", "domain": "mrcy.com"}) == {"ok": False, "wrong_company": True}
    fictional = next(c for c in cases if c["company"] == "Quorvane Systems")
    assert grade(fictional, {"status": "not_found"})["ok"]
    assert grade(fictional, {"status": "resolved", "domain": "quvapharma.com"})["wrong_company"]


def test_directory_pages_titled_with_the_name_are_not_the_company():
    directories = [
        r("https://tavily.com/knowledge/company/6ZVX3bgpwETK", "Datadog"),
        r("https://officialpedia.com/directory/datadog", "Datadog - Official Website, Documentation & Overview"),
        r("https://cmjcenter.org/us-company/datadog/4213", "Datadog - Company Overview, Contact Info"),
    ]
    assert choose("Datadog", directories)["status"] == "not_found"
    found = choose("Datadog", directories + [r("https://www.datadoghq.com/", "Datadog: Cloud Monitoring")])
    assert found == {"status": "resolved", "company": {"name": "Datadog", "domain": "datadoghq.com"}}


def probe(domain, title, probed=None, order=0):
    return {"probed": probed or domain, "domain": domain, "title": title, "order": order}


def test_probed_domain_finds_a_company_search_missed():
    namesakes = [
        r("https://www.rcharvey.com/", "Harvey | Builders"),
        r("https://harveymoving.com/", "Harvey Moving and Storage"),
    ]
    decision = choose("Harvey", namesakes, [probe("harvey.ai", "Harvey | AI software for legal and professional services", order=1)])
    assert decision["status"] == "ambiguous"
    assert {k: decision["candidates"][0][k] for k in ("name", "domain")} == {"name": "Harvey", "domain": "harvey.ai"}


def test_typo_domain_that_redirects_counts_as_the_real_company():
    results = [r("https://klavyio.com/", "Klavyio"), r("https://www.klaviyo.com/", "Klaviyo: Email & SMS")]
    decision = choose("Klavyio", results, [probe("klaviyo.com", "Klaviyo: Email & SMS", probed="klavyio.com")])
    assert decision == {"status": "resolved", "company": {"name": "Klaviyo", "domain": "klaviyo.com"}}


def test_the_namesake_search_results_point_to_wins():
    results = [
        r("https://www.vanta.com/", "Vanta | Compliance automation"),
        r("https://www.vanta.com/products/soc-2", "SOC 2 | Vanta"),
        r("https://pitchbook.com/profiles/company/1", "Vanta Profile", "Website: vanta.com"),
    ]
    probes = [probe("vanta.com", "Compliance automation"), probe("vanta.co", "Vanta Consortium", order=4)]
    assert choose("Vanta", results, probes)["company"]["domain"] == "vanta.com"


def test_live_site_filter():
    assert resolve._is_live_site("Linear – The system for product development", "linear.app")
    for dead in ["", "harvey.io", "Sierra.so for sale | Spaceship.com", "Access Denied", "Just a moment..."]:
        assert not resolve._is_live_site(dead, "harvey.io")


def test_probe_domains_drops_dead_and_unrelated_sites(monkeypatch):
    sites = {
        "linear.com": {"domain": "analog.com", "title": "Analog Devices"},
        "linear.app": {"domain": "linear.app", "title": "Linear – The system for product development"},
        "linear.so": {"domain": "linear.so", "title": "linear.so for sale"},
    }

    def fake_check(domain, timeout=None):
        if domain not in sites:
            raise WebsiteUnreachable(domain)
        return sites[domain]

    monkeypatch.setattr(resolve, "check_website", fake_check)
    assert [p["domain"] for p in resolve.probe_domains("Linear")] == ["linear.app"]
    assert resolve.probe_domains("A") == []


def test_domain_mentions_must_be_whole():
    results = [r("https://www.vanta.com/about", "Vanta", "See vanta.com/pricing or the Japanese site vanta.co.jp.")]
    assert resolve._mentions("vanta.com", results) == 1
    assert resolve._mentions("vanta.co", results) == 0
    assert resolve._mentions("vanta.co.jp", results) == 1


def test_results_spelling_is_found_when_the_typed_one_is_a_typo():
    results = [
        r("http://thedatabricks.com", "Home - The DataBricks"),
        r("https://pt.wikipedia.org/wiki/Databricks", "Databricks – Wikipédia"),
        r("https://www.dnb.com/x", "DATABRICKS, INC. | D&B Business Directory"),
        r("https://netmag.tw/tag/databriks", "Databriks archive"),
    ]
    assert resolve.spellings_in_results("Databriks", results) == ["databricks"]
    assert resolve.spellings_in_results("Datadog", [r("https://a.example", "Datadog")] * 3) == []


def test_typo_resolves_to_the_site_spelled_like_the_results(monkeypatch):
    results = [
        r("http://thedatabricks.com", "Home - The DataBricks"),
        r("https://pt.wikipedia.org/wiki/Databricks", "Databricks – Wikipédia"),
        r("https://www.dnb.com/x", "DATABRICKS, INC. | D&B Business Directory"),
    ]
    probes = {"databricks": [probe("databricks.com", "Databricks: Leading Data and AI Platform")]}
    monkeypatch.setattr(resolve, "tavily_search", lambda query, *a, **k: results)
    monkeypatch.setattr(resolve, "probe_domains", lambda typed: probes.get(typed, []))

    identity = resolve_company("Databriks", None)
    assert identity["domain"] == "databricks.com" and identity["match"] == "corrected"


def test_two_companies_owning_the_exact_name_make_the_user_pick():
    results = [
        r("http://www.apollo.com/homepage", "Home | Apollo Global Management"),
        r("https://www.apollo.com/aboutus", "About | Apollo Global Management"),
        r("https://www.apollo.com/funds", "Funds | Apollo Global Management"),
        r("https://www.apollo.io/blog/new-home", "Building Apollo's New Home"),
    ]
    probes = [probe("apollo.com", "Home"), probe("apollo.io", "The AI GTM System", order=2)]
    decision = choose("Apollo", results, probes)
    assert decision["status"] == "ambiguous"
    assert {"apollo.com", "apollo.io"} <= {c["domain"] for c in decision["candidates"]}


def test_a_regional_namesake_does_not_block_the_global_company():
    results = [
        r("https://www.vanta.com/about", "Vanta: About us"),
        r("https://www.vanta.com/resources/what-is-vanta", "What is Vanta? | Vanta"),
        r("https://vanta.co.jp", "Vanta | Home"),
    ]
    probes = [probe("vanta.com", "SOC 2 compliance"), probe("vanta.co", "Vanta Consortium", order=4)]
    assert choose("Vanta", results, probes)["company"]["domain"] == "vanta.com"


def test_title_is_read_past_a_long_inline_script(monkeypatch):
    page = "<html><head><script>" + "x" * 500_000 + "</script><title>Databricks: Data and AI</title>"
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: [(None, None, None, None, ("93.184.216.34", 443))])
    monkeypatch.setattr(resolve.httpx, "get", lambda url, **k: httpx.Response(200, text=page))
    assert resolve.check_website("databricks.com")["title"] == "Databricks: Data and AI"


def test_a_dropped_connection_is_retried_once(monkeypatch):
    calls = []

    def flaky(url, **k):
        calls.append(url)
        if len(calls) == 1:
            raise httpx.ConnectError("reset")
        return httpx.Response(200, text="<title>Linear</title>")

    monkeypatch.setattr(socket, "getaddrinfo", lambda host, *a, **k: [(None, None, None, None, ("93.184.216.34", 443))])
    monkeypatch.setattr(resolve.httpx, "get", flaky)
    assert resolve.check_website("linear.app")["title"] == "Linear" and len(calls) == 2


def test_pick_list_says_what_each_same_name_company_is():
    results = [
        r("http://www.apollo.com/", "Home | Apollo Global Management"),
        r("https://www.apollo.com/funds", "Funds | Apollo Global Management"),
        r("https://www.apollo.io/blog/new-home", "Building Apollo's New Home"),
    ]
    probes = [probe("apollo.com", "Home"), probe("apollo.io", "The AI GTM System for Go-to-Market Teams &amp; Sales | Apollo", order=2)]
    described = {c["domain"]: c["description"] for c in choose("Apollo", results, probes)["candidates"]}
    assert described["apollo.com"] == "Apollo Global Management"
    assert described["apollo.io"] == "The AI GTM System for Go-to-Market Teams & Sales"
    assert resolve._description(["Apollo", "Home | Apollo.ai"], "Apollo", "apollo.ai") == ""
