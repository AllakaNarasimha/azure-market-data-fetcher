import logging
import math
from datetime import datetime, time, timedelta
from typing import Callable, Sequence

import pandas as pd

from brokers.broker_data_manager import FyersDataManager
from brokers.fyers_rate_limit import cancellation_check
from schedulers.daily_scheduler import DailyScheduler
from schedulers.market_calendar import MarketCalendar
from storage.parquet_cache_manager import ParquetCacheManager
from utils.date_windows import split_date_range

MARKET_CLOSE = time(15, 30)

TRADING_DAYS_PER_CALENDAR_DAY = 5 / 7


class LocalCandleHistory:
    """Underlying-candle source for the local runner: 1-minute candles into a local parquet cache.

    Reuses the DailyScheduler history path (missing-range detection, Fyers fetch, clean + save), so nothing in
    the app changes. Each Fyers call covers at most FyersDataManager.MAX_HISTORY_DAYS days and windows already
    cached are skipped, so an interrupted run resumes. Import it only after the environment is ready.
    """

    def __init__(self, cache_dir, check: Callable[[], None] = lambda: None, *, managers=None):
        self._cache_dir = str(cache_dir)
        self._check = check
        self._managers = managers

    def sync(self, symbols: Sequence[str], years: float) -> list[str]:
        """Returns the symbols that failed."""
        # Calendar days -> trading days (weekends and the known NSE holidays are skipped).
        days_back = math.ceil(years * 365 * TRADING_DAYS_PER_CALENDAR_DAY)
        window_days = FyersDataManager.MAX_HISTORY_DAYS
        # Today's candles are only complete after the close; before that the last window ends yesterday.
        now = datetime.now()
        reference = now if now.time() >= MARKET_CLOSE else now - timedelta(days=1)
        ranges = MarketCalendar.get_trading_days_back(reference, days_back=days_back, max_calendar_span_days=window_days)
        # Window ends are midnight; without this the gap check never expects the last day's candles.
        ranges = [(start, end + timedelta(hours=23, minutes=59, seconds=59)) for start, end in ranges]
        return self._sync_ranges(symbols, ranges)

    def sync_range(self, symbols: Sequence[str], start: str, end: str) -> list[str]:
        windows = split_date_range(start, end, FyersDataManager.MAX_HISTORY_DAYS)
        ranges = [(pd.Timestamp(first), pd.Timestamp(last) + timedelta(hours=23, minutes=59, seconds=59))
                  for first, last in windows]
        return self._sync_ranges(symbols, ranges)

    def _sync_ranges(self, symbols: Sequence[str], ranges: list[tuple]) -> list[str]:
        check = self._check

        class BulkHistory(DailyScheduler):
            had_failed_fetch = False

            def _out_of_time(self) -> bool:
                check()
                return False

            def _fetch_history_days(self, *args, **kwargs) -> bool:
                check()
                try:
                    result = super()._fetch_history_days(*args, **kwargs)
                except Exception:
                    self.had_failed_fetch = True
                    raise
                self.had_failed_fetch |= not result
                return result

        class CheckedCandleCache(ParquetCacheManager):
            def clean_and_save_candles(self, *args, **kwargs):
                if not super().clean_and_save_candles(*args, **kwargs):
                    raise OSError("Failed to save underlying candles; see cache log")
                return True

        logging.info(
            "Downloading %d symbol(s), %d window(s) of <=%d days: %s .. %s",
            len(symbols), len(ranges), FyersDataManager.MAX_HISTORY_DAYS,
            min(start for start, _ in ranges).date(), max(end for _, end in ranges).date(),
        )

        scheduler = BulkHistory(history_interval="1")
        candle_cache = CheckedCandleCache(cache_dir=self._cache_dir)
        failed = []
        for symbol in symbols:
            check()
            logging.info("=== %s ===", symbol)
            scheduler.had_failed_fetch = False
            with cancellation_check(check):
                options = {} if self._managers is None else {"managers": self._managers}
                results = [scheduler._sync_history_for_symbol(symbol, [window], candle_cache, **options) for window in ranges]
            if not all(results) or scheduler.had_failed_fetch:
                failed.append(symbol)
        logging.info("Candles stored under: %s", candle_cache.cache_dir)
        return failed
