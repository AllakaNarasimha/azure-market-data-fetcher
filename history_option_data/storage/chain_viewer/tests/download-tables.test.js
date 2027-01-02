import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import test from "node:test";
import { JSDOM } from "jsdom";

const delay = () => new Promise(resolve => setTimeout(resolve, 30));

async function choose(title, values) {
  document.querySelector(`[aria-label="Filter ${title}"]`).click();
  await delay();
  const popup = document.querySelector(`[role="dialog"][aria-label="Filter ${title}"]`);
  assert.ok(popup);
  const button = name => [...popup.querySelectorAll("button")].find(item => item.textContent === name);
  button("Select none").click();
  for (const value of values) {
    const label = [...popup.querySelectorAll(".column-filter-values label")].find(item => item.textContent === value);
    assert.ok(label, `Missing ${value} in ${title}`);
    label.querySelector("input").click();
  }
  button("Apply").click();
  await delay();
}

function setup(html) {
  const dom = new JSDOM(`<!doctype html><body>${html}</body>`,
    { runScripts: "outside-only", pretendToBeVisual: true, url: "http://localhost" });
  for (const asset of ["../node_modules/jquery/dist/jquery.min.js", "../node_modules/bootstrap-table/dist/bootstrap-table.min.js"]) {
    dom.window.eval(readFileSync(new URL(asset, import.meta.url), "utf8"));
  }
  globalThis.window = dom.window;
  globalThis.document = dom.window.document;
  return dom;
}

