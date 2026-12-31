"""Background research run controls and read-only journal queries for the viewer."""

import json
import logging
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import date
from pathlib import Path
from threading import Event
from uuid import uuid4

from history_option_data.storage.download_queue import validate_request
from history_option_data.symbols import to_fyers_symbol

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


class ResearchRuns:
    def __init__(self, journal_path: Path):
        self.path = Path(journal_path)
        self._pool = ThreadPoolExecutor(max_workers=1, thread_name_prefix="research-runner")
        self._future: Future | None = None
        self._active_id: str | None = None
        self._stop = Event()
        self._closed = False

    @staticmethod
    def strategies() -> list[dict]:
        return [{"id": name, "version": factory.version,
                 "description": factory.description}
                for name, factory in STRATEGIES.items()]

    def _decorate(self, run: dict) -> dict:
        future = self._future if run["run_id"] == self._active_id else None
        active = future is not None and not future.done()
        error = future.exception() if future is not None and future.done() and not future.cancelled() else None
        return {**run, "worker_active": active, "pausing": active and self._stop.is_set(),
                "worker_error": str(error) if error is not None else None}

    def list(self) -> dict:
        runs = ResearchJournalReader(self.path).runs() if self.path.exists() else []
        return {"runs": [self._decorate(run) for run in runs], "journal": str(self.path.resolve()),
                "strategies": self.strategies(), "execution": "disabled"}

    def report(self, run_id: str, after: str = "0", limit: str = "100") -> dict:
        if not self.path.exists():
            raise ValueError("No research journal has been created yet")
        if any(not isinstance(value, str) or not value.isascii() or not value.isdecimal()
               for value in (after, limit)):
            raise ValueError("Invalid journal page")
        result = ResearchJournalReader(self.path).report(run_id, int(after), int(limit))
        return {**result, "run": self._decorate(result["run"]), "journal": str(self.path.resolve())}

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
        journal.open_run(run_id, profile, implementation.initial_state())
        self._launch(server_url, run_id, profile, journal)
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
        journal.open_run(run_id, profile, implementation.initial_state())
        self._launch(server_url, run_id, profile, journal)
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
            if run_id == self._active_id and self._future is not None and not self._future.done():
                self._stop.set()
            else:
                journal.pause(run_id)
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
        journal.open_run(run_id, profile, implementation.initial_state(), resume=True)
        self._launch(server_url, run_id, profile, journal)
        return self.report(run_id)

    def delete(self, run_id: str) -> dict:
        if not self.path.exists():
            raise ValueError("No research journal has been created yet")
        if run_id == self._active_id and self._future is not None and not self._future.done():
            raise ValueError("This run is active; pause it and wait for its worker to finish before deleting")
        ResearchJournal(self.path).delete_run(run_id)
        return {"deleted": run_id}

    def _launch(self, server_url: str, run_id: str, profile: dict, journal: ResearchJournal) -> None:
        self._stop = Event()
        self._active_id = run_id
        try:
            self._future = self._pool.submit(self._run, server_url, run_id, profile, journal, self._stop)
        except RuntimeError as error:
            journal.fail(run_id, journal.snapshot(run_id)["cursor"], error, None)
            raise

    @staticmethod
    def _run(server_url: str, run_id: str, profile: dict, journal: ResearchJournal, stop: Event) -> None:
        market = None
        try:
            if stop.is_set():
                journal.pause(run_id)
                return
            source = profile["source"]
            market = HttpHistoricalApi(server_url, source["symbol"], source["start"], source["end"],
                                       str(source["interval"]), kind=source["kind"],
                                       configuration=source.get("configuration"))
            if stop.is_set():
                journal.pause(run_id)
                return
            runner = ResearchRunner(run_id, ResearchRuns._implementation(profile), market, journal, market.source,
                                    execution=market if profile["execution"] == "simulated" else None)
            runner.run(wait=stop.wait, stop_requested=stop.is_set)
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
