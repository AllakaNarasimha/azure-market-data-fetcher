import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const tick = () => new Promise(resolve => setTimeout(resolve, 0));
const group = () => ({ operator: "all", rules: [] });
let moduleId = 0;
const template = () => ({
  schema: 1, name: "Example spread", symbol: "NSE:NIFTY50-INDEX", interval: 5,
  default_expiry: "nearest", exit_mode: "hybrid", remaining_action: "reevaluate",
  entry_time: "09:20", exit_time: "15:20", daily_loss: 1500, daily_target: 1000,
  fee_per_order: 2, slippage_bps: 1, entry: group(), exit: group(),
  legs: ["sell", "buy"].map((side, index) => ({ id: `leg-${index + 1}`, side, option_type: "PE",
    strike: index ? "OTM1" : "ATM", lots: 1, expiry: null, entry: group(), exit: group() })),
});
const presets = () => [
  ["long-straddle", "Long straddle", [["buy", "CE", "ATM+0"], ["buy", "PE", "ATM+0"]]],
  ["short-straddle", "Short straddle", [["sell", "CE", "ATM+0"], ["sell", "PE", "ATM+0"]]],
  ["long-strangle", "Long strangle", [["buy", "CE", "OTM+1"], ["buy", "PE", "OTM+1"]]],
  ["short-strangle", "Short strangle", [["sell", "CE", "OTM+1"], ["sell", "PE", "OTM+1"]]],
  ["short-iron-condor", "Short iron condor", [["sell", "PE", "OTM+1"], ["buy", "PE", "OTM+2"],
    ["sell", "CE", "OTM+1"], ["buy", "CE", "OTM+2"]]],
  ["bull-put-spread", "Bull put spread", [["sell", "PE", "ATM+0"], ["buy", "PE", "OTM+1"]]],
  ["bear-call-spread", "Bear call spread", [["sell", "CE", "ATM+0"], ["buy", "CE", "OTM+1"]]],
].map(([id, name, legs]) => ({ id, definition: { ...template(), name, daily_loss: 0, daily_target: 0,
  fee_per_order: 0, slippage_bps: 0, legs: legs.map(([side, option_type, strike], index) => ({
    id: `leg-${index + 1}`, side, option_type, strike, lots: 1, expiry: null, entry: group(), exit: group(),
  })) } }));
const reference = () => ({
  name: "NIFTY Markdown reference", source: "Market Regime Engine Implementation Plan.md",
  scope: "Research only; no option legs or orders.",
  requirements: ["Completed spot candles", "Previous session and warm-up"],
  rules: [{ name: "Neutral", condition: "ADX < 18 and positive range evidence" }],
  implementation_notes: ["Additional range-width bounds are implementation assumptions"],
  replay: { symbol: "NSE:NIFTY50-INDEX", interval: "5", spot_only: "1" },
  strategy: { strategy: "md-regime-v1", symbol: "NSE:NIFTY50-INDEX", interval: "5" },
});

async function setup(t, post, definitions = [], catalogueChanges = {}) {
  const dom = new JSDOM(readFileSync(new URL("../index.html", import.meta.url), "utf8"),
    { url: "http://127.0.0.1:8765" });
  globalThis.document = dom.window.document;
  globalThis.window = dom.window;
  dom.window.confirm = () => true;
  const dialog = dom.window.document.getElementById("builder-save-dialog");
  dialog.showModal = () => { dialog.open = true; };
  dialog.close = () => { dialog.open = false; dialog.dispatchEvent(new dom.window.Event("close")); };
  let saved = definitions, opened;
  globalThis.builderApi = async path => path === "market-regime-symbols" ? ["NSE:NIFTY50-INDEX"] : ({
    definitions: saved, template: template(), presets: presets(), research_reference: reference(),
    metrics: { price: "Price", ema9: "EMA9", rsi14: "RSI14", time: "Time", pnl: "P&L", delta: "Delta" },
    overall_metrics: ["price", "ema9", "rsi14", "time", "pnl"],
    ...catalogueChanges,
  });
  globalThis.builderPost = post;
  let source = readFileSync(new URL("../strategy-builder.js", import.meta.url), "utf8");
  const mock = `
    export const $ = id => document.getElementById(id);
    export const api = (...args) => globalThis.builderApi(...args);
    export const post = (...args) => globalThis.builderPost(...args);
    export const fillSymbols = (select, values) => select.replaceChildren(...values.map(value => new window.Option(value, value)));`;
  source = source.replace('"/static/shared.js"', `"data:text/javascript;base64,${Buffer.from(mock).toString("base64")}"`);
  source += `\n// independent builder ${moduleId++}`;
  const module = await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);
  t.after(() => {
    dom.window.close();
    delete globalThis.document;
    delete globalThis.window;
    delete globalThis.builderApi;
    delete globalThis.builderPost;
  });
  module.initBuilder(id => { opened = id; });
  await tick();
  return { dom, get: id => document.getElementById(id), opened: () => opened,
    setSaved: values => { saved = values; } };
}

test("builder controls have accessible explanations including dynamically added options", async t => {
  const { dom, get } = await setup(t, async () => {});
  get("builder-settings-toggle").click();
  get("builder-tooltips").click();
  get("builder-settings-toggle").click();
  const leg = get("builder-legs").children[0];
  leg.querySelector('input[type="checkbox"]').click();
  get("builder-add-link").click();
  const group = get("builder-overall").firstElementChild;
  [...group.children].find(element => element.textContent === "Add condition").click();
  [...group.children].find(element => element.textContent === "Add condition group").click();
  const nested = group.querySelector(".builder-conditions");
  [...nested.children].find(element => element.textContent === "Add condition").click();

  const controls = get("strategy-builder").querySelectorAll("input:not(#builder-tooltips), select, button:not(.builder-help button)");
  for (const control of controls) {
    const anchor = control.closest("label") ?? control;
    const help = anchor.nextElementSibling;
    assert.ok(help?.classList.contains("builder-help"), `Missing help for ${anchor.outerHTML}; next: ${help?.outerHTML}`);
    const trigger = help.querySelector("button");
    const tooltip = get(trigger.getAttribute("aria-describedby"));
    assert.equal(tooltip.getAttribute("role"), "tooltip");
    assert.ok(tooltip.textContent.length > 30, `Missing explanation for ${trigger.getAttribute("aria-label")}`);
  }
  const exitHelp = get("builder-exit_mode").closest("label").nextElementSibling;
  assert.deepEqual([...exitHelp.querySelectorAll("tbody tr")].map(row =>
    [...row.cells].map(cell => cell.textContent)), [
    ["Overall", "An overall exit condition closes all open legs. Individual leg exit rules are ignored."],
    ["Leg-wise", "Each leg follows its own exit conditions. Overall exit rules are ignored."],
    ["Hybrid", "Both apply: an overall exit closes all legs; otherwise, an individual leg exit closes that leg."],
  ]);
  assert.match(exitHelp.textContent, /delta 0.7.*2,000 INR.*not atomic/);
  const link = get("builder-links").firstElementChild;
  const mode = [...link.querySelectorAll("select")].find(element =>
    [...element.options].some(option => option.value === "either_exit"));
  mode.value = "either_exit";
  mode.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  const firstHelp = link.querySelector('[aria-label="About First linked leg"]');
  assert.match(get(firstHelp.getAttribute("aria-describedby")).textContent, /without renewal/);
  firstHelp.focus();
  firstHelp.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  assert.equal(firstHelp.closest(".builder-help").classList.contains("dismissed"), true);
  assert.equal(dom.window.document.activeElement, firstHelp);
});

test("opening help does not mark a strategy draft as edited", async t => {
  const { dom, get } = await setup(t, async () => {});
  let confirmations = 0;
  dom.window.confirm = () => { confirmations++; return false; };
  get("builder-settings-toggle").click();
  get("builder-tooltips").click();
  get("builder-exit_mode").closest("label").nextElementSibling.querySelector("button").click();
  get("builder-preset-load").click();
  assert.equal(confirmations, 0);
  assert.equal(get("builder-name").value, presets()[0].definition.name);
});

