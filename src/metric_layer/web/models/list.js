// The Models list at /models (contract Part 12, NEW-14.1; board P12-Models): tiles
// `All 11 · FACT 4 · DIM 3 · Other 4` that filter, the lists' search bar (by name or semantic model), and
// one row for each dbt model or seed: its name and file, its semantic model, the FACT or DIM
// label, how it is materialized, about how many rows it holds, and how many metrics and
// dimensions it carries. What is picked lives in the link: /models?search=fct&type=fact&page=2.
//
// In ml dev's own frame the same address is the Tables tab of Developers, drawn by tables.js. The chips
// here are still what the page that edits links wears (../relationships/).

import { emptyState, errorCard, skeleton } from "../blocks/frame.js";
import { findBar, findWords } from "../controls/findbar.js";
import { el, steadily } from "../dom.js";
import { plural } from "../format.js";
import { PAGE_SIZE, catalogStyles, modelPath, num, pageLink, pageOf, pager, tiles } from "../metrics/tiles.js";
import { inData } from "../pages/data.js";
import { renderTables } from "./tables.js";

// A table's type as the page writes it. FACT is a filled chip, DIM an outlined one and Other
// plain words, so they differ by more than colour.
export const TYPE_LABELS = { fact: "FACT", dimension: "DIM", other: "Other" };
const TYPE_TITLES = { fact: "A fact table: it holds metrics", dimension: "A dimension table: other models link to it", other: "Neither a fact nor a dimension table" };

const ROLES = ["fact", "dimension", "step", "seed", "other"];
// A table's role: the server's, or worked out from what an older server says.
export const roleOf = (model) => (ROLES.includes(model.role) ? model.role : model.resourceType === "seed" ? "seed" : ["fact", "dimension"].includes(model.tableType) ? model.tableType : "other");
const ONE = { fact: "Fact", dimension: "Dimension", step: "Step", seed: "Seed" };
const MEANS = { fact: "A fact table: what you count, one row for each thing that happened", dimension: "A dimension table: what you group by, one row for each customer, product or day",
  step: "A step: a table only other tables are built from", seed: "A seed: a CSV file kept in the project and loaded as a table" };

// The chip of Developers: "Fact" or "Dimension", quiet, the same wherever a table is named. Null for the rest.
export function kindChip(type) {
  return type in ONE ? el("span", { class: `type-chip table-kind ${type}`, title: MEANS[type] }, ONE[type]) : null;
}

