"""Historical candle delivery over HTTP, with isolated background file reads."""

import hashlib
import json
import logging
import multiprocessing
import tempfile
import urllib.error
import urllib.request
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date
from math import isfinite
from pathlib import Path
from urllib.parse import urlencode, urlparse
from uuid import uuid4

from .models import MarketEvent, MarketPoll, json_object

logger = logging.getLogger(__name__)


def _load_in_process(result_path: Path, loader, args, batched_options: bool) -> None:
    try:
        with result_path.with_name("events").open("w", encoding="utf-8", newline="\n") as file:
            def emit(event):
                file.write(json_object(event.to_dict()) + "\n")

            if batched_options:
                source_id, _ = loader(*args, emit=emit, temp_root=result_path.parent)
            else:
                source_id, events = loader(*args)
                for event in events:
                    emit(event)
    except Exception as error:
        with result_path.open("w", encoding="utf-8") as file:
            file.write(json_object({"error": str(error), "name": type(error).__name__,
                                    "value_error": isinstance(error, ValueError)}) + "\n")
        return
    with result_path.open("w", encoding="utf-8") as file:
        file.write(json_object({"source_id": source_id}) + "\n")


class _DiskEvents:
    def __init__(self, path: Path):
        self._path = path
        self._offsets = []
        with path.open("rb") as file:
            while True:
                offset = file.tell()
                line = file.readline()
                if not line:
                    break
                MarketEvent.from_dict(json.loads(line))
                self._offsets.append(offset)

    def __len__(self):
        return len(self._offsets)

    def __getitem__(self, index: int) -> MarketEvent:
        with self._path.open("rb") as file:
            file.seek(self._offsets[index])
            return MarketEvent.from_dict(json.loads(file.readline()))


def _collect_process(result_path: Path, process) -> tuple[str, _DiskEvents]:
    process.join()
    if process.exitcode != 0:
        raise RuntimeError(f"Historical stream worker exited with code {process.exitcode}")
    with result_path.open(encoding="utf-8") as file:
        try:
            header = json.loads(file.readline())
            if not isinstance(header, dict):
                raise ValueError("Invalid result header")
        except (ValueError, KeyError, TypeError) as error:
            raise RuntimeError("Invalid historical stream worker result") from error
    if "error" in header:
        if header["value_error"]:
            raise ValueError(header["error"])
        raise RuntimeError(f"Historical stream worker failed: {header['name']}: {header['error']}")
    try:
        return header["source_id"], _DiskEvents(result_path.with_name("events"))
    except (ValueError, KeyError, TypeError) as error:
        raise RuntimeError("Invalid historical stream worker result") from error


