// The pieces Lineage, a table's page, the Tables list and a metric's page are made of, so a kind
// of thing looks and reads the same wherever it is named (lineage.css draws them):
//
//   tile        a kind's small drawing in the kind's colour; filled for what a page is about
//   thing       a tile and a name, a link to the thing's page
//   scard       a card for a shelf: what it is, its name, a line about it, a note
//   shelf       a title, a count and a row of cards to flick through; "See all" opens it in place
//   flowline    the line of stops from raw data to dashboards
//   strip       that line with one thing in the middle: what is behind it, what is built on it
//               (for a table nothing is built on that other tables join: what it groups)
//   wayback     one line from a thing back to the raw data under it
//   finder      the search box that finds anything
//   thingRows   a list of things, each with what it is
//   openSheet   a sheet over the page for something long to read; prose() lays its words out
//   more        "+3", "2 more": a button that opens what it stands for, as a small list beside it
//               (a sheet from the bottom on a phone)
//   fileChip    a file's name: a press opens it where ml dev can, else copies its path
//   said        what the project says of a thing, in a line; "No description yet" where it says nothing
//
// Anything here that redraws after a pick does it through steadily() (dom.js), so the page never
// moves under the reader. A list shown whole folds back with "Show fewer", and the button stays
// under the pointer. What the reader opened (a shelf, a stop's list, a search) is kept with the
// history entry (kept(), ml.js's view.memory), so Back returns to it.

import { el, keepFocus, steadily } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { copyText } from "../logs.js";
import { catalogStyles, num, pageLink } from "../metrics/tiles.js";
import { toast } from "../toast.js";
import { GROUPS, STOPS, areaOf, built, byBuilt, calcWords, carried, forks, found as search, groupOf, hops, hrefOf, joiners, joinsIn, kindWord, label, leans, metricWord, parents, soft, spine, stopOf, tableOf, tablesPath, what } from "./graph.js";

const sheets = new WeakMap(); // the stylesheet's link -> a promise for it
let made = 0; // for ids

// Links lineage.css into the root `node` lives in, once, after catalog.css. Resolves when both
// have loaded, so a page can wait and never draw unstyled.
export function lineageStyles(node) {
  const root = node.getRootNode();
  const holder = root instanceof Document ? root.head : root;
  const linked = holder.querySelector("link[data-ml-lineage]");
  if (linked && sheets.has(linked)) return sheets.get(linked);
  const catalog = catalogStyles(node);
  const sheet = el("link", { rel: "stylesheet", href: new URL("./lineage.css", import.meta.url).href, "data-ml-lineage": "" });
  const loaded = new Promise((resolve) => {
    sheet.addEventListener("load", resolve);
    sheet.addEventListener("error", resolve);
  });
  const ready = Promise.all([catalog, loaded]);
  sheets.set(sheet, ready);
  const after = holder.querySelector("link[data-ml-relationships]") || holder.querySelector("link[data-ml-catalog]");
  if (after) after.after(sheet);
  else holder.append(sheet);
  return ready;
}

// A count as a big number says it: 1,265, 14K, 1.2M.
export function short(n) {
  if (typeof n !== "number") return "—";
  if (Math.abs(n) >= 1e6) return `${(n / 1e6).toFixed(Math.abs(n) >= 1e7 ? 0 : 1).replace(/\.0$/, "")}M`;
  if (Math.abs(n) >= 1e4) return `${Math.round(n / 1e3)}K`;
  return Math.round(n).toLocaleString("en-US");
}
export const some = (names, most = 3) => (names.length > most ? `${names.slice(0, most).join(", ")} and ${names.length - most} more` : names.join(", "));
// A filter reads a space and an underscore alike, as the search box does: "order items" finds order_items.
const flat = (text) => String(text || "").toLowerCase().replace(/[\s_]+/g, " ").trim();
const has = (text, want) => flat(text).includes(flat(want));

// What the reader has open under `key`, kept with the history entry so Back returns to it: get()
// is what was kept, set(value) keeps it (null drops it). Nothing is kept where the page has no
// memory (a host's frame).
export const kept = (view, key) => ({
  get: () => (view && view.memory && key ? view.memory.get(key) : undefined),
  set: (value) => {
    if (view && view.memory && key) view.memory.set(key, value);
  },
});

// What the project says of a thing, in a line. Where it says nothing, that is what is written,
// quietly: never a line made up to look like a description.
export const said = (node, most = 120) => what(node, most) || el("span", { class: "no-desc" }, "No description yet");

// "Show all 124" and back, "Show fewer": one button for both, the same node all along, so a list
// that folds back keeps the button under the pointer (it is steadily()'s anchor).
export function allButton(count, about = "", className = "lin-more") {
  const node = el("button", { type: "button", class: className, "aria-expanded": "false" });
  const set = (all, total = count) => {
    node.textContent = all ? "Show fewer" : `Show all ${num(total)}`;
    node.setAttribute("aria-expanded", String(all));
    if (about) node.setAttribute("aria-label", `${node.textContent}: ${about}`);
  };
  set(false);
  return { node, set };
}

// ---- a kind's tile ----

const symbol = (node) => (node.format === "currency" ? "$" : node.format === "percent" ? "%" : "#");

// tile(node | group, size?, filled?): a metric's tile says what its number is ($, #, %).
export function tile(of, size = null, filled = false) {
  const group = typeof of === "string" ? of : groupOf(of);
  const node = el("span", { class: `kind-tile k-${group}${filled ? " filled" : ""}`, title: GROUPS[group].one, "aria-hidden": "true" },
    group === "metric" && typeof of !== "string" ? symbol(of) : icon(GROUPS[group].glyph, 16));
  if (size) node.style.setProperty("--s", `${size}px`);
  return node;
}

