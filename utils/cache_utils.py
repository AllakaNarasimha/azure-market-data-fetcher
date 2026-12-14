from __future__ import annotations

import os
from datetime import datetime
from typing import Callable, Optional, Tuple
from pathlib import Path
import tempfile

from utils.env_config import EnvConfig

TEST_CACHE_DIRNAME = "test_mode_data"
MARKET_CACHE_DIRNAME = "market_data_cache"
RESULTS_DIR_ENV = "LOCAL_RESULTS_DIR"


def local_results_subdir(kind: str) -> Optional[Path]:
    """`<LOCAL_RESULTS_DIR>/<kind>` when the local runner sets the variable, else None (default layout)."""
    root = os.environ.get(RESULTS_DIR_ENV)
    return Path(root) / kind if root else None


def local_log_dir() -> Path:
    """Folder for log files of local runs: `<results>/logs`, defaulting to `results/` in the repo root."""
    root = os.environ.get(RESULTS_DIR_ENV) or Path(__file__).resolve().parents[1] / "results"
    log_dir = Path(root) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    return log_dir


def is_test_cache_path(local_path: str) -> bool:
    """True if `local_path` lives under the test-mode cache folder."""
    return TEST_CACHE_DIRNAME in str(local_path).replace("\\", "/").lower()


def is_test_blob_path(local_path: str, is_local: bool) -> bool:
    """True if `local_path` should be routed to the test-mode blob prefix.

    Requires TEST_MODE enabled, `local_path` under the test-mode cache folder,
    and `is_local` False - blob sync is a no-op when running locally, so the
    prefix only ever applies to a deployed (non-local) run.
    """
    test_mode = EnvConfig.test_mode()
    return test_mode and not is_local and is_test_cache_path(local_path)


def test_blob_name(blob_name: str) -> str:
    """Prefix `blob_name` with the market_data_cache folder for the test-mode container."""
    return f"{MARKET_CACHE_DIRNAME}/{blob_name}"


def should_use_test_cache(test_mode: bool, now: Optional[datetime] = None, is_holiday: Optional[Callable[[datetime], bool]] = None, is_local: bool = True) -> Tuple[bool, Optional[str]]:
    """Return an isolated cache root for an active test run, regardless of market hours."""
    if test_mode:
        # Place the test_mode_data folder as a sibling to the canonical
        # `market_data_cache` root. This yields e.g. `test_mode_data/market_data_cache`
        # alongside the existing `market_data_cache` directory instead of nested inside it.
        # Determine the canonical market cache root's parent. Prefer a repo-relative
        # `market_data_cache` sibling layout so test artifacts appear alongside the
        # production cache folder instead of nested under it.
        canonical = Path(MARKET_CACHE_DIRNAME)
        parent = canonical.parent if canonical.parent != Path("") else Path(".")

        if is_local:
            results_dir = local_results_subdir("tests")
            test_cache_root = str(results_dir / MARKET_CACHE_DIRNAME) if results_dir else str(parent / TEST_CACHE_DIRNAME / MARKET_CACHE_DIRNAME)
        else:
            # Use a writable temp dir on non-local hosts but keep the same
            # sibling structure semantics under the temp dir.
            test_cache_root = str(Path(tempfile.gettempdir()) / TEST_CACHE_DIRNAME / MARKET_CACHE_DIRNAME)

        return True, test_cache_root
    return False, None
