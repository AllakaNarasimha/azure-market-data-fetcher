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

function chooseDates(get, dates) {
  if (get("pv-date-calendar").hidden) get("pv-date-picker").click();
  for (const button of get("pv-date-calendar").querySelectorAll('button[aria-pressed]')) {
    const selected = dates === null || dates.includes(button.getAttribute("aria-label"));
    if ((button.getAttribute("aria-pressed") === "true") !== selected && !button.disabled) {
      get("pv-date-calendar").querySelector(`[aria-label="${button.getAttribute("aria-label")}"]`).click();
    }
  }
  get("pv-date-calendar").querySelector('[aria-label="Apply date selection"]').click();
}

async function setup(t, handler, postHandler = async () => { throw new Error("Unexpected mutation"); },
  definitions = async () => ({ definitions: [] }), realTables = false) {
  const dom = new JSDOM(readFileSync(new URL("../index.html", import.meta.url), "utf8"),
    { url: "http://127.0.0.1:8765", runScripts: "outside-only", pretendToBeVisual: true });
  for (const asset of ["../node_modules/jquery/dist/jquery.min.js",
    "../node_modules/bootstrap-table/dist/bootstrap-table.min.js"]) {
    dom.window.eval(readFileSync(new URL(asset, import.meta.url), "utf8"));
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
  mocks["/static/position-view.js"] = readFileSync(new URL("../position-view.js", import.meta.url), "utf8")
    .replace('"./data-table.js"', `"${new URL("../data-table.js", import.meta.url).href}"`);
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

test("loads a compact event page while displaying saved results", async t => {
  const saved = run("saved-run");
  let pageRequest;
  const { get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue([saved]);
    if (path === "research-run") {
      pageRequest = params;
      return report(saved);
    }
    throw new Error(`Unexpected API ${path}`);
  });
  assert.equal(pageRequest.include_options, "0");
  assert.ok(globalThis.researchTestTables["research-journal-table"].columns
    .some(item => item.field === "trading_date" && item.title === "Trading date"));
  assert.match(get("research-progress").textContent, /processed: 1/);
});

test("shows committed trading-date progress for paused and failed runs", async t => {
  const saved = run("paused", { state: "paused", cursor: 76 });
  saved.date_progress = { completed: 1, total: 2, last_completed: "2026-12-21", partial: "2026-12-22" };
  const { get } = await setup(t, async path => path === "research-runs" ? catalogue([saved]) : report(saved));
  assert.match(get("research-progress").textContent, /Trading dates completed: 1\/2; last completed: 2026-12-21; partially processed: 2026-12-22/);
  saved.state = "failed";
  saved.error = "Source changed";
  get("research-refresh").click();
  await tick();
  assert.match(get("research-progress").textContent, /State: failed/);
  assert.match(get("research-progress").textContent, /partially processed: 2026-12-22/);
  assert.match(get("research-progress").textContent, /Error: Source changed/);
});

test("calendar selects all dates, applies multiple dates once, and supports an empty selection", async t => {
  const saved = run("multi-dates", { cursor: 3 });
  saved.profile.execution = "simulated";
  saved.profile.configuration = { name: "Multi dates" };
  saved.strategy_state.execution = { positions: {}, pnl: 0, costs: 0 };
  const dates = ["2026-12-21", "2026-12-22", "2026-12-23"];
  const positions = dates.map(date => ({ id: "leg-1", selection_id: `${date}:leg-1`,
    trading_date: date, status: "closed", quantity: 65, strike: 100, expiry: "2026-12-29",
    option_type: "CE", entry_price: 5, pnl: 10 }));
  const requests = [], queries = [];
  const { get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue([saved]);
    if (path === "research-run-series") return { points: dates.map(date => ({ as_of: `${date}T09:20:00`, pnl: 10 })) };
    requests.push(params);
    const result = report(saved);
    const selected = params.trading_dates ? JSON.parse(params.trading_dates) : dates;
    result.decisions = result.decisions.filter(row => selected.includes(dates[row.event.sequence - 1]));
    for (const row of result.decisions) {
      row.event.as_of = `${dates[row.event.sequence - 1]}T09:20:00`;
      row.event.data.execution = { positions: {}, spot: 100, pnl: 0 };
    }
    result.positions = Number(params.positions_cursor) === saved.cursor ? null : positions;
    result.trading_dates = dates.map((date, index) => ({
      date, first_sequence: index + 1, last_sequence: index + 1, events: 1,
    }));
    return result;
  }, async (_path, params) => { queries.push(params); return { rows: [], total: 0 }; });
  get("pv-date-picker").click();
  const calendar = get("pv-date-calendar");
  assert.equal(calendar.querySelector('[aria-label="Show all journal dates"]').getAttribute("aria-checked"), "true");
  for (const date of dates) assert.equal(calendar.querySelector(`[aria-label="${date}"]`).getAttribute("aria-pressed"), "true");
  calendar.querySelector('[aria-label="2026-12-22"]').click();
  assert.equal(calendar.hidden, false);
  assert.equal(requests.length, 1);
  assert.equal(get("pv-legs").children.length, 3);
  assert.equal(calendar.querySelector('[aria-label="Show all journal dates"]').getAttribute("aria-checked"), "mixed");
  calendar.querySelector('[aria-label="Apply date selection"]').click();
  assert.equal(get("pv-legs").children.length, 2);
  await tick();
  assert.deepEqual(JSON.parse(requests.at(-1).trading_dates), [dates[0], dates[2]]);
  assert.match(get("pv-date-picker").textContent, /2 dates selected/);
  assert.match(get("pv-bar-label").textContent, /Event 3/);
  assert.equal(get("research-next").disabled, true);
  await globalThis.researchTestTables["research-journal-table"].fetchRows({ selected: '{"quality":["Valid"]}' });
  assert.deepEqual(JSON.parse(queries.at(-1).selected), { quality: ["Valid"], trading_date: [dates[0], dates[2]] });
  get("pv-date-picker").click();
  calendar.querySelector('[aria-label="Show all journal dates"]').click();
  calendar.querySelector('[aria-label="Show all journal dates"]').click();
  calendar.querySelector('[aria-label="Apply date selection"]').click();
  assert.equal(get("pv-legs").children.length, 0);
  await tick();
  assert.deepEqual(JSON.parse(requests.at(-1).trading_dates), []);
  assert.equal(get("pv-date-picker").textContent, "No dates selected");
  assert.match(get("research-page").textContent, /No committed events/);
  const before = queries.length;
  await globalThis.researchTestTables["research-journal-table"].fetchRows({ selected: "{}" });
  assert.equal(queries.length, before);
  chooseDates(get, null);
  await tick();
  assert.equal(get("pv-legs").children.length, 3);
  assert.equal(get("pv-date-picker").textContent, "All dates");
});