// The pill of everything predicted, as the Metrics list and a metric's page wear it.
export const predictedMark = (node) => (node && node.predicted && groupOf(node) !== "predicted"
  ? el("span", { class: "forecast-tag", title: "Made by a prediction" }, "Predicted") : null);

// A thing by name: its tile and its name, a link to its page.
export function thing(view, node, { boxed = false, link = true, size = null, filled = false } = {}) {
  const content = [tile(node, size, filled), el("span", { class: "sr" }, `${kindWord(node)}: `), el("span", { class: "thing-name" }, label(node))];
  const attrs = { class: `thing${boxed ? " boxed" : ""}`, title: label(node) };
  return link ? pageLink(view, hrefOf(view, node), content, attrs) : el("span", attrs, content);
}

// ---- a list of things ----

// thingRows(view, graph, nodes, {why, right, most, page, memo}): each a thing, what it is, and a
// word on the right. `memo` (kept()) remembers that the list was shown whole.
export function thingRows(view, graph, nodes, { why = null, right = null, most = 12, page = null, memo = null } = {}) {
  const box = el("div", {});
  const button = nodes.length > most ? allButton(nodes.length) : null;
  let all = Boolean(memo && memo.get());
  const draw = () => {
    const shown = all ? nodes : nodes.slice(0, most);
    box.replaceChildren(el("ul", { class: "thing-rows" }, shown.map((node) => el("li", { class: "thing-row" }, thing(view, node),
      el("span", { class: "thing-why" }, why ? why(node) : node.kind === "metric" ? calcWords(node) || said(node) : said(node)),
      el("span", { class: "thing-right" }, right ? right(node) : kindWord(node))))));
    if (button) {
      button.set(all);
      box.append(button.node);
    }
  };
  if (button) {
    button.node.addEventListener("click", () => {
      all = !all;
      if (memo) memo.set(all || null);
      steadily(box, page || box, draw, all ? null : button.node);
    });
  }
  draw();
  return box;
}

// A small box that narrows a list as you type.
function filterBox(text, onInput) {
  const input = el("input", { type: "search", class: "field", placeholder: text, "aria-label": text, autocomplete: "off", spellcheck: "false" });
  input.addEventListener("input", () => onInput(input.value.trim().toLowerCase()));
  const box = el("label", { class: "lin-filter" }, icon("search", 14), input);
  box.input = input;
  return box;
}
export { filterBox, has };

// ---- a card of a shelf ----

// scard(view, graph, node, foot?): `foot` is the note under it, in place of what it is made from
// and what leans on it ("92 metrics · 9 tables": the metrics defined on a table and the tables built
// straight from it, graph.js's leans). A metric's corner says its type in dbt's words (Simple,
// Ratio, Derived…) where the graph knows it.
export function scard(view, graph, node, foot = null) {
  const made = parents(graph, node.id).length;
  const from = node.kind === "metric" ? tableOf(graph, node.id) : null;
  const on = from ? null : leans(graph, node);
  const notes = foot || [
    el("span", {}, from ? `from ${label(from)}` : made ? `made from ${num(made)}` : groupOf(node) === "source" ? "where it starts" : null),
    on && on.says ? el("span", { title: on.title }, on.says) : null,
  ].filter((each) => each && each.textContent);
  return pageLink(view, hrefOf(view, node), [
    el("div", { class: "scard-top" }, tile(node, 30), el("span", { class: "scard-kind" }, predictedMark(node), metricWord(node))),
    el("div", { class: "scard-name" }, soft(label(node))),
    el("div", { class: "scard-what" }, node.kind === "metric" ? calcWords(node) || said(node) : said(node)),
    el("div", { class: "scard-foot" }, notes),
  ], { class: `scard k-${groupOf(node)}`, title: label(node) });
}

// ---- a shelf ----

// shelf(page, title, count, items, draw, {big, shown, named, view, after}) -> the section, or null with nothing to show.
//   draw(item, under)   a card; `under` is a box below the row a card may fill (a place's tables)
//   named(item)         more words a filter matches, beside everything the card prints
//   view                the page's view: that the shelf is shown whole, and what is typed in its
//                       box, is kept with the history entry
//   after({row, under, all})   called each time the cards are drawn
export function shelf(page, title, count, items, draw, { big = false, shown = 12, named = null, view = null, after = null } = {}) {
  if (!items.length) return null;
  const id = `shelf-${++made}`;
  const row = el("div", { class: "shelf-row", id });
  const under = el("div", { class: "shelf-below" });
  const box = el("section", { class: `shelf${big ? " is-big" : ""}${items.length <= 4 ? " fits" : ""}`, "aria-label": title });
  const memo = kept(view, `shelf ${title}`);
  const was = memo.get() || {};
  let all = Boolean(was.all) && items.length > 4;
  let want = all ? String(was.want || "") : "";
  const see = items.length > 4 ? el("button", { type: "button", class: "shelf-see", "aria-expanded": "false", "aria-controls": id }) : null;
  // A filter finds a card by anything it prints (its name, its type, its formula's words, its note).
  const printed = new Map();
  const words = (item) => {
    if (!printed.has(item)) printed.set(item, `${draw(item, under).textContent} ${named ? named(item) : `${label(item)} ${item.name || ""}`}`);
    return printed.get(item);
  };
  const filter = filterBox(`Find in these ${num(items.length)}`, (text) => {
    want = text;
    memo.set({ all, want });
    steadily(box, page, fill);
  });
  filter.classList.add("shelf-filter");
  filter.input.value = want;
  function fill() {
    const list = all ? (want ? items.filter((item) => has(words(item), want)) : items) : items.slice(0, shown);
    row.replaceChildren(...list.map((item) => draw(item, under)));
    if (!list.length) row.append(el("p", { class: "shelf-none" }, `Nothing here matches "${want}".`));
    if (!all && items.length > shown) {
      const more = el("button", { type: "button", class: "scard is-more" }, `See all ${num(items.length)}`);
      more.addEventListener("click", toggle);
      row.append(more);
    }
    if (see) {
      see.replaceChildren(all ? "Show fewer" : `See all ${num(items.length)}`, icon(all ? "chevron" : "right", 12));
      see.setAttribute("aria-expanded", String(all));
      see.setAttribute("aria-label", `${all ? "Show fewer" : `See all ${num(items.length)}`}: ${title}`);
    }
    box.classList.toggle("is-all", all);
    filter.hidden = !(all && items.length > 16);
    if (after) after({ row, under, all });
  }
  // Opens in place: the shelf's title stays where it is on screen, whatever its length now.
  function toggle() {
    const inRow = row.contains(row.getRootNode().activeElement);
    all = !all;
    if (!all) {
      want = "";
      filter.input.value = "";
    }
    memo.set(all ? { all, want } : null);
    steadily(box, page, fill, head);
    if (!all) row.scrollLeft = 0;
    if (inRow && see) see.focus({ preventScroll: true });
  }
  if (see) see.addEventListener("click", toggle);
  const head = el("div", { class: "shelf-head" }, el("h2", {}, title), count ? el("span", { class: "shelf-count" }, count) : null, see);
  box.append(head, filter, row, under);
  fill();
  return box;
}