test("tooltips default off and follow the toggle for existing and new controls", async t => {
  const { get } = await setup(t, async () => {});
  const builder = get("strategy-builder"), toggle = get("builder-tooltips");
  const help = () => [...builder.querySelectorAll(".builder-help")];
  assert.equal(toggle.checked, false);
  assert.ok(help().length > 0);
  assert.ok(help().every(item => item.hidden));

  get("builder-settings-toggle").click();
  toggle.click();
  assert.ok(help().every(item => item.hidden === Boolean(item.previousElementSibling?.hidden)));
  get("builder-add-link").click();
  const linkedHelp = [...get("builder-links").querySelectorAll(".builder-help")];
  assert.ok(linkedHelp.length > 0);
  assert.ok(linkedHelp.every(item => !item.hidden));

  toggle.click();
  assert.ok(help().every(item => item.hidden));
  get("builder-add-leg").click();
  const newLegHelp = [...get("builder-legs").lastElementChild.querySelectorAll(".builder-help")];
  assert.ok(newLegHelp.length > 0);
  assert.ok(newLegHelp.every(item => item.hidden));
  toggle.click();
  assert.ok(help().every(item => item.hidden === Boolean(item.previousElementSibling?.hidden)));
});

test("builder settings menu opens, closes and retains the tooltip choice", async t => {
  const { dom, get } = await setup(t, async () => {});
  const button = get("builder-settings-toggle"), menu = get("builder-settings-menu");
  assert.equal(menu.hidden, true);
  assert.equal(button.getAttribute("aria-expanded"), "false");
  button.click();
  assert.equal(menu.hidden, false);
  assert.equal(button.getAttribute("aria-expanded"), "true");
  get("builder-tooltips").click();
  get("builder-tooltips").focus();
  dom.window.document.dispatchEvent(new dom.window.KeyboardEvent("keydown", { key: "Escape", bubbles: true }));
  assert.equal(menu.hidden, true);
  assert.equal(button.getAttribute("aria-expanded"), "false");
  assert.equal(dom.window.document.activeElement, button);
  button.click();
  assert.equal(get("builder-tooltips").checked, true);
  dom.window.document.body.dispatchEvent(new dom.window.Event("pointerdown", { bubbles: true }));
  assert.equal(menu.hidden, true);
});

test("each preset loads, edits and saves as a new independent strategy", async t => {
  const submitted = [];
  const saved = { id: "original", revision: 3, definition: template() };
  const { dom, get } = await setup(t, async (path, body) => {
    submitted.push({ path, body });
    return { id: `new-${submitted.length}`, revision: 1, definition: body.definition };
  }, [saved]);
  get("builder-load").click();
  await tick();
  for (const preset of presets()) {
    get("builder-preset").value = preset.id;
    get("builder-preset-load").click();
    assert.equal(get("builder-name").value, preset.definition.name);
    assert.equal(get("builder-editing").textContent, "Unsaved strategy draft");
    get("builder-name").value = `${preset.definition.name} edited`;
    get("builder-name").dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    get("builder-save").click();
    await tick();
    const request = submitted.at(-1);
    assert.equal(request.path, "strategy-definitions");
    assert.equal(request.body.strategy_id, null);
    assert.equal(request.body.revision, 0);
    assert.deepEqual(request.body.definition, { ...preset.definition, name: `${preset.definition.name} edited` });
    get("builder-preset-load").click();
    assert.equal(get("builder-name").value, preset.definition.name);
  }
  assert.equal(submitted.length, 7);
  assert.equal(saved.revision, 3);
  assert.equal(saved.definition.name, "Example spread");
});

test("cancelling preset loading preserves a dirty draft and makes no requests", async t => {
  const calls = [];
  const { dom, get } = await setup(t, async (...args) => { calls.push(args); });
  get("builder-name").value = "Keep this draft";
  get("builder-name").dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  dom.window.confirm = () => false;
  get("builder-preset-load").click();
  assert.equal(get("builder-name").value, "Keep this draft");
  assert.deepEqual(calls, []);
});

for (const [label, catalogue] of [
  ["missing", undefined],
  ["malformed", [{ id: "incomplete", definition: { ...template(), entry: undefined } }]],
]) {
  test(`a ${label} preset catalogue reports the error without disabling the existing builder`, async t => {
    const { get } = await setup(t, async () => {}, [], { presets: catalogue });
    assert.equal(get("builder-preset").disabled, true);
    assert.equal(get("builder-preset-load").disabled, true);
    assert.match(get("builder-preset-message").textContent, /unavailable or incomplete.*Restart/);
    assert.equal(get("builder-fields").disabled, false);
    assert.equal(get("builder-name").value, "Example spread");
  });
}

test("builder edits multi-leg conditions, expiry inheritance and saves a validated definition shape", async t => {
  let submitted;
  const { dom, get } = await setup(t, async (path, body) => {
    submitted = { path, body };
    return { id: "saved", revision: 1, definition: body.definition };
  });
  assert.equal(get("builder-fields").disabled, false);
  assert.equal(get("builder-legs").children.length, 2);
  const overall = get("builder-overall").firstElementChild;
  [...overall.querySelectorAll("button")].find(button => button.textContent === "Add condition").click();
  const row = overall.querySelector(".builder-rule");
  const selects = row.querySelectorAll("select");
  selects[2].value = "indicator";
  selects[2].dispatchEvent(new dom.window.Event("change"));
  selects[3].value = "ema9";
  const firstLeg = get("builder-legs").children[0];
  const fields = firstLeg.querySelector(".strategy-form");
  fields.querySelectorAll("select")[2].value = "delta";
  fields.querySelectorAll("select")[2].dispatchEvent(new dom.window.Event("change"));
  fields.querySelectorAll("input")[0].value = "0.25";
  fields.querySelectorAll("input")[1].value = "2";
  fields.querySelectorAll("select")[3].value = "next";
  fields.querySelectorAll("select")[3].dispatchEvent(new dom.window.Event("change"));
  get("builder-save").click();
  await tick();
  assert.equal(submitted.path, "strategy-definitions");
  assert.deepEqual(submitted.body.definition.entry.rules[0],
    { metric: "price", comparison: "gt", value: null, value_metric: "ema9" });
  assert.equal(submitted.body.definition.legs[0].strike, "DELTA=0.25");
  assert.equal(submitted.body.definition.legs[0].lots, 2);
  assert.equal(submitted.body.definition.legs[0].expiry, "next");
  assert.equal(submitted.body.definition.legs[1].expiry, null);
  assert.equal(submitted.body.revision, 0);
  assert.match(get("builder-message").textContent, /survives a server restart/);
});

test("relative expiry controls save offsets and reopen without changing legacy expiry values", async t => {
  let saved;
  const { dom, get, setSaved } = await setup(t, async (_path, body) => {
    saved = { id: "expiry", revision: 1, definition: body.definition };
    return saved;
  });
  const change = (element, value) => {
    element.value = value;
    element.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  };
  change(get("builder-default_expiry"), "month+N");
  change(get("builder-expiry-offset"), "2");
  const leg = get("builder-legs").firstElementChild;
  const mode = leg.querySelectorAll(".strategy-form select")[3];
  change(mode, "next");
  const offset = [...leg.querySelectorAll("label")].find(label =>
    label.firstChild.textContent === "Expiry offset (1 to 25)").querySelector("input");
  change(offset, "3");
  get("builder-save").click();
  await tick();
  assert.equal(saved.definition.default_expiry, "month+2");
  assert.equal(saved.definition.legs[0].expiry, "week+3");
  setSaved([saved]);
  get("builder-saved").value = "expiry";
  get("builder-load").click();
  await tick();
  assert.match(get("builder-summary").textContent, /Front-month \+ 2/);
  assert.match(get("builder-summary").textContent, /Front-week \+ 3/);
  get("builder-edit").click();
  assert.equal(get("builder-save").disabled, true);
  assert.equal(get("builder-default_expiry").value, "month+N");
  assert.equal(get("builder-expiry-offset").value, "2");
});

