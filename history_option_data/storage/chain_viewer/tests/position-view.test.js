import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";
import { blackScholes, expiryPayoff, historicalEstimates, netGreeks, payoffShape, probabilityOfProfit, renderPnl, renderPositionView, t0Payoff }
  from "../position-view.js";

const leg = (type, strike, quantity, entry, extra = {}) => ({
  id: `${type}${strike}`, status: "open", option_type: type, strike, quantity, entry_price: entry,
  expiry: "2026-12-29", lot_size: 65, ...extra,
});
const condor = [leg("PE", 90, 65, 1), leg("PE", 95, -65, 3), leg("CE", 105, -65, 3), leg("CE", 110, 65, 1)];

test("historical estimates use selected entry snapshots and keep sessions and cycles separate", () => {
  const entry = (id, cycle, date, quantity = -65) => leg("CE", 100, quantity, 5, {
    id, status: "closed", trading_date: date, entry_at: `${date}T09:20:00+05:30`,
    entry_link: { link_id: "pair", cycle },
    entry_snapshot: { spot: 100, option: { iv: 20 } },
    iv: null,
  });
  const positions = [entry("a", 0, "2026-12-21"), entry("b", 1, "2026-12-21"),
    entry("c", 0, "2026-12-22", 65)];
  const estimates = historicalEstimates(positions, 0.07);
  assert.equal(estimates.length, 3);
  assert.ok(estimates.every(item => Number.isFinite(item.probability)));
  const years = (Date.parse("2026-12-29T15:30:00+05:30") - Date.parse(positions[0].entry_at)) /
    (365 * 86400000);
  assert.ok(Math.abs(estimates[0].margin - Math.max(0, (2 * 100 * 0.2 * Math.sqrt(years) - 5) * 65)) < 1e-9);
  assert.equal(estimates[2].margin, 325);
  assert.deepEqual(historicalEstimates([positions[2]], 0.07), [estimates[2]]);
  const unavailable = historicalEstimates([{ ...positions[0], entry_snapshot: {} }], 0.07)[0];
  assert.equal(unavailable.margin, null);
  assert.equal(unavailable.probability, null);
  assert.match(unavailable.reason, /entry spot or IV/);
  const spread = [entry("short", 0, "2026-12-21"), { ...entry("hedge", 0, "2026-12-21", 65),
    strike: 110, entry_price: 1 }];
  assert.equal(historicalEstimates(spread, 0.07)[0].margin, 390);
  const mixed = historicalEstimates([spread[0], { ...spread[1], expiry: "2027-01-05" }], 0.07)[0];
  assert.equal(mixed.probability, null);
  assert.equal(mixed.margin, null);
  assert.match(mixed.reason, /Mixed expiries/);
  const missingPrice = historicalEstimates([{ ...positions[0], entry_price: undefined }], 0.07)[0];
  assert.equal(missingPrice.margin, null);
  assert.equal(missingPrice.probability, null);
});

function setupTable(t, html) {
  const dom = new JSDOM(html, { runScripts: "outside-only", pretendToBeVisual: true });
  for (const asset of ["../node_modules/jquery/dist/jquery.min.js",
    "../node_modules/bootstrap-table/dist/bootstrap-table.min.js"]) {
    dom.window.eval(readFileSync(new URL(asset, import.meta.url), "utf8"));
  }
  globalThis.document = dom.window.document;
  globalThis.window = dom.window;
  t.after(() => { delete globalThis.document; delete globalThis.window; dom.window.close(); });
  return dom;
}

test("iron condor has capped profit and loss with two breakevens", () => {
  const { maxProfit, maxLoss, breakevens } = payoffShape(condor);
  assert.equal(maxProfit, 65 * 4);
  assert.equal(maxLoss, -65);
  assert.deepEqual(breakevens, [91, 109]);
});

