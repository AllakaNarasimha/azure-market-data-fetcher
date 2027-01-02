"""Persistent queue for local option-data downloads."""
import hashlib
import json
import logging
import os
import re
import sqlite3
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import date
from pathlib import Path
from typing import Callable

from history_option_data.storage.lot_size import index_spot_to_underlying, underlying_name
from history_option_data.storage.table_filters import selection_clauses
from history_option_data.symbols import to_fyers_symbol
from utils.download_config import load_download_settings
from utils.sqlite_schema import ensure_column

log = logging.getLogger(__name__)


class DownloadInterrupted(BaseException):
    pass


# States a job passes through before it finishes as 'completed', 'failed' or 'terminated'.
_ACTIVE_STATES = ("queued", "running", "pause_requested", "paused", "terminate_requested")
_EVENT_COLUMNS = {"event_time", "expiry", "contract", "action", "api", "range_from", "range_to",
                  "status", "code", "reason", "save_check"}
_RETRY_COLUMNS = {"expiry", "contract", "reason", "fields", "suspected", "examples", "reference", "state"}
_EVENT_RECORDS = """WITH records AS (
    SELECT e.id, e.job_id, e.expiry, e.contract, e.event_time, e.action, e.api,
           e.range_from, e.range_to, e.status, e.code, e.reason, e.save_check,
           COALESCE(d.fields, '') AS fields, COALESCE(d.suspected, 0) AS suspected,
           COALESCE(d.examples, '') AS examples, COALESCE(d.reference, '') AS reference
    FROM job_contract_events e LEFT JOIN job_retry_details d
      ON d.job_id=e.job_id AND d.expiry=e.expiry AND d.contract=e.contract
    UNION ALL
    SELECT -d.rowid, d.job_id, d.expiry, d.contract, '', 'not recorded', '', '', '',
           d.state, '', d.reason, 'not recorded', d.fields, d.suspected, d.examples, d.reference
    FROM job_retry_details d WHERE NOT EXISTS (
      SELECT 1 FROM job_contract_events e
      WHERE e.job_id=d.job_id AND e.expiry=d.expiry AND e.contract=d.contract)
) """


def _records_where(job_id: int, filters: dict, selected: dict, columns: set[str],
                   name: str, omit: str = "") -> tuple[str, list]:
    if job_id < 1 or any(key not in columns or not isinstance(value, str) or len(value) > 200
                         for key, value in filters.items()):
        raise ValueError(f"Invalid {name} filter")
    where, arguments = " WHERE job_id=?", [job_id]
    for key, value in filters.items():
        where += f" AND instr(lower({key}), lower(?)) > 0"
        arguments.append(value)
    clause, values = selection_clauses(selected, columns, name, omit)
    return where + clause, arguments + values


