import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const moduleUrl = source => `data:text/javascript;base64,${Buffer.from(source).toString("base64")}`;
const defaultSettings = {
  enable_non_expired_expiries: false, retry_missing_greeks: false, force_retry_missing_greeks: false,
};
const mocks = {
  "/static/shared.js": `
    export const $ = id => document.getElementById(id);
    export const api = (...args) => globalThis.downloaderTest.api(...args);
    export const post = (...args) => globalThis.downloaderTest.post(...args);
    export const fillSymbols = () => {};
  `,
  "/static/chain.js": "export const loadSymbols = async () => {};",
  "/static/expiry-plan.js": "export const updateExpiryPlan = () => {};",
  "/static/download-tables.js": `
    export const createDownloadTables = (action, select) => {
      globalThis.downloaderTest.action = action;
      globalThis.downloaderTest.select = select;
      return {
        jobs() {}, availability(rows) { globalThis.downloaderTest.availabilityRows = rows; }, brokerCalls() {},
      };
    };
    export const createContractEvents = () => () => {};
    export const createMissingDataDetails = () => job => globalThis.downloaderTest.missingJobs?.push(job);
  `,
};

test("India VIX uses history-only availability and disables option controls", async () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  globalThis.document = dom.window.document;
  const requests = [];
  globalThis.downloaderTest = {
    api: async (path, params) => {
      if (path === "download-settings") {
        return { settings: { ...defaultSettings, retry_missing_greeks: true, force_retry_missing_greeks: true } };
      }
      if (path === "availability") {
        assert.equal(params.greek_strikes_each_side, "0");
        return { state: "complete", history_only: true, days: [
          { day: "2020-01-02", underlying: true }, { day: "2020-01-03", underlying: false },
        ] };
      }
      return [];
    },
    post: async (path, body) => { requests.push({ path, body }); return { id: 1, state: "queued" }; },
  };
  try {
    const select = document.getElementById("download-symbol");
    select.add(new dom.window.Option("NIFTY", "NIFTY"));
    select.add(new dom.window.Option("India VIX", "NSE:INDIAVIX-INDEX"));
    let source = readFileSync(new URL("../downloader.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) source = source.replace(`"${path}"`, `"${moduleUrl(mock)}"`);
    source = source.replace('"/static/job-view.js"', `"${new URL("../job-view.js", import.meta.url).href}"`);
    const { loadHolidays } = await import(`${moduleUrl(source)}#vix-history-only`);
    await loadHolidays();
    document.getElementById("download-start").value = "2020-01-02";
    document.getElementById("download-end").value = "2020-01-03";
    document.getElementById("availability-strikes").value = "-1";
    select.value = "NSE:INDIAVIX-INDEX";
    select.dispatchEvent(new dom.window.Event("input"));

    for (const id of ["retry-missing-greeks", "force-retry-greeks", "availability-strikes"]) {
      assert.equal(document.getElementById(id).disabled, true);
    }
    assert.match(document.getElementById("download-symbol-note").textContent, /index candles only/i);
    await document.getElementById("check-availability").onclick();
    assert.deepEqual(globalThis.downloaderTest.availabilityRows.map(row => row.availabilityStatus),
      ["Candles saved", "No candles saved"]);
    assert.match(document.getElementById("availability-message").textContent, /does not guarantee complete/i);
    await document.getElementById("download-form").onsubmit({ preventDefault() {} });
    assert.equal(requests[0].body.retry_missing_greeks, false);
    assert.equal(requests[0].body.force_retry_missing_greeks, false);

    select.value = "NIFTY";
    select.dispatchEvent(new dom.window.Event("input"));
    assert.equal(document.getElementById("retry-missing-greeks").disabled, false);
    assert.equal(document.getElementById("retry-missing-greeks").checked, true);
    assert.equal(document.getElementById("availability-strikes").disabled, false);
  } finally {
    delete globalThis.downloaderTest;
    delete globalThis.document;
    dom.window.close();
  }
});

for (const outcome of ["complete", "error"]) {
  test(`availability ${outcome} does not replace a paused queue message`, async () => {
    const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
    const dom = new JSDOM(html, { url: "http://localhost" });
    globalThis.document = dom.window.document;
    let resolveAvailability, rejectAvailability;
    const availability = new Promise((resolve, reject) => {
      resolveAvailability = resolve;
      rejectAvailability = reject;
    });
    globalThis.downloaderTest = {
      api: path => path === "availability" ? availability :
        Promise.resolve(path === "download-settings" ? { settings: defaultSettings } : []),
      post: async () => ({ id: 1, state: "paused" }),
    };
    try {
      const select = document.getElementById("download-symbol");
      select.add(new dom.window.Option("NIFTY", "NIFTY"));
      let source = readFileSync(new URL("../downloader.js", import.meta.url), "utf8");
      for (const [path, mock] of Object.entries(mocks)) source = source.replace(`"${path}"`, `"${moduleUrl(mock)}"`);
      source = source.replace('"/static/job-view.js"', `"${new URL("../job-view.js", import.meta.url).href}"`);
      await import(`${moduleUrl(source)}#${outcome}`);

      const checking = document.getElementById("check-availability").onclick();
      await document.getElementById("download-form").onsubmit({ preventDefault() {} });
      if (outcome === "complete") resolveAvailability({ state: "complete", days: [] });
      else rejectAvailability(new Error("Availability failed"));
      await checking;

      assert.match(document.getElementById("download-message").textContent, /paused.*resume/i);
      assert.match(document.getElementById("availability-message").textContent,
        outcome === "complete" ? /Greek counts/ : /Availability failed/);
    } finally {
      delete globalThis.downloaderTest;
      delete globalThis.document;
      dom.window.close();
    }
  });
}

test("viewer loads retry defaults from download config", async () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  globalThis.document = dom.window.document;
  globalThis.downloaderTest = {
    api: async path => path === "holidays" ? [] : {
      settings: { ...defaultSettings, retry_missing_greeks: true, force_retry_missing_greeks: true },
    },
    post: async () => ({}),
  };
  try {
    let source = readFileSync(new URL("../downloader.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) source = source.replace(`"${path}"`, `"${moduleUrl(mock)}"`);
    source = source.replace('"/static/job-view.js"', `"${new URL("../job-view.js", import.meta.url).href}"`);
    const { loadHolidays } = await import(`${moduleUrl(source)}#download-defaults`);
    await loadHolidays();
    assert.equal(document.getElementById("retry-missing-greeks").checked, true);
    assert.equal(document.getElementById("force-retry-greeks").checked, true);
    assert.equal(document.getElementById("queue-download").disabled, false);
  } finally {
    delete globalThis.downloaderTest;
    delete globalThis.document;
    dom.window.close();
  }
});

test("updated defaults preserve unrelated retry choices and enforce their dependency", async () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  globalThis.document = dom.window.document;
  globalThis.downloaderTest = { api: async () => [], post: async () => ({}) };
  try {
    let source = readFileSync(new URL("../downloader.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) source = source.replace(`"${path}"`, `"${moduleUrl(mock)}"`);
    source = source.replace('"/static/job-view.js"', `"${new URL("../job-view.js", import.meta.url).href}"`);
    const { updateRetryDefaults } = await import(`${moduleUrl(source)}#updated-defaults`);
    const retry = document.getElementById("retry-missing-greeks");
    const force = document.getElementById("force-retry-greeks");
    retry.checked = true;
    force.checked = true;
    updateRetryDefaults(
      { retry_missing_greeks: false, force_retry_missing_greeks: false },
      { retry_missing_greeks: true, force_retry_missing_greeks: false },
    );
    assert.equal(force.checked, true);
    updateRetryDefaults(
      { retry_missing_greeks: true, force_retry_missing_greeks: false },
      { retry_missing_greeks: false, force_retry_missing_greeks: false },
    );
    assert.equal(retry.checked, false);
    assert.equal(force.checked, false);
  } finally {
    delete globalThis.downloaderTest;
    delete globalThis.document;
    dom.window.close();
  }
});

test("changing active-expiry settings invalidates displayed and in-flight availability", async () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  globalThis.document = dom.window.document;
  let resolvePending, requests = 0;
  globalThis.downloaderTest = {
    api: path => {
      if (path !== "availability") return Promise.resolve([]);
      requests++;
      return requests === 1 ? Promise.resolve({ state: "complete", days: [] }) :
        new Promise(resolve => { resolvePending = resolve; });
    },
    post: async () => ({}),
  };
  try {
    const select = document.getElementById("download-symbol");
    select.add(new dom.window.Option("NIFTY", "NIFTY"));
    let source = readFileSync(new URL("../downloader.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) source = source.replace(`"${path}"`, `"${moduleUrl(mock)}"`);
    source = source.replace('"/static/job-view.js"', `"${new URL("../job-view.js", import.meta.url).href}"`);
    const { applyDownloadSettings } = await import(`${moduleUrl(source)}#availability-settings`);
    const previous = { enable_non_expired_expiries: false, retry_missing_greeks: false,
      force_retry_missing_greeks: false };
    const changed = { ...previous, enable_non_expired_expiries: true };

    await document.getElementById("check-availability").onclick();
    assert.equal(document.getElementById("availability").hidden, false);
    applyDownloadSettings(previous, { ...previous });
    assert.equal(document.getElementById("availability").hidden, false);
    applyDownloadSettings(previous, changed);
    assert.equal(document.getElementById("availability").hidden, true);
    assert.match(document.getElementById("availability-message").textContent, /check availability again/i);

    const pending = document.getElementById("check-availability").onclick();
    applyDownloadSettings(changed, previous);
    resolvePending({ state: "complete", days: [] });
    await pending;
    assert.equal(document.getElementById("availability").hidden, true);
    assert.match(document.getElementById("availability-message").textContent, /check availability again/i);
  } finally {
    delete globalThis.downloaderTest;
    delete globalThis.document;
    dom.window.close();
  }
});

test("external settings changes refresh defaults and invalidate availability before queueing", async () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  globalThis.document = dom.window.document;
  let settings = { ...defaultSettings };
  const requests = [];
  globalThis.downloaderTest = {
    api: async path => path === "download-settings" ? { settings: { ...settings } } :
      path === "availability" ? { state: "complete", days: [] } : [],
    post: async (path, body) => { requests.push({ path, body }); return { id: 1, state: "queued" }; },
  };
  try {
    const select = document.getElementById("download-symbol");
    select.add(new dom.window.Option("NIFTY", "NIFTY"));
    let source = readFileSync(new URL("../downloader.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) source = source.replace(`"${path}"`, `"${moduleUrl(mock)}"`);
    source = source.replace('"/static/job-view.js"', `"${new URL("../job-view.js", import.meta.url).href}"`);
    const { loadHolidays, refreshJobs } = await import(`${moduleUrl(source)}#external-settings`);
    await loadHolidays();
    document.getElementById("download-start").value = "2026-12-01";
    document.getElementById("download-end").value = "2026-12-02";
    await document.getElementById("check-availability").onclick();
    assert.equal(document.getElementById("availability").hidden, false);
    settings = { ...settings, enable_non_expired_expiries: true, retry_missing_greeks: true };
    await refreshJobs();
    assert.equal(document.getElementById("availability").hidden, true);
    assert.match(document.getElementById("availability-message").textContent, /check availability again/i);
    const retry = document.getElementById("retry-missing-greeks");
    assert.equal(retry.checked, true);

    retry.checked = false;
    await refreshJobs();
    assert.equal(retry.checked, false);
    settings = { ...settings, force_retry_missing_greeks: true };
    await document.getElementById("download-form").onsubmit({ preventDefault() {} });
    assert.equal(requests[0].body.retry_missing_greeks, true);
    assert.equal(requests[0].body.force_retry_missing_greeks, true);
  } finally {
    delete globalThis.downloaderTest;
    delete globalThis.document;
    dom.window.close();
  }
});

test("an older settings response cannot undo a save in this tab", async () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  globalThis.document = dom.window.document;
  let settings = { ...defaultSettings }, resolveOld;
  globalThis.downloaderTest = {
    api: path => {
      if (path !== "download-settings") return Promise.resolve([]);
      if (!resolveOld) return new Promise(resolve => { resolveOld = resolve; });
      return Promise.resolve({ settings: { ...settings } });
    },
    post: async () => ({}),
  };
  try {
    let source = readFileSync(new URL("../downloader.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) source = source.replace(`"${path}"`, `"${moduleUrl(mock)}"`);
    source = source.replace('"/static/job-view.js"', `"${new URL("../job-view.js", import.meta.url).href}"`);
    const { applyDownloadSettings, refreshJobs } = await import(`${moduleUrl(source)}#stale-settings-response`);
    const refresh = refreshJobs();
    await Promise.resolve();
    settings = { ...settings, retry_missing_greeks: true };
    applyDownloadSettings(defaultSettings, settings);
    resolveOld({ settings: { ...defaultSettings } });
    await refresh;
    assert.equal(document.getElementById("retry-missing-greeks").checked, true);
  } finally {
    delete globalThis.downloaderTest;
    delete globalThis.document;
    dom.window.close();
  }
});

test("queueing reports a settings refresh failure instead of submitting stale values", async () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  globalThis.document = dom.window.document;
  const requests = [];
  globalThis.downloaderTest = {
    api: async () => { throw new Error("Settings unavailable"); },
    post: async (...args) => { requests.push(args); },
  };
  try {
    let source = readFileSync(new URL("../downloader.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) source = source.replace(`"${path}"`, `"${moduleUrl(mock)}"`);
    source = source.replace('"/static/job-view.js"', `"${new URL("../job-view.js", import.meta.url).href}"`);
    await import(`${moduleUrl(source)}#settings-refresh-failure`);
    await document.getElementById("download-form").onsubmit({ preventDefault() {} });
    assert.equal(requests.length, 0);
    assert.match(document.getElementById("download-message").textContent, /settings unavailable/i);
  } finally {
    delete globalThis.downloaderTest;
    delete globalThis.document;
    dom.window.close();
  }
});

test("calendars highlight every 100-day marker back to 3 years, alternating green and orange", async t => {
  t.mock.timers.enable({ apis: ["Date"], now: new Date(2027, 0, 15, 12) });
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  globalThis.document = dom.window.document;
  globalThis.downloaderTest = {
    api: async path => path === "holidays" ? [] : {
      settings: { ...defaultSettings, retry_missing_greeks: true },
    },
    post: async () => ({}),
  };
  try {
    let source = readFileSync(new URL("../downloader.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) source = source.replace(`"${path}"`, `"${moduleUrl(mock)}"`);
    source = source.replace('"/static/job-view.js"', `"${new URL("../job-view.js", import.meta.url).href}"`);
    const { loadHolidays } = await import(`${moduleUrl(source)}#hundred-days`);
    await loadHolidays();

    for (const id of ["download-start", "download-end"]) {
      document.getElementById(id).value = "2026-10-01";
      document.getElementById(`${id}-picker`).click();
      const panel = document.getElementById(`${id}-calendar`);
      const greenDay = panel.querySelector('[aria-label="2026-10-07, 100 days before today"]');
      assert.ok(greenDay.classList.contains("hundred-days-ago"));
      assert.equal(greenDay.disabled, false);
      assert.equal(panel.querySelectorAll(".hundred-days-ago, .older-period").length, 1);
      panel.querySelector('[aria-label="Previous month"]').click();
      const previousMonth = document.getElementById(`${id}-calendar`);
      assert.equal(previousMonth.querySelectorAll(".hundred-days-ago, .older-period").length, 0);
    }

    document.getElementById("download-start-picker").click();
    document.getElementById("download-start").value = "2026-06-01";
    document.getElementById("download-start-picker").click();
    const orangeDay = document.querySelector('#download-start-calendar [aria-label="2026-06-29, 200 days before today"]');
    assert.ok(orangeDay.classList.contains("older-period"));

    t.mock.timers.setTime(new Date(2026, 11, 28, 12).getTime());
    document.getElementById("download-start-picker").click();
    document.getElementById("download-start").value = "2026-09-01";
    document.getElementById("download-start-picker").click();
    const closedDate = document.querySelector("#download-start-calendar .hundred-days-ago");
    assert.equal(closedDate.getAttribute("aria-label"), "2026-09-19, 100 days before today");
    assert.equal(closedDate.disabled, true);
    assert.match(closedDate.title, /Weekend or known NSE holiday/);
  } finally {
    delete globalThis.downloaderTest;
    delete globalThis.document;
    dom.window.close();
  }
});

test("force retry selects missing-Greeks retry and submits both options", async () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  globalThis.document = dom.window.document;
  const requests = [];
  globalThis.downloaderTest = {
    api: async path => path === "download-settings" ? { settings: defaultSettings } : [],
    post: async (path, body) => {
      requests.push({ path, body });
      return { id: 1, state: "queued" };
    },
  };
  try {
    let source = readFileSync(new URL("../downloader.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) source = source.replace(`"${path}"`, `"${moduleUrl(mock)}"`);
    source = source.replace('"/static/job-view.js"', `"${new URL("../job-view.js", import.meta.url).href}"`);
    const { loadHolidays } = await import(`${moduleUrl(source)}#force-retry`);
    await loadHolidays();

    const retry = document.getElementById("retry-missing-greeks");
    const force = document.getElementById("force-retry-greeks");
    assert.equal(force.disabled, false);
    force.click();
    assert.equal(retry.checked, true);
    assert.equal(force.checked, true);
    await document.getElementById("download-form").onsubmit({ preventDefault() {} });
    assert.equal(requests[0].body.retry_missing_greeks, true);
    assert.equal(requests[0].body.force_retry_missing_greeks, true);

    retry.click();
    assert.equal(force.checked, false);
  } finally {
    delete globalThis.downloaderTest;
    delete globalThis.document;
    dom.window.close();
  }
});

test("missing-data details follow the selected job", async () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  globalThis.document = dom.window.document;
  const missingJobs = [];
  globalThis.downloaderTest = {
    missingJobs,
    api: async path => {
      if (path === "jobs") return [8, 9].map(id => ({ id, symbol: "NIFTY", state: "running", start: "2020-01-01",
        end: "2020-01-01", expiries: [], daily_calls: [], calls: 0 }));
      if (path === "download-settings") return { settings: defaultSettings };
      return [];
    },
    post: async () => ({}),
  };
  try {
    let source = readFileSync(new URL("../downloader.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) source = source.replace(`"${path}"`, `"${moduleUrl(mock)}"`);
    source = source.replace('"/static/job-view.js"', `"${new URL("../job-view.js", import.meta.url).href}"`);
    const { refreshJobs } = await import(`${moduleUrl(source)}#retry-details`);
    await refreshJobs();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(missingJobs.at(-1), "8");
    const select = document.getElementById("retry-job");
    select.value = "9";
    select.dispatchEvent(new dom.window.Event("change"));
    assert.equal(missingJobs.at(-1), "9");
  } finally {
    delete globalThis.downloaderTest;
    delete globalThis.document;
    dom.window.close();
  }
});

test("retry action posts the selected job, shows the linked job, and reports errors", async () => {
  const html = readFileSync(new URL("../index.html", import.meta.url), "utf8");
  const dom = new JSDOM(html, { url: "http://localhost" });
  globalThis.document = dom.window.document;
  const jobs = [{ id: 8, symbol: "NIFTY", state: "failed", start: "2020-01-01", end: "2020-01-02",
    expiries: [], daily_calls: [], calls: 0, unresolved_contracts: 1 }];
  const requests = [], missingJobs = [];
  globalThis.downloaderTest = {
    missingJobs,
    api: async path => path === "jobs" ? jobs : path === "download-settings" ? { settings: defaultSettings } : [],
    post: async path => {
      requests.push(path);
      if (requests.length > 1) throw new Error("Cannot retry");
      jobs.unshift({ ...jobs[0], id: 9, state: "queued", retry_parent_id: 8 });
      return { id: 9, state: "queued", retry_parent_id: 8 };
    },
  };
  try {
    let source = readFileSync(new URL("../downloader.js", import.meta.url), "utf8");
    for (const [path, mock] of Object.entries(mocks)) source = source.replace(`"${path}"`, `"${moduleUrl(mock)}"`);
    source = source.replace('"/static/job-view.js"', `"${new URL("../job-view.js", import.meta.url).href}"`);
    const { refreshJobs } = await import(`${moduleUrl(source)}#retry-action`);
    await refreshJobs();
    globalThis.downloaderTest.select(8);
    assert.equal(missingJobs.at(-1), "8");
    await globalThis.downloaderTest.action(8, "retry-failed");
    assert.deepEqual(requests, ["jobs/8/retry-failed"]);
    assert.equal(document.getElementById("retry-job").value, "9");
    assert.match(document.getElementById("download-message").textContent, /job 9 linked to job 8/i);
    await globalThis.downloaderTest.action(8, "retry-failed");
    assert.match(document.getElementById("download-message").textContent, /Cannot retry/);
  } finally {
    delete globalThis.downloaderTest;
    delete globalThis.document;
    dom.window.close();
  }
});
