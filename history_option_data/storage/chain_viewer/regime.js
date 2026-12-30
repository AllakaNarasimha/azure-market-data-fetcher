import { $, api, fillSymbols } from "/static/shared.js";
import { paginateTable } from "/static/data-table.js";

class MarketRegimeViewer {
  constructor() {
    this.form = $("regime-form");
    this.button = $("run-regime");
    this.checkButton = $("check-regime");
    this.savedButton = $("saved-regime");
    this.exportButton = $("export-regime");
    this.table = $("regime-table");
    this.availabilityTable = $("regime-availability-table");
    this.benchmarkTable = $("regime-benchmark-table");
    this.result = null;
    this.ticket = 0;
    this.expiryTicket = 0;
    this.expiryLoading = false;
    this.running = false;
    this.form.onsubmit = event => this.run(event);
    this.checkButton.onclick = event => this.run(event, "check");
    this.savedButton.onclick = event => this.run(event, "saved");
    this.form.onchange = event => {
      this.ticket++;
      this.clear();
      $("regime-message").textContent = "";
      if (["regime-symbol", "regime-start", "regime-end", "regime-context"].includes(event.target.id)) this.loadExpiries();
    };
    this.exportButton.onclick = () => this.export();
  }

  clear() {
    this.exportButton.disabled = true;
    this.result = null;
    $("regime-benchmark-message").textContent = "";
    for (const table of [this.table, this.availabilityTable, this.benchmarkTable]) {
      if (window.jQuery?.fn.bootstrapTable && window.jQuery(table).data("bootstrap.table")) {
        window.jQuery(table).bootstrapTable("destroy");
      }
      table.replaceChildren();
    }
  }

  async loadSymbols() {
    try {
      fillSymbols($("regime-symbol"), await api("market-regime-symbols"));
      if (!$("regime-symbol").value) $("regime-message").textContent = "No configured symbols are available.";
      else this.loadExpiries();
    } catch (error) {
      $("regime-message").textContent = `Unable to load symbols: ${error.message}`;
    }
  }

  updateButtons() {
    for (const button of [this.button, this.checkButton, this.savedButton]) {
      button.disabled = this.running || this.expiryLoading;
    }
  }

  async loadExpiries() {
    const mine = ++this.expiryTicket;
    const selects = { futures: $("regime-futures-expiry"), options: $("regime-option-expiry") };
    const previous = Object.fromEntries(Object.entries(selects).map(([key, select]) => [key, select.value]));
    for (const select of Object.values(selects)) {
      select.replaceChildren(new window.Option("Automatic (nearest observed)", ""));
      select.disabled = true;
    }
    const symbol = $("regime-symbol").value, start = $("regime-start").value, end = $("regime-end").value;
    const message = $("regime-expiry-message");
    if ($("regime-context").value === "spot") {
      this.expiryLoading = false;
      this.updateButtons();
      message.textContent = "Spot-only V1: futures, VIX and PCR/OI are not requested. Missing optional context does not block valid spot research.";
      return;
    }
    if (!symbol || !start || !end || start > end) {
      this.expiryLoading = false;
      this.updateButtons();
      message.textContent = "Select a symbol and date range to load saved expiries.";
      return;
    }
    this.expiryLoading = true;
    this.updateButtons();
    message.textContent = "Loading saved expiries...";
    try {
      const result = await api("market-regime-expiries", { symbol, start, end });
      if (mine !== this.expiryTicket) return;
      for (const [key, select] of Object.entries(selects)) {
        for (const expiry of result[key]) select.add(new window.Option(expiry, expiry));
        if (result[key].includes(previous[key])) select.value = previous[key];
        select.disabled = false;
      }
      message.textContent = "Expiries have saved candles in the selected range; context may still be incomplete.";
    } catch (error) {
      if (mine !== this.expiryTicket) return;
      const restart = error.message.includes("unknown path /api/market-regime-expiries")
        ? " Restart the viewer after active downloads finish." : "";
      message.textContent = `Unable to load saved expiries: ${error.message}. Automatic selection remains available.${restart}`;
      for (const select of Object.values(selects)) select.disabled = false;
    } finally {
      if (mine === this.expiryTicket) {
        this.expiryLoading = false;
        this.updateButtons();
      }
    }
  }

