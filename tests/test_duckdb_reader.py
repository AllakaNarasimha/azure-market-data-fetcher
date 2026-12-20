import json
import threading
import urllib.error
import urllib.request
from datetime import date
from http.server import HTTPServer

import pandas as pd
import pyarrow.parquet as pq
import pytest

from history_option_data import OptionDataStore
from history_option_data.storage.chain_server import ChainApi, is_running, make_handler
from history_option_data.storage.duckdb_reader import OptionDataReader
from history_option_data.storage.layout import symbol_folder
from history_option_data.storage.lot_size import underlying_name
from history_option_data.storage.option_chain_view import OptionChainView
from history_option_data.storage.strike_selector import Leg

SYMBOL = "NSE:NIFTY50-INDEX"
EXPIRY = "2026-12-08"
MINUTES = ["2026-12-07 09:15", "2026-12-07 09:16", "2026-12-07 09:17"]
SPOTS = [24040.0, 24060.0, 24080.0]
# contract -> (close at the first minute, open interest at the first minute); close rises 10 and OI 100 each minute
CONTRACTS = {
    "NSE:NIFTY26D0824000CE": (100, 1000), "NSE:NIFTY26D0824000PE": (80, 2000),
    "NSE:NIFTY26D0824100CE": (60, 3000), "NSE:NIFTY26D0824100PE": (120, 500),
}
GREEK_COLUMNS = ["timestamp", "open", "high", "low", "close", "volume", "open_interest", "implied_volatility", "delta", "gamma", "theta", "vega"]


def _epoch(minute: str) -> int:
    return int(pd.Timestamp(minute, tz="Asia/Kolkata").timestamp())


def _contract_response(contract: str, close: int, oi: int) -> dict:
    delta = 0.5 if contract.endswith("CE") else -0.5
    rows = [
        [_epoch(minute), close + 10 * i - 1, close + 10 * i + 2, close + 10 * i - 2, close + 10 * i, 10 + i, oi + 100 * i,
         15 + 0.5 * i, delta, 0.001, -5, 2]
        for i, minute in enumerate(MINUTES)
    ]
    return {"s": "ok", "columns": GREEK_COLUMNS, "candles": rows}


@pytest.fixture
def store(tmp_path):
    store = OptionDataStore(tmp_path / "options")
    for contract, (close, oi) in CONTRACTS.items():
        store.save_candles(SYMBOL, EXPIRY, contract, _contract_response(contract, close, oi))
    store.save_candles(SYMBOL, EXPIRY, "NSE:NIFTY26DECFUT", {"s": "ok", "columns": GREEK_COLUMNS[:7], "candles": [[_epoch(MINUTES[0]), 1, 1, 1, 1, 1, 1]]})
    store.expiry_manifest(SYMBOL, EXPIRY, "2026-08-31", EXPIRY).save()
    return store


@pytest.fixture
def reader(store, tmp_path):
    underlying = symbol_folder(tmp_path / "underlying", SYMBOL) / "interval=1" / "year=2026" / "month=12"
    underlying.mkdir(parents=True)
    pd.DataFrame({"_datetime": pd.to_datetime(MINUTES), "close": SPOTS}).to_parquet(underlying / "part-0.parquet", compression="zstd")
    return OptionDataReader(store, tmp_path / "underlying")


def test_expiries_strikes_and_trading_days_ignore_futures(reader):
    assert reader.expiries(SYMBOL) == [EXPIRY]
    assert reader.strikes(SYMBOL, EXPIRY) == [24000, 24100]
    assert reader.trading_days(SYMBOL, EXPIRY) == [date(2026, 12, 7)]


def test_spot_is_the_last_close_at_or_before_the_time(reader):
    assert reader.spot(SYMBOL, "2026-12-07 09:16:30") == 24060.0
    assert reader.spot(SYMBOL, "2026-12-07 09:00") is None


