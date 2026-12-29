const GROUPS = [
  ["Expiry selection", [
    ["years", "Years of history", "Years of expiry history for downloads without a trading-date range.", "positive-number"],
    ["latest_expiries", "Latest expiries", "Limit downloads without a trading-date range to the latest expiries. Blank means all.", "optional-integer"],
    ["from_month", "From expiry month", "First expiry month for downloads without a trading-date range. Blank means no limit.", "month"],
    ["to_month", "To expiry month", "Last expiry month for downloads without a trading-date range. Blank means no limit.", "month"],
    ["enable_non_expired_expiries", "Include active expiries", "Include today's and future expiries in date-selected downloads. This may download more contracts; active History does not provide Greeks.", "boolean"],
    ["expiry_batch_size", "Expiry batch size", "Maximum expiries processed in each batch. Blank means no batch limit.", "optional-integer"],
    ["expiry_dates_window_days", "Expiry discovery window (days)", "Maximum date window for each expiry-discovery request.", "integer"],
    ["contract_history_days", "Contract history (days)", "Days requested up to each expired contract's expiry. Extended as needed for selected trading dates.", "integer"],
  ]],
  ["Download and retry defaults", [
    ["fetch_underlying", "Fetch underlying candles", "Download underlying candles along with option data when an underlying source is configured.", "boolean"],
    ["retry_no_data", "Retry no-data contracts", "Retry contracts previously recorded as having no broker data.", "boolean"],
    ["retry_missing_greeks", "Retry missing candles and Greeks", "Inspect saved contracts for missing candle values or Greeks. The downloader checkbox can override this default per job.", "boolean"],
    ["force_retry_missing_greeks", "Force retry unchanged gaps", "Retry unchanged gaps and no-data results. Requires retrying missing candles and Greeks; the downloader checkbox can override it per job.", "boolean"],
  ]],
  ["Fyers limits and retries", [
    ["call_interval_seconds", "Delay between calls (seconds)", "Delay applied by each download before broker calls, in addition to shared rate limits.", "number"],
    ["parallel_calls", "Parallel calls per download", "Maximum parallel calls for a download. The viewer uses its shared worker pool instead.", "integer"],
    ["max_calls_per_second", "Maximum calls per second", "Shared maximum Fyers call starts per second across participating local processes.", "integer"],
    ["max_calls_per_minute", "Maximum calls per minute", "Shared maximum Fyers call starts per minute across participating local processes.", "integer"],
    ["max_in_flight", "Maximum calls in flight", "Shared maximum simultaneous Fyers calls. Increasing the viewer's worker pool requires a viewer restart.", "integer"],
    ["max_running_jobs", "Maximum running jobs", "Maximum simultaneous viewer jobs. Changes require a viewer restart; jobs for the same underlying still run one at a time.", "integer"],
    ["rate_limit_code", "Rate-limit response code", "Fyers response code that causes the downloader to wait and retry.", "signed-integer"],
    ["rate_limit_retries", "Rate-limit attempts", "Maximum attempts when Fyers returns the configured rate-limit response.", "integer"],
    ["rate_limit_wait_seconds", "Rate-limit wait (seconds)", "Wait after a rate-limit response before another attempt.", "number"],
    ["connect_timeout_seconds", "Connection timeout (seconds)", "Timeout for establishing a Fyers HTTP connection.", "positive-number"],
    ["read_timeout_seconds", "Read timeout (seconds)", "Timeout while waiting for a Fyers HTTP response.", "positive-number"],
  ]],
];

const SETTINGS = GROUPS.flatMap(([, fields]) => fields);

function renderFields(container, settings) {
  const expected = SETTINGS.map(([key]) => key).sort();
  if (JSON.stringify(Object.keys(settings).sort()) !== JSON.stringify(expected)) {
    throw new Error("The configuration fields do not match this viewer. Restart the viewer after active jobs finish.");
  }
  container.replaceChildren(...GROUPS.map(([title, fields]) => {
    const group = document.createElement("fieldset"), legend = document.createElement("legend");
    const grid = document.createElement("div");
    group.className = "settings-group";
    grid.className = "settings-grid";
    legend.textContent = title;
    for (const [key, title, explanation, kind] of fields) {
      const field = document.createElement("div"), heading = document.createElement("div");
      const label = document.createElement("label"), input = document.createElement("input");
      const help = document.createElement("span"), button = document.createElement("button");
      const tooltip = document.createElement("span");
      field.className = "settings-field";
      heading.className = "settings-field-heading";
      label.htmlFor = `setting-${key}`;
      label.textContent = title;
      input.id = `setting-${key}`;
      input.name = key;
      input.dataset.setting = kind;
      input.type = kind === "boolean" ? "checkbox" : kind === "month" ? "month" : "number";
      if (kind === "boolean") input.checked = settings[key];
      else {
        input.value = settings[key] ?? "";
        input.required = kind !== "optional-integer" && kind !== "month";
        if (input.type === "number") {
          input.step = kind === "number" || kind === "positive-number" ? "any" : "1";
          if (kind !== "signed-integer") input.min = kind.includes("integer") ? "1" : "0";
        }
      }
      help.className = "settings-help";
      button.type = "button";
      button.textContent = "?";
      button.setAttribute("aria-label", `About ${title}`);
      button.setAttribute("aria-describedby", `help-${key}`);
      tooltip.id = `help-${key}`;
      tooltip.setAttribute("role", "tooltip");
      tooltip.textContent = explanation;
      help.append(button, tooltip);
      heading.append(label, help);
      field.append(heading, input);
      grid.appendChild(field);
    }
    group.append(legend, grid);
    return group;
  }));
}

