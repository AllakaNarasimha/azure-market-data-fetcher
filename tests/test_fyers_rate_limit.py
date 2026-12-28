import json
import sqlite3
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from brokers.fyers_rate_limit import SharedCallRateLimiter, SharedFyersClient, cancellation_check, load_settings
from history_option_data.clients.rate_limited_client import RateLimitedFyersClient
from history_option_data.models.config import HistoryOptionDataConfig
from history_option_data.storage.download_queue import DownloadInterrupted


class Clock:
    def __init__(self):
        self.now = 0.0

    def read(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


def settings(directory, **values):
    (directory / "fyers-rate-limits.json").write_text(json.dumps(values), encoding="utf-8")


def test_shared_limiter_waits_for_both_windows_and_counts_across_instances(tmp_path):
    settings(tmp_path, max_calls_per_second=3, max_calls_per_minute=5)
    clock = Clock()
    limiters = [SharedCallRateLimiter(tmp_path, clock.read, clock.sleep) for _ in range(2)]
    stamps = []
    for index in range(7):
        limiters[index % 2].acquire()
        stamps.append(round(clock.now, 6))
    assert stamps == [0, 0, 0, 1, 1, 60, 60]


def test_shared_limiter_applies_updated_settings_and_handles_clock_reset(tmp_path):
    settings(tmp_path, max_calls_per_second=1)
    clock = Clock()
    clock.now = 100
    limiter = SharedCallRateLimiter(tmp_path, clock.read, clock.sleep)
    limiter.acquire()
    settings(tmp_path, max_calls_per_second=2)
    limiter.acquire()
    assert clock.now == 100
    clock.now = 0
    limiter.acquire()
    assert clock.now == 1


def test_shared_limiter_serializes_calls_from_separate_processes(tmp_path):
    settings(tmp_path, max_calls_per_second=2, max_calls_per_minute=20)
    script = (
        "import sys; from pathlib import Path; "
        "from brokers.fyers_rate_limit import SharedCallRateLimiter; "
        "limiter = SharedCallRateLimiter(Path(sys.argv[1])); "
        "[limiter.acquire() for _ in range(2)]"
    )
    started = time.monotonic()
    processes = [subprocess.Popen([sys.executable, "-c", script, str(tmp_path)]) for _ in range(3)]
    try:
        for process in processes:
            assert process.wait(timeout=15) == 0
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)
    assert time.monotonic() - started >= 1.8
    with sqlite3.connect(tmp_path / "fyers-calls.sqlite3") as db:
        stamps = [row[0] for row in db.execute("SELECT at FROM calls ORDER BY at")]
    assert len(stamps) == 6
    assert all(stamps[index] - stamps[index - 2] >= 1 for index in range(2, 6))


def test_uncommitted_process_crash_does_not_leave_a_lock(tmp_path):
    limiter = SharedCallRateLimiter(tmp_path)
    limiter.acquire()
    script = (
        "import sqlite3,sys,time; "
        "db=sqlite3.connect(sys.argv[1]); db.execute('BEGIN IMMEDIATE'); "
        "db.execute('INSERT INTO calls (at) VALUES (0)'); "
        "print('locked', flush=True); time.sleep(30)"
    )
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", script, str(tmp_path / "fyers-calls.sqlite3")],
        stdout=subprocess.PIPE, text=True,
    )
    try:
        assert process.stdout.readline().strip() == "locked"
    finally:
        process.terminate()
        process.wait(timeout=5)
        process.stdout.close()
    limiter.acquire()
    with sqlite3.connect(tmp_path / "fyers-calls.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 2


def test_shared_limiter_waits_for_a_busy_database(tmp_path):
    limiter = SharedCallRateLimiter(tmp_path)
    limiter.acquire()
    script = (
        "import sqlite3,sys,time; "
        "db=sqlite3.connect(sys.argv[1]); db.execute('BEGIN IMMEDIATE'); "
        "print('locked', flush=True); time.sleep(1); db.commit()"
    )
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", script, str(tmp_path / "fyers-calls.sqlite3")],
        stdout=subprocess.PIPE, text=True,
    )
    try:
        assert process.stdout.readline().strip() == "locked"
        started = time.monotonic()
        limiter.acquire()
        assert time.monotonic() - started >= 0.7
        assert process.wait(timeout=5) == 0
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=5)
        process.stdout.close()


