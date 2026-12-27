import importlib
import json
import logging
import os
import sys
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest
import pytz
from azure.core.exceptions import ResourceNotFoundError

import brokers.broker_data_manager as bdm
import schedulers.daily_progress as daily_progress_module
import schedulers.daily_scheduler as daily_scheduler_module
import schedulers.live_scheduler as live_scheduler_module
from schedulers.scheduler_utils import build_scheduler_context, is_market_open
from schedulers.market_calendar import MarketCalendar
from app_settings import IST_TZ
from storage.parquet_cache_manager import _local_cache_root
from utils.market_times import MarketTimes
from utils.cache_utils import is_test_blob_path, should_use_test_cache, test_blob_name as build_test_blob_name
from utils.env_config import EnvConfig
from utils.shared_cache import EXPIRIES_CACHE


@pytest.fixture(autouse=True)
def pure_test_mode_by_default(monkeypatch):
    # Existing tests cover the plain TEST_MODE flow; RUN_ON_MARKET_HOURS tests opt in explicitly.
    monkeypatch.setenv("RUN_ON_MARKET_HOURS", "false")


@pytest.fixture
def market_session(monkeypatch):
    fixed_now = pytz.timezone(MarketTimes.timezone()).localize(datetime(2026, 11, 5, 10))

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now if tz is not None else fixed_now.replace(tzinfo=None)

    monkeypatch.setattr(daily_scheduler_module, "datetime", FixedDateTime)
    monkeypatch.setattr(live_scheduler_module, "datetime", FixedDateTime)
    monkeypatch.setattr(EnvConfig, "is_test_mode_active", classmethod(lambda cls, now: cls.test_mode()))
    return fixed_now


def setupDependencies(monkeypatch, minutes: int = 1, test_mode: bool = True, symbols: str | None = None):
    """Arrange and return the loaded `function_app` module (TEST_MODE enabled by default).

    This mirrors the agent guideline's `setupDependencies()` pattern used for
    repeatable test setup. It sets environment vars and imports/reloads the
    module so the module-level startup window is initialised.
    """
    repo_path = os.path.abspath(os.path.join(os.path.dirname(__file__), os.pardir))
    if repo_path not in sys.path:
        sys.path.insert(0, repo_path)

    monkeypatch.setenv("TEST_MODE", "true" if test_mode else "false")
    monkeypatch.setenv("TEST_MODE_MINUTES", str(minutes))
    if symbols is not None:
        # EnvConfig overrides (loaded from local.settings.json) win over os.environ.
        monkeypatch.setitem(EnvConfig._overrides, "OPTION_CHAIN_SYMBOLS", symbols)

    for mod_name in ("function_app", "app_settings"):
        if mod_name in sys.modules:
            del sys.modules[mod_name]
    function_app = importlib.import_module("function_app")
    importlib.reload(function_app)
    return function_app


def test_test_mode_window_resets_on_reload(monkeypatch):
    # Arrange
    fa = setupDependencies(monkeypatch, minutes=1)

    # Assert: startup window exists and includes 'now'
    ist_now = datetime.now(IST_TZ)
    # Use EnvConfig-backed test-mode window state (keeps tests independent
    # of module-level implementation details).
    assert EnvConfig._TEST_MODE_START is not None
    assert EnvConfig.get_test_mode_expiry() is not None
    # The startup start should be <= now <= expiry
    assert EnvConfig._TEST_MODE_START <= ist_now <= EnvConfig.get_test_mode_expiry()

    # Act: simulate expiry by moving expiry to 1 second after start
    EnvConfig._TEST_MODE_EXPIRY = EnvConfig._TEST_MODE_START + timedelta(seconds=1)
    # Assert: simulated time after expiry returns inactive
    sim_now = EnvConfig._TEST_MODE_START + timedelta(seconds=2)
    assert not EnvConfig.is_test_mode_active(sim_now)

    # Act: simulate host restart (reload module)
    for mod_name in ("function_app", "app_settings"):
        if mod_name in sys.modules:
            del sys.modules[mod_name]
    fa2 = importlib.import_module("function_app")
    importlib.reload(fa2)

    # Assert: after reload the TEST_MODE window is reset into the future
    now2 = datetime.now(IST_TZ)
    assert EnvConfig._TEST_MODE_START is not None
    assert EnvConfig.get_test_mode_expiry() is not None
    assert now2 <= EnvConfig.get_test_mode_expiry()


def test_test_mode_uses_all_days_schedule(monkeypatch):
    fa = setupDependencies(monkeypatch, minutes=5)

    assert fa.DYNAMIC_OPTION_CHAIN_CRON.split(" ")[-1] == "*"


def test_market_hours_guard_includes_open_close_and_excludes_closed_times():
    timezone = pytz.timezone(MarketTimes.timezone())
    trading_day = datetime(2026, 10, 23)
    before_open = timezone.localize(trading_day.replace(hour=9, minute=14))
    market_open = timezone.localize(trading_day.replace(hour=9, minute=15))
    market_close = timezone.localize(trading_day.replace(hour=16, minute=0))
    after_close = timezone.localize(trading_day.replace(hour=16, minute=1))

    assert not is_market_open(before_open, MarketCalendar.is_holiday)
    assert is_market_open(market_open, MarketCalendar.is_holiday)
    assert is_market_open(market_close, MarketCalendar.is_holiday)
    assert not is_market_open(after_close, MarketCalendar.is_holiday)


@pytest.mark.parametrize("test_mode", [False, True])
def test_live_scheduler_does_not_create_cache_when_market_is_closed(monkeypatch, test_mode):
    monkeypatch.setenv("TEST_MODE", "true" if test_mode else "false")
    monkeypatch.setattr(EnvConfig, "_overrides", {})
    timezone = pytz.timezone(MarketTimes.timezone())
    closed_time = timezone.localize(datetime(2026, 10, 23, 16, 1))
    monkeypatch.setattr(EnvConfig, "_TEST_MODE_EXPIRY", closed_time + timedelta(minutes=5))

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return closed_time if tz is not None else closed_time.replace(tzinfo=None)

    monkeypatch.setattr(live_scheduler_module, "datetime", FixedDateTime)
    monkeypatch.setattr(
        live_scheduler_module,
        "OptionChainCacheManager",
        lambda **kwargs: pytest.fail("cache manager must not be created outside market hours"),
    )

    live_scheduler_module.LiveScheduler().run(symbols=["NSE:TEST-EQ"])


@pytest.mark.parametrize("test_mode", [False, True])
def test_daily_scheduler_does_not_collect_after_market_close(monkeypatch, test_mode):
    fixed_now = pytz.timezone(MarketTimes.timezone()).localize(datetime(2026, 11, 5, 16, 1))

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now

    monkeypatch.setattr(EnvConfig, "_overrides", {"TEST_MODE": "true" if test_mode else "false"})
    monkeypatch.setattr(EnvConfig, "_TEST_MODE_EXPIRY", fixed_now + timedelta(minutes=5))
    monkeypatch.setattr(daily_scheduler_module, "datetime", FixedDateTime)
    monkeypatch.setattr(
        daily_scheduler_module, "ParquetCacheManager",
        lambda **kwargs: pytest.fail("must not create a cache after market close"),
    )

    assert daily_scheduler_module.DailyScheduler().run(time_budget_seconds=60) is True


def test_daily_timer_runs_on_startup_in_test_mode(monkeypatch):
    fa = setupDependencies(monkeypatch, minutes=5)
    functions = {function.get_function_name(): function for function in fa.app.get_functions()}
    if "daily_job" not in functions:
        pytest.skip("ENABLE_BACKGROUND_TRIGGERS is False; daily_job not registered")
    daily_binding = functions["daily_job"].get_bindings_dict()["bindings"][0]

    assert daily_binding["runOnStartup"] is True


@pytest.mark.parametrize(
    "test_mode, expected_schedule, run_on_startup",
    [
        (True, "0 0 0 1 1 *", True),
        (False, "0 0,10,20,30,40 3 * * 1-5", False),
    ],
)
def test_daily_timer_runs_once_per_start_in_test_mode(
    monkeypatch, test_mode, expected_schedule, run_on_startup
):
    monkeypatch.setitem(EnvConfig._overrides, "TEST_MODE", "true" if test_mode else "false")

    fa = setupDependencies(monkeypatch, minutes=5, test_mode=test_mode)
    functions = {function.get_function_name(): function for function in fa.app.get_functions()}
    daily_binding = functions["daily_job"].get_bindings_dict()["bindings"][0]

    assert daily_binding["schedule"] == expected_schedule
    assert daily_binding["runOnStartup"] is run_on_startup


