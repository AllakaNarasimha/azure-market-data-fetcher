import { $, api, post, fillSymbols } from "/static/shared.js";

const clone = value => JSON.parse(JSON.stringify(value));
const numeric = element => element.value === "" ? null : Number(element.value);
const emptyGroup = () => ({ operator: "all", rules: [] });
const HELP = {
  "Predefined strategies": "Choose an editable starting example, not a recommendation. For example, select Short strangle to start with a short call and put.",
  "Load preset": "Replace the current draft with the selected example. Unsaved changes require confirmation; saved strategies are not changed.",
  "Saved strategies": "Choose a previously saved strategy and revision. For example, select a saved spread to edit it.",
  "Load selected": "Load the selected saved strategy into the editor. Existing unsaved edits may be replaced after confirmation.",
  "New / reset to example": "Discard the current draft after confirmation and start from the example. This does not delete saved strategies.",
  "Save options strategy": "Save a new draft or choose how to save changes to a loaded strategy. Runs retain their own copy.",
  "Edit strategy": "Enable changes to the loaded strategy. Choose whether to overwrite it or save a separate copy.",
  "Cancel edits": "Discard changes and return to the loaded revision without saving.",
  "Save as new": "Save a separate strategy with a different name. The original strategy remains unchanged.",
  "Overwrite original": "Save the changes as a new revision of the loaded strategy. Existing runs remain unchanged.",
  "New strategy name": "Name the separate copy. For example, enter Morning spread copy; the original keeps its name.",
  "Cancel save": "Close this dialog without saving. Your edits remain available in the strategy builder.",
  "Name": "Name this strategy so you can find it later. For example, enter Morning put spread.",
  "Underlying": "Choose the saved underlying market used for overall conditions and strike selection. For example, select NIFTY 50.",
  "Candles": "Choose the decision interval. For example, 5 minutes evaluates completed five-minute candles and queues simulated fills for the next bar.",
  "Default expiry": "Front-week is the nearest saved expiry, including monthly dates. Front-month is the last saved expiry in the nearest eligible month. Missing saved dates can change these choices.",
  "Exit mode": "Example: in Hybrid, leg 1 can exit at delta 0.7, or an overall loss of 2,000 INR can close both legs. Linked-pair rules or Close all can also close the other leg. Scheduled exits and daily loss limits apply in every mode. A profit target can instead apply per linked-pair cycle. Fills are simulated at the next bar's open and are not atomic.",
  "After a leg exit signal": "Re-evaluate keeps other legs subject to their own rules; Close all also signals every remaining open leg and prevents replacements. For example, one leg hitting its exit can close the whole spread.",
  "Entry from (IST)": "Earliest India time at which new entries may be signalled. For example, 09:30 allows entries from the 09:30 decision.",
  "Scheduled exit signal (IST)": "At this India time, signal exits and stop new entries. For example, 15:20 queues exits for the next bar; leave a full bar for fills.",
  "Daily loss limit INR (0: off)": "Stop the strategy and signal all positions to close when daily P&L after costs reaches this loss. For example, 1500 stops at -1500 INR; 0 disables the limit.",
  "Profit target INR (0: off)": "Stop at this daily profit unless a linked pair uses it per cycle. For example, 1000 stops at +1000 INR; 0 disables the target.",
  "All-in fee per fill INR": "Charge this amount for each simulated order fill. For example, 20 charges 20 INR on entry and again on exit for each leg.",
  "Adverse slippage (bps)": "Move each simulated fill against the trade by this many basis points. For example, 10 bps is 0.1% of the observed opening price.",
  "Condition matching": "ALL requires every item in this group; ANY requires at least one. For example, use ALL for price above EMA and RSI above 55.",
  "Metric": "Choose the value to test. Overall price and indicators use the underlying; leg metrics use the option. For example, Delta tests the selected option's delta. Missing data does not satisfy a rule.",
  "Comparison": "Choose how to compare the metric with the value or indicator. Nearest uses the closest option contract within the tolerance for leg option metrics; overall and other metrics use the tolerance around the target.",
  "Compare with": "Compare the metric with a fixed value or another available indicator. For example, compare option price with its VWAP.",
  "Value (time in IST)": "Enter the fixed comparison value. For example, use 100 for price, 0.5 for delta, or 09:30 for a time condition in IST.",
  "Tolerance": "Set the maximum distance from the target on either side. Use minutes for time; otherwise use the metric's units.",
  "Indicator": "Choose the indicator on the right side of the comparison. For example, price > EMA9 checks whether price is above the 9-period EMA.",
  "Add condition": "Add a rule to this group. For example, add price > 100.",
  "Add condition group": "Add a nested ALL or ANY group. For example, require price > 100 AND either RSI > 55 or time > 10:00.",
  "Remove condition": "Remove this rule from the group. For example, removing the only root entry rule makes that group unrestricted.",
  "Remove condition group": "Remove this group and all rules inside it. Other groups are unchanged.",
  "Action": "Buy creates a long option position; Sell creates a short position. For example, Sell CE opens a short call.",
  "Option type": "CE is a call and PE is a put. For example, choose PE for a put leg.",
  "Strike selection": "ATM uses the nearest strike plus an offset; OTM and ITM use steps from ATM; delta or premium selects the closest value; Fixed uses an exact strike. For example, OTM 1 selects one strike out of the money.",
  "Strike value": "Enter steps, a delta, a premium, or a fixed strike. For example, use signed delta -0.5 for a put or premium 100.",
  "Lots": "Number of exchange lots in this leg. For example, 2 uses twice the historical lot size for the chosen contract.",
  "Leg expiry": "Inherit uses the strategy default. Front-week follows saved expiry dates; Front-month uses the last saved expiry of a month. Missing dates can change these choices. Specific date selects an exact expiry.",
  "Expiry offset (1 to 25)": "Choose how many saved expiry dates or months after the front expiry to use. For example, 1 selects the next available expiry or month.",
  "Expiry date": "Enter the exact saved contract expiry. For example, select a Thursday expiry that exists in your historical data.",
  "Remove leg": "Remove this leg. For example, removing a leg in a linked pair also removes that pair after confirmation.",
  "Enter a replacement after this leg exits": "After this leg closes, evaluate a separately configured replacement. For example, replace a short call with a different strike. Entry conditions still apply; choose replacement or automatic renewal, not both.",
  "Maximum replacement legs": "Limit the number of ordered replacement stages, not the number of fills. For example, 3 allows up to three configured replacement legs.",
  "Add next leg": "Add another ordered replacement stage. For example, stage 2 follows stage 1 after it closes. Set the current final stage's maximum entries to 1 first.",
  "Maximum replacement entries per session (final leg only)": "Set how often the final replacement stage may enter in one session, from 1 to 20. For example, 2 allows that final stage to enter twice; earlier stages enter once each.",
  "Remove replacement leg": "Remove this replacement stage. For example, removing stage 2 leaves the other configured stages.",
  "Automatically renew this leg after it exits": "After an exit fill, re-evaluate the original leg's settings and conditions and select a fresh contract. For example, a delta-selected leg can enter a new strike. Choose renewal or replacement, not both.",
  "Maximum renewals per session (1 to 25)": "Limit automatic renewals for this leg per session; the original entry is not counted. For example, 2 allows up to two renewed entries.",
  "Trigger leg": "Choose the leg whose exit starts the linked close-and-renew cycle. For example, select leg 1 to close its follower when leg 1 exits. Trigger-leg mode requires automatic renewal on this leg.",
  "Linked follower": "Choose the other leg in this pair. For example, leg 2 closes when the trigger leg exits; a leg cannot belong to another pair.",
  "First linked leg": "Choose one leg in the pair. Either leg can close both; the selected mode renews the pair or stops it without renewal.",
  "Second linked leg": "Choose the other leg in the pair. For example, its exit also closes the first leg; a leg cannot belong to another pair.",
  "Follower after linked exit": "Reuse original uses the follower's original settings; Next uses its configured next replacement or renewal. For example, choose Next to follow the follower's replacement chain.",
  "Linked exit behavior": "Trigger-leg mode renews after the trigger exits. Either-leg modes close both when either exits, then stop or renew the pair using the original leg settings. Entries and exits fill separately at the next bar.",
  "Maximum pair renewals per session (1 to 25)": "Limit pair renewals per session; the original entry is not counted. For example, 3 allows the pair to re-enter up to three times after either leg exits.",
  "Use profit target per pair cycle": "Use the strategy profit target for each selected pair's current cycle instead of as a daily stop. The daily loss limit remains active. A target signals both legs to close and renews them when entry conditions allow.",
  "Remove linked pair": "Remove the relationship without removing its legs. For example, both legs then follow their own exit rules.",
  "Add leg (maximum 8)": "Add an independent option leg, up to eight. For example, add a long put to a short put strategy.",
  "Add linked pair": "Link two unused legs. For example, pair leg 1 with leg 2 so a configured exit also closes its partner.",
  "Backtest from": "First calendar date included in the historical simulation. For example, select the first day with saved candles.",
  "Backtest to (maximum 51 days)": "Last calendar date included in the simulation. The range is at most 51 inclusive calendar days; for example, November 1 through December 21.",
  "Run historical backtest": "Run the current draft over the selected dates using saved data. For example, inspect simulated fills and P&L in Strategy Runner; no live orders are placed.",
};
const STATIC_HELP = {
  "builder-preset": "Predefined strategies", "builder-preset-load": "Load preset",
  "builder-saved": "Saved strategies", "builder-load": "Load selected",
  "builder-reset": "New / reset to example", "builder-save": "Save options strategy",
  "builder-edit": "Edit strategy", "builder-cancel-edit": "Cancel edits",
  "builder-save-copy": "Save as new", "builder-save-overwrite": "Overwrite original",
  "builder-save-copy-name": "New strategy name", "builder-save-dialog-cancel": "Cancel save",
  "builder-name": "Name", "builder-symbol": "Underlying", "builder-interval": "Candles",
  "builder-default_expiry": "Default expiry", "builder-exit_mode": "Exit mode",
  "builder-expiry-offset": "Expiry offset (1 to 25)",
  "builder-remaining_action": "After a leg exit signal", "builder-entry_time": "Entry from (IST)",
  "builder-exit_time": "Scheduled exit signal (IST)", "builder-daily_loss": "Daily loss limit INR (0: off)",
  "builder-daily_target": "Profit target INR (0: off)", "builder-fee_per_order": "All-in fee per fill INR",
  "builder-slippage_bps": "Adverse slippage (bps)", "builder-add-leg": "Add leg (maximum 8)",
  "builder-add-link": "Add linked pair", "builder-start": "Backtest from",
  "builder-end": "Backtest to (maximum 51 days)", "builder-run": "Run historical backtest",
};
let helpId = 0;
function exitModeTable() {
  const table = node("table");
  const header = node("tr");
  for (const text of ["Exit mode", "What triggers an exit"]) {
    const cell = node("th", text);
    cell.scope = "col";
    header.append(cell);
  }
  const head = node("thead");
  head.append(header);
  const body = node("tbody");
  for (const [mode, description] of [
    ["Overall", "An overall exit condition closes all open legs. Individual leg exit rules are ignored."],
    ["Leg-wise", "Each leg follows its own exit conditions. Overall exit rules are ignored."],
    ["Hybrid", "Both apply: an overall exit closes all legs; otherwise, an individual leg exit closes that leg."],
  ]) {
    const row = node("tr"), name = node("th", mode);
    name.scope = "row";
    row.append(name, node("td", description));
    body.append(row);
  }
  table.append(head, body);
  return table;
}

