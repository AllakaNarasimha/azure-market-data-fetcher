---
title: "Option Strategy Drift Report"
description: "Review of the historical branch review and strategy lifecycle documentation."
ms.date: 2026-12-30
ms.topic: reference
---

This report reviews the staged working tree, including the strategy lifecycle examples. The branch review
describes a historical snapshot, not an approved current design; its discrepancies below are changes since that
snapshot. The earlier [drift report](2026-12-28_DRIFT_REPORT.md) is not evidence that a finding remains current.
The citations refer to the reviewed staged tree `fd0da4573be242afeaedda6eaddf9839e5aec36d`, before the
subsequently approved fixes; current line numbers and behavior can differ.

Verification: the focused Python strategy, market API, runner, and journal suite reported 140 passed and two
failed. Both failures were Windows connection aborts during origin-rejection tests; on an isolated rerun, one
failed and one passed. The two focused JavaScript suites passed 24 tests. Controlled in-process probes confirmed
that a stalled stream blocks a second load and delays shutdown, and that pandas `last` skips a missing final
delta. No live orders, shared viewer process, real broker, or real stalled filesystem was tested.

After approval, the follow-up changes require final-minute delta and open interest, isolate stream loads in
terminable processes, exclude the local engine from Azure packaging, document cumulative overall P&L, and
bound body draining before origin rejection. The linked lifecycle now has HTTP integration tests. The final
focused run passed 150 Python tests and 24 JavaScript tests; the previously failing origin test also passed
five isolated repetitions. The connection-abort cause was not independently established. Abrupt viewer
termination can leave child processes or temporary files, and an unresponsive temporary filesystem can still
delay collection or cleanup.

The documented two-way exit without renewal is an explicit product choice, not a defect. The README already
identifies the remaining linked-configuration HTTP coverage and simulated cancellation limitations. A full
repository suite and browser end-to-end lifecycle run were not performed.

## option-chain-history-branch-review.md

* **[Medium] Unexplained deviation**: The new local strategy engine is not listed among the Azure deployment exclusions.
  * Design: `docs/designs/option-chain-history-branch-review.md:21,106` describes the research tool as local and records excluding viewer files from Azure.
  * Code: `.funcignore:30` excludes the viewer and market-regime files but has no `history_option_data/storage/strategy_engine/` exclusion; `history_option_data/storage/chain_server.py:92` uses the engine for local research.
  * Priority: Local-only strategy code may be packaged for Azure despite the documented boundary, although no Azure execution failure has been demonstrated.
  * Proposed action: Code change

* **[Medium] Intentional deviation**: The viewer is served from a directory and requires installed JavaScript dependencies rather than the historical single HTML file.
  * Design: `docs/designs/option-chain-history-branch-review.md:135` inventories `chain_viewer.html`.
  * Code: `history_option_data/storage/chain_server.py:434,438` serves `chain_viewer/index.html` and vendor assets.
  * Record: `history_option_data/storage/README.md:20` documents the current viewer and dependency setup.
  * Priority: Following the historical inventory alone does not identify the files or dependencies needed by the present viewer.
  * Proposed action: Design correction

* **[Medium] Intentional deviation**: Selected ranges can include active contracts, not only expired option data.
  * Design: `docs/designs/option-chain-history-branch-review.md:12` describes expired option-chain data.
  * Code: `history_option_data/steps/expiry_scope.py:24` includes active expiries when configured.
  * Record: `local_runner/README.md:26` describes active-contract discovery and its limitations.
  * Priority: The distinction matters because active contracts have different discovery and historical Greek availability.
  * Proposed action: Design correction

* **[Medium] Intentional deviation**: Manifests preserve results across requested ranges and retain `no_data` entries across data-version changes instead of invalidating everything.
  * Design: `docs/designs/option-chain-history-branch-review.md:120` says a changed range or data version invalidates the manifest.
  * Code: `history_option_data/models/manifest.py:24` retains range history and filters older-version entries.
  * Record: `local_runner/README.md:101` documents the retained `no_data` outcomes.
  * Priority: Assuming complete invalidation gives incorrect expectations about which contracts will be fetched again.
  * Proposed action: Design correction

* **[Medium] Intentional deviation**: Local results may use a configured or OneDrive location instead of the repository's `results` directory.
  * Design: `docs/designs/option-chain-history-branch-review.md:28,123` describes output under `results`.
  * Code: `local_runner/results_paths.py:49` selects among configured, legacy, OneDrive, and repository locations.
  * Record: `local_runner/README.md:204` documents the current precedence.
  * Priority: Operators following only the historical path may inspect the wrong output directory.
  * Proposed action: Design correction

