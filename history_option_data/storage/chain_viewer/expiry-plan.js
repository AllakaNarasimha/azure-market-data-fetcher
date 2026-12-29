import { column, DataTable } from "./data-table.js";

const expiryPlan = new DataTable({
  id: "expiry-plan-table", columns: [
    column("jobId", "Job ID"),
    column("symbol", "Symbol"),
    column("tradingDates", "Trading dates"),
    column("expiry", "Expiry"),
    column("status", "Processing status"),
    column("processed", "Contracts processed", {
      formatter: (value, row) => value == null ? "-" : `${value} / ${Number.isFinite(row.total) ? row.total : "-"}` }),
    column("failed", "Failed"),
  ],
});

export const updateExpiryPlan = rows => expiryPlan.update(rows);
