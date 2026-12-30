"""Validate saved one-minute candles and aggregate exchange sessions."""

from datetime import date, datetime, time, timedelta
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd

from schedulers.market_calendar import MarketCalendar


class CandleAggregator:
    INDIA = ZoneInfo("Asia/Kolkata")
    OPEN = time(9, 15)
    MINUTES_PER_SESSION = 375
    INTERVALS = (1, 3, 5, 15, 30, 60)

    def aggregate(self, frame: pd.DataFrame, start: date, end: date, interval: int = 5) -> pd.DataFrame:
        """Create completed session bars, retaining gaps as invalid bars."""
        if interval not in self.INTERVALS:
            raise ValueError(f"Interval must be one of {self.INTERVALS} minutes")
        required = {"datetime", "open", "high", "low", "close"}
        if not required.issubset(frame.columns):
            raise ValueError(f"Missing candle columns: {', '.join(sorted(required - set(frame.columns)))}")
        data = frame.loc[:, list(required)].copy()
        timestamps = pd.to_datetime(data["datetime"], errors="raise")
        if timestamps.isna().any():
            raise ValueError("Candle timestamps must not be missing")
        if timestamps.dt.tz is None:
            timestamps = timestamps.dt.tz_localize(self.INDIA)
        else:
            timestamps = timestamps.dt.tz_convert(self.INDIA)
        data["datetime"] = timestamps
        data = data.sort_values("datetime").set_index("datetime")
        if data.index.has_duplicates:
            raise ValueError("Duplicate candle timestamps")
        if not (data.index == data.index.floor("min")).all():
            raise ValueError("Candle timestamps must align to one-minute boundaries")
        for column in ("open", "high", "low", "close"):
            data[column] = pd.to_numeric(data[column], errors="coerce")

        frames = []
        for day in pd.date_range(start, end, freq="D"):
            if MarketCalendar.is_holiday(day):
                continue
            first = datetime.combine(day.date(), self.OPEN, tzinfo=self.INDIA)
            full_minutes = self.MINUTES_PER_SESSION - self.MINUTES_PER_SESSION % interval
            expected = pd.date_range(first, periods=full_minutes, freq="min")
            minutes = data.reindex(expected)
            prices = minutes[["open", "high", "low", "close"]]
            valid = np.isfinite(prices).all(axis=1) & (prices > 0).all(axis=1)
            valid &= minutes["high"] >= prices[["open", "low", "close"]].max(axis=1)
            valid &= minutes["low"] <= prices[["open", "high", "close"]].min(axis=1)
            grouped = minutes.resample(f"{interval}min", origin=first)
            bars = grouped.agg({"open": "first", "high": "max", "low": "min", "close": "last"})
            bars["valid"] = valid.resample(f"{interval}min", origin=first).sum().eq(interval)
            bars["issue"] = ""
            present = expected.isin(data.index)
            for position in np.flatnonzero(~bars["valid"].to_numpy()):
                start_index = position * interval
                stop_index = start_index + interval
                missing = expected[start_index:stop_index][~present[start_index:stop_index]]
                issues = []
                if len(missing):
                    times = ", ".join(timestamp.strftime("%H:%M") for timestamp in missing)
                    issues.append(f"Missing {len(missing)} one-minute candle(s): {times} IST")
                if present[start_index:stop_index].any():
                    section = prices.iloc[start_index:stop_index].iloc[present[start_index:stop_index]]
                    bad_fields = [column for column in section if not np.isfinite(section[column]).all()
                                  or (section[column] <= 0).any()]
                    if bad_fields:
                        issues.append(f"Invalid one-minute candle: missing or invalid {', '.join(bad_fields)}")
                    elif not valid.iloc[start_index:stop_index].iloc[present[start_index:stop_index]].all():
                        issues.append("Invalid one-minute candle: inconsistent OHLC")
                bars.iloc[position, bars.columns.get_loc("issue")] = "; ".join(issues)
            bars["as_of"] = bars.index + timedelta(minutes=interval)
            bars["session"] = day.date()
            frames.append(bars.reset_index(drop=True))
        if not frames:
            return pd.DataFrame(columns=["open", "high", "low", "close", "valid", "issue", "as_of", "session"])
        return pd.concat(frames, ignore_index=True)
