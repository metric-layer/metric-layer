// The page of one thing that holds rows, in ml dev's own frame: a fact, a dimension, another
// table, a step, a seed, a raw table or a model (a prediction made in Python, a forecast). A table
// of the project is at /models/{name} (../models/card.js asks for its columns and calls this); a
// raw table and a model have no page elsewhere, so theirs is Overview's address with them in focus
// (/relationships?focus=source.shop.orders, page.js).
//
// Top to bottom, the same for every kind:
//
//   its file        over its name, as on every page (../fileline.js): its folders, each a link to
//                   the Tables list on that folder, and its file: a press opens it, or copies its path
//   what it is      its tile in its kind's colour, its name, its kind, Predicted when it is, and
//                   the first paragraph of what the project says of it (two lines; "Show all of it"
//                   opens the whole of it in a sheet over the page). Where the project says
//                   nothing, "No description yet", and what its kind means. Then a strip of
//                   facts between two hairlines, a small caption over each:
//                     what it is     Type (Table, View, Incremental table…), each setting the
//                                    project set for it under its own caption, and its rows
//                     where it is    In the warehouse (its full name, with a button that copies
//                                    it), Described in (the file that describes it)
//   where it sits   the line of stops with this thing in the middle: how much is Upstream of it and
//                   how much Downstream; each number opens the list, nearest first (parts.js's
//                   strip). A thing with nothing around it says so in a sentence
//   How it's made   a sentence, `name = input + input + 3 more`, one way back to the raw data in
//                   one line, and the SQL, folded: the names in its ref() and source() are links
//   shelves         Metrics (the ones defined on it, simple ones first), Group by (the tables it
//                   joins), Groups the numbers of (the tables that join it), Downstream models
//                   (the tables built straight from it), Shown on (dashboards)
//   Columns         how many, then each with its type, grouped by what it is for: the key, links
//                   to other tables, dates, what you group by, the other columns. A column's row
//                   opens in place: all of its description, every table it links to and every
//                   metric that counts it
//   folded          Joins (column to column, and the way to edit them), Semantic model (its name,
//                   key and entities, and why the table is a fact or a dimension), then what other
//                   modules add (registerModelSection)
//
// A count that stands for things not shown ("+2", "+ 10 more") opens them as a small list
// (parts.js's more). A name of a table, a metric, a folder or a file is a link to it wherever it is
// written (a column has no page: its name opens its row). What the reader opened is kept with the
// history entry, so Back returns to the page as it was left.

import { el, steadily } from "../dom.js";
import { fileLine } from "../fileline.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { copyText } from "../logs.js";
import { sqlPart } from "../metrics/calculation.js";
import { drawn, num, pageLink, predictedLabel } from "../metrics/tiles.js";
import { dataCrumbs, dataTitle } from "../pages/data.js";
import { metricsUsing } from "../models/columns.js";
import { kindOf } from "../models/types.js";
import { GROUPS, built, byBuilt, children, folderTree, groupOf, hrefOf, inputs, isData, isTable, joinsIn, joinsOut, kindSays, kindWord, label, pretty, reach, simpleFirst, soft, systemOf, tablesPath, tidy } from "./graph.js";
import { allButton, codeLinks, fileChip, filterBox, has, inline, kept, more, openSheet, prose, scard, shelf, short, some, sqlLinks, strip, thing, tile, wayback } from "./parts.js";

// What the object is in the warehouse, and what that means in a sentence (the pill's hover).
const TYPES = {
  table: ["Table", "Each run builds the whole table again"],
  view: ["View", "A saved query, worked out each time it is read"],
  incremental: ["Incremental table", "Each run adds or changes rows instead of rebuilding the table"],
  dynamic_table: ["Dynamic table", "The warehouse keeps it up to date by itself, within its target lag"],
  materialized_view: ["Materialized view", "A view the warehouse stores and keeps up to date"],
  snapshot: ["Snapshot", "Keeps how each row looked over time: a change adds a new version of the row"],
  seed: ["Seed", "A CSV file kept in the project and loaded as a table"],
  ephemeral: ["Ephemeral", "Never stored: worked out inside the tables that read it"],
  external: ["External table", "Written to a file outside the warehouse"],
  python: ["Python model", "A Python file of the project writes it"],
  forecast: ["Forecast", "A metric predicted ahead"],
  source: ["Raw table", "Loaded into the warehouse from outside the project"],
};
TYPES.model = TYPES.view; // dbt keeps a model as a view when nothing says otherwise
// dbt's names for the settings, as people say them; the rest read as they are, without the _.
const SETTING = { incremental_strategy: "strategy", snowflake_warehouse: "warehouse" };
const KINDS = { many_to_one: "many to one", one_to_many: "one to many", one_to_one: "one to one", many_to_many: "many to many" };
const kindText = (kind) => KINDS[kind] || String(kind || "").replace(/_/g, " ");
const list = (value) => (Array.isArray(value) ? value : []);
const sameName = (a, b) => String(a ?? "").toLowerCase() === String(b ?? "").toLowerCase();
const bare = (text) => String(text ?? "").toLowerCase().replace(/[^a-z0-9]+/g, "");
// "warehouse"."main"."dim_channels" as people say it: warehouse.main.dim_channels.
const said = (relation) => String(relation || "").replace(/"([^"]+)"/g, "$1");
// What a project wrote, on one line: its line breaks are spaces; its `code` and **bold** stay, for inline() to draw.
const tidyMarks = (text) => String(text || "").replace(/\s+/g, " ").trim();
let made = 0;

