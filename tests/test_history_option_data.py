import json
import os
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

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
    return HistoryOptionDataFetcher(api, sleep=lambda _: None, today=lambda: TODAY, active_contracts=lambda *args: {})


def make_config(tmp_path, **overrides):
    # The call caps are off here: the tests use a no-op sleep, which would make a real-clock limiter spin.
    overrides = {"max_calls_per_second": None, "max_calls_per_minute": None,
                 "enable_non_expired_expiries": True, **overrides}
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


@pytest.mark.parametrize("values", [
    {"trading_from": "2026-01-01"},
    {"trading_from": "2026-01-02", "trading_to": "2026-01-01"},
    {"trading_from": "20260101", "trading_to": "2026-01-02"},
    {"trading_from": "2026-01-01", "trading_to": "2026-01-02", "from_month": "2026-01"},
])
def test_invalid_trading_ranges_are_rejected(values):
    with pytest.raises(ValueError):
        HistoryOptionDataConfig(symbols=(SYMBOL,), **values)


def test_trading_range_fetches_expiries_after_the_selected_day_and_reuses_history(tmp_path):
    class RangeFyers(FakeFyers):
        def expiry_dates(self, data):
            self.calls.append(("expiry_dates", data["range_from"], data["range_to"]))
            return {"s": "ok", "data": {"expiry_dates": {
                "futures": [], "options": ["2026-09-01", "2026-10-15", "2026-12-08"],
            }}}

    api = RangeFyers()
    config = make_config(tmp_path, trading_from="2026-09-01", trading_to="2026-09-02")
    fetcher = make_fetcher(api)

    assert fetcher.get_option_chain_data(config).ok
    assert ("expiry_dates", "2026-09-01", "2026-12-10") in api.calls
    assert [call[1] for call in api.calls if call[0] == "contracts"] == [
        "2026-09-01", "2026-10-15", "2026-12-08",
    ]
    before = len(api.calls)
    assert fetcher.get_option_chain_data(config).ok
    assert len(api.calls) == before


def test_targeted_retry_calls_only_saved_failed_contracts_without_discovery(tmp_path):
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, "2026-12-08", {"futures": [], "options": ["NSE:A", "NSE:B"]})
    store.save_contracts(SYMBOL, "2026-12-09", {"futures": [], "options": ["NSE:OTHER"]})
    api = FakeFyers()
    details = []
    fetcher = HistoryOptionDataFetcher(api, sleep=lambda _: None, today=lambda: TODAY,
                                       on_retry=lambda _, entries: details.extend(entries))
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-02",
                         retry_missing_greeks=True, force_retry_missing_greeks=True)
    result = fetcher.get_option_chain_data(config, retry_targets={"2026-12-08": {"NSE:A"}})
    assert result.ok
    assert api.calls == [("candles", "NSE:A")]
    assert {item["contract"] for item in details} == {"NSE:A"}
    assert details[-1]["state"] == "retried"


@pytest.mark.parametrize("targets", [
    {"2026-12-08": {"NSE:MISSING"}},
    {"2026-12-09": {"NSE:A"}},
])
def test_targeted_retry_fails_when_saved_contract_list_or_target_is_missing(tmp_path, targets):
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, "2026-12-08", {"futures": [], "options": ["NSE:A"]})
    api = FakeFyers()
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-02")
    assert not make_fetcher(api).get_option_chain_data(config, retry_targets=targets).ok
    assert api.calls == []


@pytest.mark.parametrize("retry_greeks", [False, True])
def test_targeted_retry_active_contract_preserves_greek_retry_setting(tmp_path, retry_greeks):
    expiry, contract = "2026-12-20", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract, "NSE:OTHERCE"]})
    columns = CANDLES["columns"] + ["implied_volatility", "delta", "gamma", "theta", "vega"]
    store.save_candles(SYMBOL, expiry, contract, {
        "columns": columns, "candles": [row + [None] * 5 for row in CANDLES["candles"]],
    })
    saved = store.expiry_manifest(SYMBOL, expiry, "2026-12-01", "2026-12-01")
    saved.record(contract, manifest.OK)
    saved.save()
    calls = []

    class Source:
        def history(self, request):
            calls.append(("history", request["symbol"]))
            return CANDLES

        def fno_historical_data(self, request):
            calls.append(("fno", request["symbol"]))
            return {"s": "ok", "columns": columns,
                    "candles": [row + [14, 0.5, 0.01, -1, 2] for row in CANDLES["candles"]]}

    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01",
                         retry_missing_greeks=retry_greeks, force_retry_missing_greeks=retry_greeks,
                         enable_non_expired_expiries=False)
    fetcher = HistoryOptionDataFetcher(Source(), sleep=lambda _: None, today=lambda: TODAY)
    assert fetcher.get_option_chain_data(config, retry_targets={expiry: {contract}}).ok
    assert calls and all(symbol == contract for _, symbol in calls)
    assert calls[-1] == ("fno" if retry_greeks else "history", contract)
    frame = pd.read_parquet(store.history_folder(SYMBOL, expiry) / layout.candle_file_name(contract))
    assert frame["delta"].notna().all() == retry_greeks


@pytest.mark.parametrize("stale_active_list", [False, True])
def test_disabled_active_expiries_produce_an_empty_successful_plan(tmp_path, stale_active_list):
    class NoExpired(FakeFyers):
        def expiry_dates(self, data):
            return {"s": "ok", "data": {"expiry_dates": {"futures": [], "options": []}}}

    store = OptionDataStore(tmp_path)
    if stale_active_list:
        store.save_expiry_dates(SYMBOL, {"from": "2026-12-13", "to": "2026-12-13",
                                        "options": [], "futures": [], "active_options": ["2026-12-20"]})
        store.save_contracts(SYMBOL, "2026-12-20", {"futures": [], "options": ["NSE:STALECE"]})
    plans = []

    def active(*args):
        pytest.fail("Active contracts must not be discovered when disabled")

    fetcher = HistoryOptionDataFetcher(NoExpired(), sleep=lambda _: None, today=lambda: TODAY,
                                      active_contracts=active, on_expiry_plan=lambda _, plan: plans.append(plan))
    config = make_config(tmp_path, trading_from="2026-12-13", trading_to="2026-12-13",
                         enable_non_expired_expiries=False)
    assert fetcher.get_option_chain_data(config).ok
    assert plans and all(plan == [] for plan in plans)


def test_disabled_active_expiries_downloads_only_expired_contracts(tmp_path):
    class NoNewExpiries(FakeFyers):
        def expiry_dates(self, data):
            return {"s": "ok", "data": {"expiry_dates": {"futures": [], "options": []}}}

    store = OptionDataStore(tmp_path)
    store.save_expiry_dates(SYMBOL, {"from": "2026-12-02", "to": "2026-12-13",
                                    "options": ["2026-12-13", "2026-12-14", "2026-12-20"],
                                    "futures": [], "active_options": ["2026-12-14", "2026-12-20"]})
    store.save_contracts(SYMBOL, "2026-12-20", {"futures": [], "options": ["NSE:STALECE"]})
    plans, api = [], NoNewExpiries()

    def active(*args):
        pytest.fail("Active contracts must not be discovered when disabled")

    fetcher = HistoryOptionDataFetcher(api, sleep=lambda _: None, today=lambda: TODAY,
                                      active_contracts=active, on_expiry_plan=lambda _, plan: plans.append(plan))
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01",
                         enable_non_expired_expiries=False)
    assert fetcher.get_option_chain_data(config).ok
    assert [call[1] for call in api.calls if call[0] == "contracts"] == ["2026-12-13"]
    assert all(item["expiry"] == "2026-12-13" for plan in plans for item in plan)
    assert not store.history_folder(SYMBOL, "2026-12-20").exists()
    assert store.load_expiry_dates(SYMBOL)["active_options"] == ["2026-12-14", "2026-12-20"]


@pytest.mark.parametrize("fail_first", [False, True])
def test_fetcher_reports_current_expiry_and_processed_contracts(tmp_path, fail_first):
    api = FakeFyers()
    if fail_first:
        api.failing.add("NSE:A")
    progress = []
    fetcher = HistoryOptionDataFetcher(
        api, sleep=lambda _: None, today=lambda: TODAY,
        on_expiry_progress=lambda *values: progress.append(values),
    )
    result = fetcher.get_option_chain_data(make_config(tmp_path))
    assert progress[0] == (SYMBOL, "2026-12-08", 0, 2, 0)
    assert progress[-1] == (SYMBOL, "2026-12-08", 2, 2, int(fail_first))
    assert result.ok is not fail_first


@pytest.fixture
def enable_active_discovery(monkeypatch):
    from local_runner import expiry_discovery

    defaults = expiry_discovery.load_download_settings()
    monkeypatch.setattr(expiry_discovery, "load_download_settings",
                        lambda: {**defaults, "enable_non_expired_expiries": True})


def test_availability_discovery_fetches_missing_historical_and_active_expiries_without_writing(
    tmp_path, enable_active_discovery,
):
    from local_runner.run_local import discover_availability_expiries

    store = OptionDataStore(tmp_path)
    saved = {"from": "2026-01-01", "to": "2026-12-19", "options": ["2026-11-23"], "futures": []}
    store.save_expiry_dates(SYMBOL, saved)
    calls = []

    class Api:
        def expiry_dates(self, data):
            calls.append(("historical", data["range_from"], data["range_to"]))
            return {"s": "ok", "data": {"expiry_dates": {"options": ["2026-12-22"], "futures": []}}}

    def active(symbol, start, end):
        calls.append(("active", symbol, start, end))
        return {"2026-12-29": {"options": ["NSE:CE"], "futures": []},
                "2027-01-25": {"options": ["NSE:PE"], "futures": []},
                "2027-02-23": {"options": ["NSE:CE"], "futures": []}}

    result = discover_availability_expiries(
        store, SYMBOL, "2026-11-23", "2026-11-23", today=date(2026, 12, 26),
        api_factory=Api, active_contracts=active,
    )
    assert calls == [("historical", "2026-12-20", "2026-12-25"),
                     ("active", SYMBOL, "2026-12-26", "2027-03-02")]
    assert result["options"] == ["2026-11-23", "2026-12-22"]
    assert result["active_options"] == ["2026-12-29", "2027-01-25", "2027-02-23"]
    assert result["from"] == "2026-01-01" and result["to"] == "2026-12-25"
    assert store.load_expiry_dates(SYMBOL) == saved