// ---- the line of stops ----

// flowline(stops, {head, caps, panel, cols, label}): stops are {key, node, cap?}; each draws the
// stretch to the next one, from its own colour to the next one's. `caps` are the captions above a
// wide line; on a phone the line stands upright and each side's caption, `cap`, sits over its
// first stop.
export function flowline(stops, { head = null, caps = null, panel = null, cols = null, label: says = "" } = {}) {
  stops.forEach((stop, at) => {
    if (stops[at + 1]) stop.node.style.setProperty("--next", `var(--k-${stops[at + 1].key})`);
  });
  const box = el("section", { class: "flowline", "aria-label": says },
    head ? el("h2", { class: "flowline-head" }, head) : null, caps,
    el("ol", { class: "flowline-row" }, stops.map((stop) => el("li", stop.cap ? { "data-cap": stop.cap } : {}, stop.node))), panel);
  box.style.setProperty("--cols", cols || `repeat(${stops.length}, minmax(0, 1fr))`);
  return box;
}

// Where a thing sits: what is behind it and what is built on it, as numbers. Each number opens a
// list of those things under the line, nearest first.
//
// A table nothing is built on, that other tables join (a dimension, most of the time), isn't the
// end of the line: its side says what it groups, the tables that join it and the metrics and
// dashboards those carry, tied to it by a dashed line, because that is a join and not a build.
export function strip(view, graph, node, page) {
  const behind = hops(graph, node.id, "up");
  const ahead = hops(graph, node.id, "down");
  const name = label(node);
  const s = (list, one, many) => `${num(list.length)} ${list.length === 1 ? one : many}`;
  const side = (far, word) => STOPS.map((stop, at) => ({ ...stop, list: [...far.keys()].filter((id) => id !== node.id).map((id) => graph.nodes.get(id)).filter((each) => stopOf(each) === at) }))
    .filter((group) => group.list.length)
    .map((group) => {
      // The first stop is raw tables and seeds alike: it says how many of each.
      const seeds = group.list.filter((each) => each.kind === "seed").length;
      const raw = group.list.length - seeds;
      const many = group.key === "source"
        ? [raw ? plural(raw, "raw table") : null, seeds ? plural(seeds, "seed") : null].filter(Boolean).join(" and ")
        : `${num(group.list.length)} ${(group.list.length === 1 ? group.one : group.many).toLowerCase()}`;
      const head = group.key === "source" ? "Raw data: " : "";
      return { ...group,
        list: [...group.list].sort((a, b) => far.get(a.id) - far.get(b.id) || built(graph, b.id) - built(graph, a.id) || label(a).localeCompare(label(b))),
        says: `${head}${many} ${word === "back" ? "behind it" : "built on it"}`,
        title: `${head}${many} ${word === "back" ? "behind" : "built on"} ${name}`,
        right: (each) => `${plural(far.get(each.id), "step")} ${word}` };
    });
  const left = side(behind, "back");
  const built_ = side(ahead, "on");
  // What it groups, when nothing is built on it.
  const tables = built_.length ? [] : joiners(graph, node.id);
  const { metrics, dashboards } = tables.length ? carried(graph, node.id) : { metrics: [], dashboards: [] };
  const by = new Map(joinsIn(graph, node.id).map((link) => [link.from, link.column]));
  const grouped = [
    { ...STOPS[2], list: byBuilt(graph, tables), says: `${s(tables, "table joins it", "tables join it")}`, title: `${s(tables, "table that joins", "tables that join")} ${name}`,
      right: (each) => (by.has(each.id) ? `by ${by.get(each.id)}` : "joins to it") },
    { ...STOPS[4], list: byBuilt(graph, metrics), says: `${s(metrics, "metric", "metrics")} can be grouped by it`, title: `${s(metrics, "metric", "metrics")} that can be grouped by ${name}`,
      right: (each) => (tableOf(graph, each.id) ? ["from ", pageLink(view, hrefOf(view, tableOf(graph, each.id)), label(tableOf(graph, each.id)), { class: "thing-to" })] : "") },
    { ...STOPS[5], list: byBuilt(graph, dashboards), says: `${s(dashboards, "dashboard shows", "dashboards show")} ${metrics.length === 1 ? "it" : "them"}`,
      title: `${s(dashboards, "dashboard that shows", "dashboards that show")} ${metrics.length === 1 ? "it" : "them"}`, right: () => "" },
  ].filter((group) => group.list.length);
  const right = built_.length ? built_ : grouped;
  if (!left.length && !right.length) return null;
  const id = `strip-${++made}`;
  const panel = el("div", { class: "strip-panel", id, role: "region" });
  panel.hidden = true;
  let open = null;
  const buttons = [];
  let box = null;
  // The stop that is open, and how much of its list is shown, are kept with the history entry.
  const memo = kept(view, "stop");
  const was = memo.get() || {};
  const fill = (button, group, state) => {
    for (const each of buttons) each.setAttribute("aria-expanded", String(each === open));
    panel.hidden = !open;
    panel.replaceChildren(...(open ? [listing(view, graph, group, page, state, (now) => memo.set({ ...now, stop: button.dataset.stop }))] : []));
    if (open) panel.setAttribute("aria-label", group.title);
  };
  const stat = (group, cap, side) => {
    const many = group.list.length === 1 ? group.one : group.many;
    const button = el("button", { type: "button", class: `stop k-${group.key}`, "aria-expanded": "false", "aria-controls": id },
      tile(group.key, 36, true), el("span", { class: "stop-count" }, short(group.list.length)), el("span", { class: "stop-label" }, many));
    button.setAttribute("aria-label", group.says);
    button.dataset.stop = `${side} ${group.key}`;
    button.show = (state = {}) => fill(button, group, state);
    button.addEventListener("click", () => {
      open = open === button ? null : button;
      memo.set(open ? { stop: button.dataset.stop } : null);
      steadily(box, page, () => button.show(), button);
    });
    buttons.push(button);
    return { key: group.key, node: button, cap };
  };
  const group = groupOf(node);
  const here = { key: group, node: el("div", { class: `stop is-here k-${group}${grouped.length && !built_.length ? " joins-on" : ""}`, "aria-current": "true" }, tile(node, 44, true),
    el("span", { class: "stop-name" }, soft(name)), el("span", { class: "stop-kind" }, kindWord(node))) };
  const cap = (text, from, span) => {
    const made_ = el("span", {}, text);
    made_.style.gridColumn = `${from} / span ${span}`;
    return made_;
  };
  const after = built_.length ? "Built on it" : "Groups the numbers of";
  const caps = el("div", { class: "flowline-caps", "aria-hidden": "true" },
    left.length ? cap("Behind it", 1, left.length) : null, right.length ? cap(after, left.length + 2, right.length) : null);
  box = flowline([...left.map((each, at) => stat(each, at ? null : "Behind it", "behind")), here, ...right.map((each, at) => stat(each, at ? null : after, "after"))],
    { caps, panel, label: "Where it sits, from raw data to dashboards", cols: [...left.map(() => "minmax(0, 1fr)"), "minmax(0, 1.5fr)", ...right.map(() => "minmax(0, 1fr)")].join(" ") });
  // Escape, with the focus in an open list or on its stop, closes the list. (In the list's own
  // search box Escape first empties the box, as it does everywhere.)
  box.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !open || event.defaultPrevented) return;
    if (!panel.contains(event.target) && event.target !== open) return;
    if (event.target.matches && event.target.matches("input") && event.target.value) return;
    event.preventDefault();
    const button = open;
    open = null;
    memo.set(null);
    steadily(box, page, () => button.show(), button);
    button.focus({ preventScroll: true });
  });
  const again = buttons.find((each) => each.dataset.stop === was.stop);
  if (again) {
    open = again;
    again.show(was);
  }
  return box;
}

