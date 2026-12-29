export const $ = id => document.getElementById(id);

// Escape text pulled from server data before it is interpolated into an HTML template literal
// (innerHTML), so a symbol/expiry value can never be rendered as live markup.
const _escaper = document.createElement("div");
export function escapeHtml(text) {
  _escaper.textContent = text;
  return _escaper.innerHTML;
}

export async function api(path, params = {}) {
  const response = await fetch(`/api/${path}?${new URLSearchParams(params)}`);
  const body = await response.json();
  if (!response.ok) throw new Error(body.error);
  return body;
}
export async function post(path, body = {}) {
  const response = await fetch(`/api/${path}`, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  const result = await response.json();
  if (!response.ok) throw new Error(result.error);
  return result;
}

export function table(headers, rows) {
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

export function fill(select, values, keep) {
  select.replaceChildren(...values.map(value => new Option(value, value)));
  select.value = values.includes(keep) ? keep : values[values.length - 1] ?? "";
}
export function fillExpiries(select, values, keep) {
  fill(select, values, keep);
  const now = new Date();
  const today = `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
  for (const option of select.options) {
    if (option.value >= today) {
      option.classList.add("non-expired");
      option.setAttribute("aria-label", `${option.value}, not expired`);
    }
  }
}
export function fillSymbols(select, values) {
  fill(select, values, values.includes(select.value) ? select.value : values[0]);
}