def test_option_chain_has_one_row_per_strike_with_the_last_values_at_the_time(reader):
    chain = reader.chain_snapshot(SYMBOL, EXPIRY, "2026-12-07 09:16")

    row = chain.set_index("strike").loc[24000]
    assert chain["strike"].tolist() == [24000, 24100]
    assert (row["ce_ltp"], row["pe_ltp"], row["ce_oi"], row["pe_oi"]) == (110, 90, 1100, 2100)
    assert (row["ce_iv"], row["ce_delta"], row["pe_delta"], row["ce_theta"], row["pe_vega"]) == (15.5, 0.5, -0.5, -5, 2)


def test_chain_snapshot_is_saved_as_zstd_parquet_named_by_symbol_expiry_and_time(reader, tmp_path):
    file = reader.save_chain_snapshot(SYMBOL, EXPIRY, "2026-12-07 09:16", tmp_path / "snapshots")

    assert file.name == "NSE_NIFTY50_INDEX_2026-12-08_20261207_091600.parquet"
    assert pq.ParquetFile(file).metadata.row_group(0).column(0).compression == "ZSTD"
    assert pd.read_parquet(file)["strike"].tolist() == [24000, 24100]


def test_chain_api_serves_the_option_chain_object_and_its_dropdown_lists(reader, store):
    api = ChainApi(reader, OptionChainView(reader), store)

    assert api.symbols() == [SYMBOL]
    assert api.expiries(SYMBOL) == [EXPIRY]
    assert api.days(SYMBOL, EXPIRY) == ["2026-12-07"]
    assert api.minutes(SYMBOL, EXPIRY, "2026-12-07") == ["09:15", "09:16", "09:17"]
    chain = api.chain(SYMBOL, "2026-12-07 09:16", EXPIRY, each="0", greeks="1")
    assert [row["strike"] for row in chain["rows"]] == [24000, 24100]
    assert json.dumps(chain)


def test_chain_api_adds_the_lot_size_of_the_symbol_and_expiry(reader, store):
    api = ChainApi(reader, OptionChainView(reader), store, lambda symbol, expiry: 65 if (symbol, expiry) == (SYMBOL, EXPIRY) else None)

    assert api.chain(SYMBOL, "2026-12-07 09:16", EXPIRY)["lot_size"] == 65
    assert ChainApi(reader, OptionChainView(reader), store).chain(SYMBOL, "2026-12-07 09:16", EXPIRY)["lot_size"] is None


def test_chain_api_tells_the_page_when_the_lot_size_is_todays_value(reader, store):
    api = ChainApi(reader, OptionChainView(reader), store, lambda symbol, expiry: 65, lambda symbol, expiry: True)

    assert api.chain(SYMBOL, "2026-12-07 09:16", EXPIRY)["lot_size_is_today_value"] is True
    assert ChainApi(reader, OptionChainView(reader), store).chain(SYMBOL, "2026-12-07 09:16", EXPIRY)["lot_size_is_today_value"] is False


@pytest.mark.parametrize(
    "symbol, name",
    [("NSE:NIFTY50-INDEX", "NIFTY"), ("NSE:NIFTYBANK-INDEX", "BANKNIFTY"), ("NSE:RELIANCE-EQ", "RELIANCE")],
)
def test_underlying_name_matches_the_fo_master(symbol, name):
    assert underlying_name(symbol) == name


def test_chain_server_answers_bad_requests_with_an_error_body(reader, store):
    server = HTTPServer(("127.0.0.1", 0), make_handler(ChainApi(reader, OptionChainView(reader), store)))
    threading.Thread(target=server.handle_request, daemon=True).start()
    try:
        urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/api/chain?symbol={SYMBOL}&expiry={EXPIRY}&at=2026-12-07%2009:16&each=-1")
    except urllib.error.HTTPError as error:
        assert error.code == 400
        assert "strikes_each_side" in json.loads(error.read())["error"]
    else:
        raise AssertionError("expected a 400 response")
    finally:
        server.server_close()


