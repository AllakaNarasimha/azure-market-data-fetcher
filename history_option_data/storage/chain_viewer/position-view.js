// Opstra-style view of the simulated strategy: positions, payoff, net Greeks and equity curve.
// Pure maths plus DOM building; all text goes through textContent so journal values stay inert.
import { column, DataTable, preserveTableScroll } from "./data-table.js";

const SVG = "http://www.w3.org/2000/svg";
const YEAR_MS = 365 * 86400000;
const DAY_MS = 86400000;
const GREEKS = ["delta", "gamma", "theta", "vega"];

export const openLegs = positions => Object.entries(positions ?? {})
  .filter(([, position]) => position.status === "open")
  .map(([id, position]) => ({ ...position, id }));

const intrinsic = (leg, spot) => Math.max(0, leg.option_type === "CE" ? spot - leg.strike : leg.strike - spot);

function normalCdf(x) {
  const t = 1 / (1 + 0.2316419 * Math.abs(x));
  const poly = t * (0.31938153 + t * (-0.356563782 + t * (1.781477937 + t * (-1.821255978 + t * 1.330274429))));
  const tail = Math.exp(-x * x / 2) / Math.sqrt(2 * Math.PI) * poly;
  return x >= 0 ? 1 - tail : tail;
}

export function blackScholes(optionType, spot, strike, years, sigma, rate) {
  if (years <= 0 || sigma <= 0 || spot <= 0) return Math.max(0, optionType === "CE" ? spot - strike : strike - spot);
  const root = sigma * Math.sqrt(years);
  const d1 = (Math.log(spot / strike) + (rate + sigma * sigma / 2) * years) / root;
  const d2 = d1 - root;
  const discounted = strike * Math.exp(-rate * years);
  return optionType === "CE"
    ? spot * normalCdf(d1) - discounted * normalCdf(d2)
    : discounted * normalCdf(-d2) - spot * normalCdf(-d1);
}

// Stored IV is a percent (18.5); a value of 3 or less can only be a fraction.
const sigmaOf = (iv, shiftPercent) => {
  const percent = iv > 3 ? iv : iv * 100;
  return Math.max(0, (percent + shiftPercent) / 100);
};

export const expiryPayoff = (legs, spot) =>
  legs.reduce((sum, leg) => sum + leg.quantity * (intrinsic(leg, spot) - leg.entry_price), 0);

// Returns null when a leg has no IV, because a T+0 curve without it would be misleading.
export function t0Payoff(legs, spot, { asOf, daysAhead = 0, rate = 0.07, ivShift = 0 }) {
  const now = Date.parse(asOf) + daysAhead * DAY_MS;
  let total = 0;
  for (const leg of legs) {
    if (leg.iv == null) return null;
    const years = (Date.parse(`${leg.expiry}T15:30:00+05:30`) - now) / YEAR_MS;
    total += leg.quantity * (blackScholes(leg.option_type, spot, leg.strike, years,
      sigmaOf(leg.iv, ivShift), rate) - leg.entry_price);
  }
  return total;
}

export function netGreeks(legs) {
  const totals = Object.fromEntries(GREEKS.map(name => [name, 0]));
  for (const leg of legs) {
    for (const name of GREEKS) {
      if (leg[name] == null) { totals[name] = null; }
      else if (totals[name] !== null) { totals[name] += leg.quantity * leg[name]; }
    }
  }
  return totals;
}

// The expiry payoff is piecewise linear, so its kinks (0 and the strikes) give exact extremes and breakevens.
export function payoffShape(legs) {
  if (!legs.length) return { maxProfit: 0, maxLoss: 0, breakevens: [] };
  const knots = [0, ...new Set(legs.map(leg => leg.strike))].sort((a, b) => a - b);
  const values = knots.map(spot => expiryPayoff(legs, spot));
  const tailSlope = legs.reduce((sum, leg) => sum + (leg.option_type === "CE" ? leg.quantity : 0), 0);
  const breakevens = [];
  for (let index = 1; index < knots.length; index++) {
    const [y0, y1] = [values[index - 1], values[index]];
    if (y0 === 0 && index === 1) breakevens.push(knots[0]);
    if (y0 * y1 < 0) breakevens.push(knots[index - 1] + (knots[index] - knots[index - 1]) * y0 / (y0 - y1));
    else if (y1 === 0) breakevens.push(knots[index]);
  }
  const last = values.at(-1);
  if (tailSlope !== 0 && last * tailSlope < 0) breakevens.push(knots.at(-1) - last / tailSlope);
  return {
    maxProfit: tailSlope > 0 ? Infinity : Math.max(...values),
    maxLoss: tailSlope < 0 ? -Infinity : Math.min(...values),
    breakevens: [...new Set(breakevens.map(value => Math.round(value * 100) / 100))],
  };
}


