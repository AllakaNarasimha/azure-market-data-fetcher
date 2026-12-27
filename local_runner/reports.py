"""Reports on what is already downloaded. Built from saved files only, no broker calls."""
import json
import logging
from pathlib import Path
from typing import Iterable

import pandas as pd

from history_option_data.storage import catalog
from history_option_data.storage.store import OptionDataStore

GREEK_COUNTS = ["options", "with_greeks", "without_greeks", "no_data", "not_downloaded"]


class DownloadReports:
    """Reports on the saved candle and option-chain files, with the output locations given once."""

    def __init__(self, store: OptionDataStore, data_dir: Path, history_dir: Path, catalog_file: Path, greeks_file: Path):
        self._store, self._data_dir, self._history_dir = store, data_dir, history_dir
        self._catalog_file, self._greeks_file = catalog_file, greeks_file

    def log_catalog(self, symbols: Iterable[str]) -> None:
        """Print what is already downloaded per symbol and write it to the catalog file."""
        report = {}
        for symbol in symbols:
            candles = catalog.candle_coverage(self._history_dir, symbol)
            dates = catalog.expiry_dates_coverage(self._store, symbol)
            contracts = catalog.contract_coverage(self._store, symbol)
            report[symbol] = {"candles": candles, "expiry_dates": dates, "contracts": contracts}
            logging.info("=== %s ===", symbol)
            logging.info(
                "  candles        : %s .. %s, %d days, %d months, %d rows",
                candles["first"], candles["last"], candles["days"], candles["months"], candles["rows"],
            )
            logging.info("  expiry dates   : %s .. %s, %d options, %d futures", dates["from"], dates["to"], dates["options"], dates["futures"])
            logging.info(
                "  contract data  : %d expiries listed, history complete %d / partial %d / missing %d; contracts ok %d, no data %d, of %d",
                contracts["expiries_listed"], contracts["history_complete"], contracts["history_partial"], contracts["history_missing"],
                contracts["contracts_ok"], contracts["contracts_no_data"], contracts["contracts_total"],
            )
        self._catalog_file.write_text(json.dumps(report, indent=1), encoding="utf-8")
        logging.info("Catalog written to %s", self._catalog_file)

    def build_greeks_report(
        self, symbols: Iterable[str], from_month: str | None = None, to_month: str | None = None,
    ) -> pd.DataFrame:
        """One row per expiry with the `action` a download would take.

        A month is downloaded when it has contracts without greeks or not downloaded yet and lies inside
        [from_month, to_month]; otherwise it is skipped.
        """
        rows = []
        for symbol in symbols:
            rows.extend(catalog.greeks_coverage(self._store, symbol))
        report = pd.DataFrame(rows)
        if report.empty:
            return report
        in_period = (report["month"] >= (from_month or "")) & (report["month"] <= (to_month or "9999-99"))
        todo = (report["without_greeks"] + report["not_downloaded"]) > 0
        report["action"] = "skip: outside period"
        report.loc[in_period & todo, "action"] = "download"
        report.loc[in_period & ~todo, "action"] = "skip: complete"
        active = in_period & (report["history_source"] == "history")
        report.loc[active, "action"] = "active History: historical Greeks unavailable"
        report.loc[active & (report["not_downloaded"] > 0), "action"] = "download active History: historical Greeks unavailable"
        return report

    def log_greeks_report(self, symbols: Iterable[str], from_month: str | None = None, to_month: str | None = None) -> None:
        """Print, per expiry month, what a download would do and write the per-expiry detail to the greeks file."""
        report = self.build_greeks_report(symbols, from_month, to_month)
        if report.empty:
            logging.warning("No contract lists saved under %s", self._data_dir)
            return
        report.to_csv(self._greeks_file, index=False)
        months = report.groupby(["symbol", "month", "action"], as_index=False)[GREEK_COUNTS].sum()
        for symbol, frame in months.groupby("symbol"):
            logging.info("=== %s: greeks by expiry month (contracts) ===", symbol)
            for row in frame.itertuples():
                logging.info(
                    "  %s  with %5d  without %5d  not downloaded %5d  no data %5d  -> %s",
                    row.month, row.with_greeks, row.without_greeks, row.not_downloaded, row.no_data, row.action,
                )
        logging.info("Greeks report written to %s", self._greeks_file)
