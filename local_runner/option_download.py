"""Connect the viewer's queue to the existing local Fyers downloader."""
import logging
import threading
import time
from concurrent.futures import Executor
from datetime import datetime
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from brokers.broker_data_manager import FyersDataManager
from brokers.fyers_rate_limit import SharedFyersClient, cancellation_check, load_settings
from history_option_data import HistoryOptionDataConfig, HistoryOptionDataFetcher
from history_option_data.symbols import is_history_only_symbol
from utils.download_config import load_download_settings

log = logging.getLogger(__name__)
INDIA_TIME = ZoneInfo("Asia/Kolkata")
_environment_lock = threading.Lock()


def _broker_call_date() -> str:
    return datetime.now(INDIA_TIME).date().isoformat()


def run_download(job: dict, store: Path, underlying: Path, check: Callable, report: Callable,
                 *, contract_executor: Executor | None = None) -> None:
    from local_runner import run_local
    from history_option_data.storage.catalog import underlying_timestamps
    from history_option_data.storage.lot_size import index_spot_to_underlying

    check()
    if "retry_targets" in job and not job["retry_targets"]:
        return
    with _environment_lock:
        run_local._init_local_env(change_directory=False)
    check()
    if is_history_only_symbol(job["symbol"]):
        symbol = index_spot_to_underlying(job["symbol"])
        report("Index candles", job.get("calls", 0))
        source = run_local.LocalCandleHistory(underlying, check, managers={"fyers": FyersDataManager()})
        failed = source.sync_range((symbol,), job["start"], job["end"])
        check()
        if failed:
            raise RuntimeError(f"Index candle download failed for {', '.join(failed)}; see the log")
        return
    with cancellation_check(check):
        client = run_local.BrokerAuth().get_fyers_client()
    phase = "Starting"
    calls = job.get("calls", 0)
    guard = threading.Lock()
    contract_expiries: dict[str, str] = {}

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

    def set_retry_details(symbol: str, entries: list[dict]) -> None:
        check()
        if entries:
            with guard:
                for entry in entries:
                    previous = contract_expiries.setdefault(entry["contract"], entry["expiry"])
                    if previous != entry["expiry"]:
                        # Fyers can list one contract under two expiries; its events stay with the first.
                        log.warning("Contract %s is listed under expiries %s and %s; keeping %s",
                                    entry["contract"], previous, entry["expiry"], previous)
                report(phase, calls, {"retry_details": entries})

    def set_save_check(symbol: str, expiry: str, contract: str, status: str, reason: str) -> None:
        with guard:
            report(phase, calls, {"contract_save_check": {
                "expiry": expiry, "contract": contract, "status": status, "reason": reason,
            }})

    def record_attempt(event: dict | None = None) -> int | None:
        nonlocal calls
        with guard:
            check()
            progress = {"contract_event_start": event} if event is not None else None
            event_id = report(phase, calls + 1, progress, _broker_call_date())
            calls += 1
            return event_id

    class CheckedClient:
        def _call(self, name, data):
            check()
            contract = data.get("symbol") if name in ("history", "fno_historical_data") else None
            event_id = None

            def before_call():
                nonlocal event_id
                expiry = ""
                if contract:
                    with guard:
                        expiry = contract_expiries.get(contract)
                    if expiry is None:
                        raise RuntimeError(f"No expiry recorded for contract {contract}")
                event = {"expiry": expiry, "contract": contract or "", "api": name,
                         "event_time": datetime.now(INDIA_TIME).isoformat(timespec="seconds"),
                         "range_from": str(data.get("range_from", "")),
                         "range_to": str(data.get("range_to", ""))}
                event_id = record_attempt(event)
                if event_id is None:
                    raise RuntimeError("Broker attempt was not recorded")

            def finish(status, code="", reason=""):
                if event_id is not None:
                    with guard:
                        report(phase, calls, {"contract_event_finish": {
                            "id": event_id, "status": status, "code": code, "reason": reason,
                        }})

            with cancellation_check(check):
                try:
                    if isinstance(client, SharedFyersClient):
                        response = client.call_with_callback(name, data, before_call)
                    else:
                        before_call()
                        response = getattr(client, name)(data)
                    status = response.get("s")
                except Exception as error:
                    finish("failed", reason=type(error).__name__)
                    raise
                finish("success" if status == "ok" and (name not in ("history", "fno_historical_data")
                                                         or response.get("candles")) else
                       "no data" if status in ("no_data", "ok") else "failed",
                       str(response.get("code", "")), str(response.get("message", ""))[:256])
                return response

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
    underlying_symbol = index_spot_to_underlying(symbol)
    settings = {**load_download_settings(), **load_settings()}
    settings["parallel_calls"] = settings.pop("max_in_flight")
    config = HistoryOptionDataConfig.from_dict({
        **settings, "symbols": [underlying_symbol], "output_dir": str(store),
        "trading_from": job["start"], "trading_to": job["end"],
        "latest_expiries": None, "from_month": None, "to_month": None,
        "retry_missing_greeks": bool(job.get("retry_missing_greeks", settings["retry_missing_greeks"])),
        "force_retry_missing_greeks": bool(job.get("force_retry_missing_greeks", settings["force_retry_missing_greeks"])),
    })
    fetcher = HistoryOptionDataFetcher(
        CheckedClient(), underlying_candles=run_local.LocalCandleHistory(underlying, check),
        symbol_resolver=run_local._to_fyers_symbol, sleep=sleep, on_step=set_phase,
        active_contracts=active_contracts, on_expiry_progress=set_expiry_progress, on_expiry_plan=set_expiry_plan,
        contract_executor=contract_executor, check=check,
        on_retry=set_retry_details, on_save_check=set_save_check,
        reference=lambda symbol, first, last: underlying_timestamps(underlying, symbol, first, last),
    )
    if "retry_targets" in job:
        targets: dict[str, set[str]] = {}
        for expiry, contract in job["retry_targets"]:
            targets.setdefault(expiry, set()).add(contract)
        result = fetcher.get_option_chain_data(config, retry_targets=targets)
    else:
        result = fetcher.get_option_chain_data(config)
    check()
    if not result.ok:
        raise RuntimeError(f"Download stages failed: {result.summary()}")
