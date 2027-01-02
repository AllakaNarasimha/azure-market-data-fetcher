import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from http.server import HTTPServer

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from history_option_data import OptionDataStore
from history_option_data.storage.chain_server import ChainApi, VIEWER_DIR, _data_paths, build_api, is_running, make_handler, serve
from history_option_data.storage.download_queue import DownloadQueue
from history_option_data.storage.duckdb_reader import OptionDataReader
from history_option_data.storage.layout import symbol_folder
from history_option_data.storage.lot_size import underlying_name
from history_option_data.storage.option_chain_view import OptionChainView
from history_option_data.storage.strike_selector import Leg

SYMBOL = "NSE:NIFTY50-INDEX"
INDIA_VIX = "NSE:INDIAVIX-INDEX"
EXPIRY = "2026-12-08"
MINUTES = ["2026-12-07 09:15", "2026-12-07 09:16", "2026-12-07 09:17"]
SPOTS = [24040.0, 24060.0, 24080.0]
# contract -> (close at the first minute, open interest at the first minute); close rises 10 and OI 100 each minute
CONTRACTS = {
    "NSE:NIFTY26D0824000CE": (100, 1000), "NSE:NIFTY26D0824000PE": (80, 2000),
    "NSE:NIFTY26D0824100CE": (60, 3000), "NSE:NIFTY26D0824100PE": (120, 500),
}
GREEK_COLUMNS = ["timestamp", "open", "high", "low", "close", "volume", "open_interest", "implied_volatility", "delta", "gamma", "theta", "vega"]


def _epoch(minute: str) -> int:
    return int(pd.Timestamp(minute, tz="Asia/Kolkata").timestamp())


def _contract_response(contract: str, close: int, oi: int) -> dict:
    delta = 0.5 if contract.endswith("CE") else -0.5
    rows = [
        [_epoch(minute), close + 10 * i - 1, close + 10 * i + 2, close + 10 * i - 2, close + 10 * i, 10 + i, oi + 100 * i,
         15 + 0.5 * i, delta, 0.001, -5, 2]
        for i, minute in enumerate(MINUTES)
    ]
    return {"s": "ok", "columns": GREEK_COLUMNS, "candles": rows}


@pytest.fixture
def store(tmp_path):
    store = OptionDataStore(tmp_path / "options")
    for contract, (close, oi) in CONTRACTS.items():
        store.save_candles(SYMBOL, EXPIRY, contract, _contract_response(contract, close, oi))
    store.save_candles(SYMBOL, EXPIRY, "NSE:NIFTY26DECFUT", {"s": "ok", "columns": GREEK_COLUMNS[:7], "candles": [[_epoch(MINUTES[0]), 1, 1, 1, 1, 1, 1]]})
    store.expiry_manifest(SYMBOL, EXPIRY, "2026-08-31", EXPIRY).save()
    return store


@pytest.fixture
def reader(store, tmp_path):
    underlying = symbol_folder(tmp_path / "underlying", SYMBOL) / "interval=1" / "year=2026" / "month=12"
    underlying.mkdir(parents=True)
    pd.DataFrame({"_datetime": pd.to_datetime(MINUTES), "close": SPOTS}).to_parquet(underlying / "part-0.parquet", compression="zstd")
    return OptionDataReader(store, tmp_path / "underlying")


def test_expiries_strikes_and_trading_days_ignore_futures(reader):
    assert reader.expiries(SYMBOL) == [EXPIRY]
    assert reader.strikes(SYMBOL, EXPIRY) == [24000, 24100]
    assert reader.trading_days(SYMBOL, EXPIRY) == [date(2026, 12, 7)]


def test_spot_is_the_last_close_at_or_before_the_time(reader):
    assert reader.spot(SYMBOL, "2026-12-07 09:16:30") == 24060.0
    assert reader.spot(SYMBOL, "2026-12-07 09:00") is None


def test_market_regime_expiry_choices_require_saved_candles_in_range(reader, store, monkeypatch):
    from history_option_data.storage import chain_server

    monkeypatch.setattr(chain_server, "validate_request", lambda symbol, start, end: (symbol, start, end))
    for expiry, contract in (("2026-12-15", "NSE:NIFTY26D1524000CE"),
                             ("2027-04-30", "NSE:NIFTY27APR24000CE")):
        store.save_candles(SYMBOL, expiry, contract, _contract_response(contract, 100, 1000))
    api = ChainApi(reader, OptionChainView(reader), store)
    try:
        choices = api.market_regime_expiries(SYMBOL, "2026-12-07", "2026-12-07")
        assert choices == {"futures": [EXPIRY], "options": [EXPIRY, "2026-12-15"]}
        assert api.market_regime_expiries(SYMBOL, "2026-12-01", "2026-12-01") == {
            "futures": [], "options": [],
        }
        assert api.market_regime_expiries(SYMBOL, "2026-12-09", "2026-12-09") == {
            "futures": [], "options": [],
        }
    finally:
        api.close()


def test_market_regime_api_replays_saved_candles_without_trading(reader, store, monkeypatch):
    pytest.importorskip("tradingview_indicators")
    from history_option_data.storage import chain_server

    folder = symbol_folder(reader.underlying_dir, SYMBOL) / "interval=1" / "year=2026" / "month=12"
    pd.DataFrame({
        "_datetime": pd.to_datetime(MINUTES),
        "open": SPOTS, "high": SPOTS, "low": SPOTS, "close": SPOTS,
    }).to_parquet(folder / "part-0.parquet")
    monkeypatch.setattr(chain_server, "validate_request", lambda symbol, start, end: (symbol, start, end))
    api = ChainApi(reader, OptionChainView(reader), store)
    try:
        monkeypatch.setattr(api, "download_symbols", lambda: [])
        assert SYMBOL in api.market_regime_symbols()
        result = api.market_regime(SYMBOL, "2026-12-07", "2026-12-07")

        assert result["rows"] == []
        assert result["availability"]["days"][0]["status"] == "unavailable"
        assert result["availability"]["days"][0]["skipped"] == 75
        json.dumps(result, allow_nan=False)
        hourly = api.market_regime(SYMBOL, "2026-12-07", "2026-12-07", interval="60")
        assert hourly["interval"] == 60
        assert hourly["availability"]["days"][0]["skipped"] == 6
        with pytest.raises(ValueError, match="Interval must"):
            api.market_regime(SYMBOL, "2026-12-07", "2026-12-07", interval="7")
    finally:
        api.close()


def test_market_regime_refreshes_saved_partial_checks_and_skips_invalid_periods(reader, store, monkeypatch):
    pytest.importorskip("tradingview_indicators")
    from history_option_data.storage import chain_server

    folder = symbol_folder(reader.underlying_dir, SYMBOL) / "interval=1" / "year=2026" / "month=12"
    times = pd.DatetimeIndex([])
    for day in ("2026-12-21", "2026-12-22", "2026-12-23"):
        times = times.append(pd.date_range(f"{day} 09:15", periods=375, freq="min"))
    close = pd.Series(range(len(times)), dtype="float64") * 0.1 + 20000
    complete = pd.DataFrame({"_datetime": times, "open": close, "high": close + 2,
                             "low": close - 2, "close": close + 0.5})
    complete[complete["_datetime"] != pd.Timestamp("2026-12-23 12:01")].to_parquet(folder / "part-0.parquet")
    monkeypatch.setattr(chain_server, "validate_request", lambda symbol, start, end: (symbol, start, end))
    api = ChainApi(reader, OptionChainView(reader), store)
    try:
        result = api.market_regime(SYMBOL, "2026-12-23", "2026-12-23")
        day = result["availability"]["days"][0]
        assert day["status"] == "partial"
        assert len(result["rows"]) == day["usable"]
        assert all(row["data_quality"]["core_valid"] for row in result["rows"])
        assert "12:01" in day["missing_required"][0]["examples"][0]
        assert any(item["key"] == "vix" for item in day["missing_optional"])

        saved = api.market_regime(SYMBOL, "2026-12-23", "2026-12-23", mode="saved")
        assert saved["availability"]["days"][0]["status"] == "partial"
        complete.to_parquet(folder / "part-0.parquet")
        checked = api.market_regime(SYMBOL, "2026-12-23", "2026-12-23", mode="check")
        assert checked["rows"] == []
        assert checked["availability"]["days"][0]["status"] == "available"
        saved = api.market_regime(SYMBOL, "2026-12-23", "2026-12-23", mode="saved")
        assert saved["availability"]["days"][0]["status"] == "available"
    finally:
        api.close()


def test_market_regime_reports_missing_symbol_history(reader, store, monkeypatch):
    pytest.importorskip("tradingview_indicators")
    from history_option_data.storage import chain_server

    monkeypatch.setattr(chain_server, "validate_request", lambda symbol, start, end: (symbol, start, end))
    api = ChainApi(reader, OptionChainView(reader), store)
    try:
        result = api.market_regime("NSE:MISSING-EQ", "2026-12-23", "2026-12-23", mode="check")
        assert result["availability"]["days"][0]["status"] == "unavailable"
        assert result["availability"]["days"][0]["missing_required"][0]["key"] == "candle"
    finally:
        api.close()


def test_option_chain_has_one_row_per_strike_with_the_last_values_at_the_time(reader):
    chain = reader.chain_snapshot(SYMBOL, EXPIRY, "2026-12-07 09:16")

    row = chain.set_index("strike").loc[24000]
    assert chain["strike"].tolist() == [24000, 24100]
    assert (row["ce_ltp"], row["pe_ltp"], row["ce_oi"], row["pe_oi"]) == (110, 90, 1100, 2100)
    assert (row["ce_iv"], row["ce_delta"], row["pe_delta"], row["ce_theta"], row["pe_vega"]) == (15.5, 0.5, -0.5, -5, 2)


def test_active_history_with_null_greeks_is_viewable_even_when_futures_are_saved_first(reader, store):
    from history_option_data.storage.catalog import option_day_expiries

    expiry = "2026-12-29"
    store.save_candles(SYMBOL, expiry, "NSE:NIFTY26DECFUT", {
        "columns": GREEK_COLUMNS[:7], "candles": [[_epoch(MINUTES[0]), 1, 1, 1, 1, 1, 1]],
    })
    contract = "NSE:NIFTY26D2924000CE"
    store.save_candles(SYMBOL, expiry, contract, {
        "columns": GREEK_COLUMNS, "candles": [[_epoch(MINUTES[0]), 10, 11, 9, 10, 5, 100, *([None] * 5)]],
    })
    store.expiry_manifest(SYMBOL, expiry, "2026-12-07", "2026-12-07").save()
    assert expiry in reader.expiries(SYMBOL)
    assert option_day_expiries(store, SYMBOL)["2026-12-07"] == [EXPIRY, expiry]
    row = reader.chain_snapshot(SYMBOL, expiry, MINUTES[0]).iloc[0]
    assert row["ce_ltp"] == 10
    assert pd.isna(row["ce_iv"])
    from history_option_data.storage.catalog import trading_day_availability
    availability = trading_day_availability(store, reader.underlying_dir, SYMBOL, "2026-12-07", "2026-12-07")[0]
    assert availability["greeks_status"] == "unavailable"
    assert availability["options_without_greeks"] == 1


