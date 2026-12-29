"""Run the function app's timer jobs locally against the real Fyers API.

Imports the real `function_app` module and calls the same user functions the Azure
timers call (`daily_job`, `option_chain_fetcher`, `daily_market_backup`), so what you
verify here is what gets deployed.

    python local_runner/run_local.py daily            # history + option chain prefetch
    python local_runner/run_local.py chain            # one option-chain minute (all batches)
    python local_runner/run_local.py all              # daily, then chain
    python local_runner/run_local.py backup           # daily_market_backup
    python local_runner/run_local.py history          # 3 years of 1-minute candles, watchlist
    python local_runner/run_local.py history --symbols NSE:SBIN-EQ --years 1
    python local_runner/run_local.py option-chain-data                  # candles, expiry dates, contract lists, contract candles
    python local_runner/run_local.py option-chain-data --config my.json # same, settings from a HistoryOptionDataConfig JSON
    python local_runner/run_local.py status           # what is already downloaded (no broker calls)
    python local_runner/run_local.py greeks-report --from-month 2024-01 --to-month 2024-03  # what a download of that period would do (no broker calls)
    python local_runner/run_local.py option-chain-data --from-month 2024-01 --to-month 2024-03  # download only that period

Defaults to TEST_MODE=true; local output goes under the results root (see `results_paths.py`).
Pass --prod to run without TEST_MODE. Any variable already set in the shell wins over
local.settings.json.
"""
import argparse
import json
import logging
import os
import re
import sys
from datetime import date
from pathlib import Path
from typing import Any, Callable

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from brokers.broker_authenticate import BrokerAuth  # noqa: E402
from brokers.broker_data_manager import FyersSymbolMaster  # noqa: E402
from brokers.fyers_rate_limit import load_settings  # noqa: E402
from history_option_data import HistoryOptionDataConfig, HistoryOptionDataFetcher, OptionDataStore  # noqa: E402
from history_option_data.symbols import to_fyers_symbol as _to_fyers_symbol  # noqa: E402
from history_option_data.storage.download_queue import acquire_download_locks  # noqa: E402
from history_option_data.storage.lot_size import LotSizeStore, underlying_name  # noqa: E402
from local_runner import expiry_discovery, reports, request_logger  # noqa: E402
from local_runner.candle_history import LocalCandleHistory  # noqa: E402
from local_runner.results_paths import ResultsPaths  # noqa: E402
from utils.env_config import EnvConfig  # noqa: E402
from utils.download_config import load_download_settings  # noqa: E402

HISTORY_YEARS = 3.0
# Replaced by `_init_local_env` once local.settings.json has been loaded.
PATHS = ResultsPaths.from_environment(ROOT)


def load_local_settings() -> None:
    """Load local.settings.json (which may contain // comment lines) into os.environ."""
    text = (ROOT / "local.settings.json").read_text(encoding="utf-8")
    text = re.sub(r"^\s*//.*$", "", text, flags=re.M)
    for key, value in json.loads(text).get("Values", {}).items():
        os.environ.setdefault(key, str(value))


def _watchlist(symbols: list[str] | None) -> list[str]:
    return symbols or EnvConfig.watchlist_symbols()


