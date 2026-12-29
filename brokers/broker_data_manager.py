from __future__ import annotations

import functools
import io
import logging
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

import pandas as pd
import requests

from brokers.broker_authenticate import BrokerAuth
from utils.blob_utils import BlobSync, BlobUtils
from utils.date_windows import split_date_range
from utils.env_config import EnvConfig
from utils.file_utils import replace_file

logger = logging.getLogger(__name__)


class FyersApiError(RuntimeError):
    """Fyers answered an API call with an error payload instead of data."""

    def __init__(self, what: str, code, message: str):
        super().__init__(f"Fyers {what} failed: code={code} message={message!r}")
        self.code = code
        self.message = message


def _fyers_error(response) -> Optional[tuple]:
    """Return (code, message) when a Fyers reply is an error, else None.

    Fyers reports failures as a normal reply such as {"s": "error", "code": 429, "message": "..."}
    rather than raising, so callers that only read response["data"] silently see "no data".
    """
    if not isinstance(response, dict):
        return None
    status = response.get("s")
    code = response.get("code")
    if status == "error" or (status is None and code not in (None, 200)):
        return code, str(response.get("message") or "")
    return None


def fyers_error_text(response) -> str:
    """Return 'code=... message=...' for a Fyers error reply, else an empty string."""
    error = _fyers_error(response)
    if error is None:
        return ""
    code, message = error
    return f"code={code} message={message!r}"


def _log_fyers_reply(what: str, target: str, response) -> None:
    error = _fyers_error(response)
    if error is None:
        logger.info("Fyers %s ok for %s", what, target)
        return
    code, message = error
    logger.warning("Fyers %s failed for %s: code=%s message=%r", what, target, code, message)


def _log_broker_call(broker: str):
    def decorator(fn):
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            try:
                result = fn(self, *args, **kwargs)
            except Exception:
                logger.exception("[%s] %s failed", broker, fn.__name__)
                raise
            if isinstance(result, dict) and str(result.get("status", "")).lower() == "failure":
                logger.warning("[%s] %s returned failure: %s", broker, fn.__name__, result.get("remarks"))
            return result

        return wrapper

    return decorator


def _is_rate_limited(code, message: str) -> bool:
    text = message.lower()
    return code == 429 or "limit" in text or "too many" in text


class MasterFileCache:
    """Downloads reference/master files once per day and reuses them.

    Locally these are cached under local_data/; in Azure Functions (read-only
    filesystem when deployed) they are cached in Blob Storage instead, using
    the same is_local pattern as TokenCache.
    """

    CONTAINER = BlobUtils.BROKER_DATA_BLOB

    def __init__(self, local_dir: Path):
        self.is_local = BlobUtils.is_running_locally()
        self.local_dir = local_dir
        self._blob_sync = BlobSync()

    def get(self, filename: str, download_url: str) -> bytes:
        # Store master files under a date-specific subfolder so each day has
        # its own copy (DDMMYYYY). This makes it simple to ensure a once-a-day
        # download and avoids checking mtimes.
        today_folder = datetime.now().strftime("%d%m%Y")
        if self.is_local:
            dated_dir = self.local_dir / today_folder
            dated_dir.mkdir(parents=True, exist_ok=True)
            path = dated_dir / filename
            if path.exists():
                logger.info("[MasterFileCache] Local hit: %s", path)
                return path.read_bytes()

            logger.info("[MasterFileCache] Local miss: downloading %s from %s", filename, download_url)
            resp = requests.get(download_url, timeout=30)
            resp.raise_for_status()
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(dir=dated_dir, suffix=".tmp", delete=False) as handle:
                    temporary = Path(handle.name)
                    handle.write(resp.content)
                replace_file(temporary, path)
            finally:
                if temporary is not None:
                    temporary.unlink(missing_ok=True)
            logger.info("[MasterFileCache] Saved %s (%d bytes) to %s", filename, len(resp.content), path)
            return resp.content

        if not self._blob_sync.get_container(self.CONTAINER):
            logger.warning("MARKET_STORAGE_CONNECTION not set; fetching %s without caching", filename)
            resp = requests.get(download_url, timeout=30)
            resp.raise_for_status()
            return resp.content

        # For blob storage, use a dated blob path so each day's file is stored
        # under a DDMMYYYY prefix. This mirrors the local-folder behavior.
        blob_path = f"{today_folder}/{filename}"
        try:
            cached = self._blob_sync.read_if_exists(self.CONTAINER, blob_path)
            if cached is not None:
                logger.info("[MasterFileCache] Blob hit: %s/%s", self.CONTAINER, blob_path)
                return cached

            logger.info("[MasterFileCache] Blob miss: downloading %s from %s", filename, download_url)
            resp = requests.get(download_url, timeout=30)
            resp.raise_for_status()
            # Recreates the broker-master container if it is missing, then uploads the day's file.
            self._blob_sync.upload_content_with_fallback(self.CONTAINER, blob_path, resp.content)
            logger.info("[MasterFileCache] Uploaded %s (%d bytes) to %s/%s", filename, len(resp.content), self.CONTAINER, blob_path)
            return resp.content
        except Exception:
            logger.exception("[MasterFileCache] Blob cache failed for %s; using direct download", filename)
            # As a last resort, fetch directly from the URL
            resp = requests.get(download_url, timeout=30)
            resp.raise_for_status()
            return resp.content

    @classmethod
    def cleanup_old_dated_folders(cls) -> None:
        """Delete every dated (DDMMYYYY) folder in the broker-master container except today's.

        Each MasterFileCache.get() call writes under a fresh today_folder, so
        once that folder exists the prior days' folders are stale and can be
        removed to stop the container growing without bound.
        """
        if BlobUtils.is_running_locally():
            return
        container_client = BlobUtils.get_container_client(cls.CONTAINER)
        if not container_client:
            return

        today_folder = datetime.now().strftime("%d%m%Y")
        try:
            folders = {blob.name.split("/", 1)[0] for blob in container_client.list_blobs() if "/" in blob.name}
            for folder in folders - {today_folder}:
                blob_names = [blob.name for blob in container_client.list_blobs(name_starts_with=f"{folder}/")]
                for blob_name in blob_names:
                    container_client.delete_blob(blob_name)
                logger.info("[MasterFileCache] Deleted old dated folder '%s' (%d blobs) from '%s'", folder, len(blob_names), cls.CONTAINER)
        except Exception:
            logger.exception("[MasterFileCache] Failed to clean up old dated folders in '%s'", cls.CONTAINER)


