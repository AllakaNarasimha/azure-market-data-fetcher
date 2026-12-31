import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";
import { blackScholes, expiryPayoff, netGreeks, payoffShape, probabilityOfProfit, renderPnl, renderPositionView, t0Payoff }
  from "../position-view.js";

const leg = (type, strike, quantity, entry, extra = {}) => ({
  id: `${type}${strike}`, status: "open", option_type: type, strike, quantity, entry_price: entry,
  expiry: "2026-12-29", lot_size: 65, ...extra,
});
const condor = [leg("PE", 90, 65, 1), leg("PE", 95, -65, 3), leg("CE", 105, -65, 3), leg("CE", 110, 65, 1)];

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
  const dom = new JSDOM(`<section id="root"><input id="pv-select-all" type="checkbox"><ul id="pv-legs"></ul>
    <div id="pv-stats"></div><table id="pv-greeks"></table><table id="pv-pnl"></table>
    <div id="pv-payoff"></div><div id="pv-underlying"></div><div id="pv-equity"></div></section>`);
  globalThis.document = dom.window.document;
  t.after(() => { delete globalThis.document; dom.window.close(); });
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

test("lists closed legs with status, exit and reasons while payoff uses open legs only", t => {
  const dom = new JSDOM(`<section id="root"><input id="pv-select-all" type="checkbox"><ul id="pv-legs"></ul>
    <div id="pv-stats"></div><table id="pv-greeks"></table><table id="pv-pnl"></table>
    <div id="pv-payoff"></div><div id="pv-underlying"></div><div id="pv-equity"></div></section>`);
  globalThis.document = dom.window.document;
  t.after(() => { delete globalThis.document; dom.window.close(); });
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
  const headers = [...document.querySelectorAll("#pv-pnl thead th")].map(cell => cell.textContent);
  assert.equal(headers.length, 24);
  assert.equal(headers[6], "Exit Reason");
  assert.match(document.querySelector("#pv-pnl").textContent, /Remaining legs closed after another exit: \+1x/);
  assert.match(document.querySelector("#pv-pnl").textContent, /Spot 100\.00 \| EMA9 99\.00 \| EMA21 98\.00 \| RSI 61\.0/);
  assert.match(document.querySelector("#pv-pnl").textContent, /Total/);
  assert.match(document.querySelector("#pv-pnl").textContent, /29DEC2026 100 PE/);
  assert.match(document.querySelector("#pv-pnl").textContent, /12-28 09:30/);
  assert.ok(document.querySelector('#pv-legs [title*="Exit: Remaining legs closed after another exit | Triggered by: open"]'));
  assert.match(document.querySelector("#pv-stats").textContent, /Realised PNL/);
  assert.equal(document.querySelectorAll("#pv-greeks tbody tr").length, 2);
});

test("P&L pairs signal Greeks by metric and keeps current exposure and missing values distinct", t => {
  const dom = new JSDOM('<table id="pnl"></table>');
  globalThis.document = dom.window.document;
  t.after(() => { delete globalThis.document; dom.window.close(); });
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
  const headers = [...target.querySelectorAll("th")].map(cell => cell.textContent);
  assert.deepEqual(headers.slice(7, 17), [
    "Entry Delta", "Exit Delta", "Entry Gamma", "Exit Gamma", "Entry Theta", "Exit Theta",
    "Entry Vega", "Exit Vega", "Entry IV", "Exit IV",
  ]);
  const rows = [...target.querySelectorAll("tbody tr")].map(row =>
    Object.fromEntries([...row.cells].map((cell, index) => [headers[index], cell.textContent])));
  assert.deepEqual(headers.slice(7, 17).map(header => rows[0][header]),
    ["-0.500", "-0.400", "0.0012", "0.0000", "-12.33", "-11.68", "12.17", "11.52", "10.6", "10.5"]);
  assert.equal(rows[0]["Exit Reason"], "Not recorded");
  assert.equal(rows[1]["Exit Reason"], "-");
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
});
