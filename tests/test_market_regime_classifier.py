from history_option_data.storage.market_regime.classifier import RegimeClassifier, RegimeConfig, Stabilizer


def _row(**overrides):
    row = {"adx": 25, "ema_gap_atr": 0.5, "ema_slope_atr": 0.1, "up_structure": True,
           "down_structure": False, "in_range": False, "recent_breakout": False,
           "up_breakout": False, "down_breakout": False, "range_atr": 4, "close": 105, "ema_slow": 100}
    row.update(overrides)
    return row


def test_trend_needs_structure_and_neutral_needs_range_evidence():
    classifier = RegimeClassifier(RegimeConfig())
    assert classifier.classify(_row()) == "BULLISH"
    assert classifier.classify(_row(up_structure=False)) == "UNCERTAIN"
    assert classifier.classify(_row(down_structure=True)) == "UNCERTAIN"
    assert classifier.classify(_row(adx=12, ema_gap_atr=0.1, in_range=True)) == "NEUTRAL"
    assert classifier.classify(_row(adx=12, ema_gap_atr=0.1, in_range=False)) == "UNCERTAIN"


def test_confirmation_and_immediate_invalidation():
    state = Stabilizer(RegimeConfig())
    assert state.update("BULLISH", _row()) == ("UNCERTAIN", "PENDING")
    assert state.update("BULLISH", _row()) == ("BULLISH", "CONFIRMED")
    assert state.update("UNCERTAIN", _row(adx=19)) == ("BULLISH", "CONFIRMED")
    assert state.update("UNCERTAIN", _row(close=99)) == ("UNCERTAIN", "UNCERTAIN")
    assert state.update("BULLISH", None) == ("UNCERTAIN", "INVALID")
    assert state.update("BULLISH", _row()) == ("UNCERTAIN", "PENDING")
    assert state.update("BULLISH", _row()) == ("BULLISH", "CONFIRMED")
    assert state.update("BULLISH", _row(close=99)) == ("UNCERTAIN", "UNCERTAIN")
    assert state.update("BULLISH", _row()) == ("UNCERTAIN", "PENDING")
    assert state.update("BULLISH", _row()) == ("BULLISH", "CONFIRMED")
    assert state.update("UNCERTAIN", _row(down_breakout=True)) == ("UNCERTAIN", "UNCERTAIN")


def test_extreme_volatility_is_separate_from_direction():
    classifier = RegimeClassifier(RegimeConfig())
    assert classifier.volatility(2.6) == "EXTREME"
    assert classifier.volatility(1.0, 0.95) == "EXTREME"
    assert classifier.volatility(1.0, 0.85) == "ELEVATED"
    assert classifier.volatility(float("nan")) == "UNKNOWN"
