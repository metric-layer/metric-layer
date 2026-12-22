// The category control (contracts.md 2.4.4; Part 12, 12.2.5; boards 2 and
// P12-Pickers): one for each category or entity filter of a dashboard, and for
// the Metrics page's explorer.
//
// Its popover has a search box (the search runs in the warehouse, 200 values at
// a time), Include | Exclude when the filter's `ops` lists not_in, Select all
// (the values shown), Clear, and (blank) first, in italics, when the data has
// rows with no value. A value that can't be used as a filter is greyed out with
// its reason. `select: one` is a list of radios: picking one applies it (a
// click, Enter or Space; the arrow keys only move through the list).
//
// A multi-select applies when its popover closes (2.4.4): Apply, the × button,
// the filter's own button again, or a press outside. Escape and Cancel change
// nothing. onApply(pick, {outside}) is told when a press outside closed it, so
// the page leaves the focus where the press put it.

import { el } from "../dom.js";
import { BLANK } from "../format.js";
import { icon } from "../icons.js";
import { ALL, canExclude, MAX_PICKS, pickText, UNUSABLE } from "../picks.js";
import { openPopover } from "./popover.js";

function many(label) {
  const text = String(label).toLowerCase();
  if (/[^aeiou]y$/.test(text)) return `${text.slice(0, -1)}ies`;
  return /(s|x|ch|sh)$/.test(text) ? `${text}es` : `${text}s`;
}

// filterControl(ctx, {filter, pick, onApply(pick)}) -> the .control element
//   filter: an entry of describe.filters;  pick: picks.js's shape
export function filterControl(ctx, { filter, pick, onApply }) {
  const text = pickText(pick);
  const button = el("button", { type: "button", class: "trigger", "aria-haspopup": "dialog", "aria-expanded": "false" },
    el("span", { class: "trigger-text" }, text), icon("chevron", 14));
  button.setAttribute("aria-label", `${filter.label}: ${text}`);
  const control = el("div", { class: "control control-filter" }, el("span", { class: "control-label" }, filter.label), button);
  control.dataset.dimension = filter.dimension;
  let pop = null;
  button.addEventListener("click", () => {
    if (pop && pop.isOpen()) pop.done();
    else pop = openPicker(ctx, button, { filter, pick, onApply });
  });
  return control;
}