def test_availability_discovery_excludes_saved_active_expiries_when_disabled(tmp_path, monkeypatch):
    from local_runner import expiry_discovery
    from local_runner.run_local import discover_availability_expiries

    defaults = expiry_discovery.load_download_settings()
    monkeypatch.setattr(expiry_discovery, "load_download_settings",
                        lambda: {**defaults, "enable_non_expired_expiries": False})
    store = OptionDataStore(tmp_path)
    saved = {"from": "2026-12-01", "to": "2026-12-13",
             "options": ["2026-12-12", "2026-12-14", "2026-12-20"],
             "futures": [], "active_options": ["2026-12-20"]}
    store.save_expiry_dates(SYMBOL, saved)

    def unexpected(*args):
        pytest.fail("Active discovery must not run when disabled")

    result = discover_availability_expiries(store, SYMBOL, "2026-12-01", "2026-12-01", today=TODAY,
                                            api_factory=unexpected, active_contracts=unexpected)
    assert result["options"] == ["2026-12-12"]
    assert "active_options" not in result
    assert store.load_expiry_dates(SYMBOL) == saved


def test_availability_discovery_limits_disjoint_historical_request_and_reports_errors(tmp_path):
    from local_runner.run_local import discover_availability_expiries

    store = OptionDataStore(tmp_path)
    store.save_expiry_dates(SYMBOL, {
        "from": "2025-01-01", "to": "2025-12-31", "options": [], "futures": [],
    })
    calls = []

    class Api:
        def expiry_dates(self, data):
            calls.append((data["range_from"], data["range_to"]))
            return {"s": "error", "message": "unavailable"}

    with pytest.raises(RuntimeError, match="Expiry discovery failed"):
        discover_availability_expiries(store, SYMBOL, "2026-02-01", "2026-02-01",
                                       today=date(2026, 12, 26), api_factory=Api)
    assert calls == [("2026-02-01", "2026-05-11")]


def test_availability_discovery_ignores_extra_expiry_response_fields(tmp_path):
    from local_runner.run_local import discover_availability_expiries

    class Api:
        def expiry_dates(self, data):
            return {"s": "ok", "data": {"expiry_dates": {
                "options": ["2026-02-24"], "futures": [], "metadata": None,
            }}}

    store = OptionDataStore(tmp_path)
    result = discover_availability_expiries(
        store, SYMBOL, "2026-02-01", "2026-02-01", today=date(2026, 12, 26), api_factory=Api,
    )

    assert result["options"] == ["2026-02-24"]
    assert result["futures"] == []
    assert store.load_expiry_dates(SYMBOL) is None


def test_download_expiry_dates_preserves_additional_expiry_kinds(tmp_path):
    class Api(FakeFyers):
        def expiry_dates(self, data):
            return {"s": "ok", "data": {"expiry_dates": {
                "options": ["2026-12-08"], "futures": [], "other": ["2026-12-08"],
            }}}

    assert make_fetcher(Api()).get_option_chain_data(make_config(tmp_path)).ok
    assert OptionDataStore(tmp_path).load_expiry_dates(SYMBOL)["other"] == ["2026-12-08"]


def test_availability_discovery_avoids_expired_api_for_fully_active_window(tmp_path, enable_active_discovery):
    from local_runner.run_local import discover_availability_expiries

    def unexpected_api():
        pytest.fail("Historical API must not be used for a fully active window")

    result = discover_availability_expiries(
        OptionDataStore(tmp_path), SYMBOL, "2026-12-26", "2026-12-26",
        today=date(2026, 12, 26), api_factory=unexpected_api,
        active_contracts=lambda *args: {"2027-01-25": {"options": ["NSE:PE"], "futures": []}},
    )
    assert result["active_options"] == ["2027-01-25"]
    assert result["active_from"] == "2026-12-26"
    assert result["active_to"] == "2027-04-04"


def test_trading_range_passes_exact_boundaries_to_underlying_source(tmp_path):
    class Source:
        def sync_range(self, symbols, start, end):
            self.call = (symbols, start, end)
            return []

    source = Source()
    config = HistoryOptionDataConfig(
        symbols=(SYMBOL,), output_dir=str(tmp_path), trading_from="2026-12-01", trading_to="2026-12-02",
        max_calls_per_second=None, max_calls_per_minute=None, call_interval_seconds=0,
    )
    result = HistoryOptionDataFetcher(
        FakeFyers(), source, sleep=lambda _: None, today=lambda: TODAY, active_contracts=lambda *args: {},
    ).get_option_chain_data(config)
    assert result.ok
    assert source.call == ((SYMBOL,), "2026-12-01", "2026-12-02")


def test_trading_range_downloads_active_expiries_using_history_without_future_candles(tmp_path):
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, "2027-02-01", {"futures": [], "options": ["NSE:STALECE"]})
    requests = []

    class ActiveFyers(FakeFyers):
        def history(self, data):
            requests.append(data)
            return CANDLES

    api = ActiveFyers()
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-02")
    active_calls, checks = [], []

    def active_contracts(symbol, start, end):
        active_calls.append((symbol, start, end))
        return {
            TODAY.isoformat(): {"futures": [], "options": ["NSE:EXPIRINGTODAYCE"]},
            "2026-12-20": {"futures": [], "options": ["NSE:FUTURECE"]},
            "2027-03-11": {"futures": [], "options": ["NSE:LASTCE"]},
            "2027-03-12": {"futures": [], "options": ["NSE:OUTSIDECE"]},
        }

    fetcher = HistoryOptionDataFetcher(
        api, sleep=lambda _: None, today=lambda: TODAY, active_contracts=active_contracts,
        on_save_check=lambda *args: checks.append(args),
    )
    assert fetcher.get_option_chain_data(config).ok
    assert active_calls == [(SYMBOL, TODAY.isoformat(), "2027-03-11")]
    assert [request["symbol"] for request in requests] == ["NSE:EXPIRINGTODAYCE", "NSE:FUTURECE", "NSE:LASTCE"]
    assert all((request["range_from"], request["range_to"]) == ("2026-12-01", "2026-12-02")
               for request in requests)
    assert all(request["oi_flag"] == 1 and "include_greeks" not in request for request in requests)
    assert ("candles", "NSE:FUTURECE") not in api.calls
    frame = pd.read_parquet(store.history_folder(SYMBOL, "2026-12-20") / "NSE_FUTURECE.parquet")
    assert frame["implied_volatility"].isna().all()
    assert frame["open_interest"].tolist() == [100, 120]
    assert (SYMBOL, "2026-12-20", "NSE:FUTURECE", "saved",
            "Greeks not available (contract download)") in checks
    assert not store.history_folder(SYMBOL, "2027-02-01").exists()
    coverage = next(row for row in catalog.greeks_coverage(store, SYMBOL) if row["expiry"] == "2026-12-20")
    assert coverage["history_source"] == "history"
    assert (coverage["with_greeks"], coverage["without_greeks"]) == (0, 1)
    saved = store.load_expiry_dates(SYMBOL)
    assert saved["to"] == "2026-12-13"
    assert saved["active_to"] == "2027-03-11"
    assert saved["active_fetched_on"] == TODAY.isoformat()
    before = len(requests)
    assert fetcher.get_option_chain_data(config).ok
    assert len(requests) == before
    assert len(active_calls) == 2


def test_active_contract_history_failure_is_reported_and_not_marked_complete(tmp_path):
    class ActiveFyers(FakeFyers):
        def history(self, data):
            return {"s": "error", "code": -50, "message": "bad history"}

    fetcher = HistoryOptionDataFetcher(
        ActiveFyers(), sleep=lambda _: None, today=lambda: TODAY,
        active_contracts=lambda *args: {"2026-12-20": {"futures": [], "options": ["NSE:ACTIVECE"]}},
    )
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-02")
    result = fetcher.get_option_chain_data(config)
    assert result.failed["contract candles"] == [SYMBOL]
    assert "NSE:ACTIVECE" not in OptionDataStore(tmp_path).recorded_contracts(SYMBOL, "2026-12-20")


def test_active_history_splits_long_selected_ranges_into_at_most_100_days(tmp_path):
    requests = []

    class ActiveFyers(FakeFyers):
        def history(self, data):
            requests.append(data)
            return {"s": "ok", "candles": []}

    fetcher = HistoryOptionDataFetcher(
        ActiveFyers(), sleep=lambda _: None, today=lambda: TODAY,
        active_contracts=lambda *args: {"2026-12-20": {"futures": [], "options": ["NSE:ACTIVECE"]}},
    )
    assert fetcher.get_option_chain_data(
        make_config(tmp_path, trading_from="2026-08-01", trading_to="2026-12-02"),
    ).ok
    assert [(request["range_from"], request["range_to"]) for request in requests] == [
        ("2026-08-01", "2026-11-08"), ("2026-11-09", "2026-12-02"),
    ]


def test_partition_folders_and_manifest_resume_and_reset(tmp_path):
    assert layout.expiry_folder(tmp_path, SYMBOL, "2026-08-25") == tmp_path / "symbol=NSE%3ANIFTY50-INDEX" / "year=2026" / "month=8" / "expiry=2026-08-25"


