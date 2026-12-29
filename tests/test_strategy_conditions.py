"""Characterization tests for the conditional strategy simulator (pre-refactor safety net)."""
import pandas as pd
import pytest

from history_option_data import OptionDataStore
from history_option_data.storage.duckdb_reader import OptionDataReader
from history_option_data.storage.layout import symbol_folder
from history_option_data.storage.strategy_conditions import _evaluate, run_conditional_strategy, validate_conditions
from history_option_data.storage.strike_selector import Leg

SYMBOL = "NSE:NIFTY50-INDEX"
EXPIRY = "2026-12-08"
MINUTES = ["2026-12-07 09:15", "2026-12-07 09:16", "2026-12-07 09:17", "2026-12-07 09:18"]
# close rises 10 each minute, delta stays flat; open_interest rises 100 each minute
CONTRACTS = {
    "NSE:NIFTY26D0824000CE": (100, 0.5, 1000), "NSE:NIFTY26D0824000PE": (80, -0.5, 2000),
}
GREEK_COLUMNS = ["timestamp", "open", "high", "low", "close", "volume", "open_interest",
                "implied_volatility", "delta", "gamma", "theta", "vega"]


def _epoch(minute: str) -> int:
    return int(pd.Timestamp(minute, tz="Asia/Kolkata").timestamp())


def _contract_response(close: int, delta: float, oi: int) -> dict:
    rows = [
        [_epoch(minute), close + 10 * i - 1, close + 10 * i + 2, close + 10 * i - 2, close + 10 * i, 10 + i, oi + 100 * i,
         15.0, delta, 0.001, -5, 2]
        for i, minute in enumerate(MINUTES)
    ]
    return {"s": "ok", "columns": GREEK_COLUMNS, "candles": rows}


@pytest.fixture
def store(tmp_path):
    store = OptionDataStore(tmp_path / "options")
    for contract, (close, delta, oi) in CONTRACTS.items():
        store.save_candles(SYMBOL, EXPIRY, contract, _contract_response(close, delta, oi))
    store.expiry_manifest(SYMBOL, EXPIRY, "2026-08-31", EXPIRY).save()
    return store


@pytest.fixture
def reader(store, tmp_path):
    underlying = symbol_folder(tmp_path / "underlying", SYMBOL) / "interval=1" / "year=2026" / "month=12"
    underlying.mkdir(parents=True)
    pd.DataFrame({"_datetime": pd.to_datetime(MINUTES), "close": [24000.0] * len(MINUTES)}).to_parquet(
        underlying / "part-0.parquet", compression="zstd")
    return OptionDataReader(store, tmp_path / "underlying")


class TestValidateConditions:
    def test_accepts_a_well_formed_rule_group(self):
        validate_conditions({"operator": "all", "rules": [
            {"metric": "time", "comparison": "ge", "value": "09:20"},
        ]})

    def test_rejects_an_unknown_operator(self):
        with pytest.raises(ValueError, match="all/any operator"):
            validate_conditions({"operator": "xor", "rules": [{"metric": "time", "comparison": "ge", "value": "09:20"}]})

    def test_rejects_too_many_rules(self):
        rules = [{"metric": "time", "comparison": "ge", "value": "09:20"}] * 21
        with pytest.raises(ValueError, match="1 to 20 rules"):
            validate_conditions({"operator": "all", "rules": rules})

    def test_rejects_nesting_past_the_depth_limit(self):
        node = {"metric": "time", "comparison": "ge", "value": "09:20"}
        for _ in range(6):
            node = {"operator": "all", "rules": [node]}
        with pytest.raises(ValueError, match="Invalid entry condition group"):
            validate_conditions(node)

    def test_rejects_an_unknown_metric_or_comparison(self):
        with pytest.raises(ValueError, match="Invalid entry condition"):
            validate_conditions({"metric": "vega", "comparison": "ge", "value": 1})
        with pytest.raises(ValueError, match="Invalid entry condition"):
            validate_conditions({"metric": "pnl", "comparison": "near", "value": 1})

    def test_time_value_must_be_hh_mm(self):
        with pytest.raises(ValueError, match="HH:MM"):
            validate_conditions({"metric": "time", "comparison": "ge", "value": "9:20"})

    def test_numeric_value_must_be_a_finite_number(self):
        with pytest.raises(ValueError, match="finite number"):
            validate_conditions({"metric": "pnl", "comparison": "ge", "value": float("inf")})
        with pytest.raises(ValueError, match="finite number"):
            validate_conditions({"metric": "pnl", "comparison": "ge", "value": True})

    def test_pnl_percent_requires_a_basis(self):
        with pytest.raises(ValueError, match="basis"):
            validate_conditions({"metric": "pnl_percent", "comparison": "ge", "value": 1})

    def test_pnl_percent_capital_basis_requires_a_positive_capital(self):
        with pytest.raises(ValueError, match="Capital"):
            validate_conditions({"metric": "pnl_percent", "comparison": "ge", "value": 1, "basis": "capital", "capital": 0})
        validate_conditions({"metric": "pnl_percent", "comparison": "ge", "value": 1, "basis": "capital", "capital": 1000})


