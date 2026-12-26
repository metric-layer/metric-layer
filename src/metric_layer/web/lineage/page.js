// Data > Lineage, in ml dev's own frame (the address is still /relationships): where to begin.
// Every table, metric and dashboard has a page of its own that says where it sits between the raw
// data and the dashboards; this page is the way in.
//
//   the search box       finds any table, metric, dashboard, seed or raw table by name (`/` focuses
//                        it, the arrows move, Enter opens the thing's page)
//   How the data flows   the line of stops in the order the data moves: raw data, steps, tables,
//                        models, metrics, dashboards. A stop only where the project has something,
//                        each with its count, one plain line, and a link to its list
//   shelves              Dashboards, Bookmarked metrics (Core metrics when none is bookmarked), Core
//                        tables, Raw data by where it comes in, and the project's Areas (each a
//                        folder: its card opens the Tables list on it). A shelf scrolls sideways;
//                        "See all" opens it in place
//
// One thing in focus, /relationships?focus=metric.orders_amount (and a link from before,
// ?table=fct_orders), opens that thing's own page. A raw table and a model have no page elsewhere:
// theirs is drawn here (thing.js).
//
// Changing the links (Link two tables, Add a table, Expose dimensions, Remove, Suggestions) is one
// quiet link away: /relationships?edit=1 draws the page that does it (../relationships/page.js).

import { emptyState, errorCard, skeleton } from "../blocks/frame.js";
import { el, steadily } from "../dom.js";
import { plural } from "../format.js";
import { num, pageLink } from "../metrics/tiles.js";
import { dataHead, dataTitle } from "../pages/data.js";
import { relationshipTabs } from "../relationships/page.js";
import { areaFolder, areaOf, areasOf, built, byBuilt, groupOf, hrefOf, inFolder, inProject, isData, kindWord, label, loadGraph, pagePath, soft, systemOf, tablesPath, what } from "./graph.js";
import { finder, flowline, lineageStyles, scard, shelf, short, thing, tile } from "./parts.js";
import { drawThing } from "./thing.js";

const PATH = "/relationships";

