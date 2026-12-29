"""Read-only report of what is already downloaded; never calls the broker."""
import bisect
import re
from datetime import date, timedelta

import pandas as pd
import pyarrow.parquet as pq

from history_option_data.storage.layout import MANIFEST_NAME, candle_file_name, expiry_folder, read_json, saved_expiries, symbol_folder
from history_option_data.models.manifest import NO_DATA, OK
from history_option_data.steps.date_ranges import trading_expiry_window
from history_option_data.storage.store import GREEK_COLUMNS, OptionDataStore, greek_gap_fingerprint

DEFAULT_GREEK_STRIKES_EACH_SIDE = 20
_OPTION_FILE = re.compile(r"[A-Z_]\d{2}(?:[A-Z]{3}|[1-9OND]\d{2})(\d+)(CE|PE)\.parquet$")


def _strike_windows(files, spots, count):
    """Find each side's available strike window at each underlying candle."""
    first_seen = {"CE": {}, "PE": {}}
    for file in files:
        match = _OPTION_FILE.search(file.name)
        if match is None:
            continue
        strike, side = int(match.group(1)), match.group(2)
        with pq.ParquetFile(file) as parquet:
            stamps = parquet.read(columns=["datetime"]).column(0).to_pandas().dropna()
        if not stamps.empty:
            first = stamps.min()
            existing = first_seen[side].get(strike)
            first_seen[side][strike] = min(first, existing) if existing is not None else first

    windows = {}
    for side, strikes in first_seen.items():
        pending = iter(sorted((first, strike) for strike, first in strikes.items()))
        next_strike = next(pending, None)
        available = []
        side_windows = {}
        for moment, spot in spots:
            while next_strike is not None and next_strike[0] <= moment:
                bisect.insort(available, next_strike[1])
                next_strike = next(pending, None)
            if not available or pd.isna(spot):
                continue
            position = bisect.bisect_left(available, spot)
            candidates = available[max(0, position - 1):min(len(available), position + 1)]
            atm = min(candidates, key=lambda value: (abs(value - spot), value))
            index = bisect.bisect_left(available, atm)
            side_windows[moment] = (available[max(0, index - count)],
                                    available[min(len(available) - 1, index + count)])
        windows[side] = side_windows
    return windows


def candle_coverage(cache_root, symbol: str, interval: str = "1") -> dict:
    """Days, rows and time range of a candle cache (symbol=/interval=/year=/month=/part-*.parquet), reading only `_datetime`."""
    folder = symbol_folder(cache_root, symbol) / f"interval={interval}"
    days, rows, months = set(), 0, 0
    for file in folder.glob("year=*/month=*/part-*.parquet"):
        stamps = pq.read_table(file, columns=["_datetime"]).column(0).to_pandas()
        days.update(stamps.dt.date.unique())
        rows += len(stamps)
        months += 1
    return {
        "months": months, "days": len(days), "rows": rows,
        "first": min(days).isoformat() if days else None, "last": max(days).isoformat() if days else None,
    }


def underlying_timestamps(cache_root, symbol: str, start: str, end: str) -> pd.DatetimeIndex | None:
    folder = symbol_folder(cache_root, symbol) / "interval=1"
    parts = []
    for month in pd.period_range(start, end, freq="M"):
        for file in (folder / f"year={month.year}" / f"month={month.month}").glob("part-*.parquet"):
            with pq.ParquetFile(file) as parquet:
                parts.append(parquet.read(columns=["_datetime"]).column(0).to_pandas())
    if not parts:
        return None
    stamps = pd.DatetimeIndex(pd.concat(parts, ignore_index=True))
    if stamps.hasnans:
        raise ValueError(f"Invalid underlying timestamps for {symbol}")
    days = stamps.normalize()
    stamps = stamps[(days >= pd.Timestamp(start)) & (days <= pd.Timestamp(end))]
    if stamps.has_duplicates:
        raise ValueError(f"Duplicate underlying timestamps for {symbol}")
    return stamps.sort_values() if not stamps.empty else None


def index_history_availability(cache_root, symbol: str, start: str, end: str) -> list[dict]:
    """Report observed index candles without implying complete intraday coverage."""
    stamps = underlying_timestamps(cache_root, symbol, start, end)
    observed = set(stamps.date) if stamps is not None else set()
    return [{"day": day.date().isoformat(), "underlying": day.date() in observed}
            for day in pd.date_range(start, end)]


def expiry_dates_coverage(store: OptionDataStore, symbol: str) -> dict:
    saved = store.load_expiry_dates(symbol) or {}
    return {"from": saved.get("from"), "to": saved.get("to"), "options": len(saved.get("options", [])), "futures": len(saved.get("futures", []))}


