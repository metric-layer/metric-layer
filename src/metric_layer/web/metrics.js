// The Metrics page (contracts.md 2.5.7; board 3).
//
// /metrics lists every metric: its label, name, description, kind, format,
// dimensions and the dashboards using it. The search box asks the server
// (GET /metrics?search=…), and when its answer has `facets` (tags, groups,
// models, kinds with their counts) they are drawn as chips that narrow the list.
//
// /metrics/{name} is one metric, in four parts: what it is (category, name,
// description), How it's calculated (metrics/calculation.js), How it's doing (a
// number with its change and one chart through POST /explore, with dates, grain,
// group by and filters; the table, the SQL and the CSV are in its menu), and the
// rest folded (metrics/more.js): Group by, Used in, Related metrics, For
// developers. The explorer's view lives in the link, like a dashboard's, and the
// last 10 explores are kept in this browser as Recent explores (localStorage,
// keyed by apiBase).
//
// Other modules add to these pages through registry.js: sections on a metric's
// page (registerMetricSection; SECTIONS is that list; they are drawn in For
// developers), items in a metric row's menu and buttons on a metric's page
// (registerMetricAction), and controls in the explorer (registerExplorerControl;
// behind the menu's "Add conditions"). Each gets the page's view, with
// view.host (propose, applyOverride, removeOverride) and view.writes.

import { blockMenu } from "./blockmenu.js";
import { el, steadily } from "./dom.js";
import { theme as themeOf } from "./colors.js";
import { fmt, periodLabel, plural, rangeLabel, share } from "./format.js";
import { fileLine } from "./fileline.js";
import { icon } from "./icons.js";
import { picked as legendPicks } from "./legend.js";
import { giveWay } from "./motion.js";
import { ALL, pickRequest, pickText } from "./picks.js";
import { allowed, explorerControls, metricActions, metricBadges, metricSections, metricsList } from "./registry.js";
import { href } from "./router.js";
import { sampleNote } from "./samples.js";
import { sqlPanel } from "./sql.js";
import { readStored, storageKey, writeStored } from "./theme.js";
import { key } from "./tooltip.js";
import { toast } from "./toast.js";
import { isDay, normal, rangePath, readUrl, resolveRange, writeUrl } from "./url.js";
import { emptyState, errorCard, notes, skeleton } from "./blocks/frame.js";
import { change as statChange } from "./blocks/stat.js";
import { timeChart } from "./blocks/timechart.js";
import { dateControl } from "./controls/dates.js";
import { dimPicker } from "./controls/dimpicker.js";
import { filterControl } from "./controls/filters.js";
import { grainLabel, grainSwitch } from "./controls/switches.js";
import { downloadCsv, fileName } from "./export/csv.js";
import { loadGraph } from "./lineage/graph.js";
import { fileChip, lineageStyles, lost, sqlLinks, strip, tile, wayback } from "./lineage/parts.js";
import { calculationCard } from "./metrics/calculation.js";
import { moreCard } from "./metrics/more.js";
import { bookmarkOrigin, forecastOrigin, originFact, predictedTag } from "./metrics/origin.js";
import { catalogStyles, metricPath } from "./metrics/tiles.js";
import { inData } from "./pages/data.js";

export const SECTIONS = metricSections();

// The actions this role may use, each run with the metric and the page's view.
const actionsFor = (view) => metricActions().filter((action) => allowed(view, action.action));
function runAction(action, metric, view) {
  try {
    Promise.resolve(action.onClick(metric, view)).catch((error) => console.error(error));
  } catch (error) {
    console.error(error);
  }
}

// What another module draws; one that fails is left out, and says so in the console.
function drawn(render, ...args) {
  try {
    return render(...args) || null;
  } catch (error) {
    console.error(error);
    return null;
  }
}

const capital = (text) => String(text || "").charAt(0).toUpperCase() + String(text || "").slice(1);
const FACETS = { tags: "tag", groups: "group", models: "model", kinds: "kind" }; // a facet's key -> its query parameter
const FACET_NAMES = { tags: "Tags", groups: "Groups", models: "Models", kinds: "Kinds" };
const KEPT = 10;
const EXPLORE_DATES = "last_90_days"; // by week, against the 90 days before
// A forecast opens on its own days, by day: the ones it was tried on, and the ones ahead.
const forecastDates = ({ first, last } = {}) => (first && last ? `between_${first}_${last}` : EXPLORE_DATES);
const EXPLORE_COMPARE = "previous_period";
const FINE = ["second", "minute", "hour"]; // grains finer than a day: off the switch, behind the menu
const EXPLORE_PRESETS = ["last_7_days", "last_30_days", "last_90_days", "last_10_weeks", "last_12_months", "this_month", "previous_month", "this_year", "all"];

export async function renderMetricsPage(main, view, name) {
  const list = metricsList(); // another module's list (registerMetricsList), else the page's own
  if (name == null) await (list ? list(main, view) : listPage(main, view));
  else await detailPage(main, view, name);
}

function link(view, to, text, attrs = {}) {
  return el("a", {
    href: to, ...attrs,
    onclick: (event) => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      view.go(to);
    },
  }, text);
}

const predictedBadge = (metric) => (metric.predicted ? el("span", { class: "predicted-badge" }, key(null, "dash"),
  `predicts ${metric.predicts || "a metric"}${typeof metric.heldOutError === "number" ? ` · held-out error ${share(metric.heldOutError)}` : ""}`) : null);

