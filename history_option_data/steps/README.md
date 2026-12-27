---
title: "Historical Option Data Download Steps"
description: "Sequential download stages and date-window calculations for option-chain history."
ms.topic: reference
---

## Overview

This package defines the stages for syncing underlying candles, retrieving expiry dates and contract lists, and downloading contract candles. [download_steps.py:UnderlyingCandlesStep] [download_steps.py:ExpiryDatesStep] [download_steps.py:ContractListStep] [download_steps.py:ContractCandlesStep] Date-range helpers provide the request windows used by those stages. [date_ranges.py:expiry_window] [date_ranges.py:missing_expiry_ranges] [date_ranges.py:contract_history_range]

## Interface

- `DownloadStep.run` returns the symbols that failed in that stage. [download_steps.py:DownloadStep]
- `UnderlyingCandlesStep`, `ExpiryDatesStep`, `ContractListStep`, and `ContractCandlesStep` implement the workflow stages. [download_steps.py:UnderlyingCandlesStep] [download_steps.py:ExpiryDatesStep] [download_steps.py:ContractListStep] [download_steps.py:ContractCandlesStep]
- `expiry_window`, `missing_expiry_ranges`, and `contract_history_range` calculate the dates requested by the download stages. [date_ranges.py:expiry_window] [date_ranges.py:missing_expiry_ranges] [date_ranges.py:contract_history_range]
- `ExpiryDates` provides windowed expiry-date requests and the `active_*` fields for upcoming contracts to `ExpiryDatesStep` and local availability discovery. [expiry_dates.py:ExpiryDates]
- `ExpiryScope` holds which expiries a run covers (years window or trading dates, month and latest filters) for `ExpiryDatesStep`, `ContractCandlesStep` and the fetcher's plan. [expiry_scope.py:ExpiryScope]

## Invariants

- `PerSymbolStep.run` records a failed symbol and continues with the remaining symbols; expected failures (`RuntimeError`, `ValueError`, `OSError`) are logged as errors, anything else with a traceback. Subclasses implement `_run_symbol`. [download_steps.py:PerSymbolStep.run]
- Expiry-date requests cover only portions not already saved, and saved expiry dates are merged with newly fetched values. [download_steps.py:ExpiryDatesStep._run_symbol]
- Failed contract downloads are not recorded as completed outcomes; manifests save progress in a `finally` block so a later run can resume. [download_steps.py:ContractCandlesStep._download_expiry] [models/manifest.py:ExpiryManifest.is_done]
- Contract candle workers are bounded by configured `parallel_calls`; selected expiry batches are handled by the fetcher until pending work is exhausted or a batch fails. [download_steps.py:ContractCandlesStep._download_expiry] [fetcher.py:HistoryOptionDataFetcher._run_in_batches]

## Side Effects

- The steps call the injected broker API and optional underlying-candle source, and read or write state through `OptionDataStore`. [download_steps.py:ExpiryDatesStep._fetch] [download_steps.py:ContractListStep._run_symbol] [download_steps.py:ContractCandlesStep._download_contract] [download_steps.py:UnderlyingCandlesStep.run]
- Contract candle requests may run in a thread pool and are cancelled after the stage completes or fails. [download_steps.py:ContractCandlesStep._download_expiry]

## Verification

- Run: `python -m pytest tests/ -q`