def test_availability_retry_reasons_follow_atm_window_and_current_saved_gaps(reader, store):
    from history_option_data.storage.catalog import trading_day_availability

    in_range, outside = "NSE:NIFTY26D0824000CE", "NSE:NIFTY26D0824100CE"
    saved = store.expiry_manifest(SYMBOL, EXPIRY, "2026-08-31", EXPIRY)
    for contract in (in_range, outside):
        response = _contract_response(contract, *CONTRACTS[contract])
        response["candles"][0][8] = None
        store.save_candles(SYMBOL, EXPIRY, contract, response)
        fingerprint = store.greek_gap_fingerprint(SYMBOL, EXPIRY, contract, "2026-12-07", "2026-12-07")
        saved.record_greek_retry(contract, "2026-12-07", "2026-12-07", fingerprint)
    saved.save()

    active_expiry, active = "2026-12-29", "NSE:NIFTY26D2924000CE"
    store.save_contracts(SYMBOL, active_expiry, {"options": [active], "futures": [], "history_source": "history"})
    active_response = _contract_response(active, 10, 100)
    active_response["candles"][0][8] = None
    store.save_candles(SYMBOL, active_expiry, active, active_response)
    store.expiry_manifest(SYMBOL, active_expiry, "2026-12-07", "2026-12-07").save()

    def check():
        return trading_day_availability(store, reader.underlying_dir, SYMBOL, "2026-12-07", "2026-12-07",
                                        greek_strikes_each_side=0)[0]

    day = check()
    assert day["options_without_greeks"] == 2
    assert day["options_no_improvement"] == 1
    assert day["options_greeks_not_provided"] == 1
    details = {row["expiry"]: row for row in day["expiry_details"]}
    assert details[EXPIRY]["options_no_improvement"] == 1
    assert details[active_expiry]["options_greeks_not_provided"] == 1

    changed = _contract_response(in_range, *CONTRACTS[in_range])
    changed["candles"][0][8:10] = [None, None]
    store.save_candles(SYMBOL, EXPIRY, in_range, changed)
    assert check()["options_no_improvement"] == 0


def test_chain_snapshot_is_saved_as_zstd_parquet_named_by_symbol_expiry_and_time(reader, tmp_path):
    file = reader.save_chain_snapshot(SYMBOL, EXPIRY, "2026-12-07 09:16", tmp_path / "snapshots")

    assert file.name == "NSE_NIFTY50_INDEX_2026-12-08_20261207_091600.parquet"
    assert pq.ParquetFile(file).metadata.row_group(0).column(0).compression == "ZSTD"
    assert pd.read_parquet(file)["strike"].tolist() == [24000, 24100]


def test_chain_api_serves_the_option_chain_object_and_its_dropdown_lists(reader, store):
    api = ChainApi(reader, OptionChainView(reader), store)

    assert api.symbols() == [SYMBOL]
    assert api.expiries(SYMBOL) == [EXPIRY]
    assert api.days(SYMBOL, EXPIRY) == ["2026-12-07"]
    assert api.minutes(SYMBOL, EXPIRY, "2026-12-07") == ["09:15", "09:16", "09:17"]
    chain = api.chain(SYMBOL, "2026-12-07 09:16", EXPIRY, each="0", greeks="1")
    assert [row["strike"] for row in chain["rows"]] == [24000, 24100]
    assert json.dumps(chain)


def test_download_symbols_include_configured_and_saved_symbols_without_chains(reader, store, monkeypatch):
    monkeypatch.setattr("history_option_data.storage.chain_server.EnvConfig.watchlist_symbols",
                        lambda: ["NIFTY", "SBIN", "sbin", "INDIAVIX"])
    store.history_folder("NSE:INFY-EQ", EXPIRY).mkdir(parents=True, exist_ok=True)
    api = ChainApi(reader, OptionChainView(reader), store)
    try:
        assert api.download_symbols() == [SYMBOL, INDIA_VIX, "NSE:INFY-EQ", "NSE:SBIN-EQ"]
        assert api.symbols() == [SYMBOL]
    finally:
        api.close()


def test_download_symbol_selector_works_with_an_empty_store(tmp_path, monkeypatch):
    monkeypatch.setattr("history_option_data.storage.chain_server.EnvConfig.watchlist_symbols", lambda: ["NIFTY"])
    store = OptionDataStore(tmp_path / "empty")
    reader = OptionDataReader(store)
    api = ChainApi(reader, OptionChainView(reader), store)
    try:
        assert api.download_symbols() == [SYMBOL]
        assert api.symbols() == []
    finally:
        api.close()


def _selector_days(api, symbol):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        result = api.selector(symbol)
        if result["state"] == "complete":
            return result["days"]
        time.sleep(0.01)
    pytest.fail("Selector scan did not finish")


def _save_option_day(store, symbol, expiry, contract, day):
    response = _contract_response(contract, 100, 1000)
    response["candles"] = [response["candles"][0]]
    response["candles"][0][0] = _epoch(f"{day} 09:15")
    store.save_candles(symbol, expiry, contract, response)
    store.expiry_manifest(symbol, expiry, "2026-01-01", expiry).save()


def test_symbol_lists_prioritize_nifty_and_banknifty_before_alphabetical_stocks(reader, store, monkeypatch):
    monkeypatch.setattr("history_option_data.storage.chain_server.EnvConfig.watchlist_symbols",
                        lambda: ["SBIN", "BANKNIFTY", "AXISBANK", "NIFTY"])
    banknifty = "NSE:NIFTYBANK-INDEX"
    axis, sbin = "NSE:AXISBANK-EQ", "NSE:SBIN-EQ"
    for symbol in (banknifty, axis, sbin):
        _save_option_day(store, symbol, EXPIRY, "NSE:TEST26D081000CE", "2026-12-07")
    api = ChainApi(reader, OptionChainView(reader), store)
    try:
        expected = [SYMBOL, banknifty, axis, sbin]
        assert api.symbols() == expected
        assert api.download_symbols() == expected
    finally:
        api.close()


def test_india_vix_availability_reads_saved_index_candles_without_expiry_discovery(reader, store):
    folder = symbol_folder(reader.underlying_dir, INDIA_VIX) / "interval=1" / "year=2026" / "month=12"
    folder.mkdir(parents=True)
    pd.DataFrame({"_datetime": pd.to_datetime(["2026-12-07 09:15"])}).to_parquet(folder / "part-0.parquet")

    def discover(*args):
        pytest.fail("India VIX must not request option expiries")

    api = ChainApi(reader, OptionChainView(reader), store, expiry_discovery=discover)
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            response = api.availability("INDIAVIX", "2026-12-07", "2026-12-08")
            if response["state"] == "complete":
                break
            time.sleep(0.01)
        else:
            pytest.fail("India VIX availability check did not finish")
        assert response == {"state": "complete", "history_only": True, "days": [
            {"day": "2026-12-07", "underlying": True}, {"day": "2026-12-08", "underlying": False},
        ]}
    finally:
        api.close()


def test_selector_indexes_only_observed_unexpired_option_days_for_each_symbol(reader, store):
    other_expiry = "2026-12-10"
    _save_option_day(store, SYMBOL, EXPIRY, "NSE:NIFTY26D0824200CE", "2026-12-08")
    _save_option_day(store, SYMBOL, other_expiry, "NSE:NIFTY26D1024000CE", "2026-12-09")
    _save_option_day(store, SYMBOL, other_expiry, "NSE:NIFTY26D1024200PE", "2026-12-07")
    _save_option_day(store, SYMBOL, "2026-12-06", "NSE:NIFTY26D0624000CE", "2026-12-07")
    _save_option_day(store, "NSE:SBIN-EQ", other_expiry, "NSE:SBIN26D101000CE", "2026-12-07")
    _save_option_day(store, "NSE:EMPTY-EQ", other_expiry, "NSE:EMPTY26D10FUT", "2026-12-07")
    store.expiry_manifest(SYMBOL, "2026-12-12", "2026-01-01", "2026-12-12").save()
    no_greeks = _contract_response("NSE:NIFTY26D1124000CE", 100, 1000)
    no_greeks["columns"] = no_greeks["columns"][:7]
    no_greeks["candles"] = [candle[:7] for candle in no_greeks["candles"]]
    store.save_candles(SYMBOL, "2026-12-11", "NSE:NIFTY26D1124000CE", no_greeks)
    store.expiry_manifest(SYMBOL, "2026-12-11", "2026-01-01", "2026-12-11").save()
    api = ChainApi(reader, OptionChainView(reader), store)
    try:
        assert _selector_days(api, SYMBOL) == {
            "2026-12-07": [EXPIRY, other_expiry],
            "2026-12-08": [EXPIRY],
            "2026-12-09": [other_expiry],
        }
        assert _selector_days(api, "NSE:SBIN-EQ") == {"2026-12-07": [other_expiry]}
        assert _selector_days(api, "NSE:EMPTY-EQ") == {}
        with pytest.raises(ValueError, match="Unknown symbol"):
            api.selector("../unknown")
        assert api.days(SYMBOL, EXPIRY) == ["2026-12-07", "2026-12-08"]
        assert EXPIRY in api.expiries(SYMBOL)
    finally:
        api.close()


def test_selector_propagates_corrupt_option_files(reader, store):
    file = store.history_folder(SYMBOL, EXPIRY) / "NSE_NIFTY26D0824000PE.parquet"
    file.write_bytes(b"corrupt")
    api = ChainApi(reader, OptionChainView(reader), store)
    try:
        with pytest.raises(RuntimeError, match="Failed to scan saved option data") as error:
            _selector_days(api, SYMBOL)
        assert isinstance(error.value.__cause__, pa.ArrowInvalid)
    finally:
        api.close()


def test_selector_replaces_an_inflight_scan_after_queue_changes(reader, store, tmp_path, monkeypatch):
    started, release = threading.Event(), threading.Event()
    calls = []

    def scan(*args):
        calls.append(1)
        if len(calls) == 1:
            started.set()
            assert release.wait(5)
            return {"2026-12-01": [EXPIRY]}
        return {"2026-12-07": [EXPIRY]}

    monkeypatch.setattr("history_option_data.storage.catalog.option_day_expiries", scan)
    api = ChainApi(reader, OptionChainView(reader), store)
    api.queue = DownloadQueue(store.root, tmp_path / "queue-underlying", lambda *args: None, start_worker=False)
    try:
        api.refresh_if_changed()
        assert api.selector(SYMBOL)["state"] == "pending"
        assert started.wait(2)
        api.queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")
        api.refresh_if_changed()
        assert api.selector(SYMBOL)["state"] == "pending"
        release.set()
        assert _selector_days(api, SYMBOL) == {"2026-12-07": [EXPIRY]}
        assert len(calls) == 2
    finally:
        release.set()
        api.queue.close()
        api.close()


