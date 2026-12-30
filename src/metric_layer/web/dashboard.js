// A dashboard: its file, title and description, the controls row (dates, grain,
// compare, filters), and a card per block. Each block fetches its own answer.
// The server reads the block from the file, so the page only sends what people
// pick.
//
// What people pick lives in the link (url.js, contracts.md 2.5.5): every change
// writes the address and adds a history entry, so Back and Forward step through
// views, a copied link reopens the same view, and the host's refresh() keeps it.
// Opening a link tidies it in place; a parameter that can't be used is dropped
// and said in a toast.

import { ApiError } from "./api.js";
import { blockMenu } from "./blockmenu.js";
import { el, steadily } from "./dom.js";
import { theme } from "./colors.js";
import { rangeLabel } from "./format.js";
import { openFullscreen } from "./fullscreen.js";
import { icon } from "./icons.js";
import { picked as legendPicks } from "./legend.js";
import { copyText, logsButton } from "./logs.js";
import { ALL, defaultPick, isAll, pickRequest, pickText, samePick } from "./picks.js";
import { dashboardBodies, filterControls, urlParams } from "./registry.js";
import { sampleNote } from "./samples.js";
import { sqlPanel } from "./sql.js";
import { toast } from "./toast.js";
import { normal, readUrl, resolveRange, writeUrl } from "./url.js";
import { fileLine } from "./fileline.js";
import { dashboardCrumbs, foldersOf } from "./pages/dashboards.js";
import { downloadCsv, fileName } from "./export/csv.js";
import { downloadPng } from "./export/png.js";
import { blockType } from "./blocks/index.js";
import { errorCard, foot, head, notes, skeleton, titleOf } from "./blocks/frame.js";
import { dateControl, presetMenu } from "./controls/dates.js";
import { filterControl } from "./controls/filters.js";
import { compareMenu, grainLabel, grainSwitch } from "./controls/switches.js";

// A freshness window the server takes ("6h", "1d", "1mo"): short letters and digits only, at most
// 20 characters; anything else is not sent.
const freshness = (value) => (typeof value === "string" && value.length <= 20 && /^[0-9A-Za-z]+$/.test(value) ? value : null);

// Controls for filter kinds other than category and entity (numbers, booleans,
// segments): kind -> render(ctx, {filter, page, change}) -> Node | null. Other
// modules add theirs with registerFilterControl (registry.js), which fills this map.
export const FILTER_CONTROLS = filterControls();

const whole = (text) => (/^\d+$/.test(text || "") ? Number(text) : null);

export async function showDashboard(view, name) {
  const version = whole(view.route.query.get("version"));
  const described = await view.api.get(`/dashboards/${encodeURIComponent(name)}${version === null ? "" : `?version=${version}`}`);
  const info = view.settings.embed ? partOf(described, view.settings.embed) : described;
  if (view.stale()) return;
  const metrics = info.metrics || {};
  if (view.settings.chrome === "full") document.title = info.title;

  const { state, rest, dropped } = readUrl(view.route.query, info);
  // The server resolves the range: its label and days for the date button, and the grains it
  // allows. A phrase or an as_of day it refuses is dropped, and said (url.js).
  let range;
  try {
    range = await resolveRange(view.api, state, (info.dates && info.dates.default) || "all", dropped);
  } catch (error) {
    if (error.code === "aborted") return;
    throw error;
  }
  if (view.stale()) return;
  if (state.dates) state.dates = range.phrase; // the canonical phrase: "Last 10 weeks" becomes last_10_weeks
  const page = {
    ...view, info, rest, range,
    picked: (view.picked ??= new Map()), // what each chart's legend shows (legend.js), by dashboard and block
    state: normal(state, info),
    metricLabel: (metric) => (metrics[metric] || {}).label || metric,
  };
  // A metric's label when the description doesn't list it (a bar's sublabel): asked once, from
  // the metric's own page; its name when that can't be read.
  const asked = new Map();
  page.labelFor = (metric) => {
    if ((metrics[metric] || {}).label) return Promise.resolve(metrics[metric].label);
    if (!asked.has(metric)) {
      asked.set(metric, view.client(view.signal).get(`/metrics/${encodeURIComponent(metric)}`)
        .then((found) => (found && typeof found.label === "string" && found.label) || metric, () => metric));
    }
    return asked.get(metric);
  };
  const query = writeUrl(page.state, info, rest);
  const was = view.route.query.toString();
  if (query !== (was ? `?${was}` : "")) view.setUrl(view.path + query, { replace: true });
  for (const text of dropped) toast(view.root, text);
  // Back, Forward or the host's navigate() to the same view with only `full` changed:
  // the block opens or closes full screen, and nothing is fetched again.
  view.intercept((fullPath) => {
    const url = new URL(fullPath, "http://ml.invalid");
    const next = readUrl(url.searchParams, info).state;
    if (writeUrl({ ...next, full: null }, info, []) !== writeUrl({ ...page.state, full: null }, info, [])) return false;
    page.state.full = next.full;
    syncFull(page);
    return true;
  });
  if (info.kind && info.kind !== "blocks") renderBody(page);
  else render(page);
}

