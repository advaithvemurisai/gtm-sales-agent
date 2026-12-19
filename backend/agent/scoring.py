"""Deterministic ICP scoring.

Each criterion the seller specified is checked in code against the extracted evidence and scored met, not_met
or unknown, and the decision follows from a fixed rule table. The language model never decides: it only raises
risk flags (see flags.py), which code validates and which can only lower a decision, and writes the narrative.

A failed or empty source always scores unknown, never not_met: missing evidence isn't negative evidence.
"""
import math
import re

from backend.agent.criteria import ICP_FIELDS, LABELS, specified_keys

MET, NOT_MET, UNKNOWN = "met", "not_met", "unknown"
FIRMOGRAPHIC = ("size", "funding", "budget")
INTENT = ("technology", "hiring")

# ---------------------------------------------------------------- funding stage

STAGES = ("Pre-seed", "Seed", "Series A", "Series B", "Series C", "Growth", "Public")


def normalize_stage(text: str | None) -> str | None:
    """Map free-text funding stages onto STAGES (or "Bootstrapped"); None when unknown or unreadable."""
    t = (text or "").strip().lower()
    if not t or t == "unknown":
        return None
    if "bootstrap" in t or "self-funded" in t or "self funded" in t:
        return "Bootstrapped"
    if re.search(r"pre[- ]?seed", t):
        return "Pre-seed"
    if "seed" in t or "angel" in t:
        return "Seed"
    if match := re.search(r"series\s+([a-z])\b", t):
        letter = match.group(1)
        return {"a": "Series A", "b": "Series B", "c": "Series C"}.get(letter, "Growth")
    if any(word in t for word in ("growth", "late", "pre-ipo", "private equity")):
        return "Growth"
    if any(word in t for word in ("public", "ipo", "listed", "nasdaq", "nyse")):
        return "Public"
    return None


def _target_stages(icp_stages: list[str]) -> set[str]:
    """Expand the ICP's stages; "Series B+" means that stage and every later one."""
    targets: set[str] = set()
    for raw in icp_stages:
        stage = normalize_stage(raw)
        if stage is None:
            continue
        if "+" in raw and stage in STAGES:
            targets.update(STAGES[STAGES.index(stage):])
        else:
            targets.add(stage)
    return targets


def score_funding(icp_stages: list[str], signals: dict) -> tuple[str, str]:
    targets = _target_stages(icp_stages)
    company = normalize_stage(signals.get("funding_stage"))
    wanted = ", ".join(icp_stages)
    if not targets:
        return UNKNOWN, f"Couldn't read the target funding stages ({wanted})"
    if company is None:
        return UNKNOWN, "Funding stage not found"
    if company in targets:
        return MET, f"{company} (target: {wanted})"
    return NOT_MET, f"{company}, outside the target ({wanted})"


# ---------------------------------------------------------------- company size

def _number(token: str) -> float:
    token = token.replace(",", "").strip().lower()
    return float(token[:-1]) * 1000 if token.endswith("k") else float(token)


def parse_range(text: str | None) -> tuple[float, float] | None:
    """Read a headcount range like "51-500", "500+", "under 50" or "1,000 to 5,000"."""
    t = (text or "").lower()
    numbers = [_number(n) for n in re.findall(r"\d[\d,]*(?:\.\d+)?k?", t)]
    if not numbers:
        return None
    if len(numbers) >= 2:
        return min(numbers[:2]), max(numbers[:2])
    n = numbers[0]
    if "+" in t or any(word in t for word in ("over", "more than", "above", "at least")):
        return n, math.inf
    if "<" in t or any(word in t for word in ("under", "less than", "fewer", "up to", "below")):
        return 1, n
    return n, n


def _company_headcount(signals: dict) -> tuple[float, str] | None:
    """An exact headcount if one was found, else the midpoint of the reported range."""
    if isinstance(signals.get("headcount"), (int, float)) and signals["headcount"] > 0:
        return float(signals["headcount"]), f"about {signals['headcount']:,} employees"
    reported = signals.get("headcount_range")
    bounds = parse_range(reported) if reported and reported != "Unknown" else None
    if not bounds:
        return None
    low, high = bounds
    return (low * 1.5 if math.isinf(high) else (low + high) / 2), f"{reported} employees"


def score_size(icp_size: str, signals: dict) -> tuple[str, str]:
    target = parse_range(icp_size)
    if not target:
        return UNKNOWN, f"Couldn't read the target size ({icp_size})"
    company = _company_headcount(signals)
    if not company:
        return UNKNOWN, "Headcount not found"
    value, described = company
    if target[0] <= value <= target[1]:
        return MET, f"{described} (target: {icp_size})"
    return NOT_MET, f"{described}, outside the target ({icp_size})"