function readFields(container) {
  return Object.fromEntries([...container.querySelectorAll("[data-setting]")].map(input => {
    const kind = input.dataset.setting;
    return [input.name, kind === "boolean" ? input.checked :
      input.value === "" ? null : kind === "month" ? input.value : input.valueAsNumber];
  }));
}

export function initDownloadSettings({ load, save, reset, onSaved }) {
  const menuButton = document.getElementById("menu-toggle"), menu = document.getElementById("app-menu-options");
  const dialog = document.getElementById("download-settings-dialog"), form = document.getElementById("download-settings-form");
  const fields = document.getElementById("download-settings-fields"), message = document.getElementById("download-settings-message");
  const saveButton = document.getElementById("download-settings-save");
  const resetButton = document.getElementById("download-settings-reset");
  const closeButtons = ["download-settings-close", "download-settings-cancel"].map(id => document.getElementById(id));
  let previous = null, sequence = 0, saving = false;
  const closeMenu = () => { menu.hidden = true; menuButton.setAttribute("aria-expanded", "false"); };
  menuButton.onclick = () => {
    menu.hidden = !menu.hidden;
    menuButton.setAttribute("aria-expanded", String(!menu.hidden));
  };
  document.addEventListener("pointerdown", event => {
    if (!menu.hidden && !menu.contains(event.target) && event.target !== menuButton) closeMenu();
  });
  document.addEventListener("keydown", event => {
    if (event.key === "Escape" && !menu.hidden) { closeMenu(); menuButton.focus(); }
  });
  document.getElementById("download-settings-open").onclick = async () => {
    closeMenu();
    dialog.showModal();
    const mine = ++sequence;
    previous = null;
    fields.replaceChildren();
    saveButton.disabled = true;
    resetButton.disabled = true;
    message.textContent = "Loading download configuration...";
    try {
      const result = await load();
      if (mine !== sequence) return;
      if (result.storage !== "user-overrides-v1") {
        throw new Error("Restart the viewer after active jobs finish before changing settings.");
      }
      renderFields(fields, result.settings);
      previous = result.settings;
      message.textContent = "";
      saveButton.disabled = false;
      resetButton.disabled = false;
    } catch (error) {
      if (mine === sequence) message.textContent = `Unable to load download configuration: ${error.message}`;
    }
  };
  dialog.addEventListener("close", () => { sequence++; menuButton.focus(); });
  dialog.addEventListener("cancel", event => { if (saving) event.preventDefault(); });
  closeButtons.forEach(button => { button.onclick = () => dialog.close(); });
  const persist = async (operation, resetting) => {
    if (!previous || saving) return;
    saving = true;
    saveButton.disabled = true;
    resetButton.disabled = true;
    closeButtons.forEach(button => { button.disabled = true; });
    message.textContent = resetting ? "Restoring defaults..." : "Saving...";
    try {
      const result = await operation();
      if (resetting) renderFields(fields, result.settings);
      onSaved(previous, result.settings);
      previous = result.settings;
      message.textContent = `${resetting ? "Defaults restored." : "Saved."} Changes to job capacity and increases to the worker pool require a viewer restart.`;
    } catch (error) {
      message.textContent = `Unable to ${resetting ? "reset" : "save"} download configuration: ${error.message}`;
    } finally {
      saving = false;
      saveButton.disabled = false;
      resetButton.disabled = false;
      closeButtons.forEach(button => { button.disabled = false; });
    }
  };
  resetButton.onclick = () => persist(() => reset({ previous }), true);
  form.onsubmit = event => {
    event.preventDefault();
    if (!previous || saving || !form.reportValidity()) return;
    return persist(() => save({ settings: readFields(fields), previous }), false);
  };
}
