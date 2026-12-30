from datetime import date

import numpy as np
import pandas as pd
import pytest

pytest.importorskip("tradingview_indicators")

from history_option_data.storage.market_regime.replay import MarketRegimeReplay
from history_option_data.storage.market_regime.classifier import RegimeConfig
from history_option_data.storage.market_regime.derivative_context import FuturesVwapContext, OptionInterestContext


def _candles() -> pd.DataFrame:
    times = pd.DatetimeIndex([])
    for day in ("2026-12-21", "2026-12-22", "2026-12-23", "2026-12-24"):
        times = times.append(pd.date_range(f"{day} 09:15", periods=375, freq="min"))
    close = 20000 + np.arange(len(times)) * 0.1
    return pd.DataFrame({"datetime": times, "open": close, "high": close + 2,
                         "low": close - 2, "close": close + 0.5})


def test_replay_does_not_use_later_candles():
    frame = _candles()
    engine = MarketRegimeReplay()
    first = engine.run(frame, "NSE:NIFTY50-INDEX", date(2026, 12, 21), date(2026, 12, 23), date(2026, 12, 24))
    changed = frame.copy()
    later = changed["datetime"] >= pd.Timestamp("2026-12-23 12:00")
    changed.loc[later, ["open", "high", "low", "close"]] += 500
    second = engine.run(changed, "NSE:NIFTY50-INDEX", date(2026, 12, 21), date(2026, 12, 23), date(2026, 12, 24))

    before = "2026-12-23T12:00:00+05:30"
    assert [row for row in first if row["as_of"] <= before] == [
        row for row in second if row["as_of"] <= before
    ]
    assert any(row["data_quality"]["core_valid"] for row in first)
    assert all(not row["trade_eligible"] for row in first)


def test_replay_derivative_context_does_not_use_later_observations():
    day = date(2026, 12, 23)
    times = pd.date_range("2026-12-23 09:15", periods=375, freq="min")
    futures = pd.DataFrame({"datetime": times, "open": 100.0, "high": 100.0, "low": 100.0,
                            "close": 100.0, "volume": 1.0})
    options = pd.DataFrame([
        {"datetime": pd.Timestamp(moment), "strike": 24000, "option_type": side, "open_interest": oi}
        for moment in ("2026-12-23 09:19", "2026-12-23 12:04")
        for side, oi in (("CE", 100), ("PE", 200))
    ])

    def replay(future_frame, option_frame):
        future_context = FuturesVwapContext([(day, {"candles": future_frame})])
        option_context = OptionInterestContext([(day, {"candidates": [("2026-12-29", option_frame)]})], 5)
        return MarketRegimeReplay().run(_candles(), "NSE:NIFTY50-INDEX", date(2026, 12, 21), day, day,
                                        futures=future_context, options=option_context)

    first = replay(futures, options)
    altered_futures = futures.copy()
    altered_futures.loc[altered_futures["datetime"] >= pd.Timestamp("2026-12-23 12:00"),
                        ["open", "high", "low", "close"]] = 500
    altered_options = options.copy()
    altered_options.loc[altered_options["datetime"] >= pd.Timestamp("2026-12-23 12:00"), "open_interest"] = 900
    second = replay(altered_futures, altered_options)
    cutoff = "2026-12-23T12:00:00+05:30"
    assert [row for row in first if row["as_of"] <= cutoff] == [row for row in second if row["as_of"] <= cutoff]
    assert any(row["optional_context"]["futures_vwap"] is not None for row in first)
    assert all(not row["trade_eligible"] for row in first)


def test_missing_previous_session_blocks_classification():
    frame = _candles()
    frame = frame[frame["datetime"] != pd.Timestamp("2026-12-22 09:16")]

    args = (frame, "NSE:OTHER-EQ", date(2026, 12, 21), date(2026, 12, 23), date(2026, 12, 23))
    engine = MarketRegimeReplay()
    rows = engine.run(*args)
    checks = engine.run(*args, check_only=True)

    assert rows == []
    assert checks
    assert all(not row["assessment"]["valid"] for row in checks)
    assert all(not row["assessment"]["checks"]["previous_session"]["available"] for row in checks)


def test_previous_session_validation_includes_minutes_excluded_from_30_minute_bars():
    frame = _candles()
    engine = MarketRegimeReplay(config=RegimeConfig(warmup_bars=1))
    args = (frame, "NSE:OTHER-EQ", date(2026, 12, 21), date(2026, 12, 24), date(2026, 12, 24))
    complete = engine.run(*args, interval=30)
    missing = frame[frame["datetime"] != pd.Timestamp("2026-12-23 15:29")]
    incomplete = engine.run(missing, *args[1:], interval=30)
    checks = engine.run(missing, *args[1:], interval=30, check_only=True)

    assert any(row["data_quality"]["core_valid"] for row in complete)
    assert incomplete == []
    assert checks and all(not row["assessment"]["checks"]["previous_session"]["available"] for row in checks)
