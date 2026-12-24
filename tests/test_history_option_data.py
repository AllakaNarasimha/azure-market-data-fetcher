import json
from datetime import date

import pandas as pd
import pyarrow.parquet as pq
import pytest

from history_option_data import HistoryOptionDataConfig, HistoryOptionDataFetcher, OptionDataStore
from history_option_data.clients.call_rate_limiter import CallRateLimiter
from history_option_data.models import manifest
from history_option_data.steps.download_steps import ContractCandlesStep
from history_option_data.storage import catalog, layout
from history_option_data.steps.date_ranges import contract_history_range, expiry_window, missing_expiry_ranges

TODAY = date(2026, 12, 14)
SYMBOL = "NSE:NIFTY50-INDEX"
CANDLES = {"s": "ok", "columns": ["timestamp", "open", "high", "low", "close", "volume", "open_interest"],
           "candles": [[1796096700, 10.5, 11, 10, 10.75, 5, 100], [1796096760, 10.75, 12, 10, 11, 7, 120]]}


class FakeFyers:
    def __init__(self, rate_limited_first=0):
        self.calls = []
        self.rate_limited = rate_limited_first
        self.failing = set()

    def expiry_dates(self, data):
        self.calls.append(("expiry_dates", data["range_from"], data["range_to"]))
        return {"s": "ok", "data": {"expiry_dates": {"futures": [], "options": ["2026-12-08"]}}}

    def history_underlying_symbols(self, data):
        self.calls.append(("contracts", data["expiry_date"]))
        return {"s": "ok", "data": {"contracts": {"futures": [], "options": ["NSE:A", "NSE:B"]}}}

    def fno_historical_data(self, data):
        self.calls.append(("candles", data["symbol"]))
        if self.rate_limited:
            self.rate_limited -= 1
            return {"s": "error", "code": -360}
        if data["symbol"] in self.failing:
            return {"s": "error", "code": -1}
        return CANDLES if data["symbol"] == "NSE:A" else {"s": "no_data"}


def make_fetcher(api):
    return HistoryOptionDataFetcher(api, sleep=lambda _: None, today=lambda: TODAY)


def make_config(tmp_path, **overrides):
    # The call caps are off here: the tests use a no-op sleep, which would make a real-clock limiter spin.
    overrides = {"max_calls_per_second": None, "max_calls_per_minute": None, **overrides}
    return HistoryOptionDataConfig(symbols=(SYMBOL,), years=0.5, output_dir=str(tmp_path), fetch_underlying=False, **overrides)


class FakeClock:
    def __init__(self):
        self.now = 0.0

    def sleep(self, seconds):
        self.now += seconds


def test_limiter_makes_the_next_call_wait_for_the_next_second_and_the_next_minute():
    clock = FakeClock()
    limiter = CallRateLimiter(max_per_second=3, max_per_minute=5, clock=lambda: clock.now, sleep=clock.sleep)
    stamps = []
    for _ in range(7):
        limiter.acquire()
        stamps.append(round(clock.now, 6))

    assert stamps == [0, 0, 0, 1, 1, 60, 60]


def test_limiter_with_no_caps_never_waits():
    clock = FakeClock()
    limiter = CallRateLimiter(None, None, clock=lambda: clock.now, sleep=clock.sleep)
    for _ in range(1000):
        limiter.acquire()

    assert clock.now == 0


def test_config_round_trips_through_a_plain_dict_and_ignores_unknown_keys():
    config = HistoryOptionDataConfig(symbols=("NIFTY",), years=1, latest_expiries=2)

    assert HistoryOptionDataConfig.from_dict({**config.to_dict(), "ui_only_flag": True}) == config


