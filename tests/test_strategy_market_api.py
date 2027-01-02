import json
import multiprocessing
import os
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from functools import partial
from http.server import BaseHTTPRequestHandler, HTTPServer, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import MagicMock

import duckdb
import pandas as pd
import pytest

from history_option_data.storage.calculation_service import CalculationService, _queue_snapshot
from history_option_data.storage.chain_server import ChainApi, build_api, make_handler
from history_option_data.storage.duckdb_reader import OptionDataReader
from history_option_data.storage.layout import symbol_folder
from history_option_data.storage.option_chain_view import OptionChainView
from history_option_data.storage.store import OptionDataStore
from history_option_data.storage.strategy_engine.journal import ResearchJournal
from history_option_data.storage.strategy_engine.market_api import HistoricalCandleStreams, HttpHistoricalApi
from history_option_data.storage.strategy_engine.runner import ResearchRunner
from history_option_data.storage.strategy_engine.runs import ResearchRuns
from history_option_data.storage.strategy_engine.strategies import CandleAuditStrategy
from history_option_data.storage.strategy_engine.definitions import example_definition
from history_option_data.storage.strategy_engine.option_market import load_option_events

SYMBOL = "NSE:NIFTY50-INDEX"
DAY = "2026-12-21"


def _controlled_candle_load(entered, root, symbol, start, end, interval):
    if symbol in ("FIRST", SYMBOL):
        entered.set()
        while True:
            time.sleep(1)
    if symbol in ("FIRST", "SECOND"):
        return symbol, ()
    return HistoricalCandleStreams._load(root, symbol, start, end, interval)


def _crash_candle_load(*_args):
    os._exit(17)


def _save_candles(root, frame=None):
    if frame is None:
        times = pd.date_range(f"{DAY} 09:15", periods=375, freq="min")
        frame = pd.DataFrame({"_datetime": times, "open": 100.0, "high": 102.0, "low": 99.0, "close": 101.0})
    folder = symbol_folder(root, SYMBOL) / "interval=1" / "year=2026" / "month=12"
    folder.mkdir(parents=True, exist_ok=True)
    frame.to_parquet(folder / "part-0.parquet")
    return frame


@pytest.fixture
def api_server(tmp_path):
    underlying = tmp_path / "underlying"
    _save_candles(underlying)
    store = OptionDataStore(tmp_path / "options")
    with duckdb.connect() as connection:
        reader = OptionDataReader(store, underlying, connection)
        api = ChainApi(reader, OptionChainView(reader), store)
        server = HTTPServer(("127.0.0.1", 0), make_handler(api))
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", api, underlying
        finally:
            api.close()
            server.shutdown()
            thread.join(timeout=5)
            server.server_close()


def _ready_event(market, after=0):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        response = market.next_event(after)
        if response.status != "pending":
            return response
        time.sleep(0.01)
    pytest.fail("Historical stream did not finish loading")


def test_http_pipeline_delivers_next_closed_candle_and_persists_audit(api_server, tmp_path):
    base, _, _ = api_server
    market = HttpHistoricalApi(base, SYMBOL, DAY, DAY)
    try:
        first = _ready_event(market)
        assert first.status == "event"
        assert first.event.sequence == 1
        assert first.event.as_of.isoformat() == f"{DAY}T09:20:00+05:30"
        assert first.event.data["close"] == 101
        assert "events" not in first.event.data
        assert market.next_event(0) == first

        journal = ResearchJournal(tmp_path / "run.sqlite")
        runner = ResearchRunner("integration", CandleAuditStrategy(), market, journal, market.source)
        result = runner.run()
        assert result["state"] == "complete"
        assert result["cursor"] == 75
        assert result["strategy_state"] == {"observations": 75, "valid": 75, "invalid": 0}
        assert all(not row["decision"]["trade_eligible"] for row in journal.decisions("integration"))
        with pytest.raises(ValueError, match="beyond the end"):
            market.next_event(76)
    finally:
        market.close()
    with pytest.raises(ValueError, match="closed"):
        market.next_event(0)


def test_no_future_prices_or_incomplete_candles_reach_earlier_events(tmp_path):
    frame = _save_candles(tmp_path)
    _, first = HistoricalCandleStreams._load(tmp_path, SYMBOL, DAY, DAY, 5)
    changed = frame.copy()
    later = changed["_datetime"] >= pd.Timestamp(f"{DAY} 12:00")
    changed.loc[later, ["open", "high", "low", "close"]] += 500
    _save_candles(tmp_path, changed)
    _, second = HistoricalCandleStreams._load(tmp_path, SYMBOL, DAY, DAY, 5)

    assert first[:33] == second[:33]
    assert first[33].as_of.isoformat() == f"{DAY}T12:05:00+05:30"
    assert first[33] != second[33]

    _, half_hour = HistoricalCandleStreams._load(tmp_path, SYMBOL, DAY, DAY, 30)
    assert len(half_hour) == 12
    assert half_hour[-1].as_of.isoformat() == f"{DAY}T15:15:00+05:30"


def test_missing_minutes_are_explicit_invalid_events_not_fabricated_prices(tmp_path):
    frame = _save_candles(tmp_path)
    _save_candles(tmp_path, frame.drop(index=1))
    _, events = HistoricalCandleStreams._load(tmp_path, SYMBOL, DAY, DAY, 5)

    assert not events[0].data["valid"]
    assert "Missing 1 one-minute candle" in events[0].data["issue"]
    assert all(events[0].data[name] is None for name in ("open", "high", "low", "close"))
    assert events[1].data["valid"]


def test_api_is_responsive_while_background_data_load_waits(api_server):
    base, api, _ = api_server
    context = multiprocessing.get_context("spawn")
    entered = context.Event()
    api._research_streams._candle_loader = partial(_controlled_candle_load, entered)
    market = HttpHistoricalApi(base, SYMBOL, DAY, DAY)
    try:
        assert entered.wait(5)
        assert market.next_event(0).status == "pending"
        with urllib.request.urlopen(base + "/api/config", timeout=2) as response:
            assert json.load(response)["service"] == "option-chain-viewer"
    finally:
        market.close()


def test_viewer_remains_responsive_while_calculation_request_is_blocked():
    entered, release = threading.Event(), threading.Event()

    class CalculationHandler(BaseHTTPRequestHandler):
        def do_POST(self):
            entered.set()
            release.wait(5)
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"rows":[]}')

        def log_message(self, *_args):
            pass

    backend = HTTPServer(("127.0.0.1", 0), CalculationHandler)
    backend_thread = threading.Thread(target=backend.serve_forever)
    backend_thread.start()
    calculations = MagicMock()
    calculations.url = f"http://127.0.0.1:{backend.server_port}"
    calculations.pid = 1234
    calculations.status.return_value = {"active_requests": 1}
    api = MagicMock(spec=ChainApi)
    api.config.return_value = {"service": "option-chain-viewer"}
    api.jobs.return_value = []
    viewer = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(api, calculations))
    viewer_thread = threading.Thread(target=viewer.serve_forever)
    viewer_thread.start()
    base = f"http://127.0.0.1:{viewer.server_port}"
    result = []
    client = threading.Thread(target=lambda: result.append(_post(base, "strategy", {})))
    try:
        rejected = urllib.request.Request(
            base + "/api/strategy", data=b"{}",
            headers={"Content-Type": "application/json", "Origin": "https://example.com"},
        )
        with pytest.raises(urllib.error.HTTPError) as failure:
            urllib.request.urlopen(rejected, timeout=2)
        assert failure.value.code == 403
        failure.value.close()
        assert not entered.is_set()
        client.start()
        assert entered.wait(3)
        with urllib.request.urlopen(base + "/", timeout=1) as response:
            assert response.status == 200
        assert _get(base, "config")["service"] == "option-chain-viewer"
        assert _get(base, "jobs") == []
        assert _get(base, "calculation-status") == {"active_requests": 1}
    finally:
        release.set()
        if client.ident is not None:
            client.join(timeout=5)
        viewer.shutdown()
        viewer_thread.join(timeout=5)
        viewer.server_close()
        backend.shutdown()
        backend_thread.join(timeout=5)
        backend.server_close()
    assert result == [{"rows": []}]
    calculations.begin_request.assert_called_once()
    calculations.end_request.assert_called_once()


@pytest.mark.parametrize("route", ["market-regime", "strategy"])
def test_long_calculation_does_not_block_research_run(tmp_path, route):
    entered, release = threading.Event(), threading.Event()
    underlying = tmp_path / "underlying"
    _save_candles(underlying)
    research = build_api(tmp_path / "options", underlying)
    general = MagicMock(spec=ChainApi)

    def blocked_calculation(**_kwargs):
        entered.set()
        assert release.wait(20)
        return {"rows": []}

    general.market_regime.side_effect = blocked_calculation
    general.strategy.side_effect = blocked_calculation
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(research, general_api=general))
    server_thread = threading.Thread(target=server.serve_forever)
    server_thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    result = []

    def request_calculation():
        request = urllib.request.Request(
            base + "/api/" + route, data=b"{}" if route == "strategy" else None,
            headers={"Content-Type": "application/json", "Origin": base},
        )
        with urllib.request.urlopen(request, timeout=20) as response:
            result.append(json.load(response))

    client = threading.Thread(target=request_calculation)
    client.start()
    try:
        assert entered.wait(3)
        started = _start_audit(base)
        report = _wait_run(base, started["run"]["run_id"],
                           lambda run: run["state"] == "complete" and not run["worker_active"])
        assert report["run"]["cursor"] == 75
        assert not release.is_set()
    finally:
        release.set()
        client.join(timeout=5)
        research.close()
        server.shutdown()
        server_thread.join(timeout=5)
        server.server_close()
    assert result == [{"rows": []}]


def test_separate_calculation_process_runs_strategy_and_stops_cleanly(tmp_path):
    underlying = tmp_path / "underlying"
    _save_candles(underlying)
    store = tmp_path / "options"
    api = build_api(store, underlying)
    calculations = CalculationService(store, underlying, None)
    viewer = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(api, calculations))
    thread = threading.Thread(target=viewer.serve_forever)
    thread.start()
    base = f"http://127.0.0.1:{viewer.server_port}"
    try:
        assert calculations.pid != os.getpid()
        assert _get(base, "config")["calculation_pid"] == calculations.pid
        started = _start_audit(base)
        result = _wait_run(base, started["run"]["run_id"],
                           lambda run: run["state"] == "complete" and not run["worker_active"])
        assert result["run"]["cursor"] == 75
        assert result["run"]["strategy_state"]["observations"] == 75
        calculations.close()
        with pytest.raises(urllib.error.HTTPError) as failure:
            _get(base, "research-runs")
        assert failure.value.code == 503
        failure.value.close()
        assert _get(base, "config")["service"] == "option-chain-viewer"
    finally:
        viewer.shutdown()
        thread.join(timeout=5)
        viewer.server_close()
        calculations.close()
        api.close()


