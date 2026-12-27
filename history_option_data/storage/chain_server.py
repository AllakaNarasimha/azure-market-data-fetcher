"""Local web page that browses the option chain minute by minute, reading the saved parquet files through DuckDB.

    python -m history_option_data.storage.chain_server [--store DIR] [--underlying DIR] [--port 8765]

Open http://127.0.0.1:8765/ . Nothing is pre-built: the page asks this server for one minute at a time and the
answer is the `OptionChainView.build` object, so the browser only draws it. The server is single-threaded on
purpose, because the reader shares one DuckDB connection and one in-memory day cache.
"""
import argparse
import json
import logging
import math
import os
import sys
import urllib.error
import urllib.request
import webbrowser
from collections.abc import Iterable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, unquote, urlparse

if __name__ == "__main__":  # run as a plain file (for example from the editor), the repo root is not on the path yet
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from history_option_data.storage.duckdb_reader import OptionDataReader
from history_option_data.storage import catalog
from history_option_data.storage.download_queue import DownloadQueue, validate_request
from history_option_data.storage.lot_size import fyers_lot_size, lot_size_is_today_value
from history_option_data.storage.option_chain_view import DEFAULT_STRIKES_EACH_SIDE, OptionChainView
from history_option_data.storage.store import OptionDataStore
from history_option_data.storage.strike_selector import Leg, StrikeSelector
from history_option_data.symbols import to_fyers_symbol
from schedulers.market_calendar import MarketCalendar
from utils.env_config import EnvConfig

PAGE = Path(__file__).with_name("chain_viewer.html")
DEFAULT_PORT = 8765
SYMBOL_PRIORITY = {to_fyers_symbol(name): index for index, name in enumerate(("NIFTY", "BANKNIFTY"))}


def _ordered_symbols(symbols: Iterable[str]) -> list[str]:
    return sorted(symbols, key=lambda symbol: (SYMBOL_PRIORITY.get(symbol, len(SYMBOL_PRIORITY)), symbol))


