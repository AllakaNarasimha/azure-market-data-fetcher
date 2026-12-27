"""Pure date arithmetic for the download steps; dates are ISO strings."""
import math
from datetime import date, datetime, timedelta

EXPIRY_LOOKAHEAD_DAYS = 99


def trading_expiry_window(start: str, end: str) -> tuple[str, str]:
    """All eligible expiries for the selected dates, including upcoming contracts."""
    return start, (date.fromisoformat(end) + timedelta(days=EXPIRY_LOOKAHEAD_DAYS)).isoformat()


def expiry_window(years: float, today: date) -> tuple[str, str]:
    """Fyers only accepts past dates for expiries, so the window ends yesterday."""
    yesterday = today - timedelta(days=1)
    return (yesterday - timedelta(days=math.ceil(years * 365))).isoformat(), yesterday.isoformat()


def missing_expiry_ranges(saved: dict | None, start: str, end: str) -> list[tuple[str, str]]:
    """The parts of start..end not covered by a saved expiry file ({'from', 'to', ...}); the whole range if none is saved."""
    if not saved:
        return [(start, end)]
    ranges = []
    if start < saved["from"]:
        ranges.append((start, (datetime.strptime(saved["from"], "%Y-%m-%d").date() - timedelta(days=1)).isoformat()))
    if end > saved["to"]:
        ranges.append(((datetime.strptime(saved["to"], "%Y-%m-%d").date() + timedelta(days=1)).isoformat(), end))
    return ranges


def contract_history_range(expiry_date: str, history_days: int) -> tuple[str, str]:
    """The last `history_days` days up to and including the expiry day."""
    expiry = datetime.strptime(expiry_date, "%Y-%m-%d").date()
    return (expiry - timedelta(days=history_days - 1)).isoformat(), expiry.isoformat()
