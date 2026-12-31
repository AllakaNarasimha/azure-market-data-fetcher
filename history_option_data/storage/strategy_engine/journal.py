"""Atomic research decisions and restart checkpoints, separate from data availability."""

import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path

from history_option_data.storage.table_filters import selection_clauses

from .models import Decision, MarketEvent, json_object, parse_object

_DECISION_COLUMNS = {"sequence", "as_of", "kind", "quality", "close", "action", "reason", "state",
                     "candidate", "direction", "confirmation", "volatility", "signal", "pnl", "permission"}
_DECISION_RECORDS = """WITH records AS (
    SELECT run_id, sequence, json_extract(event, '$.as_of') AS as_of,
           json_extract(event, '$.kind') AS kind,
           CASE json_type(event, '$.data.valid') WHEN 'true' THEN 'Valid' WHEN 'false' THEN 'Invalid'
                ELSE '-' END AS quality,
           json_extract(event, '$.data.close') AS close,
           json_extract(decision, '$.action') AS action, json_extract(decision, '$.reason') AS reason,
           json_extract(decision, '$.state') AS state,
           json_extract(decision, '$.details.candidate') AS candidate,
           json_extract(decision, '$.details.direction') AS direction,
           json_extract(decision, '$.details.direction_status') AS confirmation,
           json_extract(decision, '$.details.volatility') AS volatility,
           CASE json_type(decision, '$.details.research_signal') WHEN 'true' THEN 'Yes'
                WHEN 'false' THEN 'No' ELSE '-' END AS signal,
           json_extract(decision, '$.details.pnl') AS pnl, 'Disabled (real trading)' AS permission
    FROM research_decisions WHERE run_id=?
) """


class RunConflictError(RuntimeError):
    pass