// The part of a dashboard a web page embeds (ml.js's `embed`): its blocks, still asked for by
// their place in the file, and the controls it names. A filter left out has no control and
// can't be clicked into, so the page only ever asks for what it offers.
function partOf(info, { blocks = null, controls = true, dates = null }) {
  const has = (name) => controls === true || (Array.isArray(controls) && controls.includes(name));
  const all = (info.blocks || []).map((block, index) => ({ ...block, index: block.index ?? index }));
  const only = (setting, name) => (has(name) || !setting ? setting : { ...setting, options: [] });
  return {
    ...info,
    blocks: Array.isArray(blocks) ? blocks.map((index) => all.find((block) => block.index === index)).filter(Boolean) : all,
    dates: { ...info.dates, hidden: !has("dates"), presetsOnly: dates === "presets" },
    grain: only(info.grain, "grain"),
    compare: only(info.compare, "compare"),
    filters: (info.filters || []).filter((filter) => has(filter.dimension)),
  };
}

// A dashboard that isn't made of blocks (a React dashboard): its title, then the
// body another module draws (registerDashboardBody).
function renderBody(page) {
  const { info } = page;
  const body = el("div", { class: "dashboard-body", "data-kind": info.kind });
  page.main.classList.remove("refreshing");
  page.main.replaceChildren(...[...header(page), sampleNote(info.samples, page, "dashboard"), body].filter(Boolean));
  const draw = dashboardBodies().get(info.kind);
  if (!draw) {
    body.append(el("p", { class: "muted" }, `This version of the page can't draw ${info.kind} dashboards.`));
    page.drawn({ blocks: 0, errors: 1 });
    return;
  }
  Promise.resolve().then(() => draw(body, page)).then(() => page.drawn({ blocks: 0, errors: 0 }), (error) => {
    if (error && error.code === "aborted") return;
    console.error(error);
    body.replaceChildren(el("div", { class: "error", role: "alert" }, String((error && error.message) || error)));
    page.drawn({ blocks: 0, errors: 1 });
  });
}

const header = (page) => [dashboardCrumbs(page, foldersOf(page.info)), el("div", { class: "head" },
  el("div", { class: "head-text" },
    fileLine(page, page.info.file, { says: "The file this dashboard is", open: { dashboard: page.info.name } }),
    el("h1", {}, page.info.title),
    page.info.description ? el("p", { class: "description" }, page.info.description) : null),
  actions(page))];