function addHelp(root) {
  for (const control of root.querySelectorAll("[data-builder-help]")) {
    const key = control.dataset.builderHelp;
    delete control.dataset.builderHelp;
    const label = control.closest("label");
    const anchor = label ?? control;
    const help = node(key === "Exit mode" ? "div" : "span", undefined, "builder-help");
    help.hidden = !$("builder-tooltips").checked;
    const trigger = node("button", "?");
    const tooltip = node(key === "Exit mode" ? "div" : "span", key === "Exit mode" ? undefined : HELP[key]);
    if (key === "Exit mode") {
      help.classList.add("builder-exit-help");
      tooltip.append(exitModeTable(), node("p", HELP[key]));
    }
    trigger.type = "button";
    trigger.setAttribute("aria-label", `About ${key}`);
    tooltip.id = `builder-help-${++helpId}`;
    tooltip.setAttribute("role", "tooltip");
    trigger.setAttribute("aria-describedby", tooltip.id);
    const position = () => {
      const rect = trigger.getBoundingClientRect(), origin = help.getBoundingClientRect(), box = tooltip.getBoundingClientRect();
      const left = Math.max(8, Math.min(rect.left, window.innerWidth - box.width - 8));
      const top = rect.bottom + box.height <= window.innerHeight - 8
        ? rect.bottom : Math.max(8, rect.top - box.height);
      tooltip.style.left = `${left - origin.left}px`;
      tooltip.style.top = `${top - origin.top}px`;
    };
    const show = () => { help.classList.remove("dismissed"); position(); };
    trigger.addEventListener("focus", show);
    trigger.addEventListener("click", () => { show(); trigger.focus(); });
    help.addEventListener("pointerenter", show);
    trigger.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        help.classList.add("dismissed");
      }
    });
    help.append(trigger, tooltip);
    anchor.after(help);
  }
}
const validGroup = (group, depth = 0) => group && depth <= 5 && ["all", "any"].includes(group.operator) &&
  Array.isArray(group.rules) && (depth === 0 || group.rules.length > 0) &&
  group.rules.every(rule => rule && typeof rule === "object" && ("rules" in rule ? validGroup(rule, depth + 1) :
    typeof rule.metric === "string" && typeof rule.comparison === "string" &&
    "value" in rule && "value_metric" in rule));
const validPreset = definition => definition && definition.schema === 1 &&
  ["name", "symbol", "default_expiry", "exit_mode", "remaining_action", "entry_time", "exit_time"]
    .every(field => typeof definition[field] === "string" && definition[field]) &&
  ["interval", "daily_loss", "daily_target", "fee_per_order", "slippage_bps"]
    .every(field => Number.isFinite(definition[field])) &&
  validGroup(definition.entry) && validGroup(definition.exit) &&
  Array.isArray(definition.legs) && definition.legs.length > 0 &&
  definition.legs.every(leg => leg && typeof leg.id === "string" && typeof leg.side === "string" &&
    typeof leg.option_type === "string" && ["string", "number"].includes(typeof leg.strike) &&
    Number.isFinite(leg.lots) && (leg.expiry === null || typeof leg.expiry === "string") &&
    validGroup(leg.entry) && validGroup(leg.exit));
const node = (tag, text, className) => {
  const element = document.createElement(tag);
  if (text !== undefined) element.textContent = text;
  if (className) element.className = className;
  return element;
};

function summaryValues(rows) {
  const list = node("dl", undefined, "builder-summary-values");
  for (const [label, value] of rows) {
    const item = node("div");
    item.append(node("dt", label), node("dd", String(value)));
    list.append(item);
  }
  return list;
}

function summaryConditions(title, group, metrics) {
  const section = node("section", undefined, "builder-summary-conditions");
  section.append(node("h5", title));
  const renderGroup = current => {
    const content = node("div");
    content.append(node("strong", `Match ${current.operator.toUpperCase()}`));
    const list = node("ul");
    for (const rule of current.rules) {
      const item = node("li");
      if ("rules" in rule) {
        item.append(renderGroup(rule));
      } else {
        const comparison = { gt: ">", ge: ">=", eq: "=", le: "<=", lt: "<", nearest: "nearest to" }[rule.comparison];
        const value = rule.value_metric === null ? rule.value : metrics[rule.value_metric] ?? rule.value_metric;
        item.textContent = `${metrics[rule.metric] ?? rule.metric} ${comparison} ${value}` +
          (rule.comparison === "nearest" ? ` (tolerance ${rule.tolerance}${rule.metric === "time" ? " minutes" : ""})` : "");
      }
      list.append(item);
    }
    content.append(list);
    return content;
  };
  section.append(renderGroup(group));
  return section;
}