class DhanSecurityMaster:
    """Resolves Dhan's numeric security_id from the public Dhan scrip master CSV.

    Dhan has no deterministic symbol -> security_id formula, so the daily CSV
    must be downloaded and looked up; Fyers symbols, by contrast, follow a
    fixed 'EXCHANGE:SYMBOL-EQ' convention and need no such lookup.
    """

    BASE_URL = "https://images.dhan.co/api-data/api-scrip-master.csv"
    LOCAL_DIR = Path(__file__).parent / "local_data" / "dhan_master"
    ALLOWED_FILTER_COLUMNS = {
        "SEM_EXM_EXCH_ID",
        "SEM_INSTRUMENT_NAME",
        "SEM_TRADING_SYMBOL",
        "SM_SYMBOL_NAME",
        "SEM_STRIKE_PRICE",
        "SEM_OPTION_TYPE",
        "SEM_EXPIRY_DATE",
    }

    # Class-level (not per-instance): InstrumentResolver creates a fresh
    # DhanSecurityMaster() per symbol, so this must be shared to avoid
    # re-downloading/re-parsing the multi-MB master CSV for every symbol.
    _cache: dict[str, pd.DataFrame] = {}

    def _load(self, date: str) -> pd.DataFrame:
        if date not in self._cache:
            logger.info("[DhanSecurityMaster] Loading master_%s.csv", date)
            try:
                content = MasterFileCache(self.LOCAL_DIR).get(f"master_{date}.csv", self.BASE_URL)
                # Avoid DtypeWarning on large mixed-type CSVs by disabling low_memory
                self._cache[date] = pd.read_csv(io.BytesIO(content), low_memory=False)
            except Exception:
                logger.exception("[DhanSecurityMaster] Failed to load master_%s.csv", date)
                raise
            logger.info("[DhanSecurityMaster] Loaded master_%s.csv: %d rows", date, len(self._cache[date]))
        return self._cache[date]

    def get_security_id(
        self, trading_symbol: str, exchange: str = "NSE", instrument_name: str = "EQUITY"
    ) -> Optional[int]:
        df = self._load(time.strftime("%Y-%m-%d"))
        filters = {
            "SEM_EXM_EXCH_ID": exchange,
            "SEM_INSTRUMENT_NAME": instrument_name,
            "SEM_TRADING_SYMBOL": trading_symbol,
        }
        matched = df
        for col, val in filters.items():
            if col not in self.ALLOWED_FILTER_COLUMNS:
                raise ValueError(f"Invalid filter column: {col}")
            matched = matched[matched[col].astype(str).str.upper() == str(val).upper()]
        if matched.empty:
            return None
        return int(matched.iloc[0]["SEM_SMST_SECURITY_ID"])

    def get_option_security_id(
        self,
        underlying: str,
        strike: float,
        option_type: str,
        exchange: str = "NSE",
        instrument_name: str = "OPTIDX",
        expiry_date: Optional[str] = None,
    ) -> Optional[int]:
        df = self._load(time.strftime("%Y-%m-%d"))
        matched = df[
            (df["SEM_EXM_EXCH_ID"].astype(str).str.upper() == exchange.upper())
            & (df["SEM_INSTRUMENT_NAME"].astype(str).str.upper() == instrument_name.upper())
            & (df["SM_SYMBOL_NAME"].astype(str).str.upper() == underlying.upper())
            & (df["SEM_STRIKE_PRICE"].astype(float) == float(strike))
            & (df["SEM_OPTION_TYPE"].astype(str).str.upper() == option_type.upper())
        ]
        if expiry_date:
            matched = matched[matched["SEM_EXPIRY_DATE"].astype(str).str.startswith(expiry_date)]
        if matched.empty:
            return None
        return int(matched.iloc[0]["SEM_SMST_SECURITY_ID"])


