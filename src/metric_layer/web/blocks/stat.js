// One number for the date range, with its label. A predicted metric gets a dashed
// card and a Predicted tag.

import { el } from "../dom.js";
import { PRESETS, fmt } from "../format.js";

export function stat(card, block, data, page) {
  const metric = block.metrics[0];
  const info = page.info.metrics[metric];
  if (info.predicted) card.classList.add("predicted");
  card.append(
    el("div", { class: "label" }, block.label || info.label, info.predicted ? el("span", { class: "tag" }, "Predicted") : null),
    el("div", { class: "value" }, fmt(data.rows[0]?.[metric], info.format, true)),
    el("div", { class: "sub" }, PRESETS[data.preset]),
  );
}
