import logging
import math
import time
from datetime import date, datetime, time as dtime, timedelta
import pytz

import brokers.broker_data_manager as bdm
from utils.blob_utils import BlobUtils
from utils.market_times import MarketTimes
from storage.parquet_cache_manager import ParquetCacheManager
from storage.market_data_cache import OptionChainCacheManager
from utils.env_config import EnvConfig
from utils.shared_cache import EXPIRIES_CACHE
from schedulers.daily_progress import DailyProgress, STATE_CONTAINER, STATUS_DONE
from schedulers.market_calendar import MarketCalendar
from schedulers.scheduler_utils import build_scheduler_context, is_test_mode
from schedulers.live_scheduler import LiveScheduler
from services.market_data_backup_service import (
    MarketDataBackupService,
    NothingToBackUpError,
    TRIGGER_FORCED,
    TRIGGER_TIMER,
)


class DailyBudgetExceeded(Exception):
    """Raised inside a symbol's work when the invocation's time budget is used up."""


class DailyScheduler:
    def __init__(self, history_days: int | None = None, history_interval: str | None = None):
        # default to env-configured values when None
        self.history_days = history_days if history_days is not None else EnvConfig.history_days()
        self.history_interval = history_interval if history_interval is not None else EnvConfig.history_interval()
        self._deadline: float | None = None

    @staticmethod
    def _test_mode(now: datetime) -> bool:
        return is_test_mode(now, MarketCalendar.is_holiday)

    def _out_of_time(self) -> bool:
        now = datetime.now(pytz.timezone(MarketTimes.timezone()))
        return (
            now.time() > MarketTimes.close()
            or (self._test_mode(now) and not EnvConfig.is_test_mode_active(now))
            or (self._deadline is not None and time.monotonic() >= self._deadline)
        )

    @staticmethod
    def _run_key(now: datetime) -> str:
        """One progress record per day; in TEST_MODE per app start, so a restart runs the job again."""
        key = now.strftime("%Y-%m-%d")
        started = EnvConfig.get_test_mode_start()
        if DailyScheduler._test_mode(now) and started is not None:
            key += "_test_" + started.strftime("%H%M%S")
        return key

    def run(self, time_budget_seconds: float | None = None) -> bool:
        """Fetch history and option chains for every configured symbol.

        Runs pre-market (history does not need a live session, and the option-chain task only
        prefetches expiries/a baseline snapshot for LiveScheduler to reuse once the market opens).
        With `time_budget_seconds` the run is resumable: progress is recorded per symbol, work stops cleanly
        when the budget is used up, and the next invocation continues with the remaining symbols. Returns True
        when nothing is left to do for today.
        """
        IST_TZ = pytz.timezone(MarketTimes.timezone())
        now = datetime.now(IST_TZ)

        test_mode = self._test_mode(now)
        if now.time() > MarketTimes.close():
            logging.info("[DailyScheduler] Market has closed. Skipping daily job.")
            return True
        if test_mode and not EnvConfig.is_test_mode_active(now):
            logging.info("[DailyScheduler] TEST_MODE window ended. Skipping daily job.")
            return True
        if not test_mode and MarketCalendar.is_holiday(now):
            logging.info("Market holiday. Skipping daily job.")
            # Still prune old broker-master folders even when the rest of the job is skipped
            bdm.MasterFileCache.cleanup_old_dated_folders()
            return True

        symbols = EnvConfig.watchlist_symbols()
        option_chain_symbols = EnvConfig.option_chain_symbols()

        ctx = build_scheduler_context(now, MarketCalendar.is_holiday, BlobUtils.is_running_locally())
        test_cache_dir = ctx.test_cache_root if ctx.use_test_cache else None
        if ctx.use_test_cache:
            logging.info("[DailyScheduler] TEST_MODE: writing cache to %s", ctx.test_cache_root)

        progress: DailyProgress | None = None
        self._deadline = None
        if time_budget_seconds is not None:
            container = BlobUtils.test_mode_cache_blob() if ctx.use_test_cache else STATE_CONTAINER
            progress = DailyProgress(self._run_key(now), container=container, local_dir=test_cache_dir)
            all_tasks = [f"history:{s}" for s in symbols] + [f"chain:{s}" for s in option_chain_symbols]
            remaining = progress.pending(all_tasks)
            if not remaining:
                logging.info("[DailyScheduler] Daily job already complete for %s; nothing to do", progress.run_key)
                return True
            logging.info(
                "[DailyScheduler] Resuming daily job %s: %d of %d tasks remaining (budget %.0fs)",
                progress.run_key, len(remaining), len(all_tasks), time_budget_seconds,
            )
            self._deadline = time.monotonic() + time_budget_seconds

        candle_cache = ParquetCacheManager(cache_dir=test_cache_dir)
        chain_cache = OptionChainCacheManager(cache_dir=test_cache_dir)

        end_date = datetime.now()
        ranges = MarketCalendar.get_trading_days_back(end_date, days_back=self.history_days)

        complete = True
        try:
            for symbol in symbols:
                if self._run_task(progress, f"history:{symbol}", "History", symbol,
                                  lambda s=symbol: self._sync_history_for_symbol(s, ranges, candle_cache)) is None:
                    complete = False
                    break

            if complete:
                for symbol in option_chain_symbols:
                    if self._run_task(progress, f"chain:{symbol}", "Option chain", symbol,
                                      lambda s=symbol: self._sync_option_chain_for_symbol(s, chain_cache)) is None:
                        complete = False
                        break
        finally:
            self._deadline = None

        if complete:
            logging.info("=== Daily Job Completed ===")
        else:
            logging.warning("=== Daily Job paused: time budget or collection window ended ===")
        return complete

    def run_backup(self, only: str | None = None) -> bool:
        """Zip the day's market-data container and send it to Telegram, once per trading day.

        Returns True when the backup is done (now or earlier today) or not needed. Returns False when it
        failed or was skipped because the TEST_MODE window is still open or was never initialized.
        `only` ("live" or "test") makes the call a no-op when the effective mode differs, so a live
        schedule and a one-shot test schedule can share this method without touching each other's container.
        """
        IST_TZ = pytz.timezone(MarketTimes.timezone())
        now = datetime.now(IST_TZ)
        test_mode = self._test_mode(now)

        if only is not None and (only == "test") != test_mode:
            logging.info("[DailyScheduler] Backup skipped: this trigger handles %s mode only", only)
            return True

        if not test_mode and MarketCalendar.is_holiday(now):
            logging.info("[DailyScheduler] Market holiday. Skipping backup.")
            return True

        if test_mode:
            if EnvConfig.get_test_mode_expiry() is None:
                # The window was never initialized in this process, so the backup cannot be scheduled.
                logging.warning("[DailyScheduler] TEST_MODE window was not initialized; backup skipped")
                return False
            if EnvConfig.is_test_mode_active(now):
                logging.info("[DailyScheduler] TEST_MODE window still open; backup waits until it ends")
                return False
            # The live-vs-test cache decision no longer applies once the window ends; never touch the live container.
            container = BlobUtils.test_mode_cache_blob()
        else:
            container = BlobUtils.market_data_cache_blob()

        if test_mode:
            # Each test-mode start opens a new window, so it gets its own run key and backs up again.
            run_key = f"{now:%Y-%m-%d}_test_{EnvConfig.get_test_mode_expiry():%Y%m%dT%H%M%S}_backup"
        else:
            run_key = f"{now:%Y-%m-%d}_live_backup"
        progress = DailyProgress(run_key, container=STATE_CONTAINER, strict=True)
        return self._backup_container(progress, container)

    def run_forced_backup(self) -> bool:
        """Back up the live container once per FORCE_BACKUP_ID, on any day (holiday or not); a restart with the same ID is a no-op.

        Ignored in TEST_MODE, which has its own backup. The container is kept unless FORCE_BACKUP_DELETE=true.
        Returns True when nothing is left to do for this ID.
        """
        force_id = EnvConfig.force_backup_id()
        if not force_id:
            return True
        if EnvConfig.test_mode():
            logging.info("[DailyScheduler] FORCE_BACKUP_ID ignored: TEST_MODE has its own backup")
            return True
        progress = DailyProgress(f"force_backup_{force_id}", container=STATE_CONTAINER, strict=True)
        self._forced = True
        return self._backup_container(
            progress, BlobUtils.market_data_cache_blob(), delete=EnvConfig.force_backup_delete()
        )

    def _backup_service(self, container: str) -> MarketDataBackupService:
        trigger = TRIGGER_FORCED if getattr(self, "_forced", False) else TRIGGER_TIMER
        return MarketDataBackupService(container_name=container, trigger=trigger)

    def _backup_container(self, progress, container: str, delete: bool = True) -> bool:
        """Back up `container` once per `progress` record, then delete it when `delete` allows. True when done or empty."""
        task = f"backup:{container}"
        delete_task = f"delete:{container}"
        if progress.is_finished(task):
            logging.info("[DailyScheduler] Backup already handled for %s; checking deletion only", progress.run_key)
            success = progress.tasks.get(task) == STATUS_DONE
            if success and delete:
                self._delete_backed_up_container(progress, delete_task, container, result=None)
            return success

        progress.record(task, False)
        try:
            result = self._backup_service(container).run()
        except NothingToBackUpError:
            self._retire_empty_container(progress, task, delete_task, container, delete)
            return True
        except Exception as ex:
            logging.exception(f"[DailyScheduler] Backup failed for container {container}: {ex!r}")
            logging.info("[DailyScheduler] Container deletion skipped: backup failed; container=%s", container)
            if progress.is_finished(task):
                logging.error("[DailyScheduler] Backup stopped after %d attempts; container=%s", progress.MAX_ATTEMPTS, container)
            return False

        self._log_backup_result(result)
        if result.fallback_blob:
            # Leaves a trace in the day's record: the only copy is in backup-failed, not Telegram.
            progress.note(f"fallback:{container}", result.fallback_blob)
        progress.record(task, True)
        deleted = self._delete_backed_up_container(progress, delete_task, container, result=result) if delete else False
        self._notify_backup_status(container, result, deleted)
        return True

    def _notify_backup_status(self, container: str, result, deleted: bool) -> None:
        try:
            message_id = self._backup_service(container).notify_backup_status(result, deleted)
            logging.info(
                "[DailyScheduler] Backup status notification sent: container=%s deleted=%s telegram_message_id=%d",
                container, deleted, message_id,
            )
        except Exception:
            logging.exception("[DailyScheduler] Backup finished (deleted=%s) but Telegram status notification failed", deleted)

    @staticmethod
    def _log_backup_result(result) -> None:
        if result.fallback_blob:
            logging.error(
                "[DailyScheduler] Backup NOT delivered to Telegram; ZIP saved as %s: container=%s blobs=%d",
                result.fallback_blob, result.container, result.blob_count,
            )
        else:
            logging.info(
                "[DailyScheduler] Backup sent: container=%s blobs=%d zip_bytes=%d telegram_message_ids=%s",
                result.container, result.blob_count, result.zip_bytes, result.telegram_message_ids,
            )

    def _retire_empty_container(self, progress, task: str, delete_task: str, container: str, delete: bool = True) -> None:
        # Nothing to lose: an empty container is not a failure, so retiring it needs no retries or alert.
        logging.warning("[DailyScheduler] Container %s is empty; nothing to back up", container)
        progress.record(task, True)
        if delete:
            self._delete_backed_up_container(progress, delete_task, container, result=None, empty=True)

    def _delete_backed_up_container(self, progress, delete_task: str, container: str, result, empty: bool = False) -> bool:
        """Delete the backed-up container once; True when it was deleted in this call.

        A restart (result None) may delete only in TEST_MODE; an empty one always may.
        """
        if result is None and not empty and not self._test_mode(datetime.now(pytz.timezone(MarketTimes.timezone()))):
            logging.info("[DailyScheduler] Container deletion skipped: no backup in this run; container=%s", container)
            return False
        backup_service = self._backup_service(container)
        if progress.is_finished(delete_task):
            if not backup_service.source_container_exists():
                logging.info("[DailyScheduler] Container already deleted; container=%s", container)
                return False
            logging.warning("[DailyScheduler] Container exists again after an earlier deletion; deleting again; container=%s", container)
        if not EnvConfig.delete_after_backup():
            logging.info("[DailyScheduler] Container deletion skipped: DELETE_AFTER_BACKUP=false; container=%s", container)
            return False
        if BlobUtils.is_running_locally():
            logging.warning("[DailyScheduler] DELETE_AFTER_BACKUP ignored on a local run; container %s kept", container)
            return False

        logging.info("[DailyScheduler] Deleting backed-up container: DELETE_AFTER_BACKUP=true; container=%s", container)
        for attempt in range(1, progress.MAX_ATTEMPTS + 1):
            try:
                deleted = backup_service.delete_source_container()
            except Exception:
                logging.exception("[DailyScheduler] Container deletion attempt %d failed; container=%s", attempt, container)
                deleted = False
            if deleted:
                progress.record(delete_task, True)
                return True
        logging.error("[DailyScheduler] Container deletion stopped after %d attempts; container=%s", progress.MAX_ATTEMPTS, container)
        return False

    def _run_task(self, progress, task: str, label: str, symbol: str, work) -> bool | None:
        """Run one symbol's work. Returns None when the time budget is used up (caller must stop).

        A failure for one symbol must never stop the remaining symbols.
        """
        if progress is not None and progress.is_finished(task):
            return True
        if self._out_of_time():
            return None
        try:
            result = work()
            success = result is not False
        except DailyBudgetExceeded:
            return None
        except Exception as ex:
            logging.exception(f"[DailyScheduler] {label} sync failed for {symbol}; continuing with next symbol: {ex!r}")
            success = False
        if progress is not None:
            progress.record(task, success)
        return success

    def _sync_history_for_symbol(self, symbol, ranges, candle_cache, *, managers=None) -> bool:
        try:
            instrument = bdm.InstrumentResolver.resolve(symbol)
        except Exception as ex:
            logging.exception(f"[DailyScheduler] Failed to resolve instrument for {symbol}: {ex!r}")
            return False
        succeeded = False
        brokers = bdm.PreferredBrokers.managers() if managers is None else managers
        for broker_name, manager in brokers.items():
            any_ok = False
            for seg_start, seg_end in ranges:
                if self._out_of_time():
                    # Ranges already cached are skipped on the next run, so this symbol resumes cheaply.
                    raise DailyBudgetExceeded(symbol)
                ok = self._fetch_history_if_missing(
                    manager, broker_name, instrument, candle_cache, seg_start.to_pydatetime(), seg_end.to_pydatetime()
                )
                any_ok = any_ok or bool(ok)
            if not any_ok:
                logging.warning(
                    f"[DailyScheduler] {instrument.symbol} ({broker_name}) history fetch returned no data or failed for all ranges"
                )
            succeeded = succeeded or any_ok
        return succeeded

    def _sync_option_chain_for_symbol(self, symbol, chain_cache) -> bool:
        IST_TZ = pytz.timezone(MarketTimes.timezone())
        try:
            instrument = bdm.InstrumentResolver.resolve(symbol)
        except Exception as ex:
            logging.exception(f"[DailyScheduler] Failed to resolve instrument for {symbol}: {ex!r}")
            return False

        saved = False
        for broker_name, manager in bdm.PreferredBrokers.managers().items():
            try:
                today = datetime.now(IST_TZ).strftime("%Y-%m-%d")
                cache_key = (broker_name, instrument.symbol, today)
                expiries = LiveScheduler._expiries_for(manager, broker_name, instrument) or []
                if expiries:
                    EXPIRIES_CACHE[cache_key] = expiries
                else:
                    logging.warning(
                        f"[DailyScheduler] {instrument.symbol} ({broker_name}) expiries not resolved during pre-market prefetch; running here and LiveScheduler will fetch on demand"
                    )
            except Exception as ex:
                logging.exception(f"[DailyScheduler] {instrument.symbol} ({broker_name}) failed to prefetch expiries: {ex!r}")

            saved = bool(self._fetch_option_chain(manager, broker_name, instrument, chain_cache)) or saved
        # Keep only today's dated folder in broker-master; drop prior days' master CSVs
        bdm.MasterFileCache.cleanup_old_dated_folders()

        return saved

    @staticmethod
    def _missing_day_ranges(missing: list, merge_gap_days: int = 3) -> list[tuple[date, date]]:
        """Turn slot-level gaps into whole-day (first, last) ranges so each gap costs one broker request.

        Ranges closer than `merge_gap_days` (a weekend) are merged; re-fetching cached days is harmless.
        """
        days = sorted((start.date(), (end - timedelta(seconds=1)).date()) for start, end in missing)
        merged: list[list[date]] = []
        for first, last in days:
            if merged and (first - merged[-1][1]).days <= merge_gap_days:
                merged[-1][1] = max(merged[-1][1], last)
            else:
                merged.append([first, last])
        return [(first, last) for first, last in merged]

    def _fetch_history_if_missing(self, manager, broker_name, instrument, candle_cache, start_date, end_date) -> bool:
        """Fetch only the days in [start_date, end_date] that the cache lacks, e.g. the dates since the last run."""
        symbol = instrument.symbol
        try:
            missing = candle_cache.get_missing_date_ranges(symbol, start_date, end_date, interval=self.history_interval)
            if not missing:
                logging.info(f"[DailyScheduler] {symbol} ({broker_name}) history already cached; skipping fetch")
                return True

            fetched = False
            for first, last in self._missing_day_ranges(missing):
                if self._fetch_history_days(manager, broker_name, instrument, candle_cache, first, last):
                    fetched = True
            return fetched
        except Exception as ex:
            logging.exception(f"[DailyScheduler] {symbol} ({broker_name}) history fetch failed: {ex!r}")
            return False

    def _fetch_history_days(self, manager, broker_name, instrument, candle_cache, first: date, last: date) -> bool:
        symbol = instrument.symbol
        response = manager.get_historical_data(
            instrument, self.history_interval, "EQUITY", first.strftime("%Y-%m-%d"), last.strftime("%Y-%m-%d")
        )
        candles = bdm.HistoryNormalizer.to_candles(broker_name, response)
        if not candles:
            reason = bdm.fyers_error_text(response) or "no candles in response"
            logging.warning(f"[DailyScheduler] {symbol} ({broker_name}) history fetch {first}..{last} empty: {reason}")
            return False

        candle_cache.clean_and_save_candles(
            symbol, candles, interval=self.history_interval,
            fetch_start=datetime.combine(first, dtime.min), fetch_end=datetime.combine(last, dtime(23, 59, 59)),
        )
        logging.info(
            f"[DailyScheduler] {symbol} ({broker_name}) history {first}..{last} fetched & cached ({len(candles)} candles)"
        )
        return True

    @staticmethod
    def _fetch_option_chain(manager, broker_name, instrument, chain_cache) -> bool:
        """Single strikecount=10 snapshot - no expiry-range resolution, unlike LiveScheduler.

        Returns True only when rows were saved, so an empty or failed snapshot can be retried.
        """
        IST_TZ = pytz.timezone(MarketTimes.timezone())
        try:
            chain = manager.get_option_chain(instrument, strikecount=10)
            now_sec = datetime.now(IST_TZ).second
            try:
                pb = int(EnvConfig.env("PARALLEL_BATCH_SIZE", "5") or "5")
                required_seconds = math.ceil(len(EnvConfig.option_chain_symbols()) / pb) if pb > 0 else 0
                batch_second = now_sec % required_seconds if required_seconds else now_sec
            except Exception:
                batch_second = now_sec
            rows = chain_cache.save_fyers_response(
                instrument.symbol, chain, source=broker_name, batch_second=batch_second
            )
            if not rows:
                reason = bdm.fyers_error_text(chain) or "no rows in response"
                logging.warning(f"[DailyScheduler] {instrument.symbol} ({broker_name}) option chain empty: {reason}")
                return False
            logging.info(f"[DailyScheduler] {instrument.symbol} ({broker_name}) option chain cached ({rows} rows)")
            return True
        except Exception as ex:
            logging.exception(f"[DailyScheduler] {instrument.symbol} ({broker_name}) option chain fetch failed: {ex!r}")
            return False
