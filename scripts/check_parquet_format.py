"""Live Fyers check of the candle and option-chain parquet formats.

Fetches real data, saves it into a temporary cache (no blob upload), then prints the
stored dtypes/size and verifies candles reload with the same values.

Run from the repo root:
    python scripts/check_parquet_format.py [SYMBOL] [DAYS]     e.g. NIFTY 5
Needs Fyers credentials in local.settings.json (// comment lines are allowed).
"""
import glob
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:  # use the OS certificate store when a corporate proxy re-signs HTTPS
    import truststore

    truststore.inject_into_ssl()
except ImportError:
    pass


def load_local_settings() -> None:
    text = (ROOT / "local.settings.json").read_text(encoding="utf-8")
    text = re.sub(r"^\s*//.*$", "", text, flags=re.M)
    for key, value in json.loads(text).get("Values", {}).items():
        os.environ.setdefault(key, str(value))


load_local_settings()

import pandas as pd  # noqa: E402

from brokers.broker_data_manager import FyersDataManager, HistoryNormalizer, InstrumentResolver  # noqa: E402
from storage.market_data_cache import OptionChainCacheManager  # noqa: E402
from storage.parquet_cache_manager import ParquetCacheManager  # noqa: E402
from utils.blob_utils import BlobUtils  # noqa: E402


def show_files(cache_dir: str) -> None:
    for path in glob.glob(cache_dir + "/**/*.parquet", recursive=True):
        if "registry" in path:
            continue
        df = pd.read_parquet(path)
        print(f"\n{os.path.relpath(path, cache_dir)}  {os.path.getsize(path)} bytes  shape={df.shape}")
        print(df.dtypes.to_string())


def check_candles(manager: FyersDataManager, name: str, days: int) -> None:
    instrument = InstrumentResolver.resolve(name)
    end = datetime.now()
    start = end - timedelta(days=days)
    response = manager.get_historical_data(
        instrument, "1", "EQUITY", start.strftime("%Y-%m-%d"), end.strftime("%Y-%m-%d")
    )
    candles = HistoryNormalizer.to_candles("fyers", response)
    print(f"candles fetched: {len(candles)}")

    cache_dir = tempfile.mkdtemp()
    cache = ParquetCacheManager(cache_dir)
    cache._blob_sync = mock.MagicMock()
    print("saved:", cache.clean_and_save_candles(instrument.symbol, candles, "1", start, end))
    show_files(cache_dir)

    loaded = cache.load_candles(instrument.symbol, start, end, "1")
    original = {c["timestamp"]: c for c in candles}
    bad = [
        c for c in loaded
        if c["timestamp"] not in original
        or any(abs(c[k] - original[c["timestamp"]][k]) > 0.006 for k in ("open", "high", "low", "close"))
        or c["volume"] != original[c["timestamp"]]["volume"]
    ]
    print(f"reloaded: {len(loaded)}  mismatches: {len(bad)}")


def check_option_chain(manager: FyersDataManager, name: str) -> None:
    instrument = InstrumentResolver.resolve(name)
    response = manager.get_option_chain(instrument, strikecount=10)
    cache_dir = tempfile.mkdtemp()
    cache = OptionChainCacheManager(cache_dir)
    cache._blob_sync = mock.MagicMock()
    rows = cache.save_fyers_response(instrument.symbol, response, fetched_at=datetime.now(), batch_second=0)
    print(f"option chain rows saved: {rows}")
    show_files(cache_dir)


if __name__ == "__main__":
    symbol = sys.argv[1] if len(sys.argv) > 1 else "NIFTY"
    span = int(sys.argv[2]) if len(sys.argv) > 2 else 5
    fyers = FyersDataManager()
    with mock.patch.object(BlobUtils, "is_running_locally", staticmethod(lambda: True)):
        check_candles(fyers, symbol, span)
        check_option_chain(fyers, symbol)
