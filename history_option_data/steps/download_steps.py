import logging
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import date, timedelta
from typing import Callable, Protocol, Sequence

import pandas as pd

from history_option_data.models.config import HistoryOptionDataConfig
from history_option_data.steps.date_ranges import contract_history_range, expiry_window, missing_expiry_ranges, trading_expiry_window
from history_option_data.clients.interfaces import ActiveContractSource, FyersOptionDataApi, RangeUnderlyingCandleSource, UnderlyingCandleSource
from history_option_data.models.manifest import NO_DATA, OK, ExpiryManifest
from history_option_data.storage.store import OptionDataStore, fingerprint_greek_gaps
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

    def __init__(self, source: UnderlyingCandleSource, config: HistoryOptionDataConfig):
        self._source, self._config = source, config

    def run(self, symbols: Sequence[str]) -> list[str]:
        if self._config.trading_from is not None and self._config.trading_to is not None:
            if not isinstance(self._source, RangeUnderlyingCandleSource):
                raise TypeError("The underlying candle source does not support trading-date ranges")
            return list(self._source.sync_range(symbols, self._config.trading_from, self._config.trading_to))
        return list(self._source.sync(symbols, self._config.years))


class ExpiryDatesStep(PerSymbolStep):
    """Expiry dates for the window, in separate windows of at most `expiry_dates_window_days`; only ranges not saved yet are requested."""

    name = "expiry dates"

    def __init__(
        self, api: FyersOptionDataApi, store: OptionDataStore, config: HistoryOptionDataConfig, today: date,
        active_contracts: ActiveContractSource | None = None,
    ):
        self._api, self._store, self._config = api, store, config
        self._today, self._active_source = today, active_contracts
        self._active: dict[str, dict[str, dict[str, list[str]]]] = {}
        self._start, self._end = expiry_window(config.years, today)
        if config.trading_from is not None and config.trading_to is not None:
            last = date.fromisoformat(config.trading_to)
            if last >= today:
                raise ValueError("trading_to must be before today")
            self._start, self._end = trading_expiry_window(config.trading_from, config.trading_to)

    def _run_symbol(self, symbol: str) -> None:
        saved = self._store.load_expiry_dates(symbol)
        historical_end = min(self._end, (self._today - timedelta(days=1)).isoformat())
        active_metadata = {}
        if self._end >= self._today.isoformat():
            if self._active_source is None:
                raise ValueError("Active contract source is not configured for upcoming expiries")
            active_start = max(self._start, self._today.isoformat())
            active = self._active_source(symbol, active_start, self._end)
            self._active[symbol] = {expiry: contracts for expiry, contracts in active.items()
                                    if active_start <= expiry <= self._end}
            active_metadata = {
                "active_from": active_start, "active_to": self._end, "active_fetched_on": self._today.isoformat(),
                "active_options": sorted(expiry for expiry, contracts in self._active[symbol].items() if contracts.get("options")),
                "active_futures": sorted(expiry for expiry, contracts in self._active[symbol].items() if contracts.get("futures")),
            }
        ranges = missing_expiry_ranges(saved, self._start, historical_end)
        if not ranges and not active_metadata:
            return
        merged = {kind: set(saved.get(kind, [])) if saved else set() for kind in ("futures", "options")}
        for range_start, range_end in ranges:
            for kind, dates in self._fetch(symbol, range_start, range_end).items():
                merged.setdefault(kind, set()).update(dates)
        self._store.save_expiry_dates(symbol, {
            "symbol": symbol,
            "from": min(self._start, saved["from"]) if saved else self._start,
            "to": max(historical_end, saved["to"]) if saved else historical_end,
            **{kind: sorted(dates) for kind, dates in merged.items()},
            **active_metadata,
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
        if self._config.trading_from is not None and self._config.trading_to is not None:
            every = {expiry for expiry in every if expiry < self._today.isoformat()} | set(self._active.get(symbol, {}))
            return sorted(day for day in every if self._start <= day <= self._end)
        return sorted(day for day in every if day >= self._start)

    def active_contracts(self, symbol: str, expiry: str) -> dict[str, list[str]] | None:
        return self._active.get(symbol, {}).get(expiry)


class ContractListStep(PerSymbolStep):
    """The contract list of each expiry in the window, one call per expiry; saved expiries are skipped."""

    name = "expiry contracts"

    def __init__(self, api: FyersOptionDataApi, store: OptionDataStore, expiries: ExpiryDatesStep):
        self._api, self._store, self._expiries = api, store, expiries

    def _run_symbol(self, symbol: str) -> None:
        for expiry in self._expiries.expiries_in_window(symbol):
            active = self._expiries.active_contracts(symbol, expiry)
            if active is not None:
                self._store.save_contracts(symbol, expiry, {**active, "history_source": "history"})
                continue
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

    def __init__(
        self, api: FyersOptionDataApi, store: OptionDataStore, config: HistoryOptionDataConfig, today: date | None = None,
        on_progress: Callable[[str, str, int, int, int], None] = lambda *_: None,
        on_plan: Callable[[str, list[dict]], None] = lambda *_: None,
    ):
        self._api, self._store, self._config = api, store, config
        self._today = today or date.today()
        self._on_progress = on_progress
        self._on_plan = on_plan
        self._planned: set[str] = set()
        self._attempted: set[tuple[str, str]] = set()  # so a batch loop never revisits an expiry (e.g. when no_data is retried)
        self._greek_retries: dict[tuple[str, str], set[str]] = {}

    def _run_symbol(self, symbol: str) -> None:
        expiries = self._pending_expiries(symbol)
        failed = sum(self._download_expiry(symbol, expiry) for expiry in expiries[:self._config.expiry_batch_size])
        if failed:
            raise RuntimeError(f"{failed} contract(s) failed and will be retried next run")

    def _expiries_in_scope(self, symbol: str) -> list[str]:
        expiries = self._store.expiries_with_contracts(symbol)
        if not expiries:
            raise RuntimeError("no contract lists saved, the contracts step has to run first")
        if self._config.trading_from is not None and self._config.trading_to is not None:
            first, last = trading_expiry_window(self._config.trading_from, self._config.trading_to)
            discovery = self._store.load_expiry_dates(symbol) or {}
            active = set(discovery.get("active_options", [])) | set(discovery.get("active_futures", []))
            expiries = [e for e in expiries if first <= e <= last and (e < self._today.isoformat() or e in active)]
        else:
            expiries = [e for e in expiries if e < self._today.isoformat()]
        expiries = [e for e in expiries if self._config.from_month is None or e[:7] >= self._config.from_month]
        expiries = [e for e in expiries if self._config.to_month is None or e[:7] <= self._config.to_month]
        return expiries[-self._config.latest_expiries:] if self._config.latest_expiries else expiries

    def _pending_expiries(self, symbol: str) -> list[str]:
        """Selected expiries whose contracts are not all recorded yet, oldest first."""
        pending, plan = [], []
        for expiry in self._expiries_in_scope(symbol):
            start, end = self._history_range(expiry)
            names = self._store.load_contract_names(symbol, expiry)
            manifest = self._store.expiry_manifest(symbol, expiry, start, end, self._config.retry_no_data)
            retries = self._missing_greek_retries(symbol, expiry, names, manifest, start, end)
            processed = sum(manifest.is_done(name) and name not in retries for name in names)
            complete = processed == len(names)
            plan.append({"expiry": expiry, "state": "already_processed" if complete else "pending",
                         "processed": processed, "total": len(names), "failed": 0})
            if (symbol, expiry) not in self._attempted and not complete:
                pending.append(expiry)
        if symbol not in self._planned:
            self._on_plan(symbol, plan)
            self._planned.add(symbol)
        return pending

    def has_pending(self, symbols: Sequence[str]) -> bool:
        return any(self._pending_expiries(symbol) for symbol in symbols)

    def _missing_greek_retries(
        self, symbol: str, expiry: str, names: list[str], manifest: ExpiryManifest, start: str, end: str,
    ) -> set[str]:
        if not self._config.retry_missing_greeks or expiry >= self._today.isoformat():
            return set()
        key = (symbol, expiry)
        if key not in self._greek_retries:
            first = self._config.trading_from or start
            last = self._config.trading_to or end
            fingerprints = {}
            for name in names:
                if not name.endswith(OPTION_SUFFIXES) or not manifest.is_done(name):
                    continue
                fingerprint = self._store.greek_gap_fingerprint(symbol, expiry, name, first, last)
                if fingerprint is not None and (self._config.force_retry_missing_greeks or
                                                 manifest.greek_retry_fingerprint(name, first, last) != fingerprint):
                    fingerprints[name] = fingerprint
            self._greek_retries[key] = set(fingerprints)
        return self._greek_retries[key]

    def _download_expiry(self, symbol: str, expiry: str) -> int:
        """Download pending contracts of one expiry and return the number that failed."""
        names = self._store.load_contract_names(symbol, expiry)
        start, end = self._history_range(expiry)
        self._attempted.add((symbol, expiry))
        manifest = self._store.expiry_manifest(symbol, expiry, start, end, self._config.retry_no_data)
        retries = self._missing_greek_retries(symbol, expiry, names, manifest, start, end)
        pending = [name for name in names if not manifest.is_done(name) or name in retries]
        if not pending:
            return 0
        failed = 0
        processed = len(names) - len(pending)
        self._on_progress(symbol, expiry, processed, len(names), failed)
        with ThreadPoolExecutor(max_workers=self._config.parallel_calls) as pool:
            try:
                for contract, outcome, unchanged in self._fetch_in_parallel(pool, symbol, expiry, pending, start, end):
                    if outcome is None:
                        failed += 1
                    elif outcome == NO_DATA:
                        if contract in retries:
                            log.warning("%s: Greek retry returned no candles; existing data is retained", contract)
                        else:
                            manifest.record(contract, NO_DATA)
                        manifest.save()
                    else:
                        manifest.record(contract, OK, *outcome)
                        if contract in retries:
                            first = self._config.trading_from or start
                            last = self._config.trading_to or end
                            manifest.record_greek_retry(contract, first, last, unchanged)
                        manifest.save()
                    processed += 1
                    self._on_progress(symbol, expiry, processed, len(names), failed)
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
                queued.add(pool.submit(self._download_with_greek_comparison, symbol, expiry, contract, start, end))
            if not queued:
                return
            done, queued = wait(queued, return_when=FIRST_COMPLETED)
            for future in done:
                yield future.result()

    def _download_with_greek_comparison(self, symbol: str, expiry: str, contract: str, start: str, end: str):
        retry = contract in self._greek_retries.get((symbol, expiry), set())
        first, last = self._config.trading_from or start, self._config.trading_to or end
        before = self._store.greek_gap_masks(symbol, expiry, contract, first, last) if retry else {}
        contract, outcome, response = self._download_contract(symbol, expiry, contract, start, end)
        unchanged = None
        if before and outcome is not None and outcome != NO_DATA:
            assert response is not None
            timestamp_index = response["columns"].index("timestamp")
            returned_times = pd.to_datetime([row[timestamp_index] for row in response["candles"]], unit="s", utc=True)
            returned_times = set(returned_times.tz_convert("Asia/Kolkata").tz_localize(None))
            if before.keys() <= returned_times:
                after = self._store.greek_gap_masks(symbol, expiry, contract, first, last)
                if all(after.get(moment, 0) & mask == mask for moment, mask in before.items()):
                    unchanged = fingerprint_greek_gaps(after)
        return contract, outcome, unchanged

    def _download_contract(self, symbol: str, expiry: str, contract: str, start: str, end: str):
        """Fetch and save one contract, returning its outcome and successful expired-contract response.

        It touches no shared state except its own file, so several can run at once; the caller records the outcome.
        """
        if expiry >= self._today.isoformat():
            name, outcome = self._download_active_contract(symbol, expiry, contract, start, end)
            return name, outcome, None
        request = {"symbol": contract, "resolution": "1", "date_format": "1", "range_from": start, "range_to": end, "include_oi": 1}
        if contract.endswith(OPTION_SUFFIXES):
            request["include_greeks"] = 1  # Fyers rejects the flag for futures
        response = self._api.fno_historical_data(request)
        status = response.get("s")
        if status == "ok" and response.get("candles"):
            return contract, self._store.save_candles(symbol, expiry, contract, response, merge=True), response
        if status in ("no_data", "ok"):  # an ok reply without candles holds no data either
            return contract, NO_DATA, None
        log.error("%s: %s", contract, response)
        return contract, None, None

    def _history_range(self, expiry: str) -> tuple[str, str]:
        if expiry >= self._today.isoformat():
            if self._config.trading_from is None or self._config.trading_to is None:
                raise ValueError("Active contract history requires selected trading dates")
            return self._config.trading_from, self._config.trading_to
        return contract_history_range(expiry, self._config.contract_history_days)

    def _download_active_contract(self, symbol: str, expiry: str, contract: str, start: str, end: str):
        outcome = NO_DATA
        for first, last in split_date_range(start, end, 100):
            response = self._api.history({
                "symbol": contract, "resolution": "1", "date_format": "1", "range_from": first, "range_to": last,
                "cont_flag": 0, "oi_flag": 1,
            })
            if response.get("s") not in ("ok", "no_data"):
                log.error("%s: active history failed: %s", contract, response)
                return contract, None
            if not response.get("candles"):
                continue
            columns = ["timestamp", "open", "high", "low", "close", "volume", "open_interest"]
            rows = response["candles"]
            if any(len(row) != len(columns) for row in rows):
                raise ValueError(f"Unexpected active-history candle columns for {contract}")
            if contract.endswith(OPTION_SUFFIXES):
                columns += ["implied_volatility", "delta", "gamma", "theta", "vega"]
                rows = [list(row) + [None] * 5 for row in rows]
            outcome = self._store.save_candles(symbol, expiry, contract, {"columns": columns, "candles": rows}, merge=True)
        if contract.endswith(OPTION_SUFFIXES):
            log.info("%s: active history has no historical Greeks", contract)
        return contract, outcome