test("saved fixed default and legacy next expiry remain unchanged when editing another field", async t => {
  const definition = template();
  definition.default_expiry = "2026-12-29";
  definition.legs[0].expiry = "next";
  let submitted;
  const { dom, get } = await setup(t, async (_path, body) => {
    submitted = body;
    return { id: "original", revision: 2, definition: body.definition };
  }, [{ id: "original", revision: 1, definition }]);
  get("builder-load").click();
  await tick();
  get("builder-edit").click();
  assert.equal(get("builder-save").disabled, true);
  get("builder-name").value = "Changed";
  get("builder-name").dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  get("builder-save").click();
  get("builder-save-overwrite").click();
  await tick();
  assert.equal(submitted.definition.default_expiry, "2026-12-29");
  assert.equal(submitted.definition.legs[0].expiry, "next");
});

test("nested groups and replacement settings survive leg edits, saving and reloading", async t => {
  let saved;
  const { get, setSaved } = await setup(t, async (_path, body) => {
    saved = { id: "saved", revision: 1, definition: body.definition };
    return saved;
  });
  let source = get("builder-legs").children[0];
  const exit = source.querySelector(".builder-grid").children[1];
  exit.querySelector("select").value = "any";
  const addGroup = [...exit.children].find(element => element.textContent === "Add condition group");
  addGroup.click();
  addGroup.click();
  const groups = exit.querySelectorAll(".builder-conditions");
  for (const child of groups) {
    [...child.children].find(element => element.textContent === "Add condition").click();
    [...child.children].find(element => element.textContent === "Add condition").click();
  }
  groups[1].querySelector(".builder-rule input").value = "75";
  const checkbox = source.querySelector('input[type="checkbox"]');
  checkbox.click();
  let replacement = source.querySelector(".builder-replacement");
  replacement.querySelector('.builder-chain-stage input[type="number"]').value = "3";
  replacement.querySelector(".strategy-form select").value = "buy";
  get("builder-add-leg").click();
  source = get("builder-legs").children[0];
  replacement = source.querySelector(".builder-replacement");
  assert.equal(source.querySelector('input[type="checkbox"]').checked, true);
  assert.equal(replacement.querySelector('.builder-chain-stage input[type="number"]').value, "3");
  assert.equal(source.querySelector(".builder-grid").children[1].querySelectorAll(".builder-conditions").length, 2);
  get("builder-save").click();
  await tick();
  const leg = saved.definition.legs[0];
  assert.equal(leg.exit.operator, "any");
  assert.deepEqual(leg.exit.rules.map(group => group.rules.length), [2, 2]);
  assert.equal(leg.exit.rules[1].rules[0].value, 75);
  assert.equal(leg.replacement.max_entries, 3);
  assert.equal(leg.replacement.side, "buy");
  assert.equal(leg.replacement.option_type, "PE");
  setSaved([saved]);
  get("builder-load").click();
  await tick();
  source = get("builder-legs").children[0];
  assert.equal(source.querySelector('input[type="checkbox"]').checked, true);
  assert.equal(source.querySelector('.builder-chain-stage input[type="number"]').value, "3");
  assert.equal(source.querySelector(".builder-grid").children[1].querySelectorAll(".builder-conditions").length, 2);
});

test("ordered replacement legs retain distinct settings and enforce the configurable stage limit", async t => {
  let saved;
  const { dom, get, setSaved } = await setup(t, async (_path, body) => {
    saved = { id: "chain", revision: 1, definition: body.definition };
    return saved;
  });
  let source = get("builder-legs").children[0];
  source.querySelector('input[type="checkbox"]').click();
  let replacement = source.querySelector(".builder-replacement");
  let stages = replacement.querySelectorAll(".builder-chain-stage");
  let cap = [...replacement.children].find(element => element.tagName === "LABEL").querySelector("input");
  let next = [...replacement.children].find(element => element.textContent === "Add next leg");
  assert.equal(cap.value, "3");
  const firstRepeat = stages[0].querySelector('input[type="number"]');
  firstRepeat.value = "2";
  next.click();
  assert.equal(replacement.querySelectorAll(".builder-chain-stage").length, 1);
  assert.match(replacement.querySelector('[role="status"]').textContent, /maximum entries to 1/);
  assert.equal(firstRepeat.value, "2");
  firstRepeat.value = "1";
  next.click();
  stages = replacement.querySelectorAll(".builder-chain-stage");
  stages[1].querySelector(".strategy-form select").value = "buy";
  const entry = stages[1].querySelector(".builder-grid").children[0];
  [...entry.children].find(element => element.textContent === "Add condition group").click();
  const nested = entry.querySelector(".builder-conditions");
  [...nested.children].find(element => element.textContent === "Add condition").click();
  next.click();
  stages = replacement.querySelectorAll(".builder-chain-stage");
  assert.equal(stages.length, 3);
  stages[2].querySelectorAll(".strategy-form select")[1].value = "CE";
  assert.equal(next.disabled, true);
  cap.value = "2";
  cap.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  assert.equal(cap.validity.valid, false);
  assert.equal(replacement.querySelectorAll(".builder-chain-stage").length, 3);
  get("builder-save").click();
  await tick();
  assert.equal(saved, undefined);
  cap.value = "4";
  cap.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  next.click();
  stages = replacement.querySelectorAll(".builder-chain-stage");
  assert.equal(stages.length, 4);
  [...stages[3].children].find(element => element.textContent === "Remove replacement leg").click();
  stages = replacement.querySelectorAll(".builder-chain-stage");
  stages[2].querySelector('input[type="number"]').value = "2";
  get("builder-add-leg").click();
  source = get("builder-legs").children[0];
  replacement = source.querySelector(".builder-replacement");
  assert.equal(replacement.querySelectorAll(".builder-chain-stage").length, 3);
  get("builder-save").click();
  await tick();
  const chain = saved.definition.legs[0].replacement_chain;
  assert.equal(chain.max_stages, 4);
  assert.deepEqual(chain.stages.map(stage => stage.max_entries), [1, 1, 2]);
  assert.equal(chain.stages[1].side, "buy");
  assert.equal(chain.stages[2].option_type, "CE");
  assert.equal(chain.stages[1].entry.rules[0].rules.length, 1);
  setSaved([saved]);
  get("builder-load").click();
  await tick();
  replacement = get("builder-legs").children[0].querySelector(".builder-replacement");
  stages = replacement.querySelectorAll(".builder-chain-stage");
  cap = [...replacement.children].find(element => element.tagName === "LABEL").querySelector("input");
  assert.equal(cap.value, "4");
  assert.equal(stages.length, 3);
  assert.equal(stages[1].querySelector(".strategy-form select").value, "buy");
  assert.equal(stages[2].querySelector('input[type="number"]').value, "2");
  get("builder-edit").click();
  [...stages[1].children].find(element => element.textContent === "Remove replacement leg").click();
  stages = replacement.querySelectorAll(".builder-chain-stage");
  assert.equal(stages.length, 2);
  assert.equal(stages[1].querySelectorAll(".strategy-form select")[1].value, "CE");
});

