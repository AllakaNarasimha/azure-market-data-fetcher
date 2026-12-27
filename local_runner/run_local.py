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

Defaults to TEST_MODE=true; local output goes under the user's OneDrive `oidata/results/` folder.
Pass --prod to run without TEST_MODE. Any variable already set in the shell wins over
local.settings.json.
"""
import argparse
import json
import logging
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from brokers.broker_authenticate import BrokerAuth  # noqa: E402
from brokers.broker_data_manager import FyersSymbolMaster  # noqa: E402
from history_option_data import HistoryOptionDataConfig, HistoryOptionDataFetcher, OptionDataStore  # noqa: E402
from history_option_data.clients.rate_limited_client import RateLimitedFyersClient  # noqa: E402
from history_option_data.steps.date_ranges import missing_expiry_ranges, trading_expiry_window  # noqa: E402
from history_option_data.symbols import to_fyers_symbol as _to_fyers_symbol  # noqa: E402
from history_option_data.storage import catalog  # noqa: E402
from history_option_data.storage.download_queue import acquire_download_locks  # noqa: E402
from history_option_data.storage.lot_size import LotSizeStore, underlying_name  # noqa: E402
from local_runner import request_logger  # noqa: E402
from local_runner.candle_history import LocalCandleHistory  # noqa: E402
from utils.cache_utils import RESULTS_DIR_ENV  # noqa: E402
from utils.env_config import EnvConfig  # noqa: E402
from utils.date_windows import split_date_range  # noqa: E402

HISTORY_YEARS = 3.0
# Keep local downloads and reports in the user's OneDrive-synced folder.
DEFAULT_RESULTS_ROOT = Path.home() / "OneDrive - AVEVA Solutions Limited" / "oidata" / "results"
RESULTS_ROOT = Path(os.environ.get(RESULTS_DIR_ENV) or DEFAULT_RESULTS_ROOT)
REQUEST_LOG = RESULTS_ROOT / "logs" / "http_requests.log"
# Output layout, so the folders can be managed separately:
#   local_runner/  underlying candle download (this runner only)
#   contracts/     option-chain data of expired contracts (see history_option_data/storage/layout.py)
#   lot-sizes/     lot size per underlying and expiry, one parquet file per symbol (fetched once)
#   logs/          http_requests.log, authenticate.log, Fyers SDK logs
#   tests/         response data of TEST_MODE runs (daily/chain/all/backup)
#   other/         response data of --prod runs
# tests/ and other/ are routed by the app through LOCAL_RESULTS_DIR (set in _init_local_env).
HISTORY_CACHE_DIR = RESULTS_ROOT / "local_runner" / "history"
OPTION_DATA_DIR = RESULTS_ROOT / "contracts" / "expiry-data"
LOT_SIZE_DIR = RESULTS_ROOT / "lot-sizes"
CATALOG_FILE = RESULTS_ROOT / "catalog.json"
GREEKS_REPORT_FILE = RESULTS_ROOT / "greeks_report.csv"
TEST_MODE_CACHE_DIR = RESULTS_ROOT / "tests" / "market_data_cache"
NORMAL_CACHE_DIR = RESULTS_ROOT / "other" / "market_data_cache"


def _configure_results_paths() -> None:
    global RESULTS_ROOT, REQUEST_LOG, HISTORY_CACHE_DIR, OPTION_DATA_DIR, LOT_SIZE_DIR
    global CATALOG_FILE, GREEKS_REPORT_FILE, TEST_MODE_CACHE_DIR, NORMAL_CACHE_DIR

    RESULTS_ROOT = Path(os.environ.get(RESULTS_DIR_ENV) or DEFAULT_RESULTS_ROOT)
    REQUEST_LOG = RESULTS_ROOT / "logs" / "http_requests.log"
    HISTORY_CACHE_DIR = RESULTS_ROOT / "local_runner" / "history"
    OPTION_DATA_DIR = RESULTS_ROOT / "contracts" / "expiry-data"
    LOT_SIZE_DIR = RESULTS_ROOT / "lot-sizes"
    CATALOG_FILE = RESULTS_ROOT / "catalog.json"
    GREEKS_REPORT_FILE = RESULTS_ROOT / "greeks_report.csv"
    TEST_MODE_CACHE_DIR = RESULTS_ROOT / "tests" / "market_data_cache"
    NORMAL_CACHE_DIR = RESULTS_ROOT / "other" / "market_data_cache"


def load_local_settings() -> None:
    """Load local.settings.json (which may contain // comment lines) into os.environ."""
    text = (ROOT / "local.settings.json").read_text(encoding="utf-8")
    text = re.sub(r"^\s*//.*$", "", text, flags=re.M)
    for key, value in json.loads(text).get("Values", {}).items():
        os.environ.setdefault(key, str(value))


def _watchlist(symbols: list[str] | None) -> list[str]:
    return symbols or EnvConfig.watchlist_symbols()


def _log_request_count(calls_before) -> None:
    calls = request_logger.count_requests(REQUEST_LOG) - calls_before
    logging.info("HTTP requests this run: %d %s (log: %s)", sum(calls.values()), dict(calls), REQUEST_LOG)


def download_history(symbols: list[str] | None = None, years: float = HISTORY_YEARS, cache_dir: str | None = None) -> bool:
    """Download 1-minute candles for the last `years` years into the local candle cache. True if all symbols succeeded."""
    with acquire_download_locks(cache_dir or HISTORY_CACHE_DIR):
        symbols = _watchlist(symbols)
        calls_before = request_logger.count_requests(REQUEST_LOG)
        failed = LocalCandleHistory(cache_dir or HISTORY_CACHE_DIR).sync(symbols, years)
        logging.info("Done. %d ok, %d failed%s", len(symbols) - len(failed), len(failed), f": {failed}" if failed else "")
        _log_request_count(calls_before)
        return not failed


def download_option_chain_data(config: HistoryOptionDataConfig) -> bool:
    """Run HistoryOptionDataFetcher with the local pieces plugged in: real Fyers client, local candle cache."""
    directories = (config.output_dir, HISTORY_CACHE_DIR) if config.fetch_underlying else (config.output_dir,)
    with acquire_download_locks(*directories):
        fetcher = HistoryOptionDataFetcher(
            BrokerAuth().get_fyers_client(),
            underlying_candles=LocalCandleHistory(HISTORY_CACHE_DIR),
            symbol_resolver=_to_fyers_symbol,
            active_contracts=load_active_contracts,
        )
        calls_before = request_logger.count_requests(REQUEST_LOG)
        lot_sizes = LotSizeStore(LOT_SIZE_DIR)
        logging.info("Plan for this run (from the files saved so far):")
        show_greeks_report(config.symbols, config.from_month, config.to_month)
        for symbol in config.symbols:
            if not lot_sizes.ensure(_to_fyers_symbol(symbol)):
                logging.warning("Lot size of %s could not be saved; the viewer shows it without lot size", symbol)
        result = fetcher.get_option_chain_data(config)
        _log_request_count(calls_before)
        show_greeks_report(config.symbols, config.from_month, config.to_month)  # the status after this run
        return result.ok


def load_active_contracts(symbol: str, start: str, end: str) -> dict[str, dict[str, list[str]]]:
    if not symbol.startswith("NSE:"):
        raise ValueError(f"Active contract discovery is not supported for {symbol}")
    return FyersSymbolMaster().get_contracts(underlying_name(symbol), start, end)


def discover_availability_expiries(
    store: OptionDataStore, symbol: str, start: str, end: str, *, today: date | None = None,
    api_factory: Callable | None = None, active_contracts: Callable | None = None,
) -> dict:
    """Combine saved and live discovery without changing the saved download state."""
    today = today or date.today()
    first, last = trading_expiry_window(start, end)
    historical_end = min(last, (today - timedelta(days=1)).isoformat())
    saved = store.load_expiry_dates(symbol) or {}
    discovery = dict(saved)
    if first <= historical_end:
        ranges = [(max(first, begin), min(historical_end, finish))
                  for begin, finish in missing_expiry_ranges(saved or None, first, historical_end)]
        ranges = [(begin, finish) for begin, finish in ranges if begin <= finish]
        options = set(saved.get("options", []))
        futures = set(saved.get("futures", []))
        if ranges:
            client = (api_factory or (lambda: BrokerAuth().get_fyers_client()))()
            api = RateLimitedFyersClient(client, HistoryOptionDataConfig(symbols=(symbol,)))
            for begin, finish in ranges:
                for window_start, window_end in split_date_range(begin, finish, 365):
                    response = api.expiry_dates({"symbol": symbol, "range_from": window_start,
                                                 "range_to": window_end, "date_format": "1"})
                    if response.get("s") != "ok":
                        raise RuntimeError(f"Expiry discovery failed for {symbol} {window_start}..{window_end}: {response}")
                    expiries = response["data"]["expiry_dates"]
                    options.update(expiries.get("options", []))
                    futures.update(expiries.get("futures", []))
        discovery.update(
            options=sorted(options), futures=sorted(futures),
            **{"from": min(first, saved.get("from", first)), "to": max(historical_end, saved.get("to", historical_end))},
        )
    if last >= today.isoformat():
        active_start = max(first, today.isoformat())
        contracts = (active_contracts or load_active_contracts)(symbol, active_start, last)
        discovery.update(
            active_from=active_start, active_to=last, active_fetched_on=today.isoformat(),
            active_options=sorted(expiry for expiry, value in contracts.items()
                                  if active_start <= expiry <= last and value.get("options")),
            active_futures=sorted(expiry for expiry, value in contracts.items()
                                  if active_start <= expiry <= last and value.get("futures")),
        )
    return discovery


def build_option_data_config(args) -> HistoryOptionDataConfig:
    """From --config (a HistoryOptionDataConfig JSON) when given, otherwise from the command-line options."""
    if args.config:
        values = json.loads(Path(args.config).read_text(encoding="utf-8"))
        values.setdefault("output_dir", str(OPTION_DATA_DIR))
        values.setdefault("symbols", _watchlist(None))
        return HistoryOptionDataConfig.from_dict(values)
    return HistoryOptionDataConfig(
        symbols=tuple(_watchlist(args.symbols)), years=args.years, output_dir=str(OPTION_DATA_DIR),
        latest_expiries=args.latest_expiries, from_month=args.from_month, to_month=args.to_month,
        expiry_batch_size=args.batch_size, parallel_calls=args.parallel_calls, fetch_underlying=not args.skip_underlying,
    )


def show_catalog(symbols: list[str] | None = None) -> None:
    """Print what is already downloaded per symbol and write it to results/catalog.json."""
    store = OptionDataStore(OPTION_DATA_DIR)
    report = {}
    for symbol in (_to_fyers_symbol(s) for s in _watchlist(symbols)):
        candles = catalog.candle_coverage(HISTORY_CACHE_DIR, symbol)
        dates = catalog.expiry_dates_coverage(store, symbol)
        contracts = catalog.contract_coverage(store, symbol)
        report[symbol] = {"candles": candles, "expiry_dates": dates, "contracts": contracts}
        logging.info("=== %s ===", symbol)
        logging.info(
            "  candles        : %s .. %s, %d days, %d months, %d rows",
            candles["first"], candles["last"], candles["days"], candles["months"], candles["rows"],
        )
        logging.info("  expiry dates   : %s .. %s, %d options, %d futures", dates["from"], dates["to"], dates["options"], dates["futures"])
        logging.info(
            "  contract data  : %d expiries listed, history complete %d / partial %d / missing %d; contracts ok %d, no data %d, of %d",
            contracts["expiries_listed"], contracts["history_complete"], contracts["history_partial"], contracts["history_missing"],
            contracts["contracts_ok"], contracts["contracts_no_data"], contracts["contracts_total"],
        )
    CATALOG_FILE.write_text(json.dumps(report, indent=1), encoding="utf-8")
    logging.info("Catalog written to %s", CATALOG_FILE)


def show_greeks_report(symbols: list[str] | None = None, from_month: str | None = None, to_month: str | None = None) -> None:
    """Print, per expiry month, what a download would do and write the per-expiry detail to results/greeks_report.csv.

    Always built from the saved files, so it cannot go stale. A month is downloaded when it has contracts without greeks or not
    downloaded yet and lies inside [from_month, to_month]; otherwise it is skipped.
    """
    store = OptionDataStore(OPTION_DATA_DIR)
    rows = []
    for symbol in (_to_fyers_symbol(s) for s in _watchlist(symbols)):
        rows.extend(catalog.greeks_coverage(store, symbol))
    report = pd.DataFrame(rows)
    if report.empty:
        logging.warning("No contract lists saved under %s", OPTION_DATA_DIR)
        return
    in_period = (report["month"] >= (from_month or "")) & (report["month"] <= (to_month or "9999-99"))
    todo = (report["without_greeks"] + report["not_downloaded"]) > 0
    report["action"] = "skip: outside period"
    report.loc[in_period & todo, "action"] = "download"
    report.loc[in_period & ~todo, "action"] = "skip: complete"
    active = in_period & (report["history_source"] == "history")
    report.loc[active, "action"] = "active History: historical Greeks unavailable"
    report.loc[active & (report["not_downloaded"] > 0), "action"] = "download active History: historical Greeks unavailable"
    report.to_csv(GREEKS_REPORT_FILE, index=False)
    counts = ["options", "with_greeks", "without_greeks", "no_data", "not_downloaded"]
    months = report.groupby(["symbol", "month", "action"], as_index=False)[counts].sum()
    for symbol, frame in months.groupby("symbol"):
        logging.info("=== %s: greeks by expiry month (contracts) ===", symbol)
        for row in frame.itertuples():
            logging.info(
                "  %s  with %5d  without %5d  not downloaded %5d  no data %5d  -> %s",
                row.month, row.with_greeks, row.without_greeks, row.not_downloaded, row.no_data, row.action,
            )
    logging.info("Greeks report written to %s", GREEKS_REPORT_FILE)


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
    _configure_results_paths()
    os.environ.pop("WEBSITE_SITE_NAME", None)  # guarantees the local code path (no blob upload)
    RESULTS_ROOT.mkdir(parents=True, exist_ok=True)
    os.environ["LOCAL_RESULTS_DIR"] = str(RESULTS_ROOT)
    request_logger.install(REQUEST_LOG)  # local runs only; the deployed app never imports this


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
    parser.add_argument("--years", type=float, default=HISTORY_YEARS, help="history/option-chain-data: how far back to go")
    parser.add_argument("--batch-size", type=int, default=None, help="option-chain-data: expiries per batch for contract candles; batches repeat until all are done")
    parser.add_argument("--latest-expiries", type=int, default=None, help="option-chain-data: contract candles for the latest N expiries only")
    parser.add_argument("--from-month", default=None, help="option-chain-data/greeks-report: only expiries from this month (YYYY-MM)")
    parser.add_argument("--to-month", default=None, help="option-chain-data/greeks-report: only expiries up to this month (YYYY-MM)")
    parser.add_argument("--parallel-calls", type=int, default=1, help="option-chain-data: contract candle calls made at once (the per-second and per-minute caps still apply)")
    parser.add_argument("--skip-underlying", action="store_true", help="option-chain-data: skip the underlying candles step")
    parser.add_argument("--config", default=None, help="option-chain-data: JSON file with a HistoryOptionDataConfig (replaces the options above)")
    parser.add_argument("--cache-dir", default=None, help="history: output folder, defaults to results/local_runner/history")
    args = parser.parse_args()

    _init_local_env()
    os.environ["TEST_MODE"] = "false" if args.prod else "true"

    if args.job == "history":
        return 0 if download_history(args.symbols, args.years, args.cache_dir) else 1
    if args.job == "status":
        show_catalog(args.symbols)
        return 0
    if args.job == "greeks-report":
        show_greeks_report(args.symbols, args.from_month, args.to_month)
        return 0
    if args.job == "option-chain-data":
        return 0 if download_option_chain_data(build_option_data_config(args)) else 1

    # Import after the environment is ready: app_settings reads it at import time.
    import function_app

    jobs = {
        "daily": ["daily_job"],
        "chain": ["option_chain_fetcher"],
        "all": ["daily_job", "option_chain_fetcher"],
        "backup": ["daily_market_backup"],
    }[args.job]

    for name in jobs:
        trigger = getattr(function_app, name, None)
        if trigger is None:
            logging.warning("%s is not registered with the current settings; skipping", name)
            continue
        logging.info("=== running %s ===", name)
        trigger._function.get_user_function()(None)  # the timer argument is unused by these jobs
    logging.info("Response data folder: %s", NORMAL_CACHE_DIR if args.prod else TEST_MODE_CACHE_DIR)
    return 0


if __name__ == "__main__":
    sys.exit(main())
