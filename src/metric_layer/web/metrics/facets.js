// The Metrics list's facets (contract Part 11, D25.1; boards P11-Search and P11-SearchPhone).
//
// Chips that each open a list of values with counts: Category, Tags, Group, Semantic model,
// Format and Kind; and three switches: Predicted, Plan, Certified. A facet or a switch with
// nothing to offer isn't drawn. A chosen value shows on its chip (`Tags: finance`), and
// Clear all takes every filter away. The server takes one value for each facet, so picking
// another replaces it and picking the chosen one clears it. Each facet's counts ignore its
// own filter (GET /metrics' `facets`), so the other values stay on offer.
//
// On a phone the chips sit behind one Filters button, which opens a sheet with every facet
// as a list and the switches as rows; Certified stays beside the button. The sheet counts
// as you choose (`Show 5 metrics`) and changes the list when that button is pressed.

import { el } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { openPopover } from "../controls/popover.js";
import { capital, num } from "./tiles.js";

// key: the name in the answer's `facets`; param: the query parameter, in the link and for the server.
export const FACETS = [
  { key: "categories", param: "category", label: "Category" },
  { key: "tags", param: "tag", label: "Tags" },
  { key: "groups", param: "group", label: "Group" },
  { key: "models", param: "model", label: "Semantic model" },
  { key: "formats", param: "format", label: "Format", text: capital },
  { key: "kinds", param: "kind", label: "Kind", text: capital },
];
export const SWITCHES = [
  { key: "predicted", label: "Predicted" },
  { key: "plan", label: "Plan" },
  { key: "certified", label: "Certified" },
];
// Every filter's query parameter (the search and the Featured switch aren't filters here).
export const FILTERS = [...FACETS.map((facet) => facet.param), ...SWITCHES.map((each) => each.key)];

export const activeFilters = (query) => FILTERS.filter((param) => query.get(param));

// A facet's values with their counts; the chosen value is listed even when nothing matches it now.
function valuesOf(facets, facet, current) {
  const list = facets && Array.isArray(facets[facet.key]) ? facets[facet.key].map(([value, n]) => [String(value), Number(n) || 0]) : [];
  if (current && !list.some(([value]) => value === current)) list.unshift([current, 0]);
  return list;
}

const switchCount = (facets, key) => (facets && typeof facets[key] === "number" ? facets[key] : 0);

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

