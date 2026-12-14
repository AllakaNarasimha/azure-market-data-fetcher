"""Where option-chain data lives on disk.

    <output_dir>/expiry-dates/<symbol>.json                                 expiry dates and the range they cover
    <output_dir>/all contracts/<partition>/contracts.json                   contract list of one expiry
    <output_dir>/history/<partition>/<contract>.parquet                     last-N-days candles of one contract
    <output_dir>/history/<partition>/_manifest.json                         per-contract outcome of that expiry

    <partition> = symbol=<SYMBOL>/year=YYYY/month=M/expiry=YYYY-MM-DD

Folder names say which expiries exist, a contracts.json says its list was fetched, and a manifest says which
contracts are done, so a run decides what to fetch without opening data files or calling the broker.
"""
import json
from pathlib import Path
from urllib.parse import quote

MANIFEST_NAME = "_manifest.json"
CONTRACTS_FILE = "contracts.json"


def symbol_folder(root, symbol: str) -> Path:
    return Path(root) / f"symbol={quote(symbol, safe='')}"


def expiry_folder(root, symbol: str, expiry: str) -> Path:
    year, month, _ = expiry.split("-")
    return symbol_folder(root, symbol) / f"year={year}" / f"month={int(month)}" / f"expiry={expiry}"


def saved_expiries(root, symbol: str, file_name: str) -> list[str]:
    """Expiry dates that have `file_name` saved, oldest first, taken from the folder names only."""
    found = (path.parent.name.removeprefix("expiry=") for path in symbol_folder(root, symbol).glob(f"year=*/month=*/expiry=*/{file_name}"))
    return sorted(found)


def candle_file_name(contract: str) -> str:
    return f"{contract.replace(':', '_')}.parquet"


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def write_json(path: Path, value, indent: int = 2) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=indent), encoding="utf-8")
