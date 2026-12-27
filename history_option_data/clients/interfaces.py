from typing import Callable, Protocol, Sequence, runtime_checkable

ActiveContractSource = Callable[[str, str, str], dict[str, dict[str, list[str]]]]


class FyersOptionDataApi(Protocol):
    """Fyers calls for expired contracts and active-contract history."""

    def expiry_dates(self, data: dict) -> dict: ...

    def history_underlying_symbols(self, data: dict) -> dict: ...

    def fno_historical_data(self, data: dict) -> dict: ...

    def history(self, data: dict) -> dict: ...


class UnderlyingCandleSource(Protocol):
    """Brings the 1-minute candles of the underlying symbols up to date; returns the symbols that failed."""

    def sync(self, symbols: Sequence[str], years: float) -> list[str]: ...


@runtime_checkable
class RangeUnderlyingCandleSource(Protocol):
    def sync_range(self, symbols: Sequence[str], start: str, end: str) -> list[str]: ...
