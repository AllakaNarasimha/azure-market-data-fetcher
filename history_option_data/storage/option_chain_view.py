"""A ready-to-render option chain table, laid out like Opstra's: calls on the left, strike in the middle, puts on the right.

`OptionChainView.build` returns plain dicts, lists, numbers, strings and None only, so a UI backend can send it as JSON
and a table component can render `columns` and `rows` directly:

    columns   left to right: call columns (outermost first), strike, put columns (innermost first), each with key, label, side, format
    rows      one per strike, keyed by the column keys, plus is_atm, call_itm, put_itm, ce_oi_bar / pe_oi_bar (0 to 100)
              and ce_stale / pe_stale (true when that contract had no candle at this minute, so its values are its last known ones)
    summary   spot-wide totals: call and put OI, PCR, max pain
    expiries  the expiries that can be selected at that moment
    navigation  first, previous, next and last minute of the day, for stepping minute by minute
    units     volume and OI are quantities (contracts x lot size); volume is the sum since the day's open

Stepping through one day reads the parquet files once; the reader keeps the last few days in memory.

Changes (LTP Chng, OI Chng) are measured against the last candle of the previous trading day.
"""
from datetime import datetime

import pandas as pd

from history_option_data.storage.duckdb_reader import OptionDataReader
from history_option_data.storage.strike_selector import nearest_strike

DEFAULT_STRIKES_EACH_SIDE = 10
_LEADING_FIELDS = (("oi", "OI", "int"), ("oi_change", "OI Chng", "int"), ("volume", "Volume", "int"), ("iv", "IV", "percent"))
_GREEK_FIELDS = (("delta", "Delta", "decimal"), ("gamma", "Gamma", "decimal"), ("theta", "Theta", "decimal"), ("vega", "Vega", "decimal"))
_PRICE_FIELDS = (("ltp_change", "LTP Chng", "price"), ("ltp", "LTP", "price"))
_INTEGER_FIELDS = {"oi", "oi_change", "volume"}
_QUANTITY_UNIT = "quantity (contracts x lot size)"