// facetBar({facets, query, total, onChange, peek, signal}) -> the row of chips and switches
//   facets     the answer's `facets`
//   query      the link's parameters (URLSearchParams), read for what is chosen now
//   total      how many metrics match now (the sheet's button starts from it)
//   onChange(patch)   patch: {tag: "finance", certified: null, …}; null takes a filter away
//   peek(filters) -> Promise<answer>   the answer the list would get with these filters, for the sheet's counts
export function facetBar({ facets, query, total = 0, onChange, peek = null, signal = null }) {
  const bar = el("div", { class: "facet-bar", role: "group", "aria-label": "Filters" });

  function chip(facet) {
    const current = query.get(facet.param);
    const values = valuesOf(facets, facet, current);
    if (!values.length) return null;
    const text = facet.text || String;
    const button = el("button", { type: "button", class: `facet-chip${current ? " on" : ""}`, "aria-haspopup": "listbox", "aria-expanded": "false" },
      el("span", {}, current ? `${facet.label}: ${text(current)}` : facet.label), icon("chevron", 14));
    button.dataset.facet = facet.param;
    let pop = null;
    button.addEventListener("click", () => {
      if (pop && pop.isOpen()) {
        pop.close();
        return;
      }
      pop = openPopover(button, { label: facet.label, className: "menu facet-pop", signal });
      const items = values.map(([value, n]) => {
        const on = value === current;
        const item = el("button", { type: "button", role: "option", "aria-selected": String(on), class: `menu-item facet-option${on ? " on" : ""}` },
          el("span", { class: "facet-text" }, text(value)),
          el("span", { class: "facet-end" }, el("span", { class: "pick-count" }, num(n)), on ? icon("check", 14) : null));
        item.dataset.value = value;
        item.addEventListener("click", () => {
          pop.close();
          onChange({ [facet.param]: on ? null : value });
        });
        return item;
      });
      const list = el("div", { class: "menu-list", role: "listbox", "aria-label": facet.label }, items);
      moveWithArrows(list, () => items);
      let first = items.find((item) => item.classList.contains("on")) || items[0];
      if (values.length > 10) { // a long facet (semantic models in a big project) gets a box to narrow it
        const input = el("input", { type: "search", class: "field search-field", placeholder: `Find a ${facet.label.toLowerCase().replace(/s$/, "")}`, "aria-label": `Find in ${facet.label}`, autocomplete: "off", spellcheck: "false" });
        input.addEventListener("input", () => {
          const needle = input.value.trim().toLowerCase();
          for (const item of items) item.hidden = Boolean(needle) && !item.dataset.value.toLowerCase().includes(needle);
        });
        input.addEventListener("keydown", (event) => {
          if (event.key !== "ArrowDown") return;
          event.preventDefault();
          items.find((item) => !item.hidden)?.focus();
        });
        pop.node.append(el("div", { class: "search-box" }, icon("search", 14), input));
        first = input;
      }
      pop.node.append(list);
      pop.place(first);
    });
    return el("div", { class: "control facet-control" }, button);
  }

  function toggle(each) {
    const on = query.get(each.key) === "true";
    const count = switchCount(facets, each.key);
    if (!count && !on) return null;
    const button = el("button", { type: "button", class: "facet-switch", "aria-pressed": String(on) }, each.label, el("span", { class: "set-count" }, num(count)));
    button.dataset.switch = each.key;
    button.addEventListener("click", () => onChange({ [each.key]: on ? null : "true" }));
    return button;
  }

  // ---- the phone's sheet ----
  function filtersButton() {
    const chosen = activeFilters(query).length;
    const button = el("button", { type: "button", class: "plain filters-button", "aria-haspopup": "dialog", "aria-expanded": "false" },
      icon("menu", 15), "Filters", chosen ? el("span", { class: "count-chip" }, String(chosen)) : null);
    let pop = null;
    button.addEventListener("click", () => {
      if (pop && pop.isOpen()) pop.close();
      else pop = openSheet(button);
    });
    return el("div", { class: "control facet-control filters-control" }, button);
  }

  function openSheet(button) {
    const pop = openPopover(button, { label: "Filters", className: "filters-sheet", signal });
    const draft = new Map(FILTERS.map((param) => [param, query.get(param)]).filter(([, value]) => value));
    let shown = facets;
    let count = total;
    let asked = 0;
    const body = el("div", { class: "filters-body" });
    const show = el("button", { type: "button", class: "primary" });
    const clear = el("button", { type: "button", class: "plain" }, "Clear all");

    function row(param, value, label, n) {
      const on = draft.get(param) === value;
      const item = el("button", { type: "button", class: `menu-item facet-option${on ? " on" : ""}`, "aria-pressed": String(on) },
        // One value for each facet (a round mark); the switches are ticks.
        el("span", { class: "facet-text" }, el("span", { class: `facet-box${value === "true" && SWITCHES.some((each) => each.key === param) ? "" : " round"}`, "aria-hidden": "true" }, on ? icon("check", 12) : null), label),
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
      for (const facet of FACETS) {
        const values = valuesOf(shown, facet, draft.get(facet.param));
        if (!values.length) continue;
        nodes.push(el("h3", { class: "filters-heading" }, facet.label), ...values.map(([value, n]) => row(facet.param, value, (facet.text || String)(value), n)));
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
        if (call !== asked || !pop.isOpen()) return;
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
      pop.close();
      onChange(Object.fromEntries(FILTERS.map((param) => [param, draft.get(param) || null])));
    });
    moveWithArrows(body, () => [...body.querySelectorAll("button")]);
    pop.node.append(
      el("div", { class: "sheet-head" }, el("h2", {}, "Filters"),
        el("button", { type: "button", class: "icon-button", "aria-label": "Close", onclick: () => pop.close() }, icon("x", 16))),
      body, el("div", { class: "pop-foot" }, clear, show));
    draw();
    pop.place();
    return pop;
  }

  const chips = FACETS.map(chip).filter(Boolean);
  const toggles = SWITCHES.map(toggle).filter(Boolean);
  if (!chips.length && !toggles.length) return bar;
  const chosen = activeFilters(query).length;
  const clearAll = chosen ? el("button", { type: "button", class: "link clear-filters" }, "Clear all") : null;
  clearAll?.addEventListener("click", () => onChange(Object.fromEntries(FILTERS.map((param) => [param, null]))));
  bar.append(...[filtersButton(), ...chips, chips.length && toggles.length ? el("span", { class: "facet-divider", "aria-hidden": "true" }) : null, ...toggles, clearAll].filter(Boolean));
  return bar;
}
