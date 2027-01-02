"""Local web page that browses the option chain minute by minute, reading the saved parquet files through DuckDB.

    python -m history_option_data.storage.chain_server [--store DIR] [--underlying DIR] [--port 8765]

Open http://127.0.0.1:8765/ . The viewer serves the browser and routes long-running calculations to a separate
loopback service. Access to each shared reader is serialized.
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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from datetime import date, timedelta
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import RLock
from time import monotonic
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
from history_option_data.storage.chain_jobs import AvailabilityChecks, SelectorScans
from history_option_data.storage.strategy_request import StrategyWindow, check_entry_price, parse_legs
from history_option_data.storage.strategy_engine.market_api import HistoricalCandleStreams
from history_option_data.storage.strategy_engine.runs import ResearchRuns
from history_option_data.storage.strategy_engine.definitions import StrategyDefinitions
from history_option_data.storage.strategy_engine.journal import ResearchJournal
from history_option_data.storage.strategy_engine.models import MarketEvent, json_object
from history_option_data.storage.strategy_engine.simulation import advance_simulation
from history_option_data.symbols import to_fyers_symbol
from schedulers.market_calendar import MarketCalendar
from utils.env_config import EnvConfig

VIEWER_DIR = Path(__file__).with_name("chain_viewer")
STATIC_CONTENT_TYPES = {".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8"}
# Every stylesheet and script in the viewer folder is served under /static/; nothing else in it is.
STATIC_TYPES = {
    f"/static/{path.name}": STATIC_CONTENT_TYPES[path.suffix]
    for path in sorted(VIEWER_DIR.iterdir()) if path.suffix in STATIC_CONTENT_TYPES
}
VENDOR_DIR = VIEWER_DIR / "node_modules"
# Served under /vendor/ from the npm packages installed in the viewer folder (npm ci).
VENDOR_ASSETS = (
    "bootstrap/dist/css/bootstrap.min.css",
    "bootstrap/dist/js/bootstrap.bundle.min.js",
    "jquery/dist/jquery.min.js",
    "bootstrap-table/dist/bootstrap-table.min.css",
    "bootstrap-table/dist/bootstrap-table.min.js",
    "bootstrap-table/dist/extensions/filter-control/bootstrap-table-filter-control.min.css",
    "bootstrap-table/dist/extensions/filter-control/bootstrap-table-filter-control.min.js",
)
VENDOR_FILES = {f"/vendor/{Path(asset).name}": VENDOR_DIR / asset for asset in VENDOR_ASSETS}
DEFAULT_PORT = 8765
SYMBOL_PRIORITY = {to_fyers_symbol(name): index for index, name in enumerate(("NIFTY", "BANKNIFTY"))}
CALCULATION_GET = {
    "/api/selector", "/api/availability", "/api/market-regime", "/api/market-regime-symbols",
    "/api/market-regime-expiries", "/api/research-stream-event", "/api/research-runs",
    "/api/research-run", "/api/research-run-series", "/api/research-run-status",
}
CALCULATION_POST = {
    "/api/strategy", "/api/strategy-backtests", "/api/research-execution", "/api/research-streams",
    "/api/research-streams/close", "/api/research-runs", "/api/research-runs/control",
    "/api/research-runs/delete", "/api/research-decisions",
}
GENERAL_CALCULATION_GET = {
    "/api/selector", "/api/availability", "/api/market-regime", "/api/market-regime-symbols",
    "/api/market-regime-expiries",
}


def _ordered_symbols(symbols: Iterable[str]) -> list[str]:
    return sorted(symbols, key=lambda symbol: (SYMBOL_PRIORITY.get(symbol, len(SYMBOL_PRIORITY)), symbol))


class ChainApi:
    """The queries behind the page, one method per route. Each returns something `json.dumps` can write."""

    def __init__(
        self, reader: OptionDataReader, view: OptionChainView, store: OptionDataStore,
        lot_size: Callable[[str, str], Optional[int]] = lambda symbol, expiry: None,
        lot_size_is_today_value: Callable[[str, str], bool] = lambda symbol, expiry: False,
        expiry_discovery: Callable[[str, str, str], dict] | None = None,
        research_journal: Path | None = None,
    ):
        self._reader, self._view, self._store, self._lot_size = reader, view, store, lot_size
        self._lot_size_is_today_value = lot_size_is_today_value
        self.queue: DownloadQueue | None = None
        self._queue_snapshot: list[tuple[int, str, int]] | None = None
        self._queue_snapshot_provider: Callable[[], list[tuple[int, str, int]]] | None = None
        self._availability = AvailabilityChecks(store, expiry_discovery)
        self._selectors = SelectorScans(store)
        self._research_streams = HistoricalCandleStreams(reader.underlying_dir, store.root)
        self._research_runs = ResearchRuns(research_journal if research_journal is not None
                                           else store.root / ".strategy_research.sqlite",
                                           underlying=reader.underlying_dir, store_root=store.root)
        self._execution_journal = None
        self._strategy_definitions = StrategyDefinitions(self._research_runs.path)

    def refresh_if_changed(self) -> None:
        if self.queue is not None:
            snapshot = [(job["id"], job["state"], job["calls"]) for job in self.queue.jobs()]
        elif self._queue_snapshot_provider is not None:
            snapshot = self._queue_snapshot_provider()
        else:
            return
        if snapshot != self._queue_snapshot:
            self._reader.clear_cache()
            previous_states = None if self._queue_snapshot is None else [
                (job_id, state) for job_id, state, _ in self._queue_snapshot
            ]
            if previous_states != [(job_id, state) for job_id, state, _ in snapshot]:
                self._selectors.discard_all()
            else:
                self._selectors.mark_stale()
            self._queue_snapshot = snapshot

    def config(self) -> dict:
        from utils.download_config import load_download_settings

        underlying = self._reader.underlying_dir
        settings = load_download_settings()
        return {"service": "option-chain-viewer", "strategy_conditions": True, "store": str(self._store.root.resolve()),
                "underlying": str(underlying.resolve()) if underlying else None,
                "research_journal": str(self._research_runs.path.resolve()),
                "download": {name: settings[name] for name in ("retry_missing_greeks", "force_retry_missing_greeks")}}

    def download_settings(self) -> dict:
        from utils.download_config import load_download_settings

        return {"settings": load_download_settings(), "storage": "user-overrides-v1"}

    def update_download_settings(self, settings: dict, previous: dict) -> dict:
        from utils.download_config import save_download_settings

        return {"settings": save_download_settings(settings, previous)}

    def reset_download_settings(self, previous: dict) -> dict:
        from utils.download_config import reset_download_settings

        return {"settings": reset_download_settings(previous)}

    def holidays(self) -> list[str]:
        return MarketCalendar.NSE_HOLIDAYS

    def availability(self, symbol: str, start: str, end: str, local: str = "0",
                     greek_strikes_each_side: str = str(catalog.DEFAULT_GREEK_STRIKES_EACH_SIDE)) -> dict:
        symbol, start, end = validate_request(symbol, start, end, historical_only=False)
        if local not in ("0", "1"):
            raise ValueError("Invalid availability mode")
        if not greek_strikes_each_side.isascii() or not greek_strikes_each_side.isdecimal():
            raise ValueError("Greek strike count must be a non-negative integer")
        underlying = self._reader.underlying_dir
        if underlying is None:
            raise ValueError("Underlying data directory is not configured")
        return self._availability.poll(underlying, to_fyers_symbol(symbol), start, end, local, int(greek_strikes_each_side))

    def close(self) -> None:
        self._research_runs.close()
        self._availability.close()
        self._selectors.close()
        self._research_streams.close()

    def research_stream(self, symbol: str, start: str, end: str, interval: str = "5",
                        kind: str = "historical_candles", configuration: dict | None = None) -> dict:
        symbol, start, end = validate_request(symbol, start, end)
        if interval not in ("1", "5", "15", "30", "60"):
            raise ValueError("Interval must be 1, 5, 15, 30, or 60 minutes")
        if (date.fromisoformat(end) - date.fromisoformat(start)).days > 365:
            raise ValueError("Research streams are limited to 366 calendar days")
        if kind == "historical_options" and (date.fromisoformat(end) - date.fromisoformat(start)).days > 50:
            raise ValueError("Option backtests are limited to 51 calendar days")
        return self._research_streams.create(to_fyers_symbol(symbol), start, end, int(interval), kind, configuration)

    def strategy_definitions(self) -> dict:
        return self._strategy_definitions.list()

    def save_strategy_definition(self, **body) -> dict:
        return self._strategy_definitions.save(**body)

    def start_builder_run(self, server_url: str, **body) -> dict:
        return self._research_runs.start_builder(server_url, **body)

    def research_execution(self, run_id: str, stream_id: str, after: str) -> dict:
        if not self._research_runs.path.exists():
            raise ValueError("No saved run for execution")
        if self._execution_journal is None:
            # Opening the journal creates its schema, so it is opened once and reused for every bar.
            self._execution_journal = ResearchJournal(self._research_runs.path)
        journal = self._execution_journal
        profile = journal.snapshot(run_id)["profile"]
        if profile["source"] != self._research_streams.source(stream_id):
            raise ValueError("Execution stream does not match the saved run")
        result = self._research_streams.poll(stream_id, after)
        if result["status"] != "event":
            raise ValueError("Execution requires the next completed market event")
        event = MarketEvent.from_dict(result["event"])
        snapshot = journal.execute(run_id, result["source_id"], event,
                                   lambda previous, orders, config: advance_simulation(event, previous, orders, config))
        prepared = MarketEvent(event.sequence, event.event_id, event.as_of, event.kind,
                               json_object({**event.data, "execution": snapshot}))
        return {"event": prepared.to_dict()}

    def research_stream_event(self, stream_id: str, after: str = "0") -> dict:
        return self._research_streams.poll(stream_id, after)

    def close_research_stream(self, stream_id: str) -> dict:
        return self._research_streams.release(stream_id)

    def research_runs(self) -> dict:
        return self._research_runs.list()

    def research_run(self, run_id: str, after: str = "0", limit: str = "100", include_options: str = "1",
                     trading_date: str = "", positions_cursor: str = "", trading_dates: str = "") -> dict:
        return self._research_runs.report(run_id, after, limit, include_options, trading_date, positions_cursor,
                                          trading_dates)

    def research_run_status(self, run_id: str) -> dict:
        return self._research_runs.status(run_id)

    def research_decisions(self, **settings) -> dict:
        return self._research_runs.decision_table(**settings)

    def research_series(self, run_id: str) -> dict:
        return self._research_runs.series(run_id)

    def start_research_run(self, server_url: str, **settings) -> dict:
        return self._research_runs.start(server_url, **settings)

    def control_research_run(self, server_url: str, run_id: str, action: str) -> dict:
        return self._research_runs.control(server_url, run_id, action)

    def delete_research_run(self, run_id: str) -> dict:
        return self._research_runs.delete(run_id)

    def jobs(self) -> list[dict]:
        if self.queue is None:
            raise ValueError("Download queue is not configured")
        return self.queue.jobs()

    def retry_details(self, job_id: str, offset: str = "0", limit: str = "100",
                      sort: str = "expiry", order: str = "asc", selected: str = "{}",
                      distinct: str = "") -> dict:
        if self.queue is None:
            raise ValueError("Download queue is not configured")
        if any(not isinstance(value, str) or not value.isascii() or not value.isdecimal()
               for value in (job_id, offset, limit)):
            raise ValueError("Invalid retry details page")
        selections = json.loads(selected)
        return self.queue.retry_details(int(job_id), int(offset), int(limit), sort=sort, order=order,
                                        selected=selections, distinct=distinct)

    def contract_events(self, job_id: str, offset: str = "0", limit: str = "100",
                        sort: str = "event_time", order: str = "desc", selected: str = "{}",
                        distinct: str = "", **filters: str) -> dict:
        if self.queue is None:
            raise ValueError("Download queue is not configured")
        if any(not isinstance(value, str) or not value.isascii() or not value.isdecimal()
               for value in (job_id, offset, limit)):
            raise ValueError("Invalid contract event page")
        selections = json.loads(selected)
        if not isinstance(selections, dict):
            raise ValueError("Invalid contract event selections")
        return self.queue.contract_events(int(job_id), int(offset), int(limit), sort=sort, order=order,
                                          filters={key: value for key, value in filters.items() if value},
                                          selected=selections, distinct=distinct)

    def _saved_symbols(self) -> set[str]:
        return {unquote(path.name.removeprefix("symbol=")) for path in self._store.history_root.glob("symbol=*")}

    def symbols(self) -> list[str]:
        """Symbols with at least one expiry the chain can be drawn for."""
        return _ordered_symbols(symbol for symbol in self._saved_symbols() if self.expiries(symbol))

    def download_symbols(self) -> list[str]:
        configured = {to_fyers_symbol(symbol.upper()) for symbol in EnvConfig.watchlist_symbols()}
        return _ordered_symbols(configured | self._saved_symbols())

    def market_regime_symbols(self) -> list[str]:
        underlying = self._reader.underlying_dir
        symbols = set(self.download_symbols())
        if underlying is not None:
            for folder in underlying.glob("symbol=*"):
                if any((folder / "interval=1").glob("year=*/month=*/part-*.parquet")):
                    symbols.add(unquote(folder.name.removeprefix("symbol=")))
        return _ordered_symbols(symbols)

    def market_regime_expiries(self, symbol: str, start: str, end: str) -> dict:
        symbol, start, end = validate_request(symbol, start, end)
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if (last - first).days > 365:
            raise ValueError("Market regime replay is limited to 366 calendar days")
        from history_option_data.storage.market_regime.derivative_adapter import HistoricalDerivativeAdapter

        return HistoricalDerivativeAdapter(self._store, to_fyers_symbol(symbol)).available_expiries(first, last)

    def market_regime(self, symbol: str, start: str, end: str, interval: str = "5", mode: str = "run",
                      futures_expiry: str = "", option_expiry: str = "", spot_only: str = "0") -> dict:
        symbol, start, end = validate_request(symbol, start, end)
        if interval not in ("1", "5", "15", "30", "60"):
            raise ValueError("Interval must be 1, 5, 15, 30, or 60 minutes")
        if mode not in ("run", "check", "saved"):
            raise ValueError("Invalid market regime mode")
        if spot_only not in ("0", "1"):
            raise ValueError("spot_only must be 0 or 1")
        if spot_only == "1" and (futures_expiry or option_expiry):
            raise ValueError("Spot-only replay cannot select derivative expiries")
        for value in (futures_expiry, option_expiry):
            if value:
                try:
                    parsed = date.fromisoformat(value)
                except ValueError:
                    raise ValueError("Expiry dates must use YYYY-MM-DD") from None
                if parsed.isoformat() != value:
                    raise ValueError("Expiry dates must use YYYY-MM-DD")
        minutes = int(interval)
        first, last = date.fromisoformat(start), date.fromisoformat(end)
        if (last - first).days > 365:
            raise ValueError("Market regime replay is limited to 366 calendar days")
        if self._reader.underlying_dir is None:
            raise ValueError("Underlying data directory is not configured")
        try:
            from history_option_data.storage.market_regime.context import VixContext
            from history_option_data.storage.market_regime.benchmark import RegimeBenchmark
            from history_option_data.storage.market_regime.derivative_adapter import HistoricalDerivativeAdapter
            from history_option_data.storage.market_regime.derivative_context import FuturesVwapContext, OptionInterestContext
            from history_option_data.storage.market_regime.data_adapter import HistoricalCandleAdapter, HistoricalCandlesNotFound
            from history_option_data.storage.market_regime.replay import MarketRegimeReplay
            from history_option_data.storage.strategy_availability import StrategyAvailabilityStore
        except ModuleNotFoundError as error:
            if error.name == "tradingview_indicators":
                raise ValueError("Install the local requirements to use market regime replay") from error
            raise
        symbol = to_fyers_symbol(symbol)
        engine = MarketRegimeReplay()
        profile = {"version": 2, "interval": minutes, "config": asdict(engine.config),
                   "requirements": engine.availability.definitions(),
                   "underlying": str(self._reader.underlying_dir.resolve()),
                   "futures_expiry": futures_expiry or None, "option_expiry": option_expiry or None}
        if spot_only == "1":
            profile["spot_only"] = True
        availability_store = StrategyAvailabilityStore(self._store.root)
        if mode == "saved":
            days = availability_store.load("market_regime", symbol, profile, start, end)
            return {"symbol": symbol, "start": start, "end": end, "interval": minutes, "rows": [],
                    "availability": {"source": "saved", "requirements": profile["requirements"], "days": days}}
        warmup_sessions = math.ceil(engine.config.warmup_bars / (375 // minutes))
        history_start = first - timedelta(days=max(30, 3 * warmup_sessions + 7))
        adapter = HistoricalCandleAdapter(self._reader.underlying_dir)
        try:
            frame = adapter.read(symbol, history_start, last)
        except HistoricalCandlesNotFound:
            import pandas as pd

            frame = pd.DataFrame({"datetime": pd.Series(dtype="datetime64[ns]"),
                                  **{name: pd.Series(dtype="float64") for name in ("open", "high", "low", "close")}})
        context, futures, options = None, None, None
        if spot_only == "0":
            try:
                vix_data = adapter.read("NSE:INDIAVIX-INDEX", first - timedelta(days=400), last)
            except HistoricalCandlesNotFound:
                vix_data = None
            context = VixContext(vix_data, engine.config.vix_lookback, engine.config.vix_max_lag_seconds) if vix_data is not None else None
            derivatives = HistoricalDerivativeAdapter(self._store, symbol)
            futures = FuturesVwapContext(derivatives.futures(history_start, last, futures_expiry or None))
            options = OptionInterestContext(derivatives.options(first, last, minutes, option_expiry or None), minutes)
        periods = engine.run(frame, symbol, history_start, first, last, context, minutes,
                             check_only=mode == "check", include_invalid=True, futures=futures, options=options)
        if mode == "check":
            assessments = [(row["as_of"], row["assessment"]) for row in periods]
            rows = []
        else:
            assessments = [(row["as_of"], {"valid": row["data_quality"]["core_valid"],
                                           "checks": row["data_quality"]["requirements"]}) for row in periods]
            rows = [row for row in periods if row["data_quality"]["core_valid"]]
        days = engine.availability.summarize(assessments)
        checked_at = availability_store.save("market_regime", symbol, profile, days)
        benchmark = None if mode == "check" else RegimeBenchmark().build(
            periods, engine.aggregator.aggregate(frame, first, last, 1), days, minutes,
        )
        return {"symbol": symbol, "start": start, "end": end, "interval": minutes, "rows": rows,
                "availability": {"source": "fresh", "checked_at": checked_at,
                                 "requirements": profile["requirements"], "days": days},
                "benchmark": benchmark}

    def expiries(self, symbol: str) -> list[str]:
        """Saved expiries that have IV and Greeks, which the chain needs."""
        return [expiry for expiry in self._reader.expiries(symbol) if self._reader.has_greeks(symbol, expiry)]

    def days(self, symbol: str, expiry: str) -> list[str]:
        return [day.isoformat() for day in self._reader.trading_days(symbol, expiry)]

    def selector(self, symbol: str) -> dict:
        if not isinstance(symbol, str) or symbol not in self._saved_symbols():
            raise ValueError("Unknown symbol")
        return self._selectors.poll(symbol)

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
        window = StrategyWindow.parse(expiry, day, entry_time, end_time)
        if expiry not in self.expiries(symbol):
            raise ValueError("Choose an expiry with saved option data")
        window.check_order()
        check_entry_price(entry_price)
        positions, conditions = parse_legs(legs)
        entry, end = window.entry, window.end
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


class ViewerHTTPServer(ThreadingHTTPServer):
    request_queue_size = 128


def make_handler(api: ChainApi, calculation_service=None, general_api: ChainApi | None = None):
    api_lock = RLock()
    general_lock = RLock()
    routes = {
        "/api/symbols": api.symbols, "/api/expiries": api.expiries, "/api/days": api.days,
        "/api/minutes": api.minutes, "/api/chain": api.chain, "/api/selector": api.selector,
        "/api/config": api.config, "/api/download-settings": api.download_settings,
        "/api/availability": api.availability, "/api/jobs": api.jobs,
        "/api/retry-details": api.retry_details,
        "/api/download-symbols": api.download_symbols, "/api/holidays": api.holidays,
        "/api/contract-events": api.contract_events,
        "/api/market-regime": api.market_regime,
        "/api/market-regime-symbols": api.market_regime_symbols,
        "/api/market-regime-expiries": api.market_regime_expiries,
        "/api/research-stream-event": api.research_stream_event,
        "/api/research-runs": api.research_runs,
        "/api/research-run": api.research_run,
        "/api/research-run-series": api.research_series,
        "/api/research-run-status": api.research_run_status,
        "/api/strategy-definitions": api.strategy_definitions,
    }
    if general_api is not None:
        routes.update({
            "/api/selector": general_api.selector, "/api/availability": general_api.availability,
            "/api/market-regime": general_api.market_regime,
            "/api/market-regime-symbols": general_api.market_regime_symbols,
            "/api/market-regime-expiries": general_api.market_regime_expiries,
        })

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            if not self._valid_host():
                return self._send_json(403, {"error": "Invalid host"})
            url = urlparse(self.path)
            if url.path in ("/", "/index.html"):
                return self._send(200, (VIEWER_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
            if url.path in STATIC_TYPES:
                return self._send(200, (VIEWER_DIR / Path(url.path).name).read_bytes(), STATIC_TYPES[url.path])
            if url.path in VENDOR_FILES:
                try:
                    content = VENDOR_FILES[url.path].read_bytes()
                except FileNotFoundError:
                    return self._send(503, b"Viewer dependencies are missing; run npm ci in chain_viewer.",
                                      "text/plain; charset=utf-8")
                return self._send(200, content, STATIC_CONTENT_TYPES[VENDOR_FILES[url.path].suffix])
            if calculation_service is not None and url.path == "/api/calculation-status":
                try:
                    return self._send_json(200, calculation_service.status())
                except RuntimeError as error:
                    return self._send_json(503, {"error": str(error)})
            if calculation_service is not None and url.path in CALCULATION_GET:
                return self._proxy()
            route = routes.get(url.path)
            if route is None:
                return self._send_json(404, {"error": f"unknown path {url.path}"})
            arguments = {name: values[0] for name, values in parse_qs(url.query).items()}
            try:
                target = general_api if general_api is not None and url.path in GENERAL_CALCULATION_GET else api
                lock = general_lock if target is general_api and general_api is not None else api_lock
                with lock:
                    target.refresh_if_changed()
                    result = route(**arguments)
                    if calculation_service is not None and url.path == "/api/config":
                        result["calculation_pid"] = calculation_service.pid
                self._send_json(200, result)
            except (ValueError, TypeError) as error:
                self._send_json(400, {"error": str(error)})
            except Exception:
                logging.exception("Option chain request failed")
                self._send_json(500, {"error": "Server error; see server log"})

        def do_POST(self):
            host = f"127.0.0.1:{self.server.server_port}"
            if not self._valid_host() or self.headers.get("Origin") != f"http://{host}":
                # Unread request bytes can reset the rejection response on Windows.
                self._drain_rejected_body()
                return self._send_json(403, {"error": "Invalid origin"})
            if self.headers.get_content_type() != "application/json" or self.headers.get("Transfer-Encoding"):
                return self._send_json(400, {"error": "Expected JSON"})
            try:
                length = int(self.headers.get("Content-Length", "0"))
                parts = urlparse(self.path).path.strip("/").split("/")
                limit = (4 * 1024 * 1024 if parts in (["api", "contract-events"], ["api", "retry-details"],
                                                      ["api", "research-decisions"]) else
                         65536 if parts in (["api", "strategy-definitions"], ["api", "strategy-backtests"]) else
                         16384 if parts == ["api", "strategy"] else 4096)
                if not 0 < length <= limit:
                    raise ValueError("Invalid request length")
                raw_body = self.rfile.read(length)
                body = json.loads(raw_body)
                if not isinstance(body, dict):
                    raise ValueError("Expected a JSON object")
                if calculation_service is not None and urlparse(self.path).path in CALCULATION_POST:
                    return self._proxy(raw_body)
                target = general_api if general_api is not None and parts == ["api", "strategy"] else api
                lock = general_lock if target is general_api and general_api is not None else api_lock
                with lock:
                    result = self._post_result(parts, body, target)
                if result is None:
                    return self._send_json(404, {"error": "Unknown path"})
                self._send_json(200, result)
            except (ValueError, TypeError, KeyError, UnicodeDecodeError) as error:
                self._send_json(400, {"error": str(error)})
            except Exception:
                logging.exception("Option download request failed")
                self._send_json(500, {"error": "Server error; see server log"})

        def _proxy(self, body: bytes | None = None) -> None:
            calculation_service.begin_request()
            try:
                request = urllib.request.Request(
                    calculation_service.url + self.path, data=body,
                    headers={"Content-Type": "application/json", "Origin": calculation_service.url},
                )
                try:
                    with urllib.request.urlopen(request, timeout=600) as response:
                        status, content, content_type = response.status, response.read(), response.headers.get_content_type()
                except urllib.error.HTTPError as error:
                    with error:
                        status, content, content_type = error.code, error.read(), error.headers.get_content_type()
                except (urllib.error.URLError, TimeoutError, OSError) as error:
                    logging.error("Calculation service request failed: %s", error)
                    return self._send_json(503, {"error": "Calculation service unavailable; see server log"})
                self._send(status, content, content_type)
            finally:
                calculation_service.end_request()

        def _post_result(self, parts: list[str], body: dict, api: ChainApi):
            """The JSON answer of a POST route, or None when the path is unknown."""
            if parts == ["api", "strategy"]:
                api.refresh_if_changed()
                return api.strategy(**body)
            if parts == ["api", "strategy-definitions"]:
                return api.save_strategy_definition(**body)
            if parts == ["api", "strategy-backtests"]:
                return api.start_builder_run(f"http://127.0.0.1:{self.server.server_port}", **body)
            if parts == ["api", "research-execution"]:
                return api.research_execution(**body)
            if parts == ["api", "research-streams"]:
                return api.research_stream(**body)
            if parts == ["api", "research-streams", "close"]:
                return api.close_research_stream(**body)
            if parts == ["api", "research-runs"]:
                return api.start_research_run(f"http://127.0.0.1:{self.server.server_port}", **body)
            if parts == ["api", "research-runs", "control"]:
                return api.control_research_run(f"http://127.0.0.1:{self.server.server_port}", **body)
            if parts == ["api", "research-runs", "delete"]:
                return api.delete_research_run(**body)
            if parts == ["api", "contract-events"]:
                return api.contract_events(**body)
            if parts == ["api", "retry-details"]:
                return api.retry_details(**body)
            if parts == ["api", "research-decisions"]:
                return api.research_decisions(**body)
            if parts == ["api", "download-settings"]:
                return api.update_download_settings(**body)
            if parts == ["api", "download-settings", "reset"]:
                return api.reset_download_settings(**body)
            if api.queue is None:
                raise ValueError("Download queue is not configured")
            if parts == ["api", "jobs"]:
                defaults = api.config()["download"]
                return api.queue.enqueue(body["symbol"], body["start"], body["end"],
                                         body.get("retry_missing_greeks", defaults["retry_missing_greeks"]),
                                         body.get("force_retry_missing_greeks", defaults["force_retry_missing_greeks"]))
            if len(parts) == 4 and parts[:2] == ["api", "jobs"]:
                if parts[3] == "retry-failed":
                    return api.queue.retry_failed(int(parts[2]))
                return api.queue.control(int(parts[2]), parts[3])
            return None

        def _valid_host(self) -> bool:
            return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

        def _drain_rejected_body(self) -> None:
            length = self.headers.get("Content-Length", "")
            if (self.headers.get("Transfer-Encoding") or not length.isascii() or not length.isdecimal()
                    or len(length) > 7 or int(length) > 4 * 1024 * 1024):
                return
            remaining = int(length)
            deadline = monotonic() + 0.2
            original_timeout = self.connection.gettimeout()
            try:
                while remaining and (wait := deadline - monotonic()) > 0:
                    self.connection.settimeout(wait)
                    chunk = self.rfile.read1(min(remaining, 8192))
                    if not chunk:
                        break
                    remaining -= len(chunk)
            except (TimeoutError, ConnectionError) as error:
                logging.warning("Could not drain rejected request body: %s", error)
            finally:
                self.connection.settimeout(original_timeout)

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
        from local_runner.results_paths import ResultsPaths

        if (run_local.ROOT / "local.settings.json").exists():
            run_local.load_local_settings()
        else:
            logging.warning("local.settings.json was not found; using LOCAL_RESULTS_DIR from the environment or the local runner's default")
        paths = ResultsPaths.from_environment(run_local.ROOT)
        store_dir = store_dir if store_dir is not None else paths.option_data_dir
        underlying_dir = underlying_dir if underlying_dir is not None else paths.history_cache_dir
    return Path(store_dir), Path(underlying_dir)


def build_api(store_dir=None, underlying_dir=None, research_journal: Path | None = None) -> ChainApi:
    from local_runner.run_local import discover_availability_expiries

    store_dir, underlying_dir = _data_paths(store_dir, underlying_dir)
    store = OptionDataStore(store_dir)
    reader = OptionDataReader(store, underlying_dir)
    return ChainApi(reader, OptionChainView(reader), store, fyers_lot_size, lot_size_is_today_value,
                    expiry_discovery=lambda symbol, start, end: discover_availability_expiries(store, symbol, start, end),
                    research_journal=research_journal)


def is_running(port: int) -> bool:
    """Whether a chain server already answers on `port`."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/symbols", timeout=2):
            return True
    except OSError:
        return False


