// Featured metrics on the page (contract Part 12, NEW-5.1; board P12-Featured).
//
// The bookmark: filled, in the second colour, means featured. It is an indicator here, not a
// button: changing the set is CC2's flow (NEW-6), which will make it one. Its title says where
// the setting comes from. The Metrics list and the picker leave the place empty for a metric
// that isn't featured; a metric's own title shows an outline that says how to feature it.
//
// The switch (`All metrics 8 · Featured 4`, two buttons with aria-pressed) is the shared
// picker's: it opens on Featured, and has no switch when the project features nothing. The
// Metrics list has Featured in its side list instead (search.js).

import { el } from "../dom.js";
import { num } from "./tiles.js";

const BOOKMARK = "M5 2.5h8a1 1 0 0 1 1 1v12l-5-3.4-5 3.4v-12a1 1 0 0 1 1-1z";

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

// The bookmark beside a metric: a picture with a name for screen readers and a title on hover.
//   off   what a metric that isn't featured gets: "outline" (the default), or "space", an
//         empty place of the same size, so the names in a list stay in line.
export function bookmark(metric, { size = 18, off = "outline" } = {}) {
  const on = Boolean(metric.featured);
  if (!on && off === "space") return el("span", { class: "bookmark none", "aria-hidden": "true" });
  return el("span", { class: `bookmark${on ? " on" : ""}`, role: "img", "aria-label": on ? "Featured" : "Not featured", title: featuredTitle(metric) },
    el("svg:svg", { width: size, height: size, viewBox: "0 0 18 18", "aria-hidden": "true" }, el("svg:path", { d: BOOKMARK })));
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
    button("all", "All metrics", all), button("featured", "Featured", featured));
}
