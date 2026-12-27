"""Validation of the option legs sent by the strategy form."""
from typing import Any

from history_option_data.storage.strike_selector import Leg, StrikeSelector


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
    return selector
