"""Connect the viewer's queue to the existing local Fyers downloader."""
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from brokers.fyers_rate_limit import SharedFyersClient, cancellation_check, load_settings
from history_option_data import HistoryOptionDataConfig, HistoryOptionDataFetcher

INDIA_TIME = ZoneInfo("Asia/Kolkata")


def _broker_call_date() -> str:
    return datetime.now(INDIA_TIME).date().isoformat()


def run_download(job: dict, store: Path, underlying: Path, check: Callable, report: Callable) -> None:
    from local_runner import run_local
    from history_option_data.storage.lot_size import underlying_name

    check()
    run_local._init_local_env(change_directory=False)
    check()
    with cancellation_check(check):
        client = run_local.BrokerAuth().get_fyers_client()
    phase = "Starting"
    calls = job.get("calls", 0)
    guard = threading.Lock()

    def set_phase(value: str) -> None:
        nonlocal phase
        check()
        with guard:
            phase = value
            report(phase, calls)

    def set_expiry_progress(symbol: str, expiry: str, processed: int, total: int, failed: int) -> None:
        check()
        with guard:
            report(phase, calls, {"expiry": expiry, "processed": processed, "total": total, "failed": failed})

    def set_expiry_plan(symbol: str, expiries: list[dict]) -> None:
        check()
        with guard:
            report(phase, calls, {"expiries": expiries})

    def record_attempt() -> None:
        nonlocal calls
        with guard:
            check()
            report(phase, calls + 1, None, _broker_call_date())
            calls += 1

    class CheckedClient:
        def _call(self, name, data):
            check()
            with cancellation_check(check):
                if isinstance(client, SharedFyersClient):
                    return client.call_with_callback(name, data, record_attempt)
                method = getattr(client, name)
                record_attempt()
                return method(data)

        def expiry_dates(self, data):
            return self._call("expiry_dates", data)

        def history_underlying_symbols(self, data):
            return self._call("history_underlying_symbols", data)

        def fno_historical_data(self, data):
            return self._call("fno_historical_data", data)

        def history(self, data):
            return self._call("history", data)

    def active_contracts(symbol: str, start: str, end: str) -> dict[str, dict[str, list[str]]]:
        check()
        contracts = run_local.load_active_contracts(symbol, start, end)
        check()
        return contracts

    def sleep(seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while True:
            check()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(remaining, 0.25))

    symbol = job["symbol"]
    underlying_symbol = underlying_name(symbol) if symbol.endswith("-INDEX") else symbol
    config = HistoryOptionDataConfig(
        symbols=(underlying_symbol,), output_dir=str(store), trading_from=job["start"], trading_to=job["end"],
        retry_missing_greeks=bool(job.get("retry_missing_greeks", False)),
        force_retry_missing_greeks=bool(job.get("force_retry_missing_greeks", False)),
        **load_settings(),
    )
    fetcher = HistoryOptionDataFetcher(
        CheckedClient(), underlying_candles=run_local.LocalCandleHistory(underlying, check),
        symbol_resolver=run_local._to_fyers_symbol, sleep=sleep, on_step=set_phase,
        active_contracts=active_contracts, on_expiry_progress=set_expiry_progress, on_expiry_plan=set_expiry_plan,
    )
    result = fetcher.get_option_chain_data(config)
    check()
    if not result.ok:
        raise RuntimeError(f"Download stages failed: {result.summary()}")
