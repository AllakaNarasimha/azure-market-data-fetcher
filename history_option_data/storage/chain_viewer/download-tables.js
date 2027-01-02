import { column, createServerTable, DataTable } from "./data-table.js";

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
    button.textContent = action === "retry-failed" ? "Retry failed" : action[0].toUpperCase() + action.slice(1);
    button.setAttribute("aria-label", `${button.textContent} ${row.queueSymbol} job ${row.queueId}`);
    button.dataset.focusKey = `${row.queueId}:${action}`;
    button.onclick = () => onAction(row.queueId, action);
    actions.appendChild(button);
  });
  return actions;
}

function jobColumns(onAction, onSelect) {
  return [
    column("queueId", "ID", { formatter: (value, row) => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = String(value);
      button.setAttribute("aria-label", `Show details for ${row.queueSymbol} job ${value}`);
      button.dataset.focusKey = `${value}:details`;
      button.onclick = () => onSelect(row.queueId);
      return button;
    } }),
    column("parentJob", "Parent job"),
    column("queueSymbol", "Symbol"),
    column("dates", "Trading dates"),
    column("retry", "Retry missing data"),
    column("forceRetry", "Force retry"),
    column("queueState", "State"),
    column("phase", "Stage"),
    column("progress", "Expiry progress"),
    column("calls", "Broker calls"),
    column("dailyCalls", "Calls by date (IST)"),
    column("failedCalls", "Failed option API calls"),
    column("unresolved", "Unresolved contracts"),
    column("error", "Error"),
    column("actionLabels", "Actions", { sortable: false, searchFormatter: false, formatter: (_, row) => actionButtons(row, onAction) }),
  ];
}

// Each returned function takes the rows to show. `onAction(jobId, action)` runs when a queue button is pressed.
export function createDownloadTables(onAction, onSelect = () => {}) {
  const tables = {
    availability: new DataTable({ id: "availability-table", columns: AVAILABILITY_COLUMNS }),
    jobs: new DataTable({ id: "jobs-table", columns: jobColumns(onAction, onSelect) }),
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