class FyersSymbolMaster:
    """Validates Fyers tickers and resolves option symbols from Fyers' public CSVs.

    Fyers REST calls take the ticker string directly (no numeric id), but the
    ticker still needs checking against the daily master file: equity tickers
    can be delisted/renamed, and option tickers embed strike/expiry so they
    can't be built from the underlying name alone.
    """

    CM_URL = "https://public.fyers.in/sym_details/NSE_CM.csv"
    FO_URL = "https://public.fyers.in/sym_details/NSE_FO.csv"
    LOCAL_DIR = Path(__file__).parent / "local_data" / "fyers_master"
    COL_SYMBOL = 9
    COL_UNDERLYING = 13
    COL_STRIKE = 15
    COL_OPTION_TYPE = 16
    COL_EXPIRY = 8
    COL_LOT_SIZE = 3

    # Class-level (not per-instance): InstrumentResolver creates a fresh
    # FyersSymbolMaster() per symbol, so this must be shared to avoid
    # re-downloading/re-parsing the multi-MB master CSV for every symbol.
    _cache: dict[str, pd.DataFrame] = {}

    def _load(self, url: str, name: str, date: str) -> pd.DataFrame:
        key = f"{name}_{date}"
        if key not in self._cache:
            logger.info("[FyersSymbolMaster] Loading %s from %s", key, url)
            try:
                content = MasterFileCache(self.LOCAL_DIR).get(f"{key}.csv", url)
                # Avoid DtypeWarning on large mixed-type CSVs by disabling low_memory
                self._cache[key] = pd.read_csv(io.BytesIO(content), header=None, low_memory=False)
            except Exception:
                logger.exception("[FyersSymbolMaster] Failed to load %s", key)
                raise
            logger.info("[FyersSymbolMaster] Loaded %s: %d rows", key, len(self._cache[key]))
        return self._cache[key]

    def validate_equity_symbol(self, symbol: str) -> bool:
        df = self._load(self.CM_URL, "nse_cm", time.strftime("%Y-%m-%d"))
        return bool((df[self.COL_SYMBOL].astype(str).str.upper() == symbol.upper()).any())

    def get_option_symbol(
        self, underlying: str, strike: float, option_type: str, expiry_date: Optional[str] = None
    ) -> Optional[str]:
        df = self._load(self.FO_URL, "nse_fo", time.strftime("%Y-%m-%d"))
        matched = df[
            (df[self.COL_UNDERLYING].astype(str).str.upper() == underlying.upper())
            & (df[self.COL_STRIKE].astype(float) == float(strike))
            & (df[self.COL_OPTION_TYPE].astype(str).str.upper() == option_type.upper())
        ]
        if expiry_date:
            matched = matched[matched[self.COL_EXPIRY].astype(str) == expiry_date]
        if matched.empty:
            return None
        return str(matched.iloc[0][self.COL_SYMBOL])

    def get_lot_size(self, underlying: str) -> Optional[int]:
        """Current F&O lot size of `underlying` (e.g. NIFTY), or None when it has no F&O contracts."""
        df = self._load(self.FO_URL, "nse_fo", time.strftime("%Y-%m-%d"))
        matched = df[df[self.COL_UNDERLYING].astype(str).str.upper() == underlying.upper()]
        return None if matched.empty else int(matched.iloc[0][self.COL_LOT_SIZE])

    def get_contracts(self, underlying: str, start: str, end: str) -> dict[str, dict[str, list[str]]]:
        """Return the current master's exact contract tickers grouped by expiry."""
        df = self._load(self.FO_URL, "nse_fo", time.strftime("%Y-%m-%d"))
        matched = df[df[self.COL_UNDERLYING].astype(str).str.upper() == underlying.upper()].copy()
        raw_expiries = matched[self.COL_EXPIRY].astype(str)
        epochs = pd.to_numeric(raw_expiries, errors="coerce")
        expiries = pd.to_datetime(raw_expiries.where(epochs.isna()), format="%Y-%m-%d", errors="coerce")
        epoch_dates = pd.to_datetime(epochs, unit="s", errors="coerce", utc=True).dt.tz_convert("Asia/Kolkata").dt.tz_localize(None)
        matched["expiry_date"] = expiries.fillna(epoch_dates).dt.strftime("%Y-%m-%d")
        if matched["expiry_date"].isna().any():
            raise ValueError(f"Invalid expiry date in Fyers symbol master for {underlying}")
        selected = matched[matched["expiry_date"].between(start, end)]
        result: dict[str, dict[str, list[str]]] = {}
        for expiry, contracts in selected.groupby("expiry_date", sort=True):
            options = contracts[self.COL_OPTION_TYPE].astype(str).str.upper().isin(("CE", "PE"))
            result[str(expiry)] = {
                "options": sorted(set(contracts.loc[options, self.COL_SYMBOL].astype(str))),
                "futures": sorted(set(contracts.loc[~options, self.COL_SYMBOL].astype(str))),
            }
        return result