function expirySummary(expiry) {
  if (expiry === "nearest") return "Front-week";
  if (expiry === "next") return "Front-week + 1";
  const match = /^(week|month)\+(\d+)$/.exec(expiry);
  if (!match) return expiry;
  return `Front-${match[1]}${Number(match[2]) ? ` + ${match[2]}` : ""}`;
}

function expirySelector(mode, offset, value) {
  const match = /^(week|month)\+(\d+)$/.exec(value ?? "");
  const count = match ? Number(match[2]) : value === "next" ? 1 : 0;
  const isDefaultDate = value && !match && !["nearest", "next"].includes(value) &&
    ![...mode.options].some(option => option.value === "date");
  if (isDefaultDate) {
    if (![...mode.options].some(option => option.value === value)) mode.add(new window.Option(value, value));
  }
  mode.value = isDefaultDate ? value : match ? (match[1] === "week" ? (count ? "next" : "nearest")
    : (count ? "month+N" : "month+0")) : value === null ? "inherit"
    : ["nearest", "next"].includes(value) ? value : "date";
  offset.value = count || 1;
  const update = () => {
    const active = ["next", "month+N"].includes(mode.value);
    offset.closest("label").hidden = !active;
    offset.disabled = !active;
    offset.required = active;
  };
  mode.onchange = update;
  update();
  return () => mode.value === "next" ? (Number(offset.value) === 1 ? "next" : `week+${offset.value}`)
    : mode.value === "month+N" ? `month+${offset.value}` : mode.value;
}

function strikeSummary(strike) {
  const match = String(strike).match(/^DELTA=?(.+)$/i);
  const signed = String(strike).match(/^SIGNED_DELTA=?(.+)$/i);
  const premium = String(strike).match(/^PREMIUM=?(.+)$/i);
  return match ? `Closest absolute delta ${match[1]}` : signed ? `Closest signed delta ${signed[1]}`
    : premium ? `Closest premium ${premium[1]}` : String(strike);
}

function summaryLeg(leg, title, definition, metrics) {
  const section = node("section", undefined, "builder-summary-section");
  section.append(node("h4", title), summaryValues([
    ["Action", leg.side.toUpperCase()], ["Option", leg.option_type],
    ["Strike", strikeSummary(leg.strike)], ["Lots", leg.lots],
    ["Expiry", leg.expiry === null ? `Default (${expirySummary(definition.default_expiry)})` : expirySummary(leg.expiry)],
    ...(leg.max_entries === undefined ? [] : [["Maximum entries per session", leg.max_entries]]),
  ]));
  if (leg.entry.rules.length) section.append(summaryConditions("Entry conditions", leg.entry, metrics));
  const exitTitle = definition.exit_mode === "overall" ? "Leg exit conditions (ignored in Overall mode)" : "Leg exit conditions";
  if (leg.exit.rules.length) section.append(summaryConditions(exitTitle, leg.exit, metrics));
  if (leg.auto_renew) {
    section.append(node("h5", "Automatic renewal"),
      node("p", `Up to ${leg.auto_renew.max_renewals} renewals per session; the original entry is not counted.`));
  }
  const stages = leg.replacement_chain?.stages ?? (leg.replacement ? [leg.replacement] : []);
  if (stages.length) {
    const title = leg.replacement_chain
      ? `Replacement stages (maximum ${leg.replacement_chain.max_stages})` : "Replacement";
    section.append(node("h5", title));
    stages.forEach((stage, index) => section.append(summaryLeg(stage, `Replacement ${index + 1}`, definition, metrics)));
  }
  if (leg.auto_renew || stages.length) {
    if (definition.remaining_action === "close_all") {
      section.append(node("p", "Close all stops further entries after a leg exit, including renewals and replacements."));
    } else if (definition.exit_mode === "overall") {
      section.append(node("p", "Overall mode ignores leg exit conditions, and strategy-wide exits stop further entries."));
    } else if (definition.leg_links?.some(link =>
      link.mode === "either_exit" && [link.leader, link.follower].includes(leg.id))) {
      section.append(node("p", "After either linked leg exits, this pair does not renew or replace legs for the rest of the session."));
    }
  }
  return section;
}

function renderSummary(definition, metrics) {
  const summary = $("builder-summary");
  const settings = node("section", undefined, "builder-summary-section");
  settings.append(node("h4", "Strategy settings"), summaryValues([
    ["Name", definition.name], ["Underlying", definition.symbol], ["Candles", `${definition.interval} minutes`],
    ["Default expiry", expirySummary(definition.default_expiry)],
    ["Exit mode", { leg: "Leg-wise", overall: "Overall", hybrid: "Hybrid (overall first)" }[definition.exit_mode]],
    ["After a leg exit", definition.remaining_action === "close_all"
      ? "Close all remaining legs; stop further entries" : "Re-evaluate remaining legs"],
    ["Entry from (IST)", definition.entry_time], ["Scheduled exit signal (IST)", definition.exit_time],
    ["Daily loss limit", definition.daily_loss ? `${definition.daily_loss} INR` : "Off (0 INR)"],
    [definition.leg_links?.some(link => link.cycle_profit_target) ? "Profit target per selected pair cycle" : "Daily profit target",
      definition.daily_target ? `${definition.daily_target} INR` : "Off (0 INR)"],
    ["Fee per fill", `${definition.fee_per_order} INR`], ["Adverse slippage", `${definition.slippage_bps} bps`],
  ]));
  if (definition.entry.rules.length) settings.append(summaryConditions("Overall entry conditions", definition.entry, metrics));
  const exitTitle = definition.exit_mode === "leg" ? "Overall exit conditions (ignored in Leg-wise mode)" : "Overall exit conditions";
  if (definition.exit.rules.length) settings.append(summaryConditions(exitTitle, definition.exit, metrics));
  const legs = node("section");
  legs.append(node("h4", "Option legs"));
  const grid = node("div", undefined, "builder-summary-leg-grid");
  definition.legs.forEach(leg => grid.append(summaryLeg(leg, `${leg.id}: ${leg.side.toUpperCase()} ${leg.option_type}`, definition, metrics)));
  legs.append(grid);
  const content = [settings, legs];
  if (definition.leg_links?.length) {
    const links = node("section", undefined, "builder-summary-section");
    links.append(node("h4", "Linked leg pairs"));
    definition.leg_links.forEach((link, index) => {
      const behavior = link.mode === "either_renew" ? "Either leg exits both; renew the pair"
        : link.mode === "either_exit" ? "Either leg exits both; do not renew"
          : "Trigger leg exits both; renew the pair";
      const blocked = link.mode !== "either_exit" && definition.remaining_action === "close_all";
      links.append(node("h5", `Pair ${index + 1}`), summaryValues([
        [link.mode ? "First leg" : "Trigger leg", link.leader],
        [link.mode ? "Second leg" : "Follower leg", link.follower],
        ["Exit behavior", blocked ? `${behavior} (renewal blocked by Close all)` : behavior],
        ...(link.mode ? [] : [["Follower settings", link.follower_policy === "next"
          ? "Next replacement or renewal" : "Reuse original settings"]]),
        ...(link.mode === "either_renew" ? [["Maximum pair renewals per session", link.max_renewals]] : []),
        ...(link.cycle_profit_target ? [["Profit target scope", "Current pair cycle; daily profit stop disabled"]] : []),
      ]));
    });
    content.push(links);
  }
  content.push(node("p", "Unlisted entry conditions do not restrict entry; unlisted exit conditions do not trigger exits. Daily loss, daily profit when enabled, and scheduled exits stop further entries."));
  content.push(node("p", "Simulated fills are not atomic. No margin or liquidity model is applied."));
  summary.replaceChildren(...content);
}

function select(options, value) {
  const element = node("select");
  element.replaceChildren(...options.map(([id, label]) => new window.Option(label, id)));
  element.value = value;
  return element;
}
function field(title, control) {
  const label = node("label", title);
  control.dataset.builderHelp = title;
  label.append(control);
  return label;
}
function button(text, action) {
  const element = node("button", text);
  element.type = "button";
  element.onclick = action;
  element.dataset.builderHelp = text;
  return element;
}
function input(type, value, attributes = {}) {
  const element = node("input");
  element.type = type;
  element.value = value ?? "";
  Object.assign(element, attributes);
  return element;
}

