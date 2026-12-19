// The Metrics page: search, each metric's label, format and dimensions, a detail
// view with an explorer, and Show SQL (contracts.md 2.5.7). Track P1-page writes
// it; until then /metrics says so, and the top bar has no Metrics item.

import { el } from "./dom.js";

export function renderMetricsPage(main, view, name) {
  main.replaceChildren(el("p", { class: "muted" }, "The Metrics page isn't built yet in this version of ml."));
}
