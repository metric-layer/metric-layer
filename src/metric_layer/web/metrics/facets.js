// The Metrics list's Filter (contract Part 11, D25.1): one button, in plain words.
//
// A big project's list has one Filter button beside its search box. It opens a panel (a
// sheet on a phone) with what the project's metrics can be narrowed by: Shown as (the
// format), How it's made (the kind), Table (the semantic model), Tags, Group, and Only show:
// Predicted, Certified, Plans. A part with nothing to offer isn't drawn. The panel counts as
// you choose (`Show 5 metrics`) and changes the list when that button is pressed. The server
// takes one value for each part, so picking another replaces it and picking the chosen one
// clears it. Each part's counts ignore its own filter (GET /metrics' `facets`), so the other
// values stay on offer.
//
// What is chosen shows under the search box as chips that each take their filter away. The
// category isn't in the panel: the list beside the metrics picks it (search.js).

import { el } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { openPopover } from "../controls/popover.js";
import { capital, num } from "./tiles.js";

const FORMAT_WORDS = { currency: "Money", count: "Counts", percent: "Percentages", number: "Numbers" };
const KIND_WORDS = {
  simple: "Counted from a table", ratio: "One metric divided by another", derived: "A formula of metrics",
  cumulative: "A running total", conversion: "A conversion rate",
};
const worded = (words) => (value) => words[value] || capital(value);

// key: the name in the answer's `facets`; param: the query parameter, in the link and for the server.
export const FACETS = [
  { key: "categories", param: "category", label: "Category", beside: true }, // picked beside the list, not in the panel
  { key: "formats", param: "format", label: "Shown as", text: worded(FORMAT_WORDS) },
  { key: "kinds", param: "kind", label: "How it's made", text: worded(KIND_WORDS) },
  { key: "models", param: "model", label: "Table" },
  { key: "tags", param: "tag", label: "Tags", one: "Tag" },
  { key: "groups", param: "group", label: "Group" },
];
export const SWITCHES = [
  { key: "predicted", label: "Predicted" },
  { key: "certified", label: "Certified" },
  { key: "plan", label: "Plans" },
];
// Every filter's query parameter (the search and Featured aren't filters here).
export const FILTERS = [...FACETS.map((facet) => facet.param), ...SWITCHES.map((each) => each.key)];
const IN_PANEL = FACETS.filter((facet) => !facet.beside);
const SHORT = 8; // a longer part shows this many values, then "Show all"

export const activeFilters = (query) => FILTERS.filter((param) => query.get(param));
// The filters the panel holds: everything but the category.
const inPanel = (query) => activeFilters(query).filter((param) => param !== "category");

// A facet's values with their counts; the chosen value is listed even when nothing matches it now.
function valuesOf(facets, facet, current) {
  const list = facets && Array.isArray(facets[facet.key]) ? facets[facet.key].map(([value, n]) => [String(value), Number(n) || 0]) : [];
  if (current && !list.some(([value]) => value === current)) list.unshift([current, 0]);
  return list;
}

const switchCount = (facets, key) => (facets && typeof facets[key] === "number" ? facets[key] : 0);

// Does the project give the panel anything to offer?
export function canFilter(facets, query) {
  return IN_PANEL.some((facet) => valuesOf(facets, facet, query.get(facet.param)).length)
    || SWITCHES.some((each) => switchCount(facets, each.key) || query.get(each.key));
}

// A chosen filter in words: "Shown as: Money", "Predicted only".
export function filterWords(param, value) {
  const facet = FACETS.find((each) => each.param === param);
  if (facet) return `${facet.one || facet.label}: ${(facet.text || String)(value)}`;
  const found = SWITCHES.find((each) => each.key === param);
  return found ? `${found.label} only` : `${param}: ${value}`;
}

// A chip that takes one thing away: the words, then a cross.
export function clearChip(text, onClear) {
  const chip = el("button", { type: "button", class: "filter-chip", "aria-label": `Remove ${text}`, title: `Remove ${text}` }, el("span", {}, text), icon("x", 12));
  chip.addEventListener("click", onClear);
  return chip;
}

function moveWithArrows(list, items) {
  list.addEventListener("keydown", (event) => {
    const shown = items().filter((item) => !item.hidden);
    const at = shown.indexOf(list.getRootNode().activeElement);
    const to = event.key === "ArrowDown" ? at + 1 : event.key === "ArrowUp" ? at - 1 : event.key === "Home" ? 0 : event.key === "End" ? shown.length - 1 : null;
    if (to === null || !shown.length) return;
    event.preventDefault();
    shown[(to + shown.length) % shown.length].focus();
  });
}