# ---------------------------------------------------------------- budget

TIERS = ("startup", "mid-market", "enterprise")
_FUNDING_TIER = {"Pre-seed": 0, "Seed": 0, "Series A": 1, "Series B": 1, "Series C": 2, "Growth": 2, "Public": 2}
_MONEY = re.compile(r"\$\s*(\d+(?:\.\d+)?)\s*(k|thousand|m|mm|million|b|bn|billion)?\b", re.I)
_SCALE = {"k": 1e3, "thousand": 1e3, "m": 1e6, "mm": 1e6, "million": 1e6, "b": 1e9, "bn": 1e9, "billion": 1e9}


def parse_money(text: str | None) -> float | None:
    """The first dollar amount in text, e.g. "$20M-$30M" -> 20e6, "Under $500K" -> 5e5."""
    match = _MONEY.search(text or "")
    if not match:
        return None
    return float(match.group(1)) * _SCALE.get((match.group(2) or "").lower(), 1)


def _icp_tier(text: str) -> int | None:
    t = text.lower()
    if "enterprise" in t:
        return 2
    if "mid" in t:
        return 1
    if any(word in t for word in ("startup", "smb", "small")):
        return 0
    return None


def _revenue_tier(revenue: float) -> int:
    return 0 if revenue < 5e6 else 1 if revenue < 500e6 else 2


def score_budget(icp_budget: str, signals: dict) -> tuple[str, str]:
    """Met when the company's spending tier is at or above the tier the product is priced for.
    Revenue is the better budget signal, so it wins over funding stage when both are known."""
    wanted = _icp_tier(icp_budget)
    if wanted is None:
        return UNKNOWN, f"Couldn't read the target budget tier ({icp_budget})"
    revenue = parse_money(signals.get("revenue_estimate"))
    stage = normalize_stage(signals.get("funding_stage"))
    if revenue is not None:
        tier, basis = _revenue_tier(revenue), f"revenue {signals['revenue_estimate']}"
    elif stage in _FUNDING_TIER:
        tier, basis = _FUNDING_TIER[stage], f"{stage} funding"
    else:
        return UNKNOWN, "No revenue or funding data"
    status = MET if tier >= wanted else NOT_MET
    return status, f"{basis} suggests a {TIERS[tier]} budget (target: {icp_budget})"


# ---------------------------------------------------------------- technology

_TOOL_ALIASES = {
    "aws": ("amazon web services",),
    "gcp": ("google cloud", "google cloud platform"),
    "azure": ("microsoft azure",),
    "kubernetes": ("k8s",),
    "postgresql": ("postgres",),
    "google analytics": ("ga4",),
}