class ConditionGroup {
  constructor(value, catalogue, { leg, entry, title, depth = 0 }) {
    this.catalogue = catalogue;
    this.options = { leg, entry, depth };
    this.element = node("fieldset", undefined, "builder-conditions");
    this.element.append(node("legend", title));
    const allowed = Object.keys(catalogue.metrics).filter(metric =>
      (leg || catalogue.overall_metrics.includes(metric)) && (!entry || !["pnl", "pnl_percent"].includes(metric)));
    this.metrics = allowed.map(id => [id, catalogue.metrics[id]]);
    this.operator = select([["all", "Match ALL"], ["any", "Match ANY"]], value.operator);
    this.element.append(field("Condition matching", this.operator));
    this.rows = node("div");
    this.element.append(this.rows);
    value.rules.forEach(rule => "rules" in rule ? this.addGroup(rule) : this.add(rule));
    this.addConditionButton = button("Add condition", () =>
      this.add({ metric: "price", comparison: "gt", value: 100, value_metric: null }));
    this.element.append(this.addConditionButton);
    if (depth < 5) {
      this.addGroupButton = button("Add condition group", () => this.addGroup(emptyGroup()));
      this.element.append(this.addGroupButton);
    }
    this.emptyHint = node("small", depth ? "A condition group must contain at least one condition."
      : entry ? "No rules: enter when the entry window and overall rules allow."
        : "No rules: no condition exit. Scheduled exits and daily limits still apply.");
    this.element.append(this.emptyHint);
    this.updateButtons();
    addHelp(this.element);
  }

  addGroup(value) {
    const child = new ConditionGroup(value, this.catalogue, {
      ...this.options, depth: this.options.depth + 1, title: "Condition group",
    });
    child.element.append(button("Remove condition group", () => {
      child.element.remove();
      this.updateButtons();
    }));
    child.element.read = () => child.read();
    this.rows.append(child.element);
    addHelp(child.element);
    this.updateButtons();
  }

  updateButtons() {
    if (this.addConditionButton) this.addConditionButton.disabled = this.rows.children.length >= 20;
    if (this.addGroupButton) this.addGroupButton.disabled = this.rows.children.length >= 20;
    if (this.emptyHint) this.emptyHint.hidden = this.rows.children.length > 0;
  }

  add(rule) {
    const row = node("div", undefined, "builder-rule");
    const metric = select(this.metrics, rule.metric);
    const comparison = select([["gt", ">"], ["ge", ">="], ["eq", "="], ["le", "<="], ["lt", "<"],
      ["nearest", "Nearest to (~)"]], rule.comparison);
    const kind = select([["constant", "Value"], ["indicator", "Indicator"]], rule.value_metric === null ? "constant" : "indicator");
    const value = input("number", rule.value, { step: "any", required: true });
    const indicator = select(this.metrics.filter(([id]) => id !== "time"), rule.value_metric ?? "ema9");
    const tolerance = input("number", rule.tolerance ?? 0.05, { min: "0", max: "1000000000000", step: "any" });
    const toleranceField = field("Tolerance", tolerance);
    const update = () => {
      if (metric.value === "time") kind.value = "constant";
      kind.disabled = metric.value === "time";
      value.type = metric.value === "time" ? "time" : "number";
      value.hidden = kind.value !== "constant";
      value.required = !value.hidden;
      indicator.hidden = !value.hidden;
      toleranceField.firstChild.textContent = metric.value === "time" ? "Tolerance (minutes)" : "Tolerance (metric units)";
      toleranceField.hidden = comparison.value !== "nearest";
      tolerance.disabled = toleranceField.hidden;
      tolerance.required = !toleranceField.hidden;
    };
    metric.onchange = update;
    kind.onchange = update;
    comparison.onchange = update;
    update();
    value.value = rule.value ?? "";
    row.append(field("Metric", metric), field("Comparison", comparison), field("Compare with", kind),
      field("Value (time in IST)", value), field("Indicator", indicator), toleranceField, button("Remove condition", () => {
        row.remove();
        this.updateButtons();
      }));
    row.read = () => ({ metric: metric.value, comparison: comparison.value,
      value: kind.value === "indicator" ? null : metric.value === "time" ? value.value : numeric(value),
      value_metric: kind.value === "indicator" ? indicator.value : null,
      ...(comparison.value === "nearest" ? { tolerance: numeric(tolerance) } : {}) });
    this.rows.append(row);
    addHelp(row);
    this.updateButtons();
  }

  read() {
    return { operator: this.operator.value, rules: [...this.rows.children].map(row => row.read()) };
  }
}

class StrategyBuilder {
  constructor(onRun) {
    this.onRun = onRun;
    this.saved = null;
    this.catalogue = null;
    this.presets = null;
    this.busy = false;
    this.dirty = false;
    this.changed = false;
    this.savedBaseline = null;
    this.savedDraftsBaseline = null;
    this.editing = true;
    this.legs = [];
    this.links = [];
    this.renewalDrafts = new Map();
    $("builder-form").onsubmit = event => {
      event.preventDefault();
      this.command("run");
    };
    $("builder-save").onclick = () => this.openSave();
    $("builder-save-overwrite").onclick = () => this.command("save");
    $("builder-save-copy").onclick = () => this.command("copy");
    const saveDialog = $("builder-save-dialog");
    $("builder-save-dialog-cancel").onclick = () => { if (!this.busy) saveDialog.close(); };
    saveDialog.addEventListener("cancel", event => { if (this.busy) event.preventDefault(); });
    saveDialog.addEventListener("close", () => queueMicrotask(() => {
      if (!this.busy) $(this.saved && !this.editing ? "builder-edit" : "builder-save").focus();
    }));
    $("builder-load").onclick = () => this.load();
    $("builder-preset-load").onclick = () => this.loadPreset();
    $("builder-edit").onclick = () => {
      if (!this.saved || this.busy) return;
      this.editing = true;
      const suggested = this.legs.map(leg => leg.suggestEntry()).some(Boolean);
      this.updateChanges();
      this.controls();
      if (suggested) {
        $("builder-message").textContent =
          "Suggested delta entry rules are unsaved and apply to backtests run from this draft. Review them before saving or running.";
      }
      $("builder-name").focus();
    };
    $("builder-cancel-edit").onclick = () => {
      if (!this.saved || this.busy ||
          (this.dirty && !window.confirm("Discard unsaved edits and return to the loaded revision?"))) return;
      this.editing = false;
      this.render(clone(this.saved.definition));
      $("builder-message").textContent = "Edits discarded. The saved strategy is unchanged.";
    };
    $("builder-reset").onclick = () => {
      if (!this.catalogue || (this.dirty && !window.confirm("Discard unsaved edits and reset to the example?"))) return;
      this.saved = null;
      this.editing = true;
      this.render(clone(this.catalogue.template));
      $("builder-message").textContent = "New example draft. Saved strategies and journals are unchanged.";
    };
    $("builder-add-leg").onclick = () => {
      if (this.legs.length >= 8) return;
      const current = this.read();
      current.legs.push({ id: `leg-${Date.now()}-${current.legs.length}`, side: "buy", option_type: "CE",
        strike: "ATM", lots: 1, expiry: null, entry: emptyGroup(), exit: emptyGroup() });
      this.render(current, true);
      this.dirty = true;
      this.legs.at(-1).element.querySelector("summary").focus();
    };
    $("builder-add-link").onclick = () => {
      const used = new Set(this.links.flatMap(link => [link.leader.value, link.follower.value]));
      const available = this.legs.map(leg => leg.read().id).filter(id => !used.has(id));
      if (available.length < 2) return;
      this.addLink({ leader: available[0], follower: available[1], follower_policy: "original" });
      this.refreshLinks();
      this.dirty = true;
      this.links.at(-1).leader.focus();
    };
    $("builder-form").addEventListener("input", event => {
      if ($("builder-fields").contains(event.target)) {
        if (this.saved) this.updateChanges(); else this.dirty = true;
      }
    });
    $("builder-form").addEventListener("change", event => {
      if ($("builder-fields").contains(event.target)) {
        this.refreshLinks();
        if (this.saved) this.updateChanges(); else this.dirty = true;
      }
    });
    $("builder-form").addEventListener("click", event => {
      if ($("builder-fields").contains(event.target) &&
          event.target.closest("button") && !event.target.closest(".builder-help")) {
        if (this.saved) queueMicrotask(() => this.updateChanges()); else this.dirty = true;
      }
    }, true);
    const settingsButton = $("builder-settings-toggle"), settingsMenu = $("builder-settings-menu");
    const closeSettings = () => {
      settingsMenu.hidden = true;
      settingsButton.setAttribute("aria-expanded", "false");
    };
    settingsButton.onclick = () => {
      settingsMenu.hidden = !settingsMenu.hidden;
      settingsButton.setAttribute("aria-expanded", String(!settingsMenu.hidden));
    };
    document.addEventListener("pointerdown", event => {
      if (!settingsMenu.hidden && !settingsButton.parentElement.contains(event.target)) closeSettings();
    });
    document.addEventListener("keydown", event => {
      if (event.key === "Escape" && !settingsMenu.hidden) {
        closeSettings();
        settingsButton.focus();
      }
    });
    $("builder-tooltips").onchange = event => {
      $("strategy-builder").querySelectorAll(".builder-help").forEach(help => {
        help.hidden = !event.target.checked || Boolean(help.previousElementSibling?.hidden);
      });
    };
    for (const [id, key] of Object.entries(STATIC_HELP)) $(id).dataset.builderHelp = key;
    addHelp($("strategy-builder"));
  }

