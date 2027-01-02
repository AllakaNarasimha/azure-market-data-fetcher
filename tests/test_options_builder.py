import copy
from datetime import datetime, timedelta

import pytest

from history_option_data.storage.strategy_engine.definitions import (
    StrategyDefinitions, example_definition, validate_definition,
)
from history_option_data.storage.strategy_engine.journal import ResearchJournal
from history_option_data.storage.strategy_engine.models import MarketEvent, json_object
from history_option_data.storage.strategy_engine.option_strategy import OptionBuilderStrategy, evaluate, select_contract
from history_option_data.storage.strategy_engine.runner import ResearchRunner
from history_option_data.storage.strategy_engine.simulation import advance_simulation


def rule(metric, comparison, value=None, value_metric=None):
    return {"metric": metric, "comparison": comparison, "value": value, "value_metric": value_metric}


def group(*rules, mode="all"):
    return {"operator": mode, "rules": list(rules)}


def event(sequence=1, time="09:20", *, last=False, price=100, **changes):
    quote = {"contract": "put-100", "strike": 100, "option_type": "PE", "expiry": "2026-12-22",
             "lot_size": 65, "open": 102, "close": price, "delta": -0.5,
             "oi": 1000, "ema9": 101, "ema21": 103, "rsi14": 40, "vwap": 102}
    quote.update(changes)
    return MarketEvent(sequence, str(sequence), datetime.fromisoformat(f"2026-12-21T{time}:00+05:30"),
                       "candle", json_object({"interval": 5, "symbol": "NSE:NIFTY50-INDEX",
                       "valid": True, "issue": "", "close": 100, "ema9": 99, "ema21": 98, "rsi14": 60,
                       "session_end": last, "options": [quote], "expiries": ["2026-12-22", "2026-12-29"]}))


def strategy_config():
    config = example_definition()
    config.update(daily_loss=0, daily_target=0, fee_per_order=2, slippage_bps=10)
    config["legs"] = [config["legs"][0]]
    config["legs"][0]["strike"] = 100
    return config


def apply(strategy, current, previous):
    data = current.data
    execution = advance_simulation(current, previous["execution"], previous["orders"], strategy.configuration())
    prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                           json_object({**data, "execution": execution}))
    decision = strategy.on_event(prepared, previous)
    return decision.to_dict()["state"], decision


def test_saved_definition_survives_reopen_and_rejects_stale_editor(tmp_path):
    path = tmp_path / "journal.sqlite"
    first = StrategyDefinitions(path)
    assert first.list()["definitions"] == []
    assert not path.exists()
    saved = first.save(strategy_config())
    reopened = StrategyDefinitions(path)
    assert reopened.list()["definitions"] == [saved]
    changed = strategy_config()
    changed["name"] = "Edited"
    newer = reopened.save(changed, saved["id"], saved["revision"])
    assert newer["revision"] == 2
    with pytest.raises(ValueError, match="another editor"):
        first.save(strategy_config(), saved["id"], saved["revision"])
    assert reopened.list()["definitions"] == [newer]


def test_presets_are_valid_independent_templates_and_do_not_create_a_journal(tmp_path):
    path = tmp_path / "journal.sqlite"
    catalogue = StrategyDefinitions(path).list()
    expected = {
        "long-straddle": [("buy", "CE", "ATM+0"), ("buy", "PE", "ATM+0")],
        "short-straddle": [("sell", "CE", "ATM+0"), ("sell", "PE", "ATM+0")],
        "long-strangle": [("buy", "CE", "OTM+1"), ("buy", "PE", "OTM+1")],
        "short-strangle": [("sell", "CE", "OTM+1"), ("sell", "PE", "OTM+1")],
        "short-iron-condor": [("sell", "PE", "OTM+1"), ("buy", "PE", "OTM+2"),
                              ("sell", "CE", "OTM+1"), ("buy", "CE", "OTM+2")],
        "bull-put-spread": [("sell", "PE", "ATM+0"), ("buy", "PE", "OTM+1")],
        "bear-call-spread": [("sell", "CE", "ATM+0"), ("buy", "CE", "OTM+1")],
    }
    presets = {item["id"]: item["definition"] for item in catalogue["presets"]}
    assert set(presets) == set(expected)
    for preset_id, definition in presets.items():
        assert validate_definition(definition) == definition
        assert [(leg["side"], leg["option_type"], leg["strike"]) for leg in definition["legs"]] == expected[preset_id]
        assert all(leg["lots"] == 1 and leg["expiry"] is None for leg in definition["legs"])
        assert all(definition[key] == 0 for key in ("daily_loss", "daily_target", "fee_per_order", "slippage_bps"))
        assert definition["symbol"] == "NSE:NIFTY50-INDEX"
        assert (definition["interval"], definition["entry_time"], definition["exit_time"],
                definition["default_expiry"]) == (5, "09:20", "15:20", "nearest")
        assert definition["entry"] == definition["exit"] == group()
        assert all(leg["entry"] == leg["exit"] == group() for leg in definition["legs"])
    presets["long-straddle"]["legs"][0]["entry"]["rules"].append(rule("price", "gt", 1))
    assert presets["long-straddle"]["legs"][1]["entry"] == group()
    assert StrategyDefinitions(path).list()["presets"][0]["definition"]["legs"][0]["entry"] == group()
    assert catalogue["definitions"] == []
    assert not path.exists()


def test_presets_do_not_guarantee_matching_strikes_or_complete_multi_leg_entries(tmp_path):
    presets = {item["id"]: item["definition"] for item in StrategyDefinitions(tmp_path / "journal").list()["presets"]}
    base = event()
    data = base.data
    put = data["options"][0]
    data["options"] = [
        {**put, "contract": "call-100", "option_type": "CE"},
        {**put, "contract": "put-90", "strike": 90},
    ]
    straddle = presets["long-straddle"]
    assert [select_contract(leg, straddle, data, "2026-12-21")["strike"] for leg in straddle["legs"]] == [100, 90]

    data["options"] = [{**put, "contract": f"put-{strike}", "strike": strike} for strike in (80, 90, 100)]
    current = MarketEvent(base.sequence, base.event_id, base.as_of, base.kind, json_object(data))
    condor = OptionBuilderStrategy(presets["short-iron-condor"])
    state, decision = apply(condor, current, condor.initial_state())
    assert {order["leg_id"] for order in state["orders"]} == {"leg-1", "leg-2"}
    assert "No completed option quotes" in decision.reason


@pytest.mark.parametrize("change", [
    {"schema": 2}, {"exit_mode": "live"}, {"daily_loss": -1}, {"fee_per_order": float("nan")},
    {"legs": []}, {"entry_time": "09:15"}, {"exit_time": "15:30"}, {"unknown": 1},
    {"interval": True}, {"name": ""},
])
def test_invalid_definition_cannot_be_saved(change, tmp_path):
    config = {**strategy_config(), **change}
    with pytest.raises(ValueError):
        StrategyDefinitions(tmp_path / "invalid.sqlite").save(config)
    assert not (tmp_path / "invalid.sqlite").exists()


def test_condition_groups_compare_indicators_and_do_not_treat_missing_data_as_a_match():
    values = {"price": 105, "ema9": 100, "rsi14": None}
    assert evaluate(group(rule("price", "gt", value_metric="ema9")), values, entry=True)
    assert evaluate(group(rule("rsi14", "lt", 45)), values, entry=True) is None
    assert evaluate(group(rule("price", "lt", 100), rule("rsi14", "lt", 45)), values, entry=True) is False
    assert evaluate(group(rule("price", "gt", 100), rule("rsi14", "lt", 45), mode="any"), values, entry=True)
    assert evaluate(group(), values, entry=True) is True
    assert evaluate(group(), values, entry=False) is False
    config = strategy_config()
    config["entry"] = group(rule("vwap", "gt", 100))
    with pytest.raises(ValueError, match="metric"):
        validate_definition(config)


def test_nearest_entry_selects_closest_contract_on_either_side_within_tolerance():
    config = strategy_config()
    leg = config["legs"][0]
    leg.update(option_type="CE", strike=100)
    leg["entry"] = group({**rule("delta", "nearest", 0.5), "tolerance": 0.05})
    strategy = OptionBuilderStrategy(config)
    base = event()
    data = base.data
    data["options"] = [
        {**data["options"][0], "contract": f"call-{strike}", "option_type": "CE",
         "strike": strike, "delta": delta}
        for strike, delta in [(100, 0.44), (110, 0.48), (120, 0.53)]
    ]
    current = MarketEvent(base.sequence, base.event_id, base.as_of, base.kind, json_object(data))
    state, _ = apply(strategy, current, strategy.initial_state())
    assert [order["contract"] for order in state["orders"]] == ["call-110"]

    data["options"][1]["delta"] = 0.56
    current = MarketEvent(base.sequence, base.event_id, base.as_of, base.kind, json_object(data))
    state, _ = apply(strategy, current, strategy.initial_state())
    assert [order["contract"] for order in state["orders"]] == ["call-120"]

    data["options"][2]["delta"] = 0.56
    current = MarketEvent(base.sequence, base.event_id, base.as_of, base.kind, json_object(data))
    state, _ = apply(strategy, current, strategy.initial_state())
    assert state["orders"] == []


def test_nearest_entry_checks_only_closest_contract_before_other_conditions():
    config = strategy_config()
    leg = config["legs"][0]
    leg["entry"] = group({**rule("delta", "nearest", -0.5), "tolerance": 0.05}, rule("price", "gt", 100))
    strategy = OptionBuilderStrategy(config)
    base = event()
    data = base.data
    data["options"] = [
        {**data["options"][0], "contract": "closest", "strike": 100, "delta": -0.49, "close": 90},
        {**data["options"][0], "contract": "other", "strike": 110, "delta": -0.52, "close": 110},
    ]
    current = MarketEvent(base.sequence, base.event_id, base.as_of, base.kind, json_object(data))
    state, _ = apply(strategy, current, strategy.initial_state())
    assert state["orders"] == []


@pytest.mark.parametrize(("delta", "enters"), [(-0.6, False), (-0.51, True)])
def test_nearest_entry_enforces_tolerance_with_nested_match_any(delta, enters):
    config = strategy_config()
    nearest = {**rule("delta", "nearest", -0.5), "tolerance": 0.05}
    config["legs"][0]["entry"] = group(group(nearest), rule("price", "gt", 50), mode="any")
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(delta=delta), strategy.initial_state())
    assert bool(state["orders"]) is enters


def test_nearest_entry_uses_selected_expiry_breaks_ties_by_strike_and_waits_for_data():
    config = strategy_config()
    config["legs"][0]["entry"] = group({**rule("delta", "nearest", -0.5), "tolerance": 0.05})
    strategy = OptionBuilderStrategy(config)
    base = event()
    data = base.data
    data["options"] = [
        {**data["options"][0], "contract": "lower", "strike": 90, "delta": -0.45},
        {**data["options"][0], "contract": "upper", "strike": 110, "delta": -0.55},
        {**data["options"][0], "contract": "next-expiry", "strike": 100, "delta": -0.5,
         "expiry": "2026-12-29"},
    ]
    current = MarketEvent(base.sequence, base.event_id, base.as_of, base.kind, json_object(data))
    state, _ = apply(strategy, current, strategy.initial_state())
    assert [order["contract"] for order in state["orders"]] == ["lower"]

    data["options"][0]["delta"] = data["options"][1]["delta"] = None
    current = MarketEvent(base.sequence, base.event_id, base.as_of, base.kind, json_object(data))
    state, decision = apply(strategy, current, strategy.initial_state())
    assert state["orders"] == []
    assert "Waiting for leg-1 nearest entry input" in decision.reason


def test_nearest_exit_uses_open_contract_and_current_option_chain():
    config = strategy_config()
    config["legs"][0]["exit"] = group({**rule("delta", "nearest", -0.7), "tolerance": 0.05})
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(), strategy.initial_state())
    base = event(2, "09:25", delta=-0.68)
    data = base.data
    data["options"].append({**data["options"][0], "contract": "other", "strike": 110, "delta": -0.71})
    current = MarketEvent(base.sequence, base.event_id, base.as_of, base.kind, json_object(data))
    state, _ = apply(strategy, current, state)
    assert state["orders"] == []

    base = event(3, "09:30", delta=-0.69)
    data = base.data
    data["options"].append({**data["options"][0], "contract": "other", "strike": 110, "delta": -0.74})
    current = MarketEvent(base.sequence, base.event_id, base.as_of, base.kind, json_object(data))
    state, _ = apply(strategy, current, state)
    assert [order["action"] for order in state["orders"]] == ["close"]
    assert "Option delta -0.69 nearest to -0.7 (tolerance 0.05)" in state["orders"][0]["reason"]


