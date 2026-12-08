import asyncio
import math
import logging
from datetime import datetime
import pytz

import brokers.broker_data_manager as bdm
from utils.blob_utils import BlobUtils
from utils.market_times import MarketTimes
from storage.market_data_cache import IndiaVixCacheManager, OptionChainCacheManager
from utils.env_config import EnvConfig
from utils.shared_cache import EXPIRIES_CACHE
from schedulers.market_calendar import MarketCalendar
from schedulers.scheduler_utils import build_scheduler_context, is_market_open, is_test_mode


class LiveScheduler:
    def __init__(
        self, strikecount: int = 10, weeks: int = 6, months: int = 3, max_concurrency: int = 5,
        max_expiries: int | None = None,
    ):
        self.strikecount = strikecount
        self.weeks = weeks
        self.months = months
        self.max_concurrency = max_concurrency
        # Each expiry is one API call per symbol per run, so this caps the daily call budget.
        self.max_expiries = max_expiries if max_expiries is not None else EnvConfig.option_chain_expiry_count()

    @staticmethod
    def _can_collect() -> bool:
        now = datetime.now(pytz.timezone(MarketTimes.timezone()))
        return is_market_open(now, MarketCalendar.is_holiday) and (
            not is_test_mode(now, MarketCalendar.is_holiday) or EnvConfig.is_test_mode_active(now)
        )

    def run(self, symbols: list[str] | None = None, batch_second: int | None = None) -> None:
        IST_TZ = pytz.timezone(MarketTimes.timezone())
        now = datetime.now(IST_TZ)
        if not self._can_collect():
            logging.info("[LiveScheduler] Collection window closed; skipping option-chain fetch")
            return
        # Respect TEST_MODE/test-cache decision inside downstream helpers where needed
        if batch_second is None:
            try:
                now_sec = datetime.now(IST_TZ).second
                try:
                    # default parallel batch size from env or 5
                    pb_raw = EnvConfig.env("PARALLEL_BATCH_SIZE", "5") or "5"
                    pb = int(pb_raw)
                    required_seconds = math.ceil(len(EnvConfig.option_chain_symbols()) / pb) if pb > 0 else 0
                    batch_second = now_sec % required_seconds if required_seconds else now_sec
                except Exception:
                    batch_second = now_sec
            except Exception:
                batch_second = None

        target_symbols = symbols if symbols is not None else EnvConfig.option_chain_symbols()

        ctx = build_scheduler_context(now, MarketCalendar.is_holiday, BlobUtils.is_running_locally())

        chain_cache = OptionChainCacheManager(cache_dir=ctx.test_cache_root if ctx.use_test_cache else None)
        vix_cache = IndiaVixCacheManager(cache_dir=ctx.test_cache_root if ctx.use_test_cache else None)
        if ctx.use_test_cache:
            logging.info("[LiveScheduler] TEST_MODE: writing cache to %s", ctx.test_cache_root)

        asyncio.run(self._run_async(target_symbols, chain_cache, batch_second, vix_cache))

    async def _run_async(
        self, symbols: list[str], chain_cache, batch_second: int | None = None, vix_cache=None
    ) -> None:
        semaphore = asyncio.Semaphore(self.max_concurrency)
        vix_rows: list[dict] = []

        async def _process_symbol(symbol: str) -> None:
            async with semaphore:
                if not self._can_collect():
                    return
                try:
                    instrument = await asyncio.to_thread(bdm.InstrumentResolver.resolve, symbol)
                except Exception as ex:
                    logging.exception(f"[LiveScheduler] Failed to resolve instrument for {symbol}: {ex!r}")
                    return

                try:
                    brokers_for_symbol = bdm.PreferredBrokers.managers().items()
                except Exception as ex:
                    logging.exception(f"[LiveScheduler] Failed to resolve preferred brokers for {symbol}: {ex!r}")
                    return

                for broker_name, manager in brokers_for_symbol:
                    if not self._can_collect():
                        return
                    try:
                        await asyncio.to_thread(
                            self._fetch_option_chain_range, manager, broker_name, instrument, chain_cache, batch_second,
                            vix_rows,
                        )
                    except Exception as ex:
                        # A single broker/symbol failure must not cancel the rest of
                        # asyncio.gather's in-flight tasks (which would fail the whole
                        # Azure Functions invocation).
                        logging.exception(f"[LiveScheduler] {instrument.symbol} ({broker_name}) option chain batch failed: {ex!r}")

        await asyncio.gather(*(_process_symbol(symbol) for symbol in symbols))

        # Every symbol's chain repeats the same India VIX, so persist the collected rows once per run.
        if vix_cache is not None and vix_rows:
            try:
                await asyncio.to_thread(vix_cache.save_rows, vix_rows)
                logging.info(f"[LiveScheduler] India VIX cached ({len(vix_rows)} rows)")
            except Exception as ex:
                logging.exception(f"[LiveScheduler] failed to save India VIX: {ex!r}")

    @staticmethod
    def _expiries_for(manager, broker_name: str, instrument) -> list:
        if broker_name == "fyers":
            return manager.get_expiries(instrument)
        if broker_name == "dhan":
            return bdm.ExpiryResolver.classify_dates(manager.get_expiry_dates(instrument))
        return []

    def _fetch_option_chain_range(
        self, manager, broker_name, instrument, chain_cache, batch_second: int | None = None,
        vix_rows: list | None = None,
    ) -> None:
        today = datetime.now().strftime("%Y-%m-%d")
        cache_key = (broker_name, instrument.symbol, today)
        expiries = EXPIRIES_CACHE.get(cache_key)
        if expiries is None:
            try:
                expiries = self._expiries_for(manager, broker_name, instrument) or []
            except Exception as ex:
                logging.exception(f"[LiveScheduler] {instrument.symbol} ({broker_name}) failed to fetch expiries: {ex!r}")
                return
            if not expiries:
                # Don't cache an empty result, otherwise a transient/empty broker reply pins the symbol for the whole day.
                logging.warning(f"[LiveScheduler] {instrument.symbol} ({broker_name}) returned no expiries; nothing to fetch")
                return
            EXPIRIES_CACHE[cache_key] = expiries

        expiry_list = []
        try:
            expiry_list = bdm.ExpiryResolver.resolve_range(expiries, weeks=self.weeks, months=self.months)
            if self.max_expiries:
                expiry_list = expiry_list[: self.max_expiries]
        except Exception as ex:
            # Malformed/unexpected expiry entries (missing keys, wrong shape, etc.)
            # must not abort the whole batch's asyncio.gather - log and skip this symbol.
            logging.exception(f"[LiveScheduler] {instrument.symbol} ({broker_name}) failed to resolve expiry range: {ex!r}")
            return

        if not expiry_list:
            logging.warning(f"[LiveScheduler] {instrument.symbol} ({broker_name}) no expiries in range; nothing to fetch")
            return

        responses: list[tuple] = []
        for expiry_ts in expiry_list:
            if not self._can_collect():
                break
            try:
                chain = manager.get_option_chain(instrument, strikecount=self.strikecount, expiries=expiry_ts)
                responses.append((chain, expiry_ts))
                logging.info(f"[LiveScheduler] {instrument.symbol} ({broker_name}) option chain fetched for expiry {expiry_ts}")
            except Exception as ex:
                logging.exception(f"[LiveScheduler] {instrument.symbol} ({broker_name}) option chain fetch failed for expiry {expiry_ts}: {ex!r}")

        if responses:
            if vix_rows is not None:
                # One VIX row per symbol: the value is identical across that symbol's expiries.
                for chain, _ in responses:
                    row = IndiaVixCacheManager.extract(chain, instrument.symbol, broker_name, datetime.now())
                    if row:
                        vix_rows.append(row)
                        break
            try:
                rows = chain_cache.save_fyers_responses_batch(
                    instrument.symbol, responses, source=broker_name, fetched_at=None, batch_second=batch_second
                )
                if rows:
                    logging.info(
                        f"[LiveScheduler] {instrument.symbol} ({broker_name}) option chain cached "
                        f"({rows} rows across {len(responses)} expiries)"
                    )
                else:
                    logging.warning(
                        f"[LiveScheduler] {instrument.symbol} ({broker_name}) option chain returned no rows "
                        f"for {len(responses)} expiries; nothing cached"
                    )
            except Exception as ex:
                logging.exception(f"[LiveScheduler] {instrument.symbol} ({broker_name}) failed to save batched option chain: {ex!r}")
