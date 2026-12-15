# local_runner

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

Everything the fetcher needs is one `HistoryOptionDataConfig` (frozen dataclass, `from_dict` / `to_dict`): `symbols`,
`years`, `output_dir`, `latest_expiries`, `expiry_batch_size`, `retry_no_data`, `fetch_underlying`, `expiry_dates_window_days`, `contract_history_days`,
`call_interval_seconds` and the rate-limit settings. `--config` takes that as JSON; CLI options override it.

```python
fetcher = HistoryOptionDataFetcher(fyers_client, underlying_candles=None, symbol_resolver=to_fyers_symbol)
result = fetcher.get_option_chain_data(HistoryOptionDataConfig(symbols=("NIFTY",), years=3))
```

The Fyers client, the underlying-candle source and the symbol resolver are injected; `result.failed` lists failed symbols per step.

## What is already downloaded (and how skipping works)

```powershell
.\.venv\Scripts\python.exe local_runner\run_local.py status [--symbols ...]   # no broker calls; also writes results/catalog.json
```

Layout under `results/contracts/expiry-data/` (`symbol=<SYMBOL>/year=YYYY/month=M/expiry=YYYY-MM-DD/` partitions):

| Question | Answered from | Cost |
| --- | --- | --- |
| Which months / expiries exist? | folder names | no file reads |
| Is an expiry's contract list fetched? | `all contracts/<partition>/contracts.json` exists | no file reads |
| Which contracts of an expiry are done? | `history/<partition>/_manifest.json` (ok / no_data, rows, first/last time) | one small JSON |
| How many days / rows of candles? | the candle parquet files (`_datetime` column only) | reads one column |
| Which expiry dates are saved, from when to when? | `expiry-dates/<symbol>.json` (`from`, `to`) | one small JSON |

Contract candles are saved as `history/<partition>/<contract>.parquet` (IST `datetime`, float32 prices, int32 volume
and open interest, plus float32 `implied_volatility`, `delta`, `gamma`, `theta` and `vega` as Fyers computes them at each
candle close). Contracts Fyers has no data for are recorded as `no_data` and not asked again. A manifest saved by an older
data version (before the Greeks were stored) keeps only its `no_data` entries, so the other contracts are downloaded again.
A finished expiry is
skipped without opening any candle file; an interrupted one resumes at the first contract missing in its manifest; failed
contracts are retried; changing the date range resets that expiry's manifest. A whole 3-year NIFTY run is tens of
thousands of calls; use `--latest-expiries N` to bound it, or `--batch-size N` to run it expiry batch by batch.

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

| Stage | Cheap check | Call made only when |
| --- | --- | --- |
| Underlying candles | candle cache folders (`year=/month=`) and registry | a trading day is not cached |
| Expiry dates | `from` / `to` in `expiry-dates/<symbol>.json` | the window starts before `from` or ends after `to` (only that part) |
| Contract lists | `contracts.json` exists and was fetched after the expiry | the file is missing or was fetched too early |
| Contract candles | `_manifest.json` of the expiry | a listed contract is not in it, or the history range changed |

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
- Resumable: windows already in the cache are skipped. Output defaults to `results/local_runner/history`
  (`--cache-dir` to change), laid out as `symbol=<SYMBOL>/interval=1/year=YYYY/month=M/part-0.parquet`.
  No blob upload.
- Every outgoing HTTP request (Fyers, Dhan, master-file downloads) is appended to
  `results/logs/http_requests.log` as `time | METHOD | host/path | status | ms | symbol/range | result[s=... code=... message=...]`;
  history runs end with a request count. Query strings, headers and bodies are never written.
  The hook lives in `local_runner/request_logger.py` and is installed only by `run_local.py`, so the
  deployed function app neither imports nor runs it (`local_runner/` is in `.funcignore`).

## Where the response data goes

| Run | Folder |
| --- | --- |
| `history` (bulk candles) | `results/local_runner/history/` |
| `daily`, `chain`, `all`, `backup` (default TEST_MODE) | `results/tests/market_data_cache/` |
| same jobs with `--prod` | `results/other/market_data_cache/` |
| `option-chain-data` | `results/contracts/expiry-data/` |
| HTTP request log | `results/logs/http_requests.log` |
| Other local log files (broker authentication, Fyers SDK) | `results/logs/` |

Code stays in `local_runner/*.py`; everything a local run writes goes under `results/`. The runner sets
`LOCAL_RESULTS_DIR` so the app writes there; without that variable (Azure, tests) the app's own folders are used.

All are git-ignored and excluded from the Azure deploy. Each run logs the folder it wrote to.

- `run_local.py` imports `function_app` and calls the same functions the Azure timers call.
- Runs with `TEST_MODE=true` by default (use `--prod` to turn it off). Output goes to
  `test_mode_data/market_data_cache/...`. Blob upload is off because `WEBSITE_SITE_NAME` is cleared.
- Settings come from `local.settings.json` (`//` comment lines are fine); variables already set in
  the shell win.
- `chain` only collects during market hours on a trading day (the `LiveScheduler` check applies
  in test mode too); outside them it logs "Collection window closed" and exits.
- If a proxy causes SSL certificate errors: `pip install truststore` in the venv.
