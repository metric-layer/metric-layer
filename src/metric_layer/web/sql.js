// The SQL behind a block or an explore, each query with its purpose and a Copy
// button (contracts.md 2.5.4, 2.5.7). Track P1-page writes it.

import { el } from "./dom.js";

export function sqlPanel(view, queries) {
  return el("p", { class: "muted" }, "Show SQL isn't built yet in this version of ml.");
}