// ---- what it is and where it is: a strip of facts under the description, a caption over each ----

// What kind of object it is: [its name, what that means].
function typeOf(node, model) {
  const key = ["python", "forecast", "source"].includes(node.kind) ? node.kind
    : String((model ? model.materialized : node.materialized) || node.kind || "").toLowerCase();
  return TYPES[key] || (key ? [pretty(key), ""] : null);
}

// One fact: a small caption over its value. A value too long for half a phone's width (some 20
// letters of code) takes the whole line there.
function fact(caption, value, attrs = {}) {
  const says = el("dd", attrs, value);
  return el("div", { class: `about-cell${says.textContent.length > 20 ? " is-long" : ""}` }, el("dt", {}, caption), says);
}

// What the developer typed, in the font of code. A list (cluster by, tags) shows its first two;
// "+N" opens the rest.
function typed(view, name, values) {
  const rest = values.slice(2);
  return [el("code", { title: values.join(", ") }, values.slice(0, 2).join(", ")),
    rest.length ? more(view, { text: `+${num(rest.length)}`, className: "col-more", items: rest, title: `${name}: ${num(rest.length)} more`,
      says: `${num(rest.length)} more of ${name}: show ${rest.length === 1 ? "it" : "them"}` }) : null];
}

// The settings the project set for how it is kept, each under its own caption (GET /models/{name}'s
// config: defaults nobody set aren't in it).
function settings(view, model) {
  const config = model && model.config && typeof model.config === "object" ? model.config : {};
  return Object.entries(config).map(([key, value]) => {
    const name = SETTING[key] || key.replace(/_/g, " ");
    const caption = name.charAt(0).toUpperCase() + name.slice(1);
    if (typeof value === "boolean") return fact(caption, value ? "Yes" : "No");
    return fact(caption, typed(view, name, (Array.isArray(value) ? value : [value]).map((each) => (each && typeof each === "object" ? String(each.field || JSON.stringify(each)) : String(each)))));
  });
}

// A file as it is reached from the folder of the file beside it: its name alone when the two are
// in one folder, else the shortest way there ("../marts/orders.yml"); its whole path where
// climbing out would be the longer way to write it.
function nearPath(path, beside) {
  if (!beside) return String(path);
  const to = String(path).split("/");
  const from = String(beside).split("/").slice(0, -1);
  let same = 0;
  while (same < from.length && same < to.length - 1 && from[same] === to[same]) same += 1;
  const way = [...from.slice(same).map(() => ".."), ...to.slice(same)];
  return (way.length <= to.length ? way : to).join("/");
}

// The file a thing is made in (a table's SQL, a seed's CSV, the file that names a raw table).
const fileOf = (node, model) => (model ? model.file || model.sqlFile : node.file) || null;

// Where a folder of the project leads: the tables of the project kept in it, or for a raw table the
// raw tables named in it. Null for a folder that holds no table of any kind: it has nothing to open.
function folderLink(view, graph, node) {
  const tree = folderTree(graph);
  return (to, name, attrs = {}) => {
    const held = tree.byPath.get(to);
    if (!held) return null;
    const raw = groupOf(node) === "source" || !held.count;
    return pageLink(view, tablesPath(view, raw ? { role: "source", folder: to } : { folder: to }), soft(name), { title: `The ${raw ? "raw tables named" : "tables"} in ${to}`, ...attrs });
  };
}

// Its file, over its name, as on every page: the folders are links to what is kept in them.
function whereLine(view, graph, node, model) {
  const group = groupOf(node);
  return fileLine(view, fileOf(node, model), {
    says: group === "seed" ? "The CSV file it is loaded from" : group === "source" ? "The file that names it" : group === "predicted" ? "The file that predicts it" : "The file that makes it",
    open: model ? () => view.client(view.signal).post(`/models/${encodeURIComponent(model.name)}/open`, {}) : null,
    place: folderLink(view, graph, node),
  });
}