def test_nearest_overall_conditions_support_numeric_and_time_tolerances():
    assert evaluate(group({**rule("price", "nearest", 100), "tolerance": 0.05}),
                    {"price": 100.05}, entry=True) is True
    assert evaluate(group({**rule("price", "nearest", 100), "tolerance": 0.05}),
                    {"price": 99.94}, entry=True) is False
    assert evaluate(group({**rule("time", "nearest", "09:30"), "tolerance": 5}),
                    {"time": "09:25"}, entry=True) is True
    assert evaluate(group({**rule("price", "nearest", 100), "tolerance": 0.05}),
                    {"price": None}, entry=True) is None


def test_nearest_validation_rejects_missing_tolerance_and_multiple_contract_selectors():
    config = strategy_config()
    config["legs"][0]["entry"] = group(rule("delta", "nearest", -0.5))
    with pytest.raises(ValueError):
        validate_definition(config)
    config["legs"][0]["entry"] = group({**rule("delta", "nearest", -0.5), "tolerance": -0.01})
    with pytest.raises(ValueError, match="tolerance"):
        validate_definition(config)
    config["legs"][0]["entry"] = group(
        {**rule("delta", "nearest", -0.5), "tolerance": 0.05},
        {**rule("price", "nearest", 100), "tolerance": 2},
    )
    with pytest.raises(ValueError, match="one nearest"):
        validate_definition(config)


@pytest.mark.parametrize("metric", ["pnl", "pnl_percent"])
def test_entry_validation_does_not_remove_supported_overall_exit_metrics(metric):
    config = strategy_config()
    validate_definition(config)
    config["exit"] = group(rule(metric, "ge", 10))
    assert validate_definition(config)["exit"] == config["exit"]
    assert validate_definition(config)["exit"] == config["exit"]
    config["entry"] = group(rule(metric, "ge", 10))
    with pytest.raises(ValueError, match="metric"):
        validate_definition(config)


@pytest.mark.parametrize("exit_rule", [
    rule("pnl_percent", "ge", 1),
    rule("price", "ge", value_metric="pnl_percent"),
])
def test_overall_pnl_percentage_exit_allows_initial_entry_and_exits_after_fill(exit_rule):
    config = strategy_config()
    config["exit"] = group(exit_rule)
    strategy = OptionBuilderStrategy(config)
    state, decision = apply(strategy, event(), strategy.initial_state())
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-1", "open")]
    assert decision.action == "observe"
    assert "overall exit" in decision.reason

    state, _ = apply(strategy, event(2, "09:25", price=90), state)
    assert state["halted"]
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-1", "close")]


def test_first_entry_waits_when_percentage_exit_has_another_unknown_input():
    config = strategy_config()
    config["exit"] = group(rule("pnl_percent", "ge", 1), group(rule("rsi14", "gt", 70)), mode="any")
    strategy = OptionBuilderStrategy(config)
    current = event()
    data = current.data
    data["rsi14"] = None
    current = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))
    state, decision = apply(strategy, current, strategy.initial_state())
    assert state["orders"] == []
    assert "overall exit" in decision.reason

    state, _ = apply(strategy, event(2, "09:25"), state)
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-1", "open")]


def test_percentage_exit_ignores_unknown_input_in_decisively_false_subgroup():
    config = strategy_config()
    config["exit"] = group(rule("pnl_percent", "ge", 1),
                           group(rule("time", "ge", "15:00"), rule("rsi14", "gt", 70)), mode="any")
    strategy = OptionBuilderStrategy(config)
    current = event()
    data = current.data
    data["rsi14"] = None
    current = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))
    state, _ = apply(strategy, current, strategy.initial_state())
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-1", "open")]


def test_missing_percentage_after_first_fill_blocks_later_entries():
    config = strategy_config()
    config["exit"] = group(rule("pnl_percent", "ge", 1000))
    other = copy.deepcopy(config["legs"][0])
    other.update(id="other", strike=90, entry=group(rule("time", "ge", "09:25")))
    config["legs"].append(other)
    strategy = OptionBuilderStrategy(config)
    current = event()
    data = current.data
    data["options"].append({**data["options"][0], "contract": "put-90", "strike": 90, "close": 80})
    current = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))
    state, _ = apply(strategy, current, strategy.initial_state())

    current = event(2, "09:25", close=None)
    data = current.data
    data["options"].append({**data["options"][0], "contract": "put-90", "strike": 90, "close": 80})
    current = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))
    state, decision = apply(strategy, current, state)
    assert state["orders"] == []
    assert state["execution"]["positions"]["leg-1"]["status"] == "open"
    assert "overall exit input" in decision.reason


def test_open_positions_carry_mark_lot_size_greeks_and_spot_for_the_viewer():
    strategy = OptionBuilderStrategy(strategy_config())
    state, _ = apply(strategy, event(), strategy.initial_state())
    state, _ = apply(strategy, event(2, "09:25", price=90, iv=18.5, gamma=0.02, theta=-3, vega=7), state)
    position = state["execution"]["positions"]["leg-1"]
    assert (position["lot_size"], position["mark"], position["iv"]) == (65, 90, 18.5)
    assert (position["delta"], position["gamma"], position["theta"], position["vega"]) == (-0.5, 0.02, -3, 7)
    assert state["execution"]["spot"] == 100


def test_position_keeps_signal_time_greeks_and_indicators_at_entry():
    strategy = OptionBuilderStrategy(strategy_config())
    state, _ = apply(strategy, event(), strategy.initial_state())
    state, _ = apply(strategy, event(2, "09:25", price=90, iv=18.5, delta=-.2), state)
    position = state["execution"]["positions"]["leg-1"]
    snapshot = position["entry_snapshot"]
    assert snapshot["spot"] == 100
    assert snapshot["option"]["delta"] == -0.5 and snapshot["option"]["iv"] != 18.5
    assert set(snapshot["underlying"]) == {"ema9", "ema21", "rsi14"}
    assert position["entry_reason"] == "Entry condition met"


@pytest.mark.parametrize("condition", ["entry", "exit"])
def test_missing_overall_condition_waits_without_blocking_an_independent_exit(condition):
    config = strategy_config()
    leg = config["legs"][0]
    leg["exit"] = group(rule("delta", "le", -.7))
    other = copy.deepcopy(leg)
    other.update(id="other", entry=group(rule("time", "ge", "09:25")), exit=group())
    config["legs"].append(other)
    config[condition] = group(rule("rsi14", "gt", 40 if condition == "entry" else 70))
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(), strategy.initial_state())

    current = event(2, "09:25", delta=-.8)
    data = current.data
    data["rsi14"] = None
    current = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))
    state, decision = apply(strategy, current, state)
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-1", "close")]
    assert decision.action == "observe"
    assert decision.to_dict()["details"]["issues"] == []
    assert f"overall {condition}" in decision.reason
    assert state["missing"] == 1

    state, decision = apply(strategy, event(3, "09:30"), state)
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("other", "open")]
    assert decision.to_dict()["details"]["waiting"] == []
    assert state["missing"] == 1


@pytest.mark.parametrize(("daily_loss", "daily_target"), [(0, 0), (10000, 0), (0, 10000)])
def test_missing_daily_pnl_only_blocks_entry_for_enabled_risk_and_reports_wait(daily_loss, daily_target):
    config = strategy_config()
    config.update(daily_loss=daily_loss, daily_target=daily_target)
    other = copy.deepcopy(config["legs"][0])
    other.update(id="other", strike=90, entry=group(rule("time", "ge", "09:25")))
    config["legs"].append(other)
    strategy = OptionBuilderStrategy(config)
    current = event()
    data = current.data
    data["options"].append({**data["options"][0], "contract": "put-90", "strike": 90, "close": 80})
    current = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))
    state, _ = apply(strategy, current, strategy.initial_state())

    current = event(2, "09:25", close=None)
    data = current.data
    data["options"].append({**data["options"][0], "contract": "put-90", "strike": 90, "close": 80})
    current = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))
    state, decision = apply(strategy, current, state)
    details = decision.to_dict()["details"]
    assert state["execution"]["daily_pnl"] is None
    assert "Missing completed closing price for leg-1" in details["issues"]
    assert decision.action == "skip"
    assert state["missing"] == 1
    if daily_loss or daily_target:
        assert state["orders"] == []
        assert "daily risk" in decision.reason and "P&L" in decision.reason
        assert any("P&L" in message for message in details["waiting"])
        current = event(3, "09:30")
        data = current.data
        data["options"].append({**data["options"][0], "contract": "put-90", "strike": 90, "close": 80})
        current = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))
        state, decision = apply(strategy, current, state)
        assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("other", "open")]
        assert decision.to_dict()["details"]["waiting"] == []
        assert state["missing"] == 1
    else:
        assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("other", "open")]
        assert details["waiting"] == []


def test_disabled_overall_exit_does_not_wait_for_its_missing_input():
    config = strategy_config()
    config["exit_mode"] = "leg"
    config["exit"] = group(rule("rsi14", "gt", 70))
    strategy = OptionBuilderStrategy(config)
    current = event()
    data = current.data
    data["rsi14"] = None
    current = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))
    state, decision = apply(strategy, current, strategy.initial_state())
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-1", "open")]
    assert decision.action == "observe"
    assert decision.to_dict()["details"]["waiting"] == []
    assert state["missing"] == 0


def test_disabled_leg_exit_does_not_wait_for_its_missing_input():
    config = strategy_config()
    config["exit_mode"] = "overall"
    config["legs"][0]["exit"] = group(rule("delta", "le", -.7))
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(), strategy.initial_state())
    state, decision = apply(strategy, event(2, "09:25", delta=None), state)
    assert state["orders"] == []
    assert decision.action == "observe"
    assert decision.to_dict()["details"]["waiting"] == []
    assert state["missing"] == 0


def test_scheduled_exit_still_closes_positions_when_overall_exit_input_is_missing():
    config = strategy_config()
    config["exit"] = group(rule("rsi14", "gt", 70))
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(), strategy.initial_state())
    state, _ = apply(strategy, event(2, "09:25"), state)
    current = event(3, "15:20")
    data = current.data
    data["rsi14"] = None
    current = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))
    state, decision = apply(strategy, current, state)
    assert state["halted"]
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-1", "close")]
    assert "overall exit" in decision.reason


def test_nested_conditions_validate_and_preserve_missing_value_semantics(tmp_path):
    a = rule("price", "gt", 100)
    b = rule("ema9", "gt", 90)
    c = rule("rsi14", "lt", 40)
    tree = group(group(a, b), group(c, b), mode="any")
    config = strategy_config()
    config["legs"][0]["exit"] = tree
    saved = StrategyDefinitions(tmp_path / "nested.sqlite").save(config)
    assert StrategyDefinitions(tmp_path / "nested.sqlite").list()["definitions"] == [saved]
    assert evaluate(tree, {"price": 105, "ema9": 95, "rsi14": None}, entry=False) is True
    assert evaluate(tree, {"price": 95, "ema9": 95, "rsi14": 35}, entry=False) is True
    assert evaluate(tree, {"price": 95, "ema9": 95, "rsi14": None}, entry=False) is None
    assert evaluate(tree, {"price": 105, "ema9": 85, "rsi14": None}, entry=False) is False
    config["entry"] = group(group())
    with pytest.raises(ValueError, match="nonempty nested"):
        validate_definition(config)
    node = group(rule("price", "gt", 1))
    for _ in range(6):
        node = group(node)
    config["entry"] = node
    with pytest.raises(ValueError, match="condition group"):
        validate_definition(config)