// The things of one stop, in the stop's order; a long list starts with eight, can be shown whole
// and folded back, and can be searched by anything a row says (a name, a description, a formula).
//   group   {list, title, right(each)}: the things, what heads them, and the word at the end of each row
//   state   {all, want}: how it was left, when the reader comes back to it;   onChange(state)
function listing(view, graph, group, page, state = {}, onChange = () => {}) {
  const { list } = group;
  const rows = el("div", {});
  let all = Boolean(state.all);
  let want = String(state.want || "");
  const button = allButton(list.length, group.title);
  const draw = () => {
    const hits = want ? list.filter((each) => has(`${label(each)} ${each.name} ${each.description || ""} ${calcWords(each)}`, want)) : list;
    const shown = all || want ? hits : hits.slice(0, 8);
    rows.replaceChildren(shown.length ? el("ul", { class: "thing-rows" }, shown.map((each) => el("li", { class: "thing-row" }, thing(view, each),
      el("span", { class: "thing-why" }, each.kind === "metric" ? calcWords(each) || said(each) : said(each)),
      el("span", { class: "thing-right" }, group.right(each))))) : el("p", { class: "thing-none" }, `Nothing here matches "${want}".`));
    if (!want && list.length > 8) {
      button.set(all);
      rows.append(button.node);
    }
  };
  button.node.addEventListener("click", () => {
    all = !all;
    onChange({ all, want });
    steadily(rows, page, draw, all ? null : button.node);
  });
  const filter = list.length > 8 ? filterBox(`Find in these ${num(list.length)}`, (text) => {
    want = text;
    onChange({ all, want });
    steadily(rows, page, draw);
  }) : null;
  if (filter) filter.input.value = want;
  draw();
  return el("div", {}, el("div", { class: "strip-panel-head" }, el("h3", {}, group.title), filter), rows);
}