function about(view, graph, node, model) {
  const type = typeOf(node, model);
  const relation = (model && model.relation) || node.relation || null;
  const rowsAbout = model && typeof model.rowsAbout === "number" ? model.rowsAbout : typeof node.rows === "number" ? node.rows : null;
  const api = () => view.client(view.signal);
  const linked = folderLink(view, graph, node);
  // A file kept elsewhere in the project: its folders, each a link to what is kept in it, then the file.
  const place = (path, chip) => el("span", { class: "about-path" },
    String(path).split("/").slice(0, -1).flatMap((name, at, all) => {
      const to = all.slice(0, at + 1).join("/");
      return [linked(to, name, { class: "about-crumb" }) || el("span", { class: "about-crumb" }, soft(name)), icon("right", 11)];
    }), chip);
  const copy = relation ? el("button", { type: "button", class: "about-copy", title: "Copy the name" }, icon("copy", 13)) : null;
  if (copy) {
    copy.setAttribute("aria-label", `Copy the name ${said(relation)}`);
    copy.addEventListener("click", () => copyText(copy.closest(".ml"), said(relation), "Name copied."));
  }
  const defined = list(model && model.metricsDefined);
  const tags = list(model && model.tags).map(String);
  // What it is: its type, each setting that is set, and its rows where they are counted.
  const what = [
    type ? fact("Type", type[0], { class: "about-type", ...(type[1] ? { title: type[1] } : {}) }) : null,
    ...settings(view, model),
    model && model.group ? fact("Group", typed(view, "group", [String(model.group)])) : null,
    tags.length ? fact("Tags", typed(view, "tags", tags)) : null,
    rowsAbout !== null ? fact("Rows", `About ${short(rowsAbout)}`) : null,
  ].filter(Boolean);
  // Where it is: its name in the warehouse, and the file that describes it, written from the folder
  // of the file over the title so the long path is there once.
  const where = [
    relation ? fact("In the warehouse", el("span", { class: "about-name" }, el("span", { class: "mono" }, soft(said(relation))), copy)) : null,
    model && model.yamlFile ? fact("Described in", fileChip(view, model.yamlFile, "The file that describes it",
      () => api().post(`/models/${encodeURIComponent(model.name)}/open`, { file: "yaml" }), { shown: nearPath(model.yamlFile, fileOf(node, model)) })) : null,
    // The Python file that predicts it is kept elsewhere in the project: under its own folders.
    model && model.madeBy ? fact("Predicted by", place(model.madeBy, fileChip(view, model.madeBy, "The Python file that predicts it",
      defined[0] ? () => api().post("/open", { made: defined[0].name }) : null))) : null,
  ].filter(Boolean);
  const lines = [[what, "is-what", "What it is"], [where, "is-where", "Where it is"]].filter(([cells]) => cells.length);
  return lines.length ? el("div", { class: "about" }, lines.map(([cells, kind, says]) => el("dl", { class: `about-line ${kind}`, "aria-label": says }, cells))) : null;
}

// The first paragraph of what a project wrote: up to the first blank line, heading or list.
function firstPart(written) {
  const title = (line) => /^#+\s/.test(line) || /^(?:\*\*|__)[^*_]+?:?(?:\*\*|__):?$/.test(line);
  const item = /^([-*•]|\d+[.)])\s+/;
  const lines = [];
  for (const raw of String(written || "").replace(/\r/g, "").split("\n")) {
    const line = raw.trim();
    if (!line || title(line)) {
      if (lines.length) break;
      continue;
    }
    if (item.test(line) && lines.length) break;
    lines.push(line.replace(item, ""));
    if (item.test(line)) break;
  }
  return tidy(lines.join(" "));
}

// ---- a row that opens, as a metric's page folds its rows ----
// `memo` (parts.js's kept) remembers that it is open, so Back returns to it open.
function fold(title, summary, body, page, memo = null) {
  const id = `thing-fold-${++made}`;
  const content = el("div", { class: "fold-body", id, role: "region", "aria-label": title });
  content.hidden = true;
  const head = el("button", { type: "button", class: "fold-head", "aria-expanded": "false", "aria-controls": id },
    el("span", { class: "fold-title" }, title), el("span", { class: "fold-sum" }, summary), icon("chevron", 16));
  let filled = false;
  const node = el("div", { class: "fold" }, el("h2", { class: "fold-heading" }, head), content);
  const set = (open) => {
    if (open && !filled) {
      filled = true;
      content.append(...[body()].flat(3).filter(Boolean));
    }
    content.hidden = !open;
    head.setAttribute("aria-expanded", String(open));
  };
  head.addEventListener("click", () => {
    const open = content.hidden;
    if (memo) memo.set(open || null);
    steadily(node, page, () => set(open), head);
  });
  if (memo && memo.get()) set(true);
  return node;
}

