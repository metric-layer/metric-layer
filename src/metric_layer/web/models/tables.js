// Developers > Tables, in ml dev's own frame (the address is still /models): every table of the project,
// laid out like the Metrics list. The lists' search bar, a row of the kinds of table with the project's
// folders at its end (../controls/choices.js), and one row for each table: its tile and name, what the project says of it ("No
// description yet" where it says nothing), then, the way the data flows, Upstream (the tables it
// is made from) and Downstream (the metrics defined on it and the tables built straight from it,
// with a small bar, so the tables that matter most are seen first), and its rows where the
// warehouse counted them. A table nothing is built from that other tables join says how many it
// groups, on the same bar.
//
//   /models                  All tables: facts, dimensions, models, other tables, steps and seeds,
//                            each kind under its heading, the most leaned-on first. A long kind
//                            shows its first eight and a link to all of them
//   /models?role=fact        one kind; `source` is the raw tables, `predicted` the models. Two
//                            stops of Overview's line are several kinds together, listed under
//                            the stop's own name and number: `tables` (facts, dimensions and other
//                            tables) and `raw` (raw tables and seeds)
//   /models?folder=pipeline/models/marts
//                            one folder of the project and what is under it. The Folder menu has
//                            the project's own folders as a tree, with their real names and how
//                            many tables each holds: two levels to begin with (and further down
//                            where one folder holds most of the project), the rest on request.
//                            In narrow space they are entries of the "Showing" menu, indented
//   /models?folder=…&role=fact
//                            a kind and a folder together: the facts in that folder. The row
//                            then counts each kind in the folder, and the menu each folder's tables
//                            of the kind; a press on what is picked unpicks it
//   /models?search=orders    by name or description, in what is picked
//
// It is drawn from the lineage graph (GET /lineage), which holds every table with what is built
// from it, so a pick asks the server nothing and never moves the page (steadily). A list shown
// whole folds back with "Show fewer". The kinds shown whole and the folders opened are kept with
// the history entry, so Back returns to them. Links from before still open: /models?type=fact that
// kind, /models?area=Marketing that area's folder. A host's frame keeps the Models list (list.js).

import { emptyState, errorCard, skeleton } from "../blocks/frame.js";
import { arrows, choiceRow, listFromTop } from "../controls/choices.js";
import { findBar, findWords } from "../controls/findbar.js";
import { openPopover } from "../controls/popover.js";
import { el, steadily } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { GROUPS, KIND_SETS, areaFolder, folderTree, groupOf, hrefOf, inFolder, isData, joiners, label, leans, loadGraph, madeOf, soft } from "../lineage/graph.js";
import { allButton, has, kept, lineageStyles, predictedMark, said as describe, short, tile } from "../lineage/parts.js";
import { num, pageLink } from "../metrics/tiles.js";
import { dataHead, dataTitle } from "../pages/data.js";

const PATH = "/models";
const ORDER = ["fact", "dimension", "predicted", "other", "step", "seed", "source"];
const FEW = 8; // a long kind of All tables shows this many, then a link to all of them
const MANY = 100; // a kind on its own shows this many, then the rest on request
export const KINDS_SAID = "Facts hold what you count. Dimensions hold what you group by. Steps are tables only other tables are built from. Seeds are CSV files kept in the project.";
// What is picked: one kind, or the kinds a stop of Overview's line stands for.
const kindsOf = (role) => (KIND_SETS[role] ? KIND_SETS[role].kinds : role ? [role] : null);
const nameOf = (role) => (KIND_SETS[role] ? KIND_SETS[role].label : GROUPS[role].many);