def test_partition_folders_and_manifest_resume_and_reset(tmp_path):
    assert layout.expiry_folder(tmp_path, SYMBOL, "2026-08-25") == tmp_path / "symbol=NSE%3ANIFTY50-INDEX" / "year=2026" / "month=8" / "expiry=2026-08-25"

    expiry_manifest = manifest.ExpiryManifest(tmp_path, "S", "e", "2026-08-31", "2026-12-08")
    (tmp_path / layout.candle_file_name("A")).touch()
    expiry_manifest.record("A", manifest.OK, 10, "x", "y")
    expiry_manifest.record("B", manifest.NO_DATA)
    expiry_manifest.save()

    assert manifest.ExpiryManifest(tmp_path, "S", "e", "2026-08-31", "2026-12-08").is_complete(["A", "B"])
    assert not manifest.ExpiryManifest(tmp_path, "S", "e", "2026-09-01", "2026-12-08").is_done("A")


def test_greeks_are_requested_and_stored_and_contracts_saved_without_them_are_downloaded_again(tmp_path):
    requests = []
    greeks = {**CANDLES, "columns": CANDLES["columns"] + ["implied_volatility", "delta", "gamma", "theta", "vega"],
              "candles": [row + [14.4, 0.5, 0.0003, -4.2, 1.4] for row in CANDLES["candles"]]}
    api = FakeFyers()
    api.history_underlying_symbols = lambda data: {"s": "ok", "data": {"contracts": {"futures": ["NSE:NFUT"], "options": ["NSE:ACE", "NSE:BPE"]}}}
    api.fno_historical_data = lambda data: requests.append(data) or (greeks if data["symbol"] == "NSE:ACE" else {"s": "no_data"})
    make_fetcher(api).get_option_chain_data(make_config(tmp_path))
    store = OptionDataStore(tmp_path)

    saved = pd.read_parquet(next(store.history_folder(SYMBOL, "2026-12-08").glob("*.parquet")))
    assert pq.ParquetFile(next(store.history_folder(SYMBOL, "2026-12-08").glob("*.parquet"))).metadata.row_group(0).column(0).compression == "ZSTD"
    assert {r["symbol"]: r.get("include_greeks") for r in requests} == {"NSE:NFUT": None, "NSE:ACE": 1, "NSE:BPE": 1}
    assert str(saved["delta"].dtype) == str(saved["implied_volatility"].dtype) == "float32"

    manifest_path = store.history_folder(SYMBOL, "2026-12-08") / layout.MANIFEST_NAME
    old = json.loads(manifest_path.read_text())
    del old["data_version"]
    manifest_path.write_text(json.dumps(old))
    requests.clear()
    make_fetcher(api).get_option_chain_data(make_config(tmp_path))
    assert [r["symbol"] for r in requests] == ["NSE:ACE"]  # the 'no_data' contracts are not asked again


def test_greeks_coverage_counts_contracts_with_and_without_greeks_and_skips_futures(tmp_path):
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, "2026-12-08", {"futures": ["NSE:NFUT"], "options": ["NSE:ACE", "NSE:BPE", "NSE:CPE", "NSE:DPE"]})
    greeks = {**CANDLES, "columns": CANDLES["columns"] + ["implied_volatility", "delta", "gamma", "theta", "vega"],
              "candles": [row + [14.4, 0.5, 0.0003, -4.2, 1.4] for row in CANDLES["candles"]]}
    store.save_candles(SYMBOL, "2026-12-08", "NSE:ACE", greeks)
    store.save_candles(SYMBOL, "2026-12-08", "NSE:BPE", CANDLES)
    (store.history_folder(SYMBOL, "2026-12-08") / layout.MANIFEST_NAME).write_text(
        json.dumps({"contracts": {"NSE:CPE": {"status": "no_data"}}}))

    [row] = catalog.greeks_coverage(store, SYMBOL)

    assert (row["options"], row["with_greeks"], row["without_greeks"], row["no_data"], row["not_downloaded"]) == (4, 1, 1, 1, 1)


def test_windows_and_ranges():
    assert expiry_window(1, TODAY) == ("2025-12-13", "2026-12-13")
    assert contract_history_range("2026-12-08", 100) == ("2026-08-31", "2026-12-08")
    saved = {"from": "2024-01-01", "to": "2026-12-13"}
    assert missing_expiry_ranges(saved, "2024-01-01", "2026-12-13") == []
    assert missing_expiry_ranges(saved, "2023-06-01", "2026-12-14") == [("2023-06-01", "2023-12-31"), ("2026-12-14", "2026-12-14")]


