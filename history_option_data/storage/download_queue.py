"""Persistent, single-worker queue for local option-data downloads."""
import hashlib
import logging
import os
import re
import sqlite3
import tempfile
import threading
from contextlib import ExitStack
from datetime import date
from pathlib import Path
from typing import Callable

log = logging.getLogger(__name__)


class DownloadInterrupted(BaseException):
    pass


# States a job passes through before it finishes as 'completed', 'failed' or 'terminated'.
_ACTIVE_STATES = ("queued", "running", "pause_requested", "paused", "terminate_requested")


def validate_request(symbol: str, start: str, end: str, *, historical_only: bool = True) -> tuple[str, str, str]:
    if not isinstance(symbol, str):
        raise ValueError("Invalid symbol")
    symbol = symbol.strip().upper()
    if not re.fullmatch(r"[A-Z0-9][A-Z0-9:._-]{0,79}", symbol):
        raise ValueError("Invalid symbol")
    try:
        first, last = date.fromisoformat(start), date.fromisoformat(end)
    except (TypeError, ValueError):
        raise ValueError("Dates must use YYYY-MM-DD") from None
    if first.isoformat() != start or last.isoformat() != end or first > last:
        raise ValueError("Enter a valid inclusive date range in YYYY-MM-DD format")
    if (last - first).days >= 3660:
        raise ValueError("Date ranges are limited to 3660 days")
    if historical_only and last >= date.today():
        raise ValueError("The end date must be before today")
    return symbol, start, end