def test_selector_remains_available_during_continuous_download_progress(reader, store, tmp_path, monkeypatch):
    first_started, first_release, first_returning = threading.Event(), threading.Event(), threading.Event()
    next_started, next_release = threading.Event(), threading.Event()
    scans = []
    job = {"id": 1, "state": "running", "calls": 0}

    def scan(*args):
        scans.append(1)
        if len(scans) == 1:
            first_started.set()
            assert first_release.wait(5)
            first_returning.set()
        else:
            next_started.set()
            assert next_release.wait(5)
            return {"2026-12-07": [EXPIRY, "2026-12-10"]}
        return {"2026-12-07": [EXPIRY]}

    monkeypatch.setattr("history_option_data.storage.catalog.option_day_expiries", scan)
    api = ChainApi(reader, OptionChainView(reader), store)
    api.queue = DownloadQueue(store.root, tmp_path / "queue-underlying", lambda *args: None, start_worker=False)
    monkeypatch.setattr(api.queue, "jobs", lambda: [job.copy()])
    try:
        api.refresh_if_changed()
        assert api.selector(SYMBOL)["state"] == "pending"
        assert first_started.wait(2)
        for count in range(1, 4):
            job["calls"] = count
            api.refresh_if_changed()
            assert api.selector(SYMBOL)["state"] == "pending"

        first_release.set()
        assert first_returning.wait(2)
        deadline = time.monotonic() + 2
        result = {"state": "pending"}
        while time.monotonic() < deadline and result["state"] == "pending":
            job["calls"] += 1
            api.refresh_if_changed()
            result = api.selector(SYMBOL)
            time.sleep(0.01)
        assert result == {"state": "complete", "days": {"2026-12-07": [EXPIRY]}}
        assert next_started.wait(2)
        job["calls"] += 1
        api.refresh_if_changed()
        assert api.selector(SYMBOL) == result
        next_release.set()
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            result = api.selector(SYMBOL)
            if result["days"]["2026-12-07"] == [EXPIRY, "2026-12-10"]:
                break
            time.sleep(0.01)
        assert result["days"]["2026-12-07"] == [EXPIRY, "2026-12-10"]
    finally:
        first_release.set()
        next_release.set()
        api.queue.close()
        api.close()


def test_selector_reports_a_failed_background_refresh(reader, store, tmp_path, monkeypatch, caplog):
    job = {"id": 1, "state": "running", "calls": 0}
    scans = []

    def scan(*args):
        scans.append(1)
        if len(scans) == 2:
            raise OSError("scan failed")
        return {"2026-12-07": [EXPIRY]}

    monkeypatch.setattr("history_option_data.storage.catalog.option_day_expiries", scan)
    api = ChainApi(reader, OptionChainView(reader), store)
    api.queue = DownloadQueue(store.root, tmp_path / "queue-underlying", lambda *args: None, start_worker=False)
    monkeypatch.setattr(api.queue, "jobs", lambda: [job.copy()])
    try:
        api.refresh_if_changed()
        assert _selector_days(api, SYMBOL) == {"2026-12-07": [EXPIRY]}
        job["calls"] += 1
        api.refresh_if_changed()
        assert api.selector(SYMBOL)["state"] == "complete"
        deadline = time.monotonic() + 2
        with pytest.raises(RuntimeError, match="Failed to scan saved option data") as error:
            while time.monotonic() < deadline:
                api.selector(SYMBOL)
                time.sleep(0.01)
        assert isinstance(error.value.__cause__, OSError)
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline and "Option expiry scan failed: scan failed" not in caplog.text:
            time.sleep(0.01)
        assert "Option expiry scan failed: scan failed" in caplog.text
        assert _selector_days(api, SYMBOL) == {"2026-12-07": [EXPIRY]}
    finally:
        api.queue.close()
        api.close()


def test_selector_refreshes_after_saved_data_and_queue_change(reader, store, tmp_path):
    api = ChainApi(reader, OptionChainView(reader), store)
    api.queue = DownloadQueue(store.root, tmp_path / "queue-underlying", lambda *args: None, start_worker=False)
    try:
        api.refresh_if_changed()
        assert _selector_days(api, SYMBOL) == {"2026-12-07": [EXPIRY]}
        _save_option_day(store, SYMBOL, "2026-12-10", "NSE:NIFTY26D1024000CE", "2026-12-09")
        api.queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")
        api.refresh_if_changed()
        assert _selector_days(api, SYMBOL) == {
            "2026-12-07": [EXPIRY], "2026-12-09": ["2026-12-10"],
        }
    finally:
        api.queue.close()
        api.close()


def test_slow_selector_scan_does_not_block_queue_controls(reader, store, tmp_path, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def scan(*args):
        started.set()
        assert release.wait(5)
        return {}

    monkeypatch.setattr("history_option_data.storage.catalog.option_day_expiries", scan)
    api = ChainApi(reader, OptionChainView(reader), store)
    api.queue = DownloadQueue(store.root, tmp_path / "queue-underlying", lambda *args: None, start_worker=False)
    job = api.queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")
    server = HTTPServer(("127.0.0.1", 0), make_handler(api))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(f"{base}/api/selector?symbol=NSE%3ANIFTY50-INDEX", timeout=2) as response:
            assert json.load(response)["state"] == "pending"
        assert started.wait(2)
        request = urllib.request.Request(
            f"{base}/api/jobs/{job['id']}/pause", data=b"{}",
            headers={"Content-Type": "application/json", "Origin": base},
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            assert json.load(response)["state"] == "paused"
    finally:
        release.set()
        server.shutdown()
        thread.join()
        server.server_close()
        api.queue.close()
        api.close()


def test_legacy_viewer_page_remains_self_contained():
    page = VIEWER_DIR.with_name("chain_viewer.html").read_text(encoding="utf-8")
    assert "<style>" in page and "<script>" in page
    assert 'id="download-form"' in page and 'id="strategy-form"' in page


def test_viewer_serves_page_with_its_static_files(reader, store, tmp_path, monkeypatch):
    from history_option_data.storage.chain_server import VENDOR_FILES

    for url in VENDOR_FILES:
        asset = tmp_path / url.rsplit("/", 1)[-1]
        asset.write_bytes(b"test asset")
        monkeypatch.setitem(VENDOR_FILES, url, asset)
    api = ChainApi(reader, OptionChainView(reader), store)
    server = HTTPServer(("127.0.0.1", 0), make_handler(api))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(f"{base}/", timeout=2) as response:
            page = response.read().decode("utf-8")
        assert 'href="/static/style.css"' in page
        assert '<script type="module" src="/static/main.js"' in page
        assert 'id="download-form"' in page and 'id="builder-form"' in page and 'id="research-form"' in page
        assert 'id="strategy-form"' not in page
        assert 'id="expiry-plan-table"' in page
        assert 'id="expiry-status"' not in page
        modules = ("main.js", "shared.js", "chain.js", "downloader.js", "download-tables.js", "expiry-plan.js",
                   "strategy-builder.js", "research-runner.js")
        for name, content_type in (("style.css", "text/css"), *((module, "text/javascript") for module in modules)):
            with urllib.request.urlopen(f"{base}/static/{name}", timeout=2) as response:
                assert response.headers.get_content_type() == content_type
                assert response.read()
        for name in ("bootstrap.min.css", "bootstrap.bundle.min.js", "jquery.min.js", "bootstrap-table.min.css",
                     "bootstrap-table.min.js", "bootstrap-table-filter-control.min.css",
                     "bootstrap-table-filter-control.min.js"):
            with urllib.request.urlopen(f"{base}/vendor/{name}", timeout=2) as response:
                assert response.headers.get_content_type() == ("text/css" if name.endswith(".css") else "text/javascript")
                assert response.read()
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"{base}/static/../chain_server.py", timeout=2)
        assert error.value.code == 404
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"{base}/vendor/package.json", timeout=2)
        assert error.value.code == 404
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        api.close()


def test_missing_viewer_dependency_returns_setup_instructions(reader, store, tmp_path, monkeypatch):
    from history_option_data.storage.chain_server import VENDOR_FILES

    monkeypatch.setitem(VENDOR_FILES, "/vendor/jquery.min.js", tmp_path / "missing.js")
    api = ChainApi(reader, OptionChainView(reader), store)
    server = HTTPServer(("127.0.0.1", 0), make_handler(api))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/vendor/jquery.min.js", timeout=2)
        assert error.value.code == 503
        assert b"npm ci" in error.value.read()
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        api.close()


def test_holidays_endpoint_uses_market_calendar(reader, store, monkeypatch):
    monkeypatch.setattr("schedulers.market_calendar.MarketCalendar.NSE_HOLIDAYS", ["2026-12-25"])
    api = ChainApi(reader, OptionChainView(reader), store)
    server = HTTPServer(("127.0.0.1", 0), make_handler(api))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/api/holidays", timeout=2) as response:
            assert json.load(response) == ["2026-12-25"]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        api.close()


def test_chain_api_adds_the_lot_size_of_the_symbol_and_expiry(reader, store):
    api = ChainApi(reader, OptionChainView(reader), store, lambda symbol, expiry: 65 if (symbol, expiry) == (SYMBOL, EXPIRY) else None)

    assert api.chain(SYMBOL, "2026-12-07 09:16", EXPIRY)["lot_size"] == 65
    assert ChainApi(reader, OptionChainView(reader), store).chain(SYMBOL, "2026-12-07 09:16", EXPIRY)["lot_size"] is None


def test_chain_api_tells_the_page_when_the_lot_size_is_todays_value(reader, store):
    api = ChainApi(reader, OptionChainView(reader), store, lambda symbol, expiry: 65, lambda symbol, expiry: True)

    assert api.chain(SYMBOL, "2026-12-07 09:16", EXPIRY)["lot_size_is_today_value"] is True
    assert ChainApi(reader, OptionChainView(reader), store).chain(SYMBOL, "2026-12-07 09:16", EXPIRY)["lot_size_is_today_value"] is False


@pytest.mark.parametrize(
    "symbol, name",
    [("NSE:NIFTY50-INDEX", "NIFTY"), ("NSE:NIFTYBANK-INDEX", "BANKNIFTY"), ("NSE:RELIANCE-EQ", "RELIANCE")],
)
def test_underlying_name_matches_the_fo_master(symbol, name):
    assert underlying_name(symbol) == name


def test_chain_server_answers_bad_requests_with_an_error_body(reader, store):
    server = HTTPServer(("127.0.0.1", 0), make_handler(ChainApi(reader, OptionChainView(reader), store)))
    threading.Thread(target=server.handle_request, daemon=True).start()
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/api/chain?symbol={SYMBOL}&expiry={EXPIRY}&at=2026-12-07%2009:16&each=-1")
    except urllib.error.HTTPError as error:
        assert error.code == 400
        assert "strikes_each_side" in json.loads(error.read())["error"]
    else:
        raise AssertionError("expected a 400 response")
    finally:
        server.server_close()


def test_chain_server_is_detected_so_a_second_start_does_not_launch_another(reader, store):
    server = HTTPServer(("127.0.0.1", 0), make_handler(ChainApi(reader, OptionChainView(reader), store)))
    threading.Thread(target=server.handle_request, daemon=True).start()
    try:
        assert is_running(server.server_port)
    finally:
        server.server_close()
    assert not is_running(server.server_port)


def test_viewer_defaults_to_local_settings_results_directory(tmp_path, monkeypatch):
    from local_runner import run_local

    root = tmp_path / "configured results"
    settings = tmp_path / "local.settings.json"
    settings.write_text('// Local settings may include comments\n' + json.dumps({"Values": {"LOCAL_RESULTS_DIR": str(root)}}), encoding="utf-8")
    monkeypatch.setattr(run_local, "ROOT", tmp_path)
    monkeypatch.delenv("LOCAL_RESULTS_DIR", raising=False)

    api = build_api()
    try:
        assert api.config()["store"] == str((root / "contracts" / "expiry-data").resolve())
        assert api.config()["underlying"] == str((root / "local_runner" / "history").resolve())
    finally:
        api.close()


