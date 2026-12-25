// A model's page at /models/{name} (contract Part 12, NEW-14.1; board P12-Model): its
// description; About (table, file, semantic model, primary entity, materialization and rows,
// and why it is FACT or DIM); Relationships out and in; its dimensions; the metrics defined
// on it, each a link to the metric's page (which links back here); its columns with types;
// Open the file where ml dev can (else nothing: the cloud's Open on GitHub is the host's);
// See lineage once a page answers that path; then the sections other tracks registered
// (page.js's registerModelSection), each drawn alone so one that fails leaves the rest.
//
// In ml dev's own frame it is a table of Data, and reads in that order: what it holds and what
// predicts it under the name; the metrics counted from it and what they can be grouped by;
// its columns; how it links (the Relationships track's card, joins.js); and last, For
// developers: the names in the files. A host's frame keeps the page above.

import { el } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { copyText } from "../logs.js";
import { pages } from "../registry.js";
import { toast } from "../toast.js";
import { catalogStyles, drawn, metricPath, modelPath, pageLink } from "../metrics/tiles.js";
import { dataTitle, inData } from "../pages/data.js";
import { TYPE_LABELS, predictedPill, rowsText, typeChip } from "./list.js";

// Why a model has its label (tableTypeFrom, NEW-14.4), after the chip.
function typeReason(model) {
  const label = TYPE_LABELS[model.tableType] || "Other";
  const prefix = /^(fct_|fact_|dim_)/.exec(model.name || "");
  return {
    meta: "set by table_type in the model's config.meta",
    metrics: "because its semantic model holds metrics",
    links: "because other models link to it and it holds no metrics",
    name: `because its name starts with ${prefix ? prefix[1] : label === "FACT" ? "fct_" : "dim_"}`,
    other: "it holds no metrics and no model links to it",
  }[model.tableTypeFrom] || "";
}

const capital = (text) => String(text).charAt(0).toUpperCase() + String(text).slice(1);

const KINDS = { many_to_one: "many to one", one_to_many: "one to many", one_to_one: "one to one", many_to_many: "many to many" };
const kindText = (kind) => KINDS[kind] || String(kind || "").replace(/_/g, " ");

const card = (title, note, ...children) => el("section", { class: "card model-card" },
  el("div", { class: "card-head" }, el("div", { class: "card-titles" }, el("h2", {}, title)), note ? el("span", { class: "card-note" }, note) : null), children.flat(2));

const facts = (rows) => el("dl", { class: "describe-rows" }, rows.filter(Boolean).map(([name, value]) =>
  el("div", { class: "describe-row" }, el("dt", {}, name), el("dd", {}, value))));

