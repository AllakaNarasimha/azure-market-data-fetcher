import pandas as pd
import pytest

pytest.importorskip("tradingview_indicators")

from history_option_data.storage.market_regime.indicators import IndicatorCalculator


def test_atr_includes_gap_below_the_previous_close():
    bars = pd.DataFrame({
        "high": [101.0, 90.0, 91.0],
        "low": [99.0, 80.0, 89.0],
        "close": [100.0, 85.0, 90.0],
    })

    result = IndicatorCalculator(ema_fast=2, ema_slow=2, period=2, atr_baseline=1).calculate(bars)

    assert result.loc[1, "atr"] == pytest.approx((2 + 20) / 2)
    assert result.loc[2, "atr"] == pytest.approx((11 + 6) / 2)


def test_indicator_values_do_not_change_when_future_bars_are_added():
    bars = pd.DataFrame({
        "high": [101 + i * 0.2 + i % 3 for i in range(120)],
        "low": [98 + i * 0.2 - i % 2 for i in range(120)],
        "close": [100 + i * 0.2 for i in range(120)],
    })

    calculator = IndicatorCalculator()
    prefix = calculator.calculate(bars.iloc[:100])
    complete = calculator.calculate(bars)

    pd.testing.assert_frame_equal(prefix, complete.iloc[:100])
    assert prefix.iloc[-1][["ema_fast", "ema_slow", "atr", "adx", "atr_ratio"]].notna().all()


def test_wilder_adx_and_ema_with_a_constant_uptrend():
    bars = pd.DataFrame({
        "high": [11., 12., 13., 14., 15.],
        "low": [9., 10., 11., 12., 13.],
        "close": [10., 11., 12., 13., 14.],
    })

    result = IndicatorCalculator(ema_fast=2, ema_slow=2, period=2, atr_baseline=1).calculate(bars)

    assert result.loc[1, "ema_fast"] == pytest.approx(10.5)
    assert result.loc[2, "atr"] == pytest.approx(2)
    assert result.loc[3, "adx"] == pytest.approx(100)
