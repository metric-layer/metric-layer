// The project as a graph to walk (GET /lineage): everything from the raw data to the dashboards,
// with the way the data flows between them and the joins between tables. Read once for each
// build, then indexed, so stepping from one thing to the next asks the server nothing.
//
//   nodes   {id, kind, name, label, description, file, role?, rows?, metrics?, format?, featured?,
//            predicted?, expression?, category?, metricKind?, writes?}
//           kind: source, seed, model, snapshot, python, forecast, metric, dashboard
//           role (tables): fact, dimension, step (a table only other tables are built from), seed, other
//   edges   [from, to], the way the data flows
//   links   joins: {from, to, column, key, entity, kind}, from the table that points to the one it points at
//
// Two things here are never mixed up: what a thing is built from and feeds (edges), and what a
// table joins to (links).
//
// Every page that names a thing says what kind it is the same way: one word, one drawing and one
// colour for each group (GROUPS; the colours are ml.css's --k-* and the tile is parts.js's).

import { plural } from "../format.js";
import { icon } from "../icons.js";

const cache = new Map(); // apiBase + build -> Promise<graph>

export function loadGraph(view) {
  const key = `${view.settings.apiBase} ${(view.project && view.project.builtAt) || ""}`;
  if (!cache.has(key)) {
    const asked = view.client(null).get("/lineage").then(index);
    asked.catch(() => cache.delete(key));
    cache.set(key, asked);
  }
  return cache.get(key);
}

// A graph of what is given: the pages' own, and a page that has only one table to show.
export function index(answer) {
  const nodes = new Map((Array.isArray(answer.nodes) ? answer.nodes : []).filter((node) => node && node.id).map((node) => [node.id, node]));
  const up = new Map();
  const down = new Map();
  const push = (map, key, value) => {
    if (!map.has(key)) map.set(key, []);
    map.get(key).push(value);
  };
  for (const [from, to] of Array.isArray(answer.edges) ? answer.edges : []) {
    if (!nodes.has(from) || !nodes.has(to) || from === to) continue;
    push(down, from, to);
    push(up, to, from);
  }
  const joinsTo = new Map();
  const joinedBy = new Map();
  for (const link of Array.isArray(answer.links) ? answer.links : []) {
    if (!link || !nodes.has(link.from) || !nodes.has(link.to) || link.from === link.to) continue;
    push(joinsTo, link.from, link);
    push(joinedBy, link.to, link);
  }
  const graph = { nodes, up, down, joinsTo, joinedBy, kept: new Map() };
  for (const list of [up, down]) for (const [key, ids] of list) list.set(key, [...new Set(ids)].sort((a, b) => stopOf(nodes.get(a)) - stopOf(nodes.get(b)) || label(nodes.get(a)).localeCompare(label(nodes.get(b)))));
  return graph;
}

// What is worked out once for a graph and asked for again and again.
function kept(graph, key, make) {
  if (!graph.kept.has(key)) graph.kept.set(key, make());
  return graph.kept.get(key);
}

// A thing's name as people read it. A Python model is named for the table it writes, as every
// other table is, not for its file (predictions/customer_ltv/model.py is customer_ltv): the file
// is the link beside it. A file that writes several, or a build from before the graph said which,
// goes by its folder, or by its own name when that says more than "model".
export const label = (node) => {
  if (!node || node.kind !== "python") return String((node && (node.label || node.name)) || "");
  if (Array.isArray(node.writes) && node.writes.length === 1) return String(node.writes[0]);
  const parts = String(node.name || "").split("/");
  const file = parts.pop().replace(/\.py$/, "");
  return (parts.length && /^(model|models|main|__init__)$/.test(file) ? parts[parts.length - 1] : file) || String(node.name || "");
};

// A long name with places to break after each _ . and /, so it never breaks inside a word.
export const soft = (text) => String(text).split(/(?<=[_/.])/).flatMap((part, at) => (at ? [document.createElement("wbr"), part] : [part]));

// ---- what a thing is ----

