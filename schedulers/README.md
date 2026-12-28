---
title: "Schedulers"
description: "Contracts for scheduled market-data collection, progress tracking, and backup orchestration."
ms.topic: reference
---

## Overview

This package coordinates pre-market history and option-chain collection, in-market option-chain collection, calendar and test-mode decisions, resumable task progress, and backup orchestration. `DailyScheduler` runs history and option-chain tasks with optional time-budget progress [daily_scheduler.py:DailyScheduler.run], while `LiveScheduler` gates concurrent option-chain collection on market availability [live_scheduler.py:LiveScheduler.run; live_scheduler.py:LiveScheduler._run_async].

## Interface

- `DailyScheduler` provides `run`, `run_backup`, and `run_forced_backup` [daily_scheduler.py:DailyScheduler.run; daily_scheduler.py:DailyScheduler.run_backup; daily_scheduler.py:DailyScheduler.run_forced_backup].
- `DailyBudgetExceeded` is the signal that stops a task when its invocation budget expires [daily_scheduler.py:DailyBudgetExceeded; daily_scheduler.py:DailyScheduler._run_task].
- `LiveScheduler.run` starts market-window option-chain collection for configured or supplied symbols [live_scheduler.py:LiveScheduler.run].
- `DailyProgress` loads, saves, records, annotates, and filters per-task completion state; `STATE_CONTAINER` and `STATUS_DONE` identify the normal progress container and completion value [daily_progress.py:DailyProgress; daily_progress.py:DailyProgress.record; daily_progress.py:DailyProgress.note; daily_progress.py:DailyProgress.pending; daily_progress.py:STATE_CONTAINER; daily_progress.py:STATUS_DONE].
- `MarketCalendar.get_trading_days_back` and `MarketCalendar.is_holiday` provide trading-day ranges and weekend/holiday checks [market_calendar.py:MarketCalendar.get_trading_days_back; market_calendar.py:MarketCalendar.is_holiday].
- `SchedulerContext`, `build_scheduler_context`, `is_test_mode`, `is_market_open`, and `calculate_dynamic_option_chain_cron` expose scheduler mode, cache, market-window, and cron decisions [scheduler_utils.py:SchedulerContext; scheduler_utils.py:build_scheduler_context; scheduler_utils.py:is_test_mode; scheduler_utils.py:is_market_open; scheduler_utils.py:calculate_dynamic_option_chain_cron].

## Invariants

- Daily work stops after market close, skips applicable holidays, and can resume remaining symbol tasks when a time budget is supplied [daily_scheduler.py:DailyScheduler.run; daily_scheduler.py:DailyScheduler._out_of_time].
- Progress is keyed by run date, with a test-run suffix when configured; completed tasks and tasks that reached `MAX_ATTEMPTS` are not retried [daily_scheduler.py:DailyScheduler._run_key; daily_progress.py:DailyProgress.is_finished; daily_progress.py:DailyProgress.MAX_ATTEMPTS].
- Live collection proceeds only while the market is open and test-mode rules permit it [live_scheduler.py:LiveScheduler._can_collect; scheduler_utils.py:is_market_open; scheduler_utils.py:is_test_mode].
- Trading-day checks exclude weekends and the configured NSE holiday dates; history windows are split so each segment stays within the requested calendar-span limit [market_calendar.py:MarketCalendar.is_holiday; market_calendar.py:MarketCalendar.get_trading_days_back].
- A failure processing one symbol is caught and recorded without stopping the remaining daily symbols [daily_scheduler.py:DailyScheduler._run_task].
- `LiveScheduler.run` does not itself pace batch starts; the timer that invokes it in batches enforces the minimum gap between batch starts (`OPTION_CHAIN_BATCH_SPACING_SECONDS`) [function_app.py:OPTION_CHAIN_BATCH_SPACING_SECONDS].

## Side Effects

- Daily and live jobs call broker APIs and save market data through Parquet and option-chain cache managers; they pass the selected test-cache directory to those managers when test caching is active [daily_scheduler.py:DailyScheduler.run; daily_scheduler.py:DailyScheduler._fetch_history_days; daily_scheduler.py:DailyScheduler._fetch_option_chain; live_scheduler.py:LiveScheduler.run; live_scheduler.py:LiveScheduler._fetch_option_chain_range].
- Progress state is read and written as local JSON when running locally, or through the configured Azure Blob container otherwise [daily_progress.py:DailyProgress._load; daily_progress.py:DailyProgress.save].
- Backup methods delegate container backup to `MarketDataBackupService`, may request source-container deletion subject to configuration and runtime guards, and send backup-status notifications [daily_scheduler.py:DailyScheduler._backup_container; daily_scheduler.py:DailyScheduler._delete_backed_up_container; daily_scheduler.py:DailyScheduler._notify_backup_status].
- Daily runs may remove old dated broker-master folders [daily_scheduler.py:DailyScheduler.run; daily_scheduler.py:DailyScheduler._sync_option_chain_for_symbol].

## Verification

- Run: `pytest`