@dataclass
class Instrument:
    """Broker-agnostic identifier: Dhan reads security_id, Fyers reads symbol."""

    symbol: str
    security_id: Optional[int] = None
    exchange_segment: str = "NSE_EQ"


class InstrumentResolver:
    """Single entry point for building broker-ready Instrument objects."""

    INDEX_SYMBOLS = {
        "NIFTY": "NSE:NIFTY50-INDEX",
        "NIFTY50": "NSE:NIFTY50-INDEX",
        "BANKNIFTY": "NSE:NIFTYBANK-INDEX",
        "NIFTYBANK": "NSE:NIFTYBANK-INDEX",
        "INDIAVIX": "NSE:INDIAVIX-INDEX",
    }

    @staticmethod
    def resolve(
        symbol: str, exchange: str = "NSE", instrument_name: str = "EQUITY", exchange_segment: str = "NSE_EQ"
    ) -> Instrument:
        """Build an Instrument with both broker identifiers filled in from a plain symbol."""
        index_symbol = InstrumentResolver.INDEX_SYMBOLS.get(symbol.upper())
        if index_symbol:
            security_id = None
            try:
                security_id = DhanSecurityMaster().get_security_id(symbol, exchange, "INDEX")
            except Exception:
                logger.exception("Failed to resolve Dhan security_id for index %s", symbol)
            return Instrument(symbol=index_symbol, security_id=security_id, exchange_segment="IDX_I")

        fyers_symbol = symbol if ":" in symbol else f"{exchange}:{symbol}-EQ"
        security_id = None
        try:
            security_id = DhanSecurityMaster().get_security_id(symbol, exchange, instrument_name)
        except Exception:
            logger.exception("Failed to resolve Dhan security_id for %s", symbol)
        try:
            if not FyersSymbolMaster().validate_equity_symbol(fyers_symbol):
                logger.warning("Fyers symbol %s not found in NSE_CM master", fyers_symbol)
        except Exception:
            logger.exception("Failed to validate Fyers symbol %s", fyers_symbol)
        return Instrument(symbol=fyers_symbol, security_id=security_id, exchange_segment=exchange_segment)

    @staticmethod
    def resolve_option(
        underlying: str,
        strike: float,
        option_type: str,
        exchange: str = "NSE",
        instrument_name: str = "OPTIDX",
        expiry_date: Optional[str] = None,
    ) -> Instrument:
        """Build an option Instrument for both brokers from underlying/strike/option_type."""
        security_id = None
        try:
            security_id = DhanSecurityMaster().get_option_security_id(
                underlying, strike, option_type, exchange, instrument_name, expiry_date
            )
        except Exception:
            logger.exception(
                "Failed to resolve Dhan option security_id for %s %s %s", underlying, strike, option_type
            )

        fyers_symbol = None
        try:
            fyers_symbol = FyersSymbolMaster().get_option_symbol(underlying, strike, option_type, expiry_date)
        except Exception:
            logger.exception("Failed to resolve Fyers option symbol for %s %s %s", underlying, strike, option_type)
        if not fyers_symbol:
            raise RuntimeError(f"Could not resolve Fyers option symbol for {underlying} {strike} {option_type}")

        return Instrument(symbol=fyers_symbol, security_id=security_id, exchange_segment="NSE_FNO")


