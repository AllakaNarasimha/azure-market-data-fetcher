"""Replay confirmed regimes from historical completed candles."""

from datetime import date
from math import isfinite
from collections.abc import Iterator

import pandas as pd

from history_option_data.storage.strategy_availability import DataRequirement, StrategyAvailability

from .benchmark import RegimeAblations
from .candles import CandleAggregator
from .classifier import RegimeClassifier, RegimeConfig, Stabilizer
from .context import VixContext
from .derivative_context import FuturesVwapContext, OptionInterestContext
from .indicators import IndicatorCalculator


class MarketRegimeReplay:
    REQUIREMENTS = (
        DataRequirement("candle", "Underlying one-minute candles"),
        DataRequirement("previous_session", "Previous session candles"),
        DataRequirement("warmup", "Indicator warm-up"),
        DataRequirement("indicators", "Indicator inputs"),
        DataRequirement("vix", "India VIX", required=False),
        DataRequirement("vix_percentile", "India VIX percentile", required=False),
        DataRequirement("futures_vwap", "Futures VWAP", required=False),
        DataRequirement("pcr", "Option-chain PCR", required=False),
    )

    def __init__(self, config: RegimeConfig | None = None, aggregator: CandleAggregator | None = None,
                 calculator: IndicatorCalculator | None = None):
        self.config = config or RegimeConfig()
        self.aggregator = aggregator or CandleAggregator()
        self.calculator = calculator or IndicatorCalculator(
            self.config.ema_fast, self.config.ema_slow, self.config.indicator_period,
            self.config.atr_baseline, self.config.slope_bars,
        )
        self.classifier = RegimeClassifier(self.config)
        self.availability = StrategyAvailability(self.REQUIREMENTS)

    def _features(self, bars: pd.DataFrame) -> pd.DataFrame:
        values = self.calculator.calculate(bars)
        for column in values.columns:
            bars[column] = values[column]
        prior_high = bars["high"].shift(1).rolling(self.config.range_bars).max()
        prior_low = bars["low"].shift(1).rolling(self.config.range_bars).min()
        buffer = self.config.breakout_atr * bars["atr"]
        bars["range_upper"] = prior_high + buffer
        bars["range_lower"] = prior_low - buffer
        up_breakout = bars["close"] > prior_high + buffer
        down_breakout = bars["close"] < prior_low - buffer
        higher = (bars["high"] > bars["high"].shift(1)) & (bars["low"] > bars["low"].shift(1))
        lower = (bars["high"] < bars["high"].shift(1)) & (bars["low"] < bars["low"].shift(1))
        bars["up_structure"] = up_breakout | (higher.rolling(self.config.structure_bars).sum() == self.config.structure_bars)
        bars["down_structure"] = down_breakout | (lower.rolling(self.config.structure_bars).sum() == self.config.structure_bars)
        bars["up_breakout"] = up_breakout
        bars["down_breakout"] = down_breakout
        bars["in_range"] = (bars["close"] > prior_low + buffer) & (bars["close"] < prior_high - buffer)
        bars["recent_breakout"] = ((up_breakout | down_breakout)
                                   .rolling(self.config.breakout_memory, min_periods=self.config.breakout_memory)
                                   .max().fillna(1).astype(bool))
        bars["range_atr"] = (prior_high - prior_low) / bars["atr"].where(bars["atr"] > 0)
        bars["warmup"] = range(1, len(bars) + 1)
        return bars

    def observations(self, frame: pd.DataFrame, history_start: date, end: date, interval: int = 5,
                     vix: VixContext | None = None, futures: FuturesVwapContext | None = None,
                     options: OptionInterestContext | None = None) -> Iterator[dict]:
        bars = self.aggregator.aggregate(frame, history_start, end, interval)
        if bars.empty:
            return
        minutes = bars if interval == 1 else self.aggregator.aggregate(frame, history_start, end, 1)
        session_valid = minutes.groupby("session", sort=True)["valid"].all()
        previous_valid = session_valid.shift(1, fill_value=False).to_dict()
        sessions = list(session_valid.index)
        previous_session = {day: sessions[index - 1] if index else None for index, day in enumerate(sessions)}
        invalid_minutes = minutes.loc[~minutes["valid"]].groupby("session", sort=True)
        previous_issues = {
            day: (len(group), group.iloc[0]["issue"]) for day, group in invalid_minutes
        }
        previous_ohlc = minutes.groupby("session", sort=True).agg(
            {"open": "first", "high": "max", "low": "min", "close": "last"}
        ).shift(1).to_dict("index")
        segment_ids = (~bars["valid"]).cumsum()
        featured = {}
        for _, segment in bars[bars["valid"]].groupby(segment_ids):
            features = self._features(segment.reset_index(drop=True).copy())
            featured.update(zip(segment.index, features.to_dict("records")))

        futures = futures or FuturesVwapContext([])
        options = options or OptionInterestContext([], interval)
        for index, bar in bars.iterrows():
            features = featured.get(index)
            vix_data = vix.evaluate(bar["as_of"]) if vix is not None else {
                "india_vix": None, "vix_as_of": None, "vix_change_pct": None, "vix_percentile": None,
            }
            futures_data = futures.evaluate(bar["as_of"])
            option_data = options.evaluate(bar["as_of"])
            prior_day = previous_session[bar["session"]]
            prior_issue = previous_issues.get(prior_day)
            prior_reason = (
                f"Previous session {prior_day} has {prior_issue[0]} invalid minute(s): {prior_issue[1]}"
                if prior_issue else "Previous session candles are unavailable"
            )
            warmed = features is not None and features["warmup"] >= self.config.warmup_bars
            indicators_valid = features is not None and all(
                isfinite(features[name]) for name in
                ("adx", "atr", "atr_ratio", "ema_gap_atr", "ema_slope_atr", "range_atr")
            )
            checks = {
                "candle": (features is not None, bar["issue"]),
                "previous_session": (previous_valid[bar["session"]], prior_reason),
                "warmup": (warmed, f"Indicator warm-up has {features['warmup'] if features else 0} of "
                           f"{self.config.warmup_bars} bars"),
                "indicators": (indicators_valid, "Indicator inputs are unavailable"),
                "vix": (vix_data["india_vix"] is not None, "India VIX candle is unavailable"),
                "vix_percentile": (vix_data["vix_percentile"] is not None,
                                   "India VIX percentile requires a current candle and earlier daily history"),
                "futures_vwap": (futures_data["futures_vwap"] is not None, futures_data["vwap_reason"]),
                "pcr": (option_data["pcr"] is not None, option_data["pcr_reason"]),
            }
            assessment = self.availability.assess(checks)
            yield {"bar": bar, "features": features, "assessment": assessment,
                   "reasons": [checks[item.key][1] for item in self.REQUIREMENTS
                               if item.required and not checks[item.key][0]],
                   "previous_session": previous_ohlc[bar["session"]] if previous_valid[bar["session"]] else None,
                   "vix": vix_data, "futures": futures_data, "options": option_data}

    def run(self, frame: pd.DataFrame, symbol: str, history_start: date, start: date, end: date,
            vix: VixContext | None = None, interval: int = 5, check_only: bool = False,
            include_invalid: bool = False, futures: FuturesVwapContext | None = None,
            options: OptionInterestContext | None = None) -> list[dict]:
        state = Stabilizer(self.config)
        ablations = RegimeAblations(self.config)
        rows = []
        for observation in self.observations(frame, history_start, end, interval, vix, futures, options):
            bar, features, assessment = (observation[key] for key in ("bar", "features", "assessment"))
            vix_data, futures_data, option_data = (observation[key] for key in ("vix", "futures", "options"))
            valid = assessment["valid"]
            if check_only:
                if start <= bar["session"] <= end:
                    rows.append({"as_of": bar["as_of"].isoformat(), "assessment": assessment})
                continue
            reasons = observation["reasons"]
            evaluation = self.classifier.evaluate(features if valid else None, state, vix_data["vix_percentile"])
            current, direction, status, vol = (evaluation[key] for key in
                                                ("candidate", "direction", "direction_status", "volatility"))
            variants = ablations.update(current, features if valid else None, futures_data, vix_data, option_data)
            if start <= bar["session"] <= end and (valid or include_invalid):
                if valid:
                    reasons.extend([
                        f"Candidate {current}; direction {direction} ({status})",
                        f"Volatility {vol}",
                        "Research only; trading risk permission is not connected",
                        "Futures VWAP available as optional context" if futures_data["futures_vwap"] is not None
                        else futures_data["vwap_reason"],
                        "Observed option PCR available; complete strike coverage is unverified"
                        if option_data["pcr"] is not None else option_data["pcr_reason"],
                        "India VIX percentile unavailable" if vix_data["vix_percentile"] is None
                        else "India VIX percentile included in volatility",
                    ])
                rows.append({
                    "as_of": bar["as_of"].isoformat(), "underlying": symbol, "timeframe": f"{interval}m",
                    **evaluation,
                    "spot_close": float(bar["close"]) if features is not None else None,
                    "range_upper": float(features["range_upper"]) if features is not None
                    and isfinite(features["range_upper"]) else None,
                    "range_lower": float(features["range_lower"]) if features is not None
                    and isfinite(features["range_lower"]) else None,
                    "variants": variants,
                    "indicators": {
                        name: float(features[name]) if features is not None and isfinite(features[name]) else None
                        for name in ("ema_fast", "ema_slow", "adx", "atr", "ema_gap_atr", "ema_slope_atr", "atr_ratio",
                                     "range_atr")
                    },
                    "structure": {
                        name: bool(features[name]) if valid else None
                        for name in ("up_structure", "down_structure", "up_breakout", "down_breakout", "in_range",
                                     "recent_breakout")
                    },
                    "previous_session": observation["previous_session"],
                    "optional_context": {**futures_data, **option_data, **vix_data},
                    "data_quality": {"core_valid": bool(valid), "requirements": assessment["checks"],
                                     "vwap_available": futures_data["futures_vwap"] is not None,
                                     "pcr_available": option_data["pcr"] is not None,
                                     "vix_available": vix_data["india_vix"] is not None,
                                     "vix_percentile_available": vix_data["vix_percentile"] is not None,
                                     "ingestion_timestamp_available": False},
                    "reasons": reasons,
                })
        return rows
