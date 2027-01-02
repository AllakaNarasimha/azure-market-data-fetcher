"""Historical execution adapter: next-bar opens, explicit missing marks, and costs."""

from datetime import datetime, timedelta

from .models import MarketEvent, json_object, parse_object


def advance_simulation(event: MarketEvent, previous: dict, orders: list[dict], config: dict) -> dict:
    state = parse_object(json_object(previous)) if previous else {
        "positions": {}, "realized": 0.0, "costs": 0.0, "daily_realized": 0.0,
        "daily_costs": 0.0, "day": None,
    }
    data = event.data
    day = event.as_of.date().isoformat()
    at = event.as_of - timedelta(minutes=data["interval"])
    if state["day"] != day:
        if any(position["status"] == "open" for position in state["positions"].values()):
            raise ValueError("Unclosed exposure from a previous session; backtest cannot roll it into a new day")
        state.update(day=day, positions={}, daily_realized=0.0, daily_costs=0.0)
    state["fills"], state["pending"], state["issues"] = [], [], []
    quotes = {quote["contract"]: quote for quote in data["options"]}
    for order in orders:
        if order["action"] == "cancel":
            state["fills"].append({**order, "status": "cancelled", "filled_at": at.isoformat(),
                                   "price": None, "fee": 0})
            continue
        if datetime.fromisoformat(order["signal_at"]).date().isoformat() != day:
            state["issues"].append(f"Expired unfilled order {order['id']} from the previous session")
            continue
        if at < datetime.fromisoformat(order["signal_at"]):
            raise ValueError("An order cannot fill before its completed signal candle")
        quote = quotes.get(order["contract"])
        if quote is None or quote["open"] is None:
            raise ValueError(f"Missing next-bar opening price for {order['leg_id']}; simulated fill is unknown")
        position = state["positions"].get(order["leg_id"])
        if order["action"] == "open":
            if position is not None:
                raise ValueError("Duplicate entry order for an existing leg")
            quantity = order["quantity"]
        elif order["action"] == "close" and position is not None and position["status"] == "open":
            quantity = -position["quantity"]
        else:
            raise ValueError("Cannot close a leg that is not open")
        price = quote["open"] * (1 + (1 if quantity > 0 else -1) * config["slippage_bps"] / 10000)
        fee = config["fee_per_order"]
        fill = {**order, "status": "filled", "filled_at": at.isoformat(),
                "quantity": quantity, "price": price, "fee": fee}
        state["fills"].append(fill)
        state["costs"] += fee
        state["daily_costs"] += fee
        if order["action"] == "open":
            state["positions"][order["leg_id"]] = {
                "status": "open", "contract": quote["contract"], "strike": quote["strike"],
                "expiry": quote["expiry"], "option_type": quote["option_type"], "quantity": quantity,
                "lot_size": quote.get("lot_size"), "entry_reason": order.get("reason", ""),
                "entry_link": order.get("link_context"),
                "entry_snapshot": order.get("snapshot"),
                "entry_price": price, "entry_at": at.isoformat(), "entry_fee": fee, "exit_fee": 0,
            }
        else:
            gross = (price - position["entry_price"]) * position["quantity"]
            state["realized"] += gross
            state["daily_realized"] += gross
            position.update(status="closed", exit_price=price, exit_at=at.isoformat(), exit_fee=fee,
                            exit_reason=order.get("reason", ""), exit_trigger=order.get("trigger_leg"),
                            exit_link=order.get("link_context"),
                            exit_snapshot=order.get("snapshot"))
    unrealized, missing = 0.0, False
    for leg_id, position in state["positions"].items():
        quote = quotes.get(position["contract"])
        mark = quote["close"] if quote is not None else None
        if position["status"] == "closed":
            position["pnl"] = ((position["exit_price"] - position["entry_price"]) * position["quantity"]
                               - position["entry_fee"] - position["exit_fee"])
        elif mark is None:
            position["pnl"] = None
            missing = True
            state["issues"].append(f"Missing completed closing price for {leg_id}")
        else:
            gross = (mark - position["entry_price"]) * position["quantity"]
            unrealized += gross
            position["pnl"] = gross - position["entry_fee"]
        if position["status"] == "open":
            # Latest mark and greeks let the viewer chart open exposure without reloading the option chain.
            position["mark"] = mark
            position.update({name: quote.get(name) if quote is not None else None
                             for name in ("iv", "delta", "gamma", "theta", "vega")})
    state["spot"] = data["close"]
    state["pnl"] = None if missing else state["realized"] + unrealized - state["costs"]
    state["daily_pnl"] = None if missing else state["daily_realized"] + unrealized - state["daily_costs"]
    return state
