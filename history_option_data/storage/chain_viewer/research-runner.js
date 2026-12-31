import { $, api, post, fillSymbols } from "/static/shared.js";
import { column, createServerTable, paginateTable, preserveTableScroll } from "/static/data-table.js";
import { bindTabs, renderPositionView } from "/static/position-view.js";

function strategyName(run) {
  return run.profile?.configuration?.name || run.profile?.strategy || "Unknown strategy";
}

class ResearchRunnerViewer {
  constructor() {
    this.form = $("research-form");
    this.selected = "";
    this.run = null;
    this.rows = [];
    this.after = 0;
    this.previous = [];
    this.ticket = 0;
    this.busy = false;
    this.ready = false;
    this.active = false;
    this.watching = false;
    this.bar = null;
    this.series = [];
    this.seriesKey = "";
    this.excluded = new Set();
    this.simulationRows = {};
    this.timer = null;
    this.strategies = [];
    this.savedStrategies = [];
    this.savedStrategiesReady = false;
    this.savedStrategiesTicket = 0;
    this.journalTable = createServerTable({
      id: "research-journal-table", scopeKey: "run_id", sort: "sequence", order: "asc", preserveScroll: true,
      columns: [
        column("sequence", "Event"), column("as_of", "Event time"),
        column("kind", "Kind"), column("quality", "Data quality"),
        column("close", "Close"), column("action", "Decision"),
        column("reason", "Reason"), column("state", "Saved strategy state"),
        column("candidate", "Candidate"), column("direction", "Regime"),
        column("confirmation", "Confirmation"), column("volatility", "Volatility"),
        column("signal", "Research signal"), column("pnl", "Simulated P&L INR"),
        column("permission", "Trading"),
      ],
      fetchRows: params => post("research-decisions", params),
      onMessage: message => { $("research-journal-message").textContent = message; },
      label: "decision", empty: "No matching decision journal records.", noSelection: "No run selected.",
    });
    this.savedForm = $("saved-backtest-form");
    this.savedForm.onsubmit = event => {
      event.preventDefault();
      if (this.busy || !this.savedStrategiesReady || !this.savedForm.reportValidity()) return;
      this.mutate("strategy-backtests", {
        strategy_id: $("saved-backtest-strategy").value,
        start: $("saved-backtest-start").value, end: $("saved-backtest-end").value,
        interval: Number($("saved-backtest-interval").value),
        entry_time: $("saved-backtest-entry-time").value, exit_time: $("saved-backtest-exit-time").value,
      });
    };
    $("saved-backtest-strategy").onchange = () => this.setSavedSettings();
    this.form.onsubmit = event => {
      event.preventDefault();
      if (this.busy || !this.ready || !this.form.reportValidity()) return;
      this.mutate("research-runs", {
        strategy: $("research-strategy").value, symbol: $("research-symbol").value,
        start: $("research-start").value, end: $("research-end").value,
        interval: $("research-interval").value,
      });
    };
    $("research-reset").onclick = () => {
      this.form.reset();
      this.describe();
    };
    $("research-strategy").onchange = () => this.describe();
    $("research-run").onchange = () => {
      this.selected = $("research-run").value;
      this.after = 0;
      this.previous = [];
      this.bar = null;
      this.series = [];
      this.seriesKey = "";
      this.excluded.clear();
      this.clearReport();
      this.journalTable("");
      this.refresh();
    };
    $("pv-bar").oninput = () => {
      this.bar = Number($("pv-bar").value);
      this.drawPositions();
    };
    for (const id of ["pv-rate", "pv-iv", "pv-days"]) $(id).oninput = () => this.drawPositions();
    bindTabs($("research-position-view"));
    $("research-refresh").onclick = () => {
      this.loadSavedStrategies();
      this.refresh();
    };
    for (const action of ["pause", "resume"]) {
      $(`research-${action}`).onclick = () => {
        if (!this.busy && this.selected) {
          this.mutate("research-runs/control", { run_id: this.selected, action });
        }
      };
    }
    $("research-delete").onclick = () => this.deleteRun();
    $("research-next").onclick = () => {
      if (!this.rows.length) return;
      this.previous.push(this.after);
      this.after = this.rows.at(-1).event.sequence;
      this.bar = null;
      this.clearReport();
      this.refresh();
    };
    $("research-previous").onclick = () => {
      if (!this.previous.length) return;
      this.after = this.previous.pop();
      this.bar = null;
      this.clearReport();
      this.refresh();
    };
  }

