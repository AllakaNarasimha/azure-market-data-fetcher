import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const tick = () => new Promise(resolve => setTimeout(resolve, 0));
let moduleId = 0;

function run(id, { state = "complete", cursor = 1, active = false } = {}) {
  return {
    run_id: id, state, cursor, worker_active: active, pausing: false, error: null,
    last_as_of: "2026-12-28T09:20:00+05:30",
    strategy_state: { observations: cursor, valid: cursor, invalid: 0 },
    profile: { strategy: "candle-audit", version: "1",
      source: { symbol: "NSE:NIFTY50-INDEX", start: "2026-12-28", end: "2026-12-28", interval: 5 } },
  };
}

function report(saved, after = 0) {
  return { run: saved, journal: "local-journal.sqlite", decisions: Array.from(
    { length: Math.min(100, Math.max(0, saved.cursor - after)) }, (_, index) => ({
      event: { sequence: after + index + 1, as_of: saved.last_as_of, kind: "candle",
        data: { valid: true, close: 100 } },
      decision: { action: "observe", reason: saved.run_id, state: { observations: after + index + 1 } },
    }),
  ) };
}

function catalogue(runs = []) {
  return { journal: "local-journal.sqlite", runs,
    strategies: [{ id: "candle-audit", description: "Research only; no orders or fills." },
      { id: "md-regime-v1", description: "Markdown regime strategy; no orders." }] };
}

async function setup(t, handler, postHandler = async () => { throw new Error("Unexpected mutation"); },
  definitions = async () => ({ definitions: [] }), realTables = false) {
  const dom = new JSDOM(readFileSync(new URL("../index.html", import.meta.url), "utf8"),
    { url: "http://127.0.0.1:8765", runScripts: "outside-only", pretendToBeVisual: true });
  if (realTables) {
    for (const asset of ["../node_modules/jquery/dist/jquery.min.js",
      "../node_modules/bootstrap-table/dist/bootstrap-table.min.js"]) {
      dom.window.eval(readFileSync(new URL(asset, import.meta.url), "utf8"));
    }
  }
  globalThis.document = dom.window.document;
  globalThis.window = dom.window;
  globalThis.researchTestApi = (path, params) => path === "market-regime-symbols"
    ? Promise.resolve(["NSE:NIFTY50-INDEX"]) : path === "strategy-definitions" ? definitions() : handler(path, params);
  globalThis.researchTestPost = postHandler;
  globalThis.researchTestTables = {};
  const mocks = {
    "/static/shared.js": `
      export const $ = id => document.getElementById(id);
      export const api = (...args) => globalThis.researchTestApi(...args);
      export const post = (...args) => globalThis.researchTestPost(...args);
      export const fillSymbols = (select, values) => {
        select.replaceChildren(...values.map(value => new window.Option(value, value)));
      };`,
    "/static/data-table.js": `
      export const column = (field, title) => ({ field, title, sortable: true });
      export const createServerTable = options => scope => {
        globalThis.researchTestTables[options.id] = { ...options, scope };
        document.getElementById(options.id).textContent = scope;
      };
      export const paginateTable = (table, options) => {
        globalThis.researchTestTables[table.id] = options;
        table.textContent = JSON.stringify(options.data);
      };
      export const preserveTableScroll = (table, update) => update();`,
  };
  if (realTables) mocks["/static/data-table.js"] = readFileSync(new URL("../data-table.js", import.meta.url), "utf8");
  mocks["/static/position-view.js"] = readFileSync(new URL("../position-view.js", import.meta.url), "utf8");
  let source = readFileSync(new URL("../research-runner.js", import.meta.url), "utf8");
  for (const [path, mock] of Object.entries(mocks)) {
    source = source.replace(`"${path}"`, `"data:text/javascript;base64,${Buffer.from(mock).toString("base64")}"`);
  }
  source += `\n// isolated module ${moduleId++}`;
  const module = await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);
  t.after(() => {
    module.suspendResearch();
    dom.window.close();
    delete globalThis.document;
    delete globalThis.window;
    delete globalThis.researchTestApi;
    delete globalThis.researchTestPost;
    delete globalThis.researchTestTables;
  });
  module.initResearch();
  await tick();
  return { dom, module, get: id => document.getElementById(id) };
}

