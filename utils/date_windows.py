from datetime import date, timedelta


def split_date_range(start, end, max_days: int) -> list[tuple]:
    """Split an inclusive YYYY-MM-DD range into consecutive windows of at most `max_days` calendar days.

    Use it for any broker API that caps the span of one request. Values that are not ISO dates, or a
    range that is reversed, come back as a single window so the caller's behaviour is unchanged.
    """
    try:
        first, last = date.fromisoformat(str(start)), date.fromisoformat(str(end))
    except ValueError:
        return [(start, end)]
    windows = []
    while first <= last:
        window_end = min(first + timedelta(days=max_days - 1), last)
        windows.append((first.isoformat(), window_end.isoformat()))
        first = window_end + timedelta(days=1)
    return windows or [(start, end)]
