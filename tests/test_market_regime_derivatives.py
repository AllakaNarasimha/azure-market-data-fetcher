from datetime import date

import pandas as pd
import pytest

from history_option_data.storage.market_regime.derivative_adapter import HistoricalDerivativeAdapter
from history_option_data.storage.market_regime.derivative_context import FuturesVwapContext, OptionInterestContext
from history_option_data.storage.store import OptionDataStore


def _future(times, closes, volumes):
    return pd.DataFrame({"datetime": pd.to_datetime(times), "open": closes, "high": closes,
                         "low": closes, "close": closes, "volume": volumes})


def _options(times, values, strike=24000):
    return pd.DataFrame([{"datetime": pd.Timestamp(moment), "strike": strike, "option_type": side,
                          "open_interest": oi}
                         for moment, (call, put) in zip(times, values) for side, oi in (("CE", call), ("PE", put))])


def test_futures_vwap_is_cumulative_resets_and_excludes_future_candles():
    day = date(2026, 12, 23)
    next_day = date(2026, 12, 24)
    context = FuturesVwapContext([
        (day, {"expiry": "2026-12-29", "contract": "FUT", "candles": _future(
            ["2026-12-23 09:15", "2026-12-23 09:16", "2026-12-23 09:17"], [100, 110, 999], [1, 3, 10])}),
        (next_day, {"expiry": "2026-12-29", "contract": "FUT", "candles": _future(
            ["2026-12-24 09:15"], [200], [2])}),
    ])
    before = context.evaluate(pd.Timestamp("2026-12-23 09:17", tz="Asia/Kolkata"))
    assert before["futures_vwap"] == pytest.approx(107.5)
    assert before["futures_close"] == 110
    assert context.evaluate(pd.Timestamp("2026-12-24 09:16", tz="Asia/Kolkata"))["futures_vwap"] == 200
    assert context.evaluate(pd.Timestamp("2026-12-23 09:19", tz="Asia/Kolkata"))["futures_vwap"] is None


def test_futures_vwap_rejects_gaps_and_zero_volume():
    day = date(2026, 12, 23)
    context = FuturesVwapContext([(day, {"candles": _future(
        ["2026-12-23 09:15", "2026-12-23 09:17"], [100, 110], [0, 5])})])
    assert "volume is zero" in context.evaluate(pd.Timestamp("2026-12-23 09:16", tz="Asia/Kolkata"))["vwap_reason"]
    assert "missing or invalid" in context.evaluate(pd.Timestamp("2026-12-23 09:18", tz="Asia/Kolkata"))["vwap_reason"]


def test_futures_duplicate_affects_only_its_minute_and_later():
    day = date(2026, 12, 23)
    context = FuturesVwapContext([(day, {"candles": _future(
        ["2026-12-23 09:15", "2026-12-23 09:16", "2026-12-23 09:16"], [100, 110, 120], [1, 1, 1])})])
    assert context.evaluate(pd.Timestamp("2026-12-23 09:16", tz="Asia/Kolkata"))["futures_vwap"] == 100
    result = context.evaluate(pd.Timestamp("2026-12-23 09:17", tz="Asia/Kolkata"))
    assert result["futures_vwap"] is None
    assert "missing or invalid" in result["vwap_reason"]


def test_pcr_change_requires_same_expiry_and_exact_observed_universe():
    day = date(2026, 12, 23)
    times = ["2026-12-23 09:19", "2026-12-23 09:24", "2026-12-23 09:29"]
    data = _options(times, [(100, 200), (200, 300), (100, 100)])
    extra = _options([times[2]], [(100, 100)], strike=24100)
    context = OptionInterestContext([(day, {"candidates": [("2026-12-29", pd.concat([data, extra]))]})], 5)
    first = context.evaluate(pd.Timestamp("2026-12-23 09:20", tz="Asia/Kolkata"))
    second = context.evaluate(pd.Timestamp("2026-12-23 09:25", tz="Asia/Kolkata"))
    changed = context.evaluate(pd.Timestamp("2026-12-23 09:30", tz="Asia/Kolkata"))
    assert first["pcr"] == 2 and first["pcr_change"] is None
    assert second["pcr"] == 1.5 and second["pcr_change"] == -0.5
    assert changed["pcr"] == 1 and changed["pcr_change"] is None
    assert changed["pcr_strikes"] == [24000, 24100]
    assert changed["pcr_coverage"] == "unverified"


def test_pcr_exposes_different_observed_call_and_put_strike_coverage():
    day = date(2026, 12, 23)
    initial = _options(["2026-12-23 09:19"], [(100, 200)])
    extra = pd.DataFrame([{"datetime": pd.Timestamp("2026-12-23 09:19"),
                           "strike": 24100, "option_type": "PE", "open_interest": 100}])
    context = OptionInterestContext([(day, {"candidates": [("2026-12-29", pd.concat([initial, extra]))]})], 5)
    snapshot = context.evaluate(pd.Timestamp("2026-12-23 09:20", tz="Asia/Kolkata"))
    assert snapshot["pcr"] == 3
    assert snapshot["pcr_call_strikes"] == [24000]
    assert snapshot["pcr_put_strikes"] == [24000, 24100]
    assert snapshot["pcr_coverage"] == "unverified"


