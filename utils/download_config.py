"""Load and validate the shared download configuration."""

import json
import math
import os
import sqlite3
import tempfile
import threading
from contextlib import closing, contextmanager
from datetime import date
from pathlib import Path

from utils.file_utils import replace_file

CONFIG_PATH = Path(__file__).resolve().parents[1] / "download-config.json"
_SAVE_LOCK = threading.Lock()
RATE_SETTINGS = ("max_calls_per_second", "max_calls_per_minute", "parallel_calls", "max_in_flight")
_POSITIVE_INTS = (*RATE_SETTINGS, "max_running_jobs", "expiry_dates_window_days", "contract_history_days",
                  "rate_limit_retries")
_OPTIONAL_INTS = ("latest_expiries", "expiry_batch_size")
_BOOLS = ("fetch_underlying", "enable_non_expired_expiries", "retry_no_data",
          "retry_missing_greeks", "force_retry_missing_greeks")
_NONNEGATIVE_NUMBERS = ("call_interval_seconds", "rate_limit_wait_seconds")
_POSITIVE_NUMBERS = ("years", "connect_timeout_seconds", "read_timeout_seconds")
_MONTHS = ("from_month", "to_month")
_KEYS = set((*_POSITIVE_INTS, *_OPTIONAL_INTS, *_BOOLS, *_NONNEGATIVE_NUMBERS, *_MONTHS,
             *_POSITIVE_NUMBERS, "rate_limit_code"))


def _load_defaults(path: Path) -> dict:
    values = json.loads(path.read_text(encoding="utf-8"))
    return validate_download_settings(values, path)


def _user_path(path: Path) -> Path:
    return path.with_name(f"{path.stem}.user{path.suffix}")


def load_download_settings(path: Path | None = None) -> dict:
    path = path or CONFIG_PATH
    defaults = _load_defaults(path)
    user_path = _user_path(path)
    try:
        overrides = json.loads(user_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return defaults
    if not isinstance(overrides, dict):
        raise ValueError(f"{user_path} must contain a JSON object")
    return validate_download_settings({**defaults, **overrides}, user_path)


def validate_download_settings(values: dict, path: Path | str = "Download settings") -> dict:
    if not isinstance(values, dict):
        raise ValueError(f"{path} must contain a JSON object")
    missing, unknown = _KEYS - values.keys(), values.keys() - _KEYS
    if missing or unknown:
        raise ValueError(f"{path}: missing settings {sorted(missing)}; unknown settings {sorted(unknown)}")
    for name in _POSITIVE_INTS:
        if type(values[name]) is not int or values[name] < 1:
            raise ValueError(f"{name} must be a positive integer")
    for name in _OPTIONAL_INTS:
        if values[name] is not None and (type(values[name]) is not int or values[name] < 1):
            raise ValueError(f"{name} must be null or a positive integer")
    for name in _BOOLS:
        if type(values[name]) is not bool:
            raise ValueError(f"{name} must be a boolean")
    for name in (*_NONNEGATIVE_NUMBERS, *_POSITIVE_NUMBERS):
        value = values[name]
        if (type(value) not in (int, float) or not math.isfinite(value)
                or value < 0 or (name in _POSITIVE_NUMBERS and value == 0)):
            raise ValueError(f"{name} must be a finite {'positive' if name in _POSITIVE_NUMBERS else 'non-negative'} number")
    if type(values["rate_limit_code"]) is not int:
        raise ValueError("rate_limit_code must be an integer")
    for name in _MONTHS:
        value = values[name]
        if value is not None:
            if not isinstance(value, str) or len(value) != 7:
                raise ValueError(f"{name} must be null or a YYYY-MM string")
            try:
                parsed = date.fromisoformat(f"{value}-01")
            except ValueError:
                raise ValueError(f"{name} must be null or a YYYY-MM string") from None
            if parsed.strftime("%Y-%m") != value:
                raise ValueError(f"{name} must be null or a YYYY-MM string")
    if values["force_retry_missing_greeks"] and not values["retry_missing_greeks"]:
        raise ValueError("Force retry requires retry_missing_greeks")
    return values


@contextmanager
def _settings_write_lock(path: Path):
    lock_path = path.resolve().with_name(f"{path.name}.lock.sqlite")
    with _SAVE_LOCK, closing(sqlite3.connect(lock_path, timeout=10)) as db:
        db.execute("BEGIN IMMEDIATE")
        yield


def _checked_defaults(path: Path, previous: dict) -> dict:
    """The saved defaults, after confirming nobody else changed the settings since `previous` was read."""
    if load_download_settings(path) != previous:
        raise ValueError("Download settings changed since opening; reopen the dialog and try again.")
    return _load_defaults(path)


def save_download_settings(values: dict, previous: dict, path: Path | None = None) -> dict:
    path = path or CONFIG_PATH
    validate_download_settings(values, path)
    with _settings_write_lock(path):
        defaults = _checked_defaults(path, previous)
        _write_overrides(_user_path(path), {key: value for key, value in values.items() if value != defaults[key]})
    return values


def reset_download_settings(previous: dict, path: Path | None = None) -> dict:
    path = path or CONFIG_PATH
    with _settings_write_lock(path):
        defaults = _checked_defaults(path, previous)
        _write_overrides(_user_path(path), {})
        return defaults


def _write_overrides(path: Path, values: dict) -> None:
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
            temporary = Path(handle.name)
            json.dump(values, handle, indent=2, allow_nan=False)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        replace_file(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)