class ChainApi:
    """The queries behind the page, one method per route. Each returns something `json.dumps` can write."""

    def __init__(
        self, reader: OptionDataReader, view: OptionChainView, store: OptionDataStore,
        lot_size: Callable[[str, str], Optional[int]] = lambda symbol, expiry: None,
        lot_size_is_today_value: Callable[[str, str], bool] = lambda symbol, expiry: False,
        expiry_discovery: Callable[[str, str, str], dict] | None = None,
    ):
        self._reader, self._view, self._store, self._lot_size = reader, view, store, lot_size
        self._lot_size_is_today_value = lot_size_is_today_value
        self._expiry_discovery = expiry_discovery
        self.queue: DownloadQueue | None = None
        self._queue_snapshot: list[tuple[int, str, int]] | None = None
        self._availability_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="option-availability")
        self._availability_future: Future[list[dict]] | None = None
        self._availability_key: tuple[str, str, str, str, int] | None = None
        self._discovery_key: tuple[str, str, str] | None = None
        self._discovery_snapshot: dict | None = None
        self._selector_pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="option-selector")
        self._selector_futures: dict[str, Future[dict[str, list[str]]]] = {}
        self._selector_results: dict[str, dict[str, list[str]]] = {}
        self._selector_dirty: set[str] = set()

    def refresh_if_changed(self) -> None:
        if self.queue is None:
            return
        snapshot = [(job["id"], job["state"], job["calls"]) for job in self.queue.jobs()]
        if snapshot != self._queue_snapshot:
            self._reader.clear_cache()
            previous_states = None if self._queue_snapshot is None else [
                (job_id, state) for job_id, state, _ in self._queue_snapshot
            ]
            if previous_states != [(job_id, state) for job_id, state, _ in snapshot]:
                for future in self._selector_futures.values():
                    future.cancel()
                self._selector_futures.clear()
                self._selector_results.clear()
                self._selector_dirty.clear()
            else:
                self._selector_dirty.update(self._selector_futures)
                self._selector_dirty.update(self._selector_results)
            self._queue_snapshot = snapshot

    def config(self) -> dict:
        underlying = self._reader.underlying_dir
        return {"service": "option-chain-viewer", "strategy_conditions": True, "store": str(self._store.root.resolve()),
                "underlying": str(underlying.resolve()) if underlying else None}

    def holidays(self) -> list[str]:
        return MarketCalendar.NSE_HOLIDAYS

    def availability(self, symbol: str, start: str, end: str, local: str = "0",
                     greek_strikes_each_side: str = str(catalog.DEFAULT_GREEK_STRIKES_EACH_SIDE)) -> dict:
        symbol, start, end = validate_request(symbol, start, end, historical_only=False)
        if local not in ("0", "1"):
            raise ValueError("Invalid availability mode")
        if not greek_strikes_each_side.isascii() or not greek_strikes_each_side.isdecimal():
            raise ValueError("Greek strike count must be a non-negative integer")
        count = int(greek_strikes_each_side)
        underlying = self._reader.underlying_dir
        if underlying is None:
            raise ValueError("Underlying data directory is not configured")
        key = (to_fyers_symbol(symbol), start, end, local, count)
        if self._availability_future is not None and key != self._availability_key:
            if not self._availability_future.done():
                return {"state": "pending"}
            if self._availability_future.exception() is not None:
                logging.error("An abandoned availability check failed: %s", self._availability_future.exception())
            self._availability_future = None
        if self._availability_future is None:
            self._availability_key = key
            self._availability_future = self._availability_pool.submit(self._check_availability, underlying, *key)
        if not self._availability_future.done():
            return {"state": "pending"}
        future, self._availability_future = self._availability_future, None
        return {"state": "complete", "days": future.result()}

    def _check_availability(self, underlying: Path, symbol: str, start: str, end: str, local: str,
                            count: int) -> list[dict]:
        if local == "1":
            discovery = self._discovery_snapshot if self._discovery_key == (symbol, start, end) else None
            return catalog.trading_day_availability(self._store, underlying, symbol, start, end, discovery=discovery,
                                                    greek_strikes_each_side=count)
        if self._expiry_discovery is None:
            return catalog.trading_day_availability(self._store, underlying, symbol, start, end,
                                                    greek_strikes_each_side=count)
        discovery = self._expiry_discovery(symbol, start, end)
        self._discovery_key, self._discovery_snapshot = (symbol, start, end), discovery
        return catalog.trading_day_availability(self._store, underlying, symbol, start, end, discovery=discovery,
                                                greek_strikes_each_side=count)

    def close(self) -> None:
        self._availability_pool.shutdown(wait=True, cancel_futures=True)
        self._selector_pool.shutdown(wait=True, cancel_futures=True)

    def jobs(self) -> list[dict]:
        if self.queue is None:
            raise ValueError("Download queue is not configured")
        return self.queue.jobs()

    def symbols(self) -> list[str]:
        """Symbols with at least one expiry the chain can be drawn for."""
        found = (unquote(path.name.removeprefix("symbol=")) for path in self._store.history_root.glob("symbol=*"))
        return _ordered_symbols(symbol for symbol in found if self.expiries(symbol))

    def download_symbols(self) -> list[str]:
        configured = {to_fyers_symbol(symbol.upper()) for symbol in EnvConfig.watchlist_symbols()}
        saved = {unquote(path.name.removeprefix("symbol=")) for path in self._store.history_root.glob("symbol=*")}
        return _ordered_symbols(configured | saved)

    def expiries(self, symbol: str) -> list[str]:
        """Saved expiries that have IV and Greeks, which the chain needs."""
        return [expiry for expiry in self._reader.expiries(symbol) if self._reader.has_greeks(symbol, expiry)]

    def days(self, symbol: str, expiry: str) -> list[str]:
        return [day.isoformat() for day in self._reader.trading_days(symbol, expiry)]

    def selector(self, symbol: str) -> dict:
        if not isinstance(symbol, str) or symbol not in {
            unquote(path.name.removeprefix("symbol=")) for path in self._store.history_root.glob("symbol=*")
        }:
            raise ValueError("Unknown symbol")
        future = self._selector_futures.get(symbol)
        if future is not None and future.done():
            del self._selector_futures[symbol]
            error = future.exception()
            if error is not None:
                self._selector_results.pop(symbol, None)
                self._selector_dirty.discard(symbol)
                raise RuntimeError("Failed to scan saved option data") from error
            self._selector_results[symbol] = future.result()
            future = None
        if future is None and (symbol not in self._selector_results or symbol in self._selector_dirty):
            future = self._selector_pool.submit(catalog.option_day_expiries, self._store, symbol)
            future.add_done_callback(self._log_selector_error)
            self._selector_futures[symbol] = future
            self._selector_dirty.discard(symbol)
        if symbol not in self._selector_results:
            return {"state": "pending"}
        return {"state": "complete", "days": self._selector_results[symbol]}

    @staticmethod
    def _log_selector_error(future: Future[dict[str, list[str]]]) -> None:
        if not future.cancelled() and (error := future.exception()) is not None:
            logging.error("Option expiry scan failed: %s", error)

    def minutes(self, symbol: str, expiry: str, day: str) -> list[str]:
        return [minute.strftime("%H:%M") for minute in self._reader.chain_minutes(symbol, expiry, day)]

    def chain(self, symbol: str, at: str, expiry: str, each: str = str(DEFAULT_STRIKES_EACH_SIDE), greeks: str = "0") -> dict:
        chain = self._view.build(symbol, at, expiry, int(each) or None, greeks == "1")
        expiry_lot_size = self._lot_size(symbol, chain["expiry"])
        return {
            **chain, "lot_size": expiry_lot_size,
            "lot_size_is_today_value": expiry_lot_size is not None and self._lot_size_is_today_value(symbol, chain["expiry"]),
        }

    def strategy(self, symbol: str, expiry: str, day: str, entry_time: str, end_time: str,
                 entry_price: str, legs: list[dict]) -> dict:
        if not isinstance(symbol, str) or symbol not in self.symbols():
            raise ValueError("Choose a symbol with saved option data")
        try:
            expiry_day = date.fromisoformat(expiry)
            entry = datetime.strptime(f"{day} {entry_time}", "%Y-%m-%d %H:%M")
            end = datetime.strptime(f"{day} {end_time}", "%Y-%m-%d %H:%M")
        except (TypeError, ValueError):
            raise ValueError("Enter valid dates and times") from None
        if (expiry_day.isoformat() != expiry or entry.strftime("%Y-%m-%d %H:%M") != f"{day} {entry_time}"
                or end.strftime("%Y-%m-%d %H:%M") != f"{day} {end_time}"):
            raise ValueError("Dates must use YYYY-MM-DD and times must use HH:MM")
        if expiry not in self.expiries(symbol):
            raise ValueError("Choose an expiry with saved option data")
        if entry.date() > expiry_day or end < entry:
            raise ValueError("The trading day must not be after expiry and end time must follow entry")
        if entry_price not in ("open", "close"):
            raise ValueError("Entry price must be open or close")
        if not isinstance(legs, list) or not legs:
            raise ValueError("Add at least one option leg")
        positions = []
        conditions = []
        for leg in legs:
            if not isinstance(leg, dict):
                raise ValueError("Each leg must be an object")
            strike, option_type, side, quantity = (leg.get(key) for key in ("strike", "option_type", "side", "quantity"))
            if not isinstance(strike, str) or not strike.strip():
                raise ValueError("Enter a strike or ATM/OTM/ITM selector")
            strike = strike.strip()
            if strike.isascii() and strike.isdecimal():
                resolved_strike = int(strike)
                if resolved_strike <= 0:
                    raise ValueError("Strike must be positive")
            else:
                resolved_strike = StrikeSelector.parse(strike)
                if resolved_strike.needs_delta:
                    raise ValueError("Delta-based strike selection is not supported in the strategy runner")
            if side not in ("buy", "sell") or not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
                raise ValueError("Choose buy or sell and enter a positive whole-number quantity")
            positions.append(Leg(resolved_strike, option_type, quantity if side == "buy" else -quantity))
            conditions.append(leg.get("conditions"))
        if any(condition is not None for condition in conditions):
            from history_option_data.storage.strategy_conditions import run_conditional_strategy

            return run_conditional_strategy(self._reader, symbol, expiry, positions, conditions, entry, end, entry_price)
        frame = self._reader.strategy_pnl_series(symbol, expiry, positions, entry, until=end, entry_price=entry_price)
        if frame.empty:
            raise ValueError("No minutes have complete prices for every leg in the selected range")
        rows = [{"datetime": row.datetime.isoformat(), "pnl": float(row.pnl)}
                for row in frame.itertuples(index=False)]
        if any(not math.isfinite(row["pnl"]) for row in rows):
            raise ValueError("The saved data contains a non-finite P&L value")
        return {"rows": rows}


