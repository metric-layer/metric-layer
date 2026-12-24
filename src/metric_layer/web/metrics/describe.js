// What the catalog adds to a metric's page (contract Part 11, D25.1; Part 12, NEW-5.1 and
// NEW-14.1). index.js registers the two badges beside the title:
//
//   certifiedBadge    the Certified badge
//   featuredBadge     the bookmark of a featured metric; a metric that isn't featured has none
//
// exampleQuery is the "Ask for it" part of the page's For developers row (more.js): the
// `ml query` line and the AI tool's arguments, each with Copy.
//
// Everything comes from GET /metrics/{name}, which the page has already read.

import { el } from "../dom.js";
import { icon } from "../icons.js";
import { copyText } from "../logs.js";
import { bookmark } from "./featured.js";
import { certifiedBadge as certified } from "./search.js";
import { catalogStyles } from "./tiles.js";

// A part of the page that needs catalog.css: kept out of sight until the stylesheet is in.
function styled(node, view) {
  node.hidden = true;
  catalogStyles(view.main).then(() => {
    node.hidden = false;
  });
  return node;
}

// The example's parts, or [] when the metric has none.
export function exampleQuery(metric) {
  const found = metric.example && typeof metric.example === "object" ? metric.example : null;
  if (!found) return [];
  const args = Object.fromEntries(["metrics", "group_by", "grain", "dates"].filter((key) => found[key] != null).map((key) => [key, found[key]]));
  const block = (title, text, done) => {
    const button = el("button", { type: "button", class: "plain" }, icon("copy", 14), "Copy");
    button.setAttribute("aria-label", `Copy: ${title}`);
    button.addEventListener("click", () => copyText(button.closest(".ml"), text, done));
    return [el("div", { class: "describe-sub" }, title), el("div", { class: "example" }, el("pre", { tabindex: "0" }, el("code", {}, text)), button)];
  };
  const parts = [
    ...(typeof found.command === "string" && found.command ? block("In a terminal", found.command, "Command copied.") : []),
    ...(Object.keys(args).length ? block("For an AI tool (MCP arguments)", JSON.stringify(args), "Arguments copied.") : []),
  ];
  return parts;
}

export const certifiedBadge = (metric, view) => (metric.certified ? styled(certified(metric), view) : null);

export const featuredBadge = (metric, view) => (metric.featured === true ? styled(bookmark(metric, { size: 20, view }), view) : null);