test("P&L table comes before the initially collapsed chart", async t => {
  const { dom, get } = await setup(t, async path => {
    if (path === "research-runs") return catalogue();
    throw new Error(`Unexpected API ${path}`);
  });
  const panel = get("pv-tab-pnl");
  const tableRegion = get("pv-pnl").closest(".download-table");
  const chart = get("pv-equity").closest("details");
  assert.ok(tableRegion.compareDocumentPosition(chart) & dom.window.Node.DOCUMENT_POSITION_FOLLOWING);
  assert.equal(chart.open, false);
  assert.equal(chart.querySelector("summary").textContent, "P&L chart");
  chart.querySelector("summary").click();
  assert.equal(chart.open, true);
  chart.querySelector("summary").click();
  assert.equal(chart.open, false);
  assert.ok(panel.contains(chart));
});

test("starts shared research from the form and reset leaves the saved journal unchanged", async t => {
  let runs = [], submitted;
  const { dom, get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue(runs);
    if (path === "research-run") return report(runs.find(item => item.run_id === params.run_id), params.after);
    throw new Error(`Unexpected API ${path}`);
  }, async (path, body) => {
    submitted = { path, body };
    runs = [run("saved-run", { cursor: 75 })];
    return report(runs[0]);
  });

  assert.equal(get("research-start-run").disabled, false);
  assert.match(get("research-message").textContent, /No saved research runs/);
  get("research-start").value = "2026-12-28";
  get("research-end").value = "2026-12-28";
  get("research-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  await tick();
  assert.deepEqual(submitted, { path: "research-runs", body: { strategy: "candle-audit",
    symbol: "NSE:NIFTY50-INDEX", start: "2026-12-28", end: "2026-12-28", interval: "5" } });
  assert.equal(get("research-run").value, "saved-run");
  assert.match(get("research-progress").textContent, /processed: 75/);
  assert.match(get("research-profile").textContent, /execution disabled/);
  assert.equal(globalThis.researchTestTables["research-journal-table"].scope, "saved-run");

  get("research-interval").value = "30";
  get("research-reset").click();
  assert.equal(get("research-interval").value, "5");
  assert.equal(get("research-start").value, "");
  assert.equal(get("research-run").value, "saved-run");
  assert.match(get("research-progress").textContent, /processed: 75/);
});

test("starts the latest selected saved options strategy with run-only settings", async t => {
  let runs = [], submitted, revision = 1;
  const definition = { name: "Short straddle", symbol: "NSE:NIFTY50-INDEX",
    interval: 5, entry_time: "09:20", exit_time: "15:20", revision: 1 };
  const { dom, get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue(runs);
    return report(runs.find(item => item.run_id === params.run_id), params.after);
  }, async (path, body) => {
    submitted = { path, body };
    const saved = run("backtest-1", { state: "running", active: true });
    saved.profile.configuration = body.definition;
    saved.profile.strategy = "options-builder";
    runs = [saved];
    return report(saved);
  }, async () => ({ definitions: [
    { id: "first", revision: 1, definition: { name: "First", interval: 1,
      entry_time: "09:16", exit_time: "15:20" } },
    { id: "selected", revision, definition },
  ] }));

  assert.match(get("research-active").textContent, /No strategy is actively running/);
  assert.equal(get("saved-backtest-interval").value, "1");
  assert.equal(get("saved-backtest-entry-time").value, "09:16");
  get("saved-backtest-strategy").value = "saved:selected";
  get("saved-backtest-strategy").dispatchEvent(new dom.window.Event("change"));
  assert.equal(get("saved-backtest-interval").value, "5");
  assert.equal(get("saved-backtest-entry-time").value, "09:20");
  assert.equal(get("saved-backtest-exit-time").value, "15:20");
  get("saved-backtest-interval").value = "30";
  get("saved-backtest-entry-time").value = "10:15";
  get("saved-backtest-exit-time").value = "14:15";
  get("research-refresh").click();
  await tick();
  assert.equal(get("saved-backtest-interval").value, "30");
  assert.equal(get("saved-backtest-entry-time").value, "10:15");
  assert.equal(get("saved-backtest-exit-time").value, "14:15");
  get("saved-backtest-start").value = "2026-12-24";
  get("saved-backtest-end").value = "2026-12-24";
  revision = 2;
  definition.revision = 2;
  get("saved-backtest-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  await tick();

  assert.deepEqual(submitted, { path: "strategy-backtests", body: {
    definition: { name: "Short straddle", symbol: "NSE:NIFTY50-INDEX", revision: 2,
      interval: 30, entry_time: "10:15", exit_time: "14:15" },
    start: "2026-12-24", end: "2026-12-24",
  } });
  assert.notEqual(submitted.body.definition, definition);
  assert.deepEqual(definition, { name: "Short straddle", symbol: "NSE:NIFTY50-INDEX",
    revision: 2, interval: 5, entry_time: "09:20", exit_time: "15:20" });
  assert.equal(get("research-run").value, "backtest-1");
  assert.match(get("research-run").selectedOptions[0].textContent, /Short straddle.*backtest-1/);
  assert.match(get("research-active").textContent, /Short straddle.*backtest-1/);
  assert.match(get("saved-backtest-message").textContent, /Backtest started/);
});

