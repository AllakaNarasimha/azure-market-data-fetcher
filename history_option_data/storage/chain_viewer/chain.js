import { $, api, escapeHtml, fill, fillExpiries, fillSymbols } from "/static/shared.js";
import { paginateTable } from "/static/data-table.js";
import { setStrategySymbols, strategyDefaults } from "/static/strategy.js";

let ticket = 0;
let selectionTicket = 0;
let dayExpiries = {};

export function fail(error) { $("message").textContent = error.message; $("chain").innerHTML = ""; }

async function select(work) {
  const mine = ++selectionTicket;
  ticket++;
  $("chain").replaceChildren();
  $("chain").classList.remove("busy");
  try { await work(mine); }
  catch (error) { if (mine === selectionTicket) fail(error); }
}
function clearSelectors(...ids) { ids.forEach(id => $(id).replaceChildren()); }
export function loadSymbols() {
  return select(async mine => {
    const symbols = await api("symbols");
    if (mine !== selectionTicket) return;
    fillSymbols($("symbol"), symbols);
    setStrategySymbols(symbols);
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
  fillExpiries($("expiry"), expiries, expiries.includes(keepExpiry) ? keepExpiry : expiries[0]);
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
  const previous = $("chain").querySelector(".fixed-table-body > table");
  const page = previous ? window.jQuery(previous).bootstrapTable("getOptions") : null;
  const head = chain.columns.map(c => `<th class="${c.side === "strike" ? "strike" : ""}">${c.label}</th>`).join("");
  const body = chain.rows.map(row =>
    `<tr class="${row.is_atm ? "atm" : ""}">${chain.columns.map(c => cell(row, c)).join("")}</tr>`).join("");
  const s = chain.summary;
  const symbol = escapeHtml(chain.symbol), expiry = escapeHtml(chain.expiry), at = escapeHtml(chain.at.replace("T", " "));
  $("chain").innerHTML = `<p id="summary"><b>${symbol}</b> expiry ${expiry} at ${at}
    &nbsp;|&nbsp; Spot ${num(chain.spot)} &nbsp; ATM ${chain.atm_strike} &nbsp; Lot size ${chain.lot_size ?? "-"}${chain.lot_size_is_today_value ? ' <span class="muted">(today\'s value, may differ for this expiry)</span>' : ""}
    &nbsp;|&nbsp; Call OI ${num(s.call_oi, 0)} &nbsp; Put OI ${num(s.put_oi, 0)} &nbsp; PCR ${s.pcr == null ? "-" : s.pcr.toFixed(2)} &nbsp; Max pain ${s.max_pain ?? "-"}
    &nbsp;|&nbsp; <span class="muted">Volume and OI are quantity (contracts x lot size); * = last known price</span></p>
    <div class="table-scroll" role="region" aria-label="Option chain">
      <table><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>
    </div>`;
  paginateTable($("chain").querySelector("table"), page ? { pageNumber: page.pageNumber, pageSize: page.pageSize } : {});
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
