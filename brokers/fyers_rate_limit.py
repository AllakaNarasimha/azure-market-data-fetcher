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


DEFAULTS = {"max_calls_per_second": 5, "max_calls_per_minute": 200, "parallel_calls": 1}
FYERS_TIMEOUT = (10, 120)
_local = threading.local()


def rate_limit_directory() -> Path:
    root = Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" and "LOCALAPPDATA" in os.environ else Path.home() / ".cache"
    return root / "azure-market-data-fetcher"


def load_settings(directory: Path | None = None) -> dict[str, int]:
    path = (directory or rate_limit_directory()) / "fyers-rate-limits.json"
    if not path.exists():
        return DEFAULTS.copy()
    values = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(values, dict):
        raise ValueError(f"{path} must contain a JSON object")
    unknown = values.keys() - DEFAULTS.keys()
    if unknown:
        raise ValueError(f"Unknown Fyers rate settings: {', '.join(sorted(unknown))}")
    settings = {**DEFAULTS, **values}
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
        self._clock = clock
        self._sleep = sleep

    @contextmanager
    def slot(self, before_call=None):
        self._directory.mkdir(parents=True, exist_ok=True)
        path = self._directory / "fyers-calls.sqlite3"
        while True:
            _check()
            wait, lease = self._try_reserve(path)
            if lease is not None:
                break
            self._sleep(min(wait, self.BUSY_WAIT))
        attempted = False
        try:
            _check()
            if before_call is not None:
                before_call()
            attempted = True
            yield
        finally:
            self._finish(path, lease, attempted)

    def acquire(self, before_call=None) -> None:
        with self.slot(before_call):
            pass

    def _try_reserve(self, path: Path):
        db = sqlite3.connect(path, timeout=self.BUSY_WAIT)
        lease = None
        try:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS calls (at REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS in_flight (id TEXT PRIMARY KEY)")
            self._recover(db)
            now = self._clock()
            db.execute("UPDATE calls SET at = ? WHERE at > ?", (now, now))
            db.execute("DELETE FROM calls WHERE at <= ?", (now - 60,))
            calls = [row[0] for row in db.execute("SELECT at FROM calls ORDER BY at")]
            active = db.execute("SELECT COUNT(*) FROM in_flight").fetchone()[0]
            wait = self._wait_needed(calls, now, load_settings(self._directory), active)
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

    def _finish(self, path, lease, attempted):
        try:
            while True:
                db = sqlite3.connect(path, timeout=self.BUSY_WAIT)
                try:
                    db.execute("BEGIN IMMEDIATE")
                    db.execute("DELETE FROM in_flight WHERE id=?", (lease.path.name,))
                    if attempted:
                        db.execute("INSERT INTO calls (at) VALUES (?)", (self._clock(),))
                    db.commit()
                    break
                except sqlite3.OperationalError as error:
                    if error.sqlite_errorcode not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                        raise
                finally:
                    db.close()
                self._sleep(self.BUSY_WAIT)
        finally:
            lease.close()
        lease.path.unlink(missing_ok=True)

    @staticmethod
    def _wait_needed(calls: list[float], now: float, settings: dict[str, int], active: int = 0) -> float:
        wait = 0.0
        for window, limit in ((1.0, settings["max_calls_per_second"]), (60.0, settings["max_calls_per_minute"])):
            # Keep each active call counted until its completion time is recorded.
            remaining = limit - active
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
        return self._invoke(getattr(self._client, name), (data,), {}, before_call)

    def _invoke(self, method, args, kwargs, before_call=None):
        with self._limiter.slot(before_call=before_call):
            return method(*args, **kwargs)

    def __getattr__(self, name):
        attribute = getattr(self._client, name)
        if not callable(attribute) or name.startswith("_"):
            return attribute

        @wraps(attribute)
        def limited(*args, **kwargs):
            return self._invoke(attribute, args, kwargs)

        return limited


class FyersTimeoutSession(requests.Session):
    def request(self, method, url, **kwargs):
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = FYERS_TIMEOUT
        return super().request(method, url, **kwargs)


class SharedFyersSession(FyersTimeoutSession):
    def __init__(self):
        super().__init__()
        self._limiter = SharedCallRateLimiter()

    def request(self, method, url, **kwargs):
        with self._limiter.slot():
            return super().request(method, url, **kwargs)