test("naked short call is unlimited loss and a long call unlimited profit", () => {
  assert.equal(payoffShape([leg("CE", 100, -65, 5)]).maxLoss, -Infinity);
  assert.equal(payoffShape([leg("CE", 100, 65, 5)]).maxProfit, Infinity);
  assert.equal(expiryPayoff([leg("PE", 100, 65, 5)], 120), -325);
});

test("black-scholes satisfies put-call parity and collapses to intrinsic at expiry", () => {
  const call = blackScholes("CE", 100, 100, 0.25, 0.2, 0.07), put = blackScholes("PE", 100, 100, 0.25, 0.2, 0.07);
  assert.ok(Math.abs(call - put - (100 - 100 * Math.exp(-0.07 * 0.25))) < 1e-3);
  assert.equal(blackScholes("CE", 110, 100, 0, 0.2, 0.07), 10);
});

test("T+0 needs IV on every leg and equals expiry payoff at the expiry moment", () => {
  const asOf = "2026-12-29T15:30:00+05:30";
  assert.equal(t0Payoff(condor, 100, { asOf }), null);
  const withIv = condor.map(item => ({ ...item, iv: 18 }));
  assert.ok(Math.abs(t0Payoff(withIv, 93, { asOf }) - expiryPayoff(condor, 93)) < 1e-9);
});

test("net greeks scale by signed units and stay unknown when a leg lacks one", () => {
  assert.deepEqual(netGreeks([leg("CE", 100, 65, 1, { delta: 0.5, gamma: 0.1, theta: -1, vega: 2 }),
    leg("PE", 100, -65, 1, { delta: -0.5, gamma: 0.1, theta: -1, vega: 2 })]),
  { delta: 65, gamma: 0, theta: 0, vega: 0 });
  assert.equal(netGreeks([leg("CE", 100, 65, 1, { delta: 0.5 })]).gamma, null);
});

test("renders positions and charts with journal text kept inert", t => {
  setupTable(t, `<section id="root"><input id="pv-select-all" type="checkbox"><ul id="pv-legs"></ul>
    <div id="pv-stats"></div><table id="pv-greeks"></table><table id="pv-closed-greeks"></table><table id="pv-pnl"></table>
    <div id="pv-payoff"></div><div id="pv-underlying"></div><div id="pv-equity"></div></section>`);
  const positions = { "<b>x</b>": { ...leg("CE", 100, 65, 5, { iv: 18, mark: 6, pnl: 60 }) } };
  const root = document.getElementById("root");
  const toggled = [];
  renderPositionView({
    root, rows: [{ event: { as_of: "2026-12-28T09:20:00+05:30", data: { close: 100, execution: { positions, pnl: 60, spot: 100 } } } }],
    series: [{ as_of: "2026-12-28T09:20:00+05:30", pnl: 0 }, { as_of: "2026-12-28T09:25:00+05:30", pnl: 60 }],
    index: 0, scenario: { rate: 0.07, ivShift: 0, daysAhead: 0 }, onToggle: (ids, checked) => toggled.push([ids, checked]),
  });
  assert.equal(root.hidden, false);
  assert.equal(document.querySelector("#pv-legs b"), null);
  assert.equal(document.querySelectorAll("#pv-legs li").length, 1);
  assert.match(document.querySelector("#pv-stats").textContent, /Prob\. of Profit/);
  assert.equal(document.querySelector("#pv-greeks tbody td").textContent, "<b>x</b>");
  assert.equal(document.querySelectorAll("#pv-payoff polyline").length, 2);
  assert.equal(document.querySelectorAll("#pv-equity polyline").length, 1);
  assert.equal(document.querySelectorAll("#pv-underlying polyline").length, 1);
  document.querySelector("#pv-legs input").click();
  assert.deepEqual(toggled, [[["<b>x</b>"], false]]);
});