def test_a_repeated_run_makes_no_calls_and_stores_the_expected_layout(tmp_path):
    api = FakeFyers()
    fetcher = make_fetcher(api)

    first = fetcher.get_option_chain_data(make_config(tmp_path))
    calls_after_first = len(api.calls)
    second = fetcher.get_option_chain_data(make_config(tmp_path))

    assert first.ok and second.ok
    assert len(api.calls) == calls_after_first
    store = OptionDataStore(tmp_path)
    assert store.expiries_with_contracts(SYMBOL) == ["2026-12-08"]
    assert set(store.recorded_contracts(SYMBOL, "2026-12-08")) == {"NSE:A", "NSE:B"}
    assert (store.history_folder(SYMBOL, "2026-12-08") / "NSE_A.parquet").exists()
    assert not (store.history_folder(SYMBOL, "2026-12-08") / "NSE_B.parquet").exists()


def test_a_later_run_requests_only_the_new_expiry_days(tmp_path):
    api = FakeFyers()
    make_fetcher(api).get_option_chain_data(make_config(tmp_path))
    api.calls.clear()

    HistoryOptionDataFetcher(api, sleep=lambda _: None, today=lambda: date(2026, 12, 16)).get_option_chain_data(make_config(tmp_path))

    assert api.calls == [("expiry_dates", "2026-12-14", "2026-12-15")]


def test_failed_contracts_are_retried_and_rate_limits_are_waited_out(tmp_path):
    api = FakeFyers(rate_limited_first=2)
    api.failing = {"NSE:A"}
    fetcher = make_fetcher(api)

    first = fetcher.get_option_chain_data(make_config(tmp_path))
    assert not first.ok and first.failed["contract candles"] == [SYMBOL]
    assert ("candles", "NSE:B") in api.calls and api.rate_limited == 0

    api.failing.clear()
    api.calls.clear()
    assert fetcher.get_option_chain_data(make_config(tmp_path)).ok
    assert api.calls == [("candles", "NSE:A")]


def test_contract_candles_step_reports_missing_contract_lists(tmp_path):
    result = make_fetcher(FakeFyers()).get_option_chain_data(make_config(tmp_path, latest_expiries=1))
    assert result.ok

    empty = tmp_path / "other"

    step = ContractCandlesStep(FakeFyers(), OptionDataStore(empty), make_config(empty))
    assert step.run([SYMBOL]) == [SYMBOL]


def test_batches_download_oldest_expiries_first_until_everything_is_done(tmp_path):
    api = FakeFyers()
    store = OptionDataStore(tmp_path)
    for expiry in ("2026-10-06", "2026-10-13", "2026-10-20"):
        store.save_contracts(SYMBOL, expiry, {"options": ["NSE:A"], "futures": []})

    result = make_fetcher(api).get_option_chain_data(make_config(tmp_path, expiry_batch_size=2))

    assert result.ok
    expiries = store.expiries_with_contracts(SYMBOL)
    assert len(expiries) == 4
    assert api.calls.count(("candles", "NSE:A")) == 4
    assert all(store.expiry_manifest(SYMBOL, e, *contract_history_range(e, 100)).is_complete(["NSE:A"]) for e in expiries[:3])


def test_only_expiries_inside_the_month_period_are_downloaded(tmp_path):
    api = FakeFyers()
    store = OptionDataStore(tmp_path)
    for expiry in ("2026-09-29", "2026-10-06", "2026-10-13", "2026-11-03"):
        store.save_contracts(SYMBOL, expiry, {"options": ["NSE:A"], "futures": []})

    result = make_fetcher(api).get_option_chain_data(make_config(tmp_path, from_month="2026-10", to_month="2026-10"))

    assert result.ok
    assert api.calls.count(("candles", "NSE:A")) == 2
    done = [e for e in store.expiries_with_contracts(SYMBOL) if store.recorded_contracts(SYMBOL, e)]
    assert done == ["2026-10-06", "2026-10-13"]


