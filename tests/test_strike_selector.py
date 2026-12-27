import pandas as pd
import pytest

from history_option_data.storage.strike_selector import StrikeSelector

STRIKES = [23900, 24000, 24100, 24200, 24300]
SPOT = 24120  # ATM is 24100


@pytest.mark.parametrize(
    ("text", "option_type", "expected"),
    [
        ("ATM", "CE", 24100), ("atm+1", "CE", 24200), ("ATM-1", "PE", 24000), ("ATM+1", "PE", 24200),
        ("OTM1", "CE", 24200), ("OTM2", "CE", 24300), ("OTM1", "PE", 24000), ("OTM", "PE", 24000),
        ("ITM1", "CE", 24000), ("ITM2", "CE", 23900), ("ITM1", "PE", 24200), ("ITM", "PE", 24200),
        ("OTM+1", "CE", 24200), ("OTM-1", "CE", 24000), ("ITM-1", "CE", 24200),
    ],
)
def test_moneyness_selectors_step_from_the_atm_strike_on_the_correct_side(text, option_type, expected):
    assert StrikeSelector.parse(text).pick(option_type, STRIKES, SPOT) == expected


@pytest.mark.parametrize(
    ("text", "option_type", "expected"),
    [
        ("ATM + 1", "CE", 24200),
        ("ATM + 1", "PE", 24200),
        ("ATM - 1", "PE", 24000),
        ("OTM + 1", "PE", 24000),
        ("ITM - 1", "CE", 24200),
    ],
)
def test_moneyness_selectors_allow_spaces_around_the_sign(text, option_type, expected):
    assert StrikeSelector.parse(text).pick(option_type, STRIKES, SPOT) == expected


def test_a_selector_beyond_the_traded_strikes_is_rejected():
    with pytest.raises(ValueError, match="beyond the traded strikes"):
        StrikeSelector.parse("OTM3").pick("CE", STRIKES, SPOT)


def test_the_atm_strike_is_the_lower_one_when_the_spot_is_exactly_between_two():
    assert StrikeSelector.parse("ATM").pick("CE", STRIKES, 24050) == 24000


def test_delta_selector_matches_the_absolute_delta_and_skips_missing_values():
    chain = pd.DataFrame({
        "strike": [24000, 24100, 24200, 24300],
        "ce_delta": [0.7, 0.52, 0.31, None],
        "pe_delta": [-0.2, -0.3, -0.48, -0.7],
    })

    assert StrikeSelector.parse("DELTA=0.30").pick_by_delta("CE", chain) == 24200
    assert StrikeSelector.parse("delta 0.3").pick_by_delta("PE", chain) == 24100
    with pytest.raises(ValueError, match="no delta"):
        StrikeSelector.parse("DELTA=0.3").pick_by_delta("CE", chain.assign(ce_delta=None))


@pytest.mark.parametrize("text", ["ATM+", "ATM + ", "ATM + 1 2", "OTM 1.5", "DELTA=1.5", "DELTA=0", "wing"])
def test_unknown_selector_text_is_rejected(text):
    with pytest.raises(ValueError):
        StrikeSelector.parse(text)