class ResearchJournalReader:
    def __init__(self, path: Path):
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA query_only=ON")
        return connection

    def snapshot(self, run_id: str) -> dict:
        with closing(self._connect()) as connection:
            return self._snapshot(connection, run_id)

    @staticmethod
    def _decode_snapshot(row: sqlite3.Row) -> dict:
        result = dict(row)
        result["profile"] = parse_object(result["profile"])
        result["strategy_state"] = parse_object(result["strategy_state"])
        result["trade_eligible"] = False
        return result

    @classmethod
    def _snapshot(cls, connection: sqlite3.Connection, run_id: str) -> dict:
        row = connection.execute("SELECT * FROM research_runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None:
            raise ValueError("Unknown research run")
        return cls._decode_snapshot(row)

    def runs(self, limit: int = 100) -> list[dict]:
        if type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Invalid run list limit")
        with closing(self._connect()) as connection:
            rows = connection.execute(
                "SELECT * FROM research_runs ORDER BY created_at DESC, run_id LIMIT ?", (limit,),
            ).fetchall()
        return [self._decode_snapshot(row) for row in rows]

    def decisions(self, run_id: str, after: int = 0, limit: int = 100) -> list[dict]:
        with closing(self._connect()) as connection:
            return self._decisions(connection, run_id, after, limit)

    def series(self, run_id: str, max_points: int = 400) -> list[dict]:
        """P&L per event for the equity curve, thinned to max_points and always ending on the last event."""
        if type(max_points) is not int or not 2 <= max_points <= 5000:
            raise ValueError("Invalid series size")
        with closing(self._connect()) as connection:
            self._snapshot(connection, run_id)
            rows = connection.execute(
                "SELECT e.sequence, json_extract(d.event, '$.as_of'), json_extract(e.snapshot, '$.pnl'),"
                " json_extract(e.snapshot, '$.daily_pnl') FROM research_executions e"
                " JOIN research_decisions d ON d.run_id=e.run_id AND d.sequence=e.sequence"
                " WHERE e.run_id=? ORDER BY e.sequence", (run_id,)).fetchall()
        stride = max(1, -(-len(rows) // max_points))
        kept = rows[::stride]
        if rows and kept[-1] is not rows[-1]:
            kept.append(rows[-1])
        return [{"sequence": row[0], "as_of": row[1], "pnl": row[2], "daily_pnl": row[3]} for row in kept]

    @staticmethod
    def _decisions(connection: sqlite3.Connection, run_id: str, after: int, limit: int) -> list[dict]:
        if type(after) is not int or after < 0 or type(limit) is not int or not 1 <= limit <= 1000:
            raise ValueError("Invalid journal page")
        rows = connection.execute(
            """SELECT event, decision FROM research_decisions
               WHERE run_id=? AND sequence>? ORDER BY sequence LIMIT ?""",
            (run_id, after, limit),
        ).fetchall()
        return [{"event": json.loads(row["event"]), "decision": json.loads(row["decision"])} for row in rows]

    def report(self, run_id: str, after: int = 0, limit: int = 100) -> dict:
        # Both queries share a snapshot so the cursor cannot precede the returned decisions.
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN")
            return {"run": self._snapshot(connection, run_id),
                    "decisions": self._decisions(connection, run_id, after, limit)}

    def decision_table(self, run_id: str, offset: int = 0, limit: int = 100, *,
                       sort: str = "sequence", order: str = "asc", selected: dict | None = None,
                       distinct: str = "") -> dict:
        if (type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100
                or sort not in _DECISION_COLUMNS or order not in ("asc", "desc")
                or (distinct and distinct not in _DECISION_COLUMNS)):
            raise ValueError("Invalid decision journal page or sorting")
        clause, values = selection_clauses(selected if selected is not None else {}, _DECISION_COLUMNS,
                                           "decision journal", distinct, empty_as_dash=True)
        where, arguments = " WHERE 1=1" + clause, [run_id, *values]
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN")
            self._snapshot(connection, run_id)
            if distinct:
                rows = connection.execute(
                    _DECISION_RECORDS + f"SELECT DISTINCT COALESCE(CAST({distinct} AS TEXT), '-') AS value "
                    f"FROM records{where} ORDER BY value", arguments,
                ).fetchall()
                return {"values": [row["value"] for row in rows]}
            total = connection.execute(_DECISION_RECORDS + "SELECT COUNT(*) FROM records" + where, arguments).fetchone()[0]
            rows = connection.execute(
                _DECISION_RECORDS + f"SELECT * FROM records{where} ORDER BY {sort} {order}, sequence ASC LIMIT ? OFFSET ?",
                [*arguments, limit, offset],
            ).fetchall()
        return {"total": total, "offset": offset, "rows": [dict(row) for row in rows]}


class ResearchJournal:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as connection:
            if connection.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
                raise RuntimeError("The journal requires SQLite WAL mode on a local filesystem")
            connection.executescript("""
                CREATE TABLE IF NOT EXISTS research_runs (
                    run_id TEXT PRIMARY KEY, profile TEXT NOT NULL, state TEXT NOT NULL,
                    cursor INTEGER NOT NULL DEFAULT 0, source_id TEXT, strategy_state TEXT NOT NULL,
                    last_as_of TEXT, error TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS research_decisions (
                    run_id TEXT NOT NULL REFERENCES research_runs(run_id),
                    sequence INTEGER NOT NULL, event_id TEXT NOT NULL,
                    event TEXT NOT NULL, decision TEXT NOT NULL,
                    PRIMARY KEY (run_id, sequence), UNIQUE (run_id, event_id)
                );
                CREATE TABLE IF NOT EXISTS research_errors (
                    run_id TEXT NOT NULL REFERENCES research_runs(run_id),
                    cursor INTEGER NOT NULL, occurred_at TEXT NOT NULL,
                    message TEXT NOT NULL, event TEXT
                );
                CREATE TABLE IF NOT EXISTS research_executions (
                    run_id TEXT NOT NULL REFERENCES research_runs(run_id), sequence INTEGER NOT NULL,
                    source_id TEXT NOT NULL, event_id TEXT NOT NULL, snapshot TEXT NOT NULL,
                    PRIMARY KEY (run_id, sequence)
                );
            """)

    def _connect(self) -> sqlite3.Connection:
        connection = sqlite3.connect(self.path, timeout=30)
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys=ON")
        connection.execute("PRAGMA synchronous=FULL")
        return connection

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).isoformat()

    def open_run(self, run_id: str, profile: dict, initial_state: dict, resume: bool = False) -> dict:
        if not isinstance(run_id, str) or not run_id.strip() or len(run_id) > 128:
            raise ValueError("Run ID must contain between 1 and 128 characters")
        profile_json = json_object(profile)
        state_json = json_object(initial_state)
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            now = self._now()
            connection.execute(
                """INSERT INTO research_runs
                   (run_id, profile, state, strategy_state, created_at, updated_at)
                   VALUES (?, ?, 'running', ?, ?, ?) ON CONFLICT(run_id) DO NOTHING""",
                (run_id, profile_json, state_json, now, now),
            )
            row = connection.execute("SELECT * FROM research_runs WHERE run_id=?", (run_id,)).fetchone()
            if row["profile"] != profile_json:
                raise ValueError("Run configuration changed; use a new run ID")
            if row["state"] in ("paused", "failed"):
                if not resume:
                    raise ValueError("Run is paused or failed; explicitly resume it or use a new run ID")
                connection.execute(
                    "UPDATE research_runs SET state='running', error=NULL, updated_at=? WHERE run_id=?",
                    (now, run_id),
                )
        return self.snapshot(run_id)

    def snapshot(self, run_id: str) -> dict:
        return ResearchJournalReader(self.path).snapshot(run_id)

    def delete_run(self, run_id: str) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            if connection.execute("SELECT 1 FROM research_runs WHERE run_id=?", (run_id,)).fetchone() is None:
                raise ValueError("Unknown research run")
            for table in ("research_executions", "research_errors", "research_decisions", "research_runs"):
                connection.execute(f"DELETE FROM {table} WHERE run_id=?", (run_id,))

    def execute(self, run_id: str, source_id: str, event: MarketEvent,
                advance: Callable[[dict, list[dict], dict], dict]) -> dict:
        """Recover an idempotent execution response even if its decision never committed."""
        cursor = event.sequence - 1
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._check(connection, run_id, cursor, source_id)
            profile = parse_object(row["profile"])
            if profile["strategy"] != "options-builder":
                raise ValueError("Execution API is only available to historical builder runs")
            cached = connection.execute(
                "SELECT * FROM research_executions WHERE run_id=? AND sequence=?", (run_id, event.sequence),
            ).fetchone()
            if cached is not None:
                if cached["source_id"] != source_id or cached["event_id"] != event.event_id:
                    raise ValueError("Market data changed after an execution response; start a new run")
                return parse_object(cached["snapshot"])
            previous = connection.execute(
                "SELECT snapshot FROM research_executions WHERE run_id=? AND sequence=?", (run_id, cursor),
            ).fetchone()
            if cursor and previous is None:
                raise ValueError("Missing execution checkpoint")
            snapshot = advance(parse_object(previous[0]) if previous else {},
                               parse_object(row["strategy_state"]).get("orders", []), profile["configuration"])
            connection.execute("INSERT INTO research_executions VALUES (?, ?, ?, ?, ?)",
                               (run_id, event.sequence, source_id, event.event_id, json_object(snapshot)))
            return snapshot
    def commit(self, run_id: str, cursor: int, source_id: str, event: MarketEvent, decision: Decision) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            row = self._check(connection, run_id, cursor, source_id)
            if event.sequence != cursor + 1:
                raise ValueError("Market API skipped or repeated an event sequence")
            if row["last_as_of"] and event.as_of < datetime.fromisoformat(row["last_as_of"]):
                raise ValueError("Market API returned an out-of-order timestamp")
            connection.execute(
                "INSERT INTO research_decisions VALUES (?, ?, ?, ?, ?)",
                (run_id, event.sequence, event.event_id, json_object(event.to_dict()),
                 json_object(decision.to_dict())),
            )
            connection.execute(
                """UPDATE research_runs SET cursor=?, source_id=?, strategy_state=?, last_as_of=?,
                   updated_at=? WHERE run_id=?""",
                (event.sequence, source_id, decision.state_json, event.as_of.isoformat(), self._now(), run_id),
            )

    def complete(self, run_id: str, cursor: int, source_id: str) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            self._check(connection, run_id, cursor, source_id)
            connection.execute(
                "UPDATE research_runs SET state='complete', source_id=?, updated_at=? WHERE run_id=?",
                (source_id, self._now(), run_id),
            )

    @staticmethod
    def _check(connection: sqlite3.Connection, run_id: str, cursor: int, source_id: str) -> sqlite3.Row:
        row = connection.execute("SELECT * FROM research_runs WHERE run_id=?", (run_id,)).fetchone()
        if row is None or row["cursor"] != cursor or row["state"] != "running":
            raise RunConflictError("Run advanced or stopped in another runner; reload its journal")
        if not source_id or row["source_id"] not in (None, source_id):
            raise ValueError("Market data changed since this run started; use a new run ID")
        return row

    def pause(self, run_id: str) -> None:
        with closing(self._connect()) as connection, connection:
            connection.execute(
                "UPDATE research_runs SET state='paused', updated_at=? WHERE run_id=? AND state='running'",
                (self._now(), run_id),
            )

    def fail(self, run_id: str, cursor: int, error: Exception, event: MarketEvent | None) -> None:
        message = f"{type(error).__name__}: {error}"
        with closing(self._connect()) as connection, connection:
            connection.execute("BEGIN IMMEDIATE")
            changed = connection.execute(
                """UPDATE research_runs SET state='failed', error=?, updated_at=?
                   WHERE run_id=? AND cursor=? AND state='running'""",
                (message, self._now(), run_id, cursor),
            ).rowcount
            if changed:
                connection.execute(
                    "INSERT INTO research_errors VALUES (?, ?, ?, ?, ?)",
                    (run_id, cursor, self._now(), message, json_object(event.to_dict()) if event else None),
                )

    def decisions(self, run_id: str, after: int = 0, limit: int = 100) -> list[dict]:
        return ResearchJournalReader(self.path).decisions(run_id, after, limit)
