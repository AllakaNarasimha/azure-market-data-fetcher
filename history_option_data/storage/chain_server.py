"""Local web page that browses the option chain minute by minute, reading the saved parquet files through DuckDB.

    python -m history_option_data.storage.chain_server [--store DIR] [--underlying DIR] [--port 8765]

Open http://127.0.0.1:8765/ . Nothing is pre-built: the page asks this server for one minute at a time and the
answer is the `OptionChainView.build` object, so the browser only draws it. The server is single-threaded on
purpose, because the reader shares one DuckDB connection and one in-memory day cache.
"""
import argparse
import json
import sys
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Callable, Optional
from urllib.parse import parse_qs, unquote, urlparse

if __name__ == "__main__":  # run as a plain file (for example from the editor), the repo root is not on the path yet
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from history_option_data.storage.duckdb_reader import OptionDataReader
from history_option_data.storage.lot_size import fyers_lot_size, lot_size_is_today_value
from history_option_data.storage.option_chain_view import DEFAULT_STRIKES_EACH_SIDE, OptionChainView
from history_option_data.storage.store import OptionDataStore

PAGE = Path(__file__).with_name("chain_viewer.html")
DEFAULT_STORE = Path("results") / "contracts" / "expiry-data"
DEFAULT_UNDERLYING = Path("results") / "local_runner" / "history"
DEFAULT_PORT = 8765


class ChainApi:
    """The queries behind the page, one method per route. Each returns something `json.dumps` can write."""

    def __init__(
        self, reader: OptionDataReader, view: OptionChainView, store: OptionDataStore,
        lot_size: Callable[[str, str], Optional[int]] = lambda symbol, expiry: None,
        lot_size_is_today_value: Callable[[str, str], bool] = lambda symbol, expiry: False,
    ):
        self._reader, self._view, self._store, self._lot_size = reader, view, store, lot_size
        self._lot_size_is_today_value = lot_size_is_today_value

    def symbols(self) -> list[str]:
        """Symbols with at least one expiry the chain can be drawn for."""
        found = sorted(unquote(path.name.removeprefix("symbol=")) for path in self._store.history_root.glob("symbol=*"))
        return [symbol for symbol in found if self.expiries(symbol)]

    def expiries(self, symbol: str) -> list[str]:
        """Saved expiries that have IV and Greeks, which the chain needs."""
        return [expiry for expiry in self._reader.expiries(symbol) if self._reader.has_greeks(symbol, expiry)]

    def days(self, symbol: str, expiry: str) -> list[str]:
        return [day.isoformat() for day in self._reader.trading_days(symbol, expiry)]

    def minutes(self, symbol: str, expiry: str, day: str) -> list[str]:
        return [minute.strftime("%H:%M") for minute in self._reader.chain_minutes(symbol, expiry, day)]

    def chain(self, symbol: str, at: str, expiry: str, each: str = str(DEFAULT_STRIKES_EACH_SIDE), greeks: str = "0") -> dict:
        chain = self._view.build(symbol, at, expiry, int(each) or None, greeks == "1")
        expiry_lot_size = self._lot_size(symbol, chain["expiry"])
        return {
            **chain, "lot_size": expiry_lot_size,
            "lot_size_is_today_value": expiry_lot_size is not None and self._lot_size_is_today_value(symbol, chain["expiry"]),
        }


def make_handler(api: ChainApi):
    routes = {
        "/api/symbols": api.symbols, "/api/expiries": api.expiries, "/api/days": api.days,
        "/api/minutes": api.minutes, "/api/chain": api.chain,
    }

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urlparse(self.path)
            if url.path in ("/", "/index.html"):
                return self._send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
            route = routes.get(url.path)
            if route is None:
                return self._send_json(404, {"error": f"unknown path {url.path}"})
            arguments = {name: values[0] for name, values in parse_qs(url.query).items()}
            try:
                self._send_json(200, route(**arguments))
            except (ValueError, TypeError) as error:
                self._send_json(400, {"error": str(error)})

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


def build_api(store_dir=DEFAULT_STORE, underlying_dir=DEFAULT_UNDERLYING) -> ChainApi:
    store = OptionDataStore(store_dir)
    reader = OptionDataReader(store, underlying_dir)
    return ChainApi(reader, OptionChainView(reader), store, fyers_lot_size, lot_size_is_today_value)


def is_running(port: int) -> bool:
    """Whether a chain server already answers on `port`."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/symbols", timeout=2):
            return True
    except OSError:
        return False


def serve(store_dir=DEFAULT_STORE, underlying_dir=DEFAULT_UNDERLYING, port: int = DEFAULT_PORT, open_browser: bool = True) -> None:
    url = f"http://127.0.0.1:{port}/"
    if is_running(port):
        print(f"Option chain viewer is already running at {url}")
        if open_browser:
            webbrowser.open(url)
        return
    server = HTTPServer(("127.0.0.1", port), make_handler(build_api(store_dir, underlying_dir)))
    print(f"Option chain viewer at {url} (Ctrl+C to stop)")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    try:  # use the OS certificate store when a corporate proxy re-signs HTTPS (needed for the lot size download)
        import truststore

        truststore.inject_into_ssl()
    except ImportError:
        pass
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--store", default=DEFAULT_STORE)
    parser.add_argument("--underlying", default=DEFAULT_UNDERLYING)
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--no-browser", action="store_true")
    options = parser.parse_args()
    serve(options.store, options.underlying, options.port, not options.no_browser)
