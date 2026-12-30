"""Validation of the strategy form: the trading window and the option legs."""
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any

from history_option_data.storage.strike_selector import Leg, StrikeSelector

TIME_FORMAT = "%Y-%m-%d %H:%M"


@dataclass(frozen=True)
class StrategyWindow:
    """The expiry and the entry and end moments of one trading day."""

    expiry: str
    expiry_day: date
    entry: datetime
    end: datetime

    @classmethod
    def parse(cls, expiry: Any, day: Any, entry_time: Any, end_time: Any) -> "StrategyWindow":
        try:
            expiry_day = date.fromisoformat(expiry)
            entry = datetime.strptime(f"{day} {entry_time}", TIME_FORMAT)
            end = datetime.strptime(f"{day} {end_time}", TIME_FORMAT)
        except (TypeError, ValueError):
            raise ValueError("Enter valid dates and times") from None
        if (expiry_day.isoformat() != expiry or entry.strftime(TIME_FORMAT) != f"{day} {entry_time}"
                or end.strftime(TIME_FORMAT) != f"{day} {end_time}"):
            raise ValueError("Dates must use YYYY-MM-DD and times must use HH:MM")
        return cls(expiry, expiry_day, entry, end)

    def check_order(self) -> None:
        if self.entry.date() > self.expiry_day or self.end < self.entry:
            raise ValueError("The trading day must not be after expiry and end time must follow entry")


def check_entry_price(entry_price: Any) -> None:
    if entry_price not in ("open", "close"):
        raise ValueError("Entry price must be open or close")


def parse_legs(legs: Any) -> tuple[list[Leg], list[Any]]:
    """The strategy legs and, per leg, the optional entry/exit conditions the form attached to it."""
    if not isinstance(legs, list) or not legs:
        raise ValueError("Add at least one option leg")
    positions = []
    conditions = []
    for leg in legs:
        if not isinstance(leg, dict):
            raise ValueError("Each leg must be an object")
        strike, option_type, side, quantity = (leg.get(key) for key in ("strike", "option_type", "side", "quantity"))
        resolved_strike = _parse_strike(strike)
        if side not in ("buy", "sell") or not isinstance(quantity, int) or isinstance(quantity, bool) or quantity <= 0:
            raise ValueError("Choose buy or sell and enter a positive whole-number quantity")
        positions.append(Leg(resolved_strike, option_type, quantity if side == "buy" else -quantity))
        conditions.append(leg.get("conditions"))
    return positions, conditions


def _parse_strike(strike: Any):
    if not isinstance(strike, str) or not strike.strip():
        raise ValueError("Enter a strike or ATM/OTM/ITM selector")
    strike = strike.strip()
    if strike.isascii() and strike.isdecimal():
        if int(strike) <= 0:
            raise ValueError("Strike must be positive")
        return int(strike)
    selector = StrikeSelector.parse(strike)
    if selector.needs_delta:
        raise ValueError("Delta-based strike selection is not supported in the strategy runner")
    if selector.needs_premium:
        raise ValueError("Premium-based strike selection is not supported in the strategy runner")
    return selector
