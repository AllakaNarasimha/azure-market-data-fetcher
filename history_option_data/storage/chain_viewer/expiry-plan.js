import { column, DataTable } from "./data-table.js";

const expiryPlan = new DataTable({
  id: "expiry-plan-table", filters: "expiry-filters", columns: [
    column("jobId", "Job ID", { filterControl: "input" }),
    column("symbol", "Symbol", { filterControl: "input" }),
    column("tradingDates", "Trading dates"),
    column("expiry", "Expiry", { filterControl: "input" }),
    column("status", "Processing status", { filterControl: "select", filterStrictSearch: true }),
    column("processed", "Contracts processed", {
      formatter: (value, row) => value == null ? "-" : `${value} / ${Number.isFinite(row.total) ? row.total : "-"}` }),
    column("failed", "Failed"),
  ],
});

export const updateExpiryPlan = rows => expiryPlan.update(rows);
