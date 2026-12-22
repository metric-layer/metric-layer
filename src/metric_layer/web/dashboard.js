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
import { el } from "./dom.js";
import { theme } from "./colors.js";
import { icon } from "./icons.js";
import { copyText, logsButton } from "./logs.js";
import { ALL, defaultPick, pickRequest, samePick } from "./picks.js";
import { sqlToggle } from "./sql.js";
import { toast } from "./toast.js";
import { normal, readUrl, writeUrl } from "./url.js";
import { blockType } from "./blocks/index.js";
import { errorCard, foot, head, notes, skeleton } from "./blocks/frame.js";
import { dateControl } from "./controls/dates.js";
import { filterControl } from "./controls/filters.js";
import { compareMenu, grainSwitch } from "./controls/switches.js";

// Controls for filter kinds other than category and entity (numbers, booleans,
// segments): kind -> render(ctx, {filter, page, change}) -> Node | null. Other
// modules add theirs here (the seam Part 11's registerFilterControl wraps).
export const FILTER_CONTROLS = new Map();

const whole = (text) => (/^\d+$/.test(text || "") ? Number(text) : null);

export async function showDashboard(view, name) {
  const version = whole(view.route.query.get("version"));
  const info = await view.api.get(`/dashboards/${encodeURIComponent(name)}${version === null ? "" : `?version=${version}`}`);
  if (view.stale()) return;
  const metrics = info.metrics || {};
  if (view.settings.chrome === "full") document.title = `${info.title} · ml`;

  const { state, rest, dropped } = readUrl(view.route.query, info);
  // The server resolves the range: its label and days for the date button, and the grains it allows.
  const resolve = (phrase) => view.api.get(`/ranges?phrase=${encodeURIComponent(phrase)}${state.asOf ? `&as_of=${encodeURIComponent(state.asOf)}` : ""}`);
  const fallback = (info.dates && info.dates.default) || "all";
  let range;
  try {
    range = await resolve(state.dates || fallback);
  } catch (error) {
    if (error.code === "aborted") return;
    if (!state.dates || error.status !== 400) throw error;
    dropped.push(`"${state.dates}" isn't a date range; showing the file's default`);
    state.dates = null;
    range = await resolve(fallback);
  }
  if (view.stale()) return;
  if (state.dates) state.dates = range.phrase; // the canonical phrase: "Last 10 weeks" becomes last_10_weeks
  const page = {
    ...view, info, rest, range,
    state: normal(state, info),
    metricLabel: (metric) => (metrics[metric] || {}).label || metric,
  };
  const query = writeUrl(page.state, info, rest);
  const was = view.route.query.toString();
  if (query !== (was ? `?${was}` : "")) view.setUrl(view.path + query, { replace: true });
  for (const text of dropped) toast(view.root, text);
  render(page);
}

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
  if (page.fresh) body.refresh = true; // the Refresh button: skip any kept result
  return body;
}

const pickOf = (page, filter) => page.state.filters[filter.dimension] || defaultPick(filter);

// A pick in a control: the new state goes to the link, then the page draws it.
function change(page, patch, { range = null, focus = null } = {}) {
  const filters = patch.filters ? { ...page.state.filters, ...patch.filters } : page.state.filters;
  page.state = normal({ ...page.state, ...patch, filters }, page.info);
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

function controlsRow(page) {
  const { info, state, range } = page;
  const ctx = { api: page.client(page.signal), signal: page.signal };
  const row = el("div", { class: "controls" });
  const project = page.project || {};
  const grain = info.grain || {};
  const compare = info.compare || {};

  row.append(dateControl(ctx, {
    range, asOf: state.asOf, presets: (info.dates && info.dates.presets) || [], units: project.units || [],
    today: info.today, dataRange: info.dataRange, file: info.file,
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
        onApply: (pick) => change(page, { filters: { [filter.dimension]: pick } }, { focus }),
      }));
    } else if (FILTER_CONTROLS.has(kind)) {
      const node = FILTER_CONTROLS.get(kind)(ctx, { filter, page, change: (patch) => change(page, patch) });
      if (node) row.append(node);
    }
  }
  return row;
}

