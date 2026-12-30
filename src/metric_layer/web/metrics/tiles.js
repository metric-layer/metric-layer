// Tiles: a row of counts that filter (contract Part 12, NEW-14.1; boards P12-Featured and
// P12-Models). The Models page uses them for table types (`All 11 · FACT 4 · DIM 3 · Other 4`).
// Each tile is a button with aria-pressed, 56 px tall; a click filters, a second click (or
// All) clears. The metric picker shows the kinds the same way, as chips (kindItems).
//
// The second half of this file is what every catalog module shares: the catalog's
// stylesheet, a link that stays in the page, the pager, and a few words.

import { el } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";

// 4,800: a count as the page writes it.
export const num = (n) => Number(n || 0).toLocaleString("en-US");
export const capital = (text) => String(text || "").charAt(0).toUpperCase() + String(text || "").slice(1);

// tiles({label, items: [{value, label, count}], value, onChange}) -> the row
//   value      the pressed tile's value, or null for All
//   onChange(value | null)
// All's count is the sum of the others, so the counts must not follow the tiles' own filter.
// A tile with nothing in it can't be pressed (unless it is the one pressed now).
export function tiles({ label, items, value = null, onChange }) {
  const tile = (key, text, count) => {
    const on = key === value;
    const node = el("button", { type: "button", class: "tile", "aria-pressed": String(on) },
      el("span", { class: "tile-label" }, text), el("span", { class: "tile-count" }, num(count)));
    node.dataset.value = key ?? "";
    if (!count && !on && key !== null) node.disabled = true;
    node.addEventListener("click", () => onChange(on || key === null ? null : key));
    return node;
  };
  const total = items.reduce((sum, each) => sum + each.count, 0);
  return el("div", { class: "tiles", role: "group", "aria-label": label },
    tile(null, "All", total), items.map((each) => tile(each.value, each.label, each.count)));
}

// ---- kinds ----

export const KINDS = ["simple", "ratio", "derived", "cumulative", "conversion"]; // MetricFlow's types, in the order they are shown

const seenKinds = new Map(); // apiBase -> the kinds this project has shown so far

// The kinds to offer for an answer of GET /metrics, with their counts. `counts` is
// facets.kinds: it follows the search, the Featured switch and the other filters, never the
// kind filter itself. A kind the project has (`project`, the answer's projectKinds) stays on
// the row while a search empties it, so the row doesn't jump as you type; without it, the
// kinds shown so far stand in.
export function kindItems(counts, { key = "", pressed = null, project = null } = {}) {
  const found = new Map((Array.isArray(counts) ? counts : []).map(([kind, n]) => [String(kind), Number(n) || 0]));
  const known = seenKinds.get(key) || new Set();
  for (const kind of Array.isArray(project) ? project : []) known.add(String(kind));
  for (const kind of found.keys()) known.add(kind);
  if (pressed) known.add(pressed);
  seenKinds.set(key, known);
  const order = [...KINDS.filter((kind) => known.has(kind)), ...[...known].filter((kind) => !KINDS.includes(kind)).sort()];
  return order.map((kind) => ({ value: kind, label: capital(kind), count: found.get(kind) || 0 }));
}

// ---- shared by the catalog's modules ----

const sheets = new WeakMap(); // the page's root -> a promise for the stylesheet

// Links catalog.css into the root `node` lives in (the page's shadow root), once, after ml.css.
// Resolves when it has loaded, so a page can wait and never draw unstyled.
export function catalogStyles(node) {
  const root = node.getRootNode();
  const holder = root instanceof Document ? root.head : root;
  const linked = holder.querySelector("link[data-ml-catalog]");
  if (linked && sheets.has(linked)) return sheets.get(linked);
  const sheet = el("link", { rel: "stylesheet", href: new URL("./catalog.css", import.meta.url).href, "data-ml-catalog": "" });
  const ready = new Promise((resolve) => {
    sheet.addEventListener("load", resolve);
    sheet.addEventListener("error", resolve);
  });
  sheets.set(sheet, ready);
  const first = holder.querySelector('link[rel="stylesheet"]');
  if (first) first.after(sheet);
  else holder.prepend(sheet);
  return ready;
}

// A link to another of the page's paths: a plain click stays in the page (view.go).
export function pageLink(view, to, content, attrs = {}) {
  return el("a", {
    href: to, ...attrs,
    onclick: (event) => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      view.go(to);
    },
  }, content);
}

export const metricPath = (view, name) => `${view.settings.basePath}/metrics/${encodeURIComponent(name)}`;
export const modelPath = (view, name) => `${view.settings.basePath}/models/${encodeURIComponent(name)}`;

// What another module draws; one that fails is left out, and says so in the console.
export function drawn(render, ...args) {
  try {
    return render(...args) || null;
  } catch (error) {
    console.error(error);
    return null;
  }
}

export const PAGE_SIZE = 50;

// "51 – 100 of 458 · 50 a page", with Previous and Next. Nothing when it all fits on one page.
export function pager({ page, total, shown, unit = "metric", onPage }) {
  if (total <= PAGE_SIZE && page === 1) return null;
  const first = (page - 1) * PAGE_SIZE + 1;
  const last = first + shown - 1;
  const previous = el("button", { type: "button", class: "plain" }, "Previous");
  const next = el("button", { type: "button", class: "plain" }, "Next");
  previous.disabled = page <= 1;
  next.disabled = last >= total;
  previous.addEventListener("click", () => onPage(page - 1));
  next.addEventListener("click", () => onPage(page + 1));
  const range = shown ? `${num(first)} – ${num(last)} of ${plural(total, unit)}` : plural(total, unit);
  return el("nav", { class: "pager", "aria-label": "Pages" },
    el("span", {}, `${range} · ${PAGE_SIZE} a page`), el("div", { class: "pager-buttons" }, previous, next));
}

// The page asked for in the link: 1 when it isn't a page number.
export function pageOf(query) {
  const page = Number(query.get("page"));
  return Number.isInteger(page) && page > 1 ? page : 1;
}

const FORMAT_GLYPHS = { count: ["#", "A count"], currency: ["$", "Money"], percent: ["%", "A percentage"], number: ["1.2", "A number"] };

// "#", "$", "%": what a metric's number is, as the lists and the picker mark it.
// What everything predicted wears beside its name: a small word in orange, never a frame.
export const predictedLabel = (title = null) => el("span", { class: "forecast-tag", ...(title ? { title } : {}) }, icon("trend", 13), "Predicted");

export function formatGlyph(format) {
  const [glyph, says] = FORMAT_GLYPHS[String(format || "count")] || [];
  return glyph ? el("span", { class: "format-glyph", "aria-hidden": "true", title: says }, glyph) : null;
}
