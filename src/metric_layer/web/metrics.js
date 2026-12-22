// The Metrics page (contracts.md 2.5.7; board 3).
//
// /metrics lists every metric: its label, name, description, kind, format,
// dimensions and the dashboards using it. The search box asks the server
// (GET /metrics?search=…), and when its answer has `facets` (tags, groups,
// models, kinds with their counts) they are drawn as chips that narrow the list.
//
// /metrics/{name} is one metric: its definition, its model, its dimensions, and
// an explorer (dates, grain, split by, filters) that draws a line or a table
// through POST /explore, with Show SQL. The explorer's view lives in the link,
// like a dashboard's, and the last 10 explores are kept in this browser as
// Recent explores (localStorage, keyed by apiBase).
//
// Other modules add to these pages through registry.js: sections on a metric's
// page (registerMetricSection; SECTIONS is that list), items in a metric row's
// menu and buttons on a metric's page (registerMetricAction), and controls in
// the explorer (registerExplorerControl). Each gets the page's view, with
// view.host (propose, applyOverride, removeOverride) and view.writes.

import { blockMenu } from "./blockmenu.js";
import { el } from "./dom.js";
import { theme as themeOf } from "./colors.js";
import { openFileButton } from "./dashboard.js";
import { fmt, periodLabel, plural, share } from "./format.js";
import { icon } from "./icons.js";
import { ALL, pickRequest, pickText } from "./picks.js";
import { allowed, explorerControls, metricActions, metricBadges, metricSections, metricsList } from "./registry.js";
import { href } from "./router.js";
import { sqlToggle } from "./sql.js";
import { readStored, storageKey, writeStored } from "./theme.js";
import { key } from "./tooltip.js";
import { toast } from "./toast.js";
import { normal, readUrl, resolveRange, writeUrl } from "./url.js";
import { emptyState, errorCard, notes, skeleton } from "./blocks/frame.js";
import { timeChart } from "./blocks/timechart.js";
import { dateControl } from "./controls/dates.js";
import { dimPicker, groupCounts, loadDimensions } from "./controls/dimpicker.js";
import { filterControl } from "./controls/filters.js";
import { grainLabel, grainSwitch } from "./controls/switches.js";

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
const EXPLORE_DATES = "last_10_weeks";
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
  if (view.settings.chrome === "full") document.title = "Metrics · ml";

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
      body.replaceChildren(emptyState(narrowed ? `No metrics match${search ? ` “${search}”` : " these filters"}.` : "No metrics yet. Add one in pipeline/models/ (docs/metrics.md)."));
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

const facts = (title, rows, note = null) => el("section", { class: "card facts-card" },
  el("div", { class: "card-head" }, el("div", { class: "card-titles" }, el("h2", {}, title)), note),
  el("dl", { class: "facts" }, rows.filter(Boolean).map(([name, value, mono]) => el("div", { class: "fact" }, el("dt", {}, name), el("dd", { class: mono ? "mono" : "" }, value)))));

