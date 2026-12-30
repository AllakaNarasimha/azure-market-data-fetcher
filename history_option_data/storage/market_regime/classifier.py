"""Research-only regime rules and confirmation."""

from dataclasses import dataclass
from math import isfinite


@dataclass(frozen=True)
class RegimeConfig:
    warmup_bars: int = 100
    ema_fast: int = 9
    ema_slow: int = 21
    indicator_period: int = 14
    atr_baseline: int = 20
    slope_bars: int = 3
    range_bars: int = 12
    structure_bars: int = 2
    breakout_memory: int = 3
    vix_lookback: int = 252
    vix_max_lag_seconds: int = 90
    trend_adx: float = 22.0
    exit_adx: float = 18.0
    neutral_adx: float = 18.0
    neutral_gap: float = 0.20
    breakout_atr: float = 0.10
    min_range_atr: float = 2.0
    max_range_atr: float = 12.0
    elevated_atr: float = 1.5
    extreme_atr: float = 2.5
    elevated_vix_percentile: float = 0.8
    extreme_vix_percentile: float = 0.9
    confirmations: int = 2

    def __post_init__(self):
        periods = (self.warmup_bars, self.ema_fast, self.ema_slow, self.indicator_period, self.atr_baseline,
                   self.slope_bars, self.range_bars, self.structure_bars, self.breakout_memory, self.vix_lookback,
                   self.confirmations)
        if any(value < 1 for value in periods) or self.vix_max_lag_seconds < 0:
            raise ValueError("Indicator periods must be positive and VIX lag must be non-negative")
        if not (0 <= self.exit_adx <= self.trend_adx and 0 <= self.neutral_adx <= 100
                and 0 <= self.neutral_gap and 0 <= self.breakout_atr
                and 0 < self.min_range_atr <= self.max_range_atr
                and 0 < self.elevated_atr < self.extreme_atr
                and 0 <= self.elevated_vix_percentile < self.extreme_vix_percentile <= 1):
            raise ValueError("Invalid market regime thresholds")


class RegimeClassifier:
    def __init__(self, config: RegimeConfig):
        self.config = config

    def classify(self, row: dict) -> str:
        """Classify a completed bar using evidence from the bar and its past."""
        config = self.config
        adx, gap, slope = row["adx"], row["ema_gap_atr"], row["ema_slope_atr"]
        if row["up_structure"] and row["down_structure"]:
            return "UNCERTAIN"
        if adx > config.trend_adx and gap > 0 and slope > 0 and row["up_structure"]:
            return "BULLISH"
        if adx > config.trend_adx and gap < 0 and slope < 0 and row["down_structure"]:
            return "BEARISH"
        if (adx < config.neutral_adx and abs(gap) < config.neutral_gap
                and row["in_range"] and not row["recent_breakout"]
                and config.min_range_atr <= row["range_atr"] <= config.max_range_atr):
            return "NEUTRAL"
        return "UNCERTAIN"

    def volatility(self, atr_ratio: float, vix_percentile: float | None = None) -> str:
        if not isfinite(atr_ratio):
            return "UNKNOWN"
        if atr_ratio > self.config.extreme_atr or (
            vix_percentile is not None and vix_percentile > self.config.extreme_vix_percentile
        ):
            return "EXTREME"
        if atr_ratio > self.config.elevated_atr or (
            vix_percentile is not None and vix_percentile > self.config.elevated_vix_percentile
        ):
            return "ELEVATED"
        return "NORMAL"

    def evaluate(self, row: dict | None, state: "Stabilizer", vix_percentile: float | None = None) -> dict:
        candidate = self.classify(row) if row is not None else "UNCERTAIN"
        direction, status = state.update(candidate, row)
        volatility = self.volatility(row["atr_ratio"], vix_percentile) if row is not None else "UNKNOWN"
        return {"candidate": candidate, "direction": direction, "direction_status": status,
                "volatility": volatility, "trade_eligible": False,
                "research_signal": row is not None and status == "CONFIRMED"
                and volatility not in ("EXTREME", "UNKNOWN")}


class Stabilizer:
    def __init__(self, config: RegimeConfig):
        self.config = config
        self.confirmed = "UNCERTAIN"
        self.pending = "UNCERTAIN"
        self.count = 0

    def snapshot(self) -> dict:
        return {"confirmed": self.confirmed, "pending": self.pending, "count": self.count}

    def restore(self, value: dict) -> None:
        choices = ("UNCERTAIN", "BULLISH", "BEARISH", "NEUTRAL")
        if (not isinstance(value, dict) or set(value) != {"confirmed", "pending", "count"}
                or value["confirmed"] not in choices or value["pending"] not in choices
                or type(value["count"]) is not int or value["count"] < 0):
            raise ValueError("Invalid regime confirmation checkpoint")
        self.confirmed, self.pending, self.count = value["confirmed"], value["pending"], value["count"]

    def update(self, current: str, row: dict | None) -> tuple[str, str]:
        if row is None:
            self.confirmed, self.pending, self.count = "UNCERTAIN", "UNCERTAIN", 0
            return self.confirmed, "INVALID"
        if self.confirmed == "BULLISH":
            valid = (row["close"] > row["ema_slow"] and row["ema_slope_atr"] > 0
                     and row["adx"] >= self.config.exit_adx and not row["down_breakout"])
        elif self.confirmed == "BEARISH":
            valid = (row["close"] < row["ema_slow"] and row["ema_slope_atr"] < 0
                     and row["adx"] >= self.config.exit_adx and not row["up_breakout"])
        else:
            valid = self.confirmed == "NEUTRAL" and current == "NEUTRAL"
        if self.confirmed != "UNCERTAIN" and not valid:
            if current == self.confirmed:
                current = "UNCERTAIN"
            self.pending, self.count = "UNCERTAIN", 0
        if not valid or current not in ("UNCERTAIN", self.confirmed):
            self.confirmed = "UNCERTAIN"
        if current == "UNCERTAIN":
            self.pending, self.count = "UNCERTAIN", 0
        elif current == self.pending:
            self.count += 1
        else:
            self.pending, self.count = current, 1
        if self.count >= self.config.confirmations:
            self.confirmed = current
        if self.confirmed != "UNCERTAIN":
            return self.confirmed, "CONFIRMED"
        return "UNCERTAIN", "PENDING" if current != "UNCERTAIN" else "UNCERTAIN"
