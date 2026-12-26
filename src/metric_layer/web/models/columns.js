// What each column of a table is for, said once and the same way on a table's page (card.js)
// and on the picked table's card of the page that edits links (../relationships/page.js):
//
//   the key                  the column that names one row
//   a link, and to where     a column that points at another table's key
//   a dimension              with the name people see when they group by it
//   the metrics that use it  counted from it, or filtered by it
//
// A column nothing uses says so quietly.

import { el } from "../dom.js";

const sameName = (a, b) => String(a ?? "").toLowerCase() === String(b ?? "").toLowerCase();

// The dimension a column is, from the table's own list: by its full name, or the part after `__`.
function dimensionOf(dimensions, column) {
  if (!column.dimension) return null;
  const name = String(column.dimension);
  return dimensions.find((each) => each.name === name) || dimensions.find((each) => String(each.name).endsWith(`__${name}`))
    || dimensions.find((each) => sameName(each.column, column.name)) || { name, label: null, type: null };
}

// The metrics that read a column: a simple metric's expression or filter names it.
export function metricsUsing(metrics, column) {
  const word = new RegExp(`(^|[^A-Za-z0-9_])${String(column).replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}($|[^A-Za-z0-9_])`, "i");
  return (Array.isArray(metrics) ? metrics : []).filter((metric) => metric && metric.agg && word.test(`${metric.expr || ""} ${metric.expression || ""}`));
}

// columnUses(column, table) -> {nodes, used}
//   table.entities     [{name, type, column}]
//   table.dimensions   [{name, label, type}]
//   table.target       (entity name) -> the table a link points to, or null
//   table.tableLink    (table name) -> a link to its page
//   table.metrics      [{name, label, agg, expr, expression}], or none
//   table.metricLink   (metric) -> a link to its page
//   table.complete     false when some metrics may be missing: a column then isn't called unused
export function columnUses(column, table) {
  const entities = Array.isArray(table.entities) ? table.entities : [];
  const dimensions = Array.isArray(table.dimensions) ? table.dimensions : [];
  const nodes = [];
  const entity = column.entity
    ? entities.find((each) => each.name === column.entity && sameName(each.column, column.name)) || entities.find((each) => each.name === column.entity) || { name: column.entity, type: "primary" }
    : null;
  if (entity && entity.type === "foreign") {
    const to = table.target ? table.target(entity.name) : null;
    nodes.push(el("span", { class: "use use-link" }, el("span", { class: "use-word" }, "Links to "), to && table.tableLink ? table.tableLink(to) : el("b", {}, to || entity.name)));
  } else if (entity) nodes.push(el("span", { class: "use use-key", title: "The column that names one row" }, "Key"));
  const dimension = dimensionOf(dimensions, column);
  if (dimension) {
    nodes.push(el("span", { class: "use use-dimension" },
      el("span", { class: "use-word" }, dimension.type === "time" ? "Time dimension" : "Dimension"), dimension.label ? [" ", el("b", {}, dimension.label)] : null));
  }
  const users = table.metrics ? metricsUsing(table.metrics, column.name) : [];
  if (users.length) {
    nodes.push(el("span", { class: "use use-metrics" }, el("span", { class: "use-word" }, "Used by "),
      users.flatMap((metric, index) => [index ? ", " : null, table.metricLink ? table.metricLink(metric) : el("b", {}, metric.label || metric.name)])));
  }
  const said = table.complete === false ? [] : [el("span", { class: "use use-none" }, "Not used")];
  return { nodes: nodes.length ? nodes : said, used: nodes.length > 0 };
}
