// The page's frame (contracts.md 2.5.7; boards 2 and 3): the top bar, the
// banners under it, and the area each page draws into.
//
// The top bar: the ml badge and the project's name; Dashboards, Metrics, Explore
// and MCP when the server serves them, then pages other modules add; the chip
// from the data's source (`local · duckdb`), when it was built or synced
// (`Built 18 Dec, 11:40`, with how long ago one hover away), Refresh, and the
// theme. On a phone the bar keeps Refresh and a menu button, and the rest moves
// into a drawer.
//
// Dashboards (2.5.7) is a list until there are more than 6: the top bar's item
// opens the first one, and on a dashboard's page the others are one row under
// the bar, drawn like a page's tabs, a broken one with a warning and its error.
// Past 6 the item is a menu instead: each dashboard with its file, a broken one
// with its error.
//
// With chrome "embedded" the host draws its own app bar and has its own header
// and main landmarks, so the badge and name are left out and plain divs stand
// in for header and main.

import { el, keepFocus } from "./dom.js";
import { icon } from "./icons.js";
import { href } from "./router.js";
import { menuButton } from "./controls/popover.js";
import { textTip } from "./controls/switches.js";
import { THEME_LABELS, THEMES } from "./theme.js";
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

export function createShell(wrapper, { chrome, basePath, go, refresh, theme, signal }) {
  const embedded = chrome === "embedded";
  const name = el("span", { class: "brand-name" });
  const nav = el("nav", { "aria-label": "Pages" });
  const facts = el("div", { class: "top-facts" });
  const refreshButton = el("button", { type: "button", class: "plain refresh", onclick: () => refresh() }, icon("refresh", 15), el("span", { class: "refresh-text" }, "Refresh"));
  refreshButton.setAttribute("aria-label", "Refresh: run every block again");
  const themeSlot = el("div", { class: "theme-slot" });
  const menu = el("button", { type: "button", class: "icon-button menu-button", "aria-label": "Menu", "aria-haspopup": "dialog", "aria-expanded": "false" }, icon("menu", 18));
  const brand = embedded ? null : el("div", { class: "brand" }, el("span", { class: "logo" }, "ml"), name);
  const banners = el("div", { class: "banners" });
  const tabRow = el("nav", { class: "page-tabs", "aria-label": "Sections" });
  tabRow.hidden = true;
  const dashboardRow = el("nav", { class: "page-tabs dashboard-tabs", "aria-label": "Dashboards" });
  dashboardRow.hidden = true;
  const main = el(embedded ? "div" : "main", { class: "page" }, el("p", { class: "muted" }, "Loading…"));
  const top = el(embedded ? "div" : "header", { class: "top" }, brand, nav, el("div", { class: "top-right" }, facts, refreshButton, themeSlot, menu));
  wrapper.replaceChildren(top, banners, dashboardRow, tabRow, main);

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
  function pageLinks({ route, features, pages, section }) {
    const links = [];
    if (features.metrics) links.push(link(href(basePath, { page: "metrics" }), "Metrics", route.page === "metrics" || route.page === "metric" || section === "/metrics"));
    if (features.explore) links.push(link(href(basePath, { page: "explore" }), "Explore", route.page === "explore" || section === "/explore"));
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
      el("div", { class: "drawer-head" }, embedded ? el("span", {}) : el("div", { class: "brand" }, el("span", { class: "logo" }, "ml"), el("span", { class: "brand-name" }, project ? project.name : "")), close),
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
    // other modules (registerPage with nav: true); section: the nav item a tab belongs to.
    draw({ project, label, dashboards, route, current, features, pages = [], section = null }) {
      for (const dispose of disposers.splice(0)) dispose();
      drawn = { project, label, dashboards, route, current, features, pages, section };
      closeDrawer();
      if (project) name.textContent = project.name;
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
      dashboardRow.hidden = !listed;
      dashboardRow.replaceChildren(...(listed ? dashboards.map((d) => {
        const on = d.name === current;
        const error = errorOf(d);
        const item = link(href(basePath, { page: "dashboard", name: d.name }),
          [d.title, ...(error ? [icon("warning", 13), el("span", { class: "sr" }, ` (${error})`)] : [])], on, { class: `page-tab${on ? " on" : ""}${error ? " broken" : ""}` });
        if (error) disposers.push(attachTip(item, () => textTip(error)));
        return item;
      }) : []));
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