test("runs a predefined strategy without saving it and preserves per-run settings on refresh", async t => {
  let runs = [], submitted;
  const preset = { name: "Short straddle", interval: 5, entry_time: "09:20", exit_time: "15:20",
    daily_loss: 0, daily_target: 0, fee_per_order: 0, slippage_bps: 0 };
  const { dom, get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue(runs);
    return report(runs.find(item => item.run_id === params.run_id), params.after);
  }, async (path, body) => {
    submitted = { path, body };
    const saved = run("preset-run");
    saved.profile.configuration = body.definition;
    runs = [saved];
    return report(saved);
  }, async () => ({ definitions: [], presets: [{ id: "short-straddle", definition: preset }] }));

  assert.equal(get("saved-backtest-strategy").value, "preset:short-straddle");
  assert.equal(get("saved-backtest-start-run").disabled, false);
  assert.match(get("saved-backtest-preset-warning").textContent, /no daily.*limits.*fees.*slippage/i);
  assert.equal(get("saved-backtest-interval").value, "5");
  get("saved-backtest-start").value = "2026-12-24";
  get("saved-backtest-end").value = "2026-12-24";
  get("saved-backtest-interval").value = "30";
  get("saved-backtest-entry-time").value = "10:15";
  get("saved-backtest-exit-time").value = "14:15";
  get("research-refresh").click();
  await tick();
  assert.equal(get("saved-backtest-strategy").value, "preset:short-straddle");
  assert.equal(get("saved-backtest-interval").value, "30");
  assert.equal(get("saved-backtest-entry-time").value, "10:15");
  get("saved-backtest-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  await tick();
  assert.deepEqual(submitted, { path: "strategy-backtests", body: { definition: {
    ...preset, interval: 30, entry_time: "10:15", exit_time: "14:15",
  }, start: "2026-12-24", end: "2026-12-24" } });
  assert.equal(preset.interval, 5);
  assert.equal(preset.entry_time, "09:20");
  assert.equal(get("research-run").value, "preset-run");
});

