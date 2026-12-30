import pytest

from history_option_data.storage.strategy_availability import (
    DataRequirement, StrategyAvailability, StrategyAvailabilityStore,
)


def test_required_and_optional_checks_produce_partial_daily_report():
    availability = StrategyAvailability((
        DataRequirement("prices", "Prices"), DataRequirement("context", "Context", required=False),
    ))
    good = availability.assess({"prices": (True, ""), "context": (False, "No context")})
    bad = availability.assess({"prices": (False, "Missing price"), "context": (False, "No context")})
    day = availability.summarize([
        ("2026-12-23T09:20:00+05:30", good), ("2026-12-23T09:25:00+05:30", bad),
    ])[0]

    assert good["valid"] and not bad["valid"]
    assert (day["status"], day["usable"], day["skipped"]) == ("partial", 1, 1)
    assert day["missing_required"][0]["examples"] == ["Missing price"]
    assert day["missing_optional"][0]["count"] == 2
    assert day["skipped_periods"][0]["missing"] == [{"key": "prices", "reason": "Missing price"}]
    with pytest.raises(ValueError, match="cover all"):
        availability.assess({"prices": (True, "")})


def test_saved_checks_are_separate_by_strategy_and_profile_and_refresh(tmp_path):
    store = StrategyAvailabilityStore(tmp_path)
    profile = {"interval": 5, "config": {"period": 2}}
    store.save("first", "ABC", profile, [{"date": "2026-12-23", "status": "unavailable"}])
    assert not store.load("second", "ABC", profile, "2026-12-23", "2026-12-23")
    assert not store.load("first", "ABC", {"interval": 15}, "2026-12-23", "2026-12-23")

    store.save("first", "ABC", profile, [{"date": "2026-12-23", "status": "available"}])
    saved = store.load("first", "ABC", profile, "2026-12-23", "2026-12-23")
    assert saved[0]["status"] == "available"
    assert saved[0]["checked_at"]
