// The Models list at /models (contract Part 12, NEW-14.1; board P12-Models): tiles
// `All 11 · FACT 4 · DIM 3 · Other 4` that filter, a search by name or semantic model, and
// one row for each dbt model or seed: its name and file, its semantic model, the FACT or DIM
// label, how it is materialized, about how many rows it holds, and how many metrics and
// dimensions it carries. What is picked lives in the link: /models?search=fct&type=fact&page=2.
//
// In ml dev's own frame the same list is Data's Tables tab (pages/data.js), in everyday words:
// the tables under a heading (Facts, Dimensions, Other), each with what it is, its rows and
// metrics, and the file that makes it. A table a prediction makes wears the Predicted pill.
// The same two words are the chip on a table's page and on the map; the list's last line says
// once what they mean.

import { emptyState, errorCard, skeleton } from "../blocks/frame.js";
import { el, steadily } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { PAGE_SIZE, catalogStyles, modelPath, num, pageLink, pageOf, pager, tiles } from "../metrics/tiles.js";
import { dataHead, dataTitle, inData } from "../pages/data.js";

// A table's type as the page writes it. FACT is a filled chip, DIM an outlined one and Other
// plain words, so they differ by more than colour.
export const TYPE_LABELS = { fact: "FACT", dimension: "DIM", other: "Other" };
const TYPE_TITLES = { fact: "A fact table: it holds metrics", dimension: "A dimension table: other models link to it", other: "Neither a fact nor a dimension table" };

// The same three, as Data's pages say them: the filter, the list's bands, and one chip.
export const HOLDS = { fact: "Facts", dimension: "Dimensions", step: "Steps", seed: "Seeds", other: "Other" };
const ROLES = ["fact", "dimension", "step", "seed", "other"];
// A table's role: the server's, or worked out from what an older server says.
export const roleOf = (model) => (ROLES.includes(model.role) ? model.role : model.resourceType === "seed" ? "seed" : ["fact", "dimension"].includes(model.tableType) ? model.tableType : "other");
const ONE = { fact: "Fact", dimension: "Dimension", step: "Step", seed: "Seed" };
const MEANS = { fact: "A fact table: what you count, one row for each thing that happened", dimension: "A dimension table: what you group by, one row for each customer, product or day",
  step: "A step: a table only other tables are built from", seed: "A seed: a CSV file kept in the project and loaded as a table" };
export const TYPES_SAID = "Facts hold what you count. Dimensions hold what you group by. Steps are tables only other tables are built from. Seeds are CSV files kept in the project.";

// Data's chip: "Fact" or "Dimension", quiet, the same wherever a table is named. Null for the rest.
export function kindChip(type) {
  return type in ONE ? el("span", { class: `type-chip table-kind ${type}`, title: MEANS[type] }, ONE[type]) : null;
}

