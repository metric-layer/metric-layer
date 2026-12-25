// Data > Lineage, in ml dev's own frame (the address is still /relationships): a place to walk
// the project from the raw data to the dashboards, one thing at a time. It never draws everything.
//
//   nothing picked   the project by stage (raw data, steps, tables, metrics, dashboards), each
//                    with its count and a few good places to start
//   one thing        /relationships?focus=metric.orders_amount
//                    - "From raw data to dashboards": everything upstream and downstream of it,
//                      by stage, a few names each and the rest behind a count
//                    - the picture of one step each way, and a table's joins (picture.js)
//                    - a quiet panel: what it is, its columns or formula, the way to its page
//                    Clicking anything puts it in focus: the address changes, Back returns.
//   the search box   finds any table, metric, dashboard, seed or source by name (`/` focuses it,
//                    the arrows move, Enter picks)
//
// Changing the links (Link two tables, Add a table, Expose dimensions, Remove, Suggestions) is
// one quiet button away: /relationships?edit=1 draws the page that does it
// (../relationships/page.js). A link from before, /relationships?table=fct_orders, opens that
// table in focus.

import { emptyState, errorCard, skeleton } from "../blocks/frame.js";
import { el, steadily } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { columnUses } from "../models/columns.js";
import { typeMark } from "../models/types.js";
import { formatGlyph, num } from "../metrics/tiles.js";
import { dataHead, dataTitle } from "../pages/data.js";
import { relationshipTabs } from "../relationships/page.js";
import { relationshipStyles } from "../relationships/words.js";
import { STAGES, byStage, explorePath, find, isTable, kindIcon, kindWord, label, loadGraph, pagePath, reach, sentenceOf, soft, stageOf, weight } from "./graph.js";
import { chip, listPopover, neighbourhood } from "./picture.js";

const PATH = "/relationships";
const NAMED = 3; // a stage of the path names this many things, then counts the rest
const COLUMNS = 8; // a table's columns in the panel; the rest are on its own page
const STARTS = 5; // a stage of the first view offers this many places to start
const calm = () => !window.matchMedia("(prefers-reduced-motion: reduce)").matches;

const details = new Map(); // apiBase + id -> Promise: a table's columns, a metric's formula