export function probabilityOfProfit(legs, spot, asOf, rate = 0.07) {
  if (!legs.length || !Number.isFinite(spot) || spot <= 0 || !Number.isFinite(Date.parse(asOf)) ||
      !Number.isFinite(rate) || legs.some(leg => !Number.isFinite(leg.iv) || leg.iv <= 0)) return null;
  const sigma = legs.reduce((sum, leg) => sum + sigmaOf(leg.iv, 0), 0) / legs.length;
  const nearest = Math.min(...legs.map(leg => Date.parse(`${leg.expiry}T15:30:00+05:30`)));
  const years = (nearest - Date.parse(asOf)) / YEAR_MS;
  if (!Number.isFinite(years) || years <= 0 || sigma <= 0) return null;
  const spread = sigma * Math.sqrt(years), drift = (rate - sigma * sigma / 2) * years;
  const cdf = price => normalCdf((Math.log(price / spot) - drift) / spread);
  const steps = 400, low = spot * Math.exp(-5 * spread), high = spot * Math.exp(5 * spread);
  let probability = 0;
  for (let step = 0; step < steps; step++) {
    const a = low + (high - low) * step / steps, b = low + (high - low) * (step + 1) / steps;
    if (expiryPayoff(legs, (a + b) / 2) > 0) probability += cdf(b) - cdf(a);
  }
  return probability * 100;
}

// One standard deviation of the underlying until the nearest expiry, from the legs' mean IV.
export function sigmaMove(legs, spot, asOf) {
  if (!legs.length || legs.some(leg => leg.iv == null)) return null;
  const sigma = legs.reduce((sum, leg) => sum + sigmaOf(leg.iv, 0), 0) / legs.length;
  const nearest = Math.min(...legs.map(leg => Date.parse(`${leg.expiry}T15:30:00+05:30`)));
  const years = (nearest - Date.parse(asOf)) / YEAR_MS;
  return years > 0 ? spot * sigma * Math.sqrt(years) : null;
}

const money = value => value == null ? "-" : value === Infinity || value === -Infinity ? "Unlimited"
  : Number(value).toLocaleString("en-IN", { maximumFractionDigits: 2 });
const signed = value => value == null ? "-" : `${value >= 0 ? "+" : ""}${money(value)}`;
const number = (value, digits = 2) => value == null ? "-" : Number(value).toFixed(digits);
const tone = value => value == null ? "" : value >= 0 ? "pv-gain" : "pv-loss";
const lotsOf = leg => leg.lot_size ? leg.quantity / leg.lot_size : leg.quantity;
const selectionId = leg => leg.selection_id ?? leg.id;
const cycleOf = leg => leg.entry_link?.kind === "own_entry" ? "Unlinked" :
  leg.entry_link?.link_id ? linkCycle(leg.entry_link) : "Not recorded";

export function historicalEstimates(positions, rate = 0.07) {
  const groups = new Map();
  for (const position of positions) {
    const date = position.trading_date ?? position.entry_at?.slice(0, 10) ?? "Date not recorded";
    const cycle = cycleOf(position);
    const origin = position.entry_link?.link_id ?? position.entry_at ?? selectionId(position);
    const key = JSON.stringify([date, origin, cycle]);
    if (!groups.has(key)) groups.set(key, { label: `${date} | ${origin} | ${cycle}`, positions: [] });
    groups.get(key).positions.push(position);
  }
  return [...groups.values()].map(group => {
    const legs = group.positions.map(position => ({ ...position, iv: position.entry_snapshot?.option?.iv }));
    const first = [...legs].sort((a, b) => Date.parse(a.entry_at) - Date.parse(b.entry_at))[0];
    const spot = first.entry_snapshot?.spot, asOf = first.entry_at;
    const sameExpiry = new Set(legs.map(position => position.expiry)).size === 1;
    const validContracts = legs.every(position => Number.isFinite(position.quantity) && position.quantity !== 0 &&
      Number.isFinite(position.entry_price) && position.entry_price >= 0 &&
      Number.isFinite(position.strike) && position.strike > 0 && ["CE", "PE"].includes(position.option_type));
    const validInputs = Number.isFinite(spot) && spot > 0 && Number.isFinite(Date.parse(asOf)) &&
      legs.every(position => Number.isFinite(position.iv) && position.iv > 0 &&
        Number.isFinite(Date.parse(`${position.expiry}T15:30:00+05:30`)));
    let margin = null, probability = null, reason = "";
    if (!validContracts) reason = "Missing contract quantity, strike, or entry premium";
    else if (!sameExpiry) reason = "Mixed expiries: entry estimate unavailable";
    else if (!validInputs) reason = "Missing entry spot or IV, entry time, or expiry";
    else {
      probability = probabilityOfProfit(legs, spot, asOf, rate);
      if (probability === null) reason = "Entry is at or after expiry";
    }
    const longPremium = legs.filter(position => position.quantity > 0)
      .reduce((sum, position) => sum + position.quantity * position.entry_price, 0);
    if (validContracts && legs.every(position => position.quantity > 0)) margin = longPremium;
    else if (validContracts && sameExpiry) {
      const shape = payoffShape(legs);
      if (Number.isFinite(shape.maxLoss)) margin = Math.max(0, -shape.maxLoss);
      else if (validInputs) {
        const move = sigmaMove(legs, spot, asOf);
        if (Number.isFinite(move) && move > 0) {
          const low = Math.max(0, spot - 2 * move), high = spot + 2 * move;
          const knots = [low, spot, high, ...legs.map(position => position.strike)
            .filter(strike => strike >= low && strike <= high)];
          margin = Math.max(0, ...knots.map(price => -expiryPayoff(legs, price)));
        }
      }
    }
    return { label: group.label, margin, probability, reason };
  });
}