  async run(event, mode = "run") {
    event.preventDefault();
    if (this.running || this.expiryLoading || !this.form.reportValidity()) return;
    const mine = ++this.ticket;
    this.running = true;
    this.updateButtons();
    $("regime-message").textContent = mode === "saved" ? "Loading saved checks..." : "Checking data...";
    try {
      this.clear();
      const params = {
        symbol: $("regime-symbol").value,
        start: $("regime-start").value,
        end: $("regime-end").value,
        interval: $("regime-interval").value,
        mode,
      };
      if ($("regime-context").value === "spot") params.spot_only = "1";
      else {
        if ($("regime-futures-expiry").value) params.futures_expiry = $("regime-futures-expiry").value;
        if ($("regime-option-expiry").value) params.option_expiry = $("regime-option-expiry").value;
      }
      const result = await api("market-regime", params);
      if (mine !== this.ticket) return;
      const missing = items => items.map(item =>
        `${item.label}: ${item.count} period(s); ${item.examples.join("; ")}`
      ).join(" | ") || "-";
      const days = result.availability.days.map(day => ({
        date: day.date, status: day.status, usable: `${day.usable}/${day.total}`, skipped: day.skipped,
        required: missing(day.missing_required), optional: missing(day.missing_optional),
        checked_at: day.checked_at ?? result.availability.checked_at,
      }));
      paginateTable(this.availabilityTable, {
        data: days,
        escape: true,
        columns: [
          { field: "date", title: "Session (IST)" },
          { field: "status", title: "Status" },
          { field: "usable", title: "Usable / total" },
          { field: "skipped", title: "Skipped" },
          { field: "required", title: "Missing required data" },
          { field: "optional", title: "Missing optional data" },
          { field: "checked_at", title: "Checked (UTC)" },
        ],
      });
      const number = value => value == null ? "-" : Number(value).toFixed(2);
      const rows = result.rows.map(row => ({
        as_of: row.as_of, candidate: row.candidate, direction: row.direction,
        status: row.direction_status, volatility: row.volatility,
        signal: row.research_signal ? "Yes" : "No",
        ema_fast: number(row.indicators.ema_fast), ema_slow: number(row.indicators.ema_slow),
        adx: number(row.indicators.adx), atr: number(row.indicators.atr),
        atr_ratio: number(row.indicators.atr_ratio), vix: number(row.optional_context.india_vix),
        vix_percentile: number(row.optional_context.vix_percentile),
        futures_vwap: number(row.optional_context.futures_vwap), futures_close: number(row.optional_context.futures_close),
        futures_contract: row.optional_context.futures_contract ?? "-",
        pcr: number(row.optional_context.pcr), pcr_change: number(row.optional_context.pcr_change),
        pcr_expiry: row.optional_context.pcr_expiry ?? "-",
        pcr_coverage: row.optional_context.pcr_coverage ?? "-",
        reasons: row.reasons.join("; "),
      }));
      if (mode === "run") paginateTable(this.table, {
        data: rows,
        escape: true,
        columns: [
          { field: "as_of", title: "Bar close (IST)" },
          { field: "candidate", title: "Candidate" },
          { field: "direction", title: "Direction" },
          { field: "status", title: "Status" },
          { field: "volatility", title: "Volatility" },
          { field: "signal", title: "Research signal" },
          { field: "ema_fast", title: "EMA 9" },
          { field: "ema_slow", title: "EMA 21" },
          { field: "adx", title: "ADX 14" },
          { field: "atr", title: "ATR 14" },
          { field: "atr_ratio", title: "ATR ratio" },
          { field: "futures_contract", title: "Futures contract" },
          { field: "futures_close", title: "Futures close" },
          { field: "futures_vwap", title: "Futures VWAP" },
          { field: "pcr_expiry", title: "Option expiry" },
          { field: "pcr", title: "Observed PCR" },
          { field: "pcr_change", title: "PCR change" },
          { field: "pcr_coverage", title: "PCR coverage" },
          { field: "vix", title: "India VIX" },
          { field: "vix_percentile", title: "VIX percentile (0-1)" },
          { field: "reasons", title: "Reasons" },
        ],
      });
      if (mode === "run" && result.benchmark) {
        const benchmarkRows = result.benchmark.partitions.flatMap(partition =>
          partition.variants.map(variant => ({
            partition: partition.name, months: partition.months.join(", "), variant: variant.name,
            days: partition.days, skipped_days: partition.skipped_days,
            valid: variant.valid_periods, confirmed: variant.confirmed_periods,
            coverage: variant.coverage == null ? "-" : `${(variant.coverage * 100).toFixed(1)}%`,
            signals: variant.research_signals, changes: variant.direction_changes,
            duration: number(variant.mean_confirmed_duration_minutes),
            horizons: [15, 30, 60].map(horizon => {
              const metrics = variant.horizons[horizon];
              return `${horizon}m: n=${metrics.directional_samples}, return=${number(metrics.mean_signed_return_pct)}%, ` +
                `favorable=${number(metrics.mean_favorable_excursion_pct)}%, adverse=${number(metrics.mean_adverse_excursion_pct)}%, ` +
                `neutral n=${metrics.neutral_samples}, breakout=${metrics.neutral_breakout_rate == null ? "-" : `${(metrics.neutral_breakout_rate * 100).toFixed(1)}%`}`;
            }).join(" | "),
            context: `VWAP ${variant.vwap_periods}; VIX percentile ${variant.vix_percentile_periods}; PCR ${variant.pcr_periods}`,
          }))
        );
        paginateTable(this.benchmarkTable, {
          data: benchmarkRows,
          escape: true,
          columns: [
            { field: "partition", title: "Period" }, { field: "months", title: "Calendar months" },
            { field: "variant", title: "Variant" }, { field: "days", title: "Days" },
            { field: "skipped_days", title: "Skipped days" }, { field: "valid", title: "Valid periods" },
            { field: "confirmed", title: "Confirmed periods" }, { field: "coverage", title: "Coverage" },
            { field: "signals", title: "Research signals" }, { field: "changes", title: "Direction changes" },
            { field: "duration", title: "Mean confirmed duration (minutes)" },
            { field: "context", title: "Available context periods" },
            { field: "horizons", title: "Forward outcomes" },
          ],
        });
        $("regime-benchmark-message").textContent =
          [result.benchmark.split_reason, ...result.benchmark.limitations].filter(Boolean).join(" ");
      }
      this.result = result;
      this.exportButton.disabled = false;
      const skipped = days.reduce((total, day) => total + day.skipped, 0);
      const usable = result.availability.days.reduce((total, day) => total + day.usable, 0);
      $("regime-message").textContent = mode === "saved"
        ? `${days.length} saved day(s). Saved checks may be out of date; check again before replay.`
        : `${days.length} day(s) checked; ${usable} usable interval(s), ${skipped} interval(s) skipped.` +
          (mode === "run" ? ` ${rows.length} replay rows returned.` : "");
    } catch (error) {
      if (mine === this.ticket) $("regime-message").textContent = `Unable to ${mode === "run" ? "run replay" : "check data"}: ${error.message}`;
    } finally {
      this.running = false;
      this.updateButtons();
    }
  }

