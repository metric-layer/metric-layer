// A dashboard: its file and title, the controls (filters and dates), and a card per
// block. Each block fetches its own rows. The server reads the block from the file,
// so this page only sends the dates and filter values people pick.

import { el } from "./dom.js";
import { filterControls } from "./controls/filters.js";
import { dateControl } from "./controls/dates.js";
import { blockRenderer } from "./blocks/index.js";

export async function showDashboard(view, name) {
  const info = await view.api.get(`/dashboards/${encodeURIComponent(name)}`);
  if (view.stale()) return;
  const page = { ...view, info, metricLabel: (metric) => info.metrics[metric].label };
  if (view.settings.chrome === "full") document.title = `${info.title} · ml`;
  render(page, { filters: {}, dates: info.dates });
}

function render(page, state) {
  const { info } = page;
  const again = () => render(page, state);
  const grid = el("div", { class: "grid" });
  info.blocks.forEach((block, index) => {
    const card = el("section", { class: `card ${block.type === "bar" ? "bar-chart" : block.type}` });
    grid.append(card);
    drawBlock(page, state, card, block, index);
  });
  page.main.replaceChildren(
    el("div", { class: "head" },
      el("div", {}, el("div", { class: "file" }, info.file), el("h1", {}, info.title)),
      el("div", { class: "controls" }, filterControls(info, state, again), dateControl(info, state, again)),
      actions(page)),
    grid,
  );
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

async function drawBlock(page, state, card, block, index) {
  const title = block.title || (block.type === "stat" ? null : block.metrics.map(page.metricLabel).join(" and "));
  const heading = () => (title ? [el("h2", {}, title)] : []);
  card.replaceChildren(...heading(), el("p", { class: "muted" }, "Loading…"));
  try {
    const [data, draw] = await Promise.all([
      page.api.post(`/dashboards/${encodeURIComponent(page.info.name)}/blocks/${index}`,
        { filters: state.filters, dates: state.dates }),
      blockRenderer(block.type),
    ]);
    card.redraw = () => {
      card.replaceChildren(...heading());
      draw(card, block, data, page);
      for (const note of data.notes) card.append(el("div", { class: "note" }, note));
    };
    card.redraw();
  } catch (error) {
    card.replaceChildren(el("div", { class: "error" }, error.message));
  }
}
