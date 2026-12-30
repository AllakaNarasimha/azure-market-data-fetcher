"""Lot sizes of Fyers underlyings by expiry, saved once per symbol as a local parquet file.

    results/lot-sizes/<UNDERLYING>.parquet    columns: from_expiry (YYYY-MM-DD), lot_size, source

A row means: contracts expiring on or after `from_expiry` have `lot_size`, until the next row. `LotSizeStore.ensure`
fetches a symbol once; when its file exists it does nothing, so later runs and other callers only read.

Sources: the dated table `lot_sizes.json` (NIFTY, BANKNIFTY), else today's lot size from the Fyers F&O master,
which only holds live contracts and is therefore recorded with source `fyers_master_today`.
"""
import json
import logging
import os
import re
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Optional

import pandas as pd

from brokers.broker_data_manager import FyersSymbolMaster
from utils.parquet_options import PARQUET_COMPRESSION

logger = logging.getLogger(__name__)
TABLE_FILE = Path(__file__).with_name("lot_sizes.json")
DEFAULT_YEARS = 5
TABLE_SOURCE, MASTER_SOURCE = "dated_table", "fyers_master_today"

_INDEX_UNDERLYINGS = {"NIFTY50-INDEX": "NIFTY", "NIFTYBANK-INDEX": "BANKNIFTY"}


def default_lot_size_dir() -> Path:
    """`LOCAL_RESULTS_DIR/lot-sizes` when the runner set it, else `results/lot-sizes` under the working directory."""
    return Path(os.environ.get("LOCAL_RESULTS_DIR") or "results") / "lot-sizes"


def underlying_name(symbol: str) -> str:
    """`NSE:NIFTY50-INDEX` -> `NIFTY`, `NSE:RELIANCE-EQ` -> `RELIANCE`: the name the F&O master lists."""
    name = symbol.split(":")[-1]
    return _INDEX_UNDERLYINGS.get(name) or re.sub(r"-(EQ|INDEX)$", "", name)


def index_spot_to_underlying(symbol: str) -> str:
    """The F&O underlying name for an index spot symbol (`NSE:NIFTY50-INDEX` -> `NIFTY`); any other symbol unchanged."""
    return underlying_name(symbol) if symbol.endswith("-INDEX") else symbol


def _table_entries(name: str) -> list[dict]:
    entries = json.loads(TABLE_FILE.read_text(encoding="utf-8")).get(name)
    return entries if isinstance(entries, list) else []


def historical_lot_size(symbol: str, expiry: str) -> int:
    """Use only the dated local table; never substitute today's broker contract size."""
    entries = [row for row in _table_entries(underlying_name(symbol)) if row["from_expiry"] <= expiry]
    if not entries:
        raise ValueError(f"No dated historical lot size for {symbol}, expiry {expiry}")
    return int(max(entries, key=lambda row: row["from_expiry"])["lot_size"])

def _master_lot_size(name: str) -> Optional[int]:
    try:
        return FyersSymbolMaster().get_lot_size(name)
    except Exception:
        logger.warning("Lot size for %s is not available", name, exc_info=True)
        return None


class LotSizeStore:
    def __init__(
        self, directory=None, master_lot_size: Callable[[str], Optional[int]] = _master_lot_size,
        today: Callable[[], date] = date.today,
    ):
        self._dir = Path(directory) if directory is not None else default_lot_size_dir()
        self._master = master_lot_size
        self._today = today
        self._frames: dict[str, pd.DataFrame] = {}

    def file(self, symbol: str) -> Path:
        return self._dir / f"{underlying_name(symbol)}.parquet"

    def ensure(self, symbol: str, years: int = DEFAULT_YEARS) -> bool:
        """Saves the lot sizes of the last `years` years of `symbol` unless already saved; False when nothing could be fetched."""
        file = self.file(symbol)
        if file.exists():
            return True
        name = underlying_name(symbol)
        start = (self._today() - timedelta(days=round(years * 365))).isoformat()
        rows = self._rows_from_table(name, start)
        if not rows:
            size = self._master(name)
            if size is None:
                return False
            rows = [{"from_expiry": start, "lot_size": size, "source": MASTER_SOURCE}]
        file.parent.mkdir(parents=True, exist_ok=True)
        pd.DataFrame(rows).to_parquet(file, index=False, compression=PARQUET_COMPRESSION)
        self._frames.pop(name, None)
        return True

    @staticmethod
    def _rows_from_table(name: str, start: str) -> list[dict]:
        """Table entries from the one in force at `start` onwards, the first one moved to `start`."""
        entries = sorted(_table_entries(name), key=lambda entry: entry["from_expiry"])
        in_force = [index for index, entry in enumerate(entries) if entry["from_expiry"] <= start]
        kept = entries[in_force[-1]:] if in_force else entries
        rows = [{"from_expiry": entry["from_expiry"], "lot_size": entry["lot_size"], "source": TABLE_SOURCE} for entry in kept]
        if rows and in_force:
            rows[0]["from_expiry"] = start
        return rows

    def _row(self, symbol: str, expiry: str) -> Optional[pd.Series]:
        name = underlying_name(symbol)
        if name not in self._frames:
            if not self.ensure(symbol):
                return None
            self._frames[name] = pd.read_parquet(self.file(symbol)).sort_values("from_expiry", ignore_index=True)
        frame = self._frames[name]
        known = frame[frame["from_expiry"] <= expiry]
        # An expiry before the saved range takes the earliest known size.
        return known.iloc[-1] if len(known) else frame.iloc[0]

    def lot_size(self, symbol: str, expiry: str) -> Optional[int]:
        """Lot size of contracts expiring on `expiry`; fetches the symbol first when it was never saved. None if unknown."""
        row = self._row(symbol, expiry)
        return None if row is None else int(row["lot_size"])

    def is_today_value(self, symbol: str, expiry: str) -> bool:
        """True when the size is today's Fyers value, so it can be wrong for a past expiry."""
        row = self._row(symbol, expiry)
        return row is not None and row["source"] == MASTER_SOURCE


_default_store: Optional[LotSizeStore] = None


def _default() -> LotSizeStore:
    global _default_store
    if _default_store is None:
        _default_store = LotSizeStore(default_lot_size_dir())
    return _default_store


def fyers_lot_size(symbol: str, expiry: str) -> Optional[int]:
    """Lot size for `symbol` and `expiry` from the saved files under results/lot-sizes (fetched once per symbol)."""
    return _default().lot_size(symbol, expiry)


def lot_size_is_today_value(symbol: str, expiry: str) -> bool:
    return _default().is_today_value(symbol, expiry)
