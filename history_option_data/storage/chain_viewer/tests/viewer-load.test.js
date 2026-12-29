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

test("download configuration menu appears only on the Downloader tab", async () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  const interval = globalThis.setInterval;
  globalThis.document = dom.window.document;
  globalThis.setInterval = () => 0;
  const mocks = {
    "/static/shared.js": "export const $ = id => document.getElementById(id); export const api = async () => {}; export const post = async (...args) => { globalThis.settingsPost = args; };",
    "/static/chain.js": "export const fail = () => {}; export const loadSymbols = async () => {};",
    "/static/downloader.js": "export const applyDownloadSettings = (...args) => { globalThis.savedSettings = args; }; export const downloadError = () => {}; export const loadDownloadSymbols = async () => {}; export const loadHolidays = async () => {}; export const refreshJobs = async () => {};",
    "/static/strategy.js": "export const strategyDefaults = () => {};",
    "/static/download-settings.js": "export const initDownloadSettings = options => { globalThis.onSettingsSaved = options.onSaved; globalThis.resetSettings = options.reset; };",
  };
  try {
    let source = readFileSync(new URL("../main.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) {
      source = source.replace(`"${path}"`, `"data:text/javascript;base64,${Buffer.from(mock).toString("base64")}"`);
    }
    await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);
    globalThis.onSettingsSaved({ enable_non_expired_expiries: false }, { enable_non_expired_expiries: true });
    assert.deepEqual(globalThis.savedSettings, [
      { enable_non_expired_expiries: false }, { enable_non_expired_expiries: true },
    ]);
    await globalThis.resetSettings({ previous: {} });
    assert.deepEqual(globalThis.settingsPost, ["download-settings/reset", { previous: {} }]);
    const menu = document.getElementById("app-menu");
    const options = document.getElementById("app-menu-options");
    const toggle = document.getElementById("menu-toggle");
    assert.equal(menu.hidden, true);
    document.getElementById("tab-download").click();
    assert.equal(menu.hidden, false);
    options.hidden = false;
    toggle.setAttribute("aria-expanded", "true");
    document.getElementById("tab-strategy").click();
    assert.equal(menu.hidden, true);
    assert.equal(options.hidden, true);
    assert.equal(toggle.getAttribute("aria-expanded"), "false");
    document.getElementById("tab-download").click();
    assert.equal(menu.hidden, false);
    assert.equal(options.hidden, true);
    document.getElementById("tab-chain").click();
    assert.equal(menu.hidden, true);
  } finally {
    globalThis.setInterval = interval;
    delete globalThis.onSettingsSaved;
    delete globalThis.savedSettings;
    delete globalThis.resetSettings;
    delete globalThis.settingsPost;
    delete globalThis.document;
    dom.window.close();
  }
});
