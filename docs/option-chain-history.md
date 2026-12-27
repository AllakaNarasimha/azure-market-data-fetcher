---
title: "Option-chain history: download, storage and viewer"
description: Run local option-chain downloads and the viewer.
---

## Option-chain history: download, storage and viewer

Local-only tooling (nothing here runs in the deployed Function App). Code lives in `history_option_data/`; the commands are in `local_runner/run_local.py`.

## Commands

Before starting the viewer by any method, install Node.js 18 or later and run this command from the repository root.
Run it again when the viewer's package lock changes.

```powershell
npm ci --prefix .\history_option_data\storage\chain_viewer
```

```powershell
.\.venv\Scripts\python.exe local_runner\run_local.py option-chain-data --years 3 [--symbols ...] [--latest-expiries N] [--batch-size N] [--skip-underlying] [--config my.json]
.\.venv\Scripts\python.exe local_runner\run_local.py status      # what is downloaded, no broker calls
.\.venv\Scripts\python.exe -m history_option_data.storage.chain_server   # viewer at http://127.0.0.1:8765/
```

`local_runner\start_option_chain.cmd` starts the viewer; `local_runner\register_option_chain_protocol.cmd` (run once) lets `local_runner\option_chain.html` start it from the browser.

## Pipeline

underlying 1-minute candles -> expiry dates -> contract list per expiry -> last `contract_history_days` of 1-minute candles per contract (open interest, IV, Greeks).

Every stage skips what is saved. A per-expiry manifest records `ok` and `no_data` contracts; failed contracts are retried on the next run. Fyers history calls are split into 100-day windows (`FyersDataManager.MAX_HISTORY_DAYS`).

## Layout (under `results/`, git-ignored and not deployed)

| Folder | Content |
|---|---|
| `contracts/expiry-data/` | option data; see `history_option_data/storage/layout.py` |
| `lot-sizes/` | lot size per underlying and expiry, one parquet file per symbol |
| `local_runner/history/` | underlying candles |
| `logs/` | `http_requests.log`, `authenticate.log`, Fyers SDK logs |
| `tests/`, `other/` | response caches of TEST_MODE and `--prod` local runs |
| `snapshots/` | chain snapshots saved by `OptionDataReader` |
| `catalog.json` | output of `status` |

## Viewer notes

*   Needs `duckdb` (in `requirements-local.txt` only, on purpose). The server binds to `127.0.0.1`.
*   Volume and OI are shown as quantity (contracts x lot size). The lot size comes from `results/lot-sizes/<UNDERLYING>.parquet` (columns `from_expiry`, `lot_size`, `source`), one file per symbol covering the last 5 years. `option-chain-data` creates the file once per watchlist symbol and never refetches it; delete the file to rebuild it. NIFTY and BANKNIFTY are filled from the dated table `history_option_data/storage/lot_sizes.json` (check it against the NSE circulars; the start dates noted in its `_note` are approximate). Other underlyings get today's value from the Fyers F&O master for the whole range (`source` = `fyers_master_today`), because the master has no history. Code can read it with `LotSizeStore(...).lot_size(symbol, expiry)`.
*   Candles saved before Greeks were added need `option-chain-data` run again (`DATA_VERSION` 2).

## Parquet compression

Parquet writes use zstd (`utils/parquet_options.py`), including the Azure-facing writers; this is intended for the next deploy. Existing snappy files are converted as they are touched: the cache writers read the old file, merge, and rewrite it in zstd. Files that nothing writes again stay snappy.

## Not deployed

`.funcignore` excludes `results/`, `local_runner/` and the viewer/reader modules of `history_option_data/storage`.
