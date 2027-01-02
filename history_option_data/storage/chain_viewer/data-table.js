const DEPENDENCY_MESSAGE = "Viewer dependencies are missing. Run npm ci in history_option_data/storage/chain_viewer.";

export const PAGINATION_OPTIONS = { pagination: true, pageSize: 100, pageList: [25, 50, 100] };

export function enableTableScrolling(element) {
  element.closest(".bootstrap-table").querySelector(".fixed-table-container").tabIndex = 0;
}

export function preserveTableScroll(element, update) {
  const container = element.closest(".bootstrap-table")?.querySelector(".fixed-table-container");
  if (!container) return update();
  const { scrollLeft, scrollTop } = container;
  const result = update();
  container.scrollLeft = scrollLeft;
  container.scrollTop = scrollTop;
  return result;
}

export function paginateTable(element, options = {}) {
  if (!window.jQuery?.fn.bootstrapTable) throw new Error(DEPENDENCY_MESSAGE);
  window.jQuery(element).bootstrapTable({ ...PAGINATION_OPTIONS, ...options });
  enableTableScrolling(element);
}

export function column(field, title, options = {}) {
  return { field, title, sortable: true, ...options };
}

export function makeSortableHeadersAccessible(id) {
  document.querySelectorAll(`#${id} .th-inner.sortable`).forEach(header => {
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

function displayValue(column, row) {
  const raw = row[column.field];
  const value = column.formatter && column.searchFormatter !== false
    ? column.formatter(raw, row) : raw;
  if (value instanceof window.Node) return value.textContent;
  return value == null ? "-" : String(value);
}

export class HeaderFilters {
  #id;
  #columns;
  #values;
  #onChange;
  #selected = {};
  #popup = null;
  #opener = null;
  #dismiss = null;
  #reposition = null;
  #sequence = 0;

  constructor(id, columns, values, onChange) {
    this.#id = id;
    this.#columns = columns.filter(item => item.searchable !== false);
    this.#values = values;
    this.#onChange = onChange;
  }

  get selections() { return this.#selected; }

  attach() {
    makeSortableHeadersAccessible(this.#id);
    this.#columns.forEach(item => {
      const th = document.querySelector(`#${this.#id} th[data-field="${item.field}"]`);
      if (!th || th.querySelector(".column-filter-button")) return;
      const button = document.createElement("button");
      button.type = "button";
      button.className = "column-filter-button";
      button.textContent = "\u25be";
      button.setAttribute("aria-label", `Filter ${item.title}`);
      button.setAttribute("aria-haspopup", "dialog");
      button.setAttribute("aria-expanded", "false");
      if (Object.hasOwn(this.#selected, item.field)) button.classList.add("active");
      button.onclick = event => { event.stopPropagation(); this.#open(item, button); };
      th.appendChild(button);
    });
  }

  close(restoreFocus = false) {
    this.#sequence++;
    document.removeEventListener("pointerdown", this.#dismiss);
    document.removeEventListener("keydown", this.#dismiss);
    window.removeEventListener("resize", this.#reposition);
    this.#dismiss = null;
    this.#reposition = null;
    this.#popup?.remove();
    this.#opener?.setAttribute("aria-expanded", "false");
    if (restoreFocus) this.#opener?.focus();
    this.#popup = null;
    this.#opener = null;
  }

  async #open(item, button) {
    if (this.#opener === button) { this.close(true); return; }
    this.close();
    const mine = ++this.#sequence;
    this.#opener = button;
    button.setAttribute("aria-expanded", "true");
    const popup = document.createElement("div");
    popup.className = "column-filter-popup";
    popup.setAttribute("role", "dialog");
    popup.setAttribute("aria-label", `Filter ${item.title}`);
    popup.textContent = "Loading values...";
    document.body.appendChild(popup);
    this.#popup = popup;
    this.#reposition = () => {
      const rect = button.getBoundingClientRect(), size = popup.getBoundingClientRect();
      popup.style.left = `${Math.max(4, Math.min(rect.left, window.innerWidth - size.width - 4))}px`;
      popup.style.top = `${Math.max(4, Math.min(rect.bottom, window.innerHeight - size.height - 4))}px`;
    };
    this.#reposition();
    window.addEventListener("resize", this.#reposition);
    this.#dismiss = event => {
      if (event.key === "Escape") this.close(true);
      else if (event.type === "pointerdown" && !popup.contains(event.target) && event.target !== button) {
        this.close();
      }
    };
    document.addEventListener("pointerdown", this.#dismiss);
    document.addEventListener("keydown", this.#dismiss);
    try {
      const current = this.#selected[item.field];
      const previous = Array.isArray(current) ? current : current?.exclude ?? [];
      const values = [...new Set([...(await this.#values(item.field, this.#selected)),
        ...previous])].sort((a, b) => a.localeCompare(b));
      if (mine !== this.#sequence) return;
      const selected = new Set(!current ? values : Array.isArray(current) ? current :
        values.filter(value => !current.exclude.includes(value)));
      popup.replaceChildren();
      const search = document.createElement("input");
      search.type = "search";
      search.placeholder = "Search values";
      search.setAttribute("aria-label", `Search ${item.title} values`);
      const list = document.createElement("div");
      list.className = "column-filter-values";
      const more = document.createElement("button");
      more.type = "button";
      more.textContent = "Show more";
      let shown = 100;
      const render = () => {
        const matching = values.filter(value => value.toLowerCase().includes(search.value.toLowerCase()));
        list.replaceChildren(...matching.slice(0, shown).map(value => {
          const label = document.createElement("label"), checkbox = document.createElement("input");
          checkbox.type = "checkbox";
          checkbox.checked = selected.has(value);
          checkbox.onchange = () => checkbox.checked ? selected.add(value) : selected.delete(value);
          label.append(checkbox, document.createTextNode(value || "(Blank)"));
          return label;
        }));
        more.hidden = shown >= matching.length;
        this.#reposition();
      };
      search.oninput = () => { shown = 100; render(); };
      more.onclick = () => { shown += 100; render(); };
      const all = document.createElement("button"), none = document.createElement("button");
      const apply = document.createElement("button"), clear = document.createElement("button");
      for (const control of [all, none, apply, clear]) control.type = "button";
      all.textContent = "Select all";
      none.textContent = "Select none";
      apply.textContent = "Apply";
      clear.textContent = "Clear filter";
      all.onclick = () => { values.forEach(value => selected.add(value)); render(); };
      none.onclick = () => { selected.clear(); render(); };
      apply.onclick = () => {
        if (selected.size === values.length) delete this.#selected[item.field];
        else if (selected.size > values.length / 2) {
          this.#selected[item.field] = { exclude: values.filter(value => !selected.has(value)) };
        } else this.#selected[item.field] = [...selected];
        button.classList.toggle("active", Object.hasOwn(this.#selected, item.field));
        this.close(true);
        this.#onChange();
      };
      clear.onclick = () => {
        delete this.#selected[item.field];
        button.classList.remove("active");
        this.close(true);
        this.#onChange();
      };
      popup.append(search, all, none, list, more, apply, clear);
      render();
      search.focus();
    } catch (error) {
      if (mine === this.#sequence) {
        popup.textContent = `Unable to load filter values: ${error.message}`;
        this.#reposition();
      }
    }
  }
}

export function createServerTable({ id, columns, fetchRows, onMessage, sort, order, empty, label,
  errorLabel = label, scopeKey = "job_id", noSelection = "No job selected.", preserveScroll = false }) {
  let table = null, scope = "", renderedScope = "", ticket = 0, pending = false;
  const filters = new HeaderFilters(id, columns,
    (field, selected) => scope ? fetchRows({ [scopeKey]: scope, distinct: field, selected: JSON.stringify(selected) })
      .then(result => result.values) : Promise.resolve([]),
    () => table.bootstrapTable("refresh", { silent: true, pageNumber: 1 }));
  function load(request) {
    const mine = ++ticket, selectedScope = scope, params = request.data;
    if (!selectedScope) {
      pending = false;
      request.success({ total: 0, rows: [] });
      renderedScope = "";
      onMessage(noSelection);
      return;
    }
    pending = true;
    const query = { [scopeKey]: selectedScope, offset: String(params.offset ?? 0), limit: String(params.limit ?? 100),
      sort: params.sort || sort, order: params.order || order, selected: JSON.stringify(filters.selections) };
    fetchRows(query).then(result => {
      if (mine !== ticket) return;
      pending = false;
      if (preserveScroll && renderedScope === selectedScope) {
        preserveTableScroll(table[0], () => request.success(result));
      } else {
        request.success(result);
      }
      renderedScope = selectedScope;
      onMessage(result.total ? `${result.total} matching ${label} records.` : empty);
    }).catch(error => {
      if (mine !== ticket) return;
      pending = false;
      request.error(error);
      onMessage(`Unable to load ${errorLabel}: ${error.message}. Restart the viewer after active jobs finish if needed.`);
    });
  }
  return selectedScope => {
    const changed = selectedScope !== scope;
    if (changed) filters.close();
    scope = selectedScope;
    if (!table) {
      table = window.jQuery(`#${id}`);
      table.bootstrapTable({
        ...PAGINATION_OPTIONS, columns, escape: true, sidePagination: "server",
        sortName: sort, sortOrder: order, ajax: load,
        onPostHeader: () => filters.attach(),
      });
      enableTableScrolling(table[0]);
    } else if (changed || !pending) {
      table.bootstrapTable("refresh", { silent: true, ...(changed ? { pageNumber: 1 } : {}) });
    }
  };
}

export class DataTable {
  #id;
  #columns;
  #rowStyle;
  #options;
  #table = null;
  #rows = [];
  #previousRows;
  #focusKey = null;
  #filters;

  constructor({ id, columns, rowStyle, options = {} }) {
    this.#id = id;
    this.#columns = columns;
    this.#rowStyle = rowStyle;
    this.#options = options;
    this.#filters = new HeaderFilters(id, columns,
      field => this.#matchingRows(field).map(row => displayValue(this.#column(field), row)),
      () => this.#reload());
  }

  #column(field) { return this.#columns.find(item => item.field === field); }

  #matchingRows(omit = "") {
    return this.#rows.filter(row => Object.entries(this.#filters.selections).every(([field, values]) =>
      field === omit || (Array.isArray(values) ? values.includes(displayValue(this.#column(field), row)) :
        !values.exclude.includes(displayValue(this.#column(field), row)))));
  }

  update(rows) {
    if (!window.jQuery?.fn.bootstrapTable) throw new Error(DEPENDENCY_MESSAGE);
    const nextRows = JSON.stringify(rows);
    if (nextRows === this.#previousRows) return;
    this.#rows = rows;
    if (this.#table) this.#reload();
    else this.#create();
    this.#previousRows = nextRows;
  }

  #create() {
    this.#table = window.jQuery(`#${this.#id}`);
    this.#table.bootstrapTable({
      ...PAGINATION_OPTIONS, ...this.#options, columns: this.#columns, data: this.#matchingRows(), escape: true,
      ...(this.#rowStyle ? { rowStyle: this.#rowStyle } : {}),
      onPostHeader: () => this.#filters.attach(),
      onPreBody: () => this.#rememberFocus(),
      onPostBody: () => this.#restoreFocus(),
    });
    enableTableScrolling(this.#table[0]);
  }

  #reload() { this.#table.bootstrapTable("load", this.#matchingRows()); }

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