def test_expiry_folder_rejects_non_date_expiry(tmp_path):
    """A slash smuggled into `expiry` must not add extra path segments (e.g. `year=../../x`)."""
    with pytest.raises(ValueError):
        layout.expiry_folder(tmp_path, SYMBOL, "../../etc-01-01")
    with pytest.raises(ValueError):
        layout.expiry_folder(tmp_path, SYMBOL, "not-a-date")

    expiry_manifest = manifest.ExpiryManifest(tmp_path, "S", "e", "2026-08-31", "2026-12-08")
    (tmp_path / layout.candle_file_name("A")).touch()
    expiry_manifest.record("A", manifest.OK, 10, "x", "y")
    expiry_manifest.record("B", manifest.NO_DATA)
    expiry_manifest.save()

    assert manifest.ExpiryManifest(tmp_path, "S", "e", "2026-08-31", "2026-12-08").is_complete(["A", "B"])
    assert not manifest.ExpiryManifest(tmp_path, "S", "e", "2026-09-01", "2026-12-08").is_done("A")


def test_manifest_retains_completed_work_for_previous_ranges(tmp_path):
    first = manifest.ExpiryManifest(tmp_path, "S", "e", "2026-01-01", "2026-01-31")
    first.record("A", manifest.NO_DATA)
    first.save()
    second = manifest.ExpiryManifest(tmp_path, "S", "e", "2026-02-01", "2026-02-28")
    second.record("B", manifest.NO_DATA)
    second.save()

    assert manifest.ExpiryManifest(tmp_path, "S", "e", "2026-01-01", "2026-01-31").is_done("A")
    assert manifest.ExpiryManifest(tmp_path, "S", "e", "2026-02-01", "2026-02-28").is_done("B")


def test_merging_contract_history_preserves_old_days_and_existing_greeks(tmp_path):
    store = OptionDataStore(tmp_path)
    old = {**CANDLES, "columns": CANDLES["columns"] + ["delta"],
           "candles": [row + [0.5] for row in CANDLES["candles"]]}
    store.save_candles(SYMBOL, "2026-12-08", "NSE:ACE", old)
    later = {**CANDLES, "candles": [[row[0] + 86400, *row[1:]] for row in CANDLES["candles"]]}

    rows, _, _ = store.save_candles(SYMBOL, "2026-12-08", "NSE:ACE", later, merge=True)
    saved = pd.read_parquet(store.history_folder(SYMBOL, "2026-12-08") / layout.candle_file_name("NSE:ACE"))

    assert rows == 4
    assert saved["datetime"].dt.date.nunique() == 2
    assert saved["delta"].notna().sum() == 2


def test_verify_saved_candles_detects_missing_or_changed_returned_data(tmp_path):
    store = OptionDataStore(tmp_path)
    expiry, contract = "2026-12-08", "NSE:ACE"
    store.save_candles(SYMBOL, expiry, contract, CANDLES)
    store.verify_saved_candles(SYMBOL, expiry, contract, CANDLES)
    file = store.history_folder(SYMBOL, expiry) / layout.candle_file_name(contract)
    saved = pd.read_parquet(file)
    changed = saved.copy()
    changed.loc[0, "close"] += 1
    changed.to_parquet(file, index=False)
    with pytest.raises(ValueError, match="values differ"):
        store.verify_saved_candles(SYMBOL, expiry, contract, CANDLES)
    saved.iloc[1:].to_parquet(file, index=False)
    with pytest.raises(ValueError, match="missing returned rows"):
        store.verify_saved_candles(SYMBOL, expiry, contract, CANDLES)


@pytest.mark.parametrize("fail_check", [False, True])
def test_download_reports_saved_verification_result(tmp_path, monkeypatch, fail_check):
    checks = []
    if fail_check:
        def fail(*args):
            raise ValueError("Saved values differ")
        monkeypatch.setattr(OptionDataStore, "verify_saved_candles", fail)
    fetcher = HistoryOptionDataFetcher(FakeFyers(), sleep=lambda _: None, today=lambda: TODAY,
                                     active_contracts=lambda *args: {},
                                     on_save_check=lambda *args: checks.append(args))
    result = fetcher.get_option_chain_data(make_config(tmp_path))
    assert result.ok is not fail_check
    assert checks == [(SYMBOL, "2026-12-08", "NSE:A", "failed" if fail_check else "saved",
                       "ValueError" if fail_check else "Greeks not applicable")]


@pytest.mark.parametrize(("contract", "greeks", "existing_greeks", "expected"), [
    ("NSE:TESTCE", [[0, 0, 0, 0, 0]] * 2, None, "Greeks available (contract download)"),
    ("NSE:TESTCE", None, None, "Greeks not available (contract download)"),
    ("NSE:TESTCE", [[0, None, 0, 0, 0], [None] * 5], None,
     "Greeks partially available (contract download)"),
    ("NSE:TESTCE", None, [[1, 0.5, 0.1, -1, 2]] * 2, "Greeks available (contract download)"),
    ("NSE:TESTFUT", None, None, "Greeks not applicable"),
])
def test_after_download_check_reports_saved_greek_availability(tmp_path, contract, greeks, existing_greeks, expected):
    expiry = "2026-12-08"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {
        "futures": [contract] if contract.endswith("FUT") else [],
        "options": [contract] if contract.endswith("CE") else [],
    })
    greek_columns = ["implied_volatility", "delta", "gamma", "theta", "vega"]
    if existing_greeks:
        store.save_candles(SYMBOL, expiry, contract, {
            **CANDLES, "columns": CANDLES["columns"] + greek_columns,
            "candles": [row + values for row, values in zip(CANDLES["candles"], existing_greeks)],
        })
    response = CANDLES if greeks is None else {
        **CANDLES, "columns": CANDLES["columns"] + greek_columns,
        "candles": [row + values for row, values in zip(CANDLES["candles"], greeks)],
    }

    class Source:
        def fno_historical_data(self, request):
            return response

    checks = []
    step = ContractCandlesStep(Source(), store, make_config(tmp_path), today=TODAY,
                               on_save_check=lambda *args: checks.append(args))
    assert step.run([SYMBOL]) == []
    assert checks == [(SYMBOL, expiry, contract, "saved", expected)]


def test_after_download_check_combines_greeks_across_contract_chunks(tmp_path):
    columns = CANDLES["columns"] + ["implied_volatility", "delta", "gamma", "theta", "vega"]
    row = CANDLES["candles"][0]
    responses = iter([
        {"s": "ok", "columns": columns, "candles": [[row[0] - 100 * 86400, *row[1:], 1, 1, 1, 1, 1]]},
        {"s": "ok", "columns": columns, "candles": [[*row, None, None, None, None, None]]},
    ])

    class Source:
        def fno_historical_data(self, request):
            return next(responses)

    checks = []
    step = ContractCandlesStep(Source(), OptionDataStore(tmp_path), make_config(tmp_path), today=TODAY,
                               on_save_check=lambda *args: checks.append(args))
    step._download_with_greek_comparison(SYMBOL, "2026-12-08", "NSE:TESTCE", "2026-08-01", "2026-12-02")
    assert checks == [(SYMBOL, "2026-12-08", "NSE:TESTCE", "saved",
                       "Greeks partially available (contract download)")]


def test_missing_fields_and_suspected_candles_keep_zero_values(tmp_path):
    from history_option_data.storage.store import DATA_COLUMNS, MISSING_CANDLE

    store = OptionDataStore(tmp_path)
    columns = CANDLES["columns"] + ["implied_volatility", "delta", "gamma", "theta", "vega"]
    row = [*CANDLES["candles"][0], 0, 0, 0, None, 0]
    row[1] = None
    row[5] = None
    store.save_candles(SYMBOL, "2026-12-08", "NSE:ACE", {"columns": columns, "candles": [row]})
    moment = pd.Timestamp("2026-12-01 09:15")
    expected = pd.to_datetime(["2026-12-01 09:15", "2026-12-01 09:16"])

    gaps = store.data_gap_masks(SYMBOL, "2026-12-08", "NSE:ACE", "2026-12-01", "2026-12-01",
                                expected, include_greeks=True)

    assert gaps[moment] == sum(1 << DATA_COLUMNS.index(field) for field in ("open", "volume", "theta"))
    assert gaps[expected[1]] == MISSING_CANDLE
    store.save_candles(SYMBOL, "2026-12-08", "NSE:ACE", CANDLES, merge=True)
    saved = pd.read_parquet(store.history_folder(SYMBOL, "2026-12-08") / layout.candle_file_name("NSE:ACE"))
    assert saved["volume"].notna().all()
    assert saved.loc[0, "delta"] == 0


def test_underlying_timestamps_use_only_saved_selected_dates(tmp_path):
    folder = layout.symbol_folder(tmp_path, SYMBOL) / "interval=1" / "year=2026" / "month=12"
    folder.mkdir(parents=True)
    pd.DataFrame({"_datetime": pd.to_datetime(["2026-12-01 09:15", "2026-12-02 09:15"])}).to_parquet(
        folder / "part-0.parquet", index=False)
    assert catalog.underlying_timestamps(tmp_path, SYMBOL, "2026-12-01", "2026-12-01").tolist() == [
        pd.Timestamp("2026-12-01 09:15")]
    assert catalog.underlying_timestamps(tmp_path, SYMBOL, "2026-11-01", "2026-11-01") is None


def test_json_write_preserves_previous_file_when_replace_fails(tmp_path, monkeypatch):
    file = tmp_path / "manifest.json"
    layout.write_json(file, {"old": True})

    def fail_replace(self, target):
        raise OSError("replace failed")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        layout.write_json(file, {"new": True})

    assert json.loads(file.read_text()) == {"old": True}
    assert list(tmp_path.iterdir()) == [file]


@pytest.mark.skipif(os.name != "nt", reason="Windows file sharing behavior")
def test_atomic_replace_retries_a_transient_windows_permission_error(tmp_path, monkeypatch):
    file = tmp_path / "manifest.json"
    layout.write_json(file, {"old": True})
    replace = Path.replace
    attempts = []

    def retry_once(self, target):
        attempts.append(1)
        if len(attempts) == 1:
            raise PermissionError("file is temporarily busy")
        return replace(self, target)

    monkeypatch.setattr(Path, "replace", retry_once)
    layout.write_json(file, {"new": True})
    assert len(attempts) == 2
    assert json.loads(file.read_text()) == {"new": True}