def test_reporting_delay_does_not_allow_calls_to_burst(tmp_path):
    settings(tmp_path, max_calls_per_second=1)
    guard = threading.Lock()
    waiting = threading.Event()
    calls = []
    client = SharedFyersClient(
        SimpleNamespace(history=lambda data: calls.append(time.monotonic())),
        SharedCallRateLimiter(tmp_path),
    )

    def report():
        waiting.set()
        with guard:
            pass

    guard.acquire()
    with ThreadPoolExecutor(max_workers=2) as pool:
        try:
            first = pool.submit(client.call_with_callback, "history", {}, report)
            assert waiting.wait(5)
            second = pool.submit(client.call_with_callback, "history", {}, report)
            time.sleep(1.2)
        finally:
            guard.release()
        first.result(timeout=5)
        second.result(timeout=5)

    assert len(calls) == 2
    assert abs(calls[1] - calls[0]) >= 0.95


def test_in_flight_call_keeps_its_slot_until_dispatch_finishes(tmp_path):
    settings(tmp_path, max_calls_per_second=1)
    entered = threading.Event()
    release = threading.Event()
    second_called = threading.Event()

    def history(data):
        if data["first"]:
            entered.set()
            assert release.wait(5)
        else:
            second_called.set()

    client = SharedFyersClient(SimpleNamespace(history=history), SharedCallRateLimiter(tmp_path))
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(client.history, {"first": True})
        try:
            assert entered.wait(5)
            second = pool.submit(client.history, {"first": False})
            assert not second_called.wait(1.2)
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert second_called.is_set()


def test_in_flight_calls_can_run_in_parallel_when_both_windows_allow(tmp_path):
    settings(tmp_path, max_calls_per_second=2, max_calls_per_minute=2)
    barrier = threading.Barrier(2)
    client = SharedFyersClient(
        SimpleNamespace(history=lambda data: barrier.wait(timeout=5)),
        SharedCallRateLimiter(tmp_path),
    )
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(client.history, {}) for _ in range(2)]
        for future in futures:
            future.result(timeout=6)


def test_finished_call_is_counted_from_completion_in_both_windows(tmp_path):
    settings(tmp_path, max_calls_per_second=1, max_calls_per_minute=1)
    clock = Clock()
    limiter = SharedCallRateLimiter(tmp_path, clock.read, clock.sleep)
    with limiter.slot():
        clock.now = 90
    limiter.acquire()
    assert clock.now == 150


def test_failed_call_still_counts_from_completion(tmp_path):
    settings(tmp_path, max_calls_per_second=1)
    clock = Clock()
    limiter = SharedCallRateLimiter(tmp_path, clock.read, clock.sleep)

    def fail(data):
        clock.now = 5
        raise OSError("broker unavailable")

    client = SharedFyersClient(SimpleNamespace(history=fail), limiter)
    with pytest.raises(OSError, match="broker unavailable"):
        client.history({})
    limiter.acquire()
    assert clock.now == 6


