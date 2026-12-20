# Consolidated Review Report

Target: `docs/designs/option-chain-history-branch-review.md` (79 lines of plan; FeatureRange lines 1-232, DetailedRange 233-279). Mode: uninterrupted, all stages. Context: `docs/option-chain-history.md`, `local_runner/README.md`.

Stage reports: `zoom_out_report.md`, `comprehension_report.md`, `critic_report.md`, `intermediate_zoom_out_report.md`, `implementation_readiness_report.md`.

Limits: the codebase reviewer could not run git, so commit, staged and line-count claims are unverified (UNVERIFIED below). Reviewers did not run the tests. Reports 5-9 above are condensed from the reviewers' full outputs; all findings were kept.

## Result

The document records what the branch does and what was fixed, but it is mid-revision. Its Findings list is a stale round-1 review, its middle is a round-2 design, and its plan section is written as future work for work that is done. The gap review is good enough to act on; the document is not yet good enough for a fresh reader or for the implementation-readiness bar.

## 🔴 Blockers

| # | Action item | Citation | Source findings |
|---|---|---|---|
| B1 | Rewrite Findings as one current-state list with a status per finding. Findings 1, 8, 9, 16, 17 are done or superseded; 3, 4, 6, 7 are closed. Remove or mark resolved. Drop the stale "224 passed, 4 failed. One failure is finding 1" line. | Findings 8, 9, 17; "What looks complete"; `tests/test_function_app.py:20`; `.funcignore` lines 29-35; no `lru_cache` in `lot_size.py` | Z5-1, ZO8-3, C7-1, S7-1, ST7-5 |
| B2 | Give the zstd decision a mitigation: a written rollback, a named pre-deploy consumer check or owner, or a per-writer codec (local zstd, Azure snappy by an app setting). Give Alternative A a real rationale. | "Finding 2", "Open Questions: Question 1", "Alternative A" | Z5-3, IC-1, C7-2, ZO8-5/7 |
| B3 | Fix the Detailed Implementation Plan so it can be implemented from the text: name `tests/test_function_app.py` with the exact import for item 1; give `LotSizeStore` signatures, parquet dtypes, `source` values, JSON schema, lookup rule and failure handling for item 5; list every file it touches. | "Detailed Implementation Plan (fixes)", items 1 and 5 | IR-1, IR-2, CD-3 |

## 🟡 Majors