def make_handler(api: ChainApi):
    routes = {
        "/api/symbols": api.symbols, "/api/expiries": api.expiries, "/api/days": api.days,
        "/api/minutes": api.minutes, "/api/chain": api.chain, "/api/selector": api.selector,
        "/api/config": api.config, "/api/availability": api.availability, "/api/jobs": api.jobs,
        "/api/download-symbols": api.download_symbols, "/api/holidays": api.holidays,
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if not self._valid_host():
                return self._send_json(403, {"error": "Invalid host"})
            url = urlparse(self.path)
            if url.path in ("/", "/index.html"):
                return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            route = routes.get(url.path)
            if route is None:
                return self._send_json(404, {"error": f"unknown path {url.path}"})
            arguments = {name: values[0] for name, values in parse_qs(url.query).items()}
            try:
                api.refresh_if_changed()
                self._send_json(200, route(**arguments))
            except (ValueError, TypeError) as error:
                self._send_json(400, {"error": str(error)})
            except Exception:
                logging.exception("Option chain request failed")
                self._send_json(500, {"error": "Server error; see server log"})

        def do_POST(self):
            host = f"127.0.0.1:{self.server.server_port}"
            if not self._valid_host() or self.headers.get("Origin") != f"http://{host}":
                return self._send_json(403, {"error": "Invalid origin"})
            if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
                return self._send_json(400, {"error": "Expected JSON"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                parts = urlparse(self.path).path.strip("/").split("/")
                limit = 16384 if parts == ["api", "strategy"] else 4096
                if not 0 < length <= limit:
                    raise ValueError("Invalid request length")
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError("Expected a JSON object")
                if parts == ["api", "strategy"]:
                    api.refresh_if_changed()
                    result = api.strategy(**body)
                elif api.queue is None:
                    raise ValueError("Download queue is not configured")
                elif parts == ["api", "jobs"]:
                    result = api.queue.enqueue(body["symbol"], body["start"], body["end"],
                                               body.get("retry_missing_greeks", False),
                                               body.get("force_retry_missing_greeks", False))
                elif len(parts) == 4 and parts[:2] == ["api", "jobs"]:
                    result = api.queue.control(int(parts[2]), parts[3])
                else:
                    return self._send_json(404, {"error": "Unknown path"})
                self._send_json(200, result)
            except (ValueError, TypeError, KeyError, UnicodeDecodeError) as error:
                self._send_json(400, {"error": str(error)})
            except Exception:
                logging.exception("Option download request failed")
                self._send_json(500, {"error": "Server error; see server log"})

        def _valid_host(self) -> bool:
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def _send_json(self, status: int, value) -> None:
            self._send(status, json.dumps(value, default=_plain).encode("utf-8"), "application/json")

        def _send(self, status: int, body: bytes, content_type: str) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    return Handler


def _plain(value):
    """Numpy and pandas scalars that `json` does not know."""
    return value.item() if hasattr(value, "item") else str(value)


def _data_paths(store_dir=None, underlying_dir=None) -> tuple[Path, Path]:
    if store_dir is None or underlying_dir is None:
        from local_runner import run_local

        if (run_local.ROOT / "local.settings.json").exists():
            run_local.load_local_settings()
        else:
            logging.warning("local.settings.json was not found; using LOCAL_RESULTS_DIR from the environment or the local runner's default")
        root = Path(os.environ.get(run_local.RESULTS_DIR_ENV) or run_local.DEFAULT_RESULTS_ROOT)
        if not root.is_absolute():
            root = run_local.ROOT / root
        store_dir = store_dir if store_dir is not None else root / "contracts" / "expiry-data"
        underlying_dir = underlying_dir if underlying_dir is not None else root / "local_runner" / "history"
    return Path(store_dir), Path(underlying_dir)


def build_api(store_dir=None, underlying_dir=None) -> ChainApi:
    from local_runner.run_local import discover_availability_expiries

    store_dir, underlying_dir = _data_paths(store_dir, underlying_dir)
    store = OptionDataStore(store_dir)
    reader = OptionDataReader(store, underlying_dir)
    return ChainApi(reader, OptionChainView(reader), store, fyers_lot_size, lot_size_is_today_value,
                    expiry_discovery=lambda symbol, start, end: discover_availability_expiries(store, symbol, start, end))


def is_running(port: int) -> bool:
    """Whether a chain server already answers on `port`."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/symbols", timeout=2):
            return True
    except OSError:
        return False


def serve(store_dir=None, underlying_dir=None, port: int = DEFAULT_PORT, open_browser: bool = True) -> None:
    store_dir, underlying_dir = _data_paths(store_dir, underlying_dir)
    url = f"http://127.0.0.1:{port}/"
    if is_running(port):
        try:
            with urllib.request.urlopen(f"{url}api/config", timeout=2) as response:
                config = json.load(response)
        except (OSError, ValueError):
            raise RuntimeError(f"Cannot verify the configuration of the server at {url}") from None
        expected = {"service": "option-chain-viewer", "store": str(Path(store_dir).resolve()),
                    "underlying": str(Path(underlying_dir).resolve())}
        if any(config.get(key) != value for key, value in expected.items()):
            raise RuntimeError(f"The server at {url} uses different or unverifiable data paths")
        print(f"Option chain viewer is already running at {url}")
        if open_browser:
            webbrowser.open(url)
        return
    from local_runner.option_download import run_download

    api = build_api(store_dir, underlying_dir)
    try:
        server = HTTPServer(("127.0.0.1", port), make_handler(api))
        try:
            queue = DownloadQueue(store_dir, underlying_dir, run_download)
            api.queue = queue
            try:
                print(f"Option chain viewer at {url} (Ctrl+C to stop)")
                if open_browser:
                    webbrowser.open(url)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
            finally:
                queue.close()
        finally:
            server.server_close()
    finally:
        api.close()


if __name__ == "__main__":
    try:  # use the OS certificate store when a corporate proxy re-signs HTTPS (needed for the lot size download)
        import truststore

        truststore.inject_into_ssl()
    except ImportError:
        pass
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--store", type=Path)
    parser.add_argument("--underlying", type=Path)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true")
    options = parser.parse_args()
    serve(options.store, options.underlying, options.port, not options.no_browser)
