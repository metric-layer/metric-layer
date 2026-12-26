// The page of one thing that holds rows, in ml dev's own frame: a fact, a dimension, another
// table, a step, a seed, a raw table or a model (a prediction made in Python, a forecast). A table
// of the project is at /models/{name} (../models/card.js asks for its columns and calls this); a
// raw table and a model have no page elsewhere, so theirs is Lineage with them in focus
// (/relationships?focus=source.shop.orders, page.js).
//
// Top to bottom, the same for every kind:
//
//   what it is      its tile in its kind's colour, its name, its kind, Predicted when it is, and
//                   the first paragraph of what the project says of it (two lines; "Show all of it"
//                   opens the whole of it in a sheet over the page). Then three quiet rows:
//                     Type               what the object is in the warehouse (Table, View,
//                                        Incremental table…) and the settings the project set for it
//                     In the warehouse   its full name, with a button that copies it, and its rows
//                     In the project     its folders, each a link to the Tables list on that
//                                        folder, and its file (a press opens it, or copies its
//                                        path); then the file that describes it
//   where it sits   the line of stops with this thing in the middle: how much is behind it and how
//                   much is built on it; each number opens the list, nearest first (parts.js's strip)
//   How it's made   a sentence, `name = input + input + 3 more`, the shortest way back to the raw
//                   data in one line, and the SQL, folded
//   shelves         Metrics (the ones defined on it, simple ones first), Group by (the tables it
//                   joins), Groups the numbers of (the tables that join it), Built from it (tables),
//                   Shown on (dashboards)
//   What's in it    its columns, each with its type, grouped by what each is for: the key, links
//                   to other tables, dates, what simple metrics count, what you group by, the rest
//   folded          Joins (column to column, and the way to edit them), What a change reaches,
//                   Semantic model (its name, key and entities, and why the table is a fact or a
//                   dimension), then what other modules add (registerModelSection)
//
// A count that stands for things not shown ("+2", "+ 10 more") opens them as a small list
// (parts.js's more). A name of a table, a metric or a file is a link to it wherever it is written.

import { el, steadily } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { copyText } from "../logs.js";
import { toast } from "../toast.js";
import { sqlPart } from "../metrics/calculation.js";
import { drawn, num, pageLink } from "../metrics/tiles.js";
import { dataTitle } from "../pages/data.js";
import { metricsUsing } from "../models/columns.js";
import { kindOf } from "../models/types.js";
import { GROUPS, built, byBuilt, carried, children, folderTree, groupOf, inputs, isData, isTable, joiners, joinsIn, joinsOut, kindWord, label, pretty, reach, simpleFirst, soft, systemOf, tablesPath, tidy, what } from "./graph.js";
import { filterBox, has, more, openSheet, prose, scard, shelf, short, some, strip, thing, thingRows, tile, wayback } from "./parts.js";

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
let made = 0;

