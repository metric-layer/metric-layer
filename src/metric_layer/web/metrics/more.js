// The rest of a metric's page, folded: one card of rows that open in place, each named by what
// it gives you and with a one-line summary of what is inside. Nothing here says again what the
// page above already says (its type, aggregation, expression, filter, format, category).
//
//   Group by              the ways to group it under the entity each belongs to, with the name a
//                         query uses; a click on one, or on the entity itself, groups the chart
//                         above. Dates, by their query names, below.
//   Used in               dashboards by title, plans, forecasts
//   Related metrics       each a link, with why in plain words
//   Ask for it            its name in queries, the terminal command and the AI tool's
//                         arguments, each with Copy
//   Where it comes from   the table it is counted from and the file that defines it, as links
//                         (Where it's defined in ml dev's own frame: metrics.js draws the line
//                         of stops above this card, which says where it comes from)
//                         (the table's own page has its columns, links and SQL); which way is
//                         good; what a forecast predicts and how far off it was; tags; and what
//                         other modules add (registerMetricSection)
//   Recent explores       the last ten, kept in this browser
//
// moreCard(metric, view, {onSplit, extras, recents}) -> {node, open(key), setSplit(name)}, or
// null when no row has anything to say. A row with nothing to say isn't drawn. The rows
// someone left open are remembered in this browser (localStorage, keyed by apiBase).
// Where it comes from keeps the key "developers", and open("developers", ".dev-recent") opens
// Recent explores: hosts, other modules and the chart's menu ask by those names, from when both
// sat in a row called For developers.

import { openFileButton } from "../dashboard.js";
import { el, steadily } from "../dom.js";
import { share } from "../format.js";
import { icon } from "../icons.js";
import { readStored, storageKey, writeStored } from "../theme.js";
import { copyText } from "../logs.js";
import { fileChip } from "../lineage/parts.js";
import { inData } from "../pages/data.js";
import { exampleQuery } from "./describe.js";
import { metricPath, modelPath, pageLink } from "./tiles.js";

const SEARCH_PAST = 12; // more ways to group than this get a search box
const WHY = {
  "an input": "part of its calculation",
  "made from it": "calculated from it",
  "shares its inputs": "shares a part with it",
  "same semantic model": "from the same table",
};
let made = 0;

const list = (value) => (Array.isArray(value) ? value.filter((each) => each != null && each !== "") : []);
const capital = (text) => String(text || "").charAt(0).toUpperCase() + String(text || "").slice(1);
const some = (names, most = 3) => (names.length > most ? `${names.slice(0, most).join(", ")} and ${names.length - most} more` : names.join(", "));

// ---- a row that opens ----

function fold(key, title, summary, body, kept) {
  const id = `fold-${++made}`;
  const content = el("div", { class: "fold-body", id, role: "region", "aria-label": title });
  content.hidden = true;
  const head = el("button", { type: "button", class: "fold-head", "aria-expanded": "false", "aria-controls": id },
    el("span", { class: "fold-title" }, title), el("span", { class: "fold-sum" }, summary), icon("chevron", 16));
  let filled = false;
  const set = (open) => {
    if (open && !filled) {
      filled = true;
      content.append(...[body()].flat(3).filter(Boolean));
    }
    content.hidden = !open;
    head.setAttribute("aria-expanded", String(open));
  };
  head.addEventListener("click", () => {
    set(content.hidden);
    kept.write(key, !content.hidden);
  });
  const node = el("div", { class: "fold" }, el("h2", { class: "fold-heading" }, head), content);
  node.dataset.fold = key;
  if (kept.read().includes(key)) set(true);
  return { node, head, content, open: () => set(true) };
}

function remembered(view) {
  const storage = storageKey(view.settings.apiBase, "metric-rows");
  const read = () => {
    try {
      const found = JSON.parse(readStored(storage) || "[]");
      return Array.isArray(found) ? found.filter((each) => typeof each === "string") : [];
    } catch (_) {
      return [];
    }
  };
  return { read, write: (key, open) => writeStored(storage, JSON.stringify([...read().filter((each) => each !== key), ...(open ? [key] : [])])) };
}