function openPicker(ctx, button, { filter, pick, onApply }) {
  const one = filter.select === "one";
  const exclude = canExclude(filter);
  const draft = { op: exclude ? pick.op : "in", values: new Set(pick.values), blank: pick.blank };
  let shown = [...(filter.values || [])];
  let hasBlank = Boolean(filter.hasBlank) || pick.blank;
  let unusable = new Set();
  let truncated = Boolean(filter.truncated);
  let more = null; // the engine fetches at most so many values (dbt Cloud): a typed value can be picked
  let search = "";
  let asked = 0;
  let timer = null;
  let failed = null;

  const result = () => (draft.values.size || draft.blank ? { op: draft.op, values: [...draft.values], blank: draft.blank } : { ...ALL, values: [] });
  const apply = () => {
    if (draft.values.size > MAX_PICKS) return;
    clearTimeout(timer);
    pop.close();
    onApply(result(), { outside: false });
  };
  const cancel = () => {
    clearTimeout(timer);
    pop.close();
  };
  // Closing by any way but Escape and Cancel applies what is ticked. A one-value
  // filter has nothing waiting: its picks apply as they are made.
  const done = ({ outside = false } = {}) => {
    clearTimeout(timer);
    pop.close({ focus: !outside });
    if (!one && draft.values.size <= MAX_PICKS) onApply(result(), { outside });
  };
  const pop = openPopover(button, {
    label: filter.label, className: "filter-pop", signal: ctx.signal,
    onOutside: () => done({ outside: true }),
    onEscape: cancel,
  });
  pop.done = done;

  const input = el("input", { type: "search", class: "field search-field", placeholder: `Search ${many(filter.label)}`, "aria-label": `Search ${many(filter.label)}`, autocomplete: "off", spellcheck: "false" });
  const list = el("div", { class: "pick-list", role: one ? "radiogroup" : "group", "aria-label": filter.label });
  const count = el("span", { class: "pick-count", "aria-live": "polite" });
  const applyButton = el("button", { type: "button", class: "primary", onclick: apply }, "Apply");
  const modes = exclude ? ["in", "not_in"].map((op) => {
    const node = el("button", { type: "button", class: "seg" }, op === "in" ? "Include" : "Exclude");
    node.addEventListener("click", () => {
      draft.op = op;
      draw();
    });
    return node;
  }) : [];

  // `select: one`: while an arrow key is down, the radio the browser ticks isn't a pick.
  let arrowed = false;
  if (one) {
    list.addEventListener("keydown", (event) => {
      arrowed = event.key.startsWith("Arrow");
      if (event.key !== "Enter" || !event.target.matches("input.radio") || event.target.disabled) return;
      event.preventDefault();
      event.target.checked = true; // the radio with the focus is the pick
      event.target.dispatchEvent(new Event("change"));
      apply();
    });
    list.addEventListener("keyup", () => { arrowed = false; });
    list.addEventListener("pointerdown", () => { arrowed = false; });
  }

  function load() {
    const call = ++asked;
    const query = `limit=${MAX_PICKS}${search ? `&search=${encodeURIComponent(search)}` : ""}${ctx.valuesRefresh ? `&refresh=${encodeURIComponent(ctx.valuesRefresh)}` : ""}`;
    ctx.api.get(`/values/${encodeURIComponent(filter.dimension)}?${query}`).then((found) => {
      if (call !== asked || !pop.isOpen()) return;
      shown = Array.isArray(found.values) ? found.values.map(String) : [];
      truncated = Boolean(found.truncated);
      more = typeof found.more === "string" && found.more ? found.more : null;
      if (found.blank) hasBlank = true;
      const marks = found.usable && typeof found.usable === "object" ? found.usable : {};
      unusable = new Set(Object.keys(marks).filter((value) => marks[value] === false));
      failed = null;
      draw();
    }, (error) => {
      if (call !== asked || !pop.isOpen() || error.code === "aborted") return;
      failed = error.message;
      draw();
    });
  }
  input.addEventListener("input", () => {
    search = input.value.trim();
    clearTimeout(timer);
    timer = setTimeout(load, 200);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && !one) {
      event.preventDefault();
      apply();
    }
  });

  function item(value, label, { blank = false, disabled = false } = {}) {
    const ticked = blank ? draft.blank : draft.values.has(value);
    const box = el("input", { type: one ? "radio" : "checkbox", class: one ? "radio" : "check", name: "ml-pick" });
    box.checked = ticked;
    box.disabled = disabled;
    if (one) {
      // A click, or Space on the radio (the browser sends a click for it), applies. The arrow
      // keys tick the next radio as they move, and that only moves: Enter applies it (below).
      box.addEventListener("click", () => {
        if (arrowed || box.disabled) return;
        draft.values = new Set(blank ? [] : [value]);
        draft.blank = blank;
        apply();
      });
    }
    box.addEventListener("change", () => {
      if (one) {
        draft.values = new Set(blank ? [] : [value]);
        draft.blank = blank;
        for (const other of list.querySelectorAll(".pick")) other.classList.toggle("on", other === row);
        return;
      }
      if (blank) draft.blank = box.checked;
      else if (box.checked) draft.values.add(value);
      else draft.values.delete(value);
      row.classList.toggle("on", box.checked);
      tally();
    });
    const row = el("label", { class: `pick${ticked ? " on" : ""}${blank ? " blank" : ""}${disabled ? " off" : ""}` }, box,
      el("span", { class: "pick-text" }, label, disabled ? el("span", { class: "pick-reason" }, UNUSABLE) : null));
    if (!blank) row.dataset.value = value;
    return row;
  }

  function tally() {
    const n = draft.values.size + (draft.blank ? 1 : 0);
    const total = shown.length + (hasBlank ? 1 : 0);
    const over = draft.values.size > MAX_PICKS;
    applyButton.disabled = over;
    if (over) count.textContent = `Pick at most ${MAX_PICKS} values.`;
    else if (one) count.textContent = "One value, always. Picking one applies it.";
    else if (draft.op === "not_in") count.textContent = n ? `${draft.values.size} excluded · ${draft.blank ? "no blank rows" : "blank rows kept"}` : "Nothing excluded";
    else if (!n) count.textContent = "Nothing ticked means All";
    else count.textContent = search || truncated ? `${n} ticked` : `${n} of ${total} ticked`;
  }

  function draw() {
    modes.forEach((node, index) => {
      const on = (index === 0) === (draft.op === "in");
      node.classList.toggle("on", on);
      node.setAttribute("aria-pressed", String(on));
    });
    const needle = search.toLowerCase();
    const rows = [];
    if (hasBlank && (!needle || BLANK.includes(needle) || "blank".includes(needle))) rows.push(item(null, BLANK, { blank: true }));
    // Ticked values the list doesn't hold (a link's value past the first 200) stay in view.
    const extra = needle ? [] : [...draft.values].filter((value) => !shown.includes(value));
    for (const value of [...extra, ...shown]) rows.push(item(value, value === "" ? BLANK : value, { disabled: unusable.has(value) }));
    // Past the values fetched, the exact value typed can be picked; the server checks it exists.
    const typed = more && search && !shown.includes(search) && !extra.includes(search);
    if (typed) rows.push(item(search, search));
    if (failed) rows.push(el("div", { class: "pick-note error-note", role: "alert" }, failed));
    else if (!rows.length) rows.push(el("div", { class: "pick-note" }, needle ? `No values match “${search}”.` : "No values."));
    if (more) rows.push(el("div", { class: "pick-note more-note" }, more));
    else if (truncated) rows.push(el("div", { class: "pick-note" }, `Showing the first ${MAX_PICKS}. Search to find more.`));
    list.replaceChildren(...rows);
    tally();
  }

  const tools = one ? null : el("div", { class: "pick-tools" },
    el("button", { type: "button", class: "link", onclick: () => {
      for (const value of shown) if (!unusable.has(value)) draft.values.add(value);
      draw();
    } }, "Select all"),
    el("button", { type: "button", class: "link", onclick: () => {
      draft.values.clear();
      draft.blank = false;
      draw();
    } }, "Clear"));

  pop.node.append(...[
    el("div", { class: "sheet-head" }, el("h2", {}, filter.label),
      el("button", { type: "button", class: "icon-button", "aria-label": "Close", onclick: () => done() }, icon("x", 16))),
    filter.kind === "entity" ? el("div", { class: "pick-kind" }, el("code", {}, `dimension: ${filter.dimension}`), el("span", { class: "chip" }, "entity")) : null,
    el("div", { class: "search-box" }, icon("search", 14), input),
    modes.length ? el("div", { class: "segmented pick-modes", role: "group", "aria-label": "Include or exclude" }, modes) : null,
    tools, list,
    el("div", { class: "pop-foot" }, count,
      one ? null : el("div", { class: "pop-buttons" }, el("button", { type: "button", class: "plain", onclick: cancel }, "Cancel"), applyButton)),
  ].filter(Boolean));
  draw();
  pop.place(input);
  load();
  return pop;
}
