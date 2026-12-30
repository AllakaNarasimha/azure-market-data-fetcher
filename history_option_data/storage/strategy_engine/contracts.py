"""Small interfaces injected into the shared research runner."""

from typing import Protocol

from .models import Decision, MarketEvent, MarketPoll


class MarketApi(Protocol):
    def next_event(self, after: int) -> MarketPoll: ...


class ExecutionApi(Protocol):
    def prepare(self, run_id: str, event: MarketEvent) -> MarketEvent: ...


class Strategy(Protocol):
    name: str
    version: str

    def configuration(self) -> dict: ...

    def initial_state(self) -> dict: ...

    def on_event(self, event: MarketEvent, state: dict) -> Decision: ...
