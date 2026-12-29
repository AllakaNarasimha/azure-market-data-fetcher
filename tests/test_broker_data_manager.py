import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import brokers.broker_data_manager as bdm
import pandas as pd
import pytest


def test_local_master_cache_is_not_visible_until_write_completes(monkeypatch, tmp_path):
    entered, release = threading.Event(), threading.Event()
    replace_file = bdm.replace_file

    def delayed_replace(temporary, destination):
        entered.set()
        assert release.wait(5)
        replace_file(temporary, destination)

    monkeypatch.setattr(bdm.BlobUtils, "is_running_locally", lambda: True)
    monkeypatch.setattr(bdm, "BlobSync", lambda: None)
    monkeypatch.setattr(bdm, "replace_file", delayed_replace)
    monkeypatch.setattr(bdm.requests, "get", lambda *args, **kwargs: SimpleNamespace(
        content=b"complete master", raise_for_status=lambda: None,
    ))
    cache = bdm.MasterFileCache(tmp_path)
    path = tmp_path / bdm.datetime.now().strftime("%d%m%Y") / "master.csv"
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(cache.get, "master.csv", "https://example.test/master.csv")
        try:
            assert entered.wait(5)
            assert not path.exists()
        finally:
            release.set()
        assert future.result(timeout=5) == b"complete master"
    assert cache.get("master.csv", "https://example.test/master.csv") == b"complete master"


def test_resolve_fetches_dhan_master_when_dhan_is_not_preferred(monkeypatch):
    calls = []

    monkeypatch.setattr(bdm.PreferredBrokers, "names", lambda: ["fyers"])
    monkeypatch.setattr(
        bdm.DhanSecurityMaster,
        "get_security_id",
        lambda self, symbol, exchange, instrument_name: calls.append(
            (symbol, exchange, instrument_name)
        )
        or 12345,
    )
    monkeypatch.setattr(bdm.FyersSymbolMaster, "validate_equity_symbol", lambda self, symbol: True)

    instrument = bdm.InstrumentResolver.resolve("SBIN")

    assert instrument.security_id == 12345
    assert calls == [("SBIN", "NSE", "EQUITY")]


def test_resolve_fetches_fyers_master_when_fyers_is_not_preferred(monkeypatch):
    calls = []

    monkeypatch.setattr(bdm.PreferredBrokers, "names", lambda: ["dhan"])
    monkeypatch.setattr(bdm.DhanSecurityMaster, "get_security_id", lambda *args: 12345)
    monkeypatch.setattr(
        bdm.FyersSymbolMaster,
        "validate_equity_symbol",
        lambda self, symbol: calls.append(symbol) or True,
    )

    instrument = bdm.InstrumentResolver.resolve("SBIN")

    assert instrument.symbol == "NSE:SBIN-EQ"
    assert calls == ["NSE:SBIN-EQ"]


def _fyers_with_history(replies):
    calls = []

    class Client:
        def history(self, params):
            calls.append((params["range_from"], params["range_to"]))
            return replies(len(calls))

    manager = bdm.FyersDataManager(auth=object())
    manager._client = Client()
    return manager, calls


def test_fyers_history_is_split_into_100_day_calls_and_merged():
    manager, calls = _fyers_with_history(lambda n: {"s": "ok", "candles": [[n, 1, 1, 1, 1, 1]]})

    response = manager.get_historical_data(bdm.Instrument("NSE:SBIN-EQ"), "1", "EQUITY", "2026-01-01", "2026-12-31")

    assert calls == [
        ("2026-01-01", "2026-04-10"),
        ("2026-04-11", "2026-07-19"),
        ("2026-07-20", "2026-10-27"),
        ("2026-10-28", "2026-12-31"),
    ]
    assert [c[0] for c in response["candles"]] == [1, 2, 3, 4]


def test_fyers_history_returns_the_first_error_instead_of_partial_data():
    error = {"s": "error", "code": -50, "message": "bad"}
    manager, calls = _fyers_with_history(lambda n: error if n == 2 else {"s": "ok", "candles": [[n, 1, 1, 1, 1, 1]]})

    response = manager.get_historical_data(bdm.Instrument("NSE:SBIN-EQ"), "1", "EQUITY", "2026-01-01", "2026-12-31")

    assert response == error
    assert len(calls) == 2


def test_fyers_history_reports_ok_when_only_the_first_window_has_no_data():
    manager, _ = _fyers_with_history(lambda n: {"s": "no_data", "candles": []} if n == 1 else {"s": "ok", "candles": [[n, 1, 1, 1, 1, 1]]})

    response = manager.get_historical_data(bdm.Instrument("NSE:SBIN-EQ"), "1", "EQUITY", "2026-01-01", "2026-12-31")

    assert response["s"] == "ok"
    assert [c[0] for c in response["candles"]] == [2, 3, 4]


def test_fyers_master_lists_all_contracts_in_the_inclusive_expiry_window(monkeypatch):
    columns = bdm.FyersSymbolMaster
    rows = []
    for underlying, expiry, option_type, ticker in [
        ("NIFTY", "2026-12-14", "CE", "NSE:FIRSTCE"),
        ("NIFTY", int(pd.Timestamp("2027-03-23", tz="Asia/Kolkata").timestamp()), "PE", "NSE:LASTPE"),
        ("NIFTY", "2026-12-29", "XX", "NSE:MONTHFUT"),
        ("NIFTY", "2027-03-24", "CE", "NSE:OUTSIDECE"),
        ("SBIN", "2026-12-29", "CE", "NSE:OTHERCE"),
    ]:
        row = [""] * 17
        row[columns.COL_UNDERLYING], row[columns.COL_EXPIRY] = underlying, expiry
        row[columns.COL_OPTION_TYPE], row[columns.COL_SYMBOL] = option_type, ticker
        rows.append(row)
    monkeypatch.setattr(columns, "_load", lambda *args: pd.DataFrame(rows))
    assert columns().get_contracts("NIFTY", "2026-12-14", "2027-03-23") == {
        "2026-12-14": {"options": ["NSE:FIRSTCE"], "futures": []},
        "2026-12-29": {"options": [], "futures": ["NSE:MONTHFUT"]},
        "2027-03-23": {"options": ["NSE:LASTPE"], "futures": []},
    }


def test_fyers_master_reports_invalid_expiry_instead_of_empty_success(monkeypatch):
    columns = bdm.FyersSymbolMaster
    row = [""] * 17
    row[columns.COL_UNDERLYING], row[columns.COL_EXPIRY] = "NIFTY", "invalid"
    monkeypatch.setattr(columns, "_load", lambda *args: pd.DataFrame([row]))
    with pytest.raises(ValueError, match="Invalid expiry date"):
        columns().get_contracts("NIFTY", "2026-12-14", "2027-03-23")