  controls() {
    const viewing = Boolean(this.saved && !this.editing);
    $("builder-fields").hidden = viewing;
    $("builder-fields").disabled = this.busy || !this.catalogue || viewing;
    $("builder-editor-notes").hidden = viewing;
    $("builder-summary").hidden = !viewing;
    if (viewing) renderSummary(this.saved.definition, this.catalogue.metrics);
    for (const id of ["builder-save", "builder-save-copy", "builder-save-overwrite", "builder-save-dialog-cancel",
      "builder-save-copy-name", "builder-edit", "builder-cancel-edit",
      "builder-load", "builder-reset", "builder-saved", "builder-start", "builder-end", "builder-run"]) {
      $(id).disabled = this.busy || !this.catalogue;
    }
    $("builder-save").disabled ||= Boolean(this.saved && !this.changed);
    $("builder-edit").hidden = !this.saved || this.editing;
    $("builder-cancel-edit").hidden = !this.saved || !this.editing;
    $("builder-save").hidden = Boolean(this.saved && !this.editing);
    $("builder-save").textContent = this.saved ? "Save changes" : "Save options strategy";
    for (const id of ["builder-edit", "builder-cancel-edit", "builder-save"]) {
      const help = $(id).nextElementSibling;
      if (help?.classList.contains("builder-help")) help.hidden = !$("builder-tooltips").checked || $(id).hidden;
    }
    $("builder-editing").textContent = this.saved
      ? `${this.editing ? "Editing" : "Viewing"} saved strategy revision ${this.saved.revision}. Runs keep an immutable copy.`
      : "Unsaved strategy draft";
    $("builder-load").disabled ||= !$("builder-saved").value;
    $("builder-preset").disabled = this.busy || !this.presets;
    $("builder-preset-load").disabled = this.busy || !this.presets || !$("builder-preset").value;
  }

  updateChanges() {
    if (!this.saved || !this.editing || !this.savedBaseline) return;
    this.changed = JSON.stringify(this.read()) !== this.savedBaseline;
    this.dirty = this.changed || JSON.stringify([...this.renewalDrafts]) !== this.savedDraftsBaseline;
    $("builder-save").disabled = this.busy || !this.catalogue || !this.changed;
  }

  async init() {
    $("builder-message").textContent = "Loading saved strategies...";
    try {
      const [catalogue, symbols] = await Promise.all([api("strategy-definitions"), api("market-regime-symbols")]);
      this.catalogue = catalogue;
      fillSymbols($("builder-symbol"), [...new Set([catalogue.template.symbol, ...symbols])]);
      this.savedOptions();
      this.presetOptions();
      this.render(clone(catalogue.template));
      $("builder-message").textContent = "New example draft. Configure costs and risk limits before backtesting.";
    } catch (error) {
      $("builder-message").textContent =
        `Unable to load strategy builder: ${error.message}. Restart the viewer after active downloads finish.`;
    } finally { this.controls(); }
  }

  savedOptions() {
    const previous = $("builder-saved").value;
    $("builder-saved").replaceChildren(...this.catalogue.definitions.map(item =>
      new window.Option(`${item.definition.name} (revision ${item.revision})`, item.id)));
    if (this.catalogue.definitions.some(item => item.id === previous)) $("builder-saved").value = previous;
  }

  presetOptions() {
    const presets = this.catalogue.presets;
    if (!Array.isArray(presets) || !presets.length || presets.some(item =>
      !item || typeof item.id !== "string" || !item.id || !validPreset(item.definition)) ||
      new Set(presets.map(item => item.id)).size !== presets.length) {
      this.presets = null;
      $("builder-preset").replaceChildren();
      $("builder-preset-message").textContent =
        "Predefined strategies are unavailable or incomplete. Restart the viewer after active downloads finish.";
      return;
    }
    this.presets = presets;
    const previous = $("builder-preset").value;
    $("builder-preset").replaceChildren(...presets.map(item => new window.Option(item.definition.name, item.id)));
    if (presets.some(item => item.id === previous)) $("builder-preset").value = previous;
    $("builder-preset-message").textContent = "";
  }

  loadPreset() {
    if (this.busy || !this.presets) return;
    const preset = this.presets.find(item => item.id === $("builder-preset").value);
    if (!preset) {
      $("builder-preset-message").textContent = "The selected predefined strategy is unavailable.";
      return;
    }
    if (this.dirty && !window.confirm("Discard unsaved edits and load the selected preset?")) return;
    this.saved = null;
    this.editing = true;
    this.render(clone(preset.definition));
    $("builder-message").textContent = `Loaded ${preset.definition.name} as a new draft. Review risk limits and costs before backtesting.`;
  }

  render(definition, preserveDrafts = false) {
    if (!preserveDrafts) this.renewalDrafts.clear();
    for (const name of ["name", "symbol", "interval", "exit_mode", "remaining_action",
      "entry_time", "exit_time", "daily_loss", "daily_target", "fee_per_order", "slippage_bps"]) {
      const control = $(`builder-${name}`);
      if (control.tagName === "SELECT" && ![...control.options].some(option => option.value === String(definition[name]))) {
        control.add(new window.Option(definition[name], definition[name]));
      }
      control.value = definition[name];
    }
    this.readDefaultExpiry = expirySelector($("builder-default_expiry"), $("builder-expiry-offset"), definition.default_expiry);
    this.entry = new ConditionGroup(definition.entry, this.catalogue, { leg: false, entry: true, title: "Overall entry" });
    this.exit = new ConditionGroup(definition.exit, this.catalogue, { leg: false, entry: false, title: "Overall exit" });
    $("builder-overall").replaceChildren(this.entry.element, this.exit.element);
    this.legs = definition.legs.map(leg => this.leg(leg));
    $("builder-legs").replaceChildren(...this.legs.map(leg => leg.element));
    this.links = [];
    $("builder-links").replaceChildren();
    (definition.leg_links ?? []).forEach(link => this.addLink(link));
    this.refreshLinks();
    if (!preserveDrafts) {
      this.dirty = false;
      this.changed = false;
      if (this.saved) {
        this.savedBaseline = JSON.stringify(this.read());
        this.savedDraftsBaseline = JSON.stringify([...this.renewalDrafts]);
      }
    } else if (this.saved) {
      this.updateChanges();
    }
    this.controls();
  }

