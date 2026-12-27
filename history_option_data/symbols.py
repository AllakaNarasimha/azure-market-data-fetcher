"""Symbol conversion shared by local downloads and the viewer."""
from brokers.broker_data_manager import InstrumentResolver


def to_fyers_symbol(symbol: str) -> str:
    return InstrumentResolver.INDEX_SYMBOLS.get(symbol.upper()) or (symbol if ":" in symbol else f"NSE:{symbol}-EQ")