def has_greeks(store: OptionDataStore, symbol: str, expiry: str) -> bool:
    """Apply the reader's existing expiry eligibility rule."""
    first = next((file for file in expiry_folder(store.history_root, symbol, expiry).glob("*.parquet")
                  if file.stem.endswith(("CE", "PE"))), None)
    return first is not None and GREEK_COLUMNS <= set(pq.read_schema(first).names)


def option_day_expiries(store: OptionDataStore, symbol: str) -> dict[str, list[str]]:
    """Index observed option candle days and eligible, unexpired expiries."""
    days: dict[str, set[str]] = {}
    for expiry in saved_expiries(store.history_root, symbol, "_manifest.json"):
        if not has_greeks(store, symbol, expiry):
            continue
        last_day = date.fromisoformat(expiry)
        for file in store.history_folder(symbol, expiry).glob("*.parquet"):
            if not file.stem.endswith(("CE", "PE")):
                continue
            with pq.ParquetFile(file) as parquet:
                stamps = parquet.read(columns=["datetime"]).column(0).to_pandas()
            for day in stamps.dropna().dt.date.unique():
                if day <= last_day:
                    days.setdefault(day.isoformat(), set()).add(expiry)
    return {day: sorted(expiries) for day, expiries in sorted(days.items())}


_EMPTY_EXPIRY_STATS = {
    "options_with_greeks": 0, "options_without_greeks": 0, "options_unknown_greeks": 0,
    "options_no_improvement": 0, "options_greeks_not_provided": 0, "greek_window_complete": True,
}


def _day_skeleton(current: date, discovery: dict, today: str, historical_end: str,
                  enable_non_expired_expiries: bool) -> dict:
    """Build a day's expected-expiry baseline from the discovery record, before any files are read."""
    expiry_from, expiry_to = trading_expiry_window(current.isoformat(), current.isoformat())
    historical_complete = (expiry_from > historical_end or
                           (discovery.get("from", "9999-12-31") <= expiry_from
                            and discovery.get("to", "") >= min(expiry_to, historical_end)))
    active_complete = (not enable_non_expired_expiries or expiry_to < today or
                       (discovery.get("active_fetched_on") == today
                        and discovery.get("active_from", "9999-12-31") <= max(expiry_from, today)
                        and discovery.get("active_to", "") >= expiry_to))
    expected = set(discovery.get("options", [])) | set(discovery.get("active_options", []))
    return {"day": current.isoformat(), "underlying": False, "_expiry_data": {},
           "expiry_from": expiry_from, "expiry_to": expiry_to,
           "expected_expiries": sorted(expiry for expiry in expected if expiry_from <= expiry <= expiry_to
                                      and (enable_non_expired_expiries or expiry < today)),
           "expiry_discovery_complete": historical_complete and active_complete,
           **_EMPTY_EXPIRY_STATS, "expiries": set()}


def _mark_underlying_days(underlying_dir, symbol: str, days: dict) -> list:
    """Flag which days have underlying spot candles and return their close values, raising on duplicate timestamps."""
    underlying = symbol_folder(underlying_dir, symbol) / "interval=1"
    spot_frames = []
    for file in underlying.glob("year=*/month=*/part-*.parquet"):
        with pq.ParquetFile(file) as parquet:
            frame = parquet.read(columns=["_datetime", "close"]).to_pandas()
        for day in set(frame["_datetime"].dt.date):
            if day in days:
                days[day]["underlying"] = True
        spot_frames.append(frame.loc[frame["_datetime"].dt.date.isin(days)])
    spots = pd.concat(spot_frames, ignore_index=True).sort_values("_datetime") if spot_frames else pd.DataFrame(columns=["_datetime", "close"])
    if spots["_datetime"].duplicated().any():
        raise ValueError("Underlying candles have duplicate timestamps")
    return list(spots.itertuples(index=False, name=None))


def _retry_fingerprints(folder) -> dict:
    """Index each file's retried day ranges and the fingerprint recorded for each retry."""
    retries = (read_json(folder / MANIFEST_NAME) or {}).get("greek_retries", {})
    retry_files = {}
    for selected_range, contracts in retries.items():
        range_start, range_end = selected_range.split(":", 1)
        for name, result in contracts.items():
            retry_files.setdefault(candle_file_name(name), []).append((range_start, range_end, result["fingerprint"]))
    return retry_files


def _no_greek_reason(day, frame, file_name: str, history_source: str, retry_files: dict, checked_retries: dict):
    """Explain why a day's options lack greeks: never provided, or retried without improvement."""
    if history_source == "history":
        return "options_greeks_not_provided"
    for range_start, range_end, fingerprint in retry_files.get(file_name, []):
        if range_start <= day.isoformat() <= range_end:
            scope = (range_start, range_end)
            if scope not in checked_retries:
                checked_retries[scope] = greek_gap_fingerprint(frame, *scope)
            if checked_retries[scope] == fingerprint:
                return "options_no_improvement"
    return None


