export const $ = (id) => document.getElementById(id);
export function el(tag, props = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(props)) {
    if (value === undefined || value === null || value === false) continue;
    if (key === "class") node.className = value;
    else if (key === "text") node.textContent = value;
    else if (key === "on")
      Object.entries(value).forEach(([name, fn]) =>
        node.addEventListener(name, fn),
      );
    else if (
      key === "checked" ||
      key === "disabled" ||
      key === "value" ||
      key === "selected"
    )
      node[key] = value;
    else node.setAttribute(key, value === true ? "" : String(value));
  }
  for (const child of children.flat(Infinity))
    if (child != null)
      node.append(
        child instanceof Node ? child : document.createTextNode(String(child)),
      );
  return node;
}
export const button = (label, fn, type = "secondary") =>
  el(
    "button",
    { class: "button " + type, type: "button", on: { click: fn } },
    label,
  );
export const pill = (label, cls = "") =>
  el("span", { class: "pill " + cls }, label);
export const notice = (text, cls = "") =>
  el("div", { class: "notice " + cls }, text);
export const blank = (title, text) =>
  el("div", { class: "empty" }, el("strong", {}, title), text);
export const card = (title, ...children) =>
  el("section", { class: "card stack" }, el("h2", {}, title), children);
export const grid = (items, count = "") =>
  el("div", { class: "grid " + count }, items);
export const metric = (label, value, desc) =>
  el(
    "div",
    { class: "metric" },
    el("span", { class: "label" }, label),
    el("strong", {}, value),
    el("small", {}, desc),
  );
export const head = (title, subtitle, actions) =>
  el(
    "div",
    { class: "page-head" },
    el("div", {}, el("h1", {}, title), el("p", {}, subtitle)),
    actions,
  );
export const pre = (data) =>
  el(
    "pre",
    { class: "code-view" },
    typeof data === "string" ? data : JSON.stringify(data, null, 2),
  );
export function details(label, data) {
  return el("details", {}, el("summary", {}, label), pre(data));
}
export function table(rows) {
  if (!Array.isArray(rows) || !rows.length)
    return blank("No records", "No rows returned for this selection.");
  const columns = [...new Set(rows.flatMap((row) => Object.keys(row)))].slice(
    0,
    32,
  );
  return el(
    "div",
    { class: "table-wrap" },
    el(
      "table",
      {},
      el(
        "thead",
        {},
        el(
          "tr",
          {},
          columns.map((c) => el("th", { scope: "col" }, c)),
        ),
      ),
      el(
        "tbody",
        {},
        rows.slice(0, 200).map((row) =>
          el(
            "tr",
            {},
            columns.map((c) => el("td", {}, display(row[c]))),
          ),
        ),
      ),
    ),
  );
}
export function display(value) {
  return value == null
    ? "—"
    : typeof value === "object"
      ? JSON.stringify(value)
      : String(value);
}
let seq = 0;
export function field(label, control, help) {
  if (!control.id) control.id = "field-" + ++seq;
  return el(
    "div",
    { class: "field" },
    el("label", { for: control.id }, label),
    control,
    help && el("small", {}, help),
  );
}
export const input = (value = "", props = {}) =>
  el("input", { value, ...props });
export const area = (value = "", props = {}) =>
  el("textarea", { ...props }, value);
export function select(values, initial, props = {}) {
  const box = el("select", props);
  for (const item of values) {
    const [value, label] = Array.isArray(item) ? item : [item, item];
    box.append(el("option", { value: String(value) }, label));
  }
  if (initial !== undefined && initial !== null) box.value = String(initial);
  return box;
}
export function check(label, checked = false) {
  const control = el("input", { type: "checkbox", checked });
  return { control, node: el("label", { class: "check" }, control, label) };
}
export function form(...children) {
  return el("div", { class: "form" }, children);
}
export async function action(btn, target, fn, success = "Completed") {
  if (btn.disabled) return;
  btn.disabled = true;
  target.replaceChildren(
    el(
      "p",
      { class: "progress", role: "status" },
      el("span", { class: "spinner", "aria-hidden": "true" }),
      " Working…",
    ),
  );
  try {
    const result = await fn();
    if (result instanceof Node) target.replaceChildren(result);
    else if (result !== undefined) target.replaceChildren(pre(result));
    else target.replaceChildren(notice(success, "good"));
  } catch (error) {
    target.replaceChildren(notice(error.message, "bad"));
  } finally {
    btn.disabled = false;
  }
}
export function bars(points, label = "period", key = "value") {
  if (!points?.length)
    return blank("No chart data", "No observed periods were returned.");
  const max = Math.max(1, ...points.map((x) => Math.abs(Number(x[key])) || 0));
  return el(
    "div",
    { class: "chart", role: "group", "aria-label": "Data chart" },
    points.slice(0, 60).map((x) => {
      const progress = el("progress", {
        class: "track",
        max,
        value: Math.abs(Number(x[key])) || 0,
        "aria-label": String(x[label]),
      });
      return el(
        "div",
        { class: "chart-row" },
        el("span", {}, display(x[label])),
        progress,
        el(
          "strong",
          {},
          typeof x[key] === "number"
            ? x[key].toLocaleString()
            : display(x[key]),
        ),
      );
    }),
  );
}
export const json = (text) => {
  try {
    return JSON.parse(text);
  } catch {
    throw new Error("Invalid JSON. Check the structured plan.");
  }
};
export const lines = (text) =>
  text
    .split("\n")
    .map((x) => x.trim())
    .filter(Boolean);
