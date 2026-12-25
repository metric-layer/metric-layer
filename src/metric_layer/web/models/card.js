// A model's page at /models/{name} (contract Part 12, NEW-14.1; board P12-Model): its
// description; About (table, file, semantic model, primary entity, materialization and rows,
// and why it is FACT or DIM); Relationships out and in; its dimensions; the metrics defined
// on it, each a link to the metric's page (which links back here); its columns with types;
// Open the file where ml dev can (else nothing: the cloud's Open on GitHub is the host's);
// See lineage once a page answers that path; then the sections other tracks registered
// (page.js's registerModelSection), each drawn alone so one that fails leaves the rest.
//
// In ml dev's own frame it is a table of Data, and one look says what it is, how it connects,
// what it is made of and what uses it (plainPage):
//
//   the opening    its name, Fact or Dimension, Predicted when it is, the description, and a
//                  short strip of facts: where it is in the warehouse, its size, the file that
//                  makes it and the file that describes it
//   Links          a picture: the tables that link to it, this table, the tables it links to
//                  (the Relationships track's section, joins.js); a table with no links says
//                  so in the strip and has no card
//   Columns        each column once, with its type and what it is for (columns.js)
//   Metrics        the metrics counted from it, each with its formula
//   the SQL        that makes it, folded, as on a metric's page
//
// A host's frame keeps the page above.

import { el } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { copyText } from "../logs.js";
import { pages } from "../registry.js";
import { toast } from "../toast.js";
import { catalogStyles, drawn, formatGlyph, metricPath, modelPath, pageLink } from "../metrics/tiles.js";
import { dataTitle, inData } from "../pages/data.js";
import { sqlPart } from "../metrics/calculation.js";
import { explorePath, loadGraph, pagePath, soft } from "../lineage/graph.js";
import { neighbourhood } from "../lineage/picture.js";
import { relationshipStyles } from "../relationships/words.js";
import { columnUses } from "./columns.js";
import { typeMark } from "./types.js";
import { TYPE_LABELS, kindChip, predictedPill, roleOf, rowsText, typeChip } from "./list.js";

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