test("calendar preserves draft selection across months and Cancel leaves the applied dates unchanged", async t => {
  const saved = run("calendar-months", { cursor: 3 });
  saved.last_as_of = "2026-12-31T09:20:00";
  saved.profile.execution = "simulated";
  saved.profile.configuration = { name: "Months" };
  saved.strategy_state.execution = { positions: {}, pnl: 0, costs: 0 };
  const dates = ["2026-12-31", "2027-01-01", "2027-01-02"];
  const result = { ...report(saved), positions: [], trading_dates: dates.map((date, index) => ({
    date, first_sequence: index + 1, last_sequence: index + 1, events: 1,
  })) };
  const requests = [];
  const { get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue([saved]);
    if (path === "research-run-series") return { points: [] };
    requests.push(params);
    return result;
  });
  const calendar = get("pv-date-calendar");
  get("pv-date-picker").click();
  calendar.querySelector('[aria-label="2026-12-31"]').click();
  calendar.querySelector('[aria-label="Next month"]').click();
  assert.equal(calendar.querySelector('[aria-label="2027-01-02"]').getAttribute("aria-pressed"), "true");
  calendar.querySelector('[aria-label="2027-01-01"]').click();
  calendar.querySelector('[aria-label="Cancel date selection"]').click();
  assert.equal(calendar.hidden, true);
  assert.equal(get("pv-date-picker").textContent, "All dates");
  assert.equal(requests.length, 1);
  get("pv-date-picker").click();
  assert.equal(calendar.querySelector('[aria-label="2026-12-31"]').getAttribute("aria-pressed"), "true");
  calendar.querySelector('[aria-label="Next month"]').click();
  assert.equal(calendar.querySelector('[aria-label="2027-01-01"]').getAttribute("aria-pressed"), "true");
  calendar.querySelector('[aria-label="2027-01-01"]').click();
  calendar.querySelector('[aria-label="Apply date selection"]').click();
  await tick();
  assert.deepEqual(JSON.parse(requests.at(-1).trading_dates), [dates[0], dates[2]]);
});