def test_replacement_waits_for_exit_fill_and_repeats_with_its_own_rules():
    config = strategy_config()
    source = config["legs"][0]
    source["exit"] = group(rule("pnl", "gt", 0))
    source["replacement"] = {
        "side": "buy", "option_type": "PE", "strike": 90, "lots": 1, "expiry": None,
        "entry": group(rule("price", "lt", 80)), "exit": group(rule("pnl", "gt", 0)),
        "max_entries": 2,
    }
    strategy = OptionBuilderStrategy(config)

    def paired(sequence, time, replacement_price):
        current = event(sequence, time, price=90, open=95)
        data = current.data
        data["options"].append({**data["options"][0], "contract": "put-90", "strike": 90,
                                "open": 70, "close": replacement_price})
        return MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))

    state, _ = apply(strategy, paired(1, "09:20", 85), strategy.initial_state())
    assert [(item["leg_id"], item["action"]) for item in state["orders"]] == [("leg-1", "open")]
    state, _ = apply(strategy, paired(2, "09:25", 70), state)
    assert [(item["leg_id"], item["action"]) for item in state["orders"]] == [("leg-1", "close")]
    state, _ = apply(strategy, paired(3, "09:30", 85), state)
    assert state["execution"]["positions"]["leg-1"]["status"] == "closed"
    assert state["orders"] == []
    state, _ = apply(strategy, paired(4, "09:35", 70), state)
    assert [(item["leg_id"], item["action"]) for item in state["orders"]] == [
        ("leg-1~replacement~1", "open")]
    state, _ = apply(strategy, paired(5, "09:40", 90), state)
    assert state["execution"]["positions"]["leg-1~replacement~1"]["quantity"] == 65
    assert state["orders"][0]["action"] == "close"
    state, _ = apply(strategy, paired(6, "09:45", 70), state)
    assert [(item["leg_id"], item["action"]) for item in state["orders"]] == [
        ("leg-1~replacement~2", "open")]
    state, _ = apply(strategy, paired(7, "09:50", 90), state)
    assert state["orders"][0]["action"] == "close"
    state, _ = apply(strategy, paired(8, "09:55", 70), state)
    assert state["orders"] == []
    assert state["execution"]["costs"] == 12
    assert len(state["execution"]["positions"]) == 3
    assert state["execution"]["pnl"] == pytest.approx(state["execution"]["realized"] - 12)
    next_event = event(9, "09:20")
    next_event = MarketEvent(next_event.sequence, next_event.event_id,
                             datetime.fromisoformat("2026-12-22T09:20:00+05:30"),
                             next_event.kind, json_object(next_event.data))
    state, _ = apply(strategy, next_event, state)
    assert state["execution"]["positions"] == {}
    assert [(item["leg_id"], item["action"]) for item in state["orders"]] == [("leg-1", "open")]


@pytest.mark.parametrize("invalid", [0, 21, True, 1.5])
def test_invalid_replacement_limit_is_rejected(invalid):
    config = strategy_config()
    leg = config["legs"][0]
    leg["replacement"] = {key: copy.deepcopy(value) for key, value in leg.items() if key != "id"}
    leg["replacement"]["max_entries"] = invalid
    with pytest.raises(ValueError, match="Replacement limit"):
        validate_definition(config)


def test_replacement_definition_saves_and_reloads_without_changing_legacy_definitions(tmp_path):
    config = strategy_config()
    leg = config["legs"][0]
    legacy = copy.deepcopy(config)
    leg["replacement"] = {key: copy.deepcopy(value) for key, value in leg.items() if key != "id"}
    leg["replacement"]["max_entries"] = 2
    leg["replacement"]["entry"] = group(group(rule("price", "lt", 80)), mode="any")
    definitions = StrategyDefinitions(tmp_path / "definitions.sqlite")
    old = definitions.save(legacy)
    saved = definitions.save(config)
    reopened = StrategyDefinitions(definitions.path).list()["definitions"]
    assert {item["id"]: item["definition"] for item in reopened} == {
        old["id"]: legacy, saved["id"]: config}
    leg["replacement"]["unknown"] = True
    with pytest.raises(ValueError, match="replacement leg fields"):
        validate_definition(config)


def test_replacement_reselects_dynamic_strike_for_each_entry():
    config = strategy_config()
    leg = config["legs"][0]
    leg["exit"] = group(rule("pnl", "gt", 0))
    leg["replacement"] = {key: copy.deepcopy(value) for key, value in leg.items() if key != "id"}
    leg["replacement"].update(side="buy", strike="ATM+0", entry=group(), max_entries=2)
    strategy = OptionBuilderStrategy(config)

    def paired(sequence, time, underlying, opening):
        current = event(sequence, time, price=90, open=opening)
        data = current.data
        data["close"] = underlying
        data["options"].append({**data["options"][0], "contract": "put-90", "strike": 90})
        return MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))

    state, _ = apply(strategy, paired(1, "09:20", 100, 102), strategy.initial_state())
    state, _ = apply(strategy, paired(2, "09:25", 100, 102), state)
    state, _ = apply(strategy, paired(3, "09:30", 100, 102), state)
    assert state["orders"][0]["contract"] == "put-100"
    state, _ = apply(strategy, paired(4, "09:35", 90, 80), state)
    assert state["orders"][0]["action"] == "close"
    state, _ = apply(strategy, paired(5, "09:40", 90, 85), state)
    assert state["orders"][0]["contract"] == "put-90"


def auto_config(limit=2, option_type="CE"):
    config = strategy_config()
    leg = config["legs"][0]
    leg.update(option_type=option_type, strike="DELTA=0.5",
               entry=group(rule("price", "lt", 80)),
               exit=group(rule("delta", "ge" if option_type == "CE" else "le",
                               0.7 if option_type == "CE" else -0.7)),
               auto_renew={"max_renewals": limit})
    return config


def auto_event(sequence, time, first_delta, second_delta, *, first_price=70, second_price=70,
               first_open=70, second_open=70, option_type="CE"):
    current = event(sequence, time)
    data = current.data
    template = data["options"][0]
    data["options"] = [
        {**template, "contract": f"{option_type}-100", "option_type": option_type,
         "strike": 100, "delta": first_delta, "close": first_price, "open": first_open},
        {**template, "contract": f"{option_type}-90", "option_type": option_type,
         "strike": 90, "delta": second_delta, "close": second_price, "open": second_open},
    ]
    return MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))


@pytest.mark.parametrize("option_type,sign", [("CE", 1), ("PE", -1)])
def test_auto_renew_reselects_delta_contract_and_reuses_conditions(option_type, sign):
    strategy = OptionBuilderStrategy(auto_config(option_type=option_type))
    def candle(sequence, time, first, second, **kwargs):
        return auto_event(sequence, time, sign * first, sign * second, option_type=option_type, **kwargs)

    state, _ = apply(strategy, candle(1, "09:20", .49, .3), strategy.initial_state())
    assert [(order["leg_id"], order["contract"]) for order in state["orders"]] == [("leg-1", f"{option_type}-100")]
    state, _ = apply(strategy, candle(2, "09:25", .7, .5), state)
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-1", "close")]
    state, _ = apply(strategy, candle(3, "09:30", .7, .5, second_price=90), state)
    assert state["execution"]["positions"]["leg-1"]["status"] == "closed"
    assert state["orders"] == []
    state, _ = apply(strategy, candle(4, "09:35", .7, .5), state)
    assert [(order["leg_id"], order["contract"]) for order in state["orders"]] == [
        ("leg-1~renewal~1", f"{option_type}-90")]
    state, _ = apply(strategy, candle(5, "09:40", .49, .7), state)
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-1~renewal~1", "close")]
    state, _ = apply(strategy, candle(6, "09:45", .49, .7), state)
    assert [(order["leg_id"], order["contract"]) for order in state["orders"]] == [
        ("leg-1~renewal~2", f"{option_type}-100")]


@pytest.mark.parametrize("limit", [1, 25])
def test_auto_renew_obeys_session_limit_and_resets_next_day(limit):
    strategy = OptionBuilderStrategy(auto_config(limit))
    start = datetime.fromisoformat("2026-12-21T09:20:00+05:30")
    state, _ = apply(strategy, auto_event(1, "09:20", .49, .3), strategy.initial_state())
    for iteration in range(limit + 1):
        sequence = 2 + iteration * 2
        closing = (start + timedelta(minutes=5 * (sequence - 1))).strftime("%H:%M")
        entry = (start + timedelta(minutes=5 * sequence)).strftime("%H:%M")
        state, _ = apply(strategy, auto_event(sequence, closing, .7, .3), state)
        assert state["orders"][0]["action"] == "close"
        state, _ = apply(strategy, auto_event(sequence + 1, entry, .49, .3), state)
        assert [order["leg_id"] for order in state["orders"]] == (
            [f"leg-1~renewal~{iteration + 1}"] if iteration < limit else [])
    assert len(state["execution"]["positions"]) == limit + 1
    current = auto_event(2 * limit + 4, "09:20", .49, .3)
    next_day = MarketEvent(current.sequence, current.event_id, current.as_of + timedelta(days=1),
                           current.kind, json_object(current.data))
    state, _ = apply(strategy, next_day, state)
    assert list(state["execution"]["positions"]) == []
    assert [order["leg_id"] for order in state["orders"]] == ["leg-1"]


@pytest.mark.parametrize("invalid", [0, 26, -1, True, 1.5, None])
def test_invalid_auto_renew_limit_is_rejected(invalid):
    config = auto_config()
    config["legs"][0]["auto_renew"]["max_renewals"] = invalid
    with pytest.raises(ValueError, match="Auto-renew limit"):
        validate_definition(config)


def test_auto_renew_definition_roundtrip_and_modes_are_exclusive(tmp_path):
    config = auto_config(25)
    definitions = StrategyDefinitions(tmp_path / "auto.sqlite")
    saved = definitions.save(config)
    assert StrategyDefinitions(definitions.path).list()["definitions"] == [saved]
    leg = config["legs"][0]
    leg["replacement"] = {key: copy.deepcopy(value) for key, value in leg.items()
                          if key not in ("id", "auto_renew")}
    leg["replacement"]["max_entries"] = 1
    with pytest.raises(ValueError, match="option leg fields"):
        validate_definition(config)
    del leg["replacement"]
    leg["replacement_chain"] = {"max_stages": 1, "stages": []}
    with pytest.raises(ValueError, match="option leg fields"):
        validate_definition(config)
    del leg["replacement_chain"]
    leg["auto_renew"]["extra"] = 1
    with pytest.raises(ValueError, match="auto-renew fields"):
        validate_definition(config)


def test_auto_renew_waits_when_delta_is_missing_and_missing_fills_fail():
    strategy = OptionBuilderStrategy(auto_config())
    state, _ = apply(strategy, auto_event(1, "09:20", .49, .3), strategy.initial_state())
    state, _ = apply(strategy, auto_event(2, "09:25", .7, .5), state)
    with pytest.raises(ValueError, match="opening price"):
        apply(strategy, auto_event(3, "09:30", .7, .5, first_open=None), state)
    state, decision = apply(strategy, auto_event(3, "09:30", None, None), state)
    assert state["orders"] == []
    assert "no delta" in decision.reason
    state, _ = apply(strategy, auto_event(4, "09:35", .7, .5), state)
    assert state["orders"][0]["contract"] == "CE-90"
    with pytest.raises(ValueError, match="opening price"):
        apply(strategy, auto_event(5, "09:40", .7, .5, second_open=None), state)


def test_auto_renew_missing_exit_delta_does_not_close_or_renew():
    strategy = OptionBuilderStrategy(auto_config())
    state, _ = apply(strategy, auto_event(1, "09:20", .49, .3), strategy.initial_state())
    state, decision = apply(strategy, auto_event(2, "09:25", None, .5), state)
    assert state["execution"]["positions"]["leg-1"]["status"] == "open"
    assert state["orders"] == []
    assert "waiting for leg-1 exit input" in decision.reason.lower()
    assert decision.action == "observe"
    assert decision.to_dict()["details"]["issues"] == []
    assert decision.to_dict()["details"]["waiting"]


def test_auto_renew_legs_progress_independently():
    config = auto_config()
    second_leg = copy.deepcopy(config["legs"][0])
    second_leg.update(id="leg-2", option_type="PE", exit=group(rule("delta", "le", -.7)))
    config["legs"].append(second_leg)
    strategy = OptionBuilderStrategy(config)

    def paired(sequence, time, call_delta):
        current = auto_event(sequence, time, call_delta, .3)
        data = current.data
        data["options"].append({**data["options"][0], "contract": "PE-100", "option_type": "PE", "delta": -.5})
        return MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))

    state, _ = apply(strategy, paired(1, "09:20", .49), strategy.initial_state())
    assert {order["leg_id"] for order in state["orders"]} == {"leg-1", "leg-2"}
    state, _ = apply(strategy, paired(2, "09:25", .7), state)
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-1", "close")]
    state, _ = apply(strategy, paired(3, "09:30", .49), state)
    assert [order["leg_id"] for order in state["orders"]] == ["leg-1~renewal~1"]
    assert state["execution"]["positions"]["leg-2"]["status"] == "open"