class HistoricalCandleStreams:
    MAX_STREAMS = 2

    def __init__(self, underlying: Path | None, store_root: Path | None = None):
        self._underlying = underlying
        self._store_root = store_root
        self._context = multiprocessing.get_context("spawn")
        self._candle_loader = self._load
        self._pool = ThreadPoolExecutor(max_workers=self.MAX_STREAMS, thread_name_prefix="research-candles")
        self._streams: dict[str, Future[tuple[str, _DiskEvents]]] = {}
        self._processes = {}
        self._temporary = {}
        self._sources: dict[str, dict] = {}
        self._closing: set[str] = set()

    def create(self, symbol: str, start: str, end: str, interval: int, kind: str = "historical_candles",
               configuration: dict | None = None) -> dict:
        if self._underlying is None:
            raise ValueError("Underlying data directory is not configured")
        self._reap()
        if len(self._streams) >= self.MAX_STREAMS:
            raise ValueError("Close an existing research stream before opening another")
        stream_id = uuid4().hex
        if kind == "historical_regime":
            from .regime_strategy import MarkdownRegimeStrategy, load_regime_events

            configuration = MarkdownRegimeStrategy(configuration).configuration()
            loader = load_regime_events
            args = (self._underlying, symbol, start, end, interval, configuration)
        elif configuration is not None:
            raise ValueError("Only regime streams accept a regime configuration")
        elif kind == "historical_options":
            from .option_market import load_option_events

            if self._store_root is None:
                raise ValueError("Option store is not configured")
            loader = load_option_events
            args = (self._underlying, self._store_root, symbol, start, end, interval)
        elif kind == "historical_candles":
            loader = self._candle_loader
            args = (self._underlying, symbol, start, end, interval)
        else:
            raise ValueError("Unknown historical stream kind")
        temporary = tempfile.TemporaryDirectory(prefix="research-candles-")
        result_path = Path(temporary.name) / "result"
        process = self._context.Process(target=_load_in_process,
                                        args=(result_path, loader, args, kind == "historical_options"),
                                        name=f"research-candles-{stream_id}")
        try:
            process.start()
        except Exception:
            temporary.cleanup()
            raise
        try:
            future = self._pool.submit(_collect_process, result_path, process)
        except RuntimeError:
            self._stop_process(process)
            temporary.cleanup()
            raise
        self._streams[stream_id] = future
        self._processes[stream_id] = process
        self._temporary[stream_id] = temporary
        self._sources[stream_id] = {"kind": kind, "symbol": symbol, "start": start, "end": end, "interval": interval}
        if configuration is not None:
            self._sources[stream_id]["configuration"] = configuration
        future.add_done_callback(lambda result: self._log_error(stream_id, result))
        return {"stream_id": stream_id, "source": self.source(stream_id),
                "execution": "disabled"}

    def source(self, stream_id: str) -> dict:
        if stream_id not in self._streams or stream_id in self._closing:
            raise ValueError("Unknown or closed research stream")
        return dict(self._sources[stream_id])

    def poll(self, stream_id: str, after: str = "0") -> dict:
        if stream_id not in self._streams or stream_id in self._closing:
            raise ValueError("Unknown or closed research stream")
        if not isinstance(after, str) or not after.isascii() or not after.isdecimal():
            raise ValueError("Event cursor must be a non-negative integer")
        cursor = int(after)
        future = self._streams[stream_id]
        if not future.done():
            return {"status": "pending", "source_id": ""}
        source_id, events = future.result()
        if cursor > len(events):
            raise ValueError("Event cursor is beyond the end of the stream")
        if cursor == len(events):
            return {"status": "complete", "source_id": source_id}
        return {"status": "event", "source_id": source_id, "event": events[cursor].to_dict()}

    def release(self, stream_id: str) -> dict:
        if stream_id not in self._streams:
            raise ValueError("Unknown research stream")
        self._closing.add(stream_id)
        self._stop_process(self._processes[stream_id])
        self._reap()
        return {"state": "closed"}

    def _reap(self) -> None:
        for stream_id in tuple(self._closing):
            if self._streams[stream_id].done():
                self._temporary[stream_id].cleanup()
                del self._streams[stream_id]
                del self._processes[stream_id]
                del self._temporary[stream_id]
                del self._sources[stream_id]
                self._closing.remove(stream_id)

    def close(self) -> None:
        self._closing.update(self._streams)
        for process in self._processes.values():
            self._stop_process(process)
        self._pool.shutdown(wait=True, cancel_futures=True)
        self._streams.clear()
        self._processes.clear()
        for temporary in self._temporary.values():
            temporary.cleanup()
        self._temporary.clear()
        self._sources.clear()
        self._closing.clear()

    @staticmethod
    def _stop_process(process) -> None:
        if process.is_alive():
            process.terminate()
            process.join(timeout=2)
            if process.is_alive():
                process.kill()
                process.join(timeout=2)
                if process.is_alive():
                    raise RuntimeError(f"Unable to stop historical stream worker {process.pid}")

    def _log_error(self, stream_id: str, future: Future) -> None:
        if stream_id not in self._closing and not future.cancelled() and (error := future.exception()) is not None:
            logger.error("Historical research stream failed: %s", error)

    @staticmethod
    def _load(underlying: Path, symbol: str, start: str, end: str,
              interval: int) -> tuple[str, tuple[MarketEvent, ...]]:
        from history_option_data.storage.market_regime.candles import CandleAggregator
        from history_option_data.storage.market_regime.data_adapter import HistoricalCandleAdapter

        first, last = date.fromisoformat(start), date.fromisoformat(end)
        frame = HistoricalCandleAdapter(underlying).read(symbol, first, last)
        bars = CandleAggregator().aggregate(frame, first, last, interval)
        digest = hashlib.sha256(json_object({"symbol": symbol, "start": start, "end": end,
                                            "interval": interval, "schema": 1}).encode("utf-8"))
        events = []
        for sequence, row in enumerate(bars.itertuples(index=False), 1):
            valid = bool(row.valid)
            data = {"symbol": symbol, "interval": interval, "valid": valid, "issue": row.issue}
            for name in ("open", "high", "low", "close"):
                value = float(getattr(row, name))
                data[name] = value if valid and isfinite(value) else None
            event = MarketEvent(sequence, f"{symbol}:{interval}:{row.as_of.isoformat()}",
                                row.as_of.to_pydatetime(), "candle", json_object(data))
            digest.update((json_object(event.to_dict()) + "\n").encode("utf-8"))
            events.append(event)
        return digest.hexdigest(), tuple(events)