def test_viewer_path_overrides_and_shell_precedence(tmp_path, monkeypatch):
    from local_runner import run_local

    (tmp_path / "local.settings.json").write_text(json.dumps({"Values": {"LOCAL_RESULTS_DIR": str(tmp_path / "file")}}), encoding="utf-8")
    monkeypatch.setattr(run_local, "ROOT", tmp_path)
    root = tmp_path / "environment"
    monkeypatch.setenv("LOCAL_RESULTS_DIR", str(root))
    custom_store = tmp_path / "custom-store"
    custom_underlying = tmp_path / "custom-underlying"

    assert _data_paths(None, None) == (root / "contracts" / "expiry-data", root / "local_runner" / "history")
    assert _data_paths(custom_store, None) == (custom_store, root / "local_runner" / "history")
    assert _data_paths(None, custom_underlying) == (root / "contracts" / "expiry-data", custom_underlying)
    (tmp_path / "local.settings.json").write_text("invalid json", encoding="utf-8")
    assert _data_paths(custom_store, custom_underlying) == (custom_store, custom_underlying)
    with pytest.raises(json.JSONDecodeError):
        _data_paths(None, None)


def test_viewer_resolves_relative_results_from_repository_and_uses_runner_fallback(tmp_path, monkeypatch):
    from local_runner import run_local

    monkeypatch.setattr(run_local, "ROOT", tmp_path)
    monkeypatch.setattr("local_runner.results_paths.Path.home", lambda: tmp_path / "home")
    monkeypatch.setenv("LOCAL_RESULTS_DIR", "relative-results")
    root = tmp_path / "relative-results"
    assert _data_paths() == (root / "contracts" / "expiry-data", root / "local_runner" / "history")

    monkeypatch.delenv("LOCAL_RESULTS_DIR")
    monkeypatch.setenv("OneDriveCommercial", str(tmp_path / "onedrive"))
    root = tmp_path / "onedrive" / "oidata" / "results"
    assert _data_paths() == (root / "contracts" / "expiry-data", root / "local_runner" / "history")

    monkeypatch.delenv("OneDriveCommercial")
    root = tmp_path / "results"
    assert _data_paths() == (root / "contracts" / "expiry-data", root / "local_runner" / "history")


def test_availability_reports_observed_data_without_claiming_complete_coverage(reader, store):
    api = ChainApi(reader, OptionChainView(reader), store)
    def available(start, end):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = api.availability("NIFTY", start, end)
            if result["state"] == "complete":
                return result["days"]
            time.sleep(0.01)
        pytest.fail("Availability check did not finish")

    try:
        days = available("2026-12-06", "2026-12-07")
        assert days[0]["status"] == "unknown"
        assert days[1]["status"] == "incomplete"
        assert days[1]["expiry_discovery_complete"] is False
        assert days[1]["underlying"] is True
        assert days[1]["options_with_greeks"] == 4
        assert days[1]["expiries"] == [EXPIRY]

        store.save_candles(SYMBOL, EXPIRY, "NSE:NIFTY26D0824200CE", {
            "s": "ok", "columns": GREEK_COLUMNS[:7], "candles": [[_epoch(MINUTES[0]), 1, 1, 1, 1, 1, 1]],
        })
        store.save_candles(SYMBOL, EXPIRY, "NSE:NIFTY26D0824300CE", {
            "s": "ok", "columns": GREEK_COLUMNS,
            "candles": [[_epoch(MINUTES[0]), 1, 1, 1, 1, 1, 1, None, .5, .1, -1, 1]],
        })
        day = available("2026-12-07", "2026-12-07")[0]
        assert day["status"] == "incomplete"
        assert day["options_without_greeks"] == 2
    finally:
        api.close()


def test_availability_checks_expected_expiries_only_within_each_days_99_day_window(reader, store):
    from datetime import timedelta
    from history_option_data.storage.catalog import trading_day_availability

    day = "2026-12-07"
    last = (date.fromisoformat(day) + timedelta(days=99)).isoformat()
    after = (date.fromisoformat(day) + timedelta(days=100)).isoformat()
    _save_option_day(store, SYMBOL, "2026-12-06", "NSE:NIFTY26D0624300CE", day)
    _save_option_day(store, SYMBOL, after, "NSE:NIFTY27M1824300CE", day)
    store.save_expiry_dates(SYMBOL, {
        "from": day, "to": last,
        "options": ["2026-12-06", EXPIRY, "2026-12-15", last, after], "futures": ["2026-12-09"],
    })
    result = trading_day_availability(store, reader.underlying_dir, SYMBOL, day, day)[0]
    assert result["expiry_from"] == day
    assert result["expiry_to"] == last
    assert result["expiries"] == [EXPIRY]
    assert result["expected_expiries"] == [EXPIRY, "2026-12-15", last]
    assert result["missing_expiries"] == ["2026-12-15", last]
    assert result["options_with_greeks"] == 4
    assert result["status"] == "incomplete"


def test_availability_reports_separate_status_for_each_expiry_on_the_selected_day(reader, store):
    from history_option_data.storage.catalog import trading_day_availability

    day, next_expiry, missing_expiry = "2026-12-07", "2026-12-29", "2027-01-25"
    store.save_contracts(SYMBOL, EXPIRY, {"options": list(CONTRACTS), "futures": []})
    next_contract = "NSE:NIFTY26D2924000CE"
    _save_option_day(store, SYMBOL, next_expiry, next_contract, day)
    store.save_contracts(SYMBOL, next_expiry, {
        "options": [next_contract, "NSE:NIFTY26D2924000PE"], "futures": [],
    })
    store.save_contracts(SYMBOL, missing_expiry, {
        "options": ["NSE:NIFTY27J2524000CE"], "futures": [],
    })
    discovery = {"from": day, "to": "2027-03-16",
                 "options": [EXPIRY, next_expiry, missing_expiry, "2027-03-17"], "futures": []}
    result = trading_day_availability(store, reader.underlying_dir, SYMBOL, day, day, discovery=discovery)[0]
    assert [(row["expiry"], row["status"], row["options_downloaded"], row["options_expected"])
            for row in result["expiry_details"]] == [
        (EXPIRY, "complete", 4, 4),
        (next_expiry, "partial", 1, 2),
        (missing_expiry, "not downloaded", 0, 1),
    ]
    assert result["expiry_details"][0]["options_with_greeks"] == 4
    assert result["expiry_details"][1]["options_with_greeks"] == 1


def test_greek_availability_uses_each_minutes_atm_and_configured_strike_count(reader, store):
    from history_option_data.storage.catalog import trading_day_availability

    low, high = "NSE:NIFTY26D0824000CE", "NSE:NIFTY26D0824100CE"
    low_response = _contract_response(low, *CONTRACTS[low])
    low_response["candles"][1][7] = None
    store.save_candles(SYMBOL, EXPIRY, low, low_response)
    high_response = _contract_response(high, *CONTRACTS[high])
    high_response["candles"][0][7] = None
    high_response["candles"][2][7] = None
    store.save_candles(SYMBOL, EXPIRY, high, high_response)
    far = "NSE:NIFTY26D0824200CE"
    response = _contract_response(far, 30, 200)
    for row in response["candles"]:
        row[7] = None
    store.save_candles(SYMBOL, EXPIRY, far, response)
    store.save_contracts(SYMBOL, EXPIRY, {"options": [*CONTRACTS, far], "futures": []})

    def check(count):
        return trading_day_availability(
            store, reader.underlying_dir, SYMBOL, "2026-12-07", "2026-12-07",
            greek_strikes_each_side=count,
        )[0]["expiry_details"][0]

    atm = check(0)
    assert (atm["options_with_greeks"], atm["options_without_greeks"], atm["options_unknown_greeks"]) == (3, 1, 0)
    assert (atm["status"], atm["options_downloaded"], atm["options_expected"]) == ("complete", 5, 5)
    wider = check(1)
    assert (wider["options_with_greeks"], wider["options_without_greeks"]) == (2, 3)
    assert (wider["status"], wider["options_downloaded"], wider["options_expected"]) == ("complete", 5, 5)


def test_greek_availability_is_unknown_when_a_candles_underlying_price_is_missing(reader, store):
    from history_option_data.storage.catalog import trading_day_availability

    far = "NSE:NIFTY26D0825000CE"
    store.save_candles(SYMBOL, EXPIRY, far, _contract_response(far, 20, 200))
    partition = symbol_folder(reader.underlying_dir, SYMBOL) / "interval=1" / "year=2026" / "month=12" / "part-0.parquet"
    pd.DataFrame({"_datetime": pd.to_datetime(MINUTES[:2]), "close": SPOTS[:2]}).to_parquet(partition)
    result = trading_day_availability(
        store, reader.underlying_dir, SYMBOL, "2026-12-07", "2026-12-07", greek_strikes_each_side=0,
    )[0]
    assert result["options_with_greeks"] == 0
    assert result["options_without_greeks"] == 0
    assert result["options_unknown_greeks"] == 4
    assert result["greek_window_complete"] is False
    assert result["expiry_details"][0]["greek_window_complete"] is False
    assert result["expiry_details"][0]["options_downloaded"] == 5
    assert result["greeks_status"] == "unknown"
    assert result["status"] == "incomplete"


def test_greek_availability_does_not_claim_coverage_without_underlying_data(tmp_path, store):
    from history_option_data.storage.catalog import trading_day_availability

    result = trading_day_availability(store, tmp_path / "empty-underlying", SYMBOL, "2026-12-07", "2026-12-07")[0]
    assert result["underlying"] is False
    assert result["status"] == "incomplete"
    assert result["greeks_status"] == "unknown"
    assert result["greek_window_complete"] is False
    assert result["expiry_details"][0]["options_downloaded"] == 4
    assert result["options_with_greeks"] == 0
    assert result["options_without_greeks"] == 0


def test_availability_rejects_invalid_greek_strike_counts(reader, store):
    api = ChainApi(reader, OptionChainView(reader), store)
    try:
        for value in ("-1", "1.5", "", "abc"):
            with pytest.raises(ValueError, match="Greek strike count"):
                api.availability("NIFTY", "2026-12-07", "2026-12-07", greek_strikes_each_side=value)
    finally:
        api.close()


def test_availability_restarts_an_inflight_check_when_strike_count_changes(reader, store, monkeypatch):
    started, release = threading.Event(), threading.Event()
    counts = []

    def check(*args, **kwargs):
        counts.append(kwargs["greek_strikes_each_side"])
        if len(counts) == 1:
            started.set()
            assert release.wait(5)
        return []

    monkeypatch.setattr("history_option_data.storage.catalog.trading_day_availability", check)
    api = ChainApi(reader, OptionChainView(reader), store)
    try:
        assert api.availability("NIFTY", "2026-12-07", "2026-12-07", greek_strikes_each_side="20")["state"] == "pending"
        assert started.wait(5)
        assert api.availability("NIFTY", "2026-12-07", "2026-12-07", greek_strikes_each_side="5")["state"] == "pending"
        release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            response = api.availability("NIFTY", "2026-12-07", "2026-12-07", greek_strikes_each_side="5")
            if response["state"] == "complete":
                break
            time.sleep(0.01)
        else:
            pytest.fail("Updated availability check did not finish")
        assert counts == [20, 5]
    finally:
        release.set()
        api.close()


