"""Local-only log of every outgoing HTTP request made through `requests`.

Both broker SDKs (Fyers, Dhan) and the app's own downloads go through `requests`, so patching
`Session.request` here covers all of them without touching app code. Only `run_local.py` calls
`install()`, so nothing is logged when the function app runs in Azure.

Each line is "time | METHOD | host/path | status | ms | selected params | result[...]". status is the HTTP
status; result is the broker's own s/code/message from the JSON body. Query strings, headers and
bodies are never written (they can hold tokens); only the allow-listed fields below are.
"""
import time
from collections import Counter
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qsl, urlsplit

import requests

LOGGED_FIELDS = (
    "symbol", "symbols", "resolution", "range_from", "range_to", "expiry_date", "strikecount",
    "securityId", "fromDate", "toDate", "interval",
)
RESULT_KEYS = ("s", "code", "message")
_original_request = requests.Session.request


def _api_result(response) -> str:
    """The broker's own verdict from the JSON body (s/code/message): HTTP 200 can still carry an error such as a rate limit."""
    try:
        body = response.json()
    except Exception:
        return ""
    if not isinstance(body, dict):
        return ""
    return "result[" + " ".join(f"{key}={str(body[key])[:80]}" for key in RESULT_KEYS if key in body) + "]"


def _fields(url: str, kwargs: dict) -> str:
    sources = [dict(parse_qsl(urlsplit(url).query)), kwargs.get("params"), kwargs.get("json"), kwargs.get("data")]
    parts = []
    for source in sources:
        if isinstance(source, dict):
            parts += [f"{key}={source[key]}" for key in LOGGED_FIELDS if key in source]
    return " ".join(parts)


def install(log_path) -> None:
    """Append one line per request to `log_path`; safe to call more than once."""
    path = Path(log_path)
    path.parent.mkdir(parents=True, exist_ok=True)

    def write(method: str, url: str, status, started: float, kwargs: dict, result: str = "") -> None:
        try:
            parts = urlsplit(str(url))
            line = " | ".join([
                datetime.now().isoformat(timespec="seconds"), method.upper(), f"{parts.netloc}{parts.path}",
                f"status={status}", f"ms={int((time.monotonic() - started) * 1000)}", _fields(str(url), kwargs), result,
            ]).rstrip(" |")
            with open(path, "a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except Exception:  # logging must never affect the request itself
            pass

    def logged_request(self, method, url, **kwargs):
        started = time.monotonic()
        try:
            response = _original_request(self, method, url, **kwargs)
        except Exception as ex:
            write(method, url, type(ex).__name__, started, kwargs)
            raise
        write(method, url, response.status_code, started, kwargs, _api_result(response))
        return response

    requests.Session.request = logged_request


def count_requests(log_path) -> Counter:
    """Count logged requests per 'METHOD host/path'; empty when the log does not exist yet."""
    counts: Counter = Counter()
    path = Path(log_path)
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            parts = [part.strip() for part in line.split("|")]
            if len(parts) >= 3:
                counts[f"{parts[1]} {parts[2]}"] += 1
    return counts