// A table a prediction makes: a forecast's (ml writes those under models/predictions/), or one
// the project's own Python file fills (`madeBy`).
export const predictedTable = (model) => Boolean(model && (model.madeBy || /(^|\/)predictions\//.test(model.sqlFile || "")));

export function typeChip(type) {
  const known = type in TYPE_LABELS ? type : "other";
  return el("span", { class: `type-chip ${known}`, title: TYPE_TITLES[known] }, TYPE_LABELS[known]);
}

// "about 4,800 rows", or "No estimate" (a view: the warehouse keeps no count for it).
export const rowsText = (rows) => (typeof rows === "number" ? `about ${plural(rows, "row")}` : "No estimate");

export async function renderModelsList(main, view) {
  if (inData(view)) { // the Tables tab of Developers in ml dev's own frame, and the same list in a host's that asked for it
    await renderTables(main, view);
    return;
  }
  await catalogStyles(main);
  if (view.stale()) return;
  const { basePath } = view.settings;
  const query = new URLSearchParams(view.route.query);
  if (view.settings.chrome === "full") document.title = "Models";

  // The lists' one search bar, under the title; it finds a model by its name or its semantic model's.
  const bar = findBar(view, { label: "Search models", ...findWords(null, "models", "model") });
  const { input } = bar;
  input.value = query.get("search") || "";
  const count = el("p", { class: "description", "aria-live": "polite" });
  const tileSlot = el("div", { class: "tile-slot" });
  const showing = el("div", { class: "showing" });
  const body = el("div", { class: "metrics-body" }, skeleton());
  const pages = el("div", { class: "pager-slot" });
  let asked = 0;
  let timer = null;

  const pathFor = () => {
    const text = query.toString();
    return `${basePath}/models${text ? `?${text}` : ""}`;
  };
  function change(patch, { replace = false } = {}) {
    for (const [param, value] of Object.entries(patch)) {
      if (value == null || value === "") query.delete(param);
      else query.set(param, value);
    }
    if (!("page" in patch)) query.delete("page");
    view.setUrl(pathFor(), { replace });
    return load();
  }

  async function load() {
    const call = ++asked;
    const params = new URLSearchParams();
    for (const param of ["search", "type"]) if (query.get(param)) params.set(param, query.get(param));
    params.set("limit", String(PAGE_SIZE));
    if (pageOf(query) > 1) params.set("cursor", String((pageOf(query) - 1) * PAGE_SIZE));
    let answer;
    try {
      answer = await view.api.get(`/models?${params}`);
    } catch (error) {
      if (error.code === "aborted" || call !== asked || view.stale()) return;
      body.replaceChildren(errorCard(error, view));
      pages.replaceChildren();
      return;
    }
    if (call !== asked || view.stale()) return;
    // The old rows stay until the new ones are in, and the page never gets shorter under the reader.
    steadily(body, main, () => draw(answer));
  }

  function draw(answer) {
    const models = Array.isArray(answer.models) ? answer.models : [];
    const total = typeof answer.total === "number" ? answer.total : models.length;
    const all = typeof answer.all === "number" ? answer.all : total;
    const search = (query.get("search") || "").trim();
    const type = query.get("type");
    // The whole list is in hand: say how many are dbt models and how many seeds.
    const words = findWords(all, "models", "model");
    bar.say(words.long, words.short);
    const whole = !search && !type && models.length === all;
    const seeds = models.filter((each) => each.resourceType === "seed").length;
    const snapshots = models.filter((each) => each.resourceType === "snapshot").length;
    const made = whole
      ? [plural(all - seeds - snapshots, "dbt model"), seeds ? plural(seeds, "seed") : null, snapshots ? plural(snapshots, "snapshot") : null].filter(Boolean).join(", ").replace(/, ([^,]*)$/, " and $1")
      : plural(all, "model");
    count.textContent = search
      ? `${plural(all, "model")} · ${num(total)} match${total === 1 ? "es" : ""} "${search}"`
      : `${made}. FACT tables hold metrics; DIM tables are what they link to.`;

    const counted = answer.facets && Array.isArray(answer.facets.tableTypes) ? answer.facets.tableTypes : [];
    const types = new Map(counted.map(([key, n]) => [String(key), Number(n) || 0]));
    tileSlot.replaceChildren(tiles({
      label: "Table type", value: type,
      items: ["fact", "dimension", "other"].filter((each) => types.has(each) || each === type).map((each) => ({ value: each, label: TYPE_LABELS[each], count: types.get(each) || 0 })),
      onChange: (to) => change({ type: to }),
    }));
    showing.replaceChildren(el("span", {}, `Showing ${num(total)} of ${plural(all, "model")}`));
    const page = pageOf(query);
    pages.replaceChildren(...[pager({ page, total, shown: models.length, unit: "model", onPage: (to) => change({ page: to > 1 ? String(to) : null }) })].filter(Boolean));

    if (!models.length) {
      if (!all) {
        body.replaceChildren(emptyState("No models yet. Add one in pipeline/models/ and run ml build."));
        return;
      }
      const clear = el("button", { type: "button", class: "plain" }, search ? "Clear search" : "Show all");
      clear.addEventListener("click", () => {
        input.value = "";
        change({ search: null, type: search ? type : null });
      });
      body.replaceChildren(el("div", { class: "empty with-action" },
        el("span", {}, search ? `No model matches "${search}"${type ? ` among ${TYPE_LABELS[type] || type} tables` : ""}.` : `No ${TYPE_LABELS[type] || type} tables.`), clear));
      return;
    }
    const number = (n) => el("span", { class: n ? "" : "zero" }, num(n));
    body.replaceChildren(el("section", { class: "card catalog-card", "aria-label": "Models" },
      el("div", { class: "table-wrap" }, el("table", { class: "models-table" },
        el("thead", {}, el("tr", {},
          ["Model", "Semantic model", "Type", "Materialized"].map((text) => el("th", { scope: "col", class: "text" }, text)),
          ["Rows", "Metrics", "Dimensions"].map((text) => el("th", { scope: "col" }, text)))),
        el("tbody", {}, models.map((model) => {
          const row = el("tr", {},
            el("th", { scope: "row", class: "text model-cell" },
              pageLink(view, modelPath(view, model.name), model.name, { class: "model-link" }),
              model.sqlFile ? el("div", { class: "model-file" }, model.sqlFile) : null),
            el("td", { class: "text", "data-label": "Semantic model" }, model.semanticModel ? el("code", { class: "name-chip" }, model.semanticModel) : el("span", { class: "muted" }, "None")),
            el("td", { class: "text", "data-label": "Type" }, typeChip(model.tableType)),
            el("td", { class: "text", "data-label": "Materialized" }, model.materialized || "—"),
            el("td", { "data-label": "Rows", class: typeof model.rowsAbout === "number" ? "" : "muted" }, rowsText(model.rowsAbout)),
            el("td", { "data-label": "Metrics" }, number(model.metrics || 0)),
            el("td", { "data-label": "Dimensions" }, number(model.dimensions || 0)));
          row.dataset.name = model.name;
          row.dataset.type = model.tableType || "other";
          return row;
        }))))));
  }

  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => change({ search: input.value.trim() || null }, { replace: true }), 180);
  });
  view.signal.addEventListener("abort", () => clearTimeout(timer), { once: true });

  main.replaceChildren(
    el("div", { class: "head" }, el("div", { class: "head-text" }, el("h1", {}, "Models"), count)),
    bar.node, tileSlot, showing, body, pages);
  await load();
}
