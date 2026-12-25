// The picture of what is around one thing: what it is built from on the left, the thing in the
// middle, what it feeds on the right, one step each way; and for a table, under it and drawn
// differently, the tables that join to it and the tables it joins to. The explorer
// (page.js) and a table's page (../models/card.js) draw the same picture.
//
// It never draws a wall. A side shows its first few things and then "37 more", which opens a
// list to search. Every thing is a link: the caller says where it leads (`href`) and may take
// the click itself (`onPick`), which is how the explorer moves its focus without leaving.
//
// The lines are borders, not a drawing to measure: any number of boxes of any height join up,
// and in narrow space the three parts stack. Data flow is a solid line with an arrow; a join is
// a dashed line with the column on it.

import { openPopover } from "../controls/popover.js";
import { el } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { isTable, kindIcon, kindWord, label, soft } from "./graph.js";

const SHOWN = 7; // a side with more things than this shows one fewer, then "N more"

// One thing as a link: its drawing, its name, and under it what it is.
//   note   words under the name in place of the kind (a join's column)
//   hint   how many more things lie beyond it, that way: "3 ›"
export function chip(node, { href = null, onPick = null, note = null, hint = null, focus = false } = {}) {
  const sub = note || [kindWord(node), isTable(node) && node.metrics ? plural(node.metrics, "metric") : null].filter(Boolean).join(" \u00b7 ");
  const inside = [
    el("span", { class: "lg-mark", title: kindWord(node) }, kindIcon(node, 16)),
    el("span", { class: "lg-text" }, el("b", { title: label(node) }, focus ? soft(label(node)) : label(node)), el("span", { class: "lg-sub" }, sub)),
    hint ? el("span", { class: "lg-hint", title: hint.says }, hint.text) : null,
  ];
  const kind = `lg-node${node.predicted || node.kind === "forecast" || node.kind === "python" ? " predicted" : ""}${focus ? " lg-here" : ""}`;
  const made = focus || !href ? el("div", { class: kind }, inside) : el("a", { class: kind, href }, inside);
  made.dataset.id = node.id;
  if (!focus && href && onPick) {
    made.addEventListener("click", (event) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      onPick(node.id, made);
    });
  }
  return made;
}

// A list of things to search and pick from, under a button: what "37 more" and "See all" open.
export function listPopover(button, view, { title, items, href, onPick }) {
  let pop = null;
  button.setAttribute("aria-haspopup", "dialog");
  button.setAttribute("aria-expanded", "false");
  button.addEventListener("click", () => {
    if (pop && pop.isOpen()) {
      pop.close();
      return;
    }
    pop = openPopover(button, { label: title, className: "menu lg-pop", signal: view.signal });
    const rows = items.map((item) => {
      const link = chip(item.node, { href: href(item.node), note: item.note || null, onPick: onPick ? (id, from) => {
        pop.close({ focus: false });
        onPick(id, from);
      } : null });
      return el("li", {}, link);
    });
    const list = el("ul", { class: "lg-pop-list", "aria-label": title }, rows);
    const none = el("p", { class: "pick-note", role: "status" });
    none.hidden = true;
    const input = el("input", { type: "search", class: "field search-field", placeholder: `Search ${items.length}`, "aria-label": `Search ${title}`, autocomplete: "off", spellcheck: "false" });
    const shown = () => rows.filter((row) => !row.hidden);
    input.addEventListener("input", () => {
      const needle = input.value.trim().toLowerCase().replace(/_/g, " ");
      rows.forEach((row, at) => {
        const node = items[at].node;
        row.hidden = Boolean(needle) && !`${label(node)} ${node.name}`.toLowerCase().replace(/_/g, " ").includes(needle);
      });
      none.hidden = shown().length > 0;
      none.textContent = none.hidden ? "" : `Nothing matches "${input.value.trim()}".`;
    });
    // The arrows move through the list; Enter in the box takes the first thing left.
    pop.node.addEventListener("keydown", (event) => {
      const links = shown().map((row) => row.firstElementChild);
      const at = links.indexOf(pop.node.getRootNode().activeElement);
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        const to = event.key === "ArrowDown" ? at + 1 : at - 1;
        if (to < 0) input.focus();
        else links[Math.min(links.length - 1, to)]?.focus();
      } else if (event.key === "Enter" && at < 0 && links[0]) {
        event.preventDefault();
        links[0].click();
      }
    });
    pop.node.append(el("div", { class: "pop-heading" }, title), items.length > 8 ? el("div", { class: "search-box" }, icon("search", 14), input) : null, list, none);
    pop.place(items.length > 8 ? input : rows[0]?.firstElementChild || null);
    const at = pop.node.getBoundingClientRect();
    if (at.bottom > window.innerHeight - 8 && button.getBoundingClientRect().top - at.height - 14 > 0) pop.node.classList.add("up");
  });
  return button;
}

