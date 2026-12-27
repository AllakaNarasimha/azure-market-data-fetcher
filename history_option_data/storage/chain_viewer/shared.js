export const $ = id => document.getElementById(id);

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
export function fillSymbols(select, values) {
  fill(select, values, values.includes(select.value) ? select.value : values[0]);
}
