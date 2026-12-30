"""Read historical underlying candles saved by the local downloader."""

from datetime import date
from pathlib import Path

import pandas as pd

from history_option_data.storage.layout import symbol_folder


class HistoricalCandlesNotFound(ValueError):
    pass


class HistoricalCandleAdapter:
    def __init__(self, underlying_dir: Path):
        self.underlying_dir = Path(underlying_dir)

    def read(self, symbol: str, start: date, end: date) -> pd.DataFrame:
        folder = symbol_folder(self.underlying_dir, symbol) / "interval=1"
        files = []
        for month in pd.period_range(start, end, freq="M"):
            directory = folder / f"year={month.year}" / f"month={month.month}"
            files.extend(sorted(directory.glob("part-*.parquet")))
        if not files:
            raise HistoricalCandlesNotFound(f"No underlying candles saved for {symbol} in the requested history")
        frames = [pd.read_parquet(file, columns=["_datetime", "open", "high", "low", "close"]) for file in files]
        result = pd.concat(frames, ignore_index=True).rename(columns={"_datetime": "datetime"})
        timestamps = pd.to_datetime(result["datetime"], errors="raise")
        result["datetime"] = timestamps
        days = timestamps.dt.date
        return result.loc[(days >= start) & (days <= end)].copy()
