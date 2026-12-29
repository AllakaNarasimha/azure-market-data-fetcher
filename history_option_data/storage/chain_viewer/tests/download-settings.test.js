import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";
import { initDownloadSettings } from "../download-settings.js";

const initialSettings = JSON.parse(readFileSync(new URL("../../../../download-config.json", import.meta.url), "utf8"));

function setup(options) {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://127.0.0.1:8765" });
  globalThis.document = dom.window.document;
  const dialog = document.getElementById("download-settings-dialog");
  dialog.showModal = () => { dialog.open = true; };
  dialog.close = () => { dialog.open = false; dialog.dispatchEvent(new dom.window.Event("close")); };
  initDownloadSettings(options);
  return {
    dom, dialog,
    open: () => document.getElementById("download-settings-open").onclick(),
    submit: () => document.getElementById("download-settings-form").onsubmit({ preventDefault() {} }),
    cleanup: () => { delete globalThis.document; dom.window.close(); },
  };
}

test("settings dialog shows all settings and saves typed changes", async () => {
  const initial = { ...initialSettings, retry_missing_greeks: false, force_retry_missing_greeks: false };
  let submitted, saved;
  const ui = setup({
    load: async () => ({ settings: initial, storage: "user-overrides-v1" }),
    save: async body => { submitted = body; return { settings: body.settings }; },
    onSaved: (previous, settings) => { saved = { previous, settings }; },
  });
  try {
    document.getElementById("menu-toggle").click();
    assert.equal(document.getElementById("menu-toggle").getAttribute("aria-expanded"), "true");
    await ui.open();
    const controls = [...document.querySelectorAll("[data-setting]")];
    assert.deepEqual(controls.map(input => input.name).sort(), Object.keys(initial).sort());
    assert.equal(document.querySelectorAll('[role="tooltip"]').length, controls.length);
    for (const button of document.querySelectorAll(".settings-help button")) {
      assert.ok(document.getElementById(button.getAttribute("aria-describedby")).textContent);
    }
    document.getElementById("setting-max_in_flight").value = "7";
    document.getElementById("setting-call_interval_seconds").value = "0.25";
    document.getElementById("setting-latest_expiries").value = "";
    document.getElementById("setting-from_month").value = "2025-01";
    document.getElementById("setting-retry_missing_greeks").checked = true;
    await ui.submit();
    assert.equal(submitted.previous, initial);
    assert.equal(submitted.settings.max_in_flight, 7);
    assert.equal(submitted.settings.call_interval_seconds, 0.25);
    assert.equal(submitted.settings.latest_expiries, null);
    assert.equal(submitted.settings.from_month, "2025-01");
    assert.equal(submitted.settings.retry_missing_greeks, true);
    assert.equal(saved.settings, submitted.settings);
    assert.match(document.getElementById("download-settings-message").textContent, /Saved/);
  } finally { ui.cleanup(); }
});

test("settings dialog reports errors and prevents closing while saving", async () => {
  let rejectSave;
  const ui = setup({
    load: async () => ({ settings: { ...initialSettings }, storage: "user-overrides-v1" }),
    save: () => new Promise((resolve, reject) => { rejectSave = reject; }),
    onSaved: () => assert.fail("failed saves must not update defaults"),
  });
  try {
    await ui.open();
    const saving = ui.submit();
    assert.equal(document.getElementById("download-settings-close").disabled, true);
    const escape = new ui.dom.window.Event("cancel", { cancelable: true });
    assert.equal(ui.dialog.dispatchEvent(escape), false);
    rejectSave(new Error("settings changed since opening"));
    await saving;
    assert.match(document.getElementById("download-settings-message").textContent, /settings changed since opening/);
    assert.equal(document.getElementById("download-settings-close").disabled, false);
    assert.equal(document.getElementById("download-settings-save").disabled, false);
  } finally { ui.cleanup(); }
});

test("reset restores saved defaults and notifies the downloader", async () => {
  const initial = { ...initialSettings, enable_non_expired_expiries: !initialSettings.enable_non_expired_expiries };
  let resolveReset, submitted, saved;
  const ui = setup({
    load: async () => ({ settings: initial, storage: "user-overrides-v1" }),
    save: async () => assert.fail("reset must not save form edits"),
    reset: body => { submitted = body; return new Promise(resolve => { resolveReset = resolve; }); },
    onSaved: (previous, settings) => { saved = { previous, settings }; },
  });
  try {
    assert.equal(document.getElementById("download-settings-reset").disabled, true);
    await ui.open();
    document.getElementById("setting-max_in_flight").value = "7";
    const resetting = document.getElementById("download-settings-reset").onclick();
    assert.deepEqual(submitted, { previous: initial });
    assert.equal(document.getElementById("download-settings-save").disabled, true);
    assert.equal(document.getElementById("download-settings-close").disabled, true);
    resolveReset({ settings: initialSettings });
    await resetting;
    assert.equal(document.getElementById("setting-max_in_flight").value, String(initialSettings.max_in_flight));
    assert.equal(document.getElementById("setting-enable_non_expired_expiries").checked,
      initialSettings.enable_non_expired_expiries);
    assert.deepEqual(saved, { previous: initial, settings: initialSettings });
    assert.match(document.getElementById("download-settings-message").textContent, /restored/i);
    assert.equal(document.getElementById("download-settings-reset").disabled, false);
  } finally { ui.cleanup(); }
});

test("reset errors retain the current settings", async () => {
  const initial = { ...initialSettings, retry_no_data: !initialSettings.retry_no_data };
  const ui = setup({
    load: async () => ({ settings: initial, storage: "user-overrides-v1" }),
    save: async () => ({}),
    reset: async () => { throw new Error("settings changed since opening"); },
    onSaved: () => assert.fail("failed reset must not update settings"),
  });
  try {
    await ui.open();
    await document.getElementById("download-settings-reset").onclick();
    assert.equal(document.getElementById("setting-retry_no_data").checked, initial.retry_no_data);
    assert.match(document.getElementById("download-settings-message").textContent, /settings changed since opening/);
    assert.equal(document.getElementById("download-settings-reset").disabled, false);
  } finally { ui.cleanup(); }
});

test("settings cannot be saved against a viewer using the old settings storage", async () => {
  const ui = setup({
    load: async () => ({ settings: initialSettings }),
    save: async () => assert.fail("old server must not save settings"),
    reset: async () => assert.fail("old server must not reset settings"),
    onSaved: () => assert.fail("old server must not update settings"),
  });
  try {
    await ui.open();
    assert.match(document.getElementById("download-settings-message").textContent, /restart the viewer/i);
    assert.equal(document.getElementById("download-settings-save").disabled, true);
    assert.equal(document.getElementById("download-settings-reset").disabled, true);
  } finally { ui.cleanup(); }
});

test("settings dialog ignores old loads and refuses unknown settings", async () => {
  let resolveFirst, calls = 0;
  const ui = setup({
    load: () => ++calls === 1 ? new Promise(resolve => { resolveFirst = resolve; }) :
      Promise.resolve({ settings: { ...initialSettings, new_setting: 1 }, storage: "user-overrides-v1" }),
    save: async () => assert.fail("unknown settings must not be saved"),
    onSaved: () => {},
  });
  try {
    const oldLoad = ui.open();
    ui.dialog.close();
    await ui.open();
    resolveFirst({ settings: initialSettings });
    await oldLoad;
    assert.match(document.getElementById("download-settings-message").textContent, /do not match/);
    assert.equal(document.getElementById("download-settings-save").disabled, true);
    assert.equal(document.querySelectorAll("[data-setting]").length, 0);
  } finally { ui.cleanup(); }
});
