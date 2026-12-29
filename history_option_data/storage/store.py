"""Reads and writes the option-chain data folders described in `layout`."""
import hashlib
import tempfile
from datetime import date
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq

from history_option_data.storage.layout import (
    CONTRACTS_FILE, MANIFEST_NAME, candle_file_name, expiry_folder, read_json, replace_file, saved_expiries, write_json,
)
from history_option_data.models.manifest import ExpiryManifest
from utils.parquet_options import PARQUET_COMPRESSION


FLOAT_COLUMNS = ("open", "high", "low", "close", "implied_volatility", "delta", "gamma", "theta", "vega")
GREEK_COLUMNS = {"implied_volatility", "delta", "gamma", "theta", "vega"}
PRICE_COLUMNS = ("open", "high", "low", "close", "volume", "open_interest")
DATA_COLUMNS = PRICE_COLUMNS + tuple(sorted(GREEK_COLUMNS))
MISSING_CANDLE = 1 << len(DATA_COLUMNS)


def greek_gap_masks(frame: pd.DataFrame, start: str, end: str) -> dict[pd.Timestamp, int]:
    """Map candle times to missing Greek fields within an inclusive date range."""
    days = frame["datetime"].dt.date
    selected = frame.loc[(days >= date.fromisoformat(start)) & (days <= date.fromisoformat(end))]
    missing = selected.reindex(columns=sorted(GREEK_COLUMNS)).isna()
    if not missing.any().any():
        return {}
    masks = sum(missing[column].astype("uint8") * (1 << index) for index, column in enumerate(sorted(GREEK_COLUMNS)))
    gaps = pd.DataFrame({"datetime": selected["datetime"], "mask": masks})
    result: dict[pd.Timestamp, int] = {}
    for row in gaps.loc[gaps["mask"] != 0].itertuples(index=False):
        result[row.datetime] = result.get(row.datetime, 0) | int(row.mask)
    return result


def fingerprint_greek_gaps(gaps: dict[pd.Timestamp, int]) -> str | None:
    if not gaps:
        return None
    digest = hashlib.sha256()
    for moment, mask in sorted(gaps.items()):
        digest.update(f"{moment.isoformat()}:{mask}\n".encode("ascii"))
    return digest.hexdigest()


def greek_gap_fingerprint(frame: pd.DataFrame, start: str, end: str) -> str | None:
    return fingerprint_greek_gaps(greek_gap_masks(frame, start, end))


