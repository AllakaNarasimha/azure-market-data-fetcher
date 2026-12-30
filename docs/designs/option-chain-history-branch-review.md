# Option-Chain History Branch Review (`option-data-fetcher` vs `master`)

*   **Author:** AllakaNarasimha
*   **Status:** Review, round 2 complete. Open items are listed under "Open Work".
*   **Date:** 2026-12-20
*   **Covers:** commit `18aece7` plus staged, unstaged and untracked files in the working tree. Nothing is pushed to Azure.

--------------------------------------------------------------------------------

## Overview

Branch `option-data-fetcher` adds a local research tool (download, read and view expired option-chain data) and a few edits to code that also runs in the deployed Azure Function App. This document is a review of that branch: what changed, which changes reach Azure, what was fixed, and what is still open. It is not a design for new work; the lot-size design is described in `docs/option-chain-history.md`.

For later changes and their review, see the [2026-12-30 drift report](../reports/2026-12-30_DRIFT_REPORT.md)
and the current [storage README](../../history_option_data/storage/README.md).

**Reaches Azure** (details in the Change Inventory, section D):

*   Fyers history is requested in 100-day windows.
*   Every parquet writer uses zstd instead of snappy.
*   The holiday list gains NSE holidays for 2023-11 to 2025-12.
*   Log and cache routing through `LOCAL_RESULTS_DIR` is active only when that variable is set (local runs).

Everything else (`history_option_data/`, `local_runner/`, the viewer) is local only.

## Glossary

*   **Opstra-style chain**: a table of calls and puts around the at-the-money strike, with open interest, volume and Greeks, as shown by the Opstra site.
*   **ATM / OTM / ITM / DELTA**: strike pickers (at, out of, in the money, or nearest a target delta).
*   **`optionchain://`**: a Windows URL protocol that starts the local chain server from `local_runner/option_chain.html`.
*   **`LOCAL_RESULTS_DIR`**: environment variable set by `local_runner/run_local.py`; routes output to `results/`.
*   **`.funcignore`**: list of files left out of the Azure deployment package.
*   **`LotSizeStore`**: reads and writes `results/lot-sizes/<NAME>.parquet`. **`fyers_lot_size(symbol, expiry)`** is the module-level function that uses a default store.

## The Problem

The branch mixes a local-only tool with edits to code that runs in Azure. The local tool is isolated. The shared edits are not, and some have no tests, no consumer check or no rollout plan. The goal is to list those before merge.

## Goals

*   List every behavioural change vs `master` and mark whether it reaches the deployed Function App.
*   Identify defects, missing tests, missing dependencies and missing docs, each with a status.

## Non-Goals

*   Code style or naming (style-only findings are grouped in Nits below).
*   Redesigning the download pipeline or the viewer.
*   Verifying Fyers behaviour against the live API.

## Findings and Status

Status values: **Done**, **Accepted** (author decision, risk stays), **Closed** (no action), **Open**.