def test_candle_write_preserves_previous_file_when_replace_fails(tmp_path, monkeypatch):
    store = OptionDataStore(tmp_path)
    store.save_candles(SYMBOL, "2026-12-08", "NSE:A", CANDLES)
    file = store.history_folder(SYMBOL, "2026-12-08") / layout.candle_file_name("NSE:A")
    previous = file.read_bytes()

    def fail_replace(self, target):
        raise OSError("replace failed")

    monkeypatch.setattr(Path, "replace", fail_replace)
    with pytest.raises(OSError, match="replace failed"):
        store.save_candles(SYMBOL, "2026-12-08", "NSE:A", CANDLES)

    assert file.read_bytes() == previous
    assert list(file.parent.iterdir()) == [file]


def test_contract_progress_is_saved_before_next_contract_finishes(tmp_path, monkeypatch):
    store = OptionDataStore(tmp_path)
    expiry = "2026-12-08"
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": ["NSE:A", "NSE:B"]})
    step = ContractCandlesStep(FakeFyers(), store, make_config(tmp_path))

    def outcomes(*args):
        yield "NSE:A", manifest.NO_DATA, None, None
        assert store.recorded_contracts(SYMBOL, expiry)["NSE:A"]["status"] == manifest.NO_DATA
        yield "NSE:B", manifest.NO_DATA, None, None

    monkeypatch.setattr(step, "_fetch_in_parallel", outcomes)
    assert step.run([SYMBOL]) == []
    assert set(store.recorded_contracts(SYMBOL, expiry)) == {"NSE:A", "NSE:B"}


def test_contract_progress_includes_previously_recorded_no_data_on_resume(tmp_path):
    store = OptionDataStore(tmp_path)
    expiry = "2026-12-08"
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": ["NSE:A", "NSE:B"]})
    step = ContractCandlesStep(FakeFyers(), store, make_config(tmp_path), today=TODAY)
    start, end = step._history_range(expiry)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    saved.record("NSE:B", manifest.NO_DATA)
    saved.save()
    progress = []
    step = ContractCandlesStep(FakeFyers(), store, make_config(tmp_path), today=TODAY,
                               on_progress=lambda *values: progress.append(values))

    assert step.run([SYMBOL]) == []
    assert progress == [(SYMBOL, expiry, 1, 2, 0), (SYMBOL, expiry, 2, 2, 0)]


def test_expiry_plan_lists_all_expiries_before_contract_candles_start(tmp_path):
    class MultipleExpiries(FakeFyers):
        def expiry_dates(self, data):
            return {"s": "ok", "data": {"expiry_dates": {
                "options": ["2026-11-24", "2026-12-08"], "futures": [],
            }}}

    api = MultipleExpiries()
    plans = []
    fetcher = HistoryOptionDataFetcher(
        api, sleep=lambda _: None, today=lambda: TODAY,
        on_expiry_plan=lambda symbol, entries: plans.append((symbol, entries, list(api.calls))),
    )
    assert fetcher.get_option_chain_data(make_config(tmp_path)).ok
    assert [entry["expiry"] for entry in plans[0][1]] == ["2026-11-24", "2026-12-08"]
    assert all(entry["state"] == "pending" for entry in plans[0][1])
    assert not any(call[0] == "candles" for call in plans[0][2])
    assert [entry["total"] for entry in plans[1][1]] == [2, 2]


def test_expiry_plan_identifies_already_processed_contracts(tmp_path):
    store = OptionDataStore(tmp_path)
    expiry = "2026-12-08"
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": ["NSE:B"]})
    step = ContractCandlesStep(FakeFyers(), store, make_config(tmp_path), today=TODAY)
    start, end = step._history_range(expiry)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    saved.record("NSE:B", manifest.NO_DATA)
    saved.save()
    plans = []
    step = ContractCandlesStep(FakeFyers(), store, make_config(tmp_path), today=TODAY,
                               on_plan=lambda symbol, entries: plans.append(entries))

    assert step.run([SYMBOL]) == []
    assert plans == [[{"expiry": expiry, "state": "already_processed", "processed": 1, "total": 1, "failed": 0}]]


@pytest.mark.parametrize("retry_missing", [False, True])
def test_missing_data_check_reports_its_phase_before_download(tmp_path, monkeypatch, retry_missing):
    phases, scan_phases, download_phases = [], [], []

    class CandleFyers(FakeFyers):
        def history_underlying_symbols(self, data):
            return {"s": "ok", "data": {"contracts": {"futures": [], "options": ["NSE:TESTCE"]}}}

        def fno_historical_data(self, data):
            download_phases.append(phases[-1])
            return CANDLES

    store = OptionDataStore(tmp_path)
    store.save_candles(SYMBOL, "2026-12-08", "NSE:TESTCE", CANDLES)
    original = OptionDataStore.data_gap_info

    def observe_scan(self, *args, **kwargs):
        scan_phases.append(phases[-1])
        return original(self, *args, **kwargs)

    monkeypatch.setattr(OptionDataStore, "data_gap_info", observe_scan)
    fetcher = HistoryOptionDataFetcher(CandleFyers(), sleep=lambda _: None, today=lambda: TODAY,
                                      on_step=phases.append)
    config = make_config(tmp_path, retry_missing_greeks=retry_missing)

    assert fetcher.get_option_chain_data(config).ok
    if retry_missing:
        assert scan_phases[0] == "Checking missing candle data and Greeks"
    else:
        assert scan_phases == []
    assert download_phases == ["contract candles"]
    assert phases[-1] == "contract candles"
    assert ("Checking missing candle data and Greeks" in phases) is retry_missing


@pytest.mark.parametrize("active", [False, True])
def test_retry_missing_greeks_only_retries_options_with_gaps_in_selected_dates(tmp_path, active):
    expiry = "2026-12-20" if active else "2026-12-08"
    names = ["NSE:PARTIALCE", "NSE:MISSINGPE", "NSE:COMPLETECE", "NSE:OUTSIDEPE", "NSE:NODATACE",
             "NSE:TESTFUT", "NSE:PREVIOUSPE"]
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [names[5]], "options": names[:5] + [names[6]]})
    store.save_expiry_dates(SYMBOL, {"active_options": [expiry] if active else [], "active_futures": []})
    greek_columns = ["implied_volatility", "delta", "gamma", "theta", "vega"]
    complete = {**CANDLES, "columns": CANDLES["columns"] + greek_columns,
                "candles": [row + [14.4, 0.5, 0.0003, -4.2, 1.4] for row in CANDLES["candles"]]}
    partial = {**complete, "candles": [complete["candles"][0], complete["candles"][1][:-1] + [None]]}
    outside = {**partial, "candles": [[row[0] + 86400, *row[1:]] for row in partial["candles"]]}
    for name, response in [(names[0], partial), (names[1], CANDLES), (names[2], complete),
                           (names[3], outside), (names[5], CANDLES), (names[6], CANDLES)]:
        store.save_candles(SYMBOL, expiry, name, response)
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01")
    start, end = ContractCandlesStep(FakeFyers(), store, config, today=TODAY)._history_range(expiry)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    for name in names:
        saved.record(name, manifest.NO_DATA if name in (names[4], names[6]) else manifest.OK)
    saved.save()

    calls, plans, progress = [], [], []

    class NoData:
        def fno_historical_data(self, request):
            calls.append(request["symbol"])
            return {"s": "no_data"}

        def history(self, request):
            calls.append(request["symbol"])
            return {"s": "no_data"}

    step = ContractCandlesStep(NoData(), store, config, today=TODAY)
    assert step.run([SYMBOL]) == []
    assert calls == []

    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01", retry_missing_greeks=True)
    step = ContractCandlesStep(NoData(), store, config, today=TODAY,
                               on_plan=lambda symbol, entries: plans.extend(entries),
                               on_progress=lambda *values: progress.append(values))
    assert step.run([SYMBOL]) == ([SYMBOL] if active else [])
    assert sorted(calls) == sorted(names[:2])
    assert plans[0]["state"] == "pending"
    assert (plans[0]["processed"], plans[0]["total"]) == (5, 7)
    assert progress[-1] == (SYMBOL, expiry, 7, 7, 2 if active else 0)
    assert not step.has_pending([SYMBOL])
    assert all(store.recorded_contracts(SYMBOL, expiry)[name]["status"] == manifest.OK for name in names[:4])
    assert store.recorded_contracts(SYMBOL, expiry)[names[6]]["status"] == manifest.NO_DATA


def test_retry_downloads_unfinished_expanded_history_without_underlying_reference(tmp_path):
    expiry, contract = "2026-12-08", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    columns = CANDLES["columns"] + ["implied_volatility", "delta", "gamma", "theta", "vega"]
    row = [int(pd.Timestamp("2026-12-07 09:15", tz="Asia/Kolkata").timestamp()),
           10.5, 11, 10, 10.75, 5, 100, 14.4, 0.5, 0.0003, -4.2, 1.4]
    store.save_candles(SYMBOL, expiry, contract, {"columns": columns, "candles": [row]})
    old_start, end = contract_history_range(expiry, 3)
    saved = store.expiry_manifest(SYMBOL, expiry, old_start, end)
    saved.record(contract, manifest.OK)
    saved.save()
    earlier = [int(pd.Timestamp("2026-12-01 09:15", tz="Asia/Kolkata").timestamp()), *row[1:]]
    calls, details, plans = [], [], []

    class Source:
        def fno_historical_data(self, request):
            calls.append(request)
            return {"s": "ok", "columns": columns, "candles": [earlier, row]}

    config = make_config(tmp_path, contract_history_days=8, retry_missing_greeks=True)
    step = ContractCandlesStep(Source(), store, config, today=TODAY,
                               on_retry=lambda symbol, entries: details.extend(entries),
                               on_plan=lambda symbol, entries: plans.extend(entries))
    assert step.run([SYMBOL]) == []
    assert plans[0]["state"] == "pending"
    assert [(call["range_from"], call["range_to"]) for call in calls] == [("2026-12-01", "2026-12-08")]
    assert store.expiry_manifest(SYMBOL, expiry, "2026-12-01", "2026-12-08").is_done(contract)
    assert len(pd.read_parquet(store.history_folder(SYMBOL, expiry) / layout.candle_file_name(contract))) == 2
    assert details[0]["reason"] == "Unfinished download for requested range"


