from typing import Sequence

from history_option_data.clients.interfaces import RangeUnderlyingCandleSource, UnderlyingCandleSource
from history_option_data.models.config import HistoryOptionDataConfig


class UnderlyingCandlesStep:
    name = "underlying candles"

    def __init__(self, source: UnderlyingCandleSource, config: HistoryOptionDataConfig):
        self._source, self._config = source, config

    def run(self, symbols: Sequence[str]) -> list[str]:
        trading_range = self._config.trading_range
        if trading_range is not None:
            if not isinstance(self._source, RangeUnderlyingCandleSource):
                raise TypeError("The underlying candle source does not support trading-date ranges")
            return list(self._source.sync_range(symbols, *trading_range))
        return list(self._source.sync(symbols, self._config.years))