// ---- How it's made: the sentence ----
function madeLine(view, graph, node, sql = false) {
  const group = groupOf(node);
  const from = inputs(graph, node.id);
  const line = el("p", { class: "made-line" });
  const subject = () => el("span", { class: "made-subject" }, soft(label(node)));
  const word = (text) => el("span", { class: "made-op" }, text);
  if (group === "source") {
    line.append(subject(), word("comes in as it is from"),
      pageLink(view, tablesPath(view, { role: "source", search: `${systemOf(node)}.` }), systemOf(node), { class: "made-code", title: `The raw data from ${systemOf(node)}` }));
    return line;
  }
  if (!from.length) {
    line.append(subject(), word(group === "seed" ? "is a CSV file kept in the project" : group === "predicted" ? "reads no table of the project"
      : sql ? "is made by its SQL alone: it reads no other table of the project" : "reads no other table of the project"));
    return line;
  }
  const shown = from.slice(0, 4);
  const rest = from.slice(4);
  line.append(...[subject(), word("="), ...shown.flatMap((each, at) => [at ? word("+") : null, thing(view, each, { boxed: true })]),
    rest.length ? more(view, { text: `+ ${num(rest.length)} more`, className: "made-more", items: rest, right: (each) => kindWord(each),
      says: `${num(rest.length)} more upstream: show ${rest.length === 1 ? "it" : "them"}`, title: `${num(rest.length)} more upstream of ${label(node)}` }) : null].filter(Boolean));
  return line;
}