const rows = (items) => el("ul", { class: "fold-rows" }, items.map(([what, why]) => el("li", {}, el("span", { class: "fold-what" }, what), why ? el("span", { class: "fold-why" }, why) : null)));

// ---- Group by ----

const KEY = / key$/; // the server calls an entity "Channel key"; as a heading it is Channel
const WIDE = 8; // an entity with more dimensions than this takes the whole width

// The ways to group, by the entity they belong to: channel__medium is Channel's, and
// channel__channel_group__owner is Channel › Channel group's. `entity` is what groups by the entity
// itself; the entity of the metric's own rows has none, since that is a line for every row.
function byEntity(dimensions) {
  const groups = new Map();
  const labels = new Map(dimensions.filter((each) => each.kind === "entity").map((each) => [each.name, String(each.label || "").replace(KEY, "")]));
  const labelOf = (path) => labels.get(path) || capital(path.split("__").pop().replace(/_/g, " "));
  const group = (path) => {
    if (!groups.has(path)) {
      const steps = path ? path.split("__") : [];
      groups.set(path, { label: steps.map((_, at) => labelOf(steps.slice(0, at + 1).join("__"))).join(" › "), entity: null, dimensions: [] });
    }
    return groups.get(path);
  };
  for (const each of dimensions) {
    if (each.kind === "entity") group(each.name).entity = each;
    else group(each.name.split("__").slice(0, -1).join("__")).dimensions.push(each);
  }
  return [...groups.values()].sort((a, b) => a.label.localeCompare(b.label));
}

function splits(metric, view, onSplit) {
  const found = list(metric.dimensions).filter((each) => each && each.name && each.kind !== "time");
  if (!found.length) return null;
  const buttons = new Map();
  let current = "";
  // What a pick did, said under the options: the chart is above, maybe out of sight. On a phone it is
  // two lines or three, so it is said steadily: a line less at the end of the page would move it.
  const note = el("p", { class: "split-note", role: "status" });
  const press = () => {
    for (const [name, button] of buttons) button.setAttribute("aria-pressed", String(name === current));
    const picked = found.find((each) => each.name === current);
    steadily(note, view.main, () => {
      note.textContent = picked ? `The chart is grouped by ${picked.label || picked.name}.` : "Pick one to group the chart by it.";
    });
  };
  // The label people read, and quietly the name a query uses.
  const option = (each, text, more = "") => {
    const button = el("button", { type: "button", class: `split-option${more}`, "aria-pressed": "false", title: `Group the chart by ${each.label || each.name}` },
      el("span", { class: "split-label" }, text), el("code", { class: "split-name" }, each.name));
    button.setAttribute("aria-label", each.label || each.name);
    button.dataset.dimension = each.name;
    button.addEventListener("click", () => onSplit(each.name === current ? "" : each.name));
    buttons.set(each.name, button);
    return button;
  };
  const body = () => {
    const groups = byEntity(found);
    const nodes = groups.map(({ label, entity, dimensions }) => el("div", {
      class: `split-group${groups.length === 1 || dimensions.length > WIDE ? " wide" : ""}`, role: "group", "aria-label": label || "Dimensions" },
    entity ? option(entity, label, " split-entity") : label ? el("div", { class: "split-entity" }, label) : null,
    dimensions.length ? el("div", { class: "split-grid" }, dimensions.map((each) => option(each, each.label || each.name))) : null));
    const grid = el("div", { class: "split-groups", role: "group", "aria-label": "Group the chart by" }, nodes);
    press();
    // Dates aren't in the grid (every metric has time), but a query can name them: said once, quietly.
    const dates = list(metric.dimensions).filter((each) => each && each.name && each.kind === "time");
    const also = dates.length ? el("p", { class: "split-also" }, el("span", { class: "split-also-word" }, "Also in queries"),
      dates.map((each) => el("code", { class: "split-name", title: `${each.label || each.name} (a date)` }, each.name))) : null;
    if (found.length <= SEARCH_PAST) return [grid, note, also];
    const none = el("p", { class: "muted split-none", role: "status" });
    none.hidden = true;
    const input = el("input", { type: "search", class: "field split-search", placeholder: `Search ${found.length} ways to group`, "aria-label": `Search ${found.length} ways to group`, autocomplete: "off", spellcheck: "false" });
    input.addEventListener("input", () => {
      const asked = input.value.trim().toLowerCase();
      const matches = (each) => !asked || String(each.label || "").toLowerCase().includes(asked) || each.name.toLowerCase().includes(asked);
      let shown = 0;
      groups.forEach(({ entity, dimensions }, at) => {
        const kept = dimensions.filter(matches);
        for (const each of dimensions) buttons.get(each.name).hidden = !kept.includes(each);
        // An entity stays over any of its dimensions that match, so what is left still says whose it is.
        nodes[at].hidden = !kept.length && !(entity && matches(entity));
        shown += nodes[at].hidden ? 0 : 1;
      });
      none.hidden = shown > 0;
      none.textContent = shown ? "" : `Nothing matches “${input.value.trim()}”.`;
    });
    return [input, grid, none, note, also];
  };
  const named = found.filter((each) => each.kind !== "entity");
  return {
    key: "split", title: "Group by", summary: some((named.length ? named : found).map((each) => each.label || each.name)), body,
    setSplit(name) {
      current = name || "";
      press();
    },
  };
}