test("auto-renew reuses the original leg, validates its limit and preserves inactive chain drafts", async t => {
  let saved, calls = 0;
  const { dom, get, setSaved } = await setup(t, async (_path, body) => {
    calls += 1;
    saved = { id: "auto", revision: 1, definition: body.definition };
    return saved;
  });
  let source = get("builder-legs").children[0];
  source.querySelector('input[type="checkbox"]').click();
  let chain = source.querySelector(".builder-replacement");
  chain.querySelector(".builder-chain-stage .strategy-form select").value = "buy";
  source.querySelectorAll('input[type="checkbox"]')[1].click();
  assert.equal(chain.hidden, true);
  let autoFields = [...source.children].find(element =>
    element.tagName === "FIELDSET" && element.querySelector("legend")?.textContent === "Automatic renewal settings");
  let limit = autoFields.querySelector("input");
  assert.equal(limit.value, "1");
  limit.value = "26";
  get("builder-save").click();
  await tick();
  assert.equal(calls, 0);
  limit.value = "0";
  get("builder-save").click();
  await tick();
  assert.equal(calls, 0);
  limit.value = "25";
  const fields = source.querySelector(".strategy-form");
  fields.querySelectorAll("select")[2].value = "delta";
  fields.querySelectorAll("select")[2].dispatchEvent(new dom.window.Event("change"));
  fields.querySelector("input").value = "0.5";
  const exit = source.querySelector(".builder-grid").children[1];
  [...exit.children].find(element => element.textContent === "Add condition").click();
  const row = exit.querySelector(".builder-rule");
  row.querySelector("select").value = "delta";
  row.querySelectorAll("select")[1].value = "ge";
  row.querySelector("input").value = "0.7";
  get("builder-add-leg").click();
  source = get("builder-legs").children[0];
  assert.equal(source.querySelectorAll('input[type="checkbox"]')[1].checked, true);
  autoFields = [...source.children].find(element =>
    element.tagName === "FIELDSET" && element.querySelector("legend")?.textContent === "Automatic renewal settings");
  assert.equal(autoFields.querySelector("input").value, "25");
  source.querySelector('input[type="checkbox"]').click();
  chain = source.querySelector(".builder-replacement");
  assert.equal(chain.querySelector(".builder-chain-stage .strategy-form select").value, "buy");
  source.querySelectorAll('input[type="checkbox"]')[1].click();
  assert.equal(autoFields.querySelector("input").value, "25");
  dom.window.confirm = () => false;
  get("builder-save").click();
  await tick();
  assert.equal(calls, 0);
  dom.window.confirm = () => true;
  get("builder-save").click();
  await tick();
  assert.equal(calls, 1);
  assert.deepEqual(saved.definition.legs[0].auto_renew, { max_renewals: 25 });
  assert.equal(saved.definition.legs[0].strike, "DELTA=0.5");
  assert.deepEqual(saved.definition.legs[0].exit.rules[0],
    { metric: "delta", comparison: "ge", value: 0.7, value_metric: null });
  assert.equal("replacement" in saved.definition.legs[0], false);
  assert.equal("replacement_chain" in saved.definition.legs[0], false);
  setSaved([saved]);
  get("builder-load").click();
  await tick();
  source = get("builder-legs").children[0];
  assert.equal(source.querySelectorAll('input[type="checkbox"]')[1].checked, true);
  autoFields = [...source.children].find(element =>
    element.tagName === "FIELDSET" && element.querySelector("legend")?.textContent === "Automatic renewal settings");
  assert.equal(autoFields.querySelector("input").value, "25");
});

test("linked pair validates its modes, survives edits and warns before removing a linked leg", async t => {
  let saved, calls = 0;
  const { dom, get, setSaved } = await setup(t, async (_path, body) => {
    calls += 1;
    saved = { id: "linked", revision: 1, definition: body.definition };
    return saved;
  });
  get("builder-add-link").click();
  let link = get("builder-links").querySelector(".builder-linked-pair");
  assert.match(link.textContent, /Enable automatic renewal on the trigger leg/);
  get("builder-save").click();
  await tick();
  assert.equal(calls, 0);
  get("builder-legs").children[0].querySelectorAll('input[type="checkbox"]')[1].click();
  assert.doesNotMatch(link.textContent, /Enable automatic renewal/);
  link.querySelectorAll("select")[2].value = "next";
  link.querySelectorAll("select")[2].dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  assert.match(link.textContent, /Enable renewal or replacement on the follower/);
  get("builder-legs").children[1].querySelectorAll('input[type="checkbox"]')[1].click();
  assert.doesNotMatch(link.textContent, /Enable renewal or replacement/);
  get("builder-add-leg").click();
  link = get("builder-links").querySelector(".builder-linked-pair");
  assert.equal(link.querySelectorAll("select")[2].value, "next");
  get("builder-save").click();
  await tick();
  assert.deepEqual(saved.definition.leg_links, [
    { leader: "leg-1", follower: "leg-2", follower_policy: "next" },
  ]);
  setSaved([saved]);
  get("builder-load").click();
  await tick();
  link = get("builder-links").querySelector(".builder-linked-pair");
  assert.equal(link.querySelectorAll("select")[2].value, "next");
  get("builder-edit").click();
  dom.window.confirm = () => false;
  let source = get("builder-legs").children[0];
  [...source.querySelector(".strategy-form").querySelectorAll("button")]
    .find(button => button.textContent === "Remove leg").click();
  assert.equal(get("builder-legs").children.length, 3);
  assert.equal(get("builder-links").children.length, 1);
  dom.window.confirm = () => true;
  source = get("builder-legs").children[0];
  [...source.querySelector(".strategy-form").querySelectorAll("button")]
    .find(button => button.textContent === "Remove leg").click();
  assert.equal(get("builder-legs").children.length, 2);
  assert.equal(get("builder-links").children.length, 0);
});

test("either linked exit stops the pair and survives draft edits and save/load", async t => {
  let saved;
  const { dom, get, setSaved } = await setup(t, async (_path, body) => {
    saved = { id: "either", revision: 1, definition: body.definition };
    return saved;
  });
  get("builder-add-link").click();
  let link = get("builder-links").querySelector(".builder-linked-pair");
  const mode = link.querySelectorAll("select")[3];
  mode.value = "either_exit";
  mode.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  assert.match(link.textContent, /First linked leg/);
  assert.match(link.textContent, /Second linked leg/);
  assert.equal(link.querySelectorAll("select")[2].disabled, true);
  assert.equal(get("builder-form").checkValidity(), true);
  get("builder-add-leg").click();
  link = get("builder-links").querySelector(".builder-linked-pair");
  assert.equal(link.querySelectorAll("select")[3].value, "either_exit");
  get("builder-save").click();
  await tick();
  assert.deepEqual(saved.definition.leg_links, [{
    leader: "leg-1", follower: "leg-2", follower_policy: "original", mode: "either_exit",
  }]);
  setSaved([saved]);
  get("builder-load").click();
  await tick();
  link = get("builder-links").querySelector(".builder-linked-pair");
  assert.equal(link.querySelectorAll("select")[3].value, "either_exit");
  assert.equal(link.querySelectorAll("select")[2].disabled, true);
});

test("either linked exit renews the pair with a bounded limit and survives save/load", async t => {
  let saved, calls = 0;
  const { dom, get, setSaved } = await setup(t, async (_path, body) => {
    calls += 1;
    saved = { id: "pair-renewal", revision: 1, definition: body.definition };
    return saved;
  });
  get("builder-add-link").click();
  let link = get("builder-links").querySelector(".builder-linked-pair");
  link.querySelectorAll("select")[3].value = "either_renew";
  link.querySelectorAll("select")[3].dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  const limit = link.querySelector('input[type="number"]');
  assert.equal(limit.value, "3");
  limit.value = "0";
  get("builder-save").click();
  await tick();
  assert.equal(calls, 0);
  limit.value = "3";
  get("builder-legs").children[0].querySelectorAll('input[type="checkbox"]')[1].click();
  assert.match(link.textContent, /Disable individual leg renewal and replacement/);
  get("builder-save").click();
  await tick();
  assert.equal(calls, 0);
  get("builder-legs").children[0].querySelectorAll('input[type="checkbox"]')[1].click();
  get("builder-save").click();
  await tick();
  assert.deepEqual(saved.definition.leg_links, [{
    leader: "leg-1", follower: "leg-2", follower_policy: "original", mode: "either_renew", max_renewals: 3,
  }]);
  setSaved([saved]);
  get("builder-load").click();
  await tick();
  link = get("builder-links").querySelector(".builder-linked-pair");
  assert.equal(link.querySelectorAll("select")[3].value, "either_renew");
  assert.equal(link.querySelector('input[type="number"]').value, "3");
});

