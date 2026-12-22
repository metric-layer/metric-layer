// The one dimension picker (contract Part 12, 12.2.7; board P12-Pickers): the
// Metrics page's explorer uses it for Split by and for adding a filter, and
// Explore, the layout editor and + Filter use the same one.
//
// Its popover has a search box, then groups by join path: Time first, then one
// group for each path (Brand, Channel, Channel › Channel group), each
// collapsible with its count; inside a group, its dimensions, then the entity's
// key. Only the dimensions every chosen metric shares are listed
// (GET /dimensions?metrics=a,b). For filters, `some: true` adds the switch
// "Show dimensions only some metrics have", and those are tagged with the
// metrics that have them.
//
// Keyboard: typing searches; the down arrow leaves the search box for the list;
// the arrows, Home and End move through groups and dimensions; Enter or Space
// picks, or opens and closes a group; Escape closes.

import { el } from "../dom.js";
import { icon } from "../icons.js";
import { openPopover } from "./popover.js";

const MARKS = { time: "clock", entity: "key" };

// The groups for a list of metrics, as GET /dimensions answers.
export function loadDimensions(ctx, metrics, { mode = "all" } = {}) {
  const names = [].concat(metrics || []).map(encodeURIComponent).join(",");
  return ctx.api.get(`/dimensions?metrics=${names}${mode === "any" ? "&mode=any" : ""}`);
}