// ---- the way back ----

// One line from a thing back to the raw data under it. Where a thing on it is made from several,
// the line follows the one with the shortest way to raw data, and a "+2" beside that one opens the
// inputs it did not follow: then the line is one way back of several, and says so. A long middle
// is folded to a count, which opens the steps it stands for, in their order.
export function wayback(view, graph, node, page, { label: says = null } = {}) {
  const path = spine(graph, node.id);
  if (path.length < 2) return null;
  const others = forks(graph, path);
  const at = new Map(path.map((each, index) => [each, index]));
  const hidden = path.length <= 6 ? [] : path.slice(3, -2);
  const show = hidden.length ? [path[0], path[1], path[2], "gap", path[path.length - 2], path[path.length - 1]] : path;
  // The inputs not followed, beside the one that was.
  const fork = (each) => {
    const rest = others[at.get(each)];
    if (!rest.length) return null;
    const of = label(path[at.get(each) - 1]);
    return more(view, { text: `+${num(rest.length)}`, className: "col-more wayback-fork", items: rest, right: (other) => kindWord(other),
      title: `${plural(rest.length, "more input")} of ${of}`, says: `${plural(rest.length, "more input")} of ${of}: show ${rest.length === 1 ? "it" : "them"}` });
  };
  const line = el("ol", { class: "wayback-line" }, show.map((each, index) => {
    const arrow = index ? el("span", { class: "wayback-sep", "aria-hidden": "true" }, icon("back", 12)) : null;
    if (each !== "gap") return el("li", {}, arrow, thing(view, each, { size: 20 }), fork(each));
    return el("li", {}, arrow, more(view, { text: `${num(hidden.length)} more`, className: "wayback-gap", items: hidden,
      right: (step) => (others[at.get(step)].length ? `one of ${num(others[at.get(step)].length + 1)} inputs` : ""),
      says: `${plural(hidden.length, "more step")} on the way: show ${hidden.length === 1 ? "it" : "them"}`,
      title: `${plural(hidden.length, "more step")} between ${label(path[2])} and ${label(path[path.length - 2])}` }));
  }));
  return el("div", { class: "wayback" }, el("span", { class: "wayback-label" }, says || (others.some((each) => each.length) ? "One way back to raw data" : "Back to raw data")), line);
}

// ---- finding anything ----

// finder(view, graph, {onPick}) -> the box. `/` focuses it, the arrows move, Enter picks.
export function finder(view, graph, { onPick = null } = {}) {
  const main = view.main;
  const id = `lin-found-${++made}`;
  // A phone has no room for the long line: its placeholder would be cut mid-word.
  const text = main.clientWidth && main.clientWidth < 560 ? "Find a table or a metric" : `Find any of ${num(graph.nodes.size)} tables, metrics and dashboards`;
  const input = el("input", { type: "search", class: "field search-field", placeholder: text, "aria-label": "Find a table, metric or dashboard", autocomplete: "off", spellcheck: "false",
    role: "combobox", "aria-expanded": "false", "aria-controls": id, "aria-autocomplete": "list" });
  const found = el("ul", { class: "lin-found", id, role: "listbox", "aria-label": "Matches" });
  found.hidden = true;
  // Where a match is: a metric's category as the Metrics list has it, else the table it is counted
  // from; anything else, its part of the project.
  const where = (node) => {
    if (node.kind !== "metric") {
      const area = areaOf(graph, node.id);
      return area === "Other" ? "" : area; // in no area of the project: its kind alone
    }
    const table = tableOf(graph, node.id);
    return node.category || (table ? `from ${label(table)}` : "");
  };
  const memo = kept(view, "find"); // what was typed when a match was opened: there again after Back
  input.value = String(memo.get() || "");
  let matches = [];
  let active = -1;
  const mark = (to) => {
    active = matches.length ? (to + matches.length) % matches.length : -1;
    const rows = [...found.querySelectorAll("[role=option]")];
    rows.forEach((row, at) => {
      row.classList.toggle("active", at === active);
      row.setAttribute("aria-selected", String(at === active));
    });
    if (active >= 0 && rows[active]) input.setAttribute("aria-activedescendant", rows[active].id);
    else input.removeAttribute("aria-activedescendant");
    rows[active]?.scrollIntoView({ block: "nearest" });
  };
  const close = () => {
    found.hidden = true;
    input.setAttribute("aria-expanded", "false");
  };
  const take = (node) => {
    input.value = "";
    close();
    input.blur();
    if (onPick) onPick(node);
    else view.go(hrefOf(view, node));
  };
  input.addEventListener("input", () => {
    const asked = input.value.trim();
    memo.set(asked || null);
    const { ids, total } = search(graph, asked);
    matches = ids.map((each) => graph.nodes.get(each));
    // A match is a link to its page, so it opens in a new tab as any link does.
    found.replaceChildren(...(matches.length ? [...matches.map((node, at) => {
      const link = el("a", { class: "lin-found-link", href: hrefOf(view, node), tabindex: "-1" },
        tile(node, 26), el("span", { class: "lin-found-name" }, label(node)),
        el("span", { class: "lin-found-kind" }, [kindWord(node), where(node)].filter(Boolean).join(" · ")));
      link.addEventListener("click", (event) => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        take(node);
      });
      const row = el("li", { class: "lin-found-row", role: "option", id: `${id}-${at}`, "aria-selected": "false" }, link);
      row.addEventListener("pointerdown", (event) => event.preventDefault()); // the box keeps the focus
      return row;
    }), total > matches.length ? el("li", { class: "lin-found-more", role: "presentation" }, `${num(matches.length)} of ${num(total)}: keep typing`) : null].filter(Boolean)
      : asked ? [el("li", { class: "lin-found-none", role: "option", "aria-disabled": "true" }, `Nothing is called "${asked}".`)] : []));
    found.hidden = !asked;
    input.setAttribute("aria-expanded", String(Boolean(asked)));
    mark(0);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (found.hidden) return;
      event.preventDefault();
      mark(active + (event.key === "ArrowDown" ? 1 : -1));
    } else if (event.key === "Enter" && !found.hidden && matches[active]) {
      event.preventDefault();
      take(matches[active]);
    } else if (event.key === "Escape" && !found.hidden) {
      event.stopPropagation();
      input.value = "";
      memo.set(null);
      close();
    }
  });
  input.addEventListener("blur", close);
  input.addEventListener("focus", () => {
    if (input.value.trim()) input.dispatchEvent(new Event("input"));
  });
  // `/` focuses the box, unless something is being typed into.
  function onKey(event) {
    if (view.stale() || !input.isConnected || event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey || event.key !== "/") return;
    const root = main.getRootNode();
    const outer = document.activeElement;
    if (outer && outer !== document.body && outer !== (root.host || null) && !main.contains(outer)) return;
    const at = root.activeElement || null;
    if (at && at.matches("input, textarea, select, [contenteditable]")) return;
    event.preventDefault();
    input.focus();
    input.select(); // what was typed before is replaced by what is typed now
  }
  document.addEventListener("keydown", onKey, { signal: view.signal });
  return el("div", { class: "lin-begin" },
    el("div", { class: "search-box lin-find" }, icon("search", 18), input, el("kbd", { class: "kbd", "aria-hidden": "true" }, "/")), found);
}

