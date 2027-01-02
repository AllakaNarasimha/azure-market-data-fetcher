import logging
from concurrent.futures import FIRST_COMPLETED, Executor, ThreadPoolExecutor, wait
from contextlib import closing, nullcontext
from datetime import date, datetime, timedelta
from typing import Callable, Sequence
from zoneinfo import ZoneInfo

import pandas as pd

from history_option_data.clients.interfaces import FyersOptionDataApi
from history_option_data.models.config import HistoryOptionDataConfig
from history_option_data.models.manifest import NO_DATA, OK, ExpiryManifest
from history_option_data.steps.date_ranges import EXPIRY_LOOKAHEAD_DAYS, contract_history_range
from history_option_data.steps.expiry_scope import ExpiryScope
from history_option_data.steps.step_base import PerSymbolStep
from history_option_data.storage.layout import candle_file_name
from history_option_data.storage.store import DATA_COLUMNS, GREEK_COLUMNS, MISSING_CANDLE, OptionDataStore, fingerprint_greek_gaps
from utils.date_windows import split_date_range

log = logging.getLogger(__name__)
OPTION_SUFFIXES = ("CE", "PE")
GREEK_BITS = sum(1 << DATA_COLUMNS.index(column) for column in GREEK_COLUMNS)
INDIA_TIME = ZoneInfo("Asia/Kolkata")

ProgressCallback = Callable[[str, str, int, int, int], None]  # symbol, expiry, processed, total, failed
PlanCallback = Callable[[str, list[dict]], None]  # symbol, one entry per expiry
RetryCallback = Callable[[str, list[dict]], None]
ReferenceCallback = Callable[[str, str, str], pd.DatetimeIndex | None]
SaveCheckCallback = Callable[[str, str, str, str, str], None]