class ExpiryNotAvailable(Exception):
    """Raised when a requested weekly/monthly expiry selector is out of range."""


class ExpiryResolver:
    """Resolves weekly_expiry_count/monthly_expiry_count selectors to an expiry timestamp.

    Shared by all IDataManager implementations so brokers don't each reimplement
    the same selection convention:
      - weekly_expiry_count: None/0 = current week, 1 = next week, 2 = week after, ...
      - monthly_expiry_count: None (default) = weekly-only mode, ignored;
        0 = current month, 1 = next month, ...
    When monthly_expiry_count is given it takes precedence over weekly_expiry_count.
    """

    @staticmethod
    def split(expiries: list[dict]) -> tuple[list[dict], list[dict]]:
        """Split raw expiry entries into (weekly, monthly) lists, sorted ascending.

        De-duplicates by expiry timestamp: when a weekly expiry coincides with the
        month's expiry (last week of the month), it is kept only in the monthly
        list - one date is enough, no need to fetch/list it twice.
        """
        by_ts: dict[str, dict] = {}
        for entry in expiries:
            by_ts.setdefault(entry["expiry"], entry)

        monthly_ts = {ts for ts, e in by_ts.items() if str(e.get("expiry_flag", "")).upper() == "M"}
        weekly = sorted(
            (e for ts, e in by_ts.items() if str(e.get("expiry_flag", "")).upper() == "W" and ts not in monthly_ts),
            key=lambda e: int(e["expiry"]),
        )
        monthly = sorted((e for ts in monthly_ts for e in [by_ts[ts]]), key=lambda e: int(e["expiry"]))
        return weekly, monthly

    @staticmethod
    def resolve(
        expiries: list[dict],
        weekly_expiry_count: Optional[int] = None,
        monthly_expiry_count: Optional[int] = None,
    ) -> str:
        """Return the epoch timestamp string for the requested week/month selector."""
        weekly, monthly = ExpiryResolver.split(expiries)

        if monthly_expiry_count is not None:
            if monthly_expiry_count >= len(monthly):
                raise ExpiryNotAvailable(
                    f"monthly_expiry_count {monthly_expiry_count} out of range; "
                    f"only {len(monthly)} monthly expiries available"
                )
            return monthly[monthly_expiry_count]["expiry"]

        count = weekly_expiry_count or 0
        if count >= len(weekly):
            raise ExpiryNotAvailable(
                f"weekly_expiry_count {count} out of range; only {len(weekly)} weekly expiries available"
            )
        return weekly[count]["expiry"]

    @staticmethod
    def classify_dates(expiry_dates: list[str]) -> list[dict]:
        """Best-effort weekly/monthly classification for brokers (e.g. Dhan) whose
        expiry list has no explicit flag: an expiry is 'monthly' when it's the
        last expiry falling in its calendar month among the given dates.
        """
        parsed = sorted({datetime.strptime(d, "%Y-%m-%d") for d in expiry_dates})
        result = []
        for i, dt in enumerate(parsed):
            is_last_of_month = (i == len(parsed) - 1) or (parsed[i + 1].month != dt.month)
            result.append(
                {
                    "date": dt.strftime("%Y-%m-%d"),
                    "expiry": dt.strftime("%Y-%m-%d"),
                    "expiry_flag": "M" if is_last_of_month else "W",
                }
            )
        return result    
    
    @staticmethod
    def resolve_range(expiries: list[dict], weeks: int = 0, months: int = 0) -> list[str]:
        candidates: list[str] = []

        for week in range(weeks):
            try:
                ts = ExpiryResolver.resolve(expiries, weekly_expiry_count=week)
            except ExpiryNotAvailable:
                break
            candidates.append(ts)

        for month in range(months):
            try:
                ts = ExpiryResolver.resolve(expiries, monthly_expiry_count=month)
            except ExpiryNotAvailable:
                break
            candidates.append(ts)

        # Deduplicate by numeric value and return sorted epoch-strings
        unique_sorted = sorted({int(ts): str(ts) for ts in candidates}.items())
        return [val for _, val in unique_sorted]

