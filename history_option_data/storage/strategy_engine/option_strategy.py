"""Pure configurable multi-leg decisions; execution and market access stay outside strategies."""

from dataclasses import dataclass, field
from decimal import Decimal

import pandas as pd

from history_option_data.storage.strategy_conditions import compare_values
from history_option_data.storage.strike_selector import StrikeSelector

from .definitions import METRICS, OPTION_METRICS, validate_definition
from .models import Decision, MarketEvent, json_object, parse_object

REPLACEMENT_KEYS = ("auto_renew", "replacement", "replacement_chain")


def _distance(left, right) -> Decimal | None:
    if left is None or right is None:
        return None
    if isinstance(left, str) and isinstance(right, str):
        lh, lm = map(int, left.split(":"))
        rh, rm = map(int, right.split(":"))
        return Decimal(abs((lh * 60 + lm) - (rh * 60 + rm)))
    left, right = Decimal(str(left)), Decimal(str(right))
    return abs(left - right) if left.is_finite() and right.is_finite() else None


def _within_tolerance(left, right, tolerance) -> bool | None:
    distance = _distance(left, right)
    return None if distance is None else distance <= Decimal(str(tolerance))


def evaluate(group: dict, values: dict, *, entry: bool, nearest=None) -> bool | None:
    if not group["rules"]:
        return entry
    results = []
    for rule in group["rules"]:
        if "rules" in rule:
            results.append(evaluate(rule, values, entry=entry, nearest=nearest))
        else:
            left = values.get(rule["metric"])
            right = values.get(rule["value_metric"]) if rule["value_metric"] is not None else rule["value"]
            if rule["comparison"] == "nearest":
                results.append(nearest(rule, left, right) if nearest and rule["metric"] in OPTION_METRICS
                               else _within_tolerance(left, right, rule["tolerance"]))
            else:
                results.append(compare_values(rule["comparison"], left, right))
    if group["operator"] == "all":
        return False if False in results else None if None in results else True
    return True if True in results else None if None in results else False


def _matched_rules(group: dict, values: dict, nearest=None) -> list[str]:
    matches = []
    comparisons = {"lt": "<", "le": "<=", "eq": "=", "ge": ">=", "gt": ">", "nearest": "nearest to"}
    for rule in group["rules"]:
        if "rules" in rule:
            if evaluate(rule, values, entry=False, nearest=nearest) is True:
                matches.extend(_matched_rules(rule, values, nearest))
            continue
        if evaluate({"operator": "all", "rules": [rule]}, values, entry=False, nearest=nearest) is not True:
            continue
        metric = rule["value_metric"]
        right = f"{METRICS[metric]} ({values[metric]})" if metric is not None else str(rule["value"])
        tolerance = f" (tolerance {rule['tolerance']})" if rule["comparison"] == "nearest" else ""
        matches.append(f"{METRICS[rule['metric']]} {values[rule['metric']]} "
                       f"{comparisons[rule['comparison']]} {right}{tolerance}")
    return matches


def missing_metrics(group: dict, values: dict) -> set[str]:
    missing = set()
    for rule in group["rules"]:
        if "rules" in rule:
            if evaluate(rule, values, entry=False) is None:
                missing.update(missing_metrics(rule, values))
        else:
            missing.update(name for name in (rule["metric"], rule["value_metric"])
                           if name is not None and values.get(name) is None)
    return missing


def _eligible_quotes(leg: dict, config: dict, data: dict, day: str) -> list[dict]:
    policy = leg["expiry"] or config["default_expiry"]
    expiries = sorted(item for item in data["expiries"] if item >= day)
    if policy in ("nearest", "next"):
        index = 0 if policy == "nearest" else 1
        if len(expiries) <= index:
            raise ValueError(f"No {policy} saved expiry")
        selected = expiries[index]
    elif policy.startswith(("week+", "month+")):
        kind, offset = policy.split("+")
        index = int(offset)
        if kind == "month":
            months = {}
            for item in sorted(data["expiries"]):
                months[item[:7]] = item
            candidates = [item for item in months.values() if item >= day]
        else:
            candidates = expiries
        if len(candidates) <= index:
            raise ValueError(f"No saved expiry for {policy}")
        selected = candidates[index]
    else:
        selected = policy
    quotes = [quote for quote in data["options"] if quote["expiry"] == selected
              and quote["option_type"] == leg["option_type"] and quote["close"] is not None]
    if not quotes:
        raise ValueError(f"No completed option quotes for expiry {selected}")
    return quotes