async function detailPage(main, view, name) {
  const { basePath } = view.settings;
  const metric = await view.api.get(`/metrics/${encodeURIComponent(name)}`);
  if (view.stale()) return;
  if (view.settings.chrome === "full") document.title = `${metric.label || metric.name} · Metrics · ml`;
  const definition = metric.definition || {};
  const model = metric.model || {};
  const good = metric.good === "up" || metric.good === "down" ? `${capital(metric.good)} is good${metric.goodGuessed ? " (guessed from the name)" : ""}` : null;
  const used = dashboardLinks(view, metric);
  const explorer = el("div", { class: "explore-area" });
  const buttons = [
    ...actionsFor(view).map((action) => el("button", { type: "button", class: "plain", onclick: () => runAction(action, metric, view) }, action.label)),
    view.features.openFile ? openFileButton(view, { metric: metric.name }) : null,
  ].filter(Boolean);
  // The dimensions counted by join path, as the picker groups them: "Brand 2 · Channel 3 · Time 2".
  const counts = el("span", { class: "card-note dimension-counts" });
  loadDimensions({ api: view.api }, [metric.name]).then((found) => {
    if (view.stale()) return;
    counts.textContent = groupCounts(found.groups).map((each) => `${each.label} ${each.count}`).join(" \u00b7 ");
  }, () => {});

  main.replaceChildren(
    el("nav", { class: "crumbs", "aria-label": "Breadcrumb" }, link(view, href(basePath, { page: "metrics" }), "Metrics"), icon("right", 12), el("span", {}, metric.label || metric.name)),
    el("div", { class: "head" },
      el("div", { class: "head-text" },
        model.file ? el("div", { class: "file" }, icon("file", 13), model.file) : null,
        el("h1", {}, metric.label || metric.name, " ", el("code", { class: "name-chip" }, metric.name),
          ...metricBadges().map((badge) => drawn(badge.render, metric, view)).filter(Boolean)),
        metric.description ? el("p", { class: "description" }, metric.description) : null,
        predictedBadge(metric)),
      buttons.length ? el("div", { class: "actions" }, buttons) : null),
    el("div", { class: "facts-grid" },
      facts("Definition", [
        ["Type", capital(definition.type || metric.kind || "")],
        metric.agg ? ["Aggregation", String(metric.agg).replace(/_/g, " ")] : null,
        definition.numerator ? ["Numerator", definition.numerator, true] : null,
        definition.denominator ? ["Denominator", definition.denominator, true] : null,
        definition.expr ? ["Expression", definition.expr, true] : null,
        ["Filter", definition.filter ? String(definition.filter) : "None", Boolean(definition.filter)],
        ["Format", capital(metric.format || "count")],
        good ? ["Change", good] : null,
      ]),
      facts("Model", [
        model.semanticModel ? ["Semantic model", model.semanticModel, true] : null,
        model.relation ? ["Relation", model.relation, true] : null,
        model.file ? ["File", model.file, true] : null,
        ["Base grain", metric.baseGrain || "day"],
        ["Grains", (metric.grains || []).join(", ")],
        ["Dashboards", used.length ? el("span", { class: "link-list" }, used) : "None"],
      ]),
      facts("Dimensions", (metric.dimensions || []).map((dimension) => [dimension.label || dimension.name, dimension.name, true]), counts)),
    ...SECTIONS.map((section) => drawn(section.render, metric, view)).filter(Boolean),
    explorer);
  await explore(explorer, view, metric);
}

// ---- the explorer ----------------------------------------------------------------------------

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

