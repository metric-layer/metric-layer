// The footnote (contracts.md 2.4.5): the file's text, then a line for each
// predicted metric on the dashboard (how it is made and how far off it was on the
// held-out days), and where the numbers come from.

import { el } from "../dom.js";

export function footnote(card, block, data) {
  const paragraphs = String(data.text ?? block.text ?? "").split(/\n\s*\n/).map((p) => p.trim()).filter(Boolean);
  card.append(el("div", { class: "footnote" },
    el("div", { class: "footnote-text" },
      paragraphs.map((p) => el("p", {}, p.replace(/\s*\n\s*/g, " "))),
      (data.forecasts || []).map((line) => el("p", { class: "forecast-note" }, line))),
    data.provenance ? el("div", { class: "provenance" }, data.provenance) : null));
}