def select_contract(leg: dict, config: dict, data: dict, day: str) -> dict:
    quotes = _eligible_quotes(leg, config, data, day)
    selected = quotes[0]["expiry"]
    strike = leg["strike"]
    if isinstance(strike, str):
        selector = StrikeSelector.parse(strike)
        if selector.needs_delta:
            chain = pd.DataFrame([{"strike": quote["strike"], f"{leg['option_type'].lower()}_delta": quote["delta"]}
                                  for quote in sorted(quotes, key=lambda quote: quote["strike"])])
            strike = selector.pick_by_delta(leg["option_type"], chain)
        elif selector.needs_premium:
            chain = pd.DataFrame([{"strike": quote["strike"], f"{leg['option_type'].lower()}_close": quote["close"]}
                                  for quote in quotes])
            strike = selector.pick_by_premium(leg["option_type"], chain)
        else:
            if data["close"] is None:
                raise ValueError("Missing completed underlying price for strike selection")
            strike = selector.pick(leg["option_type"], [quote["strike"] for quote in quotes], data["close"])
    matches = [quote for quote in quotes if quote["strike"] == strike]
    if not matches:
        raise ValueError(f"No completed candle for strike {strike}, expiry {selected}")
    return matches[0]


def _nearest_contract_rule(group: dict) -> dict | None:
    for rule in group["rules"]:
        if "rules" in rule:
            found = _nearest_contract_rule(rule)
            if found:
                return found
        elif rule["comparison"] == "nearest" and rule["metric"] in OPTION_METRICS:
            return rule
    return None


def _closest_quote(rule: dict, quotes: list[dict], common: dict) -> dict | None:
    candidates = []
    for quote in quotes:
        values = {**common, **OptionBuilderStrategy._metrics(quote)}
        left = values.get(rule["metric"])
        right = values.get(rule["value_metric"]) if rule["value_metric"] is not None else rule["value"]
        distance = _distance(left, right)
        if distance is not None:
            candidates.append((distance, quote["strike"], quote["contract"], quote))
    return min(candidates, key=lambda item: item[:3])[3] if candidates else None


def _nearest_check(rule: dict, left, right, quote: dict, quotes: list[dict], common: dict) -> bool | None:
    within = _within_tolerance(left, right, rule["tolerance"])
    if within is None or not quote:
        return None
    closest = _closest_quote(rule, quotes, common)
    if closest is None:
        return None
    return within and quote["contract"] == closest["contract"]


def belongs(leg_id: str, source_id: str) -> bool:
    return leg_id == source_id or leg_id.startswith(f"{source_id}~")


def in_sources(leg_id: str, sources: tuple[str, ...]) -> bool:
    return any(belongs(leg_id, source) for source in sources)


def next_index(positions: dict, prefix: str, limit: int) -> int | None:
    """Return the entry number to run next for a replacement series, or None when it is exhausted."""
    previous = [positions.get(f"{prefix}{index}") for index in range(1, limit + 1)]
    count = sum(position is not None for position in previous)
    if count and previous[count - 1]["status"] == "open":
        return count
    return count + 1 if count < limit else None


