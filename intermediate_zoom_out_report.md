# Stage 8: Intermediate Zoom Out

Reviewer: `egm-zoom-out`. Audited only what Stages 6 and 7 added; Stage 5 items are in `zoom_out_report.md`. Verdict: not ready for a fresh reader. The fixes are document-only.

1.  **Major. Review and design are mixed.** The document says "not a proposal" but holds a lot-size "Final design", CUJs and a Technical Plan. Status uses three vocabularies (Draft, Done/Closed/Accepted, HIGH/MEDIUM/LOW). Decide it is a review: keep Findings with one status column, move the lot-size design to `docs/option-chain-history.md` and link it.
2.  **Major. Undefined terms and unreachable references.** "Round 1 / round 2" refer to rounds not in the document; the Decisions table cites finding numbers that appear later; Opstra-style, ATM/OTM/ITM/DELTA, `optionchain://`, `LOCAL_RESULTS_DIR` are undefined; `fyers_lot_size` and `LotSizeStore` are not related; stash references (finding 18) are unreachable. Add a glossary of five or six lines.
3.  **Major. Stale findings vs decisions.** Findings 1, 8, 9, 16, 17 are HIGH/MEDIUM with "Fix:" text but done. "224 passed, 4 failed" under "What looks complete" contradicts the table. Re-derive once.
4.  **Major. The 48-file count has no evidence.** "48 tracked files" plus "untracked new files" is contradictory; 32 + 20 = 52. Use one reproducible command and a commit hash, or drop the number. Do not add a per-file evidence table.
5.  **Major. No Risks and Mitigations section.** Add one table of at most four rows (zstd compatibility, window merge, holiday list, viewer shipping) linking to findings, with the zstd rollback in one line (revert `PARQUET_COMPRESSION`). No scoring matrix.
6.  **Major. Alternatives are thin and tilted.** "Option 1 is the only one that can be verified" is circular (Option 3 plus a warning needs no verification). No alternatives for the two Azure-reaching decisions: per-writer zstd codec, and splitting shared edits into separate PRs. Give one or two lines each.
7.  **Minor. Question 1 is decided but listed as open.** Move it to Decisions as "accepted with unverified assumption" and name a pre-deploy check or owner. Question 3 needs an answer or an owner.

## Over-engineering risks in the fixes

*   Do not turn the review into a design: cut CUJs 1-2 and the diagram (they repeat the docs); recast CUJ 3 as the merge acceptance check.
*   One status column is enough; no status workflow.
*   Keep only inventory section D here; link A-C. Remove parquet column names, line numbers (78, 100) and `+152`/`+28` counts that go stale.
*   Do not re-add low-value findings (10-15). One "Nits" line is enough.

## Fresh-reader friction

*   Put a three-line "Reaches Azure" summary right after the Overview.
*   Pin the review to one commit hash and the working-tree state.
*   Merge Open Question 2 and Finding 7.
*   Move the test baseline from "What looks complete" to the verification evidence.

## Priority order

1.  Decide the document type; drop duplicated design, CUJs and diagram.
2.  Reconcile statuses into one list, including the stale test-run line.
3.  Replace the 48-file claim with a command and commit hash.
4.  Add a compact Risks table with the zstd rollback.
5.  Move Question 1 to Decisions; add short Alternatives for Azure decisions.
6.  Add a glossary; drop stash references.
