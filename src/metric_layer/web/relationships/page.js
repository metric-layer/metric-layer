// The Relationships page (contract Part 11, D15.1; board P11-Relationships), a tab of
// Metrics at /relationships:
//
//   the map                      each semantic model a box, each link an arrow (map.js)
//   Links                        the same joins as a list, each with Remove
//   the selected table           its columns and what each is used as; Expose dimensions
//   Suggestions                  likely links found by name and data; Link these
//   Not in the semantic layer yet   tables with no semantic model; Add
//
// and, quietly above them, Link two tables and Add a table: the map leads, since most people
// come to look. The picked table's arrows are lit on the map. The table picked on the map is in the
// link (/relationships?table=fct_marketing). Changes open a dialog (change.js); where the
// page can neither write files nor propose (view.writes is null) it only reads.
//
// The map is the last build's: a saved change shows once `ml build` has run, and until
// then the page lists what was saved since.

import { skeleton } from "../blocks/frame.js";
import { el, steadily } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { modelPath, pageLink } from "../metrics/tiles.js";
import { dataHead, dataTitle, inData } from "../pages/data.js";
import { columnUses } from "../models/columns.js";
import { typeMark } from "../models/types.js";
import { kindChip, typeChip } from "../models/list.js";
import { allowed, pages } from "../registry.js";
import { instantLabel } from "../shell.js";
import { dimensionsDialog, linkDialog, removeDialog } from "./change.js";
import { drawMap } from "./map.js";
import { columnName, dimensionOf, entityOf, kindText, mono, notice, relationshipStyles } from "./words.js";

const PATH = "/relationships";
const MAP_UP_TO = 24; // Developers draws the editing map up to this many tables

// The page's own row of tabs: Map, then every page registered as a tab of /relationships
// (Part 12's Generate), for this build and this role. Such a page draws the same row with
// relationshipTabs(view, its own path); the row loads its own stylesheet. Null while there
// is nothing but the map.
export function relationshipTabs(view, active = PATH) {
  const more = pages().filter((page) => page.nav && typeof page.nav === "object" && page.nav.parent === PATH
    && (!page.feature || view.features[page.feature]) && allowed(view, page.action));
  if (!more.length) return null;
  const tab = (path, label) => {
    const link = pageLink(view, `${view.settings.basePath}${path}`, label, { class: `rel-tab${path === active ? " on" : ""}` });
    if (path === active) link.setAttribute("aria-current", "page");
    return link;
  };
  const row = el("nav", { class: "rel-tabs", "aria-label": "Relationships" }, tab(PATH, "Map"), more.map((page) => tab(page.path, page.nav.label || page.title)));
  // The row brings its own styles, for a page that draws nothing else of Relationships;
  // it stays out of sight until they are in, so it is never seen unstyled.
  row.style.visibility = "hidden";
  relationshipStyles(view.main).then(() => {
    row.style.visibility = "";
  });
  return row;
}

// What was saved from this page since the build it shows: [summary], for each project.
const saved = new Map();

function savedSince(view) {
  const key = view.settings.apiBase;
  const built = (view.project && view.project.builtAt) || null;
  if (!saved.has(key) || saved.get(key).built !== built) saved.set(key, { built, items: [], added: new Set() });
  return saved.get(key);
}

const card = (title, note, ...children) => el("section", { class: "card rel-card", "aria-label": title },
  el("div", { class: "rel-card-head" }, el("h2", {}, title), note ? el("p", { class: "rel-card-note" }, note) : null), children.flat(2));

// A column's name that breaks after a "_" when it has to, not inside a word.
const breakable = (name) => String(name).split(/(?<=_)/).flatMap((part, index) => (index ? [el("wbr"), part] : [part]));

