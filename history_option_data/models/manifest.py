from datetime import datetime
from pathlib import Path

from history_option_data.storage.layout import MANIFEST_NAME, candle_file_name, read_json, write_json

OK, NO_DATA = "ok", "no_data"
DATA_VERSION = 2  # 2: candles carry implied_volatility and the greeks


class ExpiryManifest:
    """Which contracts of one expiry are done. A contract is 'ok' (parquet saved) or 'no_data' (Fyers has none).

    Contracts that failed are not recorded, so the next run asks for them again. Results from other requested
    ranges are retained separately. An 'ok' contract whose
    parquet file is gone counts as not done, and 'no_data' counts as not done when `retry_no_data` is set.
    A manifest written for an older DATA_VERSION keeps only its 'no_data' entries, so the 'ok' contracts are
    downloaded again in the current format.
    """

    def __init__(self, folder: Path, symbol: str, expiry: str, range_from: str, range_to: str, retry_no_data: bool = False):
        self.folder = Path(folder)
        self.path = self.folder / MANIFEST_NAME
        self._retry_no_data = retry_no_data
        saved = read_json(self.path) or {}
        history = dict(saved.get("range_history", {}))
        if saved.get("range_from") and saved.get("range_to"):
            key = f"{saved['range_from']}:{saved['range_to']}"
            history[key] = {"data_version": saved.get("data_version"), "contracts": saved.get("contracts", {})}
        current = history.pop(f"{range_from}:{range_to}", {})
        contracts = current.get("contracts", {})
        if current.get("data_version") != DATA_VERSION:
            contracts = {name: entry for name, entry in contracts.items() if entry["status"] == NO_DATA}
        self.data = {
            "symbol": symbol, "expiry": expiry, "range_from": range_from, "range_to": range_to,
            "data_version": DATA_VERSION, "contracts": contracts, "range_history": history,
            "greek_retries": saved.get("greek_retries", {}),
            "data_retries": saved.get("data_retries", {}),
        }

    @property
    def contracts(self) -> dict:
        return self.data["contracts"]

    def is_done(self, contract: str) -> bool:
        entry = self.contracts.get(contract)
        if entry is None:
            return False
        if entry["status"] == OK:
            return (self.folder / candle_file_name(contract)).exists()
        return not self._retry_no_data

    def record(self, contract: str, status: str, rows: int = 0, first: str | None = None, last: str | None = None) -> None:
        self.contracts[contract] = {"status": status, "rows": rows, "first": first, "last": last}

    def greek_retry_fingerprint(self, contract: str, start: str, end: str) -> str | None:
        return self.data["greek_retries"].get(f"{start}:{end}", {}).get(contract, {}).get("fingerprint")

    def record_greek_retry(self, contract: str, start: str, end: str, fingerprint: str | None) -> None:
        self._record_retry("greek_retries", contract, start, end, fingerprint)

    def data_retry_fingerprint(self, contract: str, start: str, end: str) -> str | None:
        return self.data["data_retries"].get(f"{start}:{end}", {}).get(contract, {}).get("fingerprint")

    def record_data_retry(self, contract: str, start: str, end: str, fingerprint: str | None) -> None:
        self._record_retry("data_retries", contract, start, end, fingerprint)

    def _record_retry(self, section: str, contract: str, start: str, end: str, fingerprint: str | None) -> None:
        key = f"{start}:{end}"
        retries = self.data[section]
        if fingerprint is None:
            if key in retries:
                retries[key].pop(contract, None)
                if not retries[key]:
                    del retries[key]
        else:
            retries.setdefault(key, {})[contract] = {
                "fingerprint": fingerprint, "checked_at": datetime.now().isoformat(timespec="seconds"),
            }

    def is_complete(self, listed: list[str]) -> bool:
        return all(self.is_done(contract) for contract in listed)

    def save(self) -> None:
        counts = {status: sum(1 for c in self.contracts.values() if c["status"] == status) for status in (OK, NO_DATA)}
        self.data.update(counts=counts, updated_at=datetime.now().isoformat(timespec="seconds"))
        write_json(self.path, self.data, indent=1)
