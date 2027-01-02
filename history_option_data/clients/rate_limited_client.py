import logging
import time
from typing import Callable

from history_option_data.clients.call_rate_limiter import CallRateLimiter
from history_option_data.models.config import HistoryOptionDataConfig
from history_option_data.clients.interfaces import FyersOptionDataApi

log = logging.getLogger(__name__)


class RateLimitedFyersClient:
    """Wraps a Fyers client: keeps under the per-second and per-minute call limits and waits out the rate-limit code instead of failing."""

    def __init__(self, client: FyersOptionDataApi, config: HistoryOptionDataConfig, sleep: Callable[[float], None] = time.sleep):
        self._client = client
        self._config = config
        self._sleep = sleep
        self._limiter = CallRateLimiter(config.max_calls_per_second, config.max_calls_per_minute, sleep=sleep)

    def expiry_dates(self, data: dict) -> dict:
        return self._call(self._client.expiry_dates, data)

    def history_underlying_symbols(self, data: dict) -> dict:
        return self._call(self._client.history_underlying_symbols, data)

    def fno_historical_data(self, data: dict) -> dict:
        response = self._call(self._client.fno_historical_data, data)
        for delay in (1, 2):
            if response.get("code") != 502 and response.get("_request_timeout") is not True:
                return response
            reason = "timeout" if response.get("_request_timeout") is True else "502"
            log.warning("Fyers expired history returned %s for %s; retrying in %s seconds",
                        reason, data.get("symbol"), delay)
            self._sleep(delay)
            response = self._call(self._client.fno_historical_data, data)
        return response

    def history(self, data: dict) -> dict:
        return self._call(self._client.history, data)

    def _call(self, call, data: dict) -> dict:
        config = self._config
        for _ in range(max(1, config.rate_limit_retries)):
            self._sleep(config.call_interval_seconds)
            self._limiter.acquire()
            response = call(data)
            if response.get("code") != config.rate_limit_code:
                return response
            self._sleep(config.rate_limit_wait_seconds)
        return response