class LocalDownloads:
    """The downloads this runner does itself, with the real Fyers client and the local candle cache plugged in.

    Every collaborator can be passed in. One left out falls back to this module's current value, looked up at
    call time, so `_init_local_env` and the module-level wrappers keep working unchanged.
    """

    def __init__(
        self,
        paths: ResultsPaths | None = None,
        client_factory: Callable[[], Any] | None = None,
        candle_history_factory: Callable[[str], Any] | None = None,
        show_report: Callable[..., None] | None = None,
    ):
        self._paths = paths
        self._client_factory = client_factory
        self._candle_history_factory = candle_history_factory
        self._show_report = show_report

    @property
    def paths(self) -> ResultsPaths:
        return self._paths or PATHS

    def _client(self):
        return (self._client_factory or (lambda: BrokerAuth().get_fyers_client()))()

    def _candle_history(self, cache_dir) -> Any:
        return (self._candle_history_factory or LocalCandleHistory)(cache_dir)

    def _report(self, config: HistoryOptionDataConfig) -> None:
        args = (config.symbols, config.from_month, config.to_month)
        if self._show_report is not None:
            self._show_report(*args)
        elif self._paths is None:
            show_greeks_report(*args)
        else:
            show_greeks_report(*args, paths=self.paths)

    def _log_request_count(self, calls_before) -> None:
        calls = request_logger.count_requests(self.paths.request_log) - calls_before
        logging.info("HTTP requests this run: %d %s (log: %s)", sum(calls.values()), dict(calls), self.paths.request_log)

    def history(self, symbols: list[str] | None, years: float, cache_dir: str | None) -> bool:
        """Download 1-minute candles for the last `years` years into the local candle cache. True if all symbols succeeded."""
        cache_dir = cache_dir or self.paths.history_cache_dir
        with acquire_download_locks(cache_dir):
            symbols = _watchlist(symbols)
            calls_before = request_logger.count_requests(self.paths.request_log)
            failed = self._candle_history(cache_dir).sync(symbols, years)
            logging.info("Done. %d ok, %d failed%s", len(symbols) - len(failed), len(failed), f": {failed}" if failed else "")
            self._log_request_count(calls_before)
            return not failed

    def option_chain_data(self, config: HistoryOptionDataConfig) -> bool:
        """Run HistoryOptionDataFetcher against the real Fyers client and the local candle cache."""
        history_dir = self.paths.history_cache_dir
        directories = (config.output_dir, history_dir) if config.fetch_underlying else (config.output_dir,)
        with acquire_download_locks(*directories):
            fetcher = HistoryOptionDataFetcher(
                self._client(),
                underlying_candles=self._candle_history(history_dir),
                symbol_resolver=_to_fyers_symbol,
                active_contracts=load_active_contracts,
            )
            calls_before = request_logger.count_requests(self.paths.request_log)
            logging.info("Plan for this run (from the files saved so far):")
            self._report(config)
            self._ensure_lot_sizes(config.symbols)
            result = fetcher.get_option_chain_data(config)
            self._log_request_count(calls_before)
            self._report(config)  # the status after this run
            return result.ok

    def _ensure_lot_sizes(self, symbols: tuple[str, ...]) -> None:
        lot_sizes = LotSizeStore(self.paths.lot_size_dir)
        for symbol in symbols:
            if not lot_sizes.ensure(_to_fyers_symbol(symbol)):
                logging.warning("Lot size of %s could not be saved; the viewer shows it without lot size", symbol)


class FunctionAppJobs:
    """The timer jobs of the function app, run through the same user functions Azure calls."""

    JOBS = {
        "daily": ["daily_job"],
        "chain": ["option_chain_fetcher"],
        "all": ["daily_job", "option_chain_fetcher"],
        "backup": ["daily_market_backup"],
    }

    def run(self, job: str) -> None:
        # Import after the environment is ready: app_settings reads it at import time.
        import function_app

        for name in self.JOBS[job]:
            trigger = getattr(function_app, name, None)
            if trigger is None:
                logging.warning("%s is not registered with the current settings; skipping", name)
                continue
            logging.info("=== running %s ===", name)
            trigger._function.get_user_function()(None)  # the timer argument is unused by these jobs


def download_history(symbols: list[str] | None = None, years: float = HISTORY_YEARS, cache_dir: str | None = None) -> bool:
    return LocalDownloads().history(symbols, years, cache_dir)


def download_option_chain_data(config: HistoryOptionDataConfig) -> bool:
    return LocalDownloads().option_chain_data(config)


def load_active_contracts(symbol: str, start: str, end: str) -> dict[str, dict[str, list[str]]]:
    if not symbol.startswith("NSE:"):
        raise ValueError(f"Active contract discovery is not supported for {symbol}")
    return FyersSymbolMaster().get_contracts(underlying_name(symbol), start, end)


def discover_availability_expiries(
    store: OptionDataStore, symbol: str, start: str, end: str, *, today: date | None = None,
    api_factory: Callable | None = None, active_contracts: Callable | None = None,
) -> dict:
    """Combine saved and live discovery without changing the saved download state."""
    return expiry_discovery.AvailabilityExpiryDiscovery(
        store,
        api_factory=api_factory or (lambda: BrokerAuth().get_fyers_client()),
        active_contracts=active_contracts or load_active_contracts,
        today=today or date.today(),
    ).discover(symbol, start, end)


def build_option_data_config(args) -> HistoryOptionDataConfig:
    """From --config (a HistoryOptionDataConfig JSON) when given, otherwise from the command-line options."""
    settings = {**load_download_settings(), **load_settings()}
    settings.pop("max_in_flight")
    if args.config:
        configured = json.loads(Path(args.config).read_text(encoding="utf-8"))
        if configured.get("trading_from") is not None or configured.get("trading_to") is not None:
            settings.update(latest_expiries=None, from_month=None, to_month=None)
        values = {**settings, **configured}
        values.setdefault("output_dir", str(PATHS.option_data_dir))
        values.setdefault("symbols", _watchlist(None))
        return HistoryOptionDataConfig.from_dict(values)
    for key, value in (("years", args.years), ("parallel_calls", args.parallel_calls),
                       ("latest_expiries", args.latest_expiries), ("from_month", args.from_month),
                       ("to_month", args.to_month), ("expiry_batch_size", args.batch_size)):
        if value is not None:
            settings[key] = value
    if args.skip_underlying:
        settings["fetch_underlying"] = False
    return HistoryOptionDataConfig.from_dict({
        **settings, "symbols": _watchlist(args.symbols), "output_dir": str(PATHS.option_data_dir),
    })