// POST /models/{name}/open asks ml dev to open the model's SQL file. When no editor opens,
// the answer names the path, and the button becomes Copy path.
function openFile(view, model) {
  const button = el("button", { type: "button", class: "plain" }, icon("file", 14), "Open the file");
  button.addEventListener("click", async () => {
    const root = button.closest(".ml");
    button.disabled = true;
    try {
      await view.client(view.signal).post(`/models/${encodeURIComponent(model.name)}/open`, {});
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

// The lineage link, only when some page of this build answers its path (P7 adds that page).
function lineage(view, model) {
  const path = typeof model.lineage === "string" && model.lineage.startsWith("/") ? model.lineage : null;
  if (!path || !pages().some((page) => path === page.path || path.startsWith(`${page.path}/`))) return null;
  return pageLink(view, `${view.settings.basePath}${path}`, "See lineage", { class: "plain" });
}

function about(model, title = "About") {
  const mono = (text) => el("span", { class: "mono" }, text);
  return card(title, null, facts([
    model.relation ? ["Table", mono(model.relation)] : null,
    model.file || model.sqlFile ? ["File", mono(model.file || model.sqlFile)] : null,
    ["Semantic model", model.semanticModel
      ? [el("code", { class: "name-chip" }, model.semanticModel), model.yamlFile ? " " : null, model.yamlFile ? el("span", { class: "muted" }, model.yamlFile) : null]
      : el("span", { class: "muted" }, "None")],
    model.primaryEntity ? ["Primary entity", el("code", { class: "name-chip" }, model.primaryEntity)] : null,
    ["Materialized", `${model.materialized || "unknown"} · ${rowsText(model.rowsAbout)}`],
    ["Type", [typeChip(model.tableType), " ", el("span", { class: "muted" }, typeReason(model))]],
    Array.isArray(model.tags) && model.tags.length ? ["Tags", el("div", { class: "chips" }, model.tags.map((tag) => el("span", { class: "chip" }, tag)))] : null,
    model.group ? ["Group", model.group] : null,
  ]));
}

function relationships(model, view) {
  const links = model.links || {};
  const out = Array.isArray(links.out) ? links.out : [];
  const back = Array.isArray(links.in) ? links.in : [];
  const arrow = (way) => el("span", { class: `relation-arrow ${way}`, "aria-hidden": "true" },
    el("svg:svg", { width: 14, height: 14, viewBox: "0 0 16 16" }, el("svg:path", { d: "M3 8 H13 M9 4 L13 8 L9 12", fill: "none", stroke: "currentColor", "stroke-width": 1.5, "stroke-linecap": "round", "stroke-linejoin": "round" })));
  return card("Relationships", null,
    el("div", { class: "describe-sub" }, "Links out"),
    out.length
      ? el("div", { class: "relations" }, out.map((link) => el("div", { class: "relation" }, arrow("out"),
        el("span", { class: "relation-text" }, el("span", { class: "sr" }, "Links to: "), `${link.entity} · `,
          link.to ? pageLink(view, modelPath(view, link.to), `${link.label || link.semanticModel || link.to} (${link.to})`) : link.label || link.semanticModel || "",
          ` · ${kindText(link.kind)}`))))
      : el("p", { class: "relation-none relations" }, "This model links to no other."),
    el("div", { class: "describe-sub" }, "Links in"),
    back.length
      ? el("div", { class: "relations" }, back.map((link) => el("div", { class: "relation" }, arrow("in"),
        el("span", { class: "relation-text" },
          link.from ? pageLink(view, modelPath(view, link.from), link.semanticModel || link.from) : link.semanticModel || "",
          ` links here through ${link.entity}`))))
      : el("p", { class: "relation-none" }, "No model links here."));
}

function dimensions(model, plain = false) {
  const list = Array.isArray(model.dimensions) ? model.dimensions : [];
  const out = model.links && Array.isArray(model.links.out) ? model.links.out : [];
  if (!list.length && !out.length) return null;
  if (plain) {
    return card("Group by", list.length ? plural(list.length, "column") : null,
      list.map((dimension) => el("div", { class: "model-dimension" },
        el("strong", {}, dimension.label || dimension.name), el("code", { class: "name-chip" }, dimension.name),
        dimension.type === "time" ? el("span", { class: "muted" }, "a date") : null)),
      out.length ? el("p", { class: "model-through" }, `${list.length ? "More" : "Its metrics are grouped"} through its links: ${out.map((link) => link.label || link.semanticModel || link.to).join(", ")}.`) : null);
  }
  return card("Dimensions", plural(list.length, "dimension"),
    list.map((dimension) => el("div", { class: "model-dimension" },
      el("strong", {}, dimension.label || dimension.name), el("code", { class: "name-chip" }, dimension.name),
      dimension.type ? el("span", { class: "muted" }, dimension.type) : null)),
    out.length ? el("p", { class: "model-through" }, `More dimensions come through the links above: ${out.map((link) => link.label || link.semanticModel || link.to).join(", ")}.`) : null);
}

function metricsDefined(model, view, plain = false) {
  const list = Array.isArray(model.metricsDefined) ? model.metricsDefined : [];
  if (!list.length) return null;
  return card(plain ? "Metrics" : "Metrics defined here", plain ? `${list.length} counted from this table` : plural(list.length, "metric"),
    el("div", { class: "defined" }, list.map((metric) => el("div", { class: "defined-row" },
      el("span", { class: "defined-name" },
        pageLink(view, metricPath(view, metric.name), metric.label || metric.name, { class: "catalog-link" }),
        metric.hidden ? el("span", { class: "badge hidden-metric", title: "Left out of lists and search; still answers by name" }, "Hidden") : null),
      el("code", {}, metric.expression || [metric.agg, metric.expr].filter(Boolean).join(" of ") || metric.kind || "")))));
}

function columns(model, plain = false) {
  const list = Array.isArray(model.columns) ? model.columns : [];
  if (!list.length) return null;
  // In everyday words: the key names one row, a link points at another table's key.
  const linked = (column) => {
    const entity = (Array.isArray(model.entities) ? model.entities : []).find((each) => each.name === column.entity);
    return entity && entity.type === "foreign" ? `Links to ${column.entity}` : "Key";
  };
  const role = plain ? (column) => [
    column.entity ? el("span", { class: "tag-chip" }, linked(column)) : null,
    column.dimension ? el("span", { class: "tag-chip" }, "Group by") : null,
  ].filter(Boolean) : (column) => [
    column.entity ? el("span", { class: "tag-chip", title: `The key of the entity ${column.entity}` }, `entity: ${column.entity}`) : null,
    column.dimension ? el("span", { class: "tag-chip", title: `The dimension ${column.dimension}` }, "dimension") : null,
  ].filter(Boolean);
  const roles = list.some((column) => column.entity || column.dimension);
  return card("Columns", plural(list.length, "column"),
    el("div", { class: "table-wrap" }, el("table", { class: "columns-table" },
      el("thead", {}, el("tr", {}, ["Column", "Type", roles ? "Used as" : null].filter(Boolean).map((text) => el("th", { scope: "col", class: "text" }, text)))),
      el("tbody", {}, list.map((column) => el("tr", {},
        el("td", { class: "text" }, column.name), el("td", { class: "text" }, column.type || "—"),
        roles ? el("td", { class: "text" }, el("div", { class: "chips" }, role(column))) : null))))));
}

export async function renderModel(main, view, name, sections = []) {
  const [model] = await Promise.all([view.api.get(`/models/${encodeURIComponent(name)}`), catalogStyles(main)]);
  if (view.stale()) return;
  const { basePath } = view.settings;
  const plain = inData(view); // ml dev's own frame: a table of Data
  if (plain) dataTitle(view, "/models", model.name);
  else if (view.settings.chrome === "full") document.title = `${model.name} · Models`;
  const buttons = [lineage(view, model), view.features.openFile ? openFile(view, model) : null].filter(Boolean);
  const kind = model.resourceType && model.resourceType !== "model" ? model.resourceType : null;

  if (plain) {
    // What it holds, how big it is, and what predicts it: one quiet line under the description.
    const holds = { fact: "Things that happened", dimension: "Things you group by" }[model.tableType] || null;
    const first = Array.isArray(model.metricsDefined) && model.metricsDefined[0] ? model.metricsDefined[0].name : null;
    let predictor = null;
    if (model.madeBy && view.features.openFile && first) {
      predictor = el("button", { type: "button", class: "file-link", title: "Open the file" }, String(model.madeBy));
      predictor.addEventListener("click", () => view.client(view.signal).post("/open", { made: first }).catch((error) => {
        if (error.code !== "aborted") toast(predictor.closest(".ml"), error.message);
      }));
    } else if (model.madeBy) predictor = el("strong", {}, String(model.madeBy));
    const said = [
      holds ? el("span", { class: "metric-fact" }, holds) : null,
      typeof model.rowsAbout === "number" ? el("span", { class: "metric-fact" }, capital(rowsText(model.rowsAbout))) : null,
      predictor ? el("span", { class: "metric-fact" }, "Predicted by ", predictor) : null,
    ].filter(Boolean);
    main.replaceChildren(
      el("nav", { class: "crumbs", "aria-label": "Breadcrumb" },
        el("span", {}, "Data"), icon("right", 12), pageLink(view, `${basePath}/models`, "Tables"), icon("right", 12), el("span", { class: "crumb-now" }, model.name)),
      el("div", { class: "head table-head" },
        el("div", { class: "head-text" },
          el("h1", {}, el("span", { class: "metric-title" }, model.name), " ", typeChip(model.tableType), predictedPill(model)),
          model.description ? el("p", { class: "description metric-lede" }, model.description) : kind ? el("p", { class: "description metric-lede" }, `A dbt ${kind}.`) : null,
          said.length ? el("p", { class: "metric-facts" }, said) : null),
        buttons.length ? el("div", { class: "actions" }, buttons) : null),
      el("div", { class: "model-grid" },
        el("div", { class: "model-column" }, [metricsDefined(model, view, true), dimensions(model, true)].filter(Boolean)),
        el("div", { class: "model-column" }, [columns(model, true)].filter(Boolean))),
      el("div", { class: "model-sections" }, sections.map((section) => drawn(section.render, model, view)).filter(Boolean)),
      el("div", { class: "model-developers" }, about(model, "For developers")));
    return;
  }

  main.replaceChildren(
    el("nav", { class: "crumbs", "aria-label": "Breadcrumb" },
      plain ? el("span", {}, "Data") : pageLink(view, `${basePath}/metrics`, "Metrics"), icon("right", 12),
      pageLink(view, `${basePath}/models`, plain ? "Tables" : "Models"), icon("right", 12), el("span", { class: "crumb-now" }, model.name)),
    el("div", { class: "head" },
      el("div", { class: "head-text" },
        el("h1", {}, model.name, " ", typeChip(model.tableType)),
        model.description ? el("p", { class: "description" }, model.description) : kind ? el("p", { class: "description" }, `A dbt ${kind}.`) : null),
      buttons.length ? el("div", { class: "actions" }, buttons) : null),
    el("div", { class: "model-grid" },
      el("div", { class: "model-column" }, [about(model), relationships(model, view), dimensions(model)].filter(Boolean)),
      el("div", { class: "model-column" }, [metricsDefined(model, view), columns(model)].filter(Boolean))),
    el("div", { class: "model-sections" }, sections.map((section) => drawn(section.render, model, view)).filter(Boolean)));
}
