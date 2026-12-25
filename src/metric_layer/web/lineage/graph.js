// The project as a graph to walk (GET /lineage): everything from the raw data to the dashboards,
// with the way the data flows between them and the joins between tables. Read once for each
// build, then indexed, so stepping from one thing to the next asks the server nothing.
//
//   nodes   {id, kind, name, label, description, file, role?, rows?, metrics?, format?, featured?, predicted?}
//           kind: source, seed, model, snapshot, python, forecast, metric, dashboard
//           role (tables): fact, dimension, step (a table only other tables are built from), seed, other
//   edges   [from, to], the way the data flows
//   links   joins: {from, to, column, key, entity, kind}, from the table that points to the one it points at
//
// Two things here are never mixed up: what a thing is built from and feeds (edges), and what a
// table joins to (links).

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

function index(answer) {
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
  const graph = { nodes, up, down, joinsTo, joinedBy };
  for (const list of [up, down]) for (const [key, ids] of list) list.set(key, [...new Set(ids)].sort((a, b) => order(graph, a) - order(graph, b) || label(nodes.get(a)).localeCompare(label(nodes.get(b)))));
  return graph;
}

// A thing's name as people read it; a Python file by its last folder and name.
export const label = (node) => {
  const text = String((node && (node.label || node.name)) || "");
  return node && node.kind === "python" ? text.split("/").slice(-2).join("/") : text;
};

// A long name with places to break after each _ and /, so it never breaks inside a word.
export const soft = (text) => String(text).split(/(?<=[_/])/).flatMap((part, at) => (at ? [document.createElement("wbr"), part] : [part]));

// ---- what a thing is ----

// The stages of a project, in the order the data moves through them.
export const STAGES = [
  { key: "raw", one: "Raw data", many: "Raw data", says: "Sources and seeds: where the data comes in" },
  { key: "step", one: "Step", many: "Steps", says: "Tables only other tables are built from: staging and in-between" },
  { key: "dimension", one: "Dimension", many: "Dimensions", says: "What you group by" },
  { key: "fact", one: "Fact", many: "Facts", says: "What you count" },
  { key: "other", one: "Table", many: "Other tables", says: "Tables nothing is counted from" },
  { key: "predict", one: "Prediction", many: "Predictions", says: "Forecasts and the project's own Python models" },
  { key: "metric", one: "Metric", many: "Metrics", says: "The numbers people ask for" },
  { key: "dashboard", one: "Dashboard", many: "Dashboards", says: "Where the numbers are shown" },
];
const STAGE_AT = new Map(STAGES.map((stage, at) => [stage.key, at]));

export function stageOf(node) {
  if (!node) return "other";
  if (node.kind === "source" || node.kind === "seed") return "raw";
  if (node.kind === "metric" || node.kind === "dashboard") return node.kind;
  if (node.kind === "python" || node.kind === "forecast") return "predict";
  return ["fact", "dimension", "step"].includes(node.role) ? node.role : "other";
}
const order = (graph, id) => STAGE_AT.get(stageOf(graph.nodes.get(id))) ?? 9;

// The word for one thing, and the drawing that goes with it.
const WORDS = { source: "Source", seed: "Seed", snapshot: "Snapshot", python: "Python model", forecast: "Forecast", metric: "Metric", dashboard: "Dashboard" };
const ROLE_WORDS = { fact: "Fact", dimension: "Dimension", step: "Step", seed: "Seed" };
export const kindWord = (node) => (node.kind === "model" || node.kind === "snapshot" ? ROLE_WORDS[node.role] || WORDS[node.kind] || "Table" : WORDS[node.kind] || "Table");
const GLYPHS = { source: "database", seed: "seed", python: "code", forecast: "trend", metric: "metric", dashboard: "dashboard" };
const ROLE_GLYPHS = { fact: "fact", dimension: "dimension", step: "step", seed: "seed" };
export const kindGlyph = (node) => (node.kind === "model" || node.kind === "snapshot" ? ROLE_GLYPHS[node.role] || "table" : GLYPHS[node.kind] || "table");
export const kindIcon = (node, size = 14) => icon(kindGlyph(node), size);

