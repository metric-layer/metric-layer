// Metrics split by one dimension, largest first by the first metric.

import { el } from "../dom.js";
import { fmt } from "../format.js";

export function table(card, block, data, page) {
  const rows = [...data.rows].sort((a, b) => (b[block.metrics[0]] ?? 0) - (a[block.metrics[0]] ?? 0));
  const format = (m) => page.info.metrics[m].format;
  card.append(el("table", {},
    el("thead", {}, el("tr", {}, el("th", {}, block.byLabel), block.metrics.map((m) => el("th", {}, page.metricLabel(m))))),
    el("tbody", {}, rows.map((r) => el("tr", {}, el("td", {}, r[block.by]), block.metrics.map((m) => el("td", {}, fmt(r[m], format(m)))))))));
}