@pytest.mark.parametrize("halt", ["close_all", "overall", "scheduled", "daily"])
def test_auto_renew_does_not_override_halts(halt):
    config = auto_config()
    if halt == "close_all":
        config["remaining_action"] = "close_all"
    elif halt == "overall":
        config["exit"] = group(rule("time", "ge", "09:30"))
    elif halt == "daily":
        config["daily_target"] = 1
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, auto_event(1, "09:20", .49, .3), strategy.initial_state())
    state, _ = apply(strategy, auto_event(2, "09:25", .7, .3), state)
    time = "15:20" if halt == "scheduled" else "09:30"
    state, _ = apply(strategy, auto_event(3, time, .7, .5, first_open=65), state)
    assert state["halted"]
    assert not any(order["action"] == "open" for order in state["orders"])
    assert not any("~renewal~" in key for key in state["execution"]["positions"])


def test_auto_renew_journal_replays_exit_fill_without_duplicate_orders(tmp_path):
    strategy = OptionBuilderStrategy(auto_config())
    path = tmp_path / "auto.sqlite"
    journal = ResearchJournal(path)
    journal.open_run("auto", ResearchRunner.profile_for(strategy, {"kind": "historical_options"}),
                     strategy.initial_state())
    state = strategy.initial_state()
    for current in (auto_event(1, "09:20", .49, .3), auto_event(2, "09:25", .7, .5)):
        execution = journal.execute("auto", "source", current,
                                    lambda previous, orders, cfg: advance_simulation(current, previous, orders, cfg))
        prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                               json_object({**current.data, "execution": execution}))
        decision = strategy.on_event(prepared, state)
        journal.commit("auto", current.sequence - 1, "source", prepared, decision)
        state = decision.to_dict()["state"]
    current = auto_event(3, "09:30", .7, .5)
    execution = journal.execute("auto", "source", current,
                                lambda previous, orders, cfg: advance_simulation(current, previous, orders, cfg))
    reopened = ResearchJournal(path)
    restored = reopened.execute("auto", "source", current,
                                lambda *_: pytest.fail("A committed exit fill must not be repeated"))
    assert restored == execution
    prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                           json_object({**current.data, "execution": restored}))
    decision = strategy.on_event(prepared, state)
    assert [order["leg_id"] for order in decision.to_dict()["state"]["orders"]] == ["leg-1~renewal~1"]
    reopened.commit("auto", 2, "source", prepared, decision)
    assert reopened.snapshot("auto")["strategy_state"] == decision.to_dict()["state"]


def linked_config(policy="original", *, follower_mode="auto"):
    config = auto_config()
    follower = copy.deepcopy(auto_config(option_type="PE")["legs"][0])
    follower["id"] = "leg-2"
    if follower_mode == "none":
        del follower["auto_renew"]
    elif follower_mode == "chain":
        del follower["auto_renew"]
        stage = {key: copy.deepcopy(value) for key, value in follower.items() if key != "id"}
        follower["replacement_chain"] = {"max_stages": 2, "stages": [
            {**copy.deepcopy(stage), "side": "buy", "max_entries": 1},
            {**copy.deepcopy(stage), "side": "buy", "max_entries": 1},
        ]}
    config["legs"].append(follower)
    config["leg_links"] = [{"leader": "leg-1", "follower": "leg-2", "follower_policy": policy}]
    return config


def linked_event(sequence, time, call=(.49, .3), put=(-.49, -.3), *, put_second_price=70):
    current = auto_event(sequence, time, *call)
    data = current.data
    data["options"].extend([
        {**data["options"][0], "contract": "PE-100", "option_type": "PE", "delta": put[0]},
        {**data["options"][1], "contract": "PE-90", "option_type": "PE", "delta": put[1],
         "close": put_second_price},
    ])
    return MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))


@pytest.mark.parametrize("follower_mode", ["none", "auto", "chain"])
def test_linked_legs_close_and_renew_together_using_original_settings(follower_mode):
    strategy = OptionBuilderStrategy(linked_config(follower_mode=follower_mode))
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    assert {order["leg_id"] for order in state["orders"]} == {"leg-1", "leg-2"}
    state, _ = apply(strategy, linked_event(2, "09:25", call=(.7, .5)), state)
    assert {(order["leg_id"], order["action"]) for order in state["orders"]} == {
        ("leg-1", "close"), ("leg-2", "close")}
    state, _ = apply(strategy, linked_event(3, "09:30", call=(.7, .5), put=(-.7, -.5),
                                            put_second_price=90), state)
    assert state["orders"] == []
    state, _ = apply(strategy, linked_event(4, "09:35", call=(.7, .5), put=(-.7, -.5)), state)
    assert {order["contract"] for order in state["orders"]} == {"CE-90", "PE-90"}
    follower = next(order for order in state["orders"] if order["contract"] == "PE-90")
    assert follower["quantity"] < 0
    if follower_mode == "chain":
        assert follower["leg_id"] == "leg-2~stage~1~entry~1"
    state, _ = apply(strategy, linked_event(5, "09:40", call=(.7, .5), put=(-.7, -.7)), state)
    assert follower["leg_id"] in {order["leg_id"] for order in state["orders"]}
    assert state["execution"]["costs"] == 12
    open_pnl = sum(position["pnl"] + position["entry_fee"] for position in
                   state["execution"]["positions"].values() if position["status"] == "open")
    assert state["execution"]["pnl"] == pytest.approx(
        state["execution"]["realized"] + open_pnl - state["execution"]["costs"])


def test_linked_follower_independently_renews_until_leader_triggers():
    strategy = OptionBuilderStrategy(linked_config(policy="next"))
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25", put=(-.7, -.5)), state)
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-2", "close")]
    state, _ = apply(strategy, linked_event(3, "09:30", put=(-.7, -.5)), state)
    assert [order["leg_id"] for order in state["orders"]] == ["leg-2~renewal~1"]
    state, _ = apply(strategy, linked_event(4, "09:35", call=(.7, .5), put=(-.7, -.5)), state)
    assert {(order["leg_id"], order["action"]) for order in state["orders"]} == {
        ("leg-1", "close"), ("leg-2~renewal~1", "close")}
    state, _ = apply(strategy, linked_event(5, "09:40", call=(.7, .5), put=(-.7, -.5)), state)
    assert {order["leg_id"] for order in state["orders"]} == {"leg-1~renewal~1", "leg-2~renewal~2"}


@pytest.mark.parametrize("policy,side", [("original", "sell"), ("next", "buy")])
def test_linked_follower_policy_consumes_chain_slot(policy, side):
    strategy = OptionBuilderStrategy(linked_config(policy, follower_mode="chain"))
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25", call=(.7, .5)), state)
    state, _ = apply(strategy, linked_event(3, "09:30", call=(.7, .5), put=(-.7, -.5)), state)
    order = next(order for order in state["orders"] if order["leg_id"].startswith("leg-2~"))
    assert order["leg_id"] == "leg-2~stage~1~entry~1"
    assert (order["quantity"] > 0) == (side == "buy")
    state, _ = apply(strategy, linked_event(4, "09:35", put=(-.7, -.7)), state)
    assert [order["leg_id"] for order in state["orders"]] == ["leg-2~stage~1~entry~1"]
    state, _ = apply(strategy, linked_event(5, "09:40", put=(-.7, -.5)), state)
    assert [order["leg_id"] for order in state["orders"]] == ["leg-2~stage~2~entry~1"]


def test_linked_pair_stops_reentry_when_either_limit_is_exhausted():
    config = linked_config()
    config["legs"][1]["auto_renew"]["max_renewals"] = 1
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25", call=(.7, .5)), state)
    state, _ = apply(strategy, linked_event(3, "09:30", call=(.7, .5), put=(-.7, -.5)), state)
    assert len(state["orders"]) == 2
    state, _ = apply(strategy, linked_event(4, "09:35", call=(.7, .7)), state)
    assert {order["action"] for order in state["orders"]} == {"close"}
    state, _ = apply(strategy, linked_event(5, "09:40", call=(.7, .5), put=(-.7, -.5)), state)
    assert state["orders"] == []
    current = linked_event(6, "09:20")
    next_day = MarketEvent(current.sequence, current.event_id, current.as_of + timedelta(days=1),
                           current.kind, json_object(current.data))
    state, _ = apply(strategy, next_day, state)
    assert {order["leg_id"] for order in state["orders"]} == {"leg-1", "leg-2"}


def test_linked_initial_entry_waits_for_both_and_unlinked_leg_is_independent():
    config = linked_config()
    third = copy.deepcopy(config["legs"][0])
    third.update(id="leg-3", exit=group())
    del third["auto_renew"]
    config["legs"].append(third)
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, linked_event(1, "09:20", put=(-.3, -.5), put_second_price=90),
                     strategy.initial_state())
    assert [order["leg_id"] for order in state["orders"]] == ["leg-3"]
    state, _ = apply(strategy, linked_event(2, "09:25"), state)
    assert {order["leg_id"] for order in state["orders"]} == {"leg-1", "leg-2"}
    state, _ = apply(strategy, linked_event(3, "09:30", call=(.7, .5)), state)
    assert {order["leg_id"] for order in state["orders"]} == {"leg-1", "leg-2"}
    assert state["execution"]["positions"]["leg-3"]["status"] == "open"


def test_linked_disjoint_pairs_remain_independent():
    config = linked_config()
    leader = copy.deepcopy(config["legs"][1])
    leader["id"] = "leg-3"
    follower = copy.deepcopy(config["legs"][0])
    follower.update(id="leg-4", exit=group())
    config["legs"].extend([leader, follower])
    config["leg_links"].append({"leader": "leg-3", "follower": "leg-4", "follower_policy": "original"})
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    assert {order["leg_id"] for order in state["orders"]} == {"leg-1", "leg-2", "leg-3", "leg-4"}
    state, _ = apply(strategy, linked_event(2, "09:25", call=(.7, .5)), state)
    assert {(order["leg_id"], order["action"]) for order in state["orders"]} == {
        ("leg-1", "close"), ("leg-2", "close")}
    assert all(state["execution"]["positions"][leg]["status"] == "open" for leg in ("leg-3", "leg-4"))


@pytest.mark.parametrize("trigger", ["leader", "follower", "both"])
def test_linked_either_exit_closes_both_without_renewal(trigger):
    config = linked_config()
    config["leg_links"][0]["mode"] = "either_exit"
    third = copy.deepcopy(config["legs"][0])
    third.update(id="leg-3", exit=group())
    config["legs"].append(third)
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(
        2, "09:25", call=(.7, .5) if trigger in ("leader", "both") else (.49, .3),
        put=(-.7, -.5) if trigger in ("follower", "both") else (-.49, -.3)), state)
    assert {(order["leg_id"], order["action"]) for order in state["orders"]} == {
        ("leg-1", "close"), ("leg-2", "close")}
    state, _ = apply(strategy, linked_event(3, "09:30"), state)
    assert state["orders"] == []
    assert state["execution"]["positions"]["leg-3"]["status"] == "open"
    state, _ = apply(strategy, linked_event(4, "09:35"), state)
    assert state["orders"] == []
    state, _ = apply(strategy, linked_event(5, "15:20"), state)
    state, _ = apply(strategy, linked_event(6, "15:25"), state)
    current = linked_event(7, "09:20")
    next_day = MarketEvent(current.sequence, current.event_id, current.as_of + timedelta(days=1),
                           current.kind, json_object(current.data))
    state, _ = apply(strategy, next_day, state)
    assert {order["leg_id"] for order in state["orders"]} == {"leg-1", "leg-2", "leg-3"}


def either_renew_config(limit=3):
    config = linked_config()
    for leg in config["legs"]:
        del leg["auto_renew"]
    config["leg_links"][0].update(mode="either_renew", max_renewals=limit)
    return config


