// A chart's legend: the page's own buttons, so names are text and every item is
// at least 44 px tall. Hovering or focusing an item highlights its series;
// clicking it shows that series alone; clicking it again, or Reset, shows all.
// With two axes the items are grouped by axis ("Left · Spend", "Right · CPA").

import { el } from "./dom.js";
import { key } from "./tooltip.js";

// legend(groups, handle) -> element
//   groups: [{label, side: "left" | "right", items: [{name, label, color, shape}]}]
//   handle: mountChart's, or a function that returns it once the chart is drawn.
export function legend(groups, handle) {
  const chart = () => (typeof handle === "function" ? handle() : handle);
  const buttons = new Map();
  const reset = el("button", { type: "button", class: "reset", onclick: () => pick(null) }, "Reset");
  reset.hidden = true;

  function pick(name) {
    const now = chart()?.isolated() === name ? null : name;
    chart()?.isolate(now);
    for (const [each, button] of buttons) button.setAttribute("aria-pressed", String(now === null || each === now));
    reset.hidden = now === null;
  }

  const node = el("div", { class: "legend" });
  for (const group of groups) {
    const box = el("div", { class: `legend-group${group.side === "right" ? " right" : ""}`, role: "group" });
    if (group.label) {
      box.setAttribute("aria-label", group.label);
      box.append(el("span", { class: "legend-label" }, group.label));
    }
    for (const item of group.items) {
      const button = el("button", {
        type: "button",
        "aria-pressed": "true",
        title: "Click to show only this. Click again to show all.",
        onclick: () => pick(item.name),
        onpointerenter: () => chart()?.highlight(item.name),
        onpointerleave: () => chart()?.downplay(),
        onfocus: () => chart()?.highlight(item.name),
        onblur: () => chart()?.downplay(),
      }, key(item.color, item.shape), item.label);
      buttons.set(item.name, button);
      box.append(button);
    }
    node.append(box);
  }
  node.append(reset);
  return node;
}
