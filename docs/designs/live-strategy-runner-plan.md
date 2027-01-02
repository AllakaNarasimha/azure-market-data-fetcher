# Live Strategy Runner - Plan

Status: draft for review. Nothing is implemented yet.

## 1. Goal

Run the existing strategy engine minute by minute on live Fyers option-chain data, and validate that flow by replaying saved data locally before deploying.

- Data source: Fyers live `optionchain` API (snapshot only, no minute candles, no per-row timestamp).
- Replay runs only on the local PC and reads the local downloaded folder.
- Only the live runner is deployed to Azure. The local downloader stays out of the deployed package.
- Trading stays disabled (`Decision.action` is `observe` or `skip`).

## 2. Scope by phase

| Phase | Where | Content |
|---|---|---|
| 1 | Local | Normalizer, bar builder, snapshot store, live source, replay source, viewer wiring, validation gate |
| 2 | Azure (live only) | Per-minute timer Function, journal adapter (SQLite locally, Cloudflare R2 in Azure), JSON API, UI on Cloudflare |
| Deferred | - | Replay in Azure, R2 snapshot pull for local replay |

## 3. Architecture

```mermaid
flowchart LR
    subgraph Fyers
        OC[optionchain API]
    end

    subgraph Core["strategy_engine (shared code)"]
        LM[live_market.py<br/>MarketApi]
        CN[chain_normalizer.py]
        BB[bar_builder.py]
        SS[snapshot_store.py]
        RM[replay_market.py<br/>MarketApi]
        RUN[runner.py<br/>existing]
        JR[journal<br/>existing SQLite]
    end

    subgraph Local["Local PC"]
        CS[chain_server.py<br/>viewer routes]
        UI[chain_viewer UI<br/>research-runner.js]
        DL[(Downloaded folder<br/>parquet candles)]
        SNAP[(Saved snapshots<br/>NDJSON)]
    end

    OC --> LM
    LM --> CN --> BB
    LM --> SS --> SNAP
    SNAP --> RM
    DL --> RM
    BB --> RUN
    RM --> CN
    RUN --> JR
    CS --> RUN
    CS --> UI
```

## 4. Live minute flow

```mermaid
sequenceDiagram
    participant T as Minute boundary (hh:mm:00)
    participant L as live_market
    participant F as Fyers optionchain
    participant N as chain_normalizer
    participant S as snapshot_store
    participant B as bar_builder
    participant R as runner

    T->>L: tick (+ small offset)
    L->>F: optionchain per expiry (greeks=1)
    F-->>L: snapshot
    L->>S: append raw snapshot
    L->>N: normalize
    N-->>B: quotes + underlying ltp
    Note over B: snapshot = close of previous bar<br/>and open of next bar
    alt sample late (> ~2 s) or missing
        B->>B: mark bar invalid
    end
    B-->>R: MarketEvent (candle kind)
    R->>R: decide, simulate, journal
```

## 5. Modules (in `history_option_data/storage/strategy_engine/`)

1. `chain_normalizer.py` - Fyers response to per-contract quotes: `contract`, `expiry`, `strike`, `option_type`, `lot_size`, `ltp`, `oi`, cumulative volume, greeks (`delta`, `gamma`, `theta`, `vega`, `iv`); plus underlying `ltp` and expiries.
2. `bar_builder.py` - one snapshot per minute boundary to bars matching `option_market._option_event`. Anchored at 09:15, intervals 1/5/15/30/60. VWAP from volume deltas. A missing sample invalidates that bar's close and VWAP. Indicators reuse `option_market.indicators()`.
3. `snapshot_store.py` - append raw snapshots as NDJSON per day, so a live session can be replayed.
4. `live_market.py` - `MarketApi` polling at each boundary. Reuses `FyersDataManager.get_option_chain` and the shared rate limiter. Borrows expiry resolution from `schedulers/live_scheduler.py`.
5. `replay_market.py` - `MarketApi` with two inputs: saved snapshots, and the downloaded candles (existing `HistoricalCandleStreams`). Deterministic, no Fyers calls.
6. `chain_server.py` wiring - new stream kinds `live_options` and `replay_options`; keep `MAX_STREAMS = 2`. UI reuses `research-runner.js`. Downloader code is untouched.

