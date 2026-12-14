import time
from typing import Callable

from history_option_data.models.config import HistoryOptionDataConfig
from history_option_data.clients.interfaces import FyersOptionDataApi


class RateLimitedFyersClient:
    """Wraps a Fyers client: pauses between calls and waits out the rate-limit code instead of failing."""

    def __init__(self, client: FyersOptionDataApi, config: HistoryOptionDataConfig, sleep: Callable[[float], None] = time.sleep):
        self._client = client
        self._config = config
        self._sleep = sleep

    def expiry_dates(self, data: dict) -> dict:
        return self._call(self._client.expiry_dates, data)

    def history_underlying_symbols(self, data: dict) -> dict:
        return self._call(self._client.history_underlying_symbols, data)

    def fno_historical_data(self, data: dict) -> dict:
        return self._call(self._client.fno_historical_data, data)

    def _call(self, call, data: dict) -> dict:
        config = self._config
        for _ in range(max(1, config.rate_limit_retries)):
            self._sleep(config.call_interval_seconds)
            response = call(data)
            if response.get("code") != config.rate_limit_code:
                return response
            self._sleep(config.rate_limit_wait_seconds)
        return response
