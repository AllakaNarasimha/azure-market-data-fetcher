# Stage 7: Critic Review (FeatureRange, lines 1-232)

Reviewers: `egm-design` (standard: feature-spec-standard), `egm-structural` (same standard), `egm-style`. Design critic did not run git; it spot-checked `function_app.py`, `.funcignore`, `lot_size.py`.

## Design Critic

1.  **Blocker. Findings 8, 9, 17 are stale.** Finding 8 says lot size is today's value for past expiries; `LotSizeStore` fixes it. Finding 9 cites `lru_cache(maxsize=None)`; none exists in `history_option_data` (`lot_size.py:110` uses `_default_store`). Finding 17 says viewer files ship; `.funcignore` lines 29-35 exclude them. Give each finding a status or rewrite against the current tree.
2.  **Blocker. zstd risk accepted with no consumer check, rollback or mitigation.** Rollback is a revert but written zstd blobs remain. "Old files convert when rewritten" is unverified; untouched files stay snappy, so mixed codecs are permanent. Alternative A is rejected "by author" with a trivial con and no rationale. Add a pre-deploy canary read with named consumers, or a config flag defaulting to snappy for Azure writers.
3.  **Major. Three test failures lack a `master` baseline.** Cause stated two ways ("dummy value" vs `env_config` parsing `//` comments). Run on `master` or state unresolved.
4.  **Major. Lot-size design is marked Done with unverified table values.** Non-index symbols reproduce the Finding 8 defect. The file is never refetched, with no recovery besides manual delete. The viewer reads `results/lot-sizes` relative to the working directory. Add limits to Risks with an owner; warn in the viewer when `source` is `fyers_master_today`; resolve the path from `LOCAL_RESULTS_DIR` or the repo root.
5.  **Major. No Risks and Mitigations section.** Open Question 3 (size of 3 years x all contracts) is unanswered; no call-count or quota estimate; no memory bound for a full all-strike day.
6.  **Major. Scope and claim consistency.** "Not a proposal" vs the included design. CUJ 3 omits the holiday-list change. Question 2 conflicts with "No action".
7.  **Major. Finding 6 ends with an unanswered question** about `_fyers_error` and is closed. It affects Azure code.
8.  **Major. Finding 3 (duckdb) is closed with no enforcement.** Suggested test (import `function_app` without duckdb) was not added.
9.  **Nit.** README calls the package deployable while docs call it local-only. Findings 13-15 are style, excluded by Non-Goals. The "48 tracked files" count is not reproducible without the command. README mentions 365-day expiry windows; the document mentions only 100-day windows.

## Structural

1.  **Major.** No "Risks & Mitigations" section by name; risk content is spread across Findings, the Risk column of the inventory and a thin NFR section.
2.  **Major.** Only two Alternatives, both "Rejected by author" with no technical rationale. The lot-size options sit under Author Decisions, not Alternatives.
3.  **Major.** Open Questions comes before CUJs, architecture and findings it refers to. Question 1 is a decided item.
4.  **Major.** Decision-log content sits between Technical Plan and Findings. "Final design (author, round 2)" is bold text acting as a heading, under an H2 titled "round 1". Author Decisions cites finding numbers before the findings appear.
5.  **Major.** Findings 1-4 and 6-7 have no inline status; the table and the list cannot be cross-checked.
6.  **Major.** The closing paragraph of the Change Inventory has no heading and trails table E.
7.  **Nit.** Two "plan" sections (Technical Plan and Detailed Implementation Plan (fixes)). "The Problem" vs "Problem Statement". Metadata uses bullets. Findings 6 and 7 hold a stray "?" aside. Table D cells hold up to five paths. Files are cited without links.
8.  Confirmed in the baseline: `local_runner/README.md` itself mentions `test_mode_data/market_data_cache/...` in one bullet but `results/tests/market_data_cache/` in its table. Finding 16 only says docs "may" be stale.

## Style

1.  **Major.** Status contradiction: Overview says "not a proposal"; plan says "All implemented"; Findings are written in the present tense.
2.  **Major.** Cause of the three failing tests is stated as "thought to be dummy noise", "most likely the dummy value" and "env_config cannot parse comments". Pick one and cite evidence.
3.  **Major.** Item 6 reference "(item 6)" points to a list not visible in the range.
4.  **Major.** Uncalibrated claims: "reasonably isolated" (conflicts with finding 17); "Option 1 is the only one that can be verified".
5.  **Major.** Lot-size caveat has no owner, date or consequence.
6.  **Major.** zstd: "Documented in `docs/option-chain-history.md`" overstates it; the doc covers the change, not consumer compatibility.
7.  **Major.** Statements differ from baseline docs (`.funcignore` scope, working-directory limit, README output location).
8.  **Major.** Finding 7 mixes three claims and ends "low but unverified"; drop the 2026 speculation. Finding 6 ends with a question.
9.  **Nit.** Subjective labels ("risky group", "looks complete", "plain data"); duplicated closed-findings sentence; wordiness; filler ("Low impact; note it", "Not wrong, but"); stale test counts; a 90-word sentence in the inventory; "meant to be reusable by a UI backend" uncited.
