from dataclasses import asdict, dataclass, fields
from datetime import date

from utils.download_config import load_download_settings

_DEFAULTS = load_download_settings()


@dataclass(frozen=True)
class HistoryOptionDataConfig:
    """Everything one option-chain data download needs, as plain values.

    It has no behaviour and holds only JSON-friendly values, so a UI or another project can build it with
    `from_dict` and store it with `to_dict`.
    """

    symbols: tuple[str, ...]
    years: float = _DEFAULTS["years"]
    output_dir: str = "results/contracts/expiry-data"
    latest_expiries: int | None = _DEFAULTS["latest_expiries"]
    from_month: str | None = _DEFAULTS["from_month"]
    to_month: str | None = _DEFAULTS["to_month"]
    fetch_underlying: bool = _DEFAULTS["fetch_underlying"]
    enable_non_expired_expiries: bool = _DEFAULTS["enable_non_expired_expiries"]
    expiry_batch_size: int | None = _DEFAULTS["expiry_batch_size"]
    retry_no_data: bool = _DEFAULTS["retry_no_data"]
    retry_missing_greeks: bool = _DEFAULTS["retry_missing_greeks"]
    force_retry_missing_greeks: bool = _DEFAULTS["force_retry_missing_greeks"]
    expiry_dates_window_days: int = _DEFAULTS["expiry_dates_window_days"]
    contract_history_days: int = _DEFAULTS["contract_history_days"]
    call_interval_seconds: float = _DEFAULTS["call_interval_seconds"]
    parallel_calls: int = _DEFAULTS["parallel_calls"]
    max_calls_per_second: int | None = _DEFAULTS["max_calls_per_second"]
    max_calls_per_minute: int | None = _DEFAULTS["max_calls_per_minute"]
    rate_limit_code: int = _DEFAULTS["rate_limit_code"]
    rate_limit_retries: int = _DEFAULTS["rate_limit_retries"]
    rate_limit_wait_seconds: float = _DEFAULTS["rate_limit_wait_seconds"]
    trading_from: str | None = None
    trading_to: str | None = None

    def __post_init__(self):
        if not isinstance(self.enable_non_expired_expiries, bool):
            raise ValueError("enable_non_expired_expiries must be a boolean")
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
