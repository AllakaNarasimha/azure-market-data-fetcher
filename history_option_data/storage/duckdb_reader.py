"""DuckDB queries over the saved option-chain parquet files, for a strategy builder.

Reads what `OptionDataStore` writes (see `layout`): one parquet file per contract under
`history/<partition>/`, plus the underlying 1-minute candles written by the local candle cache. Nothing is loaded
into memory up front; each query reads only the files of the expiries it asks for, and minute-by-minute chain queries
keep the selected day in memory (`clear_cache` drops it). Prices come back as DOUBLE
and every frame is a pandas DataFrame, so a UI backend can serialise it directly.

Strike and option type are not stored inside the parquet files; they are read from the file name
(`NSE_NIFTY26N1725900CE.parquet` -> strike 25900, option type CE) and the expiry from the folder name.
"""
import re
from datetime import date, datetime
from pathlib import Path

import duckdb
import pandas as pd

from history_option_data.storage import catalog
from history_option_data.storage.layout import saved_expiries, symbol_folder
from history_option_data.storage.store import OptionDataStore
from history_option_data.storage.strike_selector import Leg, StrikeSelector, nearest_strike
from utils.parquet_options import PARQUET_COMPRESSION

DEFAULT_SNAPSHOT_DIR = Path("results") / "snapshots"
SESSION_OPEN_ORIGIN = "2000-01-03 09:15:00"  # buckets of any length start at the 09:15 market open
_DOUBLE_COLUMNS = ("open", "high", "low", "close", "implied_volatility", "delta", "gamma", "theta", "vega")
_BIGINT_COLUMNS = ("volume", "open_interest")
_GREEK_COLUMNS = ("implied_volatility", "delta", "gamma", "theta", "vega")
CACHED_DAYS = 3  # days of one query shape kept in memory for minute-by-minute stepping