def test_chain_server_is_detected_so_a_second_start_does_not_launch_another(reader, store):
    server = HTTPServer(("127.0.0.1", 0), make_handler(ChainApi(reader, OptionChainView(reader), store)))
    threading.Thread(target=server.handle_request, daemon=True).start()
    try:
        assert is_running(server.server_port)
    finally:
        server.server_close()
    assert not is_running(server.server_port)


def test_atm_strike_is_the_traded_strike_nearest_to_the_spot(reader):
    assert reader.atm_strike(SYMBOL, EXPIRY, "2026-12-07 09:15") == 24000
    assert reader.atm_strike(SYMBOL, EXPIRY, "2026-12-07 09:16") == 24100
    assert reader.atm_strike(SYMBOL, EXPIRY, "2026-12-07 09:00") is None


def test_contract_candles_are_resampled_from_the_market_open(reader):
    bars = reader.contract_candles(SYMBOL, EXPIRY, 24000, "CE", minutes=2)

    assert bars["datetime"].tolist() == [pd.Timestamp("2026-12-07 09:15"), pd.Timestamp("2026-12-07 09:17")]
    first = bars.iloc[0]
    assert (first["open"], first["high"], first["low"], first["close"], first["volume"], first["open_interest"]) == (99, 112, 98, 110, 21, 1100)
    assert len(reader.contract_candles(SYMBOL, EXPIRY, 24000, "CE", start="2026-12-07 09:16", end="2026-12-07 09:16")) == 1


def test_oi_summary_gives_totals_pcr_and_max_pain(reader):
    summary = reader.oi_summary(SYMBOL, EXPIRY, "2026-12-07 09:16")

    assert (summary["call_oi"], summary["put_oi"], summary["max_pain"]) == (4200, 2700, 24000)
    assert summary["pcr"] == pytest.approx(2700 / 4200)


def test_atm_straddle_series_follows_the_spot_minute_by_minute(reader):
    series = reader.atm_straddle_series(SYMBOL, EXPIRY, "2026-12-07")

    assert series["strike"].tolist() == [24000, 24100, 24100]
    assert series["straddle"].tolist() == [180, 200, 220]
    assert series["spot"].tolist() == SPOTS


def test_iv_term_structure_lists_the_atm_iv_of_each_expiry(reader):
    structure = reader.iv_term_structure(SYMBOL, "2026-12-07 09:16")

    assert structure["atm_strike"].tolist() == [24100]
    assert structure["atm_iv"].tolist() == [15.5]


def test_strategy_pnl_series_marks_a_short_straddle_to_market(reader):
    legs = [Leg(24000, "CE", -50), Leg(24000, "PE", -50)]

    pnl = reader.strategy_pnl_series(SYMBOL, EXPIRY, legs, "2026-12-07 09:15")

    assert pnl["pnl"].tolist() == [0, -1000, -2000]
    assert pnl["net_delta"].tolist() == [0, 0, 0]
    assert pnl["net_theta"].tolist() == [500, 500, 500]
    assert reader.strategy_pnl_series(SYMBOL, EXPIRY, legs, "2026-12-07 09:16", until="2026-12-07 09:16")["pnl"].tolist() == [0]


def test_resolve_strike_uses_the_strikes_and_spot_known_at_the_time(reader):
    at = "2026-12-07 09:15"

    assert reader.resolve_strike(SYMBOL, EXPIRY, at, "CE", "ATM") == 24000
    assert reader.resolve_strike(SYMBOL, EXPIRY, at, "CE", "OTM1") == 24100
    assert reader.resolve_strike(SYMBOL, EXPIRY, at, "PE", "ITM1") == 24100
    assert reader.resolve_strike(SYMBOL, EXPIRY, at, "CE", "DELTA=0.5") == 24000
    with pytest.raises(ValueError, match="beyond the traded strikes"):
        reader.resolve_strike(SYMBOL, EXPIRY, at, "PE", "OTM2")
    with pytest.raises(ValueError, match="no underlying candle"):
        reader.resolve_strike(SYMBOL, EXPIRY, "2026-12-07 09:00", "CE", "ATM")