def _accumulate_file_stats(day_info: dict, details: dict, day, candles, bounds, match, have_greeks: bool,
                           frame, file_name: str, history_source: str, retry_files: dict, checked_retries: dict) -> None:
    """Classify one file's candles for a single day into greek-availability counters."""
    known = bounds.notna()
    if not known.all():
        details["greek_window_complete"] = False
        day_info["greek_window_complete"] = False
    eligible = bounds.map(lambda pair: pair[0] <= int(match.group(1)) <= pair[1] if isinstance(pair, tuple) and match else False)
    selected = candles.loc[eligible]
    if not selected.empty and (not have_greeks or selected[list(GREEK_COLUMNS)].isna().any().any()):
        key = "options_without_greeks"
    elif not selected.empty and not known.all():
        key = "options_unknown_greeks"
    elif not selected.empty:
        key = "options_with_greeks"
    else:
        return
    day_info[key] += 1
    details[key] += 1
    if key == "options_without_greeks":
        reason = _no_greek_reason(day, frame, file_name, history_source, retry_files, checked_retries)
        if reason:
            day_info[reason] += 1
            details[reason] += 1


def _accumulate_expiry_stats(store: OptionDataStore, symbol: str, start: str, end: str, today: str,
                             enable_non_expired_expiries: bool, greek_strikes_each_side: int,
                             spot_values: list, days: dict) -> None:
    """Walk each saved expiry folder and tally greek availability into the matching days."""
    history = symbol_folder(store.history_root, symbol)
    _, latest_expiry = trading_expiry_window(start, end)
    for folder in history.glob("year=*/month=*/expiry=*"):
        expiry = folder.name.removeprefix("expiry=")
        if not start <= expiry <= latest_expiry or (not enable_non_expired_expiries and expiry >= today):
            continue
        files = [file for file in folder.glob("*.parquet") if file.stem.endswith(("CE", "PE"))]
        windows = _strike_windows(files, spot_values, greek_strikes_each_side)
        listing = read_json(store.contracts_file(symbol, expiry)) or {}
        history_source = listing.get("history_source")
        retry_files = _retry_fingerprints(folder)
        for file in files:
            match = _OPTION_FILE.search(file.name)
            with pq.ParquetFile(file) as parquet:
                columns = set(parquet.schema_arrow.names)
                have_greeks = GREEK_COLUMNS <= columns
                frame = parquet.read(columns=["datetime", *sorted(GREEK_COLUMNS & columns)]).to_pandas()
            checked_retries = {}
            for day, candles in frame.groupby(frame["datetime"].dt.date):
                if day in days and days[day]["expiry_from"] <= expiry <= days[day]["expiry_to"]:
                    days[day]["expiries"].add(expiry)
                    details = days[day]["_expiry_data"].setdefault(expiry, {"files": set(), **_EMPTY_EXPIRY_STATS})
                    details["files"].add(file.name)
                    bounds = candles["datetime"].map(windows[match.group(2)]) if match else pd.Series(None, index=candles.index)
                    _accumulate_file_stats(days[day], details, day, candles, bounds, match, have_greeks,
                                          frame, file.name, history_source, retry_files, checked_retries)


def _finalize_day(store: OptionDataStore, symbol: str, info: dict, contract_files: dict) -> None:
    """Turn one day's raw per-expiry tallies into its public expiry_details and status."""
    info["expiries"] = sorted(info["expiries"])
    info["missing_expiries"] = sorted(set(info["expected_expiries"]) - set(info["expiries"]))
    observed = info.pop("_expiry_data")
    info["expiry_details"] = []
    for expiry in sorted(set(info["expected_expiries"]) | set(info["expiries"])):
        if expiry not in contract_files:
            listing = read_json(store.contracts_file(symbol, expiry))
            contract_files[expiry] = (
                {candle_file_name(name) for name in listing["options"]}
                if listing is not None and "options" in listing else None
            )
        expected_files = contract_files[expiry]
        details = observed.get(expiry, {"files": set(), **_EMPTY_EXPIRY_STATS, "greek_window_complete": False})
        saved_files = details["files"]
        status = ("not downloaded" if not saved_files else
                  "complete" if expected_files and saved_files == expected_files else "partial")
        info["expiry_details"].append({
            "expiry": expiry, "status": status, "options_downloaded": len(saved_files),
            "options_expected": len(expected_files) if expected_files is not None else None,
            "options_with_greeks": details["options_with_greeks"],
            "options_without_greeks": details["options_without_greeks"],
            "options_unknown_greeks": details["options_unknown_greeks"],
            "options_no_improvement": details["options_no_improvement"],
            "options_greeks_not_provided": details["options_greeks_not_provided"],
            "greek_window_complete": details["greek_window_complete"],
        })
    info["greeks_status"] = "unavailable" if info["options_without_greeks"] else (
        "unknown" if info["options_unknown_greeks"] or not info["greek_window_complete"] else
        "available" if info["options_with_greeks"] else "unknown")
    if (info["underlying"] and info["options_with_greeks"] and not info["options_without_greeks"]
            and not info["options_unknown_greeks"] and info["greek_window_complete"]
            and not info["missing_expiries"] and info["expiry_discovery_complete"]):
        info["status"] = "available"
    elif info["underlying"] or info["expiries"]:
        info["status"] = "incomplete"
    else:
        info["status"] = "unknown"