def test_availability_does_not_claim_complete_without_a_contract_list(reader, store):
    from history_option_data.storage.catalog import trading_day_availability

    result = trading_day_availability(store, reader.underlying_dir, SYMBOL, "2026-12-07", "2026-12-07")[0]
    row = result["expiry_details"][0]
    assert row["expiry"] == EXPIRY
    assert row["status"] == "partial"
    assert row["options_downloaded"] == 4
    assert row["options_expected"] is None


def test_availability_does_not_count_an_expirys_candles_from_another_day(reader, store):
    from history_option_data.storage.catalog import trading_day_availability

    discovery = {"from": "2026-12-06", "to": "2027-03-16", "options": [EXPIRY], "futures": []}
    store.save_contracts(SYMBOL, EXPIRY, {"options": list(CONTRACTS), "futures": []})
    days = trading_day_availability(
        store, reader.underlying_dir, SYMBOL, "2026-12-06", "2026-12-07", discovery=discovery,
    )
    assert [(day["day"], day["expiry_details"][0]["status"], day["expiry_details"][0]["options_downloaded"])
            for day in days] == [("2026-12-06", "not downloaded", 0), ("2026-12-07", "complete", 4)]


def test_availability_does_not_claim_complete_when_expiry_discovery_is_missing(reader, store):
    from history_option_data.storage.catalog import trading_day_availability

    result = trading_day_availability(store, reader.underlying_dir, SYMBOL, "2026-12-07", "2026-12-07")[0]
    assert result["expiry_discovery_complete"] is False
    assert result["status"] == "incomplete"


@pytest.fixture
def enable_active_availability(monkeypatch):
    from history_option_data.storage import chain_jobs

    settings = chain_jobs.load_download_settings()
    monkeypatch.setattr(chain_jobs, "load_download_settings",
                        lambda: {**settings, "enable_non_expired_expiries": True})


@pytest.mark.parametrize("enabled", [False, True])
def test_availability_filters_saved_and_discovered_non_expired_expiries(reader, store, monkeypatch, enabled):
    from history_option_data.storage import catalog

    class FrozenDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 12, 14)

    monkeypatch.setattr(catalog, "date", FrozenDate)
    for expiry in ("2026-12-14", "2026-12-20"):
        _save_option_day(store, SYMBOL, expiry, "NSE:NIFTY24000CE", "2026-12-07")
    discovery = {"from": "2026-12-07", "to": "2026-12-13",
                 "options": [EXPIRY, "2026-12-14", "2026-12-20"],
                 "active_options": ["2026-12-14", "2026-12-20"],
                 "active_from": "2026-12-14", "active_to": "2027-03-16",
                 "active_fetched_on": "2026-12-14"}
    [result] = catalog.trading_day_availability(
        store, reader.underlying_dir, SYMBOL, "2026-12-07", "2026-12-07",
        discovery=discovery, enable_non_expired_expiries=enabled,
    )
    expected = [EXPIRY, "2026-12-14", "2026-12-20"] if enabled else [EXPIRY]
    assert result["expected_expiries"] == expected
    assert result["expiries"] == expected
    assert [row["expiry"] for row in result["expiry_details"]] == expected
    assert result["expiry_discovery_complete"] is True


def test_availability_uses_fresh_expiry_discovery_without_modifying_saved_data(reader, store, enable_active_availability):
    stored = {"from": "2026-01-01", "to": "2026-12-07", "options": [EXPIRY], "futures": []}
    store.save_expiry_dates(SYMBOL, stored)
    calls = []

    def discover(symbol, start, end):
        calls.append((symbol, start, end))
        return {**stored, "active_from": "2026-12-08", "active_to": "2027-03-16",
                "active_fetched_on": date.today().isoformat(),
                "active_options": ["2026-12-29", "2027-01-25", "2027-02-23"]}

    api = ChainApi(reader, OptionChainView(reader), store, expiry_discovery=discover)
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            response = api.availability("NIFTY", "2026-12-07", "2026-12-07")
            if response["state"] == "complete":
                break
            time.sleep(0.01)
        else:
            pytest.fail("Availability check did not finish")
        day = response["days"][0]
        assert day["expected_expiries"] == [EXPIRY, "2026-12-29", "2027-01-25", "2027-02-23"]
        assert day["missing_expiries"] == ["2026-12-29", "2027-01-25", "2027-02-23"]
        assert calls == [(SYMBOL, "2026-12-07", "2026-12-07")]
        assert store.load_expiry_dates(SYMBOL) == stored
    finally:
        api.close()


def test_availability_reports_discovery_failure(reader, store):
    def discover(*args):
        raise RuntimeError("Expiry discovery failed")

    api = ChainApi(reader, OptionChainView(reader), store, expiry_discovery=discover)
    try:
        deadline = time.monotonic() + 5
        with pytest.raises(RuntimeError, match="Expiry discovery failed"):
            while time.monotonic() < deadline:
                api.availability("NIFTY", "2026-12-07", "2026-12-07")
                time.sleep(0.01)
            pytest.fail("Discovery failure was not reported")
    finally:
        api.close()


def test_local_availability_refresh_reuses_discovery_and_detects_saved_contracts(reader, store, enable_active_availability):
    calls = []

    def discover(symbol, start, end):
        calls.append((symbol, start, end))
        return {"from": "2026-01-01", "to": "2027-03-16",
                "options": [EXPIRY, "2026-12-29"], "futures": []}

    api = ChainApi(reader, OptionChainView(reader), store, expiry_discovery=discover)

    def check(local):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            response = api.availability("NIFTY", "2026-12-07", "2026-12-07", local=local)
            if response["state"] == "complete":
                return response["days"][0]
            time.sleep(0.01)
        pytest.fail("Availability check did not finish")

    try:
        before = check("0")
        assert before["expiry_details"][1]["status"] == "not downloaded"
        _save_option_day(store, SYMBOL, "2026-12-29", "NSE:NIFTY26D2924000CE", "2026-12-07")
        after = check("1")
        assert after["expiry_details"][1]["status"] == "partial"
        assert after["expiry_details"][1]["options_downloaded"] == 1
        assert calls == [(SYMBOL, "2026-12-07", "2026-12-07")]
    finally:
        api.close()


def test_local_availability_uses_saved_discovery_without_calling_broker(reader, store, enable_active_availability):
    store.save_expiry_dates(SYMBOL, {"from": "2026-01-01", "to": "2027-03-16",
                                     "options": [EXPIRY, "2026-12-29"], "futures": []})
    def discover(*args):
        pytest.fail("Local refresh must not contact the broker")

    api = ChainApi(reader, OptionChainView(reader), store, expiry_discovery=discover)
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            response = api.availability("NIFTY", "2026-12-07", "2026-12-07", local="1")
            if response["state"] == "complete":
                break
            time.sleep(0.01)
        else:
            pytest.fail("Local availability check did not finish")
        assert response["days"][0]["expected_expiries"] == [EXPIRY, "2026-12-29"]
    finally:
        api.close()


def test_availability_waits_for_previous_selection_before_local_refresh(reader, store):
    started, release = threading.Event(), threading.Event()
    def discover(*args):
        started.set()
        assert release.wait(5)
        return {"from": "2026-01-01", "to": "2027-03-16", "options": [EXPIRY], "futures": []}

    api = ChainApi(reader, OptionChainView(reader), store, expiry_discovery=discover)
    try:
        assert api.availability("NIFTY", "2026-12-07", "2026-12-07")["state"] == "pending"
        assert started.wait(5)
        assert api.availability("NIFTY", "2026-12-08", "2026-12-08", local="1")["state"] == "pending"
        release.set()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            response = api.availability("NIFTY", "2026-12-08", "2026-12-08", local="1")
            if response["state"] == "complete":
                break
            time.sleep(0.01)
        else:
            pytest.fail("New availability selection did not finish")
        assert response["days"][0]["day"] == "2026-12-08"
    finally:
        release.set()
        api.close()


def test_availability_endpoint_combines_fresh_discovery_with_saved_candles(reader, store, monkeypatch, enable_active_availability):
    from local_runner import run_local

    calls = []

    def discover(actual_store, symbol, start, end):
        calls.append((symbol, start, end))
        return {"from": "2026-01-01", "to": "2027-03-16",
                "options": [EXPIRY, "2026-12-29", "2027-01-25", "2027-02-23"], "futures": []}

    monkeypatch.setattr(run_local, "discover_availability_expiries", discover)
    api = build_api(store.root, reader.underlying_dir)
    server = HTTPServer(("127.0.0.1", 0), make_handler(api))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/api/availability?symbol=NIFTY&start=2026-12-07&end=2026-12-07"
    try:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            with urllib.request.urlopen(url, timeout=2) as response:
                body = json.load(response)
            if body["state"] == "complete":
                break
            time.sleep(0.01)
        else:
            pytest.fail("Availability endpoint did not finish")
        day = body["days"][0]
        assert day["expected_expiries"] == [EXPIRY, "2026-12-29", "2027-01-25", "2027-02-23"]
        assert day["missing_expiries"] == ["2026-12-29", "2027-01-25", "2027-02-23"]
        assert [(row["expiry"], row["status"]) for row in day["expiry_details"]] == [
            (EXPIRY, "partial"), ("2026-12-29", "not downloaded"), ("2027-01-25", "not downloaded"),
            ("2027-02-23", "not downloaded"),
        ]
        assert calls == [(SYMBOL, "2026-12-07", "2026-12-07")]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        api.close()


def test_availability_reports_available_only_with_known_expiry_coverage(reader, store, monkeypatch):
    from history_option_data.storage import catalog

    class HistoricalDate(date):
        @classmethod
        def today(cls):
            return date(2027, 4, 1)

    monkeypatch.setattr(catalog, "date", HistoricalDate)
    store.save_expiry_dates(SYMBOL, {
        "from": "2026-12-07", "to": "2027-03-16", "options": [EXPIRY], "futures": [],
    })
    result = catalog.trading_day_availability(store, reader.underlying_dir, SYMBOL, "2026-12-07", "2026-12-07")[0]
    assert result["expiry_discovery_complete"] is True
    assert result["missing_expiries"] == []
    assert result["status"] == "available"


def test_slow_availability_check_does_not_block_queue_requests(reader, store, tmp_path, monkeypatch):
    started, release = threading.Event(), threading.Event()

    def slow_check(*args, **kwargs):
        started.set()
        assert release.wait(5)
        return []

    monkeypatch.setattr("history_option_data.storage.catalog.trading_day_availability", slow_check)
    api = ChainApi(reader, OptionChainView(reader), store)
    api.queue = DownloadQueue(store.root, tmp_path / "queue-underlying", lambda *args: None, start_worker=False)
    server = HTTPServer(("127.0.0.1", 0), make_handler(api))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(f"{base}/api/availability?symbol=NIFTY&start=2020-01-01&end=2020-01-02", timeout=2) as response:
            assert json.load(response)["state"] == "pending"
        assert started.wait(2)
        with urllib.request.urlopen(f"{base}/api/jobs", timeout=2) as response:
            assert json.load(response) == []
    finally:
        release.set()
        server.shutdown()
        thread.join()
        server.server_close()
        api.queue.close()
        api.close()


