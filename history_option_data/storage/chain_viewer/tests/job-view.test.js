import assert from "node:assert/strict";
import test from "node:test";
import { JobView } from "../job-view.js";

const job = (overrides = {}) => ({
  id: 1, symbol: "NIFTY", start: "2025-01-01", end: "2025-01-02", state: "running", phase: "contracts", calls: 4,
  daily_calls: [{ day: "2025-01-01", calls: 3 }], unknown_date_calls: 1, ...overrides,
});

test("actions depend on the job state", () => {
  assert.deepEqual(JobView.actions("running"), ["pause", "terminate"]);
  assert.deepEqual(JobView.actions("pause_requested"), ["terminate"]);
  assert.deepEqual(JobView.actions("paused"), ["resume", "terminate"]);
  assert.deepEqual(JobView.actions("completed"), []);
});

test("finished jobs expose recorded failures and retry only unresolved contracts", () => {
  const row = JobView.queueRow(job({ state: "failed", failed_api_calls: 5, unresolved_contracts: 2,
    retry_parent_id: 17 }));
  assert.equal(row.failedCalls, "5");
  assert.equal(row.unresolved, 2);
  assert.equal(row.parentJob, 17);
  assert.deepEqual(row.actions, ["retry-failed"]);
  assert.deepEqual(JobView.queueRow(job({ state: "failed", unresolved_contracts: 0 })).actions, []);
  assert.deepEqual(JobView.queueRow(job({ state: "running", unresolved_contracts: 2 })).actions, ["pause", "terminate"]);
  assert.equal(JobView.queueRow(job({ failed_api_calls: 5, unrecorded_option_calls: 2 })).failedCalls, "At least 5");
  assert.equal(JobView.queueRow(job({ failed_api_calls: 5, unknown_option_outcomes: 1 })).failedCalls, "At least 5");
});

test("queue submission reports existing job states without promising a new download", () => {
  assert.equal(JobView.queueMessage(job({ state: "queued" })), "Download queued.");
  assert.match(JobView.queueMessage(job({ state: "running" })), /already running/i);
  assert.match(JobView.queueMessage(job({ state: "paused" })), /paused.*resume/i);
  assert.match(JobView.queueMessage(job({ state: "pause_requested" })), /pausing.*resume/i);
  assert.match(JobView.queueMessage(job({ state: "terminate_requested" })), /terminating.*queue again/i);
});

test("queue rows summarise progress and calls by date", () => {
  const row = JobView.queueRow(job({ progress: { expiry: "2025-01-30", processed: 2, total: 5, failed: 1 } }));
  assert.equal(row.progress, "2025-01-30: 2 / 5 contracts processed, 1 failed");
  assert.equal(row.dailyCalls, "2025-01-01: 3, Unknown date: 1");
  assert.equal(row.dates, "2025-01-01 to 2025-01-02");
  assert.equal(JobView.queueRow(job({ state: "completed" })).progress, "-");
  assert.equal(JobView.queueRow(job({ daily_calls: undefined })).dailyCalls, "Unavailable; restart viewer");
});

test("call totals add jobs up by day and flag jobs without daily data", () => {
  const jobs = [job(), job({ id: 2, daily_calls: [{ day: "2025-01-01", calls: 2 }, { day: "2024-12-31", calls: 1 }] })];
  assert.deepEqual(JobView.callTotals(jobs), {
    available: true,
    rows: [{ callDay: "2024-12-31", calls: 1 }, { callDay: "2025-01-01", calls: 5 }, { callDay: "Unknown date", calls: 2 }],
  });
  assert.equal(JobView.callTotals([job(), job({ id: 3, unknown_date_calls: undefined })]).available, false);
});

test("expiry rows name the state of jobs that have no expiries yet", () => {
  const rows = JobView.expiryRows([
    job({ state: "queued" }),
    job({ id: 2, state: "failed" }),
    job({ id: 3, state: "failed", expiries: [{ expiry: "2025-01-30", state: "pending", total: 4, processed: 0, failed: 0 }] }),
    job({ id: 4, state: "terminate_requested", expiries: [{ expiry: "2025-02-06", state: "running", total: null }] }),
    job({ id: 5, expiries: [{ expiry: "2025-02-13", state: "already_processed", total: 3, processed: 3 }] }),
  ]);
  assert.deepEqual(rows.map(row => row.status), [
    "Waiting for expiry discovery", "Not recorded for this job", "not processed", "terminating", "already processed"]);
  assert.equal(rows[3].processed, null);
  assert.equal(rows[4].failed, "-");
});

test("index-history jobs do not claim option retries, call counts, or expiry discovery", () => {
  const vix = job({ symbol: "NSE:INDIAVIX-INDEX", retry_missing_greeks: true });
  const row = JobView.queueRow(vix);
  assert.equal(row.retry, "Not applicable");
  assert.equal(row.calls, "Not counted");
  assert.equal(row.dailyCalls, "Not counted");
  assert.equal(JobView.expiryRows([vix])[0].status, "Not applicable (index history only)");
});
