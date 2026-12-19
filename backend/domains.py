"""Domain helpers shared by company identification and research filtering."""
import re
from urllib.parse import urlparse

# Second-level suffixes where the registrable domain has three labels (acme.co.uk, not co.uk).
_TWO_LEVEL_SUFFIXES = {
    "co.uk", "org.uk", "ac.uk", "com.au", "net.au", "co.nz", "co.jp", "com.br", "co.in", "com.sg", "co.za",
    "com.mx", "co.il", "com.cn", "com.hk", "co.kr", "com.my", "com.tw", "com.tr", "com.ar", "co.id", "com.ph",
    "com.vn", "com.pk", "com.ng", "com.eg", "com.sa", "co.th", "or.jp", "ne.jp",
}


def registrable_domain(host: str) -> str:
    """blog.hubspot.com -> hubspot.com; www.acme.co.uk -> acme.co.uk."""
    host = (host or "").lower().strip().strip(".").removeprefix("www.")
    parts = [p for p in host.split(".") if p]
    keep = 3 if len(parts) >= 3 and ".".join(parts[-2:]) in _TWO_LEVEL_SUFFIXES else 2
    return ".".join(parts[-keep:])


def domain_of(value: str | None) -> str | None:
    """The registrable domain of a hostname or URL ("https://www.example.com/x" -> "example.com")."""
    value = (value or "").strip()
    if not value:
        return None
    host = urlparse(value if "://" in value else f"https://{value}").hostname or ""
    return registrable_domain(host) or None


def domain_label(domain: str) -> str:
    """The name part of a domain: hubspot.com -> hubspot, acme.co.uk -> acme."""
    return domain.split(".")[0] if domain else ""


def _whole_word(term: str, text: str) -> bool:
    return bool(term) and re.search(rf"(?<![a-z0-9]){re.escape(term.lower())}(?![a-z0-9])", text) is not None


def mentions_company(result: dict, name: str, domain: str | None) -> bool:
    """Whether a search result is plausibly about the company: it's on the company's own site, or its title or
    snippet names the company or its domain. Results that never mention it are about someone else."""
    if domain and domain_of(result.get("url")) == domain:
        return True
    text = f"{result.get('title') or ''} {result.get('content') or ''}".lower()
    terms = [name.strip().lower()]
    if domain:
        terms += [domain, domain_label(domain)]
    return any(_whole_word(term, text) for term in terms if len(term) >= 2)
