---
title: "Historical Option Data Download Steps"
description: "Sequential download stages and date-window calculations for option-chain history."
ms.topic: reference
---

## Overview

This package defines the stages for syncing underlying candles, retrieving expiry dates and contract lists, and downloading contract candles. [underlying_candles_step.py:UnderlyingCandlesStep] [expiry_dates_step.py:ExpiryDatesStep] [contract_list_step.py:ContractListStep] [contract_candles_step.py:ContractCandlesStep] Date-range helpers provide the request windows used by those stages. [date_ranges.py:expiry_window] [date_ranges.py:missing_expiry_ranges] [date_ranges.py:contract_history_range]

## Interface

- `DownloadStep.run` returns the symbols that failed in that stage. [step_base.py:DownloadStep] `download_steps.py` re-exports every stage, so `from history_option_data.steps.download_steps import ...` keeps working.
- `UnderlyingCandlesStep`, `ExpiryDatesStep`, `ContractListStep`, and `ContractCandlesStep` implement the workflow stages. [underlying_candles_step.py:UnderlyingCandlesStep] [expiry_dates_step.py:ExpiryDatesStep] [contract_list_step.py:ContractListStep] [contract_candles_step.py:ContractCandlesStep]
- `expiry_window`, `missing_expiry_ranges`, and `contract_history_range` calculate the dates requested by the download stages. [date_ranges.py:expiry_window] [date_ranges.py:missing_expiry_ranges] [date_ranges.py:contract_history_range]
- `ExpiryDates` provides windowed expiry-date requests and the `active_*` fields for upcoming contracts to `ExpiryDatesStep` and local availability discovery. [expiry_dates.py:ExpiryDates]
- `ExpiryScope` holds which expiries a run covers (years window or trading dates, month and latest filters) for `ExpiryDatesStep`, `ContractCandlesStep` and the fetcher's plan. [expiry_scope.py:ExpiryScope]

## Invariants

- `PerSymbolStep.run` records a failed symbol and continues with the remaining symbols; expected failures (`RuntimeError`, `ValueError`, `OSError`) are logged as errors, anything else with a traceback. Subclasses implement `_run_symbol`. [step_base.py:PerSymbolStep.run]
- Expiry-date requests cover only portions not already saved, and saved expiry dates are merged with newly fetched values. [expiry_dates_step.py:ExpiryDatesStep._run_symbol]
- Failed contract downloads are not recorded as completed outcomes; manifests save progress in a `finally` block so a later run can resume. [contract_candles_step.py:ContractCandlesStep._download_expiry] [models/manifest.py:ExpiryManifest.is_done]
- Contract candle workers are bounded by configured `parallel_calls`; selected expiry batches are handled by the fetcher until pending work is exhausted or a batch fails. [contract_candles_step.py:ContractCandlesStep._download_expiry] [fetcher.py:HistoryOptionDataFetcher._run_in_batches]
- Per-call pacing for broker requests made by these steps is enforced by the injected client (see [history_option_data/clients/README.md](../clients/README.md)), not by this package.

## Side Effects

- The steps call the injected broker API and optional underlying-candle source, and read or write state through `OptionDataStore`. [expiry_dates_step.py:ExpiryDatesStep._fetch] [contract_list_step.py:ContractListStep._run_symbol] [contract_candles_step.py:ContractCandlesStep._download_contract] [underlying_candles_step.py:UnderlyingCandlesStep.run]
- Contract candle requests may run in a thread pool and are cancelled after the stage completes or fails. [contract_candles_step.py:ContractCandlesStep._download_expiry]

## Verification

- Run: `python -m pytest tests/ -q`