def test_option_background_job_completes_through_separate_calculation_service(tmp_path):
    underlying = tmp_path / "underlying"
    _save_candles(underlying)
    store = tmp_path / "options"
    api = build_api(store, underlying)
    _save_builder_options(api)
    calculations = CalculationService(store, underlying, None)
    viewer = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(api, calculations))
    thread = threading.Thread(target=viewer.serve_forever)
    thread.start()
    base = f"http://127.0.0.1:{viewer.server_port}"
    try:
        started = _post(base, "strategy-backtests", {"definition": _builder_config(), "start": DAY, "end": DAY})
        status = _get(base, f"research-run-status?run_id={started['run']['run_id']}")
        assert status["state"] in ("running", "complete")
        final = _wait_run(base, started["run"]["run_id"],
                          lambda run: run["state"] in ("failed", "complete") and not run["worker_active"],
                          timeout=30)
        assert final["run"]["state"] == "complete", final["run"]["error"]
        assert final["run"]["cursor"] == 75
        assert final["run"]["date_progress"]["completed"] == 1
    finally:
        calculations.close()
        viewer.shutdown()
        thread.join(timeout=5)
        viewer.server_close()
        api.close()


def test_calculation_reader_invalidates_cache_when_download_queue_changes(tmp_path, monkeypatch):
    store = tmp_path / "options"
    store.mkdir()
    database = store / ".download_queue.sqlite3"
    with sqlite3.connect(database) as connection:
        connection.execute("CREATE TABLE jobs (id INTEGER, state TEXT, calls INTEGER)")
    api = build_api(store, tmp_path / "underlying")
    api._queue_snapshot_provider = lambda: _queue_snapshot(store)
    clear = MagicMock()
    discard = MagicMock()
    stale = MagicMock()
    monkeypatch.setattr(api._reader, "clear_cache", clear)
    monkeypatch.setattr(api._selectors, "discard_all", discard)
    monkeypatch.setattr(api._selectors, "mark_stale", stale)
    try:
        api.refresh_if_changed()
        with sqlite3.connect(database) as connection:
            connection.execute("INSERT INTO jobs VALUES (1, 'running', 0)")
        api.refresh_if_changed()
        with sqlite3.connect(database) as connection:
            connection.execute("UPDATE jobs SET calls=1 WHERE id=1")
        api.refresh_if_changed()
        assert clear.call_count == 3
        assert discard.call_count == 2
        stale.assert_called_once()
    finally:
        api.close()


def test_viewer_serve_starts_both_services_and_preserves_backtest_results(tmp_path, monkeypatch):
    import history_option_data.storage.chain_server as chain_server

    underlying = tmp_path / "underlying"
    _save_candles(underlying)
    journal = tmp_path / "custom-journal.sqlite"
    started = threading.Event()
    servers, errors = [], []

    class CapturedViewerServer(chain_server.ViewerHTTPServer):
        def __init__(self, *args):
            super().__init__(*args)
            servers.append(self)

        def serve_forever(self, *args, **kwargs):
            started.set()
            return super().serve_forever(*args, **kwargs)

    monkeypatch.setattr(chain_server, "ViewerHTTPServer", CapturedViewerServer)

    def run_viewer():
        try:
            chain_server.serve(tmp_path / "options", underlying, 0, open_browser=False, research_journal=journal)
        except Exception as error:
            errors.append(error)
            started.set()

    thread = threading.Thread(target=run_viewer)
    thread.start()
    try:
        assert started.wait(30)
        assert not errors, errors
        base = f"http://127.0.0.1:{servers[0].server_port}"
        assert _get(base, "config")["research_journal"] == str(journal.resolve())
        assert _get(base, "calculation-status") == {"active_requests": 0}
        assert _get(base, "jobs") == []
        initial = _start_audit(base)
        result = _wait_run(base, initial["run"]["run_id"],
                           lambda run: run["state"] == "complete" and not run["worker_active"])
        assert result["run"]["cursor"] == 75
    finally:
        if servers:
            servers[0].shutdown()
        thread.join(timeout=70)
    assert not thread.is_alive()
    assert not errors, errors


@pytest.mark.skipif(sys.platform != "win32", reason="Windows process cleanup")
def test_calculation_process_stops_after_viewer_process_exits(tmp_path):
    code = """
import json, os, sys
from pathlib import Path
from history_option_data.storage.calculation_service import CalculationService
service = CalculationService(Path(sys.argv[1]), Path(sys.argv[2]), None)
print(json.dumps({"pid": service.pid, "url": service.url}), flush=True)
os._exit(0)
"""
    parent = subprocess.Popen(
        [sys.executable, "-c", code, str(tmp_path / "store"), str(tmp_path / "underlying")],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    worker = None
    stopped = False
    try:
        lines = []
        output = threading.Thread(target=lambda: lines.append(parent.stdout.readline()), daemon=True)
        output.start()
        output.join(timeout=40)
        assert lines, "Viewer process did not report calculation-service startup"
        worker = json.loads(lines[0])
        assert parent.wait(timeout=15) == 0
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            try:
                with urllib.request.urlopen(worker["url"] + "/api/config", timeout=1):
                    pass
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                stopped = True
                break
            time.sleep(0.1)
        else:
            pytest.fail("Calculation service remained reachable after its parent exited")
    finally:
        if parent.poll() is None:
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", f"Stop-Process -Id {parent.pid}"],
                capture_output=True, timeout=10, check=False,
            )
            parent.wait(timeout=5)
        if worker and not stopped:
            port = int(worker["url"].rsplit(":", 1)[1])
            pid = int(worker["pid"])
            subprocess.run(
                ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command",
                 f"$p = Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue; "
                 f"if ($p.OwningProcess -eq {pid}) {{ Stop-Process -Id {pid} }}"],
                capture_output=True, timeout=30, check=False,
            )
        parent.stdout.close()
        parent.stderr.close()


def test_second_stream_loads_while_first_is_blocked(tmp_path):
    context = multiprocessing.get_context("spawn")
    entered = context.Event()
    streams = HistoricalCandleStreams(tmp_path)
    streams._candle_loader = partial(_controlled_candle_load, entered)
    try:
        first = streams.create("FIRST", DAY, DAY, 5)["stream_id"]
        assert entered.wait(5)
        second = streams.create("SECOND", DAY, DAY, 5)["stream_id"]
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            result = streams.poll(second)
            if result["status"] != "pending":
                break
            time.sleep(0.01)
        assert result["status"] == "complete"
        assert result["source_id"] == "SECOND"
        assert streams._processes[first].is_alive()
        streams.release(first)
        assert streams._processes.get(first) is None or not streams._processes[first].is_alive()
    finally:
        streams.close()


def test_shutdown_terminates_a_stalled_stream_loader(tmp_path):
    context = multiprocessing.get_context("spawn")
    entered = context.Event()
    closed = threading.Event()
    streams = HistoricalCandleStreams(tmp_path)
    streams._candle_loader = partial(_controlled_candle_load, entered)
    closer = None

    def close():
        streams.close()
        closed.set()

    try:
        stream_id = streams.create("FIRST", DAY, DAY, 5)["stream_id"]
        process = streams._processes[stream_id]
        temporary = Path(streams._temporary[stream_id].name)
        assert entered.wait(5)
        closer = threading.Thread(target=close)
        closer.start()
        closer.join(timeout=5)
        assert not closer.is_alive()
        assert closed.is_set()
        assert not process.is_alive()
        assert not temporary.exists()
    finally:
        if closer is not None:
            closer.join(timeout=5)
        else:
            streams.close()


def test_unexpected_stream_worker_exit_is_reported(tmp_path):
    streams = HistoricalCandleStreams(tmp_path)
    streams._candle_loader = _crash_candle_load
    try:
        stream_id = streams.create("FIRST", DAY, DAY, 5)["stream_id"]
        deadline = time.monotonic() + 5
        while not streams._streams[stream_id].done() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert streams._streams[stream_id].done()
        with pytest.raises(RuntimeError, match="exited with code 17"):
            streams.poll(stream_id)
    finally:
        streams.close()


def test_stream_failure_is_reported_instead_of_empty_history(api_server):
    base, _, _ = api_server
    market = HttpHistoricalApi(base, "NSE:MISSING-INDEX", DAY, DAY)
    try:
        with pytest.raises(ValueError, match="No underlying candles"):
            _ready_event(market)
    finally:
        market.close()


def test_stream_capacity_close_and_source_revision(api_server):
    base, _, root = api_server
    first = HttpHistoricalApi(base, SYMBOL, DAY, DAY)
    second = HttpHistoricalApi(base, SYMBOL, DAY, DAY)
    try:
        original = _ready_event(first)
        _ready_event(second)
        with pytest.raises(ValueError, match="Close an existing research stream"):
            HttpHistoricalApi(base, SYMBOL, DAY, DAY)
    finally:
        first.close()
        second.close()

    frame = pd.read_parquet(next(root.rglob("part-0.parquet")))
    frame.loc[374, "close"] = 100.5
    _save_candles(root, frame)
    changed = HttpHistoricalApi(base, SYMBOL, DAY, DAY)
    try:
        current = _ready_event(changed)
        assert current.event == original.event
        assert current.source_id != original.source_id
    finally:
        changed.close()


