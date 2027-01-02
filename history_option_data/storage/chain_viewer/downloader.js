import { $, api, fillSymbols, post } from "/static/shared.js";
import { loadSymbols } from "/static/chain.js";
import { updateExpiryPlan } from "/static/expiry-plan.js";
import { createContractEvents, createDownloadTables, createMissingDataDetails } from "/static/download-tables.js";
import { isHistoryOnlySymbol, JobView } from "/static/job-view.js";

function downloadInput() {
  return { symbol: $("download-symbol").value.trim(), start: $("download-start").value, end: $("download-end").value };
}
let settingsSnapshot = null;
let settingsVersion = 0;
export function downloadError(error) { $("download-message").textContent = error.message; }
export function updateRetryDefaults(previous, settings) {
  const retry = $("retry-missing-greeks"), force = $("force-retry-greeks");
  if (previous.retry_missing_greeks !== settings.retry_missing_greeks) {
    retry.checked = settings.retry_missing_greeks;
    if (!retry.checked) force.checked = false;
  }
  if (previous.force_retry_missing_greeks !== settings.force_retry_missing_greeks) {
    force.checked = settings.force_retry_missing_greeks;
    if (force.checked) retry.checked = true;
  }
}
export function applyDownloadSettings(previous, settings) {
  const baseline = settingsSnapshot || previous;
  settingsVersion++;
  updateRetryDefaults(baseline, settings);
  if (baseline.enable_non_expired_expiries !== settings.enable_non_expired_expiries) {
    const hadAvailability = availabilityResult !== null || availabilityRequest !== null;
    invalidateAvailability(hadAvailability ? "Download configuration changed. Check availability again." : "");
  }
  settingsSnapshot = settings;
}
async function syncDownloadSettings() {
  while (true) {
    const version = settingsVersion;
    const { settings } = await api("download-settings");
    if (version !== settingsVersion) continue;
    if (settingsSnapshot === null) {
      $("retry-missing-greeks").checked = settings.retry_missing_greeks;
      $("force-retry-greeks").checked = settings.force_retry_missing_greeks;
      settingsSnapshot = settings;
      settingsVersion++;
    } else if (["enable_non_expired_expiries", "retry_missing_greeks", "force_retry_missing_greeks"]
      .some(key => settingsSnapshot[key] !== settings[key])) {
      applyDownloadSettings(settingsSnapshot, settings);
    } else {
      settingsSnapshot = settings;
    }
    return;
  }
}
function availabilityError(error) { $("availability-message").textContent = error.message; }
const downloadTables = createDownloadTables(async (id, action) => {
  try {
    const job = await post(`jobs/${id}/${action}`);
    if (action === "retry-failed") {
      preferredRetryJob = String(job.id);
      $("download-message").textContent = `Retry job ${job.id} linked to job ${id}: ${job.state}.`;
    }
    await refreshJobs();
  } catch (error) { downloadError(error); }
}, id => {
  $("retry-job").value = String(id);
  contractEvents(String(id));
  missingDataDetails(String(id));
});
const contractEvents = createContractEvents(params => post("contract-events", params),
  message => { $("contract-events-message").textContent = message; });