@pytest.mark.parametrize("retry_missing", [False, True])
def test_trading_range_expands_short_expired_history_and_reuses_completed_range(tmp_path, retry_missing):
    expiry, contract = "2026-12-08", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    later = [[row[0] + 6 * 86400, *row[1:]] for row in CANDLES["candles"]]
    store.save_candles(SYMBOL, expiry, contract, {**CANDLES, "candles": later})
    old = store.expiry_manifest(SYMBOL, expiry, "2026-12-07", expiry)
    old.record(contract, manifest.OK)
    old.save()
    requests = []

    class Source:
        def fno_historical_data(self, request):
            requests.append(request)
            return {**CANDLES, "candles": CANDLES["candles"] + later}

    config = make_config(tmp_path, contract_history_days=2, trading_from="2026-12-01",
                         trading_to="2026-12-01", retry_missing_greeks=retry_missing,
                         force_retry_missing_greeks=False)
    assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == []
    assert [(request["range_from"], request["range_to"]) for request in requests] == [
        ("2026-12-01", "2026-12-08")]
    assert store.expiry_manifest(SYMBOL, expiry, "2026-12-01", expiry).is_done(contract)
    frame = pd.read_parquet(store.history_folder(SYMBOL, expiry) / layout.candle_file_name(contract))
    assert set(frame["datetime"].dt.strftime("%Y-%m-%d")) == {"2026-12-01", "2026-12-07"}
    if not retry_missing:
        assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == []
        assert len(requests) == 1


@pytest.mark.parametrize(("trading_to", "gap_day", "expected_calls", "expected_end"), [
    ("2026-09-18", "2026-09-13", 0, "2026-09-18"),
    ("2026-09-18", "2026-09-14", 2, "2026-09-18"),
    ("2026-09-18", "2026-09-18", 2, "2026-09-18"),
    ("2026-09-18", "2026-09-19", 0, "2026-09-18"),
    ("2026-12-23", "2026-12-22", 2, "2026-12-22"),
    ("2026-12-23", "2026-12-23", 0, "2026-12-22"),
])
def test_retry_checks_each_expiry_only_on_selected_days_in_its_99_day_window(
    tmp_path, trading_to, gap_day, expected_calls, expected_end,
):
    expiry, contract = "2026-12-22", "NSE:TESTCE"
    days = ["2026-09-13", "2026-09-14", "2026-09-18", "2026-09-19", "2026-12-22", "2026-12-23"]
    columns = CANDLES["columns"] + ["implied_volatility", "delta", "gamma", "theta", "vega"]
    candles = [[int(pd.Timestamp(f"{day} 09:15", tz="Asia/Kolkata").timestamp()),
                10.5, 11, 10, 10.75, 5, 100, 14.4, None if day == gap_day else 0.5, 0.0003, -4.2, 1.4]
               for day in days]
    response = {"s": "ok", "columns": columns, "candles": candles}
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    store.save_candles(SYMBOL, expiry, contract, response)
    config = make_config(tmp_path, trading_from="2026-09-13", trading_to=trading_to,
                         retry_missing_greeks=True, force_retry_missing_greeks=False)
    start, end = contract_history_range(expiry, config.contract_history_days)
    saved = store.expiry_manifest(SYMBOL, expiry, min(start, config.trading_from), end)
    saved.record(contract, manifest.OK)
    saved.save()
    calls, references = [], []

    class Source:
        def fno_historical_data(self, request):
            calls.append(request)
            return response

    def reference(symbol, first, last):
        references.append((first, last))
        return pd.DatetimeIndex([pd.Timestamp(f"{day} 09:15") for day in days if first <= day <= last])

    for _ in range(2):
        step = ContractCandlesStep(Source(), store, config, today=date(2026, 12, 29), reference=reference)
        assert step.run([SYMBOL]) == []

    assert len(calls) == expected_calls
    assert references and all(window == ("2026-09-14", expected_end) for window in references)


def test_expanded_expired_history_splits_long_requests(tmp_path):
    expiry, contract = "2026-04-19", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    requests = []

    class Source:
        def fno_historical_data(self, request):
            requests.append((request["range_from"], request["range_to"]))
            stamp = int(pd.Timestamp(f"{request['range_from']} 09:15", tz="Asia/Kolkata").timestamp())
            return {**CANDLES, "candles": [[stamp, *CANDLES["candles"][0][1:]]]}

    config = make_config(tmp_path, contract_history_days=2, trading_from="2026-01-02",
                         trading_to="2026-01-10", retry_missing_greeks=False,
                         force_retry_missing_greeks=False)
    assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == []
    assert requests == [("2026-01-02", "2026-04-11"), ("2026-04-12", "2026-04-19")]
    frame = pd.read_parquet(store.history_folder(SYMBOL, expiry) / layout.candle_file_name(contract))
    assert set(frame["datetime"].dt.strftime("%Y-%m-%d")) == {"2026-01-02", "2026-04-12"}


@pytest.mark.parametrize(("response", "expected_calls", "expected_result"), [
    ({"s": "no_data"}, 1, []),
    ({"s": "error", "code": -1}, 2, [SYMBOL]),
])
def test_unfinished_range_preserves_existing_candles_after_empty_or_failed_download(
    tmp_path, response, expected_calls, expected_result,
):
    expiry, contract = "2026-12-08", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    store.save_candles(SYMBOL, expiry, contract, CANDLES)
    file = store.history_folder(SYMBOL, expiry) / layout.candle_file_name(contract)
    original = file.read_bytes()
    config = make_config(tmp_path, contract_history_days=8, retry_missing_greeks=True)
    calls = []

    class Source:
        def fno_historical_data(self, request):
            calls.append(request)
            return response

    for _ in range(2):
        assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == expected_result
    assert len(calls) == expected_calls
    assert file.read_bytes() == original
    saved = store.expiry_manifest(SYMBOL, expiry, "2026-12-01", "2026-12-08")
    assert saved.contracts.get(contract, {}).get("status") == (
        manifest.NO_DATA if response["s"] == "no_data" else None)


def test_unchanged_greek_retry_is_persisted_skipped_and_can_be_forced(tmp_path):
    expiry, contract = "2026-12-08", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    original = {**CANDLES, "columns": CANDLES["columns"] + ["delta"],
                "candles": [CANDLES["candles"][0] + [0.5], CANDLES["candles"][1] + [None]]}
    store.save_candles(SYMBOL, expiry, contract, original)
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01", retry_missing_greeks=True)
    start, end = contract_history_range(expiry, config.contract_history_days)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    saved.record(contract, manifest.OK)
    saved.save()
    calls = []

    class Source:
        def fno_historical_data(self, request):
            calls.append(request["symbol"])
            return original

    def run(settings):
        assert ContractCandlesStep(Source(), store, settings, today=TODAY).run([SYMBOL]) == []

    run(config)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    fingerprint = saved.greek_retry_fingerprint(contract, "2026-12-01", "2026-12-01")
    assert fingerprint == store.greek_gap_fingerprint(SYMBOL, expiry, contract, "2026-12-01", "2026-12-01")
    saved.record(contract, manifest.OK)
    saved.save()
    other_range = store.expiry_manifest(SYMBOL, expiry, "2026-01-01", "2026-01-02")
    other_range.save()
    assert store.expiry_manifest(SYMBOL, expiry, start, end).greek_retry_fingerprint(
        contract, "2026-12-01", "2026-12-01") == fingerprint
    run(config)
    assert len(calls) == 1
    run(make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01",
                    retry_missing_greeks=True, force_retry_missing_greeks=True))
    assert len(calls) == 2
    run(make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-02", retry_missing_greeks=True))
    assert len(calls) == 3

    changed = {**CANDLES, "columns": CANDLES["columns"] + ["delta"],
               "candles": [CANDLES["candles"][0] + [None], CANDLES["candles"][1] + [0.5]]}
    store.save_candles(SYMBOL, expiry, contract, changed)
    run(config)
    assert len(calls) == 4


@pytest.mark.parametrize("response", [
    {"s": "error", "code": -1},
    {**CANDLES, "candles": CANDLES["candles"][:1]},
])
def test_unsuccessful_or_incomplete_greek_retry_does_not_suppress_next_attempt(tmp_path, response):
    expiry, contract = "2026-12-08", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    store.save_candles(SYMBOL, expiry, contract, CANDLES)
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01", retry_missing_greeks=True)
    start, end = contract_history_range(expiry, config.contract_history_days)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    saved.record(contract, manifest.OK)
    saved.save()
    calls = []

    class Source:
        def fno_historical_data(self, request):
            calls.append(request["symbol"])
            return response

    for _ in range(2):
        ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL])
        assert store.expiry_manifest(SYMBOL, expiry, start, end).greek_retry_fingerprint(
            contract, "2026-12-01", "2026-12-01") is None
    assert calls == [contract, contract]


def test_no_data_retry_is_remembered_until_forced(tmp_path):
    expiry, contract = "2026-12-08", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    store.save_candles(SYMBOL, expiry, contract, CANDLES)
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01", retry_missing_greeks=True)
    start, end = contract_history_range(expiry, config.contract_history_days)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    saved.record(contract, manifest.OK)
    saved.save()
    calls = []

    class Source:
        def fno_historical_data(self, request):
            calls.append(request["symbol"])
            return {"s": "no_data"}

    for settings in (config, config, make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01",
                                                   retry_missing_greeks=True, force_retry_missing_greeks=True)):
        assert ContractCandlesStep(Source(), store, settings, today=TODAY).run([SYMBOL]) == []
    assert calls == [contract, contract]
    assert store.recorded_contracts(SYMBOL, expiry)[contract]["status"] == manifest.OK