// ---- a file: its name; a press opens it where ml dev can, else copies its path ----
function fileChip(view, path, says, open = null) {
  const name = String(path).split("/").pop();
  const can = Boolean(open && view.features.openFile);
  const button = el("button", { type: "button", class: "thing-file", title: `${says}: ${path}${can ? "" : " (press to copy the path)"}` }, icon("file", 13), el("span", {}, name));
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

// ---- what it is in the warehouse and in the project: three quiet rows under the description ----

// What kind of object it is: [its name, what that means].
function typeOf(node, model) {
  const key = ["python", "forecast", "source"].includes(node.kind) ? node.kind
    : String((model ? model.materialized : node.materialized) || node.kind || "").toLowerCase();
  return TYPES[key] || (key ? [pretty(key), ""] : null);
}

// The settings the project set for how it is kept, as `name value` (GET /models/{name}'s config:
// defaults nobody set aren't in it). A list shows three; "+N" opens the rest.
function settings(view, model) {
  const config = model && model.config && typeof model.config === "object" ? model.config : {};
  return Object.entries(config).map(([key, value]) => {
    const name = SETTING[key] || key.replace(/_/g, " ");
    if (value === true) return el("span", { class: "about-pair" }, el("span", { class: "about-key" }, name));
    const values = (Array.isArray(value) ? value : [value]).map((each) => (each && typeof each === "object" ? String(each.field || JSON.stringify(each)) : String(each)));
    const rest = values.slice(3);
    return el("span", { class: "about-pair" }, el("span", { class: "about-key" }, name), el("code", { title: values.join(", ") }, values.slice(0, 3).join(", ")),
      rest.length ? more(view, { text: `+${num(rest.length)}`, className: "col-more", items: rest, title: `${name}: ${num(rest.length)} more`,
        says: `${num(rest.length)} more of ${name}: show ${rest.length === 1 ? "it" : "them"}` }) : null);
  });
}

function about(view, graph, node, model) {
  const group = groupOf(node);
  const type = typeOf(node, model);
  const relation = (model && model.relation) || node.relation || null;
  const rowsAbout = model && typeof model.rowsAbout === "number" ? model.rowsAbout : typeof node.rows === "number" ? node.rows : null;
  const file = model ? model.file || model.sqlFile : node.file;
  const api = () => view.client(view.signal);
  const tree = folderTree(graph);
  // A file where it is in the project: its folders, each a link to the tables in it, then the file.
  const place = (path, chip, word = null, folders = true) => el("span", { class: "about-path" }, word ? el("span", { class: "about-word" }, word) : null,
    (folders ? String(path).split("/").slice(0, -1) : []).flatMap((name, at, all) => {
      const to = all.slice(0, at + 1).join("/");
      return [tree.byPath.has(to) ? pageLink(view, tablesPath(view, { folder: to }), name, { class: "about-crumb", title: `The tables in ${to}` }) : el("span", { class: "about-crumb" }, name), icon("right", 11)];
    }), chip);
  const folder = (path) => String(path).split("/").slice(0, -1).join("/");
  const copy = relation ? el("button", { type: "button", class: "about-copy", title: "Copy the name" }, icon("copy", 13)) : null;
  if (copy) {
    copy.setAttribute("aria-label", `Copy the name ${said(relation)}`);
    copy.addEventListener("click", () => copyText(copy.closest(".ml"), said(relation), "Name copied."));
  }
  const defined = list(model && model.metricsDefined);
  const rows = [
    type ? ["Type", [el("span", { class: "type-pill", ...(type[1] ? { title: type[1] } : {}) }, type[0]), ...settings(view, model),
      model && model.group ? el("span", { class: "about-pair" }, el("span", { class: "about-key" }, "group"), el("code", {}, String(model.group))) : null,
      ...list(model && model.tags).map((tag) => el("span", { class: "chip" }, tag))]] : null,
    relation || rowsAbout !== null ? ["In the warehouse", [
      relation ? el("span", { class: "about-name" }, el("span", { class: "mono" }, soft(said(relation))), copy) : null,
      rowsAbout !== null ? el("span", { class: "about-note" }, `About ${short(rowsAbout)} ${rowsAbout === 1 ? "row" : "rows"}`) : null]] : null,
    file || (model && (model.yamlFile || model.madeBy)) ? ["In the project", [
      file ? place(file, fileChip(view, file, group === "seed" ? "The CSV file it is loaded from" : group === "source" ? "The file that names it" : group === "predicted" ? "The file that predicts it" : "The file that makes it",
        model ? () => api().post(`/models/${encodeURIComponent(model.name)}/open`, {}) : null), group === "source" ? "named in" : null) : null,
      // The file that describes it, with its own folders when it is kept somewhere else.
      model && model.yamlFile ? place(model.yamlFile, fileChip(view, model.yamlFile, "The file that describes it", () => api().post(`/models/${encodeURIComponent(model.name)}/open`, { file: "yaml" })),
        "described in", folder(model.yamlFile) !== folder(file || "")) : null,
      model && model.madeBy ? place(model.madeBy, fileChip(view, model.madeBy, "The Python file that predicts it", defined[0] ? () => api().post("/open", { made: defined[0].name }) : null), "predicted by") : null]] : null,
  ].filter(Boolean);
  return rows.length ? el("dl", { class: "about" }, rows.map(([name, value]) => el("div", { class: "about-row" }, el("dt", {}, name), el("dd", {}, value)))) : null;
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
function fold(title, summary, body, page) {
  const id = `thing-fold-${++made}`;
  const content = el("div", { class: "fold-body", id, role: "region", "aria-label": title });
  content.hidden = true;
  const head = el("button", { type: "button", class: "fold-head", "aria-expanded": "false", "aria-controls": id },
    el("span", { class: "fold-title" }, title), el("span", { class: "fold-sum" }, summary), icon("chevron", 16));
  let filled = false;
  const node = el("div", { class: "fold" }, el("h2", { class: "fold-heading" }, head), content);
  head.addEventListener("click", () => {
    const open = content.hidden;
    steadily(node, page, () => {
      if (open && !filled) {
        filled = true;
        content.append(...[body()].flat(3).filter(Boolean));
      }
      content.hidden = !open;
      head.setAttribute("aria-expanded", String(open));
    }, head);
  });
  return node;
}

// ---- How it's made: the sentence ----
function madeLine(view, graph, node) {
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
    line.append(subject(), word(group === "seed" ? "is a CSV file kept in the project" : "is where this part of the project starts"));
    return line;
  }
  const shown = from.slice(0, 4);
  const rest = from.slice(4);
  line.append(...[subject(), word("="), ...shown.flatMap((each, at) => [at ? word("+") : null, thing(view, each, { boxed: true })]),
    rest.length ? more(view, { text: `+ ${num(rest.length)} more`, className: "made-more", items: rest, right: (each) => kindWord(each),
      says: `${plural(rest.length, "more input")}: show ${rest.length === 1 ? "it" : "them"}`, title: `${plural(rest.length, "more input")} of ${label(node)}` }) : null].filter(Boolean));
  return line;
}

// ---- What's in it: the columns, grouped by what each is for ----
function columnsCard(view, graph, node, model, page) {
  const columns = list(model && model.columns);
  const card = el("section", { class: "card cols-card", "aria-label": "What's in it" });
  const title = el("div", { class: "card-titles" }, el("h2", {}, "What's in it"));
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
  const counted = new Map(columns.map((column) => [column.name, metricsUsing(defined, column.name)]).filter(([, users]) => users.length));
  const dated = (column) => (dimensionOf(column) || {}).type === "time" || ["clock", "calendar"].includes(kindOf(column.type).glyph);
  const groups = [
    ["Key", (column) => { const entity = entityOf(column); return Boolean(entity && entity.type !== "foreign"); }],
    ["Links to other tables", (column) => Boolean(targets(column).length)],
    ["Dates", dated],
    ["Simple metrics", (column) => counted.has(column.name)], // dbt's word for a metric counted straight from a column
    ["Group by", (column) => Boolean(column.dimension)],
    ["Everything else", () => true],
  ];
  const placed = new Set();
  const sorted = groups.map(([name, test]) => [name, columns.filter((column) => !placed.has(column.name) && test(column) && placed.add(column.name))]).filter(([, found]) => found.length);
  // A column's type, in one place for every column: after its name. One whose type nobody knows
  // (the table isn't built yet) has none, and a plain mark where the drawing would be.
  const typeWord = (column) => (column.type ? el("span", { class: "col-word", title: kindOf(column.type).says || "" }, String(column.type).toLowerCase().replace(/^timestamp with time zone$/, "timestamptz")) : null);
  const row = (column, group) => {
    const entity = entityOf(column);
    const to = targets(column);
    const users = counted.get(column.name) || [];
    const used = (each) => graph.nodes.get(`metric.${each.name}`) || each.label || each.name;
    // "+2": the ones there was no room for, as a list that opens.
    const others = (items, title) => more(view, { text: `+${num(items.length)}`, className: "col-more", items, title, says: `${title}: show ${items.length === 1 ? "it" : "them"}` });
    const dimension = dimensionOf(column);
    const glyph = entity && entity.type !== "foreign" ? "key" : kindOf(column.type).glyph || (dated(column) ? "calendar" : null);
    const says = column.description || (dimension && dimension.label && bare(dimension.label) !== bare(column.name) ? `Group by ${dimension.label}` : "");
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
    return el("li", { class: "col-row" },
      el("span", { class: "col-type", ...(glyph === "key" ? { title: "The column that names one row" } : kindOf(column.type).says ? { title: kindOf(column.type).says } : {}) },
        glyph ? icon(glyph, 14) : el("i", { class: "col-blank", "aria-hidden": "true" })),
      el("span", { class: "col-id" }, el("span", { class: "col-name", title: column.name }, column.name), typeWord(column)),
      el("span", { class: "col-says", ...(says ? { title: says } : {}) }, says),
      el("span", { class: `col-use${to.length || users.length ? " is-link" : ""}` }, [...linked, ...counts]));
  };
  const body = el("div", {});
  let want = "";
  const opened = new Set();
  const draw = () => {
    const parts = sorted.map(([name, found]) => {
      const hits = want ? found.filter((column) => has(column.name, want) || has(column.description, want)) : found;
      if (!hits.length) return null;
      const limit = want || opened.has(name) || hits.length <= 8 ? hits.length : 6;
      const more = limit < hits.length ? el("button", { type: "button", class: "lin-more" }, `Show all ${num(hits.length)}`) : null;
      if (more) {
        more.setAttribute("aria-label", `Show all ${num(hits.length)}: ${name}`);
        more.addEventListener("click", () => {
          opened.add(name);
          steadily(body, page, draw);
        });
      }
      return el("div", { class: "cols-group" }, el("h3", { class: "cols-title" }, name, el("small", {}, num(hits.length))),
        el("ul", { class: "cols-list" }, hits.slice(0, limit).map((column) => row(column, name))), more);
    }).filter(Boolean);
    body.replaceChildren(...(parts.length ? parts : [el("p", { class: "cols-none" }, `No column matches "${want}".`)]));
  };
  const filter = columns.length > 12 ? filterBox(`Find in ${num(columns.length)} columns`, (text) => {
    want = text;
    steadily(body, page, draw);
  }) : el("span", { class: "cols-count" }, plural(columns.length, "column"));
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
  const found = [
    shelf(page, "Metrics", `${num(metrics.length)} defined on this ${isTable(node) ? "table" : "one"}`, metrics, (each) => scard(view, graph, each, [built(graph, each.id) ? el("span", {}, `${num(built(graph, each.id))} made from it`) : null].filter(Boolean))),
    shelf(page, "Group by", `${plural(out.length, "table")} it joins, so its numbers can be grouped by them`, out, (link) => scard(view, graph, graph.nodes.get(link.to), by(link)),
      { named: (link) => `${label(graph.nodes.get(link.to))} ${link.column}` }),
    shelf(page, "Groups the numbers of", `${plural(into.length, "table")} that ${into.length === 1 ? "joins" : "join"} it`, byBuilt(graph, [...new Set(into.map((link) => link.from))].map((id) => graph.nodes.get(id))), (each) => scard(view, graph, each)),
    shelf(page, "Built from it", `${num(tables.length)} built straight from it`, tables, (each) => scard(view, graph, each)),
    shelf(page, "Shown on", plural(boards.length, "dashboard"), boards, (each) => scard(view, graph, each)),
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
    }, page));
  }

  // A dimension feeds nothing, yet a change to it reaches every table that joins to it: the tables
  // that join to this thing, or to anything built from it, and what those carry (graph.js counts
  // them, for this row and for the line of stops alike).
  const joined = joiners(graph, node.id);
  if (joined.length) {
    const { metrics, dashboards } = carried(graph, node.id);
    const with_ = metrics.length ? `, with ${plural(metrics.length, "metric")}${dashboards.length ? ` on ${plural(dashboards.length, "dashboard")}` : ""}` : "";
    const down = reach(graph, node.id, "down").length;
    const says = `${down ? `${plural(down, "thing")} ${down === 1 ? "is" : "are"} built from it` : "Nothing is built from it"} · ${plural(joined.length, "table")} ${joined.length === 1 ? "joins" : "join"} to ${down ? "that" : "it"}${with_}`;
    parts.push(fold("What a change reaches", says, () => [
      el("p", { class: "reach-says" }, down ? `A change to ${label(node)} reaches what is built from it (the line above counts those), and the tables that join to it or to something built from it${with_}.`
        : `Nothing is built from ${label(node)}, yet a change to it reaches the ${joined.length === 1 ? "table that joins" : "tables that join"} to it${with_}.`),
      thingRows(view, graph, byBuilt(graph, joined), { right: () => "joins to it", page }),
    ], page));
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
    // A table Links can set up says so; a seed, a step or a raw table has nothing to set up.
    unset ? ["Metrics", ["Not set up for metrics. ", pageLink(view, `${basePath}/relationships?edit=1`, "Set it up", { class: "catalog-link" })]] : null,
  ].filter(Boolean);
  if (rows.length) {
    parts.push(fold("Semantic model", model && model.semanticModel ? [model.semanticModel, key ? `key ${key.name}` : null].filter(Boolean).join(" · ") : unset ? "Not set up for metrics" : because,
      () => el("dl", { class: "lives" }, rows.map(([name, value]) => el("div", {}, el("dt", {}, name), el("dd", {}, value)))), page));
  }
  return parts.length ? el("section", { class: "card more-card", "aria-label": `More about ${label(node)}` }, parts) : null;
}