* **[Medium] Intentional deviation**: Local Fyers requests now also use shared cross-process rate limiting and network timeouts.
  * Design: `docs/designs/option-chain-history-branch-review.md:121` describes the earlier injected per-download limiter.
  * Code: `brokers/broker_authenticate.py:323,567` configures a shared limiter and timeout-bound client.
  * Record: `local_runner/README.md:52,81` documents the shared limits and timeouts.
  * Priority: The added coordination and timeout behavior affect concurrent downloads and operational expectations.
  * Proposed action: Design correction

* **[Low] Unexplained deviation**: Local Fyers logs use the repository results directory even when `LOCAL_RESULTS_DIR` is unset.
  * Design: `docs/designs/option-chain-history-branch-review.md:19` says local routing is active only when that variable is set.
  * Code: `brokers/broker_authenticate.py:554` uses `local_log_dir` for local runs, and `utils/cache_utils.py:22` provides a repository-results fallback.
  * Priority: A reader may look for local logs in the wrong directory.
  * Proposed action: Design correction

## history_option_data/storage/README.md

* **[High] Unexplained deviation**: A missing final-minute delta can be silently replaced by an earlier value within the same bar.
  * Design: `history_option_data/storage/README.md:228,236,299` describes completed-candle delta decisions and waiting when required inputs are unavailable.
  * Code: `history_option_data/storage/strategy_engine/option_market.py:84` aggregates delta and open interest with pandas `last`, which skips nulls, while `:86,106` checks completeness of OHLC only; `history_option_data/storage/strategy_engine/option_strategy.py:180` evaluates exits using that delta.
  * Priority: An outdated intrabar delta can select a contract or trigger an exit and linked renewal even when the final minute has no delta; the intended freshness policy needs confirmation.
  * Proposed action: Code change

* **[Medium] Unexplained deviation**: Streams share one loader worker rather than each having its own worker.
  * Design: `history_option_data/storage/README.md:417` says each stream reads on its own worker and permits two allocated streams.
  * Code: `history_option_data/storage/strategy_engine/market_api.py:26,45,54,76` submits both streams to one worker; a controlled stalled-loader probe left the second stream pending even after the first was released.
  * Priority: One stalled or long read can prevent another allocated stream from starting, contrary to the described isolation.
  * Proposed action: Code change

* **[Medium] Unexplained deviation**: Closing a stream does not stop an already running read, and viewer shutdown can wait without a deadline for that read.
  * Design: `history_option_data/storage/README.md:415,418` describes stream release and notes that closing streams remain allocated while reads finish, but does not describe shutdown waiting indefinitely.
  * Code: `history_option_data/storage/strategy_engine/market_api.py:85,100` cancels the future and then uses `shutdown(wait=True)`; `history_option_data/storage/chain_server.py:152,625` calls this during viewer shutdown. A controlled stalled-loader probe blocked shutdown until the loader was released.
  * Priority: An indefinitely stalled filesystem read can prevent a viewer process from exiting; ordinary pause polling and HTTP requests have separate stop or timeout behavior.
  * Proposed action: Code change

* **[Medium] Unexplained deviation**: The overall percentage denominator includes closed entries from earlier replacement and renewal cycles, but the documentation does not state that scope.
  * Design: `history_option_data/storage/README.md:128` describes percentage denominators as entry premium times units without distinguishing open exposure from cumulative entries.
  * Code: `history_option_data/storage/strategy_engine/option_strategy.py:82` sums every position, including closed ones; `history_option_data/storage/strategy_engine/simulation.py:49,59` retains each closed position for the session.
  * Priority: Later overall percentage conditions can differ substantially from a reader's open-exposure expectation after repeated entries.
  * Proposed action: Design correction

* **[Medium] Unexplained deviation**: An origin-rejected mutation can terminate the client connection instead of returning the expected HTTP 403 response on Windows.
  * Design: `history_option_data/storage/README.md:417` describes loopback host and origin protections for mutations.
  * Code: `history_option_data/storage/chain_server.py:458` sends 403 before reading the posted body; `tests/test_strategy_market_api.py:480,635` expects HTTP errors, but both tests encountered `ConnectionAbortedError` in the focused run and one repeated on rerun.
  * Priority: The rejection response and associated API tests are unreliable in this environment; the precise cause of the connection abort has not been established.
  * Proposed action: Code change
