"""Evaluate historical entry conditions without using future candles."""
import math
import operator
from datetime import datetime

import pandas as pd


_COMPARISONS = {
    "lt": operator.lt, "le": operator.le, "eq": operator.eq,
    "ge": operator.ge, "gt": operator.gt,
}
_METRICS = {"time", "pnl", "pnl_percent", "leg_delta", "net_delta", "pcr"}


def compare_values(comparison: str, left, right) -> bool | None:
    if left is None or right is None:
        return None
    return _COMPARISONS[comparison](left, right)


def validate_conditions(node: dict, depth: int = 0) -> None:
    if not isinstance(node, dict) or depth > 5:
        raise ValueError("Invalid entry condition group")
    if "rules" in node:
        rules = node["rules"]
        if node.get("operator") not in ("all", "any") or not isinstance(rules, list) or not 1 <= len(rules) <= 20:
            raise ValueError("Each condition group needs 1 to 20 rules and an all/any operator")
        for rule in rules:
            validate_conditions(rule, depth + 1)
        return
    metric, comparison, value = node.get("metric"), node.get("comparison"), node.get("value")
    if metric not in _METRICS or comparison not in _COMPARISONS:
        raise ValueError("Invalid entry condition")
    if metric == "time":
        try:
            if datetime.strptime(value, "%H:%M").strftime("%H:%M") != value:
                raise ValueError
        except (ValueError, TypeError):
            raise ValueError("Condition time must use HH:MM") from None
    elif isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("Condition value must be a finite number")
    if metric == "pnl_percent" and node.get("basis") not in ("premium", "capital"):
        raise ValueError("Choose a P&L percentage basis")
    if metric == "pnl_percent" and node.get("basis") == "capital":
        capital = node.get("capital")
        if isinstance(capital, bool) or not isinstance(capital, (int, float)) or not math.isfinite(capital) or capital <= 0:
            raise ValueError("Capital must be a positive finite number")


def _evaluate(node: dict, values: dict) -> bool | None:
    if "rules" in node:
        results = [_evaluate(rule, values) for rule in node["rules"]]
        if node["operator"] == "all":
            return False if False in results else None if None in results else True
        return True if True in results else None if None in results else False
    metric = node["metric"]
    value = values.get(metric)
    if metric == "pnl_percent":
        denominator = values.get("premium") if node["basis"] == "premium" else node["capital"]
        value = None if value is None or not denominator else value * 100 / denominator
    if value is None:
        return None
    return compare_values(node["comparison"], value, node["value"])


def run_conditional_strategy(reader, symbol: str, expiry: str, positions: list, conditions: list,
                             entry, end, entry_price: str) -> dict:
    for group in conditions:
        if group is not None:
            validate_conditions(group)
    frame = reader._query(
        f"""SELECT datetime, strike, option_type, open, close, delta, open_interest
            FROM {reader._day_table(symbol, expiry, entry)}
            WHERE CAST(datetime AS DATE) = CAST(? AS DATE) AND datetime <= ? ORDER BY datetime, strike, option_type""",
        [entry, end],
    )
    if frame.duplicated(["datetime", "strike", "option_type"]).any():
        raise ValueError("Duplicate contract candles prevent a reliable strategy calculation")
    states = [{"position": leg, "rule": rule, "status": "waiting", "strike": None, "signal": None,
               "entry": None, "price": None, "missing": 0} for leg, rule in zip(positions, conditions)]
    rows = []
    known = set()

    def finite(value):
        return value is not None and pd.notna(value) and math.isfinite(float(value))

    def resolve(position, moment):
        if isinstance(position.strike, int):
            return position.strike
        try:
            return reader.resolve_strike(symbol, expiry, moment, position.option_type, position.strike)
        except ValueError:
            return None

    for moment, candles in frame.groupby("datetime", sort=True):
        current = {(int(row.strike), row.option_type): row for row in candles.itertuples(index=False)}
        known.update(current)
        if moment < entry:
            continue
        opened = [state for state in states if state["status"] == "open"]
        open_candles = [current.get((state["strike"], state["position"].option_type)) for state in opened]
        prices_ready = bool(opened) and all(candle is not None and finite(candle.close) for candle in open_candles)
        deltas_ready = bool(opened) and all(candle is not None and finite(candle.delta) for candle in open_candles)
        pnl = sum((candle.close - state["price"]) * state["position"].quantity
                  for state, candle in zip(opened, open_candles)) if prices_ready else None
        net_delta = sum(candle.delta * state["position"].quantity
                        for state, candle in zip(opened, open_candles)) if deltas_ready else None
        pcr = None
        if known <= current.keys() and all(finite(candle.open_interest) for candle in current.values()):
            call_oi = sum(candle.open_interest for key, candle in current.items() if key[1] == "CE")
            put_oi = sum(candle.open_interest for key, candle in current.items() if key[1] == "PE")
            if call_oi > 0 and any(key[1] == "PE" for key in current):
                pcr = put_oi / call_oi
        common = {"time": moment.strftime("%H:%M"), "pnl": pnl, "pnl_percent": pnl, "net_delta": net_delta,
                  "premium": sum(abs(state["price"] * state["position"].quantity) for state in opened), "pcr": pcr}
        fills = []
        for state in states:
            position = state["position"]
            if state["status"] == "waiting" and state["rule"] is not None:
                strike = resolve(position, moment)
                candle = current.get((strike, position.option_type))
                values = {**common, "leg_delta": candle.delta if candle is not None and finite(candle.delta) else None}
                result = _evaluate(state["rule"], values)
                if result is None or (result and strike is None):
                    state["missing"] += 1
                elif result:
                    state.update(status="signalled", strike=strike, signal=moment)
            elif state["status"] == "waiting":
                strike = resolve(position, moment)
                candle = current.get((strike, position.option_type))
                if candle is not None and finite(getattr(candle, entry_price)):
                    fills.append((state, strike, getattr(candle, entry_price)))
                else:
                    state["missing"] += 1
            elif state["status"] == "signalled" and moment > state["signal"]:
                candle = current.get((state["strike"], position.option_type))
                if candle is not None and finite(getattr(candle, entry_price)):
                    fills.append((state, state["strike"], getattr(candle, entry_price)))
                else:
                    state["missing"] += 1
        for state, strike, price in fills:
            state.update(status="open", strike=strike, price=float(price), entry=moment)
        opened = [state for state in states if state["status"] == "open"]
        prices = [current.get((state["strike"], state["position"].option_type)) for state in opened]
        if opened and all(candle is not None and finite(candle.close) for candle in prices):
            total = sum((candle.close - state["price"]) * state["position"].quantity
                        for state, candle in zip(opened, prices))
            if not math.isfinite(total):
                raise ValueError("The saved data contains a non-finite P&L value")
            rows.append({"datetime": moment.isoformat(), "pnl": float(total)})
    return {
        "rows": rows,
        "entries": [{"status": state["status"], "strike": state["strike"],
                     "signal": state["signal"].isoformat() if state["signal"] is not None else None,
                     "entry": state["entry"].isoformat() if state["entry"] is not None else None,
                     "missing_minutes": state["missing"]} for state in states],
    }