// dimPicker(ctx, options) -> the .control element
//   label      what is being picked: "Split by", "Filters"
//   metrics    the chosen metrics' names
//   value      the dimension picked now (a name), or null
//   text       the button's words (the picked dimension's label, or "Add a filter")
//   none       a first item that picks nothing ("Nothing"), or null
//   kinds      which kinds to list: ["category", "entity"]; null lists all
//   hide       names to leave out (filters already added)
//   some       true to offer "Show dimensions only some metrics have"
//   metricLabel(name)   for the tags of that switch
//   onPick(dimension | null)   dimension: {name, label, kind, group, path, metrics}
export function dimPicker(ctx, { label, metrics, value = null, text = null, none = null, kinds = null, hide = [], some = false, metricLabel = (name) => name, onPick, className = "" }) {
  const button = el("button", { type: "button", class: "trigger", "aria-haspopup": "dialog", "aria-expanded": "false" },
    el("span", { class: "trigger-text" }, text ?? (none || "")), icon("chevron", 14));
  button.setAttribute("aria-label", `${label}: ${text ?? (none || "")}`);
  const control = el("div", { class: `control control-dimension ${className}`.trim() }, el("span", { class: "control-label" }, label), button);
  let pop = null;
  button.addEventListener("click", () => {
    if (pop && pop.isOpen()) pop.close();
    else pop = open();
  });

  function open() {
    const made = openPopover(button, { label: "Pick a dimension", className: "dim-pop", signal: ctx.signal });
    const input = el("input", { type: "search", class: "field search-field", placeholder: "Search dimensions", "aria-label": "Search dimensions", autocomplete: "off", spellcheck: "false" });
    // Not a listbox: a list of buttons, with each group's dimensions under a button that folds
    // them away (a listbox may hold only options). The one picked now is marked aria-current.
    const list = el("div", { class: "dim-list", role: "group", "aria-label": "Dimensions" }, el("div", { class: "pick-note", role: "status" }, "Loading…"));
    const closed = new Set(); // the groups folded away
    let groups = null;
    let failed = null;
    let any = false;
    let asked = 0;

    const pick = (dimension) => {
      made.close();
      onPick(dimension);
    };

    function load() {
      const call = ++asked;
      loadDimensions(ctx, metrics, { mode: any ? "any" : "all" }).then((found) => {
        if (call !== asked || !made.isOpen()) return;
        groups = Array.isArray(found.groups) ? found.groups : [];
        failed = null;
        draw();
      }, (error) => {
        if (call !== asked || !made.isOpen() || error.code === "aborted") return;
        failed = error.message;
        draw();
      });
    }

    function option(dimension, group) {
      const on = dimension.name === value;
      const has = Array.isArray(dimension.metrics) ? dimension.metrics : null;
      const partly = any && has && has.length < [].concat(metrics).length;
      const node = el("button", { type: "button", class: `dim-option${on ? " on" : ""}`, ...(on ? { "aria-current": "true" } : {}), tabindex: "-1" },
        el("span", { class: "dim-text" }, el("span", { class: "dim-label" }, dimension.label || dimension.name), el("code", { class: "dim-name" }, dimension.name)),
        partly ? el("span", { class: "chip dim-only" }, `${has.map(metricLabel).join(", ")} only`) : null,
        MARKS[dimension.kind] ? el("span", { class: "dim-mark", title: dimension.kind === "time" ? "A time dimension" : "An entity's key" }, icon(MARKS[dimension.kind], 14)) : null,
        on ? icon("check", 14) : null);
      node.dataset.name = dimension.name;
      node.addEventListener("click", () => pick({ ...dimension, group: group.label, path: group.path || [] }));
      return node;
    }

    function draw() {
      if (failed) {
        list.replaceChildren(el("div", { class: "pick-note error-note", role: "alert" }, failed));
        return;
      }
      if (!groups) return;
      const needle = input.value.trim().toLowerCase();
      const nodes = [];
      if (none && !needle) {
        const node = el("button", { type: "button", class: `dim-option dim-none${value == null || value === "" ? " on" : ""}`, ...(value == null || value === "" ? { "aria-current": "true" } : {}), tabindex: "-1" },
          el("span", { class: "dim-text" }, el("span", { class: "dim-label" }, none)), value == null || value === "" ? icon("check", 14) : null);
        node.addEventListener("click", () => pick(null));
        nodes.push(node);
      }
      for (const group of groups) {
        const found = (group.dimensions || []).filter((dimension) => (!kinds || kinds.includes(dimension.kind)) && !hide.includes(dimension.name)
          && (!needle || String(dimension.label || "").toLowerCase().includes(needle) || String(dimension.name).toLowerCase().includes(needle)));
        if (!found.length) continue;
        const folded = closed.has(group.key) && !needle;
        const members = `${made.node.id}-group-${nodes.length}`;
        const head = el("button", { type: "button", class: "dim-group", "aria-expanded": String(!folded), ...(folded ? {} : { "aria-controls": members }), tabindex: "-1" },
          icon(folded ? "right" : "chevron", 14), el("span", { class: "dim-group-label" }, group.label), el("span", { class: "dim-count" }, String(found.length)));
        head.dataset.group = group.key;
        head.addEventListener("click", () => {
          if (closed.has(group.key)) closed.delete(group.key);
          else closed.add(group.key);
          draw();
          list.querySelector(`.dim-group[data-group="${CSS.escape(group.key)}"]`)?.focus();
        });
        nodes.push(head);
        if (!folded) nodes.push(el("div", { class: "dim-members", role: "group", id: members, "aria-label": group.label }, found.map((dimension) => option(dimension, group))));
      }
      if (!nodes.some((node) => node.classList.contains("dim-group"))) {
        nodes.push(el("div", { class: "pick-note" }, needle ? `No dimensions match “${input.value.trim()}”.` : "No dimensions to pick."));
      }
      list.replaceChildren(...nodes);
    }

    const stops = () => [...list.querySelectorAll("button")];
    input.addEventListener("input", draw);
    input.addEventListener("keydown", (event) => {
      if (event.key === "ArrowDown") {
        event.preventDefault();
        stops()[0]?.focus();
      } else if (event.key === "Enter") {
        const only = list.querySelectorAll(".dim-option:not(.dim-none)");
        if (only.length === 1) only[0].click(); // one match: Enter picks it
      }
    });
    list.addEventListener("keydown", (event) => {
      const all = stops();
      const at = all.indexOf(list.getRootNode().activeElement);
      if (event.key === "ArrowUp" && at <= 0) {
        event.preventDefault();
        input.focus();
        return;
      }
      const to = event.key === "ArrowDown" ? Math.min(all.length - 1, at + 1) : event.key === "ArrowUp" ? at - 1 : event.key === "Home" ? 0 : event.key === "End" ? all.length - 1 : null;
      if (to === null) return;
      event.preventDefault();
      all[to]?.focus();
    });

    const box = some ? el("input", { type: "checkbox", class: "check" }) : null;
    box?.addEventListener("change", () => {
      any = box.checked;
      load();
    });
    made.node.append(...[
      el("div", { class: "sheet-head" }, el("h2", {}, label),
        el("button", { type: "button", class: "icon-button", "aria-label": "Close", onclick: () => made.close() }, icon("x", 16))),
      el("div", { class: "search-box" }, icon("search", 14), input),
      list,
      box ? el("label", { class: "pop-foot dim-some" }, box, el("span", {}, "Show dimensions only some metrics have")) : null,
    ].filter(Boolean));
    made.place(input);
    load();
    return made;
  }

  return control;
}

// "Brand 2 · Channel 3 · Time 2": a metric's dimensions counted by the picker's groups.
export function groupCounts(groups) {
  return (groups || []).map((group) => ({ label: group.label, count: (group.dimensions || []).length }))
    .filter((each) => each.count)
    .sort((a, b) => a.label.localeCompare(b.label));
}