const dimensionChips = (metric) => {
  const seen = new Set();
  const chips = [];
  for (const dimension of metric.dimensions || []) {
    const text = dimension.kind === "time" ? "Time" : dimension.label || dimension.name;
    if (seen.has(text)) continue;
    seen.add(text);
    chips.push(el("span", { class: "chip" }, text));
  }
  return chips;
};

const dashboardLinks = (view, metric) => (metric.dashboards || []).map((each) =>
  link(view, href(view.settings.basePath, { page: "dashboard", name: each }), each, { class: "mono-link" }));

// ---- the list ----------------------------------------------------------------------------

async function listPage(main, view) {
  const { basePath } = view.settings;
  const query = new URLSearchParams(view.route.query);
  const pathFor = () => {
    const text = query.toString();
    return `${href(basePath, { page: "metrics" })}${text ? `?${text}` : ""}`;
  };
  if (view.settings.chrome === "full") document.title = "Metrics";

  const input = el("input", { type: "search", class: "field search-field", placeholder: "Name, label or description", "aria-label": "Search metrics", autocomplete: "off", spellcheck: "false" });
  input.value = query.get("search") || "";
  const count = el("p", { class: "description", "aria-live": "polite" });
  const facets = el("div", { class: "facets" });
  const body = el("div", { class: "metrics-body" }, skeleton());
  let total = null;
  let asked = 0;
  let timer = null;

  let list = []; // the metrics on screen; Show more adds the server's next page to them
  async function load({ more = null } = {}) {
    const call = ++asked;
    const asking = new URLSearchParams(query);
    if (more) asking.set("cursor", more);
    const text = asking.toString();
    const narrowed = Boolean(query.toString());
    let found;
    try {
      // The size of the whole list comes from the answer's `total`, or from an unfiltered ask, once.
      if (total === null && narrowed) {
        const [all, some] = await Promise.all([view.api.get("/metrics"), view.api.get(`/metrics?${text}`)]);
        total = typeof all.total === "number" ? all.total : (all.metrics || []).length;
        found = some;
      } else {
        found = await view.api.get(`/metrics${text ? `?${text}` : ""}`);
        if (!narrowed) total = typeof found.total === "number" ? found.total : more ? total : (found.metrics || []).length;
      }
    } catch (error) {
      if (error.code === "aborted" || call !== asked) return;
      body.replaceChildren(errorCard(error, view));
      return;
    }
    if (call !== asked || view.stale()) return;
    list = more ? [...list, ...(found.metrics || [])] : found.metrics || [];
    const search = query.get("search") || "";
    const matching = typeof found.total === "number" ? found.total : list.length; // every page's worth
    const whole = total ?? matching;
    const first = list.length < matching ? ` Showing the first ${list.length}.` : "";
    count.textContent = narrowed
      ? `${matching} of ${plural(whole, "metric")} match${matching === 1 ? "es" : ""}${search ? ` “${search}”` : ""}.${first}`
      : list.length < whole ? `Showing ${list.length} of ${plural(whole, "metric")}.`
        : `${plural(whole, "metric")}${list.some((m) => m.predicted) ? `, ${list.filter((m) => m.predicted).length} predicted` : ""}.`;
    if (!more) drawFacets(found.facets);
    if (!list.length) {
      body.replaceChildren(emptyState(narrowed ? `No metrics match${search ? ` “${search}”` : " these filters"}.` : "No metrics yet. The project's README.md shows how to add the first one."));
      return;
    }
    const next = typeof found.nextCursor === "string" && found.nextCursor ? found.nextCursor : null;
    const moreButton = next ? el("button", { type: "button", class: "plain show-more" }, "Show more") : null;
    moreButton?.addEventListener("click", () => {
      moreButton.disabled = true;
      load({ more: next });
    });
    body.replaceChildren(el("section", { class: "card metrics-card" },
      el("div", { class: "card-head" }, el("div", { class: "card-titles" }, el("h2", {}, narrowed ? "Matching metrics" : "All metrics"))),
      el("div", { class: "table-wrap" }, el("table", { class: "metrics-table" },
        el("thead", {}, el("tr", {}, ["Metric", "Kind", "Format", "Dimensions", "Dashboards"].map((text) => el("th", { scope: "col", class: "text" }, text)))),
        el("tbody", {}, list.map((metric) => row(metric))))),
      moreButton));
  }

  const actions = actionsFor(view);
  function row(metric) {
    const menu = actions.length ? blockMenu({
      title: metric.label || metric.name, label: `Actions: ${metric.label || metric.name}`, signal: view.signal,
      groups: [actions.map((action) => ({ label: action.label, glyph: "right", run: () => runAction(action, metric, view) }))],
    }) : null;
    const format = [capital(metric.format || "count"), typeof metric.currency === "string" ? metric.currency : metric.currency && metric.currency.dimension ? `set by ${metric.currency.dimension}` : null];
    const used = dashboardLinks(view, metric);
    return el("tr", { class: metric.predicted ? "predicted-row" : "" },
      el("th", { scope: "row", class: "text metric-cell" },
        el("div", { class: "metric-name" },
          link(view, href(basePath, { page: "metric", name: metric.name }), metric.label || metric.name, { class: "metric-link" }),
          el("code", { class: "name-chip" }, metric.name), menu),
        el("div", { class: `metric-description${metric.description ? "" : " none"}` }, metric.description || "No description"),
        predictedBadge(metric)),
      el("td", { class: "text", "data-label": "Kind" }, el("div", {}, capital(metric.kind || "")), metric.agg ? el("div", { class: "cell-sub" }, String(metric.agg).replace(/_/g, " ")) : null),
      el("td", { class: "text", "data-label": "Format" }, el("div", {}, format[0]), format[1] ? el("div", { class: "cell-sub" }, format[1]) : null),
      el("td", { class: "text", "data-label": "Dimensions" }, el("div", { class: "chips" }, dimensionChips(metric))),
      el("td", { class: "text", "data-label": "Dashboards" }, used.length ? el("div", { class: "link-list" }, used) : el("span", { class: "muted" }, "None")));
  }

  // The server's facets, as chips: a click narrows the list to that tag, group, model or kind.
  function drawFacets(found) {
    const groups = found && typeof found === "object" ? Object.keys(FACETS).filter((name) => Array.isArray(found[name]) && found[name].length) : [];
    facets.replaceChildren(...groups.map((name) => el("div", { class: "facet-group", role: "group", "aria-label": FACET_NAMES[name] },
      el("span", { class: "control-label" }, FACET_NAMES[name]),
      found[name].map(([value, n]) => {
        const on = query.get(FACETS[name]) === String(value);
        const chip = el("button", { type: "button", class: `chip-button${on ? " on" : ""}`, "aria-pressed": String(on) }, String(value), el("span", { class: "chip-count" }, String(n)));
        chip.addEventListener("click", () => {
          if (on) query.delete(FACETS[name]);
          else query.set(FACETS[name], String(value));
          view.setUrl(pathFor());
          load();
        });
        return chip;
      }))));
  }

  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      const text = input.value.trim();
      if (text) query.set("search", text);
      else query.delete("search");
      view.setUrl(pathFor(), { replace: true });
      load();
    }, 200);
  });
  view.signal.addEventListener("abort", () => clearTimeout(timer), { once: true });

  main.replaceChildren(
    el("div", { class: "head" },
      el("div", { class: "head-text" }, el("h1", {}, "Metrics"), count),
      el("label", { class: "control metrics-search" }, el("span", { class: "control-label" }, "Search metrics"), el("div", { class: "search-box" }, icon("search", 15), input))),
    facets, body);
  await load();
}

