from dataclasses import asdict, dataclass, fields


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
    fetch_underlying: bool = True
    expiry_batch_size: int | None = None  # expiries per batch of contract candles (oldest first); batches repeat until done
    retry_no_data: bool = False  # ask again for contracts recorded as no_data (normally final for expired contracts)
    expiry_dates_window_days: int = 365  # widest expiry-dates range per call; longer ranges become separate windows
    contract_history_days: int = 100  # candles per contract: this many days up to its expiry, in one call
    call_interval_seconds: float = 0.25  # pause between broker calls to stay under the rate limit
    rate_limit_code: int = -360
    rate_limit_retries: int = 5
    rate_limit_wait_seconds: float = 30

    def __post_init__(self):
        # A batch size below 1 would make the batch loop spin without downloading anything.
        if self.expiry_batch_size is not None and self.expiry_batch_size < 1:
            raise ValueError(f"expiry_batch_size must be at least 1, got {self.expiry_batch_size}")

    @classmethod
    def from_dict(cls, values: dict) -> "HistoryOptionDataConfig":
        known = {field.name for field in fields(cls)}
        data = {key: value for key, value in values.items() if key in known}
        data["symbols"] = tuple(data.get("symbols", ()))
        return cls(**data)

    def to_dict(self) -> dict:
        return {**asdict(self), "symbols": list(self.symbols)}