// ---- Columns: grouped by what each is for ----
function columnsCard(view, graph, node, model, page) {
  const named = codeLinks(view, graph, node.id); // a table named in a column's description is a link to it
  const columns = list(model && model.columns);
  const card = el("section", { class: "card cols-card", "aria-label": "Columns" });
  // Its title with how many beside it, as a shelf has its number.
  const title = el("div", { class: "card-titles" }, el("h2", {}, "Columns"), columns.length ? el("span", { class: "shelf-count" }, num(columns.length)) : null);
  if (!columns.length) {
    card.append(el("div", { class: "card-head" }, title), el("p", { class: "cols-none" }, node.kind === "source" ? "Raw data comes in as it is: its columns aren't described in the project."
      : groupOf(node) === "predicted" ? "What it writes is read by the tables built on it." : "Its columns aren't known yet. Run ml build."));
    return card;
  }
  const entities = list(model.entities);
  const dimensions = list(model.dimensions);
  const defined = list(model.metricsDefined);
  const out = list(model.links && model.links.out);
  const entityOf = (column) => (column.entity ? entities.find((each) => each.name === column.entity && sameName(each.column, column.name)) || entities.find((each) => each.name === column.entity) || { name: column.entity, type: "primary" } : null);
  const dimensionOf = (column) => {
    if (!column.dimension) return null;
    const name = String(column.dimension);
    return dimensions.find((each) => each.name === name) || dimensions.find((each) => String(each.name).endsWith(`__${name}`)) || { name, label: null, type: null };
  };
  // The tables a column points to: the joins the graph holds from it, the one its name says first
  // (customer_id: customers before customer_orders); else the table its entity belongs to.
  const targets = (column) => {
    const stem = bare(String(column.name).replace(/_(id|key|slug|code|sk)$/i, ""));
    const near = (each) => (bare(each.name) === stem || bare(each.name) === `${stem}s` ? 0 : stem && bare(each.name).includes(stem) ? 1 : 2);
    const joined = joinsOut(graph, node.id).filter((each) => sameName(each.column, column.name)).map((each) => graph.nodes.get(each.to)).filter(Boolean);
    if (joined.length) return [...new Set(joined)].sort((a, b) => near(a) - near(b) || String(a.name).length - String(b.name).length);
    const entity = entityOf(column);
    if (!entity || entity.type !== "foreign") return [];
    const name = (out.find((each) => each.entity === entity.name) || {}).to;
    return [name ? ["model", "seed", "snapshot"].map((kind) => graph.nodes.get(`${kind}.${name}`)).find(Boolean) || { name } : { name: entity.name }];
  };
  // The metrics counted straight from a column are on its row, not a group of their own: the
  // Metrics shelf lists them.
  const counted = new Map(columns.map((column) => [column.name, metricsUsing(defined, column.name)]).filter(([, users]) => users.length));
  const REST = "Other columns";
  const dated = (column) => (dimensionOf(column) || {}).type === "time" || ["clock", "calendar"].includes(kindOf(column.type).glyph);
  const groups = [
    ["Key", (column) => { const entity = entityOf(column); return Boolean(entity && entity.type !== "foreign"); }],
    ["Links to other tables", (column) => Boolean(targets(column).length)],
    ["Dates", dated],
    ["Group by", (column) => Boolean(column.dimension)],
    [REST, () => true],
  ];
  const placed = new Set();
  const sorted = groups.map(([name, test]) => [name, columns.filter((column) => !placed.has(column.name) && test(column) && placed.add(column.name))]).filter(([, found]) => found.length);
  // A column's type, in one place for every column: after its name. One whose type nobody knows
  // (the table isn't built yet) has none, and a plain mark where the drawing would be.
  const typeWord = (column) => (column.type ? el("span", { class: "col-word", title: kindOf(column.type).says || "" }, String(column.type).toLowerCase().replace(/^timestamp with time zone$/, "timestamptz")) : null);
  // What is open is kept with the history entry: the groups shown whole, the rows, the search.
  const memo = kept(view, "columns");
  const was = memo.get() || {};
  const opened = new Set(list(was.groups)); // the groups shown whole
  const rowsOpen = new Set(list(was.rows)); // the rows opened
  let want = String(was.want || "");
  const remember = () => memo.set(opened.size || rowsOpen.size || want ? { groups: [...opened], rows: [...rowsOpen], want } : null);
  const row = (column) => {
    const entity = entityOf(column);
    const to = targets(column);
    const users = counted.get(column.name) || [];
    const used = (each) => graph.nodes.get(`metric.${each.name}`) || each.label || each.name;
    // "+2": the ones there was no room for, as a list that opens.
    const others = (items, title) => more(view, { text: `+${num(items.length)}`, className: "col-more", items, title, says: `${title}: show ${items.length === 1 ? "it" : "them"}` });
    const dimension = dimensionOf(column);
    const glyph = entity && entity.type !== "foreign" ? "key" : kindOf(column.type).glyph || (dated(column) ? "calendar" : null);
    const grouped = dimension && dimension.label && bare(dimension.label) !== bare(column.name) ? `Group by ${dimension.label}` : "";
    const says = column.description || grouped;
    const metric = (each) => {
      const found = graph.nodes.get(`metric.${each.name}`);
      return found ? thing(view, found, { size: 18 }) : el("span", {}, each.label || each.name);
    };
    // What it is for: the table it links to, and the metrics that count it (a column can be both).
    const linked = to.length ? [el("span", { class: "sr" }, "Links to "), icon("arrow", 12), to[0].id ? thing(view, to[0], { size: 18 }) : el("span", {}, to[0].name),
      to.length > 1 ? others(to.slice(1).map((each) => (each.id ? each : each.name)), `${plural(to.length - 1, "more table")} ${column.name} links to`) : null] : [];
    const most = to.length ? 1 : 2;
    const counts = users.length ? [el("span", { class: "sr" }, to.length ? ", counted by " : "Counted by "), ...users.slice(0, most).map(metric),
      users.length > most ? others(users.slice(most).map(used), `${plural(users.length - most, "more metric")} counted from ${column.name}`) : null] : [];
    // The row opens in place, on its name or anywhere on it that is not a link: all of what the
    // project says of the column, every table it links to and every metric that counts it. A
    // column has no page of its own, so its name is the button that opens its row.
    const id = `col-${++made}`;
    const name = el("button", { type: "button", class: "col-name", "aria-expanded": "false", "aria-controls": id, title: column.name }, el("span", {}, soft(column.name)), icon("right", 11));
    const all = (title, things) => (things.length ? el("div", { class: "col-open-row" }, el("span", { class: "col-open-key" }, title), el("div", { class: "col-open-things" }, things)) : null);
    const detail = () => el("div", { class: "col-open", id, role: "group", "aria-label": `About the column ${column.name}` }, ...[
      el("p", { class: "col-open-says" }, column.description ? inline(tidyMarks(column.description), named) : el("span", { class: "no-desc" }, "No description yet")),
      all("Group by", dimension ? [el("span", {}, dimension.label || pretty(dimension.name)), dimension.label && bare(dimension.label) !== bare(dimension.name) ? el("span", { class: "mono muted" }, dimension.name) : null] : []),
      all(to.length === 1 ? "Links to" : `Links to ${num(to.length)} tables`, to.map((each) => (each.id ? thing(view, each, { size: 18 }) : el("span", {}, each.name)))),
      all(users.length === 1 ? "Counted by" : `Counted by ${num(users.length)} metrics`, users.map(metric)),
    ].filter(Boolean));
    const made_ = el("li", { class: "col-row" },
      el("span", { class: "col-type", ...(glyph === "key" ? { title: "The column that names one row" } : kindOf(column.type).says ? { title: kindOf(column.type).says } : {}) },
        glyph ? icon(glyph, 14) : el("i", { class: "col-blank", "aria-hidden": "true" })),
      el("span", { class: "col-id" }, name, typeWord(column)),
      el("span", { class: "col-says" }, says ? inline(tidyMarks(says), named) : null),
      el("span", { class: `col-use${to.length || users.length ? " is-link" : ""}` }, [...linked, ...counts]));
    const set = (open) => {
      made_.classList.toggle("is-open", open);
      name.setAttribute("aria-expanded", String(open));
      name.lastChild.replaceWith(icon(open ? "chevron" : "right", 11));
      made_.querySelector(".col-open")?.remove();
      if (open) made_.append(detail());
    };
    made_.addEventListener("click", (event) => {
      const hit = event.target.closest("a, button");
      if ((hit && hit !== name) || event.target.closest(".col-open") || (!hit && String(window.getSelection() || ""))) return;
      const open = !rowsOpen.has(column.name);
      if (open) rowsOpen.add(column.name);
      else rowsOpen.delete(column.name);
      remember();
      steadily(made_, page, () => set(open), name);
    });
    if (rowsOpen.has(column.name)) set(true);
    return made_;
  };
  const body = el("div", {});
  const buttons = new Map(); // a group's name -> its "Show all" and "Show fewer", the same button all along
  const draw = () => {
    const parts = sorted.map(([name, found]) => {
      const hits = want ? found.filter((column) => has(column.name, want) || has(column.description, want)) : found;
      if (!hits.length) return null;
      const folds = !want && hits.length > 8;
      const limit = !folds || opened.has(name) ? hits.length : 6;
      if (folds && !buttons.has(name)) {
        const button = allButton(hits.length, name);
        button.node.addEventListener("click", () => {
          const all = !opened.has(name);
          if (all) opened.add(name);
          else opened.delete(name);
          remember();
          steadily(body, page, draw, all ? null : button.node);
        });
        buttons.set(name, button);
      }
      if (folds) buttons.get(name).set(opened.has(name));
      // each group says how many columns it has ("Dates 3 columns"); the last one's name says they are columns
      return el("div", { class: "cols-group" }, el("h3", { class: "cols-title" }, name, el("small", {}, name === REST ? num(hits.length) : plural(hits.length, "column"))),
        el("ul", { class: "cols-list" }, hits.slice(0, limit).map(row)), folds ? buttons.get(name).node : null);
    }).filter(Boolean);
    body.replaceChildren(...(parts.length ? parts : [el("p", { class: "cols-none" }, `No column matches "${want}".`)]));
  };
  const filter = columns.length > 12 ? filterBox("Find a column", (text) => {
    want = text;
    remember();
    steadily(body, page, draw);
  }) : null;
  if (filter) filter.input.value = want;
  card.append(el("div", { class: "card-head" }, title, filter), body);
  draw();
  return card;
}