// ---- one metric ----------------------------------------------------------------------------
//
// Top to bottom: what it is (the category, the name, the description), how it's calculated
// (metrics/calculation.js), how it's doing (the explorer: a number, its change, one chart),
// and the rest folded (metrics/more.js). The file, the code name and the raw definition are
// in the last row, For developers.

const joined = (names) => (names.length < 3 ? names.join(" and ") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`);

async function detailPage(main, view, name) {
  const { basePath } = view.settings;
  // In ml dev's own frame, and a host's that turned `data` on, the page also says where the metric comes from, from the lineage graph:
  // the way back to raw data inside How it's calculated, and the line of stops below the chart.
  // A graph that can't be read leaves the page as it was.
  const flow = inData(view) ? Promise.all([loadGraph(view), lineageStyles(main)]).then(([found]) => found, () => null) : null;
  // The days the explorer opens on are asked for beside the metric, so its controls are whole from
  // the first drawing.
  const day = view.route.query.get("as_of");
  const early = { path: rangePath(view.route.query.get("dates") || EXPLORE_DATES, isDay(day) ? day : null) };
  early.answer = view.api.get(early.path);
  // In that frame a name the project doesn't have is said as that, with the way back to the list.
  const asked = view.api.get(`/metrics/${encodeURIComponent(name)}`).catch((error) => {
    if (!inData(view) || error.status !== 404) throw error;
    return { missing: error };
  });
  const [metric, , graph] = await Promise.all([asked, catalogStyles(main), flow, early.answer.catch(() => null)]);
  if (view.stale()) return;
  if (metric.missing) {
    const all = href(basePath, { page: "metrics" });
    document.title = `No metric named ${name} · Metrics`;
    main.replaceChildren(lost(view, { kind: "metric", name, crumbs: [["Metrics", all]], list: ["See all metrics", all],
      near: metric.missing.suggestions.map((each) => [each, metricPath(view, each)]) }));
    return;
  }
  const here = graph ? graph.nodes.get(`metric.${metric.name}`) : null;
  if (view.settings.chrome === "full") document.title = `${metric.label || metric.name} · Metrics`;
  const explorer = el("div", { class: "explore-area" });
  const buttons = actionsFor(view).map((action) => el("button", { type: "button", class: "plain", onclick: () => runAction(action, metric, view) }, action.label));
  const synonyms = (Array.isArray(metric.synonyms) ? metric.synonyms : []).filter(Boolean);
  const file = (metric.model && metric.model.file) || null;
  const facts = [
    synonyms.length ? el("span", { class: "metric-fact" }, "Also called ", el("strong", {}, joined(synonyms.map(String)))) : null,
    metric.owner ? el("span", { class: "metric-fact" }, "Owner ", el("strong", {}, String(metric.owner))) : null,
    // Where its bookmark and its forecast are set. In a host's frame the marks' tooltips say it.
    ...(view.settings.chrome === "full" ? [bookmarkOrigin(metric, view), forecastOrigin(metric, view)] : []).map((origin) => originFact(origin, view, file)),
  ].filter(Boolean);
  const category = metric.category
    ? link(view, `${href(basePath, { page: "metrics" })}?${new URLSearchParams({ category: metric.category })}`, metric.category) : null;

  // The explorer and the folded rows talk to each other: a row splits the chart, the chart's
  // menu opens Recent explores, and the explorer's list of them is drawn inside a row.
  const page = { early, split: () => {}, recents: el("div", { class: "recent-list" }), more: null };
  page.more = drawn(moreCard, metric, view, {
    onSplit: (dimension) => page.split(dimension),
    extras: SECTIONS.map((section) => drawn(section.render, metric, view)).filter(Boolean),
    recents: page.recents,
  });
  const back = here ? drawn(wayback, view, graph, here, main) : null;
  // In the SQL of a table it is counted from, the names in ref() and source() are links to those
  // tables' pages, and the file under it opens (or copies its path), as on the table's own page.
  const sql = graph ? { link: sqlLinks(view, graph), page: main,
    file: (path, model) => fileChip(view, path, "The file that makes it", () => view.client(view.signal).post(`/models/${encodeURIComponent(model)}/open`, {}), { whole: true }) } : {};
  const calculated = drawn(calculationCard, metric, view, { below: back ? el("div", { class: "lin" }, back) : null, sql });
  const stops = here ? drawn(strip, view, graph, here, main) : null;

  main.replaceChildren(...[
    el("nav", { class: "crumbs", "aria-label": "Breadcrumb" }, link(view, href(basePath, { page: "metrics" }), "Metrics"),
      category ? [icon("right", 12), category] : null),
    fileLine(view, file, { says: "The file that defines this metric", open: { metric: metric.name } }),
    el("div", { class: "head metric-head" }, el("div", { class: here ? "thing-hero" : "" },
      // Its tile, as a table's page and the Metrics list have it: $, # or %, what the number is.
      here ? tile(here, 44, true) : null,
      el("div", { class: "head-text thing-hero-text" },
        el("h1", {}, el("span", { class: "metric-title" }, metric.label || metric.name),
          ...metricBadges().map((badge) => drawn(badge.render, metric, view)).filter(Boolean),
          predictedTag(metric, view)),
        metric.description ? el("p", { class: "description metric-lede" }, metric.description) : null,
        facts.length ? el("p", { class: "metric-facts" }, facts) : null,
        sampleNote(metric.samples, view, "metric"))),
      buttons.length ? el("div", { class: "actions" }, buttons) : null),
    calculated,
    explorer,
    stops ? el("div", { class: "lin metric-flow" }, stops) : null,
    page.more ? page.more.node : null,
  ].filter(Boolean));
  await explore(explorer, view, metric, page);
}

// ---- how it's doing: the explorer -------------------------------------------------------------

const presetCache = new Map(); // apiBase + today -> the explorer's presets, resolved by the server

function presets(view) {
  const cacheKey = `${view.settings.apiBase} ${view.project ? view.project.today : ""}`;
  if (!presetCache.has(cacheKey)) {
    const api = view.client(null);
    presetCache.set(cacheKey, Promise.all(EXPLORE_PRESETS.map((phrase) => api.get(`/ranges?phrase=${phrase}`).catch(() => null))).then((found) => found.filter(Boolean)));
  }
  return presetCache.get(cacheKey);
}

function recent(view) {
  const storage = storageKey(view.settings.apiBase, "explores");
  const read = () => {
    try {
      const found = JSON.parse(readStored(storage) || "[]");
      // Only this page's own explores: a stored address that leads anywhere else is never made a link.
      const own = `${view.settings.basePath}/metrics/`;
      return Array.isArray(found) ? found.filter((each) => each && typeof each.url === "string" && each.url.startsWith(own) && !each.url.includes("\\")) : [];
    } catch (_) {
      return [];
    }
  };
  return {
    read,
    add(entry) {
      writeStored(storage, JSON.stringify([entry, ...read().filter((each) => each.url !== entry.url)].slice(0, KEPT)));
    },
  };
}

// "11:56" for today, else "Thu 17 Dec", on the clock of the person looking.
function whenText(at) {
  const when = new Date(at); // an instant, not a calendar day
  if (Number.isNaN(when.getTime())) return "";
  const now = new Date();
  const sameDay = when.getFullYear() === now.getFullYear() && when.getMonth() === now.getMonth() && when.getDate() === now.getDate();
  return sameDay ? when.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })
    : when.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" });
}

// "How it's doing": the number for the range with its change (the same answer as a
// dashboard's stat card: POST /explore's `headline`), then Dates, Grain, Group by and
// filters, and one chart. What is used less is behind the card's menu: the table, hours,
// conditions, the SQL, the CSV, Recent explores. The view lives in the link.
//
// Beside the controls is one quiet switch, "Start at zero". On, the chart's axis starts at zero, so
// heights can be compared. Off, the axis fits the numbers, so a line that barely moves shows its
// shape. It opens on, and off for a ratio (1.5% or 1.7% of what?); the link carries the other choice
// (`zero=off`, `zero=on`). A table has no axis, and no switch.
async function explore(area, view, metric, page = {}) {
  const project = view.project || {};
  const today = project.today;
  const label = metric.label || metric.name;
  const dimensions = (metric.dimensions || []).filter((dimension) => dimension.kind !== "time");
  const grains = metric.grains && metric.grains.length ? metric.grains : [metric.baseGrain || "day"];
  const calendar = grains.filter((grain) => !FINE.includes(grain)); // the switch: days and longer
  const opensOn = metric.predicted ? forecastDates(metric.dataRange || {}) : EXPLORE_DATES;
  // The explorer's view, read from the link as a dashboard's is.
  const info = {
    title: label,
    dates: { default: opensOn },
    grain: { default: grains.includes("week") && !metric.predicted ? "week" : calendar[0] || grains[0], options: grains },
    compare: { options: [] },
    filters: dimensions.map((dimension) => ({ dimension: dimension.name, label: dimension.label || dimension.name, kind: dimension.kind === "entity" ? "entity" : "category", select: "many", default: [], values: [] })),
  };
  const read = readUrl(view.route.query, info);
  const state = read.state;
  let rest = read.rest.filter(([name]) => name !== "by" && name !== "show" && name !== "zero");
  let by = dimensions.some((dimension) => dimension.name === view.route.query.get("by")) ? view.route.query.get("by") : "";
  let show = view.route.query.get("show") === "table" ? "table" : "line";
  const opensAtZero = metric.kind !== "ratio";
  const askedZero = view.route.query.get("zero");
  let zero = askedZero === "on" || (askedZero !== "off" && opensAtZero); // the chart's axis starts at zero
  let adding = null; // a filter added and not yet picked: its control is shown, waiting
  let added = {}; // what registered controls add to the request (setRequest)
  let more = Boolean(state.extra && state.extra.w); // the controls other modules add (conditions): shown once asked for
  let compare = true; // an older server refuses `compare`: asked once more without, and not again
  let sql = false; // the SQL under the chart
  const ctx = { api: view.client(view.signal), signal: view.signal };
  const store = recent(view);
  const controls = el("div", { class: "controls explore-controls" });
  const result = el("div", { class: "explore-result b-line" });
  const number = el("div", { class: "doing-number" });
  const summary = el("span", { class: "explore-summary sr", role: "status" });
  const recents = page.recents || el("div", { class: "recent-list" });
  let range = null;
  let run = null;
  let dispose = () => {};
  const legendShows = legendPicks(); // kept while the dates, the grain or the split change
  let listed = [];

  const urlFor = () => {
    const query = new URLSearchParams(writeUrl(state, info, rest));
    if (by) query.set("by", by);
    if (show === "table") query.set("show", "table");
    if (zero !== opensAtZero) query.set("zero", zero ? "on" : "off");
    const text = query.toString();
    return `${view.path}${text ? `?${text}` : ""}`;
  };
  const labelOf = (dimension) => (dimensions.find((each) => each.name === dimension) || {}).label || dimension;
  const grainNow = () => state.grain || info.grain.default;

  // Until the first answer the card has the height it is going to have: a skeleton in place of the
  // number, of the chart and of the line under it. A pick later on dims what is there instead.
  const bar = (name) => el("span", { class: `skeleton ${name}` });
  let waits = [
    [number, el("div", { class: "doing-wait wait-number" }, bar("wait-value"), bar(metric.predicted ? "wait-key" : "wait-change"), bar("wait-days"))],
    [result, el("div", { class: "doing-wait" }, by || metric.predicted ? bar("wait-legend") : null, skeleton(),
      show !== "table" && grainNow() !== "day" ? el("div", { class: "card-foot" }, bar("wait-foot")) : null)],
  ];
  const refill = (node, ...parts) => {
    for (const each of [...node.children]) if (!each.classList.contains("leaving")) each.remove();
    node.append(...parts);
  };

  // A pick that changes nothing draws the controls again (a filter added and left at All
  // goes away) and asks the server nothing.
  function change(patch, { focus = null, again = false } = {}) {
    const before = urlFor();
    if (patch.filters) Object.assign(state.filters, patch.filters);
    for (const name of ["dates", "asOf", "grain"]) if (name in patch) state[name] = patch[name];
    Object.assign(state, normal(state, info));
    view.setUrl(urlFor());
    drawControls();
    if (focus) controls.querySelector(focus)?.focus({ preventScroll: true });
    if (again || urlFor() !== before) load();
  }

  function split(name, how = {}) {
    if (name && !dimensions.some((each) => each.name === name)) return;
    const same = name === by;
    by = name;
    change({}, { again: !same, ...how });
  }
  // The folded "Group by" row groups the chart above it. The reader is down there, so the row stays
  // where it is, however tall the chart gets.
  let below = null;
  page.split = (name) => {
    below = page.more ? page.more.node : null;
    split(name || "");
  };

  function drawControls() {
    if (page.more) page.more.setSplit(by);
    drawMenu();
    const picked = info.filters.filter((filter) => state.filters[filter.dimension] || filter.dimension === adding);
    const free = info.filters.filter((filter) => !picked.includes(filter));
    const options = calendar.length ? [...grains.filter((grain) => FINE.includes(grain) && grain === grainNow()), ...calendar] : grains;
    const parts = [
      range ? dateControl(ctx, {
        range, asOf: state.asOf, presets: listed, units: project.units || [], today, dataRange: project.dataRange, file: null,
        onApply: (pickedRange) => {
          range = pickedRange.range;
          change({ dates: pickedRange.phrase, asOf: pickedRange.asOf }, { focus: ".control-dates .trigger" });
        },
      }) : el("div", { class: "control control-dates" }, el("span", { class: "control-label" }, "Dates"), bar("wait-dates")),
      options.length > 1 ? grainSwitch({
        options, value: grainNow(), allowed: range && Array.isArray(range.grains) ? range.grains : null,
        rangeLabel: range ? range.label : "This range", onChange: (value) => change({ grain: value }, { focus: ".control-grain .seg.on" }),
        onDispose: (fn) => view.signal.addEventListener("abort", fn, { once: true }),
      }) : null,
      dimensions.length ? dimPicker(ctx, {
        label: "Group by", className: "control-split", metrics: [metric.name], value: by || null, text: by ? labelOf(by) : "Nothing", none: "Nothing",
        kinds: ["category", "entity"],
        onPick: (dimension) => split(dimension ? dimension.name : "", { focus: ".control-split .trigger" }),
      }) : null,
      ...picked.map((filter) => filterControl(ctx, {
        filter, pick: state.filters[filter.dimension] || { ...ALL },
        onApply: (pick, how = {}) => {
          if (adding === filter.dimension) adding = null;
          // A press outside applies too, and leaves the focus where the press put it.
          change({ filters: { [filter.dimension]: pick } }, { focus: how.outside ? null : `.control-filter[data-dimension="${CSS.escape(filter.dimension)}"] .trigger, .control-add .trigger` });
        },
      })),
      free.length ? dimPicker(ctx, {
        label: "Filters", className: "control-add", metrics: [metric.name], text: "Add a filter", kinds: ["category", "entity"],
        hide: picked.map((filter) => filter.dimension),
        onPick: (dimension) => {
          if (!dimension || !free.some((filter) => filter.dimension === dimension.name)) return;
          adding = dimension.name;
          drawControls();
          controls.querySelector(`.control-filter[data-dimension="${CSS.escape(dimension.name)}"] .trigger`)?.click();
        },
      }) : null,
      // Controls other modules add (conditions joined with and/or): each may add to the request.
      // They wait behind the menu's "Add conditions" until someone asks, or a link carries them.
      ...(more ? explorerControls().map((each) => drawn(each.render, ctx, {
        metric, state, request: () => ({ ...added }),
        setRequest: (patch) => {
          added = { ...added, ...patch };
          for (const key of Object.keys(added)) if (added[key] == null) delete added[key];
          load();
        },
      })) : []),
    ].filter(Boolean);
    steadily(controls, view.main, () => controls.replaceChildren(...parts));
  }

  // ---- Start at zero: a switch, shown while there is a chart ----
  const zeroSwitch = el("button", { type: "button", class: "zero-switch", role: "switch", "aria-checked": String(zero),
    title: "Off: the axis fits the numbers, so small changes show" },
  el("span", { class: "switch-track", "aria-hidden": "true" }, el("span", { class: "switch-knob" })), el("span", { class: "switch-text" }, "Start at zero"));
  const options = el("div", { class: "chart-options" }, zeroSwitch);
  options.hidden = show === "table";
  zeroSwitch.addEventListener("click", () => {
    zero = !zero;
    zeroSwitch.setAttribute("aria-checked", String(zero));
    view.setUrl(urlFor());
    draw();
    drawRecent();
  });

  // ---- the menu: only what applies now ----

  const menu = [[], [], []];
  function drawMenu() {
    const found = run && run.found;
    const hours = grains.includes("hour") && grainNow() !== "hour" && (!range || !Array.isArray(range.grains) || range.grains.includes("hour"));
    menu[0].splice(0, Infinity, ...[
      { label: show === "table" ? "Show as a chart" : "Show as a table", glyph: show === "table" ? "image" : "menu", run: () => {
        show = show === "table" ? "line" : "table";
        view.setUrl(urlFor());
        drawMenu();
        draw();
      } },
      hours ? { label: "By the hour", glyph: "clock", run: () => change({ grain: "hour" }, { focus: ".control-grain .seg.on" }) } : null,
      !more && explorerControls().length ? { label: "Add conditions", glyph: "plus", run: () => {
        more = true;
        drawControls();
        const control = controls.lastElementChild; // the control just drawn: its own button opens it
        (control && control.matches("button") ? control : control?.querySelector(".trigger, button"))?.click();
      } } : null,
    ].filter(Boolean));
    menu[1].splice(0, Infinity, ...[
      view.features.sql && found ? { label: sql ? "Hide the SQL" : "Show the SQL", glyph: "code", run: () => {
        sql = !sql;
        drawMenu();
        draw();
        if (sql) result.querySelector(".sql-panel")?.scrollIntoView({ block: "nearest" });
      } } : null,
      found && (found.rows || []).length ? { label: "Download CSV", glyph: "download", run: () => {
        const count = found.rows.length;
        // Headers are the labels people see, as in a block's file.
        const headers = (found.columns || []).map((name) => (name === metric.name ? label : name === by ? labelOf(by)
          : /^metric_time/.test(name) ? (run.grain === "week" ? "Week of" : grainLabel(run.grain)) : name));
        downloadCsv(card.closest(".ml"), { headers, rows: found.rows },
          fileName({ dashboard: "metric", title: label, range: found.range, truncated: found.truncated ? count : null, extension: "csv" }));
        if (found.truncated) toast(view.root, `Only the first ${count.toLocaleString("en-US")} rows are in the file.`);
      } } : null,
    ].filter(Boolean));
    menu[2].splice(0, Infinity, ...(page.more && store.read().length ? [
      { label: "Recent explores", glyph: "refresh", run: () => page.more.open("developers", ".dev-recent") }] : []));
  }

  function drawRecent() {
    const entries = store.read();
    recents.replaceChildren(...(entries.length ? entries.map((entry) => link(view, entry.url,
      [el("span", { class: "recent-text" }, el("span", { class: "recent-title" }, el("strong", {}, entry.label), entry.by ? ` by ${entry.by}` : ""), el("span", { class: "recent-sub" }, entry.detail)),
        el("span", { class: "recent-when" }, whenText(entry.at))],
      { class: `recent${entry.url === urlFor() ? " on" : ""}` }))
      : [el("p", { class: "muted recent-none" }, "Explores you run show up here.")]));
  }

  function chartData(found, grain) {
    const columns = found.columns || [];
    // The time column: metric_time at any grain, a fiscal one included (metric_time__fiscal_quarter).
    const others = (name) => name !== by && name !== metric.name;
    let time = columns.findIndex((name) => others(name) && (/^metric_time(__\w+)?$/.test(name) || /__(second|minute|hour|day|week|month|quarter|year)$/.test(name)));
    if (time < 0) time = columns.findIndex(others);
    const at = { time, by: by ? columns.indexOf(by) : -1, value: columns.indexOf(metric.name) };
    const series = new Map();
    const periods = new Map();
    for (const line of found.rows || []) {
      const period = String(line[at.time]);
      const value = at.by < 0 ? null : line[at.by];
      const seriesKey = at.by < 0 ? metric.name : `${metric.name}|${value == null ? "" : value}`;
      if (!series.has(seriesKey)) {
        series.set(seriesKey, { key: seriesKey, metric: metric.name, label: at.by < 0 ? label : value == null || value === "" ? "(blank)" : String(value),
          predicted: at.by < 0 && Boolean(metric.predicted), ...(at.by < 0 ? {} : { value }) });
      }
      if (!periods.has(period)) periods.set(period, { period });
      periods.get(period)[seriesKey] = line[at.value];
    }
    const rows = [...periods.values()].sort((a, b) => (a.period < b.period ? -1 : a.period > b.period ? 1 : 0));
    return { type: "line", range: found.range, grain, series: [...series.values()], rows, partial: found.partial || {}, labels: found.labels, today, notes: found.notes || [] };
  }

  // The number for the whole range, however the chart is split, and its change: a
  // dashboard's stat card says the same. An answer without one (an older server) has no line.
  function drawNumber(found, disposers) {
    const headline = found && found.headline && typeof found.headline === "object" ? found.headline : null;
    number.hidden = !headline;
    if (!headline) return;
    const shown = inCurrency({ ...metric, format: metric.format || "count" }, { whole: true });
    const value = el("span", { class: "stat-value" }, fmt(headline.value, shown, { compact: "stat" }));
    if (headline.value != null) value.title = fmt(headline.value, shown);
    const spoken = headline.range || found.range || {};
    const dates = spoken.start == null && spoken.end == null && spoken.label ? spoken.label : rangeLabel(spoken.start, spoken.end, today);
    refill(number, ...[
      value,
      metric.predicted ? el("span", { class: "predicted-key" }, key(null, "dash"), "Predicted") : null,
      headline.compare ? statChange(headline.compare, {
        data: { ...headline, range: spoken }, info: shown, label, today,
        page: { features: view.features, info: { changeColors: project.changeColors } }, slots: { onDispose: (fn) => disposers.push(fn) },
      }) : null,
      el("span", { class: "doing-dates" }, dates),
    ].filter(Boolean));
  }

  const draw = () => {
    steadily(card, view.main, drawResult, below);
    below = null;
  };
  function drawResult() {
    dispose();
    dispose = () => {};
    options.hidden = Boolean(run) || show === "table";
    if (!run) return;
    if (run.error) {
      number.hidden = true;
      refill(result, errorCard(run.error, view));
      return;
    }
    const { found, grain, ms, body } = run;
    const data = chartData(found, grain);
    const shown = inCurrency(metric);
    const pageInfo = { info: { metrics: { [metric.name]: shown }, today, colors: null }, features: view.features, metricLabel: () => label };
    const disposers = [];
    dispose = () => {
      for (const fn of disposers.splice(0)) fn();
    };
    refill(result);
    summary.textContent = found.summary || "";
    drawNumber(found, disposers);
    let aside = null;
    if (!data.rows.length) result.append(emptyState());
    else if (show === "table") result.append(pivot(data, grain));
    else {
      options.hidden = false;
      timeChart(result, { type: "line", metrics: [metric.name], yZero: zero }, data, pageInfo, {
        chips: el("div", {}), aside: (text) => { aside = text; }, onDispose: (fn) => disposers.push(fn), theme: () => themeOf(result), picked: legendShows,
      });
    }
    const count = (found.rows || []).length;
    const said = [...(found.notes || []), ...((found.headline && found.headline.notes) || [])];
    result.append(...[notes([...new Set(said)]),
      aside || found.truncated ? el("div", { class: "card-foot" },
        found.truncated ? el("span", { class: "status" }, el("strong", {}, `Showing the first ${plural(count, "row")}`)) : null,
        aside ? el("span", { class: "card-aside" }, aside) : null) : null,
      // The SQL, with how much came back and how long it took.
      sql && view.features.sql ? el("div", { class: "doing-sql" },
        el("div", { class: "card-foot" }, el("span", { class: "status" }, `${plural(count, "row")} · ${Math.round(typeof found.ms === "number" ? found.ms : ms)} ms`)),
        sqlPanel(view, () => view.client(view.signal).post("/explore/sql", body))) : null].filter(Boolean));
  }

  // The table view: one row for each period; the split's values become columns.
  function pivot(data, grain) {
    const head = el("tr", {}, el("th", { scope: "col", class: "text" }, grain === "week" ? "Week of" : grainLabel(grain)),
      data.series.map((series) => el("th", { scope: "col" }, series.label)));
    return el("div", { class: "table-wrap" }, el("table", {}, el("thead", { class: "plain-head" }, head),
      el("tbody", {}, data.rows.map((line) => el("tr", {},
        el("th", { scope: "row", class: "text" }, periodLabel(line.period, grain, { labels: data.labels, today })),
        data.series.map((series) => el("td", {}, fmt(line[series.key], inCurrency(metric)))))))));
  }

  // A metric whose amounts are in the currency a filter picks (`currency: {dimension, default}`,
  // contract 2.4.6), as on a dashboard: the picked code while the explorer keeps exactly one
  // value of that dimension, else the metric's default. Split by that dimension, every series
  // is in its own currency, so the numbers carry no symbol (the series are named by their code);
  // the number for the whole range (`whole`) is never split.
  function inCurrency(given, { whole = false } = {}) {
    const rule = given && given.currency && typeof given.currency === "object" ? given.currency : null;
    if (!rule || !rule.dimension) return given;
    if (by === rule.dimension && !whole) return { ...given, format: "number", currency: undefined };
    const pick = state.filters[rule.dimension];
    const one = pick && pick.op === "in" && !pick.blank && pick.values.length === 1 ? String(pick.values[0]) : null;
    return { ...given, currency: one || rule.default || "USD" };
  }

  let asked = 0;
  async function load() {
    const call = ++asked;
    const grain = grainNow();
    const body = { metrics: [metric.name], by: by ? [by] : [], dates: state.dates || opensOn, grain, limit: 500 };
    if (state.asOf) body.asOf = state.asOf;
    const filters = {};
    for (const [dimension, pick] of Object.entries(state.filters)) filters[dimension] = pickRequest(pick);
    if (Object.keys(filters).length) body.filters = filters;
    Object.assign(body, added);
    if (run) for (const part of [result, number]) part.classList.add("stale");
    const started = performance.now();
    const url = urlFor();
    try {
      let found;
      try {
        found = await ctx.api.post("/explore", compare ? { ...body, compare: EXPLORE_COMPARE } : body);
      } catch (error) {
        // A server from before the headline refuses the word: the chart is asked for without it.
        if (!compare || error.status !== 400 || !/compare/i.test(`${error.message} ${error.code || ""}`)) throw error;
        compare = false;
        found = await ctx.api.post("/explore", body);
      }
      if (call !== asked) return;
      run = { found, grain, body, ms: performance.now() - started };
      const said = Object.entries(state.filters).map(([dimension, pick]) => `${labelOf(dimension)} ${pickText(pick)}`);
      store.add({
        url, metric: metric.name, label, by: by ? labelOf(by) : "",
        detail: [found.range && found.range.label, grain, ...said].filter(Boolean).join(" · "), at: new Date().toISOString(),
      });
    } catch (error) {
      if (error.code === "aborted" || call !== asked) return;
      run = { error };
    }
    result.classList.remove("stale");
    number.classList.remove("stale");
    drawMenu();
    giveWay(waits, draw);
    waits = [];
    drawRecent();
  }

  const title = el("h2", { id: `doing-${metric.name.replace(/\W/g, "-")}` }, "How it's doing");
  const card = el("section", { class: "card explore-card doing-card", "aria-labelledby": title.id },
    el("div", { class: "card-head" }, el("div", { class: "card-titles" }, title), summary,
      blockMenu({ title: label, label: `More: ${label}`, groups: menu, signal: view.signal })),
    number, el("div", { class: "doing-bar" }, controls, options), result);
  for (const [part, wait] of waits) part.append(wait);
  area.replaceChildren(card);
  controls.inert = true; // until the days are known
  drawControls();
  drawRecent();

  // The chart is a canvas: a change of theme draws it again.
  const root = area.closest(".ml");
  let themeName = root ? themeOf(root).name : null;
  const themed = () => {
    const now = root ? themeOf(root).name : null;
    if (now === themeName) return;
    themeName = now;
    draw();
  };
  const watcher = new MutationObserver(themed);
  if (root) watcher.observe(root, { attributes: true, attributeFilter: ["data-theme"] });
  const system = window.matchMedia("(prefers-color-scheme: dark)");
  system.addEventListener("change", themed);
  view.signal.addEventListener("abort", () => {
    watcher.disconnect();
    system.removeEventListener("change", themed);
    dispose();
  }, { once: true });

  // The range first (its label, days and grains), with the link's phrase and as_of day checked
  // by the server: one it refuses is dropped, and said, like every parameter that can't be used.
  const dropped = [...read.dropped];
  try {
    const { early } = page;
    const asking = { get: (path) => (early && path === early.path ? early.answer : ctx.api.get(path)) };
    range = await resolveRange(asking, state, opensOn, dropped, opensOn === EXPLORE_DATES ? `the ${opensOn.replace(/_/g, " ")}` : "the forecast's own days");
  } catch (error) {
    if (error.code === "aborted") return;
    number.hidden = options.hidden = true;
    controls.replaceChildren();
    result.replaceChildren(errorCard(error, view));
    for (const text of dropped) toast(view.root, text);
    return;
  }
  if (view.stale()) return;
  if (state.dates) state.dates = range.phrase;
  Object.assign(state, normal(state, info));
  if (urlFor() !== view.path + (view.route.query.toString() ? `?${view.route.query.toString()}` : "")) view.setUrl(urlFor(), { replace: true });
  for (const text of dropped) toast(view.root, text);
  controls.inert = false;
  drawControls();
  presets(view).then((found) => {
    if (view.stale()) return;
    listed = found;
    if (!controls.querySelector(".pop")) drawControls(); // not under an open popover
  });
  const first = load();
  view.placed(first);
  await first;
}
