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
    (directory / "download-config.json").write_text(json.dumps(values), encoding="utf-8")


def test_shared_limiter_waits_for_both_windows_and_counts_across_instances(tmp_path):
    settings(tmp_path, max_calls_per_second=3, max_calls_per_minute=5)
    clock = Clock()
    limiters = [SharedCallRateLimiter(tmp_path, clock.read, clock.sleep) for _ in range(2)]
    stamps = []
    for index in range(7):
        limiters[index % 2].acquire()
        stamps.append(round(clock.now, 6))
    assert stamps == [0, 0, 0, 1, 1, 60, 60]


def test_shared_limiter_enforces_configured_five_per_second_and_200_per_minute(tmp_path):
    settings(tmp_path, max_calls_per_second=5, max_calls_per_minute=200)
    clock = Clock()
    limiters = [SharedCallRateLimiter(tmp_path, clock.read, clock.sleep) for _ in range(2)]
    stamps = []
    for index in range(206):
        limiters[index % 2].acquire()
        stamps.append(clock.now)
    assert all(stamps[i] - stamps[i - 5] >= 1 for i in range(5, len(stamps)))
    assert all(stamps[i] - stamps[i - 200] >= 60 for i in range(200, len(stamps)))


def test_shared_limiter_caps_in_flight_calls_across_clients(tmp_path):
    settings(tmp_path, max_calls_per_second=100, max_calls_per_minute=100, max_in_flight=20)
    release = threading.Event()
    twenty_entered = threading.Event()
    twenty_first_entered = threading.Event()
    guard = threading.Lock()
    entered = []

    def history(data):
        with guard:
            entered.append(data)
            if len(entered) == 20:
                twenty_entered.set()
            elif len(entered) == 21:
                twenty_first_entered.set()
        assert release.wait(10)

    clients = [SharedFyersClient(SimpleNamespace(history=history), SharedCallRateLimiter(tmp_path)) for _ in range(2)]
    with ThreadPoolExecutor(max_workers=21) as pool:
        futures = [pool.submit(clients[i % 2].history, i) for i in range(21)]
        try:
            assert twenty_entered.wait(10)
            assert not twenty_first_entered.wait(0.5)
        finally:
            release.set()
        for future in futures:
            future.result(timeout=10)
    assert twenty_first_entered.is_set()


def test_slow_calls_can_exceed_five_in_flight_after_the_next_second(tmp_path):
    settings(tmp_path, max_calls_per_second=5, max_calls_per_minute=200, max_in_flight=20)
    release = threading.Event()
    sixth_entered = threading.Event()
    guard = threading.Lock()
    starts = []

    def history(data):
        with guard:
            starts.append(time.monotonic())
            if len(starts) == 6:
                sixth_entered.set()
        assert release.wait(5)

    client = SharedFyersClient(SimpleNamespace(history=history), SharedCallRateLimiter(tmp_path))
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = [pool.submit(client.history, i) for i in range(6)]
        try:
            assert sixth_entered.wait(5)
        finally:
            release.set()
        for future in futures:
            future.result(timeout=5)
    assert starts[5] - starts[0] >= 0.95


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


def test_shared_limiter_reads_updates_from_download_config(tmp_path, monkeypatch):
    from utils import download_config

    path = tmp_path / "settings.json"
    values = download_config.load_download_settings()
    values["max_calls_per_second"] = 1
    path.write_text(json.dumps(values), encoding="utf-8")
    monkeypatch.setattr(download_config, "CONFIG_PATH", path)
    clock = Clock()
    limiter = SharedCallRateLimiter(tmp_path, clock.read, clock.sleep)
    limiter.acquire()
    values["max_calls_per_second"] = 2
    path.write_text(json.dumps(values), encoding="utf-8")
    limiter.acquire()
    assert clock.now == 0


