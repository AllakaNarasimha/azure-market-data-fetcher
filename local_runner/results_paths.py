"""Where the local runner keeps its output, in one value instead of a set of module globals."""
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from utils.cache_utils import RESULTS_DIR_ENV

ONEDRIVE_ENV = "OneDriveCommercial"


@dataclass(frozen=True)
class ResultsPaths:
    """Output layout, so the folders can be managed separately:

    local_runner/  underlying candle download (this runner only)
    contracts/     option-chain data of expired contracts (see history_option_data/storage/layout.py)
    lot-sizes/     lot size per underlying and expiry, one parquet file per symbol (fetched once)
    logs/          http_requests.log, authenticate.log, Fyers SDK logs
    tests/         response data of TEST_MODE runs (daily/chain/all/backup)
    other/         response data of --prod runs
    """

    root: Path
    request_log: Path
    history_cache_dir: Path
    option_data_dir: Path
    lot_size_dir: Path
    catalog_file: Path
    greeks_report_file: Path
    test_mode_cache_dir: Path
    normal_cache_dir: Path

    @classmethod
    def under(cls, root: Path) -> "ResultsPaths":
        return cls(
            root=root,
            request_log=root / "logs" / "http_requests.log",
            history_cache_dir=root / "local_runner" / "history",
            option_data_dir=root / "contracts" / "expiry-data",
            lot_size_dir=root / "lot-sizes",
            catalog_file=root / "catalog.json",
            greeks_report_file=root / "greeks_report.csv",
            test_mode_cache_dir=root / "tests" / "market_data_cache",
            normal_cache_dir=root / "other" / "market_data_cache",
        )

    @classmethod
    def from_environment(cls, repo_root: Path, environ: Mapping[str, str] | None = None) -> "ResultsPaths":
        """Prefer the configured folder, then an existing legacy folder, then OneDrive or the repository."""
        environ = os.environ if environ is None else environ
        configured = environ.get(RESULTS_DIR_ENV)
        legacy = Path.home() / "OneDrive - AVEVA Solutions Limited" / "oidata" / "results"
        if configured:
            root = Path(configured)
        elif legacy.is_dir():
            root = legacy
        elif environ.get(ONEDRIVE_ENV):
            root = Path(environ[ONEDRIVE_ENV]) / "oidata" / "results"
        else:
            root = Path("results")
        return cls.under(root if root.is_absolute() else repo_root / root)
