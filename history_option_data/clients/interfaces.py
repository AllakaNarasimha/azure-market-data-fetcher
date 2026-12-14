from typing import Protocol, Sequence


class FyersOptionDataApi(Protocol):
    """The three Fyers calls this package uses (fyers_apiv3 FyersModel provides them)."""

    def expiry_dates(self, data: dict) -> dict: ...

    def history_underlying_symbols(self, data: dict) -> dict: ...

    def fno_historical_data(self, data: dict) -> dict: ...


class UnderlyingCandleSource(Protocol):
    """Brings the 1-minute candles of the underlying symbols up to date; returns the symbols that failed."""

    def sync(self, symbols: Sequence[str], years: float) -> list[str]: ...