def test_option_chain_test_path_routes_to_test_container(monkeypatch):
    local_path = "/tmp/test_mode_data/market_data_cache/option_chain/underlying=NSE%3ANIFTY50-INDEX/part-0.parquet"
    blob_name = "option_chain/underlying=NSE%3ANIFTY50-INDEX/part-0.parquet"
    # Ensure TEST_MODE is enabled for this check
    monkeypatch.setenv("TEST_MODE", "true")
    assert is_test_blob_path(local_path, is_local=False)
    assert build_test_blob_name(blob_name) == "market_data_cache/option_chain/underlying=NSE%3ANIFTY50-INDEX/part-0.parquet"


def test_test_mode_completion_logged_once(monkeypatch, caplog):
    fa = setupDependencies(monkeypatch, minutes=5)
    expired_at = EnvConfig.get_test_mode_expiry()
    now = expired_at + timedelta(seconds=1)

    with caplog.at_level(logging.INFO):
        assert not EnvConfig.is_test_mode_active(now)
        assert not EnvConfig.is_test_mode_active(now + timedelta(minutes=1))

    completion_logs = [record for record in caplog.records if "TEST_MODE window completed" in record.message]
    assert len(completion_logs) == 1


def test_daily_prefetch_populates_expiries_cache(monkeypatch, market_session):
    fa = setupDependencies(monkeypatch, minutes=5)

    # Use a small, controlled symbol list and fake manager to avoid external calls.
    # DailyScheduler reads symbols via EnvConfig, so override it there (not on `fa`).
    monkeypatch.setitem(EnvConfig._overrides, "OPTION_CHAIN_SYMBOLS", "NSE:TEST-EQ")

    class FakeManager:
        def get_expiries(self, instrument):
            return ["2026-09-30"]

        def get_expiry_dates(self, instrument):
            return []

        def get_option_chain(self, *args, **kwargs):
            return []

    fake_instrument = type("Instr", (), {"symbol": "NSE:TEST-EQ"})()

    # Patch resolver and preferred brokers to use our fake objects
    monkeypatch.setattr(bdm.InstrumentResolver, "resolve", staticmethod(lambda s: fake_instrument))
    monkeypatch.setattr(bdm.PreferredBrokers, "managers", staticmethod(lambda: {"fyers": FakeManager()}))

    # Clear cache, run daily prefetch, and validate cache populated
    EXPIRIES_CACHE.clear()
    fa.DailyScheduler().run()

    today = market_session.strftime("%Y-%m-%d")
    cache_key = ("fyers", "NSE:TEST-EQ", today)
    assert cache_key in EXPIRIES_CACHE
    assert isinstance(EXPIRIES_CACHE[cache_key], list)


def test_daily_prefetch_logs_warning_when_no_expiries(monkeypatch, caplog, market_session):
    fa = setupDependencies(monkeypatch, minutes=5)

    # DailyScheduler reads symbols via EnvConfig, so override it there (not on `fa`).
    monkeypatch.setitem(EnvConfig._overrides, "OPTION_CHAIN_SYMBOLS", "NSE:EMPTY-EQ")

    class EmptyManager:
        def get_expiries(self, instrument):
            return []

        def get_expiry_dates(self, instrument):
            return []

        def get_option_chain(self, *args, **kwargs):
            return []

    fake_instrument = type("Instr", (), {"symbol": "NSE:EMPTY-EQ"})()
    monkeypatch.setattr(bdm.InstrumentResolver, "resolve", staticmethod(lambda s: fake_instrument))
    monkeypatch.setattr(bdm.PreferredBrokers, "managers", staticmethod(lambda: {"fyers": EmptyManager()}))

    EXPIRIES_CACHE.clear()
    with caplog.at_level(logging.WARNING):
        fa.DailyScheduler().run()

    warnings = [r for r in caplog.records if "expiries not resolved during pre-market prefetch" in r.message]
    assert len(warnings) >= 1


def _fyers_auth_with_counters(monkeypatch, login_error=None):
    import brokers.broker_authenticate as ba

    attempts = []

    def fake_login(self):
        attempts.append(1)
        time.sleep(0.05)
        if login_error:
            raise login_error
        return "auth-code"

    monkeypatch.setattr(ba.FyersTOTPAuthenticator, "_gate", ba._LoginGate("Fyers"))
    monkeypatch.setattr(ba.FyersTOTPAuthenticator, "_login_with_totp", fake_login)
    monkeypatch.setattr(ba.FyersTOTPAuthenticator, "_exchange_code", lambda self, code: "tok")
    monkeypatch.setattr(ba.TokenCache, "__init__", lambda self: None)
    monkeypatch.setattr(ba.TokenCache, "load", lambda self, broker: None)
    monkeypatch.setattr(ba.TokenCache, "save", lambda self, broker, data: None)
    config = type("Cfg", (), {"app_id": "APP"})()
    return ba, attempts, config


def test_failed_fyers_login_is_not_retried_for_every_caller(monkeypatch):
    ba, attempts, config = _fyers_auth_with_counters(monkeypatch, login_error=RuntimeError("429 rate limited"))

    messages = []
    for _ in range(6):
        with pytest.raises(RuntimeError) as exc:
            ba.FyersTOTPAuthenticator(config=config).get_access_token()
        messages.append(str(exc.value))

    assert len(attempts) == 1
    assert "429 rate limited" in messages[0]
    assert all("login skipped" in m and "429 rate limited" in m for m in messages[1:])