for (const scoped of [false, true]) {
  test(`orders ${scoped ? "date-scoped" : "snapshot"} positions by entry time without changing selection or source order`, t => {
    setupTable(t, `<section id="root"><input id="pv-select-all" type="checkbox"><ul id="pv-legs"></ul>
      <div id="pv-stats"></div><table id="pv-greeks"></table><table id="pv-closed-greeks"></table><table id="pv-pnl"></table>
      <div id="pv-payoff"></div><div id="pv-underlying"></div><div id="pv-equity"></div></section>`);
    const positions = [
      leg("CE", 100, 65, 5, { id: "missing" }),
      leg("PE", 100, 65, 5, { id: "next-day", entry_at: "2026-12-23T09:00:00+05:30" }),
      leg("CE", 100, 65, 5, { id: "late-ce", entry_at: "2026-12-22T09:30:00+05:30" }),
      leg("CE", 100, 65, 5, { id: "early-ce", entry_at: "2026-12-22T09:20:00+05:30", status: "closed" }),
      leg("PE", 100, 65, 5, { id: "early-pe", entry_at: "2026-12-22T03:50:00Z" }),
      leg("PE", 100, 65, 5, { id: "late-pe", entry_at: "2026-12-22T04:00:00Z", status: "closed" }),
      leg("PE", 100, 65, 5, { id: "invalid", entry_at: "not-recorded" }),
    ].map(position => {
      const tradingDate = position.id === "next-day" ? "2026-12-23" : "2026-12-22";
      return { ...position, trading_date: tradingDate,
        ...(scoped ? { selection_id: `${tradingDate}:${position.id}` } : {}) };
    });
    const original = positions.map(position => position.id), toggled = [];
    renderPositionView({
      root: document.getElementById("root"),
      rows: [{ event: { as_of: "2026-12-23T09:35:00+05:30", data: { close: 100,
        execution: { positions: Object.fromEntries(positions.map(position => [position.id, position])), spot: 100 } } } }],
      ...(scoped ? { positions } : {}),
      series: [], index: 0, scenario: { rate: 0.07, ivShift: 0, daysAhead: 0 },
      excluded: new Set([scoped ? "2026-12-22:late-ce" : "late-ce"]),
      onToggle: (ids, checked) => toggled.push([ids, checked]),
    });
    const inputs = [...document.querySelectorAll("#pv-legs input")];
    assert.deepEqual(inputs.map(input => input.getAttribute("aria-label").split(" on ")[0]), [
      "Include early-ce", "Include early-pe", "Include late-ce", "Include late-pe",
      "Include next-day", "Include missing", "Include invalid",
    ]);
    assert.equal(inputs[2].checked, false);
    inputs[0].click();
    assert.deepEqual(toggled, [[[scoped ? "2026-12-22:early-ce" : "early-ce"], false]]);
    assert.deepEqual(positions.map(position => position.id), original);
  });
}

test("cycle filters and Select All apply only to visible positions and update historical estimates", t => {
  setupTable(t, readFileSync(new URL("../index.html", import.meta.url), "utf8"));
  const root = document.getElementById("research-position-view");
  const positions = [0, 1, 2].flatMap(cycle => ["CE", "PE"].map(type => leg(type, 100, 65, 5, {
    id: `${type}-${cycle}`, selection_id: `2026-12-21:${type}-${cycle}`, trading_date: "2026-12-21",
    status: "closed", entry_at: "2026-12-21T09:20:00+05:30", entry_link: { link_id: "pair", cycle },
    entry_snapshot: { spot: 100, option: { iv: 20 } },
  })));
  let cycles = null;
  const excluded = new Set();
  const draw = () => renderPositionView({ root, positions, rows: [], index: -1, series: [],
    scenario: { rate: 0.07 }, cycles, excluded,
    onCycles: value => { cycles = value; draw(); },
    onToggle: (ids, checked) => { for (const id of ids) checked ? excluded.delete(id) : excluded.add(id); draw(); },
  });
  draw();
  const choose = name => [...root.querySelectorAll("#pv-cycle-options label")]
    .find(label => label.textContent === name).querySelector("input").click();
  assert.equal(root.querySelectorAll("#pv-legs li").length, 6);
  choose("All cycles");
  assert.equal(root.querySelectorAll("#pv-legs li").length, 0);
  choose("Initial");
  choose("Cycle 2");
  assert.equal(root.querySelectorAll("#pv-legs li").length, 4);
  assert.equal(root.querySelectorAll(".pv-estimates tbody tr").length, 2);
  assert.match(root.querySelector("#pv-stats").textContent, /INR 650/);
  assert.doesNotMatch(root.querySelector(".pv-estimates").textContent, /Unavailable/);
  root.querySelector("#pv-legs input").click();
  assert.equal(root.querySelector("#pv-select-all").indeterminate, true);
  root.querySelector("#pv-select-all").click();
  assert.equal(excluded.size, 0);
  root.querySelector("#pv-select-all").click();
  assert.equal(excluded.size, 4);
  choose("All cycles");
  assert.equal(root.querySelectorAll("#pv-legs li").length, 6);
  assert.equal([...root.querySelectorAll("#pv-legs input")].filter(input => input.checked).length, 2);
});

