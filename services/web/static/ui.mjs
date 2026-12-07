import { formatDecimal } from "./serialization.mjs";
import { friendlyError } from "./api.mjs";

export const $ = selector => document.querySelector(selector);
export const $$ = selector => [...document.querySelectorAll(selector)];
export const speciesNames = { cattle: "أبقار", sheep: "أغنام", goat: "ماعز" };
export const sexNames = { female: "أنثى", male: "ذكر", unknown: "غير معروف" };
export const roleNames = { owner: "مالك المزرعة", manager: "مدير", operator: "مشغّل", viewer: "عرض فقط",veterinarian:'طبيب بيطري',nutritionist:'مختص تغذية',storekeeper:'أمين مخزن',accountant:'محاسب',collaborator:'شريك بموارد محددة' };

export function element(tag, className = "", text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = String(text);
  return node;
}

export function button(text, onClick, className = "secondary", disabled = false) {
  const node = element("button", `button ${className}`, text);
  node.type = "button";
  node.disabled = disabled;
  node.addEventListener("click", onClick);
  return node;
}

export function amount(value, unit) {
  const node = element("span", "amount");
  node.append(element("bdi", "number", formatDecimal(value)), element("span", "unit", unit));
  return node;
}

export function timezoneName() {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || "المنطقة الزمنية للجهاز";
}

export function moment(value) {
  const node = element("time", "time-value");
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) { node.textContent = "وقت غير متاح"; return node; }
  node.dateTime = value;
  node.title = value;
  node.textContent = new Intl.DateTimeFormat("ar", {
    year: "numeric", month: "short", day: "numeric", hour: "2-digit", minute: "2-digit",
    second: "2-digit", hourCycle: "h23", timeZoneName: "longOffset",
  }).format(date);
  return node;
}

export function birthText(birth) {
  if (birth?.mode === "known") return `ميلاد معروف: ${birth.date}`;
  if (birth?.mode === "estimated") return `من ${birth.minimum_days} إلى ${birth.maximum_days} يومًا بتاريخ ${birth.as_of}`;
  return "العمر غير معروف";
}

export function fact(label, value) {
  const node = element("dl");
  const data = element("dd");
  data.append(value instanceof Node ? value : document.createTextNode(String(value)));
  node.append(element("dt", "", label), data);
  return node;
}

export function table(headers, rows, label) {
  const wrap = element("div", "table-scroll");
  wrap.tabIndex = 0;
  wrap.setAttribute("role", "region");
  wrap.setAttribute("aria-label", label);
  const grid = element("table");
  grid.append(element("caption", "sr-only", label));
  const head = element("thead");
  const headerRow = element("tr");
  for (const title of headers) {
    const cell = element("th", "", title);
    cell.scope = "col";
    headerRow.append(cell);
  }
  head.append(headerRow);
  const body = element("tbody");
  for (const row of rows) {
    const line = element("tr");
    for (const value of row) {
      const cell = element("td");
      cell.append(value instanceof Node ? value : document.createTextNode(String(value ?? "—")));
      line.append(cell);
    }
    body.append(line);
  }
  grid.append(head, body);
  wrap.append(grid);
  return wrap;
}

export function empty(title, copy, action) {
  const node = element("div", "empty-state");
  node.append(element("h3", "", title), element("p", "", copy));
  if (action) node.append(action);
  return node;
}

export function resourceState(target, resource, { emptyTitle, emptyCopy, retry, hasItems } = {}) {
  target.replaceChildren();
  target.setAttribute("aria-busy", String(resource.status === "loading"));
  if (resource.status === "loading") {
    const node = element("div", "loading-state");
    node.append(element("span", "", "جارٍ تحميل السجلات…"));
    for (let index = 0; index < 3; index += 1) {
      const skeleton = element("div", "skeleton");
      skeleton.setAttribute("aria-hidden", "true");
      node.append(skeleton);
    }
    target.append(node);
    return false;
  }
  if (resource.status === "error") {
    const node = element("div", "resource-error");
    node.append(element("p", "", friendlyError(resource.error)));
    if (retry) node.append(button("إعادة التحميل", retry));
    target.append(node);
    return false;
  }
  if (!(hasItems ?? resource.items.length > 0)) {
    target.append(empty(emptyTitle, emptyCopy));
    return false;
  }
  return true;
}

export function selectOptions(select, items, placeholder, label) {
  const previous = select.value;
  const first = element("option", "", placeholder);
  first.value = "";
  select.replaceChildren(first);
  for (const item of items) {
    const option = element("option", "", label(item));
    option.value = item.id;
    select.append(option);
  }
  if (items.some(item => item.id === previous)) select.value = previous;
}