export async function renderLineage(main, view) {
  if (!main.querySelector(".lin")) main.replaceChildren(skeleton());
  let graph;
  try {
    [graph] = await Promise.all([loadGraph(view), lineageStyles(main)]);
  } catch (error) {
    if (error.code === "aborted" || view.stale()) return;
    main.replaceChildren(...dataHead(view, PATH), errorCard(error, view));
    return;
  }
  if (view.stale()) return;
  const { basePath } = view.settings;
  const query = new URLSearchParams(view.route.query);
  const table = query.get("table");
  const focus = query.get("focus") || (table ? ["model", "seed", "snapshot"].map((kind) => `${kind}.${table}`).find((id) => graph.nodes.has(id)) || null : null);
  const picked = focus ? graph.nodes.get(focus) : null;
  if (picked) {
    // A thing in focus is that thing's page: its own where it has one, else drawn here.
    const own = pagePath(view, picked);
    if (own) view.go(own, { replace: true });
    else drawThing(main, view, graph, picked, { path: PATH });
    return;
  }
  dataTitle(view, PATH);

  const all = [...graph.nodes.values()];
  const of = (...groups) => all.filter((node) => groups.includes(groupOf(node)));
  const count = (...groups) => of(...groups).length;
  const sources = of("source");
  const systems = new Set(sources.map(systemOf)).size;
  const metrics = of("metric");
  const featured = metrics.filter((metric) => metric.featured);
  const boards = of("dashboard");

  // ---- how the data flows ----
  // A stop is named for its stage; one thing alone is named as one ("1 Model", never "1 Models").
  const stop = (key, total, many, note, to, one = many) => {
    if (!total) return null;
    const name = total === 1 ? one : many;
    const content = [tile(key, 36, true), el("span", { class: "stop-count" }, short(total)), el("span", { class: "stop-label" }, name), el("span", { class: "stop-note" }, note)];
    return { key, node: to ? pageLink(view, to, content, { class: `stop k-${key}` }) : el("div", { class: `stop k-${key}` }, content) };
  };
  const joined = (parts) => parts.filter(Boolean).join(" · ");
  const python = all.filter((node) => node.kind === "python").length;
  const forecasts = all.filter((node) => node.kind === "forecast").length;
  const whole = flowline([
    stop("source", count("source", "seed"), "Raw data", joined([sources.length ? `${plural(sources.length, "raw table")}${systems > 1 ? ` from ${plural(systems, "source")}` : ""}` : null, count("seed") ? plural(count("seed"), "seed") : null]), tablesPath(view, { role: sources.length ? "source" : "seed" })),
    stop("step", count("step"), "Steps", "Cleaned up and joined on the way", tablesPath(view, { role: "step" }), "Step"),
    stop("fact", count("fact", "dimension", "other"), "Tables", joined([count("fact") ? plural(count("fact"), "fact") : null, count("dimension") ? plural(count("dimension"), "dimension") : null, count("other") ? `${num(count("other"))} other` : null]), tablesPath(view), "Table"),
    stop("predicted", count("predicted"), "Models", python && forecasts ? "Predictions made in Python, and forecasts" : forecasts ? "Forecasts of metrics" : "Predictions made in Python", tablesPath(view, { role: "predicted" }), "Model"),
    stop("metric", metrics.length, "Metrics", featured.length ? `${num(featured.length)} bookmarked` : `In ${plural(new Set(metrics.map((metric) => areaOf(graph, metric.id))).size, "category", "categories")}`, `${basePath}/metrics?set=all`, "Metric"),
    stop("dashboard", boards.length, "Dashboards", "Where the numbers are shown", null, "Dashboard"),
  ].filter(Boolean), { head: "How the data flows", label: "How the data flows" });

  // ---- the shelves ----
  const hubs = byBuilt(graph, all.filter((node) => isData(node) && node.kind !== "source" && built(graph, node.id))).slice(0, 12);
  const hub = (node) => pageLink(view, hrefOf(view, node), [
    el("div", { class: "scard-top" }, tile(node, 30, true), el("span", { class: "scard-kind" }, kindWord(node))),
    el("div", { class: "scard-name" }, soft(label(node))), el("div", { class: "scard-what" }, what(node)),
    el("div", { class: "scard-number" }, short(built(graph, node.id)), el("small", {}, "built straight from it")),
  ], { class: `scard k-${groupOf(node)}`, title: label(node) });

  // An area is a folder of the project or a category of its metrics. A folder's card opens the
  // Tables list on that folder and counts the tables that list will show; a category's card opens
  // the Metrics list on it. What is neither (tables kept in no folder of their own) has no card.
  const areas = areasOf(graph).filter((each) => each.size >= 3).map((each) => {
    const inside = all.filter((node) => areaOf(graph, node.id) === each.name);
    const folder = areaFolder(graph, each.name);
    const tables = folder ? all.filter((node) => inProject(node) && inFolder(node, folder)).length : 0;
    return { ...each, inside, folder, tables, counted: inside.filter((node) => node.kind === "metric").length };
  }).filter((each) => each.tables || each.counted);
  const area = (each) => {
    const to = each.tables ? tablesPath(view, { folder: each.folder }) : `${basePath}/metrics?${new URLSearchParams({ category: each.name })}`;
    const dots = el("div", { class: "area-dots", "aria-hidden": "true" }, byBuilt(graph, each.inside).slice(0, 60).map((node) => el("i", { class: `k-${groupOf(node)}` })));
    return pageLink(view, to, [el("div", { class: "scard-name" }, each.name),
      el("div", { class: "scard-what" }, joined([each.tables ? plural(each.tables, "table") : null, each.counted ? plural(each.counted, "metric") : null])), dots], { class: "scard", title: each.name });
  };

  // Raw tables by the place they come in from: a card for each place, its tables listed under the shelf.
  const raws = of("source", "seed");
  const by = new Map();
  for (const node of raws) {
    const key = node.kind === "source" ? systemOf(node) : "Seeds";
    by.set(key, [...(by.get(key) || []), node]);
  }
  const places = [...by].sort((a, b) => b[1].length - a[1].length || a[0].localeCompare(b[0])).map(([name, list]) => ({ name, list, seeds: list[0].kind === "seed" }));
  let open = null;
  const place = (each, under) => {
    const key = each.seeds ? "seed" : "source";
    const button = el("button", { type: "button", class: `scard k-${key}`, "aria-expanded": String(open === each.name) },
      el("div", { class: "scard-top" }, tile(key, 30), el("span", { class: "scard-kind" }, each.seeds ? "CSV files" : "Raw data")),
      el("div", { class: "scard-name" }, soft(each.name)),
      el("div", { class: "scard-what" }, `${each.list.slice(0, 3).map((node) => String(node.name).split(".").pop()).join(", ")}${each.list.length > 3 ? "…" : ""}`),
      el("div", { class: "scard-foot" }, el("span", {}, plural(each.list.length, "table"))));
    button.addEventListener("click", () => {
      open = open === each.name ? null : each.name;
      steadily(under.parentNode, main, () => {
        for (const other of button.parentNode.querySelectorAll("[aria-expanded]")) other.setAttribute("aria-expanded", String(other === button && open !== null));
        under.replaceChildren(...(open ? [el("div", { class: "shelf-under", role: "region", "aria-label": `${each.name}: ${plural(each.list.length, "table")}` },
          el("h3", {}, `${each.name} · ${plural(each.list.length, "table")}`),
          el("ul", { class: "thing-rows" }, byBuilt(graph, each.list).map((node) => el("li", { class: "thing-row" }, thing(view, node), el("span", { class: "thing-why" }, what(node)),
            el("span", { class: "thing-right" }, built(graph, node.id) ? `${num(built(graph, node.id))} built on it` : "")))))] : []));
      }, button);
    });
    return button;
  };

  const edit = view.writes ? pageLink(view, `${basePath}${PATH}?edit=1`, "Edit links", { class: "plain small lin-edit" }) : null;
  main.replaceChildren(el("div", { class: "lin lin-page" }, ...[
    ...dataHead(view, PATH),
    relationshipTabs(view, PATH),
    ...(graph.nodes.size ? [
      finder(view, graph),
      whole,
      shelf(main, "Dashboards", "Where the numbers are shown", boards, (each) => scard(view, graph, each)),
      shelf(main, featured.length ? "Bookmarked metrics" : "Core metrics", featured.length ? "The numbers this project puts first" : "Other metrics are made from these",
        featured.length ? featured : byBuilt(graph, metrics).slice(0, 16), (each) => scard(view, graph, each)),
      shelf(main, "Core tables", "Most of the project is built on these", hubs, hub, { big: true }),
      shelf(main, "Raw data", "Where it comes in", places, place, { named: (each) => `${each.name} ${each.list.map((node) => node.name).join(" ")}` }),
      areas.length > 1 ? shelf(main, "Areas", `${plural(areas.length, "part")} of the project`, areas, area, { named: (each) => each.name }) : null,
    ] : [emptyState("Nothing is built yet. Run ml build.")]),
    edit ? el("div", { class: "lin-tools" }, edit) : null,
  ].filter(Boolean)));
}