// What a block's request carries: only what was picked; the rest is the file's.
function request(page) {
  const { state } = page;
  const body = {};
  if (state.dates) body.dates = state.dates;
  if (state.asOf) body.asOf = state.asOf;
  if (state.grain) body.grain = state.grain;
  if (state.compare) body.compare = state.compare;
  const filters = {};
  for (const [dimension, pick] of Object.entries(state.filters)) filters[dimension] = pickRequest(pick);
  if (Object.keys(filters).length) body.filters = filters;
  const version = whole(state.version);
  if (version !== null) body.version = version;
  // The Refresh button skips any kept result; otherwise the person's freshness window (the
  // link's refresh=, else the host's mount option) is sent for the server's cache (12.4.8).
  if (page.fresh) body.refresh = true;
  else {
    const window = freshness(state.refresh) || freshness((page.settings || {}).refresh);
    if (window) body.refresh = window;
  }
  // What registered controls add (number and metric filters, segments, a builder's where).
  for (const each of urlParams()) {
    const value = (state.extra || {})[each.prefix];
    if (value != null && each.request) each.request(value, body, page.info);
  }
  return body;
}

const pickOf = (page, filter) => page.state.filters[filter.dimension] || defaultPick(filter);

// A pick in a control: the new state goes to the link, then the page draws it.
// A pick that changes nothing (the same values ticked again, a popover closed
// as it was opened) does nothing: no block runs, and the focus stays put.
function change(page, patch, { range = null, focus = null } = {}) {
  const filters = patch.filters ? { ...page.state.filters, ...patch.filters } : page.state.filters;
  const extra = patch.extra ? { ...page.state.extra, ...patch.extra } : page.state.extra;
  const next = normal({ ...page.state, ...patch, filters, extra }, page.info);
  if (writeUrl(next, page.info, page.rest) === writeUrl(page.state, page.info, page.rest)) return;
  page.state = next;
  if (range) page.range = range;
  page.setUrl(page.path + writeUrl(page.state, page.info, page.rest));
  render(page);
  if (focus) page.main.querySelector(focus)?.focus({ preventScroll: true });
}

// {set(value), picked(value)} for a dimension that is one of the page's own
// filters; null otherwise. Clicking the value already picked clears the filter.
function filterBy(page, dimension) {
  const filter = (page.info.filters || []).find((each) => each.dimension === dimension && (each.kind == null || each.kind === "category" || each.kind === "entity"));
  if (!filter) return null;
  const pickFor = (value) => (value == null || value === "" ? { op: "in", values: [], blank: true } : { op: "in", values: [String(value)], blank: false });
  const picked = (value) => samePick(pickOf(page, filter), pickFor(value));
  return {
    picked,
    pickFor: (value) => (picked(value) ? (filter.select === "one" ? pickFor(value) : { ...ALL }) : pickFor(value)),
    set(value) {
      change(page, { filters: { [dimension]: this.pickFor(value) } });
    },
  };
}

// In print mode (a report's picture) there are no controls: the view is said in words.
function viewLine(page) {
  const { info, state, range } = page;
  const grain = info.grain || {};
  const picked = state.grain || grain.default;
  const parts = [
    range.start && range.end ? `${range.label} · ${rangeLabel(range.start, range.end, info.today)}` : range.label,
    picked && (grain.options || []).length > 1 ? `By ${grainLabel(picked, grain.labels).toLowerCase()}` : null,
    ...(info.filters || []).filter((filter) => !isAll(pickOf(page, filter))).map((filter) => `${filter.label || filter.dimension}: ${pickText(pickOf(page, filter))}`),
  ].filter(Boolean);
  return el("p", { class: "print-view" }, parts.join(" · "));
}