def test_retry_details_route_serves_only_requested_job_and_validates_pages(reader, store, tmp_path):
    api = ChainApi(reader, OptionChainView(reader), store)
    queue = DownloadQueue(store.root, tmp_path / "queue-underlying", lambda *args: None, start_worker=False)
    api.queue = queue
    job = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
    with queue._guard, queue._db:
        queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (job,))
    queue._report(job, "contract candles", 0, {"retry_details": [{
        "expiry": "2020-01-02", "contract": "TESTCE", "reason": "Missing values", "fields": "delta",
        "suspected": 1, "examples": "2020-01-01T09:15", "reference": "saved underlying", "state": "pending"}]})
    server = HTTPServer(("127.0.0.1", 0), make_handler(api))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(f"{base}/api/retry-details?job_id={job}&offset=0", timeout=2) as response:
            result = json.load(response)
        assert result["total"] == 1
        assert result["rows"][0]["fields"] == "delta"
        request = urllib.request.Request(
            f"{base}/api/retry-details",
            data=json.dumps({"job_id": str(job), "selected": json.dumps({"suspected": ["1"]})}).encode(),
            headers={"Content-Type": "application/json", "Origin": base},
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            assert json.load(response)["rows"][0]["contract"] == "TESTCE"
        request = urllib.request.Request(
            f"{base}/api/retry-details", data=json.dumps({"job_id": str(job), "distinct": "suspected"}).encode(),
            headers={"Content-Type": "application/json", "Origin": base},
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            assert json.load(response)["values"] == ["1"]
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"{base}/api/retry-details?job_id={job}&offset=-1", timeout=2)
        assert error.value.code == 400
        with urllib.request.urlopen(
            f"{base}/api/contract-events?job_id={job}&contract=TEST&sort=contract&order=asc", timeout=2
        ) as response:
            events = json.load(response)
        assert events["total"] == 1
        assert events["rows"][0]["action"] == "not recorded"
        assert events["rows"][0]["event_time"] == ""
        with urllib.request.urlopen(f"{base}/api/contract-events?job_id={job}&distinct=contract", timeout=2) as response:
            assert json.load(response)["values"] == ["TESTCE"]
        selection = urllib.parse.urlencode({"job_id": job, "selected": json.dumps({"contract": ["TESTCE"]})})
        with urllib.request.urlopen(f"{base}/api/contract-events?{selection}", timeout=2) as response:
            assert json.load(response)["total"] == 1
        selected = json.dumps({"contract": ["TESTCE", *[f"CONTRACT-{i:04}" for i in range(500)]]})
        request = urllib.request.Request(
            f"{base}/api/contract-events", data=json.dumps({"job_id": str(job), "selected": selected}).encode(),
            headers={"Content-Type": "application/json", "Origin": base},
        )
        with urllib.request.urlopen(request, timeout=2) as response:
            assert json.load(response)["total"] == 1
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(f"{base}/api/contract-events?job_id={job}&sort=invalid", timeout=2)
        assert error.value.code == 400
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        queue.close()
        api.close()


def test_retry_failed_route_creates_a_linked_job_and_rejects_empty_targets(reader, store, tmp_path):
    api = ChainApi(reader, OptionChainView(reader), store)
    queue = DownloadQueue(store.root, tmp_path / "queue-underlying", lambda *args: None, start_worker=False)
    api.queue = queue
    job = queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")["id"]
    with queue._guard, queue._db:
        queue._db.execute("UPDATE jobs SET state='running' WHERE id=?", (job,))
    queue._report(job, "contract candles", 0, {"retry_details": [{
        "expiry": "2020-01-02", "contract": "TESTCE", "reason": "Failed", "fields": "",
        "suspected": 0, "examples": "", "reference": "not checked", "state": "failed"}]})
    with queue._guard, queue._db:
        queue._db.execute("UPDATE jobs SET state='failed' WHERE id=?", (job,))
    server = HTTPServer(("127.0.0.1", 0), make_handler(api))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        def retry(job_id):
            return urllib.request.Request(f"{base}/api/jobs/{job_id}/retry-failed", data=b"{}",
                                          headers={"Content-Type": "application/json", "Origin": base})

        with urllib.request.urlopen(retry(job), timeout=2) as response:
            child = json.load(response)
        assert child["retry_parent_id"] == job
        with urllib.request.urlopen(retry(job), timeout=2) as response:
            assert json.load(response)["id"] == child["id"]
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(retry(999999), timeout=2)
        assert error.value.code == 400
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        queue.close()
        api.close()


def test_queue_changes_refresh_cached_candles_and_discover_new_symbols(reader, store, tmp_path):
    api = ChainApi(reader, OptionChainView(reader), store)
    queue = DownloadQueue(store.root, tmp_path / "queue-underlying", lambda *args: None, start_worker=False)
    api.queue = queue
    try:
        api.refresh_if_changed()
        assert api.chain(SYMBOL, MINUTES[0], EXPIRY, each="0")["rows"][0]["ce_ltp"] == 100
        assert "NSE:SBIN-EQ" not in api.symbols()

        store.save_candles(SYMBOL, EXPIRY, "NSE:NIFTY26D0824000CE", _contract_response("NSE:NIFTY26D0824000CE", 150, 1000))
        store.save_candles("NSE:SBIN-EQ", EXPIRY, "NSE:SBIN26D081000CE", _contract_response("NSE:SBIN26D081000CE", 10, 100))
        store.expiry_manifest("NSE:SBIN-EQ", EXPIRY, "2026-08-31", EXPIRY).save()
        queue.enqueue("NIFTY", "2020-01-01", "2020-01-02")
        api.refresh_if_changed()

        assert api.chain(SYMBOL, MINUTES[0], EXPIRY, each="0")["rows"][0]["ce_ltp"] == 150
        assert "NSE:SBIN-EQ" in api.symbols()
    finally:
        queue.close()
        api.close()


def test_server_rejects_cross_origin_controls_and_accepts_local_requests(reader, store, tmp_path):
    api = ChainApi(reader, OptionChainView(reader), store)
    api.queue = DownloadQueue(store.root, tmp_path / "queue-underlying", lambda *args: None, start_worker=False)
    server = HTTPServer(("127.0.0.1", 0), make_handler(api))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/api/jobs"
    payload = json.dumps({"symbol": "NIFTY", "start": "2020-01-01", "end": "2020-01-02"}).encode()
    try:
        foreign = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json", "Origin": "https://example.com"})
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(foreign)
        assert error.value.code == 403
        assert api.queue.jobs() == []

        wrong_host = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json",
            "Origin": f"http://127.0.0.1:{server.server_port}", "Host": f"example.com:{server.server_port}"})
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(wrong_host)
        assert error.value.code == 403
        assert api.queue.jobs() == []

        local = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json",
                                                                  "Origin": f"http://127.0.0.1:{server.server_port}"})
        with urllib.request.urlopen(local) as response:
            assert json.load(response)["state"] == "queued"
        retry_payload = json.dumps({"symbol": "NIFTY", "start": "2020-01-01", "end": "2020-01-02",
                                    "retry_missing_greeks": True, "force_retry_missing_greeks": True}).encode()
        retry = urllib.request.Request(url, data=retry_payload, headers={"Content-Type": "application/json",
                                       "Origin": f"http://127.0.0.1:{server.server_port}"})
        with urllib.request.urlopen(retry) as response:
            job = json.load(response)
            assert job["retry_missing_greeks"] == 1
            assert job["force_retry_missing_greeks"] == 1
        invalid_payload = json.dumps({"symbol": "NIFTY", "start": "2020-01-01", "end": "2020-01-02",
                                      "retry_missing_greeks": "true"}).encode()
        invalid = urllib.request.Request(url, data=invalid_payload, headers={"Content-Type": "application/json",
                                         "Origin": f"http://127.0.0.1:{server.server_port}"})
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(invalid)
        assert error.value.code == 400
        assert len(api.queue.jobs()) == 2
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        api.queue.close()


def test_download_settings_http_round_trip_and_rejections(reader, store, tmp_path, monkeypatch):
    from utils import download_config

    original = download_config.load_download_settings()
    path = tmp_path / "download-config.json"
    path.write_text(json.dumps(original), encoding="utf-8")
    monkeypatch.setattr(download_config, "CONFIG_PATH", path)
    server = HTTPServer(("127.0.0.1", 0), make_handler(ChainApi(reader, OptionChainView(reader), store)))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    url = f"{origin}/api/download-settings"

    def submit(values, previous, request_origin=origin):
        payload = json.dumps({"settings": values, "previous": previous}).encode()
        request = urllib.request.Request(url, data=payload,
            headers={"Content-Type": "application/json", "Origin": request_origin})
        return urllib.request.urlopen(request)

    def reset(previous):
        request = urllib.request.Request(f"{url}/reset", data=json.dumps({"previous": previous}).encode(),
            headers={"Content-Type": "application/json", "Origin": origin})
        return urllib.request.urlopen(request)

    try:
        with urllib.request.urlopen(url) as response:
            result = json.load(response)
            assert result["settings"] == original
            assert result["storage"] == "user-overrides-v1"
        updated = {**original, "retry_no_data": not original["retry_no_data"], "latest_expiries": None}
        with pytest.raises(urllib.error.HTTPError) as error:
            submit(updated, original, "https://example.com")
        assert error.value.code == 403
        with pytest.raises(urllib.error.HTTPError) as error:
            submit({**updated, "max_in_flight": 0}, original)
        assert error.value.code == 400
        assert download_config.load_download_settings() == original
        with submit(updated, original) as response:
            assert json.load(response)["settings"] == updated
        with pytest.raises(urllib.error.HTTPError) as error:
            submit(original, original)
        assert error.value.code == 400
        assert "changed since opening" in json.load(error.value)["error"]
        assert download_config.load_download_settings() == updated
        assert json.loads(path.read_text(encoding="utf-8")) == original
        with pytest.raises(urllib.error.HTTPError) as error:
            reset(original)
        assert error.value.code == 400
        with reset(updated) as response:
            assert json.load(response)["settings"] == original
        assert download_config.load_download_settings() == original
        assert json.loads((tmp_path / "download-config.user.json").read_text(encoding="utf-8")) == {}
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_job_request_uses_configured_retry_defaults_and_explicit_overrides(reader, store, tmp_path, monkeypatch):
    from utils import download_config

    values = download_config.load_download_settings()
    values.update(retry_missing_greeks=True, force_retry_missing_greeks=True)
    path = tmp_path / "download-config.json"
    path.write_text(json.dumps(values), encoding="utf-8")
    monkeypatch.setattr(download_config, "CONFIG_PATH", path)
    api = ChainApi(reader, OptionChainView(reader), store)
    api.queue = DownloadQueue(store.root, tmp_path / "queue-underlying", lambda *args: None, start_worker=False)
    server = HTTPServer(("127.0.0.1", 0), make_handler(api))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with urllib.request.urlopen(f"{base}/api/config") as response:
            assert json.load(response)["download"] == {
                "retry_missing_greeks": True, "force_retry_missing_greeks": True,
            }
        for day, override, expected in (("2020-01-01", {}, (1, 1)),
                                        ("2020-01-02", {"retry_missing_greeks": False,
                                                        "force_retry_missing_greeks": False}, (0, 0))):
            payload = json.dumps({"symbol": "NIFTY", "start": day, "end": day, **override}).encode()
            request = urllib.request.Request(f"{base}/api/jobs", data=payload,
                                             headers={"Content-Type": "application/json", "Origin": base})
            with urllib.request.urlopen(request) as response:
                job = json.load(response)
            assert (job["retry_missing_greeks"], job["force_retry_missing_greeks"]) == expected
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        api.queue.close()