| # | Finding | Severity | Status | Evidence |
|---|---|---|---|---|
| 1 | `tests/test_function_app.py` used `fa.IST_TZ`, which the branch removed from `function_app.py`. | High | Done | The test imports `IST_TZ` from `app_settings`. |
| 2 | `PARQUET_COMPRESSION = "zstd"` replaces snappy in every writer (see Risks). | High | Accepted | `utils/parquet_options.py`; documented in `docs/option-chain-history.md`. Consumer compatibility is unverified. |
| 3 | `duckdb` is only in `requirements-local.txt`; the reader imports it at module level. | High | Accepted | Safe while `function_app.py` never imports the reader. Enforced by `test_function_app_imports_without_duckdb` in `tests/test_date_windows_and_lot_size.py`. |
| 4 | `tests/conftest.py` fails to parse `local.settings.json` with `//` comments when `MARKET_STORAGE_CONNECTION` is unset. | High | Closed | Pre-existing; author chose no change. It also causes the three failing tests (below). |
| 5 | Missing tests for new shared and runtime code. | Medium | Done, partly | `tests/test_date_windows_and_lot_size.py` covers window edges, results and log routing and the lot-size store. Chain-server routes are covered by `tests/test_duckdb_reader.py`. Not covered: `run_local` command parsing. The window merge is covered in `tests/test_broker_data_manager.py`. |
| 6 | Window merge kept the first reply's metadata, so a `no_data` first window with candles in later windows still reported `s = "no_data"`. | Medium | Done | The merge now sets `s = "ok"` when candles exist. Tests: `test_fyers_history_reports_ok_when_only_the_first_window_has_no_data` and the existing first-error test in `tests/test_broker_data_manager.py`. |
| 7 | Holiday list for 2023-11 to 2025-12 was entered by hand with no source cited. | Medium | Accepted | `schedulers/market_calendar.py`. Past dates only; scheduling for 2026 is unchanged. |
| 8 | Lot size was today's value applied to every past expiry. | Medium | Done | `LotSizeStore` for NIFTY and BANKNIFTY. Other symbols still get today's value, and the viewer now shows "(today's value, may differ for this expiry)" next to the lot size. |
| 9 | `lru_cache` on `fyers_lot_size` cached `None` after a failure. | Medium | Done | `lot_size.py` no longer caches; failed lookups are not saved. |
| 10 | Chain server accepts unbounded `each` and negative values; one thread serves all requests. | Low | Open | `chain_server.py`. Bound to `127.0.0.1`, local exposure only. |
| 11 | `register_option_chain_protocol.cmd` and `start_option_chain.cmd` hard-code `.venv\Scripts\python.exe` and fail silently if it is missing. | Low | Open | `local_runner/`. |
| 12 | `run_local.py` grew by about 140 lines and mixes parsing, config, status and path constants. | Low | Closed | Not a defect. |
| 16 | Docs for the package, the `results/` layout and the viewer. | Medium | Done | `docs/option-chain-history.md`. |
| 17 | Viewer files shipped to Azure unused. | Medium | Done | `.funcignore` excludes the chain server, viewer, reader, selector, view and lot-size files. |
| 18 | Stashes `stash@{0}`, `stash@{1}` ("added 3 years limit", "intermediate changes") may hold work not on the branch. | Low | Open | Local to the author's clone. Check with `git stash show -p stash@{n}`. |

### Test baseline

Last full run (`MARKET_STORAGE_CONNECTION` set to a dummy value, `-m "not live_blob"`): 244 passed, 2 failed. The failures are `test_test_mode_uses_all_days_schedule` and `test_live_backup_has_three_attempt_slots`; an earlier run also failed `test_test_mode_candle_cache_keeps_the_test_container`, so the set is not stable. Cause found: `env_config` cannot parse `local.settings.json` because of `//` comments. They have not been run on `master`, so it is not known whether they failed before the branch. Check with `git worktree add ..\master_check master` and the same pytest command.

### Nits

*   Several new files lack a trailing newline (`history_option_data/fetcher.py`, `requirements-local.txt`, `.gitignore`).
*   `truststore` is imported in `chain_server.__main__` but is in no requirements file; an `ImportError` guard hides that.
*   `local_runner/README.md` has one bullet that still says `test_mode_data/market_data_cache/`; its table says `results/tests/market_data_cache/`.
*   `docs/candle-cache-flow.md` and `docs/candle_coverage.md` may still describe the old `test_mode_data/` location. Not checked.

## Risks and Mitigations

| Risk | Mitigation or owner | Rollback |
|---|---|---|
| zstd blobs unreadable by a downstream consumer (Data Lake, Synapse, Power BI, other scripts) (finding 2). | Author to check consumers before the first Azure deploy. Unverified. | Set `PARQUET_COMPRESSION = "snappy"` in `utils/parquet_options.py`. Files already written as zstd stay zstd until rewritten. |
| Window merge reports ok on partial data (finding 6). | Fixed and tested. | Revert the windowing in `broker_data_manager.py`. |
| Hand-entered holidays are wrong (finding 7). | Check against the NSE circular list. | Revert `schedulers/market_calendar.py`. |
| Lot-size table values are wrong or stale. They come from a web search of NSE circulars; start dates 2024-04-26, 2024-12-26 and 2025-07-31 are approximate. | Author to verify against the circulars; add the check date to `lot_sizes.json`. | Delete `results/lot-sizes/*.parquet` and fix the table; the files are rebuilt on the next run. |
| `results/` grows large (3 years x all contracts). No size estimate or retention rule exists. | Open question below. | Delete `results/`. |

