"""Reads and writes the option-chain data folders described in `layout`."""
from datetime import date
from pathlib import Path

import pandas as pd

from history_option_data.storage.layout import (
    CONTRACTS_FILE, MANIFEST_NAME, candle_file_name, expiry_folder, read_json, saved_expiries, write_json,
)
from history_option_data.models.manifest import ExpiryManifest
from utils.parquet_options import PARQUET_COMPRESSION


FLOAT_COLUMNS = ("open", "high", "low", "close", "implied_volatility", "delta", "gamma", "theta", "vega")


class OptionDataStore:
    def __init__(self, output_dir):
        self.root = Path(output_dir)
        self.contracts_root = self.root / "all contracts"
        self.history_root = self.root / "history"

    def expiry_dates_file(self, symbol: str) -> Path:
        return self.root / "expiry-dates" / f"{symbol.replace(':', '_')}.json"

    def load_expiry_dates(self, symbol: str) -> dict | None:
        return read_json(self.expiry_dates_file(symbol))

    def save_expiry_dates(self, symbol: str, value: dict) -> None:
        write_json(self.expiry_dates_file(symbol), value)

    def contracts_file(self, symbol: str, expiry: str) -> Path:
        return expiry_folder(self.contracts_root, symbol, expiry) / CONTRACTS_FILE

    def has_final_contract_list(self, symbol: str, expiry: str) -> bool:
        """True when the saved list was fetched after the expiry day; a list taken earlier may still have been growing."""
        saved = read_json(self.contracts_file(symbol, expiry))
        return saved is not None and saved.get("fetched_on", "9999-12-31") > expiry

    def save_contracts(self, symbol: str, expiry: str, contracts: dict) -> None:
        write_json(self.contracts_file(symbol, expiry), {
            "symbol": symbol, "expiry_date": expiry, "fetched_on": date.today().isoformat(), **contracts,
        })

    def load_contract_names(self, symbol: str, expiry: str) -> list[str]:
        listing = read_json(self.contracts_file(symbol, expiry)) or {}
        return listing.get("futures", []) + listing.get("options", [])

    def expiries_with_contracts(self, symbol: str) -> list[str]:
        return saved_expiries(self.contracts_root, symbol, CONTRACTS_FILE)

    def history_folder(self, symbol: str, expiry: str) -> Path:
        return expiry_folder(self.history_root, symbol, expiry)

    def expiry_manifest(self, symbol: str, expiry: str, range_from: str, range_to: str, retry_no_data: bool = False) -> ExpiryManifest:
        return ExpiryManifest(self.history_folder(symbol, expiry), symbol, expiry, range_from, range_to, retry_no_data)

    def recorded_contracts(self, symbol: str, expiry: str) -> dict:
        return (read_json(self.history_folder(symbol, expiry) / MANIFEST_NAME) or {}).get("contracts", {})

    def save_candles(self, symbol: str, expiry: str, contract: str, response: dict) -> tuple[int, str, str]:
        """Write a Fyers candle response as parquet (IST datetime, float32 prices and greeks, int32 volume/OI); returns (rows, first, last)."""
        frame = pd.DataFrame(response["candles"], columns=response["columns"])
        stamps = pd.to_datetime(frame.pop("timestamp"), unit="s", utc=True).dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
        frame.insert(0, "datetime", stamps)
        types = {c: "float32" for c in FLOAT_COLUMNS if c in frame} | {c: "int32" for c in ("volume", "open_interest") if c in frame}
        file = self.history_folder(symbol, expiry) / candle_file_name(contract)
        file.parent.mkdir(parents=True, exist_ok=True)
        frame.astype(types).to_parquet(file, index=False, compression=PARQUET_COMPRESSION)
        return len(frame), stamps.min().isoformat(), stamps.max().isoformat()