// ---- a sheet over the page ----

// What a project wrote of a thing, laid out to be read. Descriptions are written as Markdown, and
// the page shows what was meant: paragraphs with their line breaks, a line all in bold (or one that
// starts with #) as a small heading, lists with the numbers their writer gave them and one more
// level under an item, **bold** and `code`. A line that only goes on with a sentence (it starts in
// small letters) joins the one before. A YAML block that folds its lines hands a list over on one
// line ("- **Paid** - bought - **Organic** - came by itself"): its items are told apart again.
// A line of it: **bold** and `code` drawn, the marks themselves never shown. `named(code)` may
// answer a link for code that is a table's name (codeLinks): a name that is no link is a bug.
export const inline = (text, named = null) => String(text).split(/(\*\*[^*]+\*\*|`[^`]+`)/).filter(Boolean)
  .map((part) => (/^\*\*.+\*\*$/.test(part) ? el("strong", {}, part.slice(2, -2))
    : /^`.+`$/.test(part) ? (named && named(part.slice(1, -1))) || el("code", {}, part.slice(1, -1)) : part.replace(/\*\*|__|`/g, "")));

// codeLinks(view, graph, self?) -> named(code): the link to a table's page when the code is exactly
// the name of a table of the project (a raw table as `system.table`), else nothing. Not the page's
// own table (`self`, its id), and not a metric: a column often has a metric's name.
export function codeLinks(view, graph, self = null) {
  return (name) => {
    const table = ["model", "seed", "snapshot", "source"].map((each) => graph.nodes.get(`${each}.${name}`)).find(Boolean);
    if (!table || table.id === self) return null;
    return pageLink(view, hrefOf(view, table), el("code", {}, name), { class: "code-link", title: `${kindWord(table)}: ${label(table)}` });
  };
}

export function prose(written, named = null) {
  const listOf = (list) => el(list.ordered ? "ol" : "ul", list.ordered && list.start > 1 ? { start: String(list.start) } : {},
    list.items.map((item) => el("li", {}, inline(item.lines.join(" "), named), item.sub ? listOf(item.sub) : null)));
  const term = "\\*\\*[^*]+(?::\\*\\*|\\*\\*\\s*[-–:])\\s"; // "**Paid** - ", "**Paid:** ": an item that begins with what it is about
  const folded = (text) => (new RegExp(`^${term}`).test(text) ? text.split(new RegExp(`\\s+[-*•]\\s+(?=${term})`)) : [text]);
  const out = [];
  let para = null; // the lines of the paragraph being read
  let list = null; // {ordered, start, indent, items: [{lines, sub: a list}]}
  let gap = false; // a blank line inside a list: the next line says whether the list goes on
  const end = () => {
    if (para) out.push(el("p", {}, para.flatMap((line, at) => [at ? el("br", {}) : null, ...inline(line, named)]).filter(Boolean)));
    if (list) out.push(listOf(list));
    para = null;
    list = null;
    gap = false;
  };
  for (const raw of String(written || "").replace(/\r/g, "").replace(/\t/g, "  ").split("\n")) {
    const indent = raw.length - raw.trimStart().length;
    const line = raw.replace(/\s+/g, " ").trim();
    const mark = /^([-*•]|(\d+)[.)])\s+(.*)$/.exec(line);
    const title = /^#+\s+(.*)$/.exec(line) || /^(?:\*\*|__)([^*_]+?):?(?:\*\*|__):?$/.exec(line);
    if (!line) {
      if (list) gap = true;
      else end();
    } else if (title) {
      end();
      out.push(el("h3", {}, title[1].replace(/:$/, "")));
    } else if (mark) {
      const made = { ordered: Boolean(mark[2]), start: Number(mark[2] || 1), indent,
        items: (mark[2] ? [mark[3]] : folded(mark[3])).map((text) => ({ lines: [text], sub: null })) };
      const last = list && list.items[list.items.length - 1];
      if (list && indent > list.indent) { // an item under the last one
        if (last.sub) last.sub.items.push(...made.items);
        else last.sub = made;
      } else if (list && list.ordered === made.ordered) list.items.push(...made.items);
      else {
        end();
        list = made;
      }
      gap = false;
    } else if (list && indent > list.indent) { // an item that goes on over the next line
      const last = list.items[list.items.length - 1];
      (last.sub && !gap ? last.sub.items[last.sub.items.length - 1] : last).lines.push(line);
      gap = false;
    } else {
      if (list) end();
      if (para && /^[a-z(]/.test(line)) para[para.length - 1] += ` ${line}`;
      else para = [...(para || []), line];
    }
  }
  end();
  return out;
}