// ---- the shelves: what it connects to ----
function shelves(view, graph, node, model, page) {
  const kids = children(graph, node.id).map((id) => graph.nodes.get(id));
  // The metrics defined on it: the ones counted straight from it, and for a table of the project
  // the ones the server says its data makes (a ratio of two of its own). Simple ones first.
  const defined = list(model && model.metricsDefined).map((each) => graph.nodes.get(`metric.${each.name}`)).filter(Boolean);
  const metrics = simpleFirst(graph, [...new Set([...defined, ...kids.filter((each) => each.kind === "metric")])]);
  const tables = byBuilt(graph, kids.filter(isData));
  const out = joinsOut(graph, node.id);
  const into = joinsIn(graph, node.id);
  const boards = reach(graph, node.id, "down").map((id) => graph.nodes.get(id)).filter((each) => each.kind === "dashboard");
  const by = (link) => [el("span", { class: "mono" }, `by ${link.column}`)];
  const from = [...new Set(into.map((link) => link.from))].map((id) => graph.nodes.get(id));
  // The tables it joins are what its numbers are grouped by; with no metric of its own it has no
  // numbers, and the shelf says only what it is: the tables it joins to.
  const found = [
    shelf(page, "Metrics", `${num(metrics.length)} defined on this ${isTable(node) ? "table" : "one"}`, metrics, (each) => scard(view, graph, each, [built(graph, each.id) ? el("span", {}, `${num(built(graph, each.id))} downstream`) : null].filter(Boolean)), { view }),
    shelf(page, metrics.length ? "Group by" : "Joins to", metrics.length ? `${plural(out.length, "table")} it joins, so its numbers can be grouped by ${out.length === 1 ? "it" : "them"}` : plural(out.length, "table"),
      out, (link) => scard(view, graph, graph.nodes.get(link.to), by(link)), { view, named: (link) => `${label(graph.nodes.get(link.to))} ${link.column}` }),
    shelf(page, "Groups the numbers of", `${plural(from.length, "table")} that ${from.length === 1 ? "joins" : "join"} it`, byBuilt(graph, from), (each) => scard(view, graph, each), { view }),
    shelf(page, "Downstream models", `${num(tables.length)} built straight from it`, tables, (each) => scard(view, graph, each), { view }),
    shelf(page, "Shown on", plural(boards.length, "dashboard"), boards, (each) => scard(view, graph, each), { view }),
  ].filter(Boolean);
  return found.length ? el("div", { class: "shelves" }, found) : null;
}