  export() {
    if (!this.result) return;
    const url = URL.createObjectURL(new Blob([JSON.stringify(this.result, null, 2)], { type: "application/json" }));
    const link = document.createElement("a");
    link.href = url;
    link.download = `market-regime-${this.result.symbol.replace(/[^A-Za-z0-9._-]/g, "_")}-${this.result.start}-${this.result.end}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }

  loadReference(settings) {
    if (this.running) throw new Error("Wait for the current regime request to finish before loading the sample");
    if (![...$("regime-symbol").options].some(option => option.value === settings.symbol)) {
      throw new Error("NIFTY is not available in the configured symbols. Configure or download its spot history first");
    }
    this.ticket++;
    this.clear();
    $("regime-symbol").value = settings.symbol;
    $("regime-interval").value = settings.interval;
    $("regime-context").value = "spot";
    this.loadExpiries();
    $("regime-message").textContent = "Markdown research sample: NIFTY, five-minute bars, spot-only V1. Select historical dates, check data, then run replay. No orders are placed.";
  }
}

let viewer;
export function initRegime() {
  if (!viewer) {
    viewer = new MarketRegimeViewer();
    viewer.ready = viewer.loadSymbols();
  }
}

export async function loadRegimeReference(settings) {
  initRegime();
  await viewer.ready;
  viewer.loadReference(settings);
}
