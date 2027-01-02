"""Versioned, validated option strategy definitions saved alongside the run journal."""

import math
import re
import sqlite3
from copy import deepcopy
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from history_option_data.storage.download_queue import validate_request
from history_option_data.storage.market_regime.reference import markdown_reference
from history_option_data.storage.strike_selector import StrikeSelector

from .journal import ResearchJournal
from .models import json_object, parse_object

METRICS = {
    "time": "Time (IST)", "price": "Price / option premium", "ema9": "EMA (9)",
    "ema21": "EMA (21)", "rsi14": "RSI (14)", "vwap": "Option VWAP",
    "oi": "Option open interest", "delta": "Option delta",
    "pnl": "P&L after costs (INR)", "pnl_percent": "P&L / entry premium (%)",
}
OVERALL_METRICS = {"time", "price", "ema9", "ema21", "rsi14", "pnl", "pnl_percent"}
OPTION_METRICS = {"price", "ema9", "ema21", "rsi14", "vwap", "oi", "delta"}
COMPARISONS = ("lt", "le", "eq", "ge", "gt", "nearest")
EXPIRIES = ("nearest", "next")


def example_definition() -> dict:
    empty = lambda: {"operator": "all", "rules": []}
    return {"schema": 1, "name": "My bull put spread", "symbol": "NSE:NIFTY50-INDEX",
            "interval": 5, "default_expiry": "nearest", "exit_mode": "hybrid", "remaining_action": "reevaluate",
            "entry_time": "09:20", "exit_time": "15:20", "daily_loss": 1500, "daily_target": 1000,
            "fee_per_order": 0, "slippage_bps": 0, "entry": empty(), "exit": empty(),
            "legs": [{"id": f"leg-{index + 1}", "side": side, "option_type": "PE", "strike": strike,
                      "lots": 1, "expiry": None, "entry": empty(), "exit": empty()}
                     for index, (side, strike) in enumerate((("sell", "ATM"), ("buy", "OTM1")))]}


def preset_definitions() -> list[dict]:
    presets = (
        ("long-straddle", "Long straddle", (("buy", "CE", "ATM+0"), ("buy", "PE", "ATM+0"))),
        ("short-straddle", "Short straddle", (("sell", "CE", "ATM+0"), ("sell", "PE", "ATM+0"))),
        ("long-strangle", "Long strangle", (("buy", "CE", "OTM+1"), ("buy", "PE", "OTM+1"))),
        ("short-strangle", "Short strangle", (("sell", "CE", "OTM+1"), ("sell", "PE", "OTM+1"))),
        ("short-iron-condor", "Short iron condor", (
            ("sell", "PE", "OTM+1"), ("buy", "PE", "OTM+2"),
            ("sell", "CE", "OTM+1"), ("buy", "CE", "OTM+2"))),
        ("bull-put-spread", "Bull put spread", (("sell", "PE", "ATM+0"), ("buy", "PE", "OTM+1"))),
        ("bear-call-spread", "Bear call spread", (("sell", "CE", "ATM+0"), ("buy", "CE", "OTM+1"))),
    )
    result = []
    for preset_id, name, legs in presets:
        definition = example_definition()
        prototype = definition["legs"][0]
        definition.update(name=name, daily_loss=0, daily_target=0, fee_per_order=0, slippage_bps=0)
        definition["legs"] = [
            {**deepcopy(prototype), "id": f"leg-{index}", "side": side, "option_type": option_type, "strike": strike}
            for index, (side, option_type, strike) in enumerate(legs, 1)
        ]
        result.append({"id": preset_id, "definition": validate_definition(definition)})
    return result


def number(value, name: str, minimum: float, maximum: float, *, integer: bool = False) -> None:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not minimum <= value <= maximum or not math.isfinite(value) or (integer and type(value) is not int)):
        raise ValueError(f"{name} must be {'an integer' if integer else 'a number'} from {minimum} to {maximum}")


def expiry(value) -> None:
    if value in EXPIRIES:
        return
    if isinstance(value, str) and re.fullmatch(r"(week|month)\+(0|[1-9]|1[0-9]|2[0-5])", value):
        return
    try:
        if datetime.strptime(value, "%Y-%m-%d").strftime("%Y-%m-%d") == value:
            return
    except (ValueError, TypeError):
        pass
    raise ValueError("Expiry must be nearest, next, week+0..25, month+0..25, or a date in YYYY-MM-DD format")


