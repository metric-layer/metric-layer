// What a list can show, over the list: the Metrics list's sets and categories (metrics/search.js),
// the Tables list's kinds and folders (models/tables.js). It is one row, so the list under it has
// the page's whole width, and it stays at the window's top down a long list (catalog.css's .rail).
//
// It is one line, however much there is to pick. With less room the kinds' small tiles go first;
// then what still doesn't fit is behind "+12", which opens it. What is picked is always on the line,
// and a pick moves nothing on it. In narrow space the row is one "Showing: Featured" menu.
//
//   const choices = choiceRow({ label: "Which metrics to list", signal });
//   box.append(choices.menu, choices.row, list);
//   choices.draw(options, { showing: "Featured", count: 6, end: node });
//
// An option: {value, label, count, on, go()}, and where they apply
//   lead()    what stands before its name (a bookmark, a kind's tile)
//   heading   the name of the group it begins ("Categories"): a line in the row, a heading in a menu
//   gives     it may go behind "+12"
//   none      why it can't be picked now ("No seeds in this folder")
//   depth     in the menu only, this far under the one it is in: a folder (`end` has the folders)
// `end` stands at the row's right end.

import { el } from "../dom.js";
import { icon } from "../icons.js";
import { slide } from "../motion.js";
import { openPopover } from "./popover.js";

const GAP = 4; // px between the row's items (catalog.css's .rail)
const num = (n) => n.toLocaleString("en-US");

// The arrows, Home and End go through the buttons of a menu.
export function arrows(menu, buttons) {
  menu.addEventListener("keydown", (event) => {
    const live = buttons().filter((node) => !node.disabled);
    const at = live.indexOf(menu.getRootNode().activeElement);
    const to = event.key === "ArrowDown" ? at + 1 : event.key === "ArrowUp" ? at - 1 : event.key === "Home" ? 0 : event.key === "End" ? live.length - 1 : null;
    if (to === null || !live.length) return;
    event.preventDefault();
    live[(to + live.length) % live.length].focus();
  });
}

