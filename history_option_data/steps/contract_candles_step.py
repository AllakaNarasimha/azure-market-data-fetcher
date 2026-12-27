import logging
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from datetime import date
from typing import Callable, Sequence

import pandas as pd

from history_option_data.clients.interfaces import FyersOptionDataApi
from history_option_data.models.config import HistoryOptionDataConfig
from history_option_data.models.manifest import NO_DATA, OK, ExpiryManifest
from history_option_data.steps.date_ranges import contract_history_range
from history_option_data.steps.expiry_scope import ExpiryScope
from history_option_data.steps.step_base import PerSymbolStep
from history_option_data.storage.store import OptionDataStore, fingerprint_greek_gaps
from utils.date_windows import split_date_range

log = logging.getLogger(__name__)
OPTION_SUFFIXES = ("CE", "PE")

ProgressCallback = Callable[[str, str, int, int, int], None]  # symbol, expiry, processed, total, failed
PlanCallback = Callable[[str, list[dict]], None]  # symbol, one entry per expiry


class ContractCandlesStep(PerSymbolStep):
    """The last `contract_history_days` days of 1-minute candles (with open interest) for each listed contract.

    A finished expiry is skipped from its manifest alone, an interrupted one resumes at the first contract not in
    the manifest, and contracts that failed are retried next run.
    """

    name = "contract candles"

    def __init__(
        self, api: FyersOptionDataApi, store: OptionDataStore, config: HistoryOptionDataConfig, today: date | None = None,
        on_progress: ProgressCallback = lambda *_: None,
        on_plan: PlanCallback = lambda *_: None,
    ):
        self._api, self._store, self._config = api, store, config
        self._today = today or date.today()
        self._scope = ExpiryScope(config, self._today)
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
        discovery = self._store.load_expiry_dates(symbol) or {}
        active = set(discovery.get("active_options", [])) | set(discovery.get("active_futures", []))
        return self._scope.candle_expiries(expiries, active)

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
            first, last = self._config.trading_range or (start, end)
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
                            first, last = self._config.trading_range or (start, end)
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
        first, last = self._config.trading_range or (start, end)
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
            if self._config.trading_range is None:
                raise ValueError("Active contract history requires selected trading dates")
            return self._config.trading_range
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