const missingDataDetails = createMissingDataDetails(params => post("retry-details", params),
  message => { $("retry-message").textContent = message; });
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
const MS_PER_DAY = 24 * 60 * 60 * 1000;
function periodHighlight(date, todayUtc, threeYearsAgo) {
  if (date > todayUtc || date < threeYearsAgo) return null;
  const daysAgo = Math.round((todayUtc - date) / MS_PER_DAY);
  if (daysAgo === 0 || daysAgo % 100 !== 0) return null;
  const multiple = daysAgo / 100;
  return {
    className: multiple % 2 === 1 ? "hundred-days-ago" : "older-period",
    description: `${daysAgo} days before today`,
  };
}
function showCalendar(id, month) {
  const input = $(id), panel = $(`${id}-calendar`), picker = $(`${id}-picker`);
  const year = month.getUTCFullYear(), index = month.getUTCMonth();
  const today = new Date();
  const todayUtc = utcDate(today.getFullYear(), today.getMonth(), today.getDate());
  const threeYearsAgo = utcDate(today.getFullYear() - 3, today.getMonth(), today.getDate());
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
    const period = periodHighlight(date, todayUtc, threeYearsAgo);
    if (period) {
      button.classList.add(period.className);
      button.setAttribute("aria-label", `${value}, ${period.description}`);
      button.title = period.description[0].toUpperCase() + period.description.slice(1);
    }
    if (button.disabled) button.title += `${button.title ? "; " : ""}Weekend or known NSE holiday`;
    cell.appendChild(button);
  }
  panel.replaceChildren(header, grid);
}
export async function loadHolidays() {
  const [closedDays] = await Promise.all([api("holidays"), syncDownloadSettings()]);
  holidays = new Set(closedDays);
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

let availabilityTicket = 0;
let availabilityRequest = null;
let availabilityResult = null;
let currentJobs = [];
let lastLocalRefresh = 0;
let localRefreshNeeded = false;
function invalidateAvailability(message = "") {
  availabilityTicket++;
  availabilityRequest = null;
  availabilityResult = null;
  $("availability").hidden = true;
  $("availability-message").textContent = message;
}
function renderAvailability() {
  if (!availabilityResult) return;
  const input = downloadInput();
  const rows = availabilityResult.history_only ? availabilityResult.days.map(day => ({
    availabilityDay: day.day, availabilityExpiry: "Not applicable",
    availabilityStatus: day.underlying ? "Candles saved" : "No candles saved",
    underlying: day.underlying ? "Yes" : "No", downloaded: null,
    withGreeks: "-", withoutGreeks: "-", noImprovement: "-", notProvided: "-",
    unknownGreeks: "-", window: "-", discovery: "-",
  })) : availabilityResult.days.flatMap(day => day.expiry_details.length
      ? day.expiry_details.map(expiry => {
        const job = currentJobs.find(item => item.state === "running" && item.progress &&
          item.symbol === input.symbol && item.start <= day.day && day.day <= item.end &&
          item.progress.expiry === expiry.expiry);
        const status = job
          ? `in progress (${job.progress.processed} / ${job.progress.total} contracts processed, ${job.progress.failed} failed; saved: ${expiry.status})`
          : expiry.status;
        return { availabilityDay: day.day, availabilityExpiry: expiry.expiry, availabilityStatus: status,
          underlying: day.underlying ? "Yes" : "No",
          downloaded: expiry.options_downloaded, expected: expiry.options_expected,
          withGreeks: expiry.options_with_greeks, withoutGreeks: expiry.options_without_greeks,
          noImprovement: expiry.options_no_improvement, notProvided: expiry.options_greeks_not_provided,
          unknownGreeks: expiry.options_unknown_greeks, window: expiry.greek_window_complete ? "Complete" : "Incomplete",
          discovery: day.expiry_discovery_complete ? "Complete" : "Unknown" };
      })
      : [{ availabilityDay: day.day, availabilityExpiry: "-",
        availabilityStatus: day.expiry_discovery_complete ? "No expiries" : "Unknown",
        underlying: day.underlying ? "Yes" : "No", downloaded: null, withGreeks: "-", withoutGreeks: "-",
        noImprovement: "-", notProvided: "-", unknownGreeks: "-", window: "-",
        discovery: day.expiry_discovery_complete ? "Complete" : "Unknown" }]);
  downloadTables.availability(rows);
  $("availability").hidden = false;
}
async function checkAvailability(local = false) {
  if (!$("download-form").reportValidity()) return;
  if (!$("availability-strikes").reportValidity()) return;
  if (local && availabilityRequest !== null) return;
  const mine = ++availabilityTicket;
  const input = downloadInput();
  availabilityRequest = mine;
  if (!local) $("availability-message").textContent = isHistoryOnlySymbol(input.symbol)
    ? "Checking saved index candles..." : "Discovering expiries and checking saved data...";
  try {
    let result;
    do {
      if (mine !== availabilityTicket) return;
      result = await api("availability", { ...input, local: local ? "1" : "0",
        greek_strikes_each_side: isHistoryOnlySymbol(input.symbol) ? "0" : $("availability-strikes").value });
      if (mine !== availabilityTicket) return;
      if (result.state === "pending") await new Promise(resolve => setTimeout(resolve, 500));
    } while (result.state === "pending");
    availabilityResult = result;
    renderAvailability();
    $("availability-message").textContent = result.history_only
      ? "India VIX availability checks saved index candles only. A saved candle does not guarantee complete intraday data."
      : "Greek counts cover only candles known to be within the selected ATM range. An incomplete ATM window means some candles could not be checked. Download status still covers all listed options. Active history has no historical Greeks.";
  } catch (error) {
    if (mine === availabilityTicket) throw error;
  } finally {
    if (availabilityRequest === mine) availabilityRequest = null;
  }
}
let previousStates = new Map();
let retryJobsSignature = "";
let preferredRetryJob = "";
function updateRetryJobs(jobs) {
  const select = $("retry-job"), previous = select.value, selected = preferredRetryJob || previous;
  const signature = JSON.stringify(jobs.map(job => [job.id, job.symbol, job.state]));
  if (signature !== retryJobsSignature) {
    select.replaceChildren(...jobs.map(job => {
      const option = document.createElement("option");
      option.value = String(job.id);
      option.textContent = `${job.id} - ${job.symbol} (${job.state})`;
      return option;
    }));
    retryJobsSignature = signature;
  }
  if (jobs.some(job => String(job.id) === selected)) select.value = selected;
  preferredRetryJob = "";
  contractEvents(select.value);
  missingDataDetails(select.value);
}
$("retry-job").onchange = () => { contractEvents($("retry-job").value); missingDataDetails($("retry-job").value); };

function renderBrokerCalls(jobs) {
  const { available, rows } = JobView.callTotals(jobs);
  const visible = available && rows.length > 0;
  $("broker-call-summary").hidden = !visible;
  $("broker-call-message").textContent = !available ? "Daily call counts are unavailable until the viewer is restarted."
    : visible ? "" : "No broker calls recorded.";
  if (visible) downloadTables.brokerCalls(rows);
}
function hasNewlyFinishedJob(jobs) {
  return jobs.some(job => previousStates.get(job.id) !== job.state &&
    ["completed", "paused", "terminated", "failed"].includes(job.state));
}

export async function refreshJobs() {
  const [jobs] = await Promise.all([api("jobs"), syncDownloadSettings()]);
  const refreshData = hasNewlyFinishedJob(jobs);
  previousStates = new Map(jobs.map(job => [job.id, job.state]));
  currentJobs = jobs;
  downloadTables.jobs(jobs.map(JobView.queueRow));
  updateRetryJobs(jobs);
  renderBrokerCalls(jobs);
  updateExpiryPlan(JobView.expiryRows(jobs));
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
    checkAvailability(true).catch(availabilityError);
  }
  if (refreshData) {
    await loadDownloadSymbols();
    await loadSymbols();
  }
}
$("check-availability").onclick = () => checkAvailability().catch(availabilityError);
$("retry-missing-greeks").onchange = () => {
  if (!$("retry-missing-greeks").checked) $("force-retry-greeks").checked = false;
};
$("force-retry-greeks").onchange = () => {
  if ($("force-retry-greeks").checked) $("retry-missing-greeks").checked = true;
};
function updateSymbolControls() {
  const historyOnly = isHistoryOnlySymbol(downloadInput().symbol);
  ["retry-missing-greeks", "force-retry-greeks", "availability-strikes"].forEach(id => { $(id).disabled = historyOnly; });
  $("download-symbol-note").textContent = historyOnly
    ? "India VIX downloads index candles only. Options, Greeks and expiry discovery do not apply. Index history calls are not counted in the queue."
    : "";
}
["download-symbol", "download-start", "download-end", "availability-strikes"].forEach(id =>
  $(id).addEventListener("input", () => invalidateAvailability()));
$("download-symbol").addEventListener("input", updateSymbolControls);
$("download-form").onsubmit = async event => {
  event.preventDefault();
  try {
    await syncDownloadSettings();
    const input = downloadInput(), historyOnly = isHistoryOnlySymbol(input.symbol);
    const job = await post("jobs", { ...input, retry_missing_greeks: !historyOnly && $("retry-missing-greeks").checked,
      force_retry_missing_greeks: !historyOnly && $("force-retry-greeks").checked });
    $("download-message").textContent = JobView.queueMessage(job);
    preferredRetryJob = String(job.id);
    await refreshJobs();
    if (!availabilityResult && availabilityRequest === null && $("availability-strikes").checkValidity()) {
      checkAvailability(true).catch(availabilityError);
    }
  } catch (error) { downloadError(error); }
};

export async function loadDownloadSymbols() {
  const previous = $("download-symbol").value;
  fillSymbols($("download-symbol"), await api("download-symbols"));
  if (previous !== $("download-symbol").value) invalidateAvailability();
  updateSymbolControls();
}