## Open Questions

*   Is `results/` expected to hold large data? Is a retention rule needed?
*   Does any caller depend on `s = "no_data"` for a multi-window range? The merge now reports `ok` when any window has candles; a caller that wanted `no_data` for a partly empty range would need a change.

## Acceptance Check (merge to Azure)

*   **Given** the Function App deploys this branch, **when** timer jobs write caches and upload parquet, **then** behaviour is unchanged except zstd files and 100-day Fyers history windows.
*   Pass criteria: import `function_app` in a venv built from `requirements.txt` only (no `duckdb`) succeeds; the full test run has no failures beyond the three listed, and those fail identically on `master`.

## Decisions

| Item | Decision | Alternative rejected |
|---|---|---|
| zstd in all writers | Deploy with zstd. Old files convert when rewritten; there is no converter. | Local-only zstd (two codec settings to maintain). Per-writer codec or an Azure app setting defaulting to snappy: not chosen, would be the lowest-risk option if the consumer check fails. |
| `duckdb` only in `requirements-local.txt` | Intentional. | Adding it to `requirements.txt` grows the Azure package for an unused reader. |
| Viewer files and Azure | Exclude them through `.funcignore`. | Move the viewer under `local_runner/`: removes the need for the ignore entries but splits `OptionChainView` from its server. |
| Lot size per expiry | A dated table in the repo, saved once per symbol for 5 years in `results/lot-sizes`. | Infer from data (the saved files do not state the unit). Keep today's value with a warning (historic quantities stay wrong). |
| `conftest.py` and commented `local.settings.json` | No change. | Reuse `run_local.load_local_settings` in `conftest.py`. |
| Holiday list, window merge | Accepted without change in round 1. Window merge is reopened as finding 6. | |

### Lot-size store (implemented)

*   Source: `history_option_data/storage/lot_sizes.json`, NIFTY and BANKNIFTY, no network. Other symbols use today's Fyers master value (`source = fyers_master_today`); failed lookups are not saved.
*   File: `results/lot-sizes/<NAME>.parquet` with `from_expiry`, `lot_size`, `source`. It is built once; delete it to rebuild.
*   `run_local.py option-chain-data` calls `ensure` per watchlist symbol. The viewer reads through `fyers_lot_size(symbol, expiry)`.
*   Limit: the default folder is `LOCAL_RESULTS_DIR/lot-sizes` when that variable is set (the runner sets it), else `results/lot-sizes` under the working directory.

## What Looks Complete

*   Resumable pipeline: each step skips saved work; the manifest is invalidated by a date-range or `DATA_VERSION` change; failed contracts are retried.
*   Rate limiting is injected (`sleep`, `today` are parameters), so it is testable.
*   Config is plain data (`from_dict` / `to_dict`) with a guard for `expiry_batch_size < 1`.
*   Local output goes to `results/`, which is git-ignored and func-ignored.

## Change Inventory vs `master`

Method: `git diff master` of the working tree (48 tracked files) plus `git ls-files --others --exclude-standard` (11 untracked files, which include these review fixes). Committed: `6e25561`, `18aece7` (32 files). Staged, not committed: 20 files (the read side, the zstd writers, `parquet_options.py`, the Fyers windowing). `git diff master HEAD` alone misses most of the work. "Azure" means the file is inside the deployed package; `.funcignore` excludes `scripts/`, `docs/`, `tests/`, `local_runner/` and `results/`.

### A. Local-only package `history_option_data/`

`__init__.py` and `clients/interfaces.py` (entry points, two protocols); `clients/rate_limited_client.py` (call budget around the Fyers client); `models/config.py` (`HistoryOptionDataConfig`); `models/manifest.py` (`ExpiryManifest`, `DATA_VERSION = 2`); `steps/date_ranges.py` (date arithmetic); `steps/download_steps.py` (expiry dates, contract lists, contract candles); `fetcher.py` (`HistoryOptionDataFetcher`); `storage/layout.py`, `storage/store.py` (disk layout and parquet I/O); `storage/catalog.py` (the `status` report).