function renderCycles(root, everyLeg, cycles, onCycles) {
  const target = root.querySelector("#pv-cycle-options");
  if (!target) return;
  const available = [...new Set(everyLeg.map(cycleOf))];
  const chosen = cycles === null ? available : available.filter(cycle => cycles.has(cycle));
  const all = chosen.length === available.length;
  root.querySelector("#pv-cycle-filter summary").textContent = all ? "All cycles" :
    `${chosen.length} cycles selected`;
  const option = (name, checked, change) => {
    const label = element("label"), input = element("input", undefined, { type: "checkbox" });
    input.checked = checked;
    input.onchange = () => change(input.checked);
    label.append(input, document.createTextNode(name));
    return label;
  };
  target.replaceChildren(option("All cycles", all, checked => onCycles(checked ? null : new Set())),
    ...available.map(cycle => option(cycle, chosen.includes(cycle), checked => {
      const selected = new Set(chosen);
      checked ? selected.add(cycle) : selected.delete(cycle);
      onCycles(selected.size === available.length ? null : selected);
    })));
  target.querySelector("input").indeterminate = chosen.length > 0 && !all;
}

function element(tag, text, attributes = {}) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  return node;
}

function svg(tag, attributes = {}, text) {
  const node = document.createElementNS(SVG, tag);
  for (const [name, value] of Object.entries(attributes)) node.setAttribute(name, value);
  if (text !== undefined) node.textContent = text;
  return node;
}

let chartCount = 0;

