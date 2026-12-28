---
title: "Azure Market Data Fetcher Blueprint"
description: "Architecture contract for market-data scheduling, broker access, local downloads, and storage."
ms.topic: reference
---

## System Overview

The Python Azure Functions application schedules market-data collection and backup work. `app_settings.py` loads runtime configuration and derives market schedules; `function_app.py` exposes an HTTP health route and conditionally registers timer triggers. Scheduler, broker, storage, and shared utility boundaries are documented in the linked package contracts.

The repository also contains a local runner and a historical option-data fetcher. Local outputs are not part of the Azure deployment package: `.funcignore` excludes `local_runner/`, `results/`, and other local-only artifacts. The CI pipeline uses Python 3.11 for packaging and runs the test suite (see `python.yml`).

## Local Data Handoff

The source code documents several distinct local output locations:

* The historical option-data config defaults to `results/contracts/expiry-data`, with Parquet data and JSON manifests. When run through `local_runner`, the default output is `LOCAL_RESULTS_DIR/contracts/expiry-data`; the runner preserves an existing legacy results folder before falling back to OneDrive or `results/`. See `[history_option_data/models/config.py:HistoryOptionDataConfig.output_dir]`, `[history_option_data/storage/store.py:OptionDataStore]`, and [the local runner contract](./local_runner/README.md).
* Bulk local candle history defaults to `LOCAL_RESULTS_DIR/local_runner/history`; the local runner defaults that root as described in [the local runner contract](./local_runner/README.md). See `[local_runner/run_local.py:download_history]`.
* The container download utility writes archives under `~/downloads`; its optional `--link` operation uploads to Azure Blob Storage. See `[scripts/download_container.sh:OUT]` and `[scripts/download_container.sh:--link]`.

Shared application uploads use Azure Blob Storage through [`BlobSync`](./utils/README.md). No Cloudflare R2 upload is documented for the `BlobSync` and container-download paths described here; transferring local artifacts to R2 is a separate step. The local `results/` output is excluded from Azure deployment by `.funcignore`.

## Local Interface & Invariants

* `function_app.py` registers the `health` HTTP route, scheduled daily and backup jobs, conditional backup jobs, and the optional option-chain timer. See `[function_app.py:health]`, `[function_app.py:daily_job]`, `[function_app.py:daily_market_backup]`, and `[function_app.py:option_chain_fetcher]`.
* The option-chain timer keeps batch starts at least `OPTION_CHAIN_BATCH_SPACING_SECONDS` (1 second) apart to stay under the broker's per-second call limit. See `[function_app.py:OPTION_CHAIN_BATCH_SPACING_SECONDS]`.
* `app_settings.py` derives timezone, mode, symbols, history defaults, batch size, and the dynamic option-chain schedule from `EnvConfig`. See `[app_settings.py:EnvConfig.load_local_settings]` and `[app_settings.py:DYNAMIC_OPTION_CHAIN_CRON]`.
* `summary_oi_data.py` provides live-cache and test-cache arrival summaries; optional arguments write CSV results. See `[summary_oi_data.py:generate_stock_arrival_summary]` and `[summary_oi_data.py:generate_test_stock_arrival_summary]`.
* Test-mode settings select the production schedule only when `RUN_ON_MARKET_HOURS` is enabled. See `[app_settings.py:USE_PROD_SCHEDULE]` and `[function_app.py:DAILY_JOB_CRON]`.

## Subdirectories & System Boundaries

* [brokers](./brokers/README.md) contains broker authentication, data access, and related integrations.
* [history_option_data](./history_option_data/README.md) contains the reusable historical option-data download workflow and its client, model, step, and storage boundaries.
* [local_runner](./local_runner/README.md) runs selected Function App workflows locally and records local output paths.
* [schedulers](./schedulers/README.md) coordinates scheduled market-data and backup work.
* [scripts](./scripts/README.md) contains standalone repository utilities.
* [services](./services/README.md) contains supporting services such as backup and Telegram integration.
* [storage](./storage/README.md) contains Azure Blob, cache, and Parquet storage components.
* [utils](./utils/README.md) contains shared configuration, cache, date, and data helpers.

## Global Invariants

* Runtime behavior is selected from environment-backed settings initialized by `app_settings.py`.
* Azure deployment excludes local runners, local results, and standalone development utilities through `.funcignore`.

## Global Side Effects

* Timer handlers call scheduler operations that access broker and storage integrations. See `[function_app.py:daily_job]` and `[function_app.py:option_chain_fetcher]`.
* The health route is anonymous and returns a static status response. See `[function_app.py:health]`.
* Arrival-summary functions read cached Parquet data and can write CSV files when output options are supplied. See `[summary_oi_data.py:generate_stock_arrival_summary]`.

## System Verification

Run: `python -m pytest tests/ -q`