function controlsRow(page) {
  if (page.settings.print) return viewLine(page);
  const { info, state, range } = page;
  const ctx = { api: page.client(page.signal), signal: page.signal, valuesRefresh: freshness((page.settings || {}).valuesRefresh) };
  const row = el("div", { class: "controls" });
  const project = page.project || {};
  const grain = info.grain || {};
  const compare = info.compare || {};

  if (info.dates && info.dates.presetsOnly && !info.dates.hidden) {
    row.append(presetMenu(info.dates.presets || [], {
      range, today: info.today, dataRange: info.dataRange, signal: page.signal,
      onPick: (preset) => change(page, { dates: preset.phrase, asOf: null }, { range: preset, focus: ".control-dates .trigger" }),
    }));
  } else if (!(info.dates && info.dates.hidden)) row.append(dateControl(ctx, {
    range, asOf: state.asOf, presets: (info.dates && info.dates.presets) || [], units: project.units || [],
    today: info.today, dataRange: info.dataRange, file: info.file,
    ahead: Object.values(info.metrics || {}).some((metric) => metric && metric.predicted === true),
    onApply: (picked) => change(page, { dates: picked.phrase, asOf: picked.asOf }, { range: picked.range, focus: ".control-dates .trigger" }),
  }));
  if ((grain.options || []).length > 1 && grain.followed !== false) {
    row.append(grainSwitch({
      options: grain.options, labels: grain.labels, value: state.grain || grain.default,
      allowed: Array.isArray(range.grains) ? range.grains : null, rangeLabel: range.label,
      onChange: (value) => change(page, { grain: value }, { focus: ".control-grain .seg.on" }),
      onDispose: (fn) => page.run.addEventListener("abort", fn, { once: true }),
    }));
  }
  if ((compare.options || []).length > 1) {
    row.append(compareMenu({
      options: compare.options, value: state.compare || compare.default, signal: page.signal,
      open: range.start == null || range.end == null,
      onChange: (value) => change(page, { compare: value }, { focus: ".control-compare .trigger" }),
    }));
  }
  for (const filter of info.filters || []) {
    const kind = filter.kind || "category";
    const focus = `.control-filter[data-dimension="${CSS.escape(filter.dimension)}"] .trigger`;
    if (kind === "category" || kind === "entity") {
      row.append(filterControl(ctx, {
        filter, pick: pickOf(page, filter),
        // A press outside applies too, and leaves the focus where the press put it.
        onApply: (pick, how = {}) => change(page, { filters: { [filter.dimension]: pick } }, { focus: how.outside ? null : focus }),
      }));
    } else if (FILTER_CONTROLS.has(kind)) {
      const node = FILTER_CONTROLS.get(kind)(ctx, { filter, page, change: (patch) => change(page, patch) });
      if (node) row.append(node);
    }
  }
  return row;
}

// A metric whose amounts are in the currency a filter picks (`currency: {dimension, default}`,
// contract 2.4.6): its numbers show the picked code while the page keeps exactly one value of
// that dimension (the link's pick, else the file's default), otherwise the metric's default, as
// the server answers.
function pickCurrencies(page) {
  const filters = new Map((page.info.filters || []).map((filter) => [filter.dimension, filter]));
  for (const metric of Object.values(page.info.metrics || {})) {
    if (!metric.currencyRule && metric.currency && typeof metric.currency === "object") metric.currencyRule = metric.currency;
    const rule = metric.currencyRule;
    if (!rule || !rule.dimension) continue;
    const filter = filters.get(rule.dimension);
    const pick = page.state.filters[rule.dimension] || (filter ? defaultPick(filter) : null);
    const one = pick && pick.op === "in" && !pick.blank && pick.values.length === 1 ? String(pick.values[0]) : null;
    metric.currency = one || rule.default || "USD";
  }
}