def validate_group(group, *, leg: bool, entry: bool) -> None:
    metrics = set(METRICS) if leg else set(OVERALL_METRICS)
    if entry:
        metrics -= {"pnl", "pnl_percent"}
    count = 0
    nearest_contract_rules = 0

    def visit(node, depth):
        nonlocal count, nearest_contract_rules
        if depth > 5:
            raise ValueError("A condition group cannot be nested more than 5 levels")
        if (not isinstance(node, dict) or set(node) != {"operator", "rules"}
                or node["operator"] not in ("all", "any") or not isinstance(node["rules"], list)
                or len(node["rules"]) > 20 or (depth and not node["rules"])):
            raise ValueError("A condition group needs all/any, at most 20 items, and nonempty nested groups")
        for rule in node["rules"]:
            count += 1
            if count > 100:
                raise ValueError("A condition tree cannot exceed 100 items")
            if isinstance(rule, dict) and "rules" in rule:
                visit(rule, depth + 1)
                continue
            if not isinstance(rule, dict):
                raise ValueError("Unknown or unavailable condition metric/comparison")
            fields = {"metric", "comparison", "value", "value_metric"}
            if rule.get("comparison") == "nearest":
                fields.add("tolerance")
            if (set(rule) != fields
                    or rule["metric"] not in metrics or rule["comparison"] not in COMPARISONS):
                raise ValueError("Unknown or unavailable condition metric/comparison")
            if rule["comparison"] == "nearest":
                number(rule["tolerance"], "Nearest tolerance", 0, 1e12)
                if leg and entry and rule["metric"] in OPTION_METRICS:
                    nearest_contract_rules += 1
                    if nearest_contract_rules > 1:
                        raise ValueError("Use only one nearest contract rule per leg entry")
            if rule["value_metric"] is not None:
                if rule["metric"] == "time" or rule["value_metric"] not in metrics - {"time"}:
                    raise ValueError("Choose a compatible comparison indicator")
                if rule["value"] is not None:
                    raise ValueError("Use either a constant or an indicator, not both")
            elif rule["metric"] == "time":
                try:
                    if datetime.strptime(rule["value"], "%H:%M").strftime("%H:%M") != rule["value"]:
                        raise ValueError
                except (TypeError, ValueError):
                    raise ValueError("Condition time must use HH:MM IST") from None
            else:
                number(rule["value"], "Condition value", -1e12, 1e12)

    visit(group, 0)


def validate_leg(leg: dict) -> None:
    if leg["side"] not in ("buy", "sell") or leg["option_type"] not in ("CE", "PE"):
        raise ValueError("Choose buy/sell and CE/PE")
    number(leg["lots"], "Lots", 1, 1000, integer=True)
    if type(leg["strike"]) is int:
        number(leg["strike"], "Strike", 1, 100000000, integer=True)
    elif isinstance(leg["strike"], str):
        StrikeSelector.parse(leg["strike"])
    else:
        raise ValueError("Choose a fixed strike, ATM/OTM/ITM, or DELTA=0.25")
    if leg["expiry"] is not None:
        expiry(leg["expiry"])
    validate_group(leg["entry"], leg=True, entry=True)
    validate_group(leg["exit"], leg=True, entry=False)


