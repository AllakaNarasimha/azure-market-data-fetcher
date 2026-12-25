---
title: "Storage Package Contract"
description: "Contracts for market-data persistence, local cache files, and Azure Blob interactions."
ms.topic: reference
---

## Overview

This package persists candle, quote, India VIX, and option-chain data in Parquet files and provides Azure Blob listing, fetch, upload, and index-generation operations. Cache managers select local-file or BlobSync-backed persistence based on `BlobUtils.is_running_locally()`.

## Interface

- `ParquetCacheManager` validates, saves, loads, and queries candle data and missing date ranges. See `[parquet_cache_manager.py:ParquetCacheManager.save_candles]`, `[parquet_cache_manager.py:ParquetCacheManager.clean_and_save_candles]`, `[parquet_cache_manager.py:ParquetCacheManager.load_candles]`, and `[parquet_cache_manager.py:ParquetCacheManager.get_missing_date_ranges]`.
- `CacheRegistry`, `CacheGapDetector`, `MarketSession`, and `TimestampUtils` provide registry persistence, gap detection, market-session boundaries, and timestamp conversion. See `[parquet_cache_manager.py:CacheRegistry]`, `[parquet_cache_manager.py:CacheGapDetector]`, `[parquet_cache_manager.py:MarketSession]`, and `[parquet_cache_manager.py:TimestampUtils]`.
- `QuoteCacheManager` saves Fyers quote responses and loads a symbol's daily cache. See `[market_data_cache.py:QuoteCacheManager.save]`, `[market_data_cache.py:QuoteCacheManager.save_fyers_response]`, and `[market_data_cache.py:QuoteCacheManager.load]`.
- `IndiaVixCacheManager` extracts India VIX data, saves rows, and loads a day's cache. See `[market_data_cache.py:IndiaVixCacheManager.extract]`, `[market_data_cache.py:IndiaVixCacheManager.save_rows]`, and `[market_data_cache.py:IndiaVixCacheManager.load]`.
- `OptionChainCacheManager` saves single or batched Fyers option-chain responses, loads daily data and expiries, and reconstructs a symbol's cached history. See `[market_data_cache.py:OptionChainCacheManager.save_fyers_response]`, `[market_data_cache.py:OptionChainCacheManager.save_fyers_responses_batch]`, `[market_data_cache.py:OptionChainCacheManager.load]`, `[market_data_cache.py:OptionChainCacheManager.load_expiries]`, and `[market_data_cache.py:OptionChainCacheManager.load_symbol_history]`.
- `MarketDataStorageClient` lists container paths, fetches file bytes, uploads content, and renames folders. See `[market_data_storage_client.py:MarketDataStorageClient.list_folders_in_container]`, `[market_data_storage_client.py:MarketDataStorageClient.list_files_in_subfolder]`, `[market_data_storage_client.py:MarketDataStorageClient.list_folders_recursively]`, `[market_data_storage_client.py:MarketDataStorageClient.fetch_file_content]`, `[market_data_storage_client.py:MarketDataStorageClient.upload_file_content]`, and `[market_data_storage_client.py:MarketDataStorageClient.rename_folder]`.
- `AzureBlobMarketIndexer` creates and uploads a CSV index for a Parquet input. See `[azure_blob_market_indexer.py:AzureBlobMarketIndexer.generate_and_upload_index]`.

## Invariants

- Candle rows are checked for the configured OHLCV columns, numeric values, and valid OHLC relationships before saving. See `[parquet_cache_manager.py:CacheConstants.OHLCV_COLUMNS]`, `[parquet_cache_manager.py:ParquetCacheManager._validate_candle_dataframe]`, and `[parquet_cache_manager.py:ParquetCacheManager.clean_and_save_candles]`.
- Symbols are percent-encoded before being used in cache partition paths. See `[parquet_cache_manager.py:ParquetCacheManager._fs_symbol]` and `[market_data_cache.py:_fs_symbol]`.
- Snapshot upserts and local deduplication use manager-specific keys: quote `(symbol, source, fetched_at)`, India VIX `(source, via_symbol, fetched_at)`, and option-chain `(symbol, source, expiry_timestamp, fetched_at)`. See `[market_data_cache.py:QuoteCacheManager.save]`, `[market_data_cache.py:IndiaVixCacheManager.KEYS]`, and `[market_data_cache.py:OptionChainCacheManager.save_fyers_response]`.
- Candle gap detection excludes timestamps covered by cached records or registry off-periods. See `[parquet_cache_manager.py:CacheGapDetector.get_missing_ranges]`.

## Side Effects

- Cache managers create and update local Parquet files and may download missing blobs into their cache paths; in non-local mode they use `BlobSync`-backed Parquet operations. See `[parquet_cache_manager.py:_local_cache_root]`, `[parquet_cache_manager.py:ParquetCacheManager._write_partitions]`, `[parquet_cache_manager.py:ParquetCacheManager._load_partition]`, `[market_data_cache.py:QuoteCacheManager.load]`, `[market_data_cache.py:IndiaVixCacheManager.load]`, `[market_data_cache.py:OptionChainCacheManager.load]`, and `[market_data_cache.py:OptionChainCacheManager.load_expiries]`.
- `ParquetCacheManager.load_candles` can save resampled data when it derives missing intervals. See `[parquet_cache_manager.py:ParquetCacheManager.load_candles]`.
- `MarketDataStorageClient.upload_file_content` uploads through `BlobSync` outside local mode and writes to the mirrored local blob root in local mode. Other package upload paths also delegate to `BlobSync`, including `[parquet_cache_manager.py:ParquetCacheManager._write_partitions]` and `[market_data_cache.py:QuoteCacheManager.save]`.
- No Cloudflare R2- or S3-specific upload client or bucket operation appears in the reviewed `storage` source files. The upload methods above delegate to `BlobSync`/`BlobUtils`; their implementation is outside this package scope, so this is not a repo-wide statement.
- `AzureBlobMarketIndexer._ensure_local_parquet` downloads blob bytes to a temporary file named from the blob basename. `generate_and_upload_index` removes that temporary input after processing; the generated CSV is uploaded to Azure when available or moved to the local mirrored blob root. See `[azure_blob_market_indexer.py:AzureBlobMarketIndexer._ensure_local_parquet]` and `[azure_blob_market_indexer.py:AzureBlobMarketIndexer.generate_and_upload_index]`.
- `MarketDataStorageClient.fetch_file_content` requires an Azure container client and raises when one is unavailable. See `[market_data_storage_client.py:MarketDataStorageClient.fetch_file_content]`.

## Verification

- Run: `python -m pytest tests/ -q` (recorded in `python.yml`; not run during documentation bootstrapping).
