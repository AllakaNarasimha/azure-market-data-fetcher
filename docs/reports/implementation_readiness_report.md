# Stage 9: Implementation Readiness (DetailedRange, lines 233-279)

Reviewers: `egm-implementation-readiness`, `egm-codebase-details`, `egm-style`. Standard: implementation-readiness-standard. The codebase reviewer could not run git, so commit, staged and line-count claims are unverified by it.

## Implementation Readiness (verdict: not ready)

1.  **Blocker. Item 1** offers "restore the import in `function_app.py` or change the test". Two fixes with different blast radius. Name `tests/test_function_app.py`, give `from app_settings import IST_TZ`, and say `function_app.py` is unchanged.
2.  **Blocker. Item 5 (`lot_size.py`)** is a one-sentence summary of the largest piece of work. Missing: `LotSizeStore` signatures and return types; parquet dtypes and allowed `source` values (`fyers_master_today`; the table value is unnamed); the JSON schema (`effective_from` vs `from_expiry`); the lookup rule and the case of an expiry earlier than the first entry; what "last 5 years" is measured from; failure handling; and the files it touches without listing them (`chain_server.py`, `lot_sizes.json`, `run_local.py`, `broker_data_manager.py`, `start_option_chain.cmd`, `tests/test_duckdb_reader.py`). The "depends on the option chosen" marker is stale.
3.  **Major. Item 6 (`.funcignore`)**: "if added" is conditional; no exact patterns; "check first" contradicts the "waived" preamble; the check has no command. Does `history_option_data/__init__.py` re-export excluded modules?
4.  **Major. Item 4 (tests)**: heading lists three files; body says one. Cases have labels but no inputs or assertions. Items from finding 5 are neither assigned nor excluded (first-error-wins, `FyersSymbolMaster.get_lot_size`, `run_local` parsing, `option_chain_view`, 400 handling).
5.  **Major. Verification Plan**: `<real>` undefined; no pass criterion or allowance for the three known failures; `-m "not live_blob"` unexplained; manual run has no expected output, URL or exit code; no repeat-run check; deploy check has no commands or pass criterion; no `.funcignore` packaging check; no zstd read-back check.
6.  **Major.** No phase ordering. Item 4's lot-size tests depend on item 5.
7.  **Major. Item 7 (docs)** has no required content; stale `docs/candle-cache-flow.md` and `docs/candle_coverage.md` are not in or out of scope; the approximate start dates are not required in the docs.
8.  **Nit.** Item 2 ("Modify, conditional", "None") and item 3 are non-items. Add a "Files NOT to touch" list. No single exact file-change list; inventory and plan disagree on `docs/` and `local_runner/README.md`.

## Codebase Details

Review incomplete for git-based claims (file counts, line counts, commit split).

1.  **Major.** Inventory section D lists `scripts/check_option_chain_gaps.py` as reaching Azure; `.funcignore` line 25 excludes `scripts/`. Same issue in Finding 2.
2.  **Major.** "zstd replaces the default in every writer" names five files. `PARQUET_COMPRESSION` is also used by `history_option_data/storage/store.py:69`, `duckdb_reader.py:102` (writes snapshots) and `lot_size.py:78`. Section B never mentions snapshots.
3.  **Major.** Item 5 is "Modify" but `lot_size.py` is new on the branch (Create). Item 5 describes changes in other files with no entries of their own, so a write allowlist built from the headings would miss them.
4.  **Major.** Item 4 lists `tests/test_date_windows.py`, `test_chain_server.py`, `test_lot_size.py`; none exists. The real file is `tests/test_date_windows_and_lot_size.py`.
5.  **Major.** `.funcignore` item: preamble says waived, item says "check first", table says done. `.funcignore` lines 29-35 do list the seven files. `history_option_data/__init__.py` and `storage/__init__.py` ship and were not read.
6.  **Nit.** Item 2 is a non-item. Findings 8 and 9 are superseded.

Verified against the code: `.gitignore` `results/`; `duckdb==2.0.1` in `requirements-local.txt`; `MAX_HISTORY_DAYS = 100`; `split_date_range`; `FyersSymbolMaster.get_lot_size`; `PARQUET_COMPRESSION`; `local_results_subdir` and `local_log_dir`; `function_app.py` imports; holidays 2023-11-27 to 2025-12-25; `DATA_VERSION = 2`; `run_local.py` commands and `LotSizeStore.ensure`; lot-size columns and `_note` dates; all listed files exist.

## Style

1.  **Major.** Intro says "All items implemented" but items 2, 3 and 6 describe no work, a conditional or a waiver. State done, closed or waived per item.
2.  **Major.** Headings do not match content (items 1, 2, 4).
3.  **Major.** Item 5 depends on "the option chosen" without naming it.
4.  **Major.** Item 5 heading names one file; the text covers five more. Use a bullet list.
5.  **Nit.** Item 6 caveat; item 7 shorthand; Verification Plan placeholders, no URL, no pass criteria; footer attribution.