class TestEvaluate:
    def test_all_is_true_only_when_every_rule_is_true(self):
        rule = {"metric": "pnl", "comparison": "gt", "value": 0}
        group = {"operator": "all", "rules": [rule, rule]}
        assert _evaluate(group, {"pnl": 1}) is True
        assert _evaluate(group, {"pnl": -1}) is False

    def test_any_is_true_when_one_rule_is_true(self):
        rule = {"metric": "pnl", "comparison": "gt", "value": 0}
        group = {"operator": "any", "rules": [rule, rule]}
        assert _evaluate(group, {"pnl": 1}) is True
        assert _evaluate(group, {"pnl": -1}) is False

    def test_unknown_metric_value_propagates_as_undecided(self):
        rule = {"metric": "net_delta", "comparison": "gt", "value": 0}
        assert _evaluate(rule, {}) is None

    def test_all_is_undecided_when_no_rule_is_false_but_one_is_unknown(self):
        known_true = {"metric": "pnl", "comparison": "gt", "value": 0}
        unknown = {"metric": "net_delta", "comparison": "gt", "value": 0}
        group = {"operator": "all", "rules": [known_true, unknown]}
        assert _evaluate(group, {"pnl": 1}) is None

    def test_any_is_undecided_when_no_rule_is_true_but_one_is_unknown(self):
        known_false = {"metric": "pnl", "comparison": "gt", "value": 0}
        unknown = {"metric": "net_delta", "comparison": "gt", "value": 0}
        group = {"operator": "any", "rules": [known_false, unknown]}
        assert _evaluate(group, {"pnl": -1}) is None


class TestRunConditionalStrategy:
    def test_a_leg_without_conditions_opens_on_the_first_candle_and_tracks_pnl(self, reader):
        positions = [Leg(24000, "CE", 1)]
        result = run_conditional_strategy(reader, SYMBOL, EXPIRY, positions, [None],
                                          pd.Timestamp(MINUTES[0]), pd.Timestamp(MINUTES[-1]), "close")

        assert result["entries"][0]["status"] == "open"
        assert result["entries"][0]["entry"] == pd.Timestamp(MINUTES[0]).isoformat()
        assert result["entries"][0]["missing_minutes"] == 0
        # entered at close=100, later candles close at 110/120/130, quantity 1 -> pnl rises by 10 each minute
        assert [row["pnl"] for row in result["rows"]] == [0.0, 10.0, 20.0, 30.0]

    def test_a_time_condition_delays_entry_until_the_rule_is_true(self, reader):
        positions = [Leg(24000, "CE", 1)]
        condition = {"metric": "time", "comparison": "ge", "value": "09:17"}
        result = run_conditional_strategy(reader, SYMBOL, EXPIRY, positions, [condition],
                                          pd.Timestamp(MINUTES[0]), pd.Timestamp(MINUTES[-1]), "close")

        entry = result["entries"][0]
        assert entry["signal"] == pd.Timestamp(MINUTES[2]).isoformat()
        # fills on the candle after the signal, one minute later
        assert entry["entry"] == pd.Timestamp(MINUTES[3]).isoformat()
        assert entry["status"] == "open"

    def test_duplicate_contract_candles_raise_a_value_error(self, reader, store):
        duplicate = _contract_response(100, 0.5, 1000)
        duplicate["candles"].append(duplicate["candles"][0])
        store.save_candles(SYMBOL, EXPIRY, "NSE:NIFTY26D0824000CE", duplicate)
        positions = [Leg(24000, "CE", 1)]

        with pytest.raises(ValueError, match="Duplicate contract candles"):
            run_conditional_strategy(reader, SYMBOL, EXPIRY, positions, [None],
                                     pd.Timestamp(MINUTES[0]), pd.Timestamp(MINUTES[-1]), "close")

    def test_a_leg_with_a_missing_price_on_its_first_candle_counts_a_missing_minute_before_filling(self, reader, store):
        gapped = _contract_response(100, 0.5, 1000)
        gapped["candles"][0][4] = None  # no close recorded on the first minute
        store.save_candles(SYMBOL, EXPIRY, "NSE:NIFTY26D0824000CE", gapped)
        positions = [Leg(24000, "CE", 1)]

        result = run_conditional_strategy(reader, SYMBOL, EXPIRY, positions, [None],
                                          pd.Timestamp(MINUTES[0]), pd.Timestamp(MINUTES[-1]), "close")

        entry = result["entries"][0]
        assert entry["missing_minutes"] == 1
        assert entry["entry"] == pd.Timestamp(MINUTES[1]).isoformat()