def _norm_tool(name: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9+#. ]", " ", name.lower())).strip()


def _contains_words(haystack: str, needle: str) -> bool:
    return bool(needle) and re.search(rf"(?<![a-z0-9]){re.escape(needle)}(?![a-z0-9])", haystack) is not None


def tool_matches(wanted: str, found: str) -> bool:
    """True when a found tool is the wanted one: "NetSuite" matches "Oracle NetSuite", "AWS" matches
    "Amazon Web Services", but "Go" doesn't match "Google Cloud"."""
    want, have = _norm_tool(wanted), _norm_tool(found)
    names = {want, *_TOOL_ALIASES.get(want, ())}
    names |= {key for key, aliases in _TOOL_ALIASES.items() if want in aliases}
    return any(_contains_words(have, name) for name in names)


def score_technology(icp_tools: list[str], technology: dict) -> tuple[str, str]:
    if technology.get("error"):
        return UNKNOWN, "Technology source couldn't be retrieved"
    found = [tool for tools in (technology.get("technologies") or {}).values() for tool in tools or []]
    if not found:
        return UNKNOWN, "No technology data found"
    matched = [tool for tool in found if any(tool_matches(want, tool) for want in icp_tools)]
    if matched:
        return MET, "Uses " + ", ".join(dict.fromkeys(matched))
    return NOT_MET, f"Found {', '.join(found[:5])}; none of {', '.join(icp_tools)}"


# ---------------------------------------------------------------- hiring

_LEADER_WORDS = {"head", "director", "vp", "vice", "president", "chief", "svp", "evp"}
_TITLE_FILLER = {"of", "the", "and", "for", "a", "an", "senior", "sr", "junior", "jr", "staff", "principal", "i", "ii", "iii"}


def _title_tokens(title: str) -> set[str]:
    t = re.sub(r"(\w)&(\w)", r"\1\2", title.lower()).replace("&", " and ")
    tokens = set()
    for word in re.split(r"[^a-z0-9]+", t):
        if not word or word in _TITLE_FILLER:
            continue
        if word in _LEADER_WORDS:
            word = "<leader>"
        elif len(word) > 3 and word.endswith("s"):
            word = word[:-1]
        tokens.add(word)
    return tokens


def role_matches(wanted: str, position: str) -> bool:
    """True when an open position is the wanted role: "Controller" matches "Financial Controller", and
    leadership titles are interchangeable ("VP of Finance" matches "Head of Finance")."""
    want = _title_tokens(wanted)
    return bool(want) and want <= _title_tokens(position)


def score_hiring(icp_roles: list[str], hiring: dict) -> tuple[str, str]:
    if hiring.get("error"):
        return UNKNOWN, "Hiring source couldn't be retrieved"
    positions = hiring.get("open_positions") or []
    if not positions:
        return UNKNOWN, "No open roles found"
    matched = [p for p in positions if any(role_matches(want, p) for want in icp_roles)]
    if matched:
        return MET, "Hiring " + ", ".join(matched)
    return NOT_MET, f"Hiring {', '.join(positions[:4])}; none of {', '.join(icp_roles)}"


# ---------------------------------------------------------------- scorecard and decision

def score_criteria(icp_profile: dict, technology: dict, hiring: dict, web_search: dict) -> list[dict]:
    """One scorecard entry per specified ICP criterion, in a fixed order."""
    signals = web_search.get("company_signals") or {}
    web_failed = bool(web_search.get("error") or web_search.get("fundamentals_error"))
    scorers = {
        "size": lambda value: score_size(value, signals),
        "funding": lambda value: score_funding(value, signals),
        "technology": lambda value: score_technology(value, technology),
        "hiring": lambda value: score_hiring(value, hiring),
        "budget": lambda value: score_budget(value, signals),
    }
    scorecard = []
    for key in specified_keys(icp_profile):
        if key in FIRMOGRAPHIC and web_failed:
            status, evidence = UNKNOWN, "Company fundamentals couldn't be retrieved"
        else:
            status, evidence = scorers[key](icp_profile[ICP_FIELDS[key]])
        scorecard.append({"key": key, "criterion": LABELS[key], "status": status, "evidence": evidence})
    return scorecard


# Flag type -> (effect, reason). "deprioritize" decides the account; "cap" holds it at WATCH at best.
FLAG_RULES = {
    "competitor": ("deprioritize", "it sells a product that competes with yours"),
    "acquired": ("deprioritize", "it was recently acquired, so buying decisions move to the new parent"),
    "uses_competitor": ("cap", "it already uses a competing product; time outreach to its renewal"),
    "distress": ("cap", "there are signs of financial distress"),
}


def decide(scorecard: list[dict], flags: list[dict], ceiling: str) -> tuple[str, str]:
    """Apply the rule table; return (decision, the rule that decided it, in plain words)."""
    status = {item["key"]: item["status"] for item in scorecard}
    flag_types = [flag["type"] for flag in flags]

    for flag in flag_types:
        if FLAG_RULES[flag][0] == "deprioritize":
            return "DEPRIORITIZE", f"Deprioritize: {FLAG_RULES[flag][1]}."
    if status.get("size") == NOT_MET and status.get("funding") == NOT_MET:
        return "DEPRIORITIZE", "Deprioritize: both company size and funding stage are outside the target."
    not_met = [LABELS[key].lower() for key, value in status.items() if value == NOT_MET]
    if len(not_met) >= 3:
        return "DEPRIORITIZE", f"Deprioritize: {len(not_met)} criteria are not met ({', '.join(not_met)})."
    if not status:
        return "WATCH", "Watch: no buying criteria were specified to judge against."
    for flag in flag_types:
        if FLAG_RULES[flag][0] == "cap":
            return "WATCH", f"Watch: {FLAG_RULES[flag][1]}."

    blocking = [LABELS[key].lower() for key in FIRMOGRAPHIC if status.get(key) == NOT_MET]
    if blocking:
        return "WATCH", f"Watch: {', '.join(blocking)} not met."
    intent_specified = [key for key in INTENT if key in status]
    if intent_specified and not any(status[key] == MET for key in intent_specified):
        return "WATCH", "Watch: the company fits on paper, but there is no technology or hiring evidence of a need yet."
    if not any(value == MET for value in status.values()):
        return "WATCH", "Watch: no criterion could be confirmed."
    if ceiling != "high":
        return "WATCH", "Watch: the fit looks good, but evidence is incomplete; verify before reaching out."
    return "PURSUE", "Pursue: the company fits the profile and shows a current need."
