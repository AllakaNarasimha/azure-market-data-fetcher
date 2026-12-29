import { $, api, fillExpiries, fillSymbols, post, table } from "/static/shared.js";
import { paginateTable } from "/static/data-table.js";

let strategyTicket = 0;
let strategySelectionTicket = 0;
let strategyLookupKey = "";
let strategyRunning = false;
function updateStrategyRunButton() {
  $("run-strategy").disabled = strategyRunning || $("strategy-expiry").disabled || !$("strategy-expiry").value;
}
export function invalidateStrategy() {
  strategyTicket++;
  $("strategy-message").textContent = "";
  $("strategy-results").replaceChildren();
}
export function setStrategySymbols(symbols) {
  const previous = $("strategy-symbol").value;
  fillSymbols($("strategy-symbol"), symbols);
  if (previous !== $("strategy-symbol").value) invalidateStrategy();
  if ($("strategy-day").value) loadStrategyExpiries();
}
export function strategyDefaults() {
  if (!$("strategy-day").value) $("strategy-day").value = $("day").value;
  const key = `${$("strategy-symbol").value}\n${$("strategy-day").value}`;
  if (strategyLookupKey !== key) loadStrategyExpiries();
}
export async function loadStrategyExpiries() {
  const mine = ++strategySelectionTicket;
  const symbol = $("strategy-symbol").value, day = $("strategy-day").value;
  const expiry = $("strategy-expiry"), previous = expiry.value;
  strategyLookupKey = `${symbol}\n${day}`;
  invalidateStrategy();
  expiry.replaceChildren();
  expiry.disabled = true;
  updateStrategyRunButton();
  if (!symbol || !day) {
    $("strategy-expiry-note").textContent = "Select a symbol and trading day to see saved expiries.";
    return;
  }
  $("strategy-expiry-note").textContent = "Loading saved expiries...";
  try {
    let result;
    do {
      result = await api("selector", { symbol });
      if (mine !== strategySelectionTicket) return;
      if (result.state === "pending") await new Promise(resolve => setTimeout(resolve, 500));
      if (mine !== strategySelectionTicket) return;
    } while (result.state === "pending");
    const expiries = [...(result.days[day] || [])].sort();
    fillExpiries(expiry, expiries, expiries.includes(previous) ? previous : expiries[0]);
    expiry.disabled = !expiries.length;
    $("strategy-expiry-note").textContent = expiries.length ? "" : "No saved option expiries are available for this symbol and trading day.";
    updateStrategyRunButton();
  } catch (error) {
    if (mine !== strategySelectionTicket) return;
    strategyLookupKey = "";
    $("strategy-expiry-note").textContent = `Unable to load saved expiries: ${error.message}`;
  }
}
function addStrategyLeg() {
  const fragment = $("strategy-leg-template").content.cloneNode(true);
  const row = fragment.querySelector(".strategy-leg");
  row.querySelector(".remove-leg").onclick = () => { row.remove(); invalidateStrategy(); };
  const add = row.querySelector(".add-leg-conditions"), container = row.querySelector(".leg-conditions");
  add.onclick = () => {
    add.hidden = true;
    container.appendChild(conditionGroup(0, () => { add.hidden = false; }));
    invalidateStrategy();
  };
  $("strategy-legs").appendChild(fragment);
  invalidateStrategy();
}
function conditionGroup(depth, onRemove = () => {}) {
  const group = document.createElement("fieldset");
  group.className = "condition-group";
  group.innerHTML = `<legend>Entry conditions</legend><div class="condition-controls">
    <label>Match <select class="group-operator"><option value="all">All (AND)</option><option value="any">Any (OR)</option></select></label>
    <button class="add-rule" type="button">Add rule</button><button class="add-group" type="button">Add group</button>
    <button class="remove-group" type="button">Remove group</button></div><div class="group-rules"></div>`;
  const rules = group.querySelector(".group-rules");
  group.querySelector(".add-rule").onclick = () => { rules.appendChild(conditionRule()); invalidateStrategy(); };
  group.querySelector(".add-group").onclick = () => { rules.appendChild(conditionGroup(depth + 1)); invalidateStrategy(); };
  group.querySelector(".add-group").disabled = depth >= 4;
  group.querySelector(".remove-group").onclick = () => { group.remove(); onRemove(); invalidateStrategy(); };
  rules.appendChild(conditionRule());
  return group;
}
function conditionRule() {
  const rule = document.createElement("div");
  rule.className = "condition-rule";
  rule.innerHTML = `<label>Metric <select class="condition-metric"><option value="time">Time</option><option value="pnl">P&amp;L amount</option>
    <option value="pnl_percent">P&amp;L %</option><option value="leg_delta">Leg delta</option><option value="net_delta">Net delta</option>
    <option value="pcr">Expiry PCR</option></select></label>
    <label>Comparison <select class="condition-comparison"><option value="ge">at least</option><option value="gt">greater than</option>
    <option value="le">at most</option><option value="lt">less than</option><option value="eq">equals</option></select></label>
    <label>Value <input class="condition-value" type="time" value="09:15" required></label>
    <label class="basis-label" hidden>P&amp;L % basis <select class="condition-basis"><option value="premium">Open-leg entry premium</option>
    <option value="capital">Entered capital</option></select></label>
    <label class="capital-label" hidden>Capital <input class="condition-capital" type="number" min="0.01" step="any"></label>
    <button class="remove-rule" type="button">Remove rule</button>`;
  const metric = rule.querySelector(".condition-metric"), value = rule.querySelector(".condition-value");
  const basis = rule.querySelector(".condition-basis"), capital = rule.querySelector(".condition-capital");
  function update() {
    const isTime = metric.value === "time", isPercent = metric.value === "pnl_percent";
    if (value.type !== (isTime ? "time" : "number")) {
      value.type = isTime ? "time" : "number";
      value.value = isTime ? "09:15" : "0";
      value.step = isTime ? "60" : "any";
    }
    rule.querySelector(".basis-label").hidden = !isPercent;
    rule.querySelector(".capital-label").hidden = !isPercent || basis.value !== "capital";
    capital.required = isPercent && basis.value === "capital";
  }
  metric.onchange = update;
  basis.onchange = update;
  rule.querySelector(".remove-rule").onclick = () => { rule.remove(); invalidateStrategy(); };
  return rule;
}
function readConditionGroup(group) {
  const rules = [...group.querySelector(":scope > .group-rules").children].map(item => {
    if (item.classList.contains("condition-group")) return readConditionGroup(item);
    const metric = item.querySelector(".condition-metric").value, input = item.querySelector(".condition-value");
    const rule = { metric, comparison: item.querySelector(".condition-comparison").value,
      value: metric === "time" ? input.value : input.valueAsNumber };
    if (metric === "pnl_percent") {
      rule.basis = item.querySelector(".condition-basis").value;
      if (rule.basis === "capital") rule.capital = item.querySelector(".condition-capital").valueAsNumber;
    }
    return rule;
  });
  return { operator: group.querySelector(":scope > .condition-controls .group-operator").value, rules };
}
function resultTable(label, headers, rows) {
  const region = document.createElement("div");
  region.className = "table-scroll";
  region.setAttribute("role", "region");
  region.setAttribute("aria-label", label);
  region.appendChild(table(headers, rows));
  return region;
}
$("add-leg").onclick = addStrategyLeg;
$("strategy-form").addEventListener("input", invalidateStrategy);
$("strategy-form").addEventListener("change", invalidateStrategy);
$("strategy-symbol").addEventListener("change", loadStrategyExpiries);
$("strategy-day").addEventListener("input", loadStrategyExpiries);
$("strategy-form").onsubmit = async event => {
  event.preventDefault();
  const legs = [...$("strategy-legs").querySelectorAll(".strategy-leg")].map(row => {
    const leg = { strike: row.querySelector(".leg-strike").value.trim(), option_type: row.querySelector(".leg-type").value,
      side: row.querySelector(".leg-side").value, quantity: row.querySelector(".leg-quantity").valueAsNumber };
    const group = row.querySelector(".leg-conditions > .condition-group");
    if (group) leg.conditions = readConditionGroup(group);
    return leg;
  });
  if (!legs.length) {
    $("strategy-message").textContent = "Add at least one option leg.";
    return;
  }
  const mine = ++strategyTicket;
  $("strategy-results").replaceChildren();
  $("strategy-message").textContent = "Calculating...";
  strategyRunning = true;
  updateStrategyRunButton();
  try {
    if (legs.some(leg => leg.conditions) && !(await api("config")).strategy_conditions) {
      throw new Error("Conditional entries require a viewer restart before they can run.");
    }
    const result = await post("strategy", {
      symbol: $("strategy-symbol").value, day: $("strategy-day").value, expiry: $("strategy-expiry").value,
      entry_time: $("strategy-entry").value, end_time: $("strategy-end").value,
      entry_price: $("strategy-price").value, legs,
    });
    if (mine !== strategyTicket) return;
    $("strategy-results").replaceChildren(resultTable("Strategy P&L", ["Date and time", "P&L"],
      result.rows.map(row => [row.datetime.replace("T", " "), row.pnl.toFixed(2)])));
    const last = result.rows[result.rows.length - 1];
    let message = last ? `${result.rows.length} complete-price minutes. Last P&L at ${last.datetime.replace("T", " ")}: ${last.pnl.toFixed(2)}.` : "No legs entered in the selected range.";
    if (result.entries) {
      $("strategy-results").appendChild(resultTable("Strategy entries", ["Leg", "Status", "Strike", "Signal", "Entry", "Minutes skipped for missing data"],
        result.entries.map((entry, index) => [index + 1, entry.status, entry.strike ?? "-", entry.signal ?? "-", entry.entry ?? "-", entry.missing_minutes])));
      message += " P&L includes legs that have entered; missing-data minutes are listed below.";
    }
    $("strategy-results").querySelectorAll("table").forEach(element => paginateTable(element));
    $("strategy-message").textContent = message;
  } catch (error) {
    if (mine === strategyTicket) $("strategy-message").textContent = error.message;
  } finally {
    strategyRunning = false;
    updateStrategyRunButton();
  }
};
addStrategyLeg();
