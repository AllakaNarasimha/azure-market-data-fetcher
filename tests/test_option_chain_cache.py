from datetime import datetime
from types import SimpleNamespace

import pandas as pd
import pyarrow.parquet as pq
import pytest

from storage.market_data_cache import IndiaVixCacheManager, OptionChainCacheManager
from utils.blob_utils import BlobUtils


@pytest.fixture
def cache(tmp_path, monkeypatch):
    monkeypatch.setattr(BlobUtils, "is_running_locally", staticmethod(lambda: True))
    manager = OptionChainCacheManager(cache_dir=tmp_path)
    manager._blob_sync = SimpleNamespace(download_if_missing=lambda *a, **k: None, upload=lambda *a, **k: None)
    return manager


def _response(expiries):
    return {
        "data": {
            "callOi": 100,
            "putOi": 150,
            "indiavixData": {"ltp": 13.5},
            "expiryData": expiries,
            "optionsChain": [
                {"symbol": "NSE:SBIN-EQ", "option_type": "", "strike_price": -1},
                {
                    "symbol": "NSE:SBIN26SEP980PE",
                    "option_type": "PE",
                    "strike_price": 980,
                    "oi": 10,
                    "greeks": {"delta": -0.4, "gamma": 0.01, "theta": -2.0, "vega": 1.5, "iv": 20.1},
                },
            ],
        }
    }


def test_chain_rows_carry_flattened_greeks_and_chain_totals(cache):
    now = datetime(2026, 9, 1, 10, 0, 0)

    cache.save_fyers_response("NSE:SBIN-EQ", _response([]), fetched_at=now)

    df = cache.load("NSE:SBIN-EQ", now.date())
    assert "greeks" not in df.columns
    put = df[df["symbol"] == "NSE:SBIN26SEP980PE"].iloc[0]
    assert (put["delta"], put["iv"]) == (-0.4, 20.1)
    assert set(df["call_oi"]) == {100}
    assert set(df["put_oi"]) == {150}
    assert set(df["pcr"]) == {1.5}
    assert "india_vix" not in df.columns


def test_option_chain_files_are_written_with_zstd_compression(cache, tmp_path):
    cache.save_fyers_response("NSE:SBIN-EQ", _response([]), fetched_at=datetime(2026, 9, 1, 10, 0, 0))

    files = list(tmp_path.rglob("*.parquet"))
    assert files
    assert {pq.ParquetFile(f).metadata.row_group(0).column(0).compression for f in files} == {"ZSTD"}


def test_india_vix_rows_are_saved_in_one_write(tmp_path, monkeypatch):
    monkeypatch.setattr(BlobUtils, "is_running_locally", staticmethod(lambda: True))
    vix = IndiaVixCacheManager(cache_dir=tmp_path)
    vix._blob_sync = SimpleNamespace(download_if_missing=lambda *a, **k: None, upload=lambda *a, **k: None)
    now = datetime(2026, 9, 1, 10, 0, 0)

    rows = [IndiaVixCacheManager.extract(_response([]), f"NSE:S{i}-EQ", "fyers", now) for i in range(3)]
    vix.save_rows(rows, now.date())

    df = vix.load(now.date())
    assert sorted(df["via_symbol"]) == ["NSE:S0-EQ", "NSE:S1-EQ", "NSE:S2-EQ"]
    assert set(df["ltp"]) == {13.5}


def test_batch_save_adds_same_columns(cache):
    now = datetime(2026, 9, 1, 10, 0, 0)

    cache.save_fyers_responses_batch("NSE:SBIN-EQ", [(_response([]), "1"), (_response([]), "2")], fetched_at=now)

    df = cache.load("NSE:SBIN-EQ", now.date())
    assert len(df) == 4
    assert {"delta", "pcr"} <= set(df.columns)


def test_expiries_are_merged_and_written_once_per_day(cache):
    old = [{"date": "30-09-2026", "expiry": "1", "expiry_flag": "M", "updated_on": "2000-01-01"}]
    path = cache._expiry_path("NSE:SBIN-EQ")
    path.parent.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(old).to_parquet(path)

    cache.save_fyers_response("NSE:SBIN-EQ", _response([{"date": "07-10-2026", "expiry": "2", "expiry_flag": "W"}]))
    cache.save_fyers_response("NSE:SBIN-EQ", _response([{"date": "14-10-2026", "expiry": "3", "expiry_flag": "W"}]))

    expiries = cache.load_expiries("NSE:SBIN-EQ")
    assert sorted(expiries["expiry"]) == ["1", "2"]


def test_live_scheduler_fetches_only_the_nearest_configured_expiries(monkeypatch):
    from schedulers import live_scheduler as ls

    monkeypatch.setattr(ls.bdm.ExpiryResolver, "resolve_range", staticmethod(lambda e, weeks, months: ["1", "2", "3"]))
    fetched = []
    manager = SimpleNamespace(
        get_expiries=lambda inst: [{"expiry": "1"}],
        get_option_chain=lambda inst, strikecount, expiries: fetched.append(expiries) or {},
    )
    monkeypatch.setattr(ls, "EXPIRIES_CACHE", {})
    monkeypatch.setattr(ls.LiveScheduler, "_can_collect", staticmethod(lambda: True))
    cache = SimpleNamespace(save_fyers_responses_batch=lambda *a, **k: 0)

    ls.LiveScheduler(max_expiries=2)._fetch_option_chain_range(
        manager, "fyers", SimpleNamespace(symbol="NSE:X-EQ"), cache
    )

    assert fetched == ["1", "2"]
