"""One research event flow; strategies receive neither data APIs nor order APIs."""

import logging
from collections.abc import Callable
from math import isfinite
from time import sleep

from .contracts import ExecutionApi, MarketApi, Strategy
from .journal import ResearchJournal, RunConflictError
from .models import Decision, json_object, parse_object

logger = logging.getLogger(__name__)


class ResearchRunner:
    def __init__(self, run_id: str, strategy: Strategy, market: MarketApi, journal: ResearchJournal,
                 source: dict, *, resume: bool = False, execution: ExecutionApi | None = None):
        if not strategy.name or not strategy.version:
            raise ValueError("Strategy name and version are required")
        self.run_id, self.strategy, self.market, self.journal = run_id, strategy, market, journal
        self.execution = execution
        self._profile = json_object(self.profile_for(strategy, source))
        journal.open_run(run_id, self.profile, strategy.initial_state(), resume)

    @staticmethod
    def profile_for(strategy: Strategy, source: dict) -> dict:
        return {"schema": 1, "strategy": strategy.name, "version": strategy.version,
                "configuration": strategy.configuration(), "source": source,
                "execution": getattr(strategy, "execution", "disabled")}

    @property
    def profile(self) -> dict:
        return parse_object(self._profile)

    def step(self) -> str:
        checkpoint = self.journal.snapshot(self.run_id)
        if checkpoint["state"] != "running":
            return checkpoint["state"]
        event = None
        try:
            current_profile = self.profile_for(self.strategy, self.profile["source"])
            if json_object(current_profile) != self._profile:
                raise ValueError("Strategy configuration changed during the run")
            response = self.market.next_event(checkpoint["cursor"])
            if response.status == "pending":
                return "pending"
            if response.status == "complete":
                self.journal.complete(self.run_id, checkpoint["cursor"], response.source_id)
                return "complete"
            event = response.event
            if event is None:
                raise ValueError("Market API did not return an event")
            if event.sequence != checkpoint["cursor"] + 1:
                raise ValueError("Market API skipped or repeated an event sequence")
            if checkpoint["source_id"] not in (None, response.source_id):
                raise ValueError("Market data changed since this run started; use a new run ID")
            if self.execution is not None:
                event = self.execution.prepare(self.run_id, event)
            decision = self.strategy.on_event(event, checkpoint["strategy_state"])
            if not isinstance(decision, Decision):
                raise ValueError("Strategy must return a research Decision")
            self.journal.commit(self.run_id, checkpoint["cursor"], response.source_id, event, decision)
            return "running"
        except RunConflictError:
            raise
        except Exception as error:
            logger.exception("Research run %s failed at cursor %s", self.run_id, checkpoint["cursor"])
            try:
                self.journal.fail(self.run_id, checkpoint["cursor"], error, event)
            except Exception:
                logger.exception("Could not persist the research run failure")
            raise

    def run(self, *, pending_wait: float = 0.1, event_wait: float = 0,
            wait: Callable[[float], object] = sleep,
            stop_requested: Callable[[], bool] | None = None) -> dict:
        if (not isfinite(pending_wait) or pending_wait <= 0
                or not isfinite(event_wait) or event_wait < 0):
            raise ValueError("Pending wait must be positive and event wait must be non-negative")
        try:
            while True:
                if stop_requested is not None and stop_requested():
                    self.journal.pause(self.run_id)
                    return self.journal.snapshot(self.run_id)
                status = self.step()
                if status not in ("running", "pending"):
                    return self.journal.snapshot(self.run_id)
                delay = pending_wait if status == "pending" else event_wait
                if delay:
                    wait(delay)
        except KeyboardInterrupt:
            self.journal.pause(self.run_id)
            raise
