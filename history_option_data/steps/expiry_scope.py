from datetime import date
from typing import Collection

from history_option_data.models.config import HistoryOptionDataConfig
from history_option_data.steps.date_ranges import expiry_window, trading_expiry_window


class ExpiryScope:
    """Which expiries a run covers: the years window or the selected trading dates, and the month/latest filters.

    Gathers the rules that the expiry-dates step, the candle step and the fetcher's plan all depend on.
    """

    def __init__(self, config: HistoryOptionDataConfig, today: date):
        self._config, self._today = config, today.isoformat()
        if config.trading_range is None:
            self.start, self.end = expiry_window(config.years, today)
        else:
            first, last = config.trading_range
            if date.fromisoformat(last) >= today:
                raise ValueError("trading_to must be before today")
            self.start, self.end = trading_expiry_window(first, last)

    def contract_list_expiries(self, known: Collection[str], active: Collection[str]) -> list[str]:
        """Expiries that get a contract list: the known ones inside the window, plus the upcoming active ones."""
        if self._config.trading_range is None:
            return sorted(day for day in known if day >= self.start
                          and (self._config.enable_non_expired_expiries or day < self._today))
        every = {expiry for expiry in known if expiry < self._today}
        if self._config.enable_non_expired_expiries:
            every |= set(active)
        return sorted(day for day in every if self.start <= day <= self.end)

    def candle_expiries(self, listed: Collection[str], active: Collection[str]) -> list[str]:
        """Listed expiries whose contract candles are downloaded, oldest first."""
        if self._config.trading_range is None:
            in_scope = [e for e in listed if e < self._today]
        else:
            in_scope = [e for e in listed if self.start <= e <= self.end and
                        (e < self._today or (self._config.enable_non_expired_expiries and e in active))]
        return self._by_period(in_scope)

    def plan_expiries(self, expiries: list[str]) -> list[str]:
        """The expiries shown in the plan once the expiry dates are known."""
        if self._config.trading_range is not None:
            return [e for e in expiries if self._config.enable_non_expired_expiries or e < self._today]
        return self._by_period([e for e in expiries if e < self._today])

    def _by_period(self, expiries: list[str]) -> list[str]:
        config = self._config
        selected = [e for e in expiries
                    if (config.from_month is None or e[:7] >= config.from_month)
                    and (config.to_month is None or e[:7] <= config.to_month)]
        return selected[-config.latest_expiries:] if config.latest_expiries else selected