test("lists closed legs with status, exit and reasons while payoff uses open legs only", t => {
  setupTable(t, `<section id="root"><input id="pv-select-all" type="checkbox"><ul id="pv-legs"></ul>
    <div id="pv-stats"></div><table id="pv-greeks"></table><table id="pv-closed-greeks"></table><table id="pv-pnl"></table>
    <div id="pv-payoff"></div><div id="pv-underlying"></div><div id="pv-equity"></div></section>`);
  const positions = {
    open: leg("CE", 100, 65, 5, { iv: 18, mark: 6, pnl: 65, entry_reason: "Entry condition met" }),
    done: { ...leg("PE", 100, 65, 5, { pnl: 25, exit_reason: "Remaining legs closed after another exit", exit_trigger: "open",
      entry_snapshot: { spot: 100, underlying: { ema9: 99, ema21: 98, rsi14: 61 }, option: { delta: -0.4, iv: 17 } },
      exit_snapshot: { spot: 103, underlying: {}, option: { delta: -0.2 } } }), status: "closed", exit_price: 4, exit_at: "2026-12-28T09:30:00+05:30" },
  };
  renderPositionView({
    root: document.getElementById("root"),
    rows: [{ event: { as_of: "2026-12-28T09:35:00+05:30", data: { close: 100, execution: { positions, pnl: 85, realized: 25, spot: 100 } } } }],
    series: [], index: 0, scenario: { rate: 0.07, ivShift: 0, daysAhead: 0 }, onToggle() {},
  });
  assert.equal(document.querySelectorAll("#pv-legs li").length, 2);
  assert.ok(document.querySelector('#pv-legs [title="Position Open"]'));
  assert.ok(document.querySelector('#pv-legs [title="Position Closed"]'));
  const headers = Array.from(window.jQuery("#pv-pnl").bootstrapTable("getOptions").columns.flat(), item => item.title);
  assert.equal(headers.length, 28);
  assert.equal(headers[6], "Exit cause");
  assert.match(document.querySelector("#pv-pnl").textContent, /Remaining legs closed after another exit: \+1x/);
  assert.match(document.querySelector("#pv-pnl").textContent, /Spot 100\.00 \| EMA9 99\.00 \| EMA21 98\.00 \| RSI 61\.0/);
  assert.match(document.querySelector("#pv-pnl").textContent, /Total/);
  assert.match(document.querySelector("#pv-pnl").textContent, /29DEC2026 100 PE/);
  assert.match(document.querySelector("#pv-pnl").textContent, /12-28 09:30/);
  assert.ok(document.querySelector('#pv-legs [title*="Exit: Remaining legs closed after another exit | Triggered by: open"]'));
  assert.match(document.querySelector("#pv-stats").textContent, /Realised PNL/);
  assert.equal(document.querySelectorAll("#pv-greeks tbody tr").length, 2);
});

