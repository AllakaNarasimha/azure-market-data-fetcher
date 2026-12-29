import { column, DataTable, enableTableScrolling, HeaderFilters, PAGINATION_OPTIONS } from "./data-table.js";

const AVAILABILITY_COLUMNS = [
  column("availabilityDay", "Date"),
  column("availabilityExpiry", "Expiry"),
  column("availabilityStatus", "Status"),
  column("underlying", "Underlying"),
  column("downloaded", "Options downloaded", {
    formatter: (value, row) => value == null ? "-" : `${value} / ${Number.isFinite(row.expected) ? row.expected : "unknown"}` }),
  column("withGreeks", "Options with Greeks"),
  column("withoutGreeks", "Options without Greeks"),
  column("noImprovement", "No improvement after retry"),
  column("notProvided", "Greeks not provided"),
  column("unknownGreeks", "Greek coverage unknown"),
  column("window", "ATM window"),
  column("discovery", "Discovery"),
];

const BROKER_CALL_COLUMNS = [
  column("callDay", "Execution date"),
  column("brokerCallCount", "Broker calls"),
];

function latestCallDay(rows) {
  return rows.reduce((latest, row) => row.callDay !== "Unknown date" && row.callDay > latest ? row.callDay : latest, "");
}

function brokerCallRowStyle(row) {
  return row.callDay === row.latestCallDay ? { classes: "latest-call-row" } : {};
}

function actionButtons(row, onAction) {
  const actions = document.createElement("span");
  row.actions.forEach(action => {
    const button = document.createElement("button");
    button.type = "button";
    button.textContent = action[0].toUpperCase() + action.slice(1);
    button.setAttribute("aria-label", `${button.textContent} ${row.queueSymbol} job ${row.queueId}`);
    button.dataset.focusKey = `${row.queueId}:${action}`;
    button.onclick = () => onAction(row.queueId, action);
    actions.appendChild(button);
  });
  return actions;
}

function jobColumns(onAction) {
  return [
    column("queueId", "ID"),
    column("queueSymbol", "Symbol"),
    column("dates", "Trading dates"),
    column("retry", "Retry missing data"),
    column("forceRetry", "Force retry"),
    column("queueState", "State"),
    column("phase", "Stage"),
    column("progress", "Expiry progress"),
    column("calls", "Broker calls"),
    column("dailyCalls", "Calls by date (IST)"),
    column("error", "Error"),
    column("actionLabels", "Actions", { sortable: false, searchFormatter: false, formatter: (_, row) => actionButtons(row, onAction) }),
  ];
}

// Each returned function takes the rows to show. `onAction(jobId, action)` runs when a queue button is pressed.
export function createDownloadTables(onAction) {
  const tables = {
    availability: new DataTable({ id: "availability-table", columns: AVAILABILITY_COLUMNS }),
    jobs: new DataTable({ id: "jobs-table", columns: jobColumns(onAction) }),
    brokerCalls: new DataTable({ id: "broker-calls-table", columns: BROKER_CALL_COLUMNS, rowStyle: brokerCallRowStyle }),
  };
  return {
    availability: rows => tables.availability.update(rows),
    jobs: rows => tables.jobs.update(rows.map(row => ({ ...row, actionLabels: row.actions.join(", ") }))),
    brokerCalls: rows => {
      const latest = latestCallDay(rows);
      tables.brokerCalls.update(rows.map(row => ({ ...row, brokerCallCount: row.calls, latestCallDay: latest })));
    },
  };
}

function createServerTable({ id, columns, fetchRows, onMessage, sort, order, empty, label, errorLabel = label }) {
  let table = null, job = "", ticket = 0, pending = false;
  const filters = new HeaderFilters(id, columns,
    (field, selected) => job ? fetchRows({ job_id: job, distinct: field, selected: JSON.stringify(selected) })
      .then(result => result.values) : Promise.resolve([]),
    () => table.bootstrapTable("refresh", { silent: true, pageNumber: 1 }));
  function load(request) {
    const mine = ++ticket, selectedJob = job, params = request.data;
    if (!selectedJob) {
      pending = false;
      request.success({ total: 0, rows: [] });
      onMessage("No job selected.");
      return;
    }
    pending = true;
    const query = { job_id: selectedJob, offset: String(params.offset ?? 0), limit: String(params.limit ?? 100),
      sort: params.sort || sort, order: params.order || order, selected: JSON.stringify(filters.selections) };
    fetchRows(query).then(result => {
      if (mine !== ticket) return;
      pending = false;
      request.success(result);
      onMessage(result.total ? `${result.total} matching ${label} records.` : empty);
    }).catch(error => {
      if (mine !== ticket) return;
      pending = false;
      request.error(error);
      onMessage(`Unable to load ${errorLabel}: ${error.message}. Restart the viewer after active jobs finish if needed.`);
    });
  }
  return selectedJob => {
    const changed = selectedJob !== job;
    if (changed) filters.close();
    job = selectedJob;
    if (!table) {
      table = window.jQuery(`#${id}`);
      table.bootstrapTable({
        ...PAGINATION_OPTIONS, columns, escape: true, sidePagination: "server",
        sortName: sort, sortOrder: order, ajax: load,
        onPostHeader: () => filters.attach(),
      });
      enableTableScrolling(table[0]);
    } else if (changed || !pending) {
      table.bootstrapTable("refresh", { silent: true, ...(changed ? { pageNumber: 1 } : {}) });
    }
  };
}

export function createContractEvents(fetchEvents, onMessage) {
  const columns = [
    column("event_time", "Time (IST)"), column("expiry", "Expiry"), column("contract", "Contract"),
    column("action", "Action"), column("api", "API"), column("range_from", "From"),
    column("range_to", "To"), column("status", "Status"), column("save_check", "After download check"),
    column("code", "Code"), column("reason", "Reason"),
  ];
  return createServerTable({ id: "contract-events-table", columns, fetchRows: fetchEvents, onMessage,
    sort: "event_time", order: "desc", empty: "No contract activity recorded for this job.", label: "contract",
    errorLabel: "contract activity" });
}

export function createMissingDataDetails(fetchDetails, onMessage) {
  const columns = [
    column("expiry", "Expiry"), column("contract", "Contract"), column("reason", "Reason"),
    column("fields", "Missing fields", { formatter: value => value || "-" }),
    column("suspected", "Suspected gaps"),
    column("examples", "Example timestamps", { formatter: value => value || "-" }),
    column("reference", "Underlying reference"), column("state", "Status"),
  ];
  return createServerTable({ id: "retry-table", columns, fetchRows: fetchDetails, onMessage,
    sort: "expiry", order: "asc", empty: "No contract details recorded for this job.", label: "missing-data" });
}
