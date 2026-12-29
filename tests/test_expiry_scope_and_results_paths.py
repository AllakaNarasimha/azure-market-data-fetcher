from datetime import date
from pathlib import Path

import pytest

from history_option_data import HistoryOptionDataConfig
from history_option_data.steps.expiry_scope import ExpiryScope
from local_runner.results_paths import ResultsPaths

TODAY = date(2026, 6, 15)
LISTED = ["2026-01-29", "2026-02-26", "2026-03-26", "2026-06-30"]


def scope(**values) -> ExpiryScope:
    values.setdefault("enable_non_expired_expiries", True)
    return ExpiryScope(HistoryOptionDataConfig(symbols=("NIFTY",), **values), TODAY)


def test_candle_expiries_skip_future_and_apply_month_and_latest_filters():
    assert scope().candle_expiries(LISTED, active=[]) == LISTED[:3]
    assert scope(from_month="2026-02", to_month="2026-02").candle_expiries(LISTED, []) == ["2026-02-26"]
    assert scope(latest_expiries=2).candle_expiries(LISTED, []) == LISTED[1:3]


def test_trading_range_scope_keeps_active_expiries_inside_the_window_only():
    selected = scope(trading_from="2026-06-01", trading_to="2026-06-12")
    assert selected.start <= "2026-06-12" <= selected.end
    assert selected.candle_expiries(["2026-06-02", "2026-06-30", "2026-12-31"], active=["2026-06-30"]) == [
        expiry for expiry in ["2026-06-02", "2026-06-30"] if selected.start <= expiry <= selected.end
    ]
    assert selected.plan_expiries(["2026-06-02"]) == ["2026-06-02"]


@pytest.mark.parametrize("enabled", [False, True])
def test_trading_range_excludes_today_and_future_expiries_when_disabled(enabled):
    selected = scope(trading_from="2026-06-01", trading_to="2026-06-12",
                     enable_non_expired_expiries=enabled)
    expired, today, future, outside = "2026-06-12", "2026-06-15", "2026-06-30", "2026-12-31"
    expected = [expired, today, future] if enabled else [expired]
    assert selected.contract_list_expiries([expired, today, future], [today, future, outside]) == expected
    assert selected.candle_expiries([expired, today, future, outside], [today, future, outside]) == expected
    assert selected.plan_expiries([expired, today, future]) == expected


def test_trading_range_must_end_before_today():
    with pytest.raises(ValueError, match="before today"):
        scope(trading_from="2026-06-01", trading_to="2026-06-15")


def test_results_paths_prefer_configured_folder_then_onedrive_then_repository(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    configured = ResultsPaths.from_environment(tmp_path, {"LOCAL_RESULTS_DIR": "out", "OneDriveCommercial": "x"})
    assert configured.root == tmp_path / "out"
    assert configured.option_data_dir == tmp_path / "out" / "contracts" / "expiry-data"
    onedrive = ResultsPaths.from_environment(tmp_path, {"OneDriveCommercial": str(tmp_path / "drive")})
    assert onedrive.root == tmp_path / "drive" / "oidata" / "results"
    assert ResultsPaths.from_environment(tmp_path, {}).root == tmp_path / "results"
    assert Path(configured.request_log).parts[-2:] == ("logs", "http_requests.log")


def test_results_paths_preserve_existing_legacy_location(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")
    legacy = Path.home() / "OneDrive - AVEVA Solutions Limited" / "oidata" / "results"
    legacy.mkdir(parents=True)

    assert ResultsPaths.from_environment(tmp_path, {}).root == legacy
    assert ResultsPaths.from_environment(tmp_path, {"OneDriveCommercial": str(tmp_path / "drive")}).root == legacy
    assert ResultsPaths.from_environment(tmp_path, {"LOCAL_RESULTS_DIR": "explicit"}).root == tmp_path / "explicit"
