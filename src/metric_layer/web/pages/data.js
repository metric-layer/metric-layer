// Developers, in ml dev's own frame (chrome "full"): one place for how the project is built, from
// the raw data to the dashboards, the tables the metrics are counted from, and what is sent out.
// (The module, its helpers and the feature are still named for what the place was first called,
// Data.) Its tabs are pages that keep their addresses:
//
//   Overview  /relationships   the project from raw data to dashboards, on shelves (../lineage/page.js);
//                              the place opens here
//   Tables    /models          every table of the project, by its kind (../models/tables.js)
//   Exports   /exports         the tables written for other tools (../exports.js), when the server has them
//   Warehouse /warehouse       where all of it is built, as ml.yml says (./warehouse.js)
//
// Each of those pages draws dataHead() where its own title was. In a host's frame (chrome
// "embedded") they keep their own names and titles, and nothing here is used, unless the host
// turns the feature `data` on. Then the same pages draw there as they do here (Overview, the
// Tables list, a table's page, the lineage parts of a metric's page), under the same title and
// tabs, and the host's bar has Developers beside Metrics (ml.js). What a host cannot do stays off
// as its other features say: a file is not opened (features.openFile), and links are changed only
// where the host can propose (view.writes). The window's title stays the host's.

import { el } from "../dom.js";
import { fileLine, projectFile, sharedFile } from "../fileline.js";
import { isData, loadGraph } from "../lineage/graph.js";
import { allowed, pages } from "../registry.js";

export const PLACE = "Developers"; // what the place is called, wherever it is named
export const DATA_TABS = [
  { path: "/relationships", label: "Overview" },
  { path: "/models", label: "Tables" },
  { path: "/exports", label: "Exports" },
  { path: "/warehouse", label: "Warehouse" },
];
const INTRO = "How the project is built, from raw data to metrics & dashboards";

// ml dev's own frame: it has Developers in its sidebar.
export const ownFrame = (view) => view.settings.chrome === "full" && !view.settings.embed;
// A host's frame whose host turned the feature `data` on: {settings, features}, as a view has them.
export const hostData = (view) => view.settings.chrome !== "full" && !view.settings.embed && Boolean(view.features && view.features.data);
// Whether the pages of Developers draw as ml dev draws them, under its title and tabs: always in
// its own frame, and in a host's when the host asks for it.
export const inData = (view) => ownFrame(view) || hostData(view);
// The crumbs that lead to a table: "Developers > Tables". The place's own crumb opens its first
// tab, as the sidebar does; `to` is the Tables list.
export const dataCrumbs = (view, to) => [[PLACE, `${view.settings.basePath}${(tabsOf(view)[0] || DATA_TABS[1]).path}`], ["Tables", to]];

// The tabs this build and this role have.
function tabsOf(view) {
  const served = pages().filter((page) => (!page.feature || view.features[page.feature]) && allowed(view, page.action));
  return DATA_TABS.filter((tab) => served.some((page) => page.path === tab.path));
}

// How many tables and exports there are, beside the tabs' names. Asked once for each build
// of each page, and left out when the server can't say.
const COUNTS = new WeakMap(); // the page's wrapper -> {built, found: Promise<{path: count}>, last: {path: count}}
function counts(view, tabs) {
  const built = (view.project && view.project.builtAt) || null;
  const kept = COUNTS.get(view.root);
  if (kept && kept.built === built) return kept.found;
  const api = view.client(null); // not the shown page's signal: the answer outlives it
  const ask = (path, read) => (tabs.some((tab) => tab.path === path) ? api.get(path === "/models" ? "/models?limit=1" : path).then(read, () => null) : Promise.resolve(null));
  // The tables are counted as the Tables list counts "All tables" (models/tables.js): everything
  // in the project that holds rows, so the two numbers on that page are one. Without the lineage
  // (an older server), the tables the server lists.
  const listed = () => ask("/models", (answer) => (typeof answer.all === "number" ? answer.all : typeof answer.total === "number" ? answer.total : null));
  const counted = () => (tabs.some((tab) => tab.path === "/models")
    ? loadGraph(view).then((graph) => [...graph.nodes.values()].filter((node) => isData(node) && node.kind !== "source").length || listed(), listed)
    : Promise.resolve(null));
  const found = Promise.all([
    counted(),
    ask("/exports", (answer) => (Array.isArray(answer.exports) ? answer.exports : null)),
  ]).then(([tables, exports]) => ({ "/models": tables, "/exports": exports && exports.length,
    file: exports && sharedFile(exports.map((each) => each && each.file)), first: exports && exports[0] && exports[0].name }));
  // `last` is there at once for the next tab, so its counts never push the tabs along as they come in.
  const now = { built, found, last: kept ? kept.last : {} };
  found.then((counted_) => { now.last = counted_; });
  COUNTS.set(view.root, now);
  return found;
}