def test_retry_selects_missing_values_and_suspected_minutes_and_reports_them(tmp_path):
    expiry = "2026-12-08"
    complete_name, gap_name, future, no_data, missing_file = (
        "NSE:COMPLETECE", "NSE:GAPCE", "NSE:TESTFUT", "NSE:NODATAPE", "NSE:FILEPE")
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [future], "options": [
        complete_name, gap_name, no_data, missing_file]})
    columns = CANDLES["columns"] + ["implied_volatility", "delta", "gamma", "theta", "vega"]
    complete = {"s": "ok", "columns": columns, "candles": [row + [0, 0, 0, 0, 0] for row in CANDLES["candles"]]}
    gap = {**complete, "candles": complete["candles"][:1]}
    missing_volume = {**CANDLES, "candles": [[*CANDLES["candles"][0][:5], None, 100], CANDLES["candles"][1]]}
    for name, response in ((complete_name, complete), (gap_name, gap), (future, missing_volume)):
        store.save_candles(SYMBOL, expiry, name, response)
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01", retry_missing_greeks=True)
    start, end = contract_history_range(expiry, config.contract_history_days)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    for name in (complete_name, gap_name, future, missing_file):
        saved.record(name, manifest.OK)
    saved.record(no_data, manifest.NO_DATA)
    saved.save()
    expected = pd.to_datetime(["2026-12-01 09:15", "2026-12-01 09:16"])
    calls, details = [], []

    class Source:
        def fno_historical_data(self, request):
            calls.append(request["symbol"])
            return {gap_name: gap, future: missing_volume}.get(request["symbol"], {"s": "no_data"})

    def run(settings):
        step = ContractCandlesStep(Source(), store, settings, today=TODAY,
                                   reference=lambda *_: expected,
                                   on_retry=lambda _, rows: details.extend(rows))
        assert step.run([SYMBOL]) == []

    run(config)
    assert set(calls) == {gap_name, future, missing_file}
    planned = {item["contract"]: item for item in details if item["state"] == "pending"}
    assert planned[gap_name]["suspected"] == 1
    assert "2026-12-01T09:16" in planned[gap_name]["examples"]
    assert planned[future]["fields"] == "volume"
    assert planned[missing_file]["reason"] == "No saved file"
    assert any(item["contract"] == no_data and item["state"] == "skipped" for item in details)
    assert {item["contract"] for item in details if item["state"] == "unchanged"} == {gap_name, future}
    details.clear()
    run(config)
    assert len(calls) == 3
    assert {item["contract"] for item in details if item["state"] == "unchanged"} == {gap_name, future}
    run(make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01",
                    retry_missing_greeks=True, force_retry_missing_greeks=True))
    assert set(calls[3:]) == {gap_name, future, missing_file, no_data}


def test_missing_underlying_reference_is_reported_without_inventing_gaps(tmp_path):
    expiry, contract = "2026-12-08", "NSE:TESTFUT"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [contract], "options": []})
    store.save_candles(SYMBOL, expiry, contract, CANDLES)
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01", retry_missing_greeks=True)
    start, end = contract_history_range(expiry, config.contract_history_days)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    saved.record(contract, manifest.OK)
    saved.save()
    details = []
    api = FakeFyers()
    step = ContractCandlesStep(api, store, config, today=TODAY, on_retry=lambda _, rows: details.extend(rows))

    assert step.run([SYMBOL]) == []
    assert api.calls == []
    assert details[0]["reason"] == "Timestamp coverage unknown"
    assert details[0]["reference"] == "unavailable"
    assert details[0]["suspected"] == 0


@pytest.mark.parametrize("active", [False, True])
@pytest.mark.parametrize("option", [False, True])
@pytest.mark.parametrize("response", ["ok", "no_data", "error"])
def test_force_retry_fetches_missing_selected_rows_without_underlying_reference(tmp_path, active, option, response):
    expiry = "2026-12-20" if active else "2026-12-08"
    contract = "NSE:TESTCE" if option else "NSE:TESTFUT"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {
        "futures": [] if option else [contract], "options": [contract] if option else [],
    })
    store.save_expiry_dates(SYMBOL, {
        "active_futures": [expiry] if active and not option else [],
        "active_options": [expiry] if active and option else [],
    })
    outside = {**CANDLES, "candles": [[row[0] + 86400, *row[1:]] for row in CANDLES["candles"]]}
    store.save_candles(SYMBOL, expiry, contract, outside)
    file = store.history_folder(SYMBOL, expiry) / layout.candle_file_name(contract)
    original = file.read_bytes()
    base = dict(trading_from="2026-12-01", trading_to="2026-12-01", retry_missing_greeks=True)
    config = make_config(tmp_path, **base, force_retry_missing_greeks=False)
    start, end = ContractCandlesStep(FakeFyers(), store, config, today=TODAY)._history_range(expiry)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    saved.record(contract, manifest.OK)
    saved.save()
    calls, details = [], []

    class Source:
        def _fetch(self, api, request):
            calls.append((api, request["symbol"]))
            return CANDLES if response == "ok" else {"s": response}

        def history(self, request):
            return self._fetch("history", request)

        def fno_historical_data(self, request):
            return self._fetch("fno", request)

    step = ContractCandlesStep(Source(), store, config, today=TODAY,
                               on_retry=lambda _, entries: details.extend(entries))
    assert step.run([SYMBOL]) == []
    assert calls == []
    assert details[0]["reason"] == "No saved candles in selected range"
    assert details[0]["reference"] == "unavailable"
    assert details[0]["state"] == "not checked"

    details.clear()
    force = make_config(tmp_path, **base, force_retry_missing_greeks=True)
    step = ContractCandlesStep(Source(), store, force, today=TODAY,
                               on_retry=lambda _, entries: details.extend(entries))
    assert step.run([SYMBOL]) == ([SYMBOL] if response == "error" else [])
    apis = ["history" if active else "fno"]
    if active and option and response == "ok":
        apis.append("fno")
    assert calls == [(api, contract) for api in apis]
    assert details[0]["reason"] == "No saved candles in selected range"
    assert details[0]["state"] == "pending"
    assert store.expiry_manifest(SYMBOL, expiry, start, end).contracts[contract]["status"] == manifest.OK
    if response == "ok":
        frame = pd.read_parquet(file)
        assert set(frame["datetime"].dt.strftime("%Y-%m-%d")) == {"2026-12-01", "2026-12-02"}
    else:
        assert file.read_bytes() == original


def test_skipped_contract_does_not_claim_data_was_checked_when_retry_disabled(tmp_path):
    expiry, contract = "2026-12-08", "NSE:TESTFUT"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [contract], "options": []})
    store.save_candles(SYMBOL, expiry, contract, CANDLES)
    config = make_config(tmp_path, retry_missing_greeks=False, force_retry_missing_greeks=False)
    start, end = ContractCandlesStep(FakeFyers(), store, config, today=TODAY)._history_range(expiry)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    saved.record(contract, manifest.OK)
    saved.save()
    details = []

    step = ContractCandlesStep(FakeFyers(), store, config, today=TODAY,
                               on_retry=lambda _, entries: details.extend(entries))
    assert step.run([SYMBOL]) == []
    assert details[0]["reason"] == "Previously processed; data not checked"
    assert details[0]["reference"] == "not checked"


def test_failed_forced_retry_allows_an_ordinary_retry(tmp_path):
    expiry, contract = "2026-12-08", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    store.save_candles(SYMBOL, expiry, contract, CANDLES)
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01", retry_missing_greeks=True)
    start, end = contract_history_range(expiry, config.contract_history_days)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    saved.record(contract, manifest.OK)
    saved.save()
    responses = iter([CANDLES, {"s": "error", "code": -1}, CANDLES])
    calls = []

    class Source:
        def fno_historical_data(self, request):
            calls.append(request["symbol"])
            return next(responses)

    assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == []
    force = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01",
                        retry_missing_greeks=True, force_retry_missing_greeks=True)
    assert ContractCandlesStep(Source(), store, force, today=TODAY).run([SYMBOL]) == [SYMBOL]
    assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == []
    assert calls == [contract, contract, contract]


def test_improved_greek_retry_remains_eligible_for_another_retry(tmp_path):
    expiry, contract = "2026-12-08", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    store.save_candles(SYMBOL, expiry, contract, CANDLES)
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01", retry_missing_greeks=True)
    start, end = contract_history_range(expiry, config.contract_history_days)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    saved.record(contract, manifest.OK)
    saved.save()
    calls = []

    class Source:
        def fno_historical_data(self, request):
            calls.append(request["symbol"])
            return {**CANDLES, "columns": CANDLES["columns"] + ["delta"],
                    "candles": [row + [0.5] for row in CANDLES["candles"]]}

    assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == []
    assert store.expiry_manifest(SYMBOL, expiry, start, end).greek_retry_fingerprint(
        contract, "2026-12-01", "2026-12-01") is None
    assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == []
    assert calls == [contract, contract]
    assert store.expiry_manifest(SYMBOL, expiry, start, end).greek_retry_fingerprint(
        contract, "2026-12-01", "2026-12-01") is not None


def test_new_gaps_do_not_hide_that_no_previous_gaps_improved(tmp_path):
    expiry, contract = "2026-12-08", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    store.save_candles(SYMBOL, expiry, contract, CANDLES)
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01", retry_missing_greeks=True)
    start, end = contract_history_range(expiry, config.contract_history_days)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    saved.record(contract, manifest.OK)
    saved.save()
    extra = [CANDLES["candles"][-1][0] + 60, *CANDLES["candles"][-1][1:]]
    calls = []

    class Source:
        def fno_historical_data(self, request):
            calls.append(request["symbol"])
            return {**CANDLES, "candles": [*CANDLES["candles"], extra]}

    for _ in range(2):
        assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == []
    assert calls == [contract]
    assert store.expiry_manifest(SYMBOL, expiry, start, end).greek_retry_fingerprint(
        contract, "2026-12-01", "2026-12-01") == store.greek_gap_fingerprint(
            SYMBOL, expiry, contract, "2026-12-01", "2026-12-01")


