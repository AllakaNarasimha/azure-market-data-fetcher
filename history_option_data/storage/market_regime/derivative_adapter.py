"""Read saved derivative candles for historical market context."""

from collections import OrderedDict
from datetime import date, datetime, time, timedelta

import duckdb
import pandas as pd
import pyarrow.parquet as pq

from history_option_data.storage.layout import candle_file_name, saved_expiries, symbol_folder
from history_option_data.storage.store import OptionDataStore
from schedulers.market_calendar import MarketCalendar


class HistoricalDerivativeAdapter:
    def __init__(self, store: OptionDataStore, symbol: str):
        self.store = store
        self.symbol = symbol

    def _expiries(self) -> list[str]:
        folders = symbol_folder(self.store.history_root, self.symbol).glob("year=*/month=*/expiry=*")
        return sorted(set(self.store.expiries_with_contracts(self.symbol)) |
                      set(saved_expiries(self.store.history_root, self.symbol, "_manifest.json")) |
                      {folder.name.removeprefix("expiry=") for folder in folders if folder.is_dir()})

    @staticmethod
    def _sessions(start: date, end: date) -> list[date]:
        return [day.date() for day in pd.date_range(start, end) if not MarketCalendar.is_holiday(day)]

    def available_expiries(self, start: date, end: date) -> dict[str, list[str]]:
        result = {"futures": [], "options": []}
        sessions = self._sessions(start, end)
        with duckdb.connect() as connection:
            for expiry in self._expiries():
                expiry_date = date.fromisoformat(expiry)
                eligible = [day for day in sessions if day <= expiry_date <= day + timedelta(days=99)]
                if not eligible:
                    continue
                folder = self.store.history_folder(self.symbol, expiry)
                for kind, patterns in (("futures", ("*FUT.parquet",)), ("options", ("*CE.parquet", "*PE.parquet"))):
                    files = [str(file) for pattern in patterns for file in folder.glob(pattern)]
                    if not files:
                        continue
                    found = connection.execute(
                        """SELECT 1 FROM read_parquet(?, union_by_name=true, hive_partitioning=false)
                           WHERE datetime >= ? AND datetime < ?
                             AND CAST(datetime AS DATE) IN (SELECT unnest(?::DATE[]))
                             AND hour(datetime) * 60 + minute(datetime) BETWEEN 555 AND 929
                           LIMIT 1""",
                        [files, datetime.combine(eligible[0], time.min),
                         datetime.combine(eligible[-1] + timedelta(days=1), time.min), eligible],
                    ).fetchone()
                    if found:
                        result[kind].append(expiry)
        return result

    def futures(self, start: date, end: date, selected_expiry: str | None = None):
        candidates = {}
        for expiry in self._expiries():
            if expiry < start.isoformat():
                continue
            names = {name for name in self.store.load_contract_names(self.symbol, expiry) if name.endswith("FUT")}
            folder = self.store.history_folder(self.symbol, expiry)
            files = list(folder.glob("*FUT.parquet"))
            names.update(file.stem.replace("_", ":", 1) for file in files)
            if names:
                candidates[expiry] = sorted(names)
        cached = {}
        for day in self._sessions(start, end):
            eligible = [expiry for expiry in candidates if day.isoformat() <= expiry <= (day + timedelta(days=99)).isoformat()
                        and (selected_expiry is None or expiry == selected_expiry)]
            chosen = None
            for expiry in eligible:
                contracts = candidates[expiry]
                if len(contracts) != 1:
                    chosen = {"expiry": expiry, "reason": "Multiple futures contracts for this expiry"}
                    break
                contract = contracts[0]
                file = self.store.history_folder(self.symbol, expiry) / candle_file_name(contract)
                if expiry not in cached:
                    if not file.exists():
                        cached[expiry] = None
                    else:
                        columns = {"datetime", "open", "high", "low", "close", "volume"}
                        available = set(pq.ParquetFile(file).schema_arrow.names)
                        if "datetime" not in available:
                            raise ValueError(f"Futures timestamps missing for {contract}")
                        cached[expiry] = pd.read_parquet(file, columns=sorted(columns & available)).reindex(
                            columns=["datetime", "open", "high", "low", "close", "volume"]
                        )
                frame = cached[expiry]
                if frame is None:
                    if selected_expiry:
                        chosen = {"expiry": expiry, "contract": contract, "reason": "Futures candle file is missing"}
                        break
                    continue
                timestamps = pd.to_datetime(frame["datetime"], errors="raise")
                daily = frame.loc[timestamps.dt.date == day]
                has_open = (timestamps.loc[daily.index].dt.time == time(9, 15)).any()
                if has_open or selected_expiry:
                    chosen = {"expiry": expiry, "contract": contract, "candles": daily}
                    break
            yield day, chosen or {"expiry": selected_expiry, "reason": "No futures contract observed at session open"}

    def options(self, start: date, end: date, interval: int, selected_expiry: str | None = None):
        expiries = self._expiries()
        cached = OrderedDict()
        with duckdb.connect() as connection:
            for day in self._sessions(start, end):
                eligible = [expiry for expiry in expiries if day.isoformat() <= expiry <= (day + timedelta(days=99)).isoformat()
                            and (selected_expiry is None or expiry == selected_expiry)]
                candidates = []
                first_snapshot = pd.Timestamp(datetime.combine(day, time(9, 15))) + timedelta(minutes=interval - 1)
                for expiry in eligible:
                    if expiry not in cached:
                        cached[expiry] = self._option_candles(connection, expiry, start, end, interval)
                        if len(cached) > 2:
                            cached.popitem(last=False)
                    else:
                        cached.move_to_end(expiry)
                    frame = cached[expiry]
                    if frame is None:
                        continue
                    timestamps = pd.to_datetime(frame["datetime"], errors="raise")
                    daily = frame.loc[timestamps.dt.date == day]
                    if daily.empty:
                        continue
                    candidates.append((expiry, daily))
                    if (timestamps.loc[daily.index] <= first_snapshot).any():
                        break
                yield day, {"candidates": candidates, "expiry": selected_expiry,
                            "reason": "No option expiry observed at this interval"}

    def _option_candles(self, connection, expiry: str, start: date, end: date, interval: int):
        folder = self.store.history_folder(self.symbol, expiry)
        files = sorted([*folder.glob("*CE.parquet"), *folder.glob("*PE.parquet")])
        if not files:
            return None
        paths = [str(file) for file in files]
        source = "read_parquet(?, filename=true, hive_partitioning=false, union_by_name=true)"
        columns = {row[0] for row in connection.execute(f"DESCRIBE SELECT * FROM {source}", [paths]).fetchall()}
        if "datetime" not in columns:
            raise ValueError(f"Option timestamps missing for expiry {expiry}")
        interest = "TRY_CAST(open_interest AS DOUBLE)" if "open_interest" in columns else "NULL::DOUBLE"
        first = max(start, date.fromisoformat(expiry) - timedelta(days=99))
        last = min(end, date.fromisoformat(expiry))
        if first > last:
            return None
        return connection.execute(
            f"""SELECT datetime,
                       TRY_CAST(regexp_extract(filename, '[A-Z_]\\d{{2}}(?:[A-Z]{{3}}|[1-9OND]\\d{{2}})(\\d+)(?:CE|PE)\\.parquet$', 1) AS INTEGER) AS strike,
                       regexp_extract(filename, '(CE|PE)\\.parquet$', 1) AS option_type,
                       {interest} AS open_interest
                FROM {source}
                WHERE datetime >= ? AND datetime < ?
                  AND hour(datetime) * 60 + minute(datetime) BETWEEN 555 AND 929
                  AND (hour(datetime) * 60 + minute(datetime) - 554) % ? = 0
                ORDER BY datetime, strike, option_type""",
            [paths, datetime.combine(first, datetime.min.time()),
             datetime.combine(last + timedelta(days=1), datetime.min.time()), interval],
        ).df()