test("positions follow the full date scope rather than the event slider and select repeated legs independently", async t => {
  const saved = run("position-dates", { cursor: 102 });
  saved.profile.execution = "simulated";
  saved.profile.configuration = { name: "Date positions" };
  saved.strategy_state.execution = { pnl: 30, costs: 0, positions: {} };
  const positions = ["2026-12-21", "2026-12-22"].map((date, index) => ({
    id: "leg-1", selection_id: `${date}:leg-1`, trading_date: date,
    status: "closed", entry_at: `${date}T09:20:00+05:30`, exit_at: `${date}T09:30:00+05:30`,
    expiry: "2026-12-29", strike: 100, option_type: "CE", quantity: 65, lot_size: 65,
    entry_price: 5, exit_price: 6, pnl: (index + 1) * 10,
  }));
  const { dom, get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue([saved]);
    if (path === "research-run-series") return { points: [] };
    const result = report(saved, Number(params.after));
    result.positions = params.trading_date ? positions.filter(p => p.trading_date === params.trading_date) : positions;
    result.trading_dates = [
      { date: "2026-12-21", first_sequence: 1, last_sequence: 101, events: 101 },
      { date: "2026-12-22", first_sequence: 102, last_sequence: 102, events: 1 },
    ];
    for (const row of result.decisions) {
      row.event.as_of = `${row.event.sequence < 102 ? "2026-12-21" : "2026-12-22"}T09:20:00+05:30`;
      row.event.data.execution = { pnl: 0, costs: 0, spot: 100, positions: row.event.sequence === 1
        ? { "leg-1": { ...positions[0], status: "open" } } : {} };
    }
    return result;
  });
  assert.equal(get("pv-legs").children.length, 2);
  assert.match(get("pv-legs").textContent, /2026-12-21/);
  assert.match(get("pv-legs").textContent, /2026-12-22/);
  get("pv-bar").value = "0";
  get("pv-bar").dispatchEvent(new dom.window.Event("input"));
  assert.equal(get("pv-legs").children.length, 2);
  assert.equal(get("pv-payoff").querySelectorAll("polyline").length, 1);
  get("pv-legs").querySelector("input").click();
  assert.deepEqual([...get("pv-legs").querySelectorAll("input")].map(input => input.checked), [false, true]);
  assert.equal(get("pv-closed-greeks").querySelectorAll("tbody tr").length, 1);
  assert.equal(get("pv-payoff").querySelectorAll("polyline").length, 0);
  get("research-next").click();
  await tick();
  assert.equal(get("pv-legs").children.length, 2);
  chooseDates(get, ["2026-12-21"]);
  await tick();
  assert.equal(get("pv-legs").children.length, 1);
  assert.match(get("pv-legs").textContent, /2026-12-21/);
  chooseDates(get, null);
  await tick();
  assert.equal(get("pv-legs").children.length, 2);
});

test("date switching filters cached positions immediately and keeps them when event loading fails", async t => {
  const saved = run("cached-positions", { cursor: 2 });
  saved.profile.execution = "simulated";
  saved.profile.configuration = { name: "Cached strategy" };
  saved.strategy_state.execution = { pnl: 30, costs: 0, positions: {} };
  const positions = ["2026-12-21", "2026-12-22"].map(date => ({
    id: "leg-1", selection_id: `${date}:leg-1`, trading_date: date,
    status: "closed", expiry: "2026-12-29", strike: 100, option_type: "CE", quantity: 65,
    entry_price: 5, pnl: 10,
  }));
  const result = { ...report(saved), positions, trading_dates: positions.map((p, index) => ({
    date: p.trading_date, first_sequence: index + 1, last_sequence: index + 1, events: 1,
  })) };
  for (const row of result.decisions) row.event.data.execution = { positions: {}, pnl: 0, spot: 100 };
  let rejectDate;
  const requests = [];
  const { get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue([saved]);
    if (path === "research-run-series") return { points: [] };
    requests.push(params);
    if (params.trading_date) return new Promise((_, reject) => { rejectDate = reject; });
    return result;
  });
  assert.equal(requests[0].positions_cursor, "-1");
  chooseDates(get, ["2026-12-21"]);
  assert.equal(get("research-position-view").hidden, false);
  assert.equal(get("pv-legs").children.length, 1);
  assert.match(get("pv-legs").textContent, /2026-12-21/);
  await tick();
  assert.equal(requests.at(-1).positions_cursor, "2");
  rejectDate(new Error("Events unavailable"));
  await tick();
  assert.match(get("research-message").textContent, /Events unavailable/);
  assert.equal(get("research-position-view").hidden, false);
  assert.equal(get("pv-legs").children.length, 1);
});