test("choosing pair renewal clears only linked leg renewal and replacement and preserves drafts", async t => {
  let saved;
  const { dom, get } = await setup(t, async (_path, body) => {
    saved = { id: "automatic-pair", revision: 1, definition: body.definition };
    return saved;
  });
  get("builder-add-leg").click();
  let legs = [...get("builder-legs").children];
  legs[0].querySelectorAll('input[type="checkbox"]')[1].click();
  legs[1].querySelector('input[type="checkbox"]').click();
  const replacement = legs[1].querySelector(".builder-chain-stage .strategy-form select");
  replacement.value = "sell";
  legs[2].querySelectorAll('input[type="checkbox"]')[1].click();
  get("builder-add-link").click();
  const link = get("builder-links").querySelector(".builder-linked-pair");
  const mode = link.querySelectorAll("select")[3];
  mode.value = "either_renew";
  mode.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  assert.ok(legs.slice(0, 2).every(leg => [...leg.querySelectorAll('input[type="checkbox"]')]
    .every(control => !control.checked)));
  assert.equal(legs[2].querySelectorAll('input[type="checkbox"]')[1].checked, true);
  assert.equal(legs[1].querySelector(".builder-replacement").hidden, true);
  assert.match(link.textContent, /Individual renewal and replacement are turned off/);
  assert.equal(get("builder-form").checkValidity(), true);
  get("builder-save").click();
  await tick();
  assert.ok(saved);
  assert.ok(saved.definition.legs.slice(0, 2).every(leg =>
    !leg.auto_renew && !leg.replacement && !leg.replacement_chain));
  assert.deepEqual(saved.definition.legs[2].auto_renew, { max_renewals: 1 });
  get("builder-edit").click();
  legs = [...get("builder-legs").children];
  const loadedLink = get("builder-links").querySelector(".builder-linked-pair");
  const loadedMode = loadedLink.querySelectorAll("select")[3];
  loadedMode.value = "leader";
  loadedMode.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  legs[1].querySelector('input[type="checkbox"]').click();
  assert.equal(legs[1].querySelector(".builder-chain-stage .strategy-form select").value, "sell");
  const follower = loadedLink.querySelectorAll("select")[1];
  loadedMode.value = "either_renew";
  loadedMode.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  follower.value = saved.definition.legs[2].id;
  follower.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  assert.equal(legs[2].querySelectorAll('input[type="checkbox"]')[1].checked, false);
});

test("linked cycle profit target survives save and keeps the daily loss limit", async t => {
  let saved;
  const { get, setSaved } = await setup(t, async (_path, body) => {
    saved = { id: "cycle-profit", revision: 1, definition: body.definition };
    return saved;
  });
  get("builder-add-link").click();
  get("builder-legs").children[0].querySelectorAll('input[type="checkbox"]')[1].click();
  const link = get("builder-links").querySelector(".builder-linked-pair");
  const cycle = link.querySelector('input[type="checkbox"]');
  const notice = link.querySelector(".builder-linked-notice");
  assert.equal(notice.hidden, true);
  assert.equal(link.querySelectorAll(".builder-linked-controls select").length, 4);
  cycle.click();
  assert.equal(notice.hidden, false);
  assert.match(notice.textContent, /replaces the strategy-wide daily profit stop.*daily loss limit still applies/);
  get("builder-save").click();
  await tick();
  assert.equal(saved.definition.leg_links[0].cycle_profit_target, true);
  assert.equal(saved.definition.daily_loss, 1500);
  setSaved([saved]);
  get("builder-load").click();
  await tick();
  assert.equal(get("builder-links").querySelector('input[type="checkbox"]').checked, true);
  assert.match(get("builder-summary").textContent, /Current pair cycle; daily profit stop disabled/);
});

test("linked pairs prevent overlapping leg selections", async t => {
  const { dom, get } = await setup(t, async () => {});
  get("builder-add-leg").click();
  get("builder-add-leg").click();
  get("builder-add-link").click();
  get("builder-add-link").click();
  const links = get("builder-links").querySelectorAll(".builder-linked-pair");
  assert.equal(links.length, 2);
  assert.equal(get("builder-add-link").disabled, true);
  assert.equal([...links[1].querySelectorAll("select")[0].options]
    .find(option => option.value === "leg-1").disabled, true);
  links[1].querySelectorAll("select")[0].value = "leg-1";
  links[1].querySelectorAll("select")[0].dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  assert.match(links[1].textContent, /not in another linked pair/);
  assert.equal(get("builder-form").checkValidity(), false);
});

