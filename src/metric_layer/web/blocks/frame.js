// What every block's card shares: its title and subtitle, chips, the notes the
// server sends, the quiet status line in its footer, the empty state, the
// loading shimmer and the error card (contracts.md 2.4.5, 2.5.7).

import { el } from "../dom.js";
import { plural } from "../format.js";

const ICONS = {
  info: "M8 7.2 V11.2 M8 5 V5.1 M8 1.8 A6.2 6.2 0 1 0 8 14.2 A6.2 6.2 0 1 0 8 1.8",
  warning: "M8 2.2 L14.2 13.2 H1.8 Z M8 6.6 V9.6 M8 11.4 V11.5",
};

export function icon(name, size = 14) {
  return el("svg:svg", { width: size, height: size, viewBox: "0 0 16 16", "aria-hidden": "true" },
    el("svg:path", { d: ICONS[name], fill: "none", stroke: "currentColor", "stroke-width": 1.4, "stroke-linecap": "round", "stroke-linejoin": "round" }));
}

const joined = (names) => (names.length <= 2 ? names.join(" and ") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`);

// A block's title: the file's, or its metrics' labels, with "by Brand" when it is split.
export function titleOf(block, page) {
  if (block.title) return block.title;
  const names = joined((block.metrics || []).map((metric) => page.metricLabel(metric)));
  const by = [].concat(block.byLabel || []).filter(Boolean);
  return by.length ? `${names} by ${joined(by)}` : names;
}

// The top of a card: {node, chips}. Chips are small facts about the block
// ("Pinned: this month", "Held-out error 6.9% a day").
export function head(block, page) {
  const chips = el("div", { class: "chips" });
  const titles = el("div", { class: "card-titles" },
    el("h2", {}, titleOf(block, page)),
    block.subtitle ? el("div", { class: "subtitle" }, block.subtitle) : null,
    chips);
  return { node: el("div", { class: "card-head" }, titles), chips };
}

export const chip = (text) => el("span", { class: "chip" }, text);

// "5 rows · 41 ms", plus "Showing the first 1,000 rows" when the block was cut.
// Hovering lists each query with its purpose and milliseconds.
export function status(data) {
  const count = typeof data.rowCount === "number" ? data.rowCount : typeof data.rows === "number" ? data.rows : Array.isArray(data.rows) ? data.rows.length : null;
  const parts = [];
  if (count !== null) parts.push(plural(count, "row"));
  if (typeof data.ms === "number") parts.push(`${Math.round(data.ms)} ms`);
  const node = el("span", { class: "status" }, parts.join(" · "));
  const queries = Array.isArray(data.queries) ? data.queries : [];
  if (queries.length) node.title = [...queries.map((q) => `${q.purpose}: ${Math.round(q.ms)} ms`), `Whole block: ${Math.round(data.ms ?? 0)} ms`].join("\n");
  if (data.truncated && count !== null) node.append(" · ", el("strong", {}, `Showing the first ${plural(count, "row")}`));
  return node;
}

// The notes the server sends with a block ("Showing the 3 brand values with the largest totals.").
export function notes(list) {
  const found = (list || []).filter(Boolean);
  if (!found.length) return null;
  return el("div", { class: "block-notes" }, found.map((note) => el("div", { class: "block-note" }, icon("info", 12), el("span", {}, note))));
}

// The footer of a card: the status line, and on the right what the drawing means
// ("Open marker: week of 14 Dec, to date (5 of 7 days)").
export function foot(data, aside = null) {
  return el("div", { class: "card-foot" }, status(data), aside ? el("span", {}, aside) : null);
}

export const emptyState = (text = "No data in this range.") => el("div", { class: "empty" }, text);

export const skeleton = () => el("div", { class: "skeleton", role: "status", "aria-label": "Loading" });

// A block that couldn't load: where (the file and line, when the server names
// them), the message, and the request's id for the logs.
export function errorCard(error) {
  let message = String(error.message || "This block couldn't load.");
  let where = null;
  if (error.file) {
    where = error.line ? `${error.file}, line ${error.line}` : error.file;
    const lines = message.split("\n");
    if (lines.length > 1 && lines[0].startsWith(error.file)) message = lines.slice(1).join("\n");
  }
  return el("div", { class: "error", role: "alert" }, icon("warning", 16),
    el("div", { class: "error-text" },
      where ? el("div", { class: "error-where" }, where) : null,
      el("div", { class: "error-message" }, message),
      error.requestId ? el("div", { class: "error-id" }, `request ${error.requestId}`) : null));
}