def serve(store_dir=None, underlying_dir=None, port: int = DEFAULT_PORT, open_browser: bool = True,
          research_journal: Path | None = None) -> None:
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
        if research_journal is not None:
            expected["research_journal"] = str(research_journal.resolve())
        if any(config.get(key) != value for key, value in expected.items()):
            raise RuntimeError(f"The server at {url} uses different or unverifiable data paths")
        print(f"Option chain viewer is already running at {url}")
        if open_browser:
            webbrowser.open(url)
        return
    from local_runner.option_download import run_download
    from brokers.fyers_rate_limit import load_settings
    from history_option_data.storage.calculation_service import CalculationService

    api = build_api(store_dir, underlying_dir, research_journal)
    try:
        server = ViewerHTTPServer(("127.0.0.1", port), make_handler(api))
        try:
            with ThreadPoolExecutor(max_workers=load_settings()["max_in_flight"],
                                    thread_name_prefix="option-contract") as executor:
                queue = DownloadQueue(store_dir, underlying_dir, partial(run_download, contract_executor=executor))
                api.queue = queue
                try:
                    calculations = CalculationService(store_dir, underlying_dir, research_journal)
                    try:
                        server.RequestHandlerClass = make_handler(api, calculations)
                        print(f"Option chain viewer at {url} (Ctrl+C to stop)")
                        if open_browser:
                            webbrowser.open(url)
                        try:
                            server.serve_forever()
                        except KeyboardInterrupt:
                            pass
                    finally:
                        calculations.close()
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
    parser.add_argument("--research-journal", type=Path, help="Local SQLite journal file for UI research runs")
    options = parser.parse_args()
    serve(options.store, options.underlying, options.port, not options.no_browser, options.research_journal)
