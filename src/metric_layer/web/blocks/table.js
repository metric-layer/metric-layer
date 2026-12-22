// A table (contracts.md 2.4.5): one or several dimensions, then the file's
// columns in order: metrics, sparklines, and a predicted metric's days ahead,
// tinted and marked with the dashed key. The Total row comes from the engine
// (so ratio metrics are right), never from adding the rows here.
//
// Clicking a header sorts the rows on the page; the click isn't kept in the URL.
// Clicking a row whose dimensions are filters of the page sets those filters to
// the row's values (contracts.md 2.4.4).
//
// A column whose kind isn't dimension, metric or sparkline is drawn by the
// module that registered it (registerCell: a change, a band, a target).

import { el } from "../dom.js";
import { BLANK, fmt, rangeLabel } from "../format.js";
import { cells } from "../registry.js";
import { sparkPoints, sparkline } from "../sparkline.js";
import { key } from "../tooltip.js";
import { emptyState } from "./frame.js";

// The rows as the card's table shows them now (after a click on a header), for Download CSV.
const SHOWN = new WeakMap(); // a block's answer -> its rows in the order on screen

export function table(card, block, data, page, slots = {}) {
  if (!slots.full) SHOWN.delete(data); // drawn again: the file's order again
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

  // The dimension columns that are filters of the page: {key: {set, picked}}.
  const picks = new Map();
  for (const column of columns) {
    const pick = column.kind === "dimension" && slots.filterBy ? slots.filterBy(column.key) : null;
    if (pick) picks.set(column.key, pick);
  }
  const body = el("tbody", {});
  const headers = new Map();

  function cell(column, row, index) {
    const value = row[column.key];
    if (column.kind === "dimension") {
      const text = value == null || value === "" ? BLANK : String(value);
      const pick = picks.get(column.key);
      const shown = pick
        ? el("button", { type: "button", class: "pick-button", "aria-label": `${text}: filter the page to it`, "aria-pressed": String(pick.picked(value)),
          onclick: (event) => {
            event.stopPropagation();
            pick.set(value);
          } }, text)
        : text;
      return index === firstDimension ? el("th", { scope: "row", class: "text" }, shown) : el("td", { class: "text" }, shown);
    }
    if (column.kind === "sparkline") {
      const points = sparkPoints(Array.isArray(value) ? value : [], column.partial || {});
      const last = points.length ? points[points.length - 1][1] : null;
      const label = `${column.label}: ${points.length} ${column.grain || "period"}s, latest ${fmt(last, infoOf(column))}`;
      return el("td", { class: "spark-cell" }, sparkline(points, column.partial || {}, { width: 96, height: 28, label }));
    }
    if (column.kind !== "metric") return el("td", { class: `cell-${column.kind}` }, registered(column, row, value, false));
    return el("td", { class: column.predicted ? "predicted" : "" }, fmt(value, infoOf(column), { decimals }));
  }

  // A cell another module draws. One that fails shows the plain value, and says so in the console.
  function registered(column, row, value, total) {
    const render = cells().get(column.kind);
    if (!render) return total || value == null ? null : String(value);
    try {
      return render(value, { column, row, block, data, page, total });
    } catch (error) {
      console.error(error);
      return value == null ? null : String(value);
    }
  }

  function draw() {
    body.replaceChildren(...rows.map((row) => {
      const tr = el("tr", {}, columns.map((column, index) => cell(column, row, index)));
      if (picks.size) {
        tr.classList.add("clickable");
        // The row's own click sets every filter the row has a value for, at once.
        tr.addEventListener("click", () => slots.filterRow([...picks.keys()].map((key) => [key, row[key]])));
        if ([...picks].every(([key, pick]) => pick.picked(row[key]))) tr.classList.add("picked");
      }
      return tr;
    }));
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
    if (!slots.full) SHOWN.set(data, rows);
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
    if (column.kind === "sparkline") return el("td", {});
    if (column.kind !== "metric") return el("td", { class: `cell-${column.kind}` }, registered(column, data.totals, data.totals[column.key], true));
    return el("td", { class: column.predicted ? "predicted" : "" }, fmt(data.totals[column.key], infoOf(column), { decimals }));
  }))) : null;

  draw();
  card.append(el("div", { class: "table-wrap" }, el("table", {}, el("thead", {}, head), body, totals)));
}

// Download CSV: the visible columns without sparklines, the rows in the order the table
// shows them (the header a person clicked sorts the file too), then the Total row.
export function tableRows(block, data) {
  const columns = (data.columns || []).filter((column) => column.kind !== "sparkline");
  const first = columns.findIndex((column) => column.kind === "dimension");
  const value = (row, column) => {
    const found = row[column.key];
    return found != null && typeof found === "object" ? JSON.stringify(found) : found ?? null;
  };
  const rows = (SHOWN.get(data) || data.rows || []).map((row) => columns.map((column) => value(row, column)));
  if (data.totals && typeof data.totals === "object") {
    rows.push(columns.map((column, index) => (column.kind === "dimension" ? (index === first ? "Total" : null) : value(data.totals, column))));
  }
  return { headers: columns.map((column) => column.label || column.key), rows };
}