test("closed Greeks pair recorded snapshots without changing open exposure and refresh with selection", t => {
  setupTable(t, `<section id="root"><input id="pv-select-all" type="checkbox"><ul id="pv-legs"></ul>
    <div id="pv-stats"></div><table id="pv-greeks"></table><table id="pv-closed-greeks"></table><table id="pv-pnl"></table>
    <div id="pv-payoff"></div><div id="pv-underlying"></div><div id="pv-equity"></div></section>`);
  const positions = {
    open: leg("CE", 105, 65, 5, { delta: 0.5, gamma: 0.01, theta: -1, vega: 2 }),
    "<b>closed</b>": leg("PE", 100, -65, 5, {
      status: "closed", delta: -0.9,
      entry_at: "2026-12-28T09:20:00+05:30", exit_at: "2026-12-28T09:30:00+05:30",
      entry_snapshot: { option: { delta: -0.5, gamma: 0.0012, theta: -12.33, vega: 12.17, iv: 10.6 } },
      exit_snapshot: { option: { delta: -0.4, gamma: 0, theta: -11.68, vega: 11.52, iv: 10.5 } },
    }),
    missing: leg("CE", 110, 65, 5, { status: "closed", delta: 0.8 }),
  };
  const view = {
    root: document.getElementById("root"),
    rows: [{ event: { as_of: "2026-12-28T09:35:00+05:30", data: { execution: { positions, spot: 100 } } } }],
    series: [], index: 0, scenario: { rate: 0.07, ivShift: 0, daysAhead: 0 },
  };
  renderPositionView(view);
  const target = document.getElementById("pv-closed-greeks");
  const cells = () => [...target.querySelectorAll("tbody tr")].map(row => [...row.cells].map(cell => cell.textContent));
  assert.equal(cells().length, 2);
  assert.deepEqual(cells()[0], ["<b>closed</b>", "-1x 29DEC2026 100 PE",
    "2026-12-28T09:20:00+05:30", "2026-12-28T09:30:00+05:30",
    "-0.500", "-0.400", "0.0012", "0.0000", "-12.33", "-11.68", "12.17", "11.52", "10.6", "10.5"]);
  assert.deepEqual(cells()[1].slice(2), Array(12).fill("-"));
  assert.equal(target.querySelector("b"), null);
  assert.equal(document.querySelector("#pv-greeks tbody tr:last-child").cells[5].textContent, "32.50");
  renderPositionView({ ...view, excluded: new Set(["open", "missing"]) });
  assert.equal(cells().length, 1);
  assert.equal(document.querySelectorAll("#pv-greeks tbody tr").length, 1);
  renderPositionView({ ...view, excluded: new Set(["<b>closed</b>", "missing"]) });
  assert.deepEqual(cells(), [["No selected closed positions at this bar."]]);
  renderPositionView({ ...view, index: 1, rows: [...view.rows,
    { event: { as_of: "2026-12-28T09:36:00+05:30", data: { execution: { positions: {}, spot: 100 } } } }] });
  assert.deepEqual(cells(), [["No selected closed positions at this bar."]]);
});