function render(page) {
  const { info } = page;
  pickCurrencies(page);
  page.drawing(); // ready() waits for these blocks
  const api = blocksApi(page);
  const run = page.run; // this pick's blocks; a newer pick ends them
  const blocks = info.blocks || [];
  // The same cards are kept from one pick to the next: a card that has drawn
  // dims while its new answer loads, and only a new card shows the shimmer.
  const kept = page.grid && page.grid.isConnected && page.cards && page.cards.length === blocks.length;
  const grid = kept ? page.grid : el("div", { class: "grid" });
  const cards = kept ? page.cards : blocks.map((block) => {
    const card = el("section", { class: `card b-${block.type}` });
    if (block.span) card.style.setProperty("--ml-span", String(block.span));
    grid.append(card);
    return card;
  });
  page.grid = grid;
  page.cards = cards;

  // The bar above the blocks when some of them fail.
  const failures = el("div", { class: "diagnostics", role: "alert" });
  failures.hidden = true;
  let pending = blocks.length;
  const settled = () => {
    pending -= 1;
    const failed = cards.filter((card) => card.dataset.state === "error").length;
    failures.hidden = failed === 0;
    if (failed) failures.replaceChildren(...[icon("warning", 16), el("span", { class: "diagnostics-text" }, `${failed} block${failed === 1 ? "" : "s"} couldn't load`), logsButton(page)].filter(Boolean));
    if (pending !== 0 || run.aborted) return; // a newer pick is drawing
    page.fresh = false;
    // A link whose full= names no block of this dashboard: the plain view, and the link is tidied.
    if (page.state.full && !page.fullOpen) {
      page.state.full = null;
      page.setUrl(page.path + writeUrl(page.state, page.info, page.rest), { replace: true });
    }
    page.drawn({ blocks: blocks.length, errors: failed });
  };
  if (!blocks.length) page.drawn({ blocks: 0, errors: 0 });
  blocks.forEach((block, index) => drawBlock(page, api, cards[index], block, block.index ?? index).then(settled));

  page.main.classList.remove("refreshing");
  steadily(page.main, page.main, () => page.main.replaceChildren(...[
    ...(page.settings.embed ? [] : header(page)), // the web page says what it shows
    sampleNote(info.samples, page, "dashboard"),
    controlsRow(page),
    failures,
    grid,
  ].filter(Boolean)));
  watchTheme(page, cards);
}

// Each pick (a filter or the dates) runs the blocks again, and the blocks of the
// pick before stop: a late answer can't land on the new one or reach onError.
function blocksApi(page) {
  page.endRun?.();
  page.rechecking = null; // each run reads the file again, once, if a block is refused
  const run = new AbortController();
  const end = () => run.abort();
  if (page.signal.aborted) run.abort();
  page.signal.addEventListener("abort", end, { once: true });
  page.endRun = () => {
    page.signal.removeEventListener("abort", end);
    run.abort();
  };
  page.run = run.signal;
  return page.client(run.signal);
}

// Charts are canvases: their colours are read from the page's tokens when they
// are drawn, so a change of theme (the person's pick on the page, or the
// system's) draws every card again. It stops with the run.
function watchTheme(page, cards) {
  const root = page.main.closest(".ml");
  if (!root) return;
  let name = theme(root).name;
  const check = () => {
    const now = theme(root).name;
    if (now === name) return;
    name = now;
    for (const card of cards) card.redraw?.();
  };
  const picked = new MutationObserver(check);
  picked.observe(root, { attributes: true, attributeFilter: ["data-theme"] });
  const system = window.matchMedia("(prefers-color-scheme: dark)");
  system.addEventListener("change", check);
  const run = page.run;
  run.addEventListener("abort", () => {
    picked.disconnect();
    system.removeEventListener("change", check);
    // The page itself went away (not just this pick): let the charts go.
    if (page.signal.aborted) for (const card of cards) card.dispose?.();
  }, { once: true });
}

// The host's buttons for this dashboard, like History or Add to repo in the cloud. (In ml dev the
// file's name over the title opens the file.)
function actions(page) {
  const listed = page.dashboards.find((d) => d.name === page.info.name) || {};
  const dashboard = { ...listed, ...page.info };
  if (page.settings.print) return null;
  const buttons = page.settings.actions ? (page.settings.actions(dashboard) || []).map((action) =>
    el("button", { type: "button", class: "plain", onclick: () => action.onClick(dashboard) }, action.label)) : [];
  return buttons.length ? el("div", { class: "actions" }, buttons) : null;
}

// POST /open asks ml dev to open the file in an editor. When it can't, the page
// offers the path to copy instead.
export function openFileButton(view, body) {
  const button = el("button", { type: "button", class: "plain" }, "Open the file");
  button.addEventListener("click", async () => {
    const root = button.closest(".ml");
    button.disabled = true;
    try {
      await view.client(view.signal).post("/open", body);
    } catch (error) {
      if (error.code === "aborted") return;
      if (error.path) {
        const copy = el("button", { type: "button", class: "plain" }, icon("copy", 14), "Copy path");
        copy.addEventListener("click", () => copyText(root, error.path, "Path copied."));
        button.replaceWith(copy);
        copy.focus();
      }
      toast(root, error.message);
    } finally {
      button.disabled = false;
    }
  });
  return button;
}