class IDataManager:
    def get_price(self, instrument: Instrument) -> dict:
        raise NotImplementedError()

    def get_quotes(self, instruments: list[Instrument]) -> list[dict]:
        raise NotImplementedError()

    def get_historical_data(
        self, instrument: Instrument, period: str, otype: str, start: int, end: int
    ) -> list[tuple]:
        raise NotImplementedError()

    def get_option_chain(
        self,
        instrument: Instrument,
        strikecount: int = 1,
        expiries: Optional[str] = None,
    ) -> dict:
        raise NotImplementedError()


class DhanDataManager(IDataManager):
    def __init__(self, auth: Optional[BrokerAuth] = None):
        self._auth = auth or BrokerAuth()
        self._client = None

    def _get_client(self):
        if self._client is None:
            self._client = self._auth.get_dhan_client()
        return self._client

    @staticmethod
    def _security_id(instrument: Instrument) -> int:
        if instrument.security_id is None:
            raise ValueError("Dhan requires Instrument.security_id")
        return instrument.security_id

    @_log_broker_call("Dhan")
    def get_price(self, instrument: Instrument) -> dict:
        sec_id = self._security_id(instrument)
        return self._get_client().quote_data({instrument.exchange_segment: [sec_id]})

    @_log_broker_call("Dhan")
    def get_quotes(self, instruments: list[Instrument]) -> list[dict]:
        by_segment: dict[str, list[int]] = {}
        for inst in instruments:
            by_segment.setdefault(inst.exchange_segment, []).append(self._security_id(inst))
        return self._get_client().quote_data(by_segment)

    @_log_broker_call("Dhan")
    def get_historical_data(
        self, instrument: Instrument, period: str, otype: str, start: int, end: int
    ) -> list[tuple]:
        client = self._get_client()
        sec_id = self._security_id(instrument)
        if period.upper() in ("1D", "D", "DAILY"):
            return client.historical_daily_data(
                security_id=str(sec_id),
                exchange_segment=instrument.exchange_segment,
                instrument_type=otype,
                expiry_code=0,
                from_date=str(start),
                to_date=str(end),
            )
        return client.intraday_minute_data(
            security_id=str(sec_id),
            exchange_segment=instrument.exchange_segment,
            instrument_type=otype,
            interval=period,
            from_date=str(start),
            to_date=str(end),
        )

    @_log_broker_call("Dhan")
    def get_option_chain(
        self,
        instrument: Instrument,
        strikecount: int = 1,
        expiries: Optional[str] = None,
    ) -> dict:
        """Fetch option chain for `instrument`.

        Caller should resolve an expiry timestamp (e.g. via
        `ExpiryResolver.resolve(classified_expiries, ...)`) and pass it here
        as `expiries`. If `expiries` is None or empty the broker API will be
        requested without an expiry filter.
        """
        sec_id = self._security_id(instrument)
        return self._get_client().option_chain(
            under_security_id=sec_id, under_exchange_segment="NSE_FNO", expiry=expiries or ""
        )

    @_log_broker_call("Dhan")
    def get_expiry_dates(self, instrument: Instrument) -> list[str]:
        """Raw expiry date strings for the underlying (Dhan has no weekly/monthly flag)."""
        sec_id = self._security_id(instrument)
        resp = self._get_client().expiry_list(under_security_id=sec_id, under_exchange_segment="NSE_FNO")
        data = resp.get("data", resp) if isinstance(resp, dict) else resp
        return data if isinstance(data, list) else data.get("data", []) if isinstance(data, dict) else []


