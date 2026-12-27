from dataclasses import asdict, dataclass, fields
from datetime import date


@dataclass(frozen=True)
class HistoryOptionDataConfig:
    """Everything one option-chain data download needs, as plain values.

    It has no behaviour and holds only JSON-friendly values, so a UI or another project can build it with
    `from_dict` and store it with `to_dict`.
    """

    symbols: tuple[str, ...]
    years: float = 3.0
    output_dir: str = "results/contracts/expiry-data"
    latest_expiries: int | None = None  # keep only the latest N expiries per symbol when downloading contract candles
    from_month: str | None = None  # contract candles only for expiries in this month (YYYY-MM) or later
    to_month: str | None = None  # ... and in this month or earlier
    fetch_underlying: bool = True
    expiry_batch_size: int | None = None  # expiries per batch of contract candles (oldest first); batches repeat until done
    retry_no_data: bool = False  # ask again for contracts recorded as no_data (normally final for expired contracts)
    retry_missing_greeks: bool = False
    force_retry_missing_greeks: bool = False
    expiry_dates_window_days: int = 365  # widest expiry-dates range per call; longer ranges become separate windows
    contract_history_days: int = 100  # candles per contract: this many days up to its expiry, in one call
    call_interval_seconds: float = 0.25  # pause before each broker call (per worker); the caps below are the hard limit
    parallel_calls: int = 1  # contract candle calls made at the same time; 1 = one after another. The caps below still apply across all of them
    max_calls_per_second: int | None = 5  # hard cap on broker calls in any one second; None = no cap
    max_calls_per_minute: int | None = 200  # hard cap in any one minute; None = no cap. Fyers documents 10/500 for Prime but answered with rate-limit errors at about 250 per minute
    rate_limit_code: int = -360
    rate_limit_retries: int = 5
    rate_limit_wait_seconds: float = 30
    trading_from: str | None = None
    trading_to: str | None = None

    def __post_init__(self):
        if not isinstance(self.retry_missing_greeks, bool) or not isinstance(self.force_retry_missing_greeks, bool):
            raise ValueError("Greek retry options must be booleans")
        if self.force_retry_missing_greeks and not self.retry_missing_greeks:
            raise ValueError("Force retry requires retry_missing_greeks")
        # A batch size below 1 would make the batch loop spin without downloading anything.
        if self.expiry_batch_size is not None and self.expiry_batch_size < 1:
            raise ValueError(f"expiry_batch_size must be at least 1, got {self.expiry_batch_size}")
        if self.parallel_calls < 1:
            raise ValueError(f"parallel_calls must be at least 1, got {self.parallel_calls}")
        if (self.trading_from is None) != (self.trading_to is None):
            raise ValueError("trading_from and trading_to must be provided together")
        if self.trading_from is not None and self.trading_to is not None:
            first = date.fromisoformat(self.trading_from)
            last = date.fromisoformat(self.trading_to)
            if first.isoformat() != self.trading_from or last.isoformat() != self.trading_to:
                raise ValueError("trading dates must use YYYY-MM-DD")
            if first > last:
                raise ValueError("trading_from must not be after trading_to")
            if self.from_month is not None or self.to_month is not None or self.latest_expiries is not None:
                raise ValueError("trading dates cannot be combined with expiry filters")

    @property
    def trading_range(self) -> tuple[str, str] | None:
        """The selected trading dates, or None when the download is not limited to a trading range."""
        if self.trading_from is None or self.trading_to is None:
            return None
        return self.trading_from, self.trading_to

    @classmethod
    def from_dict(cls, values: dict) -> "HistoryOptionDataConfig":
        known = {field.name for field in fields(cls)}
        data = {key: value for key, value in values.items() if key in known}
        data["symbols"] = tuple(data.get("symbols", ()))
        return cls(**data)

    def to_dict(self) -> dict:
        return {**asdict(self), "symbols": list(self.symbols)}