def trading_day_availability(
    store: OptionDataStore, underlying_dir, symbol: str, start: str, end: str, *, discovery: dict | None = None,
    greek_strikes_each_side: int = DEFAULT_GREEK_STRIKES_EACH_SIDE, enable_non_expired_expiries: bool = True,
) -> list[dict]:
    """Compare each day's observed expiries against discovery in its 99-day window."""
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last:
        raise ValueError("Start date must not be after end date")
    if isinstance(greek_strikes_each_side, bool) or not isinstance(greek_strikes_each_side, int) or greek_strikes_each_side < 0:
        raise ValueError("Greek strike count must be a non-negative integer")
    discovery = (store.load_expiry_dates(symbol) or {}) if discovery is None else discovery
    today = date.today().isoformat()
    historical_end = (date.today() - timedelta(days=1)).isoformat()
    days = {}
    current = first
    while current <= last:
        days[current] = _day_skeleton(current, discovery, today, historical_end, enable_non_expired_expiries)
        if current == last:
            break
        current += timedelta(days=1)

    spot_values = _mark_underlying_days(underlying_dir, symbol, days)

    _accumulate_expiry_stats(store, symbol, start, end, today, enable_non_expired_expiries,
                            greek_strikes_each_side, spot_values, days)

    contract_files = {}
    for info in days.values():
        _finalize_day(store, symbol, info, contract_files)
    return list(days.values())


def greeks_coverage(store: OptionDataStore, symbol: str) -> list[dict]:
    """One row per expiry: option contracts with Greek support, without it, or not downloaded.

    Active History stores null Greek columns, so its files are checked for values rather than schema alone.
    Futures are skipped because Fyers has no Greeks for them.
    """
    rows = []
    for expiry in store.expiries_with_contracts(symbol):
        listing = read_json(store.contracts_file(symbol, expiry)) or {}
        history_source = listing.get("history_source", "fno_historical_data")
        options = [name for name in store.load_contract_names(symbol, expiry) if not name.endswith("FUT")]
        recorded = store.recorded_contracts(symbol, expiry)
        with_greeks = without_greeks = no_data = missing = 0
        for name in options:
            file = store.history_folder(symbol, expiry) / candle_file_name(name)
            if file.exists():
                columns = set(pq.read_schema(file).names)
                has_greeks = GREEK_COLUMNS <= columns and (
                    history_source != "history" or pd.read_parquet(file, columns=sorted(GREEK_COLUMNS)).notna().any().any()
                )
                if has_greeks:
                    with_greeks += 1
                else:
                    without_greeks += 1
            elif recorded.get(name, {}).get("status") == NO_DATA:
                no_data += 1
            else:
                missing += 1
        rows.append({
            "symbol": symbol, "expiry": expiry, "month": expiry[:7], "options": len(options),
            "with_greeks": with_greeks, "without_greeks": without_greeks, "no_data": no_data, "not_downloaded": missing,
            "history_source": history_source,
        })
    return rows


def contract_coverage(store: OptionDataStore, symbol: str) -> dict:
    """Expiries listed vs. fully downloaded, and contract totals."""
    listed = store.expiries_with_contracts(symbol)
    complete = partial = ok = no_data = total = 0
    for expiry in listed:
        names = store.load_contract_names(symbol, expiry)
        saved = store.recorded_contracts(symbol, expiry)
        done = [saved[name]["status"] for name in names if name in saved]
        total += len(names)
        ok += done.count(OK)
        no_data += done.count(NO_DATA)
        if names and len(done) == len(names):
            complete += 1
        elif done:
            partial += 1
    return {
        "expiries_listed": len(listed), "history_complete": complete, "history_partial": partial,
        "history_missing": len(listed) - complete - partial,
        "contracts_total": total, "contracts_ok": ok, "contracts_no_data": no_data,
    }