// ---- the folded rows ----
function folds(view, graph, node, model, page, why = "") {
  const { basePath } = view.settings;
  const group = groupOf(node);
  const out = joinsOut(graph, node.id);
  const into = joinsIn(graph, node.id);
  const parts = [];

  // Joins, column to column, and the way to change them (the forms stay a page away).
  const canEdit = Boolean(view.writes && isTable(node) && ["fact", "dimension", "other"].includes(group));
  if (out.length || into.length || canEdit) {
    const names = [...out.map((link) => label(graph.nodes.get(link.to))), ...into.map((link) => label(graph.nodes.get(link.from)))];
    parts.push(fold("Joins", names.length ? `${some([...new Set(names)])} · column to column` : "It joins no other table yet", () => {
      const row = (link, other, text) => el("li", { class: "thing-row is-join" }, thing(view, other), el("span", { class: "thing-why mono" }, text), el("span", { class: "thing-right" }, kindText(link.kind)));
      const edit = canEdit ? pageLink(view, `${basePath}/relationships?edit=1&table=${encodeURIComponent(node.name)}`, "Edit links", { class: "plain small" }) : null;
      return [
        out.length || into.length ? el("ul", { class: "thing-rows" },
          out.map((link) => row(link, graph.nodes.get(link.to), `${link.column} → ${link.key}`)),
          into.map((link) => row(link, graph.nodes.get(link.from), `${link.column} → ${link.key} here`))) : el("p", { class: "thing-none" }, "It joins no other table, and none joins it."),
        edit ? el("div", { class: "fold-tools" }, edit) : null,
      ];
    }, page, kept(view, "fold Joins")));
  }

  // The semantic model: its name, its key and entities, and why the table is a fact, a dimension
  // or neither. (Where it is in the warehouse and in the project is said at the top of the page.)
  const entities = list(model && model.entities);
  const key = entities.find((each) => each.type === "primary") || (model && model.primaryEntity ? { name: model.primaryEntity } : null);
  const others = entities.filter((each) => each !== key);
  const unset = Boolean(model && !model.semanticModel && group === "other" && model.resourceType === "model" && !model.yamlFile);
  const because = why && ["fact", "dimension", "other"].includes(group) ? `${GROUPS[group].one}: ${why}` : "";
  const rows = [
    model && model.semanticModel ? ["Name", el("span", { class: "mono" }, model.semanticModel)] : null,
    key ? ["Key", [el("span", { class: "mono" }, key.name), key.column && !sameName(key.column, key.name) ? el("span", { class: "muted" }, `the column ${key.column}`) : null]] : null,
    others.length ? ["Entities", others.map((each) => el("span", { class: "chip", ...(each.column ? { title: `The column ${each.column}` } : {}) }, `${each.name}${each.type ? ` · ${each.type}` : ""}`))] : null,
    // Why it is a fact, a dimension or neither: the rule that labelled it.
    because ? ["Kind", because] : null,
    // A table Links can set up says so, with the way there where this page can change links (it
    // writes the project's files, or its host opens a proposal); a seed, a step or a raw table has
    // nothing to set up.
    unset ? ["Metrics", ["Not set up for metrics.", ...(view.writes ? [" ", pageLink(view, `${basePath}/relationships?edit=1`, "Set it up", { class: "catalog-link" })] : [])]] : null,
  ].filter(Boolean);
  if (rows.length) {
    parts.push(fold("Semantic model", model && model.semanticModel ? [model.semanticModel, key ? `key ${key.name}` : null].filter(Boolean).join(" · ") : unset ? "Not set up for metrics" : because,
      () => el("dl", { class: "lives" }, rows.map(([name, value]) => el("div", {}, el("dt", {}, name), el("dd", {}, value)))), page, kept(view, "fold Semantic model")));
  }
  return parts.length ? el("section", { class: "card more-card", "aria-label": `More about ${label(node)}` }, parts) : null;
}

