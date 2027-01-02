---
title: "Historical Option Data Storage"
description: "Local option-chain files, readers, reports, and the loopback chain viewer."
ms.topic: reference
---

## Overview

This package persists option-chain state and provides Parquet readers, coverage reports, strike selection, a chain view, and a loopback HTTP viewer. [store.py:OptionDataStore] [duckdb_reader.py:OptionDataReader] [catalog.py:candle_coverage] [strike_selector.py:StrikeSelector] [option_chain_view.py:OptionChainView.build] [chain_server.py:serve]

## Interface

- `OptionDataStore` reads and writes expiry dates, contract lists, per-expiry manifests, and contract candles. [store.py:OptionDataStore]
- `OptionDataReader` queries saved option and underlying candle files; it can also save chain snapshots. [duckdb_reader.py:OptionDataReader]
- `OptionChainView.build` returns a serializable chain view for the selected time. [option_chain_view.py:OptionChainView.build]
- `StrikeSelector` and `Leg` represent strike selection rules and option positions. [strike_selector.py:StrikeSelector] [strike_selector.py:Leg]
- `candle_coverage`, `expiry_dates_coverage`, `greeks_coverage`, and `contract_coverage` report saved data. [catalog.py:candle_coverage] [catalog.py:expiry_dates_coverage] [catalog.py:greeks_coverage] [catalog.py:contract_coverage]
- `ChainApi` and `serve` expose the local browser viewer. [chain_server.py:ChainApi] [chain_server.py:serve]

## Download from the viewer

Install the viewer's pinned JavaScript dependencies once, then start the viewer:

```powershell
npm ci --prefix .\history_option_data\storage\chain_viewer
.\.venv\Scripts\python.exe -m history_option_data.storage.chain_server
```

The viewer serves Bootstrap, Bootstrap Table, jQuery, and the filter-control extension from the local npm install.
Run `npm ci` again after the viewer's package lock changes. The Downloader's availability, queue, broker-call summary,
and expiry plan tables support sorting and filtering on every column. Select the filter icon in a header to search and
choose distinct values. Filter and sort selections remain active during refreshes.
All data tables support pagination, with 100 rows per page by default and options for 25 or 50 rows.
Headers and pagination controls stay visible while you scroll through table rows.
Node.js 18 or later is required to install and test these dependencies. Run the viewer tests with
`npm test --prefix .\history_option_data\storage\chain_viewer`.
If viewer files fail to load after an update, wait for active downloads to finish and restart the viewer.
If the problem continues, reinstall the dependencies and check the server logs.

On Windows, run `.\restart-viewer.bat wait` from the repository root to wait for active backtests and running or
queued downloads and in-flight calculation requests before restarting. Paused downloads stay paused.
`.\restart-viewer.bat force` restarts immediately and can interrupt active work; interrupted backtests do not
resume automatically. Running the batch file without an argument uses `wait`. The restart preserves the viewer's
data paths. If no viewer is running, it starts one with default paths. Do not start new work while waiting; the
final status check and restart are not atomic.

Strategy Runner, Strategy Builder calculations, and Market Regime use a separate local calculation process on an
automatically selected loopback port. The viewer stays on port 8765. Research requests use a separate data reader
from Market Regime and Strategy Builder calculations, so those calculations do not block an active research run.
Calculations in the same group can still wait for each other. The process stops when the viewer stops.

## Market regime replay

The **Market Regime** tab replays saved underlying candles for a selected symbol and date range. It does not place
orders, select strikes, calculate strategy profit, or grant trading permission. Direction and volatility thresholds
are experimental and require out-of-sample validation before live use.

