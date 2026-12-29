import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const delay = () => new Promise(resolve => setTimeout(resolve, 30));

test("expiry header filters support multiple exact statuses and preserve selection", async () => {
  const dom = new JSDOM(`<!doctype html><body><table id="expiry-plan-table"></table></body>`,
    { runScripts: "outside-only", pretendToBeVisual: true, url: "http://localhost" });
  for (const asset of ["../node_modules/jquery/dist/jquery.min.js", "../node_modules/bootstrap-table/dist/bootstrap-table.min.js"]) {
    dom.window.eval(readFileSync(new URL(asset, import.meta.url), "utf8"));
  }
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  try {
    const { updateExpiryPlan } = await import("../expiry-plan.js");
    const rows = [
      { jobId: 10, symbol: "NIFTY", status: "running", processed: 1, total: 10 },
      { jobId: 2, symbol: "BANKNIFTY", status: "processed", processed: 10, total: 10 },
      { jobId: 3, symbol: "<img src=x onerror=alert(1)>", status: "not processed", processed: 0, total: 10 },
    ];
    updateExpiryPlan(rows);
    const header = document.querySelector('[aria-label="Sort by Job ID"]');
    header.click();
    assert.equal(document.querySelector("#expiry-plan-table tbody tr td").textContent, "2");
    document.querySelector('[aria-label="Filter Processing status"]').click();
    await delay();
    const popup = document.querySelector('[role="dialog"]');
    [...popup.querySelectorAll("button")].find(item => item.textContent === "Select none").click();
    for (const value of ["processed", "not processed"]) {
      [...popup.querySelectorAll("label")].find(item => item.textContent === value).querySelector("input").click();
    }
    [...popup.querySelectorAll("button")].find(item => item.textContent === "Apply").click();
    await delay();
    const text = () => document.querySelector("#expiry-plan-table tbody").textContent;
    assert.match(text(), /BANKNIFTY/);
    assert.match(text(), /not processed/);
    assert.doesNotMatch(text(), /running/);
    updateExpiryPlan([rows[0], { ...rows[1], processed: 11 }, rows[2]]);
    assert.match(text(), /11 \/ 10/);
    assert.doesNotMatch(text(), /running/);
    assert.equal(document.querySelector("#expiry-plan-table tbody img"), null);
    assert.match(text(), /<img src=x onerror=alert\(1\)>/);
  } finally {
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});
