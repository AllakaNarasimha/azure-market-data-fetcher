"""Causal completed option bars for the shared historical HTTP stream."""

import hashlib
import json
import math
import sqlite3
import tempfile
from contextlib import closing
from datetime import date, datetime, time, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
import duckdb

from history_option_data.storage.duckdb_reader import OptionDataReader
from history_option_data.storage.lot_size import historical_lot_size
from history_option_data.storage.market_regime.candles import CandleAggregator
from history_option_data.storage.market_regime.data_adapter import HistoricalCandleAdapter
from history_option_data.storage.market_regime.indicators import IndicatorCalculator
from history_option_data.storage.store import OptionDataStore

from .models import MarketEvent, json_object


def indicators(close: pd.Series) -> dict[str, pd.Series]:
    groups = close.isna().cumsum()
    result = {}
    for period in (9, 21):
        result[f"ema{period}"] = close.groupby(groups).transform(
            lambda part: part.ewm(span=period, adjust=False, min_periods=period).mean())
    difference = close.groupby(groups).diff()

    def smoothed(values: pd.Series) -> pd.Series:
        return values.groupby(groups).transform(lambda part: IndicatorCalculator.rma(part, 14))

    gain = smoothed(difference.clip(lower=0))
    loss = smoothed(-difference.clip(upper=0))
    result["rsi14"] = (100 - 100 / (1 + gain / loss)).where(loss.ne(0), 100).where(gain.notna())
    result["rsi14"] = result["rsi14"].where(gain.ne(0) | loss.ne(0), 50)
    return result


def finite(value) -> float | None:
    return float(value) if value is not None and pd.notna(value) and math.isfinite(float(value)) else None


def _option_sections(reader, symbol, expiries, start, end, *, require_data=True):
    keys = ["expiry", "strike", "option_type", "day"]
    minute_keys = ["expiry", "strike", "option_type", "datetime"]
    carry = None
    previous = None
    found = False
    for history in reader.replay_candle_batches(symbol, expiries, start, end):
        found = True
        if history[["expiry", "strike"]].isna().any().any():
            raise ValueError("Invalid option contract expiry or strike metadata")
        history["datetime"] = pd.to_datetime(history["datetime"])
        if history["datetime"].dt.tz is None:
            history["datetime"] = history["datetime"].dt.tz_localize(CandleAggregator.INDIA)
        else:
            history["datetime"] = history["datetime"].dt.tz_convert(CandleAggregator.INDIA)
        if not history["datetime"].eq(history["datetime"].dt.floor("min")).all():
            raise ValueError("Option candles must align to one-minute boundaries")
        first = tuple(history[minute_keys].iloc[0])
        if first == previous or history.duplicated(minute_keys).any():
            raise ValueError("Duplicate contract minutes prevent reliable backtesting")
        previous = tuple(history[minute_keys].iloc[-1])
        history["day"] = history["datetime"].dt.date
        if carry is not None:
            history = pd.concat([carry, history], ignore_index=True)
        last_key = tuple(history[keys].iloc[-1])
        for key, section in history.groupby(keys, sort=False):
            if key == last_key:
                carry = section
            else:
                yield key, section
    if not found and require_data:
        raise ValueError("No option candles in the requested date range")
    if carry is not None:
        yield last_key, carry