function about(model) {
  const mono = (text) => el("span", { class: "mono" }, text);
  return card("About", null, facts([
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

function dimensions(model) {
  const list = Array.isArray(model.dimensions) ? model.dimensions : [];
  const out = model.links && Array.isArray(model.links.out) ? model.links.out : [];
  if (!list.length && !out.length) return null;
  return card("Dimensions", plural(list.length, "dimension"),
    list.map((dimension) => el("div", { class: "model-dimension" },
      el("strong", {}, dimension.label || dimension.name), el("code", { class: "name-chip" }, dimension.name),
      dimension.type ? el("span", { class: "muted" }, dimension.type) : null)),
    out.length ? el("p", { class: "model-through" }, `More dimensions come through the links above: ${out.map((link) => link.label || link.semanticModel || link.to).join(", ")}.`) : null);
}

function metricsDefined(model, view) {
  const list = Array.isArray(model.metricsDefined) ? model.metricsDefined : [];
  if (!list.length) return null;
  return card("Metrics defined here", plural(list.length, "metric"),
    el("div", { class: "defined" }, list.map((metric) => el("div", { class: "defined-row" },
      el("span", { class: "defined-name" }, formatGlyph(metric.format),
        pageLink(view, metricPath(view, metric.name), metric.label || metric.name, { class: "catalog-link" }),
        metric.hidden ? el("span", { class: "badge hidden-metric", title: "Left out of lists and search; still answers by name" }, "Hidden") : null),
      el("code", {}, metric.expression || [metric.agg, metric.expr].filter(Boolean).join(" of ") || metric.kind || "")))));
}

function columns(model) {
  const list = Array.isArray(model.columns) ? model.columns : [];
  if (!list.length) return null;
  const role = (column) => [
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

// "warehouse"."main"."dim_channels" as people say it: warehouse.main.dim_channels.
const said = (relation) => String(relation || "").replace(/"([^"]+)"/g, "$1");

// ---- a table of Data, in ml dev's own frame ----
function plainPage(main, view, model, sections, buttons, kind, graph) {
  const { basePath } = view.settings;
  const out = model.links && Array.isArray(model.links.out) ? model.links.out : [];
  const defined = Array.isArray(model.metricsDefined) ? model.metricsDefined : [];
  const list = Array.isArray(model.columns) ? model.columns : [];
  const role = roleOf(model);

  // The small print under the description: where it is, how big, and its files by their short
  // names (the whole path on hover). Nothing in it breaks inside a word.
  const dotted = (text) => String(text).split(/(?<=\.)/).flatMap((part, index) => (index ? [el("wbr", {}), part] : [part]));
  // A file: its name, and a press opens it where ml dev can, else copies its path.
  const fileChip = (path, says, open) => {
    const name = String(path).split("/").pop();
    const can = Boolean(open && view.features.openFile);
    const button = el("button", { type: "button", class: "table-file", title: `${says}: ${path}${can ? "" : " (press to copy the path)"}` }, icon("file", 13), el("span", {}, name));
    button.setAttribute("aria-label", `${says}: ${path}. ${can ? "Open the file" : "Copy the path"}`);
    button.addEventListener("click", async () => {
      const root = button.closest(".ml");
      if (!can) {
        copyText(root, String(path), "Path copied.");
        return;
      }
      try {
        await open();
      } catch (error) {
        if (error.code === "aborted") return;
        if (error.path) copyText(root, error.path, "No editor opened it. Path copied.");
        else toast(root, error.message);
      }
    });
    return button;
  };
  const api = () => view.client(view.signal);
  const size = [typeof model.rowsAbout === "number" ? capital(rowsText(model.rowsAbout)) : null,
    kind === "seed" ? null : kind ? `a ${kind}` : model.materialized ? `a ${model.materialized}` : null].filter(Boolean).join(", ");
  const strip = el("p", { class: "table-meta" }, [
    model.relation ? el("span", { class: "table-where mono", title: "Where it is in the warehouse" }, dotted(said(model.relation))) : null,
    size ? el("span", { class: "table-size" }, size) : null,
    model.file || model.sqlFile ? fileChip(model.file || model.sqlFile, kind === "seed" ? "The CSV file it is loaded from" : "The file that makes it", () => api().post(`/models/${encodeURIComponent(model.name)}/open`, {})) : null,
    model.yamlFile ? fileChip(model.yamlFile, model.semanticModel ? `The file that describes it, as the semantic model ${model.semanticModel}` : "The file that describes it", () => api().post(`/models/${encodeURIComponent(model.name)}/open`, { file: "yaml" })) : null,
    model.madeBy ? el("span", { class: "table-by" }, "predicted by ", fileChip(model.madeBy, "The Python file that predicts it", defined[0] ? () => api().post("/open", { made: defined[0].name }) : null)) : null,
    // A table Links can set up says so; a seed, a step or a calendar table has nothing to set up.
    !model.semanticModel && role === "other" && !kind && !model.yamlFile
      ? el("span", { class: "table-setup" }, "Not set up for metrics. ", pageLink(view, `${basePath}/relationships?edit=1`, "Set it up", { class: "catalog-link" })) : null,
    ...(Array.isArray(model.tags) ? model.tags.map((tag) => el("span", { class: "chip" }, tag)) : []),
    model.group ? el("span", {}, `Group ${model.group}`) : null,
  ].filter(Boolean));

  // Columns: each once, with what it is for. A column nothing uses is quiet.
  const table = {
    entities: model.entities, dimensions: model.dimensions, metrics: defined,
    target: (entity) => (out.find((link) => link.entity === entity) || {}).to || null,
    tableLink: (name) => pageLink(view, modelPath(view, name), name, { class: "catalog-link" }),
    metricLink: (metric) => pageLink(view, metricPath(view, metric.name), metric.label || metric.name, { class: "catalog-link" }),
  };
  // A table that isn't set up for metrics has nothing to say a column is for: name and type only.
  const setUp = Boolean(model.semanticModel);
  const columnsCard = list.length ? card("Columns", plural(list.length, "column"),
    el("div", { class: "table-wrap" }, el("table", { class: `columns-table uses-table${setUp ? "" : " bare"}` },
      el("thead", {}, el("tr", {}, ["Column", "Type", setUp ? "What it's for" : null].filter(Boolean).map((text) => el("th", { scope: "col", class: "text" }, text)))),
      el("tbody", {}, list.map((column) => {
        const uses = setUp ? columnUses(column, table) : null;
        return el("tr", { class: !uses || uses.used ? "" : "unused" },
          el("th", { scope: "row", class: "text" }, column.name), el("td", { class: "text column-type" }, typeMark(column.type)),
          uses ? el("td", { class: "text" }, el("div", { class: "uses" }, uses.nodes)) : null);
      }))))) : null;
  if (columnsCard) columnsCard.classList.add("columns-card");

  const metricsCard = defined.length ? card("Metrics", `${defined.length} counted from this table`,
    el("div", { class: "defined" }, defined.map((metric) => el("div", { class: "defined-row" },
      el("span", { class: "defined-name" }, formatGlyph(metric.format),
        pageLink(view, metricPath(view, metric.name), metric.label || metric.name, { class: "catalog-link" }),
        metric.hidden ? el("span", { class: "badge hidden-metric", title: "Left out of lists and search; still answers by name" }, "Hidden") : null),
      el("code", {}, metric.expression || [metric.agg, metric.expr].filter(Boolean).join(" of ") || metric.kind || ""))))) : null;

  // How it connects: the lineage picture, one step each way, and the way into the explorer.
  const node = graph ? ["model", "seed", "snapshot"].map((each) => graph.nodes.get(`${each}.${model.name}`)).find(Boolean) : null;
  const around = node ? neighbourhood(view, graph, node.id, { href: (each) => pagePath(view, each) || explorePath(view, each.id), onPick: (id) => {
    const to = graph.nodes.get(id);
    view.go(pagePath(view, to) || explorePath(view, id));
  } }) : null;
  const picture = node ? el("section", { class: "card table-lineage", "aria-label": "Lineage" },
    el("div", { class: "card-head" }, el("div", { class: "card-titles" }, el("h2", {}, "Lineage")),
      pageLink(view, explorePath(view, node.id), ["Explore from here", icon("right", 12)], { class: "plain small table-explore" })),
    around || el("p", { class: "lg-path-none" }, "Nothing is built from it, and it is built from nothing the project knows.")) : null;
  const rest = sections.filter((section) => section.name !== "joins").map((section) => drawn(section.render, model, view)).filter(Boolean);
  const sql = kind === "seed" || !(model.file || model.sqlFile) ? null
    : el("section", { class: "card table-sql", "aria-label": "SQL" });
  if (sql) {
    const [button, box] = sqlPart({ model: model.name, sqlFile: model.sqlFile }, view);
    sql.replaceChildren(el("div", { class: "calc-node" }, el("div", { class: "calc-folds" }, button), box));
  }

  const see = buttons.find((button) => button.tagName === "A") || null; // See lineage, where a host's page answers it
  main.replaceChildren(...[
    el("nav", { class: "crumbs", "aria-label": "Breadcrumb" },
      el("span", {}, "Data"), icon("right", 12), pageLink(view, `${basePath}/models`, "Tables"), icon("right", 12), el("span", { class: "crumb-now" }, model.name)),
    el("div", { class: "head table-head" },
      el("div", { class: "head-text" },
        el("h1", {}, el("span", { class: "metric-title" }, soft(model.name)), " ", kindChip(role), predictedPill(model)),
        model.description ? el("p", { class: "description metric-lede" }, model.description) : kind === "seed" ? el("p", { class: "description metric-lede" }, "A seed: a CSV file in the project, loaded as a table.")
            : kind ? el("p", { class: "description metric-lede" }, `A dbt ${kind}.`) : null,
        strip),
      see ? el("div", { class: "actions" }, see) : null),
    picture,
    columnsCard || metricsCard ? el("div", { class: `model-grid table-grid${columnsCard && metricsCard ? "" : " one"}` }, columnsCard, metricsCard) : null,
    sql,
    rest.length ? el("div", { class: "model-sections" }, rest) : null,
  ].filter(Boolean));
}

export async function renderModel(main, view, name, sections = []) {
  const plain = inData(view); // ml dev's own frame: a table of Data
  // In that frame the page draws the table's place in the lineage; without the graph it draws the rest.
  const [model, map] = await Promise.all([view.api.get(`/models/${encodeURIComponent(name)}`),
    plain ? loadGraph(view).catch(() => null) : null, plain ? relationshipStyles(main) : catalogStyles(main)]);
  if (view.stale()) return;
  const { basePath } = view.settings;
  if (plain) dataTitle(view, "/models", model.name);
  else if (view.settings.chrome === "full") document.title = `${model.name} · Models`;
  const buttons = [lineage(view, model), view.features.openFile ? openFile(view, model) : null].filter(Boolean);
  const kind = model.resourceType && model.resourceType !== "model" ? model.resourceType : null;

  if (plain) {
    plainPage(main, view, model, sections, buttons, kind, map);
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