Event contract to honor: contiguous `sequence`, constant `source_id` per run, `MarketEvent.kind` in `candle|execution|timer`, timezone-aware `as_of`.

## 6. Validation gate (local, before any deploy)

```mermaid
flowchart TD
    A[Unit tests with fake Fyers client] --> B[Determinism:<br/>replay same snapshots twice,<br/>journals identical]
    B --> C[Fidelity:<br/>snapshot bars vs downloaded candles<br/>for the same day, within tolerance]
    C --> D[Gap handling:<br/>missing or late samples<br/>invalidate bars]
    D --> E[Full live session locally:<br/>poll + save snapshots,<br/>then replay that day]
    E --> F{All pass?}
    F -- yes --> G[Phase 2: deploy live only]
    F -- no --> H[Fix and repeat]
    H --> A
```

Step C is the only one that needs the local downloaded folder.

## 7. Phase 2 - deploy live only

```mermaid
flowchart LR
    TMR[Azure Function<br/>timer, every minute] --> LM2[live_market]
    LM2 --> RUN2[runner]
    RUN2 --> JA[Journal adapter]
    JA --> R2[(Cloudflare R2<br/>objects / NDJSON)]
    API[Function HTTP routes<br/>JSON only, CORS, auth key] --> R2
    CF[Cloudflare Pages / R2 static<br/>live UI] --> API
```

- Journal: interface with a SQLite implementation (local) and an R2 implementation (Azure). R2 has no transactions; use conditional writes for a single-writer guard per run.
- Google Drive is not used for the journal (quotas, slow, no atomic writes).
- UI: static files on Cloudflare, excluding `downloader.js`, `download-settings.js`, `download-tables.js`, `job-view.js`, `expiry-plan.js`. Needs CORS and authentication on the Function routes; the current loopback Host/Origin check is not reused.
- Hosting plan: unknown. A Consumption plan may miss the ~2 s window; always-ready or Premium is safer. To confirm.
- `duckdb` is not in `requirements.txt`; avoid it in the live package, or add it and check size and cold start.

## 8. Tests

- `tests/test_chain_normalizer.py`
- `tests/test_bar_builder.py`
- `tests/test_replay_market.py`
- `tests/test_live_market.py` (fake Fyers client, saved responses)
- extend `tests/test_strategy_market_api.py` for the new stream kinds
- run with `.\.venv\Scripts\python.exe -m pytest <file>`

## 9. Delivery order

1. Normalizer and bar builder, with tests
2. Snapshot store and replay source, with determinism test
3. Live source, viewer/CLI wiring
4. Fidelity comparison on a saved day (gate)
5. Full local live session (gate)
6. Phase 2: journal adapter, timer Function, API, Cloudflare UI

## 10. Open points and risks

| Item | Status |
|---|---|
| Snapshot freshness at the minute boundary | Unverified (market closed); first local live session settles it |
| Greeks availability on live chain | Unverified |
| History candle for the just-completed minute at hh:mm:01 | Unverified; not needed for this design |
| Azure hosting plan and timer precision | Unknown |
| Bars derived from snapshots differ from true OHLC (only open/close, no high/low) | Accepted; the fidelity gate measures the difference |
| Cloudflare auth and CORS for the API | To design in phase 2 |

## 11. Related uncommitted fix

`local_runner/option_download.py`: a contract listed under two expiries now logs a warning and keeps the first, instead of failing the job. Restart `chain_server` and resubmit the NIFTY50 2026-12-24 to 2027-01-01 job for it to apply.