test("distinguishes saved and predefined strategies and reports an unavailable preset", async t => {
  let available = true, submitted = false;
  const saved = { name: "Saved", interval: 1, entry_time: "09:16", exit_time: "15:20" };
  const preset = { name: "Preset", interval: 5, entry_time: "09:20", exit_time: "15:20" };
  const { dom, get } = await setup(t, async () => catalogue(), async () => { submitted = true; },
    async () => ({ definitions: [{ id: "shared", revision: 1, definition: saved }],
      presets: available ? [{ id: "shared", definition: preset }] : [] }));
  const select = get("saved-backtest-strategy");
  assert.deepEqual([...select.querySelectorAll("optgroup")].map(group => group.label),
    ["Saved strategies", "Predefined strategies"]);
  assert.equal(select.value, "saved:shared");
  assert.equal(get("saved-backtest-preset-warning").hidden, true);
  select.value = "preset:shared";
  select.dispatchEvent(new dom.window.Event("change"));
  assert.equal(get("saved-backtest-interval").value, "5");
  assert.equal(get("saved-backtest-preset-warning").hidden, false);
  get("saved-backtest-start").value = "2026-12-24";
  get("saved-backtest-end").value = "2026-12-24";
  available = false;
  get("saved-backtest-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  await tick();
  assert.equal(submitted, false);
  assert.match(get("saved-backtest-message").textContent, /predefined strategy.*unavailable/i);
});

test("incomplete predefined strategies do not prevent running saved strategies", async t => {
  const { get } = await setup(t, async () => catalogue(), undefined, async () => ({
    definitions: [{ id: "saved", revision: 1, definition: {
      name: "Saved", interval: 5, entry_time: "09:20", exit_time: "15:20",
    } }],
    presets: [{ id: "incomplete" }],
  }));
  assert.equal(get("saved-backtest-strategy").value, "saved:saved");
  assert.equal(get("saved-backtest-start-run").disabled, false);
  assert.match(get("saved-backtest-preset-status").textContent, /unavailable or incomplete/);
});

test("saved backtest shows incompatible-time errors and preserves run settings", async t => {
  const { dom, get } = await setup(t, async () => catalogue(), async () => {
    throw new Error("Entry must follow the first completed bar; exit must leave a full bar for fills before session end");
  }, async () => ({ definitions: [{ id: "saved", revision: 1, definition: {
    name: "Saved", interval: 5, entry_time: "09:20", exit_time: "15:20",
  } }] }));
  get("saved-backtest-start").value = "2026-12-24";
  get("saved-backtest-end").value = "2026-12-24";
  get("saved-backtest-interval").value = "60";
  get("saved-backtest-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  await tick();
  assert.match(get("saved-backtest-message").textContent, /Entry must follow the first completed bar/);
  assert.equal(get("saved-backtest-interval").value, "60");
  assert.equal(get("saved-backtest-entry-time").value, "09:20");
  assert.equal(get("saved-backtest-exit-time").value, "15:20");
});

test("saved backtest requires a supported interval instead of using a fallback", async t => {
  let submitted = false;
  const { dom, get } = await setup(t, async () => catalogue(), async () => {
    submitted = true;
  }, async () => ({ definitions: [{ id: "saved", revision: 1, definition: {
    name: "Saved", interval: 7, entry_time: "09:20", exit_time: "15:20",
  } }] }));
  get("saved-backtest-start").value = "2026-12-24";
  get("saved-backtest-end").value = "2026-12-24";
  assert.equal(get("saved-backtest-interval").value, "");
  get("saved-backtest-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  await tick();
  assert.equal(submitted, false);
  assert.equal(get("saved-backtest-interval").validity.valueMissing, true);
});

test("a removed saved strategy fails without starting a backtest", async t => {
  let available = true, submitted = false;
  const { dom, get } = await setup(t, async () => catalogue(), async () => {
    submitted = true;
  }, async () => ({ definitions: available
    ? [{ id: "saved", revision: 1, definition: { name: "Saved", interval: 5,
      entry_time: "09:20", exit_time: "15:20" } }] : [] }));
  get("saved-backtest-start").value = "2026-12-24";
  get("saved-backtest-end").value = "2026-12-24";
  available = false;
  get("saved-backtest-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  await tick();

  assert.equal(submitted, false);
  assert.match(get("saved-backtest-message").textContent, /Saved strategy no longer exists/);
  assert.equal(get("research-start-run").disabled, false);
  get("research-refresh").click();
  await tick();
  assert.match(get("saved-backtest-message").textContent, /No saved options strategies/);
  assert.equal(get("saved-backtest-start-run").disabled, true);
  assert.equal(get("saved-backtest-interval").disabled, true);
  assert.equal(get("saved-backtest-entry-time").disabled, true);
  assert.equal(get("saved-backtest-exit-time").disabled, true);
});

test("saved-strategy loading errors do not disable the existing research runner", async t => {
  const { get } = await setup(t, async () => catalogue(), undefined, async () => {
    throw new Error("Journal unavailable");
  });
  assert.match(get("saved-backtest-message").textContent, /Journal unavailable/);
  assert.equal(get("saved-backtest-start-run").disabled, true);
  assert.equal(get("research-start-run").disabled, false);
});

test("saved running state without a local worker is not presented as an active strategy", async t => {
  const saved = run("interrupted", { state: "running" });
  saved.profile.configuration = { name: "Interrupted strategy" };
  const { get } = await setup(t, async (path, params) =>
    path === "research-runs" ? catalogue([saved]) : report(saved, params.after));
  assert.match(get("research-active").textContent, /No strategy is actively running on this server/);
  assert.match(get("research-run").selectedOptions[0].textContent, /Interrupted strategy.*no active worker here/);
  assert.match(get("research-progress").textContent, /No worker on this server/);
});

test("pause and resume use saved run identity rather than edited new-run settings", async t => {
  let saved = run("in-progress", { state: "running", active: true }), submissions = [];
  const { get } = await setup(t, async (path, params) =>
    path === "research-runs" ? catalogue([saved]) : report(saved, params.after),
  async (path, body) => {
    submissions.push({ path, body });
    saved = run("in-progress", { state: body.action === "pause" ? "paused" : "complete" });
    return report(saved);
  });

  assert.equal(get("research-pause").disabled, false);
  assert.equal(get("research-resume").disabled, true);
  get("research-pause").click();
  await tick();
  assert.match(get("research-progress").textContent, /State: paused/);
  assert.equal(get("research-resume").disabled, false);
  get("research-start").value = "2026-09-01";
  get("research-end").value = "2026-12-24";
  get("research-interval").value = "60";
  get("research-resume").click();
  await tick();
  assert.deepEqual(submissions, [
    { path: "research-runs/control", body: { run_id: "in-progress", action: "pause" } },
    { path: "research-runs/control", body: { run_id: "in-progress", action: "resume" } },
  ]);
  assert.match(get("research-profile").textContent, /2026-12-28 to 2026-12-28; 5 minute/);
  assert.equal(get("research-pause").disabled, true);
  assert.equal(get("research-resume").disabled, true);
});

test("deleting a saved run asks for confirmation and drops it from the list", async t => {
  let saved = [run("old-run"), run("kept-run")], submissions = [];
  const { dom, get } = await setup(t, async (path, params) =>
    path === "research-runs" ? catalogue(saved) : report(saved.find(item => item.run_id === params.run_id) ?? saved[0], params.after),
  async (path, body) => {
    submissions.push({ path, body });
    saved = saved.filter(item => item.run_id !== body.run_id);
    return { deleted: body.run_id };
  });
  const selected = get("research-run").value;
  assert.equal(get("research-delete").disabled, false);
  dom.window.confirm = () => false;
  get("research-delete").click();
  await tick();
  assert.deepEqual(submissions, []);
  dom.window.confirm = () => true;
  get("research-delete").click();
  await tick();
  assert.deepEqual(submissions, [{ path: "research-runs/delete", body: { run_id: selected } }]);
  assert.equal(get("research-run").options.length, 1);
  assert.notEqual(get("research-run").value, selected);
});

test("builder run selection wins over a late control response and renders simulation fills safely", async t => {
  const original = run("audit", { state: "running", active: true });
  const backtest = run("backtest", { cursor: 1 });
  backtest.profile.execution = "simulated";
  backtest.profile.configuration = { name: "<saved strategy>" };
  backtest.strategy_state = { missing: 2, execution: { pnl: 57, costs: 8, positions: {} } };
  let release, runs = [original, backtest];
  const { get, module } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue(runs);
    const saved = runs.find(item => item.run_id === params.run_id);
    const result = report(saved, params.after);
    if (saved === backtest) result.decisions[0].event.data.execution = {
      fills: [{ id: "1:leg-1:open", contract: "<script>", status: "filled", price: 99.55 }],
    };
    return result;
  }, () => new Promise(resolve => { release = resolve; }));
  get("research-pause").click();
  module.showResearchRun("backtest");
  original.state = "paused";
  original.worker_active = false;
  release(report(original));
  await tick();
  assert.equal(get("research-run").value, "backtest");
  assert.match(get("research-simulation").textContent, /P&L.*57/);
  assert.equal(get("research-simulation").querySelector("saved"), null);
  assert.equal(globalThis.researchTestTables["research-fills-table"].escape, true);
  assert.equal(globalThis.researchTestTables["research-fills-table"].data[0].price, 99.55);
});

test("journal displays only new simulated order signals, separately from fills and by page", async t => {
  const saved = run("signals", { cursor: 101 });
  saved.profile.execution = "simulated";
  saved.profile.configuration = { name: "Linked" };
  saved.strategy_state = { missing: 0, execution: { pnl: 0, costs: 0, positions: {} } };
  const order = { id: "1:leg-1:open", leg_id: "leg-1", contract: "<CE>", action: "open",
    quantity: 65, signal_at: saved.last_as_of, reason: "Entry condition met" };
  const { get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue([saved]);
    const result = report(saved, params.after);
    for (const row of result.decisions) {
      if (row.event.sequence === 1) row.decision.details = { signals: [order], orders: [order] };
      if (row.event.sequence === 2) {
        row.decision.details = { signals: [], orders: [order] };
        row.event.data.execution = { fills: [{ ...order, status: "filled", price: 99 }] };
      }
      if (row.event.sequence === 101) {
        row.decision.details = { signals: [{ ...order, action: "cancel" }] };
      }
    }
    return result;
  });
  const orders = globalThis.researchTestTables["research-orders-table"];
  assert.equal(orders.escape, true);
  assert.equal(orders.data.length, 1);
  assert.equal(orders.data[0].status, "Simulated order signaled");
  assert.ok(orders.columns.some(column => column.field === "reason"));
  const fills = globalThis.researchTestTables["research-fills-table"];
  assert.equal(fills.data.length, 1);
  assert.ok(fills.columns.some(column => column.field === "reason"));
  assert.equal(fills.data[0].reason, "Entry condition met");
  get("research-next").click();
  await tick();
  assert.equal(globalThis.researchTestTables["research-orders-table"].data.length, 1);
  assert.equal(globalThis.researchTestTables["research-orders-table"].data[0].status,
    "Simulated cancellation signaled");
  assert.equal(globalThis.researchTestTables["research-fills-table"].data.length, 0);
});

test("refresh preserves table scroll while simulation and journal data change", async t => {
  const saved = run("running", { state: "running", active: true });
  saved.profile.execution = "simulated";
  saved.profile.configuration = { name: "Strategy" };
  saved.strategy_state = { missing: 0, execution: { pnl: 0, costs: 0, positions: {} } };
  let version = 1;
  const { get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue([saved]);
    if (path === "research-run-series") return { points: [] };
    const result = report(saved, params.after);
    result.decisions[0].decision.details = {
      signals: Array.from({ length: 101 }, (_, index) => ({ id: `order-${version}-${index}` })),
    };
    result.decisions[0].event.data.execution = {
      fills: Array.from({ length: 101 }, (_, index) => ({ id: `fill-${version}-${index}` })),
    };
    return result;
  }, async () => ({ total: 1, rows: [{ sequence: version, reason: `reason-${version}` }] }),
  undefined, true);
  await tick();

  for (const id of ["research-orders-table", "research-fills-table"]) {
    window.jQuery(`#${id}`).bootstrapTable("selectPage", 2);
  }
  const containers = ["research-orders-table", "research-fills-table", "research-journal-table"].map(id =>
    get(id).closest(".bootstrap-table").querySelector(".fixed-table-container"));
  containers.forEach(container => { container.scrollLeft = 250; container.scrollTop = 40; });
  window.jQuery("#research-journal-table").on("pre-body.bs.table", () => {
    containers[2].scrollLeft = 0;
    containers[2].scrollTop = 0;
  });
  version = 2;
  get("research-refresh").click();
  await tick();
  await tick();

  for (const [index, id] of ["research-orders-table", "research-fills-table", "research-journal-table"].entries()) {
    assert.equal(get(id).closest(".bootstrap-table").querySelector(".fixed-table-container"), containers[index]);
    assert.equal(containers[index].scrollLeft, 250);
    assert.equal(containers[index].scrollTop, 40);
  }
  assert.match(get("research-orders-table").textContent, /order-2-100/);
  assert.match(get("research-fills-table").textContent, /fill-2-100/);
  assert.match(get("research-journal-table").textContent, /reason-2/);
});

