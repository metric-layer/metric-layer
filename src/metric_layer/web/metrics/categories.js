// Categories on the Metrics list (contract Part 12, NEW-14.1 and NEW-14.2; board P12-Featured).
//
// Without a search the list is grouped under headings, in the order the server lists the
// metrics (catalog.yml's categories, then the others A to Z, then Other). When every metric
// is in Other there are no headings. A big project also lists its categories beside the
// metrics, each with its count (search.js); a metric's page shows its category as a chip.

import { el } from "../dom.js";
import { num } from "./tiles.js";

export const OTHER = "Other";

// facets.categories as a map: name -> how many metrics match (ignoring the category filter).
export function categoryCounts(facets) {
  return new Map((facets && Array.isArray(facets.categories) ? facets.categories : []).map(([name, n]) => [String(name), Number(n) || 0]));
}

// Does this project have categories to show? Not when every metric is in Other.
export function hasCategories(answer) {
  const names = Array.isArray(answer.categories) ? answer.categories : [...categoryCounts(answer.facets).keys()];
  return names.some((name) => name !== OTHER);
}

// The metrics of a page, grouped in the order they came: [{name, metrics}].
export function grouped(metrics) {
  const groups = [];
  for (const metric of metrics) {
    const name = metric.category || OTHER;
    const last = groups[groups.length - 1];
    if (last && last.name === name) last.metrics.push(metric);
    else groups.push({ name, metrics: [metric] });
  }
  return groups;
}

// A heading: the category's name, and its count when one is given. `continued` when the page starts inside it.
export function categoryHeading(name, count = null, { continued = false } = {}) {
  return el("div", { class: "category-heading" },
    el("h2", { class: "category-name" }, name),
    count == null ? null : el("span", { class: "category-count" }, num(count)),
    continued ? el("span", { class: "category-continued" }, "continued") : null);
}

// A metric's category as a chip that filters the list to it (and clears it when it is on).
export function categoryChip(name, { on = false, onClick }) {
  const chip = el("button", { type: "button", class: `category-chip${on ? " on" : ""}`, "aria-pressed": String(on), title: on ? `Showing ${name} only` : `Show ${name} only` }, name);
  chip.setAttribute("aria-label", `Category: ${name}`);
  chip.addEventListener("click", () => onClick(on ? null : name));
  return chip;
}
