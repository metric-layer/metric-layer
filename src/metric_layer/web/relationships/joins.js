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

// Where the pages of Developers are drawn (ml dev's own frame, a host's that turned `data` on) the page speaks of tables; another host's keeps Relationships.
const mapLink = (view, table, model = false) => pageLink(view, relationshipsPath(view, table), inData(view) ? (model ? "See it on the map of every table" : `See ${table} in Developers, Edit links`) : `See ${table} on the Relationships map`, { class: "rel-link" });

export function joinsMetricSection(metric, view) {
  const name = metric.modelName || null;
  // In ml dev's own frame the metric's page links to its table, whose page draws the links: said once.
  if (!name || !allowed(view, "explore") || inData(view)) return null;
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

// ---- a table's links as a picture (ml dev's own frame) ----
//
// The tables that link to this one on the left, this table in the middle, the tables it links
// to on the right, each a box that opens that table. The lines say the column once: every
// table that points at this one points at its key, so the key is named on the one arrow in,
// and a table says its own column only when it is spelt differently. A long side shows its
// first few and a button for the rest. In narrow space the three parts stack, top to bottom.

const SHOWN = 8; // a side with more tables than this shows this many, then "Show all"

function picture(view, model, data) {
  const byName = new Map(data.models.map((each) => [each.name, each]));
  const out = data.links.filter((link) => link.from.model === model.name && link.to.model !== model.name);
  const back = data.links.filter((link) => link.to.model === model.name && link.from.model !== model.name);
  const predicted = (name) => {
    const found = byName.get(name);
    return Boolean(found && (found.madeBy || /(^|\/)predictions\//.test(found.sqlFile || "")));
  };
  const box = (name, note) => {
    const link = pageLink(view, modelPath(view, name), [el("b", {}, name), note ? el("span", { class: "nb-note" }, note) : null], { class: `nb-box${predicted(name) ? " predicted" : ""}` });
    link.dataset.model = name;
    return link;
  };
  const other = (kind) => (kind === "many_to_one" ? null : kindText(kind));
  const notes = (...parts) => parts.filter(Boolean).join(" · ") || null;

  // One side: its boxes, the first few shown, and a button for the rest.
  const side = (way, label, items) => {
    const list = el("ul", { class: "nb-list", "aria-label": `${label} (${items.length})` }, items.map((item, index) => {
      const node = el("li", { class: "nb-item" }, item);
      if (index >= SHOWN && items.length > SHOWN + 1) node.hidden = true;
      return node;
    }));
    const hidden = [...list.children].filter((node) => node.hidden);
    const more = hidden.length ? el("button", { type: "button", class: "link nb-more" }, `Show all ${items.length}`) : null;
    if (more) {
      more.addEventListener("click", () => {
        for (const node of hidden) node.hidden = false;
        more.remove();
        hidden[0].querySelector("a")?.focus();
      });
    }
    return el("div", { class: `nb-side nb-${way}` }, el("div", { class: "nb-side-title" }, label), list, more);
  };

  // In: every link arrives at a key of this table. Out: each link leaves from its own column.
  const keys = [...new Set(back.map((link) => link.to.column))];
  const sources = back.map((link) => box(link.from.model, notes(
    link.from.column.toLowerCase() === link.to.column.toLowerCase() ? null : `from ${link.from.column}`,
    keys.length > 1 ? `to ${link.to.column}` : null, other(link.kind))));
  const targets = out.map((link) => el("div", { class: "nb-to" },
    el("span", { class: "nb-stub" }, el("span", { class: "nb-label" }, link.from.column)),
    box(link.to.model, notes(link.from.column.toLowerCase() === link.to.column.toLowerCase() ? null : `to ${link.to.column}`, other(link.kind)))));
  const centre = el("div", { class: "nb-centre" }, el("b", {}, model.name),
    el("span", { class: "nb-note" }, "this table"));
  const allOne = [...out, ...back].every((link) => link.kind === "many_to_one");
  const sentence = [
    back.length ? `${plural(back.length, "table")} ${back.length === 1 ? "links" : "link"} to it` : null,
    out.length ? `it links to ${plural(out.length, "table")}` : null,
  ].filter(Boolean).join(", and ");
  return el("div", { class: "nb-wrap" },
    el("div", { class: "nb", role: "group", "aria-label": `How ${model.name} connects` }, [
      back.length ? side("in", "Link to it", sources) : null,
      back.length ? el("div", { class: "nb-arrow", "aria-hidden": "true" }, el("span", { class: "nb-label" }, keys.length === 1 ? keys[0] : "")) : null,
      centre,
      out.length ? el("div", { class: "nb-arrow nb-plain", "aria-hidden": "true" }) : null,
      out.length ? side("out", "It links to", targets) : null,
    ].filter(Boolean)),
    el("p", { class: "nb-said" }, `${sentence.charAt(0).toUpperCase()}${sentence.slice(1)}.`,
      allOne ? " Each link is many to one: many rows of the table the arrow leaves match one row of the table it points to." : ""));
}

// On a table's page in ml dev's own frame this is the page's one card about links, so it is
// called Links and speaks of tables; a host's page has its own Relationships card above it.
export function joinsModelSection(model, view) {
  // In ml dev's own frame a table's page says what it joins itself: the Group by shelf and the Joins fold (../lineage/thing.js).
  if (!model || !model.name || !allowed(view, "explore") || inData(view)) return null;
  const plain = false;
  return joinsCard(view, (data) => {
    const added = data.models.some((each) => each.name === model.name);
    if (!added) {
      return data.unmodelled.some((each) => each.name === model.name)
        ? [el("p", { class: "rel-card-note" }, plain ? "This table isn't set up for metrics yet, so it links to nothing. Add it in Developers, under Edit links." : "This table isn't in the semantic layer yet, so it joins nothing. Add it on the Relationships page."),
          pageLink(view, relationshipsPath(view), inData(view) ? "Open Links" : "Open Relationships", { class: "rel-link" })]
        : null;
    }
    if (plain) return [picture(view, model, data), mapLink(view, model.name, true)];
    const out = data.links.filter((link) => link.from.model === model.name);
    const back = data.links.filter((link) => link.to.model === model.name);
    const part = (title, links, other, none) => [
      el("div", { class: "rel-join-title" }, title),
      links.length ? el("ul", { class: "rel-join-list" }, links.map((link) => linkRow(view, link, other(link)))) : el("p", { class: "rel-none" }, none),
    ];
    return [
      part("Links out", out, (link) => link.to.model, "This model links to no other."),
      part("Links in", back, (link) => link.from.model, "No model links here."),
      mapLink(view, model.name),
    ];
  }, plain ? "Links" : "Joins");
}