  addLink(value) {
    const element = node("fieldset", undefined, "builder-linked-pair");
    const options = this.legs.map(leg => {
      const item = leg.read();
      return [item.id, `${item.id}: ${item.side.toUpperCase()} ${item.option_type}`];
    });
    const leader = select(options, value.leader);
    const follower = select(options, value.follower);
    const policy = select([["original", "Reuse original follower settings"],
      ["next", "Use follower's next replacement or renewal"]], value.follower_policy);
    const mode = select([["leader", "Trigger leg exits both; renew the pair"],
      ["either_exit", "Either leg exits both; do not renew"],
      ["either_renew", "Either leg exits both; renew the pair"]], value.mode ?? "leader");
    const maxRenewals = input("number", value.max_renewals ?? 3, { min: 1, max: 25, step: 1, required: true });
    const cycleProfit = input("checkbox", "cycle-profit");
    cycleProfit.checked = value.cycle_profit_target === true;
    const cycleNotice = node("small", "Per-cycle profit replaces the strategy-wide daily profit stop. The daily loss limit still applies.", "builder-linked-notice");
    const renewalSettings = node("div", undefined, "builder-linked-field");
    renewalSettings.append(field("Maximum pair renewals per session (1 to 25)", maxRenewals));
    const leaderLabel = field("Trigger leg", leader), followerLabel = field("Linked follower", follower);
    const message = node("small");
    message.setAttribute("role", "status");
    const renewalNotice = node("small",
      "Individual renewal and replacement are turned off for both linked legs. Their settings remain in this draft.",
      "builder-linked-notice");
    renewalNotice.setAttribute("role", "status");
    renewalNotice.hidden = true;
    const link = { element, leader, follower, leaderLabel, followerLabel, policy, mode, maxRenewals, renewalSettings,
      cycleProfit, cycleNotice, message,
      read: () => ({ leader: leader.value, follower: follower.value,
        follower_policy: mode.value === "leader" ? policy.value : "original",
        ...(mode.value === "leader" ? {} : { mode: mode.value }),
        ...(mode.value === "either_renew" ? { max_renewals: numeric(maxRenewals) } : {}),
        ...(cycleProfit.checked && mode.value !== "either_exit" ? { cycle_profit_target: true } : {}) }) };
    const fields = node("div", undefined, "builder-linked-controls");
    for (const label of [leaderLabel, followerLabel, field("Follower after linked exit", policy),
      field("Linked exit behavior", mode)]) {
      const wrapper = node("div", undefined, "builder-linked-field");
      wrapper.append(label);
      fields.append(wrapper);
    }
    fields.append(renewalSettings);
    const cycleSettings = node("div", undefined, "builder-linked-cycle");
    cycleSettings.append(field("Use profit target per pair cycle", cycleProfit));
    for (const control of [mode, leader, follower]) control.addEventListener("change", () => {
      if (mode.value !== "either_renew") {
        renewalNotice.hidden = true;
        return;
      }
      const ids = new Set([leader.value, follower.value]);
      const changed = this.legs.filter(leg => ids.has(leg.read().id))
        .map(leg => leg.disableIndividualRenewal()).some(Boolean);
      if (changed) renewalNotice.hidden = false;
    });
    element.append(node("legend", "Linked pair"), fields, cycleSettings, cycleNotice, renewalNotice, message,
      button("Remove linked pair", () => {
        this.links.splice(this.links.indexOf(link), 1);
        element.remove();
        this.refreshLinks();
        $("builder-add-link").focus();
      }));
    this.links.push(link);
    $("builder-links").append(element);
    addHelp(element);
  }

  refreshLinks() {
    const legs = new Map(this.legs.map(leg => {
      const value = leg.read();
      return [value.id, value];
    }));
    for (const link of this.links) {
      const other = new Set(this.links.filter(item => item !== link)
        .flatMap(item => [item.leader.value, item.follower.value]));
      for (const option of link.leader.options) option.disabled = other.has(option.value) || option.value === link.follower.value;
      for (const option of link.follower.options) option.disabled = other.has(option.value) || option.value === link.leader.value;
      const leader = legs.get(link.leader.value), follower = legs.get(link.follower.value);
      const eitherExit = link.mode.value !== "leader";
      const eitherRenew = link.mode.value === "either_renew";
      link.leaderLabel.firstChild.textContent = eitherExit ? "First linked leg" : "Trigger leg";
      link.followerLabel.firstChild.textContent = eitherExit ? "Second linked leg" : "Linked follower";
      for (const label of [link.leaderLabel, link.followerLabel]) {
        const key = label.firstChild.textContent, help = label.nextElementSibling;
        help.querySelector("button").setAttribute("aria-label", `About ${key}`);
        help.querySelector('[role="tooltip"]').textContent = HELP[key];
      }
      link.policy.disabled = eitherExit;
      link.cycleProfit.disabled = link.mode.value === "either_exit";
      link.cycleNotice.hidden = !link.cycleProfit.checked || link.cycleProfit.disabled;
      link.renewalSettings.hidden = !eitherRenew;
      link.maxRenewals.disabled = !eitherRenew;
      let error = "";
      if (!leader || !follower || leader.id === follower.id || other.has(leader.id) || other.has(follower.id)) {
        error = "Choose two different legs that are not in another linked pair.";
      } else if (!eitherExit && !leader.auto_renew) {
        error = "Enable automatic renewal on the trigger leg.";
      } else if (!eitherExit && link.policy.value === "next" &&
          !follower.auto_renew && !follower.replacement && !follower.replacement_chain) {
        error = "Enable renewal or replacement on the follower to use its next settings.";
      } else if (eitherRenew && [leader, follower].some(leg => leg.auto_renew || leg.replacement || leg.replacement_chain)) {
        error = "Disable individual leg renewal and replacement when using pair renewal.";
      } else if (link.cycleProfit.checked && link.mode.value !== "either_exit" &&
          (!(numeric($("builder-daily_target")) > 0) || $("builder-remaining_action").value === "close_all")) {
        error = "Set a positive profit target and choose Re-evaluate remaining legs for cycle renewal.";
      }
      link.leader.setCustomValidity(error);
      link.message.textContent = error;
    }
    $("builder-add-link").disabled = this.legs.length - this.links.length * 2 < 2;
  }

