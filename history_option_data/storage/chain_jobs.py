"""Background scans behind the viewer: each one runs on its own single worker and keeps its own result cache.

Routes poll them: the first request starts the scan and answers `pending`, a later one gets the result.
"""
import logging
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from typing import Callable

from history_option_data.storage import catalog
from history_option_data.storage.store import OptionDataStore
from history_option_data.symbols import is_history_only_symbol
from utils.download_config import load_download_settings

ExpiryDiscovery = Callable[[str, str, str], dict]


class AvailabilityChecks:
    """Which trading days have data for a symbol and date range. One check runs at a time."""

    def __init__(self, store: OptionDataStore, expiry_discovery: ExpiryDiscovery | None = None):
        self._store, self._expiry_discovery = store, expiry_discovery
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="option-availability")
        self._future: Future[list[dict]] | None = None
        self._key: tuple[str, str, str, str, int, bool] | None = None
        self._discovery_key: tuple[str, str, str, bool] | None = None
        self._discovery_snapshot: dict | None = None

    def poll(self, underlying: Path, symbol: str, start: str, end: str, local: str, count: int) -> dict:
        key = (symbol, start, end, local, count, load_download_settings()["enable_non_expired_expiries"])
        if self._future is not None and key != self._key:
            if not self._future.done():
                return {"state": "pending"}
            if self._future.exception() is not None:
                logging.error("An abandoned availability check failed: %s", self._future.exception())
            self._future = None
        if self._future is None:
            self._key = key
            self._future = self._pool.submit(self._check, underlying, *key)
        if not self._future.done():
            return {"state": "pending"}
        future, self._future = self._future, None
        result = {"state": "complete", "days": future.result()}
        if is_history_only_symbol(symbol):
            result["history_only"] = True
        return result

    def close(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=True)

    def _check(self, underlying: Path, symbol: str, start: str, end: str, local: str, count: int,
               enable_non_expired_expiries: bool) -> list[dict]:
        if is_history_only_symbol(symbol):
            return catalog.index_history_availability(underlying, symbol, start, end)
        discovery = self._discovery(symbol, start, end, local == "1", enable_non_expired_expiries)
        return catalog.trading_day_availability(self._store, underlying, symbol, start, end, discovery=discovery,
                                                greek_strikes_each_side=count,
                                                enable_non_expired_expiries=enable_non_expired_expiries)

    def _discovery(self, symbol: str, start: str, end: str, saved_only: bool,
                   enable_non_expired_expiries: bool | None = None) -> dict | None:
        """The live expiry discovery, or for a saved-only check the one from the last live check of the same range."""
        if enable_non_expired_expiries is None:
            enable_non_expired_expiries = load_download_settings()["enable_non_expired_expiries"]
        key = (symbol, start, end, enable_non_expired_expiries)
        if saved_only:
            return self._discovery_snapshot if self._discovery_key == key else None
        if self._expiry_discovery is None:
            return None
        discovery = self._expiry_discovery(symbol, start, end)
        self._discovery_key, self._discovery_snapshot = key, discovery
        return discovery


class SelectorScans:
    """Which expiries each trading day has, per symbol. A scan reads every saved file, so it runs in the background."""

    def __init__(self, store: OptionDataStore):
        self._store = store
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="option-selector")
        self._futures: dict[str, Future[dict[str, list[str]]]] = {}
        self._results: dict[str, dict[str, list[str]]] = {}
        self._stale: set[str] = set()

    def poll(self, symbol: str) -> dict:
        future = self._futures.get(symbol)
        if future is not None and future.done():
            del self._futures[symbol]
            error = future.exception()
            if error is not None:
                self._results.pop(symbol, None)
                self._stale.discard(symbol)
                raise RuntimeError("Failed to scan saved option data") from error
            self._results[symbol] = future.result()
            future = None
        if future is None and (symbol not in self._results or symbol in self._stale):
            future = self._pool.submit(catalog.option_day_expiries, self._store, symbol)
            future.add_done_callback(self._log_error)
            self._futures[symbol] = future
            self._stale.discard(symbol)
        if symbol not in self._results:
            return {"state": "pending"}
        return {"state": "complete", "days": self._results[symbol]}

    def discard_all(self) -> None:
        """Forget every scan, running ones included, because a download started or finished."""
        for future in self._futures.values():
            future.cancel()
        self._futures.clear()
        self._results.clear()
        self._stale.clear()

    def mark_stale(self) -> None:
        """Keep the shown results but rescan on the next request, because a running download saved more files."""
        self._stale.update(self._futures)
        self._stale.update(self._results)

    def close(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=True)

    @staticmethod
    def _log_error(future: Future[dict[str, list[str]]]) -> None:
        if not future.cancelled() and (error := future.exception()) is not None:
            logging.error("Option expiry scan failed: %s", error)
