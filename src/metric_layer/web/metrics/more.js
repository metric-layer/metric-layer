// The rest of a metric's page, folded: one card of rows that open in place, each with a
// one-line summary of what is inside.
//
//   Split it by       the ways to split it, by label; a click splits the chart above
//   Used in           dashboards by title, plans, forecasts
//   Related metrics   each a link, with why in plain words
//   For developers    the name to use in queries, the file, the raw definition, the table,
//                     every dimension's name, the example query, what other modules add
//                     (registerMetricSection: Joins), and Recent explores
//
// moreCard(metric, view, {onSplit, extras, recents}) -> {node, open(key), setSplit(name)}, or
// null when no row has anything to say. A row with nothing to say isn't drawn. The rows
// someone left open are remembered in this browser (localStorage, keyed by apiBase).

import { openFileButton } from "../dashboard.js";
import { el } from "../dom.js";
import { share } from "../format.js";
import { icon } from "../icons.js";
import { readStored, storageKey, writeStored } from "../theme.js";
import { groupCounts, loadDimensions } from "../controls/dimpicker.js";
import { exampleQuery } from "./describe.js";
import { metricPath, modelPath, pageLink } from "./tiles.js";

const SEARCH_PAST = 12; // more ways to split than this get a search box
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

// ---- Split it by ----