// ---- Used in ----

function usedIn(metric, view) {
  const { basePath } = view.settings;
  const titles = new Map((view.dashboards || []).map((each) => [each.name, each]));
  const dashboards = list(metric.dashboards).map((name) => ({ name, title: (titles.get(name) || {}).title || name }));
  const plans = list(metric.plans);
  const forecasts = list(metric.predictedBy);
  if (!dashboards.length && !plans.length && !forecasts.length) return null;
  const names = [...dashboards.map((each) => each.title), ...plans.map((name) => `the plan ${name}`), ...forecasts.map((name) => `the forecast ${name}`)];
  return {
    key: "used", title: "Used in", summary: some(names),
    body: () => rows([
      ...dashboards.map((each) => [pageLink(view, `${basePath}/dashboards/${encodeURIComponent(each.name)}`, each.title, { class: "catalog-link" }), "dashboard"]),
      ...plans.map((name) => [el("span", { class: "fold-name" }, name), "a plan with a target for it"]),
      ...forecasts.map((name) => [pageLink(view, metricPath(view, name), name, { class: "catalog-link" }), "a forecast of it"]),
    ]),
  };
}

// ---- Related metrics ----

function related(metric, view) {
  const found = list(metric.related).filter((each) => each && each.name);
  if (!found.length) return null;
  return {
    key: "related", title: "Related metrics", summary: some(found.map((each) => each.label || each.name), 4),
    body: () => rows(found.map((each) => [
      pageLink(view, metricPath(view, each.name), each.label || each.name, { class: "catalog-link" }), WHY[each.why] || each.why || null])),
  };
}

// ---- Ask for it ----

function askFor(metric) {
  const example = exampleQuery(metric);
  const command = metric.example && typeof metric.example.command === "string" ? metric.example.command : "";
  const body = () => {
    const copy = el("button", { type: "button", class: "plain small" }, icon("copy", 14), "Copy");
    copy.setAttribute("aria-label", "Copy: the name in queries");
    copy.addEventListener("click", () => copyText(copy.closest(".ml"), metric.name, "Name copied."));
    return el("div", { class: "ask" },
      el("div", { class: "ask-name" }, el("span", { class: "describe-sub" }, "Its name in queries"), el("code", { class: "dev-name" }, metric.name), copy),
      example.length ? el("div", { class: "dev-example" }, example) : null);
  };
  return { key: "ask", title: "Ask for it", summary: command ? el("code", { class: "fold-code" }, command) : ["Its name in queries ", el("code", { class: "dev-name" }, metric.name)], body };
}

// ---- Where it comes from ----

const facts = (pairs) => {
  const kept = pairs.filter(Boolean);
  if (!kept.length) return null;
  return el("dl", { class: "dev-facts" }, kept.map(([name, value, words]) => el("div", { class: "dev-fact" }, el("dt", {}, name), el("dd", { class: words ? "words" : "" }, value))));
};

