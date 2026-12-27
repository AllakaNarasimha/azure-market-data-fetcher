const DEPENDENCY_MESSAGE = "Viewer dependencies are missing. Run npm ci in history_option_data/storage/chain_viewer.";

// A column that sorts, unless `options` says otherwise.
export function column(field, title, options = {}) {
  return { field, title, sortable: true, ...options };
}

// A Bootstrap Table that redraws only when its rows change and keeps filter values and keyboard focus across refreshes.
export class DataTable {
  #id;
  #filters;
  #columns;
  #table = null;
  #previousRows;
  #focusKey = null;

  constructor({ id, filters, columns }) {
    this.#id = id;
    this.#filters = filters;
    this.#columns = columns;
  }

  update(rows) {
    DataTable.#requireDependencies();
    const nextRows = JSON.stringify(rows);
    if (nextRows === this.#previousRows) return;
    if (this.#table) this.#reload(rows);
    else this.#create(rows);
    this.#previousRows = nextRows;
  }

  static #requireDependencies() {
    const defaults = window.jQuery?.fn.bootstrapTable?.defaults;
    if (!defaults || !("filterControl" in defaults)) throw new Error(DEPENDENCY_MESSAGE);
  }

  #create(rows) {
    this.#table = window.jQuery(`#${this.#id}`);
    this.#table.bootstrapTable({
      columns: this.#columns, data: rows, escape: true, filterControl: true,
      filterControlContainer: `#${this.#filters}`, searchTimeOut: 0,
      onPostHeader: () => this.#makeHeadersAccessible(),
      onPreBody: () => this.#rememberFocus(),
      onPostBody: () => this.#restoreFocus(),
    });
    document.querySelectorAll(`#${this.#filters} input`).forEach(input => {
      input.addEventListener("input", () => window.jQuery(input).trigger("keyup"));
    });
  }

  #reload(rows) {
    const controls = [...document.querySelectorAll(`#${this.#filters} input, #${this.#filters} select`)];
    const values = controls.map(control => control.value);
    this.#table.bootstrapTable("load", rows);
    controls.forEach((control, index) => { control.value = values[index]; });
  }

  #makeHeadersAccessible() {
    document.querySelectorAll(`#${this.#id} .th-inner.sortable`).forEach(header => {
      header.setAttribute("role", "button");
      header.setAttribute("tabindex", "0");
      header.setAttribute("aria-label", `Sort by ${header.textContent.trim()}`);
      header.onkeydown = event => {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          header.click();
        }
      };
    });
  }

  #rememberFocus() {
    const active = document.activeElement;
    this.#focusKey = this.#table[0].contains(active) ? active.dataset.focusKey : null;
  }

  #restoreFocus() {
    if (this.#focusKey && document.activeElement === document.body) {
      [...this.#table[0].querySelectorAll("[data-focus-key]")]
        .find(element => element.dataset.focusKey === this.#focusKey)?.focus();
    }
    this.#focusKey = null;
  }
}
