import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

test("replay shows paginated results and clears them after a failed request", async () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  globalThis.document = dom.window.document;
  globalThis.window = dom.window;
  const mocks = {
    "/static/shared.js": `
      export const $ = id => document.getElementById(id);
      export const api = (...args) => globalThis.regimeApi(...args);
      export const fillSymbols = (select, values) => {
        select.replaceChildren(...values.map(value => {
          const option = document.createElement("option"); option.value = value; option.textContent = value; return option;
        }));
      };`,
    "/static/data-table.js": `
      export const paginateTable = (table, options) => {
        globalThis.regimeTables[table.id] = options.data;
        table.textContent = "results";
      };`,
  };
  globalThis.regimeTables = {};
  let initialParams;
  const horizon = { directional_samples: 1, mean_signed_return_pct: 1, mean_favorable_excursion_pct: 2,
    mean_adverse_excursion_pct: 0.5, neutral_samples: 0, neutral_breakout_rate: null };
  globalThis.regimeApi = async (path, params) => {
    if (path === "market-regime-symbols") return ["NSE:OTHER-EQ", "NSE:NIFTY50-INDEX"];
    if (path === "market-regime-expiries") return { futures: ["2026-12-29"], options: ["2026-12-31"] };
    initialParams = params;
    return {
    symbol: "NSE:OTHER-EQ", interval: Number(params.interval),
    availability: { checked_at: "2026-12-24T00:00:00+00:00", days: [{
      date: "2026-12-24", status: "partial", usable: 1, total: 2, skipped: 1,
      missing_required: [{ label: "Prices", count: 1, examples: ["Missing 09:16"] }],
      missing_optional: [{ label: "VIX", count: 2, examples: ["No VIX"] }],
    }] },
    rows: [{
      as_of: "2026-12-24T09:20:00+05:30", candidate: "UNCERTAIN", direction: "UNCERTAIN",
      direction_status: "INVALID", volatility: "UNKNOWN", research_signal: false,
      indicators: {}, optional_context: { futures_vwap: 101, futures_close: 102,
        futures_contract: "FUT", pcr: 1.2, pcr_change: 0.1, pcr_expiry: "2026-12-29",
        pcr_coverage: "unverified" }, reasons: ["Missing candles"],
    }],
    benchmark: { split_reason: "Insufficient months", limitations: ["Research only"],
      partitions: [{ name: "all", months: ["2026-12"], days: 1, skipped_days: 0,
        variants: [{ name: "V1", valid_periods: 1, confirmed_periods: 1, coverage: 1,
          research_signals: 1, direction_changes: 0, mean_confirmed_duration_minutes: 30,
          vwap_periods: 1, vix_percentile_periods: 0, pcr_periods: 1,
          horizons: { 15: horizon, 30: horizon, 60: horizon } }] }] },
    };
  };
  try {
    let source = readFileSync(new URL("../regime.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) {
      source = source.replace(`"${path}"`, `"data:text/javascript;base64,${Buffer.from(mock).toString("base64")}"`);
    }
    const module = await import(`data:text/javascript;base64,${Buffer.from(source).toString("base64")}`);
    module.initRegime();
    await new Promise(resolve => setTimeout(resolve, 0));
    document.getElementById("regime-interval").value = "30";
    document.getElementById("regime-start").value = "2026-12-24";
    document.getElementById("regime-end").value = "2026-12-24";
    document.getElementById("regime-end").dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.deepEqual([...document.getElementById("regime-futures-expiry").options].map(option => option.value),
      ["", "2026-12-29"]);
    assert.deepEqual([...document.getElementById("regime-option-expiry").options].map(option => option.value),
      ["", "2026-12-31"]);
    const form = document.getElementById("regime-form");
    form.dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal("futures_expiry" in initialParams, false);
    assert.equal("option_expiry" in initialParams, false);
    assert.equal(globalThis.regimeTables["regime-table"][0].reasons, "Missing candles");
    assert.equal(globalThis.regimeTables["regime-table"][0].futures_vwap, "101.00");
    assert.equal(globalThis.regimeTables["regime-table"][0].pcr, "1.20");
    assert.match(globalThis.regimeTables["regime-benchmark-table"][0].horizons, /15m: n=1/);
    assert.match(document.getElementById("regime-benchmark-message").textContent, /Insufficient months/);
    assert.match(globalThis.regimeTables["regime-availability-table"][0].required, /Missing 09:16/);
    assert.match(globalThis.regimeTables["regime-availability-table"][0].optional, /No VIX/);
    assert.match(document.getElementById("regime-message").textContent, /1 interval\(s\) skipped/);
    assert.equal(document.getElementById("regime-table").textContent, "results");
    assert.equal(document.getElementById("export-regime").disabled, false);

    let requestedMode, expiryParams;
    globalThis.regimeApi = async (path, params) => {
      requestedMode = params.mode;
      expiryParams = params;
      return { symbol: "NSE:OTHER-EQ", interval: 30, rows: [],
        availability: { checked_at: "2026-12-24T00:00:00+00:00", days: [] } };
    };
    document.getElementById("regime-futures-expiry").value = "2026-12-29";
    document.getElementById("regime-option-expiry").value = "2026-12-31";
    document.getElementById("check-regime").click();
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(requestedMode, "check");
    assert.equal(expiryParams.futures_expiry, "2026-12-29");
    assert.equal(expiryParams.option_expiry, "2026-12-31");
    assert.equal(document.getElementById("regime-table").textContent, "");
    assert.equal(document.getElementById("regime-benchmark-table").textContent, "");
    document.getElementById("saved-regime").click();
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(requestedMode, "saved");
    assert.match(document.getElementById("regime-message").textContent, /may be out of date/);

    globalThis.regimeApi = async () => { throw new Error("Missing history"); };
    form.dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(document.getElementById("regime-table").textContent, "");
    assert.equal(document.getElementById("regime-availability-table").textContent, "");
    assert.equal(document.getElementById("export-regime").disabled, true);
    assert.match(document.getElementById("regime-message").textContent, /Missing history/);
    assert.equal(document.getElementById("run-regime").disabled, false);

    let finishOld, finishNew;
    globalThis.regimeApi = () => new Promise(resolve => {
      if (!finishOld) finishOld = resolve;
      else finishNew = resolve;
    });
    const end = document.getElementById("regime-end");
    end.value = "2026-12-25";
    end.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    end.value = "2026-12-28";
    end.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    assert.equal(document.getElementById("run-regime").disabled, true);
    finishNew({ futures: ["2027-01-05"], options: [] });
    await new Promise(resolve => setTimeout(resolve, 0));
    finishOld({ futures: ["2026-12-29"], options: ["2026-12-31"] });
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.deepEqual([...document.getElementById("regime-futures-expiry").options].map(option => option.value),
      ["", "2027-01-05"]);
    assert.equal(document.getElementById("run-regime").disabled, false);

    globalThis.regimeApi = async () => { throw new Error("Server unavailable"); };
    end.dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.match(document.getElementById("regime-expiry-message").textContent, /Server unavailable/);
    assert.equal(document.getElementById("run-regime").disabled, false);

    let finish;
    globalThis.regimeApi = () => new Promise(resolve => { finish = resolve; });
    form.dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
    document.getElementById("regime-interval").dispatchEvent(new dom.window.Event("change", { bubbles: true }));
    finish({ symbol: "NSE:OTHER-EQ", interval: 30, rows: [] });
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(document.getElementById("regime-message").textContent, "");
    assert.equal(document.getElementById("export-regime").disabled, true);

    let optionalRequests = 0, spotParams;
    globalThis.regimeApi = async (path, params) => {
      if (path === "market-regime-expiries") optionalRequests++;
      else {
        spotParams = params;
        return { rows: [], availability: { days: [] } };
      }
    };
    await module.loadRegimeReference({ symbol: "NSE:NIFTY50-INDEX", interval: "5", spot_only: "1" });
    assert.equal(document.getElementById("regime-symbol").value, "NSE:NIFTY50-INDEX");
    assert.equal(document.getElementById("regime-interval").value, "5");
    assert.equal(document.getElementById("regime-context").value, "spot");
    assert.equal(document.getElementById("regime-start").value, "2026-12-24");
    assert.equal(document.getElementById("regime-futures-expiry").disabled, true);
    assert.match(document.getElementById("regime-message").textContent, /Select historical dates/);
    assert.equal(spotParams, undefined);
    form.dispatchEvent(new dom.window.Event("submit", { cancelable: true }));
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(optionalRequests, 0);
    assert.equal(spotParams.spot_only, "1");
    assert.equal("futures_expiry" in spotParams, false);
    assert.equal("option_expiry" in spotParams, false);
    await assert.rejects(module.loadRegimeReference({ symbol: "NSE:MISSING-INDEX", interval: "5" }),
      /NIFTY is not available/);
    assert.equal(document.getElementById("regime-symbol").value, "NSE:NIFTY50-INDEX");
  } finally {
    delete globalThis.regimeApi;
    delete globalThis.regimeTables;
    delete globalThis.document;
    delete globalThis.window;
    dom.window.close();
  }
});
