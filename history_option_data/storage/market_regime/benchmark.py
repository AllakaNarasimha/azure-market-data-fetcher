"""Chronological, research-only regime ablation and forward-outcome report."""

from datetime import timedelta
from math import isfinite

import pandas as pd

from .classifier import RegimeClassifier, RegimeConfig, Stabilizer


class RegimeAblations:
    NAMES = ("V1", "V2", "V3", "V4")

    def __init__(self, config: RegimeConfig):
        self.classifier = RegimeClassifier(config)
        self.states = {name: Stabilizer(config) for name in self.NAMES}

    def update(self, candidate: str, features: dict | None, vwap: dict, vix: dict, pcr: dict) -> dict:
        if features is None:
            return {name: self._invalid(name) for name in self.NAMES}
        confirmed = candidate
        if vwap["futures_vwap"] is not None:
            if (candidate == "BULLISH" and vwap["futures_close"] <= vwap["futures_vwap"]
                    or candidate == "BEARISH" and vwap["futures_close"] >= vwap["futures_vwap"]):
                confirmed = "UNCERTAIN"
        result = {}
        for name in self.NAMES:
            choice = candidate if name == "V1" else confirmed
            direction, status = self.states[name].update(choice, features)
            percentile = vix["vix_percentile"] if name in ("V3", "V4") else None
            volatility = self.classifier.volatility(features["atr_ratio"], percentile)
            result[name] = {
                "candidate": choice, "direction": direction, "status": status, "volatility": volatility,
                "signal": status == "CONFIRMED" and volatility not in ("EXTREME", "UNKNOWN"),
                "vwap_available": vwap["futures_vwap"] is not None,
                "vix_available": vix["vix_percentile"] is not None,
                "pcr_available": pcr["pcr"] is not None,
            }
        return result

    def _invalid(self, name: str) -> dict:
        direction, status = self.states[name].update("UNCERTAIN", None)
        return {"candidate": "UNCERTAIN", "direction": direction, "status": status,
                "volatility": "UNKNOWN", "signal": False, "vwap_available": False,
                "vix_available": False, "pcr_available": False}


class RegimeBenchmark:
    HORIZONS = (15, 30, 60)

    def build(self, periods: list[dict], minutes: pd.DataFrame, days: list[dict], interval: int) -> dict:
        months = sorted({day["date"][:7] for day in days})
        if len(months) < 3:
            splits = [("all", months)]
            split_reason = "At least three calendar months are needed for chronological train/validation/test."
        else:
            test_count = max(1, round(len(months) * 0.2))
            validation_count = max(1, round(len(months) * 0.2))
            splits = [
                ("test", months[-test_count:]),
                ("validation", months[-test_count - validation_count:-test_count]),
                ("train", months[:-test_count - validation_count]),
            ]
            split_reason = ""
        minute_lookup = {
            pd.Timestamp(row.as_of): row for row in minutes.itertuples(index=False)
        }
        outcomes = {row["as_of"]: self._outcomes(row, minute_lookup) for row in periods
                    if row["data_quality"]["core_valid"]}
        partitions = []
        for name, included in splits:
            selected = [row for row in periods if row["as_of"][:7] in included]
            selected_days = [day for day in days if day["date"][:7] in included]
            partitions.append({
                "name": name, "months": included, "days": len(selected_days),
                "skipped_days": sum(day["usable"] == 0 for day in selected_days),
                "variants": [self._variant(label, selected, outcomes, interval) for label in RegimeAblations.NAMES],
            })
        return {
            "partitions": partitions, "split_reason": split_reason,
            "method": "Chronological calendar months: oldest train, middle validation, newest test; no fitting.",
            "limitations": [
                "Research only; no option fills, charges, slippage or trading permission.",
                "Forward outcomes use complete same-session one-minute candles and exclude incomplete horizons.",
                "V4 adds PCR/OI as context only; it does not change direction or volatility.",
                "Expiry and option strike coverage reflect observed local data, not a complete point-in-time market universe.",
            ],
        }

    def _outcomes(self, row: dict, lookup: dict) -> dict:
        start = pd.Timestamp(row["as_of"])
        entry = row["spot_close"]
        if entry is None or not isfinite(entry) or entry <= 0:
            return {}
        result = {}
        for horizon in self.HORIZONS:
            sequence = [lookup.get(start + timedelta(minutes=step)) for step in range(1, horizon + 1)]
            if any(item is None or not item.valid or item.session != start.date() for item in sequence):
                continue
            high = max(item.high for item in sequence)
            low = min(item.low for item in sequence)
            close = sequence[-1].close
            result[horizon] = {
                "return_pct": (close - entry) * 100 / entry,
                "up_pct": max(0, high - entry) * 100 / entry,
                "down_pct": max(0, entry - low) * 100 / entry,
                "breakout": (
                    high > row["range_upper"] or low < row["range_lower"]
                    if row["range_upper"] is not None and row["range_lower"] is not None else None
                ),
            }
        return result

    def _variant(self, name: str, rows: list[dict], outcomes: dict, interval: int) -> dict:
        valid = [row for row in rows if row["data_quality"]["core_valid"]]
        confirmed = [row for row in valid if row["variants"][name]["status"] == "CONFIRMED"]
        signals = [row for row in confirmed if row["variants"][name]["signal"]]
        durations = []
        changes = 0
        previous_day = previous_direction = None
        last_confirmed = None
        length = 0
        for row in rows:
            state = row["variants"][name]
            day = row["as_of"][:10]
            direction = state["direction"] if state["status"] == "CONFIRMED" else None
            if day != previous_day:
                last_confirmed = None
            if direction:
                if last_confirmed and direction != last_confirmed:
                    changes += 1
                last_confirmed = direction
            if day != previous_day or direction != previous_direction:
                if length:
                    durations.append(length * interval)
                length = 0
            if direction:
                length += 1
            previous_day, previous_direction = day, direction
        if length:
            durations.append(length * interval)
        horizons = {}
        for horizon in self.HORIZONS:
            directional = []
            neutral = []
            for row in signals:
                value = outcomes.get(row["as_of"], {}).get(horizon)
                if value is None:
                    continue
                direction = row["variants"][name]["direction"]
                if direction == "BULLISH":
                    directional.append((value["return_pct"], value["up_pct"], value["down_pct"]))
                elif direction == "BEARISH":
                    directional.append((-value["return_pct"], value["down_pct"], value["up_pct"]))
                elif direction == "NEUTRAL" and value["breakout"] is not None:
                    neutral.append(value["breakout"])
            horizons[str(horizon)] = {
                "directional_samples": len(directional),
                "mean_signed_return_pct": self._mean([item[0] for item in directional]),
                "mean_favorable_excursion_pct": self._mean([item[1] for item in directional]),
                "mean_adverse_excursion_pct": self._mean([item[2] for item in directional]),
                "neutral_samples": len(neutral), "neutral_breakout_rate": self._mean(neutral),
            }
        return {
            "name": name, "periods": len(rows), "valid_periods": len(valid),
            "confirmed_periods": len(confirmed), "research_signals": len(signals),
            "coverage": len(confirmed) / len(valid) if valid else None,
            "direction_changes": changes, "mean_confirmed_duration_minutes": self._mean(durations),
            "vwap_periods": sum(row["variants"][name]["vwap_available"] for row in valid),
            "vix_percentile_periods": sum(row["variants"][name]["vix_available"] for row in valid),
            "pcr_periods": sum(row["variants"][name]["pcr_available"] for row in valid),
            "horizons": horizons,
        }

    @staticmethod
    def _mean(values: list) -> float | None:
        return sum(values) / len(values) if values else None
