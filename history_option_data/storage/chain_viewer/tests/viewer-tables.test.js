import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const moduleUrl = source => `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`;
const sharedUrl = new URL("../shared.js", import.meta.url).href;
const dataTableUrl = new URL("../data-table.js", import.meta.url).href;
const sharedMock = moduleUrl(`
  export { $, escapeHtml, fill, fillExpiries, fillSymbols, table } from "${sharedUrl}";
  export const api = (...args) => globalThis.viewerTableTest.api(...args);
  export const post = (...args) => globalThis.viewerTableTest.post(...args);
`);

function setup() {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { runScripts: "outside-only", pretendToBeVisual: true, url: "http://localhost" });
  for (const asset of ["../node_modules/jquery/dist/jquery.min.js", "../node_modules/bootstrap-table/dist/bootstrap-table.min.js"]) {
    dom.window.eval(readFileSync(new URL(asset, import.meta.url), "utf8"));
  }
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  globalThis.Node = dom.window.Node;
  globalThis.Option = dom.window.Option;
  return dom;
}

function cleanup(dom) {
  dom.window.close();
  delete globalThis.window;
  delete globalThis.document;
  delete globalThis.Node;
  delete globalThis.Option;
  delete globalThis.viewerTableTest;
}

test("option chain keeps its page and cell styling when the minute changes", async () => {
  const dom = setup();
  const columns = [{ key: "ce_ltp", side: "call", format: "price", label: "Call" },
    { key: "ce_oi", side: "call", format: "int", label: "Call OI" },
    { key: "strike", side: "strike", format: "int", label: "Strike" }];
  const chain = { columns, rows: Array.from({ length: 125 }, (_, index) => ({
    ce_ltp: index, strike: 10000 + index, call_itm: index === 110,
    ce_oi: 500, ce_oi_bar: 42, ce_stale: index === 110, is_atm: index === 110,
  })), symbol: "NIFTY", expiry: "2020-01-30", at: "2020-01-02T09:15",
  spot: 10000, atm_strike: 10110, summary: { call_oi: 0, put_oi: 0, pcr: null } };
  globalThis.viewerTableTest = {
    api: async path => path === "symbols" ? ["NIFTY"] :
      path === "selector" ? { state: "complete", days: { "2020-01-02": ["2020-01-30"] } } :
      path === "minutes" ? ["09:15", "09:16"] : chain,
    post: async () => ({}),
  };
  try {
    let source = readFileSync(new URL("../chain.js", import.meta.url), "utf8");
    source = source.replace('"/static/shared.js"', `"${sharedMock}"`)
      .replace('"/static/data-table.js"', `"${dataTableUrl}"`)
      .replace('"/static/strategy.js"', `"${moduleUrl("export const setStrategySymbols = () => {}; export const strategyDefaults = () => {};")}"`);
    const { loadSymbols } = await import(`${moduleUrl(source)}#paginated-chain`);
    await loadSymbols();
    assert.ok(document.querySelector('#chain .table-scroll[role="region"][aria-label="Option chain"] .fixed-table-container[tabindex="0"]'));
    let table = window.jQuery("#chain table");
    assert.equal(document.querySelectorAll("#chain tbody tr").length, 100);
    table.bootstrapTable("selectPage", 2);
    assert.equal(document.querySelectorAll("#chain tbody tr").length, 25);
    assert.ok(document.querySelector("#chain tr.atm td.strike"));
    assert.ok(document.querySelector('#chain td.itm[title="no candle this minute; last known price"]'));
    assert.equal(document.querySelector("#chain tr.atm td.oi.call").style.getPropertyValue("--w"), "42%");

    document.getElementById("time").value = "09:16";
    await document.getElementById("time").onchange();
    table = window.jQuery("#chain table");
    assert.equal(table.bootstrapTable("getOptions").pageNumber, 2);
    assert.ok(document.querySelector("#chain tr.atm td.strike"));
    chain.rows.splice(30);
    await document.getElementById("time").onchange();
    table = window.jQuery("#chain .fixed-table-body > table");
    assert.equal(table.bootstrapTable("getOptions").pageNumber, 1);
    assert.equal(table.find("tbody tr").length, 30);
  } finally {
    cleanup(dom);
  }
});

test("strategy results paginate both tables and retain escaped text", async () => {
  const dom = setup();
  globalThis.viewerTableTest = {
    api: async () => ({ strategy_conditions: true }),
    post: async () => ({
      rows: Array.from({ length: 125 }, (_, index) => ({ datetime: `2020-01-02T09:${String(index).padStart(2, "0")}`, pnl: index })),
      entries: Array.from({ length: 105 }, (_, index) => ({ status: index === 104 ? "<img src=x>" : "entered",
        strike: 100, signal: null, entry: null, missing_minutes: 0 })),
    }),
  };
  try {
    let source = readFileSync(new URL("../strategy.js", import.meta.url), "utf8");
    source = source.replace('"/static/shared.js"', `"${sharedMock}"`)
      .replace('"/static/data-table.js"', `"${dataTableUrl}"`);
    await import(`${moduleUrl(source)}#paginated-strategy`);
    await document.getElementById("strategy-form").onsubmit({ preventDefault() {} });
    const tables = [...document.querySelectorAll("#strategy-results .fixed-table-body > table")]
      .map(element => window.jQuery(element));
    assert.equal(tables.length, 2);
    assert.ok(document.querySelector('#strategy-results .table-scroll[aria-label="Strategy P&L"] .fixed-table-container[tabindex="0"]'));
    assert.ok(document.querySelector('#strategy-results .table-scroll[aria-label="Strategy entries"] .fixed-table-container[tabindex="0"]'));
    for (const table of tables) {
      assert.equal(table.bootstrapTable("getOptions").pagination, true);
      assert.equal(table.find("tbody tr").length, 100);
      table.bootstrapTable("selectPage", 2);
    }
    assert.equal(tables[0].find("tbody tr").length, 25);
    assert.equal(tables[1].find("tbody tr").length, 5);
    assert.equal(document.querySelector("#strategy-results tbody img"), null);
    assert.match(tables[1].find("tbody").text(), /<img src=x>/);
  } finally {
    cleanup(dom);
  }
});
