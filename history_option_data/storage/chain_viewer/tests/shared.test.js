import assert from "node:assert/strict";
import test from "node:test";
import { JSDOM } from "jsdom";

test("escapeHtml neutralises markup so it renders as text, not live elements", async () => {
  const dom = new JSDOM("<!doctype html><body></body>", { url: "http://localhost" });
  globalThis.document = dom.window.document;
  try {
    const { escapeHtml } = await import("../shared.js");
    assert.equal(escapeHtml('<img src=x onerror=alert(1)>'), "&lt;img src=x onerror=alert(1)&gt;");
    assert.equal(escapeHtml("NIFTY"), "NIFTY");
    assert.equal(escapeHtml("A & B"), "A &amp; B");
  } finally {
    dom.window.close();
    delete globalThis.document;
  }
});

test("expiry selectors mark today and future dates as not expired", async t => {
  t.mock.timers.enable({ apis: ["Date"], now: new Date(2026, 11, 28, 12) });
  const dom = new JSDOM('<select id="expiry"></select><select id="strategy-expiry"></select>', { url: "http://localhost" });
  globalThis.document = dom.window.document;
  globalThis.Option = dom.window.Option;
  try {
    const { fillExpiries } = await import("../shared.js");
    for (const id of ["expiry", "strategy-expiry"]) {
      const select = document.getElementById(id);
      fillExpiries(select, ["2026-12-27", "2026-12-28", "2027-01-01"], "2026-12-28");
      assert.equal(select.value, "2026-12-28");
      assert.deepEqual([...select.options].map(option => option.classList.contains("non-expired")), [false, true, true]);
      assert.equal(select.options[1].getAttribute("aria-label"), "2026-12-28, not expired");

      t.mock.timers.setTime(new Date(2027, 0, 2, 12).getTime());
      fillExpiries(select, ["2026-12-28", "2027-01-01"], "2027-01-01");
      assert.equal(select.querySelectorAll(".non-expired").length, 0);
      t.mock.timers.setTime(new Date(2026, 11, 28, 12).getTime());
    }
  } finally {
    delete globalThis.Option;
    delete globalThis.document;
    dom.window.close();
  }
});
