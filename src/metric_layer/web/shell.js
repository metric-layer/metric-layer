// The page's frame (contracts.md 2.5.7): the navigation, the banners, and the area each
// page draws into. There are two, and createShell picks one.
//
// ml dev's own page (chrome "full") has the sidebar Metric Layer Cloud has, down the left:
// the ml mark and the project's name; Dashboards, with the project's dashboards listed under
// it (past 8, the first six and "All 40 dashboards", which opens the whole list with a search);
// Metrics, Explore, Developers and Runs when the server serves them, then pages other modules add;
// at the foot Connect AI, Collapse sidebar, and This computer with when the data was built.
// This computer opens a menu: the theme, Refresh the numbers, and where the data lives.
// Collapsed, the sidebar is a 64 px rail of icons with tooltips; that choice and whether the
// dashboards are listed are kept in this browser, for each project. On a phone a bar at the
// top holds the menu button and the name, and the sidebar is a sheet from the left. The mark
// and the name open and close the sidebar too, in either form.
//
// A host's page (chrome "embedded") keeps the top bar: the host draws its own app bar and has
// its own header and main landmarks, so the badge and name are left out and plain divs stand
// in for header and main. Dashboards, Metrics, Explore and MCP when the server serves them
// (and Developers, when the host turned the feature `data` on),
// then pages other modules add; the chip from the data's source, when it was built or synced,
// Refresh, and the theme. Up to 6 dashboards are a row under the bar on a dashboard's page;
// past 6 the item is a menu. On a phone the bar keeps Refresh and a menu button, and the rest
// moves into a drawer.
//
// With `embed` (ml.js) a web page shows some of a dashboard's blocks: only the banners and
// the page are drawn.

import { mark } from "./brand.js";
import { el, keepFocus } from "./dom.js";
import { icon } from "./icons.js";
import { href } from "./router.js";
import { menuButton, openPopover } from "./controls/popover.js";
import { textTip } from "./controls/switches.js";
import { slide } from "./motion.js";
import { THEME_LABELS, THEMES, readStored, storageKey, writeStored } from "./theme.js";
import { attachTip } from "./tooltip.js";

const THEME_ICONS = { system: "monitor", light: "sun", dark: "moon" };
const MENU_PAST = 6; // more dashboards than this and the list becomes a menu (2.5.7)