// One side of a band: its things, the first few shown, then "N more".
function side(view, way, title, items, { href, onPick }) {
  const few = items.length > SHOWN ? items.slice(0, SHOWN - 1) : items;
  const rest = items.length - few.length;
  const list = el("ul", { class: "lg-list", "aria-label": `${title} (${items.length})` },
    few.map((item) => el("li", { class: "lg-item" },
      way === "out" ? el("span", { class: "lg-stub", "aria-hidden": item.label ? null : "true" }, item.label ? el("span", { class: "lg-label" }, item.label) : null) : null,
      chip(item.node, { href: href(item.node), onPick, note: item.note || null, hint: item.hint || null }))));
  let more = null;
  if (rest > 0) {
    const button = el("button", { type: "button", class: "lg-more" }, `${rest} more`, icon("chevron", 12));
    button.setAttribute("aria-label", `${rest} more: ${title}`);
    listPopover(button, view, { title: `${title} (${items.length})`, items, href, onPick });
    more = el("li", { class: "lg-item lg-item-more" }, el("span", { class: "control lg-more-wrap" }, button));
    list.append(more);
  }
  return el("div", { class: `lg-side lg-${way}` }, el("div", { class: "lg-side-title" }, title, el("span", { class: "lg-count" }, String(items.length))), list);
}

// A band: left side, the thing, right side. `join` draws it dashed, with columns on the lines.
function band(view, node, { left, right, leftTitle, rightTitle, inLabel = null, join = false, href, onPick, centre = true }) {
  if (!left.length && !right.length) return null;
  return el("div", { class: `lg-band${join ? " lg-join" : ""}${left.length ? "" : " lg-no-in"}${right.length ? "" : " lg-no-out"}`, role: "group", "aria-label": join ? `What ${label(node)} joins` : `What ${label(node)} is built from and feeds` },
    left.length ? side(view, "in", leftTitle, left, { href, onPick }) : el("div", { class: "lg-side lg-in lg-none" }),
    el("div", { class: `lg-arrow${left.length ? "" : " lg-off"}`, "aria-hidden": "true" }, inLabel ? el("span", { class: "lg-label" }, inLabel) : null),
    centre ? chip(node, { focus: true, note: join ? "its joins" : null }) : null,
    el("div", { class: `lg-arrow lg-plain${right.length ? "" : " lg-off"}`, "aria-hidden": "true" }),
    right.length ? side(view, "out", rightTitle, right, { href, onPick }) : el("div", { class: "lg-side lg-out lg-none" }));
}

// "3 ›": how many more things lie beyond one, the same way.
const beyond = (graph, id, way) => {
  const n = ((way === "up" ? graph.up : graph.down).get(id) || []).length;
  return n ? { text: way === "up" ? `\u2039 ${n}` : `${n} \u203a`, says: way === "up" ? `Built from ${plural(n, "thing")}` : `Feeds ${plural(n, "thing")}` } : null;
};

// neighbourhood(view, graph, id, {href, onPick}) -> a node, or null when nothing is around it.
//   href(node)          where a thing's link leads
//   onPick(id, from)    takes a plain click instead (the explorer); `from` is the link pressed
export function neighbourhood(view, graph, id, { href, onPick = null } = {}) {
  const node = graph.nodes.get(id);
  if (!node) return null;
  const of = (ids, way) => ids.map((each) => ({ node: graph.nodes.get(each), hint: beyond(graph, each, way) }));
  const flow = band(view, node, {
    left: of(graph.up.get(id) || [], "up"), right: of(graph.down.get(id) || [], "down"),
    leftTitle: "Built from", rightTitle: "Feeds", href, onPick,
  });
  // Joins: every table that points at this one points at a key of it, so the key is said once,
  // on the line in; a table says its own column only when it is spelt differently.
  const back = graph.joinedBy.get(id) || [];
  const out = graph.joinsTo.get(id) || [];
  const keys = [...new Set(back.map((link) => link.key))];
  const same = (a, b) => String(a).toLowerCase() === String(b).toLowerCase();
  const other = (link) => (link.kind && link.kind !== "many_to_one" ? String(link.kind).replace(/_/g, " ") : null);
  const says = (...parts) => parts.filter(Boolean).join(" \u00b7 ") || null;
  const joins = band(view, node, {
    join: true, href, onPick, leftTitle: "Joined by", rightTitle: "Joins to", inLabel: keys.length === 1 ? keys[0] : null,
    left: back.map((link) => ({ node: graph.nodes.get(link.from), note: says(same(link.column, link.key) ? null : `from ${link.column}`, keys.length > 1 ? `to ${link.key}` : null, other(link)) })),
    right: out.map((link) => ({ node: graph.nodes.get(link.to), label: link.column, note: says(same(link.column, link.key) ? null : `to ${link.key}`, other(link)) })),
  });
  if (!flow && !joins) return null;
  return el("div", { class: "lg-picture" },
    flow ? el("div", { class: "lg-part" }, el("div", { class: "lg-part-title" }, icon("arrow", 14), "Data flow", el("span", { class: "lg-part-note" }, "what it is built from, and what is built from it")), flow) : null,
    joins ? el("div", { class: "lg-part" }, el("div", { class: "lg-part-title" }, icon("key", 14), "Joins", el("span", { class: "lg-part-note" }, "many rows of the table on the left match one row of the table on the right, by the column on the line")), joins) : null);
}