Install the project's updated base and local Python requirements after active jobs finish, then restart the viewer:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt -r requirements-local.txt
.\.venv\Scripts\python.exe -m history_option_data.storage.chain_server
```

The replay uses completed 1, 5, 15, 30, or 60-minute bars from saved one-minute prices. It excludes a short final
bar and checks the full previous session and 100-bar warm-up. Select **Check data** to see each session's usable and
skipped periods, missing mandatory inputs, and unavailable optional context. A partial day can still have usable
periods; replay returns only those periods and resets its confirmation state across gaps.

Checks are stored in `.strategy_data_availability.sqlite` under the option store, separately for each strategy,
symbol, interval, source directory, requirements, and configuration. **Show saved checks** displays their timestamps;
they may be stale. Every replay and data check reads the source candles again and refreshes the stored results. The
downloaded JSON includes the missing required inputs for each skipped period. The shared requirement and availability
classes can also be used by other strategies.

India VIX, futures VWAP, and observed option-chain PCR/OI are optional. The VIX percentile requires 252 earlier
daily closing observations; otherwise volatility uses ATR alone. Futures VWAP starts at the session open and uses
the typical price and volume of completed futures candles. Missing or invalid minutes invalidate it for the rest
of that session. Futures close is compared with futures VWAP, not the underlying price.

Use automatic expiry selection for the nearest saved unexpired futures contract observed at the session open
and the nearest option expiry observed in a sampled snapshot so far that day. Alternatively, select an expiry
with saved candles from the dropdown for the chosen symbol and dates. A listed expiry may still have missing data
for some periods. Candidates are limited to 99 calendar days from each session. PCR uses the current completed snapshot
and requires valid call and put open interest. A previously observed contract missing from a later snapshot makes
that snapshot unavailable. PCR change requires consecutive snapshots with the same expiry and contract universe.
Call and put strike sets can differ; the JSON includes both sets and marks coverage unverified. Saved contracts,
expiries, and ingestion timestamps do not prove complete point-in-time market coverage.

The benchmark compares V1 core, V2 with available futures VWAP confirmation, V3 with VIX volatility, and V4 with
PCR/OI context. V4 does not change direction or volatility. The main replay retains its existing classification.
The benchmark uses complete same-session one-minute candles for 15, 30, and 60-minute forward outcomes.
Calendar months are split chronologically into oldest train, middle validation, and newest test and displayed newest
first; fewer than three months produce an unsplit report. No model fitting, option fills, fees, or slippage are
included. The benchmark is exploratory and does not establish profitability. No Greek values are required.
Use **Download JSON** to save the replay results, evidence, and data-quality flags. The historical files do not
provide ingestion timestamps. `trade_eligible` remains false.
The default 2.5 ATR-ratio extreme threshold and neutral range-width bounds are unvalidated research assumptions.
The calendar uses the repository's incomplete NSE holiday list and does not handle special sessions.

## Shared research runner foundation

The class-based [ResearchRunner](strategy_engine/runner.py) accepts an injected strategy and market API.
Strategies receive one immutable completed event and their last committed state, not a reader, HTTP client,
or future data frame. The initial `candle-audit` strategy counts valid and invalid candles. It is an integration
probe, not a trading strategy or the market-regime classifier. Existing regime replay and legacy option P&L
calculations are unchanged. The options builder adds historical simulated execution through the same runner;
the candle audit remains non-trading. Paper/live adapters and approved trading-rule defaults are not enabled.

### Build your own options strategy

After active downloads finish, restart the viewer and refresh the browser. Open **Strategy Builder** and use
**Options Strategy Builder**:

Use **Predefined strategies** and **Load preset** to start a new editable draft from a long or short straddle,
long or short strangle, short iron condor, bull put spread, or bear call spread. Saving creates a new saved
strategy; it does not change the preset. The examples use one lot per leg, nearest saved expiry, five-minute
NIFTY candles, and the example's entry and exit times. They have no entry or condition-based exit rules, daily
limits, fees, or slippage. Zero loss limits provide no protection, and zero costs do not reflect actual costs.
Review and edit these assumptions before backtesting. The presets are historical examples, not recommendations.

Unlinked legs select their strikes and enter independently. A linked pair waits for both entry conditions before
signaling entry together. Missing or uneven data can change strike relationships or leave partial positions;
fills are not atomic and the runner does not guarantee a completed spread or straddle.

1. Name the strategy and choose the underlying, candle interval, default expiry, and exit mode.
2. Set the entry window, scheduled exit, daily loss/profit limits, per-fill all-in fee, and adverse slippage.
   A zero daily limit disables that limit. The initial bull put spread is an example, not a recommended strategy
   or trading-rule defaults from the regime Markdown. **New / reset to example** never changes saved strategies
   or journals.
3. Add up to eight expandable option legs. Choose buy/sell, CE/PE, lots, a fixed/ATM/OTM/ITM/delta/premium strike,
   and inherited or overridden expiry. **Front-week** selects the nearest saved expiry, including monthly
   dates; **Front-week + N** selects a later saved expiry. **Front-month** selects the last saved expiry in
   the nearest eligible month; **Front-month + N** selects a later eligible month. Missing saved dates can
   change the result, so these labels do not imply a verified exchange expiry calendar. A specific expiry date
   can be set per leg. Signed delta uses the closest signed quote, for example `-0.5` for a put; premium
   uses the closest positive option price, for example `100`. Ties use the lower strike. If no usable quote
   exists, selection is reported unavailable rather than substituting a value. The leg entry section displays
   the current strike selection for reference. When you edit a saved strategy, each original leg with an
   absolute-delta selector and no entry rules gets a suggested nearest-delta rule with a tolerance of 0.05.
   The put target is negative. These suggestions are unsaved changes and apply to backtests run from the draft;
   review or remove them before saving or running. Existing entry rules and replacement legs are unchanged.
4. Add overall and per-leg entry/exit conditions, with **Match ALL/ANY**, comparisons, numeric/time values,
   or indicator-to-indicator comparisons. Add nested condition groups to express, for example,
   `(A AND B) OR (C AND B)`: select **Match ANY** on the outer group and **Match ALL** in each inner group.
   Nested groups must not be empty. Each group supports up to 20 items, with up to 5 nested levels and
   100 items per condition tree. Overall price/EMA/RSI use the underlying; leg indicators use the option.
   **Nearest to (~)** uses the chosen tolerance on both sides of the target: delta 0.5 with tolerance 0.05
   accepts 0.45 through 0.55. Time tolerances are in minutes; other tolerances use the metric's units.
   For a leg option metric, entry selects the closest available contract of the same type and selected expiry,
   overriding the strike selector, then evaluates the other rules. The closest contract must be within tolerance
   even in a **Match ANY** group. If it fails another rule, the leg waits rather than selecting the next closest.
   Only one such nearest rule is allowed per leg entry.
   A leg exit matches only when its open contract is the closest within tolerance among the same option type and
   expiry; this can trigger immediately after entry. Ties use the lower strike. Overall rules and leg time/P&L
   rules check whether the current value is within tolerance rather than selecting a contract.
   Option VWAP requires observed volume. Spot-index VWAP is deliberately unavailable, not replaced with futures
   VWAP. EMA(9/21) and Wilder RSI(14) warm up from each session's start and reset after data gaps.
5. To express a 50% leg stop, use **P&L / entry premium (%) <= -50**; a 50% target uses **>= 50**.
   P&L includes configured fees and slippage. Percentage denominators use absolute entry premium times units,
   not margin or account capital. A leg percentage uses its own entry; the overall percentage includes every
   filled entry that session, including closed legs and renewals. Empty root entry groups allow entries; empty
   root exit groups do not trigger exits.
   Optionally enable replacements and use **Add next leg** to build an ordered chain, for example,
   original leg -> replacement 1 -> replacement 2 -> replacement 3. Edit each leg's copied contract and
   condition settings. **Maximum replacement legs** defaults to 3 per original leg and can be changed;
   reducing it does not delete configured legs. Each next leg waits for the preceding condition exit to fill,
   then for its own and overall entry conditions to match. Non-final legs enter once; only the final leg can
   repeat, from 1 to 20 entries per session, selecting its strike again for each entry. To add a successor,
   first set the current final leg's entry limit to 1. Existing saved single replacements retain their limits.
   Alternatively, enable **Automatically renew this leg after it exits** and set 1 to 25 renewals per session;
   the original entry is not counted. Each renewal reuses the original leg's settings and conditions, selects a
   contract again after the previous exit fills, and waits for entry and risk rules. For example, select the
   strike by absolute delta 0.5 and set an exit of delta >= 0.7 for a call or <= -0.7 for a put. Selection uses
   the closest available absolute delta; it does not guarantee exactly 0.5. Renewal and configured replacements
   are separate choices. Inactive settings remain in the current draft but are not saved or used in a backtest.
   To coordinate two legs, add a **Linked pair**, choose a trigger leg with automatic renewal and a follower,
   then choose whether the follower uses its original settings or its next configured replacement or renewal.
   A leader exit signals both open legs to close. Once both exit fills complete, the pair waits until both entry
   conditions match before signaling entries together. Other legs continue independently. A follower's own exit
   and replacement rules remain independent until the leader triggers a linked cycle. If original settings are
   selected for a follower with a replacement chain, the linked entry consumes the next chain entry while using
   the original settings. The pair does not re-enter when either applicable renewal limit is exhausted.
   Alternatively, choose **Either leg exits both; do not renew** under **Linked exit behavior**. Either leg's
   exit condition then closes both positions, and neither leg re-enters during that session, even if renewal
   or replacement is configured. Other legs remain independent. A new session can enter the pair again.
   To re-enter after either leg exits, choose **Either leg exits both; renew the pair** and set a per-session
   pair renewal limit. Selecting this mode automatically turns off individual renewal and replacement
   for both linked legs. Choosing another leg while this mode is selected does the same for that leg.
   Inactive renewal and replacement settings remain in the draft; they are not part of the saved strategy.
   To apply the configured profit target to each linked-pair cycle, select **Use profit target per pair cycle**
   in the linked pair. The pair closes at the cycle target and renews when its entry conditions and renewal limit
   allow. Each cycle includes the pair's entries, exits, and incurred fees since its latest paired entry; other legs and
   earlier cycles do not contribute. A 1,500 INR target is checked against each cycle's P&L, not the cumulative
   session P&L. Selecting this option disables the strategy-wide daily profit stop; the daily loss limit and
   scheduled exit still apply. The actual exit P&L can differ from the target because fills use the next bar.
   Use a positive profit target and **Re-evaluate remaining legs**. This option is
   unavailable for a pair that does not renew.
   See [strategy lifecycle examples](#strategy-lifecycle-examples) for event sequences and review cases.
6. **Save options strategy** persists a new definition in the journal's SQLite file. **Load selected** opens
   the latest saved revision in a read-only summary, where you can review its configured rules or backtest it.
   The summary omits unused optional controls but shows disabled risk limits and zero costs explicitly.
   Select **Edit strategy** to see all controls and make changes. **Save changes** is enabled only when the
   saved definition changes. Select it to choose **Overwrite original** or enter a different name and choose
   **Save as new** to keep both. **Cancel edits** restores the loaded revision. Concurrent stale overwrites
   fail instead of replacing another editor's revision.
7. Select an inclusive historical range (maximum 51 calendar days) and **Run historical backtest**.
   **Strategy Runner** opens the new run and shows progress, after-cost P&L, open exposure, and
   missing-input counts. Simulated-order signals and simulated fills cover the selected 100-event page.
   Signals show newly queued simulated actions, not confirmed fills or broker orders.
   You can also select a saved strategy or predefined example and start a backtest directly from
   **Strategy Runner**. Predefined examples have no daily risk limits, fees, or slippage; configure and
   save a copy in **Strategy Builder** to change those assumptions. The interval and entry and exit times
   default to the selected strategy. You can change them for the new run without changing the strategy.
   Choose times compatible with the interval: entry must
   follow the first completed bar, and exit must leave a full bar for fills before session end.
   The runner displays the active strategy and labels saved runs with their strategy names.
   Selecting an options journal loads its dates, interval, and entry and exit times into the backtest form.
   The form selects a strategy only when exactly one current saved or predefined definition matches the
   journal's configuration apart from those run-only settings. If the definition has changed, was deleted,
   or matches more than one strategy, choose a strategy explicitly. New backtests use its latest revision;
   resuming a saved run still uses its original snapshot.
   The P&L table shows entry and exit Greeks and IV in paired columns. These are per-unit values from the
   signal candles, while current Greeks are quantity-weighted exposures for open positions. A dash means
   the value is unavailable or not applicable. Expand **P&L chart** below the table to show the equity curve.
   The **Greeks** tab has separate open- and closed-position tables. The closed-position table pairs
   entry and exit Greeks and IV from signal candles, with entry and exit times. It follows the selected
   date scope and leg selection; closed positions do not contribute to current net exposure.
   **Strategy Positions**, Greeks, and P&L show the latest recorded positions for all sessions under
   **All dates**, or all positions for the selected sessions. Event pagination and the event slider do not limit these
   positions. Each position shows its trading date, and repeated leg IDs on different dates can be
   selected independently. The Strategy Positions list orders entries from earliest to latest,
   with unrecorded entry times last. Equal entry times retain their original order.
   The event slider controls the chart snapshot.
   **Select All** affects positions visible under the multi-select **All cycles** filter beside it.
   Cycle choices use recorded entry links, with separate Unlinked and Not recorded choices; unticked
   positions remain unticked when changing the cycle filter. Selection updates the tables and estimates.
   Historical entry estimates include selected closed positions and are calculated separately per session
   and linked cycle. Entry probability uses recorded entry spot and IV, without fees; missing inputs or
   mixed expiries remain unavailable. The displayed range is per cycle, not a combined portfolio probability.
   Historical peak risk is the largest selected group estimate, not a sum of sequential cycles or broker
   margin. It uses long premium, capped expiry loss for hedged shorts, or worst expiry loss within two
   entry-IV standard deviations for unbounded shorts. Current open exposure remains separate.
   Changing dates filters the cached All dates positions immediately, without reloading the run catalogue.
   Events, signals, and fills still load for the selected date. The server skips the positions query when
   the cache matches the run's committed cursor; new events refresh the full positions cache. Cached
   positions remain visible if event loading fails, while stale event snapshots are cleared.
   The calendar starts with every available date selected. Toggle individual dates or **All dates**,
   then click **Apply** to filter positions, Greeks, P&L, chart series, and journal events together.
   **Cancel** discards pending changes. Applying no selected dates shows no positions or events.
   The exit reason identifies matched leg or overall rules, daily loss or profit limits, scheduled exits,
   and closures caused by another leg. Reasons use signal-candle values. Older runs retain their recorded
   reasons; run a new backtest to see the more specific explanations.
   The P&L table also shows the leg identifier, entry cause, and linked-leg cycle (Initial or Cycle 1, 2,
   and so on). Expand an entry or exit cause to see its linked configuration, trigger leg, exit signal
   order and time, matched condition, and previous legs. Simulated signals and fills show the same
   link cause, cycle, and details. Renewal causes remain recorded while entry conditions delay the next
   cycle and across pause/resume. Each linked group records its own trigger; strategy-wide exits remain
   separate. Older records show "Linked origin not recorded" when entry provenance is unavailable;
   their origin is not inferred from generated leg names. New backtests record this information.
   P&L uses Bootstrap Table: click a column heading to sort, use its filter button to select matching
   values, and use the Columns menu to show or hide columns. Sorting, filters, and column visibility
   remain selected when the event changes or data refreshes. Footer totals cover all matching positions,
   not only the displayed page; these table filters do not change the payoff chart or strategy results.
   The decision journal filters, sorts, and paginates all events in the selected run.
   **Trading date** column groups timestamps by their recorded date (IST for option backtests). Use its
   filter button to select one or more dates across the entire journal, including dates beyond the
   current page. Existing journals support this without rerunning the backtest. P&L also has a
   **Trading date** filter based on each position's entry date; it filters positions in the selected event.
   A calendar beside **Positions and payoff** enables only dates with committed journal events.
   Selecting a day loads that day's bounded event pages, positions, simulated signals and fills, and
   filters the decision journal and equity series to that day. **All dates** restores the whole-run view.
   An indeterminate progress bar stays visible while the selected date's journal data loads.
   The calendar uses every committed date in the run, not only dates in the current 100-event page;
   weekends or holidays with recorded events remain selectable. Restart the server and refresh the
   browser to load this calendar support; existing runs do not need to be repeated.
   The separate 100-event navigation controls apply to simulated signals and fills.
   Older journal entries created before signal recording do not have a signals list.
   **Pause/Resume** uses the run's immutable definition, not later edits to the builder. Runs created with an
   incompatible older strategy version cannot resume; start a new run instead.

Scheduled exits and daily limits apply in every exit mode. **Leg-wise** ignores overall condition exits;
**Overall** ignores leg condition exits; **Hybrid** evaluates overall exits first. A leg exit can leave the other
legs under their own rules or signal all remaining legs to close. Original legs enter at most once per session.
Configured replacement chains advance in order, and their final legs may repeat within their entry limits.
Overall exits, daily limits, scheduled exits, and **Close all remaining legs** prevent replacement entry.
There is no overnight strategy, liquidity/volume
fill constraint, margin model, or guarantee of atomic spread execution.

Signals use only completed candles. Market orders are simulated at the next bar's observed opening price,
with adverse basis-point slippage and the configured fee on each entry/exit fill. A scheduled exit must leave
one complete bar before the last session bar, so it can fill without looking ahead. Missing next-bar fill
prices fail the run rather than substituting a later price. Missing marks produce unavailable P&L, not zero;
unclosed exposure at session end fails visibly. Missing condition inputs do not satisfy rules. Lots use only
the repository's dated historical lot-size table; unknown underlyings fail instead of using today's broker size.
Managed backtests snapshot the selected option minutes and prepare events one trading date at a time, including
ranges above 1,000,000 minutes. Strategy state and simulated executions remain continuous across dates. Progress
counts a date only after its final event is committed; partial dates remain visible after a pause or failure.
Snapshot creation can take time before the first date starts and requires temporary disk space for the full input,
prepared events, and one date of quotes. Resuming verifies the snapshot fingerprint against the saved source.
Legacy runs retain their original event fingerprint and loading behavior. The 51-calendar-day range limit and the
repository's existing holiday calendar still apply.
Option delta and open interest come from the bar's final minute. If that value is missing, it remains unavailable
instead of carrying forward an earlier minute from the same bar.

`OptionBuilderStrategy` is injected into the same `ResearchRunner` as the audit. It receives no data/order
client. An HTTP request starts a managed option backtest in the background. The viewer polls a separate status
endpoint and retries status checks after connection errors; the job does not make an HTTP request for every event.
Execution responses, fills, positions, and costs are durable and idempotent by run/event in
`research_executions`; a restart after an execution response but before the corresponding decision reuses
that response instead of filling the order again. All decisions still record `trade_eligible: false`:
this permission concerns real trading, not the historical simulation.

Builder APIs use the existing loopback host/origin protections:

- `GET /api/strategy-definitions` returns saved definitions, predefined examples, condition metrics, the editable example, and a
  separate research-only Markdown reference.
- `POST /api/strategy-definitions` accepts `definition`, optional `strategy_id`, and expected `revision`.
- `POST /api/strategy-backtests` accepts `definition`, `start`, and `end`.
- `POST /api/research-streams` additionally accepts `kind: "historical_options"`.
- `POST /api/research-execution` accepts `run_id`, `stream_id`, and string `after`; it processes only that run's
  next event and persisted order intents. It does not expose a live brokerage operation.

### Strategy lifecycle examples

These examples describe the current historical simulator, not trading advice or live orders. Assume five-minute
candles, valid market data, satisfied overall entry conditions, and no global risk or scheduled exit unless
stated otherwise. A signal based on a completed candle is queued for the next bar's observed open. A fill is
recorded when that next bar is processed, before the next decision; a queued signal is not a fill.

#### Ordered replacement legs

Configure leg 1 with **Enter a replacement after this leg exits**, then add three replacement stages:

1. Leg 1, a CE, enters and later reaches its own exit condition. The simulator queues its exit.
2. After leg 1's exit fills, replacement 1, a PE with its own strike and entry/exit conditions, becomes
   eligible. It waits until its entry conditions and the overall entry conditions match.
3. After replacement 1 exits and that exit fills, replacement 2 becomes eligible. After replacement 2 exits
   and its exit fills, replacement 3 becomes eligible.
4. If replacement 3 has a maximum of two entries, it can enter once, exit, then enter once more. After the
   second exit fills, the chain stops for the session. Earlier stages enter at most once.

All stages are configured before the run. The maximum replacement-leg setting limits configured stages; it
does not create them. The original entry is not one of those stages. A saved legacy single-replacement
definition instead repeats its one replacement up to its configured entry limit.

#### Automatic renewal of one leg

Configure leg 1 as CE with **Strike by absolute delta** `0.5`, an exit of delta `>= 0.7`, and two automatic
renewals. Do not configure a replacement chain on the same leg.

1. The first entry selects the available CE closest to absolute delta `0.5`, for example `0.49`.
2. If that contract's completed-candle delta reaches `0.7`, the simulator signals an exit. It waits for the
   exit fill, then selects the currently available CE closest to absolute delta `0.5` and waits for the
   original entry conditions before signaling renewal 1.
3. Renewal 1 uses the original side, lots, expiry policy, strike selector, and entry/exit conditions. If it
   exits, renewal 2 can follow in the same way. After renewal 2 exits, no further renewal occurs that session.
   A new session starts with the original leg and a fresh limit.

Selection uses absolute delta; conditions use the signed value. For a PE, a comparable example uses absolute
delta `0.5` for selection and delta `<= -0.7` for exit. Selection waits if no usable delta is available;
the closest available delta need not equal `0.5`.

#### One-way linked pair with renewal

Set leg 1 as the **Trigger leg**, leg 2 as its **Linked follower**, and **Linked exit behavior** to
**Trigger leg exits both; renew the pair**. Enable automatic renewal on leg 1 and choose a follower policy.
For example, leg 1 can be CE and leg 2 PE, each selecting its own contract near absolute delta `0.5`.

For a concrete five-minute sequence, leg 1 exits when its CE delta is `>= 0.7`, and leg 2 uses original
follower settings:

1. At the `09:20` completed event, both entries qualify and two entry signals are queued.
2. At the `09:25` event, those entries are recorded at the `09:20` bar open. If leg 1's completed-candle delta
   is now `0.7`, the simulator queues both exit signals.
3. At the `09:30` event, the exits are recorded at the `09:25` bar open. If both new contracts and entry
   conditions qualify at `09:30`, two renewal entry signals are queued; otherwise the pair continues waiting.
4. At the `09:35` event, those queued entries are recorded at the `09:30` bar open, if the required opens exist.

The general behavior is:

1. Initial entries wait until both legs can select a contract and both entry conditions match. The simulator
   signals the two entries together. An unrelated leg 3 follows its own rules.
2. If leg 1's exit condition matches, the simulator signals exits for leg 1 and the current open leg 2
   position. It does not close leg 3 solely because of the link.
3. The next pair entry waits until the required exit fills and any pending linked orders are resolved. It
   then waits for both legs' entry conditions and the overall entry conditions to match on the same event.
   The simulator reselects each contract and signals both entries together.
4. With **Reuse original follower settings**, the new leg 2 uses its original side, option type, strike
   selector, lots, expiry policy, and conditions. With **Use follower's next replacement or renewal**, it
   uses the next configured follower stage or renewal; that option requires follower replacement or renewal.
5. If leg 2 has a replacement chain and original settings are selected, the linked entry still consumes the
   next chain entry, but uses the original settings and exit rules for that position. If the follower has no
   replacement or renewal, original settings can be used again while the trigger leg has renewals available.
6. If either leg has exhausted its applicable renewal or replacement entries, the pair does not re-enter.

Before leg 1 triggers, leg 2 can independently exit and follow its own configured replacement or renewal.
For example, if leg 2 has already renewed, a later leg 1 exit closes that current renewed leg 2, not its
already-closed original position. A pending follower entry is cancelled when the trigger leg exits.

#### Either leg exits the pair without renewal

Create one linked pair, select both legs, and choose **Either leg exits both; do not renew**. No automatic
renewal is required for this mode.

- If leg 1 meets its exit condition, both open positions receive exit signals.
- If leg 2 meets its exit condition first, both open positions receive exit signals.
- If both conditions match on the same candle, each open position receives one exit signal.
- After either exit, neither leg re-enters in that session, even if it has renewal or replacement settings.
  Other unlinked legs continue unless a strategy-wide exit applies. The pair can enter again in a new session.

This mode does not infer a market direction: each leg's configured exit conditions determine the trigger.

#### Either leg exits and renews the pair

Choose **Either leg exits both; renew the pair**, disable individual renewal and replacement for both legs,
and set the maximum pair renewals per session. The initial entry is not counted. For example, with a limit
of 3, either leg's exit closes both, then the original settings select fresh contracts and signal a new pair
once both exit fills and entry conditions are satisfied. After the third renewed pair exits, it does not
re-enter until a new session. Unrelated legs remain independent.

Pair entries and exits are separate simulated orders, not atomic transactions. The pair limit is reserved when
entry signals are made, counted when the first entry fills, and released if neither fills and all pending entries
are cancelled. If only one entry fills and the other is no longer pending, the filled position is closed before
another pair can enter. Overall exits, daily limits and scheduled exits take priority over renewal.

#### Boundaries and failure cases

- Multiple disjoint pairs are supported, for example leg 1 linked to leg 2 and leg 3 linked to leg 4.
  A leg cannot be linked to itself, to multiple legs, or to an unknown leg. Overlapping links and cycles
  are rejected.
- Use **Leg-wise** or **Hybrid** exit mode for leg exit conditions. **Overall** ignores them. An overall
  exit, a triggered daily limit, or the scheduled exit halts entries for the session. Choosing
  **Close all remaining legs** also closes unrelated open legs and prevents further replacements.
- If a required entry condition is false or unavailable, the affected entry waits. A linked initial entry or
  linked re-entry waits for both legs. A comparison with missing input is unknown; another rule in a matching
  `ANY` group can still trigger the exit. Empty condition groups are optional, and disabled exit modes ignore
  their condition rules. The journal reports unavailable configured condition inputs as informational waiting
  messages, while independent exits and scheduled closures continue.
- A missing open-position mark makes P&L unavailable. If a daily loss or target is enabled, new entries wait
  for P&L and the journal explains why; if both limits are disabled, missing daily P&L alone does not block
  an otherwise eligible entry. An unavailable configured overall exit also blocks new entries, except before
  the first fill when entry-premium P&L percentage is the only unavailable input affecting the exit. Missing
  marks remain visible as data-quality issues, and P&L-based conditions cannot be evaluated from missing values.
- A missing next-bar opening price fails the run rather than fabricating a fill. Open exposure at session end
  or carried into the next session also fails. Simulated signals and fills are separate journal fields;
  neither is a broker order. Fees apply per fill and adverse slippage applies to simulated fill prices.
- Checkpoint replay reuses a committed execution result instead of filling the same order twice. The current
  adapter does not model live order acknowledgements, partial fills, liquidity, broker rejection, or atomic
  execution across legs.

#### Review references and remaining coverage

The implementation is in [option_strategy.py](strategy_engine/option_strategy.py),
[definitions.py](strategy_engine/definitions.py), and [simulation.py](strategy_engine/simulation.py). The
builder controls are in [strategy-builder.js](chain_viewer/strategy-builder.js). Focused lifecycle and
checkpoint examples are exercised in [test_options_builder.py](../../tests/test_options_builder.py), and the
link editor is covered in [strategy-builder.test.js](chain_viewer/tests/strategy-builder.test.js).

Start with `test_chain_advances_after_fills_and_repeats_only_the_last_stage`,
`test_auto_renew_reselects_delta_contract_and_reuses_conditions`,
`test_linked_follower_independently_renews_until_leader_triggers`, and
`test_linked_either_exit_closes_both_without_renewal`. From the repository root, run the focused cases with:

```powershell
.\.venv\Scripts\python.exe -m pytest tests\test_options_builder.py -q -k "linked or renew or replacement or chain"
```

The linked-order cancellation tests inject pending orders into the execution snapshot passed to the strategy;
the current simulation adapter does not emit pending open orders after processing an event. A real broker
integration needs separate end-to-end tests for delayed acknowledgement, cancellation races, partial fills,
rejection, and recovery.
`test_linked_leg_lifecycle_runs_through_http` covers saving and running one-way renewal and either-leg exit
through the HTTP endpoints. It does not cover every follower policy or replacement configuration. Browser
inspection has not verified populated simulated-order rows against a real run.

### Markdown research strategy

Start `md-regime-v1` through `POST /api/research-runs` using NIFTY and five-minute candles. The viewer no
longer has a separate form for starting research runs, but it can display and resume existing journals.

The research strategy evaluates bullish/bearish/neutral conditions, two-bar confirmation, invalidation, and
volatility using the existing engine's implementation assumptions. It is not an options definition and does not
create option legs or place orders. The built-in strategy remains available after restart.

`MarkdownRegimeStrategy` uses the existing `ResearchRunner` and historical HTTP event API. A `historical_regime`
stream uses the existing replay's observation/indicator preparation, with no optional futures, VIX or PCR/OI.
Both the strategy and legacy classifier replay call the same `RegimeClassifier.evaluate` and `Stabilizer`;
there is no second implementation of the regime rules. The CLI's existing `run` command remains candle-audit only.

Warm-up uses up to 30 calendar days of saved prior history, requiring at least 100 valid bars and a valid
previous session. Earlier warm-up events are explicitly journaled before the selected date range. They update
confirmation state but never produce selected-period research signals. Missing data remains invalid and visible.
If the range exceeds available warm-up, affected decisions stay UNCERTAIN instead of inventing data.
The UI reports warm-up and selected-period counts separately.

Every event, indicator input, data assessment, decision and confirmation checkpoint persists in the same SQLite
research journal. Pause/restart/resume restores the pending confirmation count without duplicate events.
Regime, confirmation, volatility and research-signal columns appear in the decision journal. No execution
adapter or order operation is enabled for this strategy.

Select **Use sample in Market Regime Replay** to load NIFTY, five-minute candles, and **Spot-only V1**.
Choose historical dates, select **Check data**, then **Run replay**. Previous-session candles and at least
100 valid warm-up bars are required. No test date or synthetic market prices are supplied by the sample.
This optional comparison view is separate from the shared runner and does not create a research run.

Spot-only V1 sends `spot_only=1` to `GET /api/market-regime`. It does not load futures, VIX or option-chain data,
and its saved availability checks are isolated from context-enabled checks. Choose **Available optional context**
to restore the existing replay. Replay results can be downloaded as JSON; no order-execution journal or trading
P&L is created by this reference.

The MD gives initial trend ADX >20 and a hysteresis example >22; the engine uses >22. It also uses a 2-to-12 ATR
range-width filter, two consecutive higher/lower structure bars, and an ATR-only EXTREME threshold >2.5.
These additional choices are displayed as experimental implementation assumptions, not claimed MD defaults.
Optional contexts and live feed freshness are outside the sample. Real trade eligibility remains false.

### Run from the viewer

After active downloads finish, restart the viewer and refresh the browser. Open **Strategy Runner**, then use
the **Saved runs and journal** section. The legacy mark-to-market form and its JavaScript
module have been removed; the compatibility HTTP endpoint and Python calculation helpers remain unchanged.

1. Start an options backtest using the form above, or select an existing run. Progress shows committed events,
   completed and partial trading dates, valid/invalid counts, the last event time, and any run failure. The worker continues when you leave the tab;
   journal polling stops while it is hidden.
2. Use **Pause** to finish the current event and save its checkpoint. Wait for the worker to stop, then select
   **Resume saved run** to continue with the original saved configuration, not edited form fields.
3. Choose a saved run to read its journal. **Previous/Next 100 events** navigate bounded journal pages.
   The selector lists the latest 100 runs and any older runs with tracked owners; other older run IDs remain
   accessible through the API or journal CLI.

The viewer runs one managed research job at a time, outside its request handlers. The worker
uses the same `ResearchRunner` as the CLI and processes option events without per-event HTTP connections.
Failures remain in the journal and
are shown in the UI. Viewer instances using the same local journal display tracked runs, their owning process
IDs, and whether an owner is unresponsive. **Stop safely** requests a checkpointed pause, not process
termination; the owner must still be responsive to finish the request. Tracked runs cannot be resumed or
deleted while their owner process is alive. An owner that has exited is cleared when the run is next resumed
or deleted. Saved runs survive a viewer restart and do not automatically resume.

Ownership tracking requires all viewer instances to run this version and use the same local journal.
Older viewers, direct CLI runs, and processes using a different journal are not tracked. Confirm that no
other process owns an untracked recovered run before resuming or deleting it. Host identity uses the computer
name; do not share the journal between computers or rely on it as a distributed execution lease.

UI runs default to `.strategy_research.sqlite` under the option store; the UI displays its full path. To choose
a local, non-synced journal file instead, start the viewer with:

```powershell
.\.venv\Scripts\python.exe -m history_option_data.storage.chain_server --research-journal .\results\strategy-journal.sqlite
```

Additional viewer APIs:

- `GET /api/research-runs` lists saved runs, available research strategies, and the journal path without creating
  an empty journal.
- `POST /api/research-runs` accepts `strategy`, `symbol`, `start`, `end`, and string `interval` to start a new run.
- `GET /api/research-run?run_id=...&after=0&limit=100` reads a consistent checkpoint and decision page.
- `GET /api/research-run-status?run_id=...` returns the job state and progress without the decision page.
- `POST /api/research-decisions` reads, sorts, filters, and paginates the decision journal for one run.
- `POST /api/research-runs/control` accepts `run_id` and `action` (`pause` or `resume`).

The historical HTTP adapter, including CLI replay, uses the viewer's API:

- `POST /api/research-streams` accepts `symbol`, `start`, `end`, and string `interval` (default `"5"`).
- `GET /api/research-stream-event?stream_id=...&after=0` returns `pending`, one `event`, or `complete`.
- `POST /api/research-streams/close` accepts `stream_id` and releases the stream.

Mutations require the viewer's existing loopback host and origin protections. Each stream reads saved candles
in its own process, without using the viewer's shared DuckDB connection. At most two streams remain allocated,
including closing streams whose results are still being collected. Each loader writes its result to a private
temporary directory, which is removed when the stream closes. Closing a stream stops its loader process; viewer
shutdown stops its remaining loaders. An abrupt termination of the viewer does not guarantee cleanup of child
processes or temporary files. An unresponsive temporary filesystem can still delay result collection or cleanup.
Close streams when finished; abandoned stream IDs must be closed through the API. A stream
snapshots its data at load time. Start another stream to see downloads that finish later. Historical ranges must
end before today and span at most 366 calendar days. Scripts embedding the viewer or streams must start them
under an `if __name__ == "__main__":` guard so spawned workers can import the script safely.

An API cursor selects the next event after the committed sequence; the runner rejects gaps, duplicate IDs, and
decreasing event times. Bar timestamps denote completion, not the opening minute. Missing or invalid minutes
produce explicit invalid events with null prices; no prices are fabricated. Short final bars are excluded.
The injected wait function controls pending-data polling and optional event pacing without changing decisions.
The same runner can consume other normalized event APIs, but paper/live behavior has not been implemented or
certified. The source fingerprint covers the complete delivered stream; changes require a new run ID rather
than silently resuming a different dataset.

To run a candle audit from another terminal instead, choose a local, non-synced journal path:

```powershell
.\.venv\Scripts\python.exe -m history_option_data.storage.strategy_engine run --symbol NSE:NIFTY50-INDEX --start 2026-12-21 --end 2026-12-21 --journal .\results\strategy-journal.sqlite --run-id candle-audit-20261221
```

### Persistent, multi-process journal

The [journal](strategy_engine/journal.py) is a SQLite file, separate from data-availability checks. Each
successful event commits its input, decision, updated strategy state, and cursor in one durable transaction.
Every decision records `trade_eligible: false`. Failures are recorded separately and re-raised. An abrupt
process exit retains committed events and discards an unfinished transaction. Restart with the same run ID,
source, strategy version, and configuration to continue after the last committed event without appending
duplicates. A paused or failed run additionally requires `--resume`; a completed run remains complete.
Strategies must keep recoverable state in their returned decision and have no external side effects.

WAL mode permits multiple reader processes while a writer commits. `ResearchJournalReader` opens the file
read-only and never creates a missing journal. Each `report` reads its run checkpoint and paginated decisions
within one consistent database snapshot. Later calls see later commits. Writes are serialized by SQLite;
stale checkpoint writes fail explicitly. Run only one active runner per run ID. This is not a distributed
order-execution ownership or broker-reconciliation mechanism.

Read from another terminal or process, even when the runner is stopped and the server is unavailable:

```powershell
.\.venv\Scripts\python.exe -m history_option_data.storage.strategy_engine journal --journal .\results\strategy-journal.sqlite --run-id candle-audit-20261221 --after 0 --limit 100
```

Use the last returned event sequence as `--after` for the next page. Keep the SQLite database on a local disk:
WAL does not support readers on different machines through a network share. Do not copy just the main file
while it is active; its `-wal` and `-shm` sidecars may be required. Use SQLite's backup facility for a live copy.
Approved trading-rule defaults, regime-based option entry conditions, paper/live execution, partial brokerage fills,
broker reconciliation, and real-order recovery remain separate implementation gates. The builder's example
reset and historical simulation do not certify these capabilities. No server restart or real order placement
is required to read an existing journal through the journal CLI.

By default, the viewer reads and downloads option data under `LOCAL_RESULTS_DIR\contracts\expiry-data` and underlying
candles under `LOCAL_RESULTS_DIR\local_runner\history`, using `LOCAL_RESULTS_DIR` from `local.settings.json`.
As with the local runner, a shell environment value takes precedence; if neither is set, the runner's default
results directory is used: an existing legacy OneDrive results folder, then `oidata/results` in the
`OneDriveCommercial` folder, then `results/` in the repository. Use `--store` and `--underlying` to override either directory.
Select a symbol and an inclusive trading-date range, then select **Check availability** or **Queue download**.
The **Downloader** tab keeps downloads and availability checks separate from the **Option Chain Viewer** tab.
Select **Retry missing candle data and Greeks** to inspect saved contracts for missing OHLC, volume, open interest,
and option Greek values. For each selected day, the check includes expiries from that day through 99 days later.
Active expiries are included only when enabled in the download configuration. All listed contracts for each eligible
expiry are checked, including missing files. Zero is a valid value. Saved underlying timestamps identify suspected
missing candles, not confirmed errors: an option may not have traded or existed at every underlying candle time.
If underlying data is unavailable, timestamp coverage is unknown; an incomplete reference can miss gaps.
When no candles are saved in the selected range and the reference is unavailable, the details report that absence;
use **Force retry unchanged gaps and no-data results** to request the range again.

The **Contract download details** table records each contract API attempt or skipped fetch with its India-time timestamp,
API, requested range, response status and reason. Filter and sort across all pages for the selected job. Older attempts
without recorded timestamps appear as `not recorded`; they cannot be reconstructed. **Missing-data details** retains
the missing fields, suspected counts and examples, reference availability, and processing status. Its header filters
and sorting also apply across all pages.

The queue shows failed option API attempts, including attempts that succeeded on a later retry, and unresolved failed
contracts separately. Select a job ID to view its details. For a finished job, **Retry failed** creates a linked job
targeting only the unresolved contracts; it does not rerun discovery or underlying downloads. The original job's
details remain unchanged. Targets and their progress survive pauses and restarts, and a successful retry removes the
contract from the unresolved count for its earlier jobs. Discovery and underlying failures need a new download.
Option API discovery outcomes are recorded for new attempts only. Counts with missing or interrupted outcomes are shown as a minimum;
underlying and index-history API calls are not counted.

**After download check** compares returned non-null candle values and timestamps with the saved file. For options, it
also reports whether the saved rows for all returned timestamps have all, some, or none of the five Greek fields
(implied volatility, delta, gamma, theta, and vega). Zero is a valid value. It includes values preserved from earlier
downloads. Active History chunks are checked as each is saved, so their results remain visible if a later request
fails or is interrupted. Expired F&O attempts for the same contract share the result across returned chunks; futures
show Greeks as not applicable. Older checks remain unchanged. The check makes no additional broker call and does not
establish whether the broker returned every expected candle.
Missing files, failed downloads, and unfinished requested ranges are retried even when saved candles exist.
Recorded broker `no_data` results are skipped unless forced. A retry
that produces no improvement, including an expired-contract `no_data` response, records the unchanged gaps for the
selected date range. Later ordinary retries skip them until the gaps or date range change. A failed request does not
establish that result. Select **Force retry unchanged gaps and no-data results** to try them again.

Incomplete active downloads and retries for missing active candle data use the History API. Active History has no
historical Greeks. During gap retries, active options with missing Greeks are then retried using the expired F&O API
with `include_greeks=1`; Fyers documents this API for expired contracts only, so active requests may fail or return no
Greeks. A failed Greek retry does not remove candles already saved by History. Empty or failed active Greek requests
are reported as failures. Returned non-null values replace matching saved values. Candles and values absent from the
response remain saved. Retry choices and contract details persist across
pause, resume, and restart.
The date pickers disable weekends and holidays listed in `MarketCalendar.NSE_HOLIDAYS`; typed dates are checked too.
That list has incomplete coverage outside 2024-2026 and does not account for special weekend trading sessions.
Dates within a selected range can include non-trading days.
The download symbol list includes saved symbols and `WATCHLIST_SYMBOLS`, so configured symbols can be downloaded
before they have saved option candles. When configured as `INDIAVIX`, India VIX (`NSE:INDIAVIX-INDEX`) downloads only Fyers index
candles into the underlying cache; it does not request expiries, contracts, or Greeks. Its availability check reads saved
candles without contacting the broker. A day with saved candles is not necessarily complete. India VIX history calls
are not included in the queue's option-history broker-call counts.
Both symbol lists put NIFTY first, BANKNIFTY second, then other symbols alphabetically. The first available symbol
is selected initially; an existing selection is preserved when the lists refresh.
The end date must be before today for a download, and a range can span at most 3,660 days.
Configure local Fyers authentication as for the local runner.
The viewer and downloader use the same selected directories.
The viewer and runner read defaults from [download-config.json](../../download-config.json) and apply saved user
overrides from the Git-ignored `download-config.user.json`. Configure limits and parallel contract workers as
described in [Local Fyers call limits](../../local_runner/README.md#local-fyers-call-limits).
To view or update these values, open the top-right menu on the **Downloader** tab and select **Download configuration**. Each field has
a help button. Saves and resets are serialized across viewer processes that use the same settings file. The viewer
validates changes before saving; if another process changes the file while the dialog
is open, reopen the dialog before saving. **Reset to defaults** immediately removes saved overrides and discards
unsaved edits without changing the defaults file. New jobs use the updated settings. Shared limits and timeouts apply to
subsequent calls; viewer job capacity changes and worker-pool increases require a restart after active jobs finish.
After upgrading to user overrides, restart the viewer after active jobs finish before changing settings; older viewer
processes write directly to the defaults file.
Changing **Include active expiries** clears displayed availability in open viewer tabs; select **Check availability**
to refresh it. Tabs refresh saved settings during queue polling and before submitting a download.
The date-selected viewer overrides expiry filters, and its retry checkboxes override the retry defaults per job.
For expired contracts, date-selected downloads extend the configured contract-history window when needed to include
selected trading dates up to expiry. Longer ranges are split into requests of at most 100 calendar days.

In the viewer, choose a symbol and Day to list expiries with saved option candles on that day. Expiry day is included,
but expired contracts and futures-only data are not. Days come from all eligible expiries, not just the selected expiry.
Days are listed newest first. A valid selected day is kept when data refreshes; otherwise the newest day is selected.
Changing the day selects its nearest available expiry. You can then choose a later expiry from the list.
The first scan can take time for large saved histories; download queue controls remain available while it runs.
During downloads, the most recent completed index remains available while a new scan runs. Newly saved days and
expiries can appear on a later refresh.

Availability checks each calendar day's expiry window from that date through date + 99 days, inclusive.
By default, it excludes expiries on or after today. Set `enable_non_expired_expiries` to `true` in
[download-config.json](../../download-config.json) to include active expiries. It combines saved discovery with
missing historical expiries from Fyers and, when enabled, currently listed active expiries from the public NSE F&O
symbol master. It shows one row per selected date and expiry, with underlying candles, the number
of option contracts saved for that date, and Greek availability. A row is `complete` when every contract in its saved
option list has candles for that date, `partial` when some data exists but the contract list or candles are incomplete,
and `not downloaded` when no option candles are saved for that date. `complete` does not guarantee every minute.
The Greek availability count defaults to the ATM strike plus 20 available strikes on each side, configurable in the
viewer. For each option candle it uses the underlying candle at the same time and the strikes observed by that time
for the same expiry and option side. A contract is counted without Greeks when an in-range candle lacks any Greek;
missing Greeks outside the range are ignored. If an option candle has no matching underlying candle or its strike
cannot be determined, the ATM window is incomplete. Contracts without any known in-range candles are excluded from
Greek counts; an in-range contract with unchecked candles is shown as unknown unless an in-range missing Greek is
already known. The strike count affects availability checks only, not the contracts downloaded or retried.
**No improvement after retry** and **Greeks not provided** are subsets of the options without Greeks count:
the first reflects an unchanged saved gap in the recorded retry range, and the second identifies gaps from the
active History source. Both counts use the same ATM window as Greek availability.
Discovery runs in the background without downloading candles or changing saved
expiry metadata; Fyers authentication is required when historical discovery is missing. A discovery failure is
reported as an error. Currently listed active contracts may not have existed on the selected trading date.
`available` requires known discovery coverage and
no missing expected expiry or observed Greek values, but does not prove that every contract or minute is present.
`incomplete` indicates observed data with missing components, Greeks or discovery coverage;
`unknown` means no data was observed.

The queue persists with the option store. Up to 20 jobs for different underlying symbols can run concurrently;
jobs targeting the same underlying wait for each other to protect saved data. They share the local Fyers call limits.
Running jobs resume after an unexpected server interruption; paused jobs stay paused until resumed, and terminated
jobs do not restart. Submitting the same symbol, dates, and retry options
returns the existing unfinished job. Resume a paused job from the queue, or wait for a terminating job to finish
before submitting it again. Pause and terminate take effect between broker
operations; an in-flight call must return first. Saved data is retained. The queue displays the current stage and
the number of option-history broker calls attempted. During contract downloads, it also shows the current expiry and
processed, total, and failed contract counts. Counts include futures and no-data results. Availability rows for the
running expiry show progress alongside the saved-data status. After an availability check, the table refreshes from
local files during downloads and when jobs stop, without repeating expiry discovery. Queueing a download without an
availability check starts a local-only check; use **Check availability** to discover missing expiries.

Local HTTP diagnostics are appended to `logs/http_requests.log` under the local results directory.
Each request has a `status=started` line and an outcome line with the same `request_id`.
`admission_ms` measures shared Fyers slot admission, including rate/concurrency waits and call reporting;
`ms` measures HTTP execution separately. `admission_ms=not-tracked` means the request has no shared Fyers slot.
Outcome lines distinguish connect, read, TLS, proxy and connection failures by exception type. Responses record
the HTTP status, broker `s/code/message`, response size, time to response headers, and numeric `Retry-After`.
HTTP failures (status 400 or higher) and broker JSON errors (`s=error`, including HTTP 200) also save their full
response body in `logs/http_responses/<request_id>.body`. The outcome line links the file with `response_file`
and indicates whether credentials were redacted with `response_redacted`. Body bytes, including non-JSON errors,
are preserved without truncation except for credential redaction; these are Requests-decoded bodies, not raw wire data.
Successful candle responses are not duplicated. A timeout without a completed response has no body to save.
Streaming requests are not consumed and report `response_file=not-captured` on HTTP failure.
Save errors are reported in the application log and as `response_file=save-failed`, without changing the HTTP outcome.
Request headers, request bodies and raw exception text are not logged.
These measurements locate the failure stage, but cannot prove whether a read timeout originates
at Fyers or along the network path. Existing logs are unchanged; restart after active work finishes to load this code.

The queue also shows each job's calls by execution date and totals across all jobs, using Asia/Kolkata time.
The dates are when calls were attempted, not the historical trading dates being downloaded. After a rate-limit slot
is granted, calls are recorded immediately before the four option-history broker methods (`expiry_dates`,
`history_underlying_symbols`, `fno_historical_data`, and
`history`), including attempts that fail. Other operations, such as underlying-candle sync, active-contract discovery,
and availability checks, are not included. Older call totals remain visible as **Unknown date** because their execution
dates were not recorded; older totals counted successful calls only.
The expiry plan lists each discovered expiry after the discovery stage, including pending, running, processed, failed,
and previously processed entries. Use **Processing status** to filter the plan; the selection remains active during
automatic refreshes. A processed expiry can include no-data contracts, so consult availability for saved
candles. The plan is stored with its job; jobs created before this feature do not have recorded expiry details.
Its store and underlying directories are locked against other viewer queues and local-runner downloads. Stop the
viewer before running a local download that uses either directory.
Locks are stored outside the results folders, under `%LOCALAPPDATA%\azure-market-data-fetcher\download-locks` on
Windows (the system temporary directory on other platforms). Each resolved data-directory path identifies its lock.
The lock stays held while the queue is open and is released when it closes; the local lock file remains for reuse.
This avoids holding `.option-download.lock` files open inside OneDrive. The queue database still resides in the
option store, so this change does not guarantee that OneDrive can sync every file while the viewer is open.
When upgrading, stop all older viewer and local-runner processes before using the new version because their locks
use the old location. Existing `.option-download.lock` files can be removed after those processes have stopped;
the new version does not delete them automatically.
Underlying partition writes replace existing files only after the new file is complete. A corrupt local partition is
reported as an error rather than treated as empty.

The downloader selects eligible expiries from **From** through **To + 99 calendar days**, inclusive, with no fixed
expiry count. By default only expiries before today are included. Expired contracts use Fyers' expired-contract
APIs and their configured history windows. When enabled, active contracts, including those expiring today, come from the current NSE F&O symbol master and use the regular
History API for the selected past trading dates. Requests longer than 100 days are split.
Active discovery is saved separately with its as-of date and refreshed on subsequent downloads; it does not mark
future dates as covered by expired-contract discovery.

The regular History API provides OHLC, volume and OI, but no historical Greeks. Those Greek fields are saved as
null, shown as unavailable by Check availability, and displayed without fabricated values in the chain.
Contract lists record the History source so the local Greeks report does not count nullable fields as fetched Greeks.
An active contract may not have existed on the selected trading day. NSE active-contract discovery is supported;
other exchanges produce an explicit error. A completed job means the download stages finished, not that every
expiry, contract, minute or Greek is present.

## Run historical strategies

The compatibility API calculates historical mark-to-market P&L from saved option candles. Select a saved symbol,
trading day and expiry, choose an entry and end time on that day, and add one or more call or put legs. Each leg
specifies buy or sell, a positive quantity in units, and a fixed strike or an `ATM`, `ATM+1`, `OTM1` or `ITM1` selector.
The expiry list contains expiries with saved option candles for the selected symbol and trading day.
Selectors use the latest underlying price and traded strikes at or before entry. Delta-based selectors are not
available in the runner.

Each leg enters on its first candle at or after the requested entry time using that candle's open or close, as selected.
The result starts once every leg has entered and ends at the selected end time, inclusive. The calculation rejects a
missing entry price and omits minutes without a close for every leg. It does not place orders or include transaction
costs, slippage or lot-size conversions.

Add optional entry conditions to each leg and combine nested groups with all (AND) or any (OR). Rules support time,
strategy P&L amount or percentage, the candidate leg's signed delta, net delta of open legs, and expiry PCR. P&L
percentage uses either the absolute entry premium of open legs or user-entered capital. Net delta includes signed
quantities. P&L and net delta use only legs open before the signal candle.

A condition uses the completed candle and enters the selected contract on its next available candle, using the
selected open or close price. The strike is fixed when the signal occurs. A leg without conditions enters on its first
available candle at or after the requested entry time. In a conditional run, P&L includes legs as they enter; the
result lists each leg's signal, entry and skipped missing-data minutes. Missing inputs do not trigger rules.
PCR is put OI divided by call OI for contracts observed so far that day in the selected expiry. It is unavailable
unless all those contracts have OI for the signal minute; this does not prove that the saved chain is complete.
Delta rules use the signal minute's own Greek values and never carry a previous delta forward. Indicator rules are not
yet supported.

## Invariants

- The store places expiry-date JSON, contract-list JSON, and contract history under its configured output directory. The configuration default is `results/contracts/expiry-data`. [store.py:OptionDataStore.__init__] [store.py:OptionDataStore.expiry_dates_file] [store.py:OptionDataStore.contracts_file] [store.py:OptionDataStore.history_folder] [models/config.py:HistoryOptionDataConfig.output_dir]
- `OptionDataReader` reads option candles from the store's history folders and requires an `underlying_dir` to read underlying candles. [duckdb_reader.py:OptionDataReader._candles] [duckdb_reader.py:OptionDataReader._underlying]
- `LotSizeStore.ensure` leaves an existing lot-size file unchanged; when no dated-table rows are available it asks the Fyers master callback for a current value. [lot_size.py:LotSizeStore.ensure]
- The reader retains at most `CACHED_DAYS` day entries in its in-memory caches. [duckdb_reader.py:CACHED_DAYS] [duckdb_reader.py:OptionDataReader._evict]

## Side Effects

- Downloaded option candles are written as local Parquet files under the configured store directory. The output path is supplied through `HistoryOptionDataConfig.output_dir`; the default is `results/contracts/expiry-data`. [steps/contract_candles_step.py:ContractCandlesStep._download_contract] [store.py:OptionDataStore.save_candles] [models/config.py:HistoryOptionDataConfig.output_dir]
- Expiry dates, contract lists, and manifests are written as local JSON; the shared writer creates parent directories. [store.py:OptionDataStore.save_expiry_dates] [store.py:OptionDataStore.save_contracts] [manifest.py:ExpiryManifest.save] [layout.py:write_json]
- Lot-size data is saved as local Parquet under `LOCAL_RESULTS_DIR/lot-sizes` or `results/lot-sizes`; the fallback may call the Fyers symbol master. [lot_size.py:default_lot_size_dir] [lot_size.py:LotSizeStore.ensure] [lot_size.py:_master_lot_size]
- Snapshot methods write local Parquet files. [duckdb_reader.py:OptionDataReader.save_chain_snapshot] [duckdb_reader.py:OptionDataReader.save_day_snapshots]
- `serve` binds an HTTP server to `127.0.0.1`, can open the browser, and serves the bundled page (`chain_viewer/index.html` and `style.css`, plus the ES modules `main.js`, `shared.js`, `chain.js`, `downloader.js`, `strategy-builder.js`, `research-runner.js` and `regime.js`, all under `/static/`) and JSON routes. Compatibility API validation lives in `strategy_request.py` and the background availability and selector scans in `chain_jobs.py`. [chain_server.py:serve] [chain_server.py:make_handler] [strategy_request.py:StrategyWindow] [strategy_request.py:parse_legs] [chain_jobs.py:AvailabilityChecks] [chain_jobs.py:SelectorScans]

## R2/S3 and Local Output Boundary

No R2/S3 client or upload operation appears in the source files within this assigned package scope. This is a bounded finding, not a claim about the rest of the repository. The confirmed option-history output is a local Parquet write from the downloaded API response; underlying candle synchronization is delegated to the injected source, so its storage or any later upload is outside this package's implementation. [steps/contract_candles_step.py:ContractCandlesStep._download_contract] [store.py:OptionDataStore.save_candles] [steps/underlying_candles_step.py:UnderlyingCandlesStep.run] [clients/interfaces.py:UnderlyingCandleSource.sync]

## Verification

- Run: `python -m pytest tests/ -q`