class HttpHistoricalApi:
    def __init__(self, base_url: str, symbol: str, start: str, end: str, interval: str = "5",
                 *, kind: str = "historical_candles", configuration: dict | None = None):
        parsed = urlparse(base_url)
        if (parsed.scheme != "http" or parsed.hostname != "127.0.0.1" or parsed.username or parsed.password
                or parsed.path not in ("", "/") or parsed.query or parsed.fragment or parsed.port is None):
            raise ValueError("Use a loopback viewer URL such as http://127.0.0.1:8765")
        self._base = f"http://127.0.0.1:{parsed.port}"
        self._stream_id: str | None = None
        body = {"symbol": symbol, "start": start, "end": end, "interval": interval}
        if kind != "historical_candles":
            body["kind"] = kind
        if configuration is not None:
            body["configuration"] = configuration
        result = self._request("/api/research-streams", body)
        self._stream_id = result["stream_id"]
        self.source = result["source"]

    def _request(self, path: str, body: dict | None = None) -> dict:
        request = urllib.request.Request(
            self._base + path, data=json_object(body).encode("utf-8") if body is not None else None,
            headers={"Content-Type": "application/json", "Origin": self._base},
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                result = json.load(response)
        except urllib.error.HTTPError as error:
            with error:
                message = error.read().decode("utf-8", errors="replace")
            raise ValueError(f"Research API returned HTTP {error.code}: {message}") from error
        if not isinstance(result, dict):
            raise ValueError("Research API must return a JSON object")
        return result

    def next_event(self, after: int) -> MarketPoll:
        if self._stream_id is None:
            raise ValueError("Research stream is closed")
        if type(after) is not int or after < 0:
            raise ValueError("Event cursor must be a non-negative integer")
        result = self._request("/api/research-stream-event?" + urlencode(
            {"stream_id": self._stream_id, "after": after},
        ))
        event = MarketEvent.from_dict(result["event"]) if "event" in result else None
        return MarketPoll(result["status"], result["source_id"], event)

    def close(self) -> None:
        if self._stream_id is not None:
            self._request("/api/research-streams/close", {"stream_id": self._stream_id})
            self._stream_id = None

    def prepare(self, run_id: str, event: MarketEvent) -> MarketEvent:
        result = self._request("/api/research-execution", {
            "run_id": run_id, "stream_id": self._stream_id, "after": str(event.sequence - 1)})
        prepared = MarketEvent.from_dict(result["event"])
        if (prepared.sequence, prepared.event_id, prepared.as_of) != (event.sequence, event.event_id, event.as_of):
            raise ValueError("Execution API changed the market event identity")
        return prepared
