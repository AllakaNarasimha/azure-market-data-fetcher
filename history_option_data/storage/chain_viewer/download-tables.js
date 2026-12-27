import { column, DataTable } from "./data-table.js";

const INPUT = { filterControl: "input" };

// Filter field names must be unique across tables because the extension initializes controls globally.
const AVAILABILITY_COLUMNS = [
  column("availabilityDay", "Date", INPUT),
  column("availabilityExpiry", "Expiry", INPUT),
  column("availabilityStatus", "Status", INPUT),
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
  column("callDay", "Execution date", INPUT),
  column("calls", "Broker calls"),
];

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
    column("queueId", "ID", INPUT),
    column("queueSymbol", "Symbol", INPUT),
    column("dates", "Trading dates"),
    column("retry", "Retry Greeks"),
    column("forceRetry", "Force retry"),
    column("queueState", "State", INPUT),
    column("phase", "Stage"),
    column("progress", "Expiry progress"),
    column("calls", "Broker calls"),
    column("dailyCalls", "Calls by date (IST)"),
    column("error", "Error"),
    column("actions", "Actions", { sortable: false, searchable: false, formatter: (_, row) => actionButtons(row, onAction) }),
  ];
}

// Each returned function takes the rows to show. `onAction(jobId, action)` runs when a queue button is pressed.
export function createDownloadTables(onAction) {
  const tables = {
    availability: new DataTable({ id: "availability-table", filters: "availability-filters", columns: AVAILABILITY_COLUMNS }),
    jobs: new DataTable({ id: "jobs-table", filters: "jobs-filters", columns: jobColumns(onAction) }),
    brokerCalls: new DataTable({ id: "broker-calls-table", filters: "broker-calls-filters", columns: BROKER_CALL_COLUMNS }),
  };
  return Object.fromEntries(Object.entries(tables).map(([name, table]) => [name, rows => table.update(rows)]));
}
