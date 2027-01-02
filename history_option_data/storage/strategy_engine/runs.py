"""Background research run controls and read-only journal queries for the viewer."""

import json
import logging
import os
import socket
import sys
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from threading import Event, Thread
from uuid import uuid4

from history_option_data.storage.download_queue import validate_request
from history_option_data.symbols import to_fyers_symbol
from schedulers.market_calendar import MarketCalendar

from .journal import ResearchJournal, ResearchJournalReader
from .market_api import HttpHistoricalApi
from .models import json_object
from .runner import ResearchRunner
from .strategies import CandleAuditStrategy
from .definitions import validate_definition
from .option_strategy import OptionBuilderStrategy
from .regime_strategy import MarkdownRegimeStrategy

logger = logging.getLogger(__name__)
STRATEGIES = {factory.name: factory for factory in (CandleAuditStrategy, MarkdownRegimeStrategy)}


def _owner_gone(owner: dict) -> bool:
    if (owner["host"] != socket.gethostname() or not isinstance(owner["pid"], int)
            or owner["pid"] <= 0 or owner["pid"] == os.getpid()):
        return False
    pid = owner["pid"]
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.GetExitCodeProcess.argtypes = (wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD))
        kernel.GetExitCodeProcess.restype = wintypes.BOOL
        kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
        handle = kernel.OpenProcess(0x1000, False, pid)
        if not handle:
            return ctypes.get_last_error() == 87
        try:
            exit_code = wintypes.DWORD()
            return bool(kernel.GetExitCodeProcess(handle, ctypes.byref(exit_code)) and exit_code.value != 259)
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    return False