def _symbol_key(symbol: str) -> str:
    return underlying_name(to_fyers_symbol(index_spot_to_underlying(symbol)))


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
        self._max_running_jobs = load_download_settings()["max_running_jobs"]
        self.store = Path(store_dir).resolve()
        self.underlying = Path(underlying_dir).resolve()
        self._locks = acquire_download_locks(self.store, self.underlying)
        self._guard = threading.RLock()
        self._progress: dict[int, dict] = {}
        self._wake = threading.Event()
        self._shutdown = threading.Event()
        self._runner = runner
        self._thread: threading.Thread | None = None
        self._pool: ThreadPoolExecutor | None = None
        self._running_symbols: set[str] = set()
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
                ensure_column(self._db, "jobs", "retry_missing_greeks", "INTEGER NOT NULL DEFAULT 0")
                ensure_column(self._db, "jobs", "force_retry_missing_greeks", "INTEGER NOT NULL DEFAULT 0")
                ensure_column(self._db, "jobs", "retry_parent_id", "INTEGER")
                self._db.execute("""CREATE TABLE IF NOT EXISTS job_expiries (
                    job_id INTEGER NOT NULL, expiry TEXT NOT NULL, state TEXT NOT NULL,
                    processed INTEGER, total INTEGER, failed INTEGER,
                    PRIMARY KEY (job_id, expiry)
                )""")
                self._db.execute("""CREATE TABLE IF NOT EXISTS job_daily_calls (
                    job_id INTEGER NOT NULL, day TEXT NOT NULL, calls INTEGER NOT NULL,
                    PRIMARY KEY (job_id, day)
                )""")
                self._db.execute("""CREATE TABLE IF NOT EXISTS job_retry_details (
                    job_id INTEGER NOT NULL, expiry TEXT NOT NULL, contract TEXT NOT NULL,
                    reason TEXT NOT NULL, fields TEXT NOT NULL, suspected INTEGER NOT NULL,
                    examples TEXT NOT NULL, reference TEXT NOT NULL, state TEXT NOT NULL,
                    PRIMARY KEY (job_id, expiry, contract)
                )""")
                self._db.execute("""CREATE TABLE IF NOT EXISTS job_retry_targets (
                    job_id INTEGER NOT NULL, expiry TEXT NOT NULL, contract TEXT NOT NULL,
                    state TEXT NOT NULL DEFAULT 'pending',
                    PRIMARY KEY (job_id, expiry, contract)
                )""")
                self._db.execute("""CREATE TABLE IF NOT EXISTS job_contract_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT, job_id INTEGER NOT NULL, expiry TEXT NOT NULL,
                    contract TEXT NOT NULL, event_time TEXT NOT NULL, action TEXT NOT NULL, api TEXT NOT NULL,
                    range_from TEXT NOT NULL, range_to TEXT NOT NULL, status TEXT NOT NULL, code TEXT NOT NULL,
                    reason TEXT NOT NULL
                )""")
                ensure_column(self._db, "job_contract_events", "save_check", "TEXT NOT NULL DEFAULT 'not recorded'")
                self._db.execute("""CREATE INDEX IF NOT EXISTS job_contract_events_job
                    ON job_contract_events (job_id, id)""")
                self._db.execute("""CREATE INDEX IF NOT EXISTS job_contract_events_contract
                    ON job_contract_events (job_id, expiry, contract)""")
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
                self._db.execute("UPDATE job_retry_details SET state='interrupted' WHERE state='pending'")
                self._db.execute("""UPDATE job_contract_events SET status='interrupted', save_check='not checked'
                    WHERE status='in progress'""")
                self._db.execute("UPDATE job_contract_events SET save_check='interrupted' WHERE save_check='pending'")
            if start_worker:
                self._pool = ThreadPoolExecutor(max_workers=self._max_running_jobs, thread_name_prefix="option-job")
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
            call_events = {row["job_id"]: row for row in self._db.execute(
                """SELECT job_id, COUNT(*) AS recorded,
                    SUM(CASE WHEN status='failed' THEN 1 ELSE 0 END) AS failed,
                    SUM(CASE WHEN status='failed' AND contract!='' THEN 1 ELSE 0 END) AS contract_failed,
                    SUM(CASE WHEN status IN ('interrupted', 'in progress') THEN 1 ELSE 0 END) AS unknown
                   FROM job_contract_events WHERE action='call' GROUP BY job_id""")}
            jobs = []
            for row in self._db.execute("SELECT * FROM jobs ORDER BY id DESC"):
                daily_calls = daily_by_job.get(row["id"], [])
                unknown_calls = row["calls"] - sum(item["calls"] for item in daily_calls)
                if unknown_calls < 0:
                    raise RuntimeError(f"Daily call counts exceed the total for job {row['id']}")
                calls = call_events.get(row["id"])
                unrecorded_calls = row["calls"] - (calls["recorded"] if calls else 0)
                if unrecorded_calls < 0:
                    raise RuntimeError(f"Recorded call events exceed the total for job {row['id']}")
                jobs.append({**dict(row), "progress": self._progress.get(row["id"]),
                             "expiries": by_job.get(row["id"], []), "daily_calls": daily_calls,
                             "unknown_date_calls": unknown_calls,
                             "failed_api_calls": calls["failed"] if calls else 0,
                             "failed_contract_calls": calls["contract_failed"] if calls else 0,
                             "unrecorded_option_calls": unrecorded_calls,
                             "unknown_option_outcomes": calls["unknown"] if calls else 0,
                             "unresolved_contracts": len(self._unresolved_targets(row))})
            return jobs

    def _unresolved_targets(self, job: sqlite3.Row) -> list[tuple[str, str]]:
        if job["retry_parent_id"] is not None:
            rows = self._db.execute(
                "SELECT expiry, contract FROM job_retry_targets WHERE job_id=? AND state!='resolved' ORDER BY expiry, contract",
                (job["id"],),
            )
        else:
            rows = self._db.execute("""SELECT d.expiry, d.contract FROM job_retry_details d
                WHERE d.job_id=? AND (d.state='failed' OR (d.state='interrupted' AND (
                    SELECT e.status FROM job_contract_events e
                    WHERE e.job_id=d.job_id AND e.expiry=d.expiry AND e.contract=d.contract AND e.action='call'
                    ORDER BY e.id DESC LIMIT 1)='failed')) AND NOT EXISTS (
                    SELECT 1 FROM jobs child JOIN job_retry_targets t ON t.job_id=child.id
                    WHERE child.retry_parent_id=d.job_id AND t.expiry=d.expiry AND t.contract=d.contract
                    AND t.state='resolved')
                ORDER BY d.expiry, d.contract""", (job["id"],))
        return [(row["expiry"], row["contract"]) for row in rows]

    def retry_details(self, job_id: int, offset: int = 0, limit: int = 100, *,
                      sort: str = "expiry", order: str = "asc", selected: dict | None = None,
                      distinct: str = "") -> dict:
        if offset < 0 or not 1 <= limit <= 100 or sort not in _RETRY_COLUMNS or order not in ("asc", "desc"):
            raise ValueError("Invalid retry details page or sorting")
        if distinct and distinct not in _RETRY_COLUMNS:
            raise ValueError("Invalid retry details column")
        where, arguments = _records_where(job_id, {}, selected if selected is not None else {},
                                          _RETRY_COLUMNS, "retry details", distinct)
        with self._guard:
            self._ensure_healthy()
            if self._db.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is None:
                raise ValueError("Unknown job")
            if distinct:
                values = self._db.execute(f"SELECT DISTINCT CAST({distinct} AS TEXT) FROM job_retry_details" +
                                          where + f" ORDER BY {distinct}", arguments).fetchall()
                return {"values": [row[0] for row in values]}
            total = self._db.execute("SELECT COUNT(*) FROM job_retry_details" + where, arguments).fetchone()[0]
            rows = self._db.execute("SELECT expiry,contract,reason,fields,suspected,examples,reference,state "
                                    "FROM job_retry_details" + where +
                                    f" ORDER BY {sort} {order}, expiry, contract LIMIT ? OFFSET ?",
                                    [*arguments, limit, offset]).fetchall()
            return {"total": total, "offset": offset, "rows": [dict(row) for row in rows]}

    def contract_events(self, job_id: int, offset: int = 0, limit: int = 100, *,
                        sort: str = "event_time", order: str = "desc", filters: dict | None = None,
                        selected: dict | None = None, distinct: str = "") -> dict:
        if offset < 0 or not 1 <= limit <= 100 or sort not in _EVENT_COLUMNS or order not in ("asc", "desc"):
            raise ValueError("Invalid contract event page or sorting")
        if distinct and distinct not in _EVENT_COLUMNS:
            raise ValueError("Invalid contract event column")
        where, arguments = _records_where(job_id, filters or {}, selected if selected is not None else {},
                                          _EVENT_COLUMNS, "contract event", distinct)
        with self._guard:
            self._ensure_healthy()
            if self._db.execute("SELECT 1 FROM jobs WHERE id=?", (job_id,)).fetchone() is None:
                raise ValueError("Unknown job")
            if distinct:
                values = self._db.execute(_EVENT_RECORDS + f"SELECT DISTINCT {distinct} FROM records" + where +
                                          f" ORDER BY {distinct}", arguments).fetchall()
                return {"values": [row[0] for row in values]}
            total = self._db.execute(_EVENT_RECORDS + "SELECT COUNT(*) FROM records" + where, arguments).fetchone()[0]
            rows = self._db.execute(
                _EVENT_RECORDS + "SELECT * FROM records" + where + f" ORDER BY {sort} {order}, id DESC LIMIT ? OFFSET ?",
                [*arguments, limit, offset],
            ).fetchall()
            return {"total": total, "rows": [dict(row) for row in rows]}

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
                   AND retry_parent_id IS NULL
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

    def retry_failed(self, job_id: int) -> dict:
        with self._guard, self._db:
            self._ensure_healthy()
            parent = self._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
            if parent is None:
                raise ValueError("Unknown job")
            if parent["state"] not in ("completed", "failed", "terminated"):
                raise ValueError("Only finished jobs can be retried")
            active = self._db.execute(f"""WITH RECURSIVE
                ancestors(id, parent) AS (
                    SELECT id, retry_parent_id FROM jobs WHERE id=?
                    UNION ALL SELECT jobs.id, jobs.retry_parent_id FROM jobs
                    JOIN ancestors ON jobs.id=ancestors.parent
                ), family(id) AS (
                    SELECT id FROM ancestors WHERE parent IS NULL
                    UNION ALL SELECT jobs.id FROM jobs JOIN family ON jobs.retry_parent_id=family.id
                )
                SELECT * FROM jobs WHERE id IN (SELECT id FROM family) AND id!=?
                    AND state IN ({','.join('?' * len(_ACTIVE_STATES))}) ORDER BY id DESC LIMIT 1""",
                (job_id, job_id, *_ACTIVE_STATES)).fetchone()
            if active is not None:
                if active["retry_parent_id"] == job_id:
                    return dict(active)
                raise ValueError(f"Retry job {active['id']} is already active for this job history")
            targets = self._unresolved_targets(parent)
            if not targets:
                raise ValueError("No unresolved failed contracts were recorded for this job")
            cursor = self._db.execute(
                """INSERT INTO jobs (symbol,start,end,underlying,state,phase,retry_missing_greeks,
                                     force_retry_missing_greeks,retry_parent_id)
                   VALUES (?,?,?,?,'queued','Waiting',?,?,?)""",
                (parent["symbol"], parent["start"], parent["end"], parent["underlying"],
                 parent["retry_missing_greeks"], parent["force_retry_missing_greeks"], job_id),
            )
            self._db.executemany("INSERT INTO job_retry_targets (job_id,expiry,contract) VALUES (?,?,?)",
                                 [(cursor.lastrowid, expiry, contract) for expiry, contract in targets])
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
                call_date: str | None = None) -> int | None:
        with self._guard, self._db:
            row = self._db.execute("SELECT phase, state, calls FROM jobs WHERE id=?", (job_id,)).fetchone()
            event_id = None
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
                if progress is not None and "contract_event_start" in progress:
                    event = progress["contract_event_start"]
                    event_id = self._db.execute("""INSERT INTO job_contract_events
                        (job_id, expiry, contract, event_time, action, api, range_from, range_to, status, code, reason, save_check)
                        VALUES (?, ?, ?, ?, 'call', ?, ?, ?, 'in progress', '', '', 'awaiting response')""",
                        (job_id, event["expiry"], event["contract"], event["event_time"], event["api"],
                         event["range_from"], event["range_to"])).lastrowid
            if progress is not None and "contract_event_finish" in progress:
                event = progress["contract_event_finish"]
                save_check = "pending" if event["status"] == "success" else (
                    "no candles" if event["status"] == "no data" else "not checked")
                cursor = self._db.execute("""UPDATE job_contract_events SET status=?, code=?, reason=?,
                    save_check=CASE WHEN contract='' THEN 'not applicable' ELSE ? END
                    WHERE id=? AND job_id=? AND status='in progress'""",
                    (event["status"], event["code"], event["reason"], save_check, event["id"], job_id))
                if cursor.rowcount != 1:
                    raise RuntimeError("Unknown or completed contract event")
                return
            if progress is not None and "contract_save_check" in progress:
                check = progress["contract_save_check"]
                result = f'{check["status"]}: {check["reason"]}' if check["reason"] else check["status"]
                self._db.execute("""UPDATE job_contract_events SET save_check=?
                    WHERE job_id=? AND expiry=? AND contract=? AND save_check='pending'""",
                    (result, job_id, check["expiry"], check["contract"]))
                return
            if row["state"] != "running":
                return event_id
            if row["phase"] != phase:
                self._progress.pop(job_id, None)
            if progress is not None and "expiries" in progress:
                self._db.execute("DELETE FROM job_expiries WHERE job_id=?", (job_id,))
                self._db.executemany(
                    "INSERT INTO job_expiries (job_id,expiry,state,processed,total,failed) VALUES (?,?,?,?,?,?)",
                    [(job_id, item["expiry"], item["state"], item.get("processed"), item.get("total"), item.get("failed"))
                     for item in progress["expiries"]],
                )
            elif progress is not None and "retry_details" in progress:
                self._db.executemany("""INSERT INTO job_retry_details
                    (job_id,expiry,contract,reason,fields,suspected,examples,reference,state)
                    VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(job_id,expiry,contract) DO UPDATE SET
                    reason=excluded.reason, fields=excluded.fields, suspected=excluded.suspected,
                    examples=excluded.examples, reference=excluded.reference, state=excluded.state""",
                    [(job_id, item["expiry"], item["contract"], item["reason"], item["fields"],
                      item["suspected"], item["examples"], item["reference"], item["state"])
                     for item in progress["retry_details"]])
                self._db.executemany("""INSERT INTO job_contract_events
                    (job_id, expiry, contract, event_time, action, api, range_from, range_to, status, code, reason, save_check)
                    VALUES (?, ?, ?, ?, 'skip', '', '', '', 'skipped', '', ?, 'not applicable')""",
                    [(job_id, item["expiry"], item["contract"], item["skipped_at"], item["reason"])
                     for item in progress["retry_details"] if "skipped_at" in item])
                for item in progress["retry_details"]:
                    if item["state"] not in ("retried", "unchanged", "no data"):
                        continue
                    self._db.execute("""WITH RECURSIVE ancestors(id, parent) AS (
                        SELECT id, retry_parent_id FROM jobs WHERE id=?
                        UNION ALL SELECT jobs.id, jobs.retry_parent_id FROM jobs
                        JOIN ancestors ON jobs.id=ancestors.parent
                    ), family(id) AS (
                        SELECT id FROM ancestors WHERE parent IS NULL
                        UNION ALL SELECT jobs.id FROM jobs JOIN family ON jobs.retry_parent_id=family.id
                    ) UPDATE job_retry_targets SET state='resolved'
                        WHERE job_id IN (SELECT id FROM family) AND expiry=? AND contract=?""",
                        (job_id, item["expiry"], item["contract"]))
            elif progress is not None and "contract_event_start" in progress:
                pass
            elif progress is not None:
                self._progress[job_id] = progress
                status = ("failed" if progress["failed"] else "processed") if progress["processed"] == progress["total"] else "running"
                self._db.execute("""INSERT INTO job_expiries (job_id,expiry,state,processed,total,failed)
                    VALUES (?,?,?,?,?,?) ON CONFLICT(job_id,expiry) DO UPDATE SET
                    state=excluded.state, processed=excluded.processed, total=excluded.total, failed=excluded.failed""",
                    (job_id, progress["expiry"], status, progress["processed"], progress["total"], progress["failed"]))
            self._db.execute("UPDATE jobs SET phase=?, calls=? WHERE id=?", (phase, calls, job_id))
            return event_id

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
            self._shutdown.set()
            self._wake.set()

    def _work(self) -> None:
        while not self._shutdown.is_set():
            with self._guard, self._db:
                row = None
                if len(self._running_symbols) < self._max_running_jobs:
                    rows = self._db.execute("SELECT * FROM jobs WHERE state='queued' ORDER BY id").fetchall()
                    row = next((item for item in rows if _symbol_key(item["symbol"]) not in self._running_symbols), None)
                if row is not None:
                    self._db.execute("UPDATE jobs SET state='running', phase='Starting', error='' WHERE id=?", (row["id"],))
                    self._running_symbols.add(_symbol_key(row["symbol"]))
            if row is None:
                self._wake.wait(timeout=1)
                self._wake.clear()
                continue
            assert self._pool is not None
            self._pool.submit(self._run_job, dict(row))

    def _run_job(self, job: dict) -> None:
        job_id = job["id"]
        try:
            error = ""
            try:
                if job["retry_parent_id"] is not None:
                    with self._guard:
                        job["retry_targets"] = self._unresolved_targets(
                            self._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
                self._runner(job, self.store, self.underlying,
                             lambda: self._check(job_id),
                             lambda phase, calls, progress=None, call_date=None:
                             self._report(job_id, phase, calls, progress, call_date))
                if job["retry_parent_id"] is not None:
                    with self._guard:
                        remaining = self._unresolved_targets(
                            self._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone())
                    if remaining:
                        raise RuntimeError(f"{len(remaining)} retry target(s) were not completed")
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
                if outcome != "completed":
                    self._db.execute("UPDATE job_retry_details SET state='interrupted' WHERE job_id=? AND state='pending'",
                                     (job_id,))
                self._db.execute("""UPDATE job_contract_events SET status='interrupted', save_check='not checked'
                    WHERE job_id=? AND status='in progress'""", (job_id,))
                self._db.execute("""UPDATE job_contract_events SET save_check='interrupted'
                    WHERE job_id=? AND save_check='pending'""", (job_id,))
                self._progress.pop(job_id, None)
        except BaseException:
            log.exception("The download worker stopped unexpectedly")
            with self._guard:
                self._fatal = True
            self._shutdown.set()
        finally:
            with self._guard:
                self._running_symbols.discard(_symbol_key(job["symbol"]))
            self._wake.set()

    def close(self) -> None:
        self._shutdown.set()
        self._wake.set()
        if self._thread is not None:
            self._thread.join()
        if self._pool is not None:
            self._pool.shutdown(wait=True)
        with self._guard:
            self._db.close()
        self._locks.close()
