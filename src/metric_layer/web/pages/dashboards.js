// The Dashboards page: every dashboard of the project, in the folders their files are in.
//
//   /dashboards                              the dashboards at the top of dashboards/, a card each,
//                                            then a row for each folder, which opens its own page
//   /dashboards?folder=dashboards/marketing  that folder's page: its dashboards, then its folders.
//                                            The links over a dashboard's title lead here too (dashboardCrumbs)
//
// A card is a link to its dashboard. A dashboard whose file has a mistake says so on its card, and
// is still a link: its page says the rest. A page of many dashboards has the lists' search bar,
// which looks in the folders too and shows what it found as one list, each with the folder it is
// in. Nothing here asks the server: the list is view.dashboards. dashboards.css holds its styles.
//
// A folder is named as a person would write it (paid_media is "Paid Media"); the file line over the
// title has its path as it is.

import { findBar, findWords } from "../controls/findbar.js";
import { el, steadily } from "../dom.js";
import { fileLine } from "../fileline.js";
import { friendlyTitle, plural } from "../format.js";
import { icon } from "../icons.js";
import { catalogStyles, pageLink } from "../metrics/tiles.js";
import { href } from "../router.js";

const SEARCH_PAST = 12; // more dashboards than this and the page has a search bar
const FEW = 60; // the cards one list draws before "All 240 dashboards": nothing draws everything
const NO_DASHBOARDS = "No dashboards yet. Add a .yml file to dashboards/. The project's README.md shows how.";

// ---- the styles, once per page ----

const STYLED = new WeakMap(); // the shadow root -> its stylesheet, and a promise of it
function styles(root) {
  const home = root.getRootNode();
  if (!STYLED.get(home)?.sheet.parentNode) { // none yet, or one a page unmounted from here took away
    const sheet = el("link", { rel: "stylesheet", href: new URL("../dashboards.css", import.meta.url).href });
    STYLED.set(home, { sheet, ready: new Promise((resolve) => {
      sheet.addEventListener("load", resolve);
      sheet.addEventListener("error", resolve);
    }) });
    (home instanceof Document ? home.head : home).append(sheet);
  }
  return STYLED.get(home).ready;
}

// ---- the folders ----

// The folders of a file, without its name: "dashboards/marketing/reach.yml" -> ["dashboards", "marketing"].
// A dashboard a host saved has only a name, and is in no folder.
export const foldersOf = (dashboard) => String(dashboard.file || "").split("/").slice(0, -1).filter(Boolean);

// A folder's name, or the names of one in another: "marketing/paid_media" -> "Marketing / Paid Media".
const named = (path) => path.split("/").map(friendlyTitle).join(" / ");

// The folders all the files share, ["dashboards"]; [] where they share none.
function sharedBy(dashboards) {
  const [first = [], ...others] = dashboards.map(foldersOf);
  const differs = first.findIndex((part, i) => others.some((parts) => parts[i] !== part));
  return differs < 0 ? first : first.slice(0, differs);
}

// treeOf(dashboards, within) -> {root, top}
//   within the folders the tree starts from: those all the files share, unless it is said
//   root   the same as a path ("dashboards/"), or "" where they share none
//   top    {name, path, dashboards, folders, count}: what is directly in a folder, the folders in
//          it by name, and how many dashboards it holds in all
// A folder that holds nothing but one other folder is one row with it ("marketing/campaigns"),
// so no page holds only another folder.
export function treeOf(dashboards, within = sharedBy(dashboards)) {
  const folder = (name, path) => ({ name, path, dashboards: [], folders: [], count: 0 });
  const top = folder("", "");
  for (const dashboard of dashboards) {
    let at = top;
    at.count += 1;
    for (const part of foldersOf(dashboard).slice(within.length)) {
      let next = at.folders.find((each) => each.name === part);
      if (!next) {
        next = folder(part, at.path ? `${at.path}/${part}` : part);
        at.folders.push(next);
      }
      at = next;
      at.count += 1;
    }
    at.dashboards.push(dashboard);
  }
  const tidy = (each) => {
    let node = each;
    while (node !== top && !node.dashboards.length && node.folders.length === 1) {
      const [only] = node.folders;
      node = { ...only, name: `${node.name}/${only.name}` };
    }
    node.folders = node.folders.map(tidy).sort((a, b) => a.name.localeCompare(b.name, "en", { numeric: true }));
    return node;
  };
  return { root: within.map((part) => `${part}/`).join(""), top: tidy(top) };
}

// The address of one folder's dashboards; of all of them without a folder.
const folderPath = (view, folder = "") =>
  `${href(view.settings.basePath, { page: "dashboards" })}${folder ? `?folder=${encodeURIComponent(folder).replaceAll("%2F", "/")}` : ""}`;

// The links over a title that say where the page is: "Dashboards > Marketing", as "Metrics > Sales"
// is over a metric's. `folders` is where it is, a dashboard's or a folder's own parent; the folders
// every dashboard shares are "Dashboards" itself. The file line under them is only the file.
// Null under a host's top bar, whose menu lists them all, and in a report's picture.
export function dashboardCrumbs(view, folders) {
  if (view.settings.chrome === "embedded" || view.settings.embed || view.settings.print) return null;
  const shared = sharedBy(view.dashboards || []).length;
  return el("nav", { class: "crumbs", "aria-label": "Breadcrumb" }, pageLink(view, folderPath(view), "Dashboards"),
    folders.slice(shared).flatMap((name, at) => [icon("right", 12), pageLink(view, folderPath(view, folders.slice(0, shared + at + 1).join("/")), friendlyTitle(name))]));
}