// A 400 on a block may mean the file changed under the page: a filter that was
// picked is gone, or a grain. The description is read again, once for all the
// blocks of a run (blocksApi starts each run with none), and if its controls
// differ the dashboard is drawn again from the link, which drops what no longer
// fits (the F0-web review's stale filter).
function recheck(page) {
  if (!page.rechecking) {
    page.rechecking = (async () => {
      const fresh = await page.client(page.signal).get(`/dashboards/${encodeURIComponent(page.info.name)}`);
      const shape = (info) => JSON.stringify([(info.filters || []).map((f) => [f.dimension, f.select]), (info.grain || {}).options, (info.compare || {}).options]);
      if (page.stale() || shape(fresh) === shape(page.info)) return false;
      page.reshow();
      return true;
    })().catch(() => false);
  }
  return page.rechecking;
}

// What a block's menu holds (blockmenu.js). In print mode there is none.
function menuFor(page, card, block, kind, drawn) {
  if (page.settings.print) return null;
  const { data } = drawn;
  const root = () => card.closest(".ml");
  const title = blockTitle(block, page);
  const range = data.range || {};
  const name = (extension, truncated = null) => fileName({ dashboard: page.info.name, title, range, truncated, extension });
  const count = typeof data.rowCount === "number" ? data.rowCount : Array.isArray(data.rows) ? data.rows.length : null;
  const failed = (what) => (error) => {
    console.error(error);
    toast(root(), `${what} couldn't be saved. ${(error && error.message) || ""}`.trim());
  };
  return blockMenu({
    title, signal: page.run,
    groups: [[
      { label: "Full screen", glyph: "expand", run: () => openFull(page, card, { push: true }) },
      kind.exportRows ? { label: "Download CSV", glyph: "download", run: () => {
        // The rows may wait for a label the page has to ask for (a bar's sublabel).
        Promise.resolve().then(() => kind.exportRows(block, data, page)).then((rows) => {
          downloadCsv(root(), rows, name("csv", data.truncated && count !== null ? count : null));
          if (data.truncated && count !== null) toast(root(), `Only the first ${count.toLocaleString("en-US")} rows are in the file.`);
        }).catch(failed("The CSV"));
      } } : null,
      kind.exportImage && card.querySelector(".chart, .bars") ? { label: "Download PNG", glyph: "image", run: () => {
        const footer = ["ml", page.info.name, range.label, range.start && range.end ? rangeLabel(range.start, range.end, page.info.today) : null].filter(Boolean).join(" · ");
        Promise.resolve().then(() => kind.exportImage(card, block, data, page))
          .then((painter) => downloadPng(root(), { painter, title, summary: data.summary || block.summary || "", footer, theme: theme(card) }, name("png")))
          .catch(failed("The picture"));
      } } : null,
    ], [
      page.features.sql ? { label: () => (card.sqlPanel ? "Hide SQL" : "Show SQL"), glyph: "code", run: () => {
        card.sqlPanel = card.sqlPanel ? null : sqlPanel(page, () => page.client(page.run).post(`${drawn.path}/sql`, drawn.sent));
        placePanels(card, block, drawn);
        card.sqlPanel?.scrollIntoView({ block: "nearest" });
      } } : null,
      { label: "About this block", glyph: "info", run: () => {
        card.aboutOpen = !card.aboutOpen;
        placePanels(card, block, drawn);
        card.querySelector(":scope > .about-panel .about-close")?.focus({ preventScroll: true });
      } },
    ], [
      { label: "Refresh this block", glyph: "refresh", run: () => drawn.again() },
    ]],
  });
}

const blockTitle = (block, page) => (block.type === "stat"
  ? block.label || block.title || (page.info.metrics[(block.metrics || [])[0]] || {}).label || titleOf(block, page)
  : titleOf(block, page));

