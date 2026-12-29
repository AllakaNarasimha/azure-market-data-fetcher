"""Symbol conversion shared by local downloads and the viewer."""
from brokers.broker_data_manager import InstrumentResolver

INDIA_VIX = "NSE:INDIAVIX-INDEX"


def to_fyers_symbol(symbol: str) -> str:
    return InstrumentResolver.INDEX_SYMBOLS.get(symbol.upper()) or (symbol if ":" in symbol else f"NSE:{symbol}-EQ")


def is_history_only_symbol(symbol: str) -> bool:
    return to_fyers_symbol(symbol) == INDIA_VIX
