# Stage 6: Comprehension Test

Reader saw only the document (lines 1-232 and 233-279). No context files.

## FeatureRange (lines 1-232): paraphrase

The document is a gap review of branch `option-data-fetcher` against `master`. The branch adds a local-only tool that downloads years of expired Fyers option-chain data into parquet files, a DuckDB reader and local web viewer, new local commands, and a few edits to shared Azure code (100-day Fyers windows, zstd, extra NSE holidays, log and cache routing). The review lists findings by severity, records author decisions and what was fixed, and covers the lot-size problem for past expiries (author chose a dated table kept in the repo, values unverified).

Existing system per the document: on `master` the Function App's timer jobs write caches and upload parquet (apparently snappy), Fyers history is not windowed, and lot size is today's live value. On the branch `run_local.py` drives a resumable pipeline (expiry dates, contract lists, contract candles in batches) through a rate-limited client into `results/contracts/expiry-data`, tracked by a manifest. The read side is DuckDB, then an option-chain view, then an HTTP server on 127.0.0.1:8765, then an HTML page. `.funcignore` keeps files out of the Azure package.

## DetailedRange (lines 233-279): paraphrase

Records two rejected alternatives, non-functional notes, a "Detailed Implementation Plan" of fixes (all marked implemented) and a verification plan: run unit tests with a real storage connection, run a small manual download, import `function_app` in a venv built from `requirements.txt` only. Rollout takes effect on the next deploy and rollback is a revert (written zstd blobs remain). DuckDB day tables keep up to 3 days in memory with no stated bound. The `.funcignore` check was waived because the branch is not deployed.

## Findings

1.  **Major.** Change Inventory: the file counts and the commit/staged/unstaged split cannot be confirmed from the document, and a reader cannot tell which fixes live in which state.
2.  **Major.** Findings and the Author Decisions table use different numbering and status. Findings 8 and 9 read as live defects but are marked fixed in the table. A Status column is needed.
3.  **Major.** The document calls itself "a gap review, not a proposal" but contains a final design, alternatives and a fix plan. The Goals do not mention the lot-size design.
4.  **Major.** Other symbols get today's master lot size for the whole range, which reproduces finding 8 for them. The document does not say so or say whether the viewer warns. `from_expiry` (parquet) versus `effective_from` (JSON) is not mapped.
5.  **Major.** Finding 6 is a question ("not an error per `_fyers_error`?") and is closed with no reason; `_fyers_error` and `no_data` are not defined.
6.  **Major.** Finding 7 is hard to follow: it says the list is used for live scheduling and also "past dates only".
7.  **Minor.** Undefined terms: Opstra-style, DELTA selector, `DATA_VERSION`, request logger, `LOCAL_RESULTS_DIR`, `ExpiryManifest`, day tables, snapshots, `optionchain://`, watchlist, test mode.
8.  **Minor.** CUJ 1 and 2 omit prerequisites (which `local.settings.json` keys; the protocol registration step).
9.  **Minor.** Open Question 1 is decided but listed as open; Questions 2 and 3 have no status.
10. **Minor.** The diagram shows `results/local_runner/history`, which is not in the `layout.py` folders; the relation is unclear.
11. **Minor.** "224 passed, 4 failed" refers to a dummy value; it is never said what the real value is.
12. **Minor.** Finding 18 cites stashes a reader cannot check.
13. **Major.** Plan items 1-7 are headed "Create/Modify" but are all done. Item 4 lists three files that were never created; item 5 says "depends on the option chosen" though chosen; the intro refers to "item 6" waiver but item 6 says "check first".
14. **Major.** "Old files convert when rewritten" does not say what rewrites old snappy blobs or when; mixed codecs are permanent for untouched files; no rollout or rollback plan for them.
15. **Minor.** "DuckDB day tables keep up to 3 days in memory" and "3-year, all-strike day" are not explained.
16. **Minor.** Verification Plan: `<real>` is undefined, `--latest-expiries 2` is undefined, no expected outcome, no step for the three failing tests.
17. **Minor.** "UI backend" appears only in Alternative B.
18. **Nit.** "EGM" is not defined in the footer.

No section was impossible to paraphrase: no Blockers.