// "18 Dec, 11:40" in the project's time zone, so everyone reads the same clock.
export function instantLabel(at, timezone) {
  const when = new Date(at); // an instant with its offset, not a calendar day
  if (Number.isNaN(when.getTime())) return "";
  const parts = (zone) => new Intl.DateTimeFormat("en-GB", { timeZone: zone, day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).formatToParts(when);
  let found;
  try { found = parts(timezone || undefined); } catch (_) { found = parts(undefined); }
  const get = (type) => (found.find((part) => part.type === type) || {}).value || "";
  return `${get("day")} ${get("month")}, ${get("hour")}:${get("minute")}`;
}

export function ago(at, now = Date.now()) {
  const minutes = Math.round((now - new Date(at).getTime()) / 60000);
  if (!Number.isFinite(minutes)) return "";
  if (minutes < 1) return "Just now";
  if (minutes < 60) return `${minutes} minute${minutes === 1 ? "" : "s"} ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 48) return `${hours} hour${hours === 1 ? "" : "s"} ago`;
  return `${Math.round(hours / 24)} days ago`;
}

// "Built today, 11:34", or "Built 18 Dec, 11:40" for another day, in the project's time zone.
export function builtLabel(at, timezone, verb = "Built", now = Date.now()) {
  const label = instantLabel(at, timezone);
  if (!label) return "";
  const [day, clock] = label.split(", ");
  return day === instantLabel(now, timezone).split(", ")[0] ? `${verb} today, ${clock}` : `${verb} ${label}`;
}

// Where the numbers come from, in words, from /project's target and source.
const WAREHOUSES = { duckdb: "DuckDB", snowflake: "Snowflake", bigquery: "BigQuery", postgres: "Postgres", redshift: "Redshift", databricks: "Databricks" };
export function dataWords(project, label) {
  const target = (project && project.target) || {};
  const type = String(target.type || "").toLowerCase();
  const synced = project && project.source && project.source.kind === "dbt_cloud";
  let words = null;
  if (type === "duckdb") words = "a DuckDB file on this computer";
  else if (type) words = `${WAREHOUSES[type] || target.type}${target.name ? `, the ${target.name} target` : ""}`;
  else if (label) words = label;
  if (!words) return synced ? "Synced from dbt Cloud." : null;
  return `Data: ${words}${synced ? ", synced from dbt Cloud" : ""}.`;
}

// The project's name for people: "My Store". An older server sends only its technical name.
const titleOf = (project) => project.title || project.name;

export function createShell(wrapper, options) {
  return options.chrome === "full" && !options.embed ? sidebarShell(wrapper, options) : barShell(wrapper, options);
}

function barShell(wrapper, { chrome, embed = false, basePath, go, refresh, theme, signal }) {
  const embedded = chrome === "embedded";
  const name = el("span", { class: "brand-name" });
  const nav = el("nav", { "aria-label": "Pages" });
  const facts = el("div", { class: "top-facts" });
  const refreshButton = el("button", { type: "button", class: "plain refresh", onclick: () => refresh() }, icon("refresh", 15), el("span", { class: "refresh-text" }, "Refresh"));
  refreshButton.setAttribute("aria-label", "Refresh: run every block again");
  const themeSlot = el("div", { class: "theme-slot" });
  const menu = el("button", { type: "button", class: "icon-button menu-button", "aria-label": "Menu", "aria-haspopup": "dialog", "aria-expanded": "false" }, icon("menu", 18));
  const brand = embedded ? null : el("div", { class: "brand" }, mark(), name);
  const banners = el("div", { class: "banners" });
  const tabRow = el("nav", { class: "page-tabs", "aria-label": "Sections" });
  tabRow.hidden = true;
  const dashboardRow = el("nav", { class: "page-tabs dashboard-tabs", "aria-label": "Dashboards" });
  dashboardRow.hidden = true;
  const main = el(embedded ? "div" : "main", { class: "page" }, el("p", { class: "muted" }, "Loading…"));
  const top = el(embedded ? "div" : "header", { class: "top" }, brand, nav, el("div", { class: "top-right" }, facts, refreshButton, themeSlot, menu));
  wrapper.replaceChildren(...(embed ? [banners, main] : [top, banners, dashboardRow, tabRow, main]));

  let drawn = null; // what draw() was last given, for the drawer
  let disposers = [];
  const shownBanners = new Map();

  // A plain click on a link moves within the page; anything else (a new tab) is the browser's.
  function link(to, text, on, extra = {}) {
    return el("a", {
      href: to,
      class: on ? "on" : "",
      ...(on ? { "aria-current": "page" } : {}),
      ...extra,
      onclick: (event) => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        closeDrawer();
        go(to);
      },
    }, text);
  }

  function themeMenu() {
    const control = menuButton({
      label: "Theme", glyph: THEME_ICONS[theme.get()], value: theme.get(), signal,
      options: THEMES.map((each) => ({ value: each, label: THEME_LABELS[each] })),
      onChange: (value) => {
        theme.set(value);
        themeSlot.replaceChildren(themeMenu());
        themeSlot.querySelector("button")?.focus();
      },
    });
    control.querySelector("button").setAttribute("aria-label", `Theme: ${THEME_LABELS[theme.get()]}`);
    return control;
  }
  themeSlot.append(themeMenu());

  // The source chip and the build line; in the top bar, and at the foot of the drawer.
  function factNodes(project, label) {
    const source = (project && project.source) || {};
    const at = source.at || (project && project.builtAt);
    const nodes = [];
    if (label) nodes.push(el("span", { class: "pill" }, icon("database", 12), label));
    if (at) {
      const built = el("span", { class: "built", tabindex: "0" }, `${source.verb || "Built"} ${instantLabel(at, project.timezone)}`);
      disposers.push(attachTip(built, () => textTip(ago(at))));
      nodes.push(built);
    }
    return nodes;
  }

  // section: the built-in page a registered page is a tab of ("/metrics"), which stays lit.
  function pageLinks({ route, features, pages, section, places }) {
    const links = [];
    if (features.metrics) links.push(link(href(basePath, { page: "metrics" }), "Metrics", route.page === "metrics" || route.page === "metric" || section === "/metrics"));
    if (features.explore) links.push(link(href(basePath, { page: "explore" }), "Explore", route.page === "explore" || section === "/explore"));
    if (places && places.data) links.push(link(places.data.href, "Developers", places.data.on)); // a host that turned `data` on
    for (const page of pages || []) links.push(link(`${basePath}${page.path}`, page.title, Boolean(page.on)));
    if (features.mcp) links.push(link(href(basePath, { page: "mcp" }), "MCP", route.page === "mcp" || section === "/mcp")); // last, as in the cloud's sidebar
    return links;
  }

  // ---- the drawer, on phones ----
  let drawer = null;
  function closeDrawer({ focus = false } = {}) {
    if (!drawer) return;
    drawer.remove();
    drawer = null;
    menu.setAttribute("aria-expanded", "false");
    if (focus) menu.focus();
  }
  function openDrawer() {
    if (!drawn) return;
    const { project, label, dashboards, current } = drawn;
    const close = el("button", { type: "button", class: "icon-button", "aria-label": "Close the menu", onclick: () => closeDrawer({ focus: true }) }, icon("x", 16));
    const themes = el("div", { class: "segmented", role: "group", "aria-label": "Theme" }, THEMES.map((each) => {
      const node = el("button", { type: "button", class: `seg${each === theme.get() ? " on" : ""}`, "aria-pressed": String(each === theme.get()) }, THEME_LABELS[each]);
      node.addEventListener("click", () => {
        theme.set(each);
        themeSlot.replaceChildren(themeMenu());
        for (const other of themes.children) {
          other.classList.toggle("on", other === node);
          other.setAttribute("aria-pressed", String(other === node));
        }
      });
      return node;
    }));
    const panel = el("div", { class: "drawer-panel" },
      el("div", { class: "drawer-head" }, embedded ? el("span", {}) : el("div", { class: "brand" }, mark(), el("span", { class: "brand-name" }, project ? titleOf(project) : "")), close),
      el("div", { class: "drawer-body" },
        dashboards.length ? el("div", { class: "drawer-heading" }, "Dashboards") : null,
        dashboards.map((d) => link(href(basePath, { page: "dashboard", name: d.name }),
          [el("span", { class: "drawer-title" }, d.title), el("span", { class: "drawer-file" }, d.file),
            d.error ? el("span", { class: "menu-error" }, icon("warning", 12), String(d.error.message || "").replace(/\n/g, " · ")) : null],
          d.name === current, { class: `drawer-dashboard${d.name === current ? " on" : ""}` })),
        el("div", { class: "drawer-links" }, pageLinks(drawn)),
        el("div", { class: "drawer-heading" }, "Theme"), themes),
      el("div", { class: "drawer-foot" }, factNodes(project, label)));
    drawer = el("div", { class: "drawer", role: "dialog", "aria-modal": "true", "aria-label": "Menu" }, panel,
      el("div", { class: "drawer-scrim", onclick: () => closeDrawer() }));
    drawer.addEventListener("keydown", (event) => {
      keepFocus(drawer, event); // it covers the page: Tab stays inside it
      if (event.key === "Escape") closeDrawer({ focus: true });
    });
    wrapper.append(drawer);
    menu.setAttribute("aria-expanded", "true");
    close.focus();
  }
  menu.addEventListener("click", () => (drawer ? closeDrawer({ focus: true }) : openDrawer()));
  signal?.addEventListener("abort", () => closeDrawer(), { once: true });

  return {
    main,
    // project: /project's answer, or null when it failed (the last name and chip stay);
    // dashboards: /dashboards' list; current: the dashboard shown; pages: [{path, title, on}] from
    // other modules (registerPage with nav: true); section: the nav item a tab belongs to;
    // places: {data: {href, on} or null}, Developers where the host turned the feature `data` on.
    // together(change): makes a change that would move the page when the next page is drawn.
    draw({ project, label, dashboards, route, current, features, pages = [], section = null, places = {} }, together = (change) => change()) {
      for (const dispose of disposers.splice(0)) dispose();
      drawn = { project, label, dashboards, route, current, features, pages, section, places };
      closeDrawer();
      if (project) name.textContent = titleOf(project);
      const onDashboards = route.page === "dashboard" || route.page === "home";
      const errorOf = (d) => (d.error ? String(d.error.message || "").replace(/\n/g, " · ") : null);
      const first = dashboards.length ? link(href(basePath, {}), "Dashboards", onDashboards) : null;
      const menu = dashboards.length > MENU_PAST ? menuButton({
        label: "Dashboards", text: "Dashboards", hideLabel: true, value: current, signal, className: `nav-menu${onDashboards ? " on" : ""}`,
        options: dashboards.map((d) => ({ value: d.name, label: d.title, note: d.file, always: true, error: errorOf(d) })),
        onChange: (value) => go(href(basePath, { page: "dashboard", name: value })),
      }) : null;
      // The button says "Dashboards" once, and which one is open.
      const shownNow = dashboards.find((d) => d.name === current);
      menu?.querySelector("button").setAttribute("aria-label", onDashboards && shownNow ? `Dashboards: ${shownNow.title}` : "Dashboards");
      nav.replaceChildren(...[menu || first, ...pageLinks(drawn)].filter(Boolean));
      // Up to 6 dashboards are a list: a row under the bar, on a dashboard's page.
      const listed = !menu && onDashboards && (dashboards.length > 1 || Boolean(dashboards[0] && dashboards[0].error));
      together(() => {
        dashboardRow.hidden = !listed;
        dashboardRow.replaceChildren(...(listed ? dashboards.map((d) => {
          const on = d.name === current;
          const error = errorOf(d);
          const item = link(href(basePath, { page: "dashboard", name: d.name }),
            [d.title, ...(error ? [icon("warning", 13), el("span", { class: "sr" }, ` (${error})`)] : [])], on, { class: `page-tab${on ? " on" : ""}${error ? " broken" : ""}` });
          if (error) disposers.push(attachTip(item, () => textTip(error)));
          return item;
        }) : []));
      });
      facts.replaceChildren(...factNodes(project, label));
    },
    // A page's tabs, under the banners: [{href, label, on}] (a page registered with
    // nav: {parent, label} is a tab of its parent); null takes the row away.
    tabs(list) {
      tabRow.hidden = !list;
      tabRow.replaceChildren(...(list || []).map((tab) => link(tab.href, tab.label, tab.on, { class: `page-tab${tab.on ? " on" : ""}` })));
    },
    // A line under the top bar: banner("needs-build", "pipeline/ changed. Run ml build to apply."); null takes it away.
    banner(key, text, kind = "info") {
      shownBanners.get(key)?.remove();
      shownBanners.delete(key);
      if (!text) return;
      const node = el("div", { class: `banner ${kind}`, role: kind === "warning" ? "alert" : "status" }, icon(kind === "warning" ? "warning" : "info", 15), el("span", {}, text));
      shownBanners.set(key, node);
      banners.append(node);
    },
    busy(on) {
      refreshButton.classList.toggle("busy", Boolean(on));
    },
  };
}

// ---- ml dev's own frame: the sidebar ----

const LIST_MOST = 8; // more dashboards than this, and the sidebar lists the first LIST_FIRST
const LIST_FIRST = 6;

function sidebarShell(wrapper, { basePath, apiBase = "", go, refresh, theme, signal }) {
  const keys = { rail: storageKey(apiBase, "sidebar"), fold: storageKey(apiBase, "dashboards") };
  const phone = window.matchMedia("(max-width: 767px)");
  // Read before anything is drawn, so the sidebar never opens wide and then jumps to the rail.
  let rail = readStored(keys.rail) === "collapsed";
  let folded = readStored(keys.fold) === "closed";
  let whole = false; // past LIST_MOST: the whole list is open, with its search
  let drawn = null; // what draw() was last given
  let pop = null; // the open menu: This computer's, or the rail's list of dashboards
  let refocus = null; // the item the keyboard goes back to once the sidebar is drawn again
  let disposers = [];
  const shownBanners = new Map();
  if (rail) wrapper.setAttribute("data-sidebar", "collapsed");
  const inRail = () => rail && !phone.matches;
  const errorOf = (d) => (d.error ? String(d.error.message || "").replace(/\n/g, " · ") : null);

  const names = [el("span", { class: "brand-name" }), el("span", { class: "brand-name" })];
  const main = el("main", { class: "page", tabindex: "-1" }, el("p", { class: "muted" }, "Loading…"));
  const banners = el("div", { class: "banners" });
  const tabRow = el("nav", { class: "page-tabs", "aria-label": "Sections" });
  tabRow.hidden = true;
  const skip = el("a", { class: "skip-link", href: "#", onclick: (event) => {
    event.preventDefault();
    main.focus();
  } }, "Skip to the page");
  const menu = el("button", { type: "button", class: "bar-button", "aria-label": "Open menu", "aria-expanded": "false" }, icon("menu", 20));
  const close = el("button", { type: "button", class: "bar-button side-close", "aria-label": "Close menu", onclick: () => closeSheet({ focus: true }) }, icon("x", 20));
  const [brand, barBrand] = names.map((name) => el("button", { type: "button", class: "brand", "aria-label": "Open or close the sidebar", "aria-expanded": "false" }, mark(), name));
  const list = el("ul", { class: "nav-list" });
  const footList = el("ul", { class: "nav-list foot-nav" });
  const collapse = el("button", { type: "button", class: "quiet-row collapse-row", "data-key": "collapse" });
  const hereLine = el("span", { class: "here-line" });
  const here = el("button", { type: "button", class: "here", "aria-haspopup": "dialog", "aria-expanded": "false", "data-key": "here" },
    el("span", { class: "here-dot" }, icon("laptop", 16)),
    el("span", { class: "here-text" }, el("span", { class: "here-name" }, "This computer"), hereLine),
    el("span", { class: "here-chevron" }, icon("chevron", 14)));
  const side = el("aside", { class: "side" }, el("div", { class: "side-in" },
    el("div", { class: "side-brand" }, brand, close),
    el("nav", { class: "side-nav", "aria-label": "Main" }, list),
    el("div", { class: "side-foot" }, footList, el("div", { class: "foot-quiet" }, collapse, el("div", { class: "here-holder" }, here)))));
  const scrim = el("div", { class: "side-scrim", onclick: () => closeSheet() });
  wrapper.replaceChildren(skip, el("div", { class: "frame" },
    el("header", { class: "phone-bar" }, menu, barBrand),
    side, scrim, el("div", { class: "content" }, banners, el("div", { class: "status-slot" }), tabRow, main)));

  // A plain click on a link moves within the page; anything else (a new tab) is the browser's.
  // intercept(event) may take the click for itself (the rail's Dashboards opens a list).
  function link(to, content, on, extra = {}, intercept = null) {
    return el("a", {
      href: to,
      class: on ? "on" : "",
      ...(on ? { "aria-current": "page" } : {}),
      ...extra,
      onclick: (event) => {
        if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        if (intercept && intercept(event)) return;
        closeSheet({ focus: true });
        go(to);
      },
    }, content);
  }

  // The rail has no words, so each icon says its name beside it, on hover and on focus.
  function railTip(target, text) {
    let shown = null;
    const hide = () => {
      shown?.remove();
      shown = null;
    };
    const show = () => {
      hide();
      if (!inRail() || (pop && pop.isOpen() && pop.anchor === target)) return;
      shown = textTip(text);
      shown.classList.add("float");
      shown.setAttribute("aria-hidden", "true"); // the item's own name says the same
      wrapper.append(shown);
      const at = target.getBoundingClientRect();
      shown.style.left = `${side.getBoundingClientRect().right + 6}px`; // clear of the rail
      shown.style.top = `${at.top + (at.height - shown.getBoundingClientRect().height) / 2}px`;
    };
    for (const [name, fn] of [["pointerenter", show], ["pointerleave", hide], ["focus", show], ["blur", hide], ["click", hide]]) target.addEventListener(name, fn);
    return hide;
  }

  // A menu beside one of the sidebar's buttons. It is fixed to the window, so the list's own
  // scrolling never clips it. Pressing the button again closes it.
  function flyout(anchor, label, fill, where) {
    const again = Boolean(pop && pop.isOpen() && pop.anchor === anchor);
    pop?.close({ focus: again });
    pop = null;
    if (again) return;
    const made = openPopover(anchor, { label, className: "menu side-pop", signal });
    made.anchor = anchor;
    const first = fill(made.node, made);
    made.node.addEventListener("keydown", (event) => {
      const items = [...made.node.querySelectorAll("button")];
      const at = items.indexOf(made.node.getRootNode().activeElement);
      const to = event.key === "ArrowDown" ? at + 1 : event.key === "ArrowUp" ? at - 1 : event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : null;
      if (to === null || !items.length) return;
      event.preventDefault();
      items[(to + items.length) % items.length].focus();
    });
    const at = anchor.getBoundingClientRect();
    const box = made.node.getBoundingClientRect();
    const left = where === "right" ? side.getBoundingClientRect().right + 6 : at.left;
    const top = where === "right" ? at.top : at.top - box.height - 6;
    made.node.style.left = `${Math.max(8, Math.min(left, window.innerWidth - box.width - 8))}px`;
    made.node.style.top = `${Math.max(8, Math.min(top, window.innerHeight - box.height - 8))}px`;
    (first || made.node).focus({ preventScroll: true });
    pop = made;
  }

  // This computer: the theme, Refresh, and when and where the numbers were made.
  function hereMenu() {
    flyout(here, "This computer", (node, made) => {
      const { project, label } = drawn || {};
      const rows = THEMES.map((each) => {
        const row = el("button", { type: "button", class: "menu-item side-row", "aria-pressed": String(each === theme.get()) },
          el("span", { class: "side-tick" }, icon("check", 14)), THEME_LABELS[each]);
        row.addEventListener("click", () => {
          theme.set(each);
          rows.forEach((other, index) => other.setAttribute("aria-pressed", String(THEMES[index] === each)));
        });
        return row;
      });
      const again = el("button", { type: "button", class: "menu-item side-row refresh" }, el("span", { class: "side-tick" }, icon("refresh", 14)), "Refresh the numbers");
      again.addEventListener("click", () => {
        made.close();
        refresh();
      });
      const source = (project && project.source) || {};
      const at = source.at || (project && project.builtAt);
      const where = dataWords(project, label);
      node.append(
        el("div", { class: "pop-heading", id: "ml-theme-heading" }, "Theme"),
        el("div", { class: "side-rows", role: "group", "aria-labelledby": "ml-theme-heading" }, rows),
        el("div", { class: "menu-separator" }),
        again,
        at || where ? el("div", { class: "menu-separator" }) : null,
        at || where ? el("div", { class: "side-facts" },
          at ? el("p", { class: "built" }, `${builtLabel(at, project.timezone, source.verb || "Built")} · ${ago(at).toLowerCase()}`) : null,
          where ? el("p", { class: "data-source", ...(label ? { title: label } : {}) }, where) : null) : null);
      return rows.find((row) => row.getAttribute("aria-pressed") === "true");
    }, "above");
  }
  here.addEventListener("click", hereMenu);
  railTip(here, "This computer");

  // The rail's Dashboards: every dashboard, a broken one with its error.
  function boardsMenu(anchor) {
    flyout(anchor, "Dashboards", (node, made) => {
      const items = drawn.dashboards.map((d) => {
        const on = d.name === drawn.current;
        const error = errorOf(d);
        const item = el("button", { type: "button", class: `menu-item${on ? " on" : ""}`, ...(on ? { "aria-current": "page" } : {}) },
          el("span", { class: "menu-text" }, d.title), on ? icon("check", 14) : null,
          error ? el("span", { class: "menu-error" }, icon("warning", 12), error) : null);
        item.addEventListener("click", () => {
          made.close({ focus: false });
          refocus = "dashboards";
          go(href(basePath, { page: "dashboard", name: d.name }));
        });
        return item;
      });
      node.append(el("div", { class: "menu-list" }, items));
      return items.find((item) => item.classList.contains("on")) || items[0];
    }, "right");
  }

  // ---- Collapse sidebar: a rail of icons; the choice is kept for this project ----
  function drawCollapse() {
    collapse.replaceChildren(icon(rail ? "panel-open" : "panel-close", 18), el("span", { class: "nav-label" }, "Collapse sidebar"));
    collapse.setAttribute("aria-pressed", String(rail));
    brand.setAttribute("aria-expanded", String(!inRail()));
  }
  function toggleRail() {
    pop?.close({ focus: false });
    rail = !rail;
    wrapper.toggleAttribute("data-sidebar", rail);
    if (rail) wrapper.setAttribute("data-sidebar", "collapsed");
    writeStored(keys.rail, rail ? "collapsed" : null);
    drawCollapse();
  }
  collapse.addEventListener("click", toggleRail);
  brand.addEventListener("click", () => (sheetOpen() ? closeSheet({ focus: true }) : toggleRail()));
  railTip(collapse, "Expand sidebar");
  railTip(brand, "Expand sidebar");
  drawCollapse();

  // ---- the dashboards under Dashboards ----
  const finder = el("input", { type: "search", class: "field nav-find", placeholder: "Find a dashboard", "aria-label": "Find a dashboard", autocomplete: "off", spellcheck: "false" });
  const boards = el("ul", { class: "nav-list nav-boards" });
  const more = el("button", { type: "button", class: "nav-item nav-more", "data-key": "more" });
  const sub = el("div", { class: "nav-sub", id: "ml-nav-dashboards" }, finder, boards, more);
  let boardDisposers = [];
  function drawBoards() {
    for (const dispose of boardDisposers.splice(0)) dispose();
    const { dashboards, current } = drawn;
    const many = dashboards.length > LIST_MOST;
    const text = finder.value.trim().toLowerCase();
    let listed = dashboards;
    if (many && !whole) {
      listed = dashboards.slice(0, LIST_FIRST);
      const now = dashboards.find((d) => d.name === current);
      if (now && !listed.includes(now)) listed.push(now); // the one on screen is always listed
    } else if (many && text) {
      listed = dashboards.filter((d) => `${d.title} ${d.name}`.toLowerCase().includes(text));
    }
    finder.hidden = !(many && whole);
    boards.classList.toggle("whole", many && whole);
    boards.replaceChildren(...listed.map((d) => {
      const on = d.name === current;
      const error = errorOf(d);
      const node = link(href(basePath, { page: "dashboard", name: d.name }),
        [el("span", { class: "nav-label" }, d.title), ...(error ? [icon("warning", 13), el("span", { class: "sr" }, ` (${error})`)] : [])],
        on, { class: `nav-item${on ? " on" : ""}${error ? " broken" : ""}`, "data-key": `d:${d.name}` });
      if (error) boardDisposers.push(attachTip(node, () => textTip(error)));
      return el("li", {}, node);
    }), ...(listed.length ? [] : [el("li", { class: "nav-none" }, "No dashboard matches.")]));
    more.hidden = !many;
    more.setAttribute("aria-expanded", String(whole));
    more.replaceChildren(el("span", { class: "nav-label" }, whole ? "Show fewer" : `All ${dashboards.length} dashboards`));
  }
  finder.addEventListener("input", drawBoards);
  more.addEventListener("click", () => {
    whole = !whole;
    finder.value = "";
    drawBoards();
    // On a phone the search would bring the keyboard up over the list it was opened to show.
    (whole && !phone.matches ? finder : more).focus({ preventScroll: true });
    if (whole) boards.querySelector(".on")?.scrollIntoView({ block: "nearest" });
  });

  function item({ to, label, glyph, on = false, key }) {
    const node = link(to, [icon(glyph, 18), el("span", { class: "nav-label" }, label)], on, { class: `nav-item${on ? " on" : ""}`, "data-key": key });
    disposers.push(railTip(node, label));
    return el("li", {}, node);
  }

  function drawNav() {
    for (const dispose of disposers.splice(0)) dispose();
    if (pop && pop.isOpen() && pop.anchor !== here) pop.close({ focus: false });
    const active = wrapper.isConnected ? wrapper.getRootNode().activeElement : null;
    const key = refocus || (active && side.contains(active) ? active.getAttribute("data-key") : null);
    refocus = null;
    const { dashboards, route, features, pages, section, places } = drawn;
    const onBoards = route.page === "dashboard" || route.page === "home";
    const listed = dashboards.length > 0 && !folded;
    // With its list in view the pill is on the dashboard's own row, and Dashboards is only blue.
    const top = link(href(basePath, {}), [icon("dashboards", 18), el("span", { class: "nav-label" }, "Dashboards")], onBoards && !listed,
      { class: `nav-item${onBoards ? (listed ? " open" : " on") : ""}`, "data-key": "dashboards" },
      () => {
        if (!inRail() || dashboards.length < 2) return false;
        boardsMenu(top);
        return true;
      });
    disposers.push(railTip(top, "Dashboards"));
    const fold = dashboards.length ? el("button", { type: "button", class: `nav-fold${folded ? " folded" : ""}`, "aria-label": "Dashboards list", "aria-expanded": String(!folded), "aria-controls": sub.id, "data-key": "fold" }, icon("chevron", 14)) : null;
    fold?.addEventListener("click", () => {
      folded = !folded;
      writeStored(keys.fold, folded ? "closed" : null);
      refocus = "fold";
      drawNav();
    });
    sub.hidden = !listed;
    drawBoards();
    list.replaceChildren(...[
      el("li", {}, el("div", { class: "nav-row" }, top, fold), sub),
      features.metrics ? item({ to: href(basePath, { page: "metrics" }), label: "Metrics", glyph: "metrics", key: "metrics", on: route.page === "metrics" || route.page === "metric" || section === "/metrics" }) : null,
      features.explore ? item({ to: href(basePath, { page: "explore" }), label: "Explore", glyph: "compass", key: "explore", on: route.page === "explore" || section === "/explore" }) : null,
      places.data ? item({ to: places.data.href, label: "Developers", glyph: "developers", key: "data", on: places.data.on }) : null,
      places.runs ? item({ to: places.runs.href, label: "Runs", glyph: "runs", key: "runs", on: places.runs.on }) : null,
      ...pages.map((page) => item({ to: `${basePath}${page.path}`, label: page.title, glyph: "page", key: `p:${page.path}`, on: Boolean(page.on) })),
    ].filter(Boolean));
    footList.hidden = !features.mcp;
    footList.replaceChildren(...(features.mcp ? [item({ to: href(basePath, { page: "mcp" }), label: "Connect AI", glyph: "plug", key: "mcp", on: route.page === "mcp" || section === "/mcp" })] : []));
    if (key) [...side.querySelectorAll("[data-key]")].find((node) => node.getAttribute("data-key") === key)?.focus({ preventScroll: true });
  }

  // ---- the phone's sheet: the same sidebar, from the left, over the page ----
  const sheetOpen = () => wrapper.hasAttribute("data-sheet");
  function closeSheet({ focus = false } = {}) {
    if (!sheetOpen()) return;
    pop?.close({ focus: false });
    wrapper.removeAttribute("data-sheet");
    for (const name of ["role", "aria-modal", "aria-label"]) side.removeAttribute(name);
    for (const opener of [menu, barBrand]) opener.setAttribute("aria-expanded", "false");
    if (focus) menu.focus();
  }
  function openSheet() {
    wrapper.setAttribute("data-sheet", "open");
    side.setAttribute("role", "dialog");
    side.setAttribute("aria-modal", "true");
    side.setAttribute("aria-label", "Menu");
    for (const opener of [menu, barBrand]) opener.setAttribute("aria-expanded", "true");
    close.focus();
  }
  for (const opener of [menu, barBrand]) opener.addEventListener("click", () => (sheetOpen() ? closeSheet({ focus: true }) : openSheet()));
  side.addEventListener("keydown", (event) => {
    if (!sheetOpen()) return;
    keepFocus(side, event); // it covers the page: Tab stays inside it
    if (event.key === "Escape") closeSheet({ focus: true });
  });
  const widened = () => {
    closeSheet();
    drawCollapse();
  };
  phone.addEventListener("change", widened);
  signal?.addEventListener("abort", () => {
    closeSheet();
    phone.removeEventListener("change", widened);
  }, { once: true });

  return {
    main,
    // project: /project's answer, or null when it failed (the last name and build line stay);
    // dashboards: /dashboards' list; current: the dashboard shown; pages: [{path, title, on}] from
    // other modules (registerPage with nav: true); section: the item a page belongs to;
    // places: {data, runs}, each {href, on} or null, the pages this frame gives a name of its own.
    draw({ project, label, dashboards, route, current, features, pages = [], section = null, places = {} }) {
      // Another page: an open menu or sheet closes. The same page drawn again (a saved file) leaves them, and so
      // does the first page: on a slow connection the menu can be open before it arrives.
      const moved = drawn && (drawn.route.page !== route.page || drawn.route.name !== route.name || drawn.section !== section);
      drawn = { project, label, dashboards, route, current, features, pages, section, places };
      if (moved) {
        pop?.close({ focus: false });
        closeSheet();
      }
      if (project) {
        const title = titleOf(project);
        for (const name of names) name.textContent = title;
        for (const each of [brand, barBrand]) each.setAttribute("aria-label", `${title}: open or close the sidebar`);
        const source = project.source || {};
        const at = source.at || project.builtAt;
        hereLine.textContent = at ? builtLabel(at, project.timezone, source.verb || "Built") : project.built === false ? "Not built yet" : "";
      }
      // To another section, the pill slides to its item. (The foot's list is apart: no pill crosses to it.)
      const part = (item) => item && item.closest(".side-nav, .side-foot");
      const left = moved ? side.querySelector(".nav-item.on") : null;
      const [was, from] = [part(left), left && left.getBoundingClientRect()];
      drawNav();
      const now = from && side.querySelector(".nav-item.on");
      if (now && part(now) === was) slide(now, from, "::before");
    },
    // A page's tabs, over the page: [{href, label, on}] (a page registered with
    // nav: {parent, label} is a tab of its parent); null takes the row away.
    tabs(tabList) {
      tabRow.hidden = !tabList;
      tabRow.replaceChildren(...(tabList || []).map((tab) => link(tab.href, tab.label, tab.on, { class: `page-tab${tab.on ? " on" : ""}` })));
    },
    // A line at the top of the page's column: banner("needs-build", "pipeline/ changed. Run ml build to apply."); null takes it away.
    banner(key, text, kind = "info") {
      shownBanners.get(key)?.remove();
      shownBanners.delete(key);
      if (!text) return;
      const node = el("div", { class: `banner ${kind}`, role: kind === "warning" ? "alert" : "status" }, icon(kind === "warning" ? "warning" : "info", 15), el("span", {}, text));
      shownBanners.set(key, node);
      banners.append(node);
    },
    // While the page asks the server: Refresh the numbers turns, when its menu is open.
    busy(on) {
      wrapper.toggleAttribute("data-busy", Boolean(on));
    },
  };
}