// Lines with a zero axis, optional green/orange profit-loss shading, axis ticks, bands and vertical markers.
export function lineChart({ title, lines, markers = [], bands = [], shade = false, xFormat = value => number(value, 0) }) {
  const [width, height, left, right, top, bottom] = [720, 320, 64, 16, 36, 34];
  const points = lines.flatMap(line => line.points);
  const chart = svg("svg", { viewBox: `0 0 ${width} ${height}`, role: "img", "aria-label": title, class: "pv-chart" });
  if (!points.length) return chart;
  const xs = points.map(point => point[0]), ys = [...points.map(point => point[1]), 0];
  const [x0, x1] = [Math.min(...xs), Math.max(...xs)], [y0, y1] = [Math.min(...ys), Math.max(...ys)];
  const sx = x => left + (x1 === x0 ? 0.5 : (x - x0) / (x1 - x0)) * (width - left - right);
  const sy = y => height - bottom - (y1 === y0 ? 0.5 : (y - y0) / (y1 - y0)) * (height - top - bottom);
  const id = `pv-clip-${chartCount++}`;
  for (const band of bands) {
    const [a, b] = [Math.max(x0, band.from), Math.min(x1, band.to)];
    if (a < b) chart.append(svg("rect", { x: sx(a), y: top, width: sx(b) - sx(a), height: height - top - bottom, class: "pv-band" }));
  }
  for (let tick = 0; tick <= 4; tick++) {
    const value = y0 + (y1 - y0) * tick / 4;
    chart.append(svg("line", { x1: left, x2: width - right, y1: sy(value), y2: sy(value), class: "pv-grid" }),
      svg("text", { x: left - 6, y: sy(value) + 3, class: "pv-label", "text-anchor": "end" }, money(Math.round(value))));
  }
  for (let tick = 0; tick <= 5; tick++) {
    const value = x0 + (x1 - x0) * tick / 5;
    chart.append(svg("text", { x: sx(value), y: height - bottom + 14, class: "pv-label", "text-anchor": "middle" }, xFormat(value)));
  }
  if (shade) {
    const clips = svg("defs");
    clips.append(svg("clipPath", { id: `${id}-up` }).appendChild(svg("rect", { x: left, y: 0, width: width - left - right, height: sy(0) })).parentNode,
      svg("clipPath", { id: `${id}-down` }).appendChild(svg("rect", { x: left, y: sy(0), width: width - left - right, height: height })).parentNode);
    chart.append(clips);
    for (const line of lines.slice(0, 1)) {
      const outline = `${sx(line.points[0][0])},${sy(0)} ` + line.points.map(([x, y]) => `${sx(x)},${sy(y)}`).join(" ") +
        ` ${sx(line.points.at(-1)[0])},${sy(0)}`;
      chart.append(svg("polygon", { points: outline, class: "pv-area gain", "clip-path": `url(#${id}-up)` }),
        svg("polygon", { points: outline, class: "pv-area loss", "clip-path": `url(#${id}-down)` }));
    }
  }
  chart.append(svg("line", { x1: left, x2: width - right, y1: sy(0), y2: sy(0), class: "pv-zero" }));
  for (const marker of markers) {
    if (marker.x < x0 || marker.x > x1) continue;
    chart.append(svg("line", { x1: sx(marker.x), x2: sx(marker.x), y1: top - 6, y2: height - bottom, class: `pv-marker ${marker.kind}` }),
      svg("text", { x: sx(marker.x), y: top - 10, class: "pv-label", "text-anchor": "middle" }, marker.label));
  }
  for (const line of lines) {
    chart.append(svg("polyline", { points: line.points.map(([x, y]) => `${sx(x)},${sy(y)}`).join(" "),
      class: `pv-line ${line.kind}`, fill: "none" }));
  }
  return chart;
}

function payoffLines(legs, spot, asOf, scenario) {
  const strikes = legs.map(leg => leg.strike);
  const low = Math.min(spot, ...strikes) * 0.9, high = Math.max(spot, ...strikes) * 1.1;
  const grid = Array.from({ length: 121 }, (_, index) => low + (high - low) * index / 120);
  const lines = [{ kind: "expiry", points: grid.map(price => [price, expiryPayoff(legs, price)]) }];
  const t0 = grid.map(price => [price, t0Payoff(legs, price, { asOf, ...scenario })]);
  if (t0.every(point => point[1] !== null)) lines.push({ kind: "t0", points: t0 });
  return lines;
}

function table(target, labels, rows) {
  const head = element("thead"), body = element("tbody");
  head.append(element("tr"));
  head.firstChild.append(...labels.map(label => element("th", label)));
  for (const cells of rows) {
    const row = element("tr");
    row.append(...cells.map(cell => {
      const node = element("td");
      if (cell?.nodeType) node.append(cell);
      else node.textContent = String(cell);
      return node;
    }));
    body.append(row);
  }
  target.replaceChildren(head, body);
}

export function renderGreeks(target, legs, greeks) {
  const rows = legs.map(leg => [leg.id, leg.quantity > 0 ? "Buy" : "Sell", `${leg.strike} ${leg.option_type}`,
    Math.abs(lotsOf(leg)), number(leg.iv, 1), number(leg.delta, 3), number(leg.gamma, 4), number(leg.theta, 2), number(leg.vega, 2)]);
  rows.push(["Net", "", "", "", "", number(greeks.delta, 2), number(greeks.gamma, 4), number(greeks.theta, 2), number(greeks.vega, 2)]);
  table(target, ["Leg", "Side", "Contract", "Lots", "IV %", "Delta", "Gamma", "Theta", "Vega"], rows);
}

const MONTHS = ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"];
const expiryLabel = iso => {
  const [year, month, day] = String(iso).split("-");
  return MONTHS[Number(month) - 1] ? `${day}${MONTHS[Number(month) - 1]}${year}` : String(iso);
};
const positionLabel = leg =>
  `${leg.quantity > 0 ? "+" : "-"}${Math.abs(lotsOf(leg))}x ${expiryLabel(leg.expiry)} ${leg.strike} ${leg.option_type}`;