def test_process_death_recovers_in_flight_slot_conservatively(tmp_path):
    settings(tmp_path, max_calls_per_second=1)
    script = (
        "import sys,time; from pathlib import Path; "
        "from brokers.fyers_rate_limit import SharedCallRateLimiter; "
        "limiter=SharedCallRateLimiter(Path(sys.argv[1])); "
        "slot=limiter.slot(); slot.__enter__(); print('ready', flush=True); time.sleep(30)"
    )
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", script, str(tmp_path)], stdout=subprocess.PIPE, text=True,
    )
    try:
        assert process.stdout.readline().strip() == "ready"
        limiter = SharedCallRateLimiter(tmp_path)
        wait, lease = limiter._try_reserve(tmp_path / "fyers-calls.sqlite3")
        assert wait > 0
        assert lease is None
    finally:
        process.terminate()
        process.wait(timeout=5)
        process.stdout.close()
    clock = Clock()
    limiter = SharedCallRateLimiter(tmp_path, clock.read, clock.sleep)
    limiter.acquire()
    with sqlite3.connect(tmp_path / "fyers-calls.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM in_flight").fetchone()[0] == 0
        stamps = [row[0] for row in db.execute("SELECT at FROM calls ORDER BY at")]
    assert len(stamps) == 2
    assert stamps[1] - stamps[0] >= 1


@pytest.mark.parametrize(("limits", "delay", "window"), [
    ({"max_calls_per_second": 1, "max_calls_per_minute": 100}, 2, 1),
    ({"max_calls_per_second": 100, "max_calls_per_minute": 1}, 61, 60),
])
def test_reporting_delay_preserves_each_shared_window(tmp_path, limits, delay, window):
    settings(tmp_path, **limits)
    clock = Clock()
    calls = []
    broker = SimpleNamespace(history=lambda data: calls.append(clock.now))
    clients = [SharedFyersClient(broker, SharedCallRateLimiter(tmp_path, clock.read, clock.sleep)) for _ in range(2)]

    clients[0].call_with_callback("history", {}, lambda: setattr(clock, "now", delay))
    clients[1].call_with_callback("history", {}, lambda: None)

    assert calls == [delay, delay + window]