test("date revisits reuse the checkpoint cache and new progress replaces it without leaking across runs", async t => {
  const saved = run("cached-progress", { cursor: 2 }), other = run("other-positions");
  for (const item of [saved, other]) {
    item.profile.execution = "simulated";
    item.profile.configuration = { name: item.run_id };
    item.strategy_state.execution = { positions: {}, pnl: 0, costs: 0 };
  }
  const dates = ["2026-12-21", "2026-12-22"];
  const position = (date, id) => ({ id, trading_date: date, selection_id: `${date}:${id}`,
    status: "closed", expiry: "2026-12-29", strike: 100, option_type: "CE", quantity: 65,
    entry_price: 5, pnl: 10 });
  const positions = dates.map(date => position(date, "leg-1"));
  const requests = [];
  let catalogues = 0, seriesRequests = 0;
  const { dom, get } = await setup(t, async (path, params) => {
    if (path === "research-runs") { catalogues++; return catalogue([saved, other]); }
    if (path === "research-run-series") { seriesRequests++; return { points: [] }; }
    requests.push(params);
    const current = params.run_id === saved.run_id ? saved : other;
    const result = report({ ...current });
    result.positions = Number(params.positions_cursor) === current.cursor ? null :
      current === saved ? [...positions] : [position(dates[0], "other-leg")];
    result.trading_dates = dates.map((date, index) => ({
      date, first_sequence: index + 1, last_sequence: index + 1, events: 1,
    }));
    for (const row of result.decisions) {
      row.event.as_of = `${params.trading_date || dates[0]}T09:20:00+05:30`;
      row.event.data.execution = { positions: {}, pnl: 0, spot: 100 };
    }
    return result;
  });
  const select = date => {
    chooseDates(get, date ? [date] : null);
  };
  select(dates[0]);
  assert.equal(get("pv-legs").children.length, 1);
  await tick();
  select("");
  assert.equal(get("pv-legs").children.length, 2);
  await tick();
  assert.equal(catalogues, 1);
  assert.equal(seriesRequests, 1);
  assert.deepEqual(requests.map(params => params.positions_cursor), ["-1", "2", "2"]);
  saved.cursor = 3;
  positions.push(position(dates[1], "leg-2"));
  select(dates[1]);
  assert.equal(get("pv-legs").children.length, 1);
  await tick();
  assert.equal(get("pv-legs").children.length, 2);
  assert.equal(requests.at(-1).positions_cursor, "2");
  select("");
  assert.equal(get("pv-legs").children.length, 3);
  await tick();
  assert.equal(requests.at(-1).positions_cursor, "3");
  get("research-run").value = other.run_id;
  get("research-run").dispatchEvent(new dom.window.Event("change"));
  await tick();
  assert.equal(requests.at(-1).positions_cursor, "-1");
  assert.equal(get("pv-legs").children.length, 1);
  assert.equal(get("pv-legs").querySelector("input").getAttribute("aria-label"),
    "Include other-leg on 2026-12-21");
});

test("journal calendar enables only committed dates and loads a date beyond the current page", async t => {
  const saved = run("calendar", { cursor: 101 });
  saved.profile.execution = "simulated";
  saved.profile.configuration = { name: "Calendar strategy" };
  saved.strategy_state.execution = { pnl: 0, costs: 0, positions: {} };
  const requests = [], queries = [];
  const { get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue([saved]);
    if (path === "research-run-series") return { points: [] };
    requests.push(params);
    const result = report(saved, params.after);
    result.trading_dates = [
      { date: "2026-12-21", first_sequence: 1, last_sequence: 100, events: 100 },
      { date: "2026-12-23", first_sequence: 101, last_sequence: 101, events: 1 },
    ];
    if (params.trading_date === "2026-12-23") result.decisions = [report(saved, 100).decisions[0]];
    for (const row of result.decisions) {
      row.event.as_of = `${params.trading_date || "2026-12-21"}T09:20:00+05:30`;
      row.event.data.execution = { pnl: 0, costs: 0, positions: {} };
    }
    return result;
  }, async (_path, params) => { queries.push(params); return { rows: [], total: 0 }; });
  assert.equal(get("pv-date-picker").disabled, false);
  get("pv-date-picker").click();
  const calendar = get("pv-date-calendar");
  assert.equal(calendar.hidden, false);
  assert.equal(calendar.querySelector('[aria-label="2026-12-22"]').disabled, true);
  assert.equal(calendar.querySelector('[aria-label="2026-12-23"]').disabled, false);
  chooseDates(get, ["2026-12-23"]);
  await tick();
  await tick();
  assert.equal(requests.at(-1).trading_date, "2026-12-23");
  assert.equal(requests.at(-1).after, 0);
  assert.match(get("pv-date-picker").textContent, /2026-12-23/);
  assert.match(get("pv-bar-label").textContent, /Event 101/);
  assert.equal(get("research-next").disabled, true);
  assert.equal(calendar.hidden, true);
  await globalThis.researchTestTables["research-journal-table"].fetchRows({
    run_id: saved.run_id, selected: '{"quality":["Valid"]}' });
  assert.deepEqual(JSON.parse(queries.at(-1).selected),
    { quality: ["Valid"], trading_date: ["2026-12-23"] });
  get("pv-date-picker").click();
  calendar.querySelector('[aria-label="Show all journal dates"]').click();
  calendar.querySelector('[aria-label="Apply date selection"]').click();
  assert.equal(get("research-date-loading").hidden, false);
  await tick();
  await tick();
  assert.equal(get("research-date-loading").hidden, true);
  assert.equal(requests.at(-1).trading_date, undefined);
  assert.match(get("pv-date-picker").textContent, /All dates/);
  chooseDates(get, ["2026-12-21"]);
  await tick();
  await tick();
  assert.match(get("research-page").textContent, /Events 1-100/);
  assert.equal(get("research-next").disabled, true);
});

