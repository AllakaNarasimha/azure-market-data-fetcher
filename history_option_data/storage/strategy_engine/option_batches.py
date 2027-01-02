"""Isolated, date-at-a-time option event preparation for managed backtests."""

import hashlib
import json
import multiprocessing
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

import duckdb

from history_option_data.storage.duckdb_reader import OptionDataReader
from history_option_data.storage.store import OptionDataStore

from .market_api import HistoricalCandleStreams
from .models import MarketEvent, MarketPoll, json_object
from .option_market import _contract_quotes, _option_event, _option_sections, _underlying_bars
from .simulation import advance_simulation

SOURCE_PREFIX = "option-input-v1:"


class _SnapshotReader:
    def __init__(self, connection, path: Path):
        self._connection = connection
        self._path = path

    def replay_candle_batches(self, symbol, expiries, start, end):
        result = self._connection.execute(
            """SELECT * FROM read_parquet(?) WHERE CAST(datetime AS DATE) BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
               ORDER BY expiry, strike, option_type, datetime""", [str(self._path), start, end])
        while True:
            frame = result.fetch_df_chunk(32)
            if frame.empty:
                return
            yield frame


def _snapshot(connection, store_root, source, path, bars):
    reader = OptionDataReader(OptionDataStore(store_root), connection=connection)
    expiries = [item for item in reader.expiries(source["symbol"]) if item >= source["start"]]
    if not expiries:
        raise ValueError(f"No saved option expiries for {source['symbol']}")
    candles = reader._candles(source["symbol"], expiries, allow_missing=True)
    connection.execute(
        f"""COPY (SELECT * FROM {candles}
                  WHERE CAST(datetime AS DATE) BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
                  ORDER BY expiry, strike, option_type, datetime) TO ? (FORMAT PARQUET)""",
        [source["start"], source["end"], str(path)],
    )
    count, invalid = connection.execute(
        """SELECT count(*), count(*) FILTER (WHERE expiry IS NULL OR strike IS NULL
                   OR datetime <> date_trunc('minute', datetime)) FROM read_parquet(?)""", [str(path)]).fetchone()
    if not count:
        raise ValueError("No option candles in the requested date range")
    if invalid:
        raise ValueError("Invalid option contract metadata or option candles not aligned to one-minute boundaries")
    duplicate = connection.execute(
        """SELECT 1 FROM read_parquet(?) GROUP BY expiry, strike, option_type, datetime
           HAVING count(*) > 1 LIMIT 1""", [str(path)]).fetchone()
    if duplicate:
        raise ValueError("Duplicate contract minutes prevent reliable backtesting")

    digest = hashlib.sha256(json_object({"source": source, "expiries": expiries}).encode())
    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)
    for sequence, row in enumerate(bars.itertuples(index=False), 1):
        event = _option_event(source["symbol"], source["interval"], expiries, sequence, row, False, [])
        digest.update((json_object(event.to_dict()) + "\n").encode())
    return SOURCE_PREFIX + digest.hexdigest(), expiries


def _prepare_day(connection, snapshot, source, expiries, day, bars, events, sequence, directory):
    reader = _SnapshotReader(connection, snapshot)
    with tempfile.TemporaryDirectory(prefix="quotes-", dir=directory) as quote_dir:
        with closing(sqlite3.connect(Path(quote_dir) / "quotes.sqlite")) as quotes:
            quotes.execute("CREATE TABLE quotes (stamp TEXT NOT NULL, quote TEXT NOT NULL)")
            for key, section in _option_sections(reader, source["symbol"], expiries, str(day), str(day),
                                                  require_data=False):
                quotes.executemany("INSERT INTO quotes VALUES (?, ?)",
                                   _contract_quotes(source["symbol"], source["interval"], key, section))
            quotes.execute("CREATE INDEX quotes_by_stamp ON quotes(stamp)")
            for index, row in enumerate(bars.itertuples(index=False)):
                sequence += 1
                stamp = row.as_of.to_pydatetime().isoformat()
                option_rows = quotes.execute("SELECT quote FROM quotes WHERE stamp = ? ORDER BY rowid", (stamp,))
                event = _option_event(source["symbol"], source["interval"], expiries, sequence, row,
                                      index == len(bars) - 1, [json.loads(item[0]) for item in option_rows])
                events.execute("INSERT INTO events VALUES (?, ?)", (sequence, json_object(event.to_dict())))
            events.commit()
    return sequence


