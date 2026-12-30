"""Causal futures VWAP and option open-interest context."""

from datetime import datetime, time, timedelta
from math import isfinite
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd


class FuturesVwapContext:
    INDIA = ZoneInfo("Asia/Kolkata")

    def __init__(self, sessions):
        self.sessions = {}
        for day, source in sessions:
            frame = source.get("candles")
            if frame is None or frame.empty:
                self.sessions[day] = {key: value for key, value in source.items() if key != "candles"} | {"values": None}
                continue
            data = frame.copy()
            timestamps = pd.to_datetime(data.pop("datetime"), errors="raise")
            if timestamps.dt.tz is None:
                timestamps = timestamps.dt.tz_localize(self.INDIA)
            else:
                timestamps = timestamps.dt.tz_convert(self.INDIA)
            aligned = timestamps.dt.floor("min")
            invalid_timestamps = set(aligned[(timestamps != aligned) | aligned.duplicated(keep=False)])
            data.index = aligned
            data = data.loc[~data.index.duplicated(keep="first")]
            expected = pd.date_range(datetime.combine(day, time(9, 15), tzinfo=self.INDIA), periods=375, freq="min")
            data = data.reindex(expected)
            for column in ("open", "high", "low", "close", "volume"):
                data[column] = pd.to_numeric(data[column], errors="coerce")
            prices = data[["open", "high", "low", "close"]]
            valid = np.isfinite(prices).all(axis=1) & (prices > 0).all(axis=1)
            valid &= np.isfinite(data["volume"]) & (data["volume"] >= 0)
            valid &= data["high"] >= prices[["open", "low", "close"]].max(axis=1)
            valid &= data["low"] <= prices[["open", "high", "close"]].min(axis=1)
            valid &= ~valid.index.isin(invalid_timestamps)
            complete = valid.cummin()
            volume = data["volume"].fillna(0).cumsum()
            typical = (data["high"] + data["low"] + data["close"]) / 3
            vwap = (typical * data["volume"]).fillna(0).cumsum() / volume.where(volume > 0)
            first_invalid = (~valid).cummax()
            values = pd.DataFrame({"close": data["close"], "vwap": vwap,
                                   "available": complete & volume.gt(0), "invalid": first_invalid})
            self.sessions[day] = {key: value for key, value in source.items() if key != "candles"} | {"values": values}

    def evaluate(self, as_of: pd.Timestamp) -> dict:
        timestamp = pd.Timestamp(as_of)
        if timestamp.tz is None:
            raise ValueError("Futures context requires a timezone-aware timestamp")
        timestamp = timestamp.tz_convert(self.INDIA)
        source = self.sessions.get(timestamp.date())
        result = {"futures_vwap": None, "futures_close": None, "futures_contract": None,
                  "futures_expiry": None, "futures_as_of": None, "vwap_reason": "No saved futures contract"}
        if source is None:
            return result
        result.update(futures_contract=source.get("contract"), futures_expiry=source.get("expiry"))
        values = source["values"]
        moment = timestamp - timedelta(minutes=1)
        if values is None or moment not in values.index:
            result["vwap_reason"] = source.get("reason", "Futures candle is unavailable")
            return result
        row = values.loc[moment]
        if not row["available"]:
            result["vwap_reason"] = ("Futures candles or volume are missing or invalid since session open"
                                     if row["invalid"] else "Futures cumulative volume is zero")
            return result
        result.update(futures_vwap=float(row["vwap"]), futures_close=float(row["close"]),
                      futures_as_of=timestamp.isoformat(), vwap_reason="")
        return result


