---
title: "Local Runner"
description: "Run the Function App's timer jobs and data fetchers locally, with their local output and storage boundaries."
---

Runs the function app's timer jobs on your machine against the real Fyers API, so you
can implement and verify locally, then deploy the unchanged `function_app.py`.

```powershell
.\.venv\Scripts\python.exe local_runner\run_local.py daily    # history + option chain prefetch
.\.venv\Scripts\python.exe local_runner\run_local.py chain    # option-chain fetcher (all batches, one minute)
.\.venv\Scripts\python.exe local_runner\run_local.py all
.\.venv\Scripts\python.exe local_runner\run_local.py backup
```

## Option-chain data for the last N years

```powershell
.\.venv\Scripts\python.exe local_runner\run_local.py option-chain-data --years 3 [--symbols ...] [--latest-expiries N] [--batch-size N] [--skip-underlying] [--config cfg.json]
```

Runs the reusable `history_option_data.HistoryOptionDataFetcher` (a deployable package the function app can use too):
underlying candles (100-day windows) -> expiry dates (365-day windows, longer ranges are split) -> contracts of each
expiry -> last 100 days of candles per contract. Every step skips what is saved, so a repeat run makes no calls.

With `trading_from` and `trading_to` in `--config`, the expiry window is From through To + 99 calendar days,
inclusive, with all actual expiries rather than a fixed count. Expired contracts keep their configured history
windows. Active NSE contracts are discovered from the current Fyers symbol master and downloaded with the
regular History API for the selected past trading dates, split into requests of at most 100 days.
Active discovery is refreshed on repeat runs. Regular History has no historical Greeks; they remain null.

Everything the fetcher needs is one `HistoryOptionDataConfig` (frozen dataclass, `from_dict` / `to_dict`): `symbols`,
`years`, `output_dir`, `latest_expiries`, `expiry_batch_size`, `retry_no_data`, `fetch_underlying`,
`expiry_dates_window_days`, `contract_history_days`, `trading_from`, `trading_to`, `call_interval_seconds` and the
rate-limit settings. `--config` takes that as JSON instead of the other option-chain download flags.

```python
fetcher = HistoryOptionDataFetcher(fyers_client, underlying_candles=None, symbol_resolver=to_fyers_symbol)
result = fetcher.get_option_chain_data(HistoryOptionDataConfig(symbols=("NIFTY",), years=3))
```

The Fyers client, underlying-candle source and symbol resolver are injected; `result.failed` lists failed symbols
per step. Selected ranges that include active expiries also require an `active_contracts` callback; the local runner
and viewer supply `load_active_contracts`. Other exchanges fail explicitly rather than silently skipping active expiries.

## Local Fyers call limits

The local runner and viewer coordinate Fyers calls through one shared sliding-window limiter. Calls wait when either
limit is full. In-flight calls count until they finish, and then remain counted for the applicable window. This allows
parallel calls but can reduce throughput; network delays can still affect when Fyers receives requests. Defaults are
5 calls per second, 200 calls per minute, and one contract-download worker. To change
them, create `%LOCALAPPDATA%\azure-market-data-fetcher\fyers-rate-limits.json` on Windows:

```json
{
  "max_calls_per_second": 10,
  "max_calls_per_minute": 500,
  "parallel_calls": 4
}
```

All settings must be positive integers. All participating processes read the same file; omitted settings use their
defaults. The viewer reads the worker count when a job starts. `--parallel-calls` overrides it for the CLI, and
`--config` can set per-download limits and workers. A per-download limit can be stricter, but cannot override the
shared limit. Changing a limit applies to subsequent calls; an existing download can still retain its earlier
per-download limit until restarted.

The limiter covers local Fyers clients and authentication, including underlying history, availability discovery,
and retries. It does not cover other Windows users, other machines, older processes started before this change,
third-party apps, or injected clients that bypass the local broker client. The shared store contains call times,
not credentials. All accounts using this Windows profile share the same conservative quota. Restart participating
processes after upgrading, but do not interrupt an active download.

