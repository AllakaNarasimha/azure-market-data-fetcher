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
      .replace('"/static/data-table.js"', `"${dataTableUrl}"`);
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

test("builder and runner tabs separate strategy editing from research results", () => {
  const dom = setup();
  try {
    const panel = document.getElementById("panel-strategy");
    const builder = document.getElementById("panel-builder");
    assert.ok(builder.querySelector("#builder-form"));
    assert.equal(builder.querySelector("#research-form"), null);
    assert.equal(panel.querySelector("#builder-form"), null);
    assert.equal(panel.querySelector("#research-form"), null);
    assert.ok(panel.querySelector("#saved-backtest-form"));
    assert.ok(panel.querySelector("#research-run"));
    assert.equal(panel.querySelector("#strategy-form"), null);
    assert.equal(panel.querySelector("#strategy-leg-template"), null);
    assert.doesNotMatch(panel.textContent, /Legacy option mark-to-market simulator/);
  } finally {
    cleanup(dom);
  }
});
