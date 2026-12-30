"""Optional India VIX context for historical decisions."""

from bisect import bisect_left, bisect_right
from datetime import timedelta
from math import isfinite

import pandas as pd

from schedulers.market_calendar import MarketCalendar


class VixContext:
    def __init__(self, candles: pd.DataFrame, lookback: int = 252, max_lag_seconds: int = 90):
        self.lookback = lookback
        self.max_lag_seconds = max_lag_seconds
        self.times = []
        self.values = []
        self.daily = {}
        self.days = []
        if candles.empty:
            return
        frame = candles.copy()
        timestamps = pd.to_datetime(frame["datetime"], errors="raise")
        if timestamps.dt.tz is None:
            timestamps = timestamps.dt.tz_localize("Asia/Kolkata")
        else:
            timestamps = timestamps.dt.tz_convert("Asia/Kolkata")
        frame["datetime"] = timestamps
        for column in ("open", "high", "low", "close"):
            frame[column] = pd.to_numeric(frame[column], errors="coerce")
        frame = frame.sort_values("datetime")
        if frame["datetime"].duplicated().any():
            raise ValueError("Duplicate India VIX candle timestamps")
        for item in frame.itertuples(index=False):
            moment, value = item.datetime.to_pydatetime(), item.close
            prices = (item.open, item.high, item.low, value)
            if (not all(pd.notna(price) and isfinite(price) and price > 0 for price in prices)
                    or item.high < max(item.open, item.low, value)
                    or item.low > min(item.open, item.high, value)
                    or not (9 * 60 + 15 <= moment.hour * 60 + moment.minute < 15 * 60 + 30)):
                continue
            self.times.append(moment)
            self.values.append(float(value))
            if moment.hour == 15 and moment.minute == 29:
                self.daily[moment.date()] = float(value)
        self.days = sorted(self.daily)

    def evaluate(self, as_of: pd.Timestamp) -> dict:
        as_of = as_of.to_pydatetime()
        index = bisect_right(self.times, as_of - timedelta(minutes=1)) - 1
        result = {"india_vix": None, "vix_as_of": None, "vix_change_pct": None, "vix_percentile": None}
        if index < 0:
            return result
        source = self.times[index]
        if source.date() != as_of.date() or (as_of - (source + timedelta(minutes=1))).total_seconds() > self.max_lag_seconds:
            return result
        current = self.values[index]
        result["india_vix"] = current
        result["vix_as_of"] = (source + timedelta(minutes=1)).isoformat()
        previous_day = as_of.date() - timedelta(days=1)
        while MarketCalendar.is_holiday(pd.Timestamp(previous_day)):
            previous_day -= timedelta(days=1)
        previous = self.daily.get(previous_day)
        if previous is not None:
            result["vix_change_pct"] = 100 * (current - previous) / previous
        end = bisect_left(self.days, as_of.date())
        history = self.days[max(0, end - self.lookback):end]
        if len(history) == self.lookback:
            result["vix_percentile"] = sum(self.daily[day] <= current for day in history) / self.lookback
        return result
