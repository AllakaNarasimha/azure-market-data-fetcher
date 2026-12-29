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

## Download from the viewer

Install the viewer's pinned JavaScript dependencies once, then start the viewer:

```powershell
npm ci --prefix .\history_option_data\storage\chain_viewer
.\.venv\Scripts\python.exe -m history_option_data.storage.chain_server
```

The viewer serves Bootstrap, Bootstrap Table, jQuery, and the filter-control extension from the local npm install.
Run `npm ci` again after the viewer's package lock changes. The Downloader's availability, queue, broker-call summary,
and expiry plan tables support sorting and filtering on every column. Select the filter icon in a header to search and
choose distinct values. Filter and sort selections remain active during refreshes.
All data tables support pagination, with 100 rows per page by default and options for 25 or 50 rows.
Headers and pagination controls stay visible while you scroll through table rows.
Node.js 18 or later is required to install and test these dependencies. Run the viewer tests with
`npm test --prefix .\history_option_data\storage\chain_viewer`.
If viewer files fail to load after an update, wait for active downloads to finish and restart the viewer.
If the problem continues, reinstall the dependencies and check the server logs.

By default, the viewer reads and downloads option data under `LOCAL_RESULTS_DIR\contracts\expiry-data` and underlying
candles under `LOCAL_RESULTS_DIR\local_runner\history`, using `LOCAL_RESULTS_DIR` from `local.settings.json`.
As with the local runner, a shell environment value takes precedence; if neither is set, the runner's default
results directory is used: an existing legacy OneDrive results folder, then `oidata/results` in the
`OneDriveCommercial` folder, then `results/` in the repository. Use `--store` and `--underlying` to override either directory.
Select a symbol and an inclusive trading-date range, then select **Check availability** or **Queue download**.
The **Downloader** tab keeps downloads and availability checks separate from the **Option Chain Viewer** tab.
Select **Retry missing candle data and Greeks** to inspect saved contracts for missing OHLC, volume, open interest,
and option Greek values. For each selected day, the check includes expiries from that day through 99 days later.
Active expiries are included only when enabled in the download configuration. All listed contracts for each eligible
expiry are checked, including missing files. Zero is a valid value. Saved underlying timestamps identify suspected
missing candles, not confirmed errors: an option may not have traded or existed at every underlying candle time.
If underlying data is unavailable, timestamp coverage is unknown; an incomplete reference can miss gaps.
When no candles are saved in the selected range and the reference is unavailable, the details report that absence;
use **Force retry unchanged gaps and no-data results** to request the range again.

The **Contract download details** table records each contract API attempt or skipped fetch with its India-time timestamp,
API, requested range, response status and reason. Filter and sort across all pages for the selected job. Older attempts
without recorded timestamps appear as `not recorded`; they cannot be reconstructed. **Missing-data details** retains
the missing fields, suspected counts and examples, reference availability, and processing status. Its header filters
and sorting also apply across all pages.
**After download check** compares returned non-null candle values and timestamps with the saved file. For options, it
also reports whether the saved rows for all returned timestamps have all, some, or none of the five Greek fields
(implied volatility, delta, gamma, theta, and vega). Zero is a valid value. It includes values preserved from earlier
downloads. Active History chunks are checked as each is saved, so their results remain visible if a later request
fails or is interrupted. Expired F&O attempts for the same contract share the result across returned chunks; futures
show Greeks as not applicable. Older checks remain unchanged. The check makes no additional broker call and does not
establish whether the broker returned every expected candle.
Missing files, failed downloads, and unfinished requested ranges are retried even when saved candles exist.
Recorded broker `no_data` results are skipped unless forced. A retry
that produces no improvement, including an expired-contract `no_data` response, records the unchanged gaps for the
selected date range. Later ordinary retries skip them until the gaps or date range change. A failed request does not
establish that result. Select **Force retry unchanged gaps and no-data results** to try them again.

