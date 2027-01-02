"""Coordinate Fyers calls from cooperating processes on the local machine."""

import errno
import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from functools import wraps
from pathlib import Path

import requests

from utils.download_config import RATE_SETTINGS, load_download_settings
from utils.sqlite_schema import ensure_column

_local = threading.local()


def request_diagnostics() -> dict:
    return getattr(_local, "request_diagnostics", {})


def rate_limit_directory() -> Path:
    root = Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" and "LOCALAPPDATA" in os.environ else Path.home() / ".cache"
    return root / "azure-market-data-fetcher"


def load_settings(directory: Path | None = None) -> dict[str, int]:
    defaults = load_download_settings()
    settings = {name: defaults[name] for name in RATE_SETTINGS}
    path = directory / "download-config.json" if directory is not None else None
    if path is not None and path.exists():
        values = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(values, dict):
            raise ValueError(f"{path} must contain a JSON object")
        unknown = values.keys() - settings.keys()
        if unknown:
            raise ValueError(f"Unknown Fyers rate settings: {', '.join(sorted(unknown))}")
        settings.update(values)
    for name, value in settings.items():
        if type(value) is not int or value < 1:
            raise ValueError(f"{name} must be a positive integer")
    return settings


@contextmanager
def cancellation_check(check):
    previous = getattr(_local, "check", None)
    _local.check = check
    try:
        yield
    finally:
        _local.check = previous


def _check():
    check = getattr(_local, "check", None)
    if check is not None:
        check()


class _LeaseBusy(Exception):
    pass


