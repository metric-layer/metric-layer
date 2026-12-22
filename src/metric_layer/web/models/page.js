// The Models page (contract Part 12, NEW-14.1 and NEW-14.5; boards P12-Models and P12-Model):
// a tab of Metrics. metrics/index.js registers it once, and that one registration serves
//
//   /models          every dbt model and seed, with FACT and DIM labels (list.js)
//   /models/{name}   one model: its table, relationships, dimensions, metrics, columns (card.js)
//
// Other tracks add sections to a model's page (CC3's Preview rows, PD6's joins):
//
//   import { registerModelSection } from "../models/page.js"; // from a module one folder down
//   registerModelSection("preview", (model, view) => node);
//
//   name     the section's own name; registering it again replaces it
//   render(model, view) -> Node | null
//            model: the answer of GET /models/{name}; view: the page's view (api, go, features,
//            host, writes, signal, …). The node is drawn under the model's own cards, in the
//            order of registration. A section that throws is left out and the others still draw.
//
// A module may import this one before it has run (plugins.js is ml.js's first import), so the
// list lives behind a function and a `var`, like registry.js's.

import { renderModel } from "./card.js";
import { renderModelsList } from "./list.js";

var sections; // eslint-disable-line no-var

function all() {
  if (!sections) sections = [];
  return sections;
}

export function registerModelSection(name, render) {
  if (typeof name !== "string" || !name) throw new TypeError("registerModelSection's name must be a string.");
  if (typeof render !== "function") throw new TypeError("registerModelSection's render must be a function.");
  const list = all();
  const at = list.findIndex((each) => each.name === name);
  if (at < 0) list.push({ name, render });
  else list[at] = { name, render };
}

export const modelSections = () => all();

// registerPage's render: view.rest is the path after /models ("" or "/fct_marketing").
export async function renderModelsPage(main, view) {
  let name = null;
  try {
    name = decodeURIComponent(String(view.rest || "").replace(/^\/+|\/+$/g, "")) || null;
  } catch (_) {
    name = String(view.rest || "").replace(/^\/+|\/+$/g, "") || null;
  }
  if (name === null) await renderModelsList(main, view);
  else await renderModel(main, view, name, modelSections());
}
