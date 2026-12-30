from datetime import date

import pandas as pd
import pytest

from history_option_data.storage.layout import symbol_folder
from history_option_data.storage.market_regime.data_adapter import HistoricalCandleAdapter


def test_adapter_reads_selected_symbol_and_date_range(tmp_path):
    folder = symbol_folder(tmp_path, "NSE:OTHER-EQ") / "interval=1" / "year=2026" / "month=12"
    folder.mkdir(parents=True)
    pd.DataFrame({
        "_datetime": pd.to_datetime(["2026-12-01 09:15", "2026-12-02 09:15"]),
        "open": [1, 2], "high": [1, 2], "low": [1, 2], "close": [1, 2],
    }).to_parquet(folder / "part-0.parquet")

    frame = HistoricalCandleAdapter(tmp_path).read("NSE:OTHER-EQ", date(2026, 12, 2), date(2026, 12, 2))

    assert frame["close"].tolist() == [2]
    with pytest.raises(ValueError, match="No underlying candles"):
        HistoricalCandleAdapter(tmp_path).read("NSE:ANOTHER-EQ", date(2026, 12, 2), date(2026, 12, 2))