// openSheet(view, {title, label, body}) -> {node, close()}. The page under it stays exactly where
// it is: nothing of it is drawn again, and no wheel, finger or key scrolls it while the sheet is
// up. A card in the middle of a wide window; up from the bottom, at full width, on a phone
// (lineage.css). Focus moves in and is kept in; the button, Escape and a press outside close it
// and put the focus back where it was.
//   title   what heads it (nodes); label   its name for a screen reader; body   what is read
//   onClose   called once it has closed, however it was closed
export function openSheet(view, { title, label: says, body, onClose = null }) {
  const opener = view.root.getRootNode().activeElement;
  const shut = el("button", { type: "button", class: "sheet-close", "aria-label": "Close" }, icon("x", 16));
  const text = el("div", { class: "sheet-body", tabindex: "0" }, body); // focusable, so a keyboard can scroll it
  const card = el("div", { class: "sheet", role: "dialog", "aria-modal": "true", "aria-label": says },
    el("div", { class: "sheet-head" }, el("div", { class: "sheet-title" }, title), shut), text);
  const node = el("div", { class: "sheet-overlay" }, card);
  const sheet = {
    node, open: true,
    close() {
      if (!sheet.open) return;
      sheet.open = false;
      node.remove();
      if (opener && opener.isConnected && typeof opener.focus === "function") opener.focus({ preventScroll: true });
      if (onClose) onClose();
    },
  };
  shut.addEventListener("click", () => sheet.close());
  // A press outside closes it: one that both began and ended outside, so words picked with the
  // mouse from inside it to beyond its edge don't.
  let outside = false;
  node.addEventListener("pointerdown", (event) => {
    outside = event.target === node;
  });
  node.addEventListener("click", (event) => {
    if (outside && event.target === node) sheet.close();
  });
  // The keys that would scroll the page scroll what is read.
  const far = () => ({ ArrowDown: 48, ArrowUp: -48, PageDown: text.clientHeight * 0.9, PageUp: -text.clientHeight * 0.9, " ": text.clientHeight * 0.9, End: text.scrollHeight, Home: -text.scrollHeight });
  node.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !event.defaultPrevented) {
      event.preventDefault();
      event.stopPropagation();
      sheet.close();
      return;
    }
    if (event.key in far() && !event.metaKey && !event.ctrlKey && !event.altKey && !(event.key === " " && event.target === shut)) {
      event.preventDefault();
      text.scrollTop += far()[event.key];
      return;
    }
    keepFocus(card, event);
  });
  // A wheel over the scrim, or over words that all fit, would turn the page behind.
  node.addEventListener("wheel", (event) => {
    if (!text.contains(event.target) || text.scrollHeight <= text.clientHeight) event.preventDefault();
  }, { passive: false });
  view.signal.addEventListener("abort", () => sheet.close(), { once: true });
  view.root.append(node);
  shut.focus({ preventScroll: true });
  return sheet;
}


// ---- "+3", "2 more": what a count stands for ----

// A phone's width, where a list opens as a sheet from the bottom (as lineage.css draws the sheet).
const narrow = () => window.matchMedia("(max-width: 640px)").matches;

// A small list beside the button that opened it, over the page: nothing of the page is drawn
// again, so it stays where it is. It follows its button when the page scrolls, and closes with
// Escape, a press outside, or its button gone from view.
function openPop(view, anchor, { label: says, body, onClose = null }) {
  const node = el("div", { class: "more-pop", role: "dialog", "aria-label": says, tabindex: "-1" }, body);
  const pop = {
    node, open: true,
    close({ focus = true } = {}) {
      if (!pop.open) return;
      pop.open = false;
      document.removeEventListener("pointerdown", outside, true);
      window.removeEventListener("scroll", place, true);
      window.removeEventListener("resize", place);
      node.remove();
      if (focus && anchor.isConnected) anchor.focus({ preventScroll: true });
      if (onClose) onClose();
    },
  };
  function place() {
    const at = anchor.getBoundingClientRect();
    if (!anchor.isConnected || at.bottom < 0 || at.top > window.innerHeight) {
      pop.close({ focus: false });
      return;
    }
    const box = node.getBoundingClientRect();
    const below = at.bottom + 6 + box.height <= window.innerHeight - 8 || at.top - 6 - box.height < 8;
    node.style.left = `${Math.round(Math.max(8, Math.min(at.left, window.innerWidth - box.width - 8)))}px`;
    node.style.top = `${Math.round(below ? at.bottom + 6 : at.top - 6 - box.height)}px`;
  }
  function outside(event) {
    const path = event.composedPath();
    if (!path.includes(node) && !path.includes(anchor)) pop.close({ focus: false });
  }
  node.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      event.preventDefault();
      event.stopPropagation();
      pop.close();
      return;
    }
    keepFocus(node, event);
  });
  view.root.append(node);
  // A button pressed while it is off the screen (by a screen reader, say) is brought on to it first.
  const at = anchor.getBoundingClientRect();
  if (at.bottom < 0 || at.top > window.innerHeight) anchor.scrollIntoView({ block: "center" });
  place();
  document.addEventListener("pointerdown", outside, true);
  window.addEventListener("scroll", place, true);
  window.addEventListener("resize", place);
  view.signal.addEventListener("abort", () => pop.close({ focus: false }), { once: true });
  (node.querySelector("a, button") || node).focus({ preventScroll: true });
  return pop;
}