export async function renderTables(main, view) {
  dataTitle(view, PATH);
  view.loading(() => [...dataHead(view, PATH), skeleton()]);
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
  if (query.get("role") && !ORDER.includes(query.get("role")) && !KIND_SETS[query.get("role")]) query.delete("role");

  const all = [...graph.nodes.values()].filter(isData);
  const inProject = all.filter((node) => node.kind !== "source");
  // What leans on a table: the metrics defined on it and the tables built straight from it; for a
  // table nothing is built from, the tables that join it (their numbers are grouped by it). One
  // scale for both, and the order of a kind.
  const leansOn = (node) => leans(graph, node).sum || joiners(graph, node.id).length;
  const byLeans = (nodes) => [...nodes].sort((a, b) => leansOn(b) - leansOn(a) || label(a).localeCompare(label(b)));
  const most = Math.max(...all.map(leansOn), 1);
  const anyRows = all.some((node) => typeof node.rows === "number");
  const inKind = new Map(ORDER.map((key) => [key, all.filter((node) => groupOf(node) === key)]));
  // The project's folders: what its tables are kept in, and the files that name its raw tables.
  const tree = folderTree(graph);
  if (query.get("area")) { // a link from before the folders
    if (!query.get("folder") && areaFolder(graph, query.get("area"))) query.set("folder", areaFolder(graph, query.get("area")));
    query.delete("area");
  }
  // A folder the project doesn't have (a name mistyped, a folder since moved): said above the list.
  const lost = query.get("folder") && !tree.byPath.has(query.get("folder")) ? query.get("folder") : null;
  if (lost) query.delete("folder");
  // What the reader opened is kept with the history entry: the kinds shown whole, the folders turned.
  const memo = kept(view, "tables");
  const was = memo.get() || {};
  const turned = new Map(Object.entries(was.turned && typeof was.turned === "object" ? was.turned : {})); // a folder's path -> open or not, where the reader said so
  const opened = new Set(Array.isArray(was.opened) ? was.opened : []); // the kinds shown whole
  const remember = () => memo.set(opened.size || turned.size ? { opened: [...opened], turned: Object.fromEntries(turned) } : null);

  // What a pick lists, before any search: the kinds picked, in the folder picked. With no kind
  // picked, the tables of the project (raw data is a kind of its own); a search finds the raw
  // tables beside them, and a folder that holds only raw tables lists those.
  function listed(role, folder, searching) {
    const kinds = kindsOf(role);
    const base = kinds ? all.filter((node) => kinds.includes(groupOf(node))) : searching ? all : inProject;
    const within = folder ? base.filter((node) => inFolder(node, folder)) : base;
    return !kinds && folder && !within.length ? all.filter((node) => inFolder(node, folder)) : within;
  }

  // The lists' one search bar, under the title and tabs. It says the number "All tables" says; a
  // search still finds the raw tables beside them.
  const bar = findBar(view, { label: "Search tables", ...findWords(inProject.length || all.length, "tables", "table") });
  const { input } = bar;
  input.value = query.get("search") || "";
  const list = el("div", { class: "metrics-body" });
  const choices = choiceRow({ label: "Which tables to list", signal: view.signal });
  const box = el("div", { class: "catalog-box" }, choices.menu, choices.row, el("div", { class: "catalog-main" }, list));
  const said = el("div", { class: "sr", role: "status", "aria-live": "polite" });
  const buttons = new Map(); // a kind -> its "Show all" and "Show fewer", the same button all along
  let timer = null;

  const pathFor = () => {
    const text = query.toString();
    return `${basePath}${PATH}${text ? `?${text}` : ""}`;
  };
  // A pick: the address changes, and the list is drawn again under the row it was picked on.
  function change(patch, { replace = false } = {}) {
    for (const [param, value] of Object.entries(patch)) {
      if (value == null || value === "") query.delete(param);
      else query.set(param, value);
    }
    view.setUrl(pathFor(), { replace });
    steadily(box, main, draw);
    if (!replace) listFromTop(box);
  }
  const plainClick = (event) => event.button === 0 && !event.metaKey && !event.ctrlKey && !event.shiftKey && !event.altKey;

  const none = () => el("span", { class: "muted" }, el("span", { "aria-hidden": "true" }, "—"), el("span", { class: "sr" }, "Nothing"));
  function row(node) {
    const on = leans(graph, node);
    const groups = on.sum ? 0 : joiners(graph, node.id).length;
    const bar = el("i", {});
    bar.style.width = `${Math.max(Math.sqrt((on.sum || groups) / most) * 100, on.sum || groups ? 6 : 0)}%`;
    // The row reads the way the data flows: what the table is made from, then what is built on it.
    // (The two cells carry their column's name, which a phone prints beside them: lineage.css.)
    const from = madeOf(graph, node);
    const made = el("div", { class: "tlist-row", role: "row" },
      el("div", { class: "tlist-name", role: "cell" }, tile(node, 26), el("span", { class: "tlist-title" },
        pageLink(view, hrefOf(view, node), el("span", { class: "tlist-word" }, soft(label(node))), { class: "tlist-link", title: label(node) }), predictedMark(node))),
      el("div", { class: "tlist-desc", role: "cell" }, describe(node, 150)),
      el("div", { class: "tlist-up tlist-num", role: "cell", "data-label": "Upstream", title: from.title }, el("span", { class: "tlist-says" }, from.says || none())),
      el("div", { class: "tlist-leans tlist-num", role: "cell", "data-label": "Downstream", title: groups ? `Nothing is built from it. ${plural(groups, "table")} ${groups === 1 ? "joins" : "join"} it, so ${groups === 1 ? "its" : "their"} numbers can be grouped by it` : on.title || "Nothing is built on it" },
        el("span", { class: "tlist-track", "aria-hidden": "true" }, bar), el("span", { class: "tlist-says" }, (groups ? `groups ${plural(groups, "table")}` : on.says) || none())),
      anyRows ? el("div", { class: "tlist-num tlist-end tlist-count", role: "cell" }, typeof node.rows === "number" ? short(node.rows) : none()) : null);
    made.dataset.name = node.name;
    made.dataset.role = groupOf(node);
    // The whole row opens the table, as a row of the Metrics list opens its metric.
    made.addEventListener("click", (event) => {
      if (event.defaultPrevented || !plainClick(event)) return;
      if (event.target.closest("a, button") || String(window.getSelection() || "")) return;
      view.go(hrefOf(view, node));
    });
    return made;
  }

  let count = 0; // how many are listed, for the "Showing" menu
  function draw() {
    const role = query.get("role");
    const folder = query.get("folder");
    const want = (query.get("search") || "").trim().toLowerCase();
    const single = Boolean(role) && !KIND_SETS[role]; // one kind alone needs no heading over its rows
    let shown = listed(role, folder, Boolean(want));
    if (want) shown = shown.filter((node) => has(node.name, want) || has(node.description, want));
    count = shown.length;
    // Upstream before Downstream, as the data flows and as the line on a table's page has them.
    // Rows, where the warehouse counted them, is a narrow last column, and the first to go in
    // less room (lineage.css).
    const parts = [el("div", { class: "tlist-head", role: "row" },
      ["Table", "Description"].map((text) => el("span", { role: "columnheader" }, text)),
      el("span", { role: "columnheader", title: "The tables it is made from, one step back" }, "Upstream"),
      el("span", { role: "columnheader", title: "The metrics defined on it and the tables built straight from it" }, "Downstream"),
      anyRows ? el("span", { role: "columnheader", class: "tlist-end tlist-count", title: "The rows the warehouse counted" }, "Rows") : null)];
    for (const key of ORDER) {
      const these = byLeans(shown.filter((node) => groupOf(node) === key));
      if (!these.length) continue;
      const whole = Boolean(want) || single || these.length <= 12;
      const folds = whole && these.length > MANY;
      const limit = whole ? (folds && !opened.has(key) ? MANY : these.length) : FEW;
      const group = el("div", { class: "tlist-rows", role: "rowgroup", "aria-label": GROUPS[key].many });
      if (!single) group.append(el("div", { class: "tlist-group", "aria-hidden": "true" }, tile(key, 18), GROUPS[key].many, el("small", {}, num(these.length))));
      group.append(...these.slice(0, limit).map(row));
      if (folds) {
        // Shown whole and folded back by one button, which stays under the pointer when it folds.
        if (!buttons.has(key)) {
          const button = allButton(these.length, GROUPS[key].many, "tlist-all");
          button.node.addEventListener("click", () => {
            const all = !opened.has(key);
            if (all) opened.add(key);
            else opened.delete(key);
            remember();
            steadily(box, main, draw, all ? null : button.node);
            if (all) list.querySelectorAll(`[data-role="${key}"] a`)[MANY]?.focus({ preventScroll: true });
          });
          buttons.set(key, button);
        }
        buttons.get(key).set(opened.has(key), these.length);
        group.append(buttons.get(key).node);
      } else if (limit < these.length) {
        // All of one kind, in the folder that is picked: the kind is picked with it.
        const to = new URLSearchParams(query);
        to.set("role", key);
        const more = el("a", { class: "tlist-all", href: `${basePath}${PATH}?${to}` }, `All ${num(these.length)} ${GROUPS[key].many.toLowerCase()}`);
        more.addEventListener("click", (event) => {
          if (!plainClick(event)) return;
          event.preventDefault();
          change({ role: key });
        });
        group.append(more);
      }
      parts.push(group);
    }
    // What is listed, over the list, where the row alone doesn't say it: a stop's kinds, and the
    // folder from the top, each of its folders a way back up.
    const names = folder ? folder.split("/") : [];
    const up = (at) => {
      const to = names.slice(0, at + 1).join("/");
      const link = el("a", { href: `${basePath}${PATH}?${new URLSearchParams({ ...(role ? { role } : {}), folder: to })}`, ...(at === names.length - 1 ? { "aria-current": "true" } : {}) }, names[at]);
      link.addEventListener("click", (event) => {
        if (!plainClick(event)) return;
        event.preventDefault();
        if (to !== folder) change({ folder: to });
      });
      return link;
    };
    const crumbs = folder ? el("nav", { class: "crumbs tlist-crumbs", "aria-label": "The folder that is listed" }, icon("folder", 14),
      names.flatMap((name, at) => [at ? icon("right", 12) : null, up(at)]).filter(Boolean)) : null;
    const clear = el("button", { type: "button", class: "lin-more tlist-unpick" }, "Show all tables");
    clear.addEventListener("click", () => {
      input.value = "";
      change({ role: null, folder: null, search: null });
    });
    const now = folder || KIND_SETS[role] ? el("div", { class: "tlist-now" },
      el("h2", { class: "tlist-now-title" }, role ? nameOf(role) : "Tables", el("small", {}, num(shown.length))),
      KIND_SETS[role] ? el("span", { class: "tlist-now-says" }, KIND_SETS[role].says) : null,
      crumbs, clear) : null;
    if (parts.length === 1) {
      const empty = el("button", { type: "button", class: "plain" }, want ? "Clear search" : "Show all tables");
      empty.addEventListener("click", () => {
        input.value = "";
        change(want ? { search: null } : { role: null, folder: null });
      });
      const kind = role ? nameOf(role).toLowerCase() : "";
      list.replaceChildren(el("div", { class: "empty with-action" },
        el("span", {}, want ? `No table matches "${want}"${role || folder ? ` among ${kind || "the tables"}${folder ? ` in the folder ${folder}` : ""}` : ""}.` : `No ${kind || "tables"}${folder ? ` in the folder ${folder}` : " here"}.`), empty));
    } else {
      list.replaceChildren(...[now, el("section", { class: "card catalog-card tlist-card", "aria-label": "Tables" }, el("div", { class: `tlist${anyRows ? " has-rows" : ""}`, role: "table", "aria-label": "Tables" }, parts))].filter(Boolean));
    }
    said.textContent = want || role || folder ? `${plural(shown.length, "table")} listed` : "";
    drawChoices(role, folder);
  }

  // The row over the list: All tables, the kinds this project has, and at its end the folders. A
  // kind and a folder are picked together: each kind says how many it has in the folder that is
  // picked, each folder how many of the kinds that are picked. A press on what is picked unpicks it.
  function drawChoices(role, folder) {
    const kinds = kindsOf(role);
    const counts = (nodes) => nodes.filter((node) => (kinds ? kinds.includes(groupOf(node)) : node.kind !== "source")).length;
    const inPicked = folder ? all.filter((node) => inFolder(node, folder)) : all;
    const onWay = (each) => Boolean(folder && (folder === each.path || folder.startsWith(`${each.path}/`)));
    const there = (each) => counts(each.nodes) > 0 || onWay(each);
    // Open to begin with: the first level, any folder that holds most of what is listed (so the tree
    // shows down to where the project branches), and the way to the folder that is picked.
    const isOpen = (each) => (turned.has(each.path) ? turned.get(each.path)
      : each.depth < 2 || counts(each.nodes) >= counts(tree.root.nodes) * 0.6 || onWay(each));
    const seen = (from = tree.root) => from.list.filter(there).flatMap((each) => [each, ...(each.list.some(there) && isOpen(each) ? seen(each) : [])]);
    const folders = { list: seen, count: (each) => counts(each.nodes), more: (each) => each.list.filter(there), isOpen };
    const options = [
      { value: "all", label: "All tables", count: inProject.length, on: !role && !folder, go: () => { if (role || folder) change({ role: null, folder: null }); } },
      ...ORDER.filter((key) => inKind.get(key).length).map((key, at) => {
        const held = inPicked.filter((node) => groupOf(node) === key).length;
        const on = Boolean(kinds && kinds.includes(key));
        return { value: key, label: GROUPS[key].many, count: held, on, gives: true, none: !held && !on ? `No ${GROUPS[key].many.toLowerCase()} in this folder` : null,
          ...(at === 0 ? { heading: "Kinds" } : {}), lead: () => tile(key, 18), go: () => change({ role: role === key ? null : key }) };
      }),
      ...seen().map((each, at) => ({ value: `folder ${each.path}`, label: each.name, title: each.path, count: counts(each.nodes), on: folder === each.path, depth: each.depth - 1,
        ...(at === 0 ? { heading: "Folders" } : {}), go: () => change({ folder: folder === each.path ? null : each.path }) })),
    ];
    choices.draw(options, {
      showing: [role ? nameOf(role) : null, folder ? `${role ? "in " : ""}${folder.split("/").pop()}` : null].filter(Boolean).join(" ") || "All tables",
      count: role || folder ? count : inProject.length,
      end: tree.root.list.some(there) || folder ? folderMenu(folder, folders) : null,
    });
  }

  // Folder: a menu of the project's folders as a tree, with their real names and how many tables
  // each holds. The arrow before a folder opens it in place; its name picks it.
  function folderMenu(folder, { list, count: held, more, isOpen }) {
    const button = el("button", { type: "button", class: `folder-pick${folder ? " picked" : ""}`, "aria-haspopup": "dialog", "aria-expanded": "false" },
      icon("folder", 15), el("span", { class: "folder-name" }, folder ? folder.split("/").pop() : "Folder"), icon("chevron", 14));
    if (folder) {
      button.title = folder;
      button.setAttribute("aria-label", `Folder: ${folder}`);
    }
    let pop = null;
    button.addEventListener("click", () => {
      if (pop && pop.isOpen()) {
        pop.close();
        return;
      }
      pop = openPopover(button, { label: "Which folder to list", className: "menu folder-pop", signal: view.signal });
      const box_ = el("div", { class: "menu-list" });
      const pickTo = (path) => {
        pop.close();
        change({ folder: path });
      };
      const fill = () => box_.replaceChildren(...list().map((each) => {
        const inside = more(each);
        const open = inside.length > 0 && isOpen(each);
        const twist = inside.length ? el("button", { type: "button", class: "folder-twist", "aria-expanded": String(open), "aria-label": `${open ? "Close" : "Open"} the folder ${each.name}: ${plural(inside.length, "folder")} in it` }, icon(open ? "chevron" : "right", 12))
          : el("span", { class: "folder-twist", "aria-hidden": "true" });
        twist.dataset.value = `twist ${each.path}`;
        if (inside.length) twist.addEventListener("click", () => {
          turned.set(each.path, !open);
          remember();
          const at = box_.scrollTop;
          fill();
          box_.scrollTop = at;
          [...box_.querySelectorAll(".folder-twist")].find((node) => node.dataset.value === `twist ${each.path}`)?.focus({ preventScroll: true });
        });
        const on = folder === each.path;
        const name = el("button", { type: "button", class: `menu-item${on ? " on" : ""}`, "aria-pressed": String(on), title: each.path },
          el("span", { class: "folder-text" }, soft(each.name)), el("span", { class: "pick-count" }, num(held(each))));
        name.dataset.value = `folder ${each.path}`;
        name.addEventListener("click", () => pickTo(on ? null : each.path));
        const line = el("div", { class: "folder-row" }, twist, name);
        line.style.setProperty("--depth", String(each.depth - 1));
        return line;
      }));
      fill();
      arrows(box_, () => [...box_.querySelectorAll(".menu-item")]);
      pop.node.append(box_);
      const now = box_.querySelector(".menu-item.on");
      pop.place(now || box_.querySelector(".menu-item"));
      now?.scrollIntoView({ block: "nearest" });
    });
    return el("div", { class: "control" }, button);
  }

  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => change({ search: input.value.trim() || null }, { replace: true }), 180);
  });
  view.signal.addEventListener("abort", () => clearTimeout(timer), { once: true });

  const missing = lost ? el("div", { class: "lin-missing", role: "alert" }, icon("info", 16), el("span", {}, `The project has no folder named ${lost}. Every table is listed.`)) : null;
  main.replaceChildren(el("div", { class: "lin tlist-page" },
    ...dataHead(view, PATH),
    ...(all.length ? [
      missing,
      bar.node,
      box, el("p", { class: "tlist-said" }, KINDS_SAID), said,
    ].filter(Boolean) : [emptyState("No tables yet. Add a model in pipeline/models/ and run ml build.")])));
  if (all.length) draw();
}