class _CallLease:
    def __init__(self, path: Path):
        self.path = path
        self.file = path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                self.file.seek(0, os.SEEK_END)
                if self.file.tell() == 0:
                    self.file.write(b"\0")
                    self.file.flush()
                self.file.seek(0)
                try:
                    msvcrt.locking(self.file.fileno(), msvcrt.LK_NBLCK, 1)
                except OSError as error:
                    if error.errno in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                        raise _LeaseBusy() from error
                    raise
            else:
                import fcntl

                try:
                    fcntl.flock(self.file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                except OSError as error:
                    if error.errno in (errno.EACCES, errno.EAGAIN):
                        raise _LeaseBusy() from error
                    raise
        except BaseException:
            self.file.close()
            raise

    def close(self):
        self.file.close()


class SharedCallRateLimiter:
    BUSY_WAIT = 0.25  # seconds to back off when another process holds the database

    def __init__(self, directory: Path | None = None, clock=time.monotonic, sleep=time.sleep):
        self._directory = directory or rate_limit_directory()
        self._settings_directory = directory
        self._clock = clock
        self._sleep = sleep

    @contextmanager
    def slot(self, before_call=None):
        self._directory.mkdir(parents=True, exist_ok=True)
        path = self._directory / "fyers-calls.sqlite3"
        started = self._clock()
        while True:
            _check()
            wait, lease = self._try_reserve(path)
            if lease is not None:
                break
            self._sleep(min(wait, self.BUSY_WAIT))
        previous = request_diagnostics()
        try:
            _check()
            if before_call is not None:
                before_call()
            self._start(path, lease)
            _local.request_diagnostics = {
                "request_id": lease.path.name,
                "admission_ms": max(0, int((self._clock() - started) * 1000)),
            }
            yield
        finally:
            _local.request_diagnostics = previous
            self._finish(path, lease)

    def acquire(self, before_call=None) -> None:
        with self.slot(before_call):
            pass

    def _try_reserve(self, path: Path):
        db = sqlite3.connect(path, timeout=self.BUSY_WAIT)
        lease = None
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS calls (at REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS in_flight (id TEXT PRIMARY KEY, started INTEGER NOT NULL DEFAULT 0)")
            ensure_column(db, "in_flight", "started", "INTEGER NOT NULL DEFAULT 0")
            self._recover(db)
            now = self._clock()
            db.execute("UPDATE calls SET at = ? WHERE at > ?", (now, now))
            db.execute("DELETE FROM calls WHERE at <= ?", (now - 60,))
            calls = [row[0] for row in db.execute("SELECT at FROM calls ORDER BY at")]
            active = db.execute("SELECT COUNT(*) FROM in_flight").fetchone()[0]
            pending = db.execute("SELECT COUNT(*) FROM in_flight WHERE started=0").fetchone()[0]
            wait = self._wait_needed(calls, now, load_settings(self._settings_directory), active, pending)
            if wait <= 0:
                _check()
                lease_dir = self._directory / "fyers-in-flight"
                lease_dir.mkdir(exist_ok=True)
                lease = _CallLease(lease_dir / uuid.uuid4().hex)
                db.execute("INSERT INTO in_flight (id) VALUES (?)", (lease.path.name,))
            db.commit()
            return wait, lease
        except sqlite3.OperationalError as error:
            if lease is not None or error.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            return self.BUSY_WAIT, None
        finally:
            if lease is not None and db.in_transaction:
                lease.close()
                lease.path.unlink(missing_ok=True)
            db.close()

    def _recover(self, db):
        # A released process lock means an interrupted call must be counted from now.
        for (identity,) in db.execute("SELECT id FROM in_flight").fetchall():
            path = self._directory / "fyers-in-flight" / identity
            try:
                lease = _CallLease(path)
            except _LeaseBusy:
                continue
            try:
                db.execute("DELETE FROM in_flight WHERE id=?", (identity,))
                db.execute("INSERT INTO calls (at) VALUES (?)", (self._clock(),))
            finally:
                lease.close()
            path.unlink(missing_ok=True)

    def _transact(self, path, apply) -> None:
        """Run apply(db) inside a committed BEGIN IMMEDIATE transaction, retrying while the database is busy."""
        while True:
            db = sqlite3.connect(path, timeout=self.BUSY_WAIT)
            try:
                db.execute("BEGIN IMMEDIATE")
                apply(db)
                db.commit()
                return
            except sqlite3.OperationalError as error:
                if error.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
            finally:
                db.close()
            self._sleep(self.BUSY_WAIT)

    def _start(self, path, lease):
        def apply(db):
            db.execute("INSERT INTO calls (at) VALUES (?)", (self._clock(),))
            db.execute("UPDATE in_flight SET started=1 WHERE id=?", (lease.path.name,))
        self._transact(path, apply)

    def _finish(self, path, lease):
        try:
            self._transact(path, lambda db: db.execute("DELETE FROM in_flight WHERE id=?", (lease.path.name,)))
        finally:
            lease.close()
        lease.path.unlink(missing_ok=True)

    @staticmethod
    def _wait_needed(calls: list[float], now: float, settings: dict[str, int], active: int = 0,
                     pending: int = 0) -> float:
        if active >= settings["max_in_flight"]:
            return SharedCallRateLimiter.BUSY_WAIT
        wait = 0.0
        for window, limit in ((1.0, settings["max_calls_per_second"]), (60.0, settings["max_calls_per_minute"])):
            remaining = limit - pending
            if remaining <= 0:
                return SharedCallRateLimiter.BUSY_WAIT
            recent = [at for at in calls if at > now - window]
            if len(recent) >= remaining:
                wait = max(wait, recent[-remaining] + window - now)
        return wait


class SharedFyersClient:
    def __init__(self, client, limiter: SharedCallRateLimiter | None = None):
        self._client = client
        self._limiter = limiter or SharedCallRateLimiter()

    def call_with_callback(self, name, data, before_call):
        return self._invoke(getattr(self._client, name), (data,), {}, before_call,
                            capture_timeout=name == "fno_historical_data")

    def _invoke(self, method, args, kwargs, before_call=None, *, capture_timeout=False):
        with self._limiter.slot(before_call=before_call):
            if not capture_timeout:
                return method(*args, **kwargs)
            # The SDK hides request timeouts behind a generic error.
            previous = getattr(_local, "request_timeout", None)
            _local.request_timeout = None
            try:
                response = method(*args, **kwargs)
                timeout = _local.request_timeout
            finally:
                _local.request_timeout = previous
            if timeout and isinstance(response, dict) and response.get("s") == "error":
                return {**response, "message": f"Fyers request timeout ({timeout})", "_request_timeout": True}
            return response

    def __getattr__(self, name):
        attribute = getattr(self._client, name)
        if not callable(attribute) or name.startswith("_"):
            return attribute

        @wraps(attribute)
        def limited(*args, **kwargs):
            return self._invoke(attribute, args, kwargs, capture_timeout=name == "fno_historical_data")

        return limited


class FyersTimeoutSession(requests.Session):
    def request(self, method, url, **kwargs):
        if kwargs.get("timeout") is None:
            settings = load_download_settings()
            kwargs["timeout"] = (settings["connect_timeout_seconds"], settings["read_timeout_seconds"])
        try:
            return super().request(method, url, **kwargs)
        except requests.Timeout as error:
            _local.request_timeout = type(error).__name__
            raise


class SharedFyersSession(FyersTimeoutSession):
    def __init__(self):
        super().__init__()
        self._limiter = SharedCallRateLimiter()

    def request(self, method, url, **kwargs):
        with self._limiter.slot():
            return super().request(method, url, **kwargs)
