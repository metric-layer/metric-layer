// A table (contracts.md 2.4.5): one or several dimensions, then the file's
// columns in order: metrics, sparklines, and a predicted metric's days ahead,
// tinted and marked with the dashed key. The Total row comes from the engine
// (so ratio metrics are right), never from adding the rows here.
//
// Clicking a header sorts the rows on the page; the click isn't kept in the URL.

import { el } from "../dom.js";
import { BLANK, fmt, rangeLabel } from "../format.js";
import { sparkline } from "../sparkline.js";
import { key } from "../tooltip.js";
import { emptyState } from "./frame.js";

export function table(card, block, data, page) {
  const columns = data.columns || [];
  const today = page.info.today;
  if (!(data.rows || []).length) {
    card.append(emptyState());
    return;
  }
  const decimals = block.chart && typeof block.chart.decimals === "number" ? block.chart.decimals : null;
  const infoOf = (column) => ({ ...(page.info.metrics[column.metric] || {}), ...(column.format ? { format: column.format } : {}) });
  const firstDimension = columns.findIndex((c) => c.kind === "dimension");
  let order = data.sort && data.sort.key ? { key: data.sort.key, descending: Boolean(data.sort.descending) } : null;
  let rows = [...data.rows];

  const body = el("tbody", {});
  const headers = new Map();

  function cell(column, row, index) {
    const value = row[column.key];
    if (column.kind === "dimension") {
      const text = value == null || value === "" ? BLANK : String(value);
      return index === firstDimension ? el("th", { scope: "row", class: "text" }, text) : el("td", { class: "text" }, text);
    }
    if (column.kind === "sparkline") {
      const points = Array.isArray(value) ? value : [];
      const last = points.length ? points[points.length - 1][1] : null;
      const label = `${column.label}: ${points.length} ${column.grain || "period"}s, latest ${fmt(last, infoOf(column))}`;
      return el("td", { class: "spark-cell" }, sparkline(points, column.partial || {}, { width: 96, height: 28, label }));
    }
    return el("td", { class: column.predicted ? "predicted" : "" }, fmt(value, infoOf(column), { decimals }));
  }

  function draw() {
    body.replaceChildren(...rows.map((row) => el("tr", {}, columns.map((column, index) => cell(column, row, index)))));
    for (const [name, th] of headers) {
      if (order && order.key === name) th.setAttribute("aria-sort", order.descending ? "descending" : "ascending");
      else th.removeAttribute("aria-sort");
      th.querySelector(".sort-mark").textContent = order && order.key === name ? (order.descending ? "↓" : "↑") : "";
    }
  }

  function sortBy(column) {
    const descending = order && order.key === column.key ? !order.descending : column.kind !== "dimension";
    order = { key: column.key, descending };
    const sign = descending ? -1 : 1;
    rows = [...data.rows].sort((a, b) => {
      const x = a[column.key], y = b[column.key];
      if (x == null || y == null) return (x == null) - (y == null); // blanks last, either way
      return sign * (column.kind === "dimension" ? String(x).localeCompare(String(y)) : x - y);
    });
    draw();
  }

  const head = el("tr", {}, columns.map((column) => {
    const text = column.kind !== "dimension";
    if (column.kind === "sparkline") return el("th", { scope: "col", class: "text" }, el("span", { class: "sr" }, "Trend: "), column.label);
    const title = column.predicted && column.range ? `${column.label}: ${rangeLabel(column.range.start, column.range.end, today)}` : `Sort by ${column.label}`;
    const th = el("th", { scope: "col", class: text ? "" : "text" },
      el("button", { type: "button", title, onclick: () => sortBy(column) },
        column.predicted ? key(null, "dash") : null, column.label, el("span", { class: "sort-mark", "aria-hidden": "true" })));
    headers.set(column.key, th);
    return th;
  }));

  const totals = data.totals && typeof data.totals === "object" ? el("tfoot", {}, el("tr", {}, columns.map((column, index) => {
    if (column.kind === "dimension") return index === firstDimension ? el("th", { scope: "row", class: "text" }, "Total") : el("td", {});
    if (column.kind !== "metric") return el("td", {});
    return el("td", { class: column.predicted ? "predicted" : "" }, fmt(data.totals[column.key], infoOf(column), { decimals }));
  }))) : null;

  draw();
  card.append(el("div", { class: "table-wrap" }, el("table", {}, el("thead", {}, head), body, totals)));
}