@dataclass
class _Step:
    """Mutable working state for one event."""
    event: MarketEvent
    data: dict
    config: dict
    day: str
    moment: str
    positions: dict
    pending: dict
    pending_actions: dict
    quotes: dict
    common: dict
    link_state: dict
    sources: dict
    links: list
    issues: list
    waiting: list
    risk_ready: bool
    overall_entry: bool | None
    exit_ready: bool
    close_all: bool
    halted: bool
    halt_reason: str | None
    entries: list = field(default_factory=list)
    exits: list = field(default_factory=list)

    def open_in(self, sources: tuple[str, ...]) -> bool:
        return any(position["status"] == "open" and in_sources(leg_id, sources)
                   for leg_id, position in self.positions.items())

    def pending_in(self, sources: tuple[str, ...]) -> bool:
        return any(in_sources(leg_id, sources) for leg_id in self.pending)

    def cancel_pending_opens(self, sources: tuple[str, ...]) -> None:
        for leg_id, order in list(self.pending.items()):
            if in_sources(leg_id, sources) and order["action"] == "open":
                self.pending[leg_id] = {**order, "action": "cancel", "signal_at": self.event.as_of.isoformat()}

    def exiting(self, sources: tuple[str, ...]) -> bool:
        return any(in_sources(order["leg_id"], sources) for order in self.exits)

    def paired_entries(self, sources: tuple[str, ...]) -> list:
        return [order for order in self.entries if in_sources(order["leg_id"], sources)]


