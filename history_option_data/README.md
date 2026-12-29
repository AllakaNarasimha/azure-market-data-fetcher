---
title: "Historical Option Data Package"
description: "Contract for fetching, storing, and reading historical option-chain data."
ms.topic: reference
---

## Overview

This package coordinates staged historical option-chain downloads and exposes storage, query, and viewing components. [fetcher.py:HistoryOptionDataFetcher] [storage/store.py:OptionDataStore] [storage/duckdb_reader.py:OptionDataReader] [storage/chain_server.py:serve] Its public exports are listed in [`__init__.py`](./__init__.py). [__init__.py:__all__] The fetcher receives its broker API and optional underlying-candle source from its caller. [fetcher.py:HistoryOptionDataFetcher.__init__]

## Interface

- `HistoryOptionDataConfig` configures symbols, date coverage, concurrency, retries, and output location. [models/config.py:HistoryOptionDataConfig] See [models](./models/README.md).
- `HistoryOptionDataFetcher.get_option_chain_data` runs the enabled download stages and returns an `OptionChainDataResult`. [fetcher.py:HistoryOptionDataFetcher.get_option_chain_data] See [steps](./steps/README.md) and [clients](./clients/README.md).
- `FyersOptionDataApi` and `UnderlyingCandleSource` define the injected API boundaries. [clients/interfaces.py:FyersOptionDataApi] [clients/interfaces.py:UnderlyingCandleSource]
- `OptionDataStore` persists downloaded option-chain data; readers and the local chain viewer are in [storage](./storage/README.md). [storage/store.py:OptionDataStore]

## Invariants

- `HistoryOptionDataConfig` rejects `expiry_batch_size` or `parallel_calls` below one. [models/config.py:HistoryOptionDataConfig.__post_init__]
- The fetcher wraps the supplied Fyers API and executes expiry and contract stages in order; underlying-candle synchronization is added only when configured and a source is supplied. [fetcher.py:HistoryOptionDataFetcher.get_option_chain_data]
- Download stages use the configured store to skip saved data and resume unfinished contract work. [steps/expiry_dates_step.py:ExpiryDatesStep._run_symbol] [steps/contract_candles_step.py:ContractCandlesStep._pending_expiries]
- Selected trading dates include eligible expiries from `trading_from` through `trading_to + 99` calendar days. `enable_non_expired_expiries` defaults to false and excludes expiries on or after today. When enabled, active expiries require the injected `active_contracts` source and use regular History for the selected past dates, with OI and nullable historical Greeks. Expired contracts retain their expired-history route. [steps/date_ranges.py:trading_expiry_window] [steps/expiry_dates_step.py:ExpiryDatesStep] [steps/contract_candles_step.py:ContractCandlesStep._download_active_contract]

## Side Effects

- Broker calls are made through the supplied API; the optional underlying-candle source is invoked through `sync`. [clients/interfaces.py:FyersOptionDataApi] [clients/interfaces.py:UnderlyingCandleSource.sync]
- Option-chain files and manifests are persisted through `OptionDataStore` under its configured output directory. [storage/store.py:OptionDataStore]

## Verification

- Run: `python -m pytest tests/ -q`