function splits(metric, onSplit) {
  const found = list(metric.dimensions).filter((each) => each && each.name && each.kind !== "time" && each.kind !== "entity");
  if (!found.length) return null;
  const buttons = new Map();
  let current = "";
  const press = () => {
    for (const [name, button] of buttons) button.setAttribute("aria-pressed", String(name === current));
  };
  const body = () => {
    const grid = el("div", { class: "split-grid", role: "group", "aria-label": "Split the chart by" });
    for (const each of found) {
      const text = each.label || each.name;
      const button = el("button", { type: "button", class: "split-option", "aria-pressed": "false", title: `Split the chart by ${text}` }, text);
      button.dataset.dimension = each.name;
      button.addEventListener("click", () => onSplit(each.name === current ? "" : each.name));
      buttons.set(each.name, button);
      grid.append(button);
    }
    press();
    if (found.length <= SEARCH_PAST) return grid;
    const none = el("p", { class: "muted split-none", role: "status" });
    none.hidden = true;
    const input = el("input", { type: "search", class: "field split-search", placeholder: `Search ${found.length} ways to split`, "aria-label": `Search ${found.length} ways to split`, autocomplete: "off", spellcheck: "false" });
    input.addEventListener("input", () => {
      const asked = input.value.trim().toLowerCase();
      let shown = 0;
      for (const each of found) {
        const match = !asked || String(each.label || "").toLowerCase().includes(asked) || each.name.toLowerCase().includes(asked);
        buttons.get(each.name).hidden = !match;
        shown += match ? 1 : 0;
      }
      none.hidden = shown > 0;
      none.textContent = shown ? "" : `Nothing matches “${input.value.trim()}”.`;
    });
    return [input, grid, none];
  };
  return {
    key: "split", title: "Split it by", summary: some(found.map((each) => each.label || each.name)), body,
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

// ---- For developers ----

const facts = (title, pairs, note = null) => {
  const kept = pairs.filter(Boolean);
  if (!kept.length) return null;
  return el("section", { class: "dev-part" }, el("h3", {}, title, note),
    el("dl", { class: "dev-facts" }, kept.map(([name, value, words]) => el("div", { class: "dev-fact" }, el("dt", {}, name), el("dd", { class: words ? "words" : "" }, value)))));
};

function developers(metric, view, { extras, recents }) {
  const body = () => {
    const { basePath } = view.settings;
    const definition = metric.definition || {};
    const model = metric.model || {};
    const good = metric.good === "up" || metric.good === "down" ? `${capital(metric.good)} is good${metric.goodGuessed ? " (guessed from the name)" : ""}` : null;
    const open = view.features.openFile && model.file ? openFileButton(view, { metric: metric.name }) : null;
    if (open) open.classList.add("small");
    const dimensions = list(metric.dimensions).filter((each) => each && each.name);
    // The dimensions counted by join path, as the picker groups them: "Brand 2 · Channel 3 · Time 2".
    const counts = el("span", { class: "dev-note dimension-counts" });
    loadDimensions({ api: view.api }, [metric.name]).then((found) => {
      if (!view.stale()) counts.textContent = groupCounts(found.groups).map((each) => `${each.label} ${each.count}`).join(" \u00b7 ");
    }, () => {});
    const chips = (values) => el("span", { class: "chips" }, values.map((value) => el("span", { class: "chip" }, value)));
    const example = exampleQuery(metric);
    return el("div", { class: "dev-grid" },
      facts("Definition", [
        ["Name in queries", el("code", { class: "dev-name" }, metric.name)],
        model.file ? ["File", [el("span", { class: "dev-file" }, model.file), open]] : null,
        ["Type", capital(definition.type || metric.kind || ""), true],
        metric.agg ? ["Aggregation", String(metric.agg).replace(/_/g, " "), true] : null,
        definition.numerator ? ["Numerator", definition.numerator] : null,
        definition.denominator ? ["Denominator", definition.denominator] : null,
        definition.expr ? ["Expression", definition.expr] : null,
        ["Filter", definition.filter ? String(definition.filter) : "None", !definition.filter],
        ["Format", capital(metric.format || "count"), true],
        good ? ["Change", good, true] : null,
        metric.predicted ? ["Predicts", metric.predicts || "a metric"] : null,
        metric.predicted && typeof metric.heldOutError === "number" ? ["Held-out error", `${share(metric.heldOutError)} a day`, true] : null,
      ]),
      facts("Where it's counted", [
        metric.modelName ? ["Table", pageLink(view, modelPath(view, metric.modelName), metric.modelName, { class: "mono-link" })] : null,
        model.semanticModel ? ["Semantic model", model.semanticModel] : null,
        model.relation ? ["Relation", model.relation] : null,
        ["Base grain", metric.baseGrain || "day", true],
        ["Grains", list(metric.grains).join(", "), true],
        list(metric.dashboards).length ? ["Dashboards", el("span", { class: "link-list" }, list(metric.dashboards).map((name) =>
          pageLink(view, `${basePath}/dashboards/${encodeURIComponent(name)}`, name, { class: "mono-link" })))] : null,
      ]),
      facts("In the catalog", [
        metric.category ? ["Category", pageLink(view, `${basePath}/metrics?${new URLSearchParams({ category: metric.category })}`, metric.category, { class: "catalog-link" }), true] : null,
        list(metric.synonyms).length ? ["Synonyms", chips(list(metric.synonyms)), true] : null,
        metric.owner ? ["Owner", metric.owner, true] : null,
        list(metric.tags).length ? ["Tags", chips(list(metric.tags)), true] : null,
        metric.group ? ["Group", metric.group, true] : null,
        // ml dev's own page says a bookmark and where it is set at the top (origin.js).
        typeof metric.featured === "boolean" && !(metric.featured && view.settings.chrome === "full")
          ? ["Featured", metric.featured ? "Yes" : "No", true] : null,
        metric.certified ? ["Certified", "Yes", true] : null,
      ]),
      dimensions.length ? el("section", { class: "dev-part dev-wide" }, el("h3", {}, "Dimensions", counts),
        el("dl", { class: "dev-facts dev-dimensions" }, dimensions.map((each) => el("div", { class: "dev-fact" },
          el("dt", {}, each.label || each.name, each.kind === "entity" || each.kind === "time" ? [" ", el("span", { class: "dev-kind" }, each.kind === "entity" ? "key" : "time")] : null),
          el("dd", {}, each.name))))) : null,
      example.length ? el("section", { class: "dev-part dev-wide dev-example" }, el("h3", {}, "Ask for it"), example) : null,
      ...extras.map((each) => el("div", { class: "dev-part dev-wide dev-extra" }, each)),
      recents ? el("section", { class: "dev-part dev-wide dev-recent" }, el("h3", {}, "Recent explores", el("span", { class: "dev-note" }, "The last 10 · kept in this browser")), recents) : null);
  };
  return {
    key: "developers", title: "For developers", body,
    summary: ["Name in queries ", el("code", { class: "dev-name" }, metric.name), ", file, table, dimensions, example query"],
  };
}

// ---- the card ----

export function moreCard(metric, view, { onSplit = () => {}, extras = [], recents = null } = {}) {
  const kept = remembered(view);
  const split = splits(metric, onSplit);
  const parts = [split, usedIn(metric, view), related(metric, view), developers(metric, view, { extras, recents })].filter(Boolean);
  const folds = new Map(parts.map((part) => [part.key, fold(part.key, part.title, part.summary, part.body, kept)]));
  const node = el("section", { class: "card more-card", "aria-label": "More about this metric" }, [...folds.values()].map((each) => each.node));
  return {
    node,
    // Opens a row and brings `inside` (a selector in it) into view.
    open(key, inside = null) {
      const found = folds.get(key);
      if (!found) return;
      found.open();
      const target = (inside && found.content.querySelector(inside)) || found.node;
      target.scrollIntoView({ block: "nearest" });
      (target.matches("a, button") ? target : target.querySelector("a, button") || found.head).focus({ preventScroll: true });
    },
    setSplit: (name) => split && split.setSplit(name),
  };
}
