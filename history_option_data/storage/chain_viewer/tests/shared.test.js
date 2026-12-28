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
