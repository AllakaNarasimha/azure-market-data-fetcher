import logging
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import date
from typing import Protocol, Sequence

from history_option_data.models.config import HistoryOptionDataConfig
from history_option_data.steps.date_ranges import contract_history_range, expiry_window, missing_expiry_ranges
from history_option_data.clients.interfaces import FyersOptionDataApi, UnderlyingCandleSource
from history_option_data.models.manifest import NO_DATA, OK
from history_option_data.storage.store import OptionDataStore
from utils.date_windows import split_date_range

log = logging.getLogger(__name__)
OPTION_SUFFIXES = ("CE", "PE")


class DownloadStep(Protocol):
    """One stage of the download. `run` returns the symbols it failed for."""

    name: str

    def run(self, symbols: Sequence[str]) -> list[str]: ...


class PerSymbolStep:
    """Base for stages that work one symbol at a time; a failure of one symbol does not stop the others."""

    name = ""

    def run(self, symbols: Sequence[str]) -> list[str]:
        failed = []
        for symbol in symbols:
            try:
                self._run_symbol(symbol)
            except Exception as exc:
                log.error("%s: %s", symbol, exc)
                failed.append(symbol)
        return failed

    def _run_symbol(self, symbol: str) -> None:
        raise NotImplementedError


class UnderlyingCandlesStep:
    name = "underlying candles"

    def __init__(self, source: UnderlyingCandleSource, years: float):
        self._source, self._years = source, years

    def run(self, symbols: Sequence[str]) -> list[str]:
        return list(self._source.sync(symbols, self._years))


class ExpiryDatesStep(PerSymbolStep):
    """Expiry dates for the window, in separate windows of at most `expiry_dates_window_days`; only ranges not saved yet are requested."""

    name = "expiry dates"

    def __init__(self, api: FyersOptionDataApi, store: OptionDataStore, config: HistoryOptionDataConfig, today: date):
        self._api, self._store, self._config = api, store, config
        self._start, self._end = expiry_window(config.years, today)

    def _run_symbol(self, symbol: str) -> None:
        saved = self._store.load_expiry_dates(symbol)
        ranges = missing_expiry_ranges(saved, self._start, self._end)
        if not ranges:
            return
        merged = {kind: set(saved.get(kind, [])) if saved else set() for kind in ("futures", "options")}
        for range_start, range_end in ranges:
            for kind, dates in self._fetch(symbol, range_start, range_end).items():
                merged.setdefault(kind, set()).update(dates)
        self._store.save_expiry_dates(symbol, {
            "symbol": symbol,
            "from": min(self._start, saved["from"]) if saved else self._start,
            "to": max(self._end, saved["to"]) if saved else self._end,
            **{kind: sorted(dates) for kind, dates in merged.items()},
        })
        log.info("%s: expiry dates saved (%d window range(s) requested)", symbol, len(ranges))

    def _fetch(self, symbol: str, start: str, end: str) -> dict:
        merged: dict[str, set] = {}
        for window_start, window_end in split_date_range(start, end, self._config.expiry_dates_window_days):
            response = self._api.expiry_dates({"symbol": symbol, "range_from": window_start, "range_to": window_end, "date_format": "1"})
            if response.get("s") != "ok":
                raise RuntimeError(f"Expiry fetch failed for {symbol} {window_start}..{window_end}: {response}")
            for kind, dates in response["data"]["expiry_dates"].items():
                merged.setdefault(kind, set()).update(dates)
        return merged

    def expiries_in_window(self, symbol: str) -> list[str]:
        saved = self._store.load_expiry_dates(symbol) or {}
        every = set(saved.get("options", [])) | set(saved.get("futures", []))
        return sorted(day for day in every if day >= self._start)


class ContractListStep(PerSymbolStep):
    """The contract list of each expiry in the window, one call per expiry; saved expiries are skipped."""

    name = "expiry contracts"

    def __init__(self, api: FyersOptionDataApi, store: OptionDataStore, expiries: ExpiryDatesStep):
        self._api, self._store, self._expiries = api, store, expiries

    def _run_symbol(self, symbol: str) -> None:
        for expiry in self._expiries.expiries_in_window(symbol):
            if self._store.has_final_contract_list(symbol, expiry):
                continue
            response = self._api.history_underlying_symbols({"symbol": symbol, "expiry_date": expiry})
            if response.get("s") != "ok":
                raise RuntimeError(f"Contract fetch failed for {symbol} {expiry}: {response}")
            self._store.save_contracts(symbol, expiry, response["data"]["contracts"])