// The groups, each with its word for one and for many, and its drawing.
export const GROUPS = {
  source: { one: "Raw data", many: "Raw tables", glyph: "database", says: "Data loaded into the warehouse from outside" },
  seed: { one: "Seed", many: "Seeds", glyph: "seed", says: "A CSV file kept in the project and loaded as a table" },
  step: { one: "Step", many: "Steps", glyph: "step", says: "A table only other tables are built from" },
  fact: { one: "Fact", many: "Facts", glyph: "fact", says: "What you count: one row for each thing that happened" },
  dimension: { one: "Dimension", many: "Dimensions", glyph: "dimension", says: "What you group by: one row for each customer, product or day" },
  other: { one: "Table", many: "Other tables", glyph: "table", says: "A table nothing is counted from" },
  predicted: { one: "Model", many: "Models", glyph: "trend", says: "A prediction written in Python, or a forecast" },
  metric: { one: "Metric", many: "Metrics", glyph: "metric", says: "A number people ask for" },
  dashboard: { one: "Dashboard", many: "Dashboards", glyph: "dashboard", says: "Where the numbers are shown" },
};

export function groupOf(node) {
  if (!node) return "other";
  if (node.kind === "model" || node.kind === "snapshot") return node.role && node.role !== "seed" && GROUPS[node.role] ? node.role : "other";
  if (node.kind === "python" || node.kind === "forecast") return "predicted";
  return GROUPS[node.kind] ? node.kind : "other";
}
export const kindWord = (node) => GROUPS[groupOf(node)].one;
// What a thing's kind is, in a line. A model's page knows which of the two it is.
export const kindSays = (node) => (node && node.kind === "python" ? "A prediction written in Python" : node && node.kind === "forecast" ? "A forecast" : GROUPS[groupOf(node)].says);
// A metric's type in dbt's words (metricKind): what a card says it is in place of "Metric".
const METRIC_KINDS = { simple: "Simple", ratio: "Ratio", derived: "Derived", cumulative: "Cumulative", conversion: "Conversion" };
export const metricWord = (node) => (node && node.kind === "metric" && METRIC_KINDS[String(node.metricKind || "").toLowerCase()]) || kindWord(node);
// Simple metrics, the ones counted straight from a column, before the ones made from them.
export const simpleFirst = (graph, nodes) => byBuilt(graph, nodes).sort((a, b) => (String(a.metricKind) === "simple" ? 0 : 1) - (String(b.metricKind) === "simple" ? 0 : 1));
export const kindGlyph = (node) => GROUPS[groupOf(node)].glyph;
export const kindIcon = (node, size = 14) => icon(kindGlyph(node), size);

// The stops of the line from raw data to dashboards, in the order the data flows. A model (a
// prediction made in Python, a forecast) has a stop of its own, after the tables it reads. The
// first stop holds raw tables and seeds alike, so it is "Raw data" for one as for many.
export const STOPS = [
  { key: "source", one: "Raw data", many: "Raw data" },
  { key: "step", one: "Step", many: "Steps" },
  { key: "fact", one: "Table", many: "Tables" },
  { key: "predicted", one: "Model", many: "Models" },
  { key: "metric", one: "Metric", many: "Metrics" },
  { key: "dashboard", one: "Dashboard", many: "Dashboards" },
];
const STOP_OF = { source: 0, seed: 0, step: 1, fact: 2, dimension: 2, other: 2, predicted: 3, metric: 4, dashboard: 5 };
export const stopOf = (node) => STOP_OF[groupOf(node)];

// A table with a page of its own under Tables: a dbt model, a seed or a snapshot.
export const isTable = (node) => Boolean(node && ["model", "seed", "snapshot"].includes(node.kind));
// Anything that holds rows: those, and raw tables and what a prediction writes.
export const isData = (node) => Boolean(node && node.kind !== "metric" && node.kind !== "dashboard");
// A table of the project: what "All tables" counts and what its folders hold. Raw data is loaded
// in from outside, and is a kind of its own.
export const inProject = (node) => isData(node) && node.kind !== "source";
// Where a raw table comes in from: the name of its source.
export const systemOf = (node) => (node && node.kind === "source" ? String(node.name).split(".")[0] : null);

