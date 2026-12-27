from history_option_data.clients.interfaces import FyersOptionDataApi
from history_option_data.steps.expiry_dates_step import ExpiryDatesStep
from history_option_data.steps.step_base import PerSymbolStep
from history_option_data.storage.store import OptionDataStore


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
