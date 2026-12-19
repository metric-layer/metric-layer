// One metric split by one dimension, as horizontal bars, largest first.

import { el } from "../dom.js";
import { fmt } from "../format.js";

export function bar(card, block, data, page) {
  const metric = block.metrics[0];
  const rows = [...data.rows].sort((a, b) => (b[metric] ?? 0) - (a[metric] ?? 0));
  const max = Math.max(1, ...rows.map((r) => r[metric] ?? 0));
  for (const r of rows) {
    card.append(el("div", { class: "row" },
      el("div", { class: "row-head" }, el("span", {}, r[block.by]), el("span", {}, fmt(r[metric], page.info.metrics[metric].format))),
      el("div", { class: "track" }, el("div", { class: "fill", style: `width:${(100 * (r[metric] ?? 0)) / max}%` }))));
  }
}
