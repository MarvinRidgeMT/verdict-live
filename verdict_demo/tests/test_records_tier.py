from verdict_demo.records import metric


def test_tier_string_compares_as_number():
    assert metric({"tier": "0"}, "tier") == 0
    assert metric({"tier": 1}, "tier") == 1
    assert metric({"tier": None}, "tier") is None
