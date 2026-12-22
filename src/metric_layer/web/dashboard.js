// A dashboard: its file, title and description, the controls row, and a card per
// block. Each block fetches its own answer. The server reads the block from the
// file, so the page only sends what people pick: dates, grain, comparison and
// filter values. What they pick lives in view.states, so the host's refresh()
// keeps it; moving to another page starts afresh, as a reload does.

import { ApiError } from "./api.js";
import { el } from "./dom.js";
import { theme } from "./colors.js";
import { blockType } from "./blocks/index.js";
import { errorCard, foot, head, notes, skeleton } from "./blocks/frame.js";

export async function showDashboard(view, name) {
  const info = await view.api.get(`/dashboards/${encodeURIComponent(name)}`);
  if (view.stale()) return;
  const metrics = info.metrics || {};
  const page = { ...view, info, metricLabel: (metric) => (metrics[metric] || {}).label || metric };
  if (view.settings.chrome === "full") document.title = `${info.title} · ml`;
  if (!view.states.has(name)) view.states.set(name, { dates: null, grain: null, compare: null, filters: {} });
  render(page, still(view.states.get(name), info));
}

// The picks that still fit the dashboard, after its file changed under a refresh.
function still(state, info) {
  const known = new Set((info.filters || []).map((f) => f.dimension));
  for (const dimension of Object.keys(state.filters)) if (!known.has(dimension)) delete state.filters[dimension];
  if (state.grain && !(info.grain && info.grain.options || []).includes(state.grain)) state.grain = null;
  if (state.compare && !(info.compare && info.compare.options || []).includes(state.compare)) state.compare = null;
  return state;
}

// What a block's request carries: only what was picked; the rest is the file's.
function request(state) {
  const body = {};
  if (state.dates) body.dates = state.dates;
  if (state.grain) body.grain = state.grain;
  if (state.compare) body.compare = state.compare;
  const filters = Object.fromEntries(Object.entries(state.filters).filter(([, value]) => value != null && value !== "" && !(Array.isArray(value) && !value.length)));
  if (Object.keys(filters).length) body.filters = filters;
  return body;
}

function render(page, state) {
  const { info } = page;
  const api = blocksApi(page);
  const grid = el("div", { class: "grid" });
  const cards = (info.blocks || []).map((block, index) => {
    const card = el("section", { class: `card b-${block.type}` });
    if (block.span) card.style.setProperty("--ml-span", String(block.span));
    grid.append(card);
    drawBlock(page, api, state, card, block, block.index ?? index);
    return card;
  });
  // The controls row (dates, grain, compare, filters) is drawn here by the controls pass.
  const controls = el("div", { class: "controls" });
  page.main.replaceChildren(
    el("div", { class: "head" },
      el("div", { class: "head-text" },
        el("div", { class: "file" }, info.file),
        el("h1", {}, info.title),
        info.description ? el("p", { class: "description" }, info.description) : null),
      actions(page)),
    controls,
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
  page.run.addEventListener("abort", () => {
    picked.disconnect();
    system.removeEventListener("change", check);
    for (const card of cards) card.dispose?.();
  }, { once: true });
}

// The host's buttons for this dashboard, like History or Add to repo in the cloud.
function actions(page) {
  if (!page.settings.actions) return null;
  const listed = page.dashboards.find((d) => d.name === page.info.name) || {};
  const dashboard = { ...listed, ...page.info };
  const buttons = (page.settings.actions(dashboard) || []).map((action) =>
    el("button", { type: "button", onclick: () => action.onClick(dashboard) }, action.label));
  return buttons.length ? el("div", { class: "actions" }, buttons) : null;
}

async function drawBlock(page, api, state, card, block, index) {
  const top = () => head(block, page);
  let kind = null;
  try {
    kind = await blockType(block.type);
    if (kind.span && !block.span) card.style.setProperty("--ml-span", String(kind.span));
    card.replaceChildren(...(kind.bare ? [] : [top().node]), skeleton());
    card.setAttribute("aria-busy", "true");
    const data = await api.post(`/dashboards/${encodeURIComponent(page.info.name)}/blocks/${index}`, request(state));
    let disposers = [];
    card.dispose = () => {
      for (const dispose of disposers.splice(0)) dispose();
    };
    card.resizes = kind.resizes;
    card.redraw = () => {
      card.dispose();
      const parts = kind.bare ? null : top();
      let aside = null;
      card.replaceChildren(...(parts ? [parts.node] : []));
      kind.render(card, block, data, page, {
        chips: parts ? parts.chips : el("div", {}),
        aside: (text) => { aside = text; },
        onDispose: (fn) => disposers.push(fn),
        theme: () => theme(card),
      });
      if (!kind.bare) card.append(...[notes(data.notes), foot(data, aside)].filter(Boolean));
      card.dataset.state = "drawn";
    };
    card.removeAttribute("aria-busy");
    card.redraw();
  } catch (error) {
    if (error.code === "aborted") return;
    card.removeAttribute("aria-busy");
    card.dataset.state = "error";
    // A failed block keeps its title, so you can tell which one it was.
    card.classList.remove("b-footnote");
    card.replaceChildren(...(block.type === "stat" || block.type === "footnote" ? [] : [top().node]), errorCard(error));
    if (!(error instanceof ApiError)) console.error(error); // a bug in the page, not the server's answer
  }
}