test("P&L pairs signal Greeks by metric and keeps current exposure and missing values distinct", t => {
  setupTable(t, '<table id="pnl"></table>');
  const target = document.getElementById("pnl");
  renderPnl(target, [
    leg("PE", 100, -65, 5, {
      delta: -0.2, gamma: 0.01, theta: -1, vega: 2, pnl: 25,
      entry_snapshot: { option: { delta: -0.5, gamma: 0.0012, theta: -12.33, vega: 12.17, iv: 10.6 } },
      exit_snapshot: { option: { delta: -0.4, gamma: 0, theta: -11.68, vega: 11.52, iv: 10.5 } },
      status: "closed", exit_price: 4,
    }),
    leg("CE", 105, 65, 5, { delta: 0.5, gamma: 0.01, theta: -1, vega: 2, pnl: 10 }),
  ]);
  const headers = Array.from(window.jQuery(target).bootstrapTable("getOptions").columns.flat(), item => item.title);
  assert.deepEqual(headers.slice(7, 17), [
    "Entry Delta", "Exit Delta", "Entry Gamma", "Exit Gamma", "Entry Theta", "Exit Theta",
    "Entry Vega", "Exit Vega", "Entry IV", "Exit IV",
  ]);
  const rows = [...target.querySelectorAll("tbody tr, tfoot tr")].map(row =>
    Object.fromEntries([...row.cells].map((cell, index) => [headers[index], cell.textContent])));
  assert.deepEqual(headers.slice(7, 17).map(header => rows[0][header]),
    ["-0.500", "-0.400", "0.0012", "0.0000", "-12.33", "-11.68", "12.17", "11.52", "10.6", "10.5"]);
  assert.equal(rows[0]["Exit cause"], "Not recorded");
  assert.equal(rows[1]["Exit cause"], "-");
  assert.equal(rows[0]["Current Delta"], "-");
  assert.equal(rows[1]["Entry Delta"], "-");
  assert.equal(rows[1]["Exit Gamma"], "-");
  assert.equal(rows[1]["Current Delta"], "32.50");
  assert.equal(rows[2]["Current Delta"], "32.50");
  assert.equal(rows[2]["Entry Delta"], "");
  assert.equal(rows[2]["P&L"], "35");
});

test("probability of profit is about half for a long call struck at the forward", () => {
  const call = leg("CE", 100, 65, 0, { iv: 20 });
  const chance = probabilityOfProfit([call], 100, "2026-12-22T09:20:00+05:30", 0);
  assert.ok(chance > 40 && chance < 50);
  assert.equal(probabilityOfProfit([{ ...call, iv: null }], 100, "2026-12-22T09:20:00+05:30"), null);
  assert.equal(probabilityOfProfit([call], undefined, "2026-12-22T09:20:00+05:30"), null);
  assert.equal(probabilityOfProfit([call], 100, "not-recorded"), null);
});

test("P&L Bootstrap table sorts numbers, filters legs, and preserves selected columns on refresh", async t => {
  setupTable(t, '<table id="pnl"></table>');
  const target = document.getElementById("pnl");
  const legs = [leg("CE", 100, 65, 10, { id: "leg-1", pnl: 10, entry_at: "2026-12-21T09:20:00+05:30" }),
    leg("PE", 100, 65, 2, { id: "leg-2", pnl: 2, entry_at: "2026-12-21T09:21:00+05:30" }),
    leg("CE", 110, 65, 100, { id: "leg-3", pnl: 100, entry_at: "2026-12-22T09:20:00+05:30" })];
  renderPnl(target, legs);
  const table = window.jQuery(target);
  assert.equal(table.bootstrapTable("getOptions").showColumns, true);
  document.querySelector('#pnl [aria-label="Sort by Entry Price"]').click();
  assert.deepEqual(Array.from(table.bootstrapTable("getData"), row => row.entry_price), [2, 10, 100]);
  document.querySelector('#pnl [aria-label="Filter Trading date"]').click();
  await new Promise(resolve => setTimeout(resolve, 30));
  const dates = document.querySelector('[role="dialog"][aria-label="Filter Trading date"]');
  [...dates.querySelectorAll("button")].find(button => button.textContent === "Select none").click();
  [...dates.querySelectorAll("label")].find(label => label.textContent === "2026-12-21").querySelector("input").click();
  [...dates.querySelectorAll("button")].find(button => button.textContent === "Apply").click();
  assert.deepEqual(Array.from(table.bootstrapTable("getData"), row => row.id), ["leg-2", "leg-1"]);
  table.bootstrapTable("hideColumn", "entry_indicators");
  assert.equal(document.querySelector('#pnl th[data-field="entry_indicators"]'), null);
  document.querySelector('#pnl [aria-label="Filter Leg"]').click();
  await new Promise(resolve => setTimeout(resolve, 30));
  const popup = document.querySelector('[role="dialog"][aria-label="Filter Leg"]');
  const control = text => [...popup.querySelectorAll("button")].find(button => button.textContent === text);
  control("Select none").click();
  [...popup.querySelectorAll("label")].find(label => label.textContent === "leg-2").querySelector("input").click();
  control("Apply").click();
  assert.deepEqual(Array.from(table.bootstrapTable("getData"), row => row.id), ["leg-2"]);
  assert.match(target.querySelector("tfoot").textContent, /Total/);
  assert.equal([...target.querySelector("tfoot tr").cells].at(-1).textContent, "2");
  renderPnl(target, legs.map(item => ({ ...item, pnl: item.pnl + 1 })));
  assert.deepEqual(Array.from(table.bootstrapTable("getData"), row => row.id), ["leg-2"]);
  assert.equal(table.bootstrapTable("getData")[0].pnl, 3);
  assert.equal(document.querySelector('#pnl th[data-field="entry_indicators"]'), null);
  assert.equal(table.bootstrapTable("getOptions").sortName, "entry_price");
  table.bootstrapTable("showColumn", "entry_indicators");
  assert.ok(document.querySelector('#pnl th[data-field="entry_indicators"]'));
  assert.ok(document.querySelector('#pnl [aria-label="Filter Entry Indicators"]'));
});

