"""Non-trading candle audit used to exercise the shared research pipeline."""

from .models import Decision, MarketEvent, json_object


class CandleAuditStrategy:
    name = "candle-audit"
    version = "1"
    description = "Completed-candle data audit only; no regime decisions, fills, or orders."

    def configuration(self) -> dict:
        return {}

    def initial_state(self) -> dict:
        return {"observations": 0, "valid": 0, "invalid": 0}

    def on_event(self, event: MarketEvent, state: dict) -> Decision:
        if event.kind != "candle":
            return Decision("skip", "Candle audit does not process this event kind", json_object(state))
        data = event.data
        if type(data.get("valid")) is not bool:
            raise ValueError("Candle data quality is required")
        valid = data["valid"]
        state["observations"] += 1
        state["valid" if valid else "invalid"] += 1
        reason = "Completed candle observed; trading is disabled" if valid else data.get("issue")
        if not reason:
            raise ValueError("Invalid candles require an explicit issue")
        return Decision("observe" if valid else "skip", reason, json_object(state))