class ResearchRuns:
    def __init__(self, journal_path: Path, *, underlying: Path | None = None, store_root: Path | None = None):
        self.path = Path(journal_path)
        self._underlying = underlying
        self._store_root = store_root
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="research-runner")
        self._future: Future | None = None
        self._active_id: str | None = None
        self._stop = Event()
        self._closed = False
        self._owned: tuple[str, str] | None = None

    @staticmethod
    def strategies() -> list[dict]:
        return [{"id": name, "version": factory.version,
                 "description": factory.description}
                for name, factory in STRATEGIES.items()]

    def _decorate(self, run: dict, owners: dict[str, dict]) -> dict:
        future = self._future if run["run_id"] == self._active_id else None
        local_active = future is not None and not future.done()
        error = future.exception() if future is not None and future.done() and not future.cancelled() else None
        owner = owners.get(run["run_id"])
        if owner and _owner_gone(owner):
            owner = None
        details = None
        if owner:
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(owner["last_seen"])).total_seconds()
            details = {"pid": owner["pid"], "host": owner["host"], "last_seen": owner["last_seen"],
                       "unresponsive": age > 10, "local": self._owned == (run["run_id"], owner["token"])}
        active = local_active or owner is not None
        progress = None
        source = run["profile"].get("source", {})
        if source.get("kind") == "historical_options":
            first, last = date.fromisoformat(source["start"]), date.fromisoformat(source["end"])
            days = [first + timedelta(days=offset) for offset in range((last - first).days + 1)]
            trading_days = [day.isoformat() for day in days if not MarketCalendar.is_holiday(day)]
            per_day = 375 // source["interval"]
            completed, partial = divmod(run["cursor"], per_day)
            progress = {"completed": completed, "total": len(trading_days),
                        "last_completed": trading_days[completed - 1] if 0 < completed <= len(trading_days) else None,
                        "partial": trading_days[completed] if partial and completed < len(trading_days) else None}
        return {**run, "date_progress": progress, "worker_active": active,
                "pausing": bool(active and (self._stop.is_set() if local_active else False)
                                or owner and owner["stop_requested"]),
                "worker_owner": details, "worker_error": str(error) if error is not None else None}

    def list(self) -> dict:
        reader = ResearchJournalReader(self.path)
        runs = reader.runs() if self.path.exists() else []
        owners = reader.owners() if self.path.exists() else {}
        known = {run["run_id"] for run in runs}
        if self.path.exists():
            runs.extend(run for run in reader.owned_runs() if run["run_id"] not in known)
        return {"runs": [self._decorate(run, owners) for run in runs], "journal": str(self.path.resolve()),
                "strategies": self.strategies(), "execution": "disabled"}

    def status(self, run_id: str) -> dict:
        if not self.path.exists():
            raise ValueError("No research journal has been created yet")
        reader = ResearchJournalReader(self.path)
        run = self._decorate(reader.snapshot(run_id), reader.owners())
        return {key: run[key] for key in ("run_id", "state", "cursor", "last_as_of", "error",
                                           "date_progress", "worker_active", "worker_error", "worker_owner", "pausing")}

    def report(self, run_id: str, after: str = "0", limit: str = "100", include_options: str = "1",
               trading_date: str = "", positions_cursor: str = "", trading_dates: str = "") -> dict:
        if not self.path.exists():
            raise ValueError("No research journal has been created yet")
        if any(not isinstance(value, str) or not value.isascii() or not value.isdecimal()
               for value in (after, limit)):
            raise ValueError("Invalid journal page")
        if include_options not in ("0", "1"):
            raise ValueError("Invalid option quote visibility")
        if not isinstance(positions_cursor, str) or (positions_cursor not in ("", "-1") and
                (not positions_cursor.isascii() or not positions_cursor.isdecimal())):
            raise ValueError("Invalid positions cursor")
        selected_dates = None
        if not isinstance(trading_dates, str):
            raise ValueError("Invalid journal trading dates")
        if trading_dates:
            try:
                selected_dates = json.loads(trading_dates)
            except (TypeError, json.JSONDecodeError) as error:
                raise ValueError("Invalid journal trading dates") from error
            if not isinstance(selected_dates, list):
                raise ValueError("Invalid journal trading dates")
        result = ResearchJournalReader(self.path).report(
            run_id, int(after), int(limit), include_options=include_options == "1", trading_date=trading_date,
            positions_cursor=int(positions_cursor) if positions_cursor else None, trading_dates=selected_dates)
        return {**result, "run": self._decorate(result["run"], ResearchJournalReader(self.path).owners()),
                "journal": str(self.path.resolve())}

    def series(self, run_id: str) -> dict:
        if not self.path.exists():
            raise ValueError("No research journal has been created yet")
        return {"run_id": run_id, "points": ResearchJournalReader(self.path).series(run_id)}

    def decision_table(self, run_id: str, offset: str = "0", limit: str = "100", *,
                       sort: str = "sequence", order: str = "asc", selected: str = "{}",
                       distinct: str = "") -> dict:
        if not self.path.exists():
            raise ValueError("No research journal has been created yet")
        if any(not isinstance(value, str) or not value.isascii() or not value.isdecimal()
               for value in (offset, limit)):
            raise ValueError("Invalid decision journal page")
        return ResearchJournalReader(self.path).decision_table(
            run_id, int(offset), int(limit), sort=sort, order=order, selected=json.loads(selected), distinct=distinct)

    def _check_idle(self) -> None:
        if self._closed:
            raise ValueError("The research runner is shutting down")
        if self._future is not None and not self._future.done():
            raise ValueError("Another research run is active; pause it and wait for its worker to finish")

    def start(self, server_url: str, strategy: str, symbol: str, start: str, end: str,
              interval: str = "5") -> dict:
        self._check_idle()
        if strategy not in STRATEGIES:
            raise ValueError("Choose an available research strategy")
        symbol, start, end = validate_request(symbol, start, end)
        if interval not in ("1", "5", "15", "30", "60"):
            raise ValueError("Interval must be 1, 5, 15, 30, or 60 minutes")
        if (date.fromisoformat(end) - date.fromisoformat(start)).days > 365:
            raise ValueError("Research runs are limited to 366 calendar days")
        implementation = STRATEGIES[strategy]()
        if strategy == MarkdownRegimeStrategy.name and (to_fyers_symbol(symbol) != "NSE:NIFTY50-INDEX" or interval != "5"):
            raise ValueError("Markdown strategy requires NIFTY and five-minute candles")
        source = {"kind": getattr(implementation, "market_kind", "historical_candles"), "symbol": to_fyers_symbol(symbol),
                  "start": start, "end": end, "interval": int(interval)}
        if strategy == MarkdownRegimeStrategy.name:
            source["configuration"] = implementation.configuration()
        profile = ResearchRunner.profile_for(implementation, source)
        run_id = f"research-{uuid4().hex}"
        journal = ResearchJournal(self.path)
        self._start_owned(server_url, run_id, profile, implementation.initial_state(), journal)
        return self.report(run_id)

    def start_builder(self, server_url: str, definition: dict, start: str, end: str) -> dict:
        self._check_idle()
        implementation = OptionBuilderStrategy(validate_definition(definition))
        config = implementation.configuration()
        symbol, start, end = validate_request(config["symbol"], start, end)
        if (date.fromisoformat(end) - date.fromisoformat(start)).days > 50:
            raise ValueError("Option backtests are limited to 51 calendar days")
        source = {"kind": "historical_options", "symbol": to_fyers_symbol(symbol),
                  "start": start, "end": end, "interval": config["interval"]}
        profile = ResearchRunner.profile_for(implementation, source)
        run_id = f"backtest-{uuid4().hex}"
        journal = ResearchJournal(self.path)
        self._start_owned(server_url, run_id, profile, implementation.initial_state(), journal)
        return self.report(run_id)

    @staticmethod
    def _implementation(profile: dict):
        if profile["strategy"] == OptionBuilderStrategy.name:
            if profile.get("version") != OptionBuilderStrategy.version:
                raise ValueError(f"Saved options strategy version {profile.get('version')!r} is incompatible; "
                                 "start a new run")
            return OptionBuilderStrategy(profile["configuration"])
        if profile["strategy"] == MarkdownRegimeStrategy.name:
            return MarkdownRegimeStrategy(profile["configuration"])
        factory = STRATEGIES.get(profile["strategy"])
        if factory is None:
            raise ValueError("This saved strategy is not available in the current runner")
        return factory()

    def control(self, server_url: str, run_id: str, action: str) -> dict:
        if action not in ("pause", "resume"):
            raise ValueError("Research run action must be pause or resume")
        if not self.path.exists():
            raise ValueError("No research journal has been created yet")
        journal = ResearchJournal(self.path)
        snapshot = journal.snapshot(run_id)
        if action == "pause":
            if not journal.request_owner_stop(run_id, _owner_gone):
                raise ValueError("This run has no reachable tracked owner; a safe stop cannot be requested")
            if run_id == self._active_id and self._future is not None and not self._future.done():
                self._stop.set()
            return self.report(run_id)
        self._check_idle()
        if snapshot["state"] == "complete":
            raise ValueError("Completed runs cannot be resumed; start a new run")
        profile = snapshot["profile"]
        implementation = self._implementation(profile)
        if json_object(ResearchRunner.profile_for(implementation, profile["source"])) != json_object(profile):
            raise ValueError("Saved strategy configuration changed; start a new run")
        if profile["source"].get("kind") not in ("historical_candles", "historical_options", "historical_regime"):
            raise ValueError("Only historical runs are supported")
        self._start_owned(server_url, run_id, profile, implementation.initial_state(), journal, resume=True)
        return self.report(run_id)

    def delete(self, run_id: str) -> dict:
        if not self.path.exists():
            raise ValueError("No research journal has been created yet")
        journal = ResearchJournal(self.path)
        token = uuid4().hex
        journal.claim_owner(run_id, token, os.getpid(), socket.gethostname(), _owner_gone)
        try:
            journal.delete_run(run_id)
        finally:
            journal.release_owner(run_id, token)
        return {"deleted": run_id}

    def _start_owned(self, server_url: str, run_id: str, profile: dict, initial_state: dict,
                     journal: ResearchJournal, *, resume: bool = False) -> None:
        token = uuid4().hex
        journal.claim_owner(run_id, token, os.getpid(), socket.gethostname(), _owner_gone)
        try:
            journal.open_run(run_id, profile, initial_state, resume=resume)
            self._owned = (run_id, token)
            self._launch(server_url, run_id, profile, journal)
        except BaseException:
            journal.release_owner(run_id, token)
            self._owned = None
            raise

    def _launch(self, server_url: str, run_id: str, profile: dict, journal: ResearchJournal) -> None:
        self._stop = Event()
        self._active_id = run_id
        try:
            assert self._owned is not None
            self._future = self._pool.submit(self._run_owned, server_url, run_id, profile, journal,
                                             self._stop, self._owned[1])
        except RuntimeError as error:
            journal.fail(run_id, journal.snapshot(run_id)["cursor"], error, None)
            raise

    def _run_owned(self, server_url: str, run_id: str, profile: dict, journal: ResearchJournal,
                   stop: Event, token: str) -> None:
        finished = Event()

        def watch_requests() -> None:
            while not finished.wait(1):
                try:
                    if journal.heartbeat_owner(run_id, token):
                        stop.set()
                except Exception:
                    logger.exception("Could not check ownership of research run %s", run_id)
                    stop.set()
                    return

        monitor = Thread(target=watch_requests, name="research-owner", daemon=True)
        try:
            monitor.start()
            with journal.owner_stop_reader(run_id, token) as read_stop:
                self._run(server_url, run_id, profile, journal, stop, read_stop)
        finally:
            finished.set()
            if monitor.ident is not None:
                monitor.join()
            journal.release_owner(run_id, token)
            if self._owned == (run_id, token):
                self._owned = None

    def _run(self, server_url: str, run_id: str, profile: dict, journal: ResearchJournal,
             stop: Event, read_stop: Callable[[], bool]) -> None:
        market = None

        def stop_requested() -> bool:
            if not stop.is_set() and read_stop():
                stop.set()
            return stop.is_set()

        try:
            if stop_requested():
                journal.pause(run_id)
                return
            source = profile["source"]
            if source["kind"] == "historical_options":
                from .option_batches import LocalOptionApi, SOURCE_PREFIX

                if self._underlying is None or self._store_root is None:
                    raise ValueError("Underlying data directory and option store must be configured")
                source_id = (journal.snapshot(run_id)["source_id"]
                             or ResearchJournalReader(self.path).pending_execution_source(run_id))
                market = LocalOptionApi(self._underlying, self._store_root, source, journal,
                                        legacy=source_id is not None and not source_id.startswith(SOURCE_PREFIX))
            else:
                market = HttpHistoricalApi(server_url, source["symbol"], source["start"], source["end"],
                                           str(source["interval"]), kind=source["kind"],
                                           configuration=source.get("configuration"))
            if stop_requested():
                journal.pause(run_id)
                return
            runner = ResearchRunner(run_id, ResearchRuns._implementation(profile), market, journal, market.source,
                                    execution=market if profile["execution"] == "simulated" else None)
            runner.run(wait=stop.wait, stop_requested=stop_requested)
        except Exception as error:
            if stop.is_set():
                logger.warning("Research run %s interrupted during shutdown/pause: %s", run_id, error)
                journal.pause(run_id)
            else:
                logger.exception("Managed research run %s failed", run_id)
                journal.fail(run_id, journal.snapshot(run_id)["cursor"], error, None)
        finally:
            if market is not None:
                try:
                    market.close()
                except Exception:
                    logger.exception("Failed to close market API stream for research run %s", run_id)

    def close(self) -> None:
        self._closed = True
        self._stop.set()
        self._pool.shutdown(wait=True, cancel_futures=True)
        if self._owned is not None:
            run_id, token = self._owned
            ResearchJournal(self.path).release_owner(run_id, token)
            self._owned = None
