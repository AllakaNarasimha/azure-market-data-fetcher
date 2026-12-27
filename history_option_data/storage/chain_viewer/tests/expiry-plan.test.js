import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const delay = () => new Promise(resolve => setTimeout(resolve, 30));

test("expiry plan filters and sorts safely and keeps its state when progress changes", async () => {
  const dom = new JSDOM(`<!doctype html><body>
    <div id="expiry-filters">
      <input class="bootstrap-table-filter-control-jobId">
      <input class="bootstrap-table-filter-control-symbol">
      <input class="bootstrap-table-filter-control-expiry">
      <select class="bootstrap-table-filter-control-status">
        <option value="">All statuses</option><option value="processed">Processed</option>
      </select>
    </div>
    <div id="job-expiries"><table id="expiry-plan-table"></table></div>
  </body>`, { runScripts: "outside-only", pretendToBeVisual: true, url: "http://localhost" });
  const { window } = dom;
  for (const asset of [
    "../node_modules/jquery/dist/jquery.min.js",
    "../node_modules/bootstrap-table/dist/bootstrap-table.min.js",
    "../node_modules/bootstrap-table/dist/extensions/filter-control/bootstrap-table-filter-control.min.js",
  ]) {
    window.eval(readFileSync(new URL(asset, import.meta.url), "utf8"));
  }
  globalThis.window = window;
  globalThis.document = window.document;
  try {
    const { updateExpiryPlan } = await import("../expiry-plan.js");
    const rows = [
      { jobId: 10, symbol: "NIFTY", tradingDates: "2025-01-01", expiry: "2025-02-01",
        status: "running", processed: 1, total: 10, failed: 0 },
      { jobId: 2, symbol: "BANKNIFTY", tradingDates: "2025-01-01", expiry: "2025-03-01",
        status: "processed", processed: 10, total: 10, failed: 0 },
      { jobId: 2, symbol: "BANKNIFTY", tradingDates: "2025-01-01", expiry: "2025-04-01",
        status: "not processed", processed: 0, total: 10, failed: 0 },
    ];
    updateExpiryPlan(rows);
    await delay();
    const text = () => document.querySelector("#expiry-plan-table tbody").textContent;
    const header = document.querySelector('[aria-label="Sort by Job ID"]');
    header.click();
    assert.equal(document.querySelector("#expiry-plan-table tbody tr td").textContent, "2");
    header.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    assert.equal(document.querySelector("#expiry-plan-table tbody tr td").textContent, "10");

    const status = document.querySelector(".bootstrap-table-filter-control-status");
    status.value = "processed";
    status.dispatchEvent(new window.Event("change", { bubbles: true }));
    await delay();
    assert.match(text(), /BANKNIFTY/);
    assert.doesNotMatch(text(), /running/);
    assert.doesNotMatch(text(), /not processed/);

    const symbol = document.querySelector(".bootstrap-table-filter-control-symbol");
    symbol.value = "NO_MATCH";
    symbol.dispatchEvent(new window.Event("input", { bubbles: true }));
    await delay();
    assert.match(text(), /No matching records found/);
    symbol.value = "BANK";
    symbol.focus();
    symbol.dispatchEvent(new window.Event("input", { bubbles: true }));
    await delay();
    updateExpiryPlan([{ ...rows[0] }, { ...rows[1], processed: 11 }, rows[2]]);
    await delay();
    assert.equal(status.value, "processed");
    assert.equal(symbol.value, "BANK");
    assert.equal(document.activeElement, symbol);
    assert.match(text(), /11 \/ 10/);
    assert.doesNotMatch(text(), /running/);
    assert.doesNotMatch(text(), /not processed/);
    assert.equal(document.querySelector('th[data-field="jobId"]').getAttribute("aria-sort"), "descending");

    status.value = "";
    status.dispatchEvent(new window.Event("change", { bubbles: true }));
    symbol.value = "";
    symbol.dispatchEvent(new window.Event("input", { bubbles: true }));
    await delay();
    updateExpiryPlan([{ ...rows[0], symbol: "<img src=x onerror=alert(1)>", total: "<b>bad</b>" }]);
    await delay();
    assert.match(text(), /<img src=x onerror=alert\(1\)>/);
    assert.equal(document.querySelector("#expiry-plan-table tbody img"), null);
    assert.equal(document.querySelector("#expiry-plan-table tbody b"), null);
  } finally {
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});