def test_retry_with_same_gap_count_but_filled_gap_is_not_suppressed(tmp_path):
    expiry, contract = "2026-12-08", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    store.save_candles(SYMBOL, expiry, contract, CANDLES)
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01", retry_missing_greeks=True)
    start, end = contract_history_range(expiry, config.contract_history_days)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    saved.record(contract, manifest.OK)
    saved.save()
    extra = [CANDLES["candles"][-1][0] + 60, *CANDLES["candles"][-1][1:]]
    calls = []

    class Source:
        def fno_historical_data(self, request):
            calls.append(request["symbol"])
            return {"s": "ok", "columns": CANDLES["columns"] + ["implied_volatility", "delta", "gamma", "theta", "vega"],
                    "candles": [CANDLES["candles"][0] + [None, 0.5, None, None, None],
                                CANDLES["candles"][1] + [None] * 5, extra + [15, None, 0.001, -5, 2]]}

    assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == []
    gaps = store.greek_gap_masks(SYMBOL, expiry, contract, "2026-12-01", "2026-12-01")
    assert sum(mask.bit_count() for mask in gaps.values()) == 10
    assert store.expiry_manifest(SYMBOL, expiry, start, end).greek_retry_fingerprint(
        contract, "2026-12-01", "2026-12-01") is None
    assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == []
    assert calls == [contract, contract]


def test_interrupted_active_history_resumes_history_before_greek_retry(tmp_path):
    expiry, contract = "2026-12-20", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract], "history_source": "history"})
    store.save_expiry_dates(SYMBOL, {"active_options": [expiry], "active_futures": []})
    config = make_config(tmp_path, trading_from="2026-08-01", trading_to="2026-12-02",
                         retry_missing_greeks=True)
    early = [int(pd.Timestamp("2026-10-01 09:15", tz="Asia/Kolkata").timestamp()), *CANDLES["candles"][0][1:]]
    calls = []

    class Source:
        def history(self, request):
            calls.append(("history", request["range_from"], request["range_to"]))
            if len(calls) == 2:
                return {"s": "error", "code": -1}
            rows = [early] if request["range_from"] == "2026-08-01" else CANDLES["candles"]
            return {"s": "ok", "candles": rows}

        def fno_historical_data(self, request):
            calls.append(("fno", request["range_from"], request["range_to"]))
            return {"s": "error", "code": -50}

    source = Source()
    assert ContractCandlesStep(source, store, config, today=TODAY).run([SYMBOL]) == [SYMBOL]
    assert not store.expiry_manifest(SYMBOL, expiry, "2026-08-01", "2026-12-02").is_done(contract)
    assert ContractCandlesStep(source, store, config, today=TODAY).run([SYMBOL]) == []
    assert calls == [
        ("history", "2026-08-01", "2026-11-08"), ("history", "2026-11-09", "2026-12-02"),
        ("history", "2026-08-01", "2026-11-08"), ("history", "2026-11-09", "2026-12-02"),
    ]
    assert store.expiry_manifest(SYMBOL, expiry, "2026-08-01", "2026-12-02").is_done(contract)
    assert len(pd.read_parquet(store.history_folder(SYMBOL, expiry) / layout.candle_file_name(contract))) == 3


@pytest.mark.parametrize("failure", ["error", "exception", "interrupt"])
def test_active_history_verifies_saved_chunks_before_later_failure(tmp_path, failure):
    from history_option_data.storage.download_queue import DownloadInterrupted

    expiry, contract = "2026-12-20", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    checks, calls = [], []
    expected = (SYMBOL, expiry, contract, "saved", "Greeks not available (contract download)")

    class Source:
        def history(self, request):
            calls.append(request)
            if len(calls) == 1:
                return CANDLES
            assert checks == [expected]
            if failure == "interrupt":
                raise DownloadInterrupted()
            if failure == "exception":
                raise OSError("history failed")
            return {"s": "error", "code": -1}

    step = ContractCandlesStep(Source(), store, make_config(tmp_path), today=TODAY,
                               on_save_check=lambda *args: checks.append(args))
    if failure == "error":
        assert step._download_and_check(SYMBOL, expiry, contract, "2026-08-01", "2026-12-02")[1] is None
    else:
        with pytest.raises(DownloadInterrupted if failure == "interrupt" else OSError):
            step._download_and_check(SYMBOL, expiry, contract, "2026-08-01", "2026-12-02")
    assert checks[0] == expected
    assert len(pd.read_parquet(store.history_folder(SYMBOL, expiry) / layout.candle_file_name(contract))) == 2


def test_active_history_reports_greek_status_per_saved_chunk(tmp_path):
    expiry, contract = "2026-12-20", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    first = [int(pd.Timestamp("2026-10-01 09:15", tz="Asia/Kolkata").timestamp()), *CANDLES["candles"][0][1:]]
    second = CANDLES["candles"][1]
    greek_columns = ["implied_volatility", "delta", "gamma", "theta", "vega"]
    store.save_candles(SYMBOL, expiry, contract, {
        "columns": CANDLES["columns"] + greek_columns, "candles": [first + [14, 0.5, 0.01, -1, 2]],
    })
    responses = iter([{"s": "ok", "candles": [first]}, {"s": "ok", "candles": [second]}])

    class Source:
        def history(self, request):
            return next(responses)

    checks = []
    step = ContractCandlesStep(Source(), store, make_config(tmp_path), today=TODAY,
                               on_save_check=lambda *args: checks.append(args))
    assert step._download_and_check(SYMBOL, expiry, contract, "2026-08-01", "2026-12-02")[1] is not None
    assert checks == [
        (SYMBOL, expiry, contract, "saved", "Greeks available (contract download)"),
        (SYMBOL, expiry, contract, "saved", "Greeks not available (contract download)"),
    ]


@pytest.mark.parametrize(("contract", "greeks_complete", "missing_candle", "failure"), [
    ("NSE:TESTFUT", False, True, None),
    ("NSE:TESTFUT", False, True, "history"),
    ("NSE:TESTCE", True, False, None),
    ("NSE:TESTCE", True, True, None),
    ("NSE:TESTCE", False, True, None),
    ("NSE:TESTCE", False, True, "history"),
    ("NSE:TESTCE", False, True, "fno"),
])
def test_active_retry_repairs_candles_before_requesting_missing_greeks(
    tmp_path, contract, greeks_complete, missing_candle, failure,
):
    expiry = "2026-12-20"
    is_option = contract.endswith("CE")
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {
        "futures": [] if is_option else [contract], "options": [contract] if is_option else [],
    })
    store.save_expiry_dates(SYMBOL, {"active_options": [expiry], "active_futures": [expiry]})
    greek_columns = ["implied_volatility", "delta", "gamma", "theta", "vega"]
    row = [*CANDLES["candles"][0][:5], None, CANDLES["candles"][0][6]]
    columns = CANDLES["columns"] + (greek_columns if greeks_complete else [])
    rows = [row + ([14, 0.5, 0.01, -1, 2] if greeks_complete else [])]
    if not missing_candle:
        rows.append(CANDLES["candles"][1] + ([14, 0.5, 0.01, -1, 2] if greeks_complete else []))
    store.save_candles(SYMBOL, expiry, contract, {
        "columns": columns, "candles": rows,
    })
    saved = store.expiry_manifest(SYMBOL, expiry, "2026-12-01", "2026-12-01")
    saved.record(contract, manifest.OK)
    saved.save()
    calls, checks = [], []

    class Source:
        def history(self, request):
            calls.append("history")
            if failure == "history":
                return {"s": "error", "code": -1}
            return CANDLES

        def fno_historical_data(self, request):
            calls.append("fno")
            if failure == "fno":
                return {"s": "error", "code": -50}
            return {**CANDLES, "columns": CANDLES["columns"] + greek_columns,
                    "candles": [values + [14, 0.5, 0.01, -1, 2] for values in CANDLES["candles"]]}

    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01",
                         retry_missing_greeks=True, force_retry_missing_greeks=False)
    reference = pd.to_datetime(["2026-12-01 09:15", "2026-12-01 09:16"])
    step = ContractCandlesStep(Source(), store, config, today=TODAY, reference=lambda *_: reference,
                               on_save_check=lambda *args: checks.append(args))
    assert step.run([SYMBOL]) == ([SYMBOL] if failure else [])
    needs_greeks = is_option and (not greeks_complete or missing_candle)
    assert calls == (["history", "fno"] if needs_greeks and failure != "history" else ["history"])
    frame = pd.read_parquet(store.history_folder(SYMBOL, expiry) / layout.candle_file_name(contract))
    if failure == "history":
        assert pd.isna(frame.loc[0, "volume"])
        assert checks[0][3] == "not checked"
        return
    assert frame["volume"].tolist() == [5, 7]
    assert checks[0][3] == "saved"
    if is_option and failure != "fno":
        assert frame[greek_columns].notna().all().all()
    if failure == "fno":
        assert checks[-1][3] == "not checked"


def test_force_retry_active_option_after_initial_history_download(tmp_path):
    expiry, contract = "2026-12-20", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract], "history_source": "history"})
    store.save_expiry_dates(SYMBOL, {"active_options": [expiry], "active_futures": []})
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01",
                         retry_missing_greeks=True, force_retry_missing_greeks=True)
    calls = []

    class Source:
        def history(self, request):
            calls.append(("history", request))
            return CANDLES

        def fno_historical_data(self, request):
            calls.append(("fno", request))
            return {**CANDLES, "columns": CANDLES["columns"] + ["implied_volatility", "delta", "gamma", "theta", "vega"],
                    "candles": [row + [14.4, 0.5, 0.0003, -4.2, 1.4] for row in CANDLES["candles"]]}

    for _ in range(2):
        assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == []
    assert [kind for kind, _ in calls] == ["history", "fno"]
    assert calls[1][1]["symbol"] == contract
    assert calls[1][1]["include_greeks"] == 1
    assert not store.has_missing_greeks(SYMBOL, expiry, contract, "2026-12-01", "2026-12-01")
    [coverage] = catalog.greeks_coverage(store, SYMBOL)
    assert (coverage["with_greeks"], coverage["without_greeks"]) == (1, 0)