def test_selector_legs_are_resolved_at_the_entry_time(reader):
    legs = [Leg("ATM", "CE", 1), Leg("OTM1", "PE", -1)]

    resolved = reader.resolve_legs(SYMBOL, EXPIRY, legs + [Leg(24100, "CE", 2)], "2026-12-07 09:16")

    assert [(leg.strike, leg.option_type, leg.quantity) for leg in resolved] == [(24100, "CE", 1), (24000, "PE", -1), (24100, "CE", 2)]


def test_strategy_enters_on_the_first_candle_at_or_after_the_start_time(reader):
    legs = [Leg("ATM", "CE", 1)]

    on_close = reader.strategy_pnl_series(SYMBOL, EXPIRY, legs, "2026-12-07 09:15:30")
    on_open = reader.strategy_pnl_series(SYMBOL, EXPIRY, legs, "2026-12-07 09:15:30", entry_price="open")

    assert on_close["datetime"].tolist() == [pd.Timestamp("2026-12-07 09:16"), pd.Timestamp("2026-12-07 09:17")]
    assert on_close["pnl"].tolist() == [0, 10]
    assert on_open["pnl"].tolist() == [1, 11]
    with pytest.raises(ValueError, match="entry_price"):
        reader.strategy_pnl_series(SYMBOL, EXPIRY, legs, "2026-12-07 09:15", entry_price="mid")


def test_strategy_with_a_leg_that_has_no_price_yet_is_rejected(reader):
    with pytest.raises(ValueError, match="no price"):
        reader.strategy_pnl_series(SYMBOL, EXPIRY, [Leg(24000, "CE", 1), Leg(99999, "CE", 1)], "2026-12-07 09:15")
    with pytest.raises(ValueError, match="option_type"):
        Leg(24000, "XX", 1)


def test_option_chain_view_renders_the_strike_window_around_atm_with_a_table_layout(reader):
    chain = OptionChainView(reader).build(SYMBOL, "2026-12-07 09:16", strikes_each_side=0)

    assert (chain["expiry"], chain["expiries"], chain["at"], chain["spot"], chain["atm_strike"]) == (EXPIRY, [EXPIRY], "2026-12-07T09:16:00", 24060.0, 24100)
    assert chain["summary"]["pcr"] == pytest.approx(2700 / 4200)
    assert [column["key"] for column in chain["columns"]] == [
        "ce_oi", "ce_oi_change", "ce_volume", "ce_iv", "ce_ltp_change", "ce_ltp", "strike",
        "pe_ltp", "pe_ltp_change", "pe_iv", "pe_volume", "pe_oi_change", "pe_oi",
    ]
    (row,) = chain["rows"]
    assert (row["strike"], row["is_atm"], row["call_itm"], row["put_itm"]) == (24100, True, False, True)
    assert (row["ce_ltp"], row["pe_ltp"], row["ce_oi"], row["pe_oi"], row["ce_volume"], row["pe_volume"]) == (70, 130, 3100, 600, 21, 21)
    assert (row["ce_iv"], row["ce_oi_change"], row["ce_ltp_change"]) == (15.5, None, None)
    assert (row["ce_oi_bar"], row["pe_oi_bar"]) == (100.0, 19.4)
    json.dumps(chain)


def test_option_chain_view_selects_the_number_of_strikes_and_optional_greeks(reader):
    view = OptionChainView(reader)

    everything = view.build(SYMBOL, "2026-12-07 09:16", strikes_each_side=None, include_greeks=True)
    one_side = view.build(SYMBOL, "2026-12-07 09:16", strikes_each_side=1)

    assert [row["strike"] for row in everything["rows"]] == [24000, 24100] == [row["strike"] for row in one_side["rows"]]
    assert everything["rows"][0]["ce_delta"] == 0.5 and everything["rows"][0]["pe_delta"] == -0.5
    assert [column["label"] for column in everything["columns"][:8]] == ["OI", "OI Chng", "Volume", "IV", "Delta", "Gamma", "Theta", "Vega"]
    with pytest.raises(ValueError, match="strikes_each_side"):
        view.build(SYMBOL, "2026-12-07 09:16", strikes_each_side=-1)


