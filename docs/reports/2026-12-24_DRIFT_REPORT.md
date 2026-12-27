---
title: "EGM Drift Report"
description: "Source-to-contract drift findings for the generated repository README contracts."
ms.date: 2026-12-24
ms.topic: reference
---

## brokers/README.md

* **[Medium] Unexplained deviation**: The contract implies that `BrokerAuth` provides sessions for both brokers, but the code exposes a session only for Fyers.
  * Design: `brokers/README.md:9` says Dhan and Fyers have clients, sessions, and access tokens.
  * Code: `brokers/broker_authenticate.py:498-503` defines `get_dhan_client`; `brokers/broker_authenticate.py:519-525` defines `get_fyers_session`. A scoped search found only `get_fyers_session`.
  * Priority: A caller relying on a documented Dhan session API would not find one.
  * Proposed action: Design correction

* **[Medium] Unexplained deviation**: The master-file cache description omits cleanup that deletes dated broker-master blobs other than the current day.
  * Design: `brokers/README.md:23` describes master-file caching and Blob Storage behavior.
  * Code: `brokers/broker_data_manager.py:153-173` lists dated blobs and deletes prior dates in `cleanup_old_dated_folders`.
  * Priority: Omitting the deletion side effect may mislead readers about data retention.
  * Proposed action: Design correction

* **[Low] Unexplained deviation**: The contract omits the per-request historical-data date-window limit and the behavior when one window fails.
  * Design: `brokers/README.md:11,24` lists historical-data operations and broker API calls.
  * Code: `brokers/broker_data_manager.py:603` sets `MAX_HISTORY_DAYS = 100`; `brokers/broker_data_manager.py:647-661` splits ranges and returns an error response rather than reporting a partial range as complete.
  * Priority: Callers may not know the supported range limit or how a failed window affects the result.
  * Proposed action: Design correction

## history_option_data/clients/README.md

* **[Medium] Unexplained deviation**: The contract describes `rate_limit_retries` as a retry count, but the code uses it as the maximum total attempts, with at least one attempt.
  * Design: `history_option_data/clients/README.md:24` says matching responses are retried up to `rate_limit_retries`.
  * Code: `history_option_data/clients/rate_limited_client.py:29-36` makes `max(1, rate_limit_retries)` calls.
  * Priority: Readers may expect the configured number of additional attempts after the first call.
  * Proposed action: Design correction

## history_option_data/steps/README.md

* **[Medium] Unexplained deviation**: The contract says requests are cancelled after a stage completes or fails, but shutdown cancels pending futures and waits for running work.
  * Design: `history_option_data/steps/README.md:29` says requests are cancelled after the stage completes or fails.
  * Code: `history_option_data/steps/download_steps.py:165,175` shuts down the executor with `wait=True, cancel_futures=True`.
  * Priority: A caller expecting active requests to stop on failure may instead wait for them to finish.
  * Proposed action: Design correction

## schedulers/README.md

* **[Medium] Unexplained deviation**: The backup side-effect summary omits that the market-data ZIP is sent to Telegram.
  * Design: `schedulers/README.md:34` describes backup side effects and external boundaries.
  * Code: `schedulers/daily_scheduler.py:136-137` describes sending the ZIP to Telegram; `schedulers/daily_scheduler.py:212` invokes the backup service.
  * Priority: Omitting the external data-transfer destination obscures a significant integration boundary.
  * Proposed action: Design correction

* **[Low] Unexplained deviation**: The cache side-effect summary omits India VIX persistence and does not distinguish the live scheduler's caches from the daily scheduler's.
  * Design: `schedulers/README.md:32` describes market-data cache writes.
  * Code: `schedulers/daily_scheduler.py:107-108` creates Parquet and option-chain caches; `schedulers/live_scheduler.py:61-62` creates option-chain and India VIX caches, and `schedulers/live_scheduler.py:107-110` saves VIX rows.
  * Priority: The live scheduler's persisted VIX data path is undocumented.
  * Proposed action: Design correction

## utils/README.md

* **[Medium] Unexplained deviation**: The date-window contract omits a positive-value precondition for `max_days`; zero or negative values can prevent the loop from advancing.
  * Design: `utils/README.md:30` says `split_date_range` returns windows no larger than `max_days` for valid ISO date ranges.
  * Code: `utils/date_windows.py:15-18` computes `window_end` from `max_days` and advances `first` from that result without validating the cap.
  * Priority: A zero or negative cap can cause a non-terminating call.
  * Proposed action: Design correction

## README.md

* **[Medium] Unexplained deviation**: The root contract describes the option-chain timer but omits its one-second minimum spacing between batch starts.
  * Design: `README.md:25,43` documents the timer and global runtime invariants.
  * Code: `function_app.py:135` sets `OPTION_CHAIN_BATCH_SPACING_SECONDS = 1.0`; `function_app.py:157-164` waits between batch starts.
  * Priority: Readers reusing the batch flow may overlook pacing needed to stay under the broker's per-second call limit.
  * Proposed action: Design correction

* **[Low] Unexplained deviation**: The root contract omits direct execution of `function_app.py`, which runs the daily scheduler and may generate and upload a market index.
  * Design: `README.md:49` describes timer-handler side effects.
  * Code: `function_app.py:166-204` runs the daily scheduler and may call `AzureBlobMarketIndexer.generate_and_upload_index`.
  * Priority: This affects the local direct-run path, not the normal timer-triggered interface.
  * Proposed action: Design correction

* **[Low] Unexplained deviation**: The root contract describes CSV output when summary options are supplied but omits that direct script execution creates `summary/` and writes CSV files.
  * Design: `README.md:27,51` describes the summary functions and their optional CSV side effects.
  * Code: `summary_oi_data.py:265-287` creates `summary/` and selects an output CSV when run as a script.
  * Priority: Readers may not expect local files when invoking the script entry point.
  * Proposed action: Design correction

## history_option_data/storage/README.md

* **[Low] Unexplained deviation**: The contract presents the Fyers master callback and listed output directories without noting that both are defaults and can be overridden.
  * Design: `history_option_data/storage/README.md:26,33` describes the Fyers master callback and `LOCAL_RESULTS_DIR`/`results` paths.
  * Code: `history_option_data/storage/lot_size.py:58-61,78` allows `directory` and `master_lot_size` to be injected.
  * Priority: Custom `LotSizeStore` instances can use a different path or callback.
  * Proposed action: Design correction

## scripts/README.md

* **[Low] Unexplained deviation**: The contract says merge instructions are written under `~/downloads`; the script stages them in `~/.dl_tmp` and adds them inside the first ZIP instead.
  * Design: `scripts/README.md:29` says `download_container.sh` writes merge instructions under `~/downloads`.
  * Code: `scripts/download_container.sh:223,232,245-246` sets `GUIDE` under `TMP`, writes it there, then adds it to the ZIP.
  * Priority: Readers may look for a standalone instructions file that the script does not leave in the output folder.
  * Proposed action: Design correction

## history_option_data/README.md

No drift detected.

## history_option_data/models/README.md

No drift detected.

## local_runner/README.md

No drift detected.

## services/README.md

No drift detected.

## storage/README.md

No drift detected.