for (const outcome of ["success", "failure"]) {
  test(`date switching shows indeterminate progress until ${outcome}`, async t => {
    const saved = run("calendar-progress");
    const result = { ...report(saved), trading_dates: [
      { date: "2026-12-28", first_sequence: 1, last_sequence: 1, events: 1 },
      { date: "2026-12-29", first_sequence: 2, last_sequence: 2, events: 1 },
    ] };
    let finish;
    const { get } = await setup(t, async (path, params) => {
      if (path === "research-runs") return catalogue([saved]);
      if (path === "research-run-series") return { points: [] };
      if (params.trading_date) return new Promise((resolve, reject) => {
        finish = () => outcome === "success" ? resolve(result) : reject(new Error("Journal unavailable"));
      });
      return result;
    });
    const loading = get("research-date-loading");
    assert.equal(loading.hidden, true);
    chooseDates(get, ["2026-12-28"]);
    assert.equal(loading.hidden, false);
    assert.equal(loading.querySelector("progress").hasAttribute("value"), false);
    assert.equal(get("research-position-view").contains(loading), false);
    assert.equal(get("pv-date-picker").disabled, true);
    await tick();
    assert.equal(loading.hidden, false);
    finish();
    await tick();
    assert.equal(loading.hidden, true);
    if (outcome === "failure") assert.match(get("research-message").textContent, /Journal unavailable/);
    else assert.equal(get("pv-date-picker").textContent, "2026-12-28");
  });
}

test("changing runs discards a pending calendar date response", async t => {
  const runs = [run("calendar-A"), run("calendar-B")];
  let finish;
  const datedReport = saved => ({ ...report(saved), trading_dates: [
    { date: "2026-12-28", first_sequence: 1, last_sequence: 1, events: 1 },
    { date: "2026-12-29", first_sequence: 2, last_sequence: 2, events: 1 },
  ] });
  const { dom, get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue(runs);
    if (path === "research-run-series") return { points: [] };
    if (params.trading_date) return new Promise(resolve => { finish = resolve; });
    return datedReport(runs.find(saved => saved.run_id === params.run_id));
  });
  chooseDates(get, ["2026-12-28"]);
  await tick();
  assert.equal(typeof finish, "function");
  assert.equal(get("research-date-loading").hidden, false);
  get("research-run").value = "calendar-B";
  get("research-run").dispatchEvent(new dom.window.Event("change"));
  assert.equal(get("research-date-loading").hidden, true);
  await tick();
  finish(datedReport(runs[0]));
  await tick();
  assert.equal(get("research-run").value, "calendar-B");
  assert.equal(globalThis.researchTestTables["research-journal-table"].scope, "calendar-B");
  assert.equal(get("pv-date-picker").textContent, "All dates");
  assert.equal(get("pv-date-calendar").hidden, true);
  assert.equal(get("research-date-loading").hidden, true);
});

test("retries status polling after a timeout and displays completion", async t => {
  const saved = run("background", { state: "running", cursor: 0, active: true });
  let polls = 0;
  const { get } = await setup(t, async path => {
    if (path === "research-runs") return catalogue([{ ...saved }]);
    if (path === "research-run-status") {
      polls++;
      if (polls === 1) throw new Error("connection timed out");
      Object.assign(saved, { state: "complete", cursor: 1, worker_active: false });
      return saved;
    }
    return report({ ...saved });
  });
  await new Promise(resolve => setTimeout(resolve, 1200));
  assert.match(get("research-message").textContent, /status.*connection timed out.*retrying/i);
  assert.match(get("research-progress").textContent, /State: running/);
  await new Promise(resolve => setTimeout(resolve, 3200));
  assert.equal(polls, 2);
  assert.match(get("research-progress").textContent, /State: complete/);
});

test("tracks another active run while viewing a completed journal", async t => {
  const saved = run("saved");
  const active = run("other", { state: "running", active: true });
  let polled;
  const { get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue([{ ...saved }, { ...active }]);
    if (path === "research-run-status") {
      polled = params.run_id;
      Object.assign(active, { state: "complete", worker_active: false });
      return { ...active };
    }
    return report({ ...saved });
  });
  assert.match(get("research-active").textContent, /Active strategy runs: 1/);
  await new Promise(resolve => setTimeout(resolve, 1200));
  assert.equal(polled, "other");
  assert.match(get("research-active").textContent, /No tracked strategy runs are active/);
});