  describe() {
    $("research-description").textContent =
      this.strategies.find(item => item.id === $("research-strategy").value)?.description ?? "";
  }

  controls() {
    $("research-start-run").disabled = !this.ready || this.busy ||
      !$("research-symbol").value || !$("research-strategy").value;
    $("research-reset").disabled = !this.ready || this.busy;
    $("research-strategy").disabled = !this.ready || this.busy;
    $("research-symbol").disabled = !this.ready || this.busy;
    $("research-run").disabled = this.busy || !$("research-run").options.length;
    $("research-refresh").disabled = this.busy;
    $("research-pause").disabled = this.busy || !this.run?.worker_active ||
      this.run.state !== "running" || this.run.pausing;
    $("research-resume").disabled = this.busy || !this.run || this.run.worker_active ||
      this.run.state === "complete";
    $("research-previous").disabled = this.busy || !this.previous.length;
    $("research-delete").disabled = this.busy || !this.run || this.run.worker_active;
    $("research-next").disabled = this.busy || this.rows.length !== 100 ||
      this.rows.at(-1).event.sequence >= this.run?.cursor;
    $("saved-backtest-strategy").disabled = this.busy || !this.savedStrategiesReady;
    for (const id of ["saved-backtest-interval", "saved-backtest-entry-time", "saved-backtest-exit-time"]) {
      $(id).disabled = this.busy || !this.savedStrategiesReady || !$("saved-backtest-strategy").value;
    }
    $("saved-backtest-start-run").disabled = this.busy || !this.savedStrategiesReady ||
      !$("saved-backtest-strategy").value;
  }

  clearReport({ keepTables = false } = {}) {
    this.run = null;
    this.rows = [];
    $("research-position-view").hidden = true;
    $("research-progress").textContent = "";
    $("research-profile").textContent = "";
    $("research-simulation").textContent = "";
    $("research-regime").textContent = "";
    $("research-page").textContent = "";
    if (!keepTables) {
      this.simulationRows = {};
      for (const id of ["research-orders-table", "research-fills-table"]) {
        const table = $(id);
        if (window.jQuery?.fn.bootstrapTable && window.jQuery(table).data("bootstrap.table")) {
          window.jQuery(table).bootstrapTable("destroy");
        }
        table.replaceChildren();
      }
    }
    this.controls();
  }

  updateSimulationTable(id, options) {
    const table = $(id), rows = JSON.stringify(options.data);
    if (this.simulationRows[id] === rows) return;
    if (window.jQuery?.fn.bootstrapTable && window.jQuery(table).data("bootstrap.table")) {
      preserveTableScroll(table, () => window.jQuery(table).bootstrapTable("load", {
        rows: options.data, fixedScroll: true,
      }));
    } else {
      paginateTable(table, options);
    }
    this.simulationRows[id] = rows;
  }

  activate() {
    this.active = true;
    this.loadSavedStrategies();
    this.refresh();
  }

  async loadSavedStrategies() {
    const mine = ++this.savedStrategiesTicket;
    this.savedStrategiesReady = false;
    this.controls();
    try {
      const catalogue = await api("strategy-definitions");
      if (mine !== this.savedStrategiesTicket) return;
      const select = $("saved-backtest-strategy"), previous = select.value;
      const presets = catalogue.presets;
      const validPresets = Array.isArray(presets) && presets.length > 0 &&
        presets.every(item => item && typeof item.id === "string" && item.id &&
          typeof item.definition?.name === "string" && item.definition.name) &&
        new Set(presets.map(item => item.id)).size === presets.length;
      const saved = catalogue.definitions.map(item => ({ ...item, key: `saved:${item.id}` }));
      const predefined = validPresets ? presets.map(item => ({ ...item, key: `preset:${item.id}` })) : [];
      this.savedStrategies = [...saved, ...predefined];
      const groups = [];
      for (const [label, items] of [["Saved strategies", saved], ["Predefined strategies", predefined]]) {
        if (!items.length) continue;
        const group = document.createElement("optgroup");
        group.label = label;
        group.replaceChildren(...items.map(item => new window.Option(
          item.revision === undefined ? item.definition.name : `${item.definition.name} (revision ${item.revision})`,
          item.key)));
        groups.push(group);
      }
      select.replaceChildren(...groups);
      if (this.savedStrategies.some(item => item.key === previous)) select.value = previous;
      if (!previous || select.value !== previous) this.setSavedSettings();
      this.savedStrategiesReady = true;
      $("saved-backtest-preset-status").textContent = validPresets ? ""
        : "Predefined strategies are unavailable or incomplete. Restart the viewer after active downloads finish.";
      $("saved-backtest-message").textContent = this.savedStrategies.length
        ? "" : "No saved options strategies. Save one in Strategy Builder first.";
    } catch (error) {
      if (mine !== this.savedStrategiesTicket) return;
      this.savedStrategiesReady = false;
      $("saved-backtest-message").textContent = `Unable to load saved strategies: ${error.message}.`;
    } finally {
      if (mine === this.savedStrategiesTicket) this.controls();
    }
  }