  leg(value, isReplacement = false) {
    const element = node("details", undefined, "builder-leg");
    element.open = true;
    const summary = node("summary", `${isReplacement ? "Replacement" : value.id}: ${value.side.toUpperCase()} ${value.option_type}`);
    const fields = node("div", undefined, "strategy-form");
    const side = select([["buy", "Buy (long)"], ["sell", "Sell (short)"]], value.side);
    const option = select([["CE", "Call (CE)"], ["PE", "Put (PE)"]], value.option_type);
    const raw = String(value.strike).toUpperCase().replaceAll(" ", "");
    const initialMode = /^\d+$/.test(raw) ? "fixed" : raw.startsWith("SIGNED_DELTA") ? "signed_delta"
      : raw.startsWith("PREMIUM") ? "premium" : raw.startsWith("DELTA") ? "delta" : raw.slice(0, 3);
    const strikeMode = select([["ATM", "ATM + offset"], ["OTM", "OTM steps"], ["ITM", "ITM steps"],
      ["delta", "Strike by absolute delta"], ["signed_delta", "Strike by signed delta"],
      ["premium", "Strike by premium"], ["fixed", "Fixed strike"]], initialMode);
    const amount = initialMode === "fixed" ? Number(raw) : ["delta", "signed_delta", "premium"].includes(initialMode)
      ? raw.replace(/^(SIGNED_DELTA|DELTA|PREMIUM)=?/, "").replace(/^\+/, "")
      : Number(raw.slice(3) || (initialMode === "ATM" ? 0 : 1));
    const strike = input("number", amount, { required: true });
    const strikeValue = field("Strike value", strike);
    const validateStrike = () => {
      const mode = strikeMode.value, value = strike.value;
      const target = ["delta", "signed_delta", "premium"].includes(mode);
      let error = "";
      if (target && value && !/^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$/.test(value)) {
        error = "Enter a decimal value without an exponent.";
      } else if (["delta", "premium"].includes(mode) && value && Number(value) <= 0) {
        error = mode === "delta" ? "Absolute delta must be greater than zero." : "Premium must be greater than zero.";
      }
      strike.setCustomValidity(error);
    };
    const updateStrike = (reset = false) => {
      const mode = strikeMode.value;
      strike.min = ["delta", "premium"].includes(mode) ? "0" : mode === "signed_delta" ? "-1"
        : mode === "fixed" ? "1" : "-1000";
      strike.max = ["delta", "signed_delta"].includes(mode) ? "1"
        : mode === "premium" ? "1000000000" : mode === "fixed" ? "100000000" : "1000";
      strike.step = ["delta", "signed_delta", "premium"].includes(mode) ? "any" : "1";
      strikeValue.firstChild.textContent = mode === "delta" ? "Absolute delta (0 to 1)"
        : mode === "signed_delta" ? "Signed delta (-1 to 1)" : mode === "premium" ? "Target premium"
          : mode === "fixed" ? "Strike" : "Steps from ATM";
      if (reset) strike.value = mode === "delta" ? "0.25" : mode === "signed_delta" ? "0.5"
        : mode === "ATM" ? "0" : "1";
      validateStrike();
    };
    strikeMode.onchange = () => updateStrike(true);
    strike.oninput = validateStrike;
    updateStrike();
    const readStrike = () => strikeMode.value === "fixed" ? numeric(strike) : strikeMode.value === "delta"
      ? `DELTA=${strike.value}` : strikeMode.value === "signed_delta" ? `SIGNED_DELTA=${strike.value}`
        : strikeMode.value === "premium" ? `PREMIUM=${strike.value}`
          : `${strikeMode.value}${Number(strike.value) >= 0 ? "+" : ""}${strike.value}`;
    const lots = input("number", value.lots, { min: "1", max: "1000", step: "1", required: true });
    const expiryMode = select([["inherit", "Inherit default"], ["nearest", "Front-week"],
      ["next", "Front-week + N"], ["month+0", "Front-month"], ["month+N", "Front-month + N"],
      ["date", "Specific expiry date"]], "inherit");
    const expiryOffset = input("number", 1, { min: 1, max: 25, step: 1 });
    const expiryOffsetField = field("Expiry offset (1 to 25)", expiryOffset);
    const readExpiry = expirySelector(expiryMode, expiryOffset, value.expiry);
    const expiry = input("date", expiryMode.value === "date" ? value.expiry : "");
    const expiryField = field("Expiry date", expiry);
    const updateExpiry = () => {
      expiryField.hidden = expiryMode.value !== "date";
      expiry.required = !expiryField.hidden;
    };
    expiryMode.addEventListener("change", updateExpiry);
    updateExpiry();
    const update = () => {
      summary.textContent = `${isReplacement ? "Replacement" : value.id}: ${side.value.toUpperCase()} ${option.value}`;
    };
    side.onchange = option.onchange = update;
    fields.append(field("Action", side), field("Option type", option),
      field("Strike selection", strikeMode), strikeValue, field("Lots", lots),
      field("Leg expiry", expiryMode), expiryOffsetField, expiryField);
    if (!isReplacement) fields.append(button("Remove leg", () => {
        if (this.legs.length === 1) return;
        const linked = this.links.some(link => [link.leader.value, link.follower.value].includes(value.id));
        if (linked && !window.confirm("Removing this leg also removes its linked pair. Continue?")) return;
        const definition = this.read();
        definition.legs = definition.legs.filter(leg => leg.id !== value.id);
        if (definition.leg_links) {
          definition.leg_links = definition.leg_links.filter(link => link.leader !== value.id && link.follower !== value.id);
          if (!definition.leg_links.length) delete definition.leg_links;
        }
        this.renewalDrafts.delete(value.id);
        this.render(definition, true);
        this.dirty = true;
        $("builder-add-leg").focus();
      }));
    const entry = new ConditionGroup(value.entry, this.catalogue, { leg: true, entry: true, title: "Leg entry conditions" });
    const exit = new ConditionGroup(value.exit, this.catalogue, { leg: true, entry: false, title: "Leg exit conditions" });
    const strikeInfo = node("p");
    const updateStrikeInfo = () => {
      strikeInfo.textContent = strike.value === "" ? "Strike selection: enter a strike value."
        : `Strike selection: ${strikeSummary(readStrike())}. This selects a contract; it is not an entry condition.`;
    };
    strikeMode.addEventListener("change", updateStrikeInfo);
    strike.addEventListener("input", updateStrikeInfo);
    updateStrikeInfo();
    entry.element.insertBefore(strikeInfo, entry.operator.closest("label"));
    const groups = node("div", undefined, "builder-grid");
    groups.append(entry.element, exit.element);
    element.append(summary, fields, groups);
    const readFields = () => ({ id: value.id, side: side.value, option_type: option.value,
      strike: readStrike(),
      lots: numeric(lots), expiry: expiryMode.value === "inherit" ? null : expiryMode.value === "date"
        ? expiry.value : readExpiry(), entry: entry.read(), exit: exit.read() });
    if (isReplacement) {
      addHelp(element);
      return { element, read: readFields };
    }

    const enabled = input("checkbox", "enabled");
    enabled.checked = Boolean(value.replacement || value.replacement_chain);
    const draft = this.renewalDrafts.get(value.id);
    const replacementFields = node("fieldset", undefined, "builder-replacement");
    const stageList = node("div", undefined, "builder-stages");
    const maximum = input("number", value.replacement_chain?.max_stages ?? draft?.maximum ?? 3,
      { min: "1", max: "9007199254740991", step: "1", required: true });
    const auto = input("checkbox", "auto");
    auto.checked = Boolean(value.auto_renew);
    let autoConfigured = Boolean(value.auto_renew || draft?.autoConfigured);
    const autoFields = node("fieldset");
    const autoLimit = input("number", value.auto_renew?.max_renewals ?? draft?.autoLimit ?? 1,
      { min: "1", max: "25", step: "1", required: true });
    autoFields.append(node("legend", "Automatic renewal settings"),
      field("Maximum renewals per session (1 to 25)", autoLimit),
      node("small", "The original entry is not counted. Renewals reuse this leg's settings and conditions."));
    const message = node("small");
    message.setAttribute("role", "status");
    const stages = [];
    const addNext = button("Add next leg", () => {
      const last = stages.at(-1);
      if (numeric(last.repeat) !== 1) {
        message.textContent = "Set the last leg's maximum entries to 1 before adding another leg.";
        last.repeat.focus();
        return;
      }
      const { id, ...settings } = last.editor.read();
      addStage({ ...settings, max_entries: 1 });
      stages.at(-1).editor.element.querySelector("summary").focus();
    });
    const refreshStages = () => {
      const cap = numeric(maximum);
      const invalid = cap !== null && cap < stages.length;
      maximum.setCustomValidity(invalid ? "The maximum cannot be less than the number of replacement legs." : "");
      message.textContent = invalid ? maximum.validationMessage : "";
      addNext.disabled = !Number.isSafeInteger(cap) || cap < 1 || stages.length >= cap;
      stages.forEach((stage, index) => {
        stage.legend.textContent = `Replacement leg ${index + 1}`;
        stage.repeat.readOnly = index < stages.length - 1;
        stage.remove.disabled = stages.length === 1;
      });
    };
    const addStage = settings => {
      const container = node("fieldset", undefined, "builder-chain-stage");
      const legend = node("legend");
      const repeat = input("number", settings.max_entries, { min: "1", max: "20", step: "1", required: true });
      const editor = this.leg({ ...clone(settings), id: value.id }, true);
      const stage = { container, legend, repeat, editor };
      stage.remove = button("Remove replacement leg", () => {
        stages.splice(stages.indexOf(stage), 1);
        container.remove();
        refreshStages();
        if (!addNext.disabled) addNext.focus();
      });
      container.append(legend, field("Maximum replacement entries per session (final leg only)", repeat),
        editor.element, stage.remove);
      stages.push(stage);
      stageList.append(container);
      addHelp(container);
      refreshStages();
    };
    maximum.addEventListener("input", refreshStages);
    replacementFields.append(node("legend", "Replacement settings"),
      field("Maximum replacement legs", maximum), addNext, message, stageList);
    const updateReplacement = () => {
      replacementFields.hidden = !enabled.checked;
      replacementFields.disabled = !enabled.checked;
      if (enabled.checked && !stages.length) {
        const initial = value.replacement_chain?.stages ??
          (value.replacement ? [value.replacement] : draft?.stages ?? [{ ...readFields(), max_entries: 1 }]);
        initial.forEach(addStage);
      }
    };
    const updateAuto = () => {
      autoFields.hidden = !auto.checked;
      autoFields.disabled = !auto.checked;
    };
    enabled.onchange = () => {
      if (enabled.checked) auto.checked = false;
      updateReplacement();
      updateAuto();
    };
    auto.onchange = () => {
      if (auto.checked) {
        autoConfigured = true;
        enabled.checked = false;
      }
      updateReplacement();
      updateAuto();
    };
    element.append(field("Enter a replacement after this leg exits", enabled), replacementFields);
    element.append(field("Automatically renew this leg after it exits", auto), autoFields);
    updateReplacement();
    updateAuto();
    addHelp(element);
    const readStages = () => stages.map(stage => {
      const { id, ...settings } = stage.editor.read();
      return { ...settings, max_entries: numeric(stage.repeat) };
    });
    return { element, disableIndividualRenewal: () => {
      const changed = enabled.checked || auto.checked;
      enabled.checked = auto.checked = false;
      updateReplacement();
      updateAuto();
      return changed;
    }, suggestEntry: () => {
      const target = numeric(strike);
      if (strikeMode.value !== "delta" || entry.read().rules.length || target === null ||
          !Number.isFinite(target) || target <= 0 || target > 1) return false;
      const isCall = option.value === "CE";
      entry.add({ metric: "delta", comparison: "nearest",
        value: isCall ? target : -target, value_metric: null, tolerance: 0.05 });
      return true;
    }, hasInactiveDraft: () =>
      (!enabled.checked && (stages.length > 0 || Boolean(draft?.stages?.length))) ||
      (!auto.checked && autoConfigured), read: () => {
      const result = readFields();
      const replacements = stages.length ? readStages() : draft?.stages;
      this.renewalDrafts.set(value.id, { maximum: numeric(maximum), stages: replacements,
        chainKind: Boolean(value.replacement_chain || draft?.chainKind), autoLimit: numeric(autoLimit), autoConfigured });
      if (enabled.checked) {
        const maxStages = numeric(maximum);
        if (replacements.length === 1 && maxStages === 3 && !value.replacement_chain && !draft?.chainKind) {
          result.replacement = replacements[0];
        } else {
          result.replacement_chain = { max_stages: maxStages, stages: replacements };
        }
      } else if (auto.checked) {
        result.auto_renew = { max_renewals: numeric(autoLimit) };
      }
      return result;
    } };
  }