@pytest.mark.parametrize("mode", ["leader", "either_renew"])
def test_linked_journal_preserves_exit_cause_through_delayed_renewal_and_reopen(tmp_path, mode):
    strategy = OptionBuilderStrategy(linked_config() if mode == "leader" else either_renew_config())
    path = tmp_path / "linked.sqlite"
    journal = ResearchJournal(path)
    journal.open_run("linked", ResearchRunner.profile_for(strategy, {"kind": "historical_options"}),
                     strategy.initial_state())
    candles = [
        linked_event(1, "09:20"),
        linked_event(2, "09:25", call=(.7, .5)),
        linked_event(3, "09:30", call=(.7, .5), put=(-.7, -.5), put_second_price=90),
        linked_event(4, "09:35", call=(.7, .5), put=(-.7, -.5)),
        linked_event(5, "09:40", call=(.5, .5), put=(-.5, -.5)),
    ]
    for current in candles:
        journal = ResearchJournal(path)
        state = journal.snapshot("linked")["strategy_state"]
        execution = journal.execute("linked", "source", current,
                                    lambda previous, orders, cfg: advance_simulation(current, previous, orders, cfg))
        prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                               json_object({**current.data, "execution": execution}))
        decision = strategy.on_event(prepared, state)
        journal.commit("linked", current.sequence - 1, "source", prepared, decision)
    rows = ResearchJournal(path).decisions("linked")
    exits = {order["leg_id"]: order for order in rows[1]["decision"]["details"]["signals"]}
    assert exits["leg-1"]["link_context"]["kind"] == "own_exit"
    cause = exits["leg-2"]["link_context"]
    assert cause["kind"] == "linked_exit"
    assert cause["trigger_leg"] == "leg-1"
    assert cause["trigger_order_id"] == exits["leg-1"]["id"]
    assert cause["trigger_reason"] == exits["leg-1"]["reason"]
    assert cause["trigger_at"] == candles[1].as_of.isoformat()
    assert cause["previous_leg_ids"] == ["leg-1", "leg-2"]
    assert cause["cycle"] == 0
    assert rows[2]["decision"]["details"]["signals"] == []
    entries = rows[3]["decision"]["details"]["signals"]
    assert len(entries) == 2
    for order in entries:
        context = order["link_context"]
        assert context == {**cause, "kind": "linked_renewal", "cycle": 1}
    positions = ResearchJournal(path).snapshot("linked")["strategy_state"]["execution"]["positions"]
    assert positions["leg-2"]["exit_link"] == cause
    for order in entries:
        assert positions[order["leg_id"]]["entry_link"] == order["link_context"]
    assert all(fill["link_context"]["cycle"] == 1 for fill in rows[4]["event"]["data"]["execution"]["fills"])


def test_linked_exit_provenance_is_scoped_to_each_pair():
    config = linked_config()
    leader = copy.deepcopy(config["legs"][1])
    leader["id"] = "leg-3"
    follower = copy.deepcopy(config["legs"][0])
    follower.update(id="leg-4", exit=group())
    config["legs"][1]["exit"] = group()
    config["legs"].extend([leader, follower])
    config["leg_links"].append({"leader": "leg-3", "follower": "leg-4", "follower_policy": "original"})
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25", call=(.7, .5), put=(-.7, -.5)), state)
    exits = {order["leg_id"]: order for order in state["orders"]}
    assert exits["leg-4"]["trigger_leg"] == "leg-3"
    assert exits["leg-4"]["link_context"]["trigger_order_id"] == exits["leg-3"]["id"]
    assert exits["leg-2"]["link_context"]["trigger_order_id"] == exits["leg-1"]["id"]


@pytest.mark.parametrize("mode", ["leader", "either_renew"])
def test_legacy_linked_renewal_does_not_invent_a_trigger(mode):
    strategy = OptionBuilderStrategy(linked_config() if mode == "leader" else either_renew_config())
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25", call=(.7, .5)), state)
    del state["links"]["leg-1"]["renewal_cause"]
    for order in state["orders"]:
        order.pop("link_context", None)
    state, _ = apply(strategy, linked_event(3, "09:30", call=(.7, .5), put=(-.7, -.5)), state)
    assert len(state["orders"]) == 2
    for order in state["orders"]:
        assert order["link_context"]["kind"] == "linked_renewal"
        assert order["link_context"]["cycle"] == 1
        assert order["link_context"]["trigger_leg"] is None
        assert order["link_context"]["trigger_order_id"] is None


@pytest.mark.parametrize("mode", ["leader", "either_renew"])
def test_linked_cycle_profit_target_resets_and_daily_loss_remains(mode):
    config = linked_config() if mode == "leader" else either_renew_config()
    config.update(daily_target=1500, daily_loss=1500, fee_per_order=0, slippage_bps=0)
    config["leg_links"][0]["cycle_profit_target"] = True
    for leg in config["legs"]:
        leg.update(side="buy", entry=group(), exit=group())
    strategy = OptionBuilderStrategy(config)

    def candle(sequence, time, opening, closing):
        current = linked_event(sequence, time)
        data = current.data
        for quote in data["options"]:
            quote.update(open=opening, close=closing)
        return MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))

    state, _ = apply(strategy, candle(1, "09:20", 70, 70), strategy.initial_state())
    state, _ = apply(strategy, candle(2, "09:25", 70, 82), state)
    assert not state["halted"]
    assert len(state["orders"]) == 2
    assert all(order["action"] == "close" and "cycle profit target" in order["reason"]
               for order in state["orders"])
    assert all(order["link_context"]["kind"] == "cycle_target" for order in state["orders"])
    state, _ = apply(strategy, candle(3, "09:30", 82, 70), state)
    assert state["execution"]["daily_pnl"] == pytest.approx(1560)
    assert {order["action"] for order in state["orders"]} == {"open"}
    state, _ = apply(strategy, candle(4, "09:35", 70, 70), state)
    assert state["execution"]["daily_pnl"] == pytest.approx(1560)
    assert state["orders"] == []
    state, _ = apply(strategy, candle(5, "09:40", 70, 82), state)
    assert len(state["orders"]) == 2
    assert all(order["action"] == "close" for order in state["orders"])
    state, _ = apply(strategy, candle(6, "09:45", 82, 70), state)
    assert state["execution"]["daily_pnl"] == pytest.approx(3120)
    assert {order["action"] for order in state["orders"]} == {"open"}
    state, _ = apply(strategy, candle(7, "09:50", 70, 30), state)
    assert state["halted"]
    assert "Daily loss limit" in state["halt_reason"]


def test_cycle_profit_target_requires_a_renewing_pair_and_positive_target():
    config = either_renew_config()
    config["leg_links"][0]["cycle_profit_target"] = True
    with pytest.raises(ValueError, match="Cycle profit target"):
        validate_definition(config)
    config["daily_target"] = 1500
    assert validate_definition(config)["leg_links"][0]["cycle_profit_target"]
    config["remaining_action"] = "close_all"
    with pytest.raises(ValueError, match="Cycle profit target"):
        validate_definition(config)
    config["remaining_action"] = "reevaluate"
    config["leg_links"][0].update(mode="either_exit")
    del config["leg_links"][0]["max_renewals"]
    with pytest.raises(ValueError, match="Cycle profit target"):
        validate_definition(config)


def test_linked_cycle_profit_excludes_earlier_leg_exit():
    config = either_renew_config()
    config.update(daily_target=1000, daily_loss=0, fee_per_order=0, slippage_bps=0)
    config["leg_links"][0]["cycle_profit_target"] = True
    for leg in config["legs"]:
        leg.update(side="buy", entry=group())
    config["legs"][1]["exit"] = group()
    strategy = OptionBuilderStrategy(config)

    def candle(sequence, time, opening, closing, call=(.49, .3)):
        current = linked_event(sequence, time, call=call)
        data = current.data
        for quote in data["options"]:
            quote.update(open=opening, close=closing)
        return MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))

    state, _ = apply(strategy, candle(1, "09:20", 70, 70), strategy.initial_state())
    state, _ = apply(strategy, candle(2, "09:25", 70, 75, call=(.7, .3)), state)
    assert {order["action"] for order in state["orders"]} == {"close"}
    state, _ = apply(strategy, candle(3, "09:30", 75, 70), state)
    assert state["execution"]["daily_pnl"] == pytest.approx(650)
    state, _ = apply(strategy, candle(4, "09:35", 70, 74), state)
    assert state["execution"]["daily_pnl"] == pytest.approx(1170)
    assert state["orders"] == []
    state, _ = apply(strategy, candle(5, "09:40", 70, 78), state)
    assert {order["action"] for order in state["orders"]} == {"close"}


@pytest.mark.parametrize("trigger", ["leader", "follower", "both"])
def test_either_leg_renews_pair_until_pair_limit(trigger):
    strategy = OptionBuilderStrategy(either_renew_config())
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    assert {order["leg_id"] for order in state["orders"]} == {"leg-1", "leg-2"}
    for cycle in range(4):
        sequence = cycle * 2 + 2
        active = 100 if cycle % 2 == 0 else 90
        call = ((.7, .5) if active == 100 else (.5, .7)) if trigger in ("leader", "both") else (.5, .5)
        put = ((-.7, -.5) if active == 100 else (-.5, -.7)) if trigger in ("follower", "both") else (-.5, -.5)
        time = (datetime(2026, 12, 21, 9, 15) + timedelta(minutes=5 * sequence)).strftime("%H:%M")
        state, _ = apply(strategy, linked_event(sequence, time, call=call, put=put), state)
        assert {order["action"] for order in state["orders"]} == {"close"}
        assert len(state["orders"]) == 2
        trigger_id = f"leg-{'2' if trigger == 'follower' else '1'}" + (f"~pair~{cycle}" if cycle else "")
        assert all(order["link_context"]["cycle"] == cycle for order in state["orders"])
        sequence += 1
        time = (datetime(2026, 12, 21, 9, 15) + timedelta(minutes=5 * sequence)).strftime("%H:%M")
        state, _ = apply(strategy, linked_event(sequence, time, call=call, put=put), state)
        if cycle < 3:
            assert {order["leg_id"] for order in state["orders"]} == {
                f"leg-1~pair~{cycle + 1}", f"leg-2~pair~{cycle + 1}"}
            assert {order["action"] for order in state["orders"]} == {"open"}
            assert all(order["link_context"]["cycle"] == cycle + 1
                       and order["link_context"]["trigger_leg"] == trigger_id for order in state["orders"])
        else:
            assert state["orders"] == []


def test_either_leg_renewal_preserves_its_limit_and_rejects_conflicting_leg_renewals():
    config = either_renew_config()
    assert validate_definition(config)["leg_links"][0]["max_renewals"] == 3
    config["legs"][0]["auto_renew"] = {"max_renewals": 1}
    with pytest.raises(ValueError, match="pair renewal"):
        validate_definition(config)
    del config["legs"][0]["auto_renew"]
    config["leg_links"][0]["max_renewals"] = 0
    with pytest.raises(ValueError, match="Pair renewal"):
        validate_definition(config)


@pytest.mark.parametrize("halt", ["close_all", "overall", "scheduled", "daily"])
def test_either_leg_renewal_respects_global_halts(halt):
    config = either_renew_config()
    if halt == "close_all":
        config["remaining_action"] = "close_all"
    elif halt == "overall":
        config["exit"] = group(rule("time", "ge", "09:30"))
    elif halt == "daily":
        config["daily_loss"] = 1
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25", call=(.7, .5)), state)
    time = "15:20" if halt == "scheduled" else "09:30"
    state, _ = apply(strategy, linked_event(3, time, call=(.7, .5), put=(-.7, -.5)), state)
    assert state["halted"]
    assert not any(order["action"] == "open" for order in state["orders"])
    assert all(position["status"] == "closed" for position in state["execution"]["positions"].values())


def test_either_leg_renewal_resets_next_session_and_leaves_other_legs_alone():
    config = either_renew_config(limit=1)
    third = copy.deepcopy(config["legs"][0])
    third.update(id="leg-3", exit=group())
    config["legs"].append(third)
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25", put=(-.7, -.5)), state)
    assert {order["leg_id"] for order in state["orders"]} == {"leg-1", "leg-2"}
    assert state["execution"]["positions"]["leg-3"]["status"] == "open"
    state, _ = apply(strategy, linked_event(3, "09:30", put=(-.7, -.5)), state)
    state, _ = apply(strategy, linked_event(4, "09:35", put=(-.7, -.7)), state)
    state, _ = apply(strategy, linked_event(5, "09:40"), state)
    assert state["links"]["leg-1"]["phase"] == "stopped"
    state, _ = apply(strategy, linked_event(6, "15:20"), state)
    state, _ = apply(strategy, linked_event(7, "15:25"), state)
    current = linked_event(8, "09:20")
    next_day = MarketEvent(current.sequence, current.event_id, current.as_of + timedelta(days=1),
                           current.kind, json_object(current.data))
    state, _ = apply(strategy, next_day, state)
    assert {order["leg_id"] for order in state["orders"]} == {"leg-1", "leg-2", "leg-3"}
    assert state["links"]["leg-1"]["renewals"] == 0
    assert all(order["link_context"]["cycle"] == 0 and order["link_context"]["trigger_leg"] is None
               for order in state["orders"] if order["leg_id"] in ("leg-1", "leg-2"))


