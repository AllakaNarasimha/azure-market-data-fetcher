"""Download the option-chain data of expired contracts: underlying candles, expiry dates, contract lists and
the last N days of candles per contract.

Nothing here depends on the local runner or on the Azure Functions host. Callers supply what is environment
specific: the Fyers client, the underlying-candle source and a symbol resolver. Entry point:

    fetcher = HistoryOptionDataFetcher(fyers_client, underlying_candles=..., symbol_resolver=...)
    result = fetcher.get_option_chain_data(HistoryOptionDataConfig(symbols=("NIFTY",), years=3))
"""
from history_option_data.models.config import HistoryOptionDataConfig
from history_option_data.fetcher import HistoryOptionDataFetcher, OptionChainDataResult
from history_option_data.clients.interfaces import FyersOptionDataApi, UnderlyingCandleSource
from history_option_data.storage.store import OptionDataStore

__all__ = [
    "FyersOptionDataApi", "HistoryOptionDataConfig", "HistoryOptionDataFetcher",
    "OptionChainDataResult", "OptionDataStore", "UnderlyingCandleSource",
]
