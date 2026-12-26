// Data, in ml dev's own frame (chrome "full"): one place for the tables the metrics are counted
// from, how they link, and what is sent out. Its tabs are three pages that keep their addresses:
//
//   Tables    /models          every table of the project, by its kind (../models/tables.js)
//   Lineage   /relationships   the project from raw data to dashboards, on shelves (../lineage/page.js)
//   Exports   /exports         the tables written for other tools (../exports.js), when the server has them
//
// Each of those pages draws dataHead() where its own title was. In a host's frame (chrome
// "embedded") they keep their own names and titles, and nothing here is used.

import { el } from "../dom.js";
import { isData, loadGraph } from "../lineage/graph.js";
import { allowed, pages } from "../registry.js";

export const DATA_TABS = [
  { path: "/models", label: "Tables" },
  { path: "/relationships", label: "Lineage" },
  { path: "/exports", label: "Exports" },
];
const INTRO = "The tables your metrics are counted from, how everything connects, and what you send out.";

// Whether this page draws Data's title and tabs: ml dev's own frame does, a host's doesn't.
export const inData = (view) => view.settings.chrome === "full" && !view.settings.embed;

// The tabs this build and this role have.
function tabsOf(view) {
  const served = pages().filter((page) => (!page.feature || view.features[page.feature]) && allowed(view, page.action));
  return DATA_TABS.filter((tab) => served.some((page) => page.path === tab.path));
}

// How many tables and exports there are, beside the tabs' names. Asked once for each build
// of each page, and left out when the server can't say.
const COUNTS = new WeakMap(); // the page's wrapper -> {built, found: Promise<{path: count}>}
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
    ask("/exports", (answer) => (Array.isArray(answer.exports) ? answer.exports.length : null)),
  ]).then(([tables, exports]) => ({ "/models": tables, "/exports": exports }));
  COUNTS.set(view.root, { built, found });
  return found;
}

// "Tables · Data", or "fct_orders · Tables · Data".
export function dataTitle(view, path, name = null) {
  const tab = DATA_TABS.find((each) => each.path === path);
  if (view.settings.chrome === "full") document.title = [name, tab && tab.label, "Data"].filter(Boolean).join(" · ");
}

// Data's title, its one line, and its tabs with `path`'s one lit: [head, tabs].
export function dataHead(view, path) {
  const { basePath } = view.settings;
  const tabs = tabsOf(view);
  const slots = new Map();
  const row = el("nav", { class: "line-tabs", "aria-label": "Data" }, tabs.map((tab) => {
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
    }, tab.label, count);
  }));
  counts(view, tabs).then((found) => {
    for (const [tabPath, slot] of slots) if (typeof found[tabPath] === "number") slot.textContent = found[tabPath].toLocaleString("en-US");
  });
  return [
    el("div", { class: "head data-head" }, el("div", { class: "head-text" }, el("h1", {}, "Data"), el("p", { class: "description" }, INTRO))),
    row,
  ];
}
