"""Expiry-dates requests and the metadata of upcoming contracts, shared by the download step and the availability view."""
from datetime import date

from history_option_data.clients.interfaces import FyersOptionDataApi
from utils.date_windows import split_date_range


class ExpiryDates:
    """Shared expiry-date requests and upcoming-contract metadata."""

    @staticmethod
    def fetch(
        api: FyersOptionDataApi, symbol: str, start: str, end: str, window_days: int,
        *, kinds: tuple[str, ...] | None = None,
    ) -> dict[str, set[str]]:
        """Fetch expiry dates in windows, optionally selecting the kinds to merge."""
        found: dict[str, set[str]] = {}
        for window_start, window_end in split_date_range(start, end, window_days):
            response = api.expiry_dates({"symbol": symbol, "range_from": window_start, "range_to": window_end, "date_format": "1"})
            if response.get("s") != "ok":
                raise RuntimeError(f"Expiry discovery failed for {symbol} {window_start}..{window_end}: {response}")
            for kind, dates in response["data"]["expiry_dates"].items():
                if kinds is None or kind in kinds:
                    found.setdefault(kind, set()).update(dates)
        return found

    @staticmethod
    def contracts_in_window(contracts: dict[str, dict[str, list[str]]], start: str, end: str) -> dict[str, dict[str, list[str]]]:
        return {expiry: value for expiry, value in contracts.items() if start <= expiry <= end}

    @staticmethod
    def active_metadata(contracts: dict[str, dict[str, list[str]]], start: str, end: str, today: date) -> dict:
        """The `active_*` fields saved with the expiry dates, from contracts already limited to start..end."""
        return {
            "active_from": start, "active_to": end, "active_fetched_on": today.isoformat(),
            "active_options": sorted(expiry for expiry, value in contracts.items() if value.get("options")),
            "active_futures": sorted(expiry for expiry, value in contracts.items() if value.get("futures")),
        }