// What a thing is, in a sentence.
export function sentenceOf(node) {
  if (node.kind === "source") return "A source: raw data loaded into the warehouse from outside.";
  if (node.kind === "seed") return "A seed: a CSV file kept in the project and loaded as a table.";
  if (node.kind === "python") return "The project's own Python model: it reads metrics and writes a table of predictions.";
  if (node.kind === "forecast") return "A forecast: ml predicts a metric ahead and keeps the days in a table.";
  if (node.kind === "metric") return "A metric: a number people ask for.";
  if (node.kind === "dashboard") return "A dashboard: where metrics are shown.";
  return { fact: "A fact table: what you count, one row for each thing that happened.",
    dimension: "A dimension table: what you group by, one row for each customer, product or day.",
    step: "A step: a table only other tables are built from." }[node.role] || "A table nothing is counted from.";
}

export const isTable = (node) => Boolean(node && ["model", "seed", "snapshot"].includes(node.kind));

// ---- walking ----

// Everything upstream (way "up") or downstream ("down") of a thing, nearest first.
export function reach(graph, id, way) {
  const next = way === "up" ? graph.up : graph.down;
  const seen = new Set([id]);
  const found = [];
  let edge = [id];
  while (edge.length) {
    const after = [];
    for (const at of edge) {
      for (const to of next.get(at) || []) {
        if (seen.has(to)) continue;
        seen.add(to);
        found.push(to);
        after.push(to);
      }
    }
    edge = after;
  }
  return found;
}

// The same, by stage, in the order of the pipeline: [{stage, ids}].
export function byStage(graph, ids) {
  const groups = new Map();
  for (const id of ids) {
    const key = stageOf(graph.nodes.get(id));
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(id);
  }
  return STAGES.filter((stage) => groups.has(stage.key)).map((stage) => ({ stage, ids: groups.get(stage.key) }));
}

// How much hangs on a thing: what a list of starting points is sorted by.
export function weight(graph, id) {
  const node = graph.nodes.get(id);
  return (graph.up.get(id) || []).length + (graph.down.get(id) || []).length + (graph.joinedBy.get(id) || []).length
    + (node && node.featured ? 100 : 0) + (node && node.metrics ? node.metrics * 2 : 0);
}

// ---- finding ----

// The things whose name or label holds the words typed, best first: a name that starts with
// them, then a word in it that does, then anywhere.
export function find(graph, text, most = 12) {
  const words = String(text || "").toLowerCase().split(/[\s_]+/).filter(Boolean);
  if (!words.length) return [];
  const scored = [];
  for (const node of graph.nodes.values()) {
    const name = String(node.name || "").toLowerCase();
    const shown = label(node).toLowerCase();
    const both = `${shown} ${name}`.replace(/_/g, " ");
    if (!words.every((word) => both.includes(word))) continue;
    const whole = words.join(" ");
    const flat = name.replace(/_/g, " ");
    const score = shown === whole || flat === whole ? 0 : shown.startsWith(whole) || flat.startsWith(whole) ? 1
      : new RegExp(`(^|\\s)${words[0].replace(/[.*+?^${}()|[\]\\]/g, "\\$&")}`).test(both) ? 2 : 3;
    scored.push([score, STAGE_AT.get(stageOf(node)) ?? 9, both.length, node.id]);
  }
  scored.sort((a, b) => a[0] - b[0] || a[2] - b[2] || a[1] - b[1] || (a[3] < b[3] ? -1 : 1));
  return scored.slice(0, most).map((each) => each[3]);
}

// ---- addresses ----

export const explorePath = (view, id = null) => `${view.settings.basePath}/relationships${id ? `?${new URLSearchParams({ focus: id })}` : ""}`;

// A thing's own page, when it has one.
export function pagePath(view, node) {
  const { basePath } = view.settings;
  if (isTable(node)) return `${basePath}/models/${encodeURIComponent(node.name)}`;
  if (node.kind === "metric") return `${basePath}/metrics/${encodeURIComponent(node.name)}`;
  if (node.kind === "dashboard") return `${basePath}/dashboards/${encodeURIComponent(node.name)}`;
  return null;
}