def test_pcr_rejects_missing_previously_observed_contract_and_zero_call_oi():
    day = date(2026, 12, 23)
    initial = _options(["2026-12-23 09:19"], [(100, 200)])
    missing = pd.DataFrame([{"datetime": pd.Timestamp("2026-12-23 09:24"),
                             "strike": 24000, "option_type": "PE", "open_interest": 300}])
    zero = _options(["2026-12-23 09:29"], [(0, 300)])
    context = OptionInterestContext([(day, {"candidates": [("2026-12-29", pd.concat([initial, missing, zero]))]})], 5)
    assert "no current candle" in context.evaluate(pd.Timestamp("2026-12-23 09:25", tz="Asia/Kolkata"))["pcr_reason"]
    assert "zero" in context.evaluate(pd.Timestamp("2026-12-23 09:30", tz="Asia/Kolkata"))["pcr_reason"]


def test_nearest_expiry_changes_only_after_its_first_observed_snapshot():
    day = date(2026, 12, 23)
    later = _options(["2026-12-23 09:19", "2026-12-23 09:24"], [(100, 200), (100, 200)])
    nearer = _options(["2026-12-23 09:24"], [(100, 300)])
    context = OptionInterestContext([(day, {"candidates": [("2026-12-29", nearer), ("2027-01-05", later)]})], 5)
    assert context.evaluate(pd.Timestamp("2026-12-23 09:20", tz="Asia/Kolkata"))["pcr_expiry"] == "2027-01-05"
    second = context.evaluate(pd.Timestamp("2026-12-23 09:25", tz="Asia/Kolkata"))
    assert second["pcr_expiry"] == "2026-12-29"
    assert second["pcr_change"] is None


def test_missing_snapshot_and_missing_open_interest_are_reported():
    day = date(2026, 12, 23)
    nearer = _options(["2026-12-23 09:19", "2026-12-23 09:29"], [(100, 200), (None, 300)])
    later = _options(["2026-12-23 09:24"], [(100, 100)])
    context = OptionInterestContext([(day, {"candidates": [("2026-12-29", nearer), ("2027-01-05", later)]})], 5)
    missing = context.evaluate(pd.Timestamp("2026-12-23 09:25", tz="Asia/Kolkata"))
    assert missing["pcr"] is None
    assert missing["pcr_as_of"] is None
    assert "No current snapshot" in missing["pcr_reason"]
    invalid = context.evaluate(pd.Timestamp("2026-12-23 09:30", tz="Asia/Kolkata"))
    assert invalid["pcr"] is None
    assert "missing or invalid" in invalid["pcr_reason"]


def test_adapter_reads_saved_futures_and_options_without_greeks(tmp_path):
    store = OptionDataStore(tmp_path)
    symbol, expiry = "NSE:NIFTY50-INDEX", "2026-12-29"
    future = "NSE:NIFTY26DECFUT"
    call, put = "NSE:NIFTY26D2924000CE", "NSE:NIFTY26D2924000PE"
    store.save_contracts(symbol, expiry, {"futures": [future], "options": [call, put]})
    timestamp = int(pd.Timestamp("2026-12-23 09:15", tz="Asia/Kolkata").timestamp())
    store.save_candles(symbol, expiry, future, {
        "columns": ["timestamp", "open", "high", "low", "close", "volume"],
        "candles": [[timestamp, 100, 100, 100, 100, 10]],
    })
    for contract, interest in ((call, 100), (put, 200)):
        store.save_candles(symbol, expiry, contract, {
            "columns": ["timestamp", "open", "high", "low", "close", "volume", "open_interest"],
            "candles": [[timestamp, 10, 10, 10, 10, 10, interest]],
        })
    adapter = HistoricalDerivativeAdapter(store, symbol)
    day = date(2026, 12, 23)
    futures = FuturesVwapContext(adapter.futures(day, day))
    options = OptionInterestContext(adapter.options(day, day, 1), 1)
    as_of = pd.Timestamp("2026-12-23 09:16", tz="Asia/Kolkata")
    assert futures.evaluate(as_of)["futures_vwap"] == 100
    assert options.evaluate(as_of)["pcr"] == 2
    unavailable = FuturesVwapContext(adapter.futures(day, day, "2027-01-05")).evaluate(as_of)
    assert unavailable["futures_vwap"] is None
    assert unavailable["futures_expiry"] == "2027-01-05"
    unavailable_option = OptionInterestContext(adapter.options(day, day, 1, "2027-01-05"), 1).evaluate(as_of)
    assert unavailable_option["pcr"] is None
    assert unavailable_option["pcr_expiry"] == "2027-01-05"