Local Fyers SDK requests use a 10-second connect timeout and a 120-second read timeout. The read timeout limits
inactivity between received bytes, not the total request duration. Authentication requests use a 10-second timeout.

## What is already downloaded (and how skipping works)

```powershell
.\.venv\Scripts\python.exe local_runner\run_local.py status [--symbols ...]   # no broker calls; also writes the results catalog
```

By default, layout is under `<results root>/contracts/expiry-data/` (see "Where the response data goes" below)
(`symbol=<SYMBOL>/year=YYYY/month=M/expiry=YYYY-MM-DD/` partitions):

| Question                            | Data source                                 | Read cost           |
|-------------------------------------|---------------------------------------------|---------------------|
| Months and expiries?                | Folder names                                | None                |
| Is an expiry's contract list saved? | `all contracts/<partition>/contracts.json`  | No file read        |
| Which contracts are done?           | `history/<partition>/_manifest.json`        | One small JSON file |
| How many candle days and rows?      | Parquet `_datetime` column                  | One column          |
| What expiry dates are saved?        | `expiry-dates/<symbol>.json`                | One small JSON file |

Contract candles are saved as `history/<partition>/<contract>.parquet` (IST `datetime`, float32 prices, int32 volume
and open interest, plus float32 `implied_volatility`, `delta`, `gamma`, `theta` and `vega` as Fyers computes them at each
candle close). Contracts Fyers has no data for are recorded as `no_data` and not asked again. A manifest saved by an older
data version (before the Greeks were stored) keeps only its `no_data` entries, so the other contracts are downloaded again.
A finished expiry is
skipped without opening any candle file; an interrupted one resumes at the first contract missing in its manifest; failed
contracts are retried. The manifest retains completed outcomes for each requested history range, and newly fetched
contract candles are merged with existing data. A whole 3-year NIFTY run is tens of
thousands of calls; use `--latest-expiries N` to bound it, or `--batch-size N` to run it expiry batch by batch.