// What a search reads of a dashboard: its title, its name and its file, and its folders by both their names.
const wordsOf = (dashboard) => `${dashboard.title || ""} ${dashboard.name || ""} ${dashboard.file || ""} ${named(foldersOf(dashboard).join("/"))} ${dashboard.description || ""}`.toLowerCase();

// ---- the page ----

export async function renderDashboardsPage(main, view) {
  await Promise.all([styles(view.root), catalogStyles(main)]);
  if (view.stale()) return;
  const every = Array.isArray(view.dashboards) ? view.dashboards : [];
  // One folder's dashboards, when the address names one below the folder they all share.
  const asked = (view.route.query.get("folder") || "").split("/").filter(Boolean);
  const within = asked.some((part, i) => sharedBy(every)[i] !== part) ? asked : null;
  const dashboards = within ? every.filter((each) => within.every((part, i) => foldersOf(each)[i] === part)) : every;
  const { root, top } = treeOf(dashboards, within || undefined);
  const title = within ? friendlyTitle(within[within.length - 1]) : "Dashboards";
  if (view.settings.chrome === "full") document.title = title;

  // One dashboard: a link to its page. `where` is its folder, said in a search's results.
  function card(dashboard, where = null) {
    const error = dashboard.error || null;
    const line = error && error.line ? `Line ${error.line}: ` : "";
    return el("li", {}, pageLink(view, href(view.settings.basePath, { page: "dashboard", name: dashboard.name }), [
      el("span", { class: "dash-tile" }, icon(error ? "warning" : "dashboard", 16)),
      el("span", { class: "dash-lines" },
        el("span", { class: "dash-title" }, dashboard.title || dashboard.name),
        where ? el("span", { class: "dash-where" }, where) : null,
        error ? el("span", { class: "dash-error" }, el("span", { class: "sr" }, "Error. "), `${line}${error.message || "This dashboard's file has a mistake."}`)
          : dashboard.description ? el("span", { class: "dash-description" }, dashboard.description) : null),
    ], { class: `dash-card${error ? " bad" : ""}` }));
  }

  // A list of cards. A long one shows its first, and a button for all of them; `key` keeps that for Back.
  function cards(list, key = null, where = null) {
    const slot = el("div", { class: "dash-list" });
    const draw = (all) => slot.replaceChildren(...[
      el("ul", { class: "dash-grid" }, (all ? list : list.slice(0, FEW)).map((each) => card(each, where && where(each)))),
      all ? null : el("button", { type: "button", class: "dash-all", onclick: () => {
        if (key) view.memory.set(key, true);
        draw(true);
        slot.querySelectorAll("a")[FEW]?.focus({ preventScroll: true });
      } }, `All ${plural(list.length, "dashboard")}`),
    ].filter(Boolean));
    draw(list.length <= FEW || Boolean(key && view.memory.get(key)));
    return slot;
  }

  // A folder: a row that opens its page.
  const row = (folder) => el("li", {}, pageLink(view, folderPath(view, root + folder.path), [
    icon("folder", 16), el("span", { class: "dash-folder-name" }, named(folder.name)),
    el("span", { class: "dash-count" }, el("span", { "aria-hidden": "true" }, folder.count.toLocaleString("en-US")), el("span", { class: "sr" }, plural(folder.count, "dashboard"))),
    icon("right", 14),
  ], { class: "dash-folder" }));

  // What is directly here: the dashboards, then the folders.
  const whole = () => [
    top.dashboards.length ? cards(top.dashboards, "all") : null,
    top.folders.length ? el("ul", { class: "dash-folders", "aria-label": "Folders" }, top.folders.map(row)) : null,
  ].filter(Boolean);

  // What a search found: one list, each card with the folder it is in.
  const folderOf = (dashboard) => named(foldersOf(dashboard).join("/").slice(root.length));
  function found(query) {
    const words = query.toLowerCase().split(/\s+/).filter(Boolean);
    const list = dashboards.filter((each) => words.every((word) => wordsOf(each).includes(word)));
    if (!list.length) return [el("p", { class: "empty dash-nothing", role: "status" }, `No dashboard matches “${query.trim()}”.`)];
    return [cards(list, null, folderOf)];
  }

  const tree = el("div", { class: "dash-tree" });
  let bar = null;
  if (dashboards.length > SEARCH_PAST) {
    bar = findBar(view, { label: "Search dashboards", ...findWords(dashboards.length, "dashboards", "dashboard") });
    bar.input.addEventListener("input", () => {
      const query = bar.input.value;
      steadily(tree, main, () => tree.replaceChildren(...(query.trim() ? found(query) : whole())));
    });
  }

  const line = fileLine(view, root || null, { says: "The folder the dashboards are in" });
  const head = el("div", { class: "head" }, el("div", { class: "head-text" }, line, el("h1", {}, title),
    dashboards.length ? el("p", { class: "description" }, plural(dashboards.length, "dashboard")) : null));
  const none = within ? "There are no dashboards in this folder." : NO_DASHBOARDS;
  tree.replaceChildren(...(dashboards.length ? whole() : [el("p", { class: "muted dash-none" }, none)]));
  main.replaceChildren(el("div", { class: "dash" }, within && dashboardCrumbs(view, within.slice(0, -1)), head, bar && bar.node, tree));
}
