import { $, api, post, fillSymbols } from "/static/shared.js";
import { paginateTable } from "/static/data-table.js";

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
    this.timer = null;
    this.strategies = [];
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
      this.clearReport();
      this.refresh();
    };
    $("research-refresh").onclick = () => this.refresh();
    for (const action of ["pause", "resume"]) {
      $(`research-${action}`).onclick = () => {
        if (!this.busy && this.selected) {
          this.mutate("research-runs/control", { run_id: this.selected, action });
        }
      };
    }
    $("research-next").onclick = () => {
      if (!this.rows.length) return;
      this.previous.push(this.after);
      this.after = this.rows.at(-1).event.sequence;
      this.clearReport();
      this.refresh();
    };
    $("research-previous").onclick = () => {
      if (!this.previous.length) return;
      this.after = this.previous.pop();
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
    $("research-next").disabled = this.busy || this.rows.length !== 100 ||
      this.rows.at(-1).event.sequence >= this.run?.cursor;
  }

  clearReport() {
    this.run = null;
    this.rows = [];
    $("research-progress").textContent = "";
    $("research-profile").textContent = "";
    $("research-simulation").textContent = "";
    $("research-regime").textContent = "";
    $("research-page").textContent = "";
    const table = $("research-journal-table");
    if (window.jQuery?.fn.bootstrapTable && window.jQuery(table).data("bootstrap.table")) {
      window.jQuery(table).bootstrapTable("destroy");
    }
    table.replaceChildren();
    for (const id of ["research-orders-table", "research-fills-table"]) {
      const table = $(id);
      if (window.jQuery?.fn.bootstrapTable && window.jQuery(table).data("bootstrap.table")) {
        window.jQuery(table).bootstrapTable("destroy");
      }
      table.replaceChildren();
    }
    this.controls();
  }

  activate() {
    this.active = true;
    this.refresh();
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
      select.replaceChildren(...catalogue.runs.map(run =>
        new window.Option(`${run.run_id} (${run.state}, ${run.cursor} events)`, run.run_id)));
      const selected = catalogue.runs.some(run => run.run_id === this.selected)
        ? this.selected : catalogue.runs[0]?.run_id ?? "";
      if (selected !== this.selected) {
        this.after = 0;
        this.previous = [];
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
    this.clearReport();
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
      paginateTable($("research-orders-table"), {
        data: this.rows.flatMap(({ decision }) => (decision.details?.signals ?? []).map(order => ({
          ...order, status: order.action === "cancel" ? "Simulated cancellation signaled" : "Simulated order signaled",
        }))), escape: true,
        columns: [
          { field: "id", title: "Order" }, { field: "leg_id", title: "Leg" },
          { field: "contract", title: "Contract" }, { field: "action", title: "Action" },
          { field: "status", title: "Status" }, { field: "signal_at", title: "Signal" },
          { field: "quantity", title: "Units" },
        ],
      });
      paginateTable($("research-fills-table"), {
        data: this.rows.flatMap(({ event }) => event.data.execution?.fills ?? []), escape: true,
        columns: [
          { field: "id", title: "Order" }, { field: "leg_id", title: "Leg" },
          { field: "contract", title: "Contract" }, { field: "action", title: "Action" },
          { field: "status", title: "Status" }, { field: "signal_at", title: "Signal" },
          { field: "filled_at", title: "Executed at" }, { field: "quantity", title: "Units" },
          { field: "price", title: "Fill price" }, { field: "fee", title: "Fees INR" },
        ],
      });
    }
    const data = this.rows.map(({ event, decision }) => ({
      sequence: event.sequence, as_of: event.as_of, kind: event.kind,
      quality: event.data.valid === true ? "Valid" : event.data.valid === false ? "Invalid" : "-",
      close: event.data.close, action: decision.action, reason: decision.reason,
      state: JSON.stringify(decision.state), pnl: decision.details?.pnl, permission: "Disabled (real trading)",
      candidate: decision.details?.candidate, direction: decision.details?.direction,
      confirmation: decision.details?.direction_status, volatility: decision.details?.volatility,
      signal: decision.details?.research_signal == null ? "-" : decision.details.research_signal ? "Yes" : "No",
    }));
    paginateTable($("research-journal-table"), {
      data, escape: true,
      columns: [
        { field: "sequence", title: "Event" }, { field: "as_of", title: "Event time" },
        { field: "kind", title: "Kind" }, { field: "quality", title: "Data quality" },
        { field: "close", title: "Close" }, { field: "action", title: "Decision" },
        { field: "reason", title: "Reason" }, { field: "state", title: "Saved strategy state" },
        { field: "candidate", title: "Candidate" }, { field: "direction", title: "Regime" },
        { field: "confirmation", title: "Confirmation" }, { field: "volatility", title: "Volatility" },
        { field: "signal", title: "Research signal" },
        { field: "pnl", title: "Simulated P&L INR" },
        { field: "permission", title: "Trading" },
      ],
    });
    $("research-page").textContent = this.rows.length
      ? `Events ${this.rows[0].event.sequence}-${this.rows.at(-1).event.sequence}; ${run.cursor} committed.`
      : `No committed events after ${this.after}.`;
  }

  async mutate(path, body) {
    if (this.busy) return;
    this.busy = true;
    const mine = ++this.ticket;
    clearTimeout(this.timer);
    this.controls();
    $("research-message").textContent = body.action ? `${body.action} requested...` : "Starting research run...";
    let failure;
    try {
      const report = await post(path, body);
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
    if (failure && current) $("research-message").textContent =
      `Research request failed: ${failure.message}. Check saved runs before retrying; no order placement is enabled.`;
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