def test_reusing_server_requires_matching_data_paths(reader, store, tmp_path):
    api = ChainApi(reader, OptionChainView(reader), store)
    server = HTTPServer(("127.0.0.1", 0), make_handler(api))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        serve(store.root, tmp_path / "underlying", server.server_port, open_browser=False)
        with pytest.raises(RuntimeError, match="different or unverifiable"):
            serve(store.root, tmp_path / "wrong", server.server_port, open_browser=False)
    finally:
        server.shutdown()
        thread.join()
        server.server_close()


def test_atm_strike_is_the_traded_strike_nearest_to_the_spot(reader):
    assert reader.atm_strike(SYMBOL, EXPIRY, "2026-12-07 09:15") == 24000
    assert reader.atm_strike(SYMBOL, EXPIRY, "2026-12-07 09:16") == 24100
    assert reader.atm_strike(SYMBOL, EXPIRY, "2026-12-07 09:00") is None


def test_contract_candles_are_resampled_from_the_market_open(reader):
    bars = reader.contract_candles(SYMBOL, EXPIRY, 24000, "CE", minutes=2)

    assert bars["datetime"].tolist() == [pd.Timestamp("2026-12-07 09:15"), pd.Timestamp("2026-12-07 09:17")]
    first = bars.iloc[0]
    assert (first["open"], first["high"], first["low"], first["close"], first["volume"], first["open_interest"]) == (99, 112, 98, 110, 21, 1100)
    assert len(reader.contract_candles(SYMBOL, EXPIRY, 24000, "CE", start="2026-12-07 09:16", end="2026-12-07 09:16")) == 1


def test_oi_summary_gives_totals_pcr_and_max_pain(reader):
    summary = reader.oi_summary(SYMBOL, EXPIRY, "2026-12-07 09:16")

    assert (summary["call_oi"], summary["put_oi"], summary["max_pain"]) == (4200, 2700, 24000)
    assert summary["pcr"] == pytest.approx(2700 / 4200)


def test_atm_straddle_series_follows_the_spot_minute_by_minute(reader):
    series = reader.atm_straddle_series(SYMBOL, EXPIRY, "2026-12-07")

    assert series["strike"].tolist() == [24000, 24100, 24100]
    assert series["straddle"].tolist() == [180, 200, 220]
    assert series["spot"].tolist() == SPOTS


def test_iv_term_structure_lists_the_atm_iv_of_each_expiry(reader):
    structure = reader.iv_term_structure(SYMBOL, "2026-12-07 09:16")

    assert structure["atm_strike"].tolist() == [24100]
    assert structure["atm_iv"].tolist() == [15.5]


def test_strategy_pnl_series_marks_a_short_straddle_to_market(reader):
    legs = [Leg(24000, "CE", -50), Leg(24000, "PE", -50)]

    pnl = reader.strategy_pnl_series(SYMBOL, EXPIRY, legs, "2026-12-07 09:15")

    assert pnl["pnl"].tolist() == [0, -1000, -2000]
    assert pnl["net_delta"].tolist() == [0, 0, 0]
    assert pnl["net_theta"].tolist() == [500, 500, 500]
    assert reader.strategy_pnl_series(SYMBOL, EXPIRY, legs, "2026-12-07 09:16", until="2026-12-07 09:16")["pnl"].tolist() == [0]


def test_resolve_strike_uses_the_strikes_and_spot_known_at_the_time(reader):
    at = "2026-12-07 09:15"

    assert reader.resolve_strike(SYMBOL, EXPIRY, at, "CE", "ATM") == 24000
    assert reader.resolve_strike(SYMBOL, EXPIRY, at, "CE", "OTM1") == 24100
    assert reader.resolve_strike(SYMBOL, EXPIRY, at, "PE", "ITM1") == 24100
    assert reader.resolve_strike(SYMBOL, EXPIRY, at, "CE", "DELTA=0.5") == 24000
    with pytest.raises(ValueError, match="beyond the traded strikes"):
        reader.resolve_strike(SYMBOL, EXPIRY, at, "PE", "OTM2")
    with pytest.raises(ValueError, match="no underlying candle"):
        reader.resolve_strike(SYMBOL, EXPIRY, "2026-12-07 09:00", "CE", "ATM")


def test_selector_legs_are_resolved_at_the_entry_time(reader):
    legs = [Leg("ATM", "CE", 1), Leg("OTM1", "PE", -1)]

    resolved = reader.resolve_legs(SYMBOL, EXPIRY, legs + [Leg(24100, "CE", 2)], "2026-12-07 09:16")

    assert [(leg.strike, leg.option_type, leg.quantity) for leg in resolved] == [(24100, "CE", 1), (24000, "PE", -1), (24100, "CE", 2)]


def test_strategy_enters_on_the_first_candle_at_or_after_the_start_time(reader):
    legs = [Leg("ATM", "CE", 1)]

    on_close = reader.strategy_pnl_series(SYMBOL, EXPIRY, legs, "2026-12-07 09:15:30")
    on_open = reader.strategy_pnl_series(SYMBOL, EXPIRY, legs, "2026-12-07 09:15:30", entry_price="open")

    assert on_close["datetime"].tolist() == [pd.Timestamp("2026-12-07 09:16"), pd.Timestamp("2026-12-07 09:17")]
    assert on_close["pnl"].tolist() == [0, 10]
    assert on_open["pnl"].tolist() == [1, 11]
    with pytest.raises(ValueError, match="entry_price"):
        reader.strategy_pnl_series(SYMBOL, EXPIRY, legs, "2026-12-07 09:15", entry_price="mid")


def test_strategy_rejects_missing_entry_price_and_excludes_incomplete_price_minutes(reader, store):
    contract = "NSE:NIFTY26D0824000CE"
    response = _contract_response(contract, *CONTRACTS[contract])
    response["candles"][0][4] = None
    store.save_candles(SYMBOL, EXPIRY, contract, response)
    legs = [Leg(24000, "CE", -1), Leg(24000, "PE", -1)]
    with pytest.raises(ValueError, match="entry price"):
        reader.strategy_pnl_series(SYMBOL, EXPIRY, legs, "2026-12-07 09:15")

    response = _contract_response(contract, *CONTRACTS[contract])
    response["candles"][1][4] = None
    store.save_candles(SYMBOL, EXPIRY, contract, response)
    result = reader.strategy_pnl_series(SYMBOL, EXPIRY, legs, "2026-12-07 09:15", until="2026-12-07 09:17")
    assert result["datetime"].tolist() == [pd.Timestamp("2026-12-07 09:15"), pd.Timestamp("2026-12-07 09:17")]
    assert result["pnl"].tolist() == [0, -40]


def test_strategy_api_runs_local_multileg_pnl_and_rejects_invalid_requests(reader, store):
    api = ChainApi(reader, OptionChainView(reader), store)
    request = {
        "symbol": SYMBOL, "expiry": EXPIRY, "day": "2026-12-07", "entry_time": "09:15",
        "end_time": "09:17", "entry_price": "close",
        "legs": [{"strike": "24000", "option_type": "CE", "side": "sell", "quantity": 50},
                 {"strike": "24000", "option_type": "PE", "side": "sell", "quantity": 50}],
    }
    try:
        result = api.strategy(**request)
        assert [row["pnl"] for row in result["rows"]] == [0, -1000, -2000]
        assert result["rows"][0]["datetime"] == "2026-12-07T09:15:00"
        assert json.loads(json.dumps(result, allow_nan=False)) == result
        selected = api.strategy(**{**request, "entry_price": "open",
                                   "legs": [{"strike": "ATM", "option_type": "CE", "side": "buy", "quantity": 1}]})
        assert [row["pnl"] for row in selected["rows"]] == [1, 11, 21]
        spaced_legs = [{"strike": "ATM + 1", "option_type": option_type, "side": "buy", "quantity": 1}
                       for option_type in ("CE", "PE")]
        selected = api.strategy(**{**request, "legs": spaced_legs})
        fixed = api.strategy(**{**request, "legs": [{**leg, "strike": "24100"} for leg in spaced_legs]})
        assert selected == fixed
        for invalid in (
            {"legs": []}, {"legs": [{**request["legs"][0], "quantity": 0}]},
            {"legs": [{**request["legs"][0], "quantity": True}]},
            {"legs": [{**request["legs"][0], "side": "other"}]},
            {"expiry": "2026-12-01"}, {"day": "2026-12-09"}, {"end_time": "09:14"},
        ):
            with pytest.raises(ValueError):
                api.strategy(**{**request, **invalid})
    finally:
        api.close()


def test_conditional_strategy_uses_previous_open_legs_and_enters_next_candle(reader, store):
    api = ChainApi(reader, OptionChainView(reader), store)
    request = {
        "symbol": SYMBOL, "expiry": EXPIRY, "day": "2026-12-07", "entry_time": "09:15",
        "end_time": "09:17", "entry_price": "close",
        "legs": [
            {"strike": "24000", "option_type": "CE", "side": "buy", "quantity": 1},
            {"strike": "24000", "option_type": "PE", "side": "buy", "quantity": 1,
             "conditions": {"operator": "all", "rules": [
                 {"metric": "pnl", "comparison": "ge", "value": 10},
                 {"operator": "any", "rules": [
                     {"metric": "leg_delta", "comparison": "le", "value": -0.5},
                     {"metric": "pcr", "comparison": "gt", "value": 5},
                 ]},
                 {"metric": "pnl_percent", "comparison": "ge", "value": 10, "basis": "premium"},
                 {"metric": "pnl_percent", "comparison": "ge", "value": 1, "basis": "capital", "capital": 1000},
                 {"metric": "net_delta", "comparison": "ge", "value": 0.5},
             ]}},
        ],
    }
    try:
        result = api.strategy(**request)
        assert [row["pnl"] for row in result["rows"]] == [0, 10, 20]
        assert result["entries"][0]["entry"] == "2026-12-07T09:15:00"
        assert result["entries"][1]["signal"] == "2026-12-07T09:16:00"
        assert result["entries"][1]["entry"] == "2026-12-07T09:17:00"
        assert result["entries"][1]["missing_minutes"] == 1
        assert json.loads(json.dumps(result, allow_nan=False)) == result
    finally:
        api.close()


