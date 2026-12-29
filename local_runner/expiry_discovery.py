"""Expiry discovery for the availability view: saved dates plus live lookups, nothing is written."""
from datetime import date, timedelta
from typing import Callable

from brokers.fyers_rate_limit import load_settings
from history_option_data.models.config import HistoryOptionDataConfig
from history_option_data.clients.rate_limited_client import RateLimitedFyersClient
from history_option_data.steps.date_ranges import missing_expiry_ranges, trading_expiry_window
from history_option_data.steps.expiry_dates import ExpiryDates
from history_option_data.storage.store import OptionDataStore
from utils.download_config import load_download_settings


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
        if load_download_settings()["enable_non_expired_expiries"]:
            if last >= self._today.isoformat():
                discovery.update(self._active(symbol, first, last))
        else:
            for kind in ("options", "futures"):
                if kind in discovery:
                    discovery[kind] = [expiry for expiry in discovery[kind] if expiry < self._today.isoformat()]
            for name in ("active_options", "active_futures", "active_from", "active_to", "active_fetched_on"):
                discovery.pop(name, None)
        return discovery

    def _historical(self, symbol: str, saved: dict, first: str, historical_end: str) -> dict:
        ranges = [(max(first, begin), min(historical_end, finish))
                  for begin, finish in missing_expiry_ranges(saved or None, first, historical_end)]
        ranges = [(begin, finish) for begin, finish in ranges if begin <= finish]
        options = set(saved.get("options", []))
        futures = set(saved.get("futures", []))
        if ranges:
            config = HistoryOptionDataConfig.from_dict({**load_download_settings(), **load_settings(),
                                                         "symbols": [symbol]})
            api = RateLimitedFyersClient(self._api_factory(), config)
            for begin, finish in ranges:
                found = ExpiryDates.fetch(api, symbol, begin, finish, config.expiry_dates_window_days,
                                          kinds=("options", "futures"))
                options.update(found.get("options", []))
                futures.update(found.get("futures", []))
        return {
            "options": sorted(options), "futures": sorted(futures),
            "from": min(first, saved.get("from", first)), "to": max(historical_end, saved.get("to", historical_end)),
        }

    def _active(self, symbol: str, first: str, last: str) -> dict:
        active_start = max(first, self._today.isoformat())
        contracts = ExpiryDates.contracts_in_window(self._active_contracts(symbol, active_start, last), active_start, last)
        return ExpiryDates.active_metadata(contracts, active_start, last, self._today)