test("selecting a journal loads its matching strategy and run settings without resetting edits on refresh", async t => {
  const first = { name: "First", interval: 5, entry_time: "09:20", exit_time: "15:20",
    rules: { second: 2, first: 1 } };
  const second = { name: "Second", interval: 15, entry_time: "09:30", exit_time: "15:00" };
  const runs = [run("A"), run("B")];
  runs[0].profile = { ...runs[0].profile, strategy: "options-builder",
    configuration: { ...first, rules: { first: 1, second: 2 }, interval: 30,
      entry_time: "10:15", exit_time: "14:15" },
    source: { ...runs[0].profile.source, start: "2026-12-01", end: "2026-12-02", interval: 30 } };
  runs[1].profile = { ...runs[1].profile, strategy: "options-builder", configuration: second,
    source: { ...runs[1].profile.source, start: "2026-12-03", end: "2026-12-04", interval: 15 } };
  const { dom, get } = await setup(t, async (path, params) =>
    path === "research-runs" ? catalogue(runs) : report(runs.find(item => item.run_id === params.run_id)),
  undefined, async () => ({ definitions: [{ id: "first", definition: first, revision: 1 },
    { id: "second", definition: second, revision: 2 }] }));
  assert.equal(get("saved-backtest-strategy").value, "saved:first");
  assert.equal(get("saved-backtest-start").value, "2026-12-01");
  assert.equal(get("saved-backtest-end").value, "2026-12-02");
  assert.equal(get("saved-backtest-interval").value, "30");
  assert.equal(get("saved-backtest-entry-time").value, "10:15");
  assert.equal(get("saved-backtest-exit-time").value, "14:15");
  get("saved-backtest-start").value = "2026-11-30";
  get("saved-backtest-entry-time").value = "11:00";
  get("research-refresh").click();
  await tick();
  assert.equal(get("saved-backtest-start").value, "2026-11-30");
  assert.equal(get("saved-backtest-entry-time").value, "11:00");
  get("research-run").value = "B";
  get("research-run").dispatchEvent(new dom.window.Event("change"));
  await tick();
  assert.equal(get("saved-backtest-strategy").value, "saved:second");
  assert.equal(get("saved-backtest-start").value, "2026-12-03");
  assert.equal(get("saved-backtest-end").value, "2026-12-04");
  assert.equal(get("saved-backtest-interval").value, "15");
  assert.equal(get("saved-backtest-entry-time").value, "09:30");
  assert.equal(get("saved-backtest-exit-time").value, "15:00");
  assert.match(get("saved-backtest-selection-status").textContent, /latest saved strategy revision/);
});

test("journal settings wait for a late strategy catalogue", async t => {
  const definition = { name: "Delayed", interval: 5, entry_time: "09:20", exit_time: "15:20" };
  const saved = run("delayed");
  saved.profile.strategy = "options-builder";
  saved.profile.configuration = definition;
  let finish;
  const { get } = await setup(t, async path => path === "research-runs" ? catalogue([saved]) : report(saved),
    undefined, () => new Promise(resolve => { finish = resolve; }));
  assert.equal(get("saved-backtest-start-run").disabled, true);
  assert.equal(get("saved-backtest-start").disabled, true);
  finish({ definitions: [{ id: "delayed", definition, revision: 1 }] });
  await tick();
  assert.equal(get("saved-backtest-strategy").value, "saved:delayed");
  assert.equal(get("saved-backtest-start").value, "2026-12-28");
  assert.equal(get("saved-backtest-entry-time").value, "09:20");
  assert.equal(get("saved-backtest-start-run").disabled, false);
  assert.equal(get("saved-backtest-start").disabled, false);
});

test("changed or ambiguous saved strategies require an explicit choice", async t => {
  const definition = { name: "Duplicate", interval: 5, entry_time: "09:20", exit_time: "15:20", target: 100 };
  const runs = [run("ambiguous"), run("changed")];
  for (const saved of runs) {
    saved.profile.strategy = "options-builder";
    saved.profile.configuration = { ...definition };
  }
  runs[1].profile.configuration.target = 200;
  runs[1].profile.configuration.entry_time = "10:00";
  const { dom, get } = await setup(t, async (path, params) =>
    path === "research-runs" ? catalogue(runs) : report(runs.find(item => item.run_id === params.run_id)),
  undefined, async () => ({ definitions: [{ id: "one", definition }, { id: "two", definition }] }));
  assert.equal(get("saved-backtest-strategy").value, "");
  assert.equal(get("saved-backtest-start-run").disabled, true);
  assert.equal(get("saved-backtest-start").value, "2026-12-28");
  assert.match(get("saved-backtest-selection-status").textContent, /No unique current strategy/);
  get("research-refresh").click();
  await tick();
  assert.equal(get("saved-backtest-strategy").value, "");
  get("research-run").value = "changed";
  get("research-run").dispatchEvent(new dom.window.Event("change"));
  await tick();
  assert.equal(get("saved-backtest-strategy").value, "");
  assert.equal(get("saved-backtest-start-run").disabled, true);
  get("saved-backtest-strategy").value = "saved:one";
  get("saved-backtest-strategy").dispatchEvent(new dom.window.Event("change"));
  assert.equal(get("saved-backtest-start-run").disabled, false);
  assert.equal(get("saved-backtest-entry-time").value, "10:00");
});

