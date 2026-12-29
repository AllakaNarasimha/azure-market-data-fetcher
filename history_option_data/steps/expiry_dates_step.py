import logging
from datetime import date, timedelta

from history_option_data.clients.interfaces import ActiveContractSource, FyersOptionDataApi
from history_option_data.models.config import HistoryOptionDataConfig
from history_option_data.steps.date_ranges import missing_expiry_ranges
from history_option_data.steps.expiry_dates import ExpiryDates
from history_option_data.steps.expiry_scope import ExpiryScope
from history_option_data.steps.step_base import PerSymbolStep
from history_option_data.storage.store import OptionDataStore

log = logging.getLogger(__name__)


class ExpiryDatesStep(PerSymbolStep):
    """Expiry dates for the window, in separate windows of at most `expiry_dates_window_days`; only ranges not saved yet are requested."""

    name = "expiry dates"

    def __init__(
        self, api: FyersOptionDataApi, store: OptionDataStore, config: HistoryOptionDataConfig, today: date,
        active_contracts: ActiveContractSource | None = None,
    ):
        self._api, self._store, self._config = api, store, config
        self._today, self._active_source = today, active_contracts
        self._active: dict[str, dict[str, dict[str, list[str]]]] = {}
        self._scope = ExpiryScope(config, today)

    def _run_symbol(self, symbol: str) -> None:
        saved = self._store.load_expiry_dates(symbol)
        historical_end = min(self._scope.end, (self._today - timedelta(days=1)).isoformat())
        active_fields = self._discover_active(symbol)
        ranges = missing_expiry_ranges(saved, self._scope.start, historical_end)
        if not ranges and not active_fields:
            return
        previous_active = {key: value for key, value in (saved or {}).items() if key.startswith("active_")}
        self._store.save_expiry_dates(symbol, {
            "symbol": symbol,
            "from": min(self._scope.start, saved["from"]) if saved else self._scope.start,
            "to": max(historical_end, saved["to"]) if saved else historical_end,
            **self._merged_dates(symbol, saved, ranges),
            **previous_active,
            **active_fields,
        })
        log.info("%s: expiry dates saved (%d window range(s) requested)", symbol, len(ranges))

    def _discover_active(self, symbol: str) -> dict:
        """Remembers the upcoming contracts of the window and returns the `active_*` fields to save; empty when there are none to find."""
        if not self._config.enable_non_expired_expiries or self._scope.end < self._today.isoformat():
            return {}
        if self._active_source is None:
            raise ValueError("Active contract source is not configured for upcoming expiries")
        start, end = max(self._scope.start, self._today.isoformat()), self._scope.end
        self._active[symbol] = ExpiryDates.contracts_in_window(self._active_source(symbol, start, end), start, end)
        return ExpiryDates.active_metadata(self._active[symbol], start, end, self._today)

    def _merged_dates(self, symbol: str, saved: dict | None, ranges: list[tuple[str, str]]) -> dict[str, list[str]]:
        """The saved dates plus the newly fetched ones, by kind."""
        merged = {kind: set(saved.get(kind, [])) if saved else set() for kind in ("futures", "options")}
        for range_start, range_end in ranges:
            fetched = ExpiryDates.fetch(self._api, symbol, range_start, range_end, self._config.expiry_dates_window_days)
            for kind, dates in fetched.items():
                merged.setdefault(kind, set()).update(dates)
        return {kind: sorted(dates) for kind, dates in merged.items()}

    def expiries_in_window(self, symbol: str) -> list[str]:
        saved = self._store.load_expiry_dates(symbol) or {}
        known = set(saved.get("options", [])) | set(saved.get("futures", []))
        return self._scope.contract_list_expiries(known, self._active.get(symbol, {}))

    def plan_expiries(self, symbol: str) -> list[str]:
        return self._scope.plan_expiries(self.expiries_in_window(symbol))

    def active_contracts(self, symbol: str, expiry: str) -> dict[str, list[str]] | None:
        return self._active.get(symbol, {}).get(expiry)
