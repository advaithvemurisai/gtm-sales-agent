"""The ICP criteria: their fields, display labels, and a name-to-key mapping for scoring saved verdicts."""

ICP_FIELDS = {
    "size": "target_company_size",
    "funding": "funding_stage",
    "technology": "tech_signals",
    "hiring": "hiring_signals",
    "budget": "budget_indicator",
}
LABELS = {
    "size": "Company size",
    "funding": "Funding stage",
    "technology": "Technology",
    "hiring": "Hiring roles",
    "budget": "Budget",
}
# Checked in order: "budget" before "size" so "budget (company size)" style names map to budget.
_KEYWORDS = (
    ("budget", ("budget", "revenue")),
    ("funding", ("fund",)),
    ("size", ("size", "headcount", "employee")),
    ("hiring", ("hir", "role")),
    ("technology", ("tech", "stack", "tool")),
)


def criterion_key(name: str) -> str | None:
    lowered = (name or "").lower()
    for key, words in _KEYWORDS:
        if any(word in lowered for word in words):
            return key
    return None


def specified_keys(icp_profile: dict) -> list[str]:
    return [key for key, field in ICP_FIELDS.items() if icp_profile.get(field)]