// Show SQL and About this block, where the card keeps them: About under the title, SQL at the foot.
function placePanels(card, block, drawn) {
  card.querySelector(":scope > .sql-panel")?.remove();
  card.querySelector(":scope > .about-panel")?.remove();
  if (card.aboutOpen) {
    const close = el("button", { type: "button", class: "icon-button about-close", "aria-label": "Close About this block" }, icon("x", 14));
    close.addEventListener("click", () => {
      card.aboutOpen = false;
      placePanels(card, block, drawn);
      card.querySelector(".block-menu-button")?.focus({ preventScroll: true });
    });
    // The server's sentence, as text: a label that holds HTML stays text.
    const panel = el("div", { class: "about-panel", role: "note" },
      el("div", { class: "about-text" }, el("div", { class: "about-caption" }, "About this block"),
        el("p", { class: "about-sentence" }, drawn.data.summary || block.summary || "This block has no description.")),
      close);
    const top = card.querySelector(":scope > .card-head");
    if (top) top.after(panel);
    else card.append(panel);
  }
  if (card.sqlPanel) card.append(card.sqlPanel);
}

// Draws a block's body into `target`: the card, or the full-screen overlay. Returns its dispose.
function drawInto(page, target, block, kind, drawn, { chips = null, full = false } = {}) {
  const disposers = [];
  const onDispose = (fn) => disposers.push(fn);
  let aside = null;
  kind.render(target, block, drawn.data, page, {
    chips: chips || el("div", {}),
    aside: (text) => { aside = text; },
    onDispose,
    theme: () => theme(target),
    full,
    picked: pickedFor(page, block),
    chart: (handle, legend) => { target.chartParts = { handle, legend }; },
    // Click to filter: {set, picked} when the dimension is a filter of the page.
    filterBy: (dimension) => (full ? null : filterBy(page, dimension)),
    filterRow: (pairs) => {
      const filters = {};
      for (const [dimension, value] of pairs) {
        const pick = filterBy(page, dimension);
        if (pick) filters[dimension] = pick.pickFor(value);
      }
      if (Object.keys(filters).length) change(page, { filters });
    },
  });
  if (!kind.bare) target.append(...[notes(drawn.data.notes), foot(drawn.data, aside, { onDispose })].filter(Boolean));
  return () => {
    target.chartParts = null;
    for (const dispose of disposers.splice(0)) dispose();
  };
}

// ---- full screen ----

const keyOf = (block, index) => String(block.key ?? block.index ?? index);

function pickedFor(page, block) {
  const name = `${page.info.name}/${keyOf(block, 0)}`;
  if (!page.picked.has(name)) page.picked.set(name, legendPicks());
  return page.picked.get(name);
}

// Opens a block full screen. push: the menu was used, so the link gains full=<key> and Back closes it.
function openFull(page, card, { push = false } = {}) {
  const made = card.drawn;
  if (!made || page.fullOpen) return;
  const root = page.main.closest(".ml");
  const { block, kind } = made;
  if (push) {
    page.state.full = made.key;
    page.setUrl(page.path + writeUrl(page.state, page.info, page.rest));
    page.fullPushed = true;
  }
  const overlay = openFullscreen(root, { title: blockTitle(block, page), className: `b-${block.type}`, onClose: () => closeFull(page) });
  let dispose = drawInto(page, overlay.body, block, kind, made, { full: true });
  const themed = new MutationObserver(() => {
    dispose();
    overlay.body.replaceChildren();
    dispose = drawInto(page, overlay.body, block, kind, made, { full: true });
  });
  themed.observe(root, { attributes: true, attributeFilter: ["data-theme"] });
  const gone = () => shut(page);
  page.signal.addEventListener("abort", gone, { once: true });
  page.fullOpen = {
    key: made.key,
    end() {
      themed.disconnect();
      page.signal.removeEventListener("abort", gone);
      dispose();
      overlay.close();
      // Focus goes back to the block's menu button.
      card.querySelector(".block-menu-button")?.focus({ preventScroll: true });
    },
  };
}

function shut(page) {
  const open = page.fullOpen;
  page.fullOpen = null;
  open?.end();
}

