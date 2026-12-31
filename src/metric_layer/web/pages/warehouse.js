// Developers > Warehouse: where the project builds, which is where every number is read from, and
// what is in it. ml.yml says which one it is, so nothing is picked or changed here: the file over the
// title opens it.
//
//   the warehouse     its name, its size, tables, rows and last build, and one bar of its rows by
//                     kind of table, in the kinds' colours: a press on a kind lists it in Tables
//   Largest tables    the eight with the most rows
//   Where it is       DuckDB: the file, and the file the ingested data is kept in. Snowflake: the
//                     account, the database, the schema, the warehouse and the role. dbt Cloud: the
//                     host and the environment
//
// The rows are the lineage graph's (GET /lineage), where the warehouse counted them; without them
// (Snowflake, an older build) the bar and the list are left out. A host shows the page when it turns
// the feature `warehouse` on, beside `data` (GET /warehouse). There a DuckDB file is the host's own,
// packed with each build, so it has no name.

import { errorCard, skeleton } from "../blocks/frame.js";
import { el } from "../dom.js";
import { icon } from "../icons.js";
import { GROUPS, groupOf, inProject, label, loadGraph, tablesPath } from "../lineage/graph.js";
import { lineageStyles, short, thing } from "../lineage/parts.js";
import { copyText } from "../logs.js";
import { registerPage } from "../registry.js";
import { ago, instantLabel } from "../shell.js";
import { dataHead, dataTitle, inData } from "./data.js";

const PATH = "/warehouse";
const NAMES = { account: "Account", database: "Database", schema: "Schema", warehouse: "Warehouse", role: "Role", host: "Host", environment_id: "Environment" };
const SAYS = {
  duckdb: "The project builds into this database, and every number is read from it.",
  snowflake: "The project builds into your Snowflake account, and every number is read from it.",
  dbt_cloud: "Metrics are read through dbt Cloud’s Semantic Layer.",
};

// 12,070,912 bytes -> "11.5 MB", in binary units as the server's own sentences count.
function size(bytes) {
  if (typeof bytes !== "number") return null;
  const units = ["KB", "MB", "GB", "TB"];
  let at = 0;
  let n = bytes / 1024;
  while (n >= 1024 && at < units.length - 1) { n /= 1024; at += 1; }
  return `${n >= 100 || at === 0 ? Math.max(1, Math.round(n)).toLocaleString("en-US") : (Math.round(n * 10) / 10).toLocaleString("en-US")} ${units[at]}`;
}

const KINDS = ["fact", "dimension", "predicted", "other", "step", "seed"]; // as the Tables list has them
const MOST = 8;

// A name with a button that copies it.
function name(text, says) {
  const copy = el("button", { type: "button", class: "about-copy", title: `Copy the ${says}`, "aria-label": `Copy the ${says} ${text}` }, icon("copy", 13));
  copy.addEventListener("click", () => copyText(copy.closest(".ml"), text, "Copied."));
  return el("span", { class: "about-name" }, el("span", { class: "mono" }, text), copy);
}

const figure = (value, caption, title = null) => el("div", { class: "wh-figure", ...(title ? { title } : {}) },
  el("dd", {}, value), el("dt", {}, caption));
const place = (caption, value, note = null) => el("div", { class: "wh-place" }, el("dt", {}, caption), el("dd", {}, value, note ? el("span", { class: "wh-from" }, note) : null));

// A link of this page's own: a plain press goes there without loading the page again.
function to(view, href, attrs, ...children) {
  const link = el("a", { href, ...attrs }, children);
  link.addEventListener("click", (event) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    view.go(href);
  });
  return link;
}

// The rows of the warehouse on one bar, a stretch for each kind of table, and what each stands for.
function rowsByKind(view, tables) {
  const kinds = KINDS.map((key) => ({ key, rows: tables.filter((node) => groupOf(node) === key).reduce((sum, node) => sum + node.rows, 0) }))
    .filter((kind) => kind.rows > 0).sort((a, b) => b.rows - a.rows);
  return el("div", { class: "wh-kinds" },
    el("div", { class: "wh-bar", "aria-hidden": "true" }, kinds.map((kind) => {
      const part = el("i", { class: `k-${kind.key}`, title: `${GROUPS[kind.key].many}: ${kind.rows.toLocaleString("en-US")} rows` });
      part.style.flexGrow = String(kind.rows);
      return part;
    })),
    el("ul", { class: "wh-legend" }, kinds.map((kind) => el("li", {}, to(view, tablesPath(view, { role: kind.key }), { class: `wh-kind k-${kind.key}`, title: GROUPS[kind.key].says },
      el("i", {}), GROUPS[kind.key].many, el("span", {}, `${short(kind.rows)} rows`))))));
}