def test_rate_limiter_does_not_retry_a_failed_report(tmp_path):
    limiter = SharedCallRateLimiter(tmp_path)
    calls = []

    def report():
        calls.append(True)
        error = sqlite3.OperationalError("report failed")
        error.sqlite_errorcode = sqlite3.SQLITE_BUSY
        raise error

    with pytest.raises(sqlite3.OperationalError, match="report failed"):
        limiter.acquire(before_call=report)
    assert calls == [True]
    with sqlite3.connect(tmp_path / "fyers-calls.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 0


def test_shared_wait_can_be_interrupted(tmp_path):
    settings(tmp_path, max_calls_per_second=1)
    clock = Clock()
    limiter = SharedCallRateLimiter(tmp_path, clock.read, clock.sleep)
    limiter.acquire()
    checks = []

    def check():
        checks.append(True)
        if len(checks) == 2:
            raise DownloadInterrupted()

    with cancellation_check(check), pytest.raises(DownloadInterrupted):
        limiter.acquire()
    assert clock.now == 0.25


def test_interrupted_authentication_does_not_record_login_failure(tmp_path, monkeypatch):
    import threading

    from brokers import broker_authenticate as auth

    settings(tmp_path, max_calls_per_second=1)
    clock = Clock()
    limiter = SharedCallRateLimiter(tmp_path, clock.read, clock.sleep)
    limiter.acquire()
    failures, checks = [], []
    gate = SimpleNamespace(
        lock=threading.Lock(), raise_if_cooling_down=lambda: None, record_failure=failures.append,
    )
    authenticator = auth.FyersTOTPAuthenticator(SimpleNamespace())
    monkeypatch.setattr(authenticator, "_gate", gate)
    monkeypatch.setattr(authenticator, "_login_with_totp", limiter.acquire)

    def check():
        checks.append(True)
        if len(checks) == 2:
            raise DownloadInterrupted()

    with cancellation_check(check), pytest.raises(DownloadInterrupted):
        authenticator.get_access_token(force=True)
    assert clock.now == 0.25
    assert failures == []


def test_cancellation_before_reservation_skips_reporting_and_broker_call(tmp_path):
    events = []
    client = SharedFyersClient(
        SimpleNamespace(history=lambda data: events.append("broker")),
        SharedCallRateLimiter(tmp_path),
    )

    def check():
        events.append("checked")
        if len(events) == 2:
            raise DownloadInterrupted()

    with cancellation_check(check), pytest.raises(DownloadInterrupted):
        client.call_with_callback("history", {}, lambda: events.append("reported"))
    assert events == ["checked", "checked"]


@pytest.mark.parametrize("cancel_in_callback", [False, True])
def test_cancellation_after_reservation_does_not_consume_quota(tmp_path, cancel_in_callback):
    settings(tmp_path, max_calls_per_minute=1)
    clock = Clock()
    limiter = SharedCallRateLimiter(tmp_path, clock.read, clock.sleep)
    checks = []

    def check():
        checks.append(True)
        if not cancel_in_callback and len(checks) == 3:
            raise DownloadInterrupted()

    def report():
        if cancel_in_callback:
            raise DownloadInterrupted()

    with cancellation_check(check), pytest.raises(DownloadInterrupted):
        with limiter.slot(before_call=report):
            pytest.fail("A cancelled call must not be sent")
    limiter.acquire()
    assert clock.now == 0


def test_local_sdk_history_uses_network_timeouts(tmp_path, monkeypatch):
    import requests
    from brokers import broker_authenticate as auth
    from brokers import fyers_rate_limit

    requests_seen = []

    def request(session, method, url, **kwargs):
        requests_seen.append((method, kwargs.get("timeout")))
        return SimpleNamespace(status_code=200, json=lambda: {"s": "ok"}, raise_for_status=lambda: None)

    monkeypatch.setattr(requests.Session, "request", request)
    monkeypatch.setattr(auth.BlobUtils, "is_running_locally", lambda: True)
    monkeypatch.setattr(auth, "FyersConfig", lambda: SimpleNamespace(app_id="app-id"))
    monkeypatch.setattr(auth.BrokerAuth, "get_fyers_access_token", lambda self, force=False: "app-id:token")
    monkeypatch.setattr(auth, "local_log_dir", lambda: tmp_path)
    monkeypatch.setattr(fyers_rate_limit, "SharedCallRateLimiter", lambda: SharedCallRateLimiter(tmp_path))

    assert auth.BrokerAuth().get_fyers_client().history({}) == {"s": "ok"}
    assert requests_seen == [("GET", (10, 120))]


@pytest.mark.parametrize(("timeout", "expected"), [(None, (10, 120)), ((2, 3), (2, 3))])
def test_fyers_session_uses_default_or_explicit_timeout(monkeypatch, timeout, expected):
    import requests
    from brokers.fyers_rate_limit import FyersTimeoutSession

    requests_seen = []

    def request(session, method, url, **kwargs):
        requests_seen.append(kwargs["timeout"])

    monkeypatch.setattr(requests.Session, "request", request)
    FyersTimeoutSession().get("http://127.0.0.1", timeout=timeout)
    assert requests_seen == [expected]


def test_local_token_exchange_uses_network_timeout(monkeypatch):
    from brokers import broker_authenticate as auth

    requests_seen = []

    def post(url, **kwargs):
        requests_seen.append(kwargs)
        return SimpleNamespace(status_code=200, json=lambda: {"access_token": "token"})

    @contextmanager
    def slot():
        yield

    monkeypatch.setattr(auth.BlobUtils, "is_running_locally", lambda: True)
    monkeypatch.setattr(auth, "SharedCallRateLimiter", lambda: SimpleNamespace(slot=slot))
    monkeypatch.setattr(auth.requests, "post", post)
    config = SimpleNamespace(app_id="app-id", app_secret="secret", callback_url="http://localhost")
    assert auth.FyersTOTPAuthenticator(config)._exchange_code("code") == "token"
    assert requests_seen[0]["timeout"] == 10


def test_local_token_exchange_falls_back_after_timeout(monkeypatch):
    import requests
    from brokers import broker_authenticate as auth

    requests_seen = []
    slots = []

    def post(url, **kwargs):
        requests_seen.append(kwargs)
        if len(requests_seen) == 1:
            raise requests.Timeout("first attempt timed out")
        return SimpleNamespace(status_code=200, json=lambda: {"access_token": "token"})

    @contextmanager
    def slot():
        slots.append(True)
        yield

    monkeypatch.setattr(auth.BlobUtils, "is_running_locally", lambda: True)
    monkeypatch.setattr(auth, "SharedCallRateLimiter", lambda: SimpleNamespace(slot=slot))
    monkeypatch.setattr(auth.requests, "post", post)
    config = SimpleNamespace(app_id="app-id", app_secret="secret", callback_url="http://localhost")

    assert auth.FyersTOTPAuthenticator(config)._exchange_code("code") == "token"
    assert len(slots) == 2
    assert len(requests_seen) == 2
    assert requests_seen[0] == requests_seen[1]
    assert requests_seen[0]["timeout"] == 10


@pytest.mark.parametrize("status", [429, 500, 503])
def test_local_token_exchange_retries_transient_http_error(monkeypatch, status):
    from brokers import broker_authenticate as auth

    requests_seen = []
    slots = []

    def post(url, **kwargs):
        requests_seen.append(kwargs)
        if len(requests_seen) == 1:
            return SimpleNamespace(status_code=status, text="temporary failure")
        return SimpleNamespace(status_code=200, json=lambda: {"access_token": "token"})

    @contextmanager
    def slot():
        slots.append(True)
        yield

    monkeypatch.setattr(auth.BlobUtils, "is_running_locally", lambda: True)
    monkeypatch.setattr(auth, "SharedCallRateLimiter", lambda: SimpleNamespace(slot=slot))
    monkeypatch.setattr(auth.requests, "post", post)
    config = SimpleNamespace(app_id="app-id", app_secret="secret", callback_url="http://localhost")

    assert auth.FyersTOTPAuthenticator(config)._exchange_code("code") == "token"
    assert len(slots) == 2
    assert requests_seen[0] == requests_seen[1]


@pytest.mark.parametrize(("status", "attempts"), [(400, 1), (503, 2)])
def test_local_token_exchange_limits_retries_for_http_errors(monkeypatch, status, attempts):
    from brokers import broker_authenticate as auth

    requests_seen = []

    def post(url, **kwargs):
        requests_seen.append(kwargs)
        return SimpleNamespace(status_code=status, text="exchange failed")

    @contextmanager
    def slot():
        yield

    monkeypatch.setattr(auth.BlobUtils, "is_running_locally", lambda: True)
    monkeypatch.setattr(auth, "SharedCallRateLimiter", lambda: SimpleNamespace(slot=slot))
    monkeypatch.setattr(auth.requests, "post", post)
    config = SimpleNamespace(app_id="app-id", app_secret="secret", callback_url="http://localhost")

    with pytest.raises(RuntimeError, match=str(status)):
        auth.FyersTOTPAuthenticator(config)._exchange_code("code")
    assert len(requests_seen) == attempts


def test_shared_session_timeout_releases_its_in_flight_slot(tmp_path, monkeypatch):
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    import requests
    from brokers import fyers_rate_limit

    release = threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            release.wait(5)

        def log_message(self, format, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    monkeypatch.setattr(fyers_rate_limit, "FYERS_TIMEOUT", (1, 0.1))
    monkeypatch.setattr(fyers_rate_limit, "SharedCallRateLimiter", lambda: SharedCallRateLimiter(tmp_path))
    try:
        with pytest.raises(requests.ReadTimeout):
            fyers_rate_limit.SharedFyersSession().get(f"http://127.0.0.1:{server.server_port}")
        with sqlite3.connect(tmp_path / "fyers-calls.sqlite3") as db:
            assert db.execute("SELECT COUNT(*) FROM in_flight").fetchone()[0] == 0
            assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 1
    finally:
        release.set()
        server.shutdown()
        server.server_close()
        thread.join()


def test_retries_each_take_a_shared_slot(tmp_path):
    settings(tmp_path, max_calls_per_second=1)
    clock = Clock()
    calls = []

    def history(data):
        calls.append(clock.now)
        return {"code": -360} if len(calls) == 1 else {"s": "ok"}

    client = SharedFyersClient(SimpleNamespace(history=history), SharedCallRateLimiter(tmp_path, clock.read, clock.sleep))
    config = HistoryOptionDataConfig(
        symbols=("NIFTY",), max_calls_per_second=None, max_calls_per_minute=None,
        call_interval_seconds=0, rate_limit_wait_seconds=0,
    )
    result = RateLimitedFyersClient(client, config, sleep=clock.sleep).history({})
    assert result == {"s": "ok"}
    assert calls == [0, 1]


def test_underlying_history_windows_use_shared_slots(tmp_path):
    from brokers.broker_data_manager import FyersDataManager

    calls = []
    client = SharedFyersClient(
        SimpleNamespace(history=lambda data: calls.append(data) or {"s": "ok", "candles": []}),
        SharedCallRateLimiter(tmp_path),
    )
    manager = FyersDataManager(auth=SimpleNamespace(get_fyers_client=lambda: client))
    result = manager.get_historical_data(SimpleNamespace(symbol="NSE:NIFTY50-INDEX"), "1", "", "2020-01-01", "2020-06-01")
    assert result["s"] == "ok"
    assert len(calls) == 2
    with sqlite3.connect(tmp_path / "fyers-calls.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 2


def test_local_authentication_and_clients_use_shared_slots(tmp_path, monkeypatch):
    from brokers import broker_authenticate as auth
    from brokers import fyers_rate_limit

    acquired = []
    @contextmanager
    def slot(**kwargs):
        acquired.append(True)
        yield
    limiter = SimpleNamespace(slot=slot)
    monkeypatch.setattr(auth.BlobUtils, "is_running_locally", lambda: True)
    monkeypatch.setattr(auth, "SharedCallRateLimiter", lambda: limiter)
    monkeypatch.setattr(fyers_rate_limit, "SharedCallRateLimiter", lambda: limiter)
    responses = iter([
        {"request_key": "one"}, {"request_key": "two"}, {"data": {"access_token": "temporary"}},
        {"Url": "http://example.test/?auth_code=code"},
    ])
    session = SimpleNamespace(
        headers={}, post=lambda *args, **kwargs: SimpleNamespace(
            status_code=200, content=b"{}", json=lambda: next(responses),
        ),
    )
    monkeypatch.setattr(auth.requests, "Session", lambda: session)
    monkeypatch.setattr(auth.Totp, "compute", lambda _: "123456")
    monkeypatch.setattr(auth.fyersModel, "SessionModel", lambda **kwargs: SimpleNamespace(
        set_token=lambda _: None, generate_token=lambda: {"access_token": "temporary"},
    ))
    monkeypatch.setattr(auth.requests, "post", lambda *args, **kwargs: SimpleNamespace(
        status_code=200, json=lambda: {"access_token": "temporary"},
    ))
    monkeypatch.setattr(auth.requests, "get", lambda *args, **kwargs: SimpleNamespace(
        status_code=200, json=lambda: {"s": "ok"},
    ))
    config = SimpleNamespace(client_id="client", pin="pin", totp_secret="secret", app_id="app-id",
                             app_secret="secret", callback_url="http://localhost")
    authenticator = auth.FyersTOTPAuthenticator(config)
    assert authenticator._login_with_totp() == "code"
    assert authenticator._exchange_code("code") == "temporary"
    assert authenticator._is_valid("temporary")
    assert len(acquired) == 6

    monkeypatch.setattr(auth, "FyersConfig", lambda: config)
    monkeypatch.setattr(auth.BrokerAuth, "get_fyers_access_token", lambda self, force=False: "app-id:temporary")
    monkeypatch.setattr(auth, "local_log_dir", lambda: tmp_path)
    monkeypatch.setattr(auth.fyersModel, "FyersModel", lambda **kwargs: SimpleNamespace(
        history=lambda data: data, service=SimpleNamespace(session=SimpleNamespace(close=lambda: None)),
    ))
    assert auth.BrokerAuth().get_fyers_client().history({"symbol": "NIFTY"}) == {"symbol": "NIFTY"}
    assert len(acquired) == 7


def test_authentication_computes_otp_after_rate_limit_wait(monkeypatch):
    from brokers import broker_authenticate as auth

    clock = [0]
    waits = [0]
    submitted = []

    @contextmanager
    def wait():
        waits[0] += 1
        if waits[0] > 1:
            clock[0] += 31
        yield

    class Session:
        headers = {}

        def post(self, url, json, timeout):
            if "send_login_otp" in url:
                data = {"request_key": "one"}
            elif "verify_otp" in url:
                submitted.append((json["otp"], str(clock[0] // 30)))
                data = {"request_key": "two"} if submitted[-1][0] == submitted[-1][1] else {}
            elif "verify_pin" in url:
                data = {"data": {"access_token": "temporary"}}
            else:
                data = {"Url": "http://example.test/?auth_code=code"}
            return SimpleNamespace(status_code=200, content=b"{}", json=lambda: data)

    monkeypatch.setattr(auth.BlobUtils, "is_running_locally", lambda: False)
    monkeypatch.setattr(auth.requests, "Session", Session)
    monkeypatch.setattr(auth.Totp, "compute", lambda _: str(clock[0] // 30))
    monkeypatch.setattr(auth.time, "sleep", lambda _: None)
    config = SimpleNamespace(client_id="client", pin="pin", totp_secret="secret", app_id="app-id",
                             callback_url="http://localhost")
    authenticator = auth.FyersTOTPAuthenticator(config)
    monkeypatch.setattr(authenticator, "_slot", wait)

    assert authenticator._login_with_totp() == "code"
    assert submitted == [("1", "1")]


def test_local_session_limits_requests_without_limiting_its_helpers(monkeypatch):
    import requests
    from brokers import fyers_rate_limit

    calls = []
    @contextmanager
    def slot():
        calls.append("slot")
        yield
    monkeypatch.setattr(fyers_rate_limit, "SharedCallRateLimiter", lambda: SimpleNamespace(
        slot=slot,
    ))
    monkeypatch.setattr(requests.Session, "request", lambda self, method, url, **kwargs: calls.append(method))
    session = fyers_rate_limit.SharedFyersSession()
    session.get("https://example.test")
    session.post("https://example.test")
    assert calls == ["slot", "GET", "slot", "POST"]


@pytest.mark.parametrize("value", [0, -1, True, 1.5, None])
def test_invalid_shared_settings_fail_explicitly(tmp_path, value):
    settings(tmp_path, max_calls_per_second=value)
    with pytest.raises(ValueError, match="positive integer"):
        load_settings(tmp_path)


def test_cli_parallel_override_does_not_ignore_zero(monkeypatch, tmp_path):
    from local_runner import run_local

    monkeypatch.setattr(run_local, "load_settings", lambda: {
        "parallel_calls": 4, "max_calls_per_second": 10, "max_calls_per_minute": 500,
    })
    args = SimpleNamespace(
        config=None, symbols=["NIFTY"], years=1, latest_expiries=None, from_month=None, to_month=None,
        batch_size=None, parallel_calls=None, skip_underlying=True,
    )
    config = run_local.build_option_data_config(args)
    assert (config.parallel_calls, config.max_calls_per_second, config.max_calls_per_minute) == (4, 10, 500)
    args.parallel_calls = 0
    with pytest.raises(ValueError, match="parallel_calls"):
        run_local.build_option_data_config(args)