def test_stream_creation_requires_origin_and_valid_historical_range(api_server):
    base, _, _ = api_server
    body = json.dumps({"symbol": SYMBOL, "start": DAY, "end": DAY}).encode()
    request = urllib.request.Request(base + "/api/research-streams", data=body,
                                     headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as failure:
        urllib.request.urlopen(request, timeout=2)
    assert failure.value.code == 403
    failure.value.close()
    with pytest.raises(ValueError, match="Interval must"):
        HttpHistoricalApi(base, SYMBOL, DAY, DAY, "7")
    with pytest.raises(ValueError, match="valid inclusive date range"):
        HttpHistoricalApi(base, SYMBOL, DAY, "2026-12-20")


def test_runner_cli_uses_http_and_reopening_completed_run_does_not_duplicate_journal(api_server, tmp_path):
    base, _, _ = api_server
    path = tmp_path / "cli.sqlite"
    command = [sys.executable, "-m", "history_option_data.storage.strategy_engine", "run",
               "--server", base, "--symbol", SYMBOL, "--start", DAY, "--end", DAY,
               "--journal", str(path), "--run-id", "cli"]
    first = subprocess.run(command, capture_output=True, text=True, timeout=15)
    assert first.returncode == 0, first.stderr
    result = json.loads(first.stdout)
    assert result["state"] == "complete"
    assert result["cursor"] == 75

    restarted = subprocess.run(command, capture_output=True, text=True, timeout=15)
    assert restarted.returncode == 0, restarted.stderr
    assert json.loads(restarted.stdout)["strategy_state"]["observations"] == 75
    assert len(ResearchJournal(path).decisions("cli")) == 75


def _post(base, path, body):
    request = urllib.request.Request(
        base + "/api/" + path, data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", "Origin": base},
    )
    with urllib.request.urlopen(request, timeout=5) as response:
        return json.load(response)


def _get(base, path):
    with urllib.request.urlopen(base + "/api/" + path, timeout=5) as response:
        return json.load(response)


def _wait_run(base, run_id, predicate, *, timeout=10):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        report = _get(base, f"research-run?run_id={run_id}")
        if predicate(report["run"]):
            return report
        time.sleep(0.02)
    pytest.fail(f"Research run did not reach expected state: {report['run']}")


def _start_audit(base):
    return _post(base, "research-runs", {"strategy": "candle-audit", "symbol": SYMBOL,
                                       "start": DAY, "end": DAY, "interval": "5"})


def _save_builder_options(api):
    columns = ["timestamp", "open", "high", "low", "close", "volume", "open_interest", "delta"]
    expiry = "2026-12-22"
    for strike, side, premium, delta in [(100, "PE", 100, -0.5), (90, "PE", 50, -0.25)]:
        rows = []
        for index, moment in enumerate(pd.date_range(f"{DAY} 09:15", periods=375, freq="min", tz="Asia/Kolkata")):
            close = premium - (index * 0.1 if strike == 100 else 0)
            rows.append([int(moment.timestamp()), close + 0.05, close + 1, close - 1, close, 100, 1000, delta])
        api._store.save_candles(SYMBOL, expiry, f"NSE:NIFTY26D22{strike}{side}",
                               {"s": "ok", "columns": columns, "candles": rows})
    api._store.expiry_manifest(SYMBOL, expiry, DAY, DAY).save()


def _save_two_builder_days(api, underlying):
    _save_builder_options(api)
    first = _save_candles(underlying)
    second = first.copy()
    second["_datetime"] = pd.date_range("2026-12-22 09:15", periods=len(second), freq="min")
    _save_candles(underlying, pd.concat([first, second], ignore_index=True))
    for path in api._store.history_folder(SYMBOL, "2026-12-22").glob("*.parquet"):
        first_day = pd.read_parquet(path)
        next_day = first_day.copy()
        next_day["datetime"] = pd.date_range("2026-12-22 09:15", periods=len(next_day), freq="min")
        pd.concat([first_day, next_day], ignore_index=True).to_parquet(path, index=False)


def _builder_config():
    config = example_definition()
    config.update(exit_time="09:30", daily_loss=0, daily_target=0, fee_per_order=2)
    return config


def _save_regime_candles(underlying):
    times = pd.DatetimeIndex([])
    for day in ("2026-12-17", "2026-12-18", DAY):
        times = times.append(pd.date_range(f"{day} 09:15", periods=375, freq="min"))
    prices = pd.Series(range(len(times)), dtype="float64") * 0.1 + 20000
    return _save_candles(underlying, pd.DataFrame({
        "_datetime": times, "open": prices, "high": prices + 2, "low": prices - 2, "close": prices + 0.5,
    }))


def test_markdown_reference_loads_without_creating_an_options_strategy_or_run(api_server):
    base, api, _ = api_server
    before = api.research_runs()["runs"]
    catalogue = _get(base, "strategy-definitions")
    reference = catalogue["research_reference"]
    assert reference["replay"] == {"symbol": SYMBOL, "interval": "5", "spot_only": "1"}
    assert "legs" not in reference
    assert reference["rules"] and reference["implementation_notes"]
    assert catalogue["definitions"] == []
    assert api.research_runs()["runs"] == before
    assert not api._research_runs.path.exists()
    with pytest.raises(urllib.error.HTTPError) as failure:
        _post(base, "strategy-backtests", {"definition": reference, "start": DAY, "end": DAY})
    assert failure.value.code == 400
    failure.value.close()
    assert api.research_runs()["runs"] == before


def test_markdown_spot_replay_reuses_classifier_without_loading_optional_data(api_server, monkeypatch):
    from dataclasses import asdict
    from datetime import date
    from history_option_data.storage.market_regime.data_adapter import HistoricalCandleAdapter
    from history_option_data.storage.market_regime.derivative_adapter import HistoricalDerivativeAdapter
    from history_option_data.storage.market_regime.replay import MarketRegimeReplay

    base, _, underlying = api_server
    frame = _save_regime_candles(underlying)
    engine = MarketRegimeReplay()
    expected = engine.run(frame.rename(columns={"_datetime": "datetime"}), SYMBOL,
                          date(2026, 11, 21), date(2026, 12, 21), date(2026, 12, 21))
    assert len(expected) == 75
    read = HistoricalCandleAdapter.read

    def spot_read(self, symbol, start, end):
        assert symbol == SYMBOL, "Spot-only V1 must not read VIX"
        return read(self, symbol, start, end)

    def no_derivatives(*args, **kwargs):
        pytest.fail("Spot-only V1 must not load futures or option-chain data")

    monkeypatch.setattr(HistoricalCandleAdapter, "read", spot_read)
    monkeypatch.setattr(HistoricalDerivativeAdapter, "__init__", no_derivatives)
    path = f"market-regime?symbol={SYMBOL}&start={DAY}&end={DAY}"
    result = _get(base, path + "&spot_only=1")
    assert result["rows"] == expected
    assert all(not row["trade_eligible"] for row in result["rows"])
    assert not any(row["data_quality"]["vix_available"] for row in result["rows"])
    assert _get(base, "strategy-definitions")["research_reference"]["parameters"] == asdict(engine.config)
    assert _get(base, path + "&mode=saved&spot_only=1")["availability"]["days"][0]["usable"] == 75
    assert _get(base, path + "&mode=saved")["availability"]["days"] == []
    for query in ("&spot_only=live", "&spot_only=1&option_expiry=2026-12-22"):
        with pytest.raises(urllib.error.HTTPError) as failure:
            _get(base, path + query)
        assert failure.value.code == 400
        failure.value.close()


def test_runnable_markdown_strategy_resumes_confirmation_and_matches_existing_replay(api_server, monkeypatch):
    from datetime import date
    from history_option_data.storage.market_regime.replay import MarketRegimeReplay
    from history_option_data.storage.strategy_engine.regime_strategy import MarkdownRegimeStrategy

    base, api, underlying = api_server
    frame = _save_regime_candles(underlying)
    original = MarkdownRegimeStrategy.on_event
    entered, release = threading.Event(), threading.Event()

    def held(self, event, state):
        if event.sequence == 100:
            entered.set()
            assert release.wait(5)
        return original(self, event, state)

    monkeypatch.setattr(MarkdownRegimeStrategy, "on_event", held)
    settings = {"strategy": "md-regime-v1", "symbol": SYMBOL, "start": DAY, "end": DAY, "interval": "5"}
    for interval in ("1", "15"):
        with pytest.raises(urllib.error.HTTPError) as failure:
            _post(base, "research-runs", {**settings, "interval": interval})
        assert failure.value.code == 400
        failure.value.close()
    initial = _post(base, "research-runs", settings)
    run_id = initial["run"]["run_id"]
    try:
        assert entered.wait(10)
        _post(base, "research-runs/control", {"run_id": run_id, "action": "pause"})
    finally:
        release.set()
    paused = _wait_run(base, run_id, lambda run: run["state"] == "paused" and not run["worker_active"])
    assert paused["run"]["cursor"] == 100
    assert paused["run"]["strategy_state"]["stabilizer"] == {"confirmed": "UNCERTAIN", "pending": "BULLISH", "count": 1}
    path = api._research_runs.path
    api._research_runs.close()
    api._research_runs = ResearchRuns(path)
    _post(base, "research-runs/control", {"run_id": run_id, "action": "resume"})
    final = _wait_run(base, run_id,
                      lambda run: run["state"] in ("failed", "complete") and not run["worker_active"], timeout=30)
    assert final["run"]["state"] == "complete", final["run"]["error"]
    assert final["run"]["cursor"] == 225
    assert final["run"]["strategy_state"]["selected_events"] == 75
    assert final["run"]["strategy_state"]["warmup_events"] == 150
    assert final["run"]["profile"]["execution"] == "disabled"
    decisions = []
    for after in (0, 100, 200):
        decisions.extend(_get(base, f"research-run?run_id={run_id}&after={after}")["decisions"])
    assert len({row["event"]["event_id"] for row in decisions}) == 225
    expected = MarketRegimeReplay().run(frame.rename(columns={"_datetime": "datetime"}), SYMBOL,
                                       date(2026, 11, 21), date(2026, 12, 21), date(2026, 12, 21))
    selected = [row for row in decisions if row["event"]["data"]["research_period"]]
    assert [row["decision"]["details"] for row in selected] == [
        {key: row[key] for key in selected[0]["decision"]["details"]} for row in expected
    ]
    assert all(not row["decision"]["trade_eligible"] and "orders" not in row["decision"]["state"] for row in decisions)
    assert not any(row["decision"]["details"]["research_signal"] for row in decisions[:150])


def test_markdown_feature_stream_is_causal_and_invalid_data_removes_confirmation(tmp_path):
    from history_option_data.storage.strategy_engine.regime_strategy import MarkdownRegimeStrategy, load_regime_events

    frame = _save_regime_candles(tmp_path)
    strategy = MarkdownRegimeStrategy()
    configuration = strategy.configuration()
    source, before = load_regime_events(tmp_path, SYMBOL, DAY, DAY, 5, configuration)
    later = frame["_datetime"] >= pd.Timestamp(f"{DAY} 12:00")
    frame.loc[later, ["open", "high", "low", "close"]] += 50
    frame = frame[frame["_datetime"] != pd.Timestamp(f"{DAY} 12:01")]
    _save_candles(tmp_path, frame)
    changed_source, changed = load_regime_events(tmp_path, SYMBOL, DAY, DAY, 5, configuration)
    assert changed_source != source
    assert changed[:183] == before[:183]
    state = strategy.initial_state()
    for event in changed:
        decision = strategy.on_event(event, state).to_dict()
        state = decision["state"]
        if event.as_of.isoformat() == f"{DAY}T12:05:00+05:30":
            assert decision["details"]["direction"] == "UNCERTAIN"
            assert decision["details"]["direction_status"] == "INVALID"
            assert decision["details"]["research_signal"] is False
            assert "Missing" in decision["reason"]
            break
    else:
        pytest.fail("Missing-bar event was not delivered")


def test_visual_strategy_definition_runs_real_option_simulation_through_shared_http_flow(api_server):
    base, api, _ = api_server
    _save_builder_options(api)
    definition = _builder_config()
    saved = _post(base, "strategy-definitions", {"definition": definition})
    assert _get(base, "strategy-definitions")["definitions"] == [saved]
    initial = _post(base, "strategy-backtests", {"definition": definition, "start": DAY, "end": DAY})
    run_id = initial["run"]["run_id"]
    final = _wait_run(base, run_id, lambda run: run["state"] in ("failed", "complete") and not run["worker_active"])
    assert final["run"]["state"] == "complete", final["run"]["error"]
    assert final["run"]["profile"]["execution"] == "simulated"
    assert final["run"]["profile"]["strategy"] == "options-builder"
    assert final["run"]["cursor"] == 75
    execution = final["run"]["strategy_state"]["execution"]
    assert execution["pnl"] == pytest.approx(57)
    assert execution["costs"] == 8
    assert all(position["status"] == "closed" for position in execution["positions"].values())
    fills = [fill for row in final["decisions"] for fill in row["event"]["data"]["execution"]["fills"]]
    assert len(fills) == 4
    assert [fill["filled_at"][11:16] for fill in fills] == ["09:20", "09:20", "09:30", "09:30"]
    assert fills[0]["price"] == pytest.approx(99.55)
    assert fills[0]["quantity"] == -65
    assert fills[1]["quantity"] == 65
    assert not any(row["decision"]["trade_eligible"] for row in final["decisions"])
    changed = {**definition, "fee_per_order": 5}
    another = _post(base, "strategy-backtests", {"definition": changed, "start": DAY, "end": DAY})
    altered = _wait_run(base, another["run"]["run_id"],
                        lambda run: run["state"] in ("failed", "complete") and not run["worker_active"])
    assert altered["run"]["strategy_state"]["execution"]["pnl"] == pytest.approx(45)
    assert _get(base, "strategy-definitions")["definitions"][0]["definition"] == definition


@pytest.mark.parametrize("interval", [1, 5, 15, 30, 60])
def test_saved_strategy_run_interval_and_times_do_not_change_saved_definition(api_server, interval):
    base, api, _ = api_server
    _save_builder_options(api)
    definition = _builder_config()
    saved = _post(base, "strategy-definitions", {"definition": definition})

    if interval > 5:
        with pytest.raises(urllib.error.HTTPError) as failure:
            _post(base, "strategy-backtests", {
                "definition": {**definition, "interval": interval}, "start": DAY, "end": DAY,
            })
        assert failure.value.code == 400
        assert "Entry must follow the first completed bar" in json.load(failure.value)["error"]
        failure.value.close()
        assert api.research_runs()["runs"] == []

    settings = {**definition, "interval": interval, "entry_time": "10:15", "exit_time": "11:15"}
    initial = _post(base, "strategy-backtests", {"definition": settings, "start": DAY, "end": DAY})
    final = _wait_run(base, initial["run"]["run_id"],
                      lambda run: run["state"] in ("failed", "complete") and not run["worker_active"],
                      timeout=30)
    assert final["run"]["state"] == "complete", final["run"]["error"]
    assert final["run"]["profile"]["configuration"] == settings
    assert final["run"]["profile"]["source"]["interval"] == interval
    assert final["run"]["cursor"] == 375 // interval
    positions = final["run"]["strategy_state"]["execution"]["positions"]
    assert len(positions) == 2
    assert all(position["status"] == "closed" for position in positions.values())
    assert _get(base, "strategy-definitions")["definitions"] == [saved]


def test_predefined_strategy_runs_without_saving_a_definition(api_server):
    base, api, _ = api_server
    _save_builder_options(api)
    catalogue = _get(base, "strategy-definitions")
    preset = next(item["definition"] for item in catalogue["presets"] if item["id"] == "bull-put-spread")

    initial = _post(base, "strategy-backtests", {"definition": preset, "start": DAY, "end": DAY})
    final = _wait_run(base, initial["run"]["run_id"],
                      lambda run: run["state"] in ("failed", "complete") and not run["worker_active"])
    assert final["run"]["state"] == "complete", final["run"]["error"]
    assert final["run"]["profile"]["configuration"] == preset
    assert final["run"]["cursor"] == 75
    assert _get(base, "strategy-definitions")["definitions"] == catalogue["definitions"]


def test_overall_pnl_percentage_exit_allows_first_entry_through_http(api_server):
    base, api, _ = api_server
    _save_builder_options(api)
    definition = _builder_config()
    definition["exit"] = {"operator": "all", "rules": [
        {"metric": "pnl_percent", "comparison": "ge", "value": 0.1, "value_metric": None}]}
    initial = _post(base, "strategy-backtests", {"definition": definition, "start": DAY, "end": DAY})
    final = _wait_run(base, initial["run"]["run_id"],
                      lambda run: run["state"] in ("failed", "complete") and not run["worker_active"])
    assert final["run"]["state"] == "complete", final["run"]["error"]
    first, second = (row["decision"] for row in final["decisions"][:2])
    assert {order["action"] for order in first["details"]["signals"]} == {"open"}
    assert first["details"]["issues"] == []
    assert {order["action"] for order in second["details"]["signals"]} == {"close"}
    assert second["state"]["halted"]


def test_option_events_are_causal_and_absent_greeks_are_not_replaced(api_server):
    _, api, underlying = api_server
    _save_builder_options(api)
    _, before = load_option_events(underlying, api._store.root, SYMBOL, DAY, DAY, 5)
    file = api._store.history_folder(SYMBOL, "2026-12-22") / "NSE_NIFTY26D22100PE.parquet"
    frame = pd.read_parquet(file)
    frame.loc[frame["datetime"] >= pd.Timestamp(f"{DAY} 12:00"), ["open", "high", "low", "close"]] += 50
    frame = frame.drop(columns=["delta"])
    frame.to_parquet(file)
    other_file = file.with_name("NSE_NIFTY26D2290PE.parquet")
    pd.read_parquet(other_file).drop(columns=["delta"]).to_parquet(other_file)
    _, changed = load_option_events(underlying, api._store.root, SYMBOL, DAY, DAY, 5)
    for earlier, later in zip(before[:33], changed[:33]):
        data = earlier.data
        data["options"] = [{**quote, "delta": None} for quote in data["options"]]
        assert later.data == data
    assert all(item["open"] is not None for item in changed[0].data["options"])
    assert changed[33].data["options"] != before[33].data["options"]
    assert before[0].as_of.isoformat() == f"{DAY}T09:20:00+05:30"
    assert all("future" not in name for name in before[0].data)


def test_option_bar_does_not_carry_missing_final_delta_or_open_interest(api_server):
    _, api, underlying = api_server
    _save_builder_options(api)
    file = api._store.history_folder(SYMBOL, "2026-12-22") / "NSE_NIFTY26D22100PE.parquet"
    frame = pd.read_parquet(file)
    frame.loc[frame["datetime"] == pd.Timestamp(f"{DAY} 09:19"), ["delta", "open_interest"]] = None
    frame.loc[frame["datetime"] == pd.Timestamp(f"{DAY} 09:20"), ["delta", "open_interest"]] = None
    frame.to_parquet(file)

    _, events = load_option_events(underlying, api._store.root, SYMBOL, DAY, DAY, 5)
    first = next(quote for quote in events[0].data["options"] if quote["strike"] == 100)
    second = next(quote for quote in events[1].data["options"] if quote["strike"] == 100)
    assert first["delta"] is None
    assert first["oi"] is None
    assert second["delta"] == pytest.approx(-0.5)
    assert second["oi"] == 1000


@pytest.mark.parametrize(("either_exit", "missing_final", "pair_renew"), [
    (False, False, False), (True, False, False), (False, True, False), (True, False, True),
])
def test_linked_leg_lifecycle_runs_through_http(api_server, either_exit, missing_final, pair_renew):
    base, api, _ = api_server
    _save_builder_options(api)
    strike = 90 if either_exit else 100
    file = api._store.history_folder(SYMBOL, "2026-12-22") / f"NSE_NIFTY26D22{strike}PE.parquet"
    frame = pd.read_parquet(file)
    triggered = frame["datetime"].between(pd.Timestamp(f"{DAY} 09:20"), pd.Timestamp(f"{DAY} 09:24"))
    frame.loc[triggered, "delta"] = -0.8
    if missing_final:
        frame.loc[frame["datetime"] == pd.Timestamp(f"{DAY} 09:24"), "delta"] = None
        triggered = frame["datetime"].between(pd.Timestamp(f"{DAY} 09:25"), pd.Timestamp(f"{DAY} 09:29"))
        frame.loc[triggered, "delta"] = -0.8
    frame.to_parquet(file)

    definition = _builder_config()
    definition["exit_time"] = "09:40"
    leader, follower = definition["legs"]
    leader.update(strike=100, auto_renew={"max_renewals": 1})
    if pair_renew:
        del leader["auto_renew"]
    follower["strike"] = 90
    trigger = follower if either_exit else leader
    trigger["exit"] = {"operator": "all", "rules": [
        {"metric": "delta", "comparison": "le", "value": -0.7, "value_metric": None}]}
    link = {"leader": "leg-1", "follower": "leg-2", "follower_policy": "original"}
    if pair_renew:
        link.update(mode="either_renew", max_renewals=1)
    elif either_exit:
        link["mode"] = "either_exit"
    definition["leg_links"] = [link]
    saved = _post(base, "strategy-definitions", {"definition": definition})
    assert _get(base, "strategy-definitions")["definitions"] == [saved]
    initial = _post(base, "strategy-backtests", {"definition": saved["definition"], "start": DAY, "end": DAY})
    run_id = initial["run"]["run_id"]
    final = _wait_run(base, run_id, lambda run: run["state"] in ("failed", "complete") and not run["worker_active"])
    assert final["run"]["state"] == "complete", final["run"]["error"]
    signals = [row["decision"]["details"]["signals"] for row in final["decisions"]]
    assert [(order["leg_id"], order["action"]) for order in signals[0]] == [
        ("leg-1", "open"), ("leg-2", "open")]
    exit_index = 2 if missing_final else 1
    if missing_final:
        assert signals[1] == []
        decision = final["decisions"][1]["decision"]
        assert decision["action"] == "observe"
        assert decision["details"]["issues"] == []
        assert decision["details"]["waiting"]
        assert "leg-1 exit input" in decision["reason"]
    assert {(order["leg_id"], order["action"]) for order in signals[exit_index]} == {
        ("leg-1", "close"), ("leg-2", "close")}
    expected = ({("leg-1~pair~1", "open"), ("leg-2~pair~1", "open")} if pair_renew else
                set() if either_exit else {("leg-1~renewal~1", "open"), ("leg-2~linked~1", "open")})
    assert {(order["leg_id"], order["action"]) for order in signals[exit_index + 1]} == expected


def test_linked_cycle_profit_target_runs_through_http(api_server):
    base, api, _ = api_server
    _save_builder_options(api)
    definition = _builder_config()
    definition.update(exit_time="09:50", daily_target=20)
    definition["leg_links"] = [{
        "leader": "leg-1", "follower": "leg-2", "follower_policy": "original",
        "mode": "either_renew", "max_renewals": 2, "cycle_profit_target": True,
    }]
    saved = _post(base, "strategy-definitions", {"definition": definition})
    initial = _post(base, "strategy-backtests", {"definition": saved["definition"], "start": DAY, "end": DAY})
    result = _wait_run(base, initial["run"]["run_id"],
                       lambda run: run["state"] in ("failed", "complete") and not run["worker_active"], timeout=30)
    assert result["run"]["state"] == "complete", result["run"]["error"]
    signals = [order for row in result["decisions"] for order in row["decision"]["details"]["signals"]]
    target_exits = [order for order in signals if "cycle profit target" in order["reason"]]
    assert {order["leg_id"] for order in target_exits} == {
        "leg-1", "leg-2", "leg-1~pair~1", "leg-2~pair~1", "leg-1~pair~2", "leg-2~pair~2",
    }


def test_signed_delta_and_premium_json_select_contracts_through_http(api_server):
    base, api, _ = api_server
    _save_builder_options(api)
    definition = _builder_config()
    definition["legs"][0]["strike"] = "SIGNED_DELTA=-0.5"
    definition["legs"][1]["strike"] = "PREMIUM=50"
    initial = _post(base, "strategy-backtests", {"definition": definition, "start": DAY, "end": DAY})
    final = _wait_run(base, initial["run"]["run_id"],
                      lambda run: run["state"] in ("failed", "complete") and not run["worker_active"])
    assert final["run"]["state"] == "complete", final["run"]["error"]
    signals = final["decisions"][0]["decision"]["details"]["signals"]
    assert [(order["leg_id"], order["contract"]) for order in signals] == [
        ("leg-1", f"{SYMBOL}:2026-12-22:100:PE"),
        ("leg-2", f"{SYMBOL}:2026-12-22:90:PE"),
    ]


def test_builder_validates_definitions_ranges_and_origin_before_creating_a_run(api_server):
    base, api, _ = api_server
    for definition, end in [({**_builder_config(), "exit_mode": "live"}, DAY),
                             (_builder_config(), "2027-01-22")]:
        with pytest.raises(urllib.error.HTTPError) as failure:
            _post(base, "strategy-backtests", {"definition": definition, "start": DAY, "end": end})
        assert failure.value.code == 400
        failure.value.close()
    assert api.research_runs()["runs"] == []
    request = urllib.request.Request(base + "/api/strategy-definitions",
        data=b"{}",
        headers={"Content-Type": "application/json"})
    with pytest.raises(urllib.error.HTTPError) as failure:
        urllib.request.urlopen(request, timeout=2)
    assert failure.value.code == 403
    failure.value.close()


def test_option_backtest_and_stream_enforce_51_inclusive_days(api_server, monkeypatch):
    base, api, _ = api_server
    monkeypatch.setattr(api._research_runs, "_launch", lambda *_args: None)
    monkeypatch.setattr(api._research_streams, "create", lambda *args: {"range": list(args[1:3])})
    definition = _builder_config()
    stream = {"symbol": SYMBOL, "interval": "5", "kind": "historical_options"}
    for path, body in (
        ("strategy-backtests", {"definition": definition}),
        ("research-streams", stream),
    ):
        accepted = _post(base, path, {**body, "start": "2026-11-01", "end": DAY})
        if path == "strategy-backtests":
            assert accepted["run"]["profile"]["source"]["start"] == "2026-11-01"
        else:
            assert accepted["range"] == ["2026-11-01", DAY]
        with pytest.raises(urllib.error.HTTPError) as failure:
            _post(base, path, {**body, "start": "2026-10-31", "end": DAY})
        assert failure.value.code == 400
        assert "51 calendar days" in failure.value.read().decode()
        failure.value.close()


def test_51_day_backtest_runs_through_historical_stream_with_partial_fixture(api_server):
    base, api, _ = api_server
    _save_builder_options(api)
    definition = _builder_config()
    definition.update(interval=60, entry_time="10:15", exit_time="11:15")
    initial = _post(base, "strategy-backtests", {
        "definition": definition, "start": "2026-11-01", "end": DAY,
    })
    final = _wait_run(base, initial["run"]["run_id"],
                      lambda run: run["state"] in ("failed", "complete") and not run["worker_active"],
                      timeout=30)
    assert final["run"]["state"] == "complete", final["run"]["error"]
    positions = final["run"]["strategy_state"]["execution"]["positions"]
    assert len(positions) == 2
    assert all(position["status"] == "closed" and position["entry_at"][11:16] == "10:15"
               and position["exit_at"][11:16] == "11:15" for position in positions.values())


@pytest.mark.parametrize("count", [1_000_000, 1_000_001])
def test_option_minutes_are_read_in_bounded_batches(api_server, monkeypatch, count):
    _, api, _ = api_server
    source = (
        "(SELECT TIMESTAMP '2026-12-21 09:15:00' AS datetime, "
        "DATE '2026-12-22' AS expiry, range AS strike, 'PE' AS option_type "
        f"FROM range({count}))"
    )
    monkeypatch.setattr(api._reader, "_candles", lambda *_args, **_kwargs: source)
    total = 0
    sizes = []
    for batch in api._reader.replay_candle_batches(SYMBOL, ["2026-12-22"], DAY, DAY):
        sizes.append(len(batch))
        assert batch["strike"].iloc[0] == total
        total += len(batch)
        assert batch["strike"].iloc[-1] == total - 1
    assert total == count
    assert len(sizes) > 1
    assert max(sizes) <= 65_536


def _small_replay_batches(monkeypatch, size):
    original = OptionDataReader.replay_candle_batches

    def batches(reader, *args):
        for batch in original(reader, *args):
            for offset in range(0, len(batch), size):
                yield batch.iloc[offset:offset + size].copy()

    monkeypatch.setattr(OptionDataReader, "replay_candle_batches", batches)


@pytest.mark.parametrize("interval", [1, 5])
def test_option_batches_preserve_events_and_fingerprint(api_server, monkeypatch, interval):
    _, api, underlying = api_server
    _save_builder_options(api)
    expected_source, expected_events = load_option_events(underlying, api._store.root, SYMBOL, DAY, DAY, interval)
    _small_replay_batches(monkeypatch, 37)
    source, events = load_option_events(underlying, api._store.root, SYMBOL, DAY, DAY, interval)

    assert source == expected_source
    if interval == 5:
        assert source == "4cde77e960e69d0ec9a6c2c31008947fbc8d758eafe2c2a3ed7b3f76d6159ed3"
    assert events == expected_events
    assert len(events) == 375 // interval
    assert len(events[0].data["options"]) == 2


def test_option_batch_boundary_rejects_duplicate_minutes(api_server, monkeypatch):
    _, api, underlying = api_server
    _save_builder_options(api)
    file = api._store.history_folder(SYMBOL, "2026-12-22") / "NSE_NIFTY26D2290PE.parquet"
    frame = pd.read_parquet(file)
    pd.concat([frame.iloc[:37], frame.iloc[[36]], frame.iloc[37:]], ignore_index=True).to_parquet(file)
    _small_replay_batches(monkeypatch, 37)

    with pytest.raises(ValueError, match="Duplicate contract minutes"):
        load_option_events(underlying, api._store.root, SYMBOL, DAY, DAY, 5)


def test_option_backtest_loads_more_than_one_million_minutes_in_one_session(api_server, monkeypatch, tmp_path):
    from history_option_data.storage.strategy_engine.option_batches import _prepare_day, _snapshot
    from history_option_data.storage.strategy_engine.option_market import _underlying_bars

    _, api, underlying = api_server
    count = 1_000_001
    source = (
        "(SELECT TIMESTAMP '2026-12-21 09:15:00' + (range % 375) * INTERVAL '1 minute' AS datetime, "
        "DATE '2026-12-22' AS expiry, CAST(floor(range / 375) + 100 AS INTEGER) AS strike, "
        "'PE' AS option_type, 100.0 AS open, 102.0 AS high, 99.0 AS low, 101.0 AS close, "
        "100 AS volume, 1000 AS open_interest, NULL::DOUBLE AS implied_volatility, "
        "NULL::DOUBLE AS delta, NULL::DOUBLE AS gamma, NULL::DOUBLE AS theta, NULL::DOUBLE AS vega "
        f"FROM range({count}))"
    )
    monkeypatch.setattr(OptionDataReader, "expiries", lambda *_args: ["2026-12-22"])
    monkeypatch.setattr(OptionDataReader, "_candles", lambda *_args, **_kwargs: source)

    source_id, events = load_option_events(underlying, api._store.root, SYMBOL, DAY, DAY, 60)

    assert len(source_id) == 64
    assert len(events) == 6
    assert len(events[0].data["options"]) == (count + 374) // 375
    assert events[0].data["options"][-1]["strike"] == (count - 1) // 375 + 100
    assert len(events[-1].data["options"]) == count // 375

    definition = {"kind": "historical_options", "symbol": SYMBOL, "start": DAY, "end": DAY, "interval": 60}
    bars = _underlying_bars(underlying, SYMBOL, DAY, DAY, 60)
    snapshot = tmp_path / "snapshot.parquet"
    with duckdb.connect(config={"threads": 1}) as connection, sqlite3.connect(tmp_path / "events.sqlite") as stored:
        stored.execute("CREATE TABLE events (sequence INTEGER PRIMARY KEY, event TEXT NOT NULL)")
        _, expiries = _snapshot(connection, api._store.root, definition, snapshot, bars)
        assert _prepare_day(connection, snapshot, definition, expiries, DAY, bars, stored, 0, tmp_path) == 6
        prepared = [json.loads(row[0]) for row in stored.execute("SELECT event FROM events ORDER BY sequence")]
    assert prepared == [event.to_dict() for event in events]


def test_option_stream_keeps_events_on_disk_until_closed(api_server):
    _, api, underlying = api_server
    _save_builder_options(api)
    expected_source, expected_events = load_option_events(underlying, api._store.root, SYMBOL, DAY, DAY, 5)
    streams = HistoricalCandleStreams(underlying, api._store.root)
    try:
        stream_id = streams.create(SYMBOL, DAY, DAY, 5, "historical_options")["stream_id"]
        temporary = Path(streams._temporary[stream_id].name)
        source_id, stored = streams._streams[stream_id].result(timeout=30)
        assert not isinstance(stored, tuple)
        assert len(stored) == 75
        first = streams.poll(stream_id, "0")
        last = streams.poll(stream_id, "74")
        assert first["source_id"] == last["source_id"] == source_id == expected_source
        assert first["event"] == expected_events[0].to_dict()
        assert last["event"] == expected_events[-1].to_dict()
        assert streams.poll(stream_id, "0") == first
        assert streams.release(stream_id)["state"] == "closed"
        assert not temporary.exists()
    finally:
        streams.close()


def test_managed_option_backtest_continues_if_internal_http_is_unavailable(api_server, monkeypatch):
    base, api, _ = api_server
    _save_builder_options(api)
    original = urllib.request.urlopen

    def fail_internal(request, *args, **kwargs):
        if threading.current_thread().name.startswith("research-runner"):
            raise urllib.error.URLError(TimeoutError("internal connection timed out"))
        return original(request, *args, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", fail_internal)
    initial = _post(base, "strategy-backtests", {"definition": _builder_config(), "start": DAY, "end": DAY})
    final = _wait_run(base, initial["run"]["run_id"],
                      lambda run: run["state"] in ("failed", "complete") and not run["worker_active"])

    assert final["run"]["state"] == "complete", final["run"]["error"]
    assert final["run"]["cursor"] == 75


def test_backtest_status_api_reports_running_and_completion_without_events(api_server, monkeypatch):
    from history_option_data.storage.strategy_engine.option_strategy import OptionBuilderStrategy

    base, api, _ = api_server
    _save_builder_options(api)
    entered, release = threading.Event(), threading.Event()
    original = OptionBuilderStrategy.on_event

    def blocked(self, event, state):
        if not entered.is_set():
            entered.set()
            assert release.wait(10)
        return original(self, event, state)

    monkeypatch.setattr(OptionBuilderStrategy, "on_event", blocked)
    started = _post(base, "strategy-backtests", {"definition": _builder_config(), "start": DAY, "end": DAY})
    run_id = started["run"]["run_id"]
    try:
        assert entered.wait(10)
        status = _get(base, f"research-run-status?run_id={run_id}")
        assert status["state"] == "running"
        assert status["worker_active"]
        assert status["cursor"] == 0
        assert status["date_progress"]["completed"] == 0
        assert "decisions" not in status
    finally:
        release.set()
    _wait_run(base, run_id, lambda run: run["state"] in ("complete", "failed") and not run["worker_active"],
              timeout=20)
    status = _get(base, f"research-run-status?run_id={run_id}")
    assert status["state"] == "complete", status["error"]
    assert status["cursor"] == 75
    assert status["date_progress"]["completed"] == 1


def test_managed_option_backtest_reports_invalid_snapshot_data(api_server):
    base, api, _ = api_server
    _save_builder_options(api)
    path = next(api._store.history_folder(SYMBOL, "2026-12-22").glob("*.parquet"))
    frame = pd.read_parquet(path)
    pd.concat([frame, frame.iloc[[0]]], ignore_index=True).to_parquet(path, index=False)
    started = _post(base, "strategy-backtests", {"definition": _builder_config(), "start": DAY, "end": DAY})
    failed = _wait_run(base, started["run"]["run_id"],
                       lambda run: run["state"] == "failed" and not run["worker_active"], timeout=20)
    assert failed["run"]["cursor"] == 0
    assert "Duplicate contract minutes" in failed["run"]["error"]
    status = _get(base, f"research-run-status?run_id={started['run']['run_id']}")
    assert status["state"] == "failed"
    assert "Duplicate contract minutes" in status["error"]


def test_option_date_batches_match_legacy_events_and_wait_for_each_day(api_server):
    from history_option_data.storage.strategy_engine.option_batches import LocalOptionApi

    _, api, underlying = api_server
    _save_two_builder_days(api, underlying)
    source = {"kind": "historical_options", "symbol": SYMBOL, "start": DAY, "end": "2026-12-22", "interval": 5}
    _, expected = load_option_events(underlying, api._store.root, SYMBOL, DAY, source["end"], 5)
    market = LocalOptionApi(underlying, api._store.root, source, None)
    actual = []
    try:
        deadline = time.monotonic() + 30
        while len(actual) < len(expected) and time.monotonic() < deadline:
            response = market.next_event(len(actual))
            if response.status == "event":
                actual.append(response.event)
                if len(actual) == 75:
                    assert market._events.execute("SELECT count(*) FROM events").fetchone()[0] == 75
                    assert market._process.is_alive()
                    path = next(api._store.history_folder(SYMBOL, "2026-12-22").glob("*.parquet"))
                    changed = pd.read_parquet(path)
                    changed.loc[400, "close"] += 0.25
                    changed.to_parquet(path, index=False)
            else:
                time.sleep(0.02)
        assert [event.to_dict() for event in actual] == [event.to_dict() for event in expected]
        assert actual[74].data["session_end"]
        assert not actual[75].data["session_end"]
        assert actual[-1].data["session_end"]
    finally:
        market.close()


def test_option_date_progress_tracks_only_committed_days_and_survives_pause(api_server, monkeypatch):
    from history_option_data.storage.strategy_engine.option_strategy import OptionBuilderStrategy

    base, api, underlying = api_server
    _save_two_builder_days(api, underlying)
    entered, release = threading.Event(), threading.Event()
    original = OptionBuilderStrategy.on_event

    def blocked(self, event, state):
        if event.sequence == 76 and not entered.is_set():
            entered.set()
            assert release.wait(10)
        return original(self, event, state)

    monkeypatch.setattr(OptionBuilderStrategy, "on_event", blocked)
    started = _post(base, "strategy-backtests",
                    {"definition": _builder_config(), "start": DAY, "end": "2026-12-22"})
    run_id = started["run"]["run_id"]
    try:
        assert entered.wait(15)
        progress = _get(base, f"research-run?run_id={run_id}")["run"]["date_progress"]
        assert progress == {"completed": 1, "total": 2, "last_completed": DAY, "partial": None}
        _post(base, "research-runs/control", {"run_id": run_id, "action": "pause"})
    finally:
        release.set()
    paused = _wait_run(base, run_id, lambda run: run["state"] == "paused" and not run["worker_active"])
    assert paused["run"]["cursor"] == 76
    assert paused["run"]["date_progress"] == {
        "completed": 1, "total": 2, "last_completed": DAY, "partial": "2026-12-22"}
    status = _get(base, f"research-run-status?run_id={run_id}")
    assert status["state"] == "paused"
    assert status["date_progress"] == paused["run"]["date_progress"]
    _post(base, "research-runs/control", {"run_id": run_id, "action": "resume"})
    final = _wait_run(base, run_id, lambda run: run["state"] in ("failed", "complete") and not run["worker_active"],
                      timeout=20)
    assert final["run"]["state"] == "complete", final["run"]["error"]
    assert final["run"]["date_progress"] == {
        "completed": 2, "total": 2, "last_completed": "2026-12-22", "partial": None}
    assert final["run"]["cursor"] == 150
    last_page = _get(base, f"research-run?run_id={run_id}&after=100")
    fills = [fill for row in final["decisions"] + last_page["decisions"]
             for fill in row["event"]["data"]["execution"]["fills"]]
    assert len(fills) == 8
    assert len({fill["id"] for fill in fills}) == 8


@pytest.mark.parametrize(("state", "cursor", "completed", "partial"), [
    ("running", 0, 0, None),
    ("failed", 74, 0, "2026-12-21"),
    ("paused", 75, 1, None),
    ("paused", 76, 1, "2026-12-22"),
    ("complete", 150, 2, None),
])
def test_option_date_progress_skips_holidays(tmp_path, state, cursor, completed, partial):
    manager = ResearchRuns(tmp_path / "journal.sqlite")
    try:
        run = {"run_id": "progress", "state": state, "cursor": cursor,
               "profile": {"source": {"kind": "historical_options", "start": "2026-12-19",
                                      "end": "2026-12-22", "interval": 5}}}
        progress = manager._decorate(run, {})["date_progress"]
        assert progress == {"completed": completed, "total": 2,
                            "last_completed": (["2026-12-21", "2026-12-22"][completed - 1]
                                               if completed else None),
                            "partial": partial}
    finally:
        manager.close()


@pytest.mark.parametrize("changed_source", ["underlying", "option"])
def test_option_resume_rejects_changed_later_bar_before_processing(api_server, monkeypatch, changed_source):
    from history_option_data.storage.strategy_engine.option_strategy import OptionBuilderStrategy

    base, api, underlying = api_server
    _save_builder_options(api)
    entered, release = threading.Event(), threading.Event()
    original = OptionBuilderStrategy.on_event

    def blocked(self, event, state):
        if event.sequence == 2 and not entered.is_set():
            entered.set()
            assert release.wait(10)
        return original(self, event, state)

    monkeypatch.setattr(OptionBuilderStrategy, "on_event", blocked)
    started = _post(base, "strategy-backtests", {"definition": _builder_config(), "start": DAY, "end": DAY})
    run_id = started["run"]["run_id"]
    try:
        assert entered.wait(10)
        _post(base, "research-runs/control", {"run_id": run_id, "action": "pause"})
    finally:
        release.set()
    paused = _wait_run(base, run_id, lambda run: run["state"] == "paused" and not run["worker_active"])
    if changed_source == "underlying":
        frame = _save_candles(underlying)
        frame.loc[204, "close"] = 100.5
        _save_candles(underlying, frame)
    else:
        path = next(api._store.history_folder(SYMBOL, "2026-12-22").glob("*.parquet"))
        frame = pd.read_parquet(path)
        frame.loc[204, "close"] -= 0.25
        frame.to_parquet(path, index=False)
    _post(base, "research-runs/control", {"run_id": run_id, "action": "resume"})
    failed = _wait_run(base, run_id, lambda run: run["state"] == "failed" and not run["worker_active"], timeout=20)
    assert failed["run"]["cursor"] == paused["run"]["cursor"]
    assert "Market data changed" in failed["run"]["error"]


@pytest.mark.parametrize("execution_only", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
def test_managed_option_backtest_resumes_fingerprint(api_server, execution_only, legacy):
    from history_option_data.storage.strategy_engine.option_batches import LocalOptionApi, SOURCE_PREFIX
    from history_option_data.storage.strategy_engine.option_strategy import OptionBuilderStrategy

    base, api, underlying = api_server
    _save_builder_options(api)
    source = {"kind": "historical_options", "symbol": SYMBOL, "start": DAY, "end": DAY, "interval": 5}
    journal = ResearchJournal(api._research_runs.path)
    market = LocalOptionApi(underlying, api._store.root, source, journal, legacy=legacy)
    try:
        runner = ResearchRunner("legacy-option", OptionBuilderStrategy(_builder_config()), market, journal, source,
                                execution=market)
        deadline = time.monotonic() + 15
        if execution_only:
            while time.monotonic() < deadline:
                poll = market.next_event(0)
                if poll.status == "event":
                    market.prepare("legacy-option", poll.event)
                    break
                time.sleep(0.02)
        else:
            while runner.step() == "pending" and time.monotonic() < deadline:
                time.sleep(0.02)
        journal.pause("legacy-option")
        checkpoint = journal.snapshot("legacy-option")
        assert checkpoint["cursor"] == (0 if execution_only else 1)
        if not execution_only:
            assert checkpoint["source_id"].startswith(SOURCE_PREFIX) == (not legacy)
    finally:
        market.close()
    _post(base, "research-runs/control", {"run_id": "legacy-option", "action": "resume"})
    final = _wait_run(base, "legacy-option", lambda run: run["state"] in ("failed", "complete")
                      and not run["worker_active"], timeout=20)
    assert final["run"]["state"] == "complete", final["run"]["error"]
    assert final["run"]["source_id"].startswith(SOURCE_PREFIX) == (not legacy)
    if not execution_only:
        assert final["run"]["source_id"] == checkpoint["source_id"]
    assert final["run"]["cursor"] == 75


def test_origin_rejection_does_not_wait_indefinitely_for_the_request_body(api_server):
    base, _, _ = api_server
    port = int(base.rsplit(":", 1)[1])
    with socket.create_connection(("127.0.0.1", port), timeout=2) as connection:
        connection.sendall(
            f"POST /api/strategy-definitions HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
            "Content-Type: application/json\r\nContent-Length: 2\r\nConnection: close\r\n\r\n".encode()
        )
        response = connection.recv(4096)
    assert b" 403 " in response
    assert _get(base, "config")["service"] == "option-chain-viewer"


def test_builder_resume_recovers_open_positions_and_does_not_repeat_order_fills(api_server, monkeypatch):
    from history_option_data.storage.strategy_engine.option_strategy import OptionBuilderStrategy

    base, api, _ = api_server
    _save_builder_options(api)
    entered, release = threading.Event(), threading.Event()
    original = OptionBuilderStrategy.on_event

    def blocked(self, event, state):
        if event.sequence == 2 and not entered.is_set():
            entered.set()
            assert release.wait(5)
        return original(self, event, state)

    monkeypatch.setattr(OptionBuilderStrategy, "on_event", blocked)
    initial = _post(base, "strategy-backtests", {"definition": _builder_config(), "start": DAY, "end": DAY})
    run_id = initial["run"]["run_id"]
    try:
        assert entered.wait(5)
        _post(base, "research-runs/control", {"run_id": run_id, "action": "pause"})
    finally:
        release.set()
    paused = _wait_run(base, run_id, lambda run: run["state"] == "paused" and not run["worker_active"])
    assert paused["run"]["cursor"] == 2
    assert len(paused["run"]["strategy_state"]["execution"]["positions"]) == 2
    api._research_runs.close()
    api._research_runs = ResearchRuns(api._research_runs.path, underlying=api._reader.underlying_dir,
                                      store_root=api._store.root)
    _post(base, "research-runs/control", {"run_id": run_id, "action": "resume"})
    final = _wait_run(base, run_id, lambda run: run["state"] in ("failed", "complete") and not run["worker_active"])
    assert final["run"]["state"] == "complete", final["run"]["error"]
    fills = [fill for row in final["decisions"] for fill in row["event"]["data"]["execution"]["fills"]]
    assert len(fills) == 4
    assert len({fill["id"] for fill in fills}) == 4
    assert final["run"]["strategy_state"]["execution"]["pnl"] == pytest.approx(57)


def test_old_builder_run_version_cannot_resume_with_new_behavior(api_server, monkeypatch):
    from history_option_data.storage.strategy_engine.option_strategy import OptionBuilderStrategy

    base, api, _ = api_server
    strategy = OptionBuilderStrategy(_builder_config())
    source = {"kind": "historical_options", "symbol": SYMBOL, "start": DAY, "end": DAY, "interval": 5}
    profile = ResearchRunner.profile_for(strategy, source)
    profile["version"] = "1"
    journal = ResearchJournal(api._research_runs.path)
    journal.open_run("old-builder", profile, strategy.initial_state())
    journal.pause("old-builder")
    before = journal.snapshot("old-builder")
    monkeypatch.setattr(api._research_runs, "_launch", lambda *_args: None)

    with pytest.raises(urllib.error.HTTPError) as failure:
        _post(base, "research-runs/control", {"run_id": "old-builder", "action": "resume"})
    assert failure.value.code == 400
    assert "version" in failure.value.read().decode().lower()
    failure.value.close()
    after = journal.snapshot("old-builder")
    assert after["profile"] == before["profile"]
    assert after["strategy_state"] == before["strategy_state"]
    assert after["state"] == "paused"


def test_missing_next_open_fails_backtest_without_inventing_fills(api_server):
    base, api, _ = api_server
    _save_builder_options(api)
    file = api._store.history_folder(SYMBOL, "2026-12-22") / "NSE_NIFTY26D22100PE.parquet"
    frame = pd.read_parquet(file)
    frame = frame[frame.datetime != pd.Timestamp(f"{DAY} 09:20")]
    frame.to_parquet(file)
    initial = _post(base, "strategy-backtests", {"definition": _builder_config(), "start": DAY, "end": DAY})
    final = _wait_run(base, initial["run"]["run_id"], lambda run: run["state"] == "failed" and not run["worker_active"])
    assert final["run"]["cursor"] == 1
    assert "Missing next-bar opening price" in final["run"]["error"]
    assert all(not row["event"]["data"]["execution"]["fills"] for row in final["decisions"])


def test_managed_run_uses_shared_runner_and_exposes_paginated_persistent_journal(api_server):
    base, _, _ = api_server
    catalogue = _get(base, "research-runs")
    assert catalogue["runs"] == []
    assert catalogue["strategies"][0]["id"] == "candle-audit"
    assert not Path(catalogue["journal"]).exists()
    initial = _start_audit(base)
    run_id = initial["run"]["run_id"]
    finished = _wait_run(base, run_id, lambda run: run["state"] == "complete" and not run["worker_active"])

    assert finished["run"]["cursor"] == 75
    assert finished["run"]["strategy_state"] == {"observations": 75, "valid": 75, "invalid": 0}
    page = _get(base, f"research-run?run_id={run_id}&after=10&limit=5")
    assert [row["event"]["sequence"] for row in page["decisions"]] == [11, 12, 13, 14, 15]
    compact = _get(base, f"research-run?run_id={run_id}&after=10&limit=5&include_options=0")
    assert compact["decisions"] == page["decisions"]
    assert compact["trading_dates"] == [
        {"date": DAY, "first_sequence": 1, "last_sequence": 75, "events": 75}]
    date_page = _get(base, f"research-run?run_id={run_id}&trading_date={DAY}&after=70")
    assert [row["event"]["sequence"] for row in date_page["decisions"]] == [71, 72, 73, 74, 75]
    cached = _get(base, f"research-run?run_id={run_id}&trading_date={DAY}&after=70&positions_cursor=75")
    assert cached["positions"] is None
    assert cached["decisions"] == date_page["decisions"]
    selected_dates = urllib.parse.quote(json.dumps([DAY]))
    assert _get(base, f"research-run?run_id={run_id}&after=70&trading_dates={selected_dates}")[
        "decisions"] == date_page["decisions"]
    empty = _get(base, f"research-run?run_id={run_id}&trading_dates=%5B%5D")
    assert empty["decisions"] == []
    assert empty["positions"] == []
    for dates in ("null", "%7B%7D", "invalid"):
        with pytest.raises(urllib.error.HTTPError) as invalid_dates:
            _get(base, f"research-run?run_id={run_id}&trading_dates={dates}")
        assert invalid_dates.value.code == 400
        invalid_dates.value.close()
    assert _get(base, f"research-run?run_id={run_id}&positions_cursor=-1")["positions"] == []
    for cursor in ("-2", "invalid"):
        with pytest.raises(urllib.error.HTTPError) as invalid_cursor:
            _get(base, f"research-run?run_id={run_id}&positions_cursor={cursor}")
        assert invalid_cursor.value.code == 400
        invalid_cursor.value.close()
    with pytest.raises(urllib.error.HTTPError) as unavailable_date:
        _get(base, f"research-run?run_id={run_id}&trading_date=2026-12-31")
    assert unavailable_date.value.code == 400
    unavailable_date.value.close()
    with pytest.raises(urllib.error.HTTPError) as invalid_options:
        _get(base, f"research-run?run_id={run_id}&include_options=invalid")
    assert invalid_options.value.code == 400
    invalid_options.value.close()
    journal_page = _post(base, "research-decisions", {"run_id": run_id, "offset": "10", "limit": "5",
                         "sort": "sequence", "order": "desc", "selected": "{}"})
    assert journal_page["total"] == 75
    assert [row["sequence"] for row in journal_page["rows"]] == [65, 64, 63, 62, 61]
    assert _post(base, "research-decisions", {"run_id": run_id, "distinct": "quality",
                 "selected": "{}"}) == {"values": ["Valid"]}
    with pytest.raises(urllib.error.HTTPError) as failure:
        _post(base, "research-decisions", {"run_id": run_id, "sort": "bad column"})
    assert failure.value.code == 400
    failure.value.close()
    assert all(not row["decision"]["trade_eligible"] for row in page["decisions"])
    assert _get(base, "research-runs")["runs"][0]["run_id"] == run_id
    with pytest.raises(urllib.error.HTTPError) as failure:
        _post(base, "research-runs/control", {"run_id": run_id, "action": "resume"})
    assert failure.value.code == 400
    failure.value.close()
    with pytest.raises(urllib.error.HTTPError) as failure:
        _get(base, f"research-run?run_id={run_id}&after=-1")
    assert failure.value.code == 400
    failure.value.close()


def test_managed_pause_finishes_current_event_and_restores_checkpoint_after_manager_restart(api_server, monkeypatch):
    base, api, _ = api_server
    entered, release = threading.Event(), threading.Event()
    original = CandleAuditStrategy.on_event

    def blocked_first(self, event, state):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return original(self, event, state)

    monkeypatch.setattr(CandleAuditStrategy, "on_event", blocked_first)
    started = _start_audit(base)
    run_id = started["run"]["run_id"]
    try:
        assert entered.wait(3)
        assert _get(base, "config")["service"] == "option-chain-viewer"
        with pytest.raises(urllib.error.HTTPError) as failure:
            _start_audit(base)
        assert failure.value.code == 400
        failure.value.close()
        pausing = _post(base, "research-runs/control", {"run_id": run_id, "action": "pause"})
        assert pausing["run"]["pausing"]
    finally:
        release.set()
    paused = _wait_run(base, run_id, lambda run: run["state"] == "paused" and not run["worker_active"])
    assert paused["run"]["cursor"] == 1
    path = api._research_runs.path
    api._research_runs.close()
    api._research_runs = ResearchRuns(path)
    recovered = _get(base, "research-runs")["runs"][0]
    assert recovered["state"] == "paused"
    assert recovered["cursor"] == 1
    assert not recovered["worker_active"]
    _post(base, "research-runs/control", {"run_id": run_id, "action": "resume"})
    result = _wait_run(base, run_id, lambda run: run["state"] == "complete" and not run["worker_active"])
    assert result["run"]["cursor"] == 75
    assert result["run"]["strategy_state"]["observations"] == 75
    assert [row["event"]["sequence"] for row in result["decisions"]] == list(range(1, 76))


def test_another_viewer_can_request_a_safe_stop_without_interrupting_an_event(api_server, monkeypatch):
    base, api, _ = api_server
    foreign = ResearchRuns(api._research_runs.path)
    entered, release = threading.Event(), threading.Event()
    original = CandleAuditStrategy.on_event

    def blocked_first(self, event, state):
        if not entered.is_set():
            entered.set()
            assert release.wait(5)
        return original(self, event, state)

    monkeypatch.setattr(CandleAuditStrategy, "on_event", blocked_first)
    started = _start_audit(base)
    run_id = started["run"]["run_id"]
    try:
        assert entered.wait(5)
        visible = foreign.list()["runs"][0]
        assert visible["worker_active"]
        assert visible["worker_owner"]["pid"] == os.getpid()
        assert not visible["worker_owner"]["local"]
        with pytest.raises(ValueError, match="owned by another process"):
            foreign.control(base, run_id, "resume")
        with pytest.raises(ValueError, match="owned by another process"):
            foreign.delete(run_id)
        requested = foreign.control(base, run_id, "pause")["run"]
        assert requested["pausing"]
        assert requested["state"] == "running"
        assert requested["cursor"] == 0
    finally:
        release.set()
    paused = _wait_run(base, run_id, lambda run: run["state"] == "paused" and not run["worker_active"])
    assert paused["run"]["cursor"] == 1
    assert len(paused["decisions"]) == 1
    assert not foreign.list()["runs"][0]["worker_active"]
    foreign.close()


def _foreign_strategy_worker(path, started, release):
    manager = ResearchRuns(path)

    def wait_for_stop(_url, run_id, _profile, journal, stop, _token):
        started.set()
        if not stop.wait(10):
            raise RuntimeError("Safe stop was not received")
        journal.pause(run_id)

    manager._run = wait_for_stop
    try:
        manager.start("http://127.0.0.1:1", "candle-audit", SYMBOL, DAY, DAY)
        release.wait(15)
    finally:
        manager.close()


def test_safe_stop_reaches_another_process_without_terminating_it(tmp_path):
    context = multiprocessing.get_context("spawn")
    started, release = context.Event(), context.Event()
    path = tmp_path / "shared-journal.sqlite"
    process = context.Process(target=_foreign_strategy_worker, args=(path, started, release))
    process.start()
    foreign = ResearchRuns(path)
    try:
        assert started.wait(10)
        running = foreign.list()["runs"][0]
        assert running["worker_active"]
        assert running["worker_owner"]["pid"] == process.pid
        assert not running["worker_owner"]["local"]
        run_id = running["run_id"]
        assert foreign.control("http://127.0.0.1:1", run_id, "pause")["run"]["pausing"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = foreign.report(run_id)["run"]
            if result["state"] == "paused" and not result["worker_active"]:
                break
            time.sleep(0.05)
        assert result["state"] == "paused"
        assert not result["worker_active"]
        assert process.is_alive()
    finally:
        release.set()
        process.join(20)
        foreign.close()
    assert process.exitcode == 0


def test_exited_owner_is_recovered_before_resuming(tmp_path, monkeypatch):
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    assert child.wait(timeout=10) == 0
    path = tmp_path / "shared-journal.sqlite"
    journal = ResearchJournal(path)
    strategy = CandleAuditStrategy()
    source = {"kind": "historical_candles", "symbol": SYMBOL, "start": DAY, "end": DAY, "interval": 5}
    profile = ResearchRunner.profile_for(strategy, source)
    journal.open_run("recovered", profile, strategy.initial_state())
    journal.claim_owner("recovered", "dead-owner", child.pid, socket.gethostname(), lambda _: False)
    manager = ResearchRuns(path)
    try:
        assert not manager.list()["runs"][0]["worker_active"]
        monkeypatch.setattr(manager, "_launch", lambda *_args: None)
        recovered = manager.control("http://127.0.0.1:1", "recovered", "resume")["run"]
        assert recovered["worker_owner"]["pid"] == os.getpid()
        assert recovered["worker_owner"]["local"]
    finally:
        manager.close()


def test_running_owner_is_listed_even_outside_latest_hundred_runs(tmp_path):
    path = tmp_path / "shared-journal.sqlite"
    journal = ResearchJournal(path)
    journal.open_run("old-active", {"fixture": "old"}, {})
    journal.claim_owner("old-active", "owner", os.getpid(), socket.gethostname(), lambda _: False)
    for index in range(100):
        journal.open_run(f"recent-{index}", {"fixture": index}, {})
    manager = ResearchRuns(path)
    try:
        runs = manager.list()["runs"]
        assert len(runs) == 101
        assert next(run for run in runs if run["run_id"] == "old-active")["worker_active"]
    finally:
        journal.release_owner("old-active", "owner")
        manager.close()


def test_failed_managed_run_remains_visible_with_explicit_error(api_server):
    base, _, _ = api_server
    initial = _post(base, "research-runs", {"strategy": "candle-audit", "symbol": "NSE:MISSING-INDEX",
                                          "start": DAY, "end": DAY})
    result = _wait_run(base, initial["run"]["run_id"],
                       lambda run: run["state"] == "failed" and not run["worker_active"])
    assert "No underlying candles" in result["run"]["error"]
    assert result["run"]["cursor"] == 0
    assert result["decisions"] == []
    assert _get(base, "research-runs")["runs"][0]["state"] == "failed"


def test_worker_failure_is_visible_even_when_error_cannot_be_written_to_journal(api_server, monkeypatch):
    base, _, _ = api_server

    def failed_write(*args):
        raise OSError("Journal disk full")

    monkeypatch.setattr(ResearchJournal, "fail", failed_write)
    initial = _post(base, "research-runs", {"strategy": "candle-audit", "symbol": "NSE:MISSING-INDEX",
                                          "start": DAY, "end": DAY})
    result = _wait_run(base, initial["run"]["run_id"],
                       lambda run: not run["worker_active"] and run["worker_error"] is not None)
    assert "Journal disk full" in result["run"]["worker_error"]
    assert result["run"]["cursor"] == 0
    assert result["decisions"] == []


def test_research_run_mutations_reject_other_origins_unknown_strategies_and_live_options(api_server):
    base, _, _ = api_server
    request = urllib.request.Request(base + "/api/research-runs", data=b"{}",
                                     headers={"Content-Type": "application/json", "Origin": "https://example.com"})
    with pytest.raises(urllib.error.HTTPError) as failure:
        urllib.request.urlopen(request, timeout=5)
    assert failure.value.code == 403
    failure.value.close()
    for extra in ({"strategy": "live"}, {"mode": "live"}):
        body = {"strategy": "candle-audit", "symbol": SYMBOL, "start": DAY, "end": DAY, **extra}
        with pytest.raises(urllib.error.HTTPError) as failure:
            _post(base, "research-runs", body)
        assert failure.value.code == 400
        failure.value.close()
    assert _get(base, "research-runs")["runs"] == []
