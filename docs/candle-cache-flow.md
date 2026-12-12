# Candle Cache - Flow

How the `candle-cache` container (1-minute OHLCV history) is generated and kept complete.
Code: `schedulers/daily_scheduler.py`, `storage/parquet_cache_manager.py`, `brokers/broker_data_manager.py`, `schedulers/market_calendar.py`.

## Summary

| Item | Value |
|---|---|
| Trigger | `daily_job` timer in `function_app.py` (`DAILY_JOB_CRON`) |
| Schedule (UTC / IST) | `0 0,10,20,30,40 3 * * 1-5` = 08:30-09:10 IST, every 10 min, Mon-Fri |
| Entry point | `DailyScheduler.run(time_budget_seconds=DAILY_JOB_TIME_BUDGET_SECONDS)` (default 480s) |
| Symbols | `WATCHLIST_SYMBOLS` (one history task per symbol) |
| History window | `HISTORY_DAYS` trading days back (default 90) |
| Interval | `HISTORY_DAYS_INTERVAL` (default `1` = 1 minute) |
| Broker call | Fyers `history()` (`resolution=<interval>`, `range_from`, `range_to`, `date_format=1`); Dhan is also supported |
| Container | `CANDLE_CACHE_BLOB` (default `candle-cache`), separate from the market data cache because the daily backup deletes that one |
| Skipped when | Market holiday, after market close, or TEST_MODE window ended |

## End-to-end flow

```mermaid
flowchart TD
    T["daily_job timer<br/>08:30-09:10 IST, every 10 min"] --> R["DailyScheduler.run()"]
    R --> G{"Holiday / after close /<br/>TEST_MODE window ended?"}
    G -- yes --> X["Skip"]
    G -- no --> P["DailyProgress: pending tasks<br/>history:SYMBOL ..."]
    P --> D["MarketCalendar.get_trading_days_back<br/>HISTORY_DAYS trading days,<br/>split in segments of max 90 calendar days"]
    D --> S["For each symbol (resumable, time budget 480s)"]
    S --> M["get_missing_date_ranges<br/>load cached candles + gap detector + registry"]
    M --> Q{"Missing slots?"}
    Q -- no --> DONE["Already cached, skip fetch"]
    Q -- yes --> W["Merge gaps into whole-day ranges<br/>(gaps closer than 3 days are merged)"]
    W --> F["Fyers history() per range"]
    F --> C["HistoryNormalizer.to_candles<br/>timestamp, open, high, low, close, volume"]
    C --> CL["clean_and_save_candles<br/>coerce types, drop invalid OHLCV"]
    CL --> SV["save_candles"]
    SV --> RG["Gaps still missing after fetch<br/>-> registry DATA_GAP"]
    SV --> WP["Upsert per (year, month) partition<br/>key = timestamp"]
    WP --> BL[("candle-cache blob<br/>candles/symbol=.../interval=.../year=.../month=.../part-0.parquet")]
    RG --> RB[("candle-cache blob<br/>registry/market_off_registry.parquet")]
```

## Step by step

1. **Timer fires** (`daily_job`). The run key is the date (`DailyProgress`), so each fire resumes where the last one stopped. Progress is stored per symbol as `history:<symbol>`; once all tasks are done, later fires exit at once.
2. **Guards**: skip on a market holiday (`MarketCalendar.is_holiday`), after market close (16:00 IST), or when the TEST_MODE window ended. In TEST_MODE the cache is written to the test container instead.
3. **Date ranges**: `get_trading_days_back(today, HISTORY_DAYS)` walks back over non-holiday days and splits them into segments whose calendar span is at most 90 days (broker range limit).
4. **Per symbol**: resolve the instrument, then for each preferred broker and each date segment call `_fetch_history_if_missing`.
5. **Find gaps** (`get_missing_date_ranges`):
   - load cached candles for the range (`load_candles`, reads the monthly partitions);
   - `CacheGapDetector` builds the expected slots: every `interval` minutes from `MarketSession` open to close (09:15 up to but not including 16:00 IST) on Mon-Fri days;
   - slots that are cached, or covered by a registry entry (`MARKET_CLOSED`, `WEEKEND`, `MARKET_HOLIDAY`, `DATA_GAP`, `API_EMPTY`), are not missing.
6. **Fetch only the missing days**: slot-level gaps are turned into whole-day ranges (gaps within 3 days are merged), so each gap costs one broker request.
7. **Normalize and clean**: `HistoryNormalizer.to_candles` maps the broker reply to dicts; `clean_and_save_candles` coerces numbers and drops rows with missing fields, high < low/open/close, low > open/close, or negative volume.
8. **Save** (`save_candles`):
   - gaps that remain after the fetch (e.g. a holiday inside the range, or minutes the broker did not return) are written to the registry as `DATA_GAP`, so they are not requested again;
   - an empty reply is classified `WEEKEND` or `API_EMPTY` and logged the same way;
   - `_datetime` (IST, candle open time), `year` and `month` are derived from the epoch `timestamp`;
   - rows are upserted into `candles/symbol=<encoded symbol>/interval=<n>/year=<yyyy>/month=<m>/part-0.parquet` with `timestamp` as the key. Running locally, the file is merged with the existing partition and written, then uploaded.
9. **Next fire**: the cache already holds those slots, so only new days (and unregistered gaps) are fetched. The registry stops known holes from being re-fetched on every run.

## Stored layout

```
candle-cache/
  candles/
    symbol=NSE%3AAXISBANK-EQ/        # ':' is percent-encoded (Windows-safe)
      interval=1/
        year=2026/month=12/part-0.parquet
  registry/
    market_off_registry.parquet      # symbol, interval, start_time, end_time, reason
```

Candle columns: `timestamp` (epoch seconds, candle open), `open`, `high`, `low`, `close`, `volume`, `_datetime` (IST wall clock).

## Things to know when reading the data

- Expected slots run 09:15-15:59 IST (`MarketTimes.CLOSE` is 16:00), i.e. 405 one-minute slots per day, not 375. Minutes the broker does not return are recorded as `DATA_GAP` in the registry instead of being retried.
- The gap detector treats every Mon-Fri as a trading day; holidays inside a range show up as registry `DATA_GAP` entries after the first fetch. `MarketCalendar` is only used to choose the history window and to skip the job on holidays.
- A day is "complete" for the cache when each slot is either cached or registered, so use the registry together with the candle files when checking coverage.
- `load_candles` can build other intervals (e.g. 5, `D`) from cached 1-minute data and save them under their own `interval=` partition.