  setSavedSettings() {
    const selected = $("saved-backtest-strategy").value;
    const saved = this.savedStrategies.find(item => item.key === selected);
    $("saved-backtest-interval").value = saved ? String(saved.definition.interval) : "";
    $("saved-backtest-entry-time").value = saved?.definition.entry_time ?? "";
    $("saved-backtest-exit-time").value = saved?.definition.exit_time ?? "";
    $("saved-backtest-preset-warning").hidden = !saved || !selected.startsWith("preset:");
    this.controls();
  }

  suspend() {
    this.active = false;
    clearTimeout(this.timer);
  }

  async refresh() {
    if (this.busy) return;
    clearTimeout(this.timer);
    const mine = ++this.ticket;
    $("research-message").textContent = "Loading saved research runs...";
    try {
      const [catalogue, symbols] = await Promise.all([
        api("research-runs"), this.ready ? Promise.resolve(null) : api("market-regime-symbols"),
      ]);
      if (mine !== this.ticket) return;
      this.strategies = catalogue.strategies;
      const strategy = $("research-strategy"), previousStrategy = strategy.value;
      strategy.replaceChildren(...this.strategies.map(item => new window.Option(item.id, item.id)));
      if (this.strategies.some(item => item.id === previousStrategy)) strategy.value = previousStrategy;
      if (symbols !== null) fillSymbols($("research-symbol"), symbols);
      this.describe();
      $("research-journal-path").textContent = catalogue.journal;
      const select = $("research-run");
      select.replaceChildren(...catalogue.runs.map(run => {
        const status = run.state === "running" && !run.worker_active ? "running, no active worker here" : run.state;
        return new window.Option(`${strategyName(run)} - ${run.run_id} (${status}, ${run.cursor} events)`, run.run_id);
      }));
      const activeRun = catalogue.runs.find(run => run.worker_active);
      $("research-active").textContent = activeRun
        ? `Active strategy: ${strategyName(activeRun)} (${activeRun.run_id}).`
        : "No strategy is actively running on this server.";
      const selected = catalogue.runs.some(run => run.run_id === this.selected)
        ? this.selected : catalogue.runs[0]?.run_id ?? "";
      if (selected !== this.selected) {
        this.after = 0;
        this.previous = [];
        this.clearReport();
      }
      this.selected = selected;
      select.value = this.selected;
      this.ready = true;
      if (this.selected) {
        const report = await api("research-run", { run_id: this.selected, after: this.after, limit: 100 });
        if (mine !== this.ticket) return;
        this.render(report);
      } else {
        this.clearReport();
        this.journalTable("");
      }
      $("research-message").textContent = this.selected
        ? "Journal loaded. Trading remains disabled." : "No saved research runs. Load a strategy, select dates and start a research run.";
      if (this.active && (this.run?.state === "running" || catalogue.runs.some(run => run.worker_active))) {
        this.watching = true;
        this.timer = setTimeout(() => this.refresh(), 1000);
      } else {
        this.watching = false;
      }
    } catch (error) {
      if (mine !== this.ticket) return;
      this.clearReport();
      this.journalTable("");
      $("research-active").textContent = "";
      this.ready = false;
      const restart = error.message.includes("unknown path")
        ? " Restart the viewer after active downloads finish." : "";
      $("research-message").textContent = `Unable to load research runner: ${error.message}.${restart}`;
      // A transient failure must not leave a running run looking frozen.
      if (this.active && this.watching) this.timer = setTimeout(() => this.refresh(), 3000);
    } finally {
      if (mine === this.ticket) this.controls();
    }
  }