// A table a prediction makes: a forecast's (ml writes those under models/predictions/), or one
// the project's own Python file fills (`madeBy`). Both wear the pill of everything predicted.
export const predictedTable = (model) => Boolean(model && (model.madeBy || /(^|\/)predictions\//.test(model.sqlFile || "")));
export function predictedPill(model) {
  if (!predictedTable(model)) return null;
  return el("span", { class: "forecast-tag", title: model.madeBy ? `Predicted by ${model.madeBy}` : "Made by a forecast" }, "Predicted");
}

export function typeChip(type) {
  const known = type in TYPE_LABELS ? type : "other";
  return el("span", { class: `type-chip ${known}`, title: TYPE_TITLES[known] }, TYPE_LABELS[known]);
}

// "about 4,800 rows", or "No estimate" (a view: the warehouse keeps no count for it).
export const rowsText = (rows) => (typeof rows === "number" ? `about ${plural(rows, "row")}` : "No estimate");

export async function renderModelsList(main, view) {
  await catalogStyles(main);
  if (view.stale()) return;
  const { basePath } = view.settings;
  const query = new URLSearchParams(view.route.query);
  const plain = inData(view); // Data's Tables tab, in ml dev's own frame
  const unit = plain ? "table" : "model";
  const names = plain ? HOLDS : TYPE_LABELS;
  if (plain) dataTitle(view, "/models");
  if (plain && query.get("type") && !query.get("role")) query.set("role", query.get("type")); // a link from before the roles
  if (plain) query.delete("type");
  else if (view.settings.chrome === "full") document.title = "Models";

  const input = el("input", { type: "search", class: "field search-field", placeholder: plain ? "Find a table" : "Name or semantic model", "aria-label": plain ? "Search tables" : "Search models", autocomplete: "off", spellcheck: "false" });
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
    for (const param of plain ? ["search", "role"] : ["search", "type"]) if (query.get(param)) params.set(param, query.get(param));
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
    const type = query.get(plain ? "role" : "type");
    // The whole list is in hand: say how many are dbt models and how many seeds.
    const whole = !search && !type && models.length === all;
    const seeds = models.filter((each) => each.resourceType === "seed").length;
    const snapshots = models.filter((each) => each.resourceType === "snapshot").length;
    const made = whole
      ? [plural(all - seeds - snapshots, "dbt model"), seeds ? plural(seeds, "seed") : null, snapshots ? plural(snapshots, "snapshot") : null].filter(Boolean).join(", ").replace(/, ([^,]*)$/, " and $1")
      : plural(all, unit);
    count.textContent = search
      ? `${plural(all, unit)} · ${num(total)} match${total === 1 ? "es" : ""} "${search}"`
      : plain ? `${made}.` : `${made}. FACT tables hold metrics; DIM tables are what they link to.`;

    const counted = answer.facets && Array.isArray(plain && answer.facets.roles ? answer.facets.roles : answer.facets.tableTypes) ? (plain && answer.facets.roles ? answer.facets.roles : answer.facets.tableTypes) : [];
    const types = new Map(counted.map(([key, n]) => [String(key), Number(n) || 0]));
    tileSlot.replaceChildren(tiles({
      label: plain ? "Kind of table" : "Table type", value: type,
      // A kind this project has none of isn't offered.
      items: (plain ? ROLES : ["fact", "dimension", "other"]).filter((each) => (plain ? types.get(each) > 0 : types.has(each)) || each === type).map((each) => ({ value: each, label: names[each], count: types.get(each) || 0 })),
      onChange: (to) => change(plain ? { role: to } : { type: to }),
    }));
    showing.replaceChildren(el("span", {}, `Showing ${num(total)} of ${plural(all, unit)}`));
    const page = pageOf(query);
    pages.replaceChildren(...[pager({ page, total, shown: models.length, unit, onPage: (to) => change({ page: to > 1 ? String(to) : null }) })].filter(Boolean));

    if (!models.length) {
      if (!all) {
        body.replaceChildren(emptyState(plain ? "No tables yet. Add a model in pipeline/models/ and run ml build." : "No models yet. Add one in pipeline/models/ and run ml build."));
        return;
      }
      const clear = el("button", { type: "button", class: "plain" }, search ? "Clear search" : "Show all");
      clear.addEventListener("click", () => {
        input.value = "";
        change({ search: null, [plain ? "role" : "type"]: search ? type : null });
      });
      body.replaceChildren(el("div", { class: "empty with-action" },
        el("span", {}, search ? `No ${unit} matches "${search}"${type ? (plain ? ` among "${names[type] || type}"` : ` among ${TYPE_LABELS[type] || type} tables`) : ""}.`
          : plain ? `No tables under "${names[type] || type}".` : `No ${TYPE_LABELS[type] || type} tables.`), clear));
      return;
    }
    const number = (n) => el("span", { class: n ? "" : "zero" }, num(n));
    if (plain) {
      showing.classList.toggle("sr", total === all); // "Showing 19 of 19 tables" says nothing new
      const open = (name) => view.go(modelPath(view, name));
      const line = (model) => {
        const file = model.madeBy ? String(model.madeBy) : model.sqlFile ? String(model.sqlFile) : "";
        const held = HOLDS[roleOf(model)];
        const row = el("tr", {},
          el("th", { scope: "row", class: "text model-cell" }, el("span", { class: "data-name" },
            pageLink(view, modelPath(view, model.name), model.name, { class: "model-link" }), predictedPill(model))),
          el("td", { class: "text data-about", "data-label": "What it is" }, model.description ? el("span", { class: "clamp", title: model.description }, model.description) : null),
          el("td", { class: "text data-holds", "data-label": "Holds" }, held),
          el("td", { "data-label": "Rows", class: typeof model.rowsAbout === "number" ? "" : "muted" }, typeof model.rowsAbout === "number" ? num(model.rowsAbout) : "No estimate"),
          el("td", { "data-label": "Metrics", class: model.metrics ? "" : "data-none" }, model.metrics ? num(model.metrics) : el("span", { class: "sr" }, "None")),
          el("td", { class: "text data-made", "data-label": "Made by", ...(file ? { title: file } : {}) }, file ? file.split("/").slice(model.madeBy ? -2 : -1).join("/") : "—"));
        row.dataset.name = model.name;
        row.dataset.type = model.tableType || "other";
        row.dataset.role = roleOf(model);
        // The whole row opens the table, except its own link and a drag that selects text.
        row.addEventListener("click", (event) => {
          if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          if (event.target.closest("a, button") || String(window.getSelection() || "")) return;
          open(model.name);
        });
        return row;
      };
      // Under a heading for what they hold, in the tiles' order. Each heading is its rows' own.
      const groups = ROLES.map((kind) => ({ kind, models: models.filter((model) => roleOf(model) === kind) })).filter((group) => group.models.length);
      body.replaceChildren(el("section", { class: "card catalog-card data-card", "aria-label": "Tables" },
        el("div", { class: "table-wrap" }, el("table", { class: "models-table data-table" },
          el("thead", {}, el("tr", {},
            el("th", { scope: "col", class: "text" }, "Table"),
            el("th", { scope: "col", class: "text" }, "What it is"),
            el("th", { scope: "col", class: "text data-holds" }, "Holds"),
            ["Rows", "Metrics"].map((text) => el("th", { scope: "col" }, text)),
            el("th", { scope: "col", class: "text" }, "Made by"))),
          groups.map((group) => el("tbody", {},
            el("tr", { class: "data-group" }, el("th", { scope: "rowgroup", colspan: "6", class: "text" }, el("span", { class: "data-band" }, icon(group.kind === "other" ? "table" : group.kind, 14), el("span", { class: "category-name" }, HOLDS[group.kind])))),
            group.models.map(line)))))));
      return;
    }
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

  if (plain) {
    count.className = "description data-foot";
    const foot = el("div", { class: "data-foot" }, count);
    const saying = el("p", { class: "data-said" }, TYPES_SAID);
    count.className = "";
    main.replaceChildren(
      ...dataHead(view, "/models"),
      el("div", { class: "data-bar data-find" },
        el("label", { class: "control metrics-search" }, el("span", { class: "control-label" }, "Search tables"),
          el("div", { class: "search-box" }, icon("search", 15), input)),
        tileSlot),
      saying, showing, body, pages, foot);
    await load();
    return;
  }
  main.replaceChildren(
    el("div", { class: "head" },
      el("div", { class: "head-text" }, el("h1", {}, "Models"), count),
      el("label", { class: "control metrics-search" }, el("span", { class: "control-label" }, "Search models"),
        el("div", { class: "search-box" }, icon("search", 15), input))),
    tileSlot, showing, body, pages);
  await load();
}
