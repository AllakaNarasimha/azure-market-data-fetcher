---
title: "Historical Option Data Storage"
description: "Local option-chain files, readers, reports, and the loopback chain viewer."
ms.topic: reference
---

## Overview

This package persists option-chain state and provides Parquet readers, coverage reports, strike selection, a chain view, and a loopback HTTP viewer. [store.py:OptionDataStore] [duckdb_reader.py:OptionDataReader] [catalog.py:candle_coverage] [strike_selector.py:StrikeSelector] [option_chain_view.py:OptionChainView.build] [chain_server.py:serve]

## Interface

- `OptionDataStore` reads and writes expiry dates, contract lists, per-expiry manifests, and contract candles. [store.py:OptionDataStore]
- `OptionDataReader` queries saved option and underlying candle files; it can also save chain snapshots. [duckdb_reader.py:OptionDataReader]
- `OptionChainView.build` returns a serializable chain view for the selected time. [option_chain_view.py:OptionChainView.build]
- `StrikeSelector` and `Leg` represent strike selection rules and option positions. [strike_selector.py:StrikeSelector] [strike_selector.py:Leg]
- `candle_coverage`, `expiry_dates_coverage`, `greeks_coverage`, and `contract_coverage` report saved data. [catalog.py:candle_coverage] [catalog.py:expiry_dates_coverage] [catalog.py:greeks_coverage] [catalog.py:contract_coverage]
- `ChainApi` and `serve` expose the local browser viewer. [chain_server.py:ChainApi] [chain_server.py:serve]

## Invariants

- The store places expiry-date JSON, contract-list JSON, and contract history under its configured output directory. The configuration default is `results/contracts/expiry-data`. [store.py:OptionDataStore.__init__] [store.py:OptionDataStore.expiry_dates_file] [store.py:OptionDataStore.contracts_file] [store.py:OptionDataStore.history_folder] [models/config.py:HistoryOptionDataConfig.output_dir]
- `OptionDataReader` reads option candles from the store's history folders and requires an `underlying_dir` to read underlying candles. [duckdb_reader.py:OptionDataReader._candles] [duckdb_reader.py:OptionDataReader._underlying]
- `LotSizeStore.ensure` leaves an existing lot-size file unchanged; when no dated-table rows are available it asks the Fyers master callback for a current value. [lot_size.py:LotSizeStore.ensure]
- The reader retains at most `CACHED_DAYS` day entries in its in-memory caches. [duckdb_reader.py:CACHED_DAYS] [duckdb_reader.py:OptionDataReader._evict]

## Side Effects

- Downloaded option candles are written as local Parquet files under the configured store directory. The output path is supplied through `HistoryOptionDataConfig.output_dir`; the default is `results/contracts/expiry-data`. [steps/download_steps.py:ContractCandlesStep._download_contract] [store.py:OptionDataStore.save_candles] [models/config.py:HistoryOptionDataConfig.output_dir]
- Expiry dates, contract lists, and manifests are written as local JSON; the shared writer creates parent directories. [store.py:OptionDataStore.save_expiry_dates] [store.py:OptionDataStore.save_contracts] [manifest.py:ExpiryManifest.save] [layout.py:write_json]
- Lot-size data is saved as local Parquet under `LOCAL_RESULTS_DIR/lot-sizes` or `results/lot-sizes`; the fallback may call the Fyers symbol master. [lot_size.py:default_lot_size_dir] [lot_size.py:LotSizeStore.ensure] [lot_size.py:_master_lot_size]
- Snapshot methods write local Parquet files. [duckdb_reader.py:OptionDataReader.save_chain_snapshot] [duckdb_reader.py:OptionDataReader.save_day_snapshots]
- `serve` binds an HTTP server to `127.0.0.1`, can open the browser, and serves the bundled page and JSON routes. [chain_server.py:serve] [chain_server.py:make_handler]

## R2/S3 and Local Output Boundary

No R2/S3 client or upload operation appears in the source files within this assigned package scope. This is a bounded finding, not a claim about the rest of the repository. The confirmed option-history output is a local Parquet write from the downloaded API response; underlying candle synchronization is delegated to the injected source, so its storage or any later upload is outside this package's implementation. [steps/download_steps.py:ContractCandlesStep._download_contract] [store.py:OptionDataStore.save_candles] [steps/download_steps.py:UnderlyingCandlesStep.run] [clients/interfaces.py:UnderlyingCandleSource.sync]

## Verification

- Run: `python -m pytest tests/ -q`