test("journal navigation loads bounded pages and reports errors without stale rows", async t => {
  const saved = run("large-run", { cursor: 125 });
  const cursors = [];
  let fail = false;
  const { get } = await setup(t, async (path, params) => {
    if (fail) throw new Error("Database unavailable");
    if (path === "research-runs") return catalogue([saved]);
    if (path === "research-run-series") return { points: [] };
    cursors.push(params.after);
    return report(saved, params.after);
  });

  assert.equal(get("research-next").disabled, false);
  get("research-next").click();
  await tick();
  assert.deepEqual(cursors, [0, 100]);
  assert.match(get("research-page").textContent, /Events 101-125/);
  assert.equal(get("research-next").disabled, true);
  get("research-previous").click();
  await tick();
  assert.deepEqual(cursors, [0, 100, 0]);
  assert.match(get("research-page").textContent, /Events 1-100/);

  fail = true;
  get("research-refresh").click();
  await tick();
  assert.equal(get("research-journal-table").textContent, "");
  assert.equal(get("research-progress").textContent, "");
  assert.match(get("research-message").textContent, /Database unavailable/);
  assert.equal(get("research-start-run").disabled, true);
  assert.equal(get("research-resume").disabled, true);
});

test("late journal responses cannot replace another selected run", async t => {
  const runs = [run("A"), run("B")];
  let hold = false, finish;
  const { dom, get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue(runs);
    if (hold && params.run_id === "A") return new Promise(resolve => { finish = resolve; });
    return report(runs.find(item => item.run_id === params.run_id));
  });
  hold = true;
  get("research-refresh").click();
  await tick();
  get("research-run").value = "B";
  get("research-run").dispatchEvent(new dom.window.Event("change"));
  await tick();
  assert.equal(globalThis.researchTestTables["research-journal-table"].scope, "B");
  finish(report(runs[0]));
  await tick();
  assert.equal(get("research-run").value, "B");
  assert.equal(globalThis.researchTestTables["research-journal-table"].scope, "B");
});

