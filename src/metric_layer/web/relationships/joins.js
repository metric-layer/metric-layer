// What the Relationships track adds to the catalog's pages (contract Part 11, 11.6.5):
//
//   joinsMetricSection   on a metric's page: what its semantic model joins, each link with
//                        its entity and kind, and the way to the map with that table selected
//   joinsModelSection    on a model's page: its links out and in, column to column
//
// Both read GET /relationships. A card with nothing to say is left out; one that can't load
// goes quietly, since the page it sits on is not about joins.

import { el } from "../dom.js";
import { plural } from "../format.js";
import { modelPath, pageLink } from "../metrics/tiles.js";
import { inData } from "../pages/data.js";
import { allowed } from "../registry.js";
import { columnName, kindText, mono, relationshipStyles, relationshipsPath } from "./words.js";

// One link as a row: `fct_marketing.brand_name → dim_brands.brand_name`, then
// `brand · many to one`. `other` is the table the row leads to.
function linkRow(view, link, other) {
  return el("li", { class: "rel-join" },
    el("span", { class: "rel-join-columns" }, mono(columnName(link.from)), el("span", { "aria-hidden": "true" }, " → "), el("span", { class: "sr" }, " points to "), mono(columnName(link.to))),
    el("span", { class: "rel-join-kind" }, `${link.entity} · ${kindText(link.kind)}`),
    inData(view) ? pageLink(view, modelPath(view, other), "Table", { class: "rel-link rel-join-model", "aria-label": `Open the table ${other}` })
      : pageLink(view, modelPath(view, other), "Model", { class: "rel-link rel-join-model", "aria-label": `Open the model ${other}` }));
}

// A card that fills once the map has answered; fill(data) returns its content, or null.
function joinsCard(view, fill, title = "Joins") {
  const body = el("div", { class: "rel-joins-body" });
  const node = el("section", { class: "card rel-card rel-joins", "aria-label": title, hidden: "" },
    el("div", { class: "rel-card-head" }, el("h2", {}, title)), body);
  Promise.all([view.api.get("/relationships"), relationshipStyles(view.main)]).then(([data]) => {
    if (view.stale()) return;
    const content = fill({ models: data.models || [], links: data.links || [], unmodelled: data.unmodelled || [] });
    if (!content) {
      node.remove();
      return;
    }
    body.replaceChildren(...[content].flat(2).filter(Boolean));
    node.hidden = false;
  }, () => node.remove());
  return node;
}

// ml dev's own frame calls the page Data's Links tab; a host's keeps Relationships.
const mapLink = (view, table) => pageLink(view, relationshipsPath(view, table), inData(view) ? `See ${table} in Data, Links` : `See ${table} on the Relationships map`, { class: "rel-link" });

export function joinsMetricSection(metric, view) {
  const name = metric.modelName || null;
  if (!name || !allowed(view, "explore")) return null;
  return joinsCard(view, (data) => {
    const model = data.models.find((each) => each.name === name);
    if (!model) return null;
    const out = data.links.filter((link) => link.from.model === name);
    return [
      el("p", { class: "rel-card-note" }, out.length
        ? [`${metric.label || metric.name} is defined on `, mono(model.semanticModel), `, which joins ${plural(out.length, "table")}. It can be grouped by their dimensions.`]
        : [`${metric.label || metric.name} is defined on `, mono(model.semanticModel), ", which joins no other table yet."]),
      out.length ? el("ul", { class: "rel-join-list" }, out.map((link) => linkRow(view, link, link.to.model))) : null,
      mapLink(view, name),
    ];
  });
}

// On a table's page in ml dev's own frame this is the page's one card about links, so it is
// called Links and speaks of tables; a host's page has its own Relationships card above it.
export function joinsModelSection(model, view) {
  if (!model || !model.name || !allowed(view, "explore")) return null;
  const plain = inData(view);
  return joinsCard(view, (data) => {
    const added = data.models.some((each) => each.name === model.name);
    if (!added) {
      return data.unmodelled.some((each) => each.name === model.name)
        ? [el("p", { class: "rel-card-note" }, plain ? "This table isn't set up for metrics yet, so it links to nothing. Add it in Data, under Links." : "This table isn't in the semantic layer yet, so it joins nothing. Add it on the Relationships page."),
          pageLink(view, relationshipsPath(view), inData(view) ? "Open Links" : "Open Relationships", { class: "rel-link" })]
        : null;
    }
    const out = data.links.filter((link) => link.from.model === model.name);
    const back = data.links.filter((link) => link.to.model === model.name);
    const part = (title, links, other, none) => [
      el("div", { class: "rel-join-title" }, title),
      links.length ? el("ul", { class: "rel-join-list" }, links.map((link) => linkRow(view, link, other(link)))) : el("p", { class: "rel-none" }, none),
    ];
    return [
      part(plain ? "Links to" : "Links out", out, (link) => link.to.model, plain ? "This table links to no other." : "This model links to no other."),
      part(plain ? "Linked from" : "Links in", back, (link) => link.from.model, plain ? "No table links here." : "No model links here."),
      mapLink(view, model.name),
    ];
  }, plain ? "Links" : "Joins");
}