def validate_definition(value: dict) -> dict:
    fields = {"schema", "name", "symbol", "interval", "default_expiry", "exit_mode", "remaining_action",
              "entry_time", "exit_time", "daily_loss", "daily_target", "fee_per_order", "slippage_bps",
              "entry", "exit", "legs"}
    if (not isinstance(value, dict) or set(value) not in (fields, fields | {"leg_links"})
            or type(value.get("schema")) is not int or value["schema"] != 1):
        raise ValueError("Unsupported strategy schema or unknown/missing fields")
    if not isinstance(value["name"], str) or not 1 <= len(value["name"].strip()) <= 80:
        raise ValueError("Strategy name must contain 1 to 80 characters")
    validate_request(value["symbol"], "2020-01-01", "2020-01-01", historical_only=False)
    if value["exit_mode"] not in ("leg", "overall", "hybrid"):
        raise ValueError("Choose leg-wise, overall, or hybrid exits")
    if value["remaining_action"] not in ("reevaluate", "close_all"):
        raise ValueError("Choose how to handle remaining legs")
    if type(value["interval"]) is not int or value["interval"] not in (1, 5, 15, 30, 60):
        raise ValueError("Unsupported candle interval")
    expiry(value["default_expiry"])
    try:
        first = datetime.strptime(value["entry_time"], "%H:%M")
        last = datetime.strptime(value["exit_time"], "%H:%M")
        if first.strftime("%H:%M") != value["entry_time"] or last.strftime("%H:%M") != value["exit_time"]:
            raise ValueError
        origin = first.replace(hour=9, minute=15)
        interval = value["interval"]
        latest = origin + timedelta(minutes=375 - 375 % interval - interval)
        if not origin + timedelta(minutes=interval) <= first < last <= latest:
            raise ValueError
    except (TypeError, ValueError):
        raise ValueError("Entry must follow the first completed bar; exit must leave a full bar for fills before session end") from None
    for field in ("daily_loss", "daily_target"):
        number(value[field], field, 0, 1e9)
    number(value["fee_per_order"], "Fee per filled order", 0, 100000)
    number(value["slippage_bps"], "Slippage basis points", 0, 1000)
    validate_group(value["entry"], leg=False, entry=True)
    validate_group(value["exit"], leg=False, entry=False)
    if not isinstance(value["legs"], list) or not 1 <= len(value["legs"]) <= 8:
        raise ValueError("A strategy needs 1 to 8 legs")
    ids = set()
    for leg in value["legs"]:
        fields = {"id", "side", "option_type", "strike", "lots", "expiry", "entry", "exit"}
        if not isinstance(leg, dict) or set(leg) not in (
                fields, fields | {"replacement"}, fields | {"replacement_chain"}, fields | {"auto_renew"}):
            raise ValueError("Invalid option leg fields")
        if not isinstance(leg["id"], str) or not re.fullmatch(r"[a-zA-Z0-9_-]{1,40}", leg["id"]) or leg["id"] in ids:
            raise ValueError("Each leg needs a unique identifier")
        ids.add(leg["id"])
        validate_leg(leg)
        if "auto_renew" in leg:
            renewal = leg["auto_renew"]
            if not isinstance(renewal, dict) or set(renewal) != {"max_renewals"}:
                raise ValueError("Invalid auto-renew fields")
            number(renewal["max_renewals"], "Auto-renew limit", 1, 25, integer=True)
        if "replacement" in leg:
            replacement = leg["replacement"]
            if not isinstance(replacement, dict) or set(replacement) != (fields - {"id"}) | {"max_entries"}:
                raise ValueError("Invalid replacement leg fields")
            number(replacement["max_entries"], "Replacement limit", 1, 20, integer=True)
            validate_leg(replacement)
        if "replacement_chain" in leg:
            chain = leg["replacement_chain"]
            if not isinstance(chain, dict) or set(chain) != {"max_stages", "stages"}:
                raise ValueError("Invalid replacement chain fields")
            number(chain["max_stages"], "Maximum replacement stages", 1, 9007199254740991, integer=True)
            if (not isinstance(chain["stages"], list) or not chain["stages"]
                    or len(chain["stages"]) > chain["max_stages"]):
                raise ValueError("Replacement stages must fit within the configured maximum")
            for index, stage in enumerate(chain["stages"]):
                if not isinstance(stage, dict) or set(stage) != (fields - {"id"}) | {"max_entries"}:
                    raise ValueError("Invalid replacement stage fields")
                number(stage["max_entries"], "Replacement limit", 1, 20, integer=True)
                if index < len(chain["stages"]) - 1 and stage["max_entries"] != 1:
                    raise ValueError("Only the final replacement stage can repeat")
                validate_leg(stage)
    if "leg_links" in value:
        links = value["leg_links"]
        if not isinstance(links, list) or len(links) > len(ids) // 2:
            raise ValueError("Invalid linked-leg pairs")
        legs = {leg["id"]: leg for leg in value["legs"]}
        linked = set()
        for link in links:
            fields = {"leader", "follower", "follower_policy"}
            if not isinstance(link, dict):
                raise ValueError("Invalid linked-leg fields")
            link_fields = set(link) - {"cycle_profit_target"}
            if link_fields not in (
                    fields, fields | {"mode"}, fields | {"mode", "max_renewals"}):
                raise ValueError("Invalid linked-leg fields")
            if "cycle_profit_target" in link and (
                    link["cycle_profit_target"] is not True or link.get("mode") == "either_exit"
                    or value["daily_target"] <= 0 or value["remaining_action"] == "close_all"):
                raise ValueError("Cycle profit target requires a positive profit target and a renewing pair")
            leader, follower = link["leader"], link["follower"]
            if (not isinstance(leader, str) or not isinstance(follower, str) or leader == follower
                    or leader not in legs or follower not in legs or leader in linked or follower in linked):
                raise ValueError("Linked legs must be distinct, existing, and used in only one pair")
            if link["follower_policy"] not in ("original", "next"):
                raise ValueError("Choose original or next follower settings")
            if link.get("mode") == "either_renew":
                if link_fields != fields | {"mode", "max_renewals"} or link["follower_policy"] != "original":
                    raise ValueError("Invalid pair renewal fields or follower policy")
                number(link["max_renewals"], "Pair renewal limit", 1, 25, integer=True)
                if any(any(key in legs[leg_id] for key in ("auto_renew", "replacement", "replacement_chain"))
                       for leg_id in (leader, follower)):
                    raise ValueError("Disable leg renewal and replacement when using pair renewal")
            elif "mode" in link and (link["mode"] != "either_exit" or link["follower_policy"] != "original"
                                     or link_fields != fields | {"mode"}):
                raise ValueError("Invalid linked-leg mode or follower policy")
            if "mode" not in link and "auto_renew" not in legs[leader]:
                raise ValueError("A linked leader needs automatic renewal")
            if (link["follower_policy"] == "next" and not any(
                    mode in legs[follower] for mode in ("auto_renew", "replacement", "replacement_chain"))):
                raise ValueError("A linked follower needs renewal or replacement settings for next policy")
            linked.update((leader, follower))
    return parse_object(json_object(value))