@pytest.mark.parametrize("change", [
    {"max_calls_per_second": 0},
    {"max_in_flight": True},
    {"read_timeout_seconds": 0},
    {"enable_non_expired_expiries": "false"},
    {"force_retry_missing_greeks": True},
    {"from_month": "2026-13"},
    {"unexpected_setting": 1},
])
def test_invalid_download_config_is_rejected(tmp_path, change):
    from utils.download_config import load_download_settings

    values = {**load_download_settings(), **change}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(values), encoding="utf-8")
    with pytest.raises(ValueError):
        load_download_settings(path)


def test_saving_download_settings_validates_and_rejects_stale_changes(tmp_path):
    from utils.download_config import load_download_settings, save_download_settings

    original = {**load_download_settings(), "latest_expiries": 3}
    path = tmp_path / "config.json"
    path.write_text(json.dumps(original), encoding="utf-8")
    updated = {**original, "latest_expiries": None, "from_month": "2025-01",
               "call_interval_seconds": 0.25, "enable_non_expired_expiries": True}
    assert save_download_settings(updated, original, path) == updated
    assert load_download_settings(path) == updated
    assert json.loads(path.read_text(encoding="utf-8")) == original
    overrides = json.loads((tmp_path / "config.user.json").read_text(encoding="utf-8"))
    assert overrides == {key: value for key, value in updated.items() if value != original[key]}

    with pytest.raises(ValueError, match="changed since opening"):
        save_download_settings(original, original, path)
    with pytest.raises(ValueError, match="positive integer"):
        save_download_settings({**updated, "max_in_flight": 0}, updated, path)
    assert load_download_settings(path) == updated


def test_reset_download_settings_restores_defaults_and_retains_optimistic_locking(tmp_path):
    from utils import download_config

    original = download_config.load_download_settings()
    path = tmp_path / "download-config.json"
    path.write_text(json.dumps(original), encoding="utf-8")
    updated = {**original, "retry_no_data": not original["retry_no_data"]}
    download_config.save_download_settings(updated, original, path)

    with pytest.raises(ValueError, match="changed since opening"):
        download_config.reset_download_settings(original, path)
    assert download_config.load_download_settings(path) == updated
    assert download_config.reset_download_settings(updated, path) == original
    assert download_config.load_download_settings(path) == original
    assert json.loads(path.read_text(encoding="utf-8")) == original
    assert json.loads((tmp_path / "download-config.user.json").read_text(encoding="utf-8")) == {}


def test_download_settings_override_only_changed_defaults_and_validate_user_file(tmp_path):
    from utils import download_config

    original = download_config.load_download_settings()
    path = tmp_path / "download-config.json"
    path.write_text(json.dumps(original), encoding="utf-8")
    updated = {**original, "retry_no_data": not original["retry_no_data"]}
    download_config.save_download_settings(updated, original, path)
    result = subprocess.run(
        [sys.executable, "-c", "import json, sys; from pathlib import Path; "
         "from utils.download_config import load_download_settings; "
         "print(json.dumps(load_download_settings(Path(sys.argv[1]))))", str(path)],
        check=True, capture_output=True, text=True,
    )
    assert json.loads(result.stdout) == updated
    changed_defaults = {**original, "years": original["years"] + 1}
    path.write_text(json.dumps(changed_defaults), encoding="utf-8")
    assert download_config.load_download_settings(path) == {**changed_defaults, "retry_no_data": updated["retry_no_data"]}

    (tmp_path / "download-config.user.json").write_text('{"unknown": 1}', encoding="utf-8")
    with pytest.raises(ValueError, match="unknown settings"):
        download_config.load_download_settings(path)