test("a failed journal load does not overwrite a manually configured backtest on retry", async t => {
  const definition = { name: "Saved", interval: 5, entry_time: "09:20", exit_time: "15:20" };
  const saved = run("saved");
  saved.profile.strategy = "options-builder";
  saved.profile.configuration = definition;
  let fail = true;
  const { dom, get } = await setup(t, async path => {
    if (path === "research-runs") return catalogue([saved]);
    if (fail) throw new Error("Journal unavailable");
    return report(saved);
  }, undefined, async () => ({ definitions: [{ id: "saved", definition }] }));
  assert.match(get("saved-backtest-selection-status").textContent, /Unable to load/);
  get("saved-backtest-strategy").value = "saved:saved";
  get("saved-backtest-strategy").dispatchEvent(new dom.window.Event("change"));
  get("saved-backtest-start").value = "2026-12-01";
  get("saved-backtest-entry-time").value = "10:00";
  fail = false;
  get("research-refresh").click();
  await tick();
  assert.equal(get("saved-backtest-start").value, "2026-12-01");
  assert.equal(get("saved-backtest-entry-time").value, "10:00");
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

  assert.match(get("research-active").textContent, /No tracked strategy runs are active/);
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
  assert.match(get("research-running").textContent, /Short straddle.*backtest-1/);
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
  get("research-refresh").click();
  await tick();
  assert.match(get("saved-backtest-message").textContent, /No saved options strategies/);
  assert.equal(get("saved-backtest-start-run").disabled, true);
  assert.equal(get("saved-backtest-interval").disabled, true);
  assert.equal(get("saved-backtest-entry-time").disabled, true);
  assert.equal(get("saved-backtest-exit-time").disabled, true);
});

test("saved-strategy loading errors do not prevent viewing an existing journal", async t => {
  const saved = run("existing");
  const { get } = await setup(t, async path => path === "research-runs" ? catalogue([saved]) : report(saved),
    undefined, async () => {
    throw new Error("Journal unavailable");
  });
  assert.match(get("saved-backtest-message").textContent, /Journal unavailable/);
  assert.equal(get("saved-backtest-start-run").disabled, true);
  assert.equal(get("research-run").value, "existing");
  assert.match(get("research-progress").textContent, /processed: 1/);
});

test("saved running state without a local worker is not presented as an active strategy", async t => {
  const saved = run("interrupted", { state: "running" });
  saved.profile.configuration = { name: "Interrupted strategy" };
  const { get } = await setup(t, async (path, params) =>
    path === "research-runs" ? catalogue([saved]) : report(saved, params.after));
  assert.match(get("research-active").textContent, /No tracked strategy runs are active/);
  assert.match(get("research-run").selectedOptions[0].textContent, /Interrupted strategy.*no active worker here/);
  assert.match(get("research-progress").textContent, /No worker on this server/);
});

test("lists other viewer processes and requests a confirmed safe stop", async t => {
  let saved = run("remote", { state: "running", active: true }), submitted;
  saved.profile.configuration = { name: "Remote strategy" };
  saved.worker_owner = { pid: 12345, host: "other-viewer", local: false, unresponsive: true };
  const { dom, get } = await setup(t, async (path, params) =>
    path === "research-runs" ? catalogue([saved]) : report(saved, params.after),
  async (path, body) => {
    submitted = { path, body };
    saved = { ...saved, pausing: true };
    return report(saved);
  });
  assert.match(get("research-running").textContent, /Remote strategy.*process 12345 on other-viewer/);
  assert.match(get("research-running").textContent, /heartbeat delayed/);
  dom.window.confirm = () => false;
  get("research-running").querySelector("button").click();
  assert.equal(submitted, undefined);
  dom.window.confirm = () => true;
  get("research-running").querySelector("button").click();
  await tick();
  assert.deepEqual(submitted, { path: "research-runs/control", body: { run_id: "remote", action: "pause" } });
  assert.match(get("research-running").textContent, /stop requested/);
  assert.equal(get("research-running").querySelector("button").disabled, true);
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
  get("saved-backtest-start").value = "2026-09-01";
  get("saved-backtest-end").value = "2026-12-24";
  get("saved-backtest-interval").value = "60";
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
    quantity: 65, signal_at: saved.last_as_of, reason: "Entry condition met",
    link_context: { kind: "linked_renewal", link_id: "leg-1:leg-2", cycle: 1,
      trigger_leg: "leg-1", trigger_order_id: "previous:leg-1:close",
      trigger_at: "2026-12-28T09:15:00+05:30", trigger_reason: "Leg exit condition met",
      previous_leg_ids: ["leg-1", "leg-2"] } };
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
  assert.ok(orders.columns.some(column => column.field === "link_cause"));
  assert.match(orders.data[0].link_cause, /Linked renewal triggered by leg-1/);
  assert.equal(orders.data[0].link_cycle, "Cycle 1");
  const fills = globalThis.researchTestTables["research-fills-table"];
  assert.equal(fills.data.length, 1);
  assert.ok(fills.columns.some(column => column.field === "reason"));
  assert.equal(fills.data[0].reason, "Entry condition met");
  assert.equal(fills.data[0].link_cause, orders.data[0].link_cause);
  assert.match(fills.data[0].link_details, /previous:leg-1:close/);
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
  assert.equal(get("research-resume").disabled, true);
});