// more(view, {text, says, title, items, right, className}) -> the button.
//   text    what it shows ("+3", "2 more");   says   what a screen reader hears
//   title   what heads the list ("3 more tables customer_id links to")
//   items   the things it stands for: a node is a link to it with its kind's tile, a string is words
//   right   (item) -> a word at the end of its row
export function more(view, { text, says, title, items, right = null, className = "" }) {
  const button = el("button", { type: "button", class: `more ${className}`.trim(), "aria-haspopup": "dialog", "aria-expanded": "false" }, text);
  button.setAttribute("aria-label", says);
  let shown = null;
  button.addEventListener("click", () => {
    if (shown) {
      shown.close();
      return;
    }
    const rows = el("ul", { class: "more-list" }, items.map((item) => el("li", { class: "more-row" },
      item && typeof item === "object" && item.id ? thing(view, item) : el("span", { class: "more-word" }, String(item && typeof item === "object" ? item.label || item.name : item)),
      right ? el("span", { class: "thing-right" }, right(item)) : null)));
    const done = () => {
      shown = null;
      button.setAttribute("aria-expanded", "false");
    };
    const opened = narrow() ? openSheet(view, { label: title, title: el("h2", { class: "sheet-plain" }, title), body: rows, onClose: done })
      : openPop(view, button, { label: title, body: [el("h3", { class: "more-title" }, title), rows], onClose: done });
    if (!opened.open) return; // it closed as it opened: nothing is shown, and the button says so
    shown = opened;
    button.setAttribute("aria-expanded", "true");
  });
  return button;
}

// ---- a file ----

// fileChip(view, path, says, open?) -> a button: the file's name. A press opens the file where ml
// dev can (`open()` asks it to), else copies its path.
export function fileChip(view, path, says, open = null, { whole = false, shown = null } = {}) {
  // whole: where no folders are written beside it; shown: the way to it from another file ("../orders.yml")
  const name = shown || (whole ? String(path) : String(path).split("/").pop());
  const can = Boolean(open && view.features.openFile);
  const button = el("button", { type: "button", class: "thing-file", title: `${says}: ${path}${can ? "" : " (press to copy the path)"}` }, icon("file", 13), el("span", {}, soft(name)));
  button.setAttribute("aria-label", `${says}: ${path}. ${can ? "Open the file" : "Copy the path"}`);
  button.addEventListener("click", async () => {
    const root = button.closest(".ml");
    if (!can) {
      copyText(root, String(path), "Path copied.");
      return;
    }
    try {
      await open();
    } catch (error) {
      if (error.code === "aborted") return;
      if (error.path) copyText(root, error.path, "No editor opened it. Path copied.");
      else toast(root, error.message);
    }
  });
  return button;
}

// sqlLinks(view, graph) -> where a name inside a ref() or a source() of some SQL leads (what
// metrics/calculation.js's sqlPart asks): the table's page; a source's first name, the raw tables
// that come in from it. Nothing for a name the project doesn't have, which then stays text.
export function sqlLinks(view, graph) {
  const systems = new Set([...graph.nodes.values()].filter((each) => each.kind === "source").map((each) => String(each.name).split(".")[0]));
  return (kind, names, at) => {
    if (kind === "source") {
      if (names.length === 2 && at === 0) return systems.has(names[0]) ? { href: tablesPath(view, { role: "source", search: `${names[0]}.` }), title: `The raw data from ${names[0]}` } : null;
      const raw = graph.nodes.get(`source.${names.join(".")}`);
      return raw ? { href: hrefOf(view, raw), title: label(raw) } : null;
    }
    if (at !== names.length - 1) return null; // ref('package', 'table'): the package has no page
    const table = ["model", "seed", "snapshot"].map((each) => graph.nodes.get(`${each}.${names[at]}`)).find(Boolean);
    return table ? { href: hrefOf(view, table), title: label(table) } : null;
  };
}

// ---- a name the project doesn't have ----

// lost(view, {kind, name, crumbs, list, near}) -> what a page says at an address that names
// nothing: "No table named X", the names the server thinks were meant, and the way to the list.
//   crumbs   [[text, href]…]: where the page would have been;   list   [text, href]: the list to go to
//   near     [[text, href]…]: the closest names
export function lost(view, { kind, name, crumbs = [], list, near = [] }) {
  return el("div", { class: "lin lost-page" },
    el("nav", { class: "crumbs", "aria-label": "Breadcrumb" }, crumbs.flatMap(([text, to], at) => [at ? icon("right", 12) : null, pageLink(view, to, text)]).filter(Boolean)),
    el("section", { class: "card lost-card", role: "alert" },
      el("h1", {}, `No ${kind} named `, el("span", { class: "mono" }, soft(String(name)))),
      el("p", { class: "lost-says" }, near.length ? ["Did you mean ", ...near.flatMap(([text, to], at) => [at ? (at === near.length - 1 ? " or " : ", ") : null, pageLink(view, to, text, { class: "catalog-link" })]).filter(Boolean), "?"]
        : `The project has no ${kind} of that name. It may have been renamed or removed.`),
      pageLink(view, list[1], list[0], { class: "plain lost-back" })));
}
