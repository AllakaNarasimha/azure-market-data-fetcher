import logging
import math
from datetime import datetime, time, timedelta
from typing import Sequence

from brokers.broker_data_manager import FyersDataManager
from schedulers.daily_scheduler import DailyScheduler
from schedulers.market_calendar import MarketCalendar
from storage.parquet_cache_manager import ParquetCacheManager

MARKET_CLOSE = time(15, 30)

TRADING_DAYS_PER_CALENDAR_DAY = 5 / 7


class LocalCandleHistory:
    """Underlying-candle source for the local runner: 1-minute candles into a local parquet cache.

    Reuses the DailyScheduler history path (missing-range detection, Fyers fetch, clean + save), so nothing in
    the app changes. Each Fyers call covers at most FyersDataManager.MAX_HISTORY_DAYS days and windows already
    cached are skipped, so an interrupted run resumes. Import it only after the environment is ready.
    """

    def __init__(self, cache_dir):
        self._cache_dir = str(cache_dir)

    def sync(self, symbols: Sequence[str], years: float) -> list[str]:
        """Returns the symbols that failed."""
        class BulkHistory(DailyScheduler):
            def _out_of_time(self) -> bool:
                # The daily job stops at market close; a bulk download may run at any hour.
                return False

        # Calendar days -> trading days (weekends and the known NSE holidays are skipped).
        days_back = math.ceil(years * 365 * TRADING_DAYS_PER_CALENDAR_DAY)
        window_days = FyersDataManager.MAX_HISTORY_DAYS
        # Today's candles are only complete after the close; before that the last window ends yesterday.
        now = datetime.now()
        reference = now if now.time() >= MARKET_CLOSE else now - timedelta(days=1)
        ranges = MarketCalendar.get_trading_days_back(reference, days_back=days_back, max_calendar_span_days=window_days)
        # Window ends are midnight; without this the gap check never expects the last day's candles.
        ranges = [(start, end + timedelta(hours=23, minutes=59, seconds=59)) for start, end in ranges]
        logging.info(
            "Downloading %d symbol(s), %d window(s) of <=%d days: %s .. %s",
            len(symbols), len(ranges), window_days, ranges[-1][0].date(), ranges[0][1].date(),
        )

        scheduler = BulkHistory(history_interval="1")
        candle_cache = ParquetCacheManager(cache_dir=self._cache_dir)
        failed = []
        for symbol in symbols:
            logging.info("=== %s ===", symbol)
            if not scheduler._sync_history_for_symbol(symbol, ranges, candle_cache):
                failed.append(symbol)
        logging.info("Candles stored under: %s", candle_cache.cache_dir)
        return failed