def test_conditional_strategy_skips_missing_delta_and_pcr_without_stale_values(reader, store):
    contract = "NSE:NIFTY26D0824000PE"
    api = ChainApi(reader, OptionChainView(reader), store)
    base = {"symbol": SYMBOL, "expiry": EXPIRY, "day": "2026-12-07", "entry_time": "09:16",
            "end_time": "09:17", "entry_price": "close"}
    try:
        for rule in ({"metric": "leg_delta", "comparison": "le", "value": -0.5},
                     {"metric": "pcr", "comparison": "gt", "value": 0}):
            response = _contract_response(contract, *CONTRACTS[contract])
            if rule["metric"] == "leg_delta":
                response["candles"][1][8] = None
            else:
                del response["candles"][1]
            store.save_candles(SYMBOL, EXPIRY, contract, response)
            reader.clear_cache()
            leg = {"strike": "24000", "option_type": "PE", "side": "buy", "quantity": 1,
                   "conditions": {"operator": "all", "rules": [rule]}}
            result = api.strategy(**base, legs=[leg])
            assert result["rows"] == []
            assert result["entries"][0]["missing_minutes"] == 1
            assert result["entries"][0]["signal"] == "2026-12-07T09:17:00"
            assert result["entries"][0]["status"] == "signalled"
    finally:
        api.close()


def test_conditional_strategy_pcr_stays_unavailable_while_a_known_contract_is_missing(reader, store):
    response = _contract_response("NSE:NIFTY26D0824000CE", *CONTRACTS["NSE:NIFTY26D0824000CE"])
    del response["candles"][2]
    del response["candles"][1]
    store.save_candles(SYMBOL, EXPIRY, "NSE:NIFTY26D0824000CE", response)
    reader.clear_cache()
    api = ChainApi(reader, OptionChainView(reader), store)
    leg = {"strike": "24100", "option_type": "CE", "side": "buy", "quantity": 1,
           "conditions": {"operator": "all", "rules": [{"metric": "pcr", "comparison": "gt", "value": 0.75}]}}
    try:
        result = api.strategy(symbol=SYMBOL, expiry=EXPIRY, day="2026-12-07", entry_time="09:15",
                               end_time="09:17", entry_price="close", legs=[leg])
        assert result["entries"][0]["status"] == "waiting"
        assert result["entries"][0]["signal"] is None
        assert result["entries"][0]["missing_minutes"] == 2
    finally:
        api.close()


def test_conditional_strategy_validates_rules_and_next_candle_time(reader, store):
    api = ChainApi(reader, OptionChainView(reader), store)
    leg = {"strike": "24000", "option_type": "CE", "side": "buy", "quantity": 1}
    request = {"symbol": SYMBOL, "expiry": EXPIRY, "day": "2026-12-07", "entry_time": "09:15",
               "end_time": "09:17", "entry_price": "open"}
    try:
        group = {"operator": "all", "rules": [{"metric": "time", "comparison": "ge", "value": "09:15"}]}
        result = api.strategy(**request, legs=[{**leg, "conditions": group}])
        assert result["entries"][0]["entry"] == "2026-12-07T09:16:00"
        assert [row["pnl"] for row in result["rows"]] == [1, 11]
        for invalid in (
            {"operator": "all", "rules": []},
            {"operator": "all", "rules": [{"metric": "pnl", "comparison": "gt", "value": float("nan")}]},
            {"operator": "all", "rules": [{"metric": "pnl_percent", "comparison": "gt", "value": 1,
                                              "basis": "capital", "capital": 0}]},
        ):
            with pytest.raises(ValueError):
                api.strategy(**request, legs=[{**leg, "conditions": invalid}])
    finally:
        api.close()


def test_strategy_http_endpoint_requires_local_origin_and_does_not_require_download_queue(reader, store):
    api = ChainApi(reader, OptionChainView(reader), store)
    server = HTTPServer(("127.0.0.1", 0), make_handler(api))
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    origin = f"http://127.0.0.1:{server.server_port}"
    payload = json.dumps({
        "symbol": SYMBOL, "expiry": EXPIRY, "day": "2026-12-07", "entry_time": "09:15",
        "end_time": "09:16", "entry_price": "close",
        "legs": [{"strike": "24000", "option_type": "CE", "side": "buy", "quantity": 1}],
    }).encode()
    try:
        rejected = urllib.request.Request(f"{origin}/api/strategy", data=payload,
                                          headers={"Content-Type": "application/json", "Origin": "http://example.com"})
        with pytest.raises(urllib.error.HTTPError) as error:
            urllib.request.urlopen(rejected)
        assert error.value.code == 403
        accepted = urllib.request.Request(f"{origin}/api/strategy", data=payload,
                                          headers={"Content-Type": "application/json", "Origin": origin})
        with urllib.request.urlopen(accepted) as response:
            assert [row["pnl"] for row in json.load(response)["rows"]] == [0, 10]
    finally:
        server.shutdown()
        thread.join()
        server.server_close()
        api.close()


def test_strategy_with_a_leg_that_has_no_price_yet_is_rejected(reader):
    with pytest.raises(ValueError, match="no price"):
        reader.strategy_pnl_series(SYMBOL, EXPIRY, [Leg(24000, "CE", 1), Leg(99999, "CE", 1)], "2026-12-07 09:15")
    with pytest.raises(ValueError, match="option_type"):
        Leg(24000, "XX", 1)


def test_option_chain_view_renders_the_strike_window_around_atm_with_a_table_layout(reader):
    chain = OptionChainView(reader).build(SYMBOL, "2026-12-07 09:16", strikes_each_side=0)

    assert (chain["expiry"], chain["expiries"], chain["at"], chain["spot"], chain["atm_strike"]) == (EXPIRY, [EXPIRY], "2026-12-07T09:16:00", 24060.0, 24100)
    assert chain["summary"]["pcr"] == pytest.approx(2700 / 4200)
    assert [column["key"] for column in chain["columns"]] == [
        "ce_oi", "ce_oi_change", "ce_volume", "ce_iv", "ce_ltp_change", "ce_ltp", "strike",
        "pe_ltp", "pe_ltp_change", "pe_iv", "pe_volume", "pe_oi_change", "pe_oi",
    ]
    (row,) = chain["rows"]
    assert (row["strike"], row["is_atm"], row["call_itm"], row["put_itm"]) == (24100, True, False, True)
    assert (row["ce_ltp"], row["pe_ltp"], row["ce_oi"], row["pe_oi"], row["ce_volume"], row["pe_volume"]) == (70, 130, 3100, 600, 21, 21)
    assert (row["ce_iv"], row["ce_oi_change"], row["ce_ltp_change"]) == (15.5, None, None)
    assert (row["ce_oi_bar"], row["pe_oi_bar"]) == (100.0, 19.4)
    json.dumps(chain)


def test_option_chain_view_selects_the_number_of_strikes_and_optional_greeks(reader):
    view = OptionChainView(reader)

    everything = view.build(SYMBOL, "2026-12-07 09:16", strikes_each_side=None, include_greeks=True)
    one_side = view.build(SYMBOL, "2026-12-07 09:16", strikes_each_side=1)

    assert [row["strike"] for row in everything["rows"]] == [24000, 24100] == [row["strike"] for row in one_side["rows"]]
    assert everything["rows"][0]["ce_delta"] == 0.5 and everything["rows"][0]["pe_delta"] == -0.5
    assert [column["label"] for column in everything["columns"][:8]] == ["OI", "OI Chng", "Volume", "IV", "Delta", "Gamma", "Theta", "Vega"]
    with pytest.raises(ValueError, match="strikes_each_side"):
        view.build(SYMBOL, "2026-12-07 09:16", strikes_each_side=-1)


def test_option_chain_view_steps_minute_by_minute_and_snaps_to_the_last_candle(reader):
    view = OptionChainView(reader)

    chain = view.build(SYMBOL, "2026-12-07 09:16:40")

    assert chain["at"] == "2026-12-07T09:16:00"
    assert chain["navigation"] == {
        "first_at": "2026-12-07T09:15:00", "previous_at": "2026-12-07T09:15:00",
        "next_at": "2026-12-07T09:17:00", "last_at": "2026-12-07T09:17:00",
    }
    assert view.build(SYMBOL, chain["navigation"]["next_at"])["navigation"]["next_at"] is None
    assert view.build(SYMBOL, "2026-12-07 09:15")["navigation"]["previous_at"] is None


def test_option_chain_view_offers_only_open_expiries_and_rejects_others(reader):
    view = OptionChainView(reader)

    assert view.selectable_expiries(SYMBOL, "2026-12-08 10:00") == [EXPIRY]
    assert view.selectable_expiries(SYMBOL, "2026-12-09 10:00") == []
    with pytest.raises(ValueError, match="not available"):
        view.build(SYMBOL, "2026-12-07 09:16", expiry="2026-12-15")
    with pytest.raises(ValueError, match="no option candles"):
        view.build(SYMBOL, "2026-12-07 09:00")


def test_option_chain_view_measures_changes_against_the_previous_day(reader, store):
    response = _contract_response("NSE:NIFTY26D0824100CE", 60, 3000)
    response["candles"].insert(0, [_epoch("2026-12-04 15:29"), 49, 52, 48, 50, 5, 2900, 14, 0.5, 0.001, -5, 2])
    store.save_candles(SYMBOL, EXPIRY, "NSE:NIFTY26D0824100CE", response)

    (row,) = OptionChainView(reader).build(SYMBOL, "2026-12-07 09:16", strikes_each_side=0)["rows"]

    assert (row["ce_ltp_change"], row["ce_oi_change"], row["pe_ltp_change"]) == (20, 200, None)


def test_option_chain_view_flags_contracts_that_had_no_candle_at_the_minute(reader, store):
    response = _contract_response("NSE:NIFTY26D0824100CE", 60, 3000)
    del response["candles"][1]
    store.save_candles(SYMBOL, EXPIRY, "NSE:NIFTY26D0824100CE", response)

    (row,) = OptionChainView(reader).build(SYMBOL, "2026-12-07 09:16", strikes_each_side=0)["rows"]

    assert (row["ce_stale"], row["pe_stale"], row["ce_ltp"], row["pe_ltp"]) == (True, False, 60, 130)


def test_stepping_through_a_day_reads_the_candle_files_once_until_the_cache_is_cleared(reader, monkeypatch):
    reads = []
    original = reader._candles
    monkeypatch.setattr(reader, "_candles", lambda *args: reads.append(args) or original(*args))
    view = OptionChainView(reader)

    first = view.build(SYMBOL, MINUTES[0])
    second = view.build(SYMBOL, first["navigation"]["next_at"])
    view.build(SYMBOL, second["navigation"]["next_at"])
    assert len(reads) == 1

    reader.clear_cache()
    view.build(SYMBOL, MINUTES[0])
    assert len(reads) == 2


def test_candles_saved_without_greeks_ask_for_a_new_download(tmp_path):
    store = OptionDataStore(tmp_path)
    store.save_candles(SYMBOL, EXPIRY, "NSE:NIFTY26D0824000CE", {"s": "ok", "columns": GREEK_COLUMNS[:7], "candles": [[_epoch(MINUTES[0]), 1, 1, 1, 1, 1, 1]]})

    with pytest.raises(ValueError, match="without greeks"):
        OptionDataReader(store).chain_snapshot(SYMBOL, EXPIRY, "2026-12-07 09:16")
    assert not OptionDataReader(store).has_greeks(SYMBOL, EXPIRY)
