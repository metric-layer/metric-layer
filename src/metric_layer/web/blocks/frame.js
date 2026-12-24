// What every block's card shares: its title and subtitle, chips, the notes the
// server sends, the quiet status line in its footer, the empty state, the
// loading shimmer and the error card (contracts.md 2.4.5, 2.5.7).

import { el } from "../dom.js";
import { plural, share } from "../format.js";
import { icon } from "../icons.js";
import { logsButton } from "../logs.js";
import { attachTip, tipNode } from "../tooltip.js";

export { icon };

const joined = (names) => (names.length <= 2 ? names.join(" and ") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`);

// A block's title: the file's, or its metrics' labels, with "by Brand" when it is split.
export function titleOf(block, page) {
  if (block.title) return block.title;
  const names = joined((block.metrics || []).map((metric) => page.metricLabel(metric)));
  const by = [].concat(block.byLabel || []).filter(Boolean);
  return by.length ? `${names} by ${joined(by)}` : names;
}

// The top of a card: {node, chips}. Chips are small facts about the block
// ("Pinned: this month", "Off by 6.9% a day when tested").
export function head(block, page) {
  const chips = el("div", { class: "chips" });
  const titles = el("div", { class: "card-titles" },
    el("h2", {}, titleOf(block, page)),
    block.subtitle ? el("div", { class: "subtitle" }, block.subtitle) : null,
    chips);
  return { node: el("div", { class: "card-head" }, titles), chips };
}

export const chip = (text, title = null) => el("span", { class: "chip", ...(title ? { title } : {}) }, text);

// How far off a forecast was on recent days it was tried on without having seen them.
export const testedText = (error) => `Off by ${share(error)} a day when tested`;

// "5 rows · 41 ms", plus "Showing the first 1,000 rows" when the block was cut.
// The line is a button: hovering, focusing or tapping it lists each query with
// its purpose and milliseconds, then the whole block. onDispose takes the
// function that puts the tooltip away when the card is drawn again.
export function status(data, onDispose = null) {
  const count = typeof data.rowCount === "number" ? data.rowCount : typeof data.rows === "number" ? data.rows : Array.isArray(data.rows) ? data.rows.length : null;
  const parts = [];
  if (count !== null) parts.push(plural(count, "row"));
  if (typeof data.ms === "number") parts.push(`${Math.round(data.ms)} ms`);
  const queries = Array.isArray(data.queries) ? data.queries : [];
  const text = parts.join(" · ");
  let line;
  if (queries.length) {
    line = el("button", { type: "button", class: "status-button", "aria-label": `${text}. Show the queries behind this block.` }, text);
    const hide = attachTip(line, () => {
      const tip = tipNode({
        title: "Queries",
        groups: [{ rows: queries.map((q) => ({ name: String(q.purpose), value: `${Math.round(q.ms)} ms` })) }],
      });
      tip.classList.add("dark", "queries-tip");
      tip.append(el("div", { class: "tip-row tip-total" }, el("span", { class: "tip-name" }, "Whole block"), el("span", { class: "tip-value" }, `${Math.round(data.ms ?? 0)} ms`)));
      return tip;
    });
    if (onDispose) onDispose(hide);
  } else {
    line = el("span", {}, text);
  }
  const node = el("span", { class: "status" }, line);
  if (data.truncated && count !== null) node.append("\u00a0·\u00a0", el("strong", {}, `Showing the first ${plural(count, "row")}`));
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
// `more` are the footer's buttons (Show SQL).
export function foot(data, aside = null, { onDispose = null, more = [] } = {}) {
  return el("div", { class: "card-foot" }, status(data, onDispose), aside ? el("span", { class: "card-aside" }, aside) : null,
    more.length ? el("span", { class: "card-tools" }, more) : null);
}

export const emptyState = (text = "No data in this range.") => el("div", { class: "empty" }, text);

export const skeleton = () => el("div", { class: "skeleton", role: "status", "aria-label": "Loading" });

// A block that couldn't load: where (the file and line, when the server names
// them), the message, the request's id for the logs, and Download logs (or Copy
// error details where the server keeps its logs).
export function errorCard(error, view = null) {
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
      error.requestId || view ? el("div", { class: "error-more" },
        view ? logsButton(view, error) : null,
        error.requestId ? el("span", { class: "error-id" }, `request ${error.requestId}`) : null) : null));
}
