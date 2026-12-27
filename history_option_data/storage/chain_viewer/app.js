const $ = id => document.getElementById(id);
let ticket = 0;
let selectionTicket = 0;
let dayExpiries = {};
const tabs = [...document.querySelectorAll('[role="tab"]')];

function selectTab(tab, focus = false) {
  tabs.forEach(item => {
    const active = item === tab;
    item.setAttribute("aria-selected", String(active));
    item.tabIndex = active ? 0 : -1;
    $(item.getAttribute("aria-controls")).hidden = !active;
  });
  if (tab.id === "tab-strategy") strategyDefaults();
  if (focus) tab.focus();
}
tabs.forEach((tab, index) => {
  tab.onclick = () => selectTab(tab);
  tab.onkeydown = event => {
    let target;
    if (event.key === "ArrowRight") target = (index + 1) % tabs.length;
    else if (event.key === "ArrowLeft") target = (index + tabs.length - 1) % tabs.length;
    else if (event.key === "Home") target = 0;
    else if (event.key === "End") target = tabs.length - 1;
    else return;
    event.preventDefault();
    selectTab(tabs[target], true);
  };
});

async function api(path, params = {}) {
  const response = await fetch(`/api/${path}?${new URLSearchParams(params)}`);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error);
  return body;
}
async function post(path, body = {}) {
  const response = await fetch(`/api/${path}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}
function downloadInput() {
  return { symbol: $("download-symbol").value.trim(), start: $("download-start").value, end: $("download-end").value };
}
function downloadError(error) { $("download-message").textContent = error.message; }
let holidays = new Set();
function utcDate(year, month, day) {
  const date = new Date(0);
  date.setUTCFullYear(year, month, day);
  date.setUTCHours(0, 0, 0, 0);
  return date;
}
function parseTradingDate(value) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return null;
  const [year, month, day] = value.split("-").map(Number);
  const date = utcDate(year, month - 1, day);
  return year > 0 && date.getUTCFullYear() === year && date.getUTCMonth() === month - 1 && date.getUTCDate() === day
    ? date : null;
}
function dateValue(date) { return date.toISOString().slice(0, 10); }
function isClosed(date) { return date.getUTCDay() === 0 || date.getUTCDay() === 6 || holidays.has(dateValue(date)); }
function validateTradingDate(input) {
  const date = parseTradingDate(input.value);
  input.setCustomValidity(!input.value ? "" : !date ? "Enter a valid date in YYYY-MM-DD format." :
    isClosed(date) ? "Select a trading day; weekends and known NSE holidays are closed." : "");
}
function calendarButton(text, label, action) {
  const button = document.createElement("button");
  button.type = "button";
  button.textContent = text;
  button.setAttribute("aria-label", label);
  button.onclick = action;
  return button;
}
function showCalendar(id, month) {
  const input = $(id), panel = $(`${id}-calendar`), picker = $(`${id}-picker`);
  const year = month.getUTCFullYear(), index = month.getUTCMonth();
  const header = document.createElement("div");
  header.className = "calendar-header";
  const title = document.createElement("strong");
  title.textContent = month.toLocaleDateString("en-IN", { month: "long", year: "numeric", timeZone: "UTC" });
  const move = offset => {
    showCalendar(id, utcDate(year, index + offset, 1));
    panel.querySelector(offset < 0 ? '[aria-label="Previous month"]' : '[aria-label="Next month"]').focus();
  };
  header.append(calendarButton("<", "Previous month", () => move(-1)), title,
    calendarButton(">", "Next month", () => move(1)));
  const grid = document.createElement("table"), heading = grid.createTHead().insertRow();
  ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"].forEach(name => {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = name;
    heading.appendChild(cell);
  });
  const body = grid.createTBody(), first = utcDate(year, index, 1);
  const days = utcDate(year, index + 1, 0).getUTCDate();
  let row;
  for (let slot = 0; slot < first.getUTCDay() + days; slot++) {
    if (slot % 7 === 0) row = body.insertRow();
    const cell = row.insertCell(), day = slot - first.getUTCDay() + 1;
    if (day < 1) continue;
    const date = utcDate(year, index, day), value = dateValue(date);
    const button = calendarButton(String(day), value, () => {
      input.value = value;
      input.dispatchEvent(new Event("input", { bubbles: true }));
      panel.hidden = true;
      picker.setAttribute("aria-expanded", "false");
      picker.focus();
    });
    button.disabled = isClosed(date);
    if (button.disabled) button.title = "Weekend or known NSE holiday";
    cell.appendChild(button);
  }
  panel.replaceChildren(header, grid);
}
async function loadHolidays() {
  holidays = new Set(await api("holidays"));
  ["download-start", "download-end"].forEach(id => {
    const input = $(id), panel = $(`${id}-calendar`), picker = $(`${id}-picker`);
    input.disabled = false;
    picker.disabled = false;
    input.addEventListener("input", () => validateTradingDate(input));
    picker.onclick = () => {
      panel.hidden = !panel.hidden;
      picker.setAttribute("aria-expanded", String(!panel.hidden));
      if (!panel.hidden) {
        const selected = parseTradingDate(input.value), today = new Date();
        showCalendar(id, selected || utcDate(today.getFullYear(), today.getMonth(), 1));
      }
    };
    panel.onkeydown = event => {
      if (event.key === "Escape") {
        panel.hidden = true;
        picker.setAttribute("aria-expanded", "false");
        picker.focus();
      }
    };
  });
  $("check-availability").disabled = false;
  $("queue-download").disabled = false;
}
function table(headers, rows) {
  const element = document.createElement("table"), head = element.createTHead().insertRow();
  headers.forEach(text => {
    const cell = document.createElement("th");
    cell.scope = "col";
    cell.textContent = text;
    head.appendChild(cell);
  });
  const body = element.createTBody();
  rows.forEach(values => {
    const row = body.insertRow();
    values.forEach(value => {
      const cell = row.insertCell();
      if (value instanceof Node) cell.appendChild(value);
      else cell.textContent = value;
    });
  });
  return element;
}
let availabilityTicket = 0;
let availabilityRequest = null;
let availabilityResult = null;
let currentJobs = [];
let lastLocalRefresh = 0;
let localRefreshNeeded = false;
function renderAvailability() {
  if (!availabilityResult) return;
  const input = downloadInput();
  $("availability").replaceChildren(table(
    ["Date", "Expiry", "Status", "Underlying", "Options downloaded", "Options with Greeks",
      "Options without Greeks", "No improvement after retry", "Greeks not provided", "Greek coverage unknown", "ATM window", "Discovery"],
    availabilityResult.days.flatMap(day => day.expiry_details.length
      ? day.expiry_details.map(expiry => {
        const job = currentJobs.find(item => item.state === "running" && item.progress &&
          item.symbol === input.symbol && item.start <= day.day && day.day <= item.end &&
          item.progress.expiry === expiry.expiry);
        const status = job
          ? `in progress (${job.progress.processed} / ${job.progress.total} contracts processed, ${job.progress.failed} failed; saved: ${expiry.status})`
          : expiry.status;
        return [day.day, expiry.expiry, status, day.underlying ? "Yes" : "No",
          `${expiry.options_downloaded} / ${expiry.options_expected ?? "unknown"}`,
          expiry.options_with_greeks, expiry.options_without_greeks, expiry.options_no_improvement,
          expiry.options_greeks_not_provided, expiry.options_unknown_greeks,
          expiry.greek_window_complete ? "Complete" : "Incomplete",
          day.expiry_discovery_complete ? "Complete" : "Unknown"];
      })
      : [[day.day, "-", day.expiry_discovery_complete ? "No expiries" : "Unknown", day.underlying ? "Yes" : "No",
        "-", "-", "-", "-", "-", "-", "-", day.expiry_discovery_complete ? "Complete" : "Unknown"]]),
  ));
}
async function checkAvailability(local = false) {
  if (!$("download-form").reportValidity()) return;
  if (!$("availability-strikes").reportValidity()) return;
  if (local && availabilityRequest !== null) return;
  const mine = ++availabilityTicket;
  const input = downloadInput();
  availabilityRequest = mine;
  if (!local) $("download-message").textContent = "Discovering expiries and checking saved data...";
  try {
    let result;
    do {
      if (mine !== availabilityTicket) return;
      result = await api("availability", { ...input, local: local ? "1" : "0",
        greek_strikes_each_side: $("availability-strikes").value });
      if (mine !== availabilityTicket) return;
      if (result.state === "pending") await new Promise(resolve => setTimeout(resolve, 500));
    } while (result.state === "pending");
    availabilityResult = result;
    renderAvailability();
    $("download-message").textContent =
      "Greek counts cover only candles known to be within the selected ATM range. An incomplete ATM window means some candles could not be checked. Download status still covers all listed options. Active history has no historical Greeks.";
  } catch (error) {
    if (mine === availabilityTicket) throw error;
  } finally {
    if (availabilityRequest === mine) availabilityRequest = null;
  }
}
let previousStates = new Map();
async function refreshJobs() {
  const jobs = await api("jobs");
  let refreshData = false;
  const dailyTotals = new Map();
  let unknownDateCalls = 0, dailyDataAvailable = true;
  const rows = jobs.map(job => {
    if (previousStates.get(job.id) !== job.state &&
        ["completed", "paused", "terminated", "failed"].includes(job.state)) refreshData = true;
    const actions = document.createElement("span");
    const options = job.state === "running" ? ["pause", "terminate"] :
      job.state === "queued" ? ["pause", "terminate"] :
      job.state === "pause_requested" ? ["terminate"] :
      job.state === "paused" ? ["resume", "terminate"] : [];
    options.forEach(action => {
      const button = document.createElement("button");
      button.type = "button";
      button.textContent = action[0].toUpperCase() + action.slice(1);
      button.setAttribute("aria-label", `${button.textContent} ${job.symbol} job ${job.id}`);
      button.onclick = () => post(`jobs/${job.id}/${action}`).then(refreshJobs).catch(downloadError);
      actions.appendChild(button);
    });
    const progress = job.state === "running" && job.progress
      ? `${job.progress.expiry}: ${job.progress.processed} / ${job.progress.total} contracts processed, ${job.progress.failed} failed`
      : "-";
    let dailyCalls = "Unavailable; restart viewer";
    if (Array.isArray(job.daily_calls) && Number.isInteger(job.unknown_date_calls)) {
      const entries = job.daily_calls.map(item => {
        dailyTotals.set(item.day, (dailyTotals.get(item.day) || 0) + item.calls);
        return `${item.day}: ${item.calls}`;
      });
      unknownDateCalls += job.unknown_date_calls;
      if (job.unknown_date_calls) entries.push(`Unknown date: ${job.unknown_date_calls}`);
      dailyCalls = entries.join(", ") || "-";
    } else dailyDataAvailable = false;
    return [job.id, job.symbol, `${job.start} to ${job.end}`, job.retry_missing_greeks ? "Yes" : "No",
      job.force_retry_missing_greeks ? "Yes" : "No",
      job.state, job.phase, progress, job.calls, dailyCalls, job.error || "-", actions];
  });
  previousStates = new Map(jobs.map(job => [job.id, job.state]));
  currentJobs = jobs;
  $("jobs").replaceChildren(table(["ID", "Symbol", "Trading dates", "Retry Greeks", "Force retry", "State", "Stage", "Expiry progress", "Broker calls", "Calls by date (IST)", "Error", "Actions"], rows));
  if (!dailyDataAvailable) {
    $("broker-call-summary").textContent = "Daily call counts are unavailable until the viewer is restarted.";
  } else {
    const dailyRows = [...dailyTotals].sort(([first], [second]) => first.localeCompare(second));
    if (unknownDateCalls) dailyRows.push(["Unknown date", unknownDateCalls]);
    if (dailyRows.length) $("broker-call-summary").replaceChildren(table(["Execution date", "Broker calls"], dailyRows));
    else $("broker-call-summary").textContent = "No broker calls recorded.";
  }
  const expiryRows = jobs.flatMap(job => {
    if (!job.expiries?.length) {
      const state = ["queued", "running"].includes(job.state) ? "Waiting for expiry discovery" : "Not recorded for this job";
      return [[job.id, job.symbol, `${job.start} to ${job.end}`, "-", state, "-", "-"]];
    }
    return job.expiries.map(expiry => {
      let state = expiry.state.replaceAll("_", " ");
      if (expiry.state === "pending" && ["completed", "failed", "terminated"].includes(job.state)) state = "not processed";
      if (expiry.state === "running" && job.state === "pause_requested") state = "pausing";
      if (expiry.state === "running" && job.state === "terminate_requested") state = "terminating";
      const count = expiry.total == null ? "-" : `${expiry.processed} / ${expiry.total}`;
      return [job.id, job.symbol, `${job.start} to ${job.end}`, expiry.expiry, state, count, expiry.failed ?? "-"];
    });
  });
  $("job-expiries").replaceChildren(table(
    ["Job ID", "Symbol", "Trading dates", "Expiry", "Processing status", "Contracts processed", "Failed"], expiryRows,
  ));
  renderAvailability();
  const input = downloadInput();
  const matchingActiveJob = jobs.some(job => job.symbol === input.symbol &&
    job.start <= input.end && input.start <= job.end &&
    ["running", "pause_requested", "terminate_requested"].includes(job.state));
  if (refreshData) localRefreshNeeded = true;
  if (availabilityResult && availabilityRequest === null &&
      (localRefreshNeeded || (matchingActiveJob && Date.now() - lastLocalRefresh >= 5000))) {
    localRefreshNeeded = false;
    lastLocalRefresh = Date.now();
    checkAvailability(true).catch(downloadError);
  }
  if (refreshData) {
    await loadDownloadSymbols();
    await loadSymbols();
  }
}
$("check-availability").onclick = () => checkAvailability().catch(downloadError);
$("retry-missing-greeks").onchange = () => {
  $("force-retry-greeks").disabled = !$("retry-missing-greeks").checked;
  if ($("force-retry-greeks").disabled) $("force-retry-greeks").checked = false;
};
["download-symbol", "download-start", "download-end", "availability-strikes"].forEach(id => $(id).addEventListener("input", () => {
  availabilityTicket++;
  availabilityRequest = null;
  availabilityResult = null;
  $("availability").replaceChildren();
}));
$("download-form").onsubmit = async event => {
  event.preventDefault();
  try {
    await post("jobs", { ...downloadInput(), retry_missing_greeks: $("retry-missing-greeks").checked,
      force_retry_missing_greeks: $("force-retry-greeks").checked });
    $("download-message").textContent = "Download queued.";
    await refreshJobs();
    if (!availabilityResult && availabilityRequest === null && $("availability-strikes").checkValidity()) {
      checkAvailability(true).catch(downloadError);
    }
  } catch (error) { downloadError(error); }
};
function fill(select, values, keep) {
  select.replaceChildren(...values.map(value => new Option(value, value)));
  select.value = values.includes(keep) ? keep : values[values.length - 1] ?? "";
}
function fillSymbols(select, values) {
  fill(select, values, values.includes(select.value) ? select.value : values[0]);
}
let strategyTicket = 0;
let strategySelectionTicket = 0;
let strategyLookupKey = "";
let strategyRunning = false;
function updateStrategyRunButton() {
  $("run-strategy").disabled = strategyRunning || $("strategy-expiry").disabled || !$("strategy-expiry").value;
}
function invalidateStrategy() {
  strategyTicket++;
  $("strategy-message").textContent = "";
  $("strategy-results").replaceChildren();
}
function strategyDefaults() {
  if (!$("strategy-day").value) $("strategy-day").value = $("day").value;
  const key = `${$("strategy-symbol").value}\n${$("strategy-day").value}`;
  if (strategyLookupKey !== key) loadStrategyExpiries();
}
async function loadStrategyExpiries() {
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
    fill(expiry, expiries, expiries.includes(previous) ? previous : expiries[0]);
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
    $("strategy-results").replaceChildren(table(["Date and time", "P&L"],
      result.rows.map(row => [row.datetime.replace("T", " "), row.pnl.toFixed(2)])));
    const last = result.rows[result.rows.length - 1];
    let message = last ? `${result.rows.length} complete-price minutes. Last P&L at ${last.datetime.replace("T", " ")}: ${last.pnl.toFixed(2)}.` : "No legs entered in the selected range.";
    if (result.entries) {
      $("strategy-results").appendChild(table(["Leg", "Status", "Strike", "Signal", "Entry", "Minutes skipped for missing data"],
        result.entries.map((entry, index) => [index + 1, entry.status, entry.strike ?? "-", entry.signal ?? "-", entry.entry ?? "-", entry.missing_minutes])));
      message += " P&L includes legs that have entered; missing-data minutes are listed below.";
    }
    $("strategy-message").textContent = message;
  } catch (error) {
    if (mine === strategyTicket) $("strategy-message").textContent = error.message;
  } finally {
    strategyRunning = false;
    updateStrategyRunButton();
  }
};
addStrategyLeg();
async function loadDownloadSymbols() {
  const previous = $("download-symbol").value;
  fillSymbols($("download-symbol"), await api("download-symbols"));
  if (previous !== $("download-symbol").value) {
    availabilityTicket++;
    availabilityRequest = null;
    availabilityResult = null;
    $("availability").replaceChildren();
  }
}
function fail(error) { $("message").textContent = error.message; $("chain").innerHTML = ""; }

async function select(work) {
  const mine = ++selectionTicket;
  ticket++;
  $("chain").replaceChildren();
  $("chain").classList.remove("busy");
  try { await work(mine); }
  catch (error) { if (mine === selectionTicket) fail(error); }
}
function clearSelectors(...ids) { ids.forEach(id => $(id).replaceChildren()); }
function loadSymbols() {
  return select(async mine => {
    const symbols = await api("symbols");
    if (mine !== selectionTicket) return;
    fillSymbols($("symbol"), symbols);
    const previousStrategySymbol = $("strategy-symbol").value;
    fillSymbols($("strategy-symbol"), symbols);
    if (previousStrategySymbol !== $("strategy-symbol").value) invalidateStrategy();
    if ($("strategy-day").value) loadStrategyExpiries();
    if (!$("symbol").value) {
      dayExpiries = {};
      clearSelectors("day", "expiry", "time");
      $("message").textContent = "No saved option chains are available yet.";
      return;
    }
    await loadDays(mine);
  });
}
async function loadDays(mine) {
  const symbol = $("symbol").value;
  const previous = { day: $("day").value, expiry: $("expiry").value, time: $("time").value };
  dayExpiries = {};
  clearSelectors("day", "expiry", "time");
  $("message").textContent = "Scanning saved option data...";
  let result;
  do {
    result = await api("selector", { symbol });
    if (mine !== selectionTicket) return;
    if (result.state === "pending") await new Promise(resolve => setTimeout(resolve, 500));
    if (mine !== selectionTicket) return;
  } while (result.state === "pending");
  dayExpiries = result.days;
  const days = Object.keys(dayExpiries).sort().reverse();
  fill($("day"), days, days.includes(previous.day) ? previous.day : days[0]);
  if (!$("day").value) {
    $("message").textContent = "No saved option candles are available for this symbol.";
    return;
  }
  await loadExpiries(mine, $("day").value === previous.day ? previous.expiry : "", previous.time);
}
async function loadExpiries(mine, keepExpiry = "", keepTime = $("time").value) {
  const expiries = [...(dayExpiries[$("day").value] || [])].sort();
  fill($("expiry"), expiries, expiries.includes(keepExpiry) ? keepExpiry : expiries[0]);
  if (!$("expiry").value) {
    clearSelectors("time");
    $("message").textContent = "No saved option expiries are available for this day.";
    return;
  }
  strategyDefaults();
  await loadTimes(mine, keepTime);
}
async function loadTimes(mine, keep = $("time").value) {
  clearSelectors("time");
  const times = await api("minutes", { symbol: $("symbol").value, expiry: $("expiry").value, day: $("day").value });
  if (mine !== selectionTicket) return;
  fill($("time"), times, typeof keep === "function" ? keep(times) : keep);
  if (!$("time").value) {
    $("message").textContent = "No saved option minutes are available for this day and expiry.";
    return;
  }
  await loadChain();
}
async function loadChain() {
  if (!$("symbol").value || !$("day").value || !$("expiry").value || !$("time").value) return;
  const mine = ++ticket;
  $("chain").classList.add("busy");
  try {
    const chain = await api("chain", {
      symbol: $("symbol").value, expiry: $("expiry").value, at: `${$("day").value} ${$("time").value}`,
      each: $("each").value, greeks: $("greeks").checked ? "1" : "0",
    });
    if (mine === ticket) { $("message").textContent = ""; draw(chain); }
  } catch (error) { if (mine === ticket) fail(error); }
  finally { if (mine === ticket) $("chain").classList.remove("busy"); }
}
const toMinutes = time => Number(time.slice(0, 2)) * 60 + Number(time.slice(3, 5));
// Moves `direction` (1 or -1) by the step size to the nearest listed minute, or to the first/last one at the edge.
// Pressing again at the edge moves to the first minute of the next day (or the last minute of the previous day).
function step(direction) {
  const select = $("time"), minutes = [...select.options].map(option => toMinutes(option.value));
  if (!minutes.length) return;
  const interval = Math.max(1, Math.floor(Number($("interval").value)) || 1);
  const target = toMinutes(select.value) + direction * interval;
  let next = direction > 0 ? minutes.findIndex(m => m >= target) : minutes.findLastIndex(m => m <= target);
  if (next < 0) next = direction > 0 ? minutes.length - 1 : 0;
  if (next !== select.selectedIndex) { select.selectedIndex = next; loadChain(); }
  else stepDay(direction);
}
function stepDay(direction) {
  const day = $("day"), index = day.selectedIndex - direction;
  if (index < 0 || index >= day.options.length) return;
  day.selectedIndex = index;
  select(mine => loadExpiries(mine, "",
    direction > 0 ? times => times[0] : times => times[times.length - 1]));
}

const num = (v, digits = 2) => v == null ? '<span class="muted">-</span>' : Number(v).toLocaleString("en-IN", { maximumFractionDigits: digits });
const FORMATS = {
  int: v => num(v, 0), price: v => num(v, 2), percent: v => num(v, 2), decimal: v => num(v, 4),
};
function cell(row, column) {
  const value = row[column.key], body = (FORMATS[column.format] || num)(value);
  if (column.side === "strike") return `<td class="strike">${body}</td>`;
  const side = column.side === "call" ? "ce" : "pe", itm = row[`${column.side}_itm`];
  if (column.key.endsWith("_change")) {
    const tone = value > 0 ? "up" : value < 0 ? "down" : "";
    return `<td class="${itm ? "itm" : ""}"><span class="${tone}">${body}</span></td>`;
  }
  if (column.key.endsWith("_oi")) return `<td class="oi ${column.side}" style="--w:${row[side + "_oi_bar"]}%">${body}</td>`;
  const stale = column.key.endsWith("_ltp") && row[side + "_stale"] ? ' title="no candle this minute; last known price"' : "";
  return `<td class="${itm ? "itm" : ""}"${stale}>${body}${stale ? "*" : ""}</td>`;
}
function draw(chain) {
  const head = chain.columns.map(c => `<th class="${c.side === "strike" ? "strike" : ""}">${c.label}</th>`).join("");
  const body = chain.rows.map(row =>
    `<tr class="${row.is_atm ? "atm" : ""}">${chain.columns.map(c => cell(row, c)).join("")}</tr>`).join("");
  const s = chain.summary;
  $("chain").innerHTML = `<p id="summary"><b>${chain.symbol}</b> expiry ${chain.expiry} at ${chain.at.replace("T", " ")}
    &nbsp;|&nbsp; Spot ${num(chain.spot)} &nbsp; ATM ${chain.atm_strike} &nbsp; Lot size ${chain.lot_size ?? "-"}${chain.lot_size_is_today_value ? ' <span class="muted">(today\'s value, may differ for this expiry)</span>' : ""}
    &nbsp;|&nbsp; Call OI ${num(s.call_oi, 0)} &nbsp; Put OI ${num(s.put_oi, 0)} &nbsp; PCR ${s.pcr == null ? "-" : s.pcr.toFixed(2)} &nbsp; Max pain ${s.max_pain ?? "-"}
    &nbsp;|&nbsp; <span class="muted">Volume and OI are quantity (contracts x lot size); * = last known price</span></p>
    <table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

$("symbol").onchange = () => select(loadDays);
$("day").onchange = () => select(mine => loadExpiries(mine));
$("expiry").onchange = () => select(mine => loadTimes(mine));
$("time").onchange = $("each").onchange = $("greeks").onchange = loadChain;
$("prev").onclick = () => step(-1);
$("next").onclick = () => step(1);
document.onkeydown = e => {
  if ($("panel-chain").hidden) return;
  if (["SELECT", "INPUT", "BUTTON"].includes(e.target.tagName)) return;
  if (e.key === "ArrowLeft") step(-1);
  if (e.key === "ArrowRight") step(1);
};
loadSymbols().catch(fail);
loadDownloadSymbols().catch(downloadError);
loadHolidays().catch(error => downloadError(new Error(`Unable to load trading holidays: ${error.message}`)));
refreshJobs().catch(downloadError);
setInterval(() => refreshJobs().catch(downloadError), 2000);