class ContractCandlesStep(PerSymbolStep):
    """The last `contract_history_days` days of 1-minute candles (with open interest) for each listed contract.

    A finished expiry is skipped from its manifest alone, an interrupted one resumes at the first contract not in
    the manifest, and contracts that failed are retried next run.
    """

    name = "contract candles"

    def __init__(self, api: FyersOptionDataApi, store: OptionDataStore, config: HistoryOptionDataConfig):
        self._api, self._store, self._config = api, store, config
        self._attempted: set[tuple[str, str]] = set()  # so a batch loop never revisits an expiry (e.g. when no_data is retried)

    def _run_symbol(self, symbol: str) -> None:
        expiries = self._pending_expiries(symbol)
        failed = sum(self._download_expiry(symbol, expiry) for expiry in expiries[:self._config.expiry_batch_size])
        if failed:
            raise RuntimeError(f"{failed} contract(s) failed and will be retried next run")

    def _expiries_in_scope(self, symbol: str) -> list[str]:
        expiries = self._store.expiries_with_contracts(symbol)
        if not expiries:
            raise RuntimeError("no contract lists saved, the contracts step has to run first")
        expiries = [e for e in expiries if self._config.from_month is None or e[:7] >= self._config.from_month]
        expiries = [e for e in expiries if self._config.to_month is None or e[:7] <= self._config.to_month]
        return expiries[-self._config.latest_expiries:] if self._config.latest_expiries else expiries

    def _pending_expiries(self, symbol: str) -> list[str]:
        """Selected expiries whose contracts are not all recorded yet, oldest first."""
        pending = []
        for expiry in self._expiries_in_scope(symbol):
            if (symbol, expiry) in self._attempted:
                continue
            start, end = contract_history_range(expiry, self._config.contract_history_days)
            names = self._store.load_contract_names(symbol, expiry)
            if not self._store.expiry_manifest(symbol, expiry, start, end, self._config.retry_no_data).is_complete(names):
                pending.append(expiry)
        return pending

    def has_pending(self, symbols: Sequence[str]) -> bool:
        return any(self._pending_expiries(symbol) for symbol in symbols)

    def _download_expiry(self, symbol: str, expiry: str) -> int:
        """Downloads the contracts of one expiry that are not in its manifest; returns how many failed."""
        names = self._store.load_contract_names(symbol, expiry)
        start, end = contract_history_range(expiry, self._config.contract_history_days)
        self._attempted.add((symbol, expiry))
        manifest = self._store.expiry_manifest(symbol, expiry, start, end, self._config.retry_no_data)
        if manifest.is_complete(names):
            return 0
        failed = 0
        with ThreadPoolExecutor(max_workers=self._config.parallel_calls) as pool:
            try:
                for contract, outcome in self._fetch_in_parallel(pool, symbol, expiry, [n for n in names if not manifest.is_done(n)], start, end):
                    if outcome is None:
                        failed += 1
                    elif outcome == NO_DATA:
                        manifest.record(contract, NO_DATA)
                    else:
                        manifest.record(contract, OK, *outcome)
            finally:
                pool.shutdown(wait=True, cancel_futures=True)
                manifest.save()  # progress survives an interrupted run
        log.info("%s %s: %d of %d contracts recorded", symbol, expiry, len(manifest.contracts), len(names))
        return failed

    def _fetch_in_parallel(self, pool, symbol: str, expiry: str, contracts: list[str], start: str, end: str):
        """Yields (contract, outcome) as calls finish, with only a few calls queued ahead so an interrupt stops quickly."""
        queued: set = set()
        remaining = iter(contracts)
        limit = self._config.parallel_calls * 2
        while True:
            while len(queued) < limit:
                contract = next(remaining, None)
                if contract is None:
                    break
                queued.add(pool.submit(self._download_contract, symbol, expiry, contract, start, end))
            if not queued:
                return
            done, queued = wait(queued, return_when=FIRST_COMPLETED)
            for future in done:
                yield future.result()

    def _download_contract(self, symbol: str, expiry: str, contract: str, start: str, end: str):
        """Fetches and saves one contract. Returns (contract, stats of the saved file | NO_DATA | None when it failed).

        It touches no shared state except its own file, so several can run at once; the caller records the outcome.
        """
        request = {"symbol": contract, "resolution": "1", "date_format": "1", "range_from": start, "range_to": end, "include_oi": 1}
        if contract.endswith(OPTION_SUFFIXES):
            request["include_greeks"] = 1  # Fyers rejects the flag for futures
        response = self._api.fno_historical_data(request)
        status = response.get("s")
        if status == "ok" and response.get("candles"):
            return contract, self._store.save_candles(symbol, expiry, contract, response)
        if status in ("no_data", "ok"):  # an ok reply without candles holds no data either
            return contract, NO_DATA
        log.error("%s: %s", contract, response)
        return contract, None