// "Tables · Developers", or "fct_orders · Tables · Developers". A host's window keeps its own title.
export function dataTitle(view, path, name = null) {
  const tab = DATA_TABS.find((each) => each.path === path);
  if (view.settings.chrome === "full") document.title = [name, tab && tab.label, PLACE].filter(Boolean).join(" · ");
}

// Where each tab comes from, over the title: Overview and Warehouse, ml.yml, which says what the
// project is made of and where it builds; Tables, the dbt project's folder; Exports, the file its saved queries are in. The line's room
// is kept while that is asked, so the title is in one place on all of them. A server that doesn't name
// the project's files (a host's) gets no line on any.
function fileSlot(view, path, found, asked) {
  if (!projectFile(view, "project")) return null;
  const folder = projectFile(view, "pipeline");
  const slot = el("div", { class: "file-slot" });
  const set = (line) => slot.replaceChildren(...[line].filter(Boolean));
  if (path === "/relationships") set(fileLine(view, projectFile(view, "project"), { says: "The file that says what the project is made of", open: { file: "project" } }));
  else if (path === "/warehouse") set(fileLine(view, projectFile(view, "project"), { says: "The file that says where the project builds", open: { file: "project" } }));
  else if (path === "/models") set(fileLine(view, folder, { says: "The folder the tables are made in" }));
  else {
    const say = ({ file, first }) => set(fileLine(view, file || folder, { says: "Where the exports are defined", open: { export: first } }));
    if (found.file) say(found);
    else asked.then(say);
  }
  return slot;
}

// The place's title, its one line, and its tabs with `path`'s one lit: [head, tabs].
export function dataHead(view, path) {
  const { basePath } = view.settings;
  const tabs = tabsOf(view);
  const slots = new Map();
  const row = el("nav", { class: "line-tabs", "aria-label": PLACE }, tabs.map((tab) => {
    const on = tab.path === path;
    const count = el("span", { class: "line-tab-count" });
    slots.set(tab.path, count);
    const to = `${basePath}${tab.path}`;
    return el("a", {
      href: to, class: `line-tab${on ? " on" : ""}`, ...(on ? { "aria-current": "page" } : {}),
      onclick: (event) => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        view.go(to);
      },
    }, el("span", { class: "line-tab-name", "data-name": tab.label }, tab.label), count, on ? el("span", { class: "line-tab-mark" }) : null);
  }));
  const say = (found) => {
    for (const [tabPath, slot] of slots) if (typeof found[tabPath] === "number") slot.textContent = found[tabPath].toLocaleString("en-US");
  };
  // Where they don't all fit, the row starts at the one that is lit. Only the row moves, never the page.
  requestAnimationFrame(() => {
    const on = row.querySelector(".on");
    if (on && row.scrollWidth > row.clientWidth) row.scrollLeft += on.getBoundingClientRect().right - row.getBoundingClientRect().right;
  });
  const asked = counts(view, tabs);
  say(COUNTS.get(view.root).last);
  asked.then(say);
  return [
    el("div", { class: "head data-head" }, el("div", { class: "head-text" }, fileSlot(view, path, COUNTS.get(view.root).last, asked), el("h1", {}, PLACE), el("p", { class: "description" }, INTRO))),
    row,
  ];
}
