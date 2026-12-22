// Featured metrics on the page (contract Part 12, NEW-5.1; board P12-Featured).
//
// The switch: `Featured 4 · All metrics 8`, two buttons with aria-pressed. The Metrics list
// and the shared picker both open on Featured when the project features anything, and hide
// the switch when it features nothing.
//
// The star: filled means featured. It is an indicator here, not a button: changing the set
// is CC2's flow (NEW-6), which will make it one. Its title says where the setting comes from.

import { el } from "../dom.js";
import { num } from "./tiles.js";

const STAR = "M9 2.2 L11.1 6.6 L15.9 7.2 L12.4 10.5 L13.3 15.3 L9 12.9 L4.7 15.3 L5.6 10.5 L2.1 7.2 L6.9 6.6 Z";

// Where a metric's featured setting comes from (featuredFrom), in words.
const FROM = {
  override: "applied in the cloud, over the files",
  meta: "set in the metric's own definition (config.meta.featured)",
  catalog: "set in catalog.yml",
};

export function featuredTitle(metric) {
  const from = FROM[metric.featuredFrom];
  if (metric.featured) return `Featured${from ? `: ${from}` : ""}`;
  return `Not featured${from ? `: ${from}` : ". catalog.yml, or featured: true in the metric's definition, features it"}`;
}

// The star beside a metric: a picture with a name for screen readers and a title on hover.
export function star(metric, { size = 18 } = {}) {
  const on = Boolean(metric.featured);
  return el("span", { class: `star${on ? " on" : ""}`, role: "img", "aria-label": on ? "Featured" : "Not featured", title: featuredTitle(metric) },
    el("svg:svg", { width: size, height: size, viewBox: "0 0 18 18", "aria-hidden": "true" }, el("svg:path", { d: STAR })));
}

// The counts for the switch, from an answer's facets.featured ([["true", 4], ["false", 4]]):
// they follow the search and the other filters, never the switch itself.
export function featuredCounts(facets) {
  const found = new Map((facets && Array.isArray(facets.featured) ? facets.featured : []).map(([key, n]) => [String(key), Number(n) || 0]));
  const featured = found.get("true") || 0;
  return { featured, all: featured + (found.get("false") || 0) };
}

// featuredSwitch({featured, all, value: "featured" | "all", onChange}) -> the switch
export function featuredSwitch({ featured, all, value, onChange }) {
  const button = (key, text, count) => {
    const node = el("button", { type: "button", class: "set-button", "aria-pressed": String(value === key) },
      text, el("span", { class: "set-count" }, num(count)));
    node.dataset.set = key;
    node.addEventListener("click", () => {
      if (value !== key) onChange(key);
    });
    return node;
  };
  return el("div", { class: "set-switch", role: "group", "aria-label": "Which metrics to list" },
    button("featured", "Featured", featured), button("all", "All metrics", all));
}
