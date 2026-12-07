import os
import json
import logging
import re
from datetime import datetime, timedelta
from typing import List, Optional


class EnvConfig:
    """Centralized environment variable access with runtime overrides for tests.

    Usage:
      - Read a variable: `EnvConfig.env('MY_VAR', 'default')`
      - Typed helpers: `EnvConfig.test_mode()`, `EnvConfig.option_chain_symbols()`
      - Tests can call `EnvConfig.set_override('MY_VAR', 'value')` to avoid
        touching the process environment in unit tests.
    """

    _overrides: dict = {}
    # TEST_MODE window tracking (initialized on first call)
    _test_mode_initialized: bool = False
    _TEST_MODE_START: Optional[datetime] = None
    _TEST_MODE_EXPIRY: Optional[datetime] = None
    _test_mode_completed_logged: bool = False

    @classmethod
    def set_override(cls, key: str, value: Optional[str]) -> None:
        if value is None:
            cls._overrides.pop(key, None)
        else:
            cls._overrides[key] = value

    @classmethod
    def clear_overrides(cls) -> None:
        cls._overrides.clear()

    @classmethod
    def env(cls, key: str, default: Optional[str] = None) -> Optional[str]:
        if key in cls._overrides:
            return cls._overrides.get(key)
        return os.getenv(key, default)

    @classmethod
    def test_mode(cls) -> bool:
        return (cls.env("TEST_MODE", "false") or "").strip().lower() == "true"

    @classmethod
    def run_on_market_hours(cls) -> bool:
        """When True (default), TEST_MODE behaves like prod on trading days (env `RUN_ON_MARKET_HOURS`)."""
        return (cls.env("RUN_ON_MARKET_HOURS", "true") or "true").strip().lower() != "false"

    @classmethod
    def test_mode_minutes(cls) -> int:
        raw = cls.env("TEST_MODE_MINUTES", "5") or "5"
        try:
            return int(raw)
        except Exception:
            return 5

    @classmethod
    def option_chain_symbols(cls) -> List[str]:
        raw = cls.env("OPTION_CHAIN_SYMBOLS", "") or ""
        return [s.strip() for s in raw.split(",") if s.strip()]

    DEFAULT_OPTION_CHAIN_EXPIRY_COUNT = 3

    @classmethod
    def option_chain_expiry_count(cls) -> int:
        """Nearest expiries to fetch per symbol; unset or invalid falls back to the default."""
        raw = (cls.env("OPTION_CHAIN_EXPIRY_COUNT", "") or "").strip()
        return int(raw) if raw.isdigit() and int(raw) > 0 else cls.DEFAULT_OPTION_CHAIN_EXPIRY_COUNT

    @classmethod
    def watchlist_symbols(cls) -> List[str]:
        raw = cls.env("WATCHLIST_SYMBOLS", "SBIN") or "SBIN"
        return [s.strip() for s in raw.split(",") if s.strip()]

    @classmethod
    def prefer_brokers(cls) -> List[str]:
        raw = cls.env("PREFER_BROKERS", "Dhan,Fyers") or "Dhan,Fyers"
        return [b.strip().lower() for b in raw.split(",") if b.strip()]

    @classmethod
    def website_site_name(cls) -> Optional[str]:
        return cls.env("WEBSITE_SITE_NAME")

    @classmethod
    def website_slot_name(cls) -> str:
        return cls.env("WEBSITE_SLOT_NAME", "Production") or "Production"

    @classmethod
    def environment(cls) -> str:
        return cls.env("ENVIRONMENT", "prod") or "prod"

    @classmethod
    def source_label(cls) -> str:
        """Human-readable origin of this app, e.g. 'prod', 'dev-test (market-data-func)'."""
        label = cls.environment() + ("-test" if cls.test_mode() else "")
        site = cls.website_site_name()
        return f"{label} ({site})" if site else label

    @classmethod
    def market_storage_connection(cls) -> Optional[str]:
        return cls.env("MARKET_STORAGE_CONNECTION")

    @classmethod
    def key_vault_url(cls) -> Optional[str]:
        return cls.env("KEY_VAULT_URL")

    @classmethod
    def init_test_mode_window(cls, now: datetime) -> None:
        """Initialize a short-lived TEST_MODE startup window at `now`.

        This is idempotent and safe to call multiple times; the window is
        established only once per process.
        """
        if not cls.test_mode():
            return
        # Always (re)initialize the test-mode window when requested. Tests
        # reload the module but `EnvConfig` lives in a separate module and
        # retains class state across reloads; resetting here ensures tests
        # get a fresh window and that the "completed" log flag is cleared.
        minutes = cls.test_mode_minutes()
        cls._TEST_MODE_START = now
        cls._TEST_MODE_EXPIRY = now + timedelta(minutes=minutes)
        cls._test_mode_initialized = True
        cls._test_mode_completed_logged = False
        logging.info("TEST_MODE enabled: running for %s minutes until %s", minutes, cls._TEST_MODE_EXPIRY.isoformat())

    @classmethod
    def is_test_mode_active(cls, now: datetime) -> bool:
        """Return True when TEST_MODE is enabled and still within the startup window.

        Mirrors the previous module-level `_is_test_mode_active` behaviour but
        keeps state inside `EnvConfig` so callers can remain lightweight.
        """
        if not cls.test_mode():
            return False
        if cls._TEST_MODE_EXPIRY is None:
            return False
        if now <= cls._TEST_MODE_EXPIRY:
            return True
        if not cls._test_mode_completed_logged:
            logging.info(
                "TEST_MODE window completed: ran for %s minutes, expired at %s",
                cls.test_mode_minutes(), cls._TEST_MODE_EXPIRY.isoformat(),
            )
            cls._test_mode_completed_logged = True
        return False

    @classmethod
    def get_test_mode_start(cls) -> Optional[datetime]:
        return cls._TEST_MODE_START

    @classmethod
    def get_test_mode_expiry(cls) -> Optional[datetime]:
        return cls._TEST_MODE_EXPIRY
    
    @classmethod
    def history_days(cls) -> int:
        """Number of days of history to fetch (env `HISTORY_DAYS`).

        Default: 90
        """
        raw = cls.env("HISTORY_DAYS", "90") or "90"
        try:
            return int(raw)
        except Exception:
            logging.warning("Invalid HISTORY_DAYS=%r; using default 90", raw)
            return 90

    @classmethod
    def history_interval(cls) -> str:
        """History interval string (env `HISTORY_DAYS_INTERVAL`).

        Examples: '1D', '1', '5', '1S'. Default: '1D'.
        """
        return cls.env("HISTORY_DAYS_INTERVAL", "1") or "1"

    @classmethod
    def market_data_cache_blob(cls) -> str:
        """Blob container name for market data cache (env `MARKET_DATA_CACHE_BLOB`).

        Default: 'market-data-cache'
        """
        return cls.env("MARKET_DATA_CACHE_BLOB", "market-data-cache") or "market-data-cache"

    @classmethod
    def candle_cache_blob(cls) -> str:
        """Blob container for the candle history and its gap registry (env `CANDLE_CACHE_BLOB`).

        Kept apart from the market data cache because the daily backup deletes that container.
        Default: 'candle-cache'
        """
        return cls.env("CANDLE_CACHE_BLOB", "candle-cache") or "candle-cache"

    @classmethod
    def test_mode_cache_blob(cls) -> str:
        """Blob container name for test-mode cache (env `TEST_MODE_CACHE_BLOB`).

        Default: 'test-mode-data'
        """
        return cls.env("TEST_MODE_CACHE_BLOB", "test-mode-data") or "test-mode-data"

    @classmethod
    def delete_after_backup(cls) -> bool:
        """Delete the backed-up container once the backup is sent (env `DELETE_AFTER_BACKUP`). Default: false."""
        return (cls.env("DELETE_AFTER_BACKUP", "false") or "").strip().lower() == "true"

    @classmethod
    def telegram_part_bytes(cls) -> int:
        """Largest Telegram upload part (env `TELEGRAM_PART_BYTES`), e.g. `5MB`, `512KB` or `1048576`. Default: 5MB.

        Units are 1024-based. Small parts survive flaky outbound connections; the Telegram document limit still caps it.
        """
        default = 5 * 1024 * 1024
        match = re.fullmatch(r"(\d+(?:\.\d+)?)\s*(B|KB|MB|GB)?", (cls.env("TELEGRAM_PART_BYTES", "") or "").strip(), re.IGNORECASE)
        if not match:
            return default
        unit = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3}[(match.group(2) or "B").upper()]
        return int(float(match.group(1)) * unit) or default

    @classmethod
    def force_backup_id(cls) -> str:
        """One-off live backup token (env `FORCE_BACKUP_ID`); a new value triggers one more backup at the next start."""
        raw = (cls.env("FORCE_BACKUP_ID", "") or "").strip()
        return re.sub(r"[^A-Za-z0-9._-]", "-", raw)[:64]

    @classmethod
    def force_backup_delete(cls) -> bool:
        """Delete the container after a forced backup (env `FORCE_BACKUP_DELETE`, still needs DELETE_AFTER_BACKUP). Default: false."""
        return (cls.env("FORCE_BACKUP_DELETE", "false") or "").strip().lower() == "true"

    @classmethod
    def load_local_settings(cls, path: str = "local.settings.json", require_local_run: bool = True) -> bool:
        """Load `local.settings.json` into overrides when running locally.

        - `path`: path to the local settings file (defaults to `local.settings.json`).
        - `require_local_run`: when True, only load if BlobUtils.is_running_locally() reports True.

        Returns True if the file was found and loaded (or False otherwise).
        """
        try:
            if require_local_run:
                # Import locally to avoid import cycles at module import time.
                from utils.blob_utils import BlobUtils

                if not BlobUtils.is_running_locally():
                    return False
        except Exception:
            if require_local_run:
                return False

        if not os.path.exists(path):
            return False

        try:
            with open(path, "r") as _f:
                _cfg = json.load(_f)
                for _k, _v in _cfg.get("Values", {}).items():
                    if cls.env(_k) is None:
                        cls.set_override(_k, str(_v))
            logging.info("Loaded %s into environment overrides for local run", path)
            return True
        except Exception:
            logging.exception("Failed to load %s into environment", path)
            return False