// What a column is used as: "Key", "Links to brand", "time dimension", "dimension".
function role(model, column) {
  const entity = entityOf(model, column);
  const dimension = dimensionOf(model, column);
  const parts = [
    entity ? (entity.type === "foreign" ? `Links to ${entity.name}` : "Key") : null,
    dimension ? (dimension.type === "time" ? "time dimension" : "dimension") : column.dimension ? "dimension" : null,
  ].filter(Boolean);
  return parts.length ? parts.join(" · ") : el("span", { class: "muted" }, "Not exposed");
}

export async function renderRelationships(main, view) {
  view.loading(() => [skeleton()]);
  const [data, listed] = await Promise.all([
    view.api.get("/relationships"),
    // The metrics' labels, for "Gross adds and Spend can be grouped by …" (names stand in without
    // them), and what each is counted from, for what a column is used by.
    view.api.get("/metrics?set=all&limit=200").catch(() => ({})),
    relationshipStyles(main),
  ]);
  if (view.stale()) return;
  for (const key of ["models", "links", "unmodelled", "dangling"]) if (!Array.isArray(data[key])) data[key] = [];
  // A seed is a CSV file and a step is only there to build other tables: neither is offered to be set up.
  const offered = () => data.unmodelled.filter((model) => !["seed", "step"].includes(model.role) && model.resourceType !== "seed");
  const metrics = Array.isArray(listed.metrics) ? listed.metrics : [];
  data.labels = new Map(metrics.map((metric) => [metric.name, metric.label || metric.name]));
  const everyMetric = metrics.length > 0 && metrics.length >= (Number(listed.total) || 0);

  const { basePath } = view.settings;
  const can = Boolean(view.writes);
  const query = new URLSearchParams(view.route.query);
  const named = query.get("table");
  let selected = data.models.some((model) => model.name === named) ? named : (data.models[0] || {}).name || null;

  // A table added since the last build isn't on the map yet, but it can't be added again.
  const { items: pending, added } = savedSince(view);
  const leaveOutAdded = () => { data.unmodelled = data.unmodelled.filter((model) => !added.has(model.name)); };
  leaveOutAdded();
  const pendingSlot = el("div", { class: "rel-slot" });
  const drawPending = () => pendingSlot.replaceChildren(...(pending.length ? [notice("info",
    el("div", {}, el("b", {}, `Saved since the last build: ${plural(pending.length, "change")}.`), " Run ml build to see ", pending.length === 1 ? "it" : "them", " on the map."),
    pending.map((text) => el("div", {}, text)))] : []));
  const onSaved = ({ summary, added: name = null }) => {
    pending.push(summary || "A change to the project's YAML.");
    drawPending();
    if (!name) return;
    added.add(name);
    leaveOutAdded();
    drawWaiting();
  };

  // ---- the map ----
  const selectedSlot = el("div", { class: "rel-slot" });
  // In Developers, a project with more tables than fit a readable map gets a list to pick from in
  // its place: the map is for editing a handful of links, and Overview is the place to look.
  const big = inData(view) && data.models.length > MAP_UP_TO;
  const chooser = big ? el("select", { class: "field rel-input rel-chooser", "aria-label": "The table to edit" },
    data.models.map((model) => el("option", { value: model.name, ...(model.name === selected ? { selected: "" } : {}) }, model.name))) : null;
  const map = big ? { node: el("label", { class: "rel-field" }, "Table", chooser), width: 520, measure() {}, select(name) { chooser.value = name; } } : drawMap(data, {
    selected, plain: inData(view), onSelect: (name) => onSelect(name),
  });
  if (chooser) chooser.addEventListener("change", () => onSelect(chooser.value));
  // A big project lists the picked table's links only, not every link there is.
  const narrow = () => {
    if (!big) return;
    for (const row of linksCard.querySelectorAll("tbody tr")) row.hidden = !row.dataset.models.split(" ").includes(selected);
    linksCard.querySelector("h2").textContent = `Links of ${selected}`;
  };
  function onSelect(name) {
    {
      selected = name;
      map.select(name);
      narrow();
      steadily(selectedSlot, main, drawSelected);
      query.set("table", name);
      view.setUrl(`${basePath}${PATH}?${query}`, { replace: true });
      const box = selectedSlot.getBoundingClientRect();
      if (box.top > window.innerHeight - 80) selectedSlot.scrollIntoView({ block: "start", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" });
    }
  }
  const builtAt = view.project && view.project.builtAt ? instantLabel(view.project.builtAt, view.project.timezone) : "";
  const mapCard = card(`${plural(data.models.length, inData(view) ? "table" : "semantic model")}, ${plural(data.links.length, "link")}`,
    `${builtAt ? `As of the build of ${builtAt}. ` : ""}${big ? "Pick a table to see its columns." : "Select a table to see its columns."}`,
    data.models.length ? map.node : el("div", { class: "empty" }, inData(view) ? "No table is set up yet. Add one to give it a key and dimensions." : "No table is in the semantic layer yet. Add one to give it a key and dimensions."));
  mapCard.classList.add("rel-map-card");

  // ---- Links ----
  const linksCard = card("Every link", "A column, and the key it points to.",
    data.links.length
      ? el("div", { class: "table-wrap" }, el("table", { class: "rel-links" },
        el("thead", {}, el("tr", {},
          ["From", "Points to", "Link"].map((text) => el("th", { scope: "col", class: "text" }, text)),
          can ? el("th", { scope: "col" }, el("span", { class: "sr" }, "Actions")) : null)),
        el("tbody", {}, data.links.map((link) => {
          // A one to one link joins two keys: it goes when one of the keys does, not from here.
          const remove = can && link.kind === "many_to_one" ? el("button", { type: "button", class: "link rel-remove", "aria-label": `Remove the link from ${columnName(link.from)}` }, "Remove") : null;
          if (remove) remove.addEventListener("click", () => removeDialog(view, data, link, { onSaved }));
          const row = el("tr", {},
            el("th", { scope: "row", class: "text rel-links-from" }, mono(columnName(link.from))),
            el("td", { class: "text rel-links-to" }, el("span", { class: "rel-links-arrow", "aria-hidden": "true" }, "→ "), mono(columnName(link.to))),
            el("td", { class: "text rel-links-kind" }, `${link.entity} · ${kindText(link.kind)}`),
            can ? el("td", { class: "rel-links-action" }, remove) : null);
          row.dataset.from = columnName(link.from);
          row.dataset.models = `${link.from.model} ${link.to.model}`;
          return row;
        }))))
      : el("p", { class: "rel-none" }, `No links yet. ${can ? "Link two tables to group" : "A link between two tables groups"} one table's metrics by another's columns.`),
    data.dangling.length
      ? el("div", { class: "rel-dangling" }, data.dangling.map((each) => el("p", {}, icon("warning", 14),
        el("span", {}, mono(columnName(each)), " points to ", mono(each.entity), ", which no table has as its key yet."))))
      : null);

  narrow();

  // ---- the selected table ----
  // In Developers it says each column as the table's own page does (../models/columns.js).
  const plain = inData(view);
  const uses = (model) => ({
    entities: model.entities, dimensions: model.dimensions,
    target: (entity) => (data.links.find((link) => link.from.model === model.name && link.entity === entity) || { to: {} }).to.model || null,
    metrics: metrics.filter((metric) => metric.semanticModel === model.semanticModel), complete: everyMetric,
  });
  function drawSelected() {
    const model = data.models.find((each) => each.name === selected);
    if (!model) {
      selectedSlot.replaceChildren();
      return;
    }
    const expose = can ? el("button", { type: "button", class: "plain small" }, "Expose dimensions") : null;
    if (expose) expose.addEventListener("click", () => dimensionsDialog(view, data, { model: model.name, onSaved }));
    const node = el("section", { class: "card rel-card rel-selected", "aria-label": `The selected table: ${model.name}` },
      plain ? el("div", { class: "rel-card-head" },
        el("h2", {}, model.name, " ", kindChip(model.tableType)),
        model.description ? el("p", { class: "rel-card-note" }, model.description) : null)
        : el("div", { class: "rel-card-head" },
          el("h2", {}, model.semanticModel || model.name, " ", typeChip(model.tableType)),
          el("p", { class: "rel-card-note rel-mono" }, [model.name, model.yamlFile].filter(Boolean).join(" · "))),
      el("table", { class: "rel-columns" },
        el("thead", {}, el("tr", {}, el("th", { scope: "col", class: "text" }, "Column"), el("th", { scope: "col", class: "text" }, plain ? "What it's for" : "Role"))),
        el("tbody", {}, model.columns.map((column) => el("tr", {},
          el("th", { scope: "row", class: "text" }, mono(breakable(column.name), { class: "rel-column-name" }), el("span", { class: "rel-column-type" }, typeMark(column.type, "unknown type"))),
          el("td", { class: "text" }, plain ? el("div", { class: "uses" }, columnUses(column, uses(model)).nodes) : role(model, column)))))),
      expose ? el("div", { class: "rel-buttons" }, expose) : null,
      pageLink(view, modelPath(view, model.name), inData(view) ? "Open the table's page" : "Open the model's page", { class: "rel-link" }));
    node.dataset.model = model.name;
    selectedSlot.replaceChildren(node);
  }
  drawSelected();

  // ---- Suggestions ----
  const suggestionsBody = el("div", { class: "rel-suggestions", "aria-live": "polite" }, notice("info", "Looking for likely links…"));
  const suggestionsCard = card("Suggestions", plain ? null : "Likely links, found by name and data.", suggestionsBody);
  view.api.get("/relationships/suggestions").then((answer) => {
    if (view.stale()) return;
    const found = Array.isArray(answer.suggestions) ? answer.suggestions : [];
    suggestionsBody.replaceChildren(
      ...(found.length ? found.map((each) => {
        const why = String(each.why || "");
        const tail = why.includes("; ") ? why.slice(why.indexOf("; ") + 2)
          : each.match >= 1 ? "every value matches" : typeof each.match === "number" ? `${Math.floor(each.match * 100)}% of values match` : why;
        const button = can ? el("button", { type: "button", class: "plain small" }, "Link these") : null;
        if (button) button.addEventListener("click", () => linkDialog(view, data, { from: each.from, to: each.to, onSaved }));
        const node = plain ? el("div", { class: "rel-suggestion" },
          el("div", { class: "rel-suggestion-text" }, mono(columnName(each.from)), el("span", { class: "rel-suggestion-arrow" }, el("span", { "aria-hidden": "true" }, " → "), el("span", { class: "sr" }, " could link to ")), mono(columnName(each.to))),
          el("div", { class: "rel-suggestion-why" }, why ? `${why.charAt(0).toUpperCase()}${why.slice(1)}.` : tail ? `${tail.charAt(0).toUpperCase()}${tail.slice(1)}.` : "",
            each.toInSemanticLayer === false ? ` Also sets up ${each.to.model}.` : ""),
          button)
          : el("div", { class: "rel-suggestion" },
            el("div", { class: "rel-suggestion-text" }, mono(columnName(each.from)), " matches ", mono(columnName(each.to)), tail ? `: ${tail}` : ""),
            el("div", { class: "rel-suggestion-why" }, why ? `${why} · ` : "", "entity ", mono(each.entity),
              each.toInSemanticLayer === false ? ` · adds ${each.to.model} to the semantic layer` : ""),
            button);
        node.dataset.from = columnName(each.from);
        return node;
      }) : [notice("quiet", "No likely links found.")]),
      ...(answer.stopped ? [el("p", { class: "rel-hint" }, "ml stopped looking early, so there may be more.")] : []));
  }, (error) => {
    if (error.code === "aborted" || view.stale()) return;
    suggestionsBody.replaceChildren(notice("quiet", error.message));
  });

  // ---- Not in the semantic layer yet ----
  const waitingSlot = el("div", { class: "rel-slot" });
  const drawWaiting = () => waitingSlot.replaceChildren(...(offered().length
    ? [card(inData(view) ? "Not set up yet" : "Not in the semantic layer yet",
      inData(view) ? "Tables with no key or dimensions yet."
        : `Tables with no semantic model.${can ? " Add one to give it a key and dimensions." : ""}`,
      el("div", { class: "rel-waiting" }, offered().map((model) => {
        const add = can ? el("button", { type: "button", class: "plain small", "aria-label": `Add ${model.name} to the semantic layer` }, "Add") : null;
        if (add) add.addEventListener("click", () => dimensionsDialog(view, data, { model: model.name, onSaved }));
        const row = el("div", { class: "rel-waiting-row" },
          el("div", { class: "rel-waiting-text" }, mono(model.name), el("div", { class: "rel-waiting-note" }, plain ? plural((model.columns || []).length, "column") : `${model.resourceType || "model"} · ${plural((model.columns || []).length, "column")}`)),
          add);
        row.dataset.model = model.name;
        return row;
      })))]
    : []));
  drawWaiting();

  // ---- the page ----
  const addTable = el("button", { type: "button", class: "plain small rel-edit" }, icon("plus", 14), "Add a table");
  addTable.addEventListener("click", () => dimensionsDialog(view, data, { onSaved }));
  const linkTables = el("button", { type: "button", class: "plain small rel-edit" }, icon("plus", 14), "Link two tables");
  linkTables.addEventListener("click", () => linkDialog(view, data, { from: { model: selected }, onSaved }));
  const tabs = relationshipTabs(view, PATH);

  // Where Developers is drawn this is under its Overview tab: the place's title and tabs, then
  // the way back to Overview, the page's line and its buttons.
  const intro = el("p", { class: "description" }, tabs ? "How your tables join, and the models ml can write for you."
    : plain ? "Edit links: how your tables join, and the columns that link them."
      : "How your tables join: each table's entities, and the links between them.");
  if (plain) dataTitle(view, PATH);
  linksCard.classList.add("rel-links-card");
  const layout = el("div", { class: "rel-layout" },
    el("div", { class: "rel-main", style: `--rel-map: ${map.width + 42}px` }, mapCard, linksCard),
    el("div", { class: "rel-side" }, selectedSlot, suggestionsCard, waitingSlot));
  main.replaceChildren(el("div", { class: "rel-page" },
    ...(plain ? [
      ...dataHead(view, PATH),
      el("div", { class: "data-bar" }, el("div", { class: "rel-edit-head" }, pageLink(view, `${basePath}${PATH}`, [icon("right", 12), "Overview"], { class: "rel-back" }), intro),
        can ? el("div", { class: "actions rel-actions" }, linkTables, addTable) : null),
    ] : [
      el("nav", { class: "crumbs", "aria-label": "Breadcrumb" }, pageLink(view, `${basePath}/metrics`, "Metrics"), icon("right", 12), el("span", { class: "crumb-now" }, "Relationships")),
      el("div", { class: "head" },
        el("div", { class: "head-text" }, el("h1", {}, "Relationships"), intro),
        can ? el("div", { class: "actions rel-actions" }, linkTables, addTable) : null),
    ]),
    tabs,
    // Said where a person could expect to change them: in ml dev, not in a host that only shows them.
    can || view.settings.chrome === "pages" ? null : el("p", { class: "rel-readonly-note" }, icon("info", 14), "Read only here: this page can't write the project's files or open a pull request, so links can't be changed."),
    pendingSlot,
    layout));
  drawPending();
  // Where the side cards don't fit beside the map they go under it, and then the picked
  // table's columns come straight after the map, before the long list of links.
  const again = () => {
    layout.classList.toggle("stacked", layout.clientWidth < map.width + 42 + 20 + 296);
    map.measure();
  };
  again();
  window.addEventListener("resize", again);
  view.signal.addEventListener("abort", () => window.removeEventListener("resize", again), { once: true });
}