const joinParts = parts => parts.filter(Boolean).join(" | ") || "-";
const part = (label, value, digits = 2) => value == null ? "" : `${label} ${number(value, digits)}`;
const indicatorsText = snapshot => snapshot ? joinParts([part("Spot", snapshot.spot), part("EMA9", snapshot.underlying?.ema9),
  part("EMA21", snapshot.underlying?.ema21), part("RSI", snapshot.underlying?.rsi14, 1), part("Opt EMA9", snapshot.option?.ema9),
  part("Opt EMA21", snapshot.option?.ema21), part("Opt RSI", snapshot.option?.rsi14, 1), part("VWAP", snapshot.option?.vwap),
  part("OI", snapshot.option?.oi, 0)]) : "-";

// The leg whose own exit condition caused this close, so a forced close of other legs is explainable.
const triggerText = (leg, legs) => {
  if (leg.status === "open") return "-";
  if (!leg.exit_reason) return "Not recorded";
  const source = leg.exit_trigger && legs.find(item =>
    item.id === leg.exit_trigger && item.trading_date === leg.trading_date);
  if (!leg.exit_trigger) return leg.exit_reason;
  if (leg.exit_trigger === leg.id) return `${leg.exit_reason} (this leg)`;
  return `${leg.exit_reason}: ${source ? positionLabel(source) : leg.exit_trigger}`;
};

export const linkCycle = context => context?.kind === "own_entry" ? "-"
  : context?.cycle == null ? "Not recorded" : context.cycle === 0 ? "Initial" : `Cycle ${context.cycle}`;

export function linkCause(context) {
  if (!context) return "Linked origin not recorded";
  if (context.kind === "own_entry") return "Own entry condition";
  if (context.kind === "initial_entry") return "Initial linked entry";
  if (context.kind === "own_exit") return "Own exit condition";
  if (context.kind === "strategy_exit") return "Strategy exit";
  if (context.kind === "cycle_target") return "Linked cycle profit target";
  const action = context.kind === "linked_renewal" ? "renewal" : "closure";
  return context.trigger_leg ? `Linked ${action} triggered by ${context.trigger_leg} exit`
    : `Linked ${action}: trigger not recorded`;
}

export function linkDetails(context) {
  if (!context?.link_id) return "Not recorded";
  return joinParts([
    `Link: ${context.link_id}`, context.mode && `Mode: ${context.mode}`,
    context.trigger_leg && `Trigger leg: ${context.trigger_leg}`,
    `Trigger order: ${context.trigger_order_id ?? "Not recorded"}`,
    `Trigger time: ${context.trigger_at ?? "Not recorded"}`,
    `Condition: ${context.trigger_reason ?? "Not recorded"}`,
    `Previous legs: ${context.previous_leg_ids?.join(", ") || "Not recorded"}`,
  ]);
}

function causeCell(text, context) {
  if (!context?.link_id) return text;
  const details = element("details");
  details.append(element("summary", text), element("p", linkDetails(context)));
  return details;
}

const pnlTables = new WeakMap();
const PNL_SNAPSHOTS = [["Delta", "delta", 3], ["Gamma", "gamma", 4], ["Theta", "theta", 2],
  ["Vega", "vega", 2], ["IV", "iv", 1]];

function renderClosedGreeks(target, legs) {
  const labels = ["Leg", "Position", "Entry time", "Exit time",
    ...PNL_SNAPSHOTS.flatMap(([label]) => [`Entry ${label}`, `Exit ${label}`])];
  table(target, labels, legs.map(leg => [
    leg.id, positionLabel(leg), leg.entry_at ?? "-", leg.exit_at ?? "-",
    ...PNL_SNAPSHOTS.flatMap(([, name, digits]) => ["entry", "exit"].map(side =>
      number(leg[`${side}_snapshot`]?.option?.[name], digits))),
  ]));
  if (!legs.length) {
    const row = element("tr");
    row.append(element("td", "No selected closed positions at this bar.", { colspan: labels.length }));
    target.querySelector("tbody").append(row);
  }
}