@pytest.mark.parametrize("response", [{"s": "no_data"}, {"s": "error", "code": -50}])
def test_force_retry_active_option_reports_empty_or_failed_response_and_preserves_data(tmp_path, response):
    expiry, contract = "2026-12-20", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    store.save_expiry_dates(SYMBOL, {"active_options": [expiry], "active_futures": []})
    store.save_candles(SYMBOL, expiry, contract, CANDLES)
    saved = store.expiry_manifest(SYMBOL, expiry, "2026-12-01", "2026-12-01")
    saved.record(contract, manifest.OK)
    saved.save()
    file = store.history_folder(SYMBOL, expiry) / layout.candle_file_name(contract)
    previous = file.read_bytes()
    requests = []

    class Source:
        def fno_historical_data(self, request):
            requests.append(request)
            return response

    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01",
                         retry_missing_greeks=True, force_retry_missing_greeks=True)
    assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == [SYMBOL]
    assert requests[0]["include_greeks"] == 1
    assert file.read_bytes() == previous
    assert store.expiry_manifest(SYMBOL, expiry, "2026-12-01", "2026-12-01").contracts[contract]["status"] == manifest.OK


@pytest.mark.parametrize("last_response", ["ok", "error", "no_data"])
def test_force_retry_active_option_splits_ranges_and_retains_data_after_later_failure(tmp_path, last_response):
    expiry, contract = "2026-12-20", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    store.save_expiry_dates(SYMBOL, {"active_options": [expiry], "active_futures": []})
    store.save_candles(SYMBOL, expiry, contract, CANDLES)
    saved = store.expiry_manifest(SYMBOL, expiry, "2026-08-01", "2026-12-02")
    saved.record(contract, manifest.OK)
    saved.save()
    file = store.history_folder(SYMBOL, expiry) / layout.candle_file_name(contract)
    previous = file.read_bytes()
    requests = []
    columns = CANDLES["columns"] + ["implied_volatility", "delta", "gamma", "theta", "vega"]
    october = int(pd.Timestamp("2026-10-01 09:15", tz="Asia/Kolkata").timestamp())

    class Source:
        def fno_historical_data(self, request):
            requests.append(request)
            if len(requests) == 1:
                return {"s": "ok", "columns": columns, "candles": [[october, *CANDLES["candles"][0][1:], 14, 0.5, 0.01, -1, 2]]}
            if last_response != "ok":
                return {"s": last_response, "code": -50}
            return {"s": "ok", "columns": columns, "candles": [row + [14, 0.5, 0.01, -1, 2] for row in CANDLES["candles"]]}

    config = make_config(tmp_path, trading_from="2026-08-01", trading_to="2026-12-02",
                         retry_missing_greeks=True, force_retry_missing_greeks=True)
    assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == (
        [SYMBOL] if last_response != "ok" else []
    )
    assert [(request["range_from"], request["range_to"], request["include_greeks"]) for request in requests] == [
        ("2026-08-01", "2026-11-08", 1), ("2026-11-09", "2026-12-02", 1),
    ]
    if last_response != "ok":
        assert file.read_bytes() == previous
    else:
        assert len(pd.read_parquet(file)) == 3


def test_retry_missing_greeks_merges_returned_values(tmp_path):
    expiry, contract = "2026-12-08", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    store.save_expiry_dates(SYMBOL, {"active_options": [], "active_futures": []})
    columns = CANDLES["columns"] + ["implied_volatility", "delta", "gamma", "theta", "vega"]
    missing = {"columns": columns, "candles": [row + [None] * 5 for row in CANDLES["candles"]]}
    returned = {"s": "ok", "columns": columns,
                "candles": [row + [14.4, 0.5, 0.0003, -4.2, 1.4] for row in CANDLES["candles"]]}
    store.save_candles(SYMBOL, expiry, contract, missing)
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01", retry_missing_greeks=True)
    start, end = contract_history_range(expiry, config.contract_history_days)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    saved.record(contract, manifest.OK)
    saved.save()
    requests = []

    class Source:
        def fno_historical_data(self, request):
            requests.append(request)
            return returned

    step = ContractCandlesStep(Source(), store, config, today=TODAY)
    assert step.run([SYMBOL]) == []
    assert len(requests) == 1
    assert requests[0]["include_greeks"] == 1
    frame = pd.read_parquet(store.history_folder(SYMBOL, expiry) / layout.candle_file_name(contract))
    assert frame[["implied_volatility", "delta", "gamma", "theta", "vega"]].notna().all().all()
    assert not step.has_pending([SYMBOL])


@pytest.mark.parametrize("result", ["partial", "no_data", "error"])
def test_force_retry_preserves_existing_candles_and_greeks(tmp_path, result):
    expiry, contract = "2026-12-08", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract]})
    columns = CANDLES["columns"] + ["implied_volatility", "delta", "gamma", "theta", "vega"]
    first, second = CANDLES["candles"]
    original = {"columns": columns, "candles": [
        first + [None, 0.5, 0.003, -4.0, 1.0],
        second + [14.0, 0.3, 0.004, -3.0, 1.1],
        [first[0] + 86400, *first[1:], 13.0, 0.1, 0.002, -2.0, 2.0],
    ]}
    store.save_candles(SYMBOL, expiry, contract, original)
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01",
                         retry_missing_greeks=True, force_retry_missing_greeks=True)
    start, end = contract_history_range(expiry, config.contract_history_days)
    saved = store.expiry_manifest(SYMBOL, expiry, start, end)
    saved.record(contract, manifest.OK)
    fingerprint = store.greek_gap_fingerprint(SYMBOL, expiry, contract, "2026-12-01", "2026-12-01")
    saved.record_greek_retry(contract, "2026-12-01", "2026-12-01", fingerprint)
    saved.save()
    file = store.history_folder(SYMBOL, expiry) / layout.candle_file_name(contract)
    before = pd.read_parquet(file)
    calls = []

    class Source:
        def fno_historical_data(self, request):
            calls.append(request)
            if result == "partial":
                return {"s": "ok", "columns": columns,
                        "candles": [[first[0], 99, *first[2:], 16.0, 0.6, None, None, None]]}
            return {"s": result}

    failed = ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL])
    assert failed == ([SYMBOL] if result == "error" else [])
    assert len(calls) == 1
    assert calls[0]["include_greeks"] == 1
    after = pd.read_parquet(file)
    if result != "partial":
        pd.testing.assert_frame_equal(after, before)
        return
    pd.testing.assert_frame_equal(after.iloc[1:].reset_index(drop=True), before.iloc[1:].reset_index(drop=True))
    assert after.loc[0, "open"] == 99
    assert after.loc[0, "implied_volatility"] == 16
    assert after.loc[0, "delta"] == pytest.approx(0.6)
    assert after.loc[0, "gamma"] == before.loc[0, "gamma"]
    assert after.loc[0, "theta"] == before.loc[0, "theta"]
    assert after.loc[0, "vega"] == before.loc[0, "vega"]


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


def test_distinct_downloads_share_contract_workers_without_mixing_saved_data(tmp_path):
    rendezvous = threading.Barrier(2)
    store = OptionDataStore(tmp_path)
    other = "NSE:SBIN-EQ"
    expiry = "2026-10-06"
    store.save_contracts(SYMBOL, expiry, {"options": ["NSE:A"], "futures": []})
    store.save_contracts(other, expiry, {"options": ["NSE:B"], "futures": []})

    class Api(FakeFyers):
        def fno_historical_data(self, data):
            rendezvous.wait(timeout=5)
            return CANDLES

    with ThreadPoolExecutor(max_workers=2) as contracts, ThreadPoolExecutor(max_workers=2) as jobs:
        steps = [ContractCandlesStep(Api(), store, make_config(tmp_path, parallel_calls=2),
                                     today=TODAY, executor=contracts) for _ in range(2)]
        futures = [jobs.submit(step.run, [symbol]) for step, symbol in zip(steps, (SYMBOL, other))]
        assert [future.result(timeout=10) for future in futures] == [[], []]
    assert set(store.recorded_contracts(SYMBOL, expiry)) == {"NSE:A"}
    assert set(store.recorded_contracts(other, expiry)) == {"NSE:B"}


def test_pausing_a_job_cancels_its_queued_contracts_without_waiting_for_other_jobs(tmp_path, monkeypatch):
    from history_option_data.storage.download_queue import DownloadInterrupted

    release, waiting, paused = threading.Event(), threading.Event(), threading.Event()
    downloaded = []

    def check():
        waiting.set()
        if paused.is_set():
            raise DownloadInterrupted()

    with ThreadPoolExecutor(max_workers=1) as contracts, ThreadPoolExecutor(max_workers=1) as jobs:
        blocker = contracts.submit(release.wait, 5)
        step = ContractCandlesStep(FakeFyers(), OptionDataStore(tmp_path), make_config(tmp_path, parallel_calls=4),
                                   executor=contracts, check=check)
        monkeypatch.setattr(step, "_download_with_greek_comparison", lambda *args: downloaded.append(args))
        future = jobs.submit(lambda: list(step._fetch_in_parallel(
            contracts, SYMBOL, "2026-10-06", ["NSE:A", "NSE:B"], "2026-01-01", "2026-01-02",
        )))
        try:
            assert waiting.wait(2)
            paused.set()
            with pytest.raises(DownloadInterrupted):
                future.result(timeout=2)
            assert not blocker.done()
            assert downloaded == []
        finally:
            release.set()
        assert blocker.result(timeout=2)
        assert contracts.submit(lambda: "available").result(timeout=2) == "available"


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