class FyersDataManager(IDataManager):
    OPTION_CHAIN_ATTEMPTS = 3
    RETRY_BACKOFF_SECONDS = 1.0
    MAX_HISTORY_DAYS = 100  # calendar days allowed per Fyers history request

    def __init__(self, auth: Optional[BrokerAuth] = None):
        self._auth = auth or BrokerAuth()
        self._client = None

    def _get_client(self):
        if self._client is None:
            self._client = self._auth.get_fyers_client()
        return self._client

    def _optionchain(self, params: dict, what: str) -> dict:
        """Call Fyers optionchain, retrying rate-limit replies and raising on any other error reply."""
        for attempt in range(1, self.OPTION_CHAIN_ATTEMPTS + 1):
            response = self._get_client().optionchain(params)
            error = _fyers_error(response)
            if error is None:
                logger.info("Fyers option chain ok for %s", params.get("symbol"))
                return response
            code, message = error
            if attempt < self.OPTION_CHAIN_ATTEMPTS and _is_rate_limited(code, message):
                logger.warning(
                    "Fyers %s rate limited for %s (code=%s, attempt %d/%d); retrying",
                    what, params.get("symbol"), code, attempt, self.OPTION_CHAIN_ATTEMPTS,
                )
                time.sleep(self.RETRY_BACKOFF_SECONDS * attempt)
                continue
            raise FyersApiError(f"{what} for {params.get('symbol')}", code, message)
        raise AssertionError("unreachable")

    @_log_broker_call("Fyers")
    def get_price(self, instrument: Instrument) -> dict:
        response = self._get_client().quotes({"symbols": instrument.symbol})
        _log_fyers_reply("quotes", instrument.symbol, response)
        return response

    @_log_broker_call("Fyers")
    def get_quotes(self, instruments: list[Instrument]) -> list[dict]:
        symbols = ",".join(inst.symbol for inst in instruments)
        response = self._get_client().quotes({"symbols": symbols})
        _log_fyers_reply("quotes", f"{len(instruments)} symbols", response)
        return response

    @_log_broker_call("Fyers")
    def get_historical_data(
        self, instrument: Instrument, period: str, otype: str, start: int, end: int
    ) -> list[tuple]:
        """Fyers allows at most MAX_HISTORY_DAYS per history call: fetch in windows and merge the candles.

        The first error reply is returned as is, so a partly fetched range is never reported as complete.
        """
        windows = split_date_range(start, end, self.MAX_HISTORY_DAYS)
        if len(windows) == 1:
            return self._history_window(instrument, period, *windows[0])
        merged: Optional[dict] = None
        for window_start, window_end in windows:
            response = self._history_window(instrument, period, window_start, window_end)
            if _fyers_error(response) is not None:
                return response
            if merged is None:
                merged = {**response, "candles": list(response.get("candles") or [])}
            else:
                merged["candles"].extend(response.get("candles") or [])
        if merged["candles"] and merged.get("s") == "no_data":
            merged["s"] = "ok"  # window 1 had no candles but a later one did
        return merged

    def _history_window(self, instrument: Instrument, period: str, start, end) -> dict:
        response = self._get_client().history(
            {
                "symbol": instrument.symbol,
                "resolution": period,
                "date_format": "1",
                "range_from": str(start),
                "range_to": str(end),
                "cont_flag": "1",
            }
        )
        _log_fyers_reply(f"history ({period})", instrument.symbol, response)
        return response

    @_log_broker_call("Fyers")
    def get_option_chain(
        self,
        instrument: Instrument,
        strikecount: int = 1,
        expiries: Optional[str] = None,
    ) -> dict:
        """Fetch option chain for `instrument`.

        Caller should pass a resolved expiry timestamp via `expiries`. If
        `expiries` is None or empty the broker API will be requested without a
        timestamp filter.
        """
        timestamp = expiries or ""
        return self._optionchain(
            {"symbol": instrument.symbol, "strikecount": strikecount, "timestamp": timestamp, "greeks": "1"},
            "option chain",
        )

    @_log_broker_call("Fyers")
    def get_expiries(self, instrument: Instrument) -> list[dict]:
        """Available expiries for the underlying: [{date, expiry (epoch str), expiry_flag}, ...], nearest first."""
        chain = self._optionchain({"symbol": instrument.symbol, "strikecount": 1, "timestamp": ""}, "expiry list")
        return chain.get("data", {}).get("expiryData", [])