def data_gap_masks(frame: pd.DataFrame, start: str, end: str, expected: pd.DatetimeIndex | None,
                   *, include_greeks: bool) -> dict[pd.Timestamp, int]:
    days = frame["datetime"].dt.date
    selected = frame.loc[(days >= date.fromisoformat(start)) & (days <= date.fromisoformat(end))]
    columns = DATA_COLUMNS if include_greeks else PRICE_COLUMNS
    missing = selected.reindex(columns=columns).isna()
    masks = sum(missing[column].astype("uint16") * (1 << DATA_COLUMNS.index(column)) for column in columns)
    gaps = pd.DataFrame({"datetime": selected["datetime"], "mask": masks})
    result: dict[pd.Timestamp, int] = {}
    for row in gaps.loc[gaps["mask"] != 0].itertuples(index=False):
        result[row.datetime] = result.get(row.datetime, 0) | int(row.mask)
    if expected is not None:
        for moment in expected.difference(pd.DatetimeIndex(selected["datetime"])):
            result[moment] = result.get(moment, 0) | MISSING_CANDLE
    return result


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

    def has_missing_greeks(self, symbol: str, expiry: str, contract: str, start: str, end: str) -> bool:
        file = self.history_folder(symbol, expiry) / candle_file_name(contract)
        if not file.exists():
            return False
        with pq.ParquetFile(file) as parquet:
            columns = set(parquet.schema_arrow.names)
            frame = parquet.read(columns=["datetime", *sorted(GREEK_COLUMNS & columns)]).to_pandas()
        days = frame["datetime"].dt.date
        selected = frame.loc[(days >= date.fromisoformat(start)) & (days <= date.fromisoformat(end))]
        return not selected.empty and (
            not GREEK_COLUMNS <= columns or bool(selected[list(GREEK_COLUMNS)].isna().any().any())
        )

    def greek_gap_masks(self, symbol: str, expiry: str, contract: str, start: str, end: str) -> dict[pd.Timestamp, int]:
        file = self.history_folder(symbol, expiry) / candle_file_name(contract)
        if not file.exists():
            return {}
        with pq.ParquetFile(file) as parquet:
            columns = set(parquet.schema_arrow.names)
            frame = parquet.read(columns=["datetime", *sorted(GREEK_COLUMNS & columns)]).to_pandas()
        return greek_gap_masks(frame, start, end)

    def greek_gap_fingerprint(self, symbol: str, expiry: str, contract: str, start: str, end: str) -> str | None:
        return fingerprint_greek_gaps(self.greek_gap_masks(symbol, expiry, contract, start, end))

    def data_gap_masks(self, symbol: str, expiry: str, contract: str, start: str, end: str,
                       expected: pd.DatetimeIndex | None, *, include_greeks: bool) -> dict[pd.Timestamp, int]:
        return self.data_gap_info(symbol, expiry, contract, start, end, expected, include_greeks=include_greeks)[0]

    def data_gap_info(self, symbol: str, expiry: str, contract: str, start: str, end: str,
                      expected: pd.DatetimeIndex | None, *, include_greeks: bool) -> tuple[dict[pd.Timestamp, int], bool]:
        file = self.history_folder(symbol, expiry) / candle_file_name(contract)
        with pq.ParquetFile(file) as parquet:
            columns = set(parquet.schema_arrow.names)
            frame = parquet.read(columns=["datetime", *sorted(set(DATA_COLUMNS) & columns)]).to_pandas()
        days = frame["datetime"].dt.date
        has_rows = bool(((days >= date.fromisoformat(start)) & (days <= date.fromisoformat(end))).any())
        return data_gap_masks(frame, start, end, expected, include_greeks=include_greeks), has_rows

    def verify_saved_candles(self, symbol: str, expiry: str, contract: str, response: dict) -> pd.DataFrame:
        expected = pd.DataFrame(response["candles"], columns=response["columns"])
        expected["datetime"] = pd.to_datetime(expected.pop("timestamp"), unit="s", utc=True).dt.tz_convert(
            "Asia/Kolkata").dt.tz_localize(None)
        expected = expected.drop_duplicates("datetime", keep="last").set_index("datetime")
        file = self.history_folder(symbol, expiry) / candle_file_name(contract)
        saved = pd.read_parquet(file).drop_duplicates("datetime", keep="last").set_index("datetime")
        if not expected.index.isin(saved.index).all() or not set(expected.columns).issubset(saved.columns):
            raise ValueError(f"Saved candles are missing returned rows or columns for {contract}")
        saved = saved.reindex(expected.index)
        for column in expected.columns:
            present = expected[column].notna()
            values = expected.loc[present, column].astype(saved[column].dtype)
            if not saved.loc[present, column].equals(values):
                raise ValueError(f"Saved candle values differ for {contract}: {column}")
        return saved

    def save_candles(self, symbol: str, expiry: str, contract: str, response: dict, *, merge: bool = False) -> tuple[int, str, str]:
        """Write a Fyers candle response as parquet (IST datetime, float32 prices and greeks, int32 volume/OI); returns (rows, first, last)."""
        frame = pd.DataFrame(response["candles"], columns=response["columns"])
        stamps = pd.to_datetime(frame.pop("timestamp"), unit="s", utc=True).dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
        frame.insert(0, "datetime", stamps)
        file = self.history_folder(symbol, expiry) / candle_file_name(contract)
        file.parent.mkdir(parents=True, exist_ok=True)
        if merge and file.exists():
            saved = pd.read_parquet(file).drop_duplicates("datetime", keep="last").set_index("datetime")
            latest = frame.drop_duplicates("datetime", keep="last").set_index("datetime")
            frame = latest.combine_first(saved).sort_index().reset_index()
        types = {c: "float32" for c in FLOAT_COLUMNS if c in frame} | {
            c: "Int32" if frame[c].isna().any() else "int32" for c in ("volume", "open_interest") if c in frame
        }
        frame = frame.astype(types)
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=file.parent, suffix=".tmp", delete=False) as handle:
                temporary = Path(handle.name)
            frame.to_parquet(temporary, index=False, compression=PARQUET_COMPRESSION)
            replace_file(temporary, file)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)
        return len(frame), frame["datetime"].min().isoformat(), frame["datetime"].max().isoformat()
