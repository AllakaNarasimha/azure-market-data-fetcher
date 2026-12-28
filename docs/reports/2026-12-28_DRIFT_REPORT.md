---
title: "Option-Chain Branch Review Drift Report"
description: "Changes since the historical branch review, compared with master."
ms.date: 2026-12-28
ms.topic: reference
---

This report compares the current `option-data-fetcher` branch at `f3a9765` with local `master` at `c6ca784`.
The historical review is dated 2026-12-20 and describes an earlier working-tree snapshot, not an approved design.
Its historical test results and decisions are not evidence of current test or deployment status.
The comparison covers the review in `docs/designs/`; the earlier README drift report remains a separate snapshot.

## option-chain-history-branch-review.md

* **[High] Unexplained deviation**: The option-data package is not wholly isolated from the deployed application.
  * Design: `docs/designs/option-chain-history-branch-review.md:21,131` describes `history_option_data/` as local only.
  * Code: `storage/parquet_cache_manager.py:14` imports `replace_file` from `history_option_data.storage.layout`, and `.funcignore:29-38` excludes selected viewer files rather than the whole package.
  * Priority: Removing the package from an Azure deployment based on the review would break the cache manager import.
  * Proposed action: Design correction

* **[Medium] Intentional deviation**: Selected trading ranges can include active contracts, not only expired option-chain data.
  * Design: `docs/designs/option-chain-history-branch-review.md:12` describes the tool as operating on expired option-chain data.
  * Code: `history_option_data/steps/expiry_scope.py:31-37` includes active expiries for trading ranges; `history_option_data/steps/contract_candles_step.py:194-218` downloads active history separately.
  * Record: `local_runner/README.md:26-30,43-44` documents active-contract discovery, the History API, and missing historical Greeks.
  * Priority: A reader may miss the different discovery and data limitations for active contracts.
  * Proposed action: Design correction

* **[Medium] Intentional deviation**: The live viewer is no longer served from the single `chain_viewer.html` file and requires local JavaScript dependencies.
  * Design: `docs/designs/option-chain-history-branch-review.md:133-135` identifies `chain_viewer.html` as the viewer page.
  * Code: `history_option_data/storage/chain_server.py:39-57,199-206` serves `chain_viewer/index.html` and assets from `chain_viewer/node_modules`, returning HTTP 503 for missing vendor files.
  * Record: `history_option_data/storage/README.md:20-35` documents the current assets and installation command.
  * Priority: Following the old file inventory alone can leave a newly started viewer without its required assets.
  * Proposed action: Design correction

* **[Medium] Intentional deviation**: Local results do not always default to the repository's `results/` directory.
  * Design: `docs/designs/option-chain-history-branch-review.md:28,123` describes local output as going to `results/`.
  * Code: `local_runner/results_paths.py:49-62` prefers an explicitly configured path, an existing legacy OneDrive folder, or `OneDriveCommercial` before repository `results/`; `local_runner/run_local.py:246-249` applies that root.
  * Record: `local_runner/README.md:185-191` documents the results-root precedence.
  * Priority: A reader checking or cleaning the repository folder may miss the actual downloaded data and logs.
  * Proposed action: Design correction

* **[Medium] Intentional deviation**: Local Fyers calls now share a cross-process limiter and network timeouts in addition to the per-download limiter.
  * Design: `docs/designs/option-chain-history-branch-review.md:121,131,151` describes injected rate limiting and broker authentication changes without this shared coordination.
  * Code: `brokers/broker_authenticate.py:323-326,531-545` uses the shared limiter and timeout session locally; `brokers/fyers_rate_limit.py:17-24,98-112` defines the limits and shared SQLite-backed reservation.
  * Record: `local_runner/README.md:46-75` documents the shared limits, configuration, and timeouts.
  * Priority: Operators need the shared limit and timeout behavior to understand throughput and concurrent local runs.
  * Proposed action: Design correction

* **[Medium] Intentional deviation**: Corrupt local candle partitions are reported instead of being treated as empty, and local replacements are staged before replacing the old file.
  * Design: `docs/designs/option-chain-history-branch-review.md:147-150` lists compression and local routing as the cache-manager changes.
  * Code: `storage/parquet_cache_manager.py:492-501,882-895,960-971` propagates `LocalPartitionReadError` and replaces local partitions after writing a temporary file.
  * Record: `local_runner/README.md:104-109` documents preservation and error reporting for local partitions.
  * Priority: Callers and operators need to handle a corrupt partition as an error rather than assume it will be redownloaded as missing.
  * Proposed action: Design correction

* **[Medium] Intentional deviation**: Manifests retain outcomes for other requested ranges and preserve `no_data` entries across data-version changes rather than invalidating the entire manifest.
  * Design: `docs/designs/option-chain-history-branch-review.md:120` says the manifest is invalidated when the date range or data version changes.
  * Code: `history_option_data/models/manifest.py:24-35` keeps range history and filters older-version contracts to `no_data` entries.
  * Record: `local_runner/README.md:96-101` documents the retained range outcomes and older-version handling.
  * Priority: Assuming all outcomes are invalidated can lead to incorrect expectations about which contracts are requested again.
  * Proposed action: Design correction

* **[Low] Unexplained deviation**: Local Fyers logs are routed to a results directory even when `LOCAL_RESULTS_DIR` is unset.
  * Design: `docs/designs/option-chain-history-branch-review.md:19` says log and cache routing is active only when that variable is set.
  * Code: `brokers/broker_authenticate.py:531-534` selects `local_log_dir()` for local SDK logs; `utils/cache_utils.py:22-27` defaults that directory to repository `results/logs`.
  * Priority: A reader may look for local logs in the previous location when no override is configured.
  * Proposed action: Design correction