function pnlColumns() {
  const stamp = value => value ? value.slice(5, 16).replace("T", " ") : "-";
  return [
    column("position", "Position", { class: "pv-position", footerFormatter: () => "Total" }),
    column("entry_at", "Entry Time", { formatter: stamp }),
    column("entry_price", "Entry Price", { formatter: value => number(value) }),
    column("mark", "Current Price", { formatter: value => number(value) }),
    column("exit_at", "Exit Time", { formatter: stamp }),
    column("exit_price", "Exit Price", { formatter: value => number(value) }),
    column("exit_cause", "Exit cause", { class: "pv-cause", searchFormatter: false,
      formatter: (_, row) => causeCell(row.exit_cause, row.status === "open" ? null : row.exit_link) }),
    ...PNL_SNAPSHOTS.flatMap(([label, name, digits]) => ["entry", "exit"].map(side =>
      column(`${side}_${name}`, `${side === "entry" ? "Entry" : "Exit"} ${label}`,
        { formatter: value => number(value, digits) }))),
    ...GREEKS.map(name => column(`current_${name}`, `Current ${name[0].toUpperCase()}${name.slice(1)}`, {
      formatter: value => number(value),
      footerFormatter: rows => number(netGreeks(rows.filter(row => row.status === "open"))[name]),
    })),
    column("entry_indicators", "Entry Indicators"),
    column("exit_indicators", "Exit Indicators"),
    column("id", "Leg"),
    column("entry_cause", "Entry cause", { class: "pv-cause", searchFormatter: false,
      formatter: (_, row) => causeCell(row.entry_cause, row.entry_link) }),
    column("link_cycle", "Link cycle"),
    column("trading_date", "Trading date"),
    column("pnl", "P&L", { formatter: money,
      footerFormatter: rows => money(rows.reduce((sum, row) => sum + (row.pnl ?? 0), 0)) }),
  ];
}

export function renderPnl(target, legs) {
  let pnl = pnlTables.get(target);
  if (!pnl) {
    pnl = new DataTable({ id: target.id, columns: pnlColumns(),
      options: { showColumns: true, showColumnsToggleAll: true, showFooter: true } });
    pnlTables.set(target, pnl);
  }
  const rows = legs.map(leg => ({
    ...leg, position: positionLabel(leg), mark: leg.status === "open" ? leg.mark : null,
    exit_price: leg.status === "open" ? null : leg.exit_price,
    exit_cause: leg.status === "open" ? "-" : leg.exit_link
      ? joinParts([linkCause(leg.exit_link), leg.exit_reason]) : triggerText(leg, legs),
    ...Object.fromEntries(PNL_SNAPSHOTS.flatMap(([, name]) => ["entry", "exit"].map(side =>
      [`${side}_${name}`, leg[`${side}_snapshot`]?.option?.[name] ?? null]))),
    ...Object.fromEntries(GREEKS.map(name => [`current_${name}`,
      leg.status === "open" && leg[name] != null ? leg.quantity * leg[name] : null])),
    entry_indicators: indicatorsText(leg.entry_snapshot), exit_indicators: indicatorsText(leg.exit_snapshot),
    entry_cause: joinParts([linkCause(leg.entry_link), leg.entry_reason]),
    link_cycle: linkCycle(leg.entry_link ?? leg.exit_link),
    trading_date: leg.entry_at?.slice(0, 10) ?? "-",
  }));
  preserveTableScroll(target, () => pnl.update(rows));
}

// Left panel: select-all, one checkable row per leg (open or closed), then Opstra-style statistics.
function renderLegList(root, legs, excluded, onToggle) {
  const list = root.querySelector("#pv-legs"), all = root.querySelector("#pv-select-all");
  all.checked = legs.every(leg => !excluded.has(selectionId(leg)));
  all.indeterminate = !all.checked && legs.some(leg => !excluded.has(selectionId(leg)));
  all.disabled = !legs.length;
  all.onchange = () => onToggle(legs.map(selectionId), all.checked);
  const ordered = [...legs].sort((a, b) => {
    const first = Date.parse(a.entry_at), second = Date.parse(b.entry_at);
    if (!Number.isFinite(first)) return Number.isFinite(second) ? 1 : 0;
    if (!Number.isFinite(second)) return -1;
    return first - second;
  });
  list.replaceChildren(...ordered.map(leg => {
    const isOpen = leg.status === "open";
    const item = element("li", undefined, { class: `pv-leg${isOpen ? "" : " closed"}` });
    const box = element("input", undefined, { type: "checkbox",
      "aria-label": `Include ${leg.id}${leg.trading_date ? ` on ${leg.trading_date}` : ""}` });
    box.checked = !excluded.has(selectionId(leg));
    box.onchange = () => onToggle([selectionId(leg)], box.checked);
    const price = isOpen ? number(leg.entry_price) : `${number(leg.entry_price)} → ${number(leg.exit_price)}`;
    const text = `${leg.trading_date ? `${leg.trading_date} | ` : ""}${Math.abs(lotsOf(leg))}x ${expiryLabel(leg.expiry)} ${leg.strike} ${leg.option_type} - ${price}`;
    const label = isOpen ? "Position Open" : "Position Closed";
    const why = [leg.entry_reason && `Entry: ${leg.entry_reason}`, leg.exit_reason && `Exit: ${leg.exit_reason}`,
      leg.exit_trigger && leg.exit_trigger !== leg.id && `Triggered by: ${leg.exit_trigger}`,
      leg.entry_link?.link_id && `${linkCause(leg.entry_link)} (${linkCycle(leg.entry_link)})`,
      leg.entry_link?.link_id && linkDetails(leg.entry_link)].filter(Boolean).join(" | ");
    if (why) item.title = why;
    item.append(box, element("span", leg.quantity > 0 ? "B" : "S", { class: `pv-side ${leg.quantity > 0 ? "buy" : "sell"}` }),
      element("span", text), element("span", `(${signed(leg.pnl)})`, { class: tone(leg.pnl) }),
      element("span", undefined, { class: `pv-dot ${isOpen ? "open" : "closed"}`, title: label, role: "img", "aria-label": label }));
    return item;
  }));
}

