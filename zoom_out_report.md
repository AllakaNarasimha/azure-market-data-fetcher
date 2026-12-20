# Stage 5: Initial Zoom Out Review

Target: `docs/designs/option-chain-history-branch-review.md` (whole file). Reviewers: `egm-zoom-out`, `egm-inventive-catalyst`. Context: `docs/option-chain-history.md`, `local_runner/README.md`.

## Zoom Out (verdict: fail on context sufficiency and consistency)

1.  **Blocker. Findings contradict the decisions and the code.** Findings 1, 8, 9 and 17 are written as open, but the code and the Author Decisions show them fixed. `tests/test_function_app.py:20` imports `IST_TZ`. `LotSizeStore` gives a per-expiry lookup and no `lru_cache` remains. `.funcignore` excludes the viewer files. Items 3, 4, 7 are "Closed" in the table but still shown as HIGH or MEDIUM with fixes. The document is a stale round-1 review plus a round-2 design. Fix: one current-state list with a status per finding.
2.  **Major. Lot-size design is a half-fix.**
    *   Only NIFTY and BANKNIFTY have a dated table. All other symbols get today's lot size for 5 years (the original defect), with no viewer warning.
    *   A parquet store with a schema, `ensure` and a `source` column is heavy for a display multiplier. A plain JSON lookup would be simpler.
    *   A `fyers_master_today` file is never refetched, so a later lot-size change freezes silently.
    *   The table values are unverified and have no owner or date.
    *   `DEFAULT_LOT_SIZE_DIR` is relative to the working directory. It bypasses the existing `LOCAL_RESULTS_DIR` / `local_results_subdir` routing.
    *   The section is written at implementation altitude (column and function names).
3.  **Major. zstd accepted with no mitigation.** `utils/parquet_options.py` already centralises the codec, so keeping Azure on snappy by env override costs almost nothing. "Old files convert when touched" creates mixed-codec containers by design. CUJ 3 ("unchanged except zstd and windows") understates a production behaviour change. No consumer was checked. The rollback path (revert the constant) is not written down.
4.  **Major. Root problem framing is weak.** The structural fix is to split the shared Azure edits (zstd, holidays, windowing, results routing) from the local tool into separate PRs. The document hints at this only for zstd.
5.  **Major. Finding 6 (window merge) is closed with an unanswered question** about `_fyers_error` and `no_data`. It is Azure code.
6.  **Major. Holiday findings (Open Question 2, Finding 7) are muddled.** The "2026 typo" argument is irrelevant because only 2023-11 to 2025-12 were added. State the real impact and cite a source, or make it a Nit.
7.  **Minor. Stale or off-scope items.**
    *   Findings 13-15 (trailing newlines, `truststore`) contradict the style Non-Goal. Keep one line for `truststore`.
    *   Finding 10 and Finding 11 are not findings (localhost only; `%*` handling is correct). Keep only the hard-coded `.venv` path.
    *   Finding 12 is a speculative refactor.
    *   Finding 16 is stale: `docs/option-chain-history.md` now exists. Verify with a grep whether `docs/candle-cache-flow.md` and `docs/candle_coverage.md` still cite `test_mode_data/`.
    *   Finding 5 is partly done. List what is still untested: `run_local` parsing, `option_chain_view`, `FyersSymbolMaster.get_lot_size`, and the "first error wins" assertion (the only Azure-path item).
8.  **Major. Three failing tests are hand-waved.** "Not compared against `master`" leaves the goal "identify defects" unmet for the area the branch touches. The stated cause (`env_config` fails on `//` comments) conflicts with Finding 4 (`conftest.py`). Run the three tests on `master`.
9.  **Nit.**
    *   The architecture diagram repeats the docs; link to them.
    *   `scripts/check_option_chain_gaps.py` is not deployed (`.funcignore`), so it does not belong in the Azure-impact claim.
    *   No go/no-go owner or pre-deploy check is named for zstd.
    *   The README calls the package "deployable", but parts are excluded; state which submodules are deployable.

Reuse checks: `FyersSymbolMaster.get_lot_size` is reused (good). `local_results_subdir` is bypassed by `lot_size.py`. `PARQUET_COMPRESSION` is the central switch. `run_local.load_local_settings` already handles `//` comments.

## Inventive Catalyst (false compromises found)

1.  **zstd vs production compatibility (Major).** Local storage efficiency and unchanged consumers are treated as one parameter, resolved by accepting the risk. They share only one global constant. Resolution (Segmentation, Beforehand Cushioning): make the codec per-writer. Local `history_option_data` writers use zstd. Azure writers default to snappy, set by one app setting such as `AZURE_PARQUET_COMPRESSION`, switched after a canary read. Liabilities: two codec paths to test, an extra setting, a wrong-default risk (test the default).
2.  **Lot-size accuracy vs zero maintenance (Major).** The table is typed once, covers two symbols, and the file is never refetched. Finding 8 is still written as open. Resolution: record the lot size at capture time. The `option-chain-data` run compares the live master value with the latest stored row and appends a row on change (`source`: `seeded` / `observed`). Show `source` in the viewer. Liabilities: a writer in the live path if added to deployed timers, de-duplication logic, gaps when no job ran, extra viewer complexity.
3.  **Single package vs safe deploy (Major).** Local-only code (`duckdb_reader`, `chain_server`, `chain_viewer.html`) lives in a package that can ship. The boundary is a convention ("nothing enforces that"). Resolution (Segmentation, Self-Service): move the read side to its own folder excluded by one `.funcignore` line, and add a test that imports `function_app` with `duckdb` blocked. Liabilities: import and path changes (`optionchain://` handler, `start_option_chain.cmd`), a shared `lot_size` store, another test.
4.  **Closing Azure-code risks passively (Major).** Window merge and holiday list are closed as "No action". Resolution: aggregate per-window status explicitly (any error wins with its window range; all `no_data` reports `no_data`) with tests. Load holidays from a source-cited data file with `source` and `retrieved_on`, plus a test that fails when the current year has no entry. Liabilities: stricter merge semantics can change caller behaviour; a yearly update step; a January CI failure by design.
5.  **Known-red suite and unbounded chain server (Nit).** Three failures are filed under "noise", so a real regression would hide. Resolution: one shared comment-tolerant settings loader for `run_local`, `conftest` and `env_config` (keep any `env_config` change small), and a baseline on `master`. For the chain server, clamp `each`, add a query timeout, return 400 out of range. Liabilities: a clamp rejects some requests that work today; a DuckDB timeout needs an interrupt mechanism.

Not flagged: duckdb in `requirements-local.txt` only (valid boundary, enforcement covered in item 3); Open Question 3 (missing estimate, not a trade-off); manifest-based resumability; `optionchain://` handler wording; findings 12-16 (maintenance, no trade-off).
