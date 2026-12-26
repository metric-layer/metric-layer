// Data > Tables, in ml dev's own frame (the address is still /models): every table of the project,
// laid out like the Metrics list. A search box, a side list of the kinds of table and the project's
// areas, and one row for each table: its tile and name, what it is, how much is built straight from
// it (a small bar, so the tables that matter most are seen first), and its rows. A table nothing
// is built from that other tables join says how many it groups, on the same bar.
//
//   /models                  All tables: facts, dimensions, models, other tables, steps and seeds,
//                            each kind under its heading, the most built-on first. A long kind shows
//                            its first eight and a link to all of them
//   /models?role=fact        one kind; `source` is the raw data, `predicted` the models
//   /models?area=Marketing   one area of the project (a folder of models, lineage/graph.js)
//   /models?search=orders    by name or description, in what is picked
//
// It is drawn from the lineage graph (GET /lineage), which holds every table with what is built
// from it, so a pick asks the server nothing and never moves the page (steadily). A link from
// before, /models?type=fact, opens that kind. A host's frame keeps the Models list (list.js).

import { emptyState, errorCard, skeleton } from "../blocks/frame.js";
import { openPopover } from "../controls/popover.js";
import { el, steadily } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { GROUPS, areaOf, built, children, groupOf, hrefOf, isData, joiners, label, loadGraph, parents, soft, what } from "../lineage/graph.js";
import { has, lineageStyles, predictedMark, short, tile } from "../lineage/parts.js";
import { num, pageLink } from "../metrics/tiles.js";
import { dataHead, dataTitle } from "../pages/data.js";

const PATH = "/models";
const ORDER = ["fact", "dimension", "predicted", "other", "step", "seed", "source"];
const FEW = 8; // a long kind of All tables shows this many, then a link to all of them
const MANY = 100; // a kind on its own shows this many, then the rest on request
export const KINDS_SAID = "Facts hold what you count. Dimensions hold what you group by. Steps are tables only other tables are built from. Seeds are CSV files kept in the project.";