def _reports(paths: ResultsPaths | None = None) -> reports.DownloadReports:
    paths = paths or PATHS
    return reports.DownloadReports(
        OptionDataStore(paths.option_data_dir), paths.option_data_dir, paths.history_cache_dir,
        paths.catalog_file, paths.greeks_report_file,
    )


def show_catalog(symbols: list[str] | None = None) -> None:
    """Print what is already downloaded per symbol and write it to results/catalog.json."""
    _reports().log_catalog(_to_fyers_symbol(s) for s in _watchlist(symbols))


def show_greeks_report(
    symbols: list[str] | None = None, from_month: str | None = None, to_month: str | None = None,
    *, paths: ResultsPaths | None = None,
) -> None:
    """Print, per expiry month, what a download would do and write the per-expiry detail to results/greeks_report.csv."""
    _reports(paths).log_greeks_report((_to_fyers_symbol(s) for s in _watchlist(symbols)), from_month, to_month)


def _init_local_env(change_directory: bool = True) -> None:
    if change_directory:
        os.chdir(ROOT)  # cache paths and local.settings.json are relative to the repo root
    try:  # use the OS certificate store when a corporate proxy re-signs HTTPS
        import truststore

        truststore.inject_into_ssl()
    except ImportError:
        pass
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    load_local_settings()
    global PATHS
    PATHS = ResultsPaths.from_environment(ROOT)
    os.environ.pop("WEBSITE_SITE_NAME", None)  # guarantees the local code path (no blob upload)
    PATHS.root.mkdir(parents=True, exist_ok=True)
    os.environ["LOCAL_RESULTS_DIR"] = str(PATHS.root)
    request_logger.install(PATHS.request_log)  # local runs only; the deployed app never imports this


def run_stock_history_only() -> bool:
    """Run only the stock candle history for the last HISTORY_YEARS years (no option chain, no backup).

    Sets up the local environment itself, so it can be called from a Python shell or another script.
    """
    _init_local_env()
    return download_history()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("job", choices=["daily", "chain", "all", "backup", "history", "option-chain-data", "status", "greeks-report"])
    parser.add_argument("--prod", action="store_true", help="run without TEST_MODE")
    parser.add_argument("--symbols", nargs="+", help="history/option-chain-data/status: symbols; defaults to the watchlist")
    parser.add_argument("--years", type=float, default=None, help="history/option-chain-data: how far back to go")
    parser.add_argument("--batch-size", type=int, default=None, help="option-chain-data: expiries per batch for contract candles; batches repeat until all are done")
    parser.add_argument("--latest-expiries", type=int, default=None, help="option-chain-data: contract candles for the latest N expiries only")
    parser.add_argument("--from-month", default=None, help="option-chain-data/greeks-report: only expiries from this month (YYYY-MM)")
    parser.add_argument("--to-month", default=None, help="option-chain-data/greeks-report: only expiries up to this month (YYYY-MM)")
    parser.add_argument("--parallel-calls", type=int, default=None, help="option-chain-data: contract candle calls made at once (defaults to the shared setting)")
    parser.add_argument("--skip-underlying", action="store_true", help="option-chain-data: skip the underlying candles step")
    parser.add_argument("--config", default=None, help="option-chain-data: JSON file with a HistoryOptionDataConfig (replaces the options above)")
    parser.add_argument("--cache-dir", default=None, help="history: output folder, defaults to results/local_runner/history")
    args = parser.parse_args()

    _init_local_env()
    os.environ["TEST_MODE"] = "false" if args.prod else "true"

    if args.job == "history":
        return 0 if download_history(args.symbols, args.years if args.years is not None else HISTORY_YEARS, args.cache_dir) else 1
    if args.job == "status":
        show_catalog(args.symbols)
        return 0
    if args.job == "greeks-report":
        show_greeks_report(args.symbols, args.from_month, args.to_month)
        return 0
    if args.job == "option-chain-data":
        return 0 if download_option_chain_data(build_option_data_config(args)) else 1

    FunctionAppJobs().run(args.job)
    logging.info("Response data folder: %s", PATHS.normal_cache_dir if args.prod else PATHS.test_mode_cache_dir)
    return 0


if __name__ == "__main__":
    sys.exit(main())