function source(metric, view, extras) {
  const model = metric.model || {};
  const definition = metric.definition || {};
  const drawn = extras.filter(Boolean);
  const good = metric.good === "up" || metric.good === "down" ? `${capital(metric.good)} is good${metric.goodGuessed ? " (guessed from the name)" : ""}` : null;
  const tags = list(metric.tags);
  if (!metric.modelName && !model.file && !good && !tags.length && !drawn.length) return null;
  const body = () => {
    const open = view.features.openFile && model.file ? openFileButton(view, { metric: metric.name }) : null;
    if (open) open.classList.add("small");
    return [facts([
      metric.modelName ? ["Counted from", [pageLink(view, modelPath(view, metric.modelName), metric.modelName, { class: "catalog-link" }),
        el("span", { class: "dev-note" }, "its columns, links and SQL are on the table's page")], true] : null,
      // In ml dev's own frame the file is the link it is on a table's page: a press opens it, or copies its path.
      model.file ? ["Defined in", inData(view) ? el("span", { class: "dev-file" }, fileChip(view, model.file, "The file that defines it", () => view.client(view.signal).post("/open", { metric: metric.name }), { whole: true }))
        : [el("span", { class: "dev-file" }, model.file), open]] : null,
      metric.predicted ? ["Predicts", metric.predicts || "a metric"] : null,
      metric.predicted && typeof metric.heldOutError === "number" ? ["Held-out error", `${share(metric.heldOutError)} a day`, true] : null,
      // The definition as it was written, where the page above can't say it: an answer with no
      // calculation to draw, and a filter in its own words.
      ...(metric.calculation ? [] : [
        definition.type || metric.kind ? ["Type", capital(definition.type || metric.kind), true] : null,
        metric.agg ? ["Aggregation", String(metric.agg).replace(/_/g, " "), true] : null,
        definition.numerator ? ["Numerator", definition.numerator] : null,
        definition.denominator ? ["Denominator", definition.denominator] : null,
        definition.expr ? ["Expression", definition.expr] : null,
      ]),
      definition.filter ? ["Filter, as written", String(definition.filter)] : null,
      good ? ["Change", good, true] : null,
      tags.length ? ["Tags", el("span", { class: "chips" }, tags.map((value) => el("span", { class: "chip" }, value))), true] : null,
      metric.group ? ["Group", metric.group, true] : null,
    ]), ...drawn.map((each) => el("div", { class: "dev-part dev-extra" }, each))];
  };
  // The row's key is still "developers": hosts and other modules open it by that name to reach
  // what they registered, from when it was called For developers. In ml dev's own frame the line
  // of stops above the card says where the metric comes from, so the row says what it holds.
  return { key: "developers", title: inData(view) ? "Where it's defined" : "Where it comes from", summary: [metric.modelName, model.file].filter(Boolean).join(" \u00b7 "), body };
}

// ---- Recent explores ----

function recent(recents) {
  if (!recents) return null;
  return { key: "recent", title: "Recent explores", summary: "The last 10, kept in this browser", body: () => el("section", { class: "dev-recent" }, recents) };
}

// ---- the card ----

export function moreCard(metric, view, { onSplit = () => {}, extras = [], recents = null } = {}) {
  const kept = remembered(view);
  const split = splits(metric, view, onSplit);
  const parts = [split, usedIn(metric, view), related(metric, view), askFor(metric), source(metric, view, extras), recent(recents)].filter(Boolean);
  const folds = new Map(parts.map((part) => [part.key, fold(part.key, part.title, part.summary, part.body, kept)]));
  const node = el("section", { class: "card more-card", "aria-label": "More about this metric" }, [...folds.values()].map((each) => each.node));
  return {
    node,
    // Opens a row and brings `inside` (a selector in it) into view.
    open(key, inside = null) {
      // The chart's menu asks for Recent explores by the row it used to sit in.
      const found = (inside === ".dev-recent" && folds.get("recent")) || folds.get(key);
      if (!found) return;
      found.open();
      const target = (inside && found.content.querySelector(inside)) || found.node;
      target.scrollIntoView({ block: "nearest" });
      (target.matches("a, button") ? target : target.querySelector("a, button") || found.head).focus({ preventScroll: true });
    },
    setSplit: (name) => split && split.setSplit(name),
  };
}