test("old backends show restart guidance and rejected starts do not imply success", async t => {
  let old = true;
  const { dom, get } = await setup(t, async () => {
    if (old) throw new Error("unknown path /api/research-runs");
    return catalogue();
  }, async () => { throw new Error("Missing underlying data"); });
  assert.match(get("research-message").textContent, /Restart the viewer after active downloads finish/);
  assert.equal(get("research-start-run").disabled, true);
  old = false;
  get("research-refresh").click();
  await tick();
  get("research-start").value = "2026-12-28";
  get("research-end").value = "2026-12-28";
  get("research-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  await tick();
  assert.match(get("research-message").textContent, /Research request failed: Missing underlying data/);
  assert.match(get("research-message").textContent, /Check saved runs before retrying/);
  assert.equal(get("research-start-run").disabled, false);
});

test("loading the Markdown strategy prepares a new run without starting or changing saved runs", async t => {
  const saved = run("existing");
  saved.strategy_state.last_regime = { direction: "BULLISH", direction_status: "CONFIRMED", volatility: "NORMAL" };
  Object.assign(saved.strategy_state, { research_signals: 1, selected_events: 1, warmup_events: 100 });
  const { get, module, dom } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue([saved]);
    const result = report(saved, params.after);
    result.decisions[0].decision.details = { candidate: "BULLISH", direction: "BULLISH",
      direction_status: "CONFIRMED", volatility: "NORMAL", research_signal: true };
    return result;
  });
  get("research-start").value = "2026-12-28";
  await module.loadResearchStrategy({ strategy: "md-regime-v1", symbol: "NSE:NIFTY50-INDEX", interval: "5" });
  assert.equal(get("research-strategy").value, "md-regime-v1");
  assert.equal(get("research-start").value, "2026-12-28");
  assert.equal(get("research-run").value, "existing");
  assert.equal(dom.window.document.activeElement, get("research-start"));
  assert.match(get("research-description").textContent, /Markdown regime/);
  assert.match(get("research-regime").textContent, /BULLISH.*CONFIRMED.*warm-up candles: 100/);
  assert.ok(globalThis.researchTestTables["research-journal-table"].columns.some(item => item.field === "direction"));
  assert.ok(globalThis.researchTestTables["research-journal-table"].columns.some(item => item.field === "signal"));
  await assert.rejects(module.loadResearchStrategy(undefined), /Restart the viewer after active downloads finish/);
});