export function choiceRow({ label, signal }) {
  const row = el("nav", { class: "rail", "aria-label": label });
  const slot = el("div", { class: "showing-slot" });
  const ending = el("div", { class: "rail-end" });
  const rest = el("button", { type: "button", class: "rail-item rail-rest", "aria-haspopup": "listbox", "aria-expanded": "false" });
  const more = el("div", { class: "control" }, rest);
  let options = []; // as last drawn: a press asks these, so it never acts on an older list
  let drawn = null; // which are on the row, and which of them are picked
  let values = null;

  const items = () => [...row.querySelectorAll(".rail-item:not(.rail-rest)")];
  const itemOf = (value) => items().find((each) => each.dataset.value === value) || null;
  const optionOf = (value) => options.find((option) => option.value === value);

  // `button` opens a menu of `which()`.
  function opens(button, which, className) {
    let pop = null;
    button.addEventListener("click", () => {
      if (pop && pop.isOpen()) {
        pop.close();
        return;
      }
      pop = openPopover(button, { label, className: `menu ${className}`, signal });
      const listed = which();
      const nodes = listed.map((option) => {
        const node = el("button", { type: "button", role: "option", "aria-selected": String(Boolean(option.on)), class: `menu-item${option.on ? " on" : ""}` },
          el("span", { class: "rail-lead" }, option.lead ? option.lead() : null, option.label),
          option.count == null ? null : el("span", { class: "pick-count" }, num(option.count)));
        if (option.none) node.disabled = true;
        if (option.depth != null) node.style.paddingLeft = `${10 + option.depth * 16}px`;
        if (option.title) node.title = option.title;
        node.addEventListener("click", () => {
          pop.close();
          option.go();
        });
        return node;
      });
      const list = el("div", { class: "menu-list", role: "listbox", "aria-label": label },
        nodes.flatMap((node, at) => [listed[at].heading ? el("div", { class: "pop-heading", role: "presentation" }, listed[at].heading) : null, node]).filter(Boolean));
      arrows(list, () => nodes);
      pop.node.append(list);
      pop.place(nodes.find((node) => node.classList.contains("on")) || nodes[0]);
    });
  }
  opens(rest, () => options.filter((option) => option.gives && itemOf(option.value)?.hidden), "rest-pop");

  function itemFor(option) {
    const node = el("button", { type: "button", class: `rail-item${option.on ? " on" : ""}`, ...(option.on ? { "aria-current": "true" } : {}) },
      el("span", { class: "rail-lead" }, option.lead ? option.lead() : null, el("span", { class: "rail-text", "data-name": option.label }, option.label)),
      el("span", { class: "rail-count" }, option.count == null ? null : num(option.count)));
    node.dataset.value = option.value;
    if (option.gives) node.dataset.gives = "";
    if (option.none) {
      node.disabled = true;
      node.title = option.none;
    }
    node.addEventListener("click", () => optionOf(option.value)?.go());
    return node;
  }

  function draw(next, { showing, count = null, end = null } = {}) {
    options = next;
    if (!options.length) {
      row.replaceChildren();
      slot.replaceChildren();
      drawn = null;
      values = null;
      return;
    }
    const active = row.getRootNode().activeElement;
    const held = active && row.contains(active) ? active : null;
    const atEnd = Boolean(held && ending.contains(held));
    if (ending.firstChild !== end) ending.replaceChildren(...[end].filter(Boolean));

    const own = options.filter((option) => option.depth == null);
    const names = JSON.stringify(own.map((option) => option.value));
    const key = JSON.stringify(own.map((option) => [option.value, Boolean(option.on), option.none || null]));
    const fresh = names !== values; // other things to pick, not another pick
    if (key === drawn) { // only the counts are new
      for (const option of own) itemOf(option.value).querySelector(".rail-count").textContent = option.count == null ? "" : num(option.count);
      fit(fresh);
    } else {
      const lit = items().filter((each) => each.classList.contains("on"));
      const from = lit.length === 1 ? lit[0].getBoundingClientRect() : null;
      const focus = held && !atEnd && held !== rest ? held.dataset.value : null;
      row.replaceChildren(...own.flatMap((option) => [option.heading ? el("div", { class: "rail-label" }, option.heading) : null, itemFor(option)]).filter(Boolean), more, ending);
      drawn = key;
      values = names;
      fit(fresh);
      if (focus != null) itemOf(focus)?.focus({ preventScroll: true });
      else if (held === rest) rest.focus({ preventScroll: true });
      const now = items().filter((each) => each.classList.contains("on"));
      if (from && now.length === 1) slide(now[0], from, "::before");
    }
    if (atEnd) ending.querySelector("button")?.focus({ preventScroll: true });

    // The same choices as one menu, for narrow space (catalog.css shows one or the other).
    const button = el("button", { type: "button", class: "trigger showing-pick", "aria-haspopup": "listbox", "aria-expanded": "false" },
      el("span", { class: "trigger-text" }, el("span", { class: "showing-word" }, "Showing"), " ", showing),
      el("span", { class: "showing-end" }, count == null ? null : el("span", { class: "rail-count" }, num(count)), icon("chevron", 14)));
    button.setAttribute("aria-label", `Showing: ${showing}`);
    opens(button, () => options, "showing-pop");
    const had = slot.contains(slot.getRootNode().activeElement);
    slot.replaceChildren(el("div", { class: "control showing-control" }, button));
    if (had) button.focus({ preventScroll: true });
  }

  // Puts everything on the one line. `fresh`: the room or the choices are new, so the tiles may
  // come back; after a pick they stay as they are, whatever the counts have become.
  function fit(fresh = true) {
    if (!row.offsetParent || !values) return; // narrow space has the menu
    const all = items();
    const may = all.filter((each) => each.hasAttribute("data-gives"));
    for (const each of may) each.hidden = false;
    more.hidden = true;
    if (fresh) row.classList.remove("tight");
    const wide = (node) => node.getBoundingClientRect().width;
    const end = row.getBoundingClientRect().right - (ending.firstChild ? wide(ending) + GAP : 0);
    const over = () => all[all.length - 1].getBoundingClientRect().right > end + 0.5;
    if (!over()) return;
    row.classList.add("tight");
    if (!may.length || !over()) return;
    more.hidden = false;
    rest.textContent = `+${num(may.length)}`; // the widest it gets
    let room = end - may[0].getBoundingClientRect().left - wide(more);
    const widths = may.map((each) => wide(each) + GAP);
    const picked = may.map((each) => each.classList.contains("on"));
    picked.forEach((on, at) => { if (on) room -= widths[at]; });
    let left = 0;
    may.forEach((each, at) => {
      if (picked[at]) return;
      room -= widths[at];
      if (room >= 0) return;
      each.hidden = true;
      left += 1;
    });
    rest.textContent = `+${num(left)}`;
    rest.setAttribute("aria-label", `${num(left)} more to pick`);
  }
  let seen = 0;
  const watch = new ResizeObserver(() => {
    if (row.clientWidth === seen) return;
    seen = row.clientWidth;
    fit();
  });
  watch.observe(row);
  signal?.addEventListener("abort", () => watch.disconnect(), { once: true });

  return { row, menu: slot, draw };
}

// After a pick far down a list: the new list starts at its first row, right under the choices,
// which stay where they are. `box` holds the choices and the list.
export function listFromTop(box) {
  if (box.isConnected && box.getBoundingClientRect().top < 0) box.scrollIntoView({ block: "start" });
}
