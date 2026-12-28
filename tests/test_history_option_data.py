import json
import os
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


def test_availability_discovery_fetches_missing_historical_and_active_expiries_without_writing(tmp_path):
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


def test_availability_discovery_avoids_expired_api_for_fully_active_window(tmp_path):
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
    active_calls = []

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
        yield "NSE:A", manifest.NO_DATA, None
        assert store.recorded_contracts(SYMBOL, expiry)["NSE:A"]["status"] == manifest.NO_DATA
        yield "NSE:B", manifest.NO_DATA, None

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
    assert step.run([SYMBOL]) == []
    assert sorted(calls) == ([] if active else sorted(names[:2] + [names[6]]))
    assert plans[0]["state"] == ("already_processed" if active else "pending")
    assert (plans[0]["processed"], plans[0]["total"]) == ((7, 7) if active else (4, 7))
    assert (progress == [] if active else progress[-1] == (SYMBOL, expiry, 7, 7, 0))
    assert not step.has_pending([SYMBOL])
    assert all(store.recorded_contracts(SYMBOL, expiry)[name]["status"] == manifest.OK for name in names[:4])
    assert store.recorded_contracts(SYMBOL, expiry)[names[6]]["status"] == manifest.NO_DATA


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
    {"s": "no_data"},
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


def test_active_contract_is_initially_downloaded_with_force_retry_enabled(tmp_path):
    expiry, contract = "2026-12-20", "NSE:TESTCE"
    store = OptionDataStore(tmp_path)
    store.save_contracts(SYMBOL, expiry, {"futures": [], "options": [contract], "history_source": "history"})
    store.save_expiry_dates(SYMBOL, {"active_options": [expiry], "active_futures": []})
    config = make_config(tmp_path, trading_from="2026-12-01", trading_to="2026-12-01",
                         retry_missing_greeks=True, force_retry_missing_greeks=True)
    calls = []

    class Source:
        def history(self, request):
            calls.append(request["symbol"])
            return CANDLES

    for _ in range(2):
        assert ContractCandlesStep(Source(), store, config, today=TODAY).run([SYMBOL]) == []
    assert calls == [contract]
    assert store.has_missing_greeks(SYMBOL, expiry, contract, "2026-12-01", "2026-12-01")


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
