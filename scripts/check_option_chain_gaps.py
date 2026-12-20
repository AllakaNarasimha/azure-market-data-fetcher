"""Report per-underlying option-chain collection coverage and missing minutes for a day.

Prints a per-stock table and saves it to storage as
option_chain_reports/date=<day>/part-0.parquet (upserted by report_date + underlying).

Usage (from repo root):
    python scripts/check_option_chain_gaps.py                      # today, all underlyings
    python scripts/check_option_chain_gaps.py --date 2026-12-08 --symbols NSE:SBIN-EQ NSE:INFY-EQ
    python scripts/check_option_chain_gaps.py --expected-expiries 9 --csv gaps.csv

Exit code is 1 when any underlying has missing minutes or missing expiries.
"""
import argparse
import json
import os
import sys
import urllib.parse
from datetime import date, datetime, timedelta
from pathlib import Path

repo_root = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(repo_root))

settings = repo_root / "local.settings.json"
if settings.exists():
    try:
        for k, v in json.loads(settings.read_text()).get("Values", {}).items():
            os.environ.setdefault(k, str(v))
    except json.JSONDecodeError as ex:
        print(f"warning: could not parse local.settings.json ({ex}); using existing environment")

import pandas as pd  # noqa: E402

from storage.market_data_cache import OptionChainCacheManager  # noqa: E402
from utils.market_times import MarketTimes  # noqa: E402
from utils.parquet_options import PARQUET_COMPRESSION  # noqa: E402


def discover_underlyings() -> list[str]:
    from storage.market_data_storage_client import MarketDataStorageClient
    from utils.blob_utils import BlobUtils

    folders = MarketDataStorageClient().list_folders_recursively(
        BlobUtils.market_data_cache_blob(), "option_chain/"
    )
    found = set()
    for folder in folders:
        for part in str(folder).replace("\\", "/").split("/"):
            if part.startswith("underlying="):
                found.add(urllib.parse.unquote(part.split("=", 1)[1]))
    return sorted(found)


def compress_ranges(minutes: list[pd.Timestamp]) -> list[str]:
    ranges, start, prev = [], None, None
    for m in minutes:
        if start is None:
            start = prev = m
        elif m - prev == timedelta(minutes=1):
            prev = m
        else:
            ranges.append((start, prev))
            start = prev = m
    if start is not None:
        ranges.append((start, prev))
    return [f"{a:%H:%M}" if a == b else f"{a:%H:%M}-{b:%H:%M}" for a, b in ranges]


def check(manager: OptionChainCacheManager, underlying: str, day: date, expected_minutes: pd.DatetimeIndex,
          expected_expiries: int | None) -> dict:
    df = manager.load(underlying, day)
    row = {"underlying": underlying, "expected_minutes": len(expected_minutes)}
    if df.empty:
        return {**row, "collected_minutes": 0, "missing_minutes": len(expected_minutes), "missing_ranges": "ALL",
                "short_expiry_minutes": "", "status": "NO DATA"}

    df["minute"] = pd.to_datetime(df["fetched_at"]).dt.floor("min")
    per_minute = df.groupby("minute")["expiry_timestamp"].nunique()
    # Expected expiries per minute: explicit value, else the most common count seen that day.
    target = expected_expiries or int(per_minute.mode().iloc[0])

    present = per_minute.index.intersection(expected_minutes)
    missing = expected_minutes.difference(present)
    short = per_minute[(per_minute < target) & per_minute.index.isin(expected_minutes)]

    return {
        **row,
        "collected_minutes": len(present),
        "missing_minutes": len(missing),
        "missing_ranges": ", ".join(compress_ranges(list(missing))),
        "short_expiry_minutes": ", ".join(f"{m:%H:%M}({n}/{target})" for m, n in short.items()),
        "status": "OK" if not len(missing) and short.empty else "GAPS",
    }


def save_report(manager: OptionChainCacheManager, report: pd.DataFrame, day: date) -> str:
    """Upsert the report into blob storage as option_chain_reports/date=<day>/part-0.parquet."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from utils.blob_utils import BlobUtils

    blob_name = f"option_chain_reports/date={day.isoformat()}/part-0.parquet"
    keys = ["report_date", "underlying"]
    blob_sync = manager._blob_sync
    root = manager.cache_dir.parent / "option_chain_reports"

    if not BlobUtils.is_running_locally():
        with blob_sync.open_parquet(str(root)) as lake:
            lake.upsert(blob_name, report, keys=keys)
        return blob_name

    file_path = root / f"date={day.isoformat()}" / "part-0.parquet"
    file_path.parent.mkdir(parents=True, exist_ok=True)
    blob_sync.download_if_missing(str(file_path), blob_name)
    if file_path.exists():
        report = pd.concat([pd.read_parquet(file_path), report], ignore_index=True).drop_duplicates(
            subset=keys, keep="last"
        )
    pq.write_table(pa.Table.from_pandas(report, preserve_index=False), file_path, compression=PARQUET_COMPRESSION)
    blob_sync.upload(str(file_path), blob_name)
    return blob_name


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--date", type=date.fromisoformat, default=date.today())
    p.add_argument("--symbols", nargs="*", help="Underlyings, e.g. NSE:SBIN-EQ (default: discover from storage)")
    p.add_argument("--start", default=MarketTimes.open().strftime("%H:%M"))
    p.add_argument("--end", default=MarketTimes.close().strftime("%H:%M"), help="Last expected minute (inclusive)")
    p.add_argument("--expected-expiries", type=int, help="Expiries expected per minute (default: most common seen)")
    p.add_argument("--csv", help="Also write the report to this CSV path")
    p.add_argument("--no-save", action="store_true", help="Print only; skip saving the report parquet to storage")
    args = p.parse_args()

    start = datetime.combine(args.date, datetime.strptime(args.start, "%H:%M").time())
    end = datetime.combine(args.date, datetime.strptime(args.end, "%H:%M").time())
    expected = pd.date_range(start, end, freq="min")

    symbols = args.symbols or discover_underlyings()
    if not symbols:
        print("No underlyings found")
        return 1

    manager = OptionChainCacheManager()
    report = pd.DataFrame([check(manager, s, args.date, expected, args.expected_expiries) for s in symbols])
    report.insert(0, "report_date", args.date.isoformat())
    report["coverage_pct"] = (report["collected_minutes"] / report["expected_minutes"] * 100).round(1)
    report["checked_at"] = datetime.now()

    pd.set_option("display.width", 250, "display.max_colwidth", 80, "display.max_rows", None)
    print(report.drop(columns=["checked_at"]).to_string(index=False))
    print(f"\n{(report['status'] != 'OK').sum()} of {len(report)} underlyings have issues")
    if args.csv:
        report.to_csv(args.csv, index=False)
    if not args.no_save:
        print(f"Report saved to {save_report(manager, report, args.date)}")
    return 0 if (report["status"] == "OK").all() else 1


if __name__ == "__main__":
    sys.exit(main())