class HistoryNormalizer:
    """Converts each broker's get_historical_data() response into the
    list[dict] shape (timestamp, open, high, low, close, volume) that
    ParquetCacheManager.save_candles()/clean_and_save_candles() expect.
    """

    @staticmethod
    def to_candles(source: str, response: dict) -> list[dict]:
        if source == "fyers":
            return [
                {"timestamp": c[0], "open": c[1], "high": c[2], "low": c[3], "close": c[4], "volume": c[5]}
                for c in (response or {}).get("candles", [])
            ]
        if source == "dhan":
            data = response.get("data", {}) if isinstance(response, dict) else {}
            if not isinstance(data, dict):
                return []
            timestamps = data.get("timestamp") or data.get("start_Time") or []
            opens, highs, lows, closes, volumes = (
                data.get("open", []),
                data.get("high", []),
                data.get("low", []),
                data.get("close", []),
                data.get("volume", []),
            )
            return [
                {
                    "timestamp": timestamps[i],
                    "open": opens[i],
                    "high": highs[i],
                    "low": lows[i],
                    "close": closes[i],
                    "volume": volumes[i],
                }
                for i in range(len(timestamps))
            ]
        raise ValueError(f"Unknown history source: {source}")


class PreferredBrokers:
    """Resolves which broker(s) to call from the PREFER_BROKERS setting.

    PREFER_BROKERS is a comma-separated list, e.g. "Dhan,Fyers"; order defines
    priority. Defaults to both brokers when unset.
    """

    MANAGERS: dict[str, type[IDataManager]] = {
        "dhan": DhanDataManager,
        "fyers": FyersDataManager,
    }

    @staticmethod
    def names() -> list[str]:
        # Use EnvConfig to allow tests to override broker preferences
        raw = EnvConfig.env("PREFER_BROKERS", "Dhan,Fyers") or "Dhan,Fyers"
        return [b.strip().lower() for b in raw.split(",") if b.strip()]

    @classmethod
    def managers(cls, auth: Optional[BrokerAuth] = None) -> dict[str, IDataManager]:
        auth = auth or BrokerAuth()
        result: dict[str, IDataManager] = {}
        for name in cls.names():
            manager_cls = cls.MANAGERS.get(name)
            if manager_cls is None:
                logger.warning("Unknown broker '%s' in PREFER_BROKERS; skipping", name)
                continue
            result[name] = manager_cls(auth)
        return result


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    instrument = InstrumentResolver.resolve("SBIN")
    end_date = time.strftime("%Y-%m-%d")
    start_date = time.strftime("%Y-%m-%d", time.localtime(time.time() - 5 * 86400))

    for name, manager in PreferredBrokers.managers().items():
        try:
            quote = manager.get_price(instrument)
            logger.info("%s quote for SBIN: %s", name.capitalize(), quote)
        except Exception as e:
            logger.error("%s quote fetch failed: %s", name.capitalize(), e)

        try:
            history = manager.get_historical_data(instrument, "1D", "EQUITY", start_date, end_date)
            logger.info("%s history (last 5 days) for SBIN: %s", name.capitalize(), history)
        except Exception as e:
            logger.error("%s history fetch failed: %s", name.capitalize(), e)

        try:
            # If the manager requires expiries for weekly/monthly selectors, pre-fetch them.
            expiries = None
            if hasattr(manager, "get_expiries"):
                try:
                    expiries = manager.get_expiries(instrument)
                except Exception:
                    expiries = None
            elif hasattr(manager, "get_expiry_dates"):
                try:
                    expiries = ExpiryResolver.classify_dates(manager.get_expiry_dates(instrument))
                except Exception:
                    expiries = None

            # Caller resolves a concrete expiry timestamp and passes it to the
            # manager.get_option_chain() method. This avoids brokers doing an
            # extra expiry-fetch internally.
            expiry_ts = None
            try:
                if expiries:
                    # Example selection: choose the 6th weekly and 3rd monthly if available.
                    # Monthly takes precedence; fallback to weekly when monthly not available.
                    try:
                        expiry_ts = ExpiryResolver.resolve(expiries, weekly_expiry_count=6, monthly_expiry_count=3)
                    except Exception:
                        # Try weekly-only selection as a fallback
                        expiry_ts = ExpiryResolver.resolve(expiries, weekly_expiry_count=6, monthly_expiry_count=None)
            except Exception:
                expiry_ts = None

            chain = manager.get_option_chain(instrument, strikecount=10, expiries=expiry_ts)
            logger.info("%s option chain for SBIN: %s", name.capitalize(), chain)
        except Exception as e:
            logger.error("%s option chain fetch failed: %s", name.capitalize(), e)


if __name__ == "__main__":
    main()
