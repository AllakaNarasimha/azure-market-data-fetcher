"""Injectable Markdown regime strategy and its causal historical feature adapter."""

import hashlib
from dataclasses import asdict
from datetime import date, timedelta
from math import isfinite
from pathlib import Path

from history_option_data.storage.market_regime.classifier import RegimeClassifier, RegimeConfig, Stabilizer

from .models import Decision, MarketEvent, json_object

STRUCTURE = ("up_structure", "down_structure", "up_breakout", "down_breakout", "in_range", "recent_breakout")
FEATURES = ("adx", "atr", "atr_ratio", "ema_fast", "ema_slow", "ema_gap_atr", "ema_slope_atr", "range_atr",
            "close") + STRUCTURE


class MarkdownRegimeStrategy:
    name = "md-regime-v1"
    version = "1"
    description = "NIFTY Markdown regime strategy: EMA/ADX/ATR/structure, confirmation and durable decisions. No orders."
    market_kind = "historical_regime"

    def __init__(self, configuration: dict | None = None):
        self.config = RegimeConfig(**configuration) if configuration is not None else RegimeConfig()
        self.classifier = RegimeClassifier(self.config)

    def configuration(self) -> dict:
        return asdict(self.config)

    def initial_state(self) -> dict:
        return {"observations": 0, "valid": 0, "invalid": 0, "warmup_events": 0,
                "selected_events": 0, "research_signals": 0, "last_regime": None,
                "stabilizer": Stabilizer(self.config).snapshot()}

    def on_event(self, event: MarketEvent, state: dict) -> Decision:
        data = event.data
        if (event.kind != "candle" or data.get("symbol") != "NSE:NIFTY50-INDEX" or data.get("interval") != 5
                or data.get("configuration") != self.configuration()
                or type(data.get("valid")) is not bool or type(data.get("research_period")) is not bool):
            raise ValueError("Markdown strategy requires NIFTY five-minute regime inputs with the saved configuration")
        valid = data["valid"]
        features = data.get("regime_inputs")
        if valid and (not isinstance(features, dict) or set(features) != set(FEATURES)):
            raise ValueError("Required regime features are missing")
        if not valid and not data.get("issue"):
            raise ValueError("Invalid regime inputs require an explicit issue")
        stabilizer = Stabilizer(self.config)
        stabilizer.restore(state["stabilizer"])
        result = self.classifier.evaluate(features if valid else None, stabilizer)
        result["research_signal"] &= data["research_period"]
        state["observations"] += 1
        state["valid" if valid else "invalid"] += 1
        state["selected_events" if data["research_period"] else "warmup_events"] += 1
        state["research_signals"] += int(result["research_signal"])
        state["stabilizer"] = stabilizer.snapshot()
        state["last_regime"] = result
        reason = (f"{result['candidate']} -> {result['direction']} ({result['direction_status']}); "
                  f"volatility {result['volatility']}; research only, no orders")
        if not data["research_period"]:
            reason = "Historical warm-up; " + reason
        if not valid:
            reason = data["issue"] + "; " + reason
        return Decision("observe" if valid else "skip", reason, json_object(state), json_object(result))


def load_regime_events(underlying: Path, symbol: str, start: str, end: str, interval: int,
                       configuration: dict) -> tuple[str, tuple[MarketEvent, ...]]:
    from history_option_data.storage.market_regime.data_adapter import HistoricalCandleAdapter
    from history_option_data.storage.market_regime.replay import MarketRegimeReplay

    if symbol != "NSE:NIFTY50-INDEX" or interval != 5:
        raise ValueError("Markdown strategy requires NIFTY and five-minute candles")
    config = RegimeConfig(**configuration)
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    history_start = first - timedelta(days=30)
    frame = HistoricalCandleAdapter(underlying).read(symbol, history_start, last)
    if frame.empty:
        raise ValueError("No saved NIFTY history is available for the Markdown strategy")
    earliest = frame["datetime"].min().date()
    engine = MarketRegimeReplay(config)
    digest = hashlib.sha256(json_object({"symbol": symbol, "start": start, "end": end,
                                        "interval": interval, "configuration": configuration, "schema": 1}).encode("utf-8"))
    events = []
    for observation in engine.observations(frame, history_start, last, interval):
        bar, features, assessment = (observation[key] for key in ("bar", "features", "assessment"))
        if bar["session"] < earliest:
            continue
        valid = bool(assessment["valid"])
        inputs = {key: bool(features[key]) if key in STRUCTURE else float(features[key])
                  for key in FEATURES} if valid else None
        data = {"symbol": symbol, "interval": interval, "configuration": configuration,
                "valid": valid, "issue": "; ".join(observation["reasons"]),
                "research_period": bar["session"] >= first, "regime_inputs": inputs,
                "close": float(bar["close"]) if features is not None and isfinite(bar["close"]) else None,
                "data_quality": assessment, "previous_session": observation["previous_session"]}
        event = MarketEvent(len(events) + 1, f"{symbol}:regime:{bar['as_of'].isoformat()}",
                            bar["as_of"].to_pydatetime(), "candle", json_object(data))
        digest.update((json_object(event.to_dict()) + "\n").encode("utf-8"))
        events.append(event)
    return digest.hexdigest(), tuple(events)