// A thing with nothing around it: where the line of stops would be, what that means in a sentence.
function alone(node) {
  return el("p", { class: "strip-none", role: "note" }, node.kind === "source" ? "Nothing is built from it yet: no table of the project reads it."
    : "Nothing is built from it and nothing joins it.");
}

// drawThing(main, view, graph, node, {model, sections, why})
//   model      the answer of GET /models/{name}, for a table of the project; null for the rest
//   sections   what other modules add to a table's page (registerModelSection)
//   why        why a table is a fact, a dimension or neither ("because its semantic model holds metrics")
// Every thing drawn here is under Developers > Tables, where its crumbs lead: the window's title says so
// too, for a raw table and a model as for a table of the project.
export function drawThing(main, view, graph, node, { model = null, sections = [], why = "" } = {}) {
  const group = groupOf(node);
  dataTitle(view, "/models", label(node));
  const written = String((model && model.description) || node.description || "");
  // What the project says of it: its first paragraph, on two lines at most. All of it opens in a
  // sheet over the page, with the headings and lists the project wrote, so however long it is
  // the page stays where it is.
  const description = firstPart(written);
  const predicted = Boolean(node.predicted || group === "predicted" || (model && model.madeBy));
  // Where the project says nothing, the page says that, and then what its kind means: never a
  // line made up in the place of a description.
  const lede = el("p", { class: `thing-what${description ? " clamp" : " is-none"}` }, description
    || [el("span", { class: "no-desc" }, "No description yet"), " · ", el("span", { class: "kind-hint" }, kindSays(node))]);
  const all = el("button", { type: "button", class: "thing-what-more", "aria-haspopup": "dialog" }, "Show all of it");
  all.hidden = true;
  all.addEventListener("click", () => {
    openSheet(view, {
      label: `What the project says of ${label(node)}`,
      title: [tile(node, 36, true), el("div", { class: "sheet-names" }, el("h2", {}, soft(label(node))), el("span", {}, kindWord(node)))],
      body: prose(written, codeLinks(view, graph, node.id)),
    });
  });

  const head = el("header", { class: "thing-head" },
    el("nav", { class: "crumbs", "aria-label": "Breadcrumb" },
      dataCrumbs(view, tablesPath(view)).flatMap(([name, to]) => [pageLink(view, to, name), icon("right", 12)]),
      pageLink(view, tablesPath(view, { role: group }), GROUPS[group].many)),
    whereLine(view, graph, node, model),
    el("div", { class: "thing-hero" }, tile(node, 44, true), el("div", { class: "thing-hero-text" },
      el("h1", {}, el("span", { class: "metric-title" }, soft(label(node))), el("span", { class: "kind-pill", title: kindSays(node) }, kindWord(node)),
        predicted ? predictedLabel(model && model.madeBy ? `Predicted by ${model.madeBy}` : "Made by a prediction") : null),
      lede, all)),
    about(view, graph, node, model));

  // In the SQL, a name inside ref() or source() is a link to that table's page, and the file under
  // it is the file link of the top.
  const sql = model && model.resourceType !== "seed" && (model.file || model.sqlFile) ? sqlPart({ model: model.name, sqlFile: model.sqlFile || model.file }, view, {
    link: sqlLinks(view, graph), page: main, memo: kept(view, "sql"),
    file: (path) => fileChip(view, path, "The file that makes it", () => view.client(view.signal).post(`/models/${encodeURIComponent(model.name)}/open`, {}), { whole: true }),
  }) : null;
  const madeCard = el("section", { class: "card made-card", "aria-label": "How it's made" },
    el("div", { class: "card-head" }, el("div", { class: "card-titles" }, el("h2", {}, "How it's made"))),
    madeLine(view, graph, node, Boolean(sql)), wayback(view, graph, node, main),
    sql ? el("div", { class: "calc-node" }, el("div", { class: "calc-folds" }, sql[0]), sql[1]) : null);

  const rest = model ? sections.filter((section) => section.name !== "joins").map((section) => drawn(section.render, model, view)).filter(Boolean) : [];
  main.replaceChildren(el("div", { class: "lin thing-page" }, ...[
    head,
    strip(view, graph, node, main) || alone(node),
    madeCard,
    shelves(view, graph, node, model, main) || el("div", { class: "shelves" }),
    columnsCard(view, graph, node, model, main),
    folds(view, graph, node, model, main, why),
    rest.length ? el("div", { class: "model-sections thing-sections" }, rest) : null,
  ].filter(Boolean)));
  // "Show all of it" when there is more than is shown: the paragraph is cut, or more follows it.
  if (description && (lede.scrollHeight > lede.clientHeight + 2 || tidy(written).length > description.length + 1)) all.hidden = false;
  else if (description) lede.classList.remove("clamp");
}