// filterButton({facets, query, total, onChange, peek, signal}) -> the button, in its .control
//   facets     the answer's `facets`
//   query      the link's parameters (URLSearchParams), read for what is chosen now
//   total      how many metrics match now (the panel's button starts from it)
//   onChange(patch)   patch: {tag: "finance", certified: null, …}; null takes a filter away
//   peek(filters) -> Promise<answer>   the answer the list would get with these filters, for the panel's counts
export function filterButton({ facets, query, total = 0, onChange, peek = null, signal = null }) {
  const chosen = inPanel(query).length;
  const button = el("button", { type: "button", class: `add-filter${chosen ? " on" : ""}`, "aria-haspopup": "dialog", "aria-expanded": "false" },
    icon("plus", 14), "Filter", chosen ? el("span", { class: "count-chip" }, String(chosen)) : null);
  if (chosen) button.setAttribute("aria-label", `Filter, ${chosen} chosen`);
  let pop = null;
  button.addEventListener("click", () => {
    if (pop && pop.isOpen()) pop.close();
    else pop = openPanel();
  });

  function openPanel() {
    const panel = openPopover(button, { label: "Filter", className: "filters-sheet", signal });
    const draft = new Map(IN_PANEL.map((facet) => facet.param).concat(SWITCHES.map((each) => each.key))
      .map((param) => [param, query.get(param)]).filter(([, value]) => value));
    const whole = new Set(); // the long parts opened with "Show all"
    let shown = facets;
    let count = total;
    let asked = 0;
    const body = el("div", { class: "filters-body" });
    const show = el("button", { type: "button", class: "primary" });
    const clear = el("button", { type: "button", class: "plain" }, "Clear all");

    function row(param, value, label, n) {
      const on = draft.get(param) === value;
      const item = el("button", { type: "button", class: `menu-item facet-option${on ? " on" : ""}`, "aria-pressed": String(on) },
        // One value for each part (a round mark); Only show's are ticks.
        el("span", { class: "facet-text" }, el("span", { class: `facet-box${SWITCHES.some((each) => each.key === param) ? "" : " round"}`, "aria-hidden": "true" }, on ? icon("check", 12) : null), label),
        el("span", { class: "pick-count" }, num(n)));
      item.dataset.key = `${param}=${value}`;
      item.addEventListener("click", () => {
        if (on) draft.delete(param);
        else draft.set(param, value);
        changed();
      });
      return item;
    }

    function draw() {
      const focused = body.getRootNode().activeElement;
      const key = focused && body.contains(focused) ? focused.dataset.key : null;
      const nodes = [];
      for (const facet of IN_PANEL) {
        const values = valuesOf(shown, facet, draft.get(facet.param));
        if (!values.length) continue;
        const short = values.length > SHORT + 2 && !whole.has(facet.param);
        // The chosen value stays in sight when the part is cut short.
        const listed = short ? [...values.slice(0, SHORT), ...values.slice(SHORT).filter(([value]) => value === draft.get(facet.param))] : values;
        nodes.push(el("h3", { class: "filters-heading" }, facet.label), ...listed.map(([value, n]) => row(facet.param, value, (facet.text || String)(value), n)));
        if (short) {
          const more = el("button", { type: "button", class: "link filters-more" }, `Show all ${num(values.length)}`);
          more.dataset.key = `more=${facet.param}`;
          more.addEventListener("click", () => {
            whole.add(facet.param);
            draw();
            [...body.querySelectorAll("button")].find((each) => each.dataset.key === `${facet.param}=${values[SHORT][0]}`)?.focus();
          });
          nodes.push(more);
        }
      }
      const rows = SWITCHES.filter((each) => switchCount(shown, each.key) || draft.get(each.key))
        .map((each) => row(each.key, "true", each.label, switchCount(shown, each.key)));
      if (rows.length) nodes.push(el("h3", { class: "filters-heading" }, "Only show"), ...rows);
      if (!nodes.length) nodes.push(el("div", { class: "pick-note" }, "Nothing to filter by."));
      body.replaceChildren(...nodes);
      if (key) [...body.querySelectorAll("button")].find((each) => each.dataset.key === key)?.focus();
      show.textContent = `Show ${plural(count, "metric")}`;
      clear.disabled = draft.size === 0;
    }

    async function changed() {
      draw();
      if (!peek) return;
      const call = ++asked;
      try {
        const answer = await peek(Object.fromEntries(draft));
        if (call !== asked || !panel.isOpen()) return;
        shown = answer.facets;
        count = typeof answer.total === "number" ? answer.total : count;
        draw();
      } catch (_) {
        // the list says what went wrong when the filters are applied
      }
    }

    clear.addEventListener("click", () => {
      draft.clear();
      changed();
    });
    show.addEventListener("click", () => {
      panel.close();
      onChange(Object.fromEntries([...IN_PANEL.map((facet) => facet.param), ...SWITCHES.map((each) => each.key)].map((param) => [param, draft.get(param) || null])));
    });
    moveWithArrows(body, () => [...body.querySelectorAll("button")]);
    panel.node.append(
      el("div", { class: "sheet-head" }, el("h2", {}, "Filter"),
        el("button", { type: "button", class: "icon-button", "aria-label": "Close", onclick: () => panel.close() }, icon("x", 16))),
      body, el("div", { class: "pop-foot" }, clear, show));
    draw();
    panel.place(body.querySelector("button"));
    return panel;
  }

  return el("div", { class: "control filter-control" }, button);
}