test("P&L explains linked closures and renewal cycles with expandable recorded causes", t => {
  setupTable(t, '<table id="pnl"></table>');
  const context = {
    kind: "linked_exit", link_id: "leg-1:leg-2", leader: "leg-1", follower: "leg-2", mode: "either_renew",
    cycle: 0, trigger_leg: "leg-1", trigger_order_id: "2:leg-1:close",
    trigger_at: "2026-12-28T09:25:00+05:30", trigger_reason: "delta >= 0.7 <script>bad</script>",
    previous_leg_ids: ["leg-1", "leg-2"],
  };
  const target = document.getElementById("pnl");
  renderPnl(target, [
    leg("PE", 100, 65, 5, { id: "leg-2", status: "closed", exit_price: 6,
      entry_link: { ...context, kind: "initial_entry", trigger_leg: null },
      exit_link: context, exit_reason: "Closed with its linked leg" }),
    leg("CE", 105, 65, 5, { id: "leg-1~pair~1", entry_reason: "Entry condition met",
      entry_link: { ...context, kind: "linked_renewal", cycle: 1 } }),
    leg("CE", 110, 65, 5, { entry_reason: "Entry condition met" }),
  ]);
  const headers = Array.from(window.jQuery(target).bootstrapTable("getOptions").columns.flat(), item => item.title);
  const rows = [...target.querySelectorAll("tbody tr")].map(row =>
    Object.fromEntries([...row.cells].map((cell, index) => [headers[index], cell.textContent])));
  assert.match(rows[0]["Exit cause"], /Linked closure triggered by leg-1/);
  assert.equal(rows[0]["Link cycle"], "Initial");
  assert.equal(rows[1]["Leg"], "leg-1~pair~1");
  assert.match(rows[1]["Entry cause"], /Linked renewal triggered by leg-1/);
  assert.equal(rows[1]["Link cycle"], "Cycle 1");
  assert.match(rows[2]["Entry cause"], /Linked origin not recorded/);
  assert.equal(rows[2]["Link cycle"], "Not recorded");
  const details = target.querySelector("tbody tr:nth-child(2) details");
  assert.ok(details);
  assert.match(details.textContent, /2:leg-1:close/);
  assert.match(details.textContent, /2026-12-28T09:25/);
  assert.match(details.textContent, /Previous legs: leg-1, leg-2/);
  assert.equal(target.querySelector("script"), null);
  details.querySelector("summary").click();
  assert.equal(details.open, true);
  assert.ok([...target.querySelectorAll("tbody tr")].every(row => row.cells.length === headers.length));
});