def test_either_leg_exit_closes_pair_when_partner_exit_input_is_missing():
    strategy = OptionBuilderStrategy(either_renew_config())
    state, decision = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    assert decision.to_dict()["details"]["waiting"] == []
    state, decision = apply(strategy, linked_event(2, "09:25", call=(None, None), put=(-.7, -.5)), state)
    assert {(order["leg_id"], order["action"]) for order in state["orders"]} == {
        ("leg-1", "close"), ("leg-2", "close")}
    assert decision.action == "observe"
    assert "leg-1 exit input" in decision.reason


def test_either_leg_renewal_releases_unfilled_reservation_and_reuses_cycle():
    strategy = OptionBuilderStrategy(either_renew_config())
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25", call=(.7, .5)), state)
    state, _ = apply(strategy, linked_event(3, "09:30", call=(.7, .5), put=(-.7, -.5)), state)
    assert state["links"]["leg-1"]["reserved"] == 1
    current = linked_event(4, "09:35", call=(None, None))
    execution = copy.deepcopy(state["execution"])
    execution["pending"] = []
    prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                           json_object({**current.data, "execution": execution}))
    state = strategy.on_event(prepared, state).to_dict()["state"]
    assert state["links"]["leg-1"]["reserved"] is None
    assert state["links"]["leg-1"]["renewals"] == 0
    assert state["orders"] == []
    state, _ = apply(strategy, linked_event(5, "09:40", call=(.7, .5), put=(-.7, -.5)), state)
    assert {order["leg_id"] for order in state["orders"]} == {"leg-1~pair~1", "leg-2~pair~1"}


def test_either_leg_renewal_counts_first_fill_and_cancels_pending_partner():
    config = either_renew_config(limit=1)
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25", call=(.7, .5)), state)
    state, _ = apply(strategy, linked_event(3, "09:30", call=(.7, .5), put=(-.7, -.5)), state)
    call, put = state["orders"]
    current = linked_event(4, "09:35", call=(.5, .7))
    execution = advance_simulation(current, state["execution"], [call], config)
    execution["pending"] = [put]
    prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                           json_object({**current.data, "execution": execution}))
    state = OptionBuilderStrategy(config).on_event(prepared, copy.deepcopy(state)).to_dict()["state"]
    assert state["links"]["leg-1"]["renewals"] == 1
    assert state["links"]["leg-1"]["reserved"] is None
    assert {(order["leg_id"], order["action"]) for order in state["orders"]} == {
        ("leg-1~pair~1", "close"), ("leg-2~pair~1", "cancel")}
    state, _ = apply(strategy, linked_event(5, "09:40"), state)
    assert state["orders"] == []
    assert state["links"]["leg-1"]["phase"] == "stopped"


def test_either_leg_renewal_closes_partial_pair_when_other_entry_is_cancelled():
    config = either_renew_config(limit=1)
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25", call=(.7, .5)), state)
    state, _ = apply(strategy, linked_event(3, "09:30", call=(.7, .5), put=(-.7, -.5)), state)
    current = linked_event(4, "09:35")
    execution = advance_simulation(current, state["execution"], [state["orders"][0]], config)
    prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                           json_object({**current.data, "execution": execution}))
    state = strategy.on_event(prepared, state).to_dict()["state"]
    assert state["links"]["leg-1"]["renewals"] == 1
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-1~pair~1", "close")]
    state, _ = apply(strategy, linked_event(5, "09:40"), state)
    assert state["orders"] == []
    assert state["links"]["leg-1"]["phase"] == "stopped"


def test_either_leg_renewal_requires_both_inputs_and_fails_on_missing_fill():
    strategy = OptionBuilderStrategy(either_renew_config())
    state, decision = apply(strategy, linked_event(1, "09:20", call=(None, None)), strategy.initial_state())
    assert state["orders"] == []
    assert "no delta" in decision.reason
    state, _ = apply(strategy, linked_event(2, "09:25"), state)
    current = linked_event(3, "09:30")
    data = current.data
    next(quote for quote in data["options"] if quote["contract"] == "PE-100")["open"] = None
    missing = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))
    with pytest.raises(ValueError, match="opening price"):
        apply(strategy, missing, state)


def test_linked_either_exit_does_not_require_renewal_configuration():
    config = linked_config(follower_mode="none")
    del config["legs"][0]["auto_renew"]
    config["leg_links"][0]["mode"] = "either_exit"
    assert validate_definition(config)["leg_links"][0]["mode"] == "either_exit"
    config["leg_links"][0]["follower_policy"] = "next"
    with pytest.raises(ValueError, match="mode or follower policy"):
        validate_definition(config)
    config["leg_links"][0].update(mode="invalid", follower_policy="original")
    with pytest.raises(ValueError, match="mode or follower policy"):
        validate_definition(config)


def test_linked_either_exit_cancels_pending_other_leg_entry():
    config = linked_config()
    config["leg_links"][0]["mode"] = "either_exit"
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25"), state)
    execution = copy.deepcopy(state["execution"])
    execution["positions"]["leg-1"]["status"] = "closed"
    execution["pending"] = [{"id": "2:leg-1~renewal~1:open", "leg_id": "leg-1~renewal~1",
                             "contract": "CE-90", "action": "open", "quantity": -65,
                             "signal_at": "2026-12-21T09:25:00+05:30"}]
    current = linked_event(3, "09:30", put=(-.7, -.5))
    prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                           json_object({**current.data, "execution": execution}))
    decision = strategy.on_event(prepared, state).to_dict()
    assert {(order["leg_id"], order["action"]) for order in decision["state"]["orders"]} == {
        ("leg-1~renewal~1", "cancel"), ("leg-2", "close")}
    assert decision["state"]["links"]["leg-1"]["phase"] == "stopped"


def test_linked_pair_waits_when_entry_delta_is_missing():
    strategy = OptionBuilderStrategy(linked_config())
    state, decision = apply(strategy, linked_event(1, "09:20", call=(None, None)), strategy.initial_state())
    assert state["orders"] == []
    assert "no delta" in decision.reason


@pytest.mark.parametrize("change", [
    [{"leader": "leg-1", "follower": "missing", "follower_policy": "original"}],
    [{"leader": "leg-1", "follower": "leg-1", "follower_policy": "original"}],
    [{"leader": "leg-1", "follower": "leg-2", "follower_policy": "invalid"}],
    [{"leader": "leg-1", "follower": "leg-2", "follower_policy": "original", "extra": True}],
    [{"leader": "leg-1", "follower": "leg-2", "follower_policy": "original"},
     {"leader": "leg-2", "follower": "leg-1", "follower_policy": "original"}],
])
def test_invalid_linked_definitions_are_rejected(change):
    config = linked_config()
    config["leg_links"] = change
    with pytest.raises(ValueError):
        validate_definition(config)


def test_linked_definition_requires_supported_renewal_modes():
    config = linked_config(policy="next", follower_mode="none")
    with pytest.raises(ValueError, match="follower needs"):
        validate_definition(config)
    config = linked_config()
    del config["legs"][0]["auto_renew"]
    with pytest.raises(ValueError, match="leader needs"):
        validate_definition(config)


@pytest.mark.parametrize("halt", ["close_all", "overall", "scheduled", "daily"])
def test_linked_pair_respects_global_halts(halt):
    config = linked_config()
    if halt == "close_all":
        config["remaining_action"] = "close_all"
    elif halt == "overall":
        config["exit"] = group(rule("time", "ge", "09:30"))
    elif halt == "daily":
        config["daily_loss"] = 1
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25", call=(.7, .5)), state)
    time = "15:20" if halt == "scheduled" else "09:30"
    state, _ = apply(strategy, linked_event(3, time, call=(.7, .5), put=(-.7, -.5)), state)
    assert state["halted"]
    assert not any(order["action"] == "open" for order in state["orders"])
    assert all(position["status"] == "closed" for position in state["execution"]["positions"].values())


def test_linked_follower_pending_entry_is_cancelled_on_leader_exit():
    strategy = OptionBuilderStrategy(linked_config())
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25"), state)
    execution = copy.deepcopy(state["execution"])
    execution["positions"]["leg-2"]["status"] = "closed"
    execution["pending"] = [{"id": "2:leg-2~renewal~1:open", "leg_id": "leg-2~renewal~1",
                             "contract": "PE-90", "action": "open", "quantity": -65,
                             "signal_at": "2026-12-21T09:25:00+05:30"}]
    current = linked_event(3, "09:30", call=(.7, .5))
    prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                           json_object({**current.data, "execution": execution}))
    decision = strategy.on_event(prepared, state).to_dict()
    assert {(order["leg_id"], order["action"]) for order in decision["state"]["orders"]} == {
        ("leg-1", "close"), ("leg-2~renewal~1", "cancel")}
    assert {(order["leg_id"], order["action"]) for order in decision["details"]["signals"]} == {
        ("leg-1", "close"), ("leg-2~renewal~1", "cancel")}


def test_linked_pair_missing_fill_fails_without_fabricated_reentry():
    strategy = OptionBuilderStrategy(linked_config())
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25", call=(.7, .5)), state)
    current = linked_event(3, "09:30", call=(.7, .5), put=(-.7, -.5))
    data = current.data
    next(quote for quote in data["options"] if quote["contract"] == "PE-100")["open"] = None
    missing = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))
    with pytest.raises(ValueError, match="opening price"):
        apply(strategy, missing, state)
    assert {order["action"] for order in state["orders"]} == {"close"}


@pytest.mark.parametrize("mode", ["leader", "either_exit", "either_renew"])
def test_linked_pair_journal_replay_preserves_signals_and_fills(tmp_path, mode):
    config = either_renew_config() if mode == "either_renew" else linked_config()
    if mode == "either_exit":
        config["leg_links"][0]["mode"] = mode
    strategy = OptionBuilderStrategy(config)
    path = tmp_path / "linked.sqlite"
    journal = ResearchJournal(path)
    journal.open_run("linked", ResearchRunner.profile_for(strategy, {"kind": "historical_options"}),
                     strategy.initial_state())
    state = strategy.initial_state()
    for current in (linked_event(1, "09:20"), linked_event(2, "09:25", call=(.7, .5))):
        execution = journal.execute("linked", "source", current,
                                    lambda previous, orders, cfg: advance_simulation(current, previous, orders, cfg))
        prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                               json_object({**current.data, "execution": execution}))
        decision = strategy.on_event(prepared, state)
        assert len(decision.to_dict()["details"]["signals"]) == 2
        journal.commit("linked", current.sequence - 1, "source", prepared, decision)
        state = decision.to_dict()["state"]
    current = linked_event(3, "09:30", call=(.7, .5), put=(-.7, -.5))
    execution = journal.execute("linked", "source", current,
                                lambda previous, orders, cfg: advance_simulation(current, previous, orders, cfg))
    reopened = ResearchJournal(path)
    restored = reopened.execute("linked", "source", current,
                                lambda *_: pytest.fail("A committed execution must not be repeated"))
    assert restored == execution
    assert len(restored["fills"]) == 2
    prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                           json_object({**current.data, "execution": restored}))
    decision = strategy.on_event(prepared, state)
    assert len(decision.to_dict()["details"]["signals"]) == (0 if mode == "either_exit" else 2)
    reopened.commit("linked", 2, "source", prepared, decision)
    assert reopened.snapshot("linked")["strategy_state"] == decision.to_dict()["state"]
    if mode == "either_renew":
        state = ResearchJournal(path).snapshot("linked")["strategy_state"]
        assert state["links"]["leg-1"]["reserved"] == 1
        current = linked_event(4, "09:35")
        execution = reopened.execute("linked", "source", current,
                                     lambda previous, orders, cfg: advance_simulation(current, previous, orders, cfg))
        prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                               json_object({**current.data, "execution": execution}))
        decision = OptionBuilderStrategy(config).on_event(prepared, state)
        assert decision.to_dict()["state"]["links"]["leg-1"]["renewals"] == 1
        assert decision.to_dict()["details"]["signals"] == []