### B. Read side (local only; excluded from Azure)

`storage/duckdb_reader.py` (`OptionDataReader`); `storage/strike_selector.py`; `storage/option_chain_view.py`; `storage/chain_server.py` and `chain_viewer.html` (server on `127.0.0.1:8765` and page); `storage/lot_size.py` and `lot_sizes.json`; `local_runner/option_chain.html`, `start_option_chain.cmd`, `register_option_chain_protocol.cmd`.

### C. `local_runner/` (local only)

`run_local.py` (commands `history`, `option-chain-data`, `status`; sets `LOCAL_RESULTS_DIR`; creates lot-size files); `candle_history.py` (`LocalCandleHistory`); `request_logger.py` (logs outgoing `requests` calls to `results/logs/http_requests.log`); `README.md`.

### D. Shared changes that reach Azure

| File | Change | Risk |
|---|---|---|
| `brokers/broker_data_manager.py` | 100-day windows (`MAX_HISTORY_DAYS`), merge; `FyersSymbolMaster.get_lot_size`. | Finding 6. |
| `utils/date_windows.py` (new) | `split_date_range`. | Tests added. |
| `utils/parquet_options.py` (new) | `PARQUET_COMPRESSION = "zstd"`. | Finding 2. |
| `storage/market_data_cache.py`, `storage/parquet_cache_manager.py`, `utils/blob_utils.py` | Use the zstd constant. | Finding 2. |
| `schedulers/market_calendar.py` | Extra holidays 2023-11 to 2025-12. | Finding 7. |
| `utils/cache_utils.py` | `local_results_subdir`, `local_log_dir`. | Active only when `LOCAL_RESULTS_DIR` is set. |
| `brokers/broker_authenticate.py` | Fyers logs go to `results/logs` locally. | Azure path unchanged. |
| `function_app.py` | Removed unused `datetime` and `IST_TZ` imports. | Finding 1, fixed. |

Local-only files that also use zstd: `scripts/check_option_chain_gaps.py` (not deployed), `history_option_data/storage/store.py`, `duckdb_reader.py` (snapshots), `lot_size.py`.

### E. Config, dependencies, tests, docs

`.gitignore` adds `results/`. `.funcignore` excludes `results/`, `local_runner/` and the viewer, reader, selector, view and lot-size files. `requirements-local.txt` adds `duckdb`. New tests: `test_history_option_data.py`, `test_duckdb_reader.py`, `test_strike_selector.py`, `test_request_logger.py`, `test_date_windows_and_lot_size.py`. Changed tests: `test_broker_data_manager.py`, `test_option_chain_cache.py`, `test_function_app.py`. New doc: `docs/option-chain-history.md`.

## Non-Functional Requirements

*   **Rollout**: zstd and windowed history take effect on the next deploy. Rollback is a revert, but written zstd blobs remain zstd. Mixed snappy and zstd files in one container are expected until old files are rewritten.
*   **Performance**: DuckDB day tables keep up to 3 days in memory. No memory bound is stated for a full 3-year, all-strike day.
*   **Security**: the server binds to `127.0.0.1` only; no auth, no CORS headers.

## Open Work

Run from the repo root. Test command used throughout:
`$env:MARKET_STORAGE_CONNECTION="DefaultEndpointsProtocol=https;AccountName=x;AccountKey=eA==;EndpointSuffix=core.windows.net"; .\.venv\Scripts\python.exe -m pytest -q -m "not live_blob" -p no:cacheprovider`
Expected today: 244 passed, 2 failed (names under "Test baseline").

1.  **Baseline** (`master`): run the failing tests on a `master` worktree. Expected: same failure, or a pass that shows the branch caused them.
2.  **Lot-size table**: verify `history_option_data/storage/lot_sizes.json` against the NSE circulars and add a check date. The viewer warning and the `LOCAL_RESULTS_DIR` folder are done.
3.  **Pre-deploy**: confirm zstd consumers (finding 2) and check the stashes (finding 18).
4.  **Optional**: findings 10 and 11 (chain-server bounds, hard-coded `.venv` path).

--------------------------------------------------------------------------------

*Drafted with EGM (Elephant Goldfish Model review tooling).*
