"""Opstra-style strike selectors: ATM, ATM+n, OTM n, ITM n and strike by delta.

Pure logic, no I/O. A selector turns the strikes traded at a moment (and the spot, or a chain with deltas) into one strike.

Text form, case-insensitive; spaces around the sign are allowed:
  ATM, ATM+1, ATM-2   strikes above (+) or below (-) the ATM strike, the same for calls and puts
  OTM1, OTM+2         strikes away from ATM on the out-of-the-money side (calls above, puts below); a bare OTM is OTM1
  ITM1, ITM+2         strikes away from ATM on the in-the-money side (calls below, puts above); a bare ITM is ITM1
  OTM-1, ITM-1        a negative count moves to the other side, so OTM-1 is ITM1 and ITM-1 is OTM1
  DELTA=0.30          the strike whose absolute delta is closest to 0.30 (put deltas are matched by their absolute value)
"""
import re
from dataclasses import dataclass

import pandas as pd

ATM, OTM, ITM, DELTA = "ATM", "OTM", "ITM", "DELTA"
_MONEYNESS = re.compile(r"^(ATM|OTM|ITM)\s*(?:([+-]?)\s*(\d+))?$")
_DELTA = re.compile(r"^DELTA\s*=?\s*([0-9]*\.?[0-9]+)$")


@dataclass(frozen=True)
class StrikeSelector:
    kind: str
    steps: int = 0
    delta: float | None = None

    @classmethod
    def parse(cls, text: str) -> "StrikeSelector":
        cleaned = text.strip().upper()
        if match := _MONEYNESS.match(cleaned):
            kind, sign, count = match.groups()
            default = 0 if kind == ATM else 1
            return cls(kind, int(f"{sign}{count}") if count is not None else default)
        if match := _DELTA.match(cleaned):
            delta = float(match.group(1))
            if not 0 < delta <= 1:
                raise ValueError(f"delta must be above 0 and at most 1, got {delta}")
            return cls(DELTA, delta=delta)
        raise ValueError(f"unknown strike selector {text!r}; use ATM, ATM+1, OTM2, ITM1 or DELTA=0.30")

    @property
    def needs_delta(self) -> bool:
        return self.kind == DELTA

    def pick(self, option_type: str, strikes: list[int], spot: float) -> int:
        """The strike `steps` places from the ATM one in `strikes` (the strikes traded for that option type)."""
        if not strikes:
            raise ValueError("no traded strikes to select from")
        ordered = sorted(strikes)
        atm = ordered.index(nearest_strike(ordered, spot))
        index = atm + self._direction(option_type) * self.steps
        if not 0 <= index < len(ordered):
            raise ValueError(f"{self} is beyond the traded strikes {ordered[0]} to {ordered[-1]}")
        return ordered[index]

    def pick_by_delta(self, option_type: str, chain: pd.DataFrame) -> int:
        """The strike in an `option_chain` frame whose absolute delta is closest to the target."""
        column = f"{option_type.lower()}_delta"
        usable = chain.dropna(subset=[column])
        if usable.empty:
            raise ValueError("no delta available at that time; the candles may predate the greeks download")
        distance = (usable[column].abs() - self.delta).abs()
        return int(usable.loc[distance.idxmin(), "strike"])

    def _direction(self, option_type: str) -> int:
        if self.kind == ATM:
            return 1
        call_side = 1 if option_type == "CE" else -1
        return call_side if self.kind == OTM else -call_side

    def __str__(self) -> str:
        return f"DELTA={self.delta}" if self.needs_delta else f"{self.kind}{self.steps:+d}"


def nearest_strike(strikes: list[int], spot: float) -> int:
    """The ATM strike: the one closest to `spot`, the lower one when the spot is exactly between two."""
    return min(strikes, key=lambda strike: (abs(strike - spot), strike))


@dataclass(frozen=True)
class Leg:
    """One option position. `quantity` is signed: positive buys, negative sells (lots times lot size).

    `strike` is a fixed strike, or a `StrikeSelector` (or its text, such as "ATM+1" or "DELTA=0.30") that is
    resolved when the strategy is entered.
    """
    strike: int | str | StrikeSelector
    option_type: str
    quantity: int

    def __post_init__(self):
        if self.option_type not in ("CE", "PE"):
            raise ValueError(f"option_type must be CE or PE, got {self.option_type!r}")
        if isinstance(self.strike, str):
            object.__setattr__(self, "strike", StrikeSelector.parse(self.strike))
