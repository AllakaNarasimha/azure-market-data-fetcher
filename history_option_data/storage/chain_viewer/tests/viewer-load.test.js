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

test("tabs scope the download menu and shared research polling", async () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  const interval = globalThis.setInterval;
  globalThis.document = dom.window.document;
  globalThis.setInterval = () => 0;
  const mocks = {
    "/static/shared.js": "export const $ = id => document.getElementById(id); export const api = async () => {}; export const post = async (...args) => { globalThis.settingsPost = args; };",
    "/static/chain.js": "export const fail = () => {}; export const loadSymbols = async () => {};",
    "/static/downloader.js": "export const applyDownloadSettings = (...args) => { globalThis.savedSettings = args; }; export const downloadError = () => {}; export const loadDownloadSymbols = async () => {}; export const loadHolidays = async () => {}; export const refreshJobs = async () => {};",
    "/static/download-settings.js": "export const initDownloadSettings = options => { globalThis.onSettingsSaved = options.onSaved; globalThis.resetSettings = options.reset; };",
    "/static/research-runner.js": "export const initResearch = () => { globalThis.researchOpened = true; }; export const suspendResearch = () => { globalThis.researchStopped = true; }; export const showResearchRun = id => { globalThis.openedRun = id; };",
    "/static/strategy-builder.js": "export const initBuilder = onRun => { globalThis.builderOpened = true; globalThis.openRun = onRun; };",
    "/static/regime.js": "export const initRegime = () => { globalThis.regimeOpened = true; };",
  };
  try {
    let source = readFileSync(new URL("../main.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) {
      source = source.replaceAll(`"${path}"`, `"data:text/javascript;base64,${Buffer.from(mock).toString("base64")}"`);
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
    document.getElementById("tab-builder").click();
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(globalThis.builderOpened, true);
    assert.equal(globalThis.researchOpened, undefined);
    assert.equal(document.getElementById("panel-builder").hidden, false);
    assert.equal(document.getElementById("panel-strategy").hidden, true);
    document.getElementById("builder-name").value = "My draft";
    document.getElementById("tab-strategy").click();
    assert.equal(document.getElementById("panel-strategy").hidden, false);
    assert.equal(document.getElementById("tab-strategy").getAttribute("aria-selected"), "true");
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(globalThis.researchOpened, true);
    document.getElementById("tab-builder").click();
    assert.equal(globalThis.researchStopped, true);
    assert.equal(document.getElementById("builder-name").value, "My draft");
    globalThis.openRun("backtest-123");
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(globalThis.openedRun, "backtest-123");
    assert.equal(document.getElementById("panel-strategy").hidden, false);
    document.getElementById("tab-strategy").dispatchEvent(new dom.window.KeyboardEvent("keydown", {
      key: "ArrowLeft", bubbles: true,
    }));
    assert.equal(document.activeElement.id, "tab-builder");
    assert.equal(document.getElementById("tab-builder").getAttribute("aria-selected"), "true");
    assert.equal(document.getElementById("tab-strategy").tabIndex, -1);
    assert.equal(menu.hidden, true);
    assert.equal(options.hidden, true);
    assert.equal(toggle.getAttribute("aria-expanded"), "false");
    document.getElementById("tab-download").click();
    assert.equal(globalThis.researchStopped, true);
    assert.equal(menu.hidden, false);
    assert.equal(options.hidden, true);
    document.getElementById("tab-chain").click();
    assert.equal(menu.hidden, true);
    document.getElementById("tab-regime").click();
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(globalThis.regimeOpened, true);
    assert.equal(document.getElementById("panel-regime").hidden, false);
    assert.equal(document.getElementById("tab-regime").getAttribute("aria-selected"), "true");
  } finally {
    globalThis.setInterval = interval;
    delete globalThis.onSettingsSaved;
    delete globalThis.savedSettings;
    delete globalThis.resetSettings;
    delete globalThis.settingsPost;
    delete globalThis.researchOpened;
    delete globalThis.researchStopped;
    delete globalThis.builderOpened;
    delete globalThis.openRun;
    delete globalThis.openedRun;
    delete globalThis.regimeOpened;
    delete globalThis.document;
    dom.window.close();
  }
});

test("a late runner import does not activate polling after leaving the tab", async () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  const interval = globalThis.setInterval;
  globalThis.document = dom.window.document;
  globalThis.setInterval = () => 0;
  let release;
  globalThis.runnerGate = new Promise(resolve => { release = resolve; });
  const runnerLoaded = new Promise(resolve => { globalThis.signalRunnerLoaded = resolve; });
  const mocks = {
    "/static/shared.js": "export const $ = id => document.getElementById(id); export const api = async () => {}; export const post = async () => {};",
    "/static/chain.js": "export const fail = () => {}; export const loadSymbols = async () => {};",
    "/static/downloader.js": "export const applyDownloadSettings = () => {}; export const downloadError = () => {}; export const loadDownloadSymbols = async () => {}; export const loadHolidays = async () => {}; export const refreshJobs = async () => {};",
    "/static/download-settings.js": "export const initDownloadSettings = () => {};",
    "/static/research-runner.js": "await globalThis.runnerGate; globalThis.signalRunnerLoaded(); export const initResearch = () => { globalThis.lateRunnerOpened = true; }; export const suspendResearch = () => {};",
    "/static/strategy-builder.js": "export const initBuilder = () => {};",
  };
  try {
    let source = readFileSync(new URL("../main.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) {
      source = source.replaceAll(`"${path}"`, `"data:text/javascript;base64,${Buffer.from(mock).toString("base64")}"`);
    }
    await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);
    document.getElementById("tab-strategy").click();
    document.getElementById("tab-builder").click();
    release();
    await runnerLoaded;
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(globalThis.lateRunnerOpened, undefined);
    assert.equal(document.getElementById("panel-strategy").hidden, true);
    assert.equal(document.getElementById("panel-builder").hidden, false);
  } finally {
    globalThis.setInterval = interval;
    delete globalThis.runnerGate;
    delete globalThis.signalRunnerLoaded;
    delete globalThis.lateRunnerOpened;
    delete globalThis.document;
    dom.window.close();
  }
});