// A description as plain words: a project writes Markdown in them, the page shows sentences.
export const tidy = (text) => String(text || "").replace(/\*\*|__|`/g, "").replace(/\s+/g, " ").trim();
export const pretty = (text) => String(text || "").replace(/[_-]+/g, " ").replace(/^\w/, (first) => first.toUpperCase());

// A description's first sentence, cut at a word when it runs long.
export function firstSentence(text, most = 120) {
  const clean = tidy(text);
  if (!clean) return "";
  const stop = clean.search(/[.!?](\s|$)/);
  const one = stop > 20 && stop < most ? clean.slice(0, stop) : clean;
  return one.length > most ? `${one.slice(0, most - 1).replace(/\s+\S*$/, "")}…` : one;
}

// What a thing is, in a line: what the project says of it, and nothing where it says nothing.
// (A page never makes a line up in the place of a description: parts.js's said() writes "No
// description yet" there, and a thing's own page adds what its kind means.)
export const what = (node, most = 120) => firstSentence(node.description, most);

// How a metric is calculated, in words (the server's, as the Metrics list writes it).
export const calcWords = (node) => String((node && node.expression) || "");

// ---- walking ----

// Everything upstream (way "up") or downstream ("down") of a thing, nearest first.
export function reach(graph, id, way) {
  return [...hops(graph, id, way).keys()].slice(1);
}

// How many steps each thing is from `id`, walking one way: Map(id -> steps), `id` itself at 0.
export function hops(graph, id, way) {
  const next = way === "up" ? graph.up : graph.down;
  const far = new Map([[id, 0]]);
  let edge = [id];
  while (edge.length) {
    const after = [];
    for (const at of edge) {
      for (const to of next.get(at) || []) {
        if (far.has(to)) continue;
        far.set(to, far.get(at) + 1);
        after.push(to);
      }
    }
    edge = after;
  }
  return far;
}

export const parents = (graph, id) => graph.up.get(id) || [];
export const children = (graph, id) => graph.down.get(id) || [];
export const joinsOut = (graph, id) => graph.joinsTo.get(id) || [];
export const joinsIn = (graph, id) => graph.joinedBy.get(id) || [];

// A table nothing is built from still matters when tables join it: their numbers can be grouped by
// it. The tables that join a thing (or anything built from it), then the metrics and dashboards
// those carry: what a change to it reaches without being built from it.
export const joiners = (graph, id) => kept(graph, `joiners ${id}`, () => {
  const within = new Set([id, ...reach(graph, id, "down")]);
  return [...new Set([...within].flatMap((each) => joinsIn(graph, each).map((link) => link.from)))].filter((each) => !within.has(each)).map((each) => graph.nodes.get(each));
});
export const carried = (graph, id) => kept(graph, `carried ${id}`, () => {
  const within = new Set([id, ...reach(graph, id, "down")]);
  const past = [...new Set(joiners(graph, id).flatMap((each) => reach(graph, each.id, "down")))].filter((each) => !within.has(each)).map((each) => graph.nodes.get(each));
  return { metrics: past.filter((each) => each.kind === "metric"), dashboards: past.filter((each) => each.kind === "dashboard") };
});

// How much is built straight from a thing: what every list of things is sorted by, so the first
// ones are the ones that matter most.
export const built = (graph, id) => children(graph, id).length;
export const byBuilt = (graph, nodes) => [...nodes].sort((a, b) => built(graph, b.id) - built(graph, a.id) || label(a).localeCompare(label(b)));

// What leans on a table, as a row or a card sums it up: the metrics defined on it (the ones its
// data makes, a ratio of two of its own among them: the server counts them) and the tables built
// straight from it. One meaning wherever a table is summed up.
export function leans(graph, node) {
  const kids = children(graph, node.id).map((id) => graph.nodes.get(id));
  const counted = kids.filter((each) => each.kind === "metric").length;
  const metrics = isData(node) && typeof node.metrics === "number" ? Math.max(node.metrics, counted) : counted;
  const tables = kids.filter(isData).length;
  const others = kids.length - counted - tables; // dashboards a metric is shown on
  return { metrics, tables, others, sum: metrics + tables + others,
    says: [metrics ? plural(metrics, "metric") : null, tables ? plural(tables, "table") : null, others ? plural(others, "dashboard") : null].filter(Boolean).join(" · "),
    title: [metrics ? `${plural(metrics, "metric")} ${metrics === 1 ? "is" : "are"} defined on it` : null,
      tables ? `${plural(tables, "table")} ${tables === 1 ? "is" : "are"} built straight from it` : null,
      others ? `${plural(others, "dashboard")} ${others === 1 ? "shows" : "show"} it` : null].filter(Boolean).join(", ") };
}

// What a table is made from, as a row sums it up: the tables one step back (and, for a model
// that predicts from metrics, those metrics). The other side of leans().
export function madeOf(graph, node) {
  const ups = parents(graph, node.id).map((id) => graph.nodes.get(id)).filter(Boolean);
  const tables = ups.filter(isData).length;
  const metrics = ups.filter((each) => each.kind === "metric").length;
  return { tables, metrics, sum: tables + metrics,
    says: [tables ? plural(tables, "table") : null, metrics ? plural(metrics, "metric") : null].filter(Boolean).join(" · "),
    title: tables || metrics ? `It is made from ${[tables ? plural(tables, "table") : null, metrics ? plural(metrics, "metric") : null].filter(Boolean).join(" and ")}` : "It is made from nothing else in the project" };
}

// What a thing is made from, the input closest to it by name first and look-ups last.
const stem = (name) => String(name).toLowerCase().split(".").pop().replace(/^(fct|fact|dim|stg|int|raw|seed|mt)_/, "");
const RANK = { metric: 3, step: 2, fact: 2, other: 2, predicted: 2, source: 1, seed: 0, dimension: 0, dashboard: 0 };
function ordered(graph, id) {
  const want = stem(graph.nodes.get(id).name);
  const score = (each) => {
    const node = graph.nodes.get(each);
    const own = stem(node.name);
    return (own === want ? 8 : own.includes(want) || want.includes(own) ? 4 : 0) + RANK[groupOf(node)];
  };
  return [...parents(graph, id)].sort((a, b) => score(b) - score(a) || built(graph, b) - built(graph, a) || (a < b ? -1 : 1));
}
export const inputs = (graph, id) => kept(graph, `inputs ${id}`, () => ordered(graph, id).map((each) => graph.nodes.get(each)));

// How many steps everything is from where data starts: Map(id -> steps). `raw` counts from the
// raw tables and seeds; else from every thing with nothing behind it (a calendar the project makes).
function fromStart(graph, raw) {
  return kept(graph, `from start ${raw}`, () => {
    const far = new Map();
    let edge = [...graph.nodes.values()].filter((node) => !parents(graph, node.id).length && (!raw || ["source", "seed"].includes(node.kind))).map((node) => node.id);
    for (const id of edge) far.set(id, 0);
    while (edge.length) {
      const after = [];
      for (const at of edge) {
        for (const to of children(graph, at)) {
          if (far.has(to)) continue;
          far.set(to, far.get(at) + 1);
          after.push(to);
        }
      }
      edge = after;
    }
    return far;
  });
}

// One way back from a thing to where its data starts: [the thing, …, the raw table]. At a thing
// made from several, it follows the input with the shortest way to raw data (among equals, the
// input nearest to the thing by name: inputs()'s order). It ends at raw data (a raw table or a
// seed) where there is any behind the thing; only a thing built on none ends at the nearest table
// nothing is behind.
export function spine(graph, id) {
  return kept(graph, `spine ${id}`, () => {
    const far = fromStart(graph, true).has(id) ? fromStart(graph, true) : fromStart(graph, false);
    const path = [graph.nodes.get(id)];
    for (let at = id; far.get(at) > 0;) {
      const next = ordered(graph, at).filter((each) => far.has(each)).sort((a, b) => far.get(a) - far.get(b))[0]; // a stable sort: equals keep inputs()'s order
      if (!next || path.length > graph.nodes.size) break;
      path.push(graph.nodes.get(next));
      at = next;
    }
    return path;
  });
}

// The inputs a way back did not follow: for each thing on it after the first, the other inputs of
// the thing before it. A way back with any is one of several.
export const forks = (graph, path) => path.map((node, at) => (at ? inputs(graph, path[at - 1].id).filter((each) => each.id !== node.id) : []));

// The table a metric is counted from, through the metrics it is made of.
export function tableOf(graph, id) {
  return kept(graph, `table ${id}`, () => {
    const seen = new Set();
    let edge = [id];
    while (edge.length) {
      const after = [];
      for (const at of edge) {
        for (const parent of parents(graph, at)) {
          if (seen.has(parent)) continue;
          seen.add(parent);
          if (graph.nodes.get(parent).kind !== "metric") return graph.nodes.get(parent);
          after.push(parent);
        }
      }
      edge = after;
    }
    return null;
  });
}

// ---- areas ----

// An area is a folder of the project, at the depth where no one folder holds most of it. A metric
// takes its category, else its table's area; raw data and seeds take the area most of what reads
// them is in.
function areas(graph) {
  return kept(graph, "areas", () => {
    const split = (file) => {
      const parts = String(file || "").split("/").slice(0, -1);
      const at = parts.indexOf("models");
      return at >= 0 ? [parts.slice(0, at + 1), parts.slice(at + 1)] : [parts, []];
    };
    const folders = (file) => split(file)[1];
    const all = [...graph.nodes.values()];
    const models = all.filter((node) => node.kind === "model" || node.kind === "snapshot");
    let depth = 1;
    for (; depth < 3; depth += 1) {
      const count = new Map();
      for (const node of models) {
        const key = folders(node.file).slice(0, depth).join("/");
        count.set(key, (count.get(key) || 0) + 1);
      }
      if (Math.max(...count.values(), 0) < models.length * 0.6) break;
    }
    const area = new Map();
    const paths = new Map(); // an area -> the folders it could be, each with how many tables say so
    for (const node of models) {
      const [head, rest] = split(node.file);
      const found = rest.slice(0, depth);
      if (!found.length) continue;
      const name = pretty(found[found.length - 1]);
      area.set(node.id, name);
      const path = [...head, ...found].join("/");
      if (!paths.has(name)) paths.set(name, new Map());
      paths.get(name).set(path, (paths.get(name).get(path) || 0) + 1);
    }
    const vote = (ids) => {
      const count = new Map();
      for (const id of ids) if (area.has(id)) count.set(area.get(id), (count.get(area.get(id)) || 0) + 1);
      return ([...count].sort((a, b) => b[1] - a[1])[0] || [])[0];
    };
    for (const node of all) {
      if (area.has(node.id) || node.kind === "metric" || node.kind === "dashboard") continue;
      const found = vote(children(graph, node.id)) || vote(parents(graph, node.id));
      if (found) area.set(node.id, found);
    }
    for (const node of all) {
      if (node.kind !== "metric") continue;
      const table = tableOf(graph, node.id);
      area.set(node.id, node.category || (table && area.get(table.id)) || "Other");
    }
    for (const node of all) if (!area.has(node.id)) area.set(node.id, node.kind === "dashboard" ? "Dashboards" : "Other");
    const count = new Map();
    for (const node of all) count.set(area.get(node.id), (count.get(area.get(node.id)) || 0) + 1);
    const folder = new Map([...paths].map(([name, found]) => [name, [...found].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))[0][0]]));
    return { of: area, folder, list: [...count].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])).map(([name, size]) => ({ name, size })) };
  });
}
export const areaOf = (graph, id) => areas(graph).of.get(id) || "Other";
export const areasOf = (graph) => areas(graph).list;
// The folder an area is, where it is one (a category of metrics is not).
export const areaFolder = (graph, name) => areas(graph).folder.get(name) || null;

// ---- folders ----

// The folders a thing's file is in, as the project has them: pipeline/models/marts/dim_x.sql is
// in pipeline, in pipeline/models and in pipeline/models/marts.
export const foldersOf = (node) => String((node && node.file) || "").split("/").slice(0, -1).filter(Boolean);
export const inFolder = (node, path) => {
  const own = foldersOf(node).join("/");
  return own === path || own.startsWith(`${path}/`);
};

// The project's folders as a tree, with their real names: {root, byPath}. A folder is
// {name, path, depth, count, nodes, list}: `nodes` is everything that holds rows and is kept or
// named in it or under it (a raw table is in the folder of the file that names it), `count` how
// many of those are tables of the project, `list` the folders in it by name; the root holds
// everything and has depth 0.
export function folderTree(graph) {
  return kept(graph, "folders", () => {
    const root = { name: "", path: "", depth: 0, count: 0, nodes: [], held: new Map(), list: [] };
    const byPath = new Map();
    for (const node of graph.nodes.values()) {
      if (!isData(node) || !node.file) continue;
      const own = inProject(node) ? 1 : 0;
      let at = root;
      at.count += own;
      at.nodes.push(node);
      for (const name of foldersOf(node)) {
        if (!at.held.has(name)) {
          const made = { name, path: at.path ? `${at.path}/${name}` : name, depth: at.depth + 1, count: 0, nodes: [], held: new Map(), list: [] };
          at.held.set(name, made);
          byPath.set(made.path, made);
        }
        at = at.held.get(name);
        at.count += own;
        at.nodes.push(node);
      }
    }
    for (const folder of [root, ...byPath.values()]) folder.list = [...folder.held.values()].sort((a, b) => a.name.localeCompare(b.name));
    return { root, byPath };
  });
}

// ---- finding ----

// The things whose name or label holds the words typed, best first: a name that starts with
// them, then a word in it that does, then anywhere; among equals, what more is built from.
export const find = (graph, text, most = 12) => found(graph, text, most).ids;

// The same, with how many matched in all: {ids, total}.
export function found(graph, text, most = 12) {
  const words = String(text || "").toLowerCase().split(/[\s_]+/).filter(Boolean);
  if (!words.length) return { ids: [], total: 0 };
  const scored = [];
  for (const node of graph.nodes.values()) {
    const name = String(node.name || "").toLowerCase();
    const shown = label(node).toLowerCase();
    const both = `${shown} ${name}`.replace(/_/g, " ");
    if (!words.every((word) => both.includes(word))) continue;
    const whole = words.join(" ");
    const flat = name.replace(/_/g, " ");
    const score = shown === whole || flat === whole ? 0 : shown.startsWith(whole) || flat.startsWith(whole) ? 1
      : new RegExp(`(^|[\\s.])${words[0].replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`).test(both) ? 2 : 3;
    scored.push([score, -built(graph, node.id), both.length, node.id]);
  }
  scored.sort((a, b) => a[0] - b[0] || a[1] - b[1] || a[2] - b[2] || (a[3] < b[3] ? -1 : 1));
  return { ids: scored.slice(0, most).map((each) => each[3]), total: scored.length };
}

// ---- addresses ----

// A thing in focus on Overview: the page of what has no page elsewhere (a raw table, a model).
export const explorePath = (view, id = null) => `${view.settings.basePath}/relationships${id ? `?${new URLSearchParams({ focus: id })}` : ""}`;

// A thing's own page, when it has one under Tables, Metrics or Dashboards.
export function pagePath(view, node) {
  const { basePath } = view.settings;
  if (isTable(node)) return `${basePath}/models/${encodeURIComponent(node.name)}`;
  if (node.kind === "metric") return `${basePath}/metrics/${encodeURIComponent(node.name)}`;
  if (node.kind === "dashboard") return `${basePath}/dashboards/${encodeURIComponent(node.name)}`;
  return null;
}

// Where a thing opens: every thing has one page.
export const hrefOf = (view, node) => pagePath(view, node) || explorePath(view, node.id);

// A stop of the line of stops is several kinds of thing together: what the Tables list shows for
// it, under the stop's own name and number.
export const KIND_SETS = {
  tables: { kinds: ["fact", "dimension", "other"], label: "Tables", says: "Facts, dimensions and other tables" },
  raw: { kinds: ["source", "seed"], label: "Raw data", says: "Raw tables and seeds" },
};

// The Tables list, with a kind (or a stop's kinds: "tables", "raw") or a folder picked, or a search made.
export function tablesPath(view, { role = null, folder = null, search = null } = {}) {
  const query = new URLSearchParams();
  if (role) query.set("role", role);
  if (folder) query.set("folder", folder);
  if (search) query.set("search", search);
  const text = query.toString();
  return `${view.settings.basePath}/models${text ? `?${text}` : ""}`;
}