test("filter popup stays within the viewport after values load and the viewport shrinks", async () => {
  const dom = setup(`<table id="test-table"><thead><tr><th data-field="status"></th></tr></thead></table>`);
  try {
    Object.defineProperty(window, "innerWidth", { configurable: true, value: 800, writable: true });
    Object.defineProperty(window, "innerHeight", { configurable: true, value: 700, writable: true });
    const { HeaderFilters, column } = await import("../data-table.js");
    const filters = new HeaderFilters("test-table", [column("status", "Status")],
      async () => Array.from({ length: 20 }, (_, index) => `Value ${index}`), () => {});
    filters.attach();
    const button = document.querySelector('[aria-label="Filter Status"]');
    button.getBoundingClientRect = () => ({ left: 760, bottom: 650 });
    const rect = window.HTMLElement.prototype.getBoundingClientRect;
    window.HTMLElement.prototype.getBoundingClientRect = function () {
      if (this.classList.contains("column-filter-popup")) {
        return { width: Math.min(290, window.innerWidth - 8),
          height: Math.min(this.querySelector(".column-filter-values") ? 350 : 50, window.innerHeight - 8) };
      }
      return rect.call(this);
    };

    button.click();
    await delay();
    const popup = document.querySelector(".column-filter-popup");
    assert.equal(parseFloat(popup.style.top), 346);
    assert.equal(parseFloat(popup.style.left), 506);
    assert.ok([...popup.querySelectorAll("button")].some(item => item.textContent === "Apply"));
    assert.ok([...popup.querySelectorAll("button")].some(item => item.textContent === "Clear filter"));

    window.innerWidth = 200;
    window.innerHeight = 220;
    window.dispatchEvent(new window.Event("resize"));
    assert.equal(parseFloat(popup.style.left), 4);
    assert.equal(parseFloat(popup.style.top), 4);
    filters.close();
  } finally {
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});

test("job ID selects details and retry button targets that job", async () => {
  const dom = setup('<table id="jobs-table"></table><table id="availability-table"></table><table id="broker-calls-table"></table>');
  try {
    const { createDownloadTables } = await import("../download-tables.js");
    const calls = [], selections = [];
    const tables = createDownloadTables((id, action) => calls.push([id, action]), id => selections.push(id));
    tables.jobs([{ queueId: 51, queueSymbol: "NIFTY", queueState: "failed", actions: ["retry-failed"] }]);
    document.querySelector('[aria-label="Show details for NIFTY job 51"]').click();
    document.querySelector('[aria-label="Retry failed NIFTY job 51"]').click();
    assert.deepEqual(selections, [51]);
    assert.deepEqual(calls, [[51, "retry-failed"]]);
  } finally {
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});

test("header filters select distinct values independently and survive refresh and sorting", async () => {
  const dom = setup(`<table id="availability-table"></table><table id="jobs-table"></table>
    <table id="broker-calls-table"></table><table id="expiry-plan-table"></table>`);
  try {
    const { createDownloadTables } = await import("../download-tables.js");
    const { updateExpiryPlan } = await import("../expiry-plan.js");
    const calls = [], tables = createDownloadTables((id, action) => calls.push([id, action]));
    const jobs = [
      { queueId: 10, queueSymbol: "NIFTY", queueState: "running", progress: "1", calls: 10,
        error: "Fyers rate limit", actions: ["pause", "terminate"] },
      { queueId: 2, queueSymbol: "<img src=x onerror=alert(1)>", queueState: "paused", progress: "-", calls: 2,
        error: "Session expired", actions: ["resume", "terminate"] },
    ];
    tables.jobs(jobs);
    tables.availability([
      { availabilityDay: "2025-01-02", availabilityExpiry: "2025-02-01", availabilityStatus: "complete", downloaded: 10, expected: 20 },
      { availabilityDay: "2025-01-01", availabilityExpiry: "2025-03-01", availabilityStatus: "unknown", downloaded: 2, expected: 20 },
    ]);
    tables.brokerCalls([{ callDay: "2025-01-02", calls: 10 }, { callDay: "Unknown date", calls: 2 }]);
    updateExpiryPlan([{ jobId: 10, symbol: "NIFTY", expiry: "2025-02-01", status: "processed", processed: 1, total: 2 }]);
    await delay();
    const latestCallRows = document.querySelectorAll("#broker-calls-table tbody tr.latest-call-row");
    assert.equal(latestCallRows.length, 1);
    assert.match(latestCallRows[0].textContent, /2025-01-02/);
    for (const id of ["jobs-table", "availability-table", "broker-calls-table", "expiry-plan-table"]) {
      for (const column of window.jQuery(`#${id}`).bootstrapTable("getOptions").columns.flat()) {
        assert.ok(document.querySelector(`#${id} [aria-label="Filter ${column.title}"]`));
      }
    }
    const sort = document.querySelector('#jobs-table [aria-label="Sort by ID"]');
    sort.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Enter", bubbles: true }));
    assert.equal(document.querySelector("#jobs-table tbody tr td").textContent, "2");
    assert.equal(document.querySelector("#jobs-table tbody img"), null);
    assert.match(document.querySelector("#jobs-table tbody").textContent, /<img src=x onerror=alert\(1\)>/);
    await choose("Error", ["Fyers rate limit"]);
    assert.match(document.querySelector("#jobs-table tbody").textContent, /NIFTY/);
    assert.doesNotMatch(document.querySelector("#jobs-table tbody").textContent, /Session expired/);
    tables.jobs([{ ...jobs[0], progress: "checking" }, jobs[1]]);
    await delay();
    assert.match(document.querySelector("#jobs-table tbody").textContent, /checking/);
    assert.doesNotMatch(document.querySelector("#jobs-table tbody").textContent, /Session expired/);
    assert.ok(document.querySelector('#jobs-table [aria-label="Filter Error"]').classList.contains("active"));
    await choose("Execution date", ["Unknown date"]);
    assert.match(document.querySelector("#broker-calls-table tbody").textContent, /Unknown date/);
    assert.doesNotMatch(document.querySelector("#broker-calls-table tbody").textContent, /2025-01-02/);
    const pause = document.querySelector('#jobs-table button[aria-label="Pause NIFTY job 10"]');
    pause.focus();
    tables.jobs([{ ...jobs[0], progress: "2" }, jobs[1]]);
    assert.equal(document.activeElement.getAttribute("aria-label"), "Pause NIFTY job 10");
    document.activeElement.click();
    assert.deepEqual(calls, [[10, "pause"]]);
    await choose("Actions", ["pause, terminate"]);
    assert.match(document.querySelector("#jobs-table tbody").textContent, /NIFTY/);
    assert.doesNotMatch(document.querySelector("#jobs-table tbody").textContent, /Session expired/);
  } finally {
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});

test("client tables paginate all matching rows and retain their page on refresh", async () => {
  const dom = setup('<table id="jobs-table"></table><table id="availability-table"></table><table id="broker-calls-table"></table>');
  try {
    const { createDownloadTables } = await import("../download-tables.js");
    const tables = createDownloadTables(() => {});
    const rows = Array.from({ length: 130 }, (_, index) => ({
      queueId: index + 1, queueSymbol: index < 110 ? "NIFTY" : "BANKNIFTY",
      queueState: "running", actions: [],
    }));
    tables.jobs(rows);
    const table = window.jQuery("#jobs-table");
    assert.equal(table.bootstrapTable("getOptions").pagination, true);
    assert.equal(document.querySelector("#jobs-table").closest(".bootstrap-table")
      .querySelector(".fixed-table-container").tabIndex, 0);
    assert.equal(document.querySelectorAll("#jobs-table tbody tr").length, 100);
    table.bootstrapTable("selectPage", 2);
    assert.match(document.querySelector("#jobs-table tbody").textContent, /BANKNIFTY/);
    tables.jobs(rows.map(row => ({ ...row, progress: "updated" })));
    assert.equal(table.bootstrapTable("getOptions").pageNumber, 2);
    assert.match(document.querySelector("#jobs-table tbody").textContent, /updated/);
    await choose("Symbol", ["BANKNIFTY"]);
    assert.equal(document.querySelectorAll("#jobs-table tbody tr").length, 20);
    assert.ok([...document.querySelectorAll("#jobs-table tbody tr")].every(row => row.textContent.includes("BANKNIFTY")));
  } finally {
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});

test("contract header filters use distinct values and exact selections across all pages", async () => {
  const dom = setup(`<table id="contract-events-table"></table>`);
  try {
    const { createContractEvents } = await import("../download-tables.js");
    const queries = [], messages = [];
    const rows = Array.from({ length: 105 }, (_, index) => ({
      event_time: `2026-01-01T10:00:${String(index % 60).padStart(2, "0")}+05:30`,
      contract: `TEST${String(index).padStart(3, "0")}`, action: "call", status: "success",
      reason: index === 104 ? "Fyers rate limit" : "No error", range_from: "2025-01-01", range_to: "2025-01-02",
      save_check: index === 104 ? "saved: Greeks not available (contract download)" :
        "saved: Greeks available (contract download)",
    }));
    const update = createContractEvents(async query => {
      queries.push(query);
      const selected = JSON.parse(query.selected);
      const filtered = rows.filter(row => Object.entries(selected)
        .every(([field, values]) => field === query.distinct || (Array.isArray(values)
          ? values.includes(row[field] ?? "") : !values.exclude.includes(row[field] ?? ""))));
      if (query.distinct) return { values: [...new Set(filtered.map(row => row[query.distinct] ?? ""))] };
      filtered.sort((a, b) => String(a[query.sort]).localeCompare(String(b[query.sort])) * (query.order === "asc" ? 1 : -1));
      return { total: filtered.length, rows: filtered.slice(Number(query.offset), Number(query.offset) + Number(query.limit)) };
    }, message => messages.push(message));
    update("29");
    await delay();
    assert.equal(queries[0].limit, "100");
    window.jQuery("#contract-events-table").bootstrapTable("selectPage", 2);
    await delay();
    assert.equal(queries.at(-1).offset, "100");
    document.querySelector('[aria-label="Filter Contract"]').click();
    await delay();
    let popup = document.querySelector('[role="dialog"]');
    let search = popup.querySelector('input[type="search"]');
    search.value = "TEST104";
    search.dispatchEvent(new window.Event("input", { bubbles: true }));
    let option = [...popup.querySelectorAll("label")].find(item => item.textContent === "TEST104");
    assert.ok(option, "Contract beyond the first page must be available");
    option.querySelector("input").click();
    [...popup.querySelectorAll("button")].find(item => item.textContent === "Apply").click();
    await delay();
    assert.deepEqual(JSON.parse(queries.at(-1).selected), { contract: { exclude: ["TEST104"] } });
    document.querySelector('[aria-label="Filter Contract"]').click();
    await delay();
    popup = document.querySelector('[role="dialog"]');
    search = popup.querySelector('input[type="search"]');
    search.value = "TEST104";
    search.dispatchEvent(new window.Event("input", { bubbles: true }));
    [...popup.querySelectorAll("button")].find(item => item.textContent === "Select none").click();
    option = [...popup.querySelectorAll("label")].find(item => item.textContent === "TEST104");
    option.querySelector("input").click();
    [...popup.querySelectorAll("button")].find(item => item.textContent === "Apply").click();
    await delay();
    assert.deepEqual(JSON.parse(queries.at(-1).selected), { contract: ["TEST104"] });
    assert.match(document.querySelector("#contract-events-table tbody").textContent, /TEST104/);
    document.querySelector('[aria-label="Filter Contract"]').click();
    await delay();
    popup = document.querySelector('[role="dialog"]');
    [...popup.querySelectorAll("button")].find(item => item.textContent === "Clear filter").click();
    await delay();
    await choose("Reason", ["Fyers rate limit"]);
    assert.equal(queries.at(-1).offset, "0");
    assert.deepEqual(JSON.parse(queries.at(-1).selected), { reason: ["Fyers rate limit"] });
    assert.match(document.querySelector("#contract-events-table tbody").textContent, /TEST104/);
    assert.match(messages.at(-1), /1 matching/);
    document.querySelector('#contract-events-table [aria-label="Sort by Contract"]').click();
    await delay();
    assert.equal(queries.at(-1).sort, "contract");
    update("30");
    await delay();
    assert.equal(queries.at(-1).job_id, "30");
    assert.deepEqual(JSON.parse(queries.at(-1).selected), { reason: ["Fyers rate limit"] });
    document.querySelector('[aria-label="Filter Reason"]').click();
    await delay();
    popup = document.querySelector('[role="dialog"]');
    [...popup.querySelectorAll("button")].find(item => item.textContent === "Clear filter").click();
    await delay();
    await choose("After download check", ["saved: Greeks not available (contract download)"]);
    assert.deepEqual(JSON.parse(queries.at(-1).selected), {
      save_check: ["saved: Greeks not available (contract download)"],
    });
    assert.match(document.querySelector("#contract-events-table tbody").textContent, /TEST104/);
    assert.doesNotMatch(document.querySelector("#contract-events-table tbody").textContent, /TEST000/);
  } finally {
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});

test("missing-data table filters and sorts across pages and escapes contract text", async () => {
  const dom = setup(`<table id="retry-table"></table>`);
  try {
    const { createMissingDataDetails } = await import("../download-tables.js");
    const queries = [], messages = [];
    const rows = Array.from({ length: 101 }, (_, index) => ({
      expiry: "2026-01-01", contract: index === 100 ? "<CE>" : `TEST${String(index).padStart(3, "0")}`,
      reason: index === 100 ? "Missing values" : "No data", fields: index === 100 ? "delta, volume" : "",
      suspected: index === 100 ? 3 : 0, examples: index === 100 ? "2026-01-01T09:15" : "",
      reference: "unavailable", state: "pending",
    }));
    const update = createMissingDataDetails(async query => {
      queries.push(query);
      const selected = JSON.parse(query.selected);
      const filtered = rows.filter(row => Object.entries(selected)
        .every(([field, values]) => field === query.distinct || (Array.isArray(values)
          ? values.includes(String(row[field])) : !values.exclude.includes(String(row[field])))));
      if (query.distinct) return { values: [...new Set(filtered.map(row => String(row[query.distinct])))] };
      return { total: filtered.length, rows: filtered.slice(Number(query.offset), Number(query.offset) + Number(query.limit)) };
    }, message => messages.push(message));
    update("8");
    await delay();
    assert.equal(queries[0].limit, "100");
    window.jQuery("#retry-table").bootstrapTable("selectPage", 2);
    await delay();
    assert.equal(queries.at(-1).offset, "100");
    assert.match(document.querySelector("#retry-table tbody").textContent, /<CE>.*delta, volume.*2026-01-01T09:15/);
    assert.equal(document.querySelector("#retry-table tbody ce"), null);
    await choose("Suspected gaps", ["3"]);
    assert.equal(queries.at(-1).offset, "0");
    assert.deepEqual(JSON.parse(queries.at(-1).selected), { suspected: ["3"] });
    assert.match(document.querySelector("#retry-table tbody").textContent, /<CE>/);
    assert.match(messages.at(-1), /1 matching/);
    document.querySelector('#retry-table [aria-label="Sort by Contract"]').click();
    await delay();
    assert.equal(queries.at(-1).sort, "contract");
    update("9");
    await delay();
    assert.equal(queries.at(-1).job_id, "9");
    assert.deepEqual(JSON.parse(queries.at(-1).selected), { suspected: ["3"] });
  } finally {
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});

test("decision journal uses the download table filters, sorting and pagination across the whole run", async () => {
  const dom = setup('<table id="research-journal-table"></table>');
  try {
    const { column, createServerTable } = await import("../data-table.js");
    const queries = [], messages = [];
    const rows = Array.from({ length: 125 }, (_, index) => ({
      sequence: index + 1, action: index === 124 ? "skip" : "observe",
      reason: index === 124 ? "<missing>" : "normal",
    }));
    const update = createServerTable({
      id: "research-journal-table", scopeKey: "run_id", sort: "sequence", order: "asc",
      columns: [column("sequence", "Event"), column("action", "Decision"), column("reason", "Reason")],
      label: "decision", empty: "No matching decisions.", onMessage: message => messages.push(message),
      fetchRows: async query => {
        queries.push(query);
        const selected = JSON.parse(query.selected);
        const matching = rows.filter(row => Object.entries(selected).every(([field, values]) =>
          field === query.distinct || (Array.isArray(values)
            ? values.includes(String(row[field])) : !values.exclude.includes(String(row[field])))));
        if (query.distinct) return { values: [...new Set(matching.map(row => String(row[query.distinct])))] };
        matching.sort((a, b) => (a[query.sort] > b[query.sort] ? 1 : a[query.sort] < b[query.sort] ? -1 : 0)
          * (query.order === "asc" ? 1 : -1));
        return { total: matching.length, rows: matching.slice(Number(query.offset), Number(query.offset) + Number(query.limit)) };
      },
    });
    update("run-1");
    await delay();
    assert.equal(document.querySelectorAll("#research-journal-table tbody tr").length, 100);
    window.jQuery("#research-journal-table").bootstrapTable("selectPage", 2);
    await delay();
    assert.equal(queries.at(-1).offset, "100");
    await choose("Decision", ["skip"]);
    assert.equal(queries.at(-1).offset, "0");
    assert.deepEqual(JSON.parse(queries.at(-1).selected), { action: ["skip"] });
    assert.match(document.querySelector("#research-journal-table tbody").textContent, /125.*<missing>/);
    assert.equal(document.querySelector("#research-journal-table tbody missing"), null);
    assert.match(messages.at(-1), /1 matching decision/);
    document.querySelector('#research-journal-table [aria-label="Sort by Event"]').click();
    await delay();
    assert.equal(queries.at(-1).sort, "sequence");
    update("run-2");
    await delay();
    assert.equal(queries.at(-1).run_id, "run-2");
    assert.deepEqual(JSON.parse(queries.at(-1).selected), { action: ["skip"] });
  } finally {
    dom.window.close();
    delete globalThis.window;
    delete globalThis.document;
  }
});