def test_parallel_calls_record_every_contract_and_count_failures(tmp_path):
    api = FakeFyers()
    api.failing = {"NSE:B"}
    store = OptionDataStore(tmp_path)
    for expiry in ("2026-10-06", "2026-10-13"):
        store.save_contracts(SYMBOL, expiry, {"options": [f"NSE:A", "NSE:B", "NSE:C", "NSE:D"], "futures": []})

    result = make_fetcher(api).get_option_chain_data(make_config(tmp_path, parallel_calls=4))

    assert not result.ok
    start, end = contract_history_range("2026-10-06", 100)
    manifest_ = store.expiry_manifest(SYMBOL, "2026-10-06", start, end)
    assert set(manifest_.contracts) == {"NSE:A", "NSE:C", "NSE:D"}
    assert manifest_.contracts["NSE:A"]["status"] == "ok" and manifest_.contracts["NSE:C"]["status"] == "no_data"


def test_a_missing_candle_file_is_downloaded_again_and_a_stale_contract_list_is_refreshed(tmp_path):
    api = FakeFyers()
    fetcher = make_fetcher(api)
    fetcher.get_option_chain_data(make_config(tmp_path))
    store = OptionDataStore(tmp_path)
    (store.history_folder(SYMBOL, "2026-12-08") / "NSE_A.parquet").unlink()
    listing = store.contracts_file(SYMBOL, "2026-12-08")
    listing.write_text(listing.read_text().replace(date.today().isoformat(), "2026-12-01"))
    api.calls.clear()

    assert fetcher.get_option_chain_data(make_config(tmp_path)).ok

    assert ("contracts", "2026-12-08") in api.calls
    assert api.calls.count(("candles", "NSE:A")) == 1 and ("candles", "NSE:B") not in api.calls


def test_no_data_contracts_are_final_unless_retry_no_data_is_set(tmp_path):
    api = FakeFyers()
    fetcher = make_fetcher(api)
    fetcher.get_option_chain_data(make_config(tmp_path))
    api.calls.clear()

    fetcher.get_option_chain_data(make_config(tmp_path))
    assert ("candles", "NSE:B") not in api.calls

    fetcher.get_option_chain_data(make_config(tmp_path, retry_no_data=True))
    assert api.calls == [("candles", "NSE:B")]


def test_an_ok_reply_without_candles_is_recorded_as_no_data_and_not_retried(tmp_path):
    api = FakeFyers()
    api.fno_historical_data = lambda data: api.calls.append(("candles", data["symbol"])) or {"s": "ok", "candles": []}
    fetcher = make_fetcher(api)

    result = fetcher.get_option_chain_data(make_config(tmp_path))
    api.calls.clear()
    fetcher.get_option_chain_data(make_config(tmp_path))

    assert result.ok and ("candles", "NSE:A") not in api.calls


def test_an_expiry_batch_size_below_one_is_rejected():
    with pytest.raises(ValueError):
        HistoryOptionDataConfig(symbols=("NIFTY",), expiry_batch_size=0)


def test_underlying_candles_come_from_the_injected_source(tmp_path):
    class Source:
        def sync(self, symbols, years):
            self.seen = (list(symbols), years)
            return ["BAD"]

    source = Source()
    fetcher = HistoryOptionDataFetcher(FakeFyers(), underlying_candles=source, symbol_resolver=lambda s: SYMBOL, sleep=lambda _: None, today=lambda: TODAY)

    result = fetcher.get_option_chain_data(HistoryOptionDataConfig(symbols=("NIFTY",), years=0.5, output_dir=str(tmp_path)))

    assert source.seen == (["NIFTY"], 0.5) and result.failed["underlying candles"] == ["BAD"]
    assert OptionDataStore(tmp_path).expiries_with_contracts(SYMBOL) == ["2026-12-08"]
