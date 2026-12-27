"""Expiry discovery for the availability view: saved dates plus live lookups, nothing is written."""
from datetime import date, timedelta
from typing import Callable

from history_option_data.models.config import HistoryOptionDataConfig
from history_option_data.clients.rate_limited_client import RateLimitedFyersClient
from history_option_data.steps.date_ranges import missing_expiry_ranges, trading_expiry_window
from history_option_data.storage.store import OptionDataStore
from utils.date_windows import split_date_range

EXPIRY_WINDOW_DAYS = 365


class AvailabilityExpiryDiscovery:
    """Expiries for a trading window from the saved dates plus live lookups; nothing is written."""

    def __init__(self, store: OptionDataStore, api_factory: Callable, active_contracts: Callable, today: date):
        self._store, self._api_factory = store, api_factory
        self._active_contracts, self._today = active_contracts, today

    def discover(self, symbol: str, start: str, end: str) -> dict:
        first, last = trading_expiry_window(start, end)
        historical_end = min(last, (self._today - timedelta(days=1)).isoformat())
        saved = self._store.load_expiry_dates(symbol) or {}
        discovery = dict(saved)
        if first <= historical_end:
            discovery.update(self._historical(symbol, saved, first, historical_end))
        if last >= self._today.isoformat():
            discovery.update(self._active(symbol, first, last))
        return discovery

    def _historical(self, symbol: str, saved: dict, first: str, historical_end: str) -> dict:
        ranges = [(max(first, begin), min(historical_end, finish))
                  for begin, finish in missing_expiry_ranges(saved or None, first, historical_end)]
        ranges = [(begin, finish) for begin, finish in ranges if begin <= finish]
        options = set(saved.get("options", []))
        futures = set(saved.get("futures", []))
        if ranges:
            api = RateLimitedFyersClient(self._api_factory(), HistoryOptionDataConfig(symbols=(symbol,)))
            for begin, finish in ranges:
                for window_start, window_end in split_date_range(begin, finish, EXPIRY_WINDOW_DAYS):
                    response = api.expiry_dates({"symbol": symbol, "range_from": window_start,
                                                 "range_to": window_end, "date_format": "1"})
                    if response.get("s") != "ok":
                        raise RuntimeError(f"Expiry discovery failed for {symbol} {window_start}..{window_end}: {response}")
                    expiries = response["data"]["expiry_dates"]
                    options.update(expiries.get("options", []))
                    futures.update(expiries.get("futures", []))
        return {
            "options": sorted(options), "futures": sorted(futures),
            "from": min(first, saved.get("from", first)), "to": max(historical_end, saved.get("to", historical_end)),
        }

    def _active(self, symbol: str, first: str, last: str) -> dict:
        active_start = max(first, self._today.isoformat())
        contracts = {expiry: value for expiry, value in self._active_contracts(symbol, active_start, last).items()
                     if active_start <= expiry <= last}
        return {
            "active_from": active_start, "active_to": last, "active_fetched_on": self._today.isoformat(),
            "active_options": sorted(expiry for expiry, value in contracts.items() if value.get("options")),
            "active_futures": sorted(expiry for expiry, value in contracts.items() if value.get("futures")),
        }
