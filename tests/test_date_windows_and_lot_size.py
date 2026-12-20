import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pandas as pd
import pytest

from history_option_data.storage.lot_size import LotSizeStore, default_lot_size_dir
from utils.cache_utils import local_log_dir, local_results_subdir
from utils.date_windows import split_date_range

ROOT = Path(__file__).resolve().parent.parent


@pytest.mark.parametrize(
    "start, end, days, expected",
    [
        ("2026-01-01", "2026-01-01", 100, [("2026-01-01", "2026-01-01")]),
        ("2026-01-01", "2026-01-10", 5, [("2026-01-01", "2026-01-05"), ("2026-01-06", "2026-01-10")]),
        ("2026-01-01", "2026-01-11", 5, [("2026-01-01", "2026-01-05"), ("2026-01-06", "2026-01-10"), ("2026-01-11", "2026-01-11")]),
        ("2026-01-10", "2026-01-01", 5, [("2026-01-10", "2026-01-01")]),
        ("not-a-date", "2026-01-01", 5, [("not-a-date", "2026-01-01")]),
    ],
)
def test_split_date_range_edges(start, end, days, expected):
    assert split_date_range(start, end, days) == expected


def test_local_results_routing(monkeypatch, tmp_path):
    monkeypatch.delenv("LOCAL_RESULTS_DIR", raising=False)
    assert local_results_subdir("tests") is None

    monkeypatch.setenv("LOCAL_RESULTS_DIR", str(tmp_path))
    assert local_results_subdir("tests") == tmp_path / "tests"
    assert local_log_dir() == tmp_path / "logs"
    assert (tmp_path / "logs").is_dir()


TODAY = date(2026, 12, 20)


def _store(tmp_path, master=lambda name: None):
    return LotSizeStore(tmp_path, master_lot_size=master, today=lambda: TODAY)


@pytest.mark.parametrize(
    "symbol, expiry, expected",
    [
        ("NSE:NIFTY50-INDEX", "2023-12-14", 50),
        ("NSE:NIFTY50-INDEX", "2024-12-26", 25),
        ("NSE:NIFTY50-INDEX", "2025-06-26", 75),
        ("NSE:NIFTY50-INDEX", "2026-12-08", 65),
        ("NSE:NIFTYBANK-INDEX", "2025-08-28", 35),
    ],
)
def test_lot_size_follows_the_expiry(tmp_path, symbol, expiry, expected):
    assert _store(tmp_path).lot_size(symbol, expiry) == expected


def test_lot_sizes_are_saved_once_per_symbol_for_five_years(tmp_path):
    store = _store(tmp_path)
    assert store.ensure("NSE:NIFTY50-INDEX")

    file = tmp_path / "NIFTY.parquet"
    saved = pd.read_parquet(file)
    assert saved["from_expiry"].iloc[0] == "2021-12-21"
    assert saved["lot_size"].tolist() == [50, 25, 75, 65]

    stamp = file.stat().st_mtime_ns
    assert _store(tmp_path).ensure("NSE:NIFTY50-INDEX")
    assert file.stat().st_mtime_ns == stamp


def test_symbol_not_in_the_table_uses_the_master_once_and_failures_are_not_saved(tmp_path):
    calls = []

    def master(name):
        calls.append(name)
        return None if len(calls) == 1 else 750

    store = _store(tmp_path, master)

    assert store.lot_size("NSE:RELIANCE-EQ", "2026-12-29") is None
    assert not (tmp_path / "RELIANCE.parquet").exists()
    assert store.lot_size("NSE:RELIANCE-EQ", "2026-12-29") == 750
    assert store.lot_size("NSE:RELIANCE-EQ", "2025-01-30") == 750
    assert pd.read_parquet(tmp_path / "RELIANCE.parquet")["source"].tolist() == ["fyers_master_today"]
    assert calls == ["RELIANCE", "RELIANCE"]


def test_lot_size_flags_values_that_are_only_todays_master_value(tmp_path):
    store = _store(tmp_path, lambda name: 750)

    assert store.is_today_value("NSE:RELIANCE-EQ", "2025-01-30")
    assert not store.is_today_value("NSE:NIFTY50-INDEX", "2025-01-30")


def test_default_lot_size_folder_follows_local_results_dir(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCAL_RESULTS_DIR", str(tmp_path))
    assert default_lot_size_dir() == tmp_path / "lot-sizes"

    monkeypatch.delenv("LOCAL_RESULTS_DIR")
    assert default_lot_size_dir() == Path("results") / "lot-sizes"


def test_function_app_imports_without_duckdb():
    code = "import sys; sys.modules['duckdb'] = None; import function_app"
    env = {**os.environ, "MARKET_STORAGE_CONNECTION": os.environ.get("MARKET_STORAGE_CONNECTION", "x")}

    result = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True)

    assert result.returncode == 0, result.stderr[-500:]