class OptionChainView:
    def __init__(self, reader: OptionDataReader):
        self._reader = reader

    def build(
        self, symbol: str, at: datetime | str, expiry: str | None = None,
        strikes_each_side: int | None = DEFAULT_STRIKES_EACH_SIDE, include_greeks: bool = False,
    ) -> dict:
        """The chain of `expiry` at the last minute at or before `at`, with `strikes_each_side` strikes around ATM (None for all).

        `expiry` defaults to the nearest one that has not expired by `at`.
        """
        if strikes_each_side is not None and strikes_each_side < 0:
            raise ValueError("strikes_each_side must be 0 or more, or None for every strike")
        moment = pd.Timestamp(at)
        expiries = self.selectable_expiries(symbol, moment)
        if not expiries:
            raise ValueError(f"no saved expiry for {symbol} on or after {moment.date()}")
        expiry = expiry or expiries[0]
        if expiry not in expiries:
            raise ValueError(f"expiry {expiry} is not available at {moment}; choose one of {', '.join(expiries)}")
        minutes, current = self._minute(symbol, expiry, moment)
        spot = self._reader.spot(symbol, current)
        if spot is None:
            raise ValueError(f"no underlying candle at or before {current}")

        snapshot = self._reader.chain_snapshot(symbol, expiry, current)
        atm = nearest_strike(snapshot["strike"].tolist(), spot)
        return {
            "symbol": symbol,
            "expiry": expiry,
            "expiries": expiries,
            "at": current.isoformat(),
            "spot": spot,
            "atm_strike": atm,
            "strikes_each_side": strikes_each_side,
            "navigation": self._navigation(minutes, current),
            "summary": self._reader.oi_summary(symbol, expiry, current),
            "columns": self._columns(include_greeks),
            "rows": self._rows(self._window(snapshot, atm, strikes_each_side), atm, spot, include_greeks, current),
            "units": {"volume": _QUANTITY_UNIT, "oi": _QUANTITY_UNIT},
        }

    def selectable_expiries(self, symbol: str, at: datetime | str) -> list[str]:
        """Saved expiries that are still open on the day of `at`, nearest first."""
        day = pd.Timestamp(at).date().isoformat()
        return [expiry for expiry in self._reader.expiries(symbol) if expiry >= day]

    def _minute(self, symbol: str, expiry: str, moment: pd.Timestamp) -> tuple[list[pd.Timestamp], pd.Timestamp]:
        """The day's minutes and the last one at or before `moment`."""
        minutes = self._reader.chain_minutes(symbol, expiry, moment.date())
        known = [minute for minute in minutes if minute <= moment]
        if not known:
            raise ValueError(f"no option candles for {expiry} on {moment.date()} at or before {moment}")
        return minutes, known[-1]

    @staticmethod
    def _window(snapshot: pd.DataFrame, atm: int, each_side: int | None) -> pd.DataFrame:
        if each_side is None:
            return snapshot
        position = snapshot.index[snapshot["strike"] == atm][0]
        return snapshot.iloc[max(position - each_side, 0): position + each_side + 1]

    @staticmethod
    def _navigation(minutes: list[pd.Timestamp], current: pd.Timestamp) -> dict:
        position = minutes.index(current)

        def at_index(index: int) -> str | None:
            return minutes[index].isoformat() if 0 <= index < len(minutes) else None

        return {"first_at": at_index(0), "previous_at": at_index(position - 1), "next_at": at_index(position + 1), "last_at": at_index(len(minutes) - 1)}

    @staticmethod
    def _fields(include_greeks: bool) -> tuple:
        """Per-side fields, outermost column first."""
        return _LEADING_FIELDS + (_GREEK_FIELDS if include_greeks else ()) + _PRICE_FIELDS

    def _columns(self, include_greeks: bool) -> list[dict]:
        fields = self._fields(include_greeks)
        call = [{"key": f"ce_{key}", "label": label, "side": "call", "format": kind} for key, label, kind in fields]
        put = [{"key": f"pe_{key}", "label": label, "side": "put", "format": kind} for key, label, kind in reversed(fields)]
        return call + [{"key": "strike", "label": "Strike", "side": "strike", "format": "int"}] + put

    def _rows(self, window: pd.DataFrame, atm: int, spot: float, include_greeks: bool, current: pd.Timestamp) -> list[dict]:
        fields = self._fields(include_greeks)
        largest_oi = window[["ce_oi", "pe_oi"]].max().max()
        largest_oi = 0 if pd.isna(largest_oi) else largest_oi
        rows = []
        for strike, values in window.set_index("strike").iterrows():
            row = {"strike": int(strike), "is_atm": bool(strike == atm), "call_itm": bool(strike < spot), "put_itm": bool(strike > spot)}
            for side in ("ce", "pe"):
                row.update({f"{side}_{key}": self._value(values, side, key) for key, _, _ in fields})
                oi = row[f"{side}_oi"]
                row[f"{side}_oi_bar"] = round(100 * oi / largest_oi, 1) if oi is not None and largest_oi else 0.0
                last_at = values.get(f"{side}_last_at")
                row[f"{side}_stale"] = bool(pd.notna(last_at) and last_at < current)
            rows.append(row)
        return rows

    @staticmethod
    def _value(values: pd.Series, side: str, key: str) -> int | float | None:
        if key == "oi_change":
            number = _difference(values.get(f"{side}_oi"), values.get(f"{side}_prev_oi"))
        elif key == "ltp_change":
            number = _difference(values.get(f"{side}_ltp"), values.get(f"{side}_prev_close"))
        else:
            number = values.get(f"{side}_{key}")
        if number is None or pd.isna(number):
            return None
        return int(number) if key in _INTEGER_FIELDS else round(float(number), 4)


def _difference(current, previous) -> float | None:
    if pd.isna(current) or pd.isna(previous):
        return None
    return current - previous
