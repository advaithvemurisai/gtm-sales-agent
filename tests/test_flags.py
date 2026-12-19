from backend.agent.flags import validate_flags


def _evidence(news="", fundamentals="", tools=None, tech_text=""):
    return {
        "technology": {"raw_data": {"technologies": {"other": tools or []}, "search_text": tech_text}},
        "hiring": {"raw_data": {"search_text": ""}},
        "web_search": {"raw_data": {"fundamentals": fundamentals, "news": news}},
    }


def test_flag_with_verbatim_quote_is_kept_and_located():
    evidence = _evidence(news="September 2, 2026: Northpine was acquired by Oracle. A hiring freeze is in effect.")
    flags = validate_flags([{"type": "acquired", "quote": "Northpine was  acquired by Oracle.", "explanation": "x"}], evidence)

    assert [(f["type"], f["section"]) for f in flags] == [("acquired", "news")]


def test_invented_quote_is_dropped():
    evidence = _evidence(news="Acme launched a new dashboard.")
    flags = validate_flags([{"type": "competitor", "quote": "Acme competes directly with the seller", "explanation": "x"}], evidence)

    assert flags == []


def test_short_quotes_must_be_detected_tools():
    evidence = _evidence(tools=["Vanta", "Okta"])
    kept = validate_flags([{"type": "uses_competitor", "quote": "Vanta", "explanation": "x"}], evidence)
    dropped = validate_flags([{"type": "distress", "quote": "Vanta", "explanation": "x"}], evidence)

    assert [f["section"] for f in kept] == ["technology"]
    assert dropped == []


def test_one_flag_per_type_and_unknown_types_ignored():
    evidence = _evidence(news="Meridian laid off 35% of staff and its CFO departed.")
    raw = [
        {"type": "distress", "quote": "laid off 35% of staff", "explanation": "a"},
        {"type": "distress", "quote": "its CFO departed", "explanation": "b"},
        {"type": "pursue_now", "quote": "laid off 35% of staff", "explanation": "c"},
    ]

    assert [f["explanation"] for f in validate_flags(raw, evidence)] == ["a"]