@pytest.mark.parametrize("halt", ["close_all", "overall", "scheduled", "daily"])
def test_replacement_never_starts_after_a_strategy_halt(halt):
    config = strategy_config()
    leg = config["legs"][0]
    leg["exit"] = group(rule("pnl", "gt", 0))
    leg["replacement"] = {key: copy.deepcopy(value) for key, value in leg.items() if key != "id"}
    leg["replacement"]["max_entries"] = 1
    if halt == "close_all":
        config["remaining_action"] = "close_all"
    elif halt == "overall":
        config["exit"] = group(rule("time", "ge", "09:30"))
    elif halt == "daily":
        config["daily_target"] = 1
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(), strategy.initial_state())
    state, _ = apply(strategy, event(2, "09:25", price=90), state)
    time = "15:20" if halt == "scheduled" else "09:30"
    state, _ = apply(strategy, event(3, time, price=90), state)
    assert state["halted"]
    assert not any(order["action"] == "open" for order in state["orders"])
    assert not any("~replacement~" in key for key in state["execution"]["positions"])


def test_replacement_exit_fill_is_replayed_without_duplicate_orders(tmp_path):
    config = strategy_config()
    leg = config["legs"][0]
    leg["exit"] = group(rule("pnl", "gt", 0))
    leg["replacement"] = {key: copy.deepcopy(value) for key, value in leg.items() if key != "id"}
    leg["replacement"]["entry"] = group()
    leg["replacement"]["max_entries"] = 1
    strategy = OptionBuilderStrategy(config)
    path = tmp_path / "replacement.sqlite"
    journal = ResearchJournal(path)
    journal.open_run("replacement", ResearchRunner.profile_for(strategy, {"kind": "historical_options"}),
                     strategy.initial_state())
    state = strategy.initial_state()
    for current in (event(), event(2, "09:25", price=90)):
        execution = journal.execute("replacement", "source", current,
                                    lambda previous, orders, cfg: advance_simulation(current, previous, orders, cfg))
        prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                               json_object({**current.data, "execution": execution}))
        decision = strategy.on_event(prepared, state)
        journal.commit("replacement", current.sequence - 1, "source", prepared, decision)
        state = decision.to_dict()["state"]
    current = event(3, "09:30", price=90)
    response = journal.execute("replacement", "source", current,
                               lambda previous, orders, cfg: advance_simulation(current, previous, orders, cfg))
    reopened = ResearchJournal(path)
    restored = reopened.execute("replacement", "source", current,
                                lambda *_: pytest.fail("A committed exit fill must not be repeated"))
    assert restored == response
    prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                           json_object({**current.data, "execution": restored}))
    decision = strategy.on_event(prepared, state)
    assert [(order["leg_id"], order["action"]) for order in decision.to_dict()["state"]["orders"]] == [
        ("leg-1~replacement~1", "open")]
    reopened.commit("replacement", 2, "source", prepared, decision)
    assert reopened.snapshot("replacement")["strategy_state"] == decision.to_dict()["state"]


def test_missing_source_or_replacement_fill_fails_without_fabricating_entry():
    config = strategy_config()
    leg = config["legs"][0]
    leg["exit"] = group(rule("pnl", "gt", 0))
    leg["replacement"] = {key: copy.deepcopy(value) for key, value in leg.items() if key != "id"}
    leg["replacement"]["entry"] = group()
    leg["replacement"]["max_entries"] = 1
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(), strategy.initial_state())
    state, _ = apply(strategy, event(2, "09:25", price=90), state)
    with pytest.raises(ValueError, match="opening price"):
        apply(strategy, event(3, "09:30", open=None), state)
    state, _ = apply(strategy, event(3, "09:30", price=90), state)
    assert state["orders"][0]["leg_id"] == "leg-1~replacement~1"
    with pytest.raises(ValueError, match="opening price"):
        apply(strategy, event(4, "09:35", open=None), state)


def chain_config():
    config = strategy_config()
    leg = config["legs"][0]
    leg["exit"] = group(rule("pnl", "gt", 0))
    template = {key: copy.deepcopy(value) for key, value in leg.items() if key != "id"}
    leg["replacement_chain"] = {"max_stages": 3, "stages": [
        {**copy.deepcopy(template), "side": "buy", "strike": 90,
         "entry": group(group(rule("price", "lt", 80))), "max_entries": 1},
        {**copy.deepcopy(template), "side": "sell", "strike": 80,
         "entry": group(rule("price", "lt", 60)), "max_entries": 1},
        {**copy.deepcopy(template), "side": "buy", "option_type": "CE", "strike": 110,
         "entry": group(rule("price", "lt", 40)), "max_entries": 2},
    ]}
    return config


def chain_event(sequence, time, *, first_price=70, third_price=30, **changes):
    current = event(sequence, time, price=90, open=100, **changes)
    data = current.data
    template = data["options"][0]
    data["options"].extend([
        {**template, "contract": "put-90", "strike": 90, "open": 70, "close": first_price},
        {**template, "contract": "put-80", "strike": 80, "open": 50, "close": 40},
        {**template, "contract": "call-110", "strike": 110, "option_type": "CE",
         "open": 30, "close": third_price},
    ])
    return MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))


def test_chain_advances_after_fills_and_repeats_only_the_last_stage():
    strategy = OptionBuilderStrategy(chain_config())
    state, _ = apply(strategy, chain_event(1, "09:20"), strategy.initial_state())
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-1", "open")]
    state, _ = apply(strategy, chain_event(2, "09:25"), state)
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-1", "close")]
    state, _ = apply(strategy, chain_event(3, "09:30", first_price=95), state)
    assert state["orders"] == []
    state, _ = apply(strategy, chain_event(4, "09:35"), state)
    assert [(order["leg_id"], order["action"], order["contract"]) for order in state["orders"]] == [
        ("leg-1~stage~1~entry~1", "open", "put-90")]
    state, _ = apply(strategy, chain_event(5, "09:40", first_price=90), state)
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [
        ("leg-1~stage~1~entry~1", "close")]
    state, _ = apply(strategy, chain_event(6, "09:45"), state)
    assert [(order["leg_id"], order["action"], order["contract"]) for order in state["orders"]] == [
        ("leg-1~stage~2~entry~1", "open", "put-80")]
    state, _ = apply(strategy, chain_event(7, "09:50"), state)
    assert state["orders"][0]["action"] == "close"
    state, _ = apply(strategy, chain_event(8, "09:55"), state)
    assert [(order["leg_id"], order["action"], order["contract"]) for order in state["orders"]] == [
        ("leg-1~stage~3~entry~1", "open", "call-110")]
    state, _ = apply(strategy, chain_event(9, "10:00", third_price=40), state)
    assert state["orders"][0]["action"] == "close"
    state, _ = apply(strategy, chain_event(10, "10:05"), state)
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [
        ("leg-1~stage~3~entry~2", "open")]
    state, _ = apply(strategy, chain_event(11, "10:10", third_price=40), state)
    assert state["orders"][0]["action"] == "close"
    state, _ = apply(strategy, chain_event(12, "10:15"), state)
    assert state["orders"] == []
    assert len(state["execution"]["positions"]) == 5
    assert state["execution"]["costs"] == 20
    assert state["execution"]["pnl"] == pytest.approx(state["execution"]["realized"] - 20)
    following = chain_event(13, "09:20")
    following = MarketEvent(following.sequence, following.event_id,
                            datetime.fromisoformat("2026-12-22T09:20:00+05:30"),
                            following.kind, json_object(following.data))
    state, _ = apply(strategy, following, state)
    assert state["execution"]["positions"] == {}
    assert [(order["leg_id"], order["action"]) for order in state["orders"]] == [("leg-1", "open")]


def test_chain_validation_and_save_preserve_legacy_definitions(tmp_path):
    config = chain_config()
    saved = StrategyDefinitions(tmp_path / "chain.sqlite").save(config)
    assert StrategyDefinitions(tmp_path / "chain.sqlite").list()["definitions"] == [saved]
    chain = config["legs"][0]["replacement_chain"]
    chain["max_stages"] = 2
    with pytest.raises(ValueError, match="configured maximum"):
        validate_definition(config)
    chain["max_stages"] = 4
    chain["stages"][0]["max_entries"] = 2
    with pytest.raises(ValueError, match="Only the final"):
        validate_definition(config)
    chain["stages"][0]["max_entries"] = 1
    config["legs"][0]["replacement"] = copy.deepcopy(chain["stages"][0])
    with pytest.raises(ValueError, match="option leg fields"):
        validate_definition(config)


@pytest.mark.parametrize("invalid", [0, -1, True, 1.5, 9007199254740992, 10**400])
def test_chain_rejects_invalid_stage_limits(invalid):
    config = chain_config()
    config["legs"][0]["replacement_chain"]["max_stages"] = invalid
    with pytest.raises(ValueError, match="Maximum replacement stages"):
        validate_definition(config)


def test_chain_large_configured_maximum_does_not_create_empty_stages():
    config = chain_config()
    config["legs"][0]["replacement_chain"]["max_stages"] = 1000000
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, chain_event(1, "09:20"), strategy.initial_state())
    assert len(state["orders"]) == 1
    assert len(strategy.configuration()["legs"][0]["replacement_chain"]["stages"]) == 3


def test_chain_waits_for_nested_entry_input_and_other_leg_can_enter():
    config = chain_config()
    source = config["legs"][0]
    source["replacement_chain"]["stages"][0]["entry"] = group(group(rule("rsi14", "gt", 30)))
    other = copy.deepcopy(source)
    other.update(id="other", entry=group(rule("time", "ge", "09:35")))
    config["legs"].append(other)
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, chain_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, chain_event(2, "09:25"), state)
    current = chain_event(3, "09:30")
    data = current.data
    data["options"][1]["rsi14"] = None
    current = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))
    state, decision = apply(strategy, current, state)
    assert state["orders"] == []
    assert "entry input" in decision.reason
    assert decision.action == "observe"
    assert decision.to_dict()["details"]["issues"] == []
    assert decision.to_dict()["details"]["waiting"]
    state, _ = apply(strategy, chain_event(4, "09:35"), state)
    assert {(order["leg_id"], order["action"]) for order in state["orders"]} == {
        ("leg-1~stage~1~entry~1", "open"), ("other", "open")}
    state, _ = apply(strategy, chain_event(5, "09:40", first_price=90), state)
    assert {(order["leg_id"], order["action"]) for order in state["orders"]} == {
        ("leg-1~stage~1~entry~1", "close"), ("other", "close")}
    state, _ = apply(strategy, chain_event(6, "09:45"), state)
    assert {(order["leg_id"], order["action"]) for order in state["orders"]} == {
        ("leg-1~stage~2~entry~1", "open"), ("other~stage~1~entry~1", "open")}


@pytest.mark.parametrize("halt", ["close_all", "overall", "scheduled", "daily"])
def test_chain_does_not_advance_when_the_strategy_halts(halt):
    config = chain_config()
    if halt == "close_all":
        config["remaining_action"] = "close_all"
    elif halt == "overall":
        config["exit"] = group(rule("time", "ge", "09:30"))
    elif halt == "daily":
        config["daily_target"] = 1
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, chain_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, chain_event(2, "09:25"), state)
    time = "15:20" if halt == "scheduled" else "09:30"
    state, _ = apply(strategy, chain_event(3, time), state)
    assert state["halted"]
    assert not any(order["action"] == "open" for order in state["orders"])
    assert not any("~stage~" in key for key in state["execution"]["positions"])


def test_chain_missing_exit_fill_does_not_activate_the_next_stage():
    strategy = OptionBuilderStrategy(chain_config())
    state = strategy.initial_state()
    for current in (chain_event(1, "09:20"), chain_event(2, "09:25"),
                    chain_event(3, "09:30"), chain_event(4, "09:35", first_price=90)):
        state, _ = apply(strategy, current, state)
    assert state["orders"][0]["action"] == "close"
    current = chain_event(5, "09:40")
    data = current.data
    data["options"][1]["open"] = None
    current = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind, json_object(data))
    with pytest.raises(ValueError, match="opening price"):
        apply(strategy, current, state)
    assert not any("~stage~2~" in key for key in state["execution"]["positions"])