async function explore(area, view, metric) {
  const project = view.project || {};
  const today = project.today;
  const dimensions = (metric.dimensions || []).filter((dimension) => dimension.kind !== "time");
  const grains = metric.grains && metric.grains.length ? metric.grains : [metric.baseGrain || "day"];
  // The explorer's view, read from the link as a dashboard's is.
  const info = {
    title: metric.label || metric.name,
    dates: { default: EXPLORE_DATES },
    grain: { default: grains.includes("week") ? "week" : grains[0], options: grains },
    compare: { options: [] },
    filters: dimensions.map((dimension) => ({ dimension: dimension.name, label: dimension.label || dimension.name, kind: dimension.kind === "entity" ? "entity" : "category", select: "many", default: [], values: [] })),
  };
  const read = readUrl(view.route.query, info);
  const state = read.state;
  let rest = read.rest.filter(([name]) => name !== "by" && name !== "show");
  let by = dimensions.some((dimension) => dimension.name === view.route.query.get("by")) ? view.route.query.get("by") : "";
  let show = view.route.query.get("show") === "table" ? "table" : "line";
  let adding = null; // a filter added and not yet picked: its control is shown, waiting
  let added = {}; // what registered controls add to the request (setRequest)
  const ctx = { api: view.client(view.signal), signal: view.signal };
  const store = recent(view);
  const controls = el("div", { class: "controls explore-controls" });
  const result = el("div", { class: "explore-result b-line" });
  const summary = el("span", { class: "explore-summary" });
  const recents = el("div", { class: "recent-list" });
  let range = null;
  let run = null;
  let dispose = () => {};
  let listed = [];

  const urlFor = () => {
    const query = new URLSearchParams(writeUrl(state, info, rest));
    if (by) query.set("by", by);
    if (show === "table") query.set("show", "table");
    const text = query.toString();
    return `${view.path}${text ? `?${text}` : ""}`;
  };
  const labelOf = (dimension) => (dimensions.find((each) => each.name === dimension) || {}).label || dimension;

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

  function drawControls() {
    const picked = info.filters.filter((filter) => state.filters[filter.dimension] || filter.dimension === adding);
    const free = info.filters.filter((filter) => !picked.includes(filter));
    const tabs = ["line", "table"].map((each) => {
      const node = el("button", { type: "button", class: `seg${each === show ? " on" : ""}`, "aria-pressed": String(each === show) }, capital(each));
      node.addEventListener("click", () => {
        if (each === show) return;
        show = each;
        view.setUrl(urlFor());
        drawControls();
        controls.querySelector(".control-show .seg.on")?.focus();
        draw();
      });
      return node;
    });
    controls.replaceChildren(...[
      range ? dateControl(ctx, {
        range, asOf: state.asOf, presets: listed, units: project.units || [], today, dataRange: project.dataRange, file: null,
        onApply: (pickedRange) => {
          range = pickedRange.range;
          change({ dates: pickedRange.phrase, asOf: pickedRange.asOf }, { focus: ".control-dates .trigger" });
        },
      }) : null,
      grains.length > 1 ? grainSwitch({
        options: grains, value: state.grain || info.grain.default, allowed: range && Array.isArray(range.grains) ? range.grains : null,
        rangeLabel: range ? range.label : "This range", onChange: (value) => change({ grain: value }, { focus: ".control-grain .seg.on" }),
        onDispose: (fn) => view.signal.addEventListener("abort", fn, { once: true }),
      }) : null,
      dimensions.length ? dimPicker(ctx, {
        label: "Split by", className: "control-split", metrics: [metric.name], value: by || null, text: by ? labelOf(by) : "Nothing", none: "Nothing",
        kinds: ["category", "entity"],
        onPick: (dimension) => {
          const name = dimension ? dimension.name : "";
          if (name && !dimensions.some((each) => each.name === name)) return;
          const same = name === by;
          by = name;
          change({}, { focus: ".control-split .trigger", again: !same });
        },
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
      // Controls other modules add (an AND/OR builder): each may add to the request.
      ...explorerControls().map((each) => drawn(each.render, ctx, {
        metric, state, request: () => ({ ...added }),
        setRequest: (patch) => {
          added = { ...added, ...patch };
          for (const key of Object.keys(added)) if (added[key] == null) delete added[key];
          load();
        },
      })),
      el("div", { class: "control control-show" }, el("span", { class: "control-label" }, "Show as"), el("div", { class: "segmented", role: "group", "aria-label": "Show as" }, tabs)),
    ].filter(Boolean));
  }

  function drawRecent() {
    const entries = store.read();
    recents.replaceChildren(...(entries.length ? entries.map((entry) => link(view, entry.url,
      [el("span", { class: "recent-text" }, el("span", { class: "recent-title" }, el("strong", {}, entry.label), entry.by ? ` by ${entry.by}` : ""), el("span", { class: "recent-sub" }, entry.detail)),
        el("span", { class: "recent-when" }, whenText(entry.at))],
      { class: `recent${entry.url === urlFor() ? " on" : ""}` }))
      : [el("p", { class: "muted recent-none" }, "Explores you run show up here.")]));
  }

  // The answer as the time chart's payload: one series for the metric, or one for each value of the split.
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
        series.set(seriesKey, { key: seriesKey, metric: metric.name, label: at.by < 0 ? metric.label || metric.name : value == null || value === "" ? "(blank)" : String(value),
          predicted: at.by < 0 && Boolean(metric.predicted), ...(at.by < 0 ? {} : { value }) });
      }
      if (!periods.has(period)) periods.set(period, { period });
      periods.get(period)[seriesKey] = line[at.value];
    }
    const rows = [...periods.values()].sort((a, b) => (a.period < b.period ? -1 : a.period > b.period ? 1 : 0));
    return { type: "line", range: found.range, grain, series: [...series.values()], rows, partial: found.partial || {}, labels: found.labels, today, notes: found.notes || [] };
  }

  function draw() {
    dispose();
    dispose = () => {};
    if (!run) return;
    if (run.error) {
      result.replaceChildren(errorCard(run.error, view));
      return;
    }
    const { found, grain, ms, body } = run;
    const data = chartData(found, grain);
    const shown = inCurrency(metric);
    const page = { info: { metrics: { [metric.name]: shown }, today, colors: null }, features: view.features, metricLabel: () => metric.label || metric.name };
    const disposers = [];
    dispose = () => {
      for (const fn of disposers.splice(0)) fn();
    };
    result.replaceChildren();
    summary.textContent = found.summary || "";
    let aside = null;
    if (!data.rows.length) result.append(emptyState());
    else if (show === "table") result.append(pivot(data, grain));
    else {
      timeChart(result, { type: "line", metrics: [metric.name], yZero: metric.kind !== "ratio" }, data, page, {
        chips: el("div", {}), aside: (text) => { aside = text; }, onDispose: (fn) => disposers.push(fn), theme: () => themeOf(result),
      });
    }
    const count = (found.rows || []).length;
    const tools = view.features.sql ? sqlToggle(view, () => view.client(view.signal).post("/explore/sql", body), (panel) => {
      result.querySelector(":scope > .sql-panel")?.remove();
      if (panel) result.append(panel);
    }) : null;
    result.append(...[notes(found.notes),
      el("div", { class: "card-foot" },
        el("span", { class: "status" }, `${plural(count, "row")} · ${Math.round(typeof found.ms === "number" ? found.ms : ms)} ms`, found.truncated ? [" · ", el("strong", {}, `Showing the first ${plural(count, "row")}`)] : null),
        aside ? el("span", { class: "card-aside" }, aside) : null,
        tools ? el("span", { class: "card-tools" }, tools) : null)].filter(Boolean));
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
  // is in its own currency, so the numbers carry no symbol (the series are named by their code).
  function inCurrency(info) {
    const rule = info && info.currency && typeof info.currency === "object" ? info.currency : null;
    if (!rule || !rule.dimension) return info;
    if (by === rule.dimension) return { ...info, format: "number", currency: undefined };
    const pick = state.filters[rule.dimension];
    const one = pick && pick.op === "in" && !pick.blank && pick.values.length === 1 ? String(pick.values[0]) : null;
    return { ...info, currency: one || rule.default || "USD" };
  }

  let asked = 0;
  async function load() {
    const call = ++asked;
    const grain = state.grain || info.grain.default;
    const body = { metrics: [metric.name], by: by ? [by] : [], dates: state.dates || EXPLORE_DATES, grain, limit: 500 };
    if (state.asOf) body.asOf = state.asOf;
    const filters = {};
    for (const [dimension, pick] of Object.entries(state.filters)) filters[dimension] = pickRequest(pick);
    if (Object.keys(filters).length) body.filters = filters;
    Object.assign(body, added);
    result.classList.add("stale");
    if (!run) result.replaceChildren(skeleton());
    const started = performance.now();
    const url = urlFor();
    try {
      const found = await ctx.api.post("/explore", body);
      if (call !== asked) return;
      run = { found, grain, body, ms: performance.now() - started };
      const said = Object.entries(state.filters).map(([dimension, pick]) => `${labelOf(dimension)} ${pickText(pick)}`);
      store.add({
        url, metric: metric.name, label: metric.label || metric.name, by: by ? labelOf(by) : "",
        detail: [found.range && found.range.label, grain, ...said].filter(Boolean).join(" · "), at: new Date().toISOString(),
      });
    } catch (error) {
      if (error.code === "aborted" || call !== asked) return;
      run = { error };
    }
    result.classList.remove("stale");
    draw();
    drawRecent();
  }

  area.replaceChildren(
    el("section", { class: "card explore-card" },
      el("div", { class: "card-head" }, el("div", { class: "card-titles" }, el("h2", {}, "Explore")), summary),
      controls, result),
    el("section", { class: "card recent-card" },
      el("div", { class: "card-head" }, el("div", { class: "card-titles" }, el("h2", {}, "Recent explores")), el("span", { class: "card-note" }, `The last ${KEPT}`)),
      recents,
      el("div", { class: "card-foot" }, "Kept in this browser.")));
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
    range = await resolveRange(ctx.api, state, EXPLORE_DATES, dropped, `the ${EXPLORE_DATES.replace(/_/g, " ")}`);
  } catch (error) {
    if (error.code === "aborted") return;
    result.replaceChildren(errorCard(error, view));
    for (const text of dropped) toast(view.root, text);
    return;
  }
  if (view.stale()) return;
  if (state.dates) state.dates = range.phrase;
  Object.assign(state, normal(state, info));
  if (urlFor() !== view.path + (view.route.query.toString() ? `?${view.route.query.toString()}` : "")) view.setUrl(urlFor(), { replace: true });
  for (const text of dropped) toast(view.root, text);
  drawControls();
  presets(view).then((found) => {
    if (view.stale()) return;
    listed = found;
    if (!controls.querySelector(".pop")) drawControls(); // not under an open popover
  });
  await load();
}
