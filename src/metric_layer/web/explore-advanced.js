// The explorer's Advanced builder (contract Part 11, D13.1 and 11.6.5 item 12; board
// P11-FilterBuilder): on a metric's page, conditions grouped with Match all (and) or
// Match any (or), up to three levels and 20 conditions. It is PD2's one tree editor
// (filters/builder.js), the same as Explore's; value conditions use P1-page's category
// control. Its tree goes to POST /explore as `where` (setRequest) and into the link as
// w=, which the explorer reads back like a dashboard's view. PD2 owns this file;
// plugins.js imports it.

import { el } from "./dom.js";
import { icon } from "./icons.js";
import { registerExplorerControl } from "./registry.js";
import { labelBook, openBuilder, summary } from "./filters/builder.js";
import { styled } from "./filters/index.js";

const EMPTY = "Add conditions";
const sent = new WeakSet(); // the explorers (their state) whose link's tree has been asked for

registerExplorerControl("advanced", styled((ctx, { metric, state, request, setRequest }) => {
  const kept = state.extra && state.extra.w && state.extra.w.tree ? state.extra.w.tree : null;
  // A link's tree (w=) is asked for once, as the explorer first draws.
  if (kept && !sent.has(state) && !request().where) {
    sent.add(state);
    setRequest({ where: kept });
  }
  let tree = request().where || kept || null;
  const labels = labelBook({
    dimensions: metric.dimensions || [],
    metric: (name) => (name === metric.name ? metric.label || name : name),
  });
  const text = el("span", { class: "trigger-text" }, summary(tree) || EMPTY);
  const button = el("button", { type: "button", class: "trigger", "aria-haspopup": "dialog", "aria-expanded": "false" }, text, icon("chevron", 14));
  const say = () => button.setAttribute("aria-label", `Advanced filters: ${summary(tree) || "none"}`);
  say();
  let pop = null;
  button.addEventListener("click", () => {
    if (pop && pop.isOpen()) {
      pop.finish({ close: true });
      return;
    }
    pop = openBuilder(ctx, button, {
      tree, metrics: [metric.name], labels,
      onDone: (next) => {
        tree = next;
        // The explorer writes its link from its state: the tree goes in as w= with its next write.
        state.extra = { ...(state.extra || {}), w: next ? { tree: next, raw: [] } : null };
        sent.add(state);
        setRequest({ where: next });
        text.textContent = summary(tree) || EMPTY;
        say();
      },
    });
  });
  return el("div", { class: "control control-advanced" }, el("span", { class: "control-label" }, "Advanced"), button);
}));