// drawThing(main, view, graph, node, {model, sections, path})
//   model      the answer of GET /models/{name}, for a table of the project; null for the rest
//   sections   what other modules add to a table's page (registerModelSection)
//   path       the tab of Data this page belongs to, for the window's title
//   why        why a table is a fact, a dimension or neither ("because its semantic model holds metrics")
export function drawThing(main, view, graph, node, { model = null, sections = [], path = "/models", why = "" } = {}) {
  const group = groupOf(node);
  dataTitle(view, path, label(node));
  const written = String((model && model.description) || node.description || "");
  // What the project says of it: its first paragraph, on two lines at most. All of it opens in a
  // sheet over the page, with the headings and lists the project wrote, so however long it is
  // the page stays where it is.
  const description = firstPart(written);
  const predicted = Boolean(node.predicted || group === "predicted" || (model && model.madeBy));
  const lede = el("p", { class: `thing-what${description ? " clamp" : ""}` }, description || what(node) || GROUPS[group].says);
  const all = el("button", { type: "button", class: "thing-what-more", "aria-haspopup": "dialog" }, "Show all of it");
  all.hidden = true;
  all.addEventListener("click", () => {
    openSheet(view, {
      label: `What the project says of ${label(node)}`,
      title: [tile(node, 36, true), el("div", { class: "sheet-names" }, el("h2", {}, soft(label(node))), el("span", {}, kindWord(node)))],
      body: prose(written),
    });
  });

  const head = el("header", { class: "thing-head" },
    el("nav", { class: "crumbs", "aria-label": "Breadcrumb" },
      pageLink(view, tablesPath(view), "Data"), icon("right", 12), pageLink(view, tablesPath(view), "Tables"), icon("right", 12),
      pageLink(view, tablesPath(view, { role: group }), GROUPS[group].many)),
    el("div", { class: "thing-hero" }, tile(node, 44, true), el("div", { class: "thing-hero-text" },
      el("h1", {}, el("span", { class: "metric-title" }, soft(label(node))), el("span", { class: "kind-pill", title: GROUPS[group].says }, kindWord(node)),
        predicted ? el("span", { class: "forecast-tag", title: model && model.madeBy ? `Predicted by ${model.madeBy}` : "Made by a prediction" }, "Predicted") : null),
      lede, all)),
    about(view, graph, node, model));

  const sql = model && model.resourceType !== "seed" && (model.file || model.sqlFile) ? sqlPart({ model: model.name, sqlFile: model.sqlFile || model.file }, view) : null;
  const madeCard = el("section", { class: "card made-card", "aria-label": "How it's made" },
    el("div", { class: "card-head" }, el("div", { class: "card-titles" }, el("h2", {}, "How it's made"))),
    madeLine(view, graph, node), wayback(view, graph, node, main),
    sql ? el("div", { class: "calc-node" }, el("div", { class: "calc-folds" }, sql[0]), sql[1]) : null);

  const rest = model ? sections.filter((section) => section.name !== "joins").map((section) => drawn(section.render, model, view)).filter(Boolean) : [];
  main.replaceChildren(el("div", { class: "lin thing-page" }, ...[
    head,
    strip(view, graph, node, main),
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