// Premium is exact for long legs; margin for short legs needs an exchange SPAN model, which the engine does not have.
function renderStats(target, state, selected, openSelected, shape, probability, allSelected, estimates) {
  const sum = (legs, pick) => legs.reduce((total, leg) => total + (pick(leg) ?? 0), 0);
  const realized = sum(selected.filter(leg => leg.status === "closed"), leg => leg.pnl);
  const open = sum(openSelected, leg => leg.pnl);
  const total = allSelected && state.pnl != null ? state.pnl : realized + open;
  const fees = sum(selected, leg => (leg.entry_fee ?? 0) + (leg.exit_fee ?? 0));
  const credit = sum(openSelected, leg => -leg.quantity * leg.entry_price);
  const premium = sum(openSelected.filter(leg => leg.quantity > 0), leg => leg.quantity * leg.entry_price);
  const hasShort = openSelected.some(leg => leg.quantity < 0);
  const ratio = Number.isFinite(shape.maxProfit) && Number.isFinite(shape.maxLoss) && shape.maxLoss !== 0
    ? number(shape.maxProfit / Math.abs(shape.maxLoss)) : "NA";
  const entries = [
    ["Current open Prob. of Profit", probability == null ? "NA" : `${number(probability)}%`],
    ["Max. Profit", money(shape.maxProfit)], ["Max. Loss", money(shape.maxLoss)], ["Max. RR Ratio", ratio],
    ["Breakevens", shape.breakevens.length ? shape.breakevens.join(", ") : "-"],
    ["Realised PNL", signed(realized), tone(realized)], ["Open PNL", signed(open), tone(open)],
    ["Total PNL", signed(total), tone(total)], ["Fees", money(fees)], ["Net Credit", money(credit)],
    ["Current open Margin/Premium", hasShort ? `Premium ${money(premium)}; broker margin unavailable` : `₹ ${money(premium)}`],
  ];
  target.replaceChildren(...entries.map(([label, value, className]) => {
    const row = element("div", undefined, { class: "pv-row" });
    row.append(element("b", label), element("span", value, className ? { class: className } : {}));
    return row;
  }));
  const details = element("details"), summary = element("summary", "Historical entry estimates by selected cycle");
  const explanation = element("p", "Risk estimate, not broker margin: long premium; capped expiry loss for hedged shorts; otherwise worst expiry loss within +/-2 entry-IV standard deviations. Sessions and cycles are separate. Probability ignores fees and uses entry spot/IV.");
  const table = element("table", undefined, { class: "pv-estimates", "aria-label": "Historical entry estimates" });
  const head = table.createTHead().insertRow();
  for (const title of ["Session / cycle", "Risk estimate INR", "Entry probability"]) head.append(element("th", title, { scope: "col" }));
  const body = table.createTBody();
  for (const estimate of estimates) {
    const row = body.insertRow();
    row.append(element("td", estimate.label),
      element("td", estimate.margin === null ? "Unavailable" : money(estimate.margin)),
      element("td", estimate.probability === null ? `Unavailable: ${estimate.reason}` : `${number(estimate.probability)}%`));
  }
  const knownMargins = estimates.filter(item => item.margin !== null).map(item => item.margin);
  const knownProbabilities = estimates.filter(item => item.probability !== null).map(item => item.probability);
  const range = knownProbabilities.length ? `${number(Math.min(...knownProbabilities))}%` +
    (knownProbabilities.length > 1 ? ` to ${number(Math.max(...knownProbabilities))}% (by cycle)` : "") : "Unavailable";
  for (const [label, value] of [
    ["Historical peak risk estimate", !estimates.length ? "No selected positions" :
      knownMargins.length === estimates.length ? `INR ${money(Math.max(...knownMargins))}` : "Unavailable (missing inputs)"],
    ["Entry Prob. of Profit", !estimates.length ? "No selected positions" :
      knownProbabilities.length === estimates.length ? range : "Unavailable for some cycles; see details"],
  ]) {
    const row = element("div", undefined, { class: "pv-row" });
    row.append(element("b", label), element("span", value));
    target.append(row);
  }
  details.append(summary, explanation, table);
  target.append(details);
}

