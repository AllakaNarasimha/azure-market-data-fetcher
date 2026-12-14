"""Read-only report of what is already downloaded; never calls the broker."""
import pyarrow.parquet as pq

from history_option_data.storage.layout import symbol_folder
from history_option_data.models.manifest import NO_DATA, OK
from history_option_data.storage.store import OptionDataStore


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


def expiry_dates_coverage(store: OptionDataStore, symbol: str) -> dict:
    saved = store.load_expiry_dates(symbol) or {}
    return {"from": saved.get("from"), "to": saved.get("to"), "options": len(saved.get("options", [])), "futures": len(saved.get("futures", []))}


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
