import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const delay = () => new Promise(resolve => setTimeout(resolve, 30));

test("downloader tables filter and sort independently while preserving actions across refreshes", async () => {
  const dom = new JSDOM(`<!doctype html><body>
    <div id="availability-filters">
      <input class="bootstrap-table-filter-control-availabilityDay">
      <input class="bootstrap-table-filter-control-availabilityExpiry">
      <input class="bootstrap-table-filter-control-availabilityStatus">
    </div><table id="availability-table"></table>
    <div id="jobs-filters">
      <input class="bootstrap-table-filter-control-queueId">
      <input class="bootstrap-table-filter-control-queueSymbol">
      <input class="bootstrap-table-filter-control-queueState">
    </div><table id="jobs-table"></table>
    <div id="broker-calls-filters"><input class="bootstrap-table-filter-control-callDay"></div>
    <table id="broker-calls-table"></table>
    <div id="expiry-filters">
      <input class="bootstrap-table-filter-control-jobId">
      <input class="bootstrap-table-filter-control-symbol">
      <input class="bootstrap-table-filter-control-expiry">
      <select class="bootstrap-table-filter-control-status">
        <option value="">All statuses</option><option value="processed">Processed</option>
      </select>
    </div><table id="expiry-plan-table"></table>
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
    const { createDownloadTables } = await import("../download-tables.js");
    const { updateExpiryPlan } = await import("../expiry-plan.js");
    const calls = [];
    const tables = createDownloadTables((id, action) => calls.push([id, action]));
    const jobs = [
      { queueId: 10, queueSymbol: "NIFTY", queueState: "running", progress: "1", actions: ["pause", "terminate"] },
      { queueId: 2, queueSymbol: "<img src=x onerror=alert(1)>", queueState: "paused", progress: "-", actions: ["resume", "terminate"] },
    ];
    tables.jobs(jobs);
    tables.availability([
      { availabilityDay: "2025-01-02", availabilityExpiry: "2025-02-01", availabilityStatus: "complete", downloaded: 10, expected: 20 },
      { availabilityDay: "2025-01-01", availabilityExpiry: "2025-03-01", availabilityStatus: "unknown", downloaded: 2, expected: 20 },
    ]);
    tables.brokerCalls([{ callDay: "2025-01-02", calls: 10 }, { callDay: "Unknown date", calls: 2 }]);
    updateExpiryPlan([{ jobId: 10, symbol: "NIFTY", expiry: "2025-02-01", status: "processed", processed: 1, total: 2 }]);
    await delay();

    const jobHeader = document.querySelector('#jobs-table [aria-label="Sort by ID"]');
    jobHeader.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    assert.equal(document.querySelector("#jobs-table tbody tr td").textContent, "2");
    assert.equal(document.querySelector("#jobs-table tbody img"), null);
    assert.match(document.querySelector("#jobs-table tbody").textContent, /<img src=x onerror=alert\(1\)>/);
    document.querySelector('#availability-table [aria-label="Sort by Options downloaded"]').click();
    assert.equal(document.querySelector("#availability-table tbody tr td").textContent, "2025-01-01");

    const state = document.querySelector("#jobs-filters .bootstrap-table-filter-control-queueState");
    state.value = "running";
    state.dispatchEvent(new window.Event("input", { bubbles: true }));
    const date = document.querySelector("#availability-filters .bootstrap-table-filter-control-availabilityDay");
    date.value = "2025-01-02";
    date.dispatchEvent(new window.Event("input", { bubbles: true }));
    const callDate = document.querySelector("#broker-calls-filters .bootstrap-table-filter-control-callDay");
    callDate.value = "Unknown";
    callDate.dispatchEvent(new window.Event("input", { bubbles: true }));
    const expiryStatus = document.querySelector("#expiry-filters .bootstrap-table-filter-control-status");
    expiryStatus.value = "processed";
    expiryStatus.dispatchEvent(new window.Event("change", { bubbles: true }));
    await delay();
    assert.match(document.querySelector("#jobs-table tbody").textContent, /NIFTY/);
    assert.doesNotMatch(document.querySelector("#jobs-table tbody").textContent, /paused/);
    assert.doesNotMatch(document.querySelector("#availability-table tbody").textContent, /2025-01-01/);
    assert.match(document.querySelector("#broker-calls-table tbody").textContent, /Unknown date/);
    assert.doesNotMatch(document.querySelector("#broker-calls-table tbody").textContent, /2025-01-02/);

    const pause = document.querySelector('#jobs-table button[aria-label="Pause NIFTY job 10"]');
    pause.focus();
    assert.equal(document.activeElement, pause);
    tables.jobs([{ ...jobs[0], progress: "2" }, jobs[1]]);
    assert.equal(document.activeElement.getAttribute("aria-label"), "Pause NIFTY job 10");
    await delay();
    assert.equal(state.value, "running");
    assert.equal(document.activeElement.getAttribute("aria-label"), "Pause NIFTY job 10");
    assert.equal(document.querySelector('#jobs-table th[data-field="queueId"]').getAttribute("aria-sort"), "ascending");
    assert.match(document.querySelector("#jobs-table tbody").textContent, /2/);
    document.activeElement.click();
    assert.deepEqual(calls, [[10, "pause"]]);

    tables.availability([{ availabilityDay: "2025-01-02", availabilityExpiry: "2025-02-01", availabilityStatus: "running" }]);
    tables.brokerCalls([{ callDay: "Unknown date", calls: 5 }]);
    await delay();
    assert.equal(date.value, "2025-01-02");
    assert.equal(callDate.value, "Unknown");
    assert.equal(expiryStatus.value, "processed");
    assert.match(document.querySelector("#availability-table tbody").textContent, /running/);
    assert.match(document.querySelector("#broker-calls-table tbody").textContent, /5/);
  } finally {
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});
