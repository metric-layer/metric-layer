// The change in a table (contract Part 11, D12): a column with `compare` shows its
// value and, under it, the change against the comparison range, in every row and in
// the Total row. The server sends the column as kind "change" with {compare: {how,
// label, range, changeKind}}, and each row's (and the total's) "<key>@previous" and
// "<key>@change" (comparisons.py, D12.4). The total's change comes from the engine.
//
// The change reads "↗ 4.1%", or for a percent metric "+0.4 pts" (2.4.3), in neutral
// ink: never green or red. It is "–" when there is nothing to compare with (the
// earlier value is 0 or missing). Screen readers hear "Up 4.1% vs previous 90 days";
// the earlier value is in the change's title. Everything is text: a value from the
// data never becomes markup.

import { el } from "../dom.js";
import { changeText, fmt } from "../format.js";
import { registerCell } from "../registry.js";

// The stat's arrows (blocks/stat.js), drawn in the text's colour.
const PATHS = { up: "M4 11.5 L11.5 4 M6 4 H11.5 V9.5", down: "M4 4.5 L11.5 12 M6 12 H11.5 V6.5", flat: "M3 8 H13 M9.5 4.5 L13 8 L9.5 11.5" };

function arrow(way) {
  return el("svg:svg", { width: 11, height: 11, viewBox: "0 0 16 16", "aria-hidden": "true" },
    el("svg:path", { d: PATHS[way], fill: "none", stroke: "currentColor", "stroke-width": 1.6, "stroke-linecap": "round", "stroke-linejoin": "round" }));
}

// render(value, {column, row, block, page, total}): the value, and the change under it.
export function changeCell(value, { column, row, block, page }) {
  const metrics = (page && page.info && page.info.metrics) || {};
  const info = { ...(metrics[column.metric] || {}), ...(column.format ? { format: column.format } : {}) };
  const decimals = block && block.chart && typeof block.chart.decimals === "number" ? block.chart.decimals : null;
  const node = el("span", { class: "change-cell" }, el("span", { class: "change-value" }, fmt(value, info, { decimals })));
  Object.assign(node.style, { display: "inline-flex", flexDirection: "column", alignItems: "flex-end", gap: "2px" });
  const compare = column.compare && typeof column.compare === "object" ? column.compare : null;
  if (!compare || !row || typeof row !== "object") return node;
  const label = typeof compare.label === "string" ? compare.label : "";
  const kind = compare.changeKind || (info.format === "percent" ? "points" : "ratio");
  const previous = row[`${column.key}@previous`];
  const shown = changeText({ change: row[`${column.key}@change`], changeKind: kind });
  const line = shown
    ? el("span", { class: "change" }, arrow(shown.way), el("span", { class: "figure", "aria-hidden": "true" }, shown.text),
      el("span", { class: "sr" }, `${shown.word}${shown.zero ? "" : ` ${shown.text.replace(/^[+-]/, "")}`} ${label}`))
    : el("span", { class: "change" }, el("span", { "aria-hidden": "true" }, "\u2013"), el("span", { class: "sr" }, `No earlier value ${label}`));
  line.title = previous == null ? `${label}: no earlier value` : `${label}: ${fmt(previous, info, { decimals })}`;
  Object.assign(line.style, { fontSize: "12px", gap: "3px" });
  node.append(line);
  return node;
}

registerCell("change", changeCell);
