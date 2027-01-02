import logging
import time
from concurrent.futures import Executor
from dataclasses import dataclass, field
from datetime import date
from typing import Callable, Sequence

from history_option_data.models.config import HistoryOptionDataConfig
from history_option_data.clients.rate_limited_client import RateLimitedFyersClient
from history_option_data.clients.interfaces import ActiveContractSource, FyersOptionDataApi, UnderlyingCandleSource
from history_option_data.steps.download_steps import (
    ContractCandlesStep, ContractListStep, DownloadStep, ExpiryDatesStep, PlanCallback, ProgressCallback,
    UnderlyingCandlesStep,
)
from history_option_data.storage.store import OptionDataStore
from history_option_data.steps.contract_candles_step import ReferenceCallback, RetryCallback, SaveCheckCallback

log = logging.getLogger(__name__)


@dataclass
class OptionChainDataResult:
    """Per stage, the symbols it failed for (an empty list means the stage succeeded for every symbol)."""

    failed: dict[str, list[str]] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not any(self.failed.values())

    def summary(self) -> dict[str, str]:
        return {step: "ok" if not symbols else f"FAILED {symbols}" for step, symbols in self.failed.items()}


class HistoryOptionDataFetcher:
    """Downloads the option-chain data of the last `config.years` years, stage by stage:

    underlying candles -> expiry dates -> contract list of each expiry -> last N days of candles per contract

    Every stage skips what is already saved, so repeating or resuming a run only fetches what is missing.
    Environment specific parts are injected: the Fyers client, the underlying-candle source (optional) and a
    resolver that turns the names in the config into Fyers symbols.
    """

    def __init__(
        self,
        api: FyersOptionDataApi,
        underlying_candles: UnderlyingCandleSource | None = None,
        symbol_resolver: Callable[[str], str] = lambda symbol: symbol,
        sleep: Callable[[float], None] = time.sleep,
        today: Callable[[], date] = date.today,
        on_step: Callable[[str], None] = lambda _: None,
        active_contracts: ActiveContractSource | None = None,
        on_expiry_progress: ProgressCallback = lambda *_: None,
        on_expiry_plan: PlanCallback = lambda *_: None,
        contract_executor: Executor | None = None,
        check: Callable[[], None] = lambda: None,
        on_retry: RetryCallback = lambda *_: None,
        reference: ReferenceCallback = lambda *_: None,
        on_save_check: SaveCheckCallback = lambda *_: None,
    ):
        self._api = api
        self._underlying = underlying_candles
        self._resolve = symbol_resolver
        self._sleep = sleep
        self._today = today
        self._on_step = on_step
        self._active_contracts = active_contracts
        self._on_expiry_progress = on_expiry_progress
        self._on_expiry_plan = on_expiry_plan
        self._contract_executor = contract_executor
        self._check = check
        self._on_retry = on_retry
        self._reference = reference
        self._on_save_check = on_save_check

    def get_option_chain_data(self, config: HistoryOptionDataConfig, *,
                              retry_targets: dict[str, set[str]] | None = None) -> OptionChainDataResult:
        store = OptionDataStore(config.output_dir)
        api = RateLimitedFyersClient(self._api, config, self._sleep)
        today = self._today()
        expiry_dates = ExpiryDatesStep(api, store, config, today, self._active_contracts)
        steps: list[tuple[DownloadStep, Sequence[str]]] = []
        if retry_targets is None and config.fetch_underlying and self._underlying is not None:
            steps.append((UnderlyingCandlesStep(self._underlying, config), config.symbols))
        fyers_symbols = [self._resolve(symbol) for symbol in config.symbols]
        if retry_targets is None:
            steps += [
                (expiry_dates, fyers_symbols),
                (ContractListStep(api, store, expiry_dates), fyers_symbols),
            ]
        candles = ContractCandlesStep(api, store, config, today, self._on_expiry_progress, self._on_expiry_plan,
                                      self._contract_executor, self._check, self._on_retry, self._reference,
                                      self._on_step, self._on_save_check, retry_targets)

        result = OptionChainDataResult()
        for number, (step, symbols) in enumerate(steps, 1):
            self._on_step(step.name)
            log.info("##### step %d/%d: %s #####", number, len(steps) + 1, step.name)
            result.failed[step.name] = step.run(symbols)
            if step is expiry_dates:
                for symbol in symbols:
                    if symbol not in result.failed[step.name]:
                        expiries = expiry_dates.plan_expiries(symbol)
                        self._on_expiry_plan(symbol, [{"expiry": e, "state": "pending"} for e in expiries])
        self._on_step(candles.name)
        self._run_in_batches(candles, fyers_symbols, result)
        log.info("Option-chain data: %s", result.summary())
        return result

    @staticmethod
    def _run_in_batches(candles: ContractCandlesStep, symbols: Sequence[str], result: OptionChainDataResult) -> None:
        """Runs the candle step batch after batch until nothing is pending; a failed batch stops the loop (a rerun retries it)."""
        batch = 0
        while True:
            batch += 1
            log.info("##### step: %s (batch %d) #####", candles.name, batch)
            result.failed[candles.name] = candles.run(symbols)
            if result.failed[candles.name] or not candles.has_pending(symbols):
                return