const ACTIONS_BY_STATE = {
  running: ["pause", "terminate"],
  queued: ["pause", "terminate"],
  pause_requested: ["terminate"],
  paused: ["resume", "terminate"],
};
const FINISHED_STATES = ["completed", "failed", "terminated"];

export function isHistoryOnlySymbol(symbol) {
  return ["INDIAVIX", "NSE:INDIAVIX-INDEX"].includes(symbol.toUpperCase());
}

// Turns the jobs returned by the server into the rows the download tables show. It touches no DOM.
export class JobView {
  static queueMessage(job) {
    switch (job.state) {
      case "queued": return "Download queued.";
      case "running": return "A matching download is already running.";
      case "paused": return "A matching download is paused. Use Resume in the download queue.";
      case "pause_requested": return "A matching download is pausing. Use Resume after it pauses.";
      case "terminate_requested": return "A matching download is terminating. Queue again once it has terminated.";
      default: return `Download job ${job.id} has state: ${job.state}.`;
    }
  }

  static actions(state) {
    return ACTIONS_BY_STATE[state] ?? [];
  }

  static hasDailyCalls(job) {
    return Array.isArray(job.daily_calls) && Number.isInteger(job.unknown_date_calls);
  }

  static progress(job) {
    return job.state === "running" && job.progress
      ? `${job.progress.expiry}: ${job.progress.processed} / ${job.progress.total} contracts processed, ${job.progress.failed} failed`
      : "-";
  }

  static dailyCalls(job) {
    if (!JobView.hasDailyCalls(job)) return "Unavailable; restart viewer";
    const entries = job.daily_calls.map(item => `${item.day}: ${item.calls}`);
    if (job.unknown_date_calls) entries.push(`Unknown date: ${job.unknown_date_calls}`);
    return entries.join(", ") || "-";
  }

  static queueRow(job) {
    const historyOnly = isHistoryOnlySymbol(job.symbol);
    const actions = [...JobView.actions(job.state)];
    if (FINISHED_STATES.includes(job.state) && job.unresolved_contracts > 0) actions.push("retry-failed");
    return { queueId: job.id, queueSymbol: job.symbol, dates: JobView.#dates(job),
      parentJob: job.retry_parent_id ?? "-",
      retry: historyOnly ? "Not applicable" : job.retry_missing_greeks ? "Yes" : "No",
      forceRetry: historyOnly ? "Not applicable" : job.force_retry_missing_greeks ? "Yes" : "No",
      queueState: job.state, phase: job.phase, progress: JobView.progress(job),
      calls: historyOnly ? "Not counted" : job.calls,
      dailyCalls: historyOnly ? "Not counted" : JobView.dailyCalls(job),
      failedCalls: historyOnly ? "Not recorded" : job.failed_api_calls == null ? "Unavailable; restart viewer"
        : `${job.unrecorded_option_calls || job.unknown_option_outcomes ? "At least " : ""}${job.failed_api_calls}`,
      unresolved: historyOnly ? "Not applicable" : job.unresolved_contracts ?? "Unavailable; restart viewer",
      error: job.error || "-", actions };
  }

  // `available` is false when any job comes from a viewer that does not report calls by date.
  static callTotals(jobs) {
    const totals = new Map();
    let unknown = 0;
    for (const job of jobs.filter(JobView.hasDailyCalls)) {
      job.daily_calls.forEach(item => totals.set(item.day, (totals.get(item.day) || 0) + item.calls));
      unknown += job.unknown_date_calls;
    }
    const rows = [...totals].sort(([first], [second]) => first.localeCompare(second))
      .map(([day, calls]) => ({ callDay: day, calls }));
    if (unknown) rows.push({ callDay: "Unknown date", calls: unknown });
    return { available: jobs.every(JobView.hasDailyCalls), rows };
  }

  static expiryRows(jobs) {
    return jobs.flatMap(job => job.expiries?.length
      ? job.expiries.map(expiry => JobView.#expiryRow(job, expiry))
      : [{ jobId: job.id, symbol: job.symbol, tradingDates: JobView.#dates(job), expiry: "-",
        status: isHistoryOnlySymbol(job.symbol) ? "Not applicable (index history only)"
          : ["queued", "running"].includes(job.state) ? "Waiting for expiry discovery" : "Not recorded for this job",
        processed: null, total: null, failed: "-" }]);
  }

  static #expiryRow(job, expiry) {
    return { jobId: job.id, symbol: job.symbol, tradingDates: JobView.#dates(job), expiry: expiry.expiry,
      status: JobView.#expiryStatus(job.state, expiry.state), processed: expiry.total == null ? null : expiry.processed,
      total: expiry.total, failed: expiry.failed ?? "-" };
  }

  static #expiryStatus(jobState, expiryState) {
    if (expiryState === "pending" && FINISHED_STATES.includes(jobState)) return "not processed";
    if (expiryState === "running" && jobState === "pause_requested") return "pausing";
    if (expiryState === "running" && jobState === "terminate_requested") return "terminating";
    return expiryState.replaceAll("_", " ");
  }

  static #dates(job) {
    return `${job.start} to ${job.end}`;
  }
}