| # | Action item | Citation | Source findings |
|---|---|---|---|
| M1 | Decide the document is a review. Move the lot-size "Final design" to `docs/option-chain-history.md` and link it; cut CUJs 1-2 and the diagram or link the docs; recast CUJ 3 as the merge acceptance check. | "Overview" ("not a proposal"); "Final design (author, round 2)"; "Critical User Journeys" | ZO8-1, CP6-3, C7-6, ST7-4 |
| M2 | Add a compact Risks and Mitigations table (zstd compatibility, window merge, holiday list, viewer shipping) linking to findings, with the zstd rollback and the size and memory unknowns (Question 3). | "Non-Functional Requirements"; "Open Questions: Question 3" | ZO8-5, C7-5, ST7-1 |
| M3 | Lot-size limits: say non-NIFTY/BANKNIFTY symbols reproduce Finding 8; decide on a viewer warning for `source = fyers_master_today`; resolve the path from `LOCAL_RESULTS_DIR` instead of the working directory; give the unverified table an owner and a check date. | "Final design (author, round 2)"; `lot_size.py` `DEFAULT_LOT_SIZE_DIR`; "lot_sizes.json" `_note` | Z5-2, IC-2, C7-4, CP6-4, S7-5 |
| M4 | Resolve Finding 6: read `_fyers_error`, answer whether `no_data` in a later window can report ok, and add or cite a test. Do not close it on a question. | "Findings: 6"; Author Decisions "Holiday list, Fyers window merge (6, 7)" | Z5-5, IC-4, C7-7, CP6-5 |
| M5 | Run the three failing tests on `master` and state one cause. Reconcile "dummy value" with "`env_config` cannot parse `//` comments" and Finding 4. | Author Decisions "Three other test failures" | Z5-8, C7-3, S7-2, IC-5 |
| M6 | Plan items headed Create/Modify but already done: item 4 names three files that do not exist (the real file is `tests/test_date_windows_and_lot_size.py`); item 5 is Create, not Modify; items 2 and 3 are non-items; item 6 contradicts the "waived" preamble. State done, closed or waived per item. | Plan items 1-7 | IR-4, CD-3/4/5, CP6-13, S9-1/2 |
| M7 | Inventory accuracy: `scripts/check_option_chain_gaps.py` is excluded by `.funcignore` line 25, so it does not reach Azure; "every writer" omits `store.py:69`, `duckdb_reader.py:102` (snapshots) and `lot_size.py:78`; replace "48 tracked files" with a reproducible command and one commit hash. | "Change Inventory vs master", sections B and D | CD-1/2, ZO8-4, CP6-1 |
| M8 | Add tests for the "first error reply wins" window merge (the only Azure-path item), and list the rest of finding 5 as in or out of scope. | "Findings: 5"; plan item 4 | IR-4, Z5-7 |
| M9 | Make the Verification Plan runnable: define `<real>` and `-m "not live_blob"`; state expected results (counts, exit code, `results/lot-sizes/NIFTY.parquet` columns, viewer URL `http://127.0.0.1:8765/`); give the venv import command and pass criterion; add a `.funcignore` packaging check and a repeat-run check. | "Verification Plan" | IR-5, CP6-16, S9-7 |
| M10 | Rollout for mixed codecs: say what rewrites old snappy blobs and that untouched files stay snappy. | "Alternative A"; "Non-Functional Requirements: Rollout" | CP6-14 |
| M11 | Add a glossary (Opstra-style, ATM/OTM/ITM/DELTA, `optionchain://`, `LOCAL_RESULTS_DIR`, `LotSizeStore` vs `fyers_lot_size`); drop unreachable stash references; add a "Reaches Azure" summary after the Overview; pin the review to one commit. | "Overview"; "Findings: 18" | CP6-7, ZO8-2, ZO8-C |
| M12 | Enforce the duckdb boundary: add the test that imports `function_app` with `duckdb` blocked, or record the residual risk. | "Findings: 3" | C7-8, IC-3 |
| M13 | Structure: Open Questions before the context it needs; Question 1 is decided (move to Decisions); "Final design" is bold text under a "round 1" H2; the closing inventory paragraph has no heading; add a Status column to Author Decisions. | "Open Questions"; "Author Decisions (review round 1)" | ST7-3/4/6, S7-1, ZO8-7 |
| M14 | Item 7 (docs) lacks required content; decide whether `docs/candle-cache-flow.md` and `docs/candle_coverage.md` are in scope and check `local_runner/README.md`, which cites `test_mode_data/` in one bullet and `results/tests/` in its table. | Plan item 7; "Findings: 16" | IR-7, ST7-8 |

## 🟢 Nits

*   Drop or reclassify style findings 13-15, 10-12 (excluded by Non-Goals); keep the `truststore` and hard-coded `.venv` lines.
*   Reconcile Finding 7 and Open Question 2 (the "2026 typo" argument is irrelevant; only 2023-11 to 2025-12 were added).
*   Remove subjective labels ("reasonably isolated", "risky group", "looks complete") and uncited claims ("meant to be reusable by a UI backend").
*   README calls the package "deployable"; state which submodules are.
*   Remove line numbers and `+N` counts that go stale; "EGM" in the footer is undefined.
*   Table D cells hold several paths; split per file.

## Traceability Matrix

| Prefix | Stage | Raw findings | Consolidated into |
|---|---|---|---|
| Z5 | 5 Zoom Out | 1-9 | B1, B2, M1, M3, M4, M5, M8 |
| IC | 5 Inventive Catalyst | 1-5 | B2, M3, M4, M5, M12 |
| CP6 | 6 Comprehension | 1-18 | B1, M1, M3, M4, M5, M6, M7, M9, M10, M11 |
| C7 | 7 Design Critic | 1-12 | B1, B2, M1, M2, M3, M4, M5, M12 |
| ST7 | 7 Structural | 1-12 | B1, M1, M2, M13, M14 |
| S7 | 7 Style | 1-15 | B1, M3, M5, M13 |
| ZO8 | 8 Zoom Out | A1-A7, B, C, D | B1, B2, M1, M2, M7, M11, M13 |
| IR | 9 Readiness | 1-10 | B3, M6, M8, M9, M14 |
| CD | 9 Codebase | 1-7 | B3, M6, M7 |
| S9 | 9 Style | 1-8 | M6, M9 |

UNVERIFIED: the 32 / 20 / 48 file counts, the commit hashes and all `+N/-N` line counts (the codebase reviewer had no git). I verified the split earlier in this session with `git diff master HEAD --shortstat` (32 files) and `git diff --cached --shortstat` (20 files).

## Suggested order

1.  B1, M1: rewrite the document as a single current-state review (removes most duplication).
2.  B3, M6: correct the plan so it names real files and complete signatures.
3.  B2, M2, M3, M4, M5: decide and record the open risks.
4.  M7-M14 and the nits.
