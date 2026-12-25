---
title: "Utilities"
description: "Shared environment, Azure Blob, cache, time, date-range, and dataframe helpers."
---

## Overview

This package supplies shared configuration and storage helpers used by the application's runners, schedulers, services, and data-processing code.

## Interface

- [blob_utils.py:BlobUtils] centralizes Azure Blob container names, client creation, container creation, and upload helpers.
- [blob_utils.py:BlobSync] provides blob reads, writes, listing, folder renaming, container management, local-path synchronization, and Parquet backend selection.
- [env_config.py:EnvConfig] centralizes environment reads, test overrides, typed settings, and local-settings loading.
- [cache_utils.py:should_use_test_cache], [cache_utils.py:local_results_subdir], and [cache_utils.py:local_log_dir] provide test-cache routing and local output paths.
- [date_windows.py:split_date_range] divides an inclusive ISO date range into bounded windows.
- [df_utils.py:DFUtils.prepare_ist_candle_dataframe] converts candle rows to a sorted timezone-adjusted DataFrame indexed by timestamp.
- [market_times.py:MarketTimes] exposes the configured timezone and market-hour values; [parquet_options.py:PARQUET_COMPRESSION] is the shared Parquet compression setting.
- [shared_cache.py:EXPIRIES_CACHE] is the process-scoped shared expiry cache.

## Invariants

- [blob_utils.py:BlobSync.download_if_missing] and [blob_utils.py:BlobSync.upload] are no-ops when BlobSync is disabled for a local run.
- [blob_utils.py:BlobSync._resolve_blob_name] applies the test-mode prefix only when the resolved blob container is the test container.
- [blob_utils.py:BlobUtils.upload_creating_container] creates a missing container only after an upload reports that the container is missing; reads do not create containers.
- [blob_utils.py:BlobSync.open_parquet] uses the configured DataLake integration when enabled and selects the SDK backend only when that integration is disabled.
- [env_config.py:EnvConfig.env] prefers registered overrides to process environment values; [env_config.py:EnvConfig.clear_overrides] clears those overrides.
- [date_windows.py:split_date_range] returns consecutive inclusive windows no larger than `max_days` for valid ISO date ranges.

## Side Effects

- [blob_utils.py:BlobSync.download_if_missing], [blob_utils.py:BlobSync.upload], [blob_utils.py:BlobSync.upload_content], and [blob_utils.py:BlobSync.upload_content_with_fallback] may read or write Azure Blob Storage when live storage is enabled.
- [blob_utils.py:BlobSync._write_parquet_locally] creates parent directories and writes Parquet files; [blob_utils.py:BlobSync.download_if_missing] may create local parent directories and write downloaded bytes.
- [cache_utils.py:local_log_dir] creates the local logs directory; [cache_utils.py:should_use_test_cache] selects local or temporary cache roots based on runtime mode.
- [env_config.py:EnvConfig.load_local_settings] may read a local settings file and register its values as overrides.
- [blob_utils.py:BlobSync.rename_blob_folder] copies blobs to new names and deletes the original names after each copy.

## Verification

- Run: `pytest` from the repository root (not run during documentation bootstrapping).