def test_concurrent_fyers_callers_share_one_login(monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    ba, attempts, config = _fyers_auth_with_counters(monkeypatch)

    with ThreadPoolExecutor(max_workers=5) as pool:
        tokens = list(pool.map(lambda _: ba.FyersTOTPAuthenticator(config=config).get_access_token(), range(5)))

    assert len(attempts) == 1
    assert tokens == ["APP:tok"] * 5


def test_fyers_login_is_retried_after_cooldown(monkeypatch):
    ba, attempts, config = _fyers_auth_with_counters(monkeypatch, login_error=RuntimeError("boom"))
    monkeypatch.setattr(ba.FyersTOTPAuthenticator._gate, "COOLDOWN_SECONDS", 0)

    for _ in range(2):
        with pytest.raises(RuntimeError):
            ba.FyersTOTPAuthenticator(config=config).get_access_token()

    assert len(attempts) == 2


def test_fyers_exchange_reports_missing_app_secret(monkeypatch):
    import brokers.broker_authenticate as ba

    called = []
    monkeypatch.setattr(ba.requests, "post", lambda *a, **k: called.append(1))

    cfg = type("Cfg", (), {"app_id": "ABCDE12345-100", "app_secret": None, "callback_url": "http://x"})()
    with pytest.raises(RuntimeError, match="FYERS_APP"):
        ba.FyersTOTPAuthenticator(config=cfg)._exchange_code("code")
    assert called == []

    cfg.app_secret = "@Microsoft.KeyVault(SecretUri=https://v.vault.azure.net/secrets/s)"
    with pytest.raises(RuntimeError, match="Key Vault reference"):
        ba.FyersTOTPAuthenticator(config=cfg)._exchange_code("code")


def test_fyers_exchange_trims_secret_and_hints_on_hash_mismatch(monkeypatch):
    import hashlib
    import brokers.broker_authenticate as ba

    class BoomSession:
        def __init__(self, **kwargs):
            raise RuntimeError("sdk down")

    sent = {}

    def fake_post(url, json=None, timeout=None):
        sent.update(json)
        return type("Resp", (), {"status_code": 400, "text": '{"code":-5,"message":"invalid app id hash","s":"error"}'})()

    monkeypatch.setattr(ba.fyersModel, "SessionModel", BoomSession)
    monkeypatch.setattr(ba.requests, "post", fake_post)

    cfg = type("Cfg", (), {"app_id": "ABCDE12345-100", "app_secret": "SECRET0001\n", "callback_url": "http://x"})()
    with pytest.raises(RuntimeError) as exc:
        ba.FyersTOTPAuthenticator(config=cfg)._exchange_code("code")

    assert sent["appIdHash"] == hashlib.sha256(b"ABCDE12345-100:SECRET0001").hexdigest()
    assert "app id and app secret do not match" in str(exc.value)
    assert "SECRET0001" not in str(exc.value)


def test_token_cache_save_uses_fallback_upload_so_missing_container_is_recreated(monkeypatch):
    from unittest.mock import MagicMock
    import brokers.broker_authenticate as ba

    sync = MagicMock()
    monkeypatch.setattr(ba, "BlobSync", lambda *a, **k: sync)
    monkeypatch.setattr(ba.BlobUtils, "is_running_locally", staticmethod(lambda: False))

    ba.TokenCache().save("fyers", {"accessToken": "tok"})

    sync.upload_content_with_fallback.assert_called_once_with(
        ba.BlobUtils.BROKER_TOKEN_BLOB, "fyers.json", b'{"accessToken": "tok"}'
    )


def test_fyers_token_is_saved_when_no_token_blob_exists(monkeypatch):
    ba, attempts, config = _fyers_auth_with_counters(monkeypatch)
    saved = []
    monkeypatch.setattr(ba.TokenCache, "save", lambda self, broker, data: saved.append((broker, data)))

    assert ba.FyersTOTPAuthenticator(config=config).get_access_token() == "APP:tok"

    assert saved == [("fyers", {"accessToken": "tok"})]


def test_gap_detection_reads_registry_once_not_per_slot(tmp_path, monkeypatch):
    import pandas as pd
    from storage.parquet_cache_manager import CacheRegistry, MarketSession, CacheGapDetector

    reads = []
    monkeypatch.setattr(CacheRegistry, "load", lambda self: reads.append(1) or pd.DataFrame(
        columns=["symbol", "interval", "start_time", "end_time", "reason"]
    ))
    registry = CacheRegistry(str(tmp_path))

    start = datetime(2026, 10, 19, 9, 0)
    end = datetime(2026, 10, 23, 16, 0)
    ranges = CacheGapDetector(MarketSession()).get_missing_ranges([], start, end, "1", registry, "NSE:SBIN-EQ")

    assert ranges, "expected missing slots for an empty cache"
    assert len(reads) == 1


def test_gap_detection_skips_slots_covered_by_registry(tmp_path, monkeypatch):
    import pandas as pd
    from storage.parquet_cache_manager import CacheRegistry, MarketSession, CacheGapDetector

    off = pd.DataFrame([{
        "symbol": "NSE:SBIN-EQ", "interval": "1", "reason": "MARKET_HOLIDAY",
        "start_time": pd.Timestamp("2026-10-19 00:00"), "end_time": pd.Timestamp("2026-10-19 23:59"),
    }])
    monkeypatch.setattr(CacheRegistry, "load", lambda self: off)
    registry = CacheRegistry(str(tmp_path))

    ranges = CacheGapDetector(MarketSession()).get_missing_ranges(
        [], datetime(2026, 10, 19, 9, 0), datetime(2026, 10, 19, 16, 0), "1", registry, "NSE:SBIN-EQ"
    )

    assert ranges == []


def test_daily_scheduler_one_failing_symbol_does_not_stop_others(monkeypatch, market_session):
    fa = setupDependencies(monkeypatch, minutes=5, symbols="NSE:A-EQ,NSE:B-EQ,NSE:C-EQ")
    monkeypatch.setitem(EnvConfig._overrides, "WATCHLIST_SYMBOLS", "NSE:A-EQ,NSE:B-EQ,NSE:C-EQ")

    class FakeManager:
        def get_expiries(self, instrument):
            return ["2026-09-30"]

        def get_option_chain(self, *args, **kwargs):
            return {"data": {}}

    def resolve(symbol):
        if symbol == "NSE:B-EQ":
            raise RuntimeError("boom for B")
        return type("Instr", (), {"symbol": symbol})()

    seen = []
    scheduler = fa.DailyScheduler()
    monkeypatch.setattr(bdm.InstrumentResolver, "resolve", staticmethod(resolve))
    monkeypatch.setattr(bdm.PreferredBrokers, "managers", staticmethod(lambda: {"fyers": FakeManager()}))
    monkeypatch.setattr(
        scheduler, "_fetch_history_if_missing", lambda manager, broker, instrument, *a, **k: seen.append(instrument.symbol) or True
    )
    monkeypatch.setattr(fa.DailyScheduler, "_fetch_option_chain", staticmethod(lambda *a, **k: None))

    scheduler.run()

    assert "NSE:A-EQ" in seen and "NSE:C-EQ" in seen
    assert "NSE:B-EQ" not in seen


def test_daily_scheduler_unexpected_symbol_error_does_not_stop_others(monkeypatch, market_session):
    fa = setupDependencies(monkeypatch, minutes=5, symbols="NSE:A-EQ,NSE:B-EQ,NSE:C-EQ")
    monkeypatch.setitem(EnvConfig._overrides, "WATCHLIST_SYMBOLS", "NSE:A-EQ,NSE:B-EQ,NSE:C-EQ")
    monkeypatch.setattr(bdm.InstrumentResolver, "resolve", staticmethod(lambda s: type("Instr", (), {"symbol": s})()))

    class FakeManager:
        def get_expiries(self, instrument):
            return ["2026-09-30"]

    monkeypatch.setattr(bdm.PreferredBrokers, "managers", staticmethod(lambda: {"fyers": FakeManager()}))
    scheduler = fa.DailyScheduler()

    synced, chains = [], []

    def history(symbol, ranges, candle_cache):
        if symbol == "NSE:B-EQ":
            raise ValueError("unexpected")
        synced.append(symbol)

    def chain(symbol, chain_cache):
        if symbol == "NSE:A-EQ":
            raise ValueError("unexpected")
        chains.append(symbol)

    monkeypatch.setattr(scheduler, "_sync_history_for_symbol", history)
    monkeypatch.setattr(scheduler, "_sync_option_chain_for_symbol", chain)

    scheduler.run()

    assert synced == ["NSE:A-EQ", "NSE:C-EQ"]
    assert chains == ["NSE:B-EQ", "NSE:C-EQ"]


def test_live_scheduler_one_failing_symbol_does_not_stop_others(monkeypatch, market_session):
    fa = setupDependencies(monkeypatch, minutes=5)
    fetched = []

    class FakeManager:
        def get_expiries(self, instrument):
            return ["2026-09-30"]

        def get_option_chain(self, instrument, strikecount=10, expiries=None):
            if instrument.symbol == "NSE:B-EQ":
                raise RuntimeError("broker failed for B")
            fetched.append(instrument.symbol)
            return {"data": {}}

    monkeypatch.setattr(bdm.InstrumentResolver, "resolve", staticmethod(lambda s: type("Instr", (), {"symbol": s})()))
    monkeypatch.setattr(bdm.PreferredBrokers, "managers", staticmethod(lambda: {"fyers": FakeManager()}))
    monkeypatch.setattr(bdm.ExpiryResolver, "resolve_range", staticmethod(lambda expiries, weeks, months: ["2026-09-30"]))
    EXPIRIES_CACHE.clear()

    fa.LiveScheduler(max_concurrency=1).run(symbols=["NSE:A-EQ", "NSE:B-EQ", "NSE:C-EQ"])

    assert sorted(fetched) == ["NSE:A-EQ", "NSE:C-EQ"]


def test_registry_log_off_many_writes_once_and_keeps_every_entry(tmp_path, monkeypatch):
    import pandas as pd
    from storage.parquet_cache_manager import CacheRegistry, CacheConstants

    stored = {}
    upserts = []

    class FakeLake:
        def upsert(self, path, df, keys):
            upserts.append(len(df))
            stored["df"] = df

    class FakeCtx:
        def __enter__(self):
            return FakeLake()

        def __exit__(self, *exc):
            return False

    registry = CacheRegistry(str(tmp_path))
    monkeypatch.setattr(CacheRegistry, "load", lambda self: pd.DataFrame(columns=CacheConstants.REGISTRY_COLUMNS))
    monkeypatch.setattr(registry._blob_sync, "open_parquet", lambda *a, **k: FakeCtx())
    monkeypatch.setattr("storage.parquet_cache_manager.BlobUtils.is_running_locally", staticmethod(lambda: False))

    entries = [
        ("NSE:SBIN-EQ", "1", datetime(2026, 10, day, 15, 30), datetime(2026, 10, day, 16, 0), CacheConstants.DATA_GAP)
        for day in range(1, 31)
    ]
    registry.log_off_many(entries)
    registry.log_off_many([])

    assert upserts == [30]
    assert set(stored["df"]["reason"]) == {CacheConstants.DATA_GAP}


def test_candle_cache_uses_its_own_container_not_the_backed_up_one(tmp_path, monkeypatch):
    from storage.parquet_cache_manager import ParquetCacheManager

    monkeypatch.setattr(EnvConfig, "_overrides", {"MARKET_DATA_CACHE_BLOB": "market-data-cache", "CANDLE_CACHE_BLOB": "candles-x"})
    manager = ParquetCacheManager(cache_dir=str(tmp_path))
    containers = []

    class FakeLake:
        def read(self, blob_name, missing_ok=False):
            return None

    from contextlib import contextmanager

    @contextmanager
    def open_parquet(path, container_name=None):
        containers.append(container_name)
        yield FakeLake()

    monkeypatch.setattr(manager, "_blob_sync", SimpleNamespace(open_parquet=open_parquet))
    monkeypatch.setattr(daily_scheduler_module.BlobUtils, "is_running_locally", staticmethod(lambda: False))

    manager._load_partition("NSE:A-EQ", "1", 2026, 11)

    assert manager.container_name == "candles-x"
    assert manager.registry.container_name is None
    assert containers == ["candles-x"]


@pytest.mark.parametrize("failure", ["write", "replace"])
def test_local_candle_partition_preserves_existing_data_on_write_failure(tmp_path, monkeypatch, failure):
    import storage.parquet_cache_manager as cache

    monkeypatch.setattr(cache.BlobUtils, "is_running_locally", staticmethod(lambda: True))
    manager = cache.ParquetCacheManager(cache_dir=str(tmp_path))
    monkeypatch.setattr(manager._blob_sync, "download_if_missing", lambda *args: None)
    monkeypatch.setattr(manager._blob_sync, "upload", lambda *args: None)
    first = {"timestamp": 1792372500, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 10}
    second = {**first, "timestamp": first["timestamp"] + 60}

    assert manager.save_candles("NSE:A-EQ", [first], interval="1")
    assert manager.save_candles("NSE:A-EQ", [second], interval="1")
    partition = next(tmp_path.rglob("part-0.parquet"))
    before = partition.read_bytes()

    def fail_write(table, handle, **kwargs):
        handle.write(b"incomplete")
        raise OSError("write failed")

    def fail_replace(temporary, destination):
        raise PermissionError("replacement failed")

    if failure == "write":
        monkeypatch.setattr(cache.pq, "write_table", fail_write)
    else:
        monkeypatch.setattr(cache, "replace_file", fail_replace)
    assert not manager.save_candles("NSE:A-EQ", [{**first, "timestamp": first["timestamp"] + 120}], interval="1")
    assert partition.read_bytes() == before
    assert not list(partition.parent.glob(".part-0-*.tmp"))
    assert len(manager._load_partition("NSE:A-EQ", "1", 2026, 10)) == 2


def test_corrupt_local_candle_partition_is_reported_and_not_overwritten(tmp_path, monkeypatch):
    import storage.parquet_cache_manager as cache

    monkeypatch.setattr(cache.BlobUtils, "is_running_locally", staticmethod(lambda: True))
    manager = cache.ParquetCacheManager(cache_dir=str(tmp_path))
    monkeypatch.setattr(manager._blob_sync, "download_if_missing", lambda *args: None)
    monkeypatch.setattr(manager._blob_sync, "upload", lambda *args: None)
    candle = {"timestamp": 1792372500, "open": 1, "high": 2, "low": 0.5, "close": 1.5, "volume": 10}
    assert manager.save_candles("NSE:A-EQ", [candle], interval="1")
    partition = next(tmp_path.rglob("part-0.parquet"))
    partition.write_bytes(b"corrupt")

    with pytest.raises(cache.LocalPartitionReadError, match="Failed to read local candle partition"):
        manager.load_candles("NSE:A-EQ", datetime(2026, 10, 19), datetime(2026, 10, 20), interval="1")
    with pytest.raises(cache.LocalPartitionReadError):
        manager.save_candles("NSE:A-EQ", [candle], interval="1")
    assert partition.read_bytes() == b"corrupt"


def test_test_mode_candle_cache_keeps_the_test_container(monkeypatch):
    from storage.parquet_cache_manager import ParquetCacheManager

    monkeypatch.setattr(EnvConfig, "_overrides", {"TEST_MODE": "true"})
    monkeypatch.setattr(daily_scheduler_module.BlobUtils, "is_running_locally", staticmethod(lambda: False))
    test_dir = os.path.join(os.environ.get("TEMP", "."), "test_mode_data", "market_data_cache")

    assert ParquetCacheManager(cache_dir=test_dir).container_name is None


def test_save_candles_logs_all_gaps_in_one_registry_update(tmp_path, monkeypatch):
    from storage.parquet_cache_manager import CacheRegistry, ParquetCacheManager

    batches = []
    monkeypatch.setattr(CacheRegistry, "log_off_many", lambda self, entries: batches.append(list(entries)))
    monkeypatch.setattr(CacheRegistry, "log_off", lambda self, *a, **k: pytest.fail("per-gap registry write"))
    monkeypatch.setattr(CacheRegistry, "load", lambda self: __import__("pandas").DataFrame(
        columns=["symbol", "interval", "start_time", "end_time", "reason"]
    ))

    manager = ParquetCacheManager(cache_dir=str(tmp_path))
    start = datetime(2026, 10, 19, 9, 15)
    end = datetime(2026, 10, 23, 16, 0)
    ts = int(datetime(2026, 10, 19, 9, 15).timestamp())
    candle = {"timestamp": ts, "open": 1.0, "high": 2.0, "low": 0.5, "close": 1.5, "volume": 10}

    manager.save_candles("NSE:SBIN-EQ", [candle], interval="1", fetch_start=start, fetch_end=end)

    assert len(batches) == 1
    assert len(batches[0]) >= 1


def _daily_scheduler_for_resume(monkeypatch, tmp_path, symbols, chain_symbols="", *, outcome=None):
    """DailyScheduler wired to fakes; returns (module, scheduler, calls). Work happens in tmp_path."""
    monkeypatch.chdir(tmp_path)
    fa = setupDependencies(monkeypatch, minutes=5, symbols=chain_symbols or symbols)
    monkeypatch.setitem(EnvConfig._overrides, "WATCHLIST_SYMBOLS", symbols)
    monkeypatch.setitem(EnvConfig._overrides, "OPTION_CHAIN_SYMBOLS", chain_symbols)
    monkeypatch.setattr(bdm.InstrumentResolver, "resolve", staticmethod(lambda s: type("Instr", (), {"symbol": s})()))
    monkeypatch.setattr(bdm.PreferredBrokers, "managers", staticmethod(lambda: {"fyers": object()}))
    scheduler = fa.DailyScheduler(history_days=1)
    calls = []

    def fetch(manager, broker, instrument, cache, start, end):
        calls.append(instrument.symbol)
        return (outcome or {}).get(instrument.symbol, True)

    monkeypatch.setattr(scheduler, "_fetch_history_if_missing", fetch)
    monkeypatch.setattr(fa.DailyScheduler, "_fetch_option_chain", staticmethod(lambda *a, **k: None))
    return fa, scheduler, calls


def _history_fetch_double(monkeypatch, missing):
    requests, saved = [], []
    manager = SimpleNamespace(get_historical_data=lambda instrument, interval, kind, start, end: requests.append((start, end)) or "resp")
    cache = SimpleNamespace(
        get_missing_date_ranges=lambda symbol, start, end, interval: missing,
        clean_and_save_candles=lambda symbol, candles, **kw: saved.append(kw),
    )
    monkeypatch.setattr(bdm.HistoryNormalizer, "to_candles", staticmethod(lambda broker, response: [{"timestamp": 1}]))
    scheduler = daily_scheduler_module.DailyScheduler(history_days=90, history_interval="1")
    return scheduler, manager, cache, requests, saved


def test_history_fetches_only_the_dates_missing_since_the_last_run(monkeypatch):
    missing = [(datetime(2026, 11, 16, 9, 15), datetime(2026, 11, 17, 15, 30))]
    scheduler, manager, cache, requests, saved = _history_fetch_double(monkeypatch, missing)

    ok = scheduler._fetch_history_if_missing(
        manager, "fyers", SimpleNamespace(symbol="NSE:A-EQ"), cache, datetime(2026, 8, 1), datetime(2026, 11, 20)
    )

    assert ok is True
    assert requests == [("2026-11-16", "2026-11-17")]
    assert saved[0]["fetch_start"] == datetime(2026, 11, 16, 0, 0)
    assert saved[0]["fetch_end"] == datetime(2026, 11, 17, 23, 59, 59)


def test_history_skips_the_broker_when_nothing_is_missing(monkeypatch):
    scheduler, manager, cache, requests, saved = _history_fetch_double(monkeypatch, [])

    assert scheduler._fetch_history_if_missing(
        manager, "fyers", SimpleNamespace(symbol="NSE:A-EQ"), cache, datetime(2026, 8, 1), datetime(2026, 11, 20)
    ) is True
    assert requests == []


def test_missing_days_merge_over_a_weekend_but_not_across_weeks():
    missing = [
        (datetime(2026, 11, 6, 9, 15), datetime(2026, 11, 6, 15, 30)),
        (datetime(2026, 11, 9, 9, 15), datetime(2026, 11, 9, 15, 30)),
        (datetime(2026, 11, 20, 9, 15), datetime(2026, 11, 20, 15, 30)),
    ]

    ranges = daily_scheduler_module.DailyScheduler._missing_day_ranges(missing)

    assert [(str(a), str(b)) for a, b in ranges] == [("2026-11-06", "2026-11-09"), ("2026-11-20", "2026-11-20")]


def test_daily_job_resumes_where_the_budget_ran_out(monkeypatch, tmp_path, market_session):
    fa, scheduler, calls = _daily_scheduler_for_resume(monkeypatch, tmp_path, "NSE:A-EQ,NSE:B-EQ,NSE:C-EQ")
    # Budget runs out after one symbol's work has been done.
    out_of_time = iter([False, False, True, True, True, True])
    monkeypatch.setattr(scheduler, "_out_of_time", lambda: next(out_of_time, True))

    assert scheduler.run(time_budget_seconds=60) is False
    first_run = list(dict.fromkeys(calls))
    assert first_run and len(first_run) < 3

    calls.clear()
    monkeypatch.setattr(scheduler, "_out_of_time", lambda: False)
    assert scheduler.run(time_budget_seconds=60) is True
    assert set(first_run).isdisjoint(set(calls))
    assert set(first_run) | set(calls) == {"NSE:A-EQ", "NSE:B-EQ", "NSE:C-EQ"}

    calls.clear()
    assert scheduler.run(time_budget_seconds=60) is True
    assert calls == []


def test_daily_job_completed_day_is_not_rerun_but_a_new_start_is(monkeypatch, tmp_path, market_session):
    fa, scheduler, calls = _daily_scheduler_for_resume(monkeypatch, tmp_path, "NSE:A-EQ,NSE:B-EQ")
    assert scheduler.run(time_budget_seconds=60) is True
    assert sorted(set(calls)) == ["NSE:A-EQ", "NSE:B-EQ"]

    calls.clear()
    scheduler.run(time_budget_seconds=60)
    assert calls == []

    # TEST_MODE restart: a new start time means a new progress record, so the job runs again.
    monkeypatch.setattr(EnvConfig, "_TEST_MODE_START", EnvConfig._TEST_MODE_START + timedelta(seconds=7))
    scheduler.run(time_budget_seconds=60)
    assert sorted(set(calls)) == ["NSE:A-EQ", "NSE:B-EQ"]


def test_daily_job_failing_symbol_is_retried_a_limited_number_of_times(monkeypatch, tmp_path, market_session):
    fa, scheduler, calls = _daily_scheduler_for_resume(
        monkeypatch, tmp_path, "NSE:A-EQ,NSE:B-EQ", outcome={"NSE:A-EQ": False}
    )

    for _ in range(5):
        scheduler.run(time_budget_seconds=60)

    assert calls.count("NSE:A-EQ") == 3
    assert calls.count("NSE:B-EQ") == 1


def test_daily_job_without_budget_does_not_write_progress(monkeypatch, tmp_path, market_session):
    fa, scheduler, calls = _daily_scheduler_for_resume(monkeypatch, tmp_path, "NSE:A-EQ")

    assert scheduler.run() is True

    assert not list(tmp_path.rglob("daily_progress"))


def test_daily_progress_round_trips_through_blob_storage(monkeypatch):
    from azure.core.exceptions import ResourceNotFoundError
    from schedulers import daily_progress as dp

    store = {}

    class FakeBlob:
        def __init__(self, name):
            self.name = name

        def download_blob(self):
            if self.name not in store:
                raise ResourceNotFoundError("missing")
            return type("D", (), {"readall": lambda s: store[self.name]})()

        def upload_blob(self, data, overwrite=False):
            store[self.name] = data

    class FakeContainer:
        def get_blob_client(self, name):
            return FakeBlob(name)

    def get_container(name):
        assert name == "cache-container"
        return FakeContainer()

    monkeypatch.setattr(dp.BlobUtils, "is_running_locally", staticmethod(lambda: False))
    monkeypatch.setattr(dp.BlobUtils, "get_container_client", staticmethod(get_container))

    progress = dp.DailyProgress("2026-10-26", container="cache-container")
    assert progress.pending(["history:A", "history:B"]) == ["history:A", "history:B"]
    progress.record("history:A", True)
    progress.record("history:B", False)

    reloaded = dp.DailyProgress("2026-10-26", container="cache-container")
    assert reloaded.is_finished("history:A")
    assert not reloaded.is_finished("history:B")
    assert reloaded.tasks["history:B"] == 1
    assert "daily_progress/2026-10-26.json" in store


def test_fyers_error_reply_is_raised_not_treated_as_empty_chain():
    from brokers.broker_data_manager import FyersApiError, FyersDataManager

    class Client:
        def optionchain(self, params):
            return {"s": "error", "code": -300, "message": "Invalid symbol"}

    manager = FyersDataManager(auth=object())
    manager._client = Client()
    instrument = type("Instr", (), {"symbol": "NSE:HDFCBANK-EQ"})()

    with pytest.raises(FyersApiError) as exc:
        manager.get_option_chain(instrument, strikecount=10)
    assert exc.value.code == -300 and "Invalid symbol" in str(exc.value) and "NSE:HDFCBANK-EQ" in str(exc.value)

    with pytest.raises(FyersApiError):
        manager.get_expiries(instrument)


def test_fyers_rate_limit_is_retried_then_succeeds(monkeypatch):
    import brokers.broker_data_manager as m

    replies = [
        {"s": "error", "code": 429, "message": "request limit reached"},
        {"s": "error", "code": 429, "message": "request limit reached"},
        {"s": "ok", "code": 200, "data": {"optionsChain": [{"symbol": "X"}], "expiryData": []}},
    ]
    sleeps = []
    monkeypatch.setattr(m.time, "sleep", lambda s: sleeps.append(s))

    class Client:
        def optionchain(self, params):
            return replies.pop(0)

    manager = m.FyersDataManager(auth=object())
    manager._client = Client()

    chain = manager.get_option_chain(type("Instr", (), {"symbol": "NSE:SBIN-EQ"})(), strikecount=10)

    assert chain["data"]["optionsChain"] == [{"symbol": "X"}]
    assert sleeps == [1.0, 2.0]


def test_fyers_rate_limit_gives_up_after_the_attempt_limit(monkeypatch):
    import brokers.broker_data_manager as m

    calls = []
    monkeypatch.setattr(m.time, "sleep", lambda s: None)

    class Client:
        def optionchain(self, params):
            calls.append(1)
            return {"s": "error", "code": 429, "message": "request limit reached"}

    manager = m.FyersDataManager(auth=object())
    manager._client = Client()

    with pytest.raises(m.FyersApiError, match="429"):
        manager.get_expiries(type("Instr", (), {"symbol": "NSE:SBIN-EQ"})())
    assert len(calls) == m.FyersDataManager.OPTION_CHAIN_ATTEMPTS


def test_fyers_ok_reply_and_non_rate_limit_errors_are_not_retried(monkeypatch):
    import brokers.broker_data_manager as m

    monkeypatch.setattr(m.time, "sleep", lambda s: pytest.fail("must not sleep"))
    calls = []

    class OkClient:
        def optionchain(self, params):
            calls.append(1)
            return {"s": "ok", "code": 200, "data": {"expiryData": [{"expiry": "1"}]}}

    manager = m.FyersDataManager(auth=object())
    manager._client = OkClient()
    assert manager.get_expiries(type("Instr", (), {"symbol": "NSE:SBIN-EQ"})()) == [{"expiry": "1"}]
    assert len(calls) == 1

    class BadClient:
        def optionchain(self, params):
            calls.append(1)
            return {"s": "error", "code": -99, "message": "bad request"}

    manager._client = BadClient()
    with pytest.raises(m.FyersApiError):
        manager.get_expiries(type("Instr", (), {"symbol": "NSE:SBIN-EQ"})())
    assert len(calls) == 2


def test_daily_job_retries_a_symbol_whose_option_chain_came_back_empty(monkeypatch, tmp_path, market_session):
    fa, scheduler, calls = _daily_scheduler_for_resume(monkeypatch, tmp_path, "", chain_symbols="NSE:A-EQ,NSE:B-EQ")
    attempts = []

    class FakeManager:
        def get_expiries(self, instrument):
            return ["2026-09-30"]

    def fetch_chain(manager, broker, instrument, cache):
        attempts.append(instrument.symbol)
        # A empty on its first attempt only; B always has data.
        return not (instrument.symbol == "NSE:A-EQ" and attempts.count("NSE:A-EQ") == 1)

    monkeypatch.setattr(bdm.PreferredBrokers, "managers", staticmethod(lambda: {"fyers": FakeManager()}))
    monkeypatch.setattr(fa.DailyScheduler, "_fetch_option_chain", staticmethod(fetch_chain))

    scheduler.run(time_budget_seconds=60)
    scheduler.run(time_budget_seconds=60)
    scheduler.run(time_budget_seconds=60)

    assert attempts.count("NSE:A-EQ") == 2
    assert attempts.count("NSE:B-EQ") == 1


def test_live_scheduler_does_not_cache_empty_expiries_and_logs(monkeypatch, caplog):
    fa = setupDependencies(monkeypatch, minutes=5)

    class EmptyExpiryManager:
        def get_expiries(self, instrument):
            return []

        def get_option_chain(self, *args, **kwargs):
            pytest.fail("no option chain should be requested without expiries")

    instrument = type("Instr", (), {"symbol": "NSE:EMPTY-EQ"})()
    EXPIRIES_CACHE.clear()
    with caplog.at_level(logging.WARNING):
        fa.LiveScheduler()._fetch_option_chain_range(EmptyExpiryManager(), "fyers", instrument, chain_cache=None)

    today = datetime.now().strftime("%Y-%m-%d")
    assert ("fyers", "NSE:EMPTY-EQ", today) not in EXPIRIES_CACHE
    assert any("returned no expiries" in r.message for r in caplog.records)


def test_live_scheduler_fetches_batch_concurrently(monkeypatch, market_session):
    """A PARALLEL_BATCH_SIZE (5) symbol batch should be fetched concurrently,
    not one-by-one, so the broker sees ~5 overlapping calls within the same
    second instead of 5 calls spread out sequentially.
    """
    fa = setupDependencies(monkeypatch, minutes=5)

    symbols = [f"NSE:SYM{i}-EQ" for i in range(5)]
    fa.OPTION_CHAIN_SYMBOLS = symbols

    call_starts: list[float] = []
    call_delay = 0.2

    class SlowManager:
        def get_expiries(self, instrument):
            return ["2026-09-30"]

        def get_option_chain(self, instrument, strikecount=10, expiries=None):
            call_starts.append(time.monotonic())
            time.sleep(call_delay)
            return {"data": {}}

    monkeypatch.setattr(bdm.InstrumentResolver, "resolve", staticmethod(lambda s: type("Instr", (), {"symbol": s})()))
    monkeypatch.setattr(bdm.PreferredBrokers, "managers", staticmethod(lambda: {"fyers": SlowManager()}))
    monkeypatch.setattr(bdm.ExpiryResolver, "resolve_range", staticmethod(lambda expiries, weeks, months: ["2026-09-30"]))

    EXPIRIES_CACHE.clear()

    start = time.monotonic()
    fa.LiveScheduler(max_concurrency=5).run(symbols=symbols)
    elapsed = time.monotonic() - start

    assert len(call_starts) == 5
    # Sequential would take ~5 * call_delay; concurrent stays close to one call_delay.
    assert elapsed < call_delay * len(symbols)
    # All 5 calls should have started within the same short window (i.e. "same second"),
    # not staggered call_delay apart from each other.
    assert max(call_starts) - min(call_starts) < call_delay


def test_background_triggers_registered(monkeypatch):
    fa = setupDependencies(monkeypatch, minutes=5, test_mode=False, symbols="NSE:A-EQ,NSE:B-EQ")
    functions = {function.get_function_name(): function for function in fa.app.get_functions()}

    assert "daily_job" in functions
    assert "option_chain_fetcher" in functions

    daily_binding = functions["daily_job"].get_bindings_dict()["bindings"][0]
    assert daily_binding["schedule"] == "0 0,10,20,30,40 3 * * 1-5"
    assert daily_binding["runOnStartup"] is False

    chain_binding = functions["option_chain_fetcher"].get_bindings_dict()["bindings"][0]
    assert chain_binding["schedule"] == fa.DYNAMIC_OPTION_CHAIN_CRON
    assert chain_binding["runOnStartup"] is False


def test_test_mode_with_run_on_market_hours_keeps_prod_schedule_and_startup_run(monkeypatch):
    monkeypatch.setenv("RUN_ON_MARKET_HOURS", "true")
    fa = setupDependencies(monkeypatch, minutes=5, symbols="NSE:A-EQ,NSE:B-EQ")
    functions = {f.get_function_name(): f for f in fa.app.get_functions()}

    daily = functions["daily_job"].get_bindings_dict()["bindings"][0]
    assert daily["schedule"] == "0 0,10,20,30,40 3 * * 1-5"
    assert daily["runOnStartup"] is True

    chain = functions["option_chain_fetcher"].get_bindings_dict()["bindings"][0]
    assert chain["schedule"] == fa.DYNAMIC_OPTION_CHAIN_CRON
    assert chain["schedule"].split(" ")[-1] == "1-5"
    assert chain["runOnStartup"] is True

    backup = functions["daily_market_backup"].get_bindings_dict()["bindings"][0]
    assert backup["schedule"] == "0 30 11 * * 1-5"
    assert "test_mode_backup" in functions


def test_run_on_market_hours_defaults_to_true_when_env_missing(monkeypatch):
    monkeypatch.delenv("RUN_ON_MARKET_HOURS", raising=False)
    monkeypatch.setattr(EnvConfig, "_overrides", {})
    assert EnvConfig.run_on_market_hours() is True


@pytest.mark.parametrize(
    "run_on_market_hours, day, expected",
    [
        ("true", datetime(2026, 11, 5, 10), False),   # trading day: prod behaviour
        ("true", datetime(2026, 11, 7, 10), True),    # Saturday: test behaviour
        ("false", datetime(2026, 11, 5, 10), True),   # flag off: always test behaviour
    ],
)
def test_is_test_mode_depends_on_trading_day_and_flag(monkeypatch, run_on_market_hours, day, expected):
    from schedulers.scheduler_utils import is_test_mode

    monkeypatch.setattr(EnvConfig, "_overrides", {})
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("RUN_ON_MARKET_HOURS", run_on_market_hours)
    now = pytz.timezone(MarketTimes.timezone()).localize(day)

    assert is_test_mode(now, MarketCalendar.is_holiday) is expected


def test_is_test_mode_is_false_when_test_mode_off(monkeypatch):
    from schedulers.scheduler_utils import is_test_mode

    monkeypatch.setattr(EnvConfig, "_overrides", {})
    monkeypatch.setenv("TEST_MODE", "false")
    now = pytz.timezone(MarketTimes.timezone()).localize(datetime(2026, 11, 7, 10))

    assert is_test_mode(now, MarketCalendar.is_holiday) is False


def test_test_mode_runs_jobs_once_on_startup(monkeypatch):
    fa = setupDependencies(monkeypatch, minutes=5, symbols="NSE:A-EQ,NSE:B-EQ")
    functions = {function.get_function_name(): function for function in fa.app.get_functions()}

    chain = functions["option_chain_fetcher"].get_bindings_dict()["bindings"][0]
    assert chain["runOnStartup"] is True
    assert chain["schedule"] == fa.TEST_MODE_ONCE_CRON

    daily = functions["daily_job"].get_bindings_dict()["bindings"][0]
    assert daily["runOnStartup"] is True
    assert daily["schedule"] == fa.TEST_MODE_ONCE_CRON


def test_test_mode_option_chain_fetcher_runs_every_batch_once(monkeypatch):
    symbols = [f"NSE:SYM{i}-EQ" for i in range(12)]
    fa = setupDependencies(monkeypatch, minutes=5, symbols=",".join(symbols))
    monkeypatch.setattr(fa, "PARALLEL_BATCH_SIZE", 5)

    calls = []

    class RecordingScheduler:
        def run(self, symbols=None, batch_second=None):
            calls.append((list(symbols), batch_second))

    monkeypatch.setattr(fa, "LiveScheduler", RecordingScheduler)

    class FakeTimer:
        past_due = False
        schedule_status = None

    monkeypatch.setattr(fa.time, "sleep", lambda _: None)
    chain_fn = {f.get_function_name(): f for f in fa.app.get_functions()}["option_chain_fetcher"].get_user_function()
    chain_fn(FakeTimer())

    assert [batch_second for _, batch_second in calls] == [0, 1, 2]
    assert [s for batch, _ in calls for s in batch] == symbols


def test_option_chain_fetcher_batches_symbols(monkeypatch):
    fa = setupDependencies(monkeypatch, minutes=5, test_mode=False, symbols="NSE:A-EQ")
    symbols = [f"NSE:SYM{i}-EQ" for i in range(fa.PARALLEL_BATCH_SIZE * 60)]
    monkeypatch.setattr(fa, "OPTION_CHAIN_SYMBOLS", symbols)

    calls = []

    class RecordingScheduler:
        def __init__(self, *args, **kwargs):
            pass

        def run(self, symbols=None, batch_second=None):
            calls.append((list(symbols), batch_second))

    monkeypatch.setattr(fa, "LiveScheduler", RecordingScheduler)

    class FakeTimer:
        past_due = False
        schedule_status = None

    monkeypatch.setattr(fa.time, "sleep", lambda _: None)
    chain_fn = {f.get_function_name(): f for f in fa.app.get_functions()}["option_chain_fetcher"].get_user_function()
    chain_fn(FakeTimer())

    assert len(calls) == 60
    assert [batch_second for _, batch_second in calls] == list(range(60))
    assert [s for batch, _ in calls for s in batch] == symbols


def test_option_chain_fetcher_spaces_batches_one_second_apart(monkeypatch):
    symbols = [f"NSE:SYM{i}-EQ" for i in range(12)]
    fa = setupDependencies(monkeypatch, minutes=5, test_mode=False, symbols=",".join(symbols))
    monkeypatch.setattr(fa, "PARALLEL_BATCH_SIZE", 5)

    class RecordingScheduler:
        def run(self, symbols=None, batch_second=None):
            starts.append(clock[0])
            clock[0] += 3.0 if batch_second == 0 else 0.2

    monkeypatch.setattr(fa, "LiveScheduler", RecordingScheduler)
    clock = [0.0]
    starts = []
    monkeypatch.setattr(fa.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(fa.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))

    class FakeTimer:
        past_due = False
        schedule_status = None

    chain_fn = {f.get_function_name(): f for f in fa.app.get_functions()}["option_chain_fetcher"].get_user_function()
    chain_fn(FakeTimer())

    assert len(starts) == 3
    assert starts[1] - starts[0] >= 1.0
    assert starts[2] - starts[1] >= 1.0


@pytest.mark.parametrize("backup_succeeds", [False, True])
@pytest.mark.parametrize("delete_failures", [0, 2, 3])
@pytest.mark.parametrize("test_mode", [False, True])
def test_backup_stops_after_three_failures_or_success_despite_restart_and_deletion(monkeypatch, backup_succeeds, delete_failures, test_mode):
    fixed_now = pytz.timezone(MarketTimes.timezone()).localize(datetime(2026, 11, 5, 17))
    containers = {"test-cache": {}}
    calls = []

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now

    class FakeBlob:
        def __init__(self, container, name):
            self.container = container
            self.name = name

        def download_blob(self):
            if self.name not in containers[self.container]:
                raise ResourceNotFoundError("missing")
            return SimpleNamespace(readall=lambda: containers[self.container][self.name])

        def upload_blob(self, data, overwrite=False):
            containers[self.container][self.name] = data

    def get_container(name):
        containers.setdefault(name, {})
        return SimpleNamespace(get_blob_client=lambda blob_name: FakeBlob(name, blob_name))

    class FakeBackup:
        def __init__(self, container_name, trigger=None):
            assert container_name == "test-cache"

        def run(self):
            calls.append("backup")
            if not backup_succeeds:
                raise ResourceNotFoundError("ContainerNotFound")
            return SimpleNamespace(container="test-cache", blob_count=1, zip_bytes=10, telegram_message_ids=(1,), fallback_blob=None)

        def delete_source_container(self):
            calls.append("delete")
            if calls.count("delete") <= delete_failures:
                return False
            containers.pop("test-cache", None)
            return True

        def source_container_exists(self):
            return "test-cache" in containers

        def notify_backup_status(self, result, deleted):
            return 2

    monkeypatch.setattr(EnvConfig, "_overrides", {
        "TEST_MODE": "true" if test_mode else "false", "TEST_MODE_CACHE_BLOB": "test-cache",
        "MARKET_DATA_CACHE_BLOB": "test-cache", "DELETE_AFTER_BACKUP": "true",
    })
    monkeypatch.setattr(EnvConfig, "_TEST_MODE_EXPIRY", fixed_now - timedelta(minutes=1))
    monkeypatch.setattr(daily_scheduler_module, "datetime", FixedDateTime)
    monkeypatch.setattr(daily_scheduler_module.BlobUtils, "is_running_locally", staticmethod(lambda: False))
    monkeypatch.setattr(daily_scheduler_module, "MarketDataBackupService", FakeBackup)
    monkeypatch.setattr(daily_progress_module.BlobUtils, "get_container_client", staticmethod(get_container))

    for restart in range(5):
        monkeypatch.setattr(EnvConfig, "_TEST_MODE_EXPIRY", fixed_now - timedelta(minutes=1) + timedelta(seconds=restart))
        daily_scheduler_module.DailyScheduler().run_backup()

    if test_mode:
        # Each test-mode start opens a new window and backs up again.
        assert calls.count("backup") == 5
        assert (calls.count("delete") >= 1) == backup_succeeds
    else:
        assert calls.count("backup") == (1 if backup_succeeds else 3)
        assert calls.count("delete") == (min(delete_failures + 1, 3) if backup_succeeds else 0)
    assert "scheduler-state" in containers
    if backup_succeeds and delete_failures < 3:
        assert "test-cache" not in containers


def _run_live_backup(monkeypatch, backup_cls):
    """Run the live-mode backup at 17:00 with `backup_cls` as the backup service; returns (run_backup result, saved progress)."""
    fixed_now = pytz.timezone(MarketTimes.timezone()).localize(datetime(2026, 11, 5, 17))
    store = {}

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return fixed_now

    class FakeBlob:
        def __init__(self, name):
            self.name = name

        def download_blob(self):
            if self.name not in store:
                raise ResourceNotFoundError("missing")
            return SimpleNamespace(readall=lambda: store[self.name])

        def upload_blob(self, data, overwrite=False):
            store[self.name] = data

    monkeypatch.setattr(EnvConfig, "_overrides", {
        "TEST_MODE": "false", "MARKET_DATA_CACHE_BLOB": "cache", "DELETE_AFTER_BACKUP": "true",
    })
    monkeypatch.setattr(MarketCalendar, "is_holiday", staticmethod(lambda now: False))
    monkeypatch.setattr(daily_scheduler_module, "datetime", FixedDateTime)
    monkeypatch.setattr(daily_scheduler_module.BlobUtils, "is_running_locally", staticmethod(lambda: False))
    monkeypatch.setattr(daily_scheduler_module, "MarketDataBackupService", backup_cls)
    monkeypatch.setattr(daily_progress_module.BlobUtils, "is_running_locally", staticmethod(lambda: False))
    monkeypatch.setattr(
        daily_progress_module.BlobUtils, "get_container_client",
        staticmethod(lambda name: SimpleNamespace(get_blob_client=lambda blob_name: FakeBlob(blob_name))),
    )
    result = daily_scheduler_module.DailyScheduler().run_backup()
    return result, json.loads(store["daily_progress/2026-11-05_live_backup.json"])


def _backup_double(run, deleted, statuses=None):
    class FakeBackup:
        def __init__(self, container_name, trigger=None):
            self.container_name = container_name
            self.trigger = trigger

        def run(self):
            return run()

        def source_container_exists(self):
            return True

        def delete_source_container(self):
            deleted.append(self.container_name)
            return True

        def notify_backup_status(self, result, was_deleted):
            if statuses is not None:
                statuses.append(was_deleted)
            return 1

    return FakeBackup


def test_fallback_backup_is_recorded_and_container_is_deleted(monkeypatch):
    deleted = []
    fallback = SimpleNamespace(
        container="cache", blob_count=1, source_bytes=5, zip_bytes=3,
        telegram_message_ids=(), fallback_blob="2026-11-05/cache.zip",
    )

    ok, saved = _run_live_backup(monkeypatch, _backup_double(lambda: fallback, deleted))

    assert ok is True
    assert deleted == ["cache"]
    assert saved["tasks"]["fallback:cache"] == "2026-11-05/cache.zip"


def test_empty_container_is_deleted_without_alert_or_retries(monkeypatch):
    deleted = []

    def empty():
        raise daily_scheduler_module.NothingToBackUpError("empty")

    ok, saved = _run_live_backup(monkeypatch, _backup_double(empty, deleted))

    assert ok is True
    assert deleted == ["cache"]
    assert saved["tasks"]["backup:cache"] == "done"


def _forced_backup(monkeypatch, env, backup_cls):
    monkeypatch.setattr(EnvConfig, "_overrides", {"MARKET_DATA_CACHE_BLOB": "cache", "DELETE_AFTER_BACKUP": "true", **env})
    monkeypatch.setattr(daily_scheduler_module.BlobUtils, "is_running_locally", staticmethod(lambda: False))
    monkeypatch.setattr(daily_scheduler_module, "MarketDataBackupService", backup_cls)
    monkeypatch.setattr(daily_progress_module.BlobUtils, "is_running_locally", staticmethod(lambda: False))
    store = {}

    class FakeBlob:
        def __init__(self, name):
            self.name = name

        def download_blob(self):
            if self.name not in store:
                raise ResourceNotFoundError("missing")
            return SimpleNamespace(readall=lambda: store[self.name])

        def upload_blob(self, data, overwrite=False):
            store[self.name] = data

    monkeypatch.setattr(
        daily_progress_module.BlobUtils, "get_container_client",
        staticmethod(lambda name: SimpleNamespace(get_blob_client=lambda blob_name: FakeBlob(blob_name))),
    )
    return lambda: daily_scheduler_module.DailyScheduler().run_forced_backup()


def test_forced_backup_runs_once_per_id_and_keeps_container_by_default(monkeypatch):
    ran, deleted = [], []
    result = SimpleNamespace(container="cache", blob_count=1, zip_bytes=3, telegram_message_ids=(1,), fallback_blob=None)
    run = _forced_backup(monkeypatch, {"TEST_MODE": "false", "FORCE_BACKUP_ID": "may 1"},
                         _backup_double(lambda: ran.append(1) or result, deleted))

    assert run() is True
    assert run() is True  # a restart with the same ID

    assert ran == [1]
    assert deleted == []


def test_forced_backup_labels_its_trigger(monkeypatch):
    triggers = []
    base = _backup_double(lambda: SimpleNamespace(container="cache", blob_count=1, zip_bytes=3, telegram_message_ids=(1,), fallback_blob=None), [])

    class Spy(base):
        def __init__(self, container_name, trigger=None):
            super().__init__(container_name, trigger)
            triggers.append(trigger)

    _forced_backup(monkeypatch, {"TEST_MODE": "false", "FORCE_BACKUP_ID": "t"}, Spy)()

    assert set(triggers) == {daily_scheduler_module.TRIGGER_FORCED}


def test_forced_backup_reports_container_deleted_status(monkeypatch):
    result = SimpleNamespace(container="cache", blob_count=1, zip_bytes=3, telegram_message_ids=(1,), fallback_blob=None)
    kept, removed = [], []

    _forced_backup(monkeypatch, {"TEST_MODE": "false", "FORCE_BACKUP_ID": "k"}, _backup_double(lambda: result, [], kept))()
    _forced_backup(
        monkeypatch, {"TEST_MODE": "false", "FORCE_BACKUP_ID": "d", "FORCE_BACKUP_DELETE": "true"},
        _backup_double(lambda: result, [], removed),
    )()

    assert kept == [False]
    assert removed == [True]


def test_forced_backup_deletes_only_when_asked(monkeypatch):
    deleted = []
    result = SimpleNamespace(container="cache", blob_count=1, zip_bytes=3, telegram_message_ids=(1,), fallback_blob=None)
    run = _forced_backup(monkeypatch, {"TEST_MODE": "false", "FORCE_BACKUP_ID": "x", "FORCE_BACKUP_DELETE": "true"},
                         _backup_double(lambda: result, deleted))

    run()

    assert deleted == ["cache"]


@pytest.mark.parametrize("env", [{"TEST_MODE": "false"}, {"TEST_MODE": "true", "FORCE_BACKUP_ID": "x"}])
def test_forced_backup_is_skipped_without_id_or_in_test_mode(monkeypatch, env):
    ran = []
    run = _forced_backup(monkeypatch, env, _backup_double(lambda: ran.append(1), []))

    assert run() is True
    assert ran == []


def test_local_results_dir_routes_test_and_normal_caches(monkeypatch, tmp_path):
    monkeypatch.delenv("WEBSITE_SITE_NAME", raising=False)
    monkeypatch.setenv("LOCAL_RESULTS_DIR", str(tmp_path))

    _, test_root = should_use_test_cache(True, is_local=True)

    assert test_root == str(tmp_path / "tests" / "market_data_cache")
    assert _local_cache_root("market_data_cache") == str(tmp_path / "other" / "market_data_cache")


def test_active_test_session_uses_test_cache_during_market_hours(monkeypatch, market_session):
    monkeypatch.setattr(EnvConfig, "_overrides", {"TEST_MODE": "true"})

    context = build_scheduler_context(market_session, MarketCalendar.is_holiday, is_local=False)

    assert context.use_test_cache is True
    assert "test_mode_data" in context.test_cache_root


def test_live_backup_has_three_attempt_slots(monkeypatch):
    monkeypatch.setitem(EnvConfig._overrides, "TEST_MODE", "false")
    fa = setupDependencies(monkeypatch, test_mode=False)
    functions = {function.get_function_name(): function for function in fa.app.get_functions()}
    binding = functions["daily_market_backup"].get_bindings_dict()["bindings"][0]

    assert binding["schedule"] == "0 30 11 * * 1-5"
    assert binding["runOnStartup"] is False
    assert fa.DYNAMIC_OPTION_CHAIN_CRON.split()[2] == "3-10"


@pytest.mark.parametrize("failure", ["read", "write", "missing_connection", "corrupt_state"])
def test_backup_does_not_run_without_durable_attempt_state(monkeypatch, failure):
    class FakeBlob:
        def download_blob(self):
            if failure == "read":
                raise RuntimeError("state read failed")
            if failure == "corrupt_state":
                return SimpleNamespace(readall=lambda: b"invalid json")
            raise ResourceNotFoundError("missing")

        def upload_blob(self, data, overwrite=False):
            raise RuntimeError("state write failed")

    container = None if failure == "missing_connection" else SimpleNamespace(get_blob_client=lambda name: FakeBlob())
    monkeypatch.setattr(EnvConfig, "_overrides", {"TEST_MODE": "false"})
    monkeypatch.setattr(MarketCalendar, "is_holiday", staticmethod(lambda now: False))
    monkeypatch.setattr(daily_progress_module.BlobUtils, "is_running_locally", staticmethod(lambda: False))
    monkeypatch.setattr(daily_progress_module.BlobUtils, "get_container_client", staticmethod(lambda name: container))
    monkeypatch.setattr(
        daily_scheduler_module, "MarketDataBackupService",
        lambda **kwargs: pytest.fail("backup must not start without durable attempt state"),
    )

    with pytest.raises((RuntimeError, ValueError)):
        daily_scheduler_module.DailyScheduler().run_backup()


def test_expired_test_mode_does_not_fall_back_to_live_collection(monkeypatch, market_session):
    monkeypatch.setattr(EnvConfig, "_overrides", {"TEST_MODE": "true"})
    monkeypatch.setattr(EnvConfig, "is_test_mode_active", classmethod(lambda cls, now: False))
    monkeypatch.setattr(
        daily_scheduler_module, "ParquetCacheManager",
        lambda **kwargs: pytest.fail("expired test mode must not collect history"),
    )
    monkeypatch.setattr(
        live_scheduler_module, "OptionChainCacheManager",
        lambda **kwargs: pytest.fail("expired test mode must not collect option chains"),
    )

    assert daily_scheduler_module.DailyScheduler().run(time_budget_seconds=60) is True
    live_scheduler_module.LiveScheduler().run(symbols=["NSE:TEST-EQ"])


def test_daily_history_still_runs_before_market_open(monkeypatch, tmp_path, market_session):
    _, scheduler, calls = _daily_scheduler_for_resume(monkeypatch, tmp_path, "NSE:A-EQ")
    premarket_time = market_session.replace(hour=8, minute=30)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return premarket_time if tz is not None else premarket_time.replace(tzinfo=None)

    monkeypatch.setattr(EnvConfig, "_overrides", {"TEST_MODE": "false", "WATCHLIST_SYMBOLS": "NSE:A-EQ"})
    monkeypatch.setattr(daily_scheduler_module, "datetime", FixedDateTime)

    assert scheduler.run(time_budget_seconds=60) is True
    assert calls == ["NSE:A-EQ"]


def test_live_scheduler_stops_starting_expiries_when_market_closes(monkeypatch, market_session):
    monkeypatch.setattr(EnvConfig, "_overrides", {"TEST_MODE": "false"})
    clock = [market_session.replace(hour=15, minute=59)]
    calls = []

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return clock[0] if tz is not None else clock[0].replace(tzinfo=None)

    class FakeManager:
        def get_expiries(self, instrument):
            return ["first", "second"]

        def get_option_chain(self, instrument, strikecount, expiries):
            calls.append(expiries)
            clock[0] = clock[0].replace(hour=16, minute=1)
            return {"data": {}}

    cache = SimpleNamespace(save_fyers_responses_batch=lambda *args, **kwargs: 1)
    monkeypatch.setattr(live_scheduler_module, "datetime", FixedDateTime)
    monkeypatch.setattr(bdm.ExpiryResolver, "resolve_range", staticmethod(lambda expiries, **kwargs: expiries))
    monkeypatch.setattr(live_scheduler_module, "EXPIRIES_CACHE", {})

    live_scheduler_module.LiveScheduler()._fetch_option_chain_range(
        FakeManager(), "fyers", SimpleNamespace(symbol="NSE:CLOSE-EQ"), cache,
    )

    assert calls == ["first"]