test("run uses edited definition through the shared historical API, never the legacy simulator", async t => {
  let submitted;
  const { dom, get, opened } = await setup(t, async (path, body) => {
    submitted = { path, body };
    return { run: { run_id: "backtest-123" } };
  });
  get("builder-name").value = "My own strategy";
  get("builder-exit_mode").value = "leg";
  get("builder-start").value = "2026-12-21";
  get("builder-end").value = "2026-12-22";
  get("builder-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  await tick();
  assert.equal(submitted.path, "strategy-backtests");
  assert.equal(submitted.body.definition.name, "My own strategy");
  assert.equal(submitted.body.definition.exit_mode, "leg");
  assert.equal(submitted.body.start, "2026-12-21");
  assert.equal(opened(), "backtest-123");
  assert.match(get("builder-message").textContent, /P&L, fills/);
});

test("saved signed delta and premium selectors survive editing and adding a leg", async t => {
  const definition = template();
  definition.legs[0].strike = "SIGNED_DELTA=-0.5";
  definition.legs[1].strike = "PREMIUM=125.5";
  const saved = { id: "saved", revision: 1, definition };
  let submitted;
  const { dom, get } = await setup(t, async (path, body) => {
    submitted = { path, body };
    return { run: { run_id: "selector-run" } };
  }, [saved]);
  get("builder-load").click();
  await tick();
  get("builder-edit").click();
  get("builder-add-leg").click();
  get("builder-start").value = get("builder-end").value = "2026-12-21";
  get("builder-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  await tick();
  assert.equal(submitted.body.definition.legs[0].strike, "SIGNED_DELTA=-0.5");
  assert.equal(submitted.body.definition.legs[1].strike, "PREMIUM=125.5");
});

test("builder creates signed delta and positive premium selectors", async t => {
  let submitted;
  const { dom, get } = await setup(t, async (path, body) => {
    submitted = { path, body };
    return { run: { run_id: "selector-run" } };
  });
  const fields = [...get("builder-legs").children].map(leg => leg.querySelector(".strategy-form"));
  const setMode = (field, mode, value) => {
    const select = field.querySelectorAll("select")[2];
    select.value = mode;
    select.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    const amount = field.querySelector('input[type="number"]');
    amount.value = value;
    amount.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
    return amount;
  };
  setMode(fields[0], "signed_delta", "-0.5");
  const premium = setMode(fields[1], "premium", "0");
  assert.equal(premium.checkValidity(), false);
  premium.value = "1e-3";
  premium.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  assert.match(premium.validationMessage, /without an exponent/);
  premium.value = "50.5";
  premium.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  assert.equal(premium.checkValidity(), true);
  get("builder-start").value = get("builder-end").value = "2026-12-21";
  get("builder-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  await tick();
  assert.equal(submitted.body.definition.legs[0].strike, "SIGNED_DELTA=-0.5");
  assert.equal(submitted.body.definition.legs[1].strike, "PREMIUM=50.5");
});

test("saved absolute delta below one thousandth remains usable", async t => {
  const definition = template();
  definition.legs[0].strike = "DELTA=0.0000001";
  definition.legs[1].strike = "SIGNED_DELTA=+0.5";
  let submitted;
  const { dom, get } = await setup(t, async (path, body) => {
    submitted = { path, body };
    return { run: { run_id: "small-delta" } };
  }, [{ id: "saved", revision: 1, definition }]);
  get("builder-load").click();
  await tick();
  get("builder-edit").click();
  get("builder-start").value = get("builder-end").value = "2026-12-21";
  get("builder-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  await tick();
  assert.equal(submitted.body.definition.legs[0].strike, "DELTA=0.0000001");
  assert.equal(submitted.body.definition.legs[1].strike, "SIGNED_DELTA=0.5");
});

test("backtest dates accept 51 inclusive days and reject 52 or reversed dates", async t => {
  const requests = [];
  const { dom, get } = await setup(t, async (path, body) => {
    requests.push({ path, body });
    return { run: { run_id: "date-run" } };
  });
  const submit = async (start, end) => {
    get("builder-start").value = start;
    get("builder-end").value = end;
    get("builder-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
    await tick();
  };
  await submit("2026-11-01", "2026-12-21");
  assert.equal(requests.length, 1);
  await submit("2026-10-31", "2026-12-21");
  assert.equal(requests.length, 1);
  assert.match(get("builder-message").textContent, /51.*calendar days/i);
  await submit("2026-12-22", "2026-12-21");
  assert.equal(requests.length, 1);
  assert.match(get("builder-message").textContent, /start.*end/i);
});

test("saved strategies open in view mode and can be backtested without editing", async t => {
  const definition = template();
  definition.leg_links = [{
    leader: "leg-1", follower: "leg-2", follower_policy: "original", mode: "either_renew", max_renewals: 3,
  }];
  const saved = { id: "saved", revision: 1, definition };
  let submitted;
  const { dom, get, opened } = await setup(t, async (path, body) => {
    submitted = { path, body };
    return { run: { run_id: "view-run" } };
  }, [saved]);
  get("builder-load").click();
  await tick();
  assert.match(get("builder-editing").textContent, /Viewing saved strategy revision 1/);
  assert.equal(get("builder-fields").hidden, true);
  assert.equal(get("builder-fields").disabled, true);
  assert.equal(get("builder-summary").hidden, false);
  assert.equal(get("builder-summary").querySelector("input, select, button"), null);
  assert.equal(get("builder-edit").hidden, false);
  assert.equal(get("builder-save").hidden, true);
  assert.equal(get("builder-start").disabled, false);
  get("builder-start").value = get("builder-end").value = "2026-12-21";
  get("builder-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  await tick();
  assert.equal(submitted.path, "strategy-backtests");
  assert.deepEqual(submitted.body.definition, definition);
  assert.equal(opened(), "view-run");
  assert.equal(get("builder-fields").hidden, true);
  get("builder-edit").click();
  assert.equal(get("builder-fields").hidden, false);
  assert.equal(get("builder-summary").hidden, true);
  assert.equal(get("builder-name").disabled, false);
  const link = get("builder-links").querySelector(".builder-linked-pair");
  assert.equal(link.querySelectorAll("select")[2].disabled, true);
  assert.equal(link.querySelector('input[type="number"]').disabled, false);
});

test("leg entry shows an informational strike selection that follows edits", async t => {
  const definition = template();
  definition.legs[0].strike = "SIGNED_DELTA=0.5";
  definition.legs[0].exit.rules.push({ metric: "delta", comparison: "ge", value: 0.7, value_metric: null });
  let submitted;
  const { dom, get } = await setup(t, async (_path, body) => {
    submitted = body.definition;
    return { id: "saved", revision: 2, definition: submitted };
  }, [{ id: "saved", revision: 1, definition }]);
  get("builder-load").click();
  await tick();
  get("builder-edit").click();

  const leg = get("builder-legs").children[0];
  const entry = leg.querySelector(".builder-grid").children[0];
  const exit = leg.querySelector(".builder-grid").children[1];
  const fields = leg.querySelector(".strategy-form");
  const mode = fields.querySelectorAll("select")[2];
  const strike = fields.querySelector('input[type="number"]');
  assert.match(entry.textContent, /Strike selection: Closest signed delta 0\.5.*not an entry condition/);
  assert.equal(entry.querySelectorAll(".builder-rule").length, 0);
  assert.equal(exit.querySelectorAll(".builder-rule").length, 1);
  assert.equal(get("builder-save").disabled, true);

  mode.value = "delta";
  mode.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  strike.value = "0.6";
  strike.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  assert.match(entry.textContent, /Closest absolute delta 0\.6/);
  mode.value = "signed_delta";
  mode.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  assert.match(entry.textContent, /Closest signed delta 0\.5/);
  strike.value = "";
  strike.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  assert.match(entry.textContent, /enter a strike value/);
  strike.value = "-0.5";
  strike.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  assert.match(entry.textContent, /Closest signed delta -0\.5/);

  get("builder-save").click();
  get("builder-save-overwrite").click();
  await tick();
  assert.equal(submitted.legs[0].strike, "SIGNED_DELTA=-0.5");
  assert.deepEqual(submitted.legs[0].entry.rules, []);
  assert.deepEqual(submitted.legs[0].exit, definition.legs[0].exit);
});

test("editing saved absolute-delta legs suggests editable entry rules without changing saved rules", async t => {
  const definition = template();
  definition.legs = ["CE", "PE", "CE"].map((option_type, index) => ({
    ...definition.legs[0], id: `leg-${index + 1}`, option_type, strike: "DELTA=0.5",
    entry: index === 2 ? { operator: "all", rules: [
      { metric: "price", comparison: "gt", value: 100, value_metric: null },
    ] } : group(),
  }));
  let submitted;
  const { dom, get } = await setup(t, async (_path, body) => {
    submitted = body.definition;
    return { id: "saved", revision: 2, definition: submitted };
  }, [{ id: "saved", revision: 1, definition }]);
  get("builder-load").click();
  await tick();
  get("builder-edit").click();
  const entryFor = index => get("builder-legs").children[index].querySelector(".builder-grid").children[0];
  const rowFor = index => entryFor(index).querySelector(".builder-rule");
  assert.deepEqual([...rowFor(0).querySelectorAll("select")].slice(0, 2).map(select => select.value), ["delta", "nearest"]);
  assert.equal(rowFor(0).querySelector('input[type="number"]').value, "0.5");
  assert.deepEqual([...rowFor(1).querySelectorAll("select")].slice(0, 2).map(select => select.value), ["delta", "nearest"]);
  assert.equal(rowFor(1).querySelector('input[type="number"]').value, "-0.5");
  assert.equal(rowFor(0).querySelectorAll('input[type="number"]')[1].value, "0.05");
  assert.equal(rowFor(2).querySelector("select").value, "price");
  assert.equal(get("builder-save").disabled, false);
  assert.match(get("builder-message").textContent, /unsaved.*backtest/i);
  assert.deepEqual(definition.legs[0].entry.rules, []);

  const emptyHint = [...entryFor(0).querySelectorAll("small")].find(node => node.textContent.startsWith("No rules:"));
  assert.equal(emptyHint.hidden, true);
  [...rowFor(0).querySelectorAll("button")].find(button => button.textContent === "Remove condition").click();
  assert.equal(emptyHint.hidden, false);
  get("builder-cancel-edit").click();
  assert.equal(get("builder-fields").hidden, true);
  assert.deepEqual(definition.legs[1].entry.rules, []);
  get("builder-edit").click();
  const value = rowFor(0).querySelector('input[type="number"]');
  value.value = "0.6";
  value.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  get("builder-save").click();
  get("builder-save-overwrite").click();
  await tick();
  assert.deepEqual(submitted.legs[0].entry.rules, [
    { metric: "delta", comparison: "nearest", value: 0.6, value_metric: null, tolerance: 0.05 },
  ]);
  assert.deepEqual(submitted.legs[1].entry.rules, [
    { metric: "delta", comparison: "nearest", value: -0.5, value_metric: null, tolerance: 0.05 },
  ]);
  assert.deepEqual(submitted.legs[2].entry, definition.legs[2].entry);
});

test("nearest comparisons expose tolerance and survive saving and reopening", async t => {
  let saved;
  const { dom, get, setSaved } = await setup(t, async (_path, body) => {
    saved = { id: "nearest", revision: 1, definition: body.definition };
    return saved;
  });
  const overall = get("builder-overall").firstElementChild;
  [...overall.children].find(element => element.textContent === "Add condition").click();
  const row = overall.querySelector(".builder-rule");
  const comparison = row.querySelectorAll("select")[1];
  const tolerance = row.querySelectorAll('input[type="number"]')[1];
  assert.equal(tolerance.disabled, true);
  comparison.value = "nearest";
  comparison.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  assert.equal(tolerance.disabled, false);
  assert.equal(tolerance.closest("label").firstChild.textContent, "Tolerance (metric units)");
  const metric = row.querySelector("select");
  metric.value = "time";
  metric.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  assert.equal(tolerance.closest("label").firstChild.textContent, "Tolerance (minutes)");
  metric.value = "price";
  metric.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
  row.querySelector('input[type="number"]').value = "100";
  tolerance.value = "2";
  tolerance.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  get("builder-save").click();
  await tick();
  assert.deepEqual(saved.definition.entry.rules[0],
    { metric: "price", comparison: "nearest", value: 100, value_metric: null, tolerance: 2 });
  setSaved([saved]);
  get("builder-load").click();
  await tick();
  assert.match(get("builder-summary").textContent, /Price nearest to 100 \(tolerance 2\)/);
  get("builder-edit").click();
  assert.equal(get("builder-overall").querySelector(".builder-rule").querySelectorAll('input[type="number"]')[1].value, "2");
});

test("saved summary shows effective risks, delta exits and linked renewal without unused controls", async t => {
  const definition = template();
  definition.name = "<strong>Delta pair</strong>";
  definition.daily_loss = definition.daily_target = definition.fee_per_order = definition.slippage_bps = 0;
  definition.legs = ["CE", "PE"].map((option_type, index) => ({
    id: `leg-${index + 1}`, side: "sell", option_type, strike: "DELTA=0.5", lots: 1, expiry: null,
    entry: group(), exit: { operator: "all", rules: [
      { metric: "delta", comparison: index ? "le" : "ge", value: index ? -0.7 : 0.7, value_metric: null },
    ] },
  }));
  definition.leg_links = [{
    leader: "leg-1", follower: "leg-2", follower_policy: "original", mode: "either_renew", max_renewals: 3,
  }];
  const { get } = await setup(t, async () => {}, [{ id: "pair", revision: 1, definition }]);
  get("builder-load").click();
  await tick();
  const summary = get("builder-summary");
  assert.match(summary.textContent, /<strong>Delta pair<\/strong>/);
  assert.equal(summary.querySelector("strong strong"), null);
  assert.match(summary.textContent, /Daily loss limitOff \(0 INR\)/);
  assert.match(summary.textContent, /Daily profit targetOff \(0 INR\)/);
  assert.match(summary.textContent, /Fee per fill0 INR/);
  assert.match(summary.textContent, /Adverse slippage0 bps/);
  assert.match(summary.textContent, /Closest absolute delta 0.5/);
  assert.match(summary.textContent, /Delta >= 0.7/);
  assert.match(summary.textContent, /Delta <= -0.7/);
  assert.match(summary.textContent, /Either leg exits both; renew the pair/);
  assert.match(summary.textContent, /Maximum pair renewals per session3/);
  assert.doesNotMatch(summary.textContent, /Automatic renewal|Replacement settings|Add condition|Overall entry conditions/);
  assert.match(summary.textContent, /Unlisted entry conditions do not restrict entry/);
  assert.equal(get("builder-fields").hidden, true);
  get("builder-edit").click();
  assert.equal(get("builder-summary").hidden, true);
  assert.equal(get("builder-fields").hidden, false);
  assert.equal(get("builder-legs").children[0].querySelectorAll('input[type="checkbox"]').length, 2);
});

test("saved summary preserves nested rules, replacement stages, link policy and ignored exits", async t => {
  const definition = template();
  definition.exit_mode = "leg";
  definition.remaining_action = "close_all";
  definition.exit = { operator: "all", rules: [
    { metric: "pnl", comparison: "le", value: -100, value_metric: null },
  ] };
  definition.legs[0].entry = { operator: "all", rules: [{
    operator: "any", rules: [
      { metric: "price", comparison: "gt", value: null, value_metric: "ema9" },
      { metric: "time", comparison: "ge", value: "10:00", value_metric: null },
    ],
  }] };
  const stage = { ...definition.legs[0] };
  delete stage.id;
  definition.legs[0].replacement_chain = {
    max_stages: 3, stages: [{ ...stage, side: "buy", strike: 25000, max_entries: 2 }],
  };
  definition.legs[1].auto_renew = { max_renewals: 2 };
  definition.leg_links = [{ leader: "leg-2", follower: "leg-1", follower_policy: "next" }];
  const { get } = await setup(t, async () => {}, [{ id: "nested", revision: 1, definition }]);
  get("builder-load").click();
  await tick();
  const text = get("builder-summary").textContent;
  assert.match(text, /Overall exit conditions \(ignored in Leg-wise mode\)/);
  assert.match(text, /P&L <= -100/);
  assert.match(text, /Match ALLMatch ANY/);
  assert.match(text, /Price > EMA9/);
  assert.match(text, /Time >= 10:00/);
  assert.match(text, /Replacement stages \(maximum 3\)/);
  assert.match(text, /Maximum entries per session2/);
  assert.match(text, /Automatic renewalUp to 2 renewals per session/);
  assert.match(text, /Close all stops further entries after a leg exit/);
  assert.match(text, /Trigger legleg-2Follower legleg-1/);
  assert.match(text, /Follower settingsNext replacement or renewal/);
  assert.match(text, /renewal blocked by Close all/);
  assert.ok(get("builder-summary").querySelectorAll("ul ul").length > 0);
});

test("saved summary identifies linked exit mode that prevents individual renewal", async t => {
  const definition = template();
  definition.legs[0].auto_renew = { max_renewals: 2 };
  definition.leg_links = [{
    leader: "leg-1", follower: "leg-2", follower_policy: "original", mode: "either_exit",
  }];
  const { get } = await setup(t, async () => {}, [{ id: "stop-pair", revision: 1, definition }]);
  get("builder-load").click();
  await tick();
  const text = get("builder-summary").textContent;
  assert.match(text, /Automatic renewalUp to 2 renewals per session/);
  assert.match(text, /After either linked leg exits, this pair does not renew or replace legs/);
  assert.match(text, /Either leg exits both; do not renew/);
});

test("saved edits enable save only for changed definitions, including added and removed rules", async t => {
  const saved = { id: "saved", revision: 1, definition: template() };
  const { dom, get } = await setup(t, async () => { throw new Error("Unexpected save"); }, [saved]);
  get("builder-load").click();
  await tick();
  get("builder-edit").click();
  assert.equal(get("builder-save").disabled, true);

  const change = (element, value) => {
    element.value = value;
    element.dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  };
  change(get("builder-start"), "2026-12-01");
  assert.equal(get("builder-save").disabled, true);
  change(get("builder-name"), "Changed");
  assert.equal(get("builder-save").disabled, false);
  change(get("builder-name"), "Example spread");
  assert.equal(get("builder-save").disabled, true);

  const conditionGroup = get("builder-overall").firstElementChild;
  [...conditionGroup.children].find(element => element.textContent === "Add condition").click();
  await tick();
  assert.equal(get("builder-save").disabled, false);
  [...conditionGroup.querySelectorAll("button")].find(element => element.textContent === "Remove condition").click();
  await tick();
  assert.equal(get("builder-save").disabled, true);

  get("builder-add-leg").click();
  await tick();
  assert.equal(get("builder-save").disabled, false);
  const newLeg = get("builder-legs").lastElementChild;
  [...newLeg.querySelectorAll("button")].find(element => element.textContent === "Remove leg").click();
  await tick();
  assert.equal(get("builder-save").disabled, true);
});

test("save dialog cancellation keeps edits and in-flight failure allows retry", async t => {
  const saved = { id: "saved", revision: 1, definition: template() };
  let reject, requests = 0;
  const { dom, get } = await setup(t, () => {
    requests++;
    return new Promise((_resolve, fail) => { reject = fail; });
  }, [saved]);
  get("builder-load").click();
  await tick();
  get("builder-edit").click();
  get("builder-name").value = "Changed";
  get("builder-name").dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  get("builder-save").click();
  assert.equal(get("builder-save-dialog").open, true);
  get("builder-save-dialog-cancel").click();
  assert.equal(get("builder-save-dialog").open, false);
  assert.equal(get("builder-name").value, "Changed");
  assert.equal(get("builder-save").disabled, false);

  get("builder-save").click();
  get("builder-save-overwrite").click();
  assert.equal(requests, 1);
  assert.equal(get("builder-save-copy").disabled, true);
  assert.equal(get("builder-save-dialog-cancel").disabled, true);
  const escape = new dom.window.Event("cancel", { cancelable: true });
  get("builder-save-dialog").dispatchEvent(escape);
  assert.equal(escape.defaultPrevented, true);
  reject(new Error("Connection interrupted"));
  await tick();
  assert.equal(get("builder-save-dialog").open, true);
  assert.equal(get("builder-save-overwrite").disabled, false);
  assert.match(get("builder-save-error").textContent, /Connection interrupted/);
  assert.equal(get("builder-name").value, "Changed");
  get("builder-save-dialog-cancel").click();
});

test("save as new requires a distinct name and leaves the original strategy unchanged", async t => {
  const original = { id: "original", revision: 3, definition: template() };
  const requests = [];
  const { dom, get, setSaved } = await setup(t, async (_path, body) => {
    requests.push(body);
    return { id: "copy", revision: 1, definition: body.definition };
  }, [original]);
  get("builder-load").click();
  await tick();
  get("builder-edit").click();
  get("builder-daily_loss").value = "1400";
  get("builder-daily_loss").dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  get("builder-save").click();
  assert.equal(get("builder-save-dialog").open, true);
  get("builder-save-copy").click();
  await tick();
  assert.equal(requests.length, 0);
  assert.match(get("builder-save-error").textContent, /name that is not already used/);
  get("builder-save-copy-name").value = "   ";
  get("builder-save-copy").click();
  assert.match(get("builder-save-error").textContent, /Enter a new strategy name/);
  get("builder-save-copy-name").value = "New strategy";
  get("builder-save-copy").click();
  await tick();
  assert.equal(requests.length, 1);
  assert.equal(requests[0].strategy_id, null);
  assert.equal(requests[0].revision, 0);
  assert.equal(requests[0].definition.name, "New strategy");
  assert.equal(requests[0].definition.daily_loss, 1400);
  assert.equal(original.definition.name, "Example spread");
  assert.equal(original.revision, 3);
  assert.equal(get("builder-fields").hidden, true);
  assert.equal(get("builder-save-dialog").open, false);
  assert.deepEqual([...get("builder-saved").options].map(option => option.value), ["original", "copy"]);
  get("builder-edit").click();
  assert.equal(get("builder-name").value, "New strategy");
  assert.equal(get("builder-save").disabled, true);
  get("builder-cancel-edit").click();
  setSaved([original, { id: "copy", revision: 1, definition: requests[0].definition }]);
  get("builder-saved").value = "original";
  get("builder-load").click();
  await tick();
  assert.equal(get("builder-name").value, "Example spread");
});

test("cancel edits restores the loaded revision and overwrite updates the original", async t => {
  const saved = { id: "saved", revision: 2, definition: template() };
  let submitted;
  const { dom, get } = await setup(t, async (_path, body) => {
    submitted = body;
    return { id: "saved", revision: 3, definition: body.definition };
  }, [saved]);
  get("builder-load").click();
  await tick();
  get("builder-edit").click();
  get("builder-name").value = "Changed name";
  get("builder-name").dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  dom.window.confirm = () => false;
  get("builder-cancel-edit").click();
  assert.equal(get("builder-name").value, "Changed name");
  assert.equal(get("builder-name").disabled, false);
  dom.window.confirm = () => true;
  get("builder-cancel-edit").click();
  assert.equal(get("builder-name").value, "Example spread");
  assert.equal(get("builder-fields").hidden, true);
  get("builder-edit").click();
  get("builder-name").value = "Changed name";
  get("builder-name").dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  assert.equal(get("builder-save").textContent, "Save changes");
  get("builder-save").click();
  get("builder-save-overwrite").click();
  await tick();
  assert.equal(submitted.strategy_id, "saved");
  assert.equal(submitted.revision, 2);
  assert.equal(submitted.definition.name, "Changed name");
  assert.match(get("builder-editing").textContent, /Viewing saved strategy revision 3/);
  assert.equal(get("builder-fields").hidden, true);
});

test("saved revisions load fresh and failed saves retain unsaved edits", async t => {
  const definition = template();
  const saved = { id: "saved", revision: 1, definition };
  let submitted;
  const { dom, get, setSaved } = await setup(t, async (path, body) => {
    submitted = body;
    throw new Error("Strategy changed in another editor");
  }, [saved]);
  get("builder-load").click();
  await tick();
  get("builder-edit").click();
  get("builder-name").value = "My unsaved edits";
  get("builder-name").dispatchEvent(new dom.window.Event("input", { bubbles: true }));
  get("builder-save").click();
  get("builder-save-overwrite").click();
  await tick();
  assert.equal(submitted.revision, 1);
  assert.equal(get("builder-name").value, "My unsaved edits");
  assert.match(get("builder-message").textContent, /failed.*another editor/);
  assert.equal(get("builder-save-dialog").open, true);
  assert.match(get("builder-save-error").textContent, /failed.*another editor/);
  get("builder-save-dialog-cancel").click();
  setSaved([{ ...saved, revision: 2, definition: { ...definition, name: "Updated on disk" } }]);
  get("builder-load").click();
  await tick();
  assert.equal(get("builder-name").value, "Updated on disk");
  assert.match(get("builder-editing").textContent, /revision 2/);
});

test("adding/removing legs preserves edited conditions and reset never deletes saved data", async t => {
  const calls = [];
  const { get } = await setup(t, async (...args) => { calls.push(args); });
  get("builder-name").value = "Draft before adding";
  get("builder-add-leg").click();
  assert.equal(get("builder-legs").children.length, 3);
  assert.equal(get("builder-name").value, "Draft before adding");
  const first = get("builder-legs").children[0];
  [...first.querySelectorAll("button")].find(button => button.textContent === "Remove leg").click();
  assert.equal(get("builder-legs").children.length, 2);
  assert.equal(get("builder-name").value, "Draft before adding");
  get("builder-reset").click();
  assert.equal(get("builder-name").value, "Example spread");
  assert.equal(get("builder-legs").children.length, 2);
  assert.deepEqual(calls, []);
});

test("in-flight commands disable edits and an uncertain backtest response never reports a successful run", async t => {
  let reject;
  const { dom, get, opened } = await setup(t, () => new Promise((resolve, failure) => { reject = failure; }));
  get("builder-start").value = get("builder-end").value = "2026-12-21";
  get("builder-form").dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
  assert.equal(get("builder-fields").disabled, true);
  assert.equal(get("builder-reset").disabled, true);
  reject(new Error("Connection interrupted"));
  await tick();
  assert.equal(get("builder-fields").disabled, false);
  assert.equal(opened(), undefined);
  assert.match(get("builder-message").textContent, /failed.*Connection interrupted/);
  assert.match(get("builder-message").textContent, /Check saved strategies\/runs before retrying/);
});

test("builder omits the Markdown loader while keeping presets and the draft available", async t => {
  const calls = [];
  const { get, opened } = await setup(t, async (...args) => { calls.push(args); });
  get("builder-name").value = "My unsaved options draft";
  assert.equal(get("builder-reference-load"), null);
  assert.equal(get("builder-reference"), null);
  assert.equal(get("builder-reference-open"), null);
  assert.equal(get("builder-preset").options.length, 7);
  assert.equal(get("builder-preset-load").disabled, false);
  assert.equal(get("builder-name").value, "My unsaved options draft");
  assert.equal(get("builder-legs").children.length, 2);
  assert.equal(opened(), undefined);
  assert.deepEqual(calls, []);
});
