import { $, api, post } from "/static/shared.js";
import { column, createServerTable, paginateTable, preserveTableScroll } from "/static/data-table.js";
import { bindTabs, linkCause, linkCycle, linkDetails, renderPositionView } from "/static/position-view.js";

function linkedOrder(order) {
  return { ...order, link_cause: linkCause(order.link_context),
    link_cycle: linkCycle(order.link_context), link_details: linkDetails(order.link_context) };
}

function strategyName(run) {
  return run.profile?.configuration?.name || run.profile?.strategy || "Unknown strategy";
}

function comparableDefinition(definition) {
  const { interval, entry_time, exit_time, ...settings } = definition;
  return JSON.stringify(settings, (_key, value) =>
    value && typeof value === "object" && !Array.isArray(value)
      ? Object.fromEntries(Object.entries(value).sort(([a], [b]) => a.localeCompare(b))) : value);
}

class ResearchRunnerViewer {
  constructor() {
    this.selected = "";
    this.syncedRunId = "";
    this.syncPending = true;
    this.unmatchedRunSettings = false;
    this.run = null;
    this.rows = [];
    this.positions = null;
    this.positionCache = null;
    this.catalogue = null;
    this.after = 0;
    this.previous = [];
    this.ticket = 0;
    this.busy = false;
    this.active = false;
    this.watching = false;
    this.watchedRuns = [];
    this.bar = null;
    this.series = [];
    this.seriesKey = "";
    this.tradingDates = null;
    this.calendarDates = new Set();
    this.journalDates = [];
    this.dateLoading = false;
    this.calendarMonth = "";
    this.calendarDismiss = event => {
      if (!$("pv-date-picker").parentElement.contains(event.target)) this.closeCalendar();
    };
    this.excluded = new Set();
    this.cycles = null;
    this.simulationRows = {};
    this.timer = null;
    this.savedStrategies = [];
    this.savedStrategiesReady = false;
    this.savedStrategiesTicket = 0;
    this.journalTable = createServerTable({
      id: "research-journal-table", scopeKey: "run_id", sort: "sequence", order: "asc", preserveScroll: true,
      columns: [
        column("sequence", "Event"), column("as_of", "Event time"),
        column("trading_date", "Trading date"),
        column("kind", "Kind"), column("quality", "Data quality"),
        column("close", "Close"), column("action", "Decision"),
        column("reason", "Reason"), column("state", "Saved strategy state"),
        column("candidate", "Candidate"), column("direction", "Regime"),
        column("confirmation", "Confirmation"), column("volatility", "Volatility"),
        column("signal", "Research signal"), column("pnl", "Simulated P&L INR"),
        column("permission", "Trading"),
      ],
      fetchRows: params => this.tradingDates?.length === 0 ? Promise.resolve({ rows: [], total: 0, values: [] }) :
        post("research-decisions", { ...params,
        selected: JSON.stringify({ ...JSON.parse(params.selected || "{}"),
          ...(this.tradingDates !== null ? { trading_date: this.tradingDates } : {}) }) }),
      onMessage: message => { $("research-journal-message").textContent = message; },
      label: "decision", empty: "No matching decision journal records.", noSelection: "No run selected.",
    });
    this.savedForm = $("saved-backtest-form");
    this.savedForm.onsubmit = event => {
      event.preventDefault();
      if (this.busy || !this.savedStrategiesReady || this.syncPending ||
          !$("saved-backtest-strategy").value || !this.savedForm.reportValidity()) return;
      this.mutate("strategy-backtests", {
        strategy_id: $("saved-backtest-strategy").value,
        start: $("saved-backtest-start").value, end: $("saved-backtest-end").value,
        interval: Number($("saved-backtest-interval").value),
        entry_time: $("saved-backtest-entry-time").value, exit_time: $("saved-backtest-exit-time").value,
      });
    };
    $("saved-backtest-strategy").onchange = () => {
      $("saved-backtest-selection-status").textContent = "";
      if (this.unmatchedRunSettings && $("saved-backtest-strategy").value) {
        $("saved-backtest-preset-warning").hidden = !$("saved-backtest-strategy").value.startsWith("preset:");
        this.controls();
      } else {
        this.setSavedSettings();
      }
      this.unmatchedRunSettings = false;
    };
    $("research-run").onchange = () => {
      this.resetDate();
      this.selected = $("research-run").value;
      this.syncedRunId = "";
      this.syncPending = Boolean(this.selected);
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
    $("pv-date-picker").onclick = () => {
      if (!$("pv-date-calendar").hidden) return this.closeCalendar(true);
      this.calendarDates = new Set(this.tradingDates ?? this.journalDates.map(item => item.date));
      this.calendarMonth = (this.tradingDates?.[0] || this.rows.at(-1)?.event.as_of.slice(0, 10) ||
        this.journalDates[0]?.date).slice(0, 7);
      this.drawCalendar();
      document.addEventListener("pointerdown", this.calendarDismiss);
    };
    $("pv-date-calendar").onkeydown = event => {
      if (event.key === "Escape") { event.preventDefault(); this.closeCalendar(true); }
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

  controls() {
    $("research-date-loading").hidden = !this.dateLoading;
    $("research-run").disabled = this.busy || !$("research-run").options.length;
    $("research-refresh").disabled = this.busy;
    $("research-pause").disabled = this.busy || !this.run?.worker_active ||
      this.run.state !== "running" || this.run.pausing;
    $("research-resume").disabled = this.busy || !this.run || this.run.worker_active ||
      this.run.state === "complete";
    $("research-previous").disabled = this.busy || !this.previous.length;
    $("research-delete").disabled = this.busy || !this.run || this.run.worker_active;
    $("research-next").disabled = this.busy || this.rows.length !== 100 ||
      this.rows.at(-1).event.sequence >= (this.tradingDates !== null
        ? Math.max(0, ...this.journalDates.filter(item => this.matchesDate(item.date)).map(item => item.last_sequence))
        : this.run?.cursor);
    $("pv-date-picker").disabled = this.busy || this.dateLoading || !this.run || !this.journalDates.length;
    $("pv-bar").disabled = this.dateLoading || !this.rows.length;
    $("saved-backtest-strategy").disabled = this.busy || !this.savedStrategiesReady || this.syncPending;
    for (const id of ["saved-backtest-start", "saved-backtest-end"]) $(id).disabled = this.syncPending;
    for (const id of ["saved-backtest-interval", "saved-backtest-entry-time", "saved-backtest-exit-time"]) {
      $(id).disabled = this.busy || !this.savedStrategiesReady || this.syncPending || !$("saved-backtest-strategy").value;
    }
    $("saved-backtest-start-run").disabled = this.busy || !this.savedStrategiesReady || this.syncPending ||
      !$("saved-backtest-strategy").value;
  }

  closeCalendar(restoreFocus = false) {
    $("pv-date-calendar").hidden = true;
    $("pv-date-picker").setAttribute("aria-expanded", "false");
    document.removeEventListener("pointerdown", this.calendarDismiss);
    if (restoreFocus) $("pv-date-picker").focus();
  }

  resetDate() {
    this.cycles = null;
    this.positionCache = null;
    this.closeCalendar();
    this.tradingDates = null;
    this.calendarDates.clear();
    this.journalDates = [];
    this.dateLoading = false;
    $("pv-date-picker").textContent = "All dates";
    $("pv-date-message").textContent = "";
  }

  selectDates(values) {
    if (values.some(value => !this.journalDates.some(item => item.date === value))) {
      $("pv-date-message").textContent = "No journal events are available on this date.";
      return;
    }
    this.closeCalendar(true);
    const dates = values.length === this.journalDates.length ? null : [...values].sort();
    if (JSON.stringify(dates) === JSON.stringify(this.tradingDates)) return;
    this.tradingDates = dates;
    this.cycles = null;
    this.after = 0;
    this.previous = [];
    this.bar = null;
    this.excluded.clear();
    this.dateLoading = true;
    const keepPositions = this.positionCache?.runId === this.selected;
    if (keepPositions) this.filterPositions();
    $("pv-date-picker").textContent = this.dateScope();
    this.clearReport({ keepPositions });
    if (keepPositions) this.drawPositions();
    this.journalTable("");
    this.refresh({ reloadCatalogue: false });
  }

  dateScope() {
    return this.tradingDates === null ? "All dates" : this.tradingDates.length === 0 ? "No dates selected" :
      this.tradingDates.length === 1 ? this.tradingDates[0] : `${this.tradingDates.length} dates selected`;
  }

  matchesDate(value) {
    return this.tradingDates === null || this.tradingDates.includes(value);
  }

  filterPositions() {
    this.positions = this.positionCache.positions.filter(position => this.matchesDate(position.trading_date));
  }

  drawCalendar() {
    const panel = $("pv-date-calendar"), month = new Date(`${this.calendarMonth}-01T00:00:00Z`);
    const year = month.getUTCFullYear(), index = month.getUTCMonth();
    const button = (text, label, action) => {
      const node = document.createElement("button");
      node.type = "button";
      node.textContent = text;
      node.setAttribute("aria-label", label);
      node.onclick = action;
      return node;
    };
    const move = offset => {
      this.calendarMonth = new Date(Date.UTC(year, index + offset, 1)).toISOString().slice(0, 7);
      this.drawCalendar();
      panel.querySelector(`[aria-label="${offset < 0 ? "Previous" : "Next"} month"]`).focus();
    };
    const header = document.createElement("div");
    header.className = "calendar-header";
    const title = document.createElement("strong");
    title.textContent = month.toLocaleDateString("en-IN", { month: "long", year: "numeric", timeZone: "UTC" });
    const previous = button("<", "Previous month", () => move(-1));
    const next = button(">", "Next month", () => move(1));
    previous.disabled = this.calendarMonth <= this.journalDates[0].date.slice(0, 7);
    next.disabled = this.calendarMonth >= this.journalDates.at(-1).date.slice(0, 7);
    header.append(previous, title, next);
    const grid = document.createElement("table"), heading = grid.createTHead().insertRow();
    for (const name of ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"]) {
      const cell = document.createElement("th");
      cell.scope = "col";
      cell.textContent = name;
      heading.append(cell);
    }
    const available = new Map(this.journalDates.map(item => [item.date, item.events]));
    const body = grid.createTBody(), days = new Date(Date.UTC(year, index + 1, 0)).getUTCDate();
    let row;
    for (let slot = 0; slot < Math.ceil((month.getUTCDay() + days) / 7) * 7; slot++) {
      if (slot % 7 === 0) row = body.insertRow();
      const cell = row.insertCell(), day = slot - month.getUTCDay() + 1;
      if (day < 1 || day > days) continue;
      const value = new Date(Date.UTC(year, index, day)).toISOString().slice(0, 10);
      const pick = button(String(day), value, () => {
        this.calendarDates.has(value) ? this.calendarDates.delete(value) : this.calendarDates.add(value);
        this.drawCalendar();
        panel.querySelector(`[aria-label="${value}"]`).focus();
      });
      pick.disabled = !available.has(value);
      pick.title = pick.disabled ? "No journal events" : `${available.get(value)} journal events`;
      pick.setAttribute("aria-pressed", String(this.calendarDates.has(value)));
      cell.append(pick);
    }
    const all = button("All dates", "Show all journal dates", () => {
      this.calendarDates = this.calendarDates.size === this.journalDates.length ? new Set() :
        new Set(this.journalDates.map(item => item.date));
      this.drawCalendar();
      panel.querySelector('[aria-label="Show all journal dates"]').focus();
    });
    all.setAttribute("role", "checkbox");
    all.setAttribute("aria-checked", this.calendarDates.size === this.journalDates.length ? "true" :
      this.calendarDates.size ? "mixed" : "false");
    panel.replaceChildren(header, grid, all,
      button("Apply", "Apply date selection", () => this.selectDates([...this.calendarDates])),
      button("Cancel", "Cancel date selection", () => this.closeCalendar(true)));
    panel.hidden = false;
    $("pv-date-picker").setAttribute("aria-expanded", "true");
  }

  clearReport({ keepTables = false, keepPositions = false } = {}) {
    if (!keepPositions) this.run = null;
    this.rows = [];
    if (!keepPositions) {
      this.positions = null;
      $("research-position-view").hidden = true;
    }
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
      select.replaceChildren(new window.Option("Choose a strategy", ""), ...groups);
      if (this.savedStrategies.some(item => item.key === previous)) select.value = previous;
      else if (!previous && !(this.selected && this.syncedRunId === this.selected)) {
        select.value = this.savedStrategies[0]?.key ?? "";
      }
      if ((!previous && !this.syncedRunId) || (previous && select.value !== previous)) this.setSavedSettings();
      this.savedStrategiesReady = true;
      this.syncBacktestSettings();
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

  syncBacktestSettings() {
    if (!this.savedStrategiesReady || !this.run || this.run.run_id !== this.selected ||
        this.syncedRunId === this.selected) return;
    const profile = this.run.profile, config = profile.configuration, source = profile.source;
    const select = $("saved-backtest-strategy");
    if (profile.strategy === "options-builder" && config && source) {
      const signature = comparableDefinition(config);
      const matches = this.savedStrategies.filter(item => comparableDefinition(item.definition) === signature);
      select.value = matches.length === 1 ? matches[0].key : "";
      this.unmatchedRunSettings = matches.length !== 1;
      $("saved-backtest-start").value = source.start ?? "";
      $("saved-backtest-end").value = source.end ?? "";
      $("saved-backtest-interval").value = String(source.interval ?? "");
      $("saved-backtest-entry-time").value = config.entry_time ?? "";
      $("saved-backtest-exit-time").value = config.exit_time ?? "";
      $("saved-backtest-selection-status").textContent = matches.length === 1
        ? "Run settings loaded. A new backtest uses the latest saved strategy revision."
        : "No unique current strategy matches this journal. Select a strategy before starting a new backtest.";
    } else {
      select.value = "";
      this.unmatchedRunSettings = false;
      $("saved-backtest-selection-status").textContent =
        "This journal is not an options backtest. Select a strategy to start an options backtest.";
    }
    $("saved-backtest-preset-warning").hidden = !select.value.startsWith("preset:");
    this.syncedRunId = this.selected;
    this.syncPending = false;
    this.controls();
  }

  suspend() {
    this.active = false;
    this.closeCalendar();
    clearTimeout(this.timer);
  }

  async refresh({ reloadCatalogue = true } = {}) {
    if (this.busy) return;
    clearTimeout(this.timer);
    const mine = ++this.ticket;
    $("research-message").textContent = reloadCatalogue ? "Loading saved research runs..." :
      `Loading journal events for ${this.dateScope()}...`;
    try {
      const catalogue = reloadCatalogue || !this.catalogue ? await api("research-runs") : this.catalogue;
      if (mine !== this.ticket) return;
      this.catalogue = catalogue;
      $("research-journal-path").textContent = catalogue.journal;
      const select = $("research-run");
      select.replaceChildren(...catalogue.runs.map(run => {
        const status = run.state === "running" && !run.worker_active ? "running, no active worker here" : run.state;
        return new window.Option(`${strategyName(run)} - ${run.run_id} (${status}, ${run.cursor} events)`, run.run_id);
      }));
      const activeRuns = catalogue.runs.filter(run => run.worker_active);
      $("research-active").textContent = activeRuns.length
        ? `Active strategy runs: ${activeRuns.length}.` : "No tracked strategy runs are active.";
      $("research-running").replaceChildren(...activeRuns.map(run => {
        const item = document.createElement("li"), owner = run.worker_owner;
        const location = owner ? `process ${owner.pid} on ${owner.host}${owner.local ? " (this viewer)" : ""}` :
          "this viewer (process details unavailable)";
        item.append(document.createTextNode(`${strategyName(run)} (${run.run_id}) - ${location}` +
          (owner?.unresponsive ? "; owner heartbeat delayed" : "") + (run.pausing ? "; stop requested" : "") + ". "));
        const stop = document.createElement("button");
        stop.type = "button";
        stop.textContent = "Stop safely";
        stop.disabled = this.busy || run.pausing || run.state !== "running";
        stop.onclick = () => {
          if (window.confirm(`Request a safe stop for ${strategyName(run)} (${run.run_id})?`)) {
            this.mutate("research-runs/control", { run_id: run.run_id, action: "pause" });
          }
        };
        item.append(stop);
        return item;
      }));
      const selected = catalogue.runs.some(run => run.run_id === this.selected)
        ? this.selected : catalogue.runs[0]?.run_id ?? "";
      if (selected !== this.selected) {
        this.resetDate();
        this.syncedRunId = "";
        this.syncPending = Boolean(selected);
        this.after = 0;
        this.previous = [];
        this.clearReport();
      }
      this.selected = selected;
      select.value = this.selected;
      if (this.selected) {
        const report = await api("research-run", {
          run_id: this.selected, after: this.after, limit: 100, include_options: "0",
          positions_cursor: this.positionCache?.runId === this.selected ? String(this.positionCache.cursor) : "-1",
          ...(this.tradingDates?.length === 1 ? { trading_date: this.tradingDates[0] } :
            this.tradingDates !== null ? { trading_dates: JSON.stringify(this.tradingDates) } : {}),
        });
        if (mine !== this.ticket) return;
        this.render(report);
      } else {
        this.syncPending = false;
        this.syncedRunId = "";
        this.unmatchedRunSettings = false;
        $("saved-backtest-selection-status").textContent = "";
        this.clearReport();
        this.journalTable("");
      }
      $("research-message").textContent = this.selected
        ? "Journal loaded. Trading remains disabled." : "No saved runs. Choose an options strategy above to start a backtest.";
      if (this.active && (this.run?.state === "running" || catalogue.runs.some(run => run.worker_active))) {
        this.watching = true;
        const watched = new Map(catalogue.runs.filter(run => run.worker_active).map(run => [run.run_id, run]));
        if (this.run?.state === "running") watched.set(this.run.run_id, this.run);
        this.watchedRuns = [...watched.values()];
        this.timer = setTimeout(() => this.pollStatus(), 1000);
      } else {
        this.watching = false;
        this.watchedRuns = [];
      }
    } catch (error) {
      if (mine !== this.ticket) return;
      this.clearReport({ keepPositions: this.dateLoading && this.positionCache?.runId === this.selected });
      this.journalTable("");
      $("research-active").textContent = "";
      $("research-running").replaceChildren();
      if (this.syncPending) {
        this.syncPending = false;
        this.syncedRunId = this.selected;
        this.unmatchedRunSettings = false;
        if (this.selected) {
          $("saved-backtest-strategy").value = "";
          $("saved-backtest-selection-status").textContent =
            "Unable to load the selected journal settings. Select a strategy to start a new backtest.";
        }
      }
      const restart = error.message.includes("unknown path")
        ? " Restart the viewer after active downloads finish." : "";
      $("research-message").textContent = `Unable to load research runner: ${error.message}.${restart}`;
      // A transient failure must not leave a running run looking frozen.
      if (this.active && this.watching) this.timer = setTimeout(() => this.refresh(), 3000);
    } finally {
      if (mine === this.ticket) { this.dateLoading = false; this.controls(); }
    }
  }

  async pollStatus() {
    if (!this.active || !this.watching || !this.watchedRuns.length) return;
    const mine = this.ticket, watched = this.watchedRuns;
    try {
      const statuses = await Promise.all(watched.map(run => api("research-run-status", { run_id: run.run_id })));
      if (!this.active || mine !== this.ticket || this.watchedRuns !== watched) return;
      const changed = statuses.some((status, index) =>
        ["state", "cursor", "worker_active", "pausing", "error", "worker_error"]
          .some(key => status[key] !== watched[index][key]) ||
        ["pid", "host", "local", "unresponsive"]
          .some(key => status.worker_owner?.[key] !== watched[index].worker_owner?.[key]));
      if (changed) {
        await this.refresh();
        return;
      }
      $("research-message").textContent = "Journal loaded. Trading remains disabled.";
      this.timer = setTimeout(() => this.pollStatus(), 1000);
    } catch (error) {
      if (!this.active || mine !== this.ticket || this.watchedRuns !== watched) return;
      $("research-message").textContent = `Unable to check run status: ${error.message}. Retrying.`;
      this.timer = setTimeout(() => this.pollStatus(), 3000);
    }
  }

  render(report) {
    this.clearReport({ keepTables: Boolean(report.run.strategy_state.execution?.positions) });
    this.run = report.run;
    this.journalDates = report.trading_dates || [];
    $("pv-date-picker").textContent = this.dateScope();
    $("pv-date-message").textContent = !report.trading_dates
      ? "Restart the server to enable the journal calendar." :
      !this.journalDates.length ? "No committed journal dates yet." : "";
    this.syncBacktestSettings();
    this.rows = report.decisions;
    if (Array.isArray(report.positions)) {
      this.positionCache = { runId: this.selected, cursor: this.run.cursor, positions: report.positions };
    } else if (report.positions === null &&
        (this.positionCache?.runId !== this.selected || this.positionCache.cursor !== this.run.cursor)) {
      throw new Error("The position cache does not match the journal checkpoint");
    }
    if (this.positionCache?.runId === this.selected && this.positionCache.cursor === this.run.cursor) {
      this.filterPositions();
    }
    const run = this.run, state = run.strategy_state, source = run.profile.source;
    const status = run.pausing ? "pausing" : run.state;
    const error = run.error || run.worker_error;
    const dates = run.date_progress;
    $("research-progress").textContent =
      `State: ${status}; processed: ${run.cursor}; valid: ${state.valid ?? "-"}; invalid: ${state.invalid ?? "-"}; ` +
      `last event: ${run.last_as_of ?? "-"}.` +
      (dates ? ` Trading dates completed: ${dates.completed}/${dates.total}` +
        (dates.last_completed ? `; last completed: ${dates.last_completed}` : "") +
        (dates.partial ? `; partially processed: ${dates.partial}` : "") + "." : "") +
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
          ...linkedOrder(order), status: order.action === "cancel" ? "Simulated cancellation signaled" : "Simulated order signaled",
        }))), escape: true,
        columns: [
          { field: "id", title: "Order" }, { field: "leg_id", title: "Leg" },
          { field: "contract", title: "Contract" }, { field: "action", title: "Action" },
          { field: "status", title: "Status" }, { field: "signal_at", title: "Signal" },
          { field: "quantity", title: "Units" }, { field: "reason", title: "Reason" },
          { field: "link_cause", title: "Link cause" }, { field: "link_cycle", title: "Link cycle" },
          { field: "link_details", title: "Link details" },
        ],
      });
      this.updateSimulationTable("research-fills-table", {
        data: this.rows.flatMap(({ event }) => event.data.execution?.fills ?? []).map(linkedOrder), escape: true,
        columns: [
          { field: "id", title: "Order" }, { field: "leg_id", title: "Leg" },
          { field: "contract", title: "Contract" }, { field: "action", title: "Action" },
          { field: "status", title: "Status" }, { field: "signal_at", title: "Signal" },
          { field: "filled_at", title: "Executed at" }, { field: "quantity", title: "Units" },
          { field: "price", title: "Fill price" }, { field: "fee", title: "Fees INR" },
          { field: "reason", title: "Reason" },
          { field: "link_cause", title: "Link cause" }, { field: "link_cycle", title: "Link cycle" },
          { field: "link_details", title: "Link details" },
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
    if (index < 0 && this.positions === null) return;
    const bar = $("pv-bar");
    bar.max = Math.max(0, this.rows.length - 1);
    bar.value = Math.max(0, index);
    $("pv-bar-label").textContent = (index < 0 ? "No event snapshot loaded" :
      `Event ${this.rows[index].event.sequence} of ${this.run?.cursor ?? "-"}`) +
      (this.positions !== null ? `; positions: ${this.dateScope()}` : "");
    renderPositionView({
      root: $("research-position-view"), rows: this.rows,
      positions: this.positions,
      series: this.tradingDates === null ? this.series :
        this.series.filter(point => this.matchesDate(point.as_of.slice(0, 10))), index,
      excluded: this.excluded,
      cycles: this.cycles,
      onCycles: cycles => { this.cycles = cycles; this.drawPositions(); },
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
      this.resetDate();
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
    this.positionCache = null;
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
          this.resetDate();
          this.syncedRunId = "";
          this.syncPending = true;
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
  viewer.resetDate();
  viewer.selected = id;
  viewer.syncedRunId = "";
  viewer.syncPending = Boolean(id);
  viewer.after = 0;
  viewer.previous = [];
  viewer.clearReport();
  viewer.journalTable("");
  viewer.activate();
}
