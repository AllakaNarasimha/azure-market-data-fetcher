from datetime import date

import pandas as pd
import pytest

from history_option_data.storage.market_regime.candles import CandleAggregator


def test_missing_minute_invalidates_only_its_five_minute_bar():
    times = pd.date_range("2026-12-28 09:15", periods=10, freq="min").delete(2)
    frame = pd.DataFrame({"datetime": times, "open": 100, "high": 102, "low": 99, "close": 101})

    bars = CandleAggregator().aggregate(frame, date(2026, 12, 28), date(2026, 12, 28))

    assert not bars.loc[0, "valid"]
    assert "09:17" in bars.loc[0, "issue"]
    assert bars.loc[1, "valid"]
    assert bars.loc[1, "as_of"].isoformat() == "2026-12-28T09:25:00+05:30"
    assert not bars.loc[2, "valid"]


def test_invalid_ohlc_invalidates_the_bar():
    frame = pd.DataFrame({
        "datetime": pd.date_range("2026-12-28 09:15", periods=5, freq="min"),
        "open": 100, "high": 99, "low": 98, "close": 100,
    })

    bars = CandleAggregator().aggregate(frame, date(2026, 12, 28), date(2026, 12, 28))

    assert not bars.loc[0, "valid"]
    assert "inconsistent OHLC" in bars.loc[0, "issue"]


def test_missing_candle_and_invalid_field_are_both_reported():
    times = pd.date_range("2026-12-28 09:15", periods=5, freq="min").delete(2)
    frame = pd.DataFrame({"datetime": times, "open": 100, "high": 102, "low": 99, "close": [101, None, 101, 101]})

    bars = CandleAggregator().aggregate(frame, date(2026, 12, 28), date(2026, 12, 28))

    assert "09:17" in bars.loc[0, "issue"]
    assert "close" in bars.loc[0, "issue"]


@pytest.mark.parametrize(("interval", "count", "last_close"), [
    (1, 375, "15:30"), (3, 125, "15:30"), (5, 75, "15:30"), (15, 25, "15:30"),
    (30, 12, "15:15"), (60, 6, "15:15"),
])
def test_interval_excludes_short_last_bar(interval, count, last_close):
    frame = pd.DataFrame({
        "datetime": pd.date_range("2026-12-28 09:15", periods=375, freq="min"),
        "open": 100, "high": 101, "low": 99, "close": 100,
    })

    bars = CandleAggregator().aggregate(frame, date(2026, 12, 28), date(2026, 12, 28), interval)

    assert len(bars) == count
    assert bars["valid"].all()
    assert bars.iloc[-1]["as_of"].strftime("%H:%M") == last_close


def test_three_minute_bars_are_session_anchored_and_report_missing_minutes():
    times = pd.date_range("2026-12-28 09:15", periods=6, freq="min").delete(1)
    frame = pd.DataFrame({"datetime": times, "open": 100, "high": 102, "low": 99, "close": 101})

    bars = CandleAggregator().aggregate(frame, date(2026, 12, 28), date(2026, 12, 28), 3)

    assert not bars.loc[0, "valid"]
    assert "09:16" in bars.loc[0, "issue"]
    assert bars.loc[0, "as_of"].isoformat() == "2026-12-28T09:18:00+05:30"
    assert bars.loc[1, "valid"]
    assert bars.loc[1, "as_of"].isoformat() == "2026-12-28T09:21:00+05:30"