  read() {
    const result = { schema: 1 };
    for (const name of ["name", "symbol", "exit_mode", "remaining_action", "entry_time", "exit_time"]) {
      result[name] = $(`builder-${name}`).value.trim();
    }
    result.default_expiry = this.readDefaultExpiry();
    for (const name of ["interval", "daily_loss", "daily_target", "fee_per_order", "slippage_bps"]) {
      result[name] = numeric($(`builder-${name}`));
    }
    result.entry = this.entry.read();
    result.exit = this.exit.read();
    result.legs = this.legs.map(leg => leg.read());
    if (this.links.length) result.leg_links = this.links.map(link => link.read());
    return result;
  }

  async load() {
    if (this.busy || !this.catalogue || (this.dirty && !window.confirm("Discard unsaved edits and load the selected strategy?"))) return;
    this.busy = true;
    this.controls();
    const id = $("builder-saved").value;
    try {
      this.catalogue = await api("strategy-definitions");
      this.savedOptions();
      this.presetOptions();
      const saved = this.catalogue.definitions.find(item => item.id === id);
      if (!saved) throw new Error("Saved strategy no longer exists");
      this.saved = saved;
      this.editing = false;
      this.render(clone(this.saved.definition));
      $("builder-message").textContent = `Loaded ${this.saved.definition.name}.`;
    } catch (error) {
      $("builder-message").textContent = `Load failed: ${error.message}. Your draft was not replaced.`;
    } finally { this.busy = false; this.controls(); }
  }

  validate(action) {
    const dates = [$("builder-start"), $("builder-end")];
    dates.forEach(control => { control.required = action === "run"; });
    if (!$("builder-form").reportValidity()) return false;
    if (action === "run") {
      const days = (Date.parse(`${dates[1].value}T00:00:00Z`) - Date.parse(`${dates[0].value}T00:00:00Z`)) / 86400000;
      if (days < 0 || days > 50) {
        $("builder-message").textContent = days < 0
          ? "Backtest start must not be after the end date." : "Backtests are limited to 51 inclusive calendar days.";
        dates[1].focus();
        return false;
      }
    }
    return !((action !== "run" || this.editing || !this.saved) &&
      this.legs.some(leg => leg.hasInactiveDraft()) &&
      !window.confirm("Only the selected renewal mode is saved or run. Inactive settings remain in this draft until it is reloaded. Continue?"));
  }

  openSave() {
    if (this.busy || !this.catalogue) return;
    if (!this.saved) {
      this.command("save");
      return;
    }
    this.updateChanges();
    if (!this.editing || !this.changed || !this.validate("save")) return;
    $("builder-save-copy-name").value = $("builder-name").value.trim();
    $("builder-save-error").textContent = "";
    $("builder-save-dialog").showModal();
    $("builder-save-dialog-cancel").focus();
  }

  async command(action) {
    if (this.busy || !this.catalogue) return;
    const dialog = $("builder-save-dialog");
    if (action !== "run" && ((this.saved && (!this.editing || !this.changed || !dialog.open)) ||
        (action === "copy" && !this.saved))) return;
    if (!dialog.open && !this.validate(action)) return;
    const definition = action === "run" && this.saved && !this.editing ? clone(this.saved.definition) : this.read();
    if (action === "copy") {
      const name = $("builder-save-copy-name").value.trim();
      if (!name || name.length > 80) {
        $("builder-save-error").textContent = "Enter a new strategy name containing 1 to 80 characters.";
        $("builder-save-copy-name").focus();
        return;
      }
      if (this.catalogue.definitions.some(item =>
        item.definition.name.trim().toLocaleLowerCase() === name.toLocaleLowerCase())) {
        $("builder-save-error").textContent = "Choose a name that is not already used by a saved strategy.";
        $("builder-save-copy-name").focus();
        return;
      }
      definition.name = name;
    }
    this.busy = true;
    this.controls();
    $("builder-message").textContent = action !== "run" ? "Saving strategy..." : "Starting historical backtest...";
    try {
      if (action !== "run") {
        const saved = await post("strategy-definitions", { definition,
          strategy_id: action === "copy" ? null : this.saved?.id ?? null,
          revision: action === "copy" ? 0 : this.saved?.revision ?? 0 });
        this.saved = saved;
        $("builder-name").value = saved.definition.name;
        this.savedBaseline = JSON.stringify(this.read());
        this.savedDraftsBaseline = JSON.stringify([...this.renewalDrafts]);
        this.changed = false;
        this.editing = false;
        this.catalogue.definitions = [...this.catalogue.definitions.filter(item => item.id !== saved.id), saved];
        this.savedOptions();
        $("builder-saved").value = saved.id;
        this.dirty = false;
        if (dialog.open) dialog.close();
        $("builder-message").textContent = `Saved ${saved.definition.name}. It survives a server restart.`;
      } else {
        const report = await post("strategy-backtests", { definition,
          start: $("builder-start").value, end: $("builder-end").value });
        $("builder-message").textContent = `Started ${report.run.run_id}. Progress, P&L, fills, pause/resume and journals are in Strategy Runner.`;
        this.onRun(report.run.run_id);
      }
    } catch (error) {
      $("builder-message").textContent = `${action !== "run" ? "Save" : "Backtest request"} failed: ${error.message}. ` +
        "Your edits are retained. Check saved strategies/runs before retrying an uncertain request.";
      if (dialog.open) $("builder-save-error").textContent = $("builder-message").textContent;
    } finally { this.busy = false; this.controls(); }
  }
}

let builder;
export function initBuilder(onRun) {
  if (!builder) {
    builder = new StrategyBuilder(onRun);
    builder.init();
  } else if (!builder.catalogue) builder.init();
}