function largest(view, tables, all) {
  const most = [...tables].sort((a, b) => b.rows - a.rows || label(a).localeCompare(label(b))).slice(0, MOST);
  return el("section", { class: "wh-card wh-largest", "aria-label": "Largest tables" },
    el("div", { class: "wh-head" }, el("h2", {}, "Largest tables"), all > most.length ? to(view, tablesPath(view), { class: "shelf-see" }, `See all ${all.toLocaleString("en-US")}`, icon("right", 11)) : null),
    el("ol", { class: "wh-rows" }, most.map((node) => {
      const bar = el("i", { class: `k-${groupOf(node)}` });
      bar.style.width = `${Math.max(0.5, (node.rows / most[0].rows) * 100)}%`;
      return el("li", {}, thing(view, node), el("span", { class: "wh-track", "aria-hidden": "true" }, bar), el("span", { class: "wh-count", title: `${node.rows.toLocaleString("en-US")} rows` }, short(node.rows)));
    })));
}

async function renderWarehouse(main, view) {
  dataTitle(view, PATH);
  const head = () => (inData(view) ? dataHead(view, PATH) : [el("div", { class: "head" }, el("h1", {}, "Warehouse"))]);
  view.loading(() => [...head(), skeleton()]);
  let found;
  let graph;
  try {
    [found, graph] = await Promise.all([view.api.get(PATH), loadGraph(view).catch(() => null), lineageStyles(main)]);
  } catch (error) {
    if (error.code === "aborted" || view.stale()) return;
    main.replaceChildren(...head(), errorCard(error, view));
    return;
  }
  if (view.stale()) return;

  const all = graph ? [...graph.nodes.values()].filter(inProject) : []; // as the tab beside this one counts them
  const counted = all.filter((node) => typeof node.rows === "number");
  const rows = counted.reduce((sum, node) => sum + node.rows, 0);
  const figures = [
    size(found.bytes) ? figure(size(found.bytes), "Size") : null,
    all.length ? figure(all.length.toLocaleString("en-US"), all.length === 1 ? "Table" : "Tables") : null,
    rows ? figure(short(rows), "Rows", `About ${rows.toLocaleString("en-US")} rows`) : null,
    found.builtAt ? figure(ago(found.builtAt), "Last built", instantLabel(found.builtAt, (view.project || {}).timezone)) : null,
  ].filter(Boolean);

  const line = el("dl", { class: `wh-figures${figures.length === 4 ? " is-four" : ""}` }, figures);
  line.style.setProperty("--before", String(Math.max(1, figures.length - 1)));

  const said = (each) => NAMES[each.name] || each.name;
  const places = [
    found.file ? place("Database", name(found.file, "file")) : null,
    found.type === "duckdb" && !found.file ? place("Kept", "With each build") : null,
    found.raw ? place("Ingested data", name(found.raw.file, "file"), size(found.raw.bytes)) : null,
    ...found.settings.map((each) => place(said(each), name(each.value, said(each).toLowerCase()), each.from && each.from !== "ml.yml" && each.from !== "default" ? `from ${each.from}` : null)),
    found.target === "local" ? null : place("Target", el("span", { class: "mono" }, found.target)),
    place(found.chosenBy === "ml.yml" ? "Set in" : "Set by", el("span", { class: "mono" }, found.chosenBy)),
  ].filter(Boolean);

  main.replaceChildren(...head(), el("div", { class: "wh" },
    el("section", { class: "wh-card", "aria-label": found.label },
      el("div", { class: "thing-hero" }, el("span", { class: "kind-tile filled", "aria-hidden": "true" }, icon("database", 16)),
        el("div", { class: "thing-hero-text" }, el("h2", {}, found.label), el("p", {}, SAYS[found.type] || SAYS.duckdb))),
      figures.length ? line : null,
      rows ? rowsByKind(view, counted) : null),
    el("div", { class: "wh-below" },
      rows ? largest(view, counted, all.length) : null,
      el("section", { class: "wh-card", "aria-label": "Where it is" }, el("div", { class: "wh-head" }, el("h2", {}, "Where it is")), el("dl", { class: "wh-places" }, places)))));
}

registerPage({ path: PATH, title: "Warehouse", nav: true, action: "explore", feature: "warehouse", render: renderWarehouse });