test("late journal responses cannot replace another selected run", async t => {
  const runs = [run("A"), run("B")];
  const definitions = ["A", "B"].map(name => ({
    id: name, definition: { name, interval: 5, entry_time: name === "A" ? "09:20" : "10:00", exit_time: "15:20" },
  }));
  for (const [index, saved] of runs.entries()) {
    saved.profile.strategy = "options-builder";
    saved.profile.configuration = definitions[index].definition;
  }
  let hold = false, finish;
  const { dom, get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue(runs);
    if (hold && params.run_id === "A") return new Promise(resolve => { finish = resolve; });
    return report(runs.find(item => item.run_id === params.run_id));
  }, undefined, async () => ({ definitions }));
  hold = true;
  get("research-refresh").click();
  await tick();
  get("research-run").value = "B";
  get("research-run").dispatchEvent(new dom.window.Event("change"));
  await tick();
  assert.equal(globalThis.researchTestTables["research-journal-table"].scope, "B");
  assert.equal(get("saved-backtest-strategy").value, "saved:B");
  assert.equal(get("saved-backtest-entry-time").value, "10:00");
  finish(report(runs[0]));
  await tick();
  assert.equal(get("research-run").value, "B");
  assert.equal(globalThis.researchTestTables["research-journal-table"].scope, "B");
  assert.equal(get("saved-backtest-strategy").value, "saved:B");
  assert.equal(get("saved-backtest-entry-time").value, "10:00");
});

test("old backends show restart guidance and rejected starts do not imply success", async t => {
  let old = true;
  const { dom, get } = await setup(t, async () => {
    if (old) throw new Error("unknown path /api/research-runs");
    return catalogue();
  }, async () => { throw new Error("Missing underlying data"); }, async () => ({
    definitions: [{ id: "saved", definition: {
      name: "Saved", interval: 5, entry_time: "09:20", exit_time: "15:20",
    } }],
  }));
  assert.match(get("research-message").textContent, /Restart the viewer after active downloads finish/);
  old = false;
  get("research-refresh").click();
  await tick();
  get("saved-backtest-start").value = "2026-12-28";
  get("saved-backtest-end").value = "2026-12-28";
  get("saved-backtest-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  await tick();
  assert.match(get("saved-backtest-message").textContent, /Research request failed: Missing underlying data/);
  assert.match(get("saved-backtest-message").textContent, /Check saved runs before retrying/);
  assert.equal(get("saved-backtest-start-run").disabled, false);
});

test("existing Markdown strategy journals continue to display research results", async t => {
  const saved = run("existing");
  saved.strategy_state.last_regime = { direction: "BULLISH", direction_status: "CONFIRMED", volatility: "NORMAL" };
  Object.assign(saved.strategy_state, { research_signals: 1, selected_events: 1, warmup_events: 100 });
  const { get } = await setup(t, async (path, params) => {
    if (path === "research-runs") return catalogue([saved]);
    const result = report(saved, params.after);
    result.decisions[0].decision.details = { candidate: "BULLISH", direction: "BULLISH",
      direction_status: "CONFIRMED", volatility: "NORMAL", research_signal: true };
    return result;
  });
  assert.equal(get("research-run").value, "existing");
  assert.match(get("research-regime").textContent, /BULLISH.*CONFIRMED.*warm-up candles: 100/);
  assert.ok(globalThis.researchTestTables["research-journal-table"].columns.some(item => item.field === "direction"));
  assert.ok(globalThis.researchTestTables["research-journal-table"].columns.some(item => item.field === "signal"));
});
