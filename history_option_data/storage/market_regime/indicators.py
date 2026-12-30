"""Causal indicator calculations over completed bars."""

import numpy as np
import pandas as pd
import tradingview_indicators as tv


class IndicatorCalculator:
    def __init__(self, ema_fast: int = 9, ema_slow: int = 21, period: int = 14,
                 atr_baseline: int = 20, slope_bars: int = 3):
        self.ema_fast = ema_fast
        self.ema_slow = ema_slow
        self.period = period
        self.atr_baseline = atr_baseline
        self.slope_bars = slope_bars

    @staticmethod
    def rma(values: pd.Series, length: int) -> pd.Series:
        result = pd.Series(np.nan, index=values.index, dtype=float)
        available = values.dropna()
        if len(available) < length:
            return result
        calculated = tv.rma(available.reset_index(drop=True), length)
        result.loc[available.index[length - 1:]] = calculated.to_numpy()
        return result

    def calculate(self, bars: pd.DataFrame) -> pd.DataFrame:
        """Return EMA, Wilder ATR and ADX without looking beyond each bar."""
        data = bars.reset_index(drop=True)
        close, high, low = data["close"], data["high"], data["low"]
        previous_close = close.shift()
        true_range = pd.concat(
            [high - low, (high - previous_close).abs(), (low - previous_close).abs()], axis=1
        ).max(axis=1)
        atr = self.rma(true_range, self.period)
        up, down = high.diff(), -low.diff()
        plus_dm = up.where((up > down) & (up > 0), 0.0)
        minus_dm = down.where((down > up) & (down > 0), 0.0)
        plus_dm.iloc[0] = np.nan
        minus_dm.iloc[0] = np.nan
        directional_range = true_range.copy()
        directional_range.iloc[0] = np.nan
        smoothed_range = self.rma(directional_range, self.period)
        plus_di = 100 * self.rma(plus_dm, self.period) / smoothed_range
        minus_di = 100 * self.rma(minus_dm, self.period) / smoothed_range
        total_di = plus_di + minus_di
        dx = (100 * (plus_di - minus_di).abs() / total_di).where(total_di != 0, 0)
        dx = dx.where(smoothed_range.notna() & smoothed_range.ne(0))
        result = pd.DataFrame(index=data.index)
        result["ema_fast"] = tv.ema(close, self.ema_fast)
        result["ema_slow"] = tv.ema(close, self.ema_slow)
        result["atr"] = atr
        result["adx"] = self.rma(dx, self.period)
        result["ema_gap_atr"] = (result["ema_fast"] - result["ema_slow"]) / atr.where(atr > 0)
        result["ema_slope_atr"] = (result["ema_slow"] - result["ema_slow"].shift(self.slope_bars)) / atr.where(atr > 0)
        baseline = atr.shift(1).rolling(self.atr_baseline, min_periods=self.atr_baseline).median()
        result["atr_ratio"] = atr / baseline.where(baseline > 0)
        return result