  render(report) {
    this.clearReport({ keepTables: Boolean(report.run.strategy_state.execution?.positions) });
    this.run = report.run;
    this.rows = report.decisions;
    const run = this.run, state = run.strategy_state, source = run.profile.source;
    const status = run.pausing ? "pausing" : run.state;
    const error = run.error || run.worker_error;
    $("research-progress").textContent =
      `State: ${status}; processed: ${run.cursor}; valid: ${state.valid ?? "-"}; invalid: ${state.invalid ?? "-"}; ` +
      `last event: ${run.last_as_of ?? "-"}.` +
      (run.state === "running" && !run.worker_active ? " No worker on this server; confirm ownership before resuming." : "") +
      (error ? ` Error: ${error}` : "");
    $("research-profile").textContent = `Saved configuration: ${run.profile.strategy} v${run.profile.version}; ` +
      `${source.symbol}; ${source.start} to ${source.end}; ${source.interval} minute(s); ` +
      (run.profile.execution === "simulated" ? "simulated execution only." : "execution disabled.");
    if (state.last_regime) {
      const regime = state.last_regime;
      $("research-regime").textContent = `Markdown strategy: ${regime.direction} (${regime.direction_status}); ` +
        `volatility: ${regime.volatility}; research signals: ${state.research_signals}; ` +
        `selected-period candles: ${state.selected_events}; historical warm-up candles: ${state.warmup_events}. No orders are placed.`;
    }
    if (state.execution?.positions) {
      const execution = state.execution;
      $("research-simulation").textContent =
        `Simulation: ${run.profile.configuration.name}; P&L after fees/slippage (INR): ${execution.pnl ?? "unavailable"}; ` +
        `fees: ${execution.costs}; missing-input events: ${state.missing}. ` +
        `Open legs: ${Object.values(execution.positions).filter(position => position.status === "open").length}. ` +
        "Simulated order signals and fills below cover the current journal page; no real orders are placed.";
      this.updateSimulationTable("research-orders-table", {
        data: this.rows.flatMap(({ decision }) => (decision.details?.signals ?? []).map(order => ({
          ...order, status: order.action === "cancel" ? "Simulated cancellation signaled" : "Simulated order signaled",
        }))), escape: true,
        columns: [
          { field: "id", title: "Order" }, { field: "leg_id", title: "Leg" },
          { field: "contract", title: "Contract" }, { field: "action", title: "Action" },
          { field: "status", title: "Status" }, { field: "signal_at", title: "Signal" },
          { field: "quantity", title: "Units" }, { field: "reason", title: "Reason" },
        ],
      });
      this.updateSimulationTable("research-fills-table", {
        data: this.rows.flatMap(({ event }) => event.data.execution?.fills ?? []), escape: true,
        columns: [
          { field: "id", title: "Order" }, { field: "leg_id", title: "Leg" },
          { field: "contract", title: "Contract" }, { field: "action", title: "Action" },
          { field: "status", title: "Status" }, { field: "signal_at", title: "Signal" },
          { field: "filled_at", title: "Executed at" }, { field: "quantity", title: "Units" },
          { field: "price", title: "Fill price" }, { field: "fee", title: "Fees INR" },
          { field: "reason", title: "Reason" },
        ],
      });
    }
    this.journalTable(this.selected);
    $("research-page").textContent = this.rows.length
      ? `Events ${this.rows[0].event.sequence}-${this.rows.at(-1).event.sequence}; ${run.cursor} committed.`
      : `No committed events after ${this.after}.`;
    this.drawPositions();
    this.loadSeries();
  }

  drawPositions() {
    const index = Math.min(this.bar ?? this.rows.length - 1, this.rows.length - 1);
    if (index < 0) return;
    const bar = $("pv-bar");
    bar.max = this.rows.length - 1;
    bar.value = index;
    $("pv-bar-label").textContent = `Event ${this.rows[index].event.sequence} of ${this.run?.cursor ?? "-"}`;
    renderPositionView({
      root: $("research-position-view"), rows: this.rows, series: this.series, index,
      excluded: this.excluded,
      onToggle: (ids, checked) => {
        for (const id of ids) checked ? this.excluded.delete(id) : this.excluded.add(id);
        this.drawPositions();
      },
      scenario: {
        rate: Number($("pv-rate").value || 0) / 100, ivShift: Number($("pv-iv").value || 0),
        daysAhead: Number($("pv-days").value || 0),
      },
    });
  }

  // The whole-run P&L series is fetched only when the run or its progress changes, not on every poll.
  async loadSeries() {
    const key = `${this.selected}:${this.run?.cursor}`;
    if (!this.selected || key === this.seriesKey) return;
    this.seriesKey = key;
    try {
      const { points } = await api("research-run-series", { run_id: this.selected });
      if (key !== this.seriesKey) return;
      this.series = points;
    } catch {
      if (key === this.seriesKey) this.seriesKey = "";
      return;
    }
    this.drawPositions();
  }

