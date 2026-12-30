"""Validated, immutable values crossing the research runner's API boundary."""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Literal


def json_object(value: dict) -> str:
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON object")
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def parse_object(value: str) -> dict:
    result = json.loads(value)
    if not isinstance(result, dict):
        raise ValueError("Expected a JSON object")
    json_object(result)
    return result


@dataclass(frozen=True)
class MarketEvent:
    sequence: int
    event_id: str
    as_of: datetime
    kind: str
    data_json: str

    def __post_init__(self) -> None:
        if type(self.sequence) is not int or self.sequence < 1:
            raise ValueError("Event sequence must be a positive integer")
        if not isinstance(self.event_id, str) or not self.event_id.strip():
            raise ValueError("Event ID is required")
        if not isinstance(self.as_of, datetime) or self.as_of.utcoffset() is None:
            raise ValueError("Event timestamp must include a time zone")
        if self.kind not in ("candle", "execution", "timer"):
            raise ValueError("Unsupported event kind")
        object.__setattr__(self, "data_json", json_object(parse_object(self.data_json)))

    @property
    def data(self) -> dict:
        return parse_object(self.data_json)

    def to_dict(self) -> dict:
        return {"sequence": self.sequence, "event_id": self.event_id, "as_of": self.as_of.isoformat(),
                "kind": self.kind, "data": self.data}

    @classmethod
    def from_dict(cls, value: dict) -> "MarketEvent":
        return cls(value["sequence"], value["event_id"], datetime.fromisoformat(value["as_of"]),
                   value["kind"], json_object(value["data"]))


@dataclass(frozen=True)
class MarketPoll:
    status: Literal["pending", "event", "complete"]
    source_id: str
    event: MarketEvent | None = None

    def __post_init__(self) -> None:
        if self.status not in ("pending", "event", "complete"):
            raise ValueError("Invalid market API status")
        if (self.status == "event") != (self.event is not None):
            raise ValueError("Only an event response may contain an event")
        if self.status != "pending" and (not isinstance(self.source_id, str) or not self.source_id):
            raise ValueError("Completed market API responses require a source fingerprint")


@dataclass(frozen=True)
class Decision:
    action: Literal["observe", "skip"]
    reason: str
    state_json: str
    details_json: str = "{}"

    def __post_init__(self) -> None:
        if self.action not in ("observe", "skip"):
            raise ValueError("Trading is disabled; only observe or skip decisions are allowed")
        if not isinstance(self.reason, str) or not self.reason.strip():
            raise ValueError("Decision reason is required")
        object.__setattr__(self, "state_json", json_object(parse_object(self.state_json)))
        object.__setattr__(self, "details_json", json_object(parse_object(self.details_json)))

    def to_dict(self) -> dict:
        return {"action": self.action, "reason": self.reason, "state": parse_object(self.state_json),
                "details": parse_object(self.details_json), "trade_eligible": False}