def _prepare_batches(pipe, directory, underlying, store_root, source):
    try:
        path = Path(directory)
        bars = _underlying_bars(underlying, source["symbol"], source["start"], source["end"], source["interval"])
        snapshot = path / "options.parquet"
        with duckdb.connect(config={"threads": 1}) as connection:
            source_id, expiries = _snapshot(connection, store_root, source, snapshot, bars)
            pipe.send(("source", source_id))
            with closing(sqlite3.connect(path / "events.sqlite")) as events:
                sequence = 0
                days = list(bars.groupby("session", sort=True))
                for index, (day, day_bars) in enumerate(days):
                    sequence = _prepare_day(connection, snapshot, source, expiries, day, day_bars,
                                            events, sequence, directory)
                    pipe.send(("batch", sequence))
                    if index < len(days) - 1:
                        if pipe.recv() != "next":
                            return
                pipe.send(("complete", sequence))
    except Exception as error:
        try:
            pipe.send(("error", type(error).__name__, str(error), isinstance(error, ValueError)))
        except (BrokenPipeError, EOFError, OSError):
            pass
    finally:
        pipe.close()


class LocalOptionApi:
    def __init__(self, underlying: Path, store_root: Path, source: dict, journal, *, legacy: bool = False):
        self.source = dict(source)
        self._journal = journal
        self._source_id = ""
        self._legacy = None
        self._temporary = None
        self._process = None
        self._pipe = None
        self._events = None
        if legacy:
            self._legacy = HistoricalCandleStreams(underlying, store_root)
            try:
                self._stream_id = self._legacy.create(source["symbol"], source["start"], source["end"],
                                                      source["interval"], kind=source["kind"])["stream_id"]
            except Exception:
                self._legacy.close()
                raise
            return
        self._temporary = tempfile.TemporaryDirectory(prefix="option-date-batches-")
        child = None
        try:
            self._events = sqlite3.connect(Path(self._temporary.name) / "events.sqlite")
            self._events.execute("CREATE TABLE events (sequence INTEGER PRIMARY KEY, event TEXT NOT NULL)")
            self._events.commit()
            context = multiprocessing.get_context("spawn")
            self._pipe, child = context.Pipe()
            self._process = context.Process(target=_prepare_batches,
                                            args=(child, self._temporary.name, underlying, store_root, self.source),
                                            name="option-date-batches")
            self._batch_end = 0
            self._waiting = True
            self._complete = False
            self._process.start()
        except Exception:
            if child is not None:
                child.close()
            self.close()
            raise
        child.close()

    def next_event(self, after: int) -> MarketPoll:
        if type(after) is not int or after < 0:
            raise ValueError("Event cursor must be a non-negative integer")
        if self._legacy is not None:
            result = self._legacy.poll(self._stream_id, str(after))
            self._source_id = result["source_id"]
            event = MarketEvent.from_dict(result["event"]) if "event" in result else None
            return MarketPoll(result["status"], self._source_id, event)
        while True:
            try:
                if not self._pipe.poll():
                    break
                message = self._pipe.recv()
            except (EOFError, BrokenPipeError):
                break
            if message[0] == "source":
                self._source_id = message[1]
            elif message[0] == "batch":
                self._batch_end = message[1]
                self._waiting = False
            elif message[0] == "complete":
                self._complete = True
            elif message[0] == "error":
                if message[3]:
                    raise ValueError(message[2])
                raise RuntimeError(f"Option data worker failed: {message[1]}: {message[2]}")
        if after < self._batch_end:
            row = self._events.execute("SELECT event FROM events WHERE sequence = ?", (after + 1,)).fetchone()
            if row is None:
                raise RuntimeError("Prepared option event is missing")
            return MarketPoll("event", self._source_id, MarketEvent.from_dict(json.loads(row[0])))
        if self._complete:
            if after != self._batch_end:
                raise ValueError("Event cursor is beyond the end of the stream")
            return MarketPoll("complete", self._source_id)
        if not self._process.is_alive():
            raise RuntimeError(f"Option data worker exited with code {self._process.exitcode}")
        if self._batch_end and after >= self._batch_end and not self._waiting:
            self._pipe.send("next")
            self._waiting = True
        return MarketPoll("pending", "")

    def prepare(self, run_id: str, event: MarketEvent) -> MarketEvent:
        snapshot = self._journal.execute(
            run_id, self._source_id, event,
            lambda previous, orders, config: advance_simulation(event, previous, orders, config))
        return MarketEvent(event.sequence, event.event_id, event.as_of, event.kind,
                           json_object({**event.data, "execution": snapshot}))

    def close(self) -> None:
        if self._legacy is not None:
            self._legacy.close()
            self._legacy = None
        if self._process is not None:
            if self._process.pid is not None:
                HistoricalCandleStreams._stop_process(self._process)
                self._process.join()
            self._process = None
        if self._pipe is not None:
            self._pipe.close()
            self._pipe = None
        if self._events is not None:
            self._events.close()
            self._events = None
        if self._temporary is not None:
            self._temporary.cleanup()
            self._temporary = None
