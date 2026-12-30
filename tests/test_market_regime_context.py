import pandas as pd

from history_option_data.storage.market_regime.context import VixContext


def test_vix_uses_only_closed_candles_and_prior_daily_values():
    candles = pd.DataFrame({
        "datetime": pd.to_datetime(["2026-12-21 15:29", "2026-12-22 15:29",
                                    "2026-12-23 09:19", "2026-12-23 09:20"]),
        "close": [10, 20, 15, 100],
    })
    for column in ("open", "high", "low"):
        candles[column] = candles["close"]
    context = VixContext(candles, lookback=2)

    result = context.evaluate(pd.Timestamp("2026-12-23 09:20", tz="Asia/Kolkata"))

    assert result["india_vix"] == 15
    assert result["vix_percentile"] == 0.5
    assert result["vix_change_pct"] == -25
    assert result["vix_as_of"] == "2026-12-23T09:20:00+05:30"


def test_stale_vix_and_short_history_are_explicit():
    candles = pd.DataFrame({"datetime": pd.to_datetime(["2026-12-23 09:19"]), "close": [15]})
    for column in ("open", "high", "low"):
        candles[column] = candles["close"]
    context = VixContext(candles, lookback=2)

    assert context.evaluate(pd.Timestamp("2026-12-23 09:20", tz="Asia/Kolkata"))["vix_percentile"] is None
    assert context.evaluate(pd.Timestamp("2026-12-23 09:22", tz="Asia/Kolkata"))["india_vix"] is None