def test_option_chain_view_steps_minute_by_minute_and_snaps_to_the_last_candle(reader):
    view = OptionChainView(reader)

    chain = view.build(SYMBOL, "2026-12-07 09:16:40")

    assert chain["at"] == "2026-12-07T09:16:00"
    assert chain["navigation"] == {
        "first_at": "2026-12-07T09:15:00", "previous_at": "2026-12-07T09:15:00",
        "next_at": "2026-12-07T09:17:00", "last_at": "2026-12-07T09:17:00",
    }
    assert view.build(SYMBOL, chain["navigation"]["next_at"])["navigation"]["next_at"] is None
    assert view.build(SYMBOL, "2026-12-07 09:15")["navigation"]["previous_at"] is None


def test_option_chain_view_offers_only_open_expiries_and_rejects_others(reader):
    view = OptionChainView(reader)

    assert view.selectable_expiries(SYMBOL, "2026-12-08 10:00") == [EXPIRY]
    assert view.selectable_expiries(SYMBOL, "2026-12-09 10:00") == []
    with pytest.raises(ValueError, match="not available"):
        view.build(SYMBOL, "2026-12-07 09:16", expiry="2026-12-15")
    with pytest.raises(ValueError, match="no option candles"):
        view.build(SYMBOL, "2026-12-07 09:00")


def test_option_chain_view_measures_changes_against_the_previous_day(reader, store):
    response = _contract_response("NSE:NIFTY26D0824100CE", 60, 3000)
    response["candles"].insert(0, [_epoch("2026-12-04 15:29"), 49, 52, 48, 50, 5, 2900, 14, 0.5, 0.001, -5, 2])
    store.save_candles(SYMBOL, EXPIRY, "NSE:NIFTY26D0824100CE", response)

    (row,) = OptionChainView(reader).build(SYMBOL, "2026-12-07 09:16", strikes_each_side=0)["rows"]

    assert (row["ce_ltp_change"], row["ce_oi_change"], row["pe_ltp_change"]) == (20, 200, None)


def test_option_chain_view_flags_contracts_that_had_no_candle_at_the_minute(reader, store):
    response = _contract_response("NSE:NIFTY26D0824100CE", 60, 3000)
    del response["candles"][1]
    store.save_candles(SYMBOL, EXPIRY, "NSE:NIFTY26D0824100CE", response)

    (row,) = OptionChainView(reader).build(SYMBOL, "2026-12-07 09:16", strikes_each_side=0)["rows"]

    assert (row["ce_stale"], row["pe_stale"], row["ce_ltp"], row["pe_ltp"]) == (True, False, 60, 130)


def test_stepping_through_a_day_reads_the_candle_files_once_until_the_cache_is_cleared(reader, monkeypatch):
    reads = []
    original = reader._candles
    monkeypatch.setattr(reader, "_candles", lambda *args: reads.append(args) or original(*args))
    view = OptionChainView(reader)

    first = view.build(SYMBOL, MINUTES[0])
    second = view.build(SYMBOL, first["navigation"]["next_at"])
    view.build(SYMBOL, second["navigation"]["next_at"])
    assert len(reads) == 1

    reader.clear_cache()
    view.build(SYMBOL, MINUTES[0])
    assert len(reads) == 2


def test_candles_saved_without_greeks_ask_for_a_new_download(tmp_path):
    store = OptionDataStore(tmp_path)
    store.save_candles(SYMBOL, EXPIRY, "NSE:NIFTY26D0824000CE", {"s": "ok", "columns": GREEK_COLUMNS[:7], "candles": [[_epoch(MINUTES[0]), 1, 1, 1, 1, 1, 1]]})

    with pytest.raises(ValueError, match="without greeks"):
        OptionDataReader(store).chain_snapshot(SYMBOL, EXPIRY, "2026-12-07 09:16")
    assert not OptionDataReader(store).has_greeks(SYMBOL, EXPIRY)