class ContractCandlesStep(PerSymbolStep):
    """Download 1-minute candles for each listed contract, including the selected trading dates.

    By default, the manifest decides which contracts remain. An optional retry scan checks saved candle gaps.
    """

    name = "contract candles"

    def __init__(
        self, api: FyersOptionDataApi, store: OptionDataStore, config: HistoryOptionDataConfig, today: date | None = None,
        on_progress: ProgressCallback = lambda *_: None,
        on_plan: PlanCallback = lambda *_: None,
        executor: Executor | None = None,
        check: Callable[[], None] = lambda: None,
        on_retry: RetryCallback = lambda *_: None,
        reference: ReferenceCallback = lambda *_: None,
        on_phase: Callable[[str], None] = lambda _: None,
        on_save_check: SaveCheckCallback = lambda *_: None,
        retry_targets: dict[str, set[str]] | None = None,
    ):
        self._api, self._store, self._config = api, store, config
        self._today = today or date.today()
        self._scope = ExpiryScope(config, self._today)
        self._on_progress = on_progress
        self._on_plan = on_plan
        self._executor = executor
        self._check = check
        self._on_retry = on_retry
        self._reference = reference
        self._on_phase = on_phase
        self._on_save_check = on_save_check
        self._retry_targets = retry_targets
        self._planned: set[str] = set()
        self._attempted: set[tuple[str, str]] = set()  # so a batch loop never revisits an expiry (e.g. when no_data is retried)
        self._greek_retries: dict[tuple[str, str], set[str]] = {}
        self._pending_contracts: dict[tuple[str, str], set[str]] = {}
        self._retry_details: dict[tuple[str, str], list[dict]] = {}
        self._reference_cache: dict[tuple[str, str, str], pd.DatetimeIndex | None] = {}

    def _run_symbol(self, symbol: str) -> None:
        checking = self._config.retry_missing_greeks and symbol not in self._planned
        if checking:
            self._on_phase("Checking missing candle data and Greeks")
        expiries = self._pending_expiries(symbol)
        if checking:
            self._on_phase(self.name)
        failed = sum(self._download_expiry(symbol, expiry) for expiry in expiries[:self._config.expiry_batch_size])
        if failed:
            raise RuntimeError(f"{failed} contract(s) failed and will be retried next run")

    def _expiries_in_scope(self, symbol: str) -> list[str]:
        expiries = self._store.expiries_with_contracts(symbol)
        if self._retry_targets is not None:
            missing = set(self._retry_targets) - set(expiries)
            if missing:
                raise RuntimeError(f"Contract lists missing for retry expiries: {', '.join(sorted(missing))}")
            return sorted(self._retry_targets)
        discovery = self._store.load_expiry_dates(symbol)
        if not expiries:
            if discovery is None:
                raise RuntimeError("no contract lists saved, the contracts step has to run first")
            known = set(discovery.get("options", [])) | set(discovery.get("futures", []))
            active = set(discovery.get("active_options", [])) | set(discovery.get("active_futures", []))
            if self._scope.contract_list_expiries(known, active):
                raise RuntimeError("no contract lists saved, the contracts step has to run first")
            return []
        discovery = discovery or {}
        active = set(discovery.get("active_options", [])) | set(discovery.get("active_futures", []))
        return self._scope.candle_expiries(expiries, active)

    def _pending_expiries(self, symbol: str) -> list[str]:
        """Selected expiries whose contracts are not all recorded yet, oldest first."""
        pending, plan = [], []
        for expiry in self._expiries_in_scope(symbol):
            start, end = self._history_range(expiry)
            names = self._contract_names(symbol, expiry)
            manifest = self._manifest(symbol, expiry, start, end)
            contracts = self._select_contracts(symbol, expiry, names, manifest, start, end)
            processed = len(names) - len(contracts)
            complete = processed == len(names)
            plan.append({"expiry": expiry, "state": "already_processed" if complete else "pending",
                         "processed": processed, "total": len(names), "failed": 0})
            if (symbol, expiry) not in self._attempted and not complete:
                pending.append(expiry)
        if symbol not in self._planned:
            self._on_plan(symbol, plan)
            for expiry in self._expiries_in_scope(symbol):
                self._on_retry(symbol, self._retry_details[(symbol, expiry)])
            self._planned.add(symbol)
        return pending

    def has_pending(self, symbols: Sequence[str]) -> bool:
        return any(self._pending_expiries(symbol) for symbol in symbols)

    def _manifest(self, symbol: str, expiry: str, start: str, end: str) -> ExpiryManifest:
        return self._store.expiry_manifest(
            symbol, expiry, start, end, self._config.retry_no_data or self._config.force_retry_missing_greeks)

    def _contract_names(self, symbol: str, expiry: str) -> list[str]:
        names = self._store.load_contract_names(symbol, expiry)
        if self._retry_targets is None:
            return names
        targets = self._retry_targets[expiry]
        missing = targets - set(names)
        if missing:
            raise RuntimeError(f"Retry contracts missing from {expiry}: {', '.join(sorted(missing))}")
        return [name for name in names if name in targets]

    def _retry_window(self, expiry: str, start: str, end: str) -> tuple[str, str]:
        if self._config.trading_range is None:
            return start, end
        first, last = self._config.trading_range
        eligible_from = (date.fromisoformat(expiry) - timedelta(days=EXPIRY_LOOKAHEAD_DAYS)).isoformat()
        return max(first, eligible_from), min(last, expiry)

    def _record_retry(self, manifest: ExpiryManifest, expiry: str, contract: str, start: str, end: str,
                       unchanged, greek_unchanged) -> None:
        first, last = self._retry_window(expiry, start, end)
        manifest.record_data_retry(contract, first, last, unchanged)
        manifest.record_greek_retry(contract, first, last, greek_unchanged)

    def _expected(self, symbol: str, expiry: str, first: str, last: str) -> pd.DatetimeIndex | None:
        last = min(last, expiry)
        if last < first:
            return pd.DatetimeIndex([])
        key = (symbol, first, last)
        if key not in self._reference_cache:
            self._reference_cache[key] = self._reference(symbol, first, last)
        return self._reference_cache[key]

    def _select_contracts(
        self, symbol: str, expiry: str, names: list[str], manifest: ExpiryManifest, start: str, end: str,
    ) -> set[str]:
        key = (symbol, expiry)
        if key in self._pending_contracts:
            return self._pending_contracts[key]
        first, last = self._retry_window(expiry, start, end)
        expected = self._expected(symbol, expiry, first, last) if self._config.retry_missing_greeks else None
        pending, retries, details = set(), set(), []
        for name in names:
            self._check()
            entry = manifest.contracts.get(name)
            if self._retry_targets is None and entry and entry["status"] == NO_DATA and manifest.is_done(name):
                details.append({"expiry": expiry, "contract": name, "reason": "Broker previously returned no data",
                                "fields": "", "suspected": 0, "examples": "", "reference": "not checked",
                                "state": "skipped", "skipped_at": datetime.now(INDIA_TIME).isoformat(timespec="seconds")})
                continue
            file_exists = (self._store.history_folder(symbol, expiry) / candle_file_name(name)).exists()
            gaps, has_rows = {}, False
            if file_exists and self._config.retry_missing_greeks:
                gaps, has_rows = self._store.data_gap_info(
                    symbol, expiry, name, first, last, expected, include_greeks=name.endswith(OPTION_SUFFIXES))
            no_rows = file_exists and self._config.retry_missing_greeks and not has_rows
            fingerprint = fingerprint_greek_gaps(gaps)
            unchanged = fingerprint and manifest.data_retry_fingerprint(name, first, last) == fingerprint
            if gaps and not self._config.force_retry_missing_greeks and not unchanged and name.endswith(OPTION_SUFFIXES):
                greek = self._store.greek_gap_fingerprint(symbol, expiry, name, first, last)
                if all(mask & ~GREEK_BITS == 0 for mask in gaps.values()):
                    unchanged = greek and manifest.greek_retry_fingerprint(name, first, last) == greek
            done = manifest.is_done(name)
            if self._retry_targets is not None:
                selected = True
            elif self._config.retry_missing_greeks:
                needs_retry = bool((gaps and (self._config.force_retry_missing_greeks or not unchanged)) or
                                   (no_rows and self._config.force_retry_missing_greeks))
                selected = not done or needs_retry
            else:
                selected = not done
            if selected:
                pending.add(name)
            if selected and done and entry and entry["status"] == OK and file_exists and (
                    gaps or no_rows or self._retry_targets is not None):
                retries.add(name)
            mask = 0
            for value in gaps.values():
                mask |= value
            fields = [column for index, column in enumerate(DATA_COLUMNS) if mask & (1 << index)]
            missing_times = sorted(moment for moment, value in gaps.items() if value & MISSING_CANDLE)
            reason = ("No saved file" if not file_exists else
                "Unfinished download for requested range" if not done else
                "Missing values or suspected candles" if gaps else
                "No saved candles in selected range" if no_rows else
                "Previously processed; data not checked" if not selected and not self._config.retry_missing_greeks else
                "Timestamp coverage unknown" if not selected and has_rows and expected is None else
                "Data available; skipped" if not selected else
                "No saved candles in selected range")
            detail = {"expiry": expiry, "contract": name, "reason": reason, "fields": ", ".join(fields),
                      "suspected": len(missing_times), "examples": ", ".join(
                          moment.isoformat() for moment in missing_times[:3]),
                      "reference": "not checked" if not self._config.retry_missing_greeks else
                      "unavailable" if expected is None else "saved underlying (may be incomplete)",
                      "state": "pending" if selected else "unchanged" if gaps else
                      "not checked" if self._config.retry_missing_greeks and expected is None else "skipped"}
            if not selected:
                detail["skipped_at"] = datetime.now(INDIA_TIME).isoformat(timespec="seconds")
            details.append(detail)
        self._greek_retries[key] = retries
        self._pending_contracts[key] = pending
        self._retry_details[key] = details
        return pending

    def _download_expiry(self, symbol: str, expiry: str) -> int:
        """Download pending contracts of one expiry and return the number that failed."""
        names = self._contract_names(symbol, expiry)
        start, end = self._history_range(expiry)
        self._attempted.add((symbol, expiry))
        manifest = self._manifest(symbol, expiry, start, end)
        selected = self._select_contracts(symbol, expiry, names, manifest, start, end)
        retries = self._greek_retries[(symbol, expiry)]
        details = {item["contract"]: item for item in self._retry_details[(symbol, expiry)]}
        pending = [name for name in names if name in selected]
        if not pending:
            return 0
        failed = 0
        processed = len(names) - len(pending)
        self._on_progress(symbol, expiry, processed, len(names), failed)
        executor = nullcontext(self._executor) if self._executor else ThreadPoolExecutor(max_workers=self._config.parallel_calls)
        with executor as pool:
            try:
                with closing(self._fetch_in_parallel(pool, symbol, expiry, pending, start, end)) as results:
                    for contract, outcome, unchanged, greek_unchanged in results:
                        if outcome is None:
                            failed += 1
                            if contract in retries:
                                self._record_retry(manifest, expiry, contract, start, end, unchanged, greek_unchanged)
                                manifest.save()
                        elif outcome == NO_DATA:
                            if contract in retries:
                                log.warning("%s: retry returned no candles; existing data is retained", contract)
                                self._record_retry(manifest, expiry, contract, start, end, unchanged, greek_unchanged)
                            else:
                                manifest.record(contract, NO_DATA)
                            manifest.save()
                        else:
                            manifest.record(contract, OK, *outcome)
                            if contract in retries:
                                self._record_retry(manifest, expiry, contract, start, end, unchanged, greek_unchanged)
                            manifest.save()
                        self._on_retry(symbol, [{**details[contract], "state":
                                                "failed" if outcome is None else "no data" if outcome == NO_DATA else
                                                "unchanged" if unchanged else "retried"}])
                        processed += 1
                        self._on_progress(symbol, expiry, processed, len(names), failed)
            finally:
                manifest.save()  # progress survives an interrupted run
        log.info("%s %s: %d of %d contracts recorded", symbol, expiry, len(manifest.contracts), len(names))
        return failed

    def _fetch_in_parallel(self, pool, symbol: str, expiry: str, contracts: list[str], start: str, end: str):
        """Yields (contract, outcome) as calls finish, with only a few calls queued ahead so an interrupt stops quickly."""
        queued: set = set()
        remaining = iter(contracts)
        limit = self._config.parallel_calls if self._executor else self._config.parallel_calls * 2
        try:
            while True:
                while len(queued) < limit:
                    contract = next(remaining, None)
                    if contract is None:
                        break
                    queued.add(pool.submit(self._download_with_greek_comparison, symbol, expiry, contract, start, end))
                if not queued:
                    return
                done, queued = wait(queued, timeout=0.25, return_when=FIRST_COMPLETED)
                if not done:
                    self._check()
                for future in done:
                    yield future.result()
        finally:
            for future in queued:
                future.cancel()
            wait([future for future in queued if not future.cancelled()])

    def _download_with_greek_comparison(self, symbol: str, expiry: str, contract: str, start: str, end: str):
        retry = contract in self._greek_retries.get((symbol, expiry), set())
        first, last = self._retry_window(expiry, start, end)
        expected = self._expected(symbol, expiry, first, last) if retry else None
        before = self._store.data_gap_masks(symbol, expiry, contract, first, last, expected,
                                            include_greeks=contract.endswith(OPTION_SUFFIXES)) if retry else {}
        option = contract.endswith(OPTION_SUFFIXES)
        greek_before = self._store.greek_gap_masks(symbol, expiry, contract, first, last) if retry and option else {}
        active = expiry >= self._today.isoformat()
        retry_active = active and self._config.retry_missing_greeks and bool(greek_before)
        history_first = active and retry and option and (
            not self._config.retry_missing_greeks or not before or any(mask & ~GREEK_BITS for mask in before.values()))
        if history_first:
            contract, outcome, response = self._download_and_check(symbol, expiry, contract, start, end)
            if outcome is None:
                return contract, None, None, None
            retry_active = self._config.retry_missing_greeks and bool(
                self._store.greek_gap_masks(symbol, expiry, contract, first, last))
        if not history_first or retry_active:
            contract, outcome, response = self._download_and_check(
                symbol, expiry, contract, start, end, retry_active=retry_active)
        unchanged = greek_unchanged = None
        if before and outcome == NO_DATA:
            unchanged = fingerprint_greek_gaps(before)
            greek_unchanged = fingerprint_greek_gaps(greek_before)
        if before and outcome is not None and outcome != NO_DATA:
            assert response is not None
            timestamp_index = response["columns"].index("timestamp")
            returned_times = pd.to_datetime([row[timestamp_index] for row in response["candles"]], unit="s", utc=True)
            returned_times = set(returned_times.tz_convert("Asia/Kolkata").tz_localize(None))
            if {moment for moment, mask in before.items() if mask & ~MISSING_CANDLE} <= returned_times:
                after = self._store.data_gap_masks(symbol, expiry, contract, first, last, expected,
                                                   include_greeks=contract.endswith(OPTION_SUFFIXES))
                if all(after.get(moment, 0) & mask == mask for moment, mask in before.items()):
                    unchanged = fingerprint_greek_gaps(after)
            if greek_before.keys() <= returned_times:
                greek_after = self._store.greek_gap_masks(symbol, expiry, contract, first, last)
                if all(greek_after.get(moment, 0) & mask == mask for moment, mask in greek_before.items()):
                    greek_unchanged = fingerprint_greek_gaps(greek_after)
        return contract, outcome, unchanged, greek_unchanged

    def _download_and_check(self, symbol: str, expiry: str, contract: str, start: str, end: str,
                            *, retry_active: bool = False):
        try:
            contract, outcome, response = self._download_contract(
                symbol, expiry, contract, start, end, retry_active=retry_active,
            )
            active_history = expiry >= self._today.isoformat() and not retry_active
            if outcome is not None and outcome != NO_DATA and response is not None and not active_history:
                self._check_saved(symbol, expiry, contract, response)
            elif outcome is None:
                self._on_save_check(symbol, expiry, contract, "not checked", "download did not complete")
        except Exception as error:
            self._on_save_check(symbol, expiry, contract, "failed", type(error).__name__)
            raise
        return contract, outcome, response

    def _check_saved(self, symbol: str, expiry: str, contract: str, response: dict) -> None:
        saved = self._store.verify_saved_candles(symbol, expiry, contract, response)
        greek_status = "Greeks not applicable"
        if contract.endswith(OPTION_SUFFIXES):
            present = saved.reindex(columns=sorted(GREEK_COLUMNS)).notna()
            if present.all().all():
                greek_status = "Greeks available (contract download)"
            elif present.any().any():
                greek_status = "Greeks partially available (contract download)"
            else:
                greek_status = "Greeks not available (contract download)"
        self._on_save_check(symbol, expiry, contract, "saved", greek_status)

    def _download_contract(
        self, symbol: str, expiry: str, contract: str, start: str, end: str, *, retry_active: bool = False,
    ):
        """Fetch and save one contract, returning its outcome and successful expired-contract response.

        It touches no shared state except its own file, so several can run at once; the caller records the outcome.
        """
        if expiry >= self._today.isoformat() and not retry_active:
            return self._download_active_contract(symbol, expiry, contract, start, end)
        request = {"symbol": contract, "resolution": "1", "date_format": "1", "include_oi": 1}
        if contract.endswith(OPTION_SUFFIXES):
            request["include_greeks"] = 1  # Fyers rejects the flag for futures
        combined = None
        for first, last in split_date_range(start, end, 100):
            response = self._api.fno_historical_data({**request, "range_from": first, "range_to": last})
            status = response.get("s")
            if status == "ok" and response.get("candles"):
                if combined is None:
                    combined = {"columns": response["columns"], "candles": list(response["candles"])}
                else:
                    if response["columns"] != combined["columns"]:
                        raise ValueError(f"Inconsistent F&O candle columns for {contract}")
                    combined["candles"].extend(response["candles"])
            elif status in ("no_data", "ok"):
                if retry_active:
                    log.error("%s: active Greek retry returned no candles; existing data is retained", contract)
                    return contract, None, None
            else:
                log.error("%s: %s", contract, response)
                return contract, None, None
        if combined is None:
            return contract, NO_DATA, None
        return contract, self._store.save_candles(symbol, expiry, contract, combined, merge=True), combined

    def _history_range(self, expiry: str) -> tuple[str, str]:
        if expiry >= self._today.isoformat():
            if self._config.trading_range is None:
                raise ValueError("Active contract history requires selected trading dates")
            return self._config.trading_range
        start, end = contract_history_range(expiry, self._config.contract_history_days)
        if self._config.trading_range is not None:
            start = min(start, self._config.trading_range[0])
        return start, end

    def _download_active_contract(self, symbol: str, expiry: str, contract: str, start: str, end: str):
        outcome = NO_DATA
        combined = None
        for first, last in split_date_range(start, end, 100):
            response = self._api.history({
                "symbol": contract, "resolution": "1", "date_format": "1", "range_from": first, "range_to": last,
                "cont_flag": 0, "oi_flag": 1,
            })
            if response.get("s") not in ("ok", "no_data"):
                log.error("%s: active history failed: %s", contract, response)
                return contract, None, None
            if not response.get("candles"):
                continue
            columns = ["timestamp", "open", "high", "low", "close", "volume", "open_interest"]
            rows = response["candles"]
            if any(len(row) != len(columns) for row in rows):
                raise ValueError(f"Unexpected active-history candle columns for {contract}")
            if contract.endswith(OPTION_SUFFIXES):
                columns += ["implied_volatility", "delta", "gamma", "theta", "vega"]
                rows = [list(row) + [None] * 5 for row in rows]
            if combined is None:
                combined = {"columns": columns, "candles": list(rows)}
            else:
                combined["candles"].extend(rows)
            chunk = {"columns": columns, "candles": rows}
            outcome = self._store.save_candles(symbol, expiry, contract, chunk, merge=True)
            self._check_saved(symbol, expiry, contract, chunk)
        if contract.endswith(OPTION_SUFFIXES):
            log.info("%s: active history has no historical Greeks", contract)
        return contract, outcome, combined