function render(page) {
  const { info } = page;
  const api = blocksApi(page);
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
    if (pending === 0) page.fresh = false;
  };
  blocks.forEach((block, index) => drawBlock(page, api, cards[index], block, block.index ?? index).then(settled));

  page.main.classList.remove("refreshing");
  page.main.replaceChildren(
    el("div", { class: "head" },
      el("div", { class: "head-text" },
        el("div", { class: "file" }, icon("file", 13), info.file),
        el("h1", {}, info.title),
        info.description ? el("p", { class: "description" }, info.description) : null),
      actions(page)),
    controlsRow(page),
    failures,
    grid,
  );
  watchTheme(page, cards);
}

// Each pick (a filter or the dates) runs the blocks again, and the blocks of the
// pick before stop: a late answer can't land on the new one or reach onError.
function blocksApi(page) {
  page.endRun?.();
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

// Open the file (ml dev), then the host's buttons for this dashboard, like
// History or Add to repo in the cloud.
function actions(page) {
  const listed = page.dashboards.find((d) => d.name === page.info.name) || {};
  const dashboard = { ...listed, ...page.info };
  const buttons = page.settings.actions ? (page.settings.actions(dashboard) || []).map((action) =>
    el("button", { type: "button", class: "plain", onclick: () => action.onClick(dashboard) }, action.label)) : [];
  if (page.features.openFile) buttons.unshift(openFileButton(page, { dashboard: page.info.name }));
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
// blocks of a run, and if its controls differ the dashboard is drawn again from
// the link, which drops what no longer fits (the F0-web review's stale filter).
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

async function drawBlock(page, api, card, block, index) {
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
    const path = `/dashboards/${encodeURIComponent(page.info.name)}/blocks/${index}`;
    const data = await api.post(path, sent);
    card.dispose?.();
    let disposers = [];
    card.dispose = () => {
      for (const dispose of disposers.splice(0)) dispose();
    };
    card.resizes = kind.resizes;
    card.classList.add(`b-${block.type}`);
    card.redraw = () => {
      card.dispose();
      const parts = kind.bare ? null : top();
      let aside = null;
      card.replaceChildren(...(parts ? [parts.node] : []));
      const onDispose = (fn) => disposers.push(fn);
      kind.render(card, block, data, page, {
        chips: parts ? parts.chips : el("div", {}),
        aside: (text) => { aside = text; },
        onDispose,
        theme: () => theme(card),
        // Click to filter: {set, picked} when the dimension is a filter of the page.
        filterBy: (dimension) => filterBy(page, dimension),
        filterRow: (pairs) => {
          const filters = {};
          for (const [dimension, value] of pairs) {
            const pick = filterBy(page, dimension);
            if (pick) filters[dimension] = pick.pickFor(value);
          }
          if (Object.keys(filters).length) change(page, { filters });
        },
      });
      if (!kind.bare) {
        // Show SQL: what this block runs, with the same picks. (The block menu takes it over.)
        const more = page.features.sql ? [sqlToggle(page, () => page.client(page.run).post(`${path}/sql`, sent), (panel) => {
          card.querySelector(":scope > .sql-panel")?.remove();
          if (panel) card.append(panel);
        })] : [];
        card.append(...[notes(data.notes), foot(data, aside, { onDispose, more })].filter(Boolean));
      }
      card.dataset.state = "drawn";
    };
    card.removeAttribute("aria-busy");
    card.classList.remove("stale");
    card.redraw();
  } catch (error) {
    if (error.code === "aborted") return;
    if (error.status === 400 && await recheck(page)) return;
    card.removeAttribute("aria-busy");
    card.classList.remove("stale");
    card.dispose?.();
    card.redraw = null;
    card.dataset.state = "error";
    // A failed block keeps its title, so you can tell which one it was.
    card.classList.remove("b-footnote");
    card.replaceChildren(...(block.type === "stat" || block.type === "footnote" ? [] : [top().node]), errorCard(error, page));
    if (!(error instanceof ApiError)) console.error(error); // a bug in the page, not the server's answer
  }
}