def test_failed_settings_replacement_preserves_original(tmp_path, monkeypatch):
    from utils import download_config

    original = download_config.load_download_settings()
    path = tmp_path / "config.json"
    path.write_text(json.dumps(original), encoding="utf-8")
    updated = {**original, "retry_no_data": not original["retry_no_data"]}
    download_config.save_download_settings(updated, original, path)
    user_path = tmp_path / "config.user.json"
    saved = user_path.read_bytes()

    def fail_replace(source, destination):
        raise OSError("replacement failed")

    monkeypatch.setattr(download_config, "replace_file", fail_replace)
    with pytest.raises(OSError, match="replacement failed"):
        download_config.save_download_settings(original, updated, path)
    with pytest.raises(OSError, match="replacement failed"):
        download_config.reset_download_settings(updated, path)
    assert download_config.load_download_settings(path) == updated
    assert json.loads(path.read_text(encoding="utf-8")) == original
    assert user_path.read_bytes() == saved
    assert set(tmp_path.iterdir()) == {path, user_path, tmp_path / "config.json.lock.sqlite"}


def test_concurrent_settings_saves_reject_the_stale_snapshot(tmp_path):
    from utils.download_config import load_download_settings, save_download_settings

    original = load_download_settings()
    path = tmp_path / "config.json"
    path.write_text(json.dumps(original), encoding="utf-8")
    start = threading.Barrier(2)

    def save(value):
        start.wait(timeout=5)
        try:
            return save_download_settings({**original, "max_in_flight": value}, original, path)
        except ValueError as error:
            return str(error)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(save, (1, 2)))
    assert sum(isinstance(result, dict) for result in results) == 1
    assert any("changed since opening" in result for result in results if isinstance(result, str))
    assert load_download_settings(path) in results