def _contract_quotes(symbol, interval, key, section):
    expiry, strike, side, day = key
    expiry = pd.Timestamp(expiry).date().isoformat()
    if day > date.fromisoformat(expiry):
        return
    origin = datetime.combine(day, time(9, 15), tzinfo=CandleAggregator.INDIA)
    grid = pd.date_range(origin, periods=375 - 375 % interval, freq="min")
    minutes = section.set_index("datetime").reindex(grid)
    prices = minutes[["open", "high", "low", "close"]]
    valid = np.isfinite(prices).all(axis=1) & prices.gt(0).all(axis=1)
    valid &= minutes.high.ge(prices.max(axis=1)) & minutes.low.le(prices.min(axis=1))
    grouped = minutes.resample(f"{interval}min", origin=origin)
    aggregated = grouped.agg({"open": "first", "high": "max", "low": "min", "close": "last",
                              "volume": "sum"})
    for field in ("open_interest", "implied_volatility", "delta", "gamma", "theta", "vega"):
        aggregated[field] = minutes[field].iloc[interval - 1::interval].to_numpy()
    complete = valid.resample(f"{interval}min", origin=origin).sum().eq(interval)
    aggregated["close"] = aggregated["close"].where(complete)
    aggregated["open"] = minutes["open"].where(valid).iloc[::interval].to_numpy()
    # A missing minute invalidates the day's VWAP rather than silently dropping its volume.
    volume_valid = minutes.volume.ge(0) & np.isfinite(minutes.volume)
    all_known = (valid & volume_valid).resample(f"{interval}min", origin=origin).sum().eq(interval).cummin()
    typical = (minutes.high + minutes.low + minutes.close) / 3
    weighted = (typical * minutes.volume).resample(f"{interval}min", origin=origin).sum().cumsum()
    volume = aggregated.volume.cumsum()
    aggregated["vwap"] = (weighted / volume.where(volume.gt(0))).where(all_known)
    for name, values in indicators(aggregated.close).items():
        aggregated[name] = values
    lot_size = historical_lot_size(symbol, expiry)
    contract = f"{symbol}:{expiry}:{int(strike)}:{side}"
    for at, row in aggregated.iterrows():
        if finite(row.open) is None and finite(row.close) is None:
            continue
        stamp = (at.to_pydatetime() + timedelta(minutes=interval)).isoformat()
        quote = {"contract": contract, "expiry": expiry, "strike": int(strike), "option_type": side,
                 "lot_size": lot_size, "open": finite(row.open), "close": finite(row.close),
                 "delta": finite(row.delta) if complete.loc[at] else None,
                 "oi": finite(row.open_interest) if complete.loc[at] else None}
        quote.update({name: finite(row[column]) if complete.loc[at] else None
                      for name, column in (("iv", "implied_volatility"), ("gamma", "gamma"),
                                           ("theta", "theta"), ("vega", "vega"))})
        quote.update({name: finite(row[name]) for name in ("ema9", "ema21", "rsi14", "vwap")})
        yield stamp, json_object(quote)


def _underlying_bars(underlying: Path, symbol: str, start: str, end: str, interval: int):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    frame = HistoricalCandleAdapter(underlying).read(symbol, first, last)
    bars = CandleAggregator().aggregate(frame, first, last, interval)
    for name in ("ema9", "ema21", "rsi14"):
        bars[name] = np.nan
    for _, section in bars.groupby("session"):
        close = section["close"].where(section["valid"])
        for name, values in indicators(close).items():
            bars.loc[section.index, name] = values
    return bars


def _option_event(symbol, interval, expiries, sequence, row, session_end, quotes):
    as_of = row.as_of.to_pydatetime()
    data = {"symbol": symbol, "interval": interval, "valid": bool(row.valid), "issue": row.issue,
            "close": finite(row.close) if row.valid else None, "session_end": session_end,
            "options": quotes, "expiries": expiries}
    data.update({name: finite(getattr(row, name)) for name in ("ema9", "ema21", "rsi14")})
    return MarketEvent(sequence, f"{symbol}:{interval}:{as_of.isoformat()}", as_of, "candle", json_object(data))


def load_option_events(underlying: Path, store_root: Path, symbol: str, start: str, end: str,
                       interval: int, *, emit=None, temp_root=None) -> tuple[str, tuple[MarketEvent, ...]]:
    bars = _underlying_bars(underlying, symbol, start, end, interval)
    digest = hashlib.sha256()
    events = []
    with tempfile.TemporaryDirectory(prefix="option-quotes-", dir=temp_root) as directory:
        with closing(sqlite3.connect(Path(directory) / "quotes.sqlite")) as quotes:
            quotes.execute("CREATE TABLE quotes (stamp TEXT NOT NULL, quote TEXT NOT NULL)")
            with duckdb.connect() as connection:
                reader = OptionDataReader(OptionDataStore(store_root), connection=connection)
                expiries = [item for item in reader.expiries(symbol) if item >= start]
                if not expiries:
                    raise ValueError(f"No saved option expiries for {symbol}")
                for key, section in _option_sections(reader, symbol, expiries, start, end):
                    quotes.executemany("INSERT INTO quotes VALUES (?, ?)",
                                       _contract_quotes(symbol, interval, key, section))
            quotes.execute("CREATE INDEX quotes_by_stamp ON quotes(stamp)")
            for sequence, row in enumerate(bars.itertuples(index=False), 1):
                as_of = row.as_of.to_pydatetime()
                day_bars = bars[bars.session == row.session]
                option_rows = quotes.execute("SELECT quote FROM quotes WHERE stamp = ? ORDER BY rowid",
                                             (as_of.isoformat(),))
                event = _option_event(symbol, interval, expiries, sequence, row,
                                      row.as_of == day_bars.as_of.iloc[-1],
                                      [json.loads(item[0]) for item in option_rows])
                digest.update((json_object(event.to_dict()) + "\n").encode())
                if emit is None:
                    events.append(event)
                else:
                    emit(event)
    return digest.hexdigest(), tuple(events)
