// A chart's legend: the page's own buttons, so names are text and every item is
// at least 44 px tall. Hovering or focusing an item highlights its series.
//
// Clicking picks what the chart shows. With everything on, the first click shows that series
// alone: the usual question is "how is this one doing?". From there each click adds a series
// or takes one away, so any set can be compared. Picking them all, taking the last one away,
// or Reset shows everything again.
// With two axes the items are grouped by axis ("Left \u00b7 Spend", "Right \u00b7 CPA").

import { el } from "./dom.js";
import { key } from "./tooltip.js";

// What is picked on a block's charts, kept while the page is open: the chart drawn again for other
// dates or another grain, and the one full screen, show the same series. The names that are
// picked, or null for all of them, and who to tell when that changes.
export const picked = () => ({ names: null, watchers: new Set() });

// The picks that are series of this chart; null when there are none, or when they are all of them.
export function pickedOf(memory, names) {
  const found = (memory.names || []).filter((name) => names.includes(name));
  return found.length && found.length < names.length ? found : null;
}

// legend(groups, handle, memory) -> element, with .dispose()
//   groups: [{label, side: "left" | "right", items: [{name, label, color, shape}]}]
//   handle: mountChart's, or a function that returns it once the chart is drawn.
//   memory: picked()
export function legend(groups, handle, memory = picked()) {
  const chart = () => (typeof handle === "function" ? handle() : handle);
  const names = groups.flatMap((group) => group.items.map((item) => item.name));
  const buttons = new Map();
  const reset = el("button", { type: "button", class: "reset", onclick: () => pick(null) }, "Reset");

  function pick(name) {
    const now = pickedOf(memory, names);
    if (name === null) memory.names = null;
    else if (now === null) memory.names = [name];
    else memory.names = now.includes(name) ? now.filter((each) => each !== name) : [...now, name];
    for (const tell of memory.watchers) tell();
  }

  function sync({ first = false } = {}) {
    const now = pickedOf(memory, names);
    if (!first) chart()?.show(now);
    for (const [name, button] of buttons) {
      const on = now === null || now.includes(name);
      button.setAttribute("aria-pressed", String(on));
      button.title = now === null ? "Click to show only this. Then click others to add them."
        : !on ? "Click to add this." : now.length === 1 ? "Click to show all." : "Click to take this away.";
    }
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
  sync({ first: true }); // the chart is made with the same picks
  const tell = () => sync();
  memory.watchers.add(tell);
  node.dispose = () => memory.watchers.delete(tell);
  return node;
}