class OptionInterestContext:
    INDIA = ZoneInfo("Asia/Kolkata")

    def __init__(self, sessions, interval: int):
        self.interval = interval
        self.sessions = {}
        self.snapshots = {}
        for day, source in sessions:
            self.sessions[day] = {key: value for key, value in source.items() if key != "candidates"}
            groups = {}
            for expiry, frame in source.get("candidates", []):
                for timestamp, group in frame.groupby("datetime", sort=True):
                    moment = pd.Timestamp(timestamp)
                    moment = moment.tz_localize(self.INDIA) if moment.tz is None else moment.tz_convert(self.INDIA)
                    groups.setdefault(moment + timedelta(minutes=1), {})[expiry] = group
            seen = {}
            first = datetime.combine(day, time(9, 15), tzinfo=self.INDIA)
            for as_of in pd.date_range(first + timedelta(minutes=interval), periods=375 // interval, freq=f"{interval}min"):
                current_groups = groups.get(as_of, {})
                for expiry in current_groups:
                    seen.setdefault(expiry, set())
                if not seen:
                    continue
                expiry = min(seen)
                group = current_groups.get(expiry)
                if group is None:
                    self.snapshots[as_of] = {
                        "expiry": expiry, "universe": (), "pcr": None, "call_oi": None, "put_oi": None,
                        "observed": False,
                        "reason": "No current snapshot for the nearest observed option expiry",
                    }
                    continue
                keys = [(row.strike, row.option_type) for row in group.itertuples(index=False)]
                current = set(keys)
                seen[expiry].update(current)
                reason = ""
                unidentified = any(pd.isna(strike) or side not in ("CE", "PE") for strike, side in keys)
                if len(keys) != len(current) or unidentified:
                    reason = "Duplicate or unidentifiable option contracts"
                elif seen[expiry] != current:
                    reason = "Previously observed option contracts have no current candle"
                elif any(pd.isna(row.open_interest) or not isfinite(float(row.open_interest))
                         or row.open_interest < 0 for row in group.itertuples(index=False)):
                    reason = "Option open interest is missing or invalid"
                else:
                    calls = {strike for strike, side in current if side == "CE"}
                    puts = {strike for strike, side in current if side == "PE"}
                    if not calls or not puts:
                        reason = "Both call and put open interest are required"
                call_oi = float(group.loc[group["option_type"] == "CE", "open_interest"].sum()) if not reason else None
                put_oi = float(group.loc[group["option_type"] == "PE", "open_interest"].sum()) if not reason else None
                if not reason and call_oi == 0:
                    reason = "Call open interest is zero"
                self.snapshots[as_of] = {
                    "expiry": expiry, "universe": tuple(sorted(current)) if not unidentified else (),
                    "pcr": put_oi / call_oi if not reason else None,
                    "call_oi": call_oi, "put_oi": put_oi, "reason": reason, "observed": True,
                }

    def evaluate(self, as_of: pd.Timestamp) -> dict:
        timestamp = pd.Timestamp(as_of)
        if timestamp.tz is None:
            raise ValueError("Option context requires a timezone-aware timestamp")
        timestamp = timestamp.tz_convert(self.INDIA)
        source = self.sessions.get(timestamp.date())
        current = self.snapshots.get(timestamp)
        result = {"pcr": None, "pcr_change": None, "call_oi": None, "put_oi": None,
                  "pcr_expiry": source.get("expiry") if source else None, "pcr_as_of": None,
                  "pcr_strikes": [], "pcr_call_strikes": [], "pcr_put_strikes": [], "pcr_coverage": "unverified",
                  "pcr_reason": source.get("reason", "No option snapshot for this interval") if source
                  else "No saved option expiry"}
        if current is None:
            return result
        result.update(pcr=current["pcr"], call_oi=current["call_oi"], put_oi=current["put_oi"],
                      pcr_expiry=current["expiry"], pcr_as_of=timestamp.isoformat() if current["observed"] else None,
                      pcr_strikes=sorted({key[0] for key in current["universe"]}),
                      pcr_call_strikes=sorted({strike for strike, side in current["universe"] if side == "CE"}),
                      pcr_put_strikes=sorted({strike for strike, side in current["universe"] if side == "PE"}),
                      pcr_reason=current["reason"])
        previous_time = timestamp - timedelta(minutes=self.interval)
        previous = self.snapshots.get(previous_time) if previous_time.date() == timestamp.date() else None
        if (previous and previous["pcr"] is not None and current["pcr"] is not None
                and previous["expiry"] == current["expiry"] and previous["universe"] == current["universe"]):
            result["pcr_change"] = current["pcr"] - previous["pcr"]
        return result