class OptionBuilderStrategy:
    name = "options-builder"
    version = "2"
    execution = "simulated"
    description = "Saved multi-leg historical strategy; next-bar simulated orders, no real trading."

    def __init__(self, definition: dict):
        self._configuration = json_object(validate_definition(definition))

    def configuration(self) -> dict:
        return parse_object(self._configuration)

    def initial_state(self) -> dict:
        return {"orders": [], "day": None, "execution": {}, "observations": 0, "missing": 0, "halted": False}

    def on_event(self, event: MarketEvent, state: dict) -> Decision:
        step = self._begin(event, state)
        self._evaluate_legs(step, self._planned_legs(step))
        self._evaluate_pair_profit_targets(step)
        for link in step.links:
            self._record_link_exits(step, link)
            if link.get("mode") == "either_renew":
                self._sync_renewing_pair(step, link)
            else:
                self._sync_linked_pair(step, link)
        self._close_remaining(step)
        return self._decision(step, state)

    def _begin(self, event: MarketEvent, state: dict) -> _Step:
        data, config = event.data, self.configuration()
        execution = data["execution"]
        day, moment = event.as_of.date().isoformat(), event.as_of.strftime("%H:%M")
        halted = state["halted"] if state["day"] == day else False
        positions = execution["positions"]
        issues = list(execution["issues"])
        waiting = []
        if not data["valid"]:
            issues.append(data["issue"] or "Invalid underlying bar")
        daily = execution["daily_pnl"]
        premium = sum(abs(position["entry_price"] * position["quantity"]) for position in positions.values())
        common = {"time": moment, "price": data["close"], "ema9": data["ema9"], "ema21": data["ema21"],
                  "rsi14": data["rsi14"], "pnl": daily,
                  "pnl_percent": daily * 100 / premium if premium and daily is not None else None}
        cycle_target = any(link.get("cycle_profit_target") for link in config.get("leg_links", []))
        daily_target = 0 if cycle_target else config["daily_target"]
        risk_enabled = config["daily_loss"] > 0 or daily_target > 0
        risk_ready = not risk_enabled or daily is not None
        risk = daily is not None and (
            (config["daily_loss"] > 0 and daily <= -config["daily_loss"])
            or (daily_target > 0 and daily >= daily_target))
        overall_exit = evaluate(config["exit"], common, entry=False) if config["exit_mode"] != "leg" else False
        overall_entry = evaluate(config["entry"], common, entry=True)
        exit_ready = (overall_exit is False or (
            overall_exit is None and not positions and missing_metrics(config["exit"], common) == {"pnl_percent"}))
        if overall_entry is None:
            waiting.append("Waiting for overall entry input (including indicator warm-up)")
        if overall_exit is None:
            waiting.append("Waiting for overall exit P&L percentage after the first entry fill" if exit_ready
                           else "Waiting for overall exit input (including indicator warm-up)")
        close_all = halted or risk or moment >= config["exit_time"] or overall_exit is True
        reasons = []
        if daily is not None and config["daily_loss"] > 0 and daily <= -config["daily_loss"]:
            reasons.append(f"Daily loss limit reached (P&L {daily:.2f}, limit -{config['daily_loss']:.2f} INR)")
        if daily is not None and daily_target > 0 and daily >= daily_target:
            reasons.append(f"Daily profit target reached (P&L {daily:.2f}, target {daily_target:.2f} INR)")
        if moment >= config["exit_time"]:
            reasons.append(f"Scheduled exit time reached ({config['exit_time']} IST)")
        if overall_exit is True:
            reasons.append("Overall exit condition met: " + "; ".join(_matched_rules(config["exit"], common)))
        halt_reason = (state.get("halt_reason") or "Trading halted earlier") if halted else "; ".join(reasons) or None
        halted = halted or close_all
        if not risk_ready and not halted and config["entry_time"] <= moment < config["exit_time"]:
            waiting.append("Waiting for daily risk P&L before new entries")
        pending = {order["leg_id"]: order for order in execution["pending"]}
        links = config.get("leg_links", [])
        link_state = parse_object(json_object(state.get("links", {}) if state["day"] == day else {}))
        for link in links:
            link_state.setdefault(link["leader"], {"phase": "active", "original_ids": [], "synthetic_id": None})
        return _Step(
            event=event, data=data, config=config, day=day, moment=moment, positions=positions,
            pending=pending, pending_actions={leg_id: order["action"] for leg_id, order in pending.items()},
            quotes={quote["contract"]: quote for quote in data["options"]}, common=common,
            link_state=link_state, sources={leg["id"]: leg for leg in config["legs"]}, links=links,
            issues=issues, waiting=waiting, risk_ready=risk_ready, overall_entry=overall_entry,
            exit_ready=exit_ready, close_all=close_all, halted=halted, halt_reason=halt_reason)

    def _planned_legs(self, step: _Step) -> list[dict]:
        """Configured legs plus the renewal, replacement and linked-follower legs due on this event."""
        legs = list(step.config["legs"])
        for link in step.links:
            if link.get("mode") == "either_renew":
                legs.extend(self._renewing_pair_legs(step, link))
        legs.extend(self._replacement_legs(step))
        for link in step.links:
            if link.get("mode") != "either_renew":
                self._add_linked_follower(step, link, legs)
        for link in step.links:
            if link.get("mode") != "either_renew":
                original_ids = step.link_state[link["leader"]]["original_ids"]
                original = step.sources[link["follower"]]
                legs = [{**original, "id": leg["id"]} if leg["id"] in original_ids else leg for leg in legs]
        return legs

    @staticmethod
    def _renewing_pair_legs(step: _Step, link: dict) -> list[dict]:
        leader, follower = link["leader"], link["follower"]
        pair = (leader, follower)
        positions = step.positions
        status = step.link_state[leader]
        status.setdefault("cycle", 0)
        status.setdefault("renewals", 0)
        status.setdefault("reserved", None)
        cycle = status["cycle"]
        ids = [source if cycle == 0 else f"{source}~pair~{cycle}" for source in pair]
        current = [positions.get(leg_id) for leg_id in ids]
        if status["reserved"] is not None and any(position is not None for position in current):
            status["renewals"] = status["reserved"]
            status["reserved"] = None
        outstanding = step.pending_in(pair)
        opened = [position is not None and position["status"] == "open" for position in current]
        if status["phase"] == "entering":
            if all(opened):
                status["phase"] = "active"
            elif not outstanding:
                if not any(opened) and cycle == 0 and not any(current):
                    status["phase"] = "active"
                else:
                    if status["reserved"] is not None:
                        status["reserved"] = None
                        status["cycle"] = status["renewals"]
                    status["phase"] = "closing"
        if status["phase"] == "closing" and not outstanding and not step.open_in(pair):
            status["phase"] = "ready" if status["renewals"] < link["max_renewals"] else "stopped"
        candidate = status["renewals"] + 1 if status["phase"] == "ready" else status["cycle"]
        if not candidate:
            return []
        return [{**step.sources[source], "id": f"{source}~pair~{candidate}"} for source in pair]

    @staticmethod
    def _replacement_legs(step: _Step) -> list[dict]:
        legs = []
        for source in step.config["legs"]:
            chain, replacement, renewal = (source.get(key) for key in ("replacement_chain", "replacement", "auto_renew"))
            source_position = step.positions.get(source["id"])
            if not (chain or replacement or renewal) or not source_position or source_position["status"] != "closed":
                continue
            if chain:
                for stage_index, stage in enumerate(chain["stages"], 1):
                    prefix = f"{source['id']}~stage~{stage_index}~entry~"
                    index = next_index(step.positions, prefix, stage["max_entries"])
                    if index is not None:
                        legs.append({**stage, "id": f"{prefix}{index}"})
                        break
                continue
            settings = source if renewal else replacement
            limit = renewal["max_renewals"] if renewal else replacement["max_entries"]
            prefix = f"{source['id']}~{'renewal' if renewal else 'replacement'}~"
            index = next_index(step.positions, prefix, limit)
            if index is not None:
                legs.append({**settings, "id": f"{prefix}{index}"})
        return legs

    @staticmethod
    def _add_linked_follower(step: _Step, link: dict, legs: list[dict]) -> None:
        """Keeps the follower running while the leader reopens, and restores its original settings."""
        leader, follower = link["leader"], link["follower"]
        pair = (leader, follower)
        positions = step.positions
        status = step.link_state[leader]
        synthetic_id = status["synthetic_id"]
        if synthetic_id and (positions.get(synthetic_id, {}).get("status") == "open" or synthetic_id in step.pending):
            legs.append({**step.sources[follower], "id": synthetic_id})
        if status["phase"] == "entering" and all(step.open_in((source,)) for source in pair):
            status["phase"] = "active"
        if status["phase"] != "closing":
            return
        step.cancel_pending_opens((follower,))
        if step.open_in(pair) or step.pending_in(pair):
            return
        if link["follower_policy"] != "original":
            return
        if not any(key in step.sources[follower] for key in REPLACEMENT_KEYS):
            prefix = f"{follower}~linked~"
            count = sum(leg_id.startswith(prefix) for leg_id in positions)
            legs.append({**step.sources[follower], "id": f"{prefix}{count + 1}"})
        for index, leg in enumerate(legs):
            if belongs(leg["id"], follower) and leg["id"] not in positions:
                legs[index] = {**step.sources[follower], "id": leg["id"]}

    def _evaluate_legs(self, step: _Step, legs: list[dict]) -> None:
        config, positions = step.config, step.positions
        entry_open = (not step.halted and step.data["valid"] and step.risk_ready
                      and config["entry_time"] <= step.moment < config["exit_time"]
                      and step.overall_entry is True and step.exit_ready)
        for leg in legs:
            leg_id = leg["id"]
            position = positions.get(leg_id)
            if position is not None and position["status"] == "open" and leg_id not in step.pending:
                quote = step.quotes.get(position["contract"], {})
                values = {**step.common, **self._metrics(quote),
                          "pnl": position["pnl"], "pnl_percent": position["pnl"] * 100 /
                          abs(position["entry_price"] * position["quantity"])
                          if position["pnl"] is not None else None}
                peers = [item for item in step.data["options"]
                         if item["expiry"] == quote.get("expiry") and item["option_type"] == quote.get("option_type")
                         and item["close"] is not None]
                nearest = lambda rule, left, right: _nearest_check(rule, left, right, quote, peers, values)
                result = evaluate(leg["exit"], values, entry=False, nearest=nearest) if config["exit_mode"] != "overall" else False
                if result is None:
                    step.waiting.append(f"Waiting for {leg_id} exit input (including indicator warm-up)")
                if step.close_all or result is True:
                    reason = (step.halt_reason if step.close_all else
                              "Leg exit condition met: " + "; ".join(_matched_rules(leg["exit"], values, nearest)))
                    step.exits.append(self._order(step, leg_id, position["contract"], "close", 0, reason,
                                                  trigger=None if step.close_all else leg_id))
            elif position is None and leg_id not in step.pending and entry_open:
                try:
                    nearest_rule = _nearest_contract_rule(leg["entry"])
                    peers = _eligible_quotes(leg, config, step.data, step.day) if nearest_rule else []
                    quote = (_closest_quote(nearest_rule, peers, step.common) if nearest_rule
                             else select_contract(leg, config, step.data, step.day))
                except ValueError as error:
                    step.issues.append(f"{leg_id}: {error}")
                    continue
                if quote is None:
                    step.waiting.append(f"Waiting for {leg_id} nearest entry input")
                    continue
                values = {**step.common, **self._metrics(quote)}
                if nearest_rule:
                    right = (values.get(nearest_rule["value_metric"]) if nearest_rule["value_metric"] is not None
                             else nearest_rule["value"])
                    if not _within_tolerance(values.get(nearest_rule["metric"]), right, nearest_rule["tolerance"]):
                        continue
                result = evaluate(
                    leg["entry"], values, entry=True,
                    nearest=lambda rule, left, right: _nearest_check(rule, left, right, quote, peers, values),
                )
                if result is None:
                    step.waiting.append(f"Waiting for {leg_id} entry input (including indicator warm-up)")
                elif result:
                    quantity = quote["lot_size"] * leg["lots"] * (1 if leg["side"] == "buy" else -1)
                    step.entries.append(self._order(step, leg_id, quote["contract"], "open", quantity,
                                                    "Entry condition met"))

    @staticmethod
    def _trigger_leg(step: _Step) -> str | None:
        """The leg whose own exit condition fired; legs closed because of it point back to this leg."""
        return next((order["trigger_leg"] for order in step.exits if order.get("trigger_leg")), None)

    @staticmethod
    def _link_context(step: _Step, link: dict, kind: str, order: dict | None = None) -> dict:
        pair = (link["leader"], link["follower"])
        entry = step.positions.get(order["leg_id"], {}).get("entry_link") if order else None
        cycle = entry.get("cycle") if entry else None
        return {
            "kind": kind, "link_id": f"{link['leader']}:{link['follower']}",
            "leader": link["leader"], "follower": link["follower"], "mode": link.get("mode", "leader"),
            "cycle": cycle if cycle is not None else step.link_state[link["leader"]].get("cycle", 0),
            "trigger_leg": order.get("trigger_leg") if order else None,
            "trigger_order_id": order["id"] if order else None,
            "trigger_at": order["signal_at"] if order else None,
            "trigger_reason": order["reason"] if order else None,
            "previous_leg_ids": [leg_id for leg_id, position in step.positions.items()
                                 if in_sources(leg_id, pair) and position["status"] == "open"] if order else [],
        }

    def _record_link_exits(self, step: _Step, link: dict) -> None:
        pair = (link["leader"], link["follower"])
        exits = [order for order in step.exits if in_sources(order["leg_id"], pair)]
        for order in exits:
            if "link_context" not in order:
                kind = "own_exit" if order.get("trigger_leg") else "strategy_exit"
                order["link_context"] = self._link_context(step, link, kind, order)
        if step.close_all:
            return
        trigger = next((order for order in exits if order.get("trigger_leg") and (
            link.get("mode") in ("either_exit", "either_renew")
            or belongs(order["trigger_leg"], link["leader"]))), None)
        if trigger:
            # Keep the signal cause when entry conditions delay the next cycle.
            step.link_state[link["leader"]]["renewal_cause"] = trigger["link_context"]

    def _record_link_entries(self, step: _Step, link: dict, paired: list, initial: bool) -> None:
        status = step.link_state[link["leader"]]
        cause = status.get("renewal_cause") if not initial else None
        for order in paired:
            order["link_context"] = {
                **(cause or self._link_context(step, link, "initial_entry" if initial else "linked_renewal")),
                "kind": "initial_entry" if initial else "linked_renewal", "cycle": status.get("cycle", 0),
            }

    def _evaluate_pair_profit_targets(self, step: _Step) -> None:
        if step.close_all:
            return
        for link in step.links:
            if not link.get("cycle_profit_target"):
                continue
            pair = (link["leader"], link["follower"])
            status = step.link_state[link["leader"]]
            previous = status.get("cycle_previous_ids")
            if previous is None or status["phase"] != "active":
                continue
            positions = {leg_id: position for leg_id, position in step.positions.items()
                         if in_sources(leg_id, pair) and leg_id not in previous}
            if (not positions or not any(position["status"] == "open" for position in positions.values())
                    or any(position["pnl"] is None for position in positions.values())):
                continue
            pnl = sum(position["pnl"] for position in positions.values())
            if pnl < step.config["daily_target"]:
                continue
            reason = f"Linked pair cycle profit target reached (P&L {pnl:.2f}, target {step.config['daily_target']:.2f} INR)"
            for leg_id, position in positions.items():
                if (position["status"] == "open" and leg_id not in step.pending
                        and not any(order["leg_id"] == leg_id for order in step.exits)):
                    order = self._order(step, leg_id, position["contract"], "close", 0,
                                        reason, trigger=link["leader"])
                    order["link_context"] = self._link_context(step, link, "cycle_target", order)
                    step.exits.append(order)

    def _close_open_legs(self, step: _Step, sources: tuple[str, ...], link: dict) -> None:
        pair = (link["leader"], link["follower"])
        source = next((order for order in step.exits
                       if in_sources(order["leg_id"], pair) and order.get("trigger_leg")), None)
        trigger = source["trigger_leg"] if source else None
        cause = source["reason"] if source else None
        for leg_id, position in step.positions.items():
            if (in_sources(leg_id, sources) and position["status"] == "open" and leg_id not in step.pending
                    and not any(order["leg_id"] == leg_id for order in step.exits)):
                reason = f"Closed with its linked leg: {cause}" if cause else "Linked pair closing"
                order = self._order(step, leg_id, position["contract"], "close", 0, reason, trigger=trigger)
                if source:
                    order["link_context"] = {**source["link_context"], "kind": "linked_exit"}
                step.exits.append(order)

    @staticmethod
    def _pair_ready(step: _Step, paired: list, pair: tuple[str, ...]) -> bool:
        """Both sides are queued to open together and nothing of the pair is open or pending."""
        return (len(paired) == 2
                and all(any(belongs(order["leg_id"], source) for order in paired) for source in pair)
                and not step.open_in(pair) and not step.pending_in(pair))

    def _sync_renewing_pair(self, step: _Step, link: dict) -> None:
        leader, follower = link["leader"], link["follower"]
        pair = (leader, follower)
        status = step.link_state[leader]
        linked_exit = step.exiting(pair)
        if linked_exit or status["phase"] == "closing":
            status["phase"] = "closing"
            self._close_open_legs(step, pair, link)
            step.cancel_pending_opens(pair)
        paired = step.paired_entries(pair)
        initial = status["cycle"] == 0 and all(source not in step.positions for source in pair)
        ready = (not linked_exit and status["phase"] in ("active", "ready")
                 and (initial or status["phase"] == "ready") and self._pair_ready(step, paired, pair))
        if not ready:
            step.entries = [order for order in step.entries if order not in paired]
            return
        status["phase"] = "entering"
        if link.get("cycle_profit_target"):
            status["cycle_previous_ids"] = [leg_id for leg_id in step.positions if in_sources(leg_id, pair)]
        if not initial:
            status["cycle"] = status["renewals"] + 1
            status["reserved"] = status["cycle"]
        self._record_link_entries(step, link, paired, initial)

    def _sync_linked_pair(self, step: _Step, link: dict) -> None:
        leader, follower = link["leader"], link["follower"]
        pair = (leader, follower)
        status = step.link_state[leader]
        initial = all(source not in step.positions for source in pair)
        either_exit = link.get("mode") == "either_exit"
        linked_exit = step.exiting((leader,)) or (either_exit and step.exiting((follower,)))
        if linked_exit and not step.close_all:
            status["phase"] = "stopped" if either_exit else "closing"
            closing = pair if either_exit else (follower,)
            self._close_open_legs(step, closing, link)
            step.cancel_pending_opens(closing)
        if not (initial or status["phase"] in ("closing", "entering", "stopped")):
            return
        paired = step.paired_entries(pair)
        ready = (not linked_exit and status["phase"] not in ("entering", "stopped")
                 and self._pair_ready(step, paired, pair))
        if not ready:
            step.entries = [order for order in step.entries if order not in paired]
            return
        if not initial and link["follower_policy"] == "original":
            follower_order = next(order for order in paired if belongs(order["leg_id"], follower))
            status["original_ids"].append(follower_order["leg_id"])
            if follower_order["leg_id"].startswith(f"{follower}~linked~"):
                status["synthetic_id"] = follower_order["leg_id"]
        status["phase"] = "entering"
        if not initial:
            status["cycle"] = status.get("cycle", 0) + 1
        self._record_link_entries(step, link, paired, initial)
        if link.get("cycle_profit_target"):
            status["cycle_previous_ids"] = [leg_id for leg_id in step.positions if in_sources(leg_id, pair)]

    def _close_remaining(self, step: _Step) -> None:
        if not step.exits or step.config["remaining_action"] != "close_all":
            return
        step.close_all = step.halted = True
        step.halt_reason = step.halt_reason or "Remaining legs closed after another exit"
        trigger = self._trigger_leg(step)
        cause = next((order["reason"] for order in step.exits if order["leg_id"] == trigger), None)
        closing = {order["leg_id"] for order in step.exits}
        for leg_id, position in step.positions.items():
            if position["status"] == "open" and leg_id not in closing and leg_id not in step.pending:
                reason = "Remaining legs closed after another exit" + (f": {cause}" if cause else "")
                step.exits.append(self._order(step, leg_id, position["contract"], "close", 0,
                                              reason, trigger=trigger))

    def _decision(self, step: _Step, state: dict) -> Decision:
        event, execution = step.event, step.data["execution"]
        orders = list(step.pending.values()) + step.exits + ([] if step.halted else step.entries)
        if step.close_all:
            orders = [order if order["action"] != "open" else {
                **order, "action": "cancel", "signal_at": event.as_of.isoformat()} for order in orders]
        signals = [order for order in orders if (
            order["action"] == "cancel" and step.pending_actions.get(order["leg_id"]) != "cancel"
            or order["action"] != "cancel" and order["id"].startswith(f"{event.sequence}:"))]
        if step.data["session_end"] and (
                any(position["status"] == "open" for position in step.positions.values()) or orders):
            raise ValueError("Unclosed positions or orders at session end; missing exit data prevents a complete backtest")
        issues, waiting = step.issues, step.waiting
        updated = {"orders": orders, "day": step.day, "execution": execution, "halted": step.halted,
                   "observations": state["observations"] + 1,
                   "missing": state["missing"] + bool(issues or waiting)}
        if step.halted:
            updated["halt_reason"] = step.halt_reason
        if step.links:
            updated["links"] = step.link_state
        reason = "; ".join(issues + waiting) if issues or waiting else (
            f"{step.halt_reason} (priority)" if step.close_all else
            f"Queued {len(orders)} next-candle order(s)" if orders else "Conditions evaluated")
        return Decision("skip" if issues else "observe", reason, json_object(updated),
                        json_object({"orders": orders, "signals": signals, "fills": execution["fills"],
                                     "pnl": execution["pnl"], "daily_pnl": execution["daily_pnl"],
                                     "issues": issues, "waiting": waiting}))

    @staticmethod
    def _metrics(quote: dict) -> dict:
        return {"price": quote.get("close"), **{name: quote.get(name) for name in (
            "ema9", "ema21", "rsi14", "vwap", "oi", "delta")}}

    @staticmethod
    def _order(step: _Step, leg_id: str, contract: str, action: str, quantity: int, reason: str,
               trigger: str | None = None) -> dict:
        """The snapshot is what the strategy saw at the signal candle, kept so the journal can show it at open and close.

        trigger is the leg whose exit condition caused this close, so the journal can explain a forced exit."""
        quote, data = step.quotes.get(contract, {}), step.data
        snapshot = {"spot": data["close"],
                    "underlying": {name: data[name] for name in ("ema9", "ema21", "rsi14")},
                    "option": {name: quote.get(name) for name in (
                        "close", "ema9", "ema21", "rsi14", "vwap", "oi", "iv", "delta", "gamma", "theta", "vega")}}
        event = step.event
        return {"id": f"{event.sequence}:{leg_id}:{action}", "leg_id": leg_id, "contract": contract,
                "action": action, "quantity": quantity, "signal_at": event.as_of.isoformat(), "reason": reason,
                "trigger_leg": trigger, "snapshot": snapshot,
                **({"link_context": {"kind": "own_entry"}} if action == "open" else {})}