  async deleteRun() {
    if (this.busy || !this.run || this.run.worker_active) return;
    if (!window.confirm(`Delete saved run ${this.selected} and its journal? This cannot be undone.`)) return;
    this.busy = true;
    ++this.ticket;
    clearTimeout(this.timer);
    this.controls();
    $("research-message").textContent = "Deleting saved run...";
    let failure;
    try {
      await post("research-runs/delete", { run_id: this.selected });
      this.selected = "";
      this.after = 0;
      this.previous = [];
      this.bar = null;
      this.series = [];
      this.seriesKey = "";
      this.excluded.clear();
      this.clearReport();
    } catch (error) {
      failure = error;
    } finally {
      this.busy = false;
    }
    await this.refresh();
    if (failure) $("research-message").textContent = `Delete failed: ${failure.message}`;
  }

  async mutate(path, body) {
    if (this.busy) return;
    this.busy = true;
    const mine = ++this.ticket;
    clearTimeout(this.timer);
    this.controls();
    const savedBacktest = path === "strategy-backtests";
    const message = savedBacktest ? $("saved-backtest-message") : $("research-message");
    message.textContent = body.action ? `${body.action} requested...`
      : savedBacktest ? "Starting historical backtest..." : "Starting research run...";
    let failure;
    try {
      let payload = body;
      if (savedBacktest) {
        const catalogue = await api("strategy-definitions");
        const preset = body.strategy_id.startsWith("preset:");
        const id = body.strategy_id.slice(preset ? "preset:".length : "saved:".length);
        const strategies = preset ? catalogue.presets : catalogue.definitions;
        if (!Array.isArray(strategies)) throw new Error(preset
          ? "Predefined strategies are unavailable. Restart the viewer after active downloads finish"
          : "Saved strategies are unavailable");
        const strategy = strategies.find(item => item.id === id);
        if (!strategy) throw new Error(preset
          ? "The selected predefined strategy is unavailable. Refresh and select another strategy"
          : "Saved strategy no longer exists. Refresh and select another strategy");
        payload = { definition: { ...strategy.definition, interval: body.interval,
          entry_time: body.entry_time, exit_time: body.exit_time }, start: body.start, end: body.end };
      }
      const report = await post(path, payload);
      if (mine === this.ticket) {
        if (this.selected !== report.run.run_id) {
          this.after = 0;
          this.previous = [];
        }
        this.selected = report.run.run_id;
      }
    } catch (error) {
      failure = error;
    } finally {
      this.busy = false;
    }
    const current = mine === this.ticket;
    await this.refresh();
    if (failure && current) message.textContent =
      `Research request failed: ${failure.message}. Check saved runs before retrying; no order placement is enabled.`;
    else if (savedBacktest && current) message.textContent = "Backtest started. Select its run below to view the journal.";
  }
}

let viewer;
export function initResearch() {
  if (!viewer) viewer = new ResearchRunnerViewer();
  viewer.activate();
}

export function suspendResearch() {
  viewer?.suspend();
}

export function showResearchRun(id) {
  if (!viewer) viewer = new ResearchRunnerViewer();
  ++viewer.ticket;
  viewer.selected = id;
  viewer.after = 0;
  viewer.previous = [];
  viewer.clearReport();
  viewer.journalTable("");
  viewer.activate();
}

export async function loadResearchStrategy(settings) {
  if (!settings?.strategy) throw new Error("Markdown strategy is unavailable. Restart the viewer after active downloads finish");
  if (!viewer) viewer = new ResearchRunnerViewer();
  if (viewer.busy) throw new Error("Wait for the current research request to finish");
  await viewer.refresh();
  if (!viewer.ready) throw new Error($("research-message").textContent);
  if (!viewer.strategies.some(item => item.id === settings.strategy)) {
    throw new Error("Markdown strategy is unavailable. Restart the viewer after active downloads finish");
  }
  if (![...$("research-symbol").options].some(option => option.value === settings.symbol)) {
    throw new Error("NIFTY is not available in the configured symbols");
  }
  $("research-strategy").value = settings.strategy;
  $("research-symbol").value = settings.symbol;
  $("research-interval").value = settings.interval;
  viewer.describe();
  viewer.controls();
  $("research-message").textContent = "Markdown strategy loaded. Choose historical dates and select Start research run. Existing runs are unchanged.";
  $("research-form").scrollIntoView?.({ block: "center" });
  $("research-start").focus();
}