export async function renderTables(main, view) {
  dataTitle(view, PATH);
  if (!main.querySelector(".tlist")) main.replaceChildren(skeleton());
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
  if (query.get("type") && !query.get("role")) query.set("role", query.get("type")); // a link from before the kinds
  for (const param of ["type", "page"]) query.delete(param);
  if (query.get("role") && !ORDER.includes(query.get("role"))) query.delete("role");

  const all = [...graph.nodes.values()].filter(isData);
  const inProject = all.filter((node) => node.kind !== "source");
  // What leans on a table: what is built straight from it; for a table nothing is built from, the
  // tables that join it (their numbers are grouped by it). One scale for both, and the order of a kind.
  const leansOn = (node) => built(graph, node.id) || joiners(graph, node.id).length;
  const byLeans = (nodes) => [...nodes].sort((a, b) => leansOn(b) - leansOn(a) || label(a).localeCompare(label(b)));
  const most = Math.max(...all.map(leansOn), 1);
  const anyRows = all.some((node) => typeof node.rows === "number");
  const inKind = new Map(ORDER.map((key) => [key, all.filter((node) => groupOf(node) === key)]));
  const inArea = new Map();
  for (const node of all) inArea.set(areaOf(graph, node.id), (inArea.get(areaOf(graph, node.id)) || 0) + 1);
  const areas = inArea.size > 3 ? [...inArea].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0])) : [];
  if (query.get("area") && !inArea.has(query.get("area"))) query.delete("area");

  // The box says the number "All tables" says; a search still finds the raw tables beside them.
  const input = el("input", { type: "search", class: "field search-field", placeholder: `Search ${plural(inProject.length || all.length, "table")}`, "aria-label": "Search tables", autocomplete: "off", spellcheck: "false" });
  input.value = query.get("search") || "";
  const list = el("div", { class: "metrics-body" });
  const pick = el("div", { class: "showing-slot" });
  const rail = el("nav", { class: "rail", "aria-label": "Which tables to list" });
  const catalog = el("div", { class: "catalog with-rail" }, rail, el("div", { class: "catalog-main" }, list));
  const box = el("div", { class: "catalog-box" }, pick, catalog);
  const said = el("div", { class: "sr", role: "status", "aria-live": "polite" });
  const opened = new Set(); // the kinds shown whole
  let timer = null;

  const pathFor = () => {
    const text = query.toString();
    return `${basePath}${PATH}${text ? `?${text}` : ""}`;
  };
  // A pick: the address changes, the list is drawn again where it is.
  function change(patch, { replace = false } = {}) {
    for (const [param, value] of Object.entries(patch)) {
      if (value == null || value === "") query.delete(param);
      else query.set(param, value);
    }
    view.setUrl(pathFor(), { replace });
    steadily(box, main, draw);
  }

  const none = () => el("span", { class: "muted" }, el("span", { "aria-hidden": "true" }, "—"), el("span", { class: "sr" }, "Nothing"));
  function row(node) {
    const kids = children(graph, node.id).map((id) => graph.nodes.get(id));
    const metrics = kids.filter((each) => each.kind === "metric").length;
    const tables = kids.length - metrics;
    const groups = kids.length ? 0 : joiners(graph, node.id).length;
    const bar = el("i", {});
    bar.style.width = `${Math.max(Math.sqrt((kids.length || groups) / most) * 100, kids.length || groups ? 6 : 0)}%`;
    const leans = groups ? `groups ${plural(groups, "table")}` : [metrics ? plural(metrics, "metric") : null, tables ? plural(tables, "table") : null].filter(Boolean).join(" · ");
    const made = el("div", { class: "tlist-row", role: "row" },
      el("div", { class: "tlist-name", role: "cell" }, tile(node, 26), el("span", { class: "tlist-title" },
        pageLink(view, hrefOf(view, node), el("span", { class: "tlist-word" }, soft(label(node))), { class: "tlist-link", title: label(node) }), predictedMark(node))),
      el("div", { class: "tlist-desc", role: "cell" }, what(node, 150)),
      el("div", { class: "tlist-leans tlist-num", role: "cell", title: groups ? `Nothing is built from it. ${plural(groups, "table")} ${groups === 1 ? "joins" : "join"} it, so ${groups === 1 ? "its" : "their"} numbers can be grouped by it`
        : `${plural(kids.length, "thing")} built straight from it` },
        el("span", { class: "tlist-track", "aria-hidden": "true" }, bar), leans || none()),
      el("div", { class: "tlist-num tlist-end", role: "cell" }, anyRows ? (typeof node.rows === "number" ? short(node.rows) : none()) : parents(graph, node.id).length ? plural(parents(graph, node.id).length, "input") : none()));
    made.dataset.name = node.name;
    made.dataset.role = groupOf(node);
    // The whole row opens the table, as a row of the Metrics list opens its metric.
    made.addEventListener("click", (event) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (event.target.closest("a, button") || String(window.getSelection() || "")) return;
      view.go(hrefOf(view, node));
    });
    return made;
  }

  function draw() {
    const role = query.get("role");
    const area = query.get("area");
    const want = (query.get("search") || "").trim().toLowerCase();
    // What is picked: a kind, an area, or every table of the project (the raw data is a kind of its own).
    let shown = role ? inKind.get(role) : want || area ? all : inProject;
    if (area) shown = shown.filter((node) => areaOf(graph, node.id) === area);
    if (want) shown = shown.filter((node) => has(node.name, want) || has(node.description, want));
    const parts = [el("div", { class: "tlist-head", role: "row" },
      ["Table", "What it is", "Built on it"].map((text) => el("span", { role: "columnheader" }, text)), el("span", { role: "columnheader", class: "tlist-end" }, anyRows ? "Rows" : "Made from"))];
    for (const key of ORDER) {
      const these = byLeans(shown.filter((node) => groupOf(node) === key));
      if (!these.length) continue;
      const whole = Boolean(want) || Boolean(role) || these.length <= 12;
      const limit = whole ? (opened.has(key) ? these.length : Math.min(these.length, MANY)) : FEW;
      const group = el("div", { class: "tlist-rows", role: "rowgroup", "aria-label": GROUPS[key].many });
      if (!role || area) group.append(el("div", { class: "tlist-group", "aria-hidden": "true" }, tile(key, 18), GROUPS[key].many, el("small", {}, num(these.length))));
      group.append(...these.slice(0, limit).map(row));
      if (limit < these.length && whole) {
        const more = el("button", { type: "button", class: "tlist-all" }, `Show all ${num(these.length)}`);
        more.addEventListener("click", () => {
          opened.add(key);
          steadily(box, main, draw);
          list.querySelectorAll(`[data-role="${key}"] a`)[limit]?.focus({ preventScroll: true });
        });
        group.append(more);
      } else if (limit < these.length) {
        const to = new URLSearchParams(query);
        to.set("role", key);
        const more = el("a", { class: "tlist-all", href: `${basePath}${PATH}?${to}` }, `All ${num(these.length)} ${GROUPS[key].many.toLowerCase()}`);
        more.addEventListener("click", (event) => {
          if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
          event.preventDefault();
          change({ role: key });
        });
        group.append(more);
      }
      parts.push(group);
    }
    if (parts.length === 1) {
      const clear = el("button", { type: "button", class: "plain" }, want ? "Clear search" : "Show all tables");
      clear.addEventListener("click", () => {
        input.value = "";
        change(want ? { search: null } : { role: null, area: null });
      });
      const within = [role ? GROUPS[role].many.toLowerCase() : null, area ? `the area ${area}` : null].filter(Boolean).join(" in ");
      list.replaceChildren(el("div", { class: "empty with-action" },
        el("span", {}, want ? `No table matches "${want}"${within ? ` among ${within}` : ""}.` : `No ${within || "tables"} here.`), clear));
    } else {
      list.replaceChildren(el("section", { class: "card catalog-card tlist-card", "aria-label": "Tables" }, el("div", { class: "tlist", role: "table", "aria-label": "Tables" }, parts)));
    }
    said.textContent = want || role || area ? `${plural(shown.length, "table")} listed` : "";
    drawSide(role, area);
  }

  // The side list (and, in narrow space, the same choices as one menu): All tables, the kinds
  // this project has, then its areas.
  function drawSide(role, area) {
    const now = area ? `area ${area}` : role || "all";
    const options = [
      { value: "all", label: "All tables", count: inProject.length, go: () => change({ role: null, area: null }) },
      ...ORDER.filter((key) => inKind.get(key).length).map((key) => ({ value: key, label: GROUPS[key].many, count: inKind.get(key).length, lead: () => tile(key, 18), go: () => change({ role: key, area: null }) })),
      ...areas.map(([name, count], at) => ({ value: `area ${name}`, label: name, count, first: at === 0, go: () => change({ area: name, role: null }) })),
    ];
    const current = options.find((option) => option.value === now) || options[0];
    const item = (option) => {
      const on = option.value === now;
      const node = el("button", { type: "button", class: `rail-item${on ? " on" : ""}`, ...(on ? { "aria-current": "true" } : {}) },
        el("span", { class: "rail-lead" }, option.lead ? option.lead() : null, el("span", { class: "rail-text" }, option.label)),
        el("span", { class: "rail-count" }, num(option.count)));
      node.dataset.value = option.value;
      node.addEventListener("click", () => {
        if (!on) option.go();
      });
      return node;
    };
    const kept = rail.getRootNode().activeElement;
    const focus = kept && rail.contains(kept) ? kept.dataset.value : null;
    rail.replaceChildren(...options.flatMap((option) => [option.first ? el("div", { class: "rail-label" }, "Areas") : null, item(option)]).filter(Boolean));
    if (focus != null) [...rail.querySelectorAll(".rail-item")].find((each) => each.dataset.value === focus)?.focus({ preventScroll: true });

    // The same choices as one menu, for narrow space (catalog.css shows one or the other).
    const button = el("button", { type: "button", class: "trigger showing-pick", "aria-haspopup": "listbox", "aria-expanded": "false" },
      el("span", { class: "trigger-text" }, el("span", { class: "showing-word" }, "Showing"), " ", current.label),
      el("span", { class: "showing-end" }, el("span", { class: "rail-count" }, num(current.count)), icon("chevron", 14)));
    button.setAttribute("aria-label", `Showing: ${current.label}`);
    let pop = null;
    button.addEventListener("click", () => {
      if (pop && pop.isOpen()) {
        pop.close();
        return;
      }
      pop = openPopover(button, { label: "Which tables to list", className: "menu showing-pop", signal: view.signal });
      const items = options.map((option) => {
        const on = option.value === now;
        const node = el("button", { type: "button", role: "option", "aria-selected": String(on), class: `menu-item${on ? " on" : ""}` },
          el("span", { class: "rail-lead" }, option.lead ? option.lead() : null, option.label), el("span", { class: "pick-count" }, num(option.count)));
        node.addEventListener("click", () => {
          pop.close();
          if (!on) option.go();
        });
        return node;
      });
      const menu = el("div", { class: "menu-list", role: "listbox", "aria-label": "Which tables to list" },
        items.flatMap((node, at) => [options[at].first ? el("div", { class: "pop-heading", role: "presentation" }, "Areas") : null, node]).filter(Boolean));
      menu.addEventListener("keydown", (event) => {
        const at = items.indexOf(menu.getRootNode().activeElement);
        const to = event.key === "ArrowDown" ? at + 1 : event.key === "ArrowUp" ? at - 1 : event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : null;
        if (to === null) return;
        event.preventDefault();
        items[(to + items.length) % items.length].focus();
      });
      pop.node.append(menu);
      pop.place(items.find((node) => node.classList.contains("on")) || items[0]);
    });
    const had = pick.contains(pick.getRootNode().activeElement);
    pick.replaceChildren(el("div", { class: "control showing-control" }, button));
    if (had) button.focus({ preventScroll: true });
  }

  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => change({ search: input.value.trim() || null }, { replace: true }), 180);
  });
  view.signal.addEventListener("abort", () => clearTimeout(timer), { once: true });

  main.replaceChildren(el("div", { class: "lin tlist-page" },
    ...dataHead(view, PATH),
    ...(all.length ? [
      el("div", { class: "finder tlist-find" }, el("div", { class: "search-box finder-search" }, icon("search", 16), input)),
      box, el("p", { class: "tlist-said" }, KINDS_SAID), said,
    ] : [emptyState("No tables yet. Add a model in pipeline/models/ and run ml build.")])));
  if (all.length) draw();
}
