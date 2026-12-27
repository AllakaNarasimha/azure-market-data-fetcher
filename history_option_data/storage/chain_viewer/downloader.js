import { $, api, fillSymbols, post, table } from "/static/shared.js";
import { loadSymbols } from "/static/chain.js";

function downloadInput() {
  return { symbol: $("download-symbol").value.trim(), start: $("download-start").value, end: $("download-end").value };
}
export function downloadError(error) { $("download-message").textContent = error.message; }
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
export async function loadHolidays() {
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
export async function refreshJobs() {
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

export async function loadDownloadSymbols() {
  const previous = $("download-symbol").value;
  fillSymbols($("download-symbol"), await api("download-symbols"));
  if (previous !== $("download-symbol").value) {
    availabilityTicket++;
    availabilityRequest = null;
    availabilityResult = null;
    $("availability").replaceChildren();
  }
}
