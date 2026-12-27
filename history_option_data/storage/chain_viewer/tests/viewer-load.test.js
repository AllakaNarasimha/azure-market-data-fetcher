import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

for (const selector of ['script[type="module"]', 'script[src="/vendor/jquery.min.js"]']) {
  test(`viewer reports an actionable error when ${selector} fails`, () => {
    const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
    const dom = new JSDOM(html, { runScripts: "dangerously", url: "http://localhost" });
    try {
      const notice = dom.window.document.getElementById("viewer-load-error");
      assert.equal(notice.hidden, true);
      dom.window.document.querySelector(selector).dispatchEvent(new dom.window.Event("error"));
      assert.equal(notice.hidden, false);
      assert.match(notice.textContent, /restart/i);
      assert.match(notice.textContent, /npm ci/i);
    } finally {
      dom.window.close();
    }
  });
}
