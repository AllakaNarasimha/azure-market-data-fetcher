---
title: "Scripts"
description: "Standalone utilities for storage inspection, download, format checks, and account migration."
---

## Overview

This directory contains manually run diagnostics and Azure Storage utilities. The storage-account migration runbook is documented in [README_migrate_storage_account.md](./README_migrate_storage_account.md).

## Interface

- [check_option_chain_gaps.py:main] accepts a date, symbol list, expected-expiry count, optional CSV path, and `--no-save`; it reports missing collection minutes and expiries.
- [check_parquet_format.py:check_candles] and [check_parquet_format.py:check_option_chain] fetch sample Fyers data and inspect the resulting Parquet cache format.
- [download_container.sh:dl_one] downloads named blobs for the container archive operation; [download_container.sh:--link] uploads the generated ZIP files to the Azure `downloads` container and prints expiring download URLs.
- [list_parquets.py:get_matches] lists Parquet blobs under a prefix; [list_parquets.py:all_matches] and [list_parquets.py:axis_matches] are written to local text files.
- [migrate_storage_account.sh:--cutover], [migrate_storage_account.sh:--verify], and [migrate_storage_account.sh:--delete-old] select migration phases.

## Invariants

- [download_container.sh:--delete] is the explicit cleanup mode; the script does not delete downloaded ZIPs or their Azure `downloads` copies in the normal download flow.
- [migrate_storage_account.sh:PHASE] defaults to `copy`; cutover, verification, and deletion are separate explicit phases.
- [check_option_chain_gaps.py:--no-save] skips saving the report Parquet to storage; [check_option_chain_gaps.py:--csv] independently enables a local CSV output.
- [check_parquet_format.py:check_candles] uses a temporary cache and mocks the blob sync object, so this diagnostic does not upload those sample files.
- [check_parquet_format.py:FyersDataManager] is called directly, not through `RateLimitedFyersClient`; repeated or scripted runs are not paced against the broker's per-second/per-minute call limits (see [history_option_data/clients/README.md](../history_option_data/clients/README.md)).

## Side Effects

- [download_container.sh:OUT] writes ZIP archives and merge instructions under `~/downloads`; [download_container.sh:TMP] stages downloads and temporary report data under `~/.dl_tmp`, which is removed by its exit trap.
- [download_container.sh:--link] creates/uses the Azure `downloads` container, uploads generated ZIPs there, and emits 24-hour SAS URLs.
- [check_option_chain_gaps.py:save_report] persists its Parquet report through the storage client; when `--csv` is supplied, [check_option_chain_gaps.py:main] also writes the requested CSV path.
- [list_parquets.py:all_matches] and [list_parquets.py:axis_matches] are written as `candles_parquet_list.txt` and `axisbank_parquet_list.txt` in the current working directory.
- [migrate_storage_account.sh:PHASE] selects Azure CLI operations to copy blobs, update Function App settings, inspect the app, or delete the old account.

## Local downloads and R2/S3 scope

Across the reviewed non-test source in `local_runner/`, `scripts/`, `services/`, and `utils/`, no Cloudflare R2 or S3 upload path is present. The direct blob-container download output is ZIP archive(s) under `~/downloads` ([download_container.sh:OUT], [download_container.sh:dl_one]); its optional `--link` flow uploads those ZIPs to Azure Blob Storage only ([download_container.sh:--link]). Other local outputs that could be staged for a separate later transfer include runner history and option-chain data under `results/` ([local_runner/run_local.py:download_history], [local_runner/run_local.py:download_option_chain_data]), the temporary Parquet-format diagnostic cache ([check_parquet_format.py:check_candles]), and the optional CSV report ([check_option_chain_gaps.py:--csv]). The backup service's fallback is Azure Blob ([services/market_data_backup_service.py:MarketDataBackupService._save_failed_zip]), while general blob upload is Azure-backed ([utils/blob_utils.py:BlobSync.upload]). These are bounded-scope findings, not claims about other repository packages.

## Verification

- Run: `pytest` from the repository root (not run during documentation bootstrapping).