export function bindTabs(root) {
  const buttons = [...root.querySelectorAll("[data-pv-tab]")];
  for (const button of buttons) {
    button.onclick = () => {
      for (const other of buttons) {
        const active = other === button;
        other.setAttribute("aria-pressed", String(active));
        root.querySelector(`#pv-tab-${other.dataset.pvTab}`).hidden = !active;
      }
    };
  }
}

// rows: journal page rows ({event}); positions: date-scoped latest legs; excluded: unticked selection IDs.
export function renderPositionView({ root, rows, series, index, scenario, positions = null,
  excluded = new Set(), onToggle = () => {}, cycles = null, onCycles = () => {} }) {
  const row = rows[index];
  const state = row?.event.data.execution ?? {};
  root.hidden = positions === null && !state.positions;
  if (root.hidden) return;
  const snapshotLegs = Object.entries(state.positions ?? {}).map(([id, position]) => ({ ...position, id }));
  const everyLeg = positions ?? snapshotLegs;
  const visible = everyLeg.filter(leg => cycles === null || cycles.has(cycleOf(leg)));
  const selected = visible.filter(leg => !excluded.has(selectionId(leg)));
  const legs = selected.filter(leg => leg.status === "open");
  const chartLegs = positions === null ? legs : snapshotLegs.filter(leg => leg.status === "open"
    && (cycles === null || cycles.has(cycleOf(leg)))
    && !excluded.has(`${row.event.as_of.slice(0, 10)}:${leg.id}`));
  const spot = state.spot ?? row?.event.data.close, asOf = row?.event.as_of;
  const shape = payoffShape(legs);
  renderCycles(root, everyLeg, cycles, onCycles);
  renderLegList(root, visible, excluded, onToggle);
  renderStats(root.querySelector("#pv-stats"), positions === null ? state : { ...state, pnl: null }, selected, legs, shape,
    row ? probabilityOfProfit(legs, spot, asOf, scenario.rate) : null, selected.length === everyLeg.length,
    historicalEstimates(selected, scenario.rate));
  renderGreeks(root.querySelector("#pv-greeks"), legs, netGreeks(legs));
  renderClosedGreeks(root.querySelector("#pv-closed-greeks"), selected.filter(leg => leg.status === "closed"));
  renderPnl(root.querySelector("#pv-pnl"), selected);
  const move = sigmaMove(chartLegs, spot, asOf);
  const sigmaMarks = move == null ? [] : [-2, -1, 1, 2].map(step => ({
    x: spot + step * move, label: `${step > 0 ? "+" : "-"}${Math.abs(step)}σ`, kind: "sigma" }));
  const bands = move == null ? [] : [{ from: spot - 2 * move, to: spot + 2 * move }, { from: spot - move, to: spot + move }];
  const payoff = root.querySelector("#pv-payoff"), equity = root.querySelector("#pv-equity");
  payoff.replaceChildren(chartLegs.length ? lineChart({
    title: "Payoff at expiry and today", lines: payoffLines(chartLegs, spot, asOf, scenario), shade: true, bands,
    markers: [{ x: spot, label: number(spot, 1), kind: "spot" }, ...sigmaMarks],
  }) : element("p", "No selected open legs at this bar."));
  const points = series.map((point, order) => [order, point.pnl]).filter(point => point[1] != null);
  equity.replaceChildren(lineChart({
    title: "Equity curve", lines: [{ kind: "equity", points }],
    xFormat: value => series[Math.round(value)]?.as_of?.slice(5, 16).replace("T", " ") ?? "",
  }));
  const prices = rows.map(({ event }, order) => [order, event.data.close]).filter(point => point[1] != null);
  root.querySelector("#pv-underlying").replaceChildren(lineChart({
    title: "Underlying price", lines: [{ kind: "price", points: prices }],
    xFormat: value => rows[Math.round(value)]?.event.as_of?.slice(5, 16).replace("T", " ") ?? "",
  }));
}
