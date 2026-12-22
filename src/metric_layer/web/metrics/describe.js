// What the catalog adds to a metric's page (contract Part 11, D25.1; Part 12, NEW-5.1 and
// NEW-14.1; board P11-Search, "Describe"). index.js registers:
//
//   describeSection   one section under the metric's facts, holding up to four cards:
//                     About (synonyms, owner, tags, group, category, the model it is defined on),
//                     Related metrics (each a link, with why it is related),
//                     Used by (dashboards, plans, predictions),
//                     Example query (the `ml query` line and the MCP arguments, each with Copy).
//                     A card with nothing to say is left out; with no card there is no section.
//   certifiedBadge    the Certified badge beside the title
//   featuredBadge     the star beside the title (an indicator; CC2 makes it a button)
//
// Everything comes from GET /metrics/{name}, which the page has already read.

import { el } from "../dom.js";
import { icon } from "../icons.js";
import { copyText } from "../logs.js";
import { categoryChip } from "./categories.js";
import { star } from "./featured.js";
import { certifiedBadge as certified } from "./search.js";
import { catalogStyles, metricPath, modelPath, pageLink } from "./tiles.js";

const list = (value) => (Array.isArray(value) ? value.filter((each) => each != null && each !== "") : []);

// A part of the page that needs catalog.css: kept out of sight until the stylesheet is in.
function styled(node, view) {
  node.hidden = true;
  catalogStyles(view.main).then(() => {
    node.hidden = false;
  });
  return node;
}

const card = (title, ...children) => el("section", { class: "card describe-card" },
  el("div", { class: "card-head" }, el("div", { class: "card-titles" }, el("h2", {}, title))), children.flat(2));

const chips = (values) => el("div", { class: "chips" }, values.map((value) => el("span", { class: "chip" }, value)));

function about(metric, view) {
  const { basePath } = view.settings;
  const model = metric.modelName || null;
  const rows = [
    list(metric.synonyms).length ? ["Synonyms", chips(list(metric.synonyms))] : null,
    metric.owner ? ["Owner", metric.owner] : null,
    list(metric.tags).length ? ["Tags", chips(list(metric.tags))] : null,
    metric.group ? ["Group", metric.group] : null,
    metric.category ? ["Category", categoryChip(metric.category, {
      onClick: () => view.go(`${basePath}/metrics?${new URLSearchParams({ set: "all", category: metric.category })}`),
    })] : null,
    model ? ["Model", pageLink(view, modelPath(view, model), model, { class: "mono-link" })] : null,
  ].filter(Boolean);
  if (!rows.length) return null;
  return card("About", el("dl", { class: "describe-rows" }, rows.map(([name, value]) => el("div", { class: "describe-row" }, el("dt", {}, name), el("dd", {}, value)))));
}

const item = (name, why) => el("li", { class: "describe-item" }, el("span", { class: "describe-item-name" }, name), why ? el("span", { class: "describe-why" }, why) : null);

function related(metric, view) {
  const found = list(metric.related).filter((each) => each && each.name);
  if (!found.length) return null;
  return card("Related metrics", el("ul", { class: "describe-list" }, found.map((each) => item(
    [pageLink(view, metricPath(view, each.name), each.label || each.name, { class: "catalog-link" }), el("code", {}, each.name)], each.why || null))));
}

function usedBy(metric, view) {
  const { basePath } = view.settings;
  const titles = new Map((view.dashboards || []).map((each) => [each.name, each]));
  const dashboards = list(metric.dashboards);
  const plans = list(metric.plans);
  const predictions = list(metric.predictedBy);
  if (!dashboards.length && !plans.length && !predictions.length) return null;
  const part = (title, items) => (items.length ? [el("div", { class: "describe-sub" }, title), el("ul", { class: "describe-list" }, items)] : []);
  return card("Used by",
    ...part("Dashboards", dashboards.map((name) => {
      const known = titles.get(name);
      return item([pageLink(view, `${basePath}/dashboards/${encodeURIComponent(name)}`, (known && known.title) || name, { class: "catalog-link" }),
        el("code", {}, (known && known.file) || name)]);
    })),
    ...part("Plans", plans.map((name) => item([el("code", {}, name)], "a target for this metric"))),
    ...part("Predictions", predictions.map((name) => item(
      [pageLink(view, metricPath(view, name), name, { class: "mono-link" })], "predicts this metric"))));
}

function example(metric) {
  const found = metric.example && typeof metric.example === "object" ? metric.example : null;
  if (!found) return null;
  const args = Object.fromEntries(["metrics", "group_by", "grain", "dates"].filter((key) => found[key] != null).map((key) => [key, found[key]]));
  const block = (title, text, done) => {
    const button = el("button", { type: "button", class: "plain" }, icon("copy", 14), "Copy");
    button.setAttribute("aria-label", `Copy: ${title}`);
    button.addEventListener("click", () => copyText(button.closest(".ml"), text, done));
    return [el("div", { class: "describe-sub" }, title), el("div", { class: "example" }, el("pre", { tabindex: "0" }, el("code", {}, text)), button)];
  };
  const parts = [
    ...(typeof found.command === "string" && found.command ? block("In a terminal", found.command, "Command copied.") : []),
    ...(Object.keys(args).length ? block("For Claude (MCP arguments)", JSON.stringify(args), "Arguments copied.") : []),
  ];
  return parts.length ? card("Example query", ...parts) : null;
}

// One section for registerMetricSection: the cards, two to a row.
export function describeSection(metric, view) {
  const cards = [about, related, usedBy, example].map((make) => {
    try {
      return make(metric, view);
    } catch (error) {
      console.error(error); // one card that fails leaves the others
      return null;
    }
  }).filter(Boolean);
  return cards.length ? styled(el("div", { class: "describe-grid" }, cards), view) : null;
}

export const certifiedBadge = (metric, view) => (metric.certified ? styled(certified(metric), view) : null);

export const featuredBadge = (metric, view) => (typeof metric.featured === "boolean" ? styled(star(metric, { size: 20 }), view) : null);