class _StoreLock:
    def __init__(self, path: Path, directory: Path):
        path.parent.mkdir(parents=True, exist_ok=True)
        self._file = path.open("a+b")
        try:
            if os.name == "nt":
                import msvcrt

                self._file.seek(0)
                self._file.write(b"\0")
                self._file.flush()
                self._file.seek(0)
                msvcrt.locking(self._file.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(self._file.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self._file.close()
            raise RuntimeError(f"Another download worker owns store {directory}") from None

    def close(self) -> None:
        self._file.close()


def acquire_download_locks(*directories) -> ExitStack:
    locks = ExitStack()
    try:
        local_root = Path(os.environ["LOCALAPPDATA"]) if os.name == "nt" else Path(tempfile.gettempdir())
        lock_root = local_root / "azure-market-data-fetcher" / "download-locks"
        resolved = {os.path.normcase(str(Path(path).resolve())) for path in directories}
        for identity in sorted(resolved):
            directory = Path(identity)
            directory.mkdir(parents=True, exist_ok=True)
            digest = hashlib.sha256(identity.encode("utf-8")).hexdigest()
            lock = _StoreLock(lock_root / f"{digest}.lock", directory)
            locks.callback(lock.close)
    except BaseException:
        locks.close()
        raise
    return locks


class DownloadQueue:
    def __init__(self, store_dir, underlying_dir, runner: Callable, *, start_worker: bool = True):
        self.store = Path(store_dir).resolve()
        self.underlying = Path(underlying_dir).resolve()
        self._locks = acquire_download_locks(self.store, self.underlying)
        self._guard = threading.RLock()
        self._progress: dict[int, dict] = {}
        self._wake = threading.Event()
        self._shutdown = threading.Event()
        self._runner = runner
        self._thread: threading.Thread | None = None
        self._fatal = False
        try:
            self._db = sqlite3.connect(self.store / ".download_queue.sqlite3", check_same_thread=False)
            self._db.row_factory = sqlite3.Row
            with self._db:
                self._db.execute("""CREATE TABLE IF NOT EXISTS jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, symbol TEXT NOT NULL, start TEXT NOT NULL, end TEXT NOT NULL,
                    underlying TEXT NOT NULL,
                    state TEXT NOT NULL, phase TEXT NOT NULL DEFAULT '', calls INTEGER NOT NULL DEFAULT 0,
                    error TEXT NOT NULL DEFAULT '', created TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )""")
                if "retry_missing_greeks" not in {row["name"] for row in self._db.execute("PRAGMA table_info(jobs)")}:
                    self._db.execute("ALTER TABLE jobs ADD COLUMN retry_missing_greeks INTEGER NOT NULL DEFAULT 0")
                if "force_retry_missing_greeks" not in {row["name"] for row in self._db.execute("PRAGMA table_info(jobs)")}:
                    self._db.execute("ALTER TABLE jobs ADD COLUMN force_retry_missing_greeks INTEGER NOT NULL DEFAULT 0")
                self._db.execute("""CREATE TABLE IF NOT EXISTS job_expiries (
                    job_id INTEGER NOT NULL, expiry TEXT NOT NULL, state TEXT NOT NULL,
                    processed INTEGER, total INTEGER, failed INTEGER,
                    PRIMARY KEY (job_id, expiry)
                )""")
                self._db.execute("""CREATE TABLE IF NOT EXISTS job_daily_calls (
                    job_id INTEGER NOT NULL, day TEXT NOT NULL, calls INTEGER NOT NULL,
                    PRIMARY KEY (job_id, day)
                )""")
                mismatch = self._db.execute(
                    f"""SELECT 1 FROM jobs WHERE underlying != ?
                       AND state IN ({",".join("?" * len(_ACTIVE_STATES))}) LIMIT 1""",
                    (str(self.underlying), *_ACTIVE_STATES),
                ).fetchone()
                if mismatch:
                    raise RuntimeError("Unfinished downloads use a different underlying directory")
                self._db.execute("UPDATE jobs SET state='queued', phase='Waiting after restart' WHERE state='running'")
                self._db.execute("UPDATE jobs SET state='paused', phase='Paused' WHERE state='pause_requested'")
                self._db.execute("UPDATE jobs SET state='terminated', phase='Terminated' WHERE state='terminate_requested'")
                self._db.execute("UPDATE job_expiries SET state='pending' WHERE state='running'")
            if start_worker:
                self._thread = threading.Thread(target=self._worker_entry, name="option-download", daemon=True)
                self._thread.start()
                self._wake.set()
        except BaseException:
            if hasattr(self, "_db"):
                self._db.close()
            self._locks.close()
            raise

    def jobs(self) -> list[dict]:
        with self._guard:
            self._ensure_healthy()
            by_job: dict[int, list[dict]] = {}
            for row in self._db.execute("SELECT * FROM job_expiries ORDER BY expiry"):
                item = dict(row)
                by_job.setdefault(item.pop("job_id"), []).append(item)
            daily_by_job: dict[int, list[dict]] = {}
            for row in self._db.execute("SELECT job_id, day, calls FROM job_daily_calls ORDER BY day"):
                item = dict(row)
                daily_by_job.setdefault(item.pop("job_id"), []).append(item)
            jobs = []
            for row in self._db.execute("SELECT * FROM jobs ORDER BY id DESC"):
                daily_calls = daily_by_job.get(row["id"], [])
                unknown_calls = row["calls"] - sum(item["calls"] for item in daily_calls)
                if unknown_calls < 0:
                    raise RuntimeError(f"Daily call counts exceed the total for job {row['id']}")
                jobs.append({**dict(row), "progress": self._progress.get(row["id"]),
                             "expiries": by_job.get(row["id"], []), "daily_calls": daily_calls,
                             "unknown_date_calls": unknown_calls})
            return jobs

    def enqueue(self, symbol: str, start: str, end: str, retry_missing_greeks: bool = False,
                force_retry_missing_greeks: bool = False) -> dict:
        symbol, start, end = validate_request(symbol, start, end)
        if not isinstance(retry_missing_greeks, bool) or not isinstance(force_retry_missing_greeks, bool):
            raise ValueError("Greek retry options must be booleans")
        if force_retry_missing_greeks and not retry_missing_greeks:
            raise ValueError("Force retry requires retry_missing_greeks")
        with self._guard, self._db:
            self._ensure_healthy()
            # A doubled POST (double-click, client retry) must not enqueue the same download twice;
            # return the job already in flight instead of starting a redundant duplicate.
            duplicate = self._db.execute(
                f"""SELECT * FROM jobs WHERE symbol=? AND start=? AND end=?
                   AND retry_missing_greeks=? AND force_retry_missing_greeks=?
                   AND state IN ({",".join("?" * len(_ACTIVE_STATES))}) ORDER BY id DESC LIMIT 1""",
                (symbol, start, end, retry_missing_greeks, force_retry_missing_greeks, *_ACTIVE_STATES),
            ).fetchone()
            if duplicate is not None:
                return dict(duplicate)
            cursor = self._db.execute(
                """INSERT INTO jobs (symbol,start,end,underlying,state,phase,retry_missing_greeks,force_retry_missing_greeks)
                   VALUES (?,?,?,?,'queued','Waiting',?,?)""",
                (symbol, start, end, str(self.underlying), retry_missing_greeks, force_retry_missing_greeks),
            )
            job = dict(self._db.execute("SELECT * FROM jobs WHERE id=?", (cursor.lastrowid,)).fetchone())
        self._wake.set()
        return job

    def control(self, job_id: int, action: str) -> dict:
        transitions = {
            "pause": {"queued": ("paused", "Paused"), "running": ("pause_requested", "Pausing")},
            "resume": {"paused": ("queued", "Waiting")},
            "terminate": {
                "queued": ("terminated", "Terminated"), "paused": ("terminated", "Terminated"),
                "running": ("terminate_requested", "Terminating"), "pause_requested": ("terminate_requested", "Terminating"),
            },
        }
        with self._guard, self._db:
            self._ensure_healthy()
            row = self._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if row is None:
                raise ValueError("Unknown job")
            transition = transitions.get(action, {}).get(row["state"])
            if transition is None:
                raise ValueError(f"Cannot {action} a {row['state']} job")
            self._db.execute("UPDATE jobs SET state=?, phase=? WHERE id=?", (*transition, job_id))
            result = dict(self._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
        self._wake.set()
        return result

    def _check(self, job_id: int) -> None:
        with self._guard:
            state = self._db.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()["state"]
        if self._shutdown.is_set() or state != "running":
            raise DownloadInterrupted()

    def _report(self, job_id: int, phase: str, calls: int, progress: dict | None = None,
                call_date: str | None = None) -> None:
        with self._guard, self._db:
            row = self._db.execute("SELECT phase, state, calls FROM jobs WHERE id=?", (job_id,)).fetchone()
            if call_date is not None:
                if self._shutdown.is_set() or row["state"] in ("pause_requested", "terminate_requested"):
                    raise DownloadInterrupted()
                try:
                    valid_date = date.fromisoformat(call_date).isoformat() == call_date
                except (TypeError, ValueError):
                    valid_date = False
                if not valid_date or calls != row["calls"] + 1:
                    raise ValueError("Invalid daily broker-call report")
                if row["state"] not in ("running", "pause_requested", "terminate_requested"):
                    raise RuntimeError("Cannot record a broker call for an inactive job")
                self._db.execute("""INSERT INTO job_daily_calls (job_id, day, calls) VALUES (?,?,1)
                    ON CONFLICT(job_id,day) DO UPDATE SET calls=calls+1""", (job_id, call_date))
                self._db.execute("UPDATE jobs SET calls=? WHERE id=?", (calls, job_id))
            if row["state"] != "running":
                return
            if row["phase"] != phase:
                self._progress.pop(job_id, None)
            if progress is not None and "expiries" in progress:
                self._db.execute("DELETE FROM job_expiries WHERE job_id=?", (job_id,))
                self._db.executemany(
                    "INSERT INTO job_expiries (job_id,expiry,state,processed,total,failed) VALUES (?,?,?,?,?,?)",
                    [(job_id, item["expiry"], item["state"], item.get("processed"), item.get("total"), item.get("failed"))
                     for item in progress["expiries"]],
                )
            elif progress is not None:
                self._progress[job_id] = progress
                status = ("failed" if progress["failed"] else "processed") if progress["processed"] == progress["total"] else "running"
                self._db.execute("""INSERT INTO job_expiries (job_id,expiry,state,processed,total,failed)
                    VALUES (?,?,?,?,?,?) ON CONFLICT(job_id,expiry) DO UPDATE SET
                    state=excluded.state, processed=excluded.processed, total=excluded.total, failed=excluded.failed""",
                    (job_id, progress["expiry"], status, progress["processed"], progress["total"], progress["failed"]))
            self._db.execute("UPDATE jobs SET phase=?, calls=? WHERE id=?", (phase, calls, job_id))

    def _ensure_healthy(self) -> None:
        if self._fatal:
            raise RuntimeError("The download worker stopped unexpectedly; see server log")

    def _worker_entry(self) -> None:
        try:
            self._work()
        except BaseException:
            log.exception("The download worker stopped unexpectedly")
            with self._guard:
                self._fatal = True

    def _work(self) -> None:
        while not self._shutdown.is_set():
            with self._guard, self._db:
                row = self._db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY id LIMIT 1").fetchone()
                if row is not None:
                    self._db.execute("UPDATE jobs SET state='running', phase='Starting', error='' WHERE id=?", (row["id"],))
            if row is None:
                self._wake.wait(timeout=1)
                self._wake.clear()
                continue
            job = dict(row)
            job_id = job["id"]
            error = ""
            try:
                self._runner(job, self.store, self.underlying,
                             lambda: self._check(job_id),
                             lambda phase, calls, progress=None, call_date=None:
                             self._report(job_id, phase, calls, progress, call_date))
                outcome = "completed"
            except DownloadInterrupted:
                outcome = "interrupted"
            except Exception:
                log.exception("Option download job %s failed", job_id)
                outcome = "failed"
                error = "Download failed; see server log"
            with self._guard, self._db:
                state = self._db.execute("SELECT state FROM jobs WHERE id=?", (job_id,)).fetchone()["state"]
                if state == "pause_requested":
                    outcome = "paused"
                elif state == "terminate_requested":
                    outcome = "terminated"
                elif outcome == "interrupted":
                    outcome = "queued"
                self._db.execute("UPDATE jobs SET state=?, phase=?, error=? WHERE id=?",
                                 (outcome, outcome.capitalize(), error, job_id))
                self._db.execute("UPDATE job_expiries SET state=? WHERE job_id=? AND state='running'",
                                 ("paused" if outcome == "paused" else "interrupted", job_id))
                self._progress.pop(job_id, None)

    def close(self) -> None:
        self._shutdown.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join()
        with self._guard:
            self._db.close()
        self._locks.close()