@pytest.mark.parametrize(("first_action", "second_action"), [
    ("save", "save"), ("save", "reset"), ("reset", "save"),
])
def test_settings_writes_are_serialized_across_processes(tmp_path, first_action, second_action):
    from utils import download_config

    defaults = download_config.load_download_settings()
    path = tmp_path / "config.json"
    path.write_text(json.dumps(defaults), encoding="utf-8")
    previous = {**defaults, "retry_no_data": not defaults["retry_no_data"]}
    download_config.save_download_settings(previous, defaults, path)
    script = """
import sys
from pathlib import Path
from utils import download_config as config
path, action, role = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
previous = config.load_download_settings(path)
if role == "first":
    write = config._write_overrides
    def wait_before_write(*args):
        print("ready", flush=True)
        sys.stdin.readline()
        write(*args)
    config._write_overrides = wait_before_write
else:
    print("ready", flush=True)
try:
    if action == "reset":
        config.reset_download_settings(previous, path)
    else:
        config.save_download_settings({**previous, "max_in_flight": previous["max_in_flight"] +
                                       (1 if role == "first" else 2)}, previous, path)
except ValueError as error:
    print(f"stale: {error}", flush=True)
else:
    print("saved", flush=True)
"""
    processes = []
    try:
        first = subprocess.Popen(
            [sys.executable, "-u", "-c", script, str(path), first_action, "first"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        processes.append(first)
        assert first.stdout.readline().strip() == "ready"
        second = subprocess.Popen(
            [sys.executable, "-u", "-c", script, str(path), second_action, "second"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        processes.append(second)
        assert second.stdout.readline().strip() == "ready"
        with pytest.raises(subprocess.TimeoutExpired):
            second.wait(timeout=1)
        first_output, first_error = first.communicate(input="\n", timeout=10)
        second_output, second_error = second.communicate(timeout=10)
        assert first.returncode == 0, first_error
        assert second.returncode == 0, second_error
        assert first_output.strip() == "saved"
        assert "changed since opening" in second_output
        expected = defaults if first_action == "reset" else {
            **previous, "max_in_flight": previous["max_in_flight"] + 1,
        }
        assert download_config.load_download_settings(path) == expected
    finally:
        for process in processes:
            if process.poll() is None:
                process.terminate()
                process.wait(timeout=5)


def test_settings_lock_is_released_when_writer_exits(tmp_path):
    from utils import download_config

    defaults = download_config.load_download_settings()
    path = tmp_path / "config.json"
    path.write_text(json.dumps(defaults), encoding="utf-8")
    script = (
        "import sys; from pathlib import Path; from utils.download_config import _settings_write_lock; "
        "lock = _settings_write_lock(Path(sys.argv[1])); lock.__enter__(); "
        "print('locked', flush=True); sys.stdin.readline()"
    )
    process = subprocess.Popen(
        [sys.executable, "-u", "-c", script, str(path)],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        assert process.stdout.readline().strip() == "locked"
    finally:
        process.terminate()
        process.communicate(timeout=5)
    updated = {**defaults, "retry_no_data": not defaults["retry_no_data"]}
    assert download_config.save_download_settings(updated, defaults, path) == updated
    assert download_config.load_download_settings(path) == updated


def test_shared_limiter_migrates_existing_in_flight_schema(tmp_path):
    with sqlite3.connect(tmp_path / "fyers-calls.sqlite3") as db:
        db.execute("CREATE TABLE calls (at REAL NOT NULL)")
        db.execute("CREATE TABLE in_flight (id TEXT PRIMARY KEY)")
    limiter = SharedCallRateLimiter(tmp_path)
    limiter.acquire()
    with sqlite3.connect(tmp_path / "fyers-calls.sqlite3") as db:
        columns = {row[1] for row in db.execute("PRAGMA table_info(in_flight)")}
        assert "started" in columns
        assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == 1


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


def test_long_in_flight_call_does_not_block_the_next_time_window(tmp_path):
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
            assert second_called.wait(2)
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


def test_finished_call_is_counted_from_dispatch_in_both_windows(tmp_path):
    settings(tmp_path, max_calls_per_second=1, max_calls_per_minute=1)
    clock = Clock()
    limiter = SharedCallRateLimiter(tmp_path, clock.read, clock.sleep)
    with limiter.slot():
        clock.now = 90
    limiter.acquire()
    assert clock.now == 90


def test_failed_call_is_counted_from_dispatch(tmp_path):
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
    assert clock.now == 5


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
    assert len(stamps) == 3
    assert stamps[-1] - stamps[-2] >= 1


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
    defaults = fyers_rate_limit.load_download_settings()
    monkeypatch.setattr(fyers_rate_limit, "load_download_settings",
                        lambda: {**defaults, "connect_timeout_seconds": 1, "read_timeout_seconds": 0.1})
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


@pytest.mark.parametrize(
    ("responses", "expected_attempts", "expected"),
    [
        ([{"s": "error", "code": 502}, {"s": "ok", "candles": [1]}], 2, {"s": "ok", "candles": [1]}),
        ([{"s": "error", "code": 502}] * 3, 3, {"s": "error", "code": 502}),
        ([{"s": "error", "code": 400}], 1, {"s": "error", "code": 400}),
        ([{"s": "no_data"}], 1, {"s": "no_data"}),
    ],
)
def test_expired_history_retries_gateway_errors_with_shared_slots(tmp_path, responses, expected_attempts, expected):
    settings(tmp_path, max_calls_per_second=100, max_calls_per_minute=100)
    clock = Clock()
    calls = []

    def history(data):
        calls.append(data)
        return responses[len(calls) - 1]

    shared = SharedFyersClient(
        SimpleNamespace(fno_historical_data=history),
        SharedCallRateLimiter(tmp_path, clock.read, clock.sleep),
    )
    config = HistoryOptionDataConfig(
        symbols=("NIFTY",), max_calls_per_second=None, max_calls_per_minute=None, call_interval_seconds=0,
    )
    result = RateLimitedFyersClient(shared, config, sleep=clock.sleep).fno_historical_data({"symbol": "TEST"})

    assert result == expected
    assert len(calls) == expected_attempts
    with sqlite3.connect(tmp_path / "fyers-calls.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == expected_attempts


def test_expired_history_gateway_retry_wait_can_be_interrupted():
    calls = []

    def history(data):
        calls.append(data)
        return {"s": "error", "code": 502}

    def sleep(seconds):
        if seconds:
            raise DownloadInterrupted()

    config = HistoryOptionDataConfig(
        symbols=("NIFTY",), max_calls_per_second=None, max_calls_per_minute=None, call_interval_seconds=0,
    )
    client = RateLimitedFyersClient(SimpleNamespace(fno_historical_data=history), config, sleep=sleep)
    with pytest.raises(DownloadInterrupted):
        client.fno_historical_data({"symbol": "TEST"})
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("failure", "failures", "expected_attempts", "expected_status"),
    [
        ("timeout", 1, 2, "ok"),
        ("timeout", 3, 3, "error"),
        ("ssl", 1, 1, "error"),
    ],
)
def test_expired_history_retries_only_identified_sdk_timeouts(
    tmp_path, monkeypatch, failure, failures, expected_attempts, expected_status,
):
    import requests
    from brokers.fyers_rate_limit import FyersTimeoutSession

    settings(tmp_path, max_calls_per_second=100, max_calls_per_minute=100)
    calls = []
    clock = Clock()

    def request(session, method, url, **kwargs):
        calls.append(url)
        if len(calls) <= failures:
            if failure == "timeout":
                raise requests.ReadTimeout("broker timed out")
            raise requests.exceptions.SSLError("certificate error")
        return object()

    monkeypatch.setattr(requests.Session, "request", request)

    class Broker:
        def __init__(self):
            self.session = FyersTimeoutSession()

        def fno_historical_data(self, data):
            try:
                self.session.get("https://example.invalid/history")
            except requests.RequestException:
                return {"s": "error", "code": -99, "message": "Bad request"}
            return {"s": "ok", "candles": [1]}

    broker = Broker()
    shared = SharedFyersClient(broker, SharedCallRateLimiter(tmp_path, clock.read, clock.sleep))
    admissions = []
    reported = SimpleNamespace(fno_historical_data=lambda data: shared.call_with_callback(
        "fno_historical_data", data, lambda: admissions.append(True),
    ))
    config = HistoryOptionDataConfig(
        symbols=("NIFTY",), max_calls_per_second=None, max_calls_per_minute=None, call_interval_seconds=0,
    )
    try:
        result = RateLimitedFyersClient(reported, config, sleep=clock.sleep).fno_historical_data({"symbol": "TEST"})
    finally:
        broker.session.close()

    assert result["s"] == expected_status
    assert len(calls) == expected_attempts
    assert len(admissions) == expected_attempts
    assert clock.now == {1: 0, 2: 1, 3: 3}[expected_attempts]
    if failure == "timeout" and expected_status == "error":
        assert "timeout" in result["message"].lower()
    with sqlite3.connect(tmp_path / "fyers-calls.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM calls").fetchone()[0] == expected_attempts


def test_sdk_timeout_classification_is_isolated_across_concurrent_calls(tmp_path, monkeypatch):
    import requests
    from brokers.fyers_rate_limit import FyersTimeoutSession

    settings(tmp_path, max_calls_per_second=100, max_calls_per_minute=100)
    barrier = threading.Barrier(2)

    def request(session, method, url, **kwargs):
        barrier.wait(timeout=5)
        if url.endswith("/timeout"):
            raise requests.ReadTimeout("broker timed out")
        raise requests.exceptions.SSLError("certificate error")

    monkeypatch.setattr(requests.Session, "request", request)

    class Broker:
        def __init__(self):
            self.session = FyersTimeoutSession()

        def fno_historical_data(self, data):
            try:
                self.session.get("https://example.invalid/" + data["kind"])
            except requests.RequestException:
                return {"s": "error", "code": -99, "message": "Bad request"}

    broker = Broker()
    shared = SharedFyersClient(broker, SharedCallRateLimiter(tmp_path))
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            timeout = pool.submit(shared.fno_historical_data, {"kind": "timeout"})
            ssl = pool.submit(shared.fno_historical_data, {"kind": "ssl"})
            timeout_result, ssl_result = timeout.result(timeout=10), ssl.result(timeout=10)
    finally:
        broker.session.close()

    assert timeout_result["_request_timeout"] is True
    assert "timeout" in timeout_result["message"].lower()
    assert ssl_result == {"s": "error", "code": -99, "message": "Bad request"}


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
        "parallel_calls": 4, "max_calls_per_second": 10, "max_calls_per_minute": 500, "max_in_flight": 20,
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


def test_cli_uses_download_config_unless_options_override_it(monkeypatch):
    from local_runner import run_local

    defaults = run_local.load_download_settings()
    monkeypatch.setattr(run_local, "load_download_settings",
                        lambda: {**defaults, "years": 7, "contract_history_days": 45, "fetch_underlying": False})
    args = SimpleNamespace(config=None, symbols=["NIFTY"], years=None, latest_expiries=None, from_month=None,
                           to_month=None, batch_size=None, parallel_calls=None, skip_underlying=False)
    config = run_local.build_option_data_config(args)
    assert (config.years, config.contract_history_days, config.fetch_underlying) == (7, 45, False)
    args.years = 2
    assert run_local.build_option_data_config(args).years == 2


def test_cli_date_range_config_ignores_only_inherited_expiry_filters(monkeypatch, tmp_path):
    from local_runner import run_local

    defaults = run_local.load_download_settings()
    monkeypatch.setattr(run_local, "load_download_settings", lambda: {
        **defaults, "latest_expiries": 2, "from_month": "2025-01", "to_month": "2025-12",
        "contract_history_days": 45,
    })
    monkeypatch.setattr(run_local, "_init_local_env", lambda: None)
    monkeypatch.setenv("TEST_MODE", "true")
    path = tmp_path / "date-range.json"
    path.write_text(json.dumps({"symbols": ["NIFTY"], "trading_from": "2026-12-01",
                                "trading_to": "2026-12-02"}), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["run_local.py", "option-chain-data", "--config", str(path)])
    received = []
    monkeypatch.setattr(run_local, "download_option_chain_data", lambda config: received.append(config) or True)

    assert run_local.main() == 0
    config = received[0]
    assert config.trading_range == ("2026-12-01", "2026-12-02")
    assert (config.latest_expiries, config.from_month, config.to_month) == (None, None, None)
    assert config.contract_history_days == 45

    path.write_text(json.dumps({"symbols": ["NIFTY"]}), encoding="utf-8")
    assert run_local.main() == 0
    config = received[1]
    assert (config.latest_expiries, config.from_month, config.to_month) == (2, "2025-01", "2025-12")


@pytest.mark.parametrize(("extra", "message"), [
    ({"latest_expiries": 1}, "cannot be combined"),
    ({"from_month": "2026-01"}, "cannot be combined"),
    ({"to_month": "2026-12"}, "cannot be combined"),
    ({"trading_to": None}, "must be provided together"),
    ({"trading_from": None}, "must be provided together"),
])
def test_cli_date_range_config_rejects_explicit_conflicts_and_incomplete_ranges(monkeypatch, tmp_path, extra, message):
    from local_runner import run_local

    defaults = run_local.load_download_settings()
    monkeypatch.setattr(run_local, "load_download_settings", lambda: {
        **defaults, "latest_expiries": 2, "from_month": "2025-01", "to_month": "2025-12",
    })
    path = tmp_path / "date-range.json"
    path.write_text(json.dumps({"trading_from": "2026-12-01", "trading_to": "2026-12-02", **extra}),
                    encoding="utf-8")
    with pytest.raises(ValueError, match=message):
        run_local.build_option_data_config(SimpleNamespace(config=str(path)))