Incomplete active downloads and retries for missing active candle data use the History API. Active History has no
historical Greeks. During gap retries, active options with missing Greeks are then retried using the expired F&O API
with `include_greeks=1`; Fyers documents this API for expired contracts only, so active requests may fail or return no
Greeks. A failed Greek retry does not remove candles already saved by History. Empty or failed active Greek requests
are reported as failures. Returned non-null values replace matching saved values. Candles and values absent from the
response remain saved. Retry choices and contract details persist across
pause, resume, and restart.
The date pickers disable weekends and holidays listed in `MarketCalendar.NSE_HOLIDAYS`; typed dates are checked too.
That list has incomplete coverage outside 2024-2026 and does not account for special weekend trading sessions.
Dates within a selected range can include non-trading days.
The download symbol list includes saved symbols and `WATCHLIST_SYMBOLS`, so configured symbols can be downloaded
before they have saved option candles. When configured as `INDIAVIX`, India VIX (`NSE:INDIAVIX-INDEX`) downloads only Fyers index
candles into the underlying cache; it does not request expiries, contracts, or Greeks. Its availability check reads saved
candles without contacting the broker. A day with saved candles is not necessarily complete. India VIX history calls
are not included in the queue's option-history broker-call counts.
Both symbol lists put NIFTY first, BANKNIFTY second, then other symbols alphabetically. The first available symbol
is selected initially; an existing selection is preserved when the lists refresh.
The end date must be before today for a download, and a range can span at most 3,660 days.
Configure local Fyers authentication as for the local runner.
The viewer and downloader use the same selected directories.
The viewer and runner read defaults from [download-config.json](../../download-config.json) and apply saved user
overrides from the Git-ignored `download-config.user.json`. Configure limits and parallel contract workers as
described in [Local Fyers call limits](../../local_runner/README.md#local-fyers-call-limits).
To view or update these values, open the top-right menu on the **Downloader** tab and select **Download configuration**. Each field has
a help button. Saves and resets are serialized across viewer processes that use the same settings file. The viewer
validates changes before saving; if another process changes the file while the dialog
is open, reopen the dialog before saving. **Reset to defaults** immediately removes saved overrides and discards
unsaved edits without changing the defaults file. New jobs use the updated settings. Shared limits and timeouts apply to
subsequent calls; viewer job capacity changes and worker-pool increases require a restart after active jobs finish.
After upgrading to user overrides, restart the viewer after active jobs finish before changing settings; older viewer
processes write directly to the defaults file.
Changing **Include active expiries** clears displayed availability in open viewer tabs; select **Check availability**
to refresh it. Tabs refresh saved settings during queue polling and before submitting a download.
The date-selected viewer overrides expiry filters, and its retry checkboxes override the retry defaults per job.
For expired contracts, date-selected downloads extend the configured contract-history window when needed to include
selected trading dates up to expiry. Longer ranges are split into requests of at most 100 calendar days.

In the viewer, choose a symbol and Day to list expiries with saved option candles on that day. Expiry day is included,
but expired contracts and futures-only data are not. Days come from all eligible expiries, not just the selected expiry.
Days are listed newest first. A valid selected day is kept when data refreshes; otherwise the newest day is selected.
Changing the day selects its nearest available expiry. You can then choose a later expiry from the list.
The first scan can take time for large saved histories; download queue controls remain available while it runs.
During downloads, the most recent completed index remains available while a new scan runs. Newly saved days and
expiries can appear on a later refresh.

Availability checks each calendar day's expiry window from that date through date + 99 days, inclusive.
By default, it excludes expiries on or after today. Set `enable_non_expired_expiries` to `true` in
[download-config.json](../../download-config.json) to include active expiries. It combines saved discovery with
missing historical expiries from Fyers and, when enabled, currently listed active expiries from the public NSE F&O
symbol master. It shows one row per selected date and expiry, with underlying candles, the number
of option contracts saved for that date, and Greek availability. A row is `complete` when every contract in its saved
option list has candles for that date, `partial` when some data exists but the contract list or candles are incomplete,
and `not downloaded` when no option candles are saved for that date. `complete` does not guarantee every minute.
The Greek availability count defaults to the ATM strike plus 20 available strikes on each side, configurable in the
viewer. For each option candle it uses the underlying candle at the same time and the strikes observed by that time
for the same expiry and option side. A contract is counted without Greeks when an in-range candle lacks any Greek;
missing Greeks outside the range are ignored. If an option candle has no matching underlying candle or its strike
cannot be determined, the ATM window is incomplete. Contracts without any known in-range candles are excluded from
Greek counts; an in-range contract with unchecked candles is shown as unknown unless an in-range missing Greek is
already known. The strike count affects availability checks only, not the contracts downloaded or retried.
**No improvement after retry** and **Greeks not provided** are subsets of the options without Greeks count:
the first reflects an unchanged saved gap in the recorded retry range, and the second identifies gaps from the
active History source. Both counts use the same ATM window as Greek availability.
Discovery runs in the background without downloading candles or changing saved
expiry metadata; Fyers authentication is required when historical discovery is missing. A discovery failure is
reported as an error. Currently listed active contracts may not have existed on the selected trading date.
`available` requires known discovery coverage and
no missing expected expiry or observed Greek values, but does not prove that every contract or minute is present.
`incomplete` indicates observed data with missing components, Greeks or discovery coverage;
`unknown` means no data was observed.

The queue persists with the option store. Up to 20 jobs for different underlying symbols can run concurrently;
jobs targeting the same underlying wait for each other to protect saved data. They share the local Fyers call limits.
Running jobs resume after an unexpected server interruption; paused jobs stay paused until resumed, and terminated
jobs do not restart. Submitting the same symbol, dates, and retry options
returns the existing unfinished job. Resume a paused job from the queue, or wait for a terminating job to finish
before submitting it again. Pause and terminate take effect between broker
operations; an in-flight call must return first. Saved data is retained. The queue displays the current stage and
the number of option-history broker calls attempted. During contract downloads, it also shows the current expiry and
processed, total, and failed contract counts. Counts include futures and no-data results. Availability rows for the
running expiry show progress alongside the saved-data status. After an availability check, the table refreshes from
local files during downloads and when jobs stop, without repeating expiry discovery. Queueing a download without an
availability check starts a local-only check; use **Check availability** to discover missing expiries.
The queue also shows each job's calls by execution date and totals across all jobs, using Asia/Kolkata time.
The dates are when calls were attempted, not the historical trading dates being downloaded. After a rate-limit slot
is granted, calls are recorded immediately before the four option-history broker methods (`expiry_dates`,
`history_underlying_symbols`, `fno_historical_data`, and
`history`), including attempts that fail. Other operations, such as underlying-candle sync, active-contract discovery,
and availability checks, are not included. Older call totals remain visible as **Unknown date** because their execution
dates were not recorded; older totals counted successful calls only.
The expiry plan lists each discovered expiry after the discovery stage, including pending, running, processed, failed,
and previously processed entries. Use **Processing status** to filter the plan; the selection remains active during
automatic refreshes. A processed expiry can include no-data contracts, so consult availability for saved
candles. The plan is stored with its job; jobs created before this feature do not have recorded expiry details.
Its store and underlying directories are locked against other viewer queues and local-runner downloads. Stop the
viewer before running a local download that uses either directory.
Locks are stored outside the results folders, under `%LOCALAPPDATA%\azure-market-data-fetcher\download-locks` on
Windows (the system temporary directory on other platforms). Each resolved data-directory path identifies its lock.
The lock stays held while the queue is open and is released when it closes; the local lock file remains for reuse.
This avoids holding `.option-download.lock` files open inside OneDrive. The queue database still resides in the
option store, so this change does not guarantee that OneDrive can sync every file while the viewer is open.
When upgrading, stop all older viewer and local-runner processes before using the new version because their locks
use the old location. Existing `.option-download.lock` files can be removed after those processes have stopped;
the new version does not delete them automatically.
Underlying partition writes replace existing files only after the new file is complete. A corrupt local partition is
reported as an error rather than treated as empty.

The downloader selects eligible expiries from **From** through **To + 99 calendar days**, inclusive, with no fixed
expiry count. By default only expiries before today are included. Expired contracts use Fyers' expired-contract
APIs and their configured history windows. When enabled, active contracts, including those expiring today, come from the current NSE F&O symbol master and use the regular
History API for the selected past trading dates. Requests longer than 100 days are split.
Active discovery is saved separately with its as-of date and refreshed on subsequent downloads; it does not mark
future dates as covered by expired-contract discovery.

The regular History API provides OHLC, volume and OI, but no historical Greeks. Those Greek fields are saved as
null, shown as unavailable by Check availability, and displayed without fabricated values in the chain.
Contract lists record the History source so the local Greeks report does not count nullable fields as fetched Greeks.
An active contract may not have existed on the selected trading day. NSE active-contract discovery is supported;
other exchanges produce an explicit error. A completed job means the download stages finished, not that every
expiry, contract, minute or Greek is present.

## Run historical strategies

The **Strategy Runner** tab calculates historical mark-to-market P&L from saved option candles. Select a saved symbol,
trading day and expiry, choose an entry and end time on that day, and add one or more call or put legs. Each leg
specifies buy or sell, a positive quantity in units, and a fixed strike or an `ATM`, `ATM+1`, `OTM1` or `ITM1` selector.
The expiry list contains expiries with saved option candles for the selected symbol and trading day.
Selectors use the latest underlying price and traded strikes at or before entry. Delta-based selectors are not
available in the runner.

Each leg enters on its first candle at or after the requested entry time using that candle's open or close, as selected.
The result starts once every leg has entered and ends at the selected end time, inclusive. The calculation rejects a
missing entry price and omits minutes without a close for every leg. It does not place orders or include transaction
costs, slippage or lot-size conversions.

Add optional entry conditions to each leg and combine nested groups with all (AND) or any (OR). Rules support time,
strategy P&L amount or percentage, the candidate leg's signed delta, net delta of open legs, and expiry PCR. P&L
percentage uses either the absolute entry premium of open legs or user-entered capital. Net delta includes signed
quantities. P&L and net delta use only legs open before the signal candle.

A condition uses the completed candle and enters the selected contract on its next available candle, using the
selected open or close price. The strike is fixed when the signal occurs. A leg without conditions enters on its first
available candle at or after the requested entry time. In a conditional run, P&L includes legs as they enter; the
result lists each leg's signal, entry and skipped missing-data minutes. Missing inputs do not trigger rules.
PCR is put OI divided by call OI for contracts observed so far that day in the selected expiry. It is unavailable
unless all those contracts have OI for the signal minute; this does not prove that the saved chain is complete.
Delta rules use the signal minute's own Greek values and never carry a previous delta forward. Indicator rules are not
yet supported.

## Invariants

- The store places expiry-date JSON, contract-list JSON, and contract history under its configured output directory. The configuration default is `results/contracts/expiry-data`. [store.py:OptionDataStore.__init__] [store.py:OptionDataStore.expiry_dates_file] [store.py:OptionDataStore.contracts_file] [store.py:OptionDataStore.history_folder] [models/config.py:HistoryOptionDataConfig.output_dir]
- `OptionDataReader` reads option candles from the store's history folders and requires an `underlying_dir` to read underlying candles. [duckdb_reader.py:OptionDataReader._candles] [duckdb_reader.py:OptionDataReader._underlying]
- `LotSizeStore.ensure` leaves an existing lot-size file unchanged; when no dated-table rows are available it asks the Fyers master callback for a current value. [lot_size.py:LotSizeStore.ensure]
- The reader retains at most `CACHED_DAYS` day entries in its in-memory caches. [duckdb_reader.py:CACHED_DAYS] [duckdb_reader.py:OptionDataReader._evict]

## Side Effects

- Downloaded option candles are written as local Parquet files under the configured store directory. The output path is supplied through `HistoryOptionDataConfig.output_dir`; the default is `results/contracts/expiry-data`. [steps/contract_candles_step.py:ContractCandlesStep._download_contract] [store.py:OptionDataStore.save_candles] [models/config.py:HistoryOptionDataConfig.output_dir]
- Expiry dates, contract lists, and manifests are written as local JSON; the shared writer creates parent directories. [store.py:OptionDataStore.save_expiry_dates] [store.py:OptionDataStore.save_contracts] [manifest.py:ExpiryManifest.save] [layout.py:write_json]
- Lot-size data is saved as local Parquet under `LOCAL_RESULTS_DIR/lot-sizes` or `results/lot-sizes`; the fallback may call the Fyers symbol master. [lot_size.py:default_lot_size_dir] [lot_size.py:LotSizeStore.ensure] [lot_size.py:_master_lot_size]
- Snapshot methods write local Parquet files. [duckdb_reader.py:OptionDataReader.save_chain_snapshot] [duckdb_reader.py:OptionDataReader.save_day_snapshots]
- `serve` binds an HTTP server to `127.0.0.1`, can open the browser, and serves the bundled page (`chain_viewer/index.html` and `style.css`, plus the ES modules `main.js`, `shared.js`, `chain.js`, `downloader.js` and `strategy.js`, all under `/static/`) and JSON routes. Strategy form validation lives in `strategy_request.py` and the background availability and selector scans in `chain_jobs.py`. [chain_server.py:serve] [chain_server.py:make_handler] [strategy_request.py:StrategyWindow] [strategy_request.py:parse_legs] [chain_jobs.py:AvailabilityChecks] [chain_jobs.py:SelectorScans]

## R2/S3 and Local Output Boundary

No R2/S3 client or upload operation appears in the source files within this assigned package scope. This is a bounded finding, not a claim about the rest of the repository. The confirmed option-history output is a local Parquet write from the downloaded API response; underlying candle synchronization is delegated to the injected source, so its storage or any later upload is outside this package's implementation. [steps/contract_candles_step.py:ContractCandlesStep._download_contract] [store.py:OptionDataStore.save_candles] [steps/underlying_candles_step.py:UnderlyingCandlesStep.run] [clients/interfaces.py:UnderlyingCandleSource.sync]

## Verification

- Run: `python -m pytest tests/ -q`