def test_chain_stage_exit_replays_without_duplicate_fills(tmp_path):
    strategy = OptionBuilderStrategy(chain_config())
    path = tmp_path / "chain-recovery.sqlite"
    journal = ResearchJournal(path)
    journal.open_run("chain", ResearchRunner.profile_for(strategy, {"kind": "historical_options"}),
                     strategy.initial_state())
    state = strategy.initial_state()
    for current in (chain_event(1, "09:20"), chain_event(2, "09:25"),
                    chain_event(3, "09:30"), chain_event(4, "09:35", first_price=90)):
        execution = journal.execute("chain", "source", current,
                                    lambda previous, orders, cfg: advance_simulation(current, previous, orders, cfg))
        prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                               json_object({**current.data, "execution": execution}))
        decision = strategy.on_event(prepared, state)
        journal.commit("chain", current.sequence - 1, "source", prepared, decision)
        state = decision.to_dict()["state"]
    current = chain_event(5, "09:40")
    response = journal.execute("chain", "source", current,
                               lambda previous, orders, cfg: advance_simulation(current, previous, orders, cfg))
    reopened = ResearchJournal(path)
    restored = reopened.execute("chain", "source", current,
                                lambda *_: pytest.fail("A committed stage exit must not be repeated"))
    assert restored == response
    assert len(restored["fills"]) == 1
    prepared = MarketEvent(current.sequence, current.event_id, current.as_of, current.kind,
                           json_object({**current.data, "execution": restored}))
    decision = strategy.on_event(prepared, state)
    assert [(order["leg_id"], order["action"]) for order in decision.to_dict()["state"]["orders"]] == [
        ("leg-1~stage~2~entry~1", "open")]
    reopened.commit("chain", 4, "source", prepared, decision)
    assert reopened.snapshot("chain")["strategy_state"] == decision.to_dict()["state"]


def test_contract_selection_reuses_delta_and_moneyness_rules_without_stale_quotes():
    config = strategy_config()
    data = event().data
    second = {**data["options"][0], "contract": "put-90", "strike": 90, "delta": -0.25}
    data["options"].append(second)
    leg = {**config["legs"][0], "strike": "DELTA=0.25"}
    assert select_contract(leg, config, data, "2026-12-21")["strike"] == 90
    leg["strike"] = "OTM1"
    assert select_contract(leg, config, data, "2026-12-21")["strike"] == 90
    leg["expiry"] = "next"
    with pytest.raises(ValueError, match="2026-12-29"):
        select_contract(leg, config, data, "2026-12-21")
    leg["expiry"] = None
    leg["strike"] = "DELTA=0.25"
    for quote in data["options"]:
        quote["delta"] = None
    with pytest.raises(ValueError, match="no delta"):
        select_contract(leg, config, data, "2026-12-21")


@pytest.mark.parametrize(("policy", "expected"), [
    ("nearest", "2026-12-22"), ("next", "2026-12-29"), ("week+2", "2027-01-05"),
    ("month+0", "2026-12-29"), ("month+1", "2027-01-26"),
])
def test_relative_expiries_use_saved_sequence_and_last_saved_date_per_month(policy, expected):
    config = strategy_config()
    dates = ["2026-12-22", "2026-12-29", "2027-01-05", "2027-01-26"]
    quote = event().data["options"][0]
    data = {**event().data, "expiries": dates, "options": [
        {**quote, "expiry": expiry, "contract": expiry} for expiry in dates
    ]}
    config["default_expiry"] = policy

    assert validate_definition(config)["default_expiry"] == policy
    assert select_contract(config["legs"][0], config, data, "2026-12-21")["expiry"] == expected


def test_relative_expiry_rejects_out_of_range_offsets_and_missing_saved_months():
    config = strategy_config()
    config["default_expiry"] = "month+26"
    with pytest.raises(ValueError, match="Expiry must be"):
        validate_definition(config)
    config["default_expiry"] = "month+1"
    with pytest.raises(ValueError, match="No saved expiry"):
        select_contract(config["legs"][0], config, event().data, "2026-12-21")


def test_orders_fill_on_next_open_with_signed_pnl_fees_and_slippage():
    config = strategy_config()
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(price=100), strategy.initial_state())
    assert len(state["orders"]) == 1
    assert state["execution"]["fills"] == []
    state, _ = apply(strategy, event(2, "09:25", price=90, open=95), state)
    position = state["execution"]["positions"]["leg-1"]
    assert position["entry_price"] == pytest.approx(94.905)
    assert position["entry_at"] == "2026-12-21T09:20:00+05:30"
    assert position["quantity"] == -65
    assert position["pnl"] == pytest.approx((94.905 - 90) * 65 - 2)
    config["legs"][0]["exit"] = group(rule("pnl", "gt", 100))
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(3, "09:30", price=90, open=91), state)
    assert state["orders"][0]["action"] == "close"
    state, _ = apply(strategy, event(4, "09:35", price=85, open=88), state)
    assert state["execution"]["positions"]["leg-1"]["status"] == "closed"
    assert state["execution"]["pnl"] == pytest.approx((94.905 - 88.088) * 65 - 4)
    assert state["orders"] == []


@pytest.mark.parametrize("mode,expected", [("hybrid", ["close"]), ("overall", []), ("leg", ["close"])])
def test_exit_modes_honor_leg_conditions(mode, expected):
    config = strategy_config()
    config["exit_mode"] = mode
    config["legs"][0]["exit"] = group(rule("pnl", "ge", 0))
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(), strategy.initial_state())
    state, _ = apply(strategy, event(2, "09:25", price=90), state)
    assert [order["action"] for order in state["orders"]] == expected


def test_hybrid_overall_exit_and_daily_limit_halt_waiting_entries():
    config = strategy_config()
    config["daily_loss"] = 1
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(), strategy.initial_state())
    state, decision = apply(strategy, event(2, "09:25", price=120), state)
    assert state["halted"]
    assert state["orders"][0]["action"] == "close"
    assert "priority" in decision.reason


@pytest.mark.parametrize(("cause", "price", "time", "expected"), [
    ("loss", 120, "09:25", "Daily loss limit reached"),
    ("target", 80, "09:25", "Daily profit target reached"),
    ("scheduled", 100, "15:20", "Scheduled exit time reached"),
    ("overall", 100, "09:25", "Overall exit condition met"),
    ("loss_and_scheduled", 120, "15:20", "Daily loss limit reached"),
])
def test_exit_reason_identifies_global_trigger_and_survives_fill(cause, price, time, expected):
    config = strategy_config()
    if cause in ("loss", "loss_and_scheduled"):
        config["daily_loss"] = 1
    elif cause == "target":
        config["daily_target"] = 1
    elif cause == "overall":
        config["exit"] = group(rule("time", "ge", "09:25"))
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(), strategy.initial_state())
    state, decision = apply(strategy, event(2, time, price=price), state)
    reason = state["orders"][0]["reason"]
    assert expected in reason
    assert expected in decision.reason
    if cause == "loss_and_scheduled":
        assert "Scheduled exit time reached" in reason
    if cause == "overall":
        assert "09:25" in reason
    next_time = "15:25" if time == "15:20" else "09:30"
    state, decision = apply(strategy, event(3, next_time, price=price), state)
    assert state["execution"]["positions"]["leg-1"]["exit_reason"] == reason
    assert expected in decision.reason


def test_leg_exit_reason_reports_only_matched_nested_conditions():
    config = strategy_config()
    config["legs"][0]["exit"] = group(
        group(rule("delta", "ge", 0.7), rule("delta", "le", -0.7), mode="any"))
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(), strategy.initial_state())
    state, _ = apply(strategy, event(2, "09:25", delta=-0.72), state)
    reason = state["orders"][0]["reason"]
    assert "Option delta -0.72 <= -0.7" in reason
    assert ">= 0.7" not in reason


def test_linked_leg_exit_reasons_show_the_matched_rule_and_triggering_leg():
    strategy = OptionBuilderStrategy(either_renew_config())
    state, _ = apply(strategy, linked_event(1, "09:20"), strategy.initial_state())
    state, _ = apply(strategy, linked_event(2, "09:25", call=(.7, .5)), state)
    orders = {order["leg_id"]: order for order in state["orders"]}
    assert "Option delta 0.7 >= 0.7" in orders["leg-1"]["reason"]
    assert "linked leg" in orders["leg-2"]["reason"]
    assert "Option delta 0.7 >= 0.7" in orders["leg-2"]["reason"]
    assert orders["leg-2"]["trigger_leg"] == "leg-1"
    state, _ = apply(strategy, linked_event(3, "09:30", call=(.7, .5)), state)
    assert state["execution"]["positions"]["leg-1"]["exit_reason"] == orders["leg-1"]["reason"]
    assert state["execution"]["positions"]["leg-2"]["exit_reason"] == orders["leg-2"]["reason"]


@pytest.mark.parametrize("remaining,expected", [("reevaluate", 1), ("close_all", 2)])
def test_remaining_leg_action_and_hybrid_overall_priority(remaining, expected):
    config = strategy_config()
    second = {**copy.deepcopy(config["legs"][0]), "id": "hedge", "side": "buy"}
    config["legs"].append(second)
    config["remaining_action"] = remaining
    config["legs"][0]["exit"] = group(rule("pnl", "gt", 0))
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(), strategy.initial_state())
    state, _ = apply(strategy, event(2, "09:25", price=90), state)
    assert len(state["orders"]) == expected
    config["exit"] = group(rule("time", "ge", "09:25"))
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(), strategy.initial_state())
    state, decision = apply(strategy, event(2, "09:25", price=90), state)
    assert len(state["orders"]) == 2
    assert "priority" in decision.reason


def test_legs_closed_after_another_exit_name_the_leg_that_triggered_it():
    config = strategy_config()
    config["legs"].append({**copy.deepcopy(config["legs"][0]), "id": "hedge", "side": "buy"})
    config["remaining_action"] = "close_all"
    config["legs"][0]["exit"] = group(rule("pnl", "gt", 0))
    strategy = OptionBuilderStrategy(config)
    state, _ = apply(strategy, event(), strategy.initial_state())
    state, _ = apply(strategy, event(2, "09:25", price=90), state)
    triggers = {order["leg_id"]: order["trigger_leg"] for order in state["orders"]}
    first = config["legs"][0]["id"]
    assert triggers == {first: first, "hedge": first}
    assert "P&L after costs (INR)" in next(order["reason"] for order in state["orders"] if order["leg_id"] == "hedge")


def test_unpriced_fill_or_unclosed_exposure_fails_instead_of_fabricating_a_trade():
    strategy = OptionBuilderStrategy(strategy_config())
    state, _ = apply(strategy, event(), strategy.initial_state())
    with pytest.raises(ValueError, match="opening price"):
        apply(strategy, event(2, "09:25", open=None), state)
    state, _ = apply(strategy, event(2, "09:25"), state)
    with pytest.raises(ValueError, match="Unclosed"):
        apply(strategy, event(3, "15:30", last=True), state)
    before = copy.deepcopy(state)
    marked, _ = apply(strategy, event(3, "09:30", price=None), state)
    assert marked["execution"]["pnl"] is None
    assert marked["missing"] > 0
    assert state == before


def test_execution_response_survives_crash_before_decision_commit_without_duplicate_fills(tmp_path):
    strategy = OptionBuilderStrategy(strategy_config())
    path = tmp_path / "journal.sqlite"
    journal = ResearchJournal(path)
    journal.open_run("recovery", ResearchRunner.profile_for(strategy, {"kind": "historical_options"}), strategy.initial_state())
    first = event()
    execution = journal.execute("recovery", "source", first,
                                lambda previous, orders, config: advance_simulation(first, previous, orders, config))
    prepared = MarketEvent(first.sequence, first.event_id, first.as_of, first.kind,
                           json_object({**first.data, "execution": execution}))
    journal.commit("recovery", 0, "source", prepared, strategy.on_event(prepared, strategy.initial_state()))
    second = event(2, "09:25", price=90)
    advance = lambda previous, orders, config: advance_simulation(second, previous, orders, config)
    response = journal.execute("recovery", "source", second, advance)
    assert len(response["fills"]) == 1
    reopened = ResearchJournal(path)
    restored = reopened.execute("recovery", "source", second,
                                lambda *_: pytest.fail("A committed execution must not be repeated"))
    assert restored == response
    assert restored["costs"] == 2
    with pytest.raises(ValueError, match="changed"):
        reopened.execute("recovery", "different-source", second, advance)