To queue a symbol and trading-date range from the local viewer, see the
[viewer download instructions](../history_option_data/storage/README.md#download-from-the-viewer). The viewer uses
the runner's configured results directory by default; `--store` and `--underlying` override its data directories.
The viewer and local history or option-chain downloads cannot write the same directories at the same time.
Stop the viewer before starting a conflicting local download. Underlying partition writes preserve the previous file
if writing or replacement fails; corrupt existing partitions are reported instead of overwritten.
Download locks are machine-local rather than inside results folders; see the
[lock location and upgrade precautions](../history_option_data/storage/README.md#download-from-the-viewer).

### How the existing data is checked before any API call

```mermaid
flowchart TD
    A["get_option_chain_data(config)"] --> U["1. Underlying candles<br/>trading days already in the candle cache?"]
    U -->|"all cached"| E
    U -->|"missing days"| U2["Fyers history, 100-day windows"] --> E
    E["2. Expiry dates<br/>read expiry-dates/symbol.json (from, to)"] --> E1{"wanted window inside saved from..to?"}
    E1 -->|"yes"| C
    E1 -->|"no: only the missing ranges"| E2["Fyers expiry_dates, split in 365-day windows<br/>merge into the saved file"] --> C
    C["3. Contract lists<br/>for each expiry in the window"] --> C1{"contracts.json exists?"}
    C1 -->|"yes"| P
    C1 -->|"no"| C2["Fyers history_underlying_symbols<br/>save contracts.json"] --> P
    P["4. Contract candles<br/>pending expiries, oldest first, batch of N"] --> P1{"_manifest.json covers every listed contract<br/>for the same last-100-days range?"}
    P1 -->|"yes: expiry skipped, no file opened"| Z
    P1 -->|"no"| P2["only contracts missing in the manifest"]
    P2 --> P3["Fyers fno_historical_data, last 100 days up to expiry"]
    P3 -->|"ok"| P4["write parquet, record ok + rows + first/last"]
    P3 -->|"no_data"| P5["record no_data, never asked again"]
    P3 -->|"error / rate limit"| P6["wait and retry; still failing: not recorded, retried next run"]
    P4 --> M["save manifest"]
    P5 --> M
    P6 --> M
    M --> N{"more pending expiries?"}
    N -->|"yes: next batch"| P
    N -->|"no"| Z["done"]
```

What decides each skip:

| Stage              | Cheap check                                              | Call made only when                                                 |
|--------------------|----------------------------------------------------------|---------------------------------------------------------------------|
| Underlying candles | candle cache folders (`year=/month=`) and registry       | a trading day is not cached                                         |
| Expiry dates       | `from` / `to` in `expiry-dates/<symbol>.json`            | the window starts before `from` or ends after `to` (only that part) |
| Contract lists     | `contracts.json` exists and was fetched after the expiry | the file is missing or was fetched too early                        |
| Contract candles   | `_manifest.json` of the expiry                           | a listed contract is not in it, or the history range changed        |

Re-download rules: an `ok` contract whose parquet file is gone is downloaded again; a contract list fetched on or before
its expiry day is fetched again (lists without a `fetched_on` stamp are treated as final); `no_data` is final unless
`retry_no_data` is set in the config; a contract that failed is never recorded, so it is retried. The underlying
candle window ends today after the 15:30 close, otherwise yesterday, and skips the known NSE holidays.

## Bulk 1-minute candle download

```powershell
.\.venv\Scripts\python.exe local_runner\run_local.py history                                  # whole watchlist, 3 years
.\.venv\Scripts\python.exe local_runner\run_local.py history --symbols NSE:SBIN-EQ --years 1  # chosen symbols / range
```

- Fetches in windows of at most 100 days (the Fyers per-call cap, enforced in
  `FyersDataManager.get_historical_data`) via the existing `DailyScheduler` history path.
- Resumable: windows already in the cache are skipped. Output defaults to
  `LOCAL_RESULTS_DIR/local_runner/history` (`--cache-dir` to change), laid out as
  `symbol=<SYMBOL>/interval=1/year=YYYY/month=M/part-0.parquet`. The runner's default
  `LOCAL_RESULTS_DIR` is described under "Where the response data goes".
  No blob upload.
- Every outgoing HTTP request (Fyers, Dhan, master-file downloads) is appended to
  `results/logs/http_requests.log` as `time | METHOD | host/path | status | ms | symbol/range | result[s=... code=... message=...]`;
  history runs end with a request count. Query strings, headers and bodies are never written.
  The hook lives in `local_runner/request_logger.py` and is installed only by `run_local.py`, so the
  deployed function app neither imports nor runs it (`local_runner/` is in `.funcignore`).

## Where the response data goes

| Run                                           | Default output under `<results root>/`                            |
|-----------------------------------------------|-------------------------------------------------------------------|
| `history` (bulk candles)                      | `local_runner/history/`                                           |
| `daily`, `chain`, `all`, `backup` (TEST_MODE) | `tests/market_data_cache/`                                        |
| Same jobs with `--prod`                       | `other/market_data_cache/`                                        |
| `option-chain-data`                           | `contracts/expiry-data/`                                          |
| HTTP request log                              | `logs/http_requests.log`                                          |
| Other local logs                              | `logs/`                                                           |

Code stays in `local_runner/*.py`; everything a local run writes goes under the results root. The layout
is defined once in `local_runner/results_paths.py` (`ResultsPaths`). The root is, in order:
`LOCAL_RESULTS_DIR` (from `local.settings.json` `Values` or the shell, shell wins; a relative value is taken
from the repository root), else the existing `OneDrive - AVEVA Solutions Limited/oidata/results` folder under
the user's home directory, else `oidata/results` inside the folder named by the `OneDriveCommercial`
environment variable, else `results/` in the repository. Without the variable (Azure, tests), the app's own
folders are used.

All are git-ignored and excluded from the Azure deploy. The runner logs the output path for the selected job.

- `run_local.py` imports `function_app` and calls the same functions the Azure timers call.
- Runs with `TEST_MODE=true` by default (use `--prod` to turn it off). Local response data uses the
  `results/tests/market_data_cache/` or `results/other/market_data_cache/` folder under the configured
  results root, as listed above. Blob upload is off because `WEBSITE_SITE_NAME` is cleared.
- Settings come from `local.settings.json` (`//` comment lines are fine); variables already set in
  the shell win.
- `chain` only collects during market hours on a trading day (the `LiveScheduler` check applies
  in test mode too); outside them it logs "Collection window closed" and exits.
- If a proxy causes SSL certificate errors: `pip install truststore` in the venv.

## Interface

- [run_local.py:main] provides the `daily`, `chain`, `all`, `backup`, `history`, `option-chain-data`, `status`, and `greeks-report` jobs, plus the options documented above.
- [run_local.py:run_stock_history_only] initializes the local environment and runs the bulk history download without the option-chain or backup jobs.
- [run_local.py:LocalDownloads] runs the bulk candle download (`history`) and the option-chain download (`option_chain_data`); [run_local.py:FunctionAppJobs] runs the `daily`, `chain`, `all` and `backup` timer jobs. The module-level `download_history` and `download_option_chain_data` call `LocalDownloads`. `LocalDownloads` takes optional `paths`, `client_factory`, `candle_history_factory` and `show_report` arguments. The default report uses the injected paths when supplied; other missing arguments fall back to this module's current values.
- [reports.py:DownloadReports] builds the `status` catalog and the `greeks-report` from the saved files (`log_catalog`, `build_greeks_report`, `log_greeks_report`); [run_local.py:show_catalog] and [run_local.py:show_greeks_report] call it.
- [expiry_discovery.py:AvailabilityExpiryDiscovery.discover] combines saved expiry dates with live lookups for the availability view and writes nothing; [run_local.py:discover_availability_expiries] supplies the default Fyers client and active-contract source.
- [run_once.py:main] runs one `LiveScheduler` pass and one `DailyScheduler` pass; [run_auth.py:__main__] invokes broker authentication.
- [candle_history.py:LocalCandleHistory.sync] fetches missing underlying-candle ranges through the existing `DailyScheduler` history path and returns failed symbols.
- [request_logger.py:install] logs outgoing `requests` calls and [request_logger.py:count_requests] counts the recorded requests.

## Invariants

- [run_local.py:_init_local_env] clears `WEBSITE_SITE_NAME`, sets `LOCAL_RESULTS_DIR`, and installs the HTTP logger before a job runs; this keeps the local runner on its local output path and prevents its `BlobSync` operations from uploading.
- [run_local.py:main] enables `TEST_MODE` by default; [run_local.py:--prod] disables it for the selected run.
- [request_logger.py:LOGGED_FIELDS] and [request_logger.py:RESULT_KEYS] limit the logged request details; request headers and bodies are not written.
- [candle_history.py:LocalCandleHistory.sync] uses the `FyersDataManager.MAX_HISTORY_DAYS` window cap and skips ranges already present in the local candle cache through the scheduler history path.

## Side Effects

- [run_local.py:load_local_settings] reads `local.settings.json` into environment variables without replacing values already set in the shell.
- [run_auth.py:p] and [run_once.py:load_local_settings] read `local.settings.json` before running their respective entry points.
- [run_local.py:download_history], [run_local.py:show_catalog], and [run_local.py:show_greeks_report] write local cache/report files under `results/`; [run_local.py:_init_local_env] routes the function app's local-run outputs there.
- [request_logger.py:install] patches `requests.Session.request` for this process and appends request summaries to `results/logs/http_requests.log`.
- [run_local.py:download_option_chain_data] uses the configured Fyers client and may make broker API calls; the option-data and lot-size stores write their configured local output.

## Verification

- Run: `pytest` from the repository root (not run during documentation bootstrapping).