// Close or Escape: the link loses full=. When the menu opened it, that is one step Back,
// so history never holds the same view twice.
function closeFull(page) {
  if (!page.fullOpen) return;
  const pushed = page.fullPushed;
  page.fullPushed = false;
  if (pushed && !page.settings.onNavigate) {
    history.back(); // popstate comes back through intercept(), which closes the overlay
    return;
  }
  const withFull = page.path + writeUrl(page.state, page.info, page.rest);
  page.state.full = null;
  if (pushed && location.pathname + location.search === withFull) {
    // The host's router put the full= entry in the address: one step Back takes it out,
    // and the router says so with navigate(), which finds the overlay already closed.
    shut(page);
    history.back();
    return;
  }
  page.setUrl(page.path + writeUrl(page.state, page.info, page.rest), { replace: true });
  shut(page);
}

// The link changed under the page (Back, Forward, the host): open or close to match it.
function syncFull(page) {
  const wanted = page.state.full;
  if (page.fullOpen && page.fullOpen.key !== wanted) {
    page.fullPushed = false;
    shut(page);
  }
  if (wanted && !page.fullOpen) {
    const card = (page.cards || []).find((each) => each.drawn && each.drawn.key === wanted);
    if (card) openFull(page, card);
  }
}

async function drawBlock(page, api, card, described, index, { fresh = false } = {}) {
  let block = described; // the file's title and subtitle, until the answer says them for the grain picked
  const top = () => head(block, page);
  const again = card.dataset.state === "drawn" && typeof card.redraw === "function";
  let kind = null;
  try {
    kind = await blockType(block.type);
    if (kind.span && !block.span) card.style.setProperty("--ml-span", String(kind.span));
    if (again) card.classList.add("stale");
    else card.replaceChildren(...(kind.bare ? [] : [top().node]), skeleton());
    card.setAttribute("aria-busy", "true");
    const sent = request(page);
    if (fresh) sent.refresh = true;
    const path = `/dashboards/${encodeURIComponent(page.info.name)}/blocks/${index}`;
    const data = await api.post(path, sent);
    if (data.titles) block = { ...described, ...data.titles }; // "Orders by week", by quarter
    card.dispose?.();
    let dispose = () => {};
    card.dispose = () => {
      dispose();
      dispose = () => {};
    };
    card.resizes = kind.resizes;
    card.classList.add(`b-${block.type}`);
    card.sqlPanel = null; // the SQL of the answer before this one
    const drawn = {
      block, kind, data, path, sent, key: keyOf(block, index),
      // Refresh this block: run it again, skipping any kept result.
      again: () => {
        page.rechecking = null;
        return drawBlock(page, page.client(page.run), card, described, index, { fresh: true });
      },
    };
    card.drawn = drawn;
    card.redraw = () => steadily(card, page.main, () => {
      card.dispose();
      const parts = kind.bare ? null : top();
      card.replaceChildren(...(parts ? [parts.node] : []));
      dispose = drawInto(page, card, block, kind, drawn, { chips: parts ? parts.chips : null });
      const menu = block.type === "footnote" ? null : menuFor(page, card, block, kind, drawn);
      if (menu && parts) parts.node.append(menu);
      else if (menu) card.append(menu);
      placePanels(card, block, drawn);
      card.dataset.state = "drawn";
    });
    card.removeAttribute("aria-busy");
    card.classList.remove("stale");
    card.redraw();
    if (page.state.full === drawn.key && !page.fullOpen) openFull(page, card);
  } catch (error) {
    if (error.code === "aborted") return;
    if (error.status === 400 && await recheck(page)) return;
    card.removeAttribute("aria-busy");
    card.classList.remove("stale");
    card.dispose?.();
    card.redraw = null;
    card.drawn = null;
    card.dataset.state = "error";
    // A failed block keeps its title, so you can tell which one it was.
    card.classList.remove("b-footnote");
    card.replaceChildren(...(block.type === "stat" || block.type === "footnote" ? [] : [top().node]), errorCard(error, page));
    if (!(error instanceof ApiError)) console.error(error); // a bug in the page, not the server's answer
  }
}