class StrategyDefinitions:
    def __init__(self, path: Path):
        self.path = Path(path)

    def list(self) -> dict:
        items = []
        if self.path.exists():
            with closing(sqlite3.connect(self.path, timeout=30)) as connection:
                if connection.execute("SELECT 1 FROM sqlite_master WHERE name='strategy_definitions'").fetchone():
                    items = [{"id": row[0], "revision": row[1], "definition": parse_object(row[2])}
                             for row in connection.execute(
                                 "SELECT id, revision, definition FROM strategy_definitions ORDER BY id")]
        return {"definitions": items, "presets": preset_definitions(),
                "metrics": METRICS, "overall_metrics": sorted(OVERALL_METRICS),
                "template": example_definition(), "research_reference": markdown_reference()}

    def save(self, definition: dict, strategy_id: str | None = None, revision: int = 0) -> dict:
        from uuid import uuid4

        definition = validate_definition(definition)
        if strategy_id is None:
            strategy_id = uuid4().hex
        if not isinstance(strategy_id, str) or not re.fullmatch(r"[a-f0-9]{32}", strategy_id):
            raise ValueError("Invalid saved strategy ID")
        if type(revision) is not int or revision < 0:
            raise ValueError("Invalid strategy revision")
        ResearchJournal(self.path)
        with closing(sqlite3.connect(self.path, timeout=30)) as connection, connection:
            connection.execute("PRAGMA synchronous=FULL")
            connection.execute("BEGIN IMMEDIATE")
            connection.execute("""CREATE TABLE IF NOT EXISTS strategy_definitions
                                  (id TEXT PRIMARY KEY, revision INTEGER NOT NULL, definition TEXT NOT NULL)""")
            current = connection.execute("SELECT revision FROM strategy_definitions WHERE id=?", (strategy_id,)).fetchone()
            if (current[0] if current else 0) != revision:
                raise ValueError("Strategy changed in another editor; reload it before saving")
            connection.execute(
                """INSERT INTO strategy_definitions VALUES (?, ?, ?)
                   ON CONFLICT(id) DO UPDATE SET revision=excluded.revision, definition=excluded.definition""",
                (strategy_id, revision + 1, json_object(definition)),
            )
        return {"id": strategy_id, "revision": revision + 1, "definition": definition}