class OptionDataReader:
    def __init__(self, store: OptionDataStore, underlying_dir=None, connection: duckdb.DuckDBPyConnection | None = None):
        self._store = store
        self._underlying_dir = Path(underlying_dir) if underlying_dir else None
        self._db = connection or duckdb.connect()
        self._day_tables: dict[tuple, str] = {}
        self._spot_days: dict[tuple, pd.DataFrame] = {}
        self._table_count = 0

    @property
    def underlying_dir(self) -> Path | None:
        return self._underlying_dir

    def clear_cache(self) -> None:
        """Forget the cached days; call it after new candles were downloaded."""
        for name in self._day_tables.values():
            self._db.execute(f"DROP TABLE IF EXISTS {name}")
        self._day_tables.clear()
        self._spot_days.clear()

    def expiries(self, symbol: str) -> list[str]:
        """Expiry dates that have contract candles saved, oldest first."""
        return saved_expiries(self._store.history_root, symbol, "_manifest.json")

    def has_greeks(self, symbol: str, expiry: str) -> bool:
        """Whether the saved candles of the expiry carry IV and Greeks, judged from one file's columns."""
        return catalog.has_greeks(self._store, symbol, expiry)

    def strikes(self, symbol: str, expiry: str) -> list[int]:
        frame = self._query(f"SELECT DISTINCT strike FROM {self._candles(symbol, [expiry])} ORDER BY strike")
        return frame["strike"].tolist()

    def trading_days(self, symbol: str, expiry: str) -> list[date]:
        frame = self._query(f"SELECT DISTINCT CAST(datetime AS DATE) AS day FROM {self._candles(symbol, [expiry])} ORDER BY day")
        return [value.date() for value in frame["day"]]

    def spot(self, symbol: str, at: datetime | str) -> float | None:
        """Last underlying close at or before `at`."""
        moment = pd.Timestamp(at)
        closes = self._spot_day(symbol, moment.date())
        known = closes[closes["datetime"] <= moment]
        return float(known["close"].iloc[-1]) if len(known) else None

    def chain_snapshot(self, symbol: str, expiry: str, at: datetime | str) -> pd.DataFrame:
        """One row per strike with ce_/pe_ columns for the chain at `at`.

        Per side: ltp, oi, iv, delta, gamma, theta, vega from the last candle at or before `at` (last_at is its time);
        volume summed over the day of `at`; prev_close and prev_oi from the last candle of an earlier day (None when there is none).
        """
        long = self._query(
            f"""WITH p AS (SELECT CAST(? AS TIMESTAMP) AS at, CAST(? AS DATE) AS day)
                SELECT strike, option_type,
                       arg_max(close, datetime) AS ltp, arg_max(open_interest, datetime) AS oi,
                       arg_max(implied_volatility, datetime) AS iv, arg_max(delta, datetime) AS delta,
                       arg_max(gamma, datetime) AS gamma, arg_max(theta, datetime) AS theta, arg_max(vega, datetime) AS vega,
                       max(datetime) AS last_at,
                       sum(volume) FILTER (WHERE CAST(datetime AS DATE) = p.day) AS volume,
                       arg_max(close, datetime) FILTER (WHERE CAST(datetime AS DATE) < p.day) AS prev_close,
                       arg_max(open_interest, datetime) FILTER (WHERE CAST(datetime AS DATE) < p.day) AS prev_oi
                FROM {self._day_table(symbol, expiry, at)} CROSS JOIN p WHERE datetime <= p.at
                GROUP BY strike, option_type""",
            [at, pd.Timestamp(at).date()],
        )
        sides = [long[long["option_type"] == side].drop(columns="option_type").set_index("strike").add_prefix(f"{side.lower()}_") for side in ("CE", "PE")]
        return sides[0].join(sides[1], how="outer").sort_index().reset_index()

    def save_chain_snapshot(self, symbol: str, expiry: str, at: datetime | str, directory=DEFAULT_SNAPSHOT_DIR) -> Path:
        """Write the chain at `at` to `<directory>/<symbol>_<expiry>_<YYYYMMDD_HHMMSS>.parquet` (ZSTD) and return the path."""
        moment = pd.Timestamp(at)
        name = f"{re.sub(r'[^A-Za-z0-9]+', '_', symbol).strip('_')}_{expiry}_{moment:%Y%m%d_%H%M%S}.parquet"
        file = Path(directory) / name
        file.parent.mkdir(parents=True, exist_ok=True)
        self.chain_snapshot(symbol, expiry, moment).to_parquet(file, index=False, compression=PARQUET_COMPRESSION)
        return file

    def save_day_snapshots(self, symbol: str, expiry: str, day: date | str, directory=DEFAULT_SNAPSHOT_DIR) -> list[Path]:
        """Save one snapshot for every minute of `day` that has a candle in the expiry."""
        return [self.save_chain_snapshot(symbol, expiry, minute, directory) for minute in self.chain_minutes(symbol, expiry, day)]

    def chain_minutes(self, symbol: str, expiry: str, day: date | str) -> list[pd.Timestamp]:
        """Minutes of `day` that have at least one candle in the expiry, oldest first."""
        frame = self._query(
            f"SELECT DISTINCT datetime FROM {self._day_table(symbol, expiry, day)} WHERE CAST(datetime AS DATE) = CAST(? AS DATE) ORDER BY datetime",
            [day],
        )
        return list(frame["datetime"])

    def atm_strike(self, symbol: str, expiry: str, at: datetime | str) -> int | None:
        """The traded strike closest to the spot at `at`."""
        spot = self.spot(symbol, at)
        strikes = self.traded_strikes(symbol, expiry, at)
        return nearest_strike(strikes, spot) if spot is not None and strikes else None

    def traded_strikes(self, symbol: str, expiry: str, at: datetime | str, option_type: str | None = None) -> list[int]:
        """Strikes with a candle at or before `at`, of `option_type` when given, else of either type."""
        frame = self._query(
            f"""SELECT DISTINCT strike FROM {self._day_table(symbol, expiry, at)}
                WHERE datetime <= ? AND (CAST(? AS VARCHAR) IS NULL OR option_type = ?) ORDER BY strike""",
            [at, option_type, option_type],
        )
        return frame["strike"].tolist()

    def resolve_strike(
        self, symbol: str, expiry: str, at: datetime | str, option_type: str, selector: StrikeSelector | str,
    ) -> int:
        """The strike a selector (ATM, ATM+1, OTM2, ITM1, DELTA=0.30) points to, using the market at `at`."""
        if isinstance(selector, str):
            selector = StrikeSelector.parse(selector)
        if selector.needs_delta:
            return selector.pick_by_delta(option_type, self.chain_snapshot(symbol, expiry, at))
        spot = self.spot(symbol, at)
        if spot is None:
            raise ValueError(f"no underlying candle at or before {at}")
        return selector.pick(option_type, self.traded_strikes(symbol, expiry, at, option_type), spot)

    def resolve_legs(self, symbol: str, expiry: str, legs: list[Leg], at: datetime | str) -> list[Leg]:
        """The same legs with every selector replaced by the strike it points to at `at`."""
        return [
            leg if isinstance(leg.strike, int)
            else Leg(self.resolve_strike(symbol, expiry, at, leg.option_type, leg.strike), leg.option_type, leg.quantity)
            for leg in legs
        ]

    def contract_candles(
        self, symbol: str, expiry: str, strike: int, option_type: str, start: datetime | str | None = None,
        end: datetime | str | None = None, minutes: int = 1,
    ) -> pd.DataFrame:
        """OHLCV, open interest, iv and greeks of one contract, resampled to `minutes`-minute bars."""
        if minutes < 1:
            raise ValueError("minutes must be at least 1")
        return self._query(
            f"""SELECT time_bucket(to_minutes(?), datetime, TIMESTAMP '{SESSION_OPEN_ORIGIN}') AS datetime,
                       first(open ORDER BY datetime) AS open, max(high) AS high, min(low) AS low,
                       last(close ORDER BY datetime) AS close, sum(volume) AS volume,
                       last(open_interest ORDER BY datetime) AS open_interest,
                       last(implied_volatility ORDER BY datetime) AS implied_volatility,
                       last(delta ORDER BY datetime) AS delta, last(gamma ORDER BY datetime) AS gamma,
                       last(theta ORDER BY datetime) AS theta, last(vega ORDER BY datetime) AS vega
                FROM {self._candles(symbol, [expiry])}
                WHERE strike = ? AND option_type = ? AND datetime >= COALESCE(CAST(? AS TIMESTAMP), TIMESTAMP '1900-01-01')
                  AND datetime <= COALESCE(CAST(? AS TIMESTAMP), TIMESTAMP '2200-01-01')
                GROUP BY 1 ORDER BY 1""",
            [minutes, strike, option_type, start, end],
        )

    def oi_summary(self, symbol: str, expiry: str, at: datetime | str) -> dict:
        """Total call and put open interest, put-call ratio and the max-pain strike at `at`."""
        frame = self._query(
            f"""WITH oi AS (
                    SELECT strike,
                           COALESCE(arg_max(open_interest, datetime) FILTER (WHERE option_type = 'CE'), 0) AS ce_oi,
                           COALESCE(arg_max(open_interest, datetime) FILTER (WHERE option_type = 'PE'), 0) AS pe_oi
                    FROM {self._day_table(symbol, expiry, at)} WHERE datetime <= ? GROUP BY strike),
                pain AS (
                    SELECT k.strike, sum(o.ce_oi * greatest(k.strike - o.strike, 0) + o.pe_oi * greatest(o.strike - k.strike, 0)) AS pain
                    FROM oi k CROSS JOIN oi o GROUP BY k.strike)
                SELECT (SELECT sum(ce_oi) FROM oi) AS call_oi, (SELECT sum(pe_oi) FROM oi) AS put_oi,
                       (SELECT strike FROM pain ORDER BY pain, strike LIMIT 1) AS max_pain""",
            [at],
        )
        row = frame.iloc[0]
        if pd.isna(row["call_oi"]):
            return {"call_oi": 0, "put_oi": 0, "pcr": None, "max_pain": None}
        call_oi, put_oi = int(row["call_oi"]), int(row["put_oi"])
        return {"call_oi": call_oi, "put_oi": put_oi, "pcr": put_oi / call_oi if call_oi else None, "max_pain": int(row["max_pain"])}

    def atm_straddle_series(self, symbol: str, expiry: str, day: date | str) -> pd.DataFrame:
        """Per minute of `day`: spot, the strike nearest to it, its CE and PE prices, their sum and the mean iv."""
        return self._query(
            f"""WITH legs AS (
                    SELECT datetime, strike,
                           max(close) FILTER (WHERE option_type = 'CE') AS ce, max(close) FILTER (WHERE option_type = 'PE') AS pe,
                           avg(implied_volatility) AS iv
                    FROM {self._candles(symbol, [expiry])} WHERE CAST(datetime AS DATE) = CAST(? AS DATE) GROUP BY datetime, strike
                    HAVING count(*) FILTER (WHERE option_type = 'CE') > 0 AND count(*) FILTER (WHERE option_type = 'PE') > 0),
                spot AS (SELECT datetime, close AS spot FROM {self._underlying(symbol)} WHERE CAST(datetime AS DATE) = CAST(? AS DATE))
                SELECT datetime, spot, arg_min(strike, abs(strike - spot)) AS strike, arg_min(ce, abs(strike - spot)) AS ce,
                       arg_min(pe, abs(strike - spot)) AS pe, arg_min(ce + pe, abs(strike - spot)) AS straddle,
                       arg_min(iv, abs(strike - spot)) AS iv
                FROM legs JOIN spot USING (datetime) GROUP BY datetime, spot ORDER BY datetime""",
            [day, day],
        )

    def iv_term_structure(self, symbol: str, at: datetime | str) -> pd.DataFrame:
        """ATM strike and mean ATM iv per expiry that already has candles at `at`."""
        spot = self.spot(symbol, at)
        expiries = self.expiries(symbol)
        if spot is None or not expiries:
            return pd.DataFrame(columns=["expiry", "atm_strike", "atm_iv"])
        return self._query(
            f"""WITH last AS (
                    SELECT expiry, strike, option_type, arg_max(implied_volatility, datetime) AS iv
                    FROM {self._candles(symbol, expiries)} WHERE datetime <= ? AND expiry >= CAST(? AS DATE) GROUP BY ALL),
                atm AS (SELECT expiry, arg_min(strike, abs(strike - ?)) AS strike FROM last GROUP BY expiry)
                SELECT expiry, strike AS atm_strike, avg(iv) AS atm_iv FROM last JOIN atm USING (expiry, strike)
                GROUP BY ALL ORDER BY expiry""",
            [at, pd.Timestamp(at).date(), spot],
        )

    def strategy_pnl_series(
        self, symbol: str, expiry: str, legs: list[Leg], entry_at: datetime | str, until: datetime | str | None = None,
        entry_price: str = "close",
    ) -> pd.DataFrame:
        """Mark-to-market P&L and net greeks per minute for a strategy started at `entry_at`.

        Selector legs (ATM+1, OTM2, DELTA=0.30, ...) are resolved with the market at `entry_at`. Each leg enters on its
        first candle at or after `entry_at` that day, at that candle's `entry_price` ("open" or "close"); the series
        starts when the last leg has entered.
        """
        if not legs:
            raise ValueError("a strategy needs at least one leg")
        if entry_price not in ("open", "close"):
            raise ValueError(f"entry_price must be open or close, got {entry_price!r}")
        candles = self._candles(symbol, [expiry])
        resolved = self.resolve_legs(symbol, expiry, legs, entry_at)
        wanted = (
            pd.DataFrame([{"strike": leg.strike, "option_type": leg.option_type, "quantity": leg.quantity} for leg in resolved])
            .groupby(["strike", "option_type"], as_index=False)["quantity"].sum()
        )
        self._db.register("strategy_legs", wanted)
        try:
            entries = self._query(
                f"""SELECT l.strike, l.option_type, l.quantity, first(c.{entry_price} ORDER BY c.datetime) AS entry_price,
                           min(c.datetime) AS entry_time
                    FROM strategy_legs l JOIN {candles} c USING (strike, option_type)
                    WHERE c.datetime >= ? AND CAST(c.datetime AS DATE) = CAST(? AS DATE) GROUP BY ALL""",
                [entry_at, entry_at],
            )
            if len(entries) != len(wanted):
                raise ValueError("some legs have no price at or after the entry time on that day")
            if entries["entry_price"].isna().any():
                raise ValueError("some legs have a missing entry price")
            self._db.register("strategy_entries", entries.drop(columns="entry_time"))
            return self._query(
                f"""SELECT c.datetime, sum((c.close - e.entry_price) * e.quantity) AS pnl,
                           sum(c.delta * e.quantity) AS net_delta, sum(c.gamma * e.quantity) AS net_gamma,
                           sum(c.theta * e.quantity) AS net_theta, sum(c.vega * e.quantity) AS net_vega
                    FROM {candles} c JOIN strategy_entries e USING (strike, option_type)
                    WHERE c.datetime >= ? AND c.datetime <= COALESCE(CAST(? AS TIMESTAMP), TIMESTAMP '2200-01-01')
                    GROUP BY c.datetime
                    HAVING count(*) = (SELECT count(*) FROM strategy_entries) AND count(c.close) = count(*)
                    ORDER BY c.datetime""",
                [entries["entry_time"].max(), until],
            )
        finally:
            self._db.unregister("strategy_legs")
            self._db.unregister("strategy_entries")

    def _day_table(self, symbol: str, expiry: str, at: datetime | date | str) -> str:
        """Name of an in-memory table holding the expiry's candles of one day plus each contract's last earlier candle.

        That is all a minute-by-minute chain needs (last known values, day volume, previous-day close and OI), so
        stepping through a day reads the parquet files once instead of once per minute.
        """
        day = pd.Timestamp(at).date()
        key = (symbol, expiry, day)
        if key not in self._day_tables:
            self._table_count += 1
            name = f"day_candles_{self._table_count}"
            self._run(
                f"""CREATE TEMP TABLE {name} AS
                    WITH c AS MATERIALIZED (SELECT * FROM {self._candles(symbol, [expiry])} WHERE CAST(datetime AS DATE) <= CAST(? AS DATE))
                    SELECT * FROM c WHERE CAST(datetime AS DATE) = CAST(? AS DATE)
                    UNION ALL
                    (SELECT * FROM c WHERE CAST(datetime AS DATE) < CAST(? AS DATE)
                     QUALIFY row_number() OVER (PARTITION BY strike, option_type ORDER BY datetime DESC) = 1)""",
                [day, day, day],
            )
            self._day_tables[key] = name
            self._evict(self._day_tables, lambda table: self._db.execute(f"DROP TABLE IF EXISTS {table}"))
        return self._day_tables[key]

    def _spot_day(self, symbol: str, day: date) -> pd.DataFrame:
        """Underlying closes of one day plus the last earlier close, oldest first, cached."""
        key = (symbol, day)
        if key not in self._spot_days:
            source = self._underlying(symbol)
            self._spot_days[key] = self._query(
                f"""SELECT datetime, close FROM {source} WHERE CAST(datetime AS DATE) = CAST(? AS DATE)
                    UNION ALL
                    (SELECT datetime, close FROM {source} WHERE CAST(datetime AS DATE) < CAST(? AS DATE) ORDER BY datetime DESC LIMIT 1)
                    ORDER BY datetime""",
                [day, day],
            )
            self._evict(self._spot_days, lambda _: None)
        return self._spot_days[key]

    @staticmethod
    def _evict(cache: dict, release) -> None:
        while len(cache) > CACHED_DAYS:
            release(cache.pop(next(iter(cache))))

    def _query(self, sql: str, params: list | None = None) -> pd.DataFrame:
        return self._run(sql, params).df()

    def _run(self, sql: str, params: list | None = None) -> duckdb.DuckDBPyConnection:
        try:
            return self._db.execute(sql, params or [])
        except duckdb.BinderException as error:
            if any(column in str(error) for column in _GREEK_COLUMNS):
                raise ValueError("these candles were saved without greeks; run option-chain-data again to download them") from error
            raise

    def replay_candles(self, symbol: str, expiries: list[str], start: str, end: str) -> pd.DataFrame:
        """Exact option minutes for isolated replay, with missing optional fields left null."""
        frame = self._query(
            f"""SELECT * FROM {self._candles(symbol, expiries, allow_missing=True)}
                WHERE CAST(datetime AS DATE) BETWEEN CAST(? AS DATE) AND CAST(? AS DATE)
                ORDER BY datetime, expiry, strike, option_type LIMIT 1000001""", [start, end])
        if len(frame) > 1000000:
            raise ValueError("Backtest exceeds 1,000,000 option minutes; use a shorter date range")
        return frame

    def _candles(self, symbol: str, expiries: list[str], *, allow_missing: bool = False) -> str:
        """SQL source of every option candle of the given expiries, with expiry, strike and option_type columns."""
        files = [self._store.history_folder(symbol, expiry) / "*.parquet" for expiry in expiries]
        found = [file for file in files if any(file.parent.glob("*.parquet"))]
        if not found:
            raise ValueError(f"no contract candles saved for {symbol} {', '.join(expiries)}")
        doubles = ", ".join(f"{column}::DOUBLE AS {column}" for column in _DOUBLE_COLUMNS)
        bigints = ", ".join(f"{column}::BIGINT AS {column}" for column in _BIGINT_COLUMNS)
        parquet = f"read_parquet([{', '.join(_quote(file) for file in found)}], filename = true, hive_partitioning = false, union_by_name = true)"
        columns = set(self._query(f"DESCRIBE SELECT * FROM {parquet}")["column_name"]) if allow_missing else None
        selected = ", ".join(column if columns is None or column in columns else f"NULL AS {column}"
                             for column in (*_DOUBLE_COLUMNS, *_BIGINT_COLUMNS))
        return rf"""(SELECT datetime, {doubles}, {bigints}, expiry, strike, option_type FROM (
            SELECT datetime, {selected},
                   TRY_CAST(regexp_extract(filename, 'expiry=([0-9-]+)', 1) AS DATE) AS expiry,
                   TRY_CAST(regexp_extract(filename, '[A-Z_]\d{{2}}(?:[A-Z]{{3}}|[1-9OND]\d{{2}})(\d+)(?:CE|PE)\.parquet$', 1) AS INTEGER) AS strike,
                   regexp_extract(filename, '(CE|PE)\.parquet$', 1) AS option_type
            FROM {parquet})
            WHERE option_type <> '')"""

    def _underlying(self, symbol: str) -> str:
        """SQL source of the underlying's 1-minute candles (datetime, close)."""
        if self._underlying_dir is None:
            raise ValueError("underlying_dir is needed to read the underlying candles")
        folder = symbol_folder(self._underlying_dir, symbol) / "interval=1"
        if not any(folder.glob("year=*/month=*/part-0.parquet")):
            raise ValueError(f"no underlying candles saved for {symbol} under {self._underlying_dir}")
        pattern = folder / "year=*" / "month=*" / "part-0.parquet"
        return f"(SELECT _datetime AS datetime, close::DOUBLE AS close FROM read_parquet({_quote(pattern)}, hive_partitioning = false))"


def _quote(path: Path) -> str:
    return "'" + path.as_posix().replace("'", "''") + "'"
