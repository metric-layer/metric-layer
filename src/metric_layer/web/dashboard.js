// A dashboard: its file and title, the controls (filters and dates), and a card per
// block. Each block fetches its own rows. The server reads the block from the file,
// so this page only sends the dates and filter values people pick. What they pick
// lives in view.states, so the host's refresh() keeps it; moving to another page
// starts afresh, as a reload did.

import { el } from "./dom.js";
import { filterControls } from "./controls/filters.js";
import { dateControl } from "./controls/dates.js";
import { blockType } from "./blocks/index.js";

export async function showDashboard(view, name) {
  const info = await view.api.get(`/dashboards/${encodeURIComponent(name)}`);
  if (view.stale()) return;
  const page = { ...view, info, metricLabel: (metric) => info.metrics[metric].label };
  if (view.settings.chrome === "full") document.title = `${info.title} · ml`;
  if (!view.states.has(name)) view.states.set(name, { filters: {}, dates: info.dates });
  render(page, still(view.states.get(name), info));
}

// The picks that still fit the dashboard, after its file changed under a refresh.
function still(state, info) {
  for (const [dimension, value] of Object.entries(state.filters)) {
    const filter = info.filters.find((f) => f.name === dimension);
    if (!filter || (value && !filter.values.includes(value))) delete state.filters[dimension];
  }
  if (state.dates !== info.dates && !info.datePresets.includes(state.dates)) state.dates = info.dates;
  return state;
}

function render(page, state) {
  const { info } = page;
  const again = () => {
    if (!page.stale()) render(page, state); // a pick while refresh() redraws applies when it has
  };
  const api = blocksApi(page);
  const grid = el("div", { class: "grid" });
  info.blocks.forEach((block, index) => {
    const card = el("section", { class: `card ${block.type === "bar" ? "bar-chart" : block.type}` });
    grid.append(card);
    drawBlock(page, api, state, card, block, index);
  });
  page.main.replaceChildren(
    el("div", { class: "head" },
      el("div", {}, el("div", { class: "file" }, info.file), el("h1", {}, info.title)),
      el("div", { class: "controls" }, filterControls(info, state, again), dateControl(info, state, again)),
      actions(page)),
    grid,
  );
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
  return page.client(run.signal);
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
  const title = block.title || (block.type === "stat" ? null : block.metrics.map(page.metricLabel).join(" and "));
  const heading = () => (title ? [el("h2", {}, title)] : []);
  card.replaceChildren(...heading(), el("p", { class: "muted" }, "Loading…"));
  try {
    const [data, kind] = await Promise.all([
      api.post(`/dashboards/${encodeURIComponent(page.info.name)}/blocks/${index}`,
        { filters: state.filters, dates: state.dates }),
      blockType(block.type),
    ]);
    if (kind.span) card.style.setProperty("--ml-span", String(kind.span)); // narrow, the stylesheet's widths win
    card.resizes = kind.resizes;
    card.redraw = () => {
      card.replaceChildren(...heading());
      kind.render(card, block, data, page);
      for (const note of data.notes || []) card.append(el("div", { class: "note" }, note));
    };
    card.redraw();
  } catch (error) {
    if (error.code === "aborted") return;
    card.replaceChildren(el("div", { class: "error" }, error.message));
  }
}