export async function renderLineage(main, view) {
  if (!main.querySelector(".lg-page")) main.replaceChildren(skeleton());
  let graph;
  try {
    [graph] = await Promise.all([loadGraph(view), relationshipStyles(main)]);
  } catch (error) {
    if (error.code === "aborted" || view.stale()) return;
    main.replaceChildren(...dataHead(view, PATH), errorCard(error, view));
    return;
  }
  if (view.stale()) return;
  const query = new URLSearchParams(view.route.query);
  const table = query.get("table");
  let focus = query.get("focus") || (table ? ["model", "seed", "snapshot"].map((kind) => `${kind}.${table}`).find((id) => graph.nodes.has(id)) || null : null);
  if (focus && !graph.nodes.has(focus)) focus = null;
  const href = (node) => explorePath(view, node.id);
  const body = el("div", { class: "lg-body" });
  const said = el("div", { class: "sr", role: "status", "aria-live": "polite" });

  // ---- moving the focus: the address changes (Back returns), the page stays where it is ----
  function go(id, from = null) {
    const start = from ? from.getBoundingClientRect() : null;
    focus = id;
    view.setUrl(explorePath(view, id));
    steadily(body, main, draw);
    const node = graph.nodes.get(id);
    said.textContent = node ? `${label(node)}, ${kindWord(node).toLowerCase()}, in focus` : "";
    // The thing pressed travels to the middle, so the eye keeps hold of it.
    const here = body.querySelector(".lg-picture .lg-here") || body.querySelector(".lg-panel");
    if (here && start && calm() && here.animate) {
      const end = here.getBoundingClientRect();
      here.animate([{ transform: `translate(${start.left - end.left}px, ${start.top - end.top}px)`, opacity: 0.6 }, { transform: "none", opacity: 1 }], { duration: 220, easing: "cubic-bezier(0.2, 0, 0, 1)" });
    }
    if (calm()) for (const part of body.querySelectorAll(".lg-side, .lg-path-body, .lg-panel")) part.animate?.([{ opacity: 0 }, { opacity: 1 }], { duration: 200, easing: "ease-out" });
    body.querySelector(".lg-picture .lg-here, .lg-panel h2")?.scrollIntoView?.({ block: "nearest" });
  }
  const pick = (id, from) => go(id, from);

  // ---- the search box ----
  const input = el("input", { type: "search", class: "field search-field", placeholder: `Find any of ${num(graph.nodes.size)} tables, metrics and dashboards`, "aria-label": "Find a table, metric or dashboard", autocomplete: "off", spellcheck: "false", role: "combobox", "aria-expanded": "false", "aria-controls": "lg-found", "aria-autocomplete": "list" });
  const found = el("ul", { class: "lg-found", id: "lg-found", role: "listbox", "aria-label": "Matches", hidden: "" });
  let matches = [];
  let active = -1;
  const mark = (to) => {
    active = matches.length ? (to + matches.length) % matches.length : -1;
    [...found.children].forEach((row, at) => {
      row.classList.toggle("active", at === active);
      row.setAttribute("aria-selected", String(at === active));
    });
    if (active >= 0) input.setAttribute("aria-activedescendant", found.children[active].id);
    else input.removeAttribute("aria-activedescendant");
    found.children[active]?.scrollIntoView({ block: "nearest" });
  };
  const close = () => {
    found.hidden = true;
    input.setAttribute("aria-expanded", "false");
  };
  const take = (id) => {
    input.value = "";
    close();
    go(id);
    input.blur();
  };
  input.addEventListener("input", () => {
    const text = input.value.trim();
    matches = find(graph, text);
    found.replaceChildren(...(matches.length ? matches.map((id, at) => {
      const node = graph.nodes.get(id);
      const row = el("li", { class: "lg-found-row", role: "option", id: `lg-found-${at}`, "aria-selected": "false" },
        el("span", { class: "lg-mark" }, kindIcon(node, 16)), el("span", { class: "lg-found-name" }, label(node)),
        label(node) !== node.name && node.kind === "metric" ? el("span", { class: "lg-found-code" }, node.name) : null,
        el("span", { class: "lg-found-kind" }, kindWord(node)));
      row.addEventListener("pointerdown", (event) => event.preventDefault()); // the box keeps the focus
      row.addEventListener("click", () => take(id));
      return row;
    }) : text ? [el("li", { class: "lg-found-none", role: "option", "aria-disabled": "true" }, `Nothing is called "${text}".`)] : []));
    found.hidden = !text;
    input.setAttribute("aria-expanded", String(Boolean(text)));
    mark(0);
  });
  input.addEventListener("keydown", (event) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (found.hidden) return;
      event.preventDefault();
      mark(active + (event.key === "ArrowDown" ? 1 : -1));
    } else if (event.key === "Enter" && !found.hidden && matches[active]) {
      event.preventDefault();
      take(matches[active]);
    } else if (event.key === "Escape" && !found.hidden) {
      event.stopPropagation();
      input.value = "";
      close();
    }
  });
  input.addEventListener("blur", close);
  input.addEventListener("focus", () => {
    if (input.value.trim()) input.dispatchEvent(new Event("input"));
  });
  // `/` focuses the box, unless something is being typed into.
  function onKey(event) {
    if (view.stale() || !main.contains(body) || event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey || event.key !== "/") return;
    const root = main.getRootNode();
    const outer = document.activeElement;
    if (outer && outer !== document.body && outer !== (root.host || null) && !main.contains(outer)) return;
    const at = root.activeElement || null;
    if (at && at.matches("input, textarea, select, [contenteditable]")) return;
    event.preventDefault();
    input.focus();
  }
  document.addEventListener("keydown", onKey, { signal: view.signal });

  // ---- nothing picked: the project by stage ----
  function overview() {
    const groups = new Map(STAGES.map((stage) => [stage.key, []]));
    for (const node of graph.nodes.values()) groups.get(stageOf(node)).push(node.id);
    const columns = [
      { title: "Raw data", says: "Sources and seeds: where the data comes in.", keys: ["raw"] },
      { title: "Steps", says: "Tables only other tables are built from.", keys: ["step"] },
      { title: "Tables", says: "Facts hold what you count; dimensions, what you group by.", keys: ["fact", "dimension", "other", "predict"] },
      { title: "Metrics", says: "The numbers people ask for.", keys: ["metric"] },
      { title: "Dashboards", says: "Where the numbers are shown.", keys: ["dashboard"] },
    ].map((column) => ({ ...column, ids: column.keys.flatMap((key) => groups.get(key)) })).filter((column) => column.ids.length);
    return el("div", { class: "lg-stages", role: "list", "aria-label": "The project, from raw data to dashboards" }, columns.map((column) => {
      const best = [...column.ids].sort((a, b) => weight(graph, b) - weight(graph, a) || label(graph.nodes.get(a)).localeCompare(label(graph.nodes.get(b))));
      const parts = column.keys.length > 1 ? column.keys.filter((key) => groups.get(key).length).map((key) => `${num(groups.get(key).length)} ${STAGES.find((stage) => stage.key === key).many.toLowerCase()}`).join(" \u00b7 ") : null;
      const all = el("button", { type: "button", class: "lg-more" }, `All ${num(column.ids.length)}`, icon("chevron", 12));
      all.setAttribute("aria-label", `All ${num(column.ids.length)}: ${column.title}`);
      listPopover(all, view, { title: column.title, href, onPick: pick,
        items: [...column.ids].sort((a, b) => label(graph.nodes.get(a)).localeCompare(label(graph.nodes.get(b)))).map((id) => ({ node: graph.nodes.get(id) })) });
      return el("section", { class: "card lg-stage", role: "listitem" },
        el("div", { class: "lg-stage-head" }, el("span", { class: "lg-stage-count" }, num(column.ids.length)), el("h2", {}, column.title)),
        el("p", { class: "lg-stage-says" }, parts || column.says),
        el("ul", { class: "lg-starts", "aria-label": `Places to start: ${column.title}` }, best.slice(0, STARTS).map((id) => el("li", {}, chip(graph.nodes.get(id), { href: href(graph.nodes.get(id)), onPick: pick })))),
        column.ids.length > STARTS ? el("span", { class: "control lg-more-wrap" }, all) : null);
    }));
  }

  // ---- one thing: its whole path, by stage ----
  function path(id) {
    const node = graph.nodes.get(id);
    const stage = (group, join = false) => {
      const few = group.ids.slice(0, NAMED);
      const rest = group.ids.length - few.length;
      const more = rest > 0 ? el("button", { type: "button", class: "lg-more" }, `${num(rest)} more`, icon("chevron", 12)) : null;
      if (more) {
        more.setAttribute("aria-label", `${num(rest)} more: ${group.stage.many}`);
        listPopover(more, view, { title: `${group.stage.many} (${group.ids.length})`, href, onPick: pick, items: group.ids.map((each) => ({ node: graph.nodes.get(each) })) });
      }
      return el("li", { class: `lg-path-stage${join ? " lg-path-join" : ""}`, ...(join ? { title: "Tables that join to it, or to something built from it" } : {}) },
        el("div", { class: "lg-path-title" }, join ? icon("key", 14) : kindIcon(graph.nodes.get(group.ids[0]), 14), group.ids.length === 1 ? group.stage.one : group.stage.many, el("span", { class: "lg-count" }, num(group.ids.length))),
        el("ul", { class: "lg-path-names" }, few.map((each) => {
          const link = el("a", { class: "lg-path-name", href: href(graph.nodes.get(each)), title: label(graph.nodes.get(each)) }, soft(label(graph.nodes.get(each))));
          link.addEventListener("click", (event) => {
            if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
            event.preventDefault();
            go(each, link);
          });
          return el("li", {}, link);
        })),
        more ? el("span", { class: "control lg-more-wrap" }, more) : null);
    };
    const up = byStage(graph, reach(graph, id, "up"));
    const down = byStage(graph, reach(graph, id, "down"));
    const count = (groups) => groups.reduce((sum, group) => sum + group.ids.length, 0);
    // A dimension feeds nothing, yet a change to it reaches every table that joins to it: the
    // tables that join to this thing, or to anything built from it, close the row, said apart.
    const within = new Set([id, ...reach(graph, id, "down")]);
    const joined = [...new Set([...within].flatMap((each) => (graph.joinedBy.get(each) || []).map((link) => link.from)))].filter((each) => !within.has(each));
    const joinStage = joined.length ? stage({ stage: { one: "Joins to it", many: "Join to it" }, ids: joined }, true) : null;
    // What a change to it reaches, said in words: what is built from it, and what those joins carry.
    const past = new Set(joined.flatMap((each) => reach(graph, each, "down")).filter((each) => !within.has(each)));
    const of = (kind) => [...past].filter((each) => graph.nodes.get(each).kind === kind).length;
    const reaches = joined.length ? ` \u00b7 ${plural(joined.length, "table")} ${joined.length === 1 ? "joins" : "join"} to ${count(down) ? "that" : "it"}${of("metric")
      ? `, with ${plural(of("metric"), "metric")}${of("dashboard") ? ` on ${plural(of("dashboard"), "dashboard")}` : ""}` : ""}` : "";
    const end = (text) => el("li", { class: "lg-path-stage lg-path-end" }, el("p", { class: "lg-path-none" }, text));
    // One row, in the order the data moves: what it comes from, the thing, what it goes into.
    return el("section", { class: "card lg-path", "aria-label": "From raw data to dashboards" },
      el("div", { class: "lg-path-head" }, el("h2", {}, "From raw data to dashboards"),
        el("p", { class: "lg-path-note" }, `${count(up) ? `Built from ${num(count(up))}` : "Built from nothing"} \u00b7 ${count(down) ? `${num(count(down))} built from it` : "nothing built from it"}${reaches}`)),
      el("ol", { class: "lg-path-body" },
        ...(up.length ? up.map((group) => stage(group)) : [end("The data starts here.")]),
        el("li", { class: "lg-path-stage lg-path-here" }, el("span", { class: "lg-mark" }, kindIcon(node, 16)), el("b", {}, soft(label(node)))),
        ...(down.length ? down.map((group) => stage(group)) : joinStage ? [] : [end(node.kind === "dashboard" ? "This is where people read it." : "Nothing is built from it yet.")]), joinStage));
  }

  // ---- one thing: a quiet panel ----
  function panel(id) {
    const node = graph.nodes.get(id);
    const page = pagePath(view, node);
    const more = el("div", { class: "lg-panel-more" });
    const facts = [
      isTable(node) && typeof node.rows === "number" ? `About ${plural(node.rows, "row")}` : null,
      isTable(node) && node.metrics ? `${plural(node.metrics, "metric")} counted from it` : null,
      node.featured ? "Featured" : null,
      node.predicted ? "Predicted" : null,
    ].filter(Boolean);
    const file = node.file ? String(node.file) : null;
    const open = page ? el("a", { class: "plain small lg-open", href: page }, `Open the ${node.kind === "metric" ? "metric" : node.kind === "dashboard" ? "dashboard" : "table"}'s page`, icon("right", 12)) : null;
    if (open) {
      open.addEventListener("click", (event) => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        view.go(page);
      });
    }
    // A table's columns, a metric's formula: asked for once, and only for the thing in focus.
    const ask = isTable(node) ? `/models/${encodeURIComponent(node.name)}` : node.kind === "metric" ? `/metrics/${encodeURIComponent(node.name)}` : null;
    if (ask) {
      const key = `${view.settings.apiBase} ${id}`;
      if (!details.has(key)) {
        const asked = view.client(null).get(ask);
        asked.catch(() => details.delete(key));
        details.set(key, asked);
      }
      details.get(key).then((detail) => {
        if (view.stale() || focus !== id) return;
        if (node.kind === "metric") {
          more.replaceChildren(...[detail.expression ? el("div", { class: "lg-panel-part" }, el("h3", {}, "How it's calculated"),
            el("p", { class: "lg-formula" }, formatGlyph(detail.format), el("span", {}, detail.expression))) : null].filter(Boolean));
          return;
        }
        const columns = Array.isArray(detail.columns) ? detail.columns : [];
        const out = detail.links && Array.isArray(detail.links.out) ? detail.links.out : [];
        const table = { entities: detail.entities, dimensions: detail.dimensions, metrics: detail.metricsDefined, target: (entity) => (out.find((link) => link.entity === entity) || {}).to || null };
        const set = Boolean(detail.semanticModel);
        more.replaceChildren(...[columns.length ? el("div", { class: "lg-panel-part" }, el("h3", {}, "Columns", el("span", { class: "lg-count" }, String(columns.length))),
          el("ul", { class: "lg-columns" }, columns.slice(0, columns.length > COLUMNS + 1 ? COLUMNS : columns.length).map((column) => {
            const uses = set ? columnUses(column, table) : null;
            return el("li", { class: uses && !uses.used ? "unused" : "" }, el("span", { class: "lg-column" }, el("b", {}, column.name), typeMark(column.type)),
              uses && uses.used ? el("span", { class: "uses" }, uses.nodes) : null);
          })), columns.length > COLUMNS + 1 ? el("p", { class: "lg-panel-what lg-columns-more" }, `${num(columns.length - COLUMNS)} more on the table's page`) : null) : null].filter(Boolean));
      }, () => {});
    }
    return el("aside", { class: "card lg-panel", "aria-label": `About ${label(node)}` },
      el("div", { class: "lg-panel-kind" }, el("span", { class: "lg-mark" }, kindIcon(node, 16)), kindWord(node)),
      el("h2", {}, soft(label(node))),
      node.kind === "metric" && node.name !== label(node) ? el("p", { class: "lg-panel-code" }, node.name) : null,
      el("p", { class: "lg-panel-says" }, node.description || sentenceOf(node)),
      node.description ? el("p", { class: "lg-panel-what" }, sentenceOf(node)) : null,
      facts.length ? el("p", { class: "lg-panel-facts" }, facts.join(" \u00b7 ")) : null,
      file ? el("p", { class: "lg-panel-file", title: file }, icon("file", 14), el("span", {}, file.split("/").pop())) : null,
      more, open);
  }

  function draw() {
    const node = focus ? graph.nodes.get(focus) : null;
    back.hidden = !node;
    if (!node) {
      dataTitle(view, PATH);
      body.replaceChildren(
        el("p", { class: "lg-lead" }, "Pick anything to see what it is built from and what is built from it."),
        graph.nodes.size ? overview() : emptyState("Nothing is built yet. Run ml build."));
      return;
    }
    dataTitle(view, PATH, label(node));
    const picture = neighbourhood(view, graph, focus, { href, onPick: pick });
    body.replaceChildren(path(focus), el("div", { class: "lg-focus" },
      el("div", { class: "lg-main" },
        el("section", { class: "card lg-around", "aria-label": `Around ${label(node)}` }, el("h2", {}, "One step each way"),
          picture || el("p", { class: "lg-path-none" }, "Nothing is built from it, and it is built from nothing the project knows."))),
      panel(focus)));
  }

  const back = el("a", { class: "plain small lg-back", href: explorePath(view) }, "The whole project");
  back.addEventListener("click", (event) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    focus = null;
    view.setUrl(explorePath(view));
    steadily(body, main, draw);
  });
  const edit = view.writes ? el("a", { class: "plain small lg-edit", href: `${view.settings.basePath}${PATH}?edit=1` }, "Edit links") : null;
  if (edit) {
    edit.addEventListener("click", (event) => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      view.go(`${view.settings.basePath}${PATH}?edit=1${focus && isTable(graph.nodes.get(focus)) ? `&table=${encodeURIComponent(graph.nodes.get(focus).name)}` : ""}`);
    });
  }
  main.replaceChildren(el("div", { class: "lg-page" },
    ...dataHead(view, PATH),
    relationshipTabs(view, PATH),
    el("div", { class: "lg-bar" },
      el("div", { class: "search-box lg-find" }, icon("search", 16), input, el("kbd", { class: "kbd lg-slash", "aria-hidden": "true" }, "/"), found),
      back, edit),
    body, said));
  draw();
}
