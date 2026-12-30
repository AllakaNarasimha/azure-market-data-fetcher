from datetime import date

import pandas as pd
import pytest

pytest.importorskip("tradingview_indicators")

from history_option_data.storage.market_regime.benchmark import RegimeAblations, RegimeBenchmark
from history_option_data.storage.market_regime.classifier import RegimeConfig


def _features():
    return {"close": 105, "ema_slow": 100, "ema_slope_atr": 1, "adx": 25,
            "down_breakout": False, "up_breakout": False, "atr_ratio": 1}


def test_vwap_ablation_uses_futures_price_and_vix_does_not_change_direction():
    ablations = RegimeAblations(RegimeConfig(confirmations=1))
    result = ablations.update("BULLISH", _features(), {"futures_vwap": 110, "futures_close": 100},
                              {"vix_percentile": 0.95}, {"pcr": 1.1})
    assert result["V1"]["direction"] == "BULLISH"
    assert result["V2"]["direction"] == "UNCERTAIN"
    assert result["V2"]["volatility"] == "NORMAL"
    assert result["V3"]["volatility"] == "EXTREME"
    assert result["V4"]["direction"] == result["V3"]["direction"]


def test_missing_vwap_does_not_block_and_invalid_bar_resets_ablation():
    ablations = RegimeAblations(RegimeConfig(confirmations=2))
    vwap = {"futures_vwap": None, "futures_close": None}
    vix, pcr = {"vix_percentile": None}, {"pcr": None}
    assert ablations.update("BULLISH", _features(), vwap, vix, pcr)["V2"]["status"] == "PENDING"
    ablations.update("UNCERTAIN", None, vwap, vix, pcr)
    assert ablations.update("BULLISH", _features(), vwap, vix, pcr)["V2"]["status"] == "PENDING"


def _state(direction="BULLISH"):
    return {"candidate": direction, "direction": direction, "status": "CONFIRMED",
            "volatility": "NORMAL", "signal": True, "vwap_available": False,
            "vix_available": False, "pcr_available": False}


def _row(as_of, direction="BULLISH"):
    return {"as_of": as_of, "spot_close": 100.0, "range_upper": 102.0, "range_lower": 98.0,
            "data_quality": {"core_valid": True},
            "variants": {name: _state(direction) for name in RegimeAblations.NAMES}}


def test_benchmark_uses_complete_same_session_forward_windows():
    day = date(2026, 12, 23)
    times = pd.date_range("2026-12-23 09:21", periods=15, freq="min", tz="Asia/Kolkata")
    minutes = pd.DataFrame({"as_of": times, "session": day, "valid": True,
                            "close": 101.0, "high": 103.0, "low": 99.0})
    rows = [_row("2026-12-23T09:20:00+05:30"), _row("2026-12-23T09:20:00+05:30", "NEUTRAL")]
    report = RegimeBenchmark().build(rows, minutes, [{"date": "2026-12-23", "usable": 2}], 5)
    horizon = report["partitions"][0]["variants"][0]["horizons"]
    assert report["split_reason"]
    assert horizon["15"]["directional_samples"] == 1
    assert horizon["15"]["mean_signed_return_pct"] == pytest.approx(1)
    assert horizon["15"]["mean_favorable_excursion_pct"] == pytest.approx(3)
    assert horizon["15"]["mean_adverse_excursion_pct"] == pytest.approx(1)
    assert horizon["15"]["neutral_breakout_rate"] == 1
    assert horizon["30"]["directional_samples"] == 0
    minutes.loc[5, "valid"] = False
    report = RegimeBenchmark().build(rows, minutes, [{"date": "2026-12-23", "usable": 2}], 5)
    assert report["partitions"][0]["variants"][0]["horizons"]["15"]["directional_samples"] == 0


def test_benchmark_uses_newest_month_as_test_and_never_splits_a_month():
    dates = ["2026-09-29", "2026-10-20", "2026-11-20", "2026-12-23"]
    rows = [_row(f"{day}T09:20:00+05:30") for day in dates]
    days = [{"date": day, "usable": 1} for day in dates]
    minutes = pd.DataFrame(columns=["as_of", "session", "valid", "high", "low", "close"])
    partitions = RegimeBenchmark().build(rows, minutes, days, 5)["partitions"]
    assert [(part["name"], part["months"]) for part in partitions] == [
        ("test", ["2026-12"]), ("validation", ["2026-11"]), ("train", ["2026-09", "2026-10"]),
    ]


def test_forward_horizons_exclude_gaps_and_other_sessions():
    day = date(2026, 12, 23)
    times = pd.date_range("2026-12-23 09:21", periods=60, freq="min", tz="Asia/Kolkata")
    minutes = pd.DataFrame({"as_of": times, "session": day, "valid": True,
                            "close": 98.0, "high": 101.0, "low": 97.0})
    row = _row("2026-12-23T09:20:00+05:30", "BEARISH")
    days = [{"date": str(day), "usable": 1}]
    horizons = RegimeBenchmark().build([row], minutes, days, 5)["partitions"][0]["variants"][0]["horizons"]
    for horizon in ("15", "30", "60"):
        assert horizons[horizon]["mean_signed_return_pct"] == pytest.approx(2)
        assert horizons[horizon]["mean_favorable_excursion_pct"] == pytest.approx(3)
        assert horizons[horizon]["mean_adverse_excursion_pct"] == pytest.approx(1)
    minutes.loc[20, "session"] = date(2026, 12, 24)
    horizons = RegimeBenchmark().build([row], minutes, days, 5)["partitions"][0]["variants"][0]["horizons"]
    assert horizons["15"]["directional_samples"] == 1
    assert horizons["30"]["directional_samples"] == 0
    assert horizons["60"]["directional_samples"] == 0
