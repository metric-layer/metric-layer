// The dashboards page as one module. mount(root, options) draws it inside an open
// shadow root on `root`, so its styles and the host page's stay apart. ml dev
// mounts it from index.html; Metric Layer Cloud mounts the same module in its app,
// with its own apiBase, basePath and chrome (contracts.md 2.5.8). Everything is
// drawn with textContent, never innerHTML with data.
//
//   const handle = mount(element, {apiBase: "/api", basePath: "", chrome: "full"});
//   handle.navigate("/dashboards/growth?grain=week"); handle.refresh(); handle.unmount();
//
// What people pick on a dashboard lives in its link (url.js): the page writes
// the address itself, or hands it to the host's onNavigate, which then calls
// handle.navigate(fullPath) with it. navigate() with the address already on
// screen does nothing; refresh() runs every block again, skipping kept results
// like the Refresh button, and keeps the view.
//
// Other modules add pages, overlays, cells, controls and tabs through the
// register functions this module exports (registry.js says what each takes).
// plugins.js imports those modules, once, before the page first draws.
//
// A web page can show part of a dashboard, live, in its own layout: embed names the blocks
// and the controls, and the navigation, the tabs and the title stay out. With `fetch` the host
// answers the page's calls itself, so a page can carry its answers with it, with no server:
//
//   const handle = mount(element, {apiBase: "", chrome: "embedded", theme: "light", fetch: answers,
//     embed: {blocks: [0, 1, 4], controls: ["dates", "brand__name"]}, onNavigate: (path) => handle.navigate(path)});
//   handle.navigate("/dashboards/overview");
//
// For a report's picture or PDF, mount(root, {print: true}) draws without
// animation, tooltips or menus, with charts as SVG, and handle.ready() resolves
// to {blocks, errors} once every block has its data or its error card.

import "./plugins.js"; // every Part 11 module registers itself before the page draws (W-2)
import { ownMenus } from "./controls/select.js";
import { createApi } from "./api.js";
import { showDashboard } from "./dashboard.js";
import { el, scrollBack, scrollerOf } from "./dom.js";
import { listen } from "./events.js";
import { renderDashboardsPage } from "./pages/dashboards.js";
import { DATA_TABS, hostData } from "./pages/data.js";
import { renderMcpPage } from "./mcp.js";
import { renderMetricsPage } from "./metrics.js";
import { pageTurns } from "./motion.js";
import { allowed, events as registeredEvents, mounts as registeredMounts, pages as registeredPages } from "./registry.js";
import { href, parse } from "./router.js";
import { createShell } from "./shell.js";
import { createTheme } from "./theme.js";

export {
  registerBlock, registerCell, registerDashboardBody, registerExplorerControl, registerFilterControl, registerMetricAction,
  registerMetricBadge, registerMetricSection, registerMetricsList, registerOverlay, registerPage, registerSqlTab,
  registerUrlParam, registerMount, registerEvent,
} from "./registry.js";

const DEFAULTS = {
  apiBase: "/api", // the cloud: "/api/t/acme/production"
  basePath: "", // the cloud: "/acme/production"; the page's paths live under it
  // "full": ml's own sidebar; "embedded": the host draws the app bar, and the page a top bar under it;
  // "pages": the host has the sidebar, with these pages in it, so only the pages are drawn, as in ml's own frame
  chrome: "full",
  features: {}, // openFile, mcp, events, metrics, sql, logs, explore, data: what the host sets wins over /project's
  theme: "system", // "system" | "light" | "dark": follows the system until the person picks one, which is saved
  refresh: null, // the person's freshness window for results ("6h"), over the file's refresh: (Part 12, 12.4.8)
  valuesRefresh: null, // the person's window for filter values ("build", "1h")
  host: null, // what the host offers the page: {savePreference({theme}), propose, applyOverride, removeOverride}
  propose: null, // async ({kind, change}) => ({url, number}): opens a proposal; without it a page writes files only with features.openFile
  applyOverride: null, // async (metric, settings) => item, and removeOverride(metric): the cloud's Apply now (Part 12, 12.3.2)
  removeOverride: null,
  onSaved: null, // ({name, version}) => void: a dashboard was saved from the page (the host's Undo toast)
  can: null, // {view, explore, save_dashboard: false}: what this role may not do hides the pages and actions that need it
  embed: null, // {blocks: [0, 1], controls: true}: part of a dashboard inside a web page; controls: false, or names: "dates", "grain", "compare", a filter's dimension; dates: "presets" offers the file's ranges only
  fetch: null, // (url, init) => Promise<Response>: the host answers the page's calls, instead of the network
  print: false, // a report's picture: no animation, tooltips or menus; charts as SVG; ready() says when it is drawn
  headers: () => ({}), // a function or an object, sent with every request: {"X-CSRF-Token": "..."}
  credentials: "same-origin",
  onNavigate: null, // (fullPath, {replace}) => void: the host's router owns the URL
  onError: null, // ({status, code, message}) => void: for example 401 -> sign in
  actions: null, // (dashboard) => [{label, onClick}]: buttons in the dashboard's header
};
// The server says which of its parts it serves (/project's features); until it
// has said, none. The page's own parts are on unless the host turns them off.
const SERVED = { openFile: false, events: false, mcp: false, logs: false };
const PAGE = { metrics: true, sql: true };
// What only a host turns on. data: in its frame the pages of Developers draw as ml dev draws them
// (Overview, the Tables list, a table's page, the lineage parts of a metric's page), and its bar
// has Developers beside Metrics. ml dev's own frame draws them that way whatever this says.
const HOSTED = { data: false };
// The built-in pages a registered page can be a tab of, and their names.
const SECTIONS = { "/metrics": "Metrics", "/explore": "Explore", "/mcp": "MCP" };
// ml dev's own frame (chrome "full") names its places as Metric Layer Cloud's sidebar does:
// the overview, the tables and the exports are the tabs of Developers (pages/data.js draws them),
// and the Jobs page is Runs. Every address stays as it was.
const RUNS = "/jobs";
const FULL_TITLES = { [RUNS]: "Runs" };
// Before the first build, or after an older ml's (contracts.md 2.1): the server's own
// sentence when it sends one (a 409 not_built names the command, or the run that is
// building), else one made from the command that builds what is served.
const notBuiltText = (project, said) => {
  if (said) return said;
  const command = (project && project.buildCommand) || "ml build";
  return project && project.olderBuild ? `Built with an older ml. Run ${command} once.` : `Not built yet. Run ${command}.`;
};
const pathOf = (fullPath) => String(fullPath).split("?")[0];
const GONE = { blocks: 0, errors: 0, unmounted: true }; // what ready() says once the page is unmounted

// The page's own font: Inter 4.001, its Latin letters (fonts/LICENSE-inter). ml.css asks for the host's
// Inter first, so a host that has one, as Metric Layer Cloud does, never loads this file.
// @font-face inside a shadow root is ignored by some browsers, so it goes in the host's head.
const FONTS = [{ family: "ml-Inter", file: "fonts/inter.woff2", weight: "100 900" }];

const MOUNTS = new WeakMap(); // element -> its handle: one page per element

export { mountDates } from "./controls/mount-dates.js"; // the date control alone, for a host's own page

export function mount(root, options = {}) {
  MOUNTS.get(root)?.unmount();
  const settings = { ...DEFAULTS, ...options };
  settings.apiBase = (settings.apiBase || "").replace(/\/+$/, "");
  settings.basePath = (settings.basePath || "").replace(/\/+$/, "");
  addFonts();

  const shadow = root.shadowRoot || root.attachShadow({ mode: "open" });
  const wrapper = el("div", { class: "ml", "data-chrome": settings.chrome });
  if (settings.print) wrapper.setAttribute("data-print", "");
  if (settings.embed) { // "dates": the page's own date control says the range, so the cards needn't
    const { controls = true } = settings.embed;
    wrapper.setAttribute("data-embed", controls === true || (Array.isArray(controls) && controls.includes("dates")) ? "dates" : "");
  }
  const theme = createTheme(wrapper, settings);
  const mounted = new AbortController(); // ends with unmount(): the shell's menus and the drawer
  ownMenus(wrapper, mounted.signal); // every <select> of every page has our menu
  // What the host offers, for this page and the pages and sections other modules add (ctx.host).
  const host = { ...(settings.host || {}), refresh: settings.refresh, valuesRefresh: settings.valuesRefresh };
  for (const name of ["propose", "applyOverride", "removeOverride", "onSaved"]) {
    if (typeof settings[name] === "function") host[name] = settings[name];
    else if (typeof host[name] !== "function") host[name] = null;
  }
  const stylesheet = el("link", { rel: "stylesheet", href: new URL("./ml.css", import.meta.url).href });
  const styled = Promise.all([new Promise((resolve) => {
    stylesheet.addEventListener("load", resolve);
    stylesheet.addEventListener("error", resolve);
  }), fontsIn()]);
  shadow.replaceChildren(stylesheet); // the page goes in once its styles have loaded, never unstyled

  const unreachable = settings.chrome === "full"
    ? "Can't reach ml dev. Is it still running?"
    : "Can't reach the server. Check your connection and try again.";
  const client = createApi({ ...settings, unreachable });
  const sidebar = settings.chrome === "full" && !settings.embed; // ml dev's own frame, not a host's
  const shell = createShell(wrapper, {
    chrome: settings.chrome, embed: Boolean(settings.embed), basePath: settings.basePath, apiBase: settings.apiBase, go, theme, signal: mounted.signal,
    refresh: () => { if (shown !== null) show(shown, { keep: true, fresh: true }); },
  });

  // The page that comes in starts at its top. A host's page may hold more than ours: it goes up only
  // as far as it would have, had our part been empty for a moment.
  const turns = pageTurns(shell.main, () => {
    const scroller = scrollerOf(shell.main);
    if (sidebar) {
      scroller.scrollTop = 0;
      return;
    }
    shell.main.hidden = true;
    void scroller.scrollTop; // the browser measures the page without it
    shell.main.hidden = false;
  });

  let shown = null; // the full path on screen
  let showing = 0; // counts calls to show(), so an older one stops drawing
  let started = false;
  let controller = null; // aborts the shown page's requests
  let stop = () => {}; // ends the shown page's timers
  let label = null; // the source chip, kept when /project can't be read
  let builtAt = null; // the build on screen: a newer one reloads everything
  let code = null; // ml's own code on screen, which only make dev names: other code reloads the page
  let stopEvents = null; // ends ml dev's event stream
  let unmounted = false;
  let hooks = null; // what registerMount's and registerEvent's functions are given
  let intercept = null; // the shown page's own way to follow a change of address (full screen)
  let result = null; // {blocks, errors} once the shown page has drawn; null while it draws
  const waiting = []; // ready()'s callers

  // What a history entry remembers, so Back and Forward return to where the reader was: how far
  // down the page, and what the page says was open on it (view.memory). It is kept with the entry
  // (history.state), never in the address, and only where this page keeps the history itself: a
  // host's router has its own.
  const owns = !settings.onNavigate;
  const entryOf = () => {
    const state = owns ? history.state : null;
    return state && typeof state === "object" && state.ml && typeof state.ml === "object" ? state.ml : {};
  };
  let noted = null; // what the page on screen has said since it was last written down
  let noting = null;
  let open = {}; // what the page on screen has open, by the page's own names
  let settling = 0; // the show() that is putting the reader back: no scroll is noted meanwhile
  function write() {
    clearTimeout(noting);
    noting = null;
    if (!noted || !owns || unmounted) return;
    const patch = noted;
    noted = null;
    try { // a browser allows only so many of these a second: the next one says it
      history.replaceState({ ...(history.state && typeof history.state === "object" ? history.state : {}), ml: { ...entryOf(), ...patch } }, "");
    } catch (_) { /* nothing is lost but this entry's place */ }
  }
  // Written once the reader pauses: a scroll says where it is many times a second.
  function note(patch) {
    if (!owns) return;
    noted = { ...(noted || {}), ...patch };
    clearTimeout(noting);
    noting = setTimeout(write, 160);
  }
  const place = () => Math.round(scrollerOf(shell.main).scrollTop);
  const forget = () => { // what is not written yet belongs to a page that is gone
    clearTimeout(noting);
    noting = null;
    noted = null;
  };
  let last = null; // the place last noted, so a scroll inside a list or a sheet notes nothing
  const onScroll = () => {
    if (settling || shown === null || !started) return;
    const top = place();
    if (top === last) return;
    last = top;
    note({ top });
  };

  // The page on screen has drawn: after the fonts and two frames, so charts have painted.
  function drawn(call, found) {
    const frames = new Promise((done) => {
      const timer = setTimeout(done, 250); // a hidden tab has no frames
      requestAnimationFrame(() => requestAnimationFrame(() => {
        clearTimeout(timer);
        done();
      }));
    });
    Promise.all([frames, document.fonts ? document.fonts.ready.catch(() => {}) : null]).then(() => {
      if (unmounted || call !== showing) return;
      result = found;
      for (const done of waiting.splice(0)) done(found);
    });
  }

  // Which page an address is: its path, and what it names there (registerPage's `names`). The rest of
  // it is what is picked on that page.
  function pageOf(fullPath) {
    const path = pathOf(fullPath);
    const page = registeredPages().find((each) => path === `${settings.basePath}${each.path}`);
    const names = path === href(settings.basePath, { page: "dashboards" }) ? ["folder"] : page ? page.names : [];
    const query = new URLSearchParams(String(fullPath).split("?")[1] || "");
    return JSON.stringify([path, ...names.map((name) => query.get(name))]);
  }

  function go(fullPath, { replace = false } = {}) {
    const again = fullPath === shown; // the link to the page on screen adds no history
    if (settings.onNavigate) {
      settings.onNavigate(fullPath, { replace: replace || again });
      return;
    }
    if (owns && shown !== null && !settling) note({ top: place() });
    write(); // the page being left keeps its place
    history[replace || again ? "replaceState" : "pushState"](null, "", fullPath);
    show(fullPath);
  }

  // A pick on a dashboard: the address changes and nothing is fetched again.
  function setUrl(fullPath, { replace = false } = {}) {
    if (fullPath === shown) return;
    shown = fullPath;
    if (settings.onNavigate) {
      settings.onNavigate(fullPath, { replace });
      return;
    }
    // The page is the same one: what it has open goes with it to the new address.
    if (!settling) note({ top: place() });
    write();
    history[replace ? "replaceState" : "pushState"](history.state, "", fullPath);
  }

  // keep: the same page again (refresh(), a changed file, Back within a dashboard):
  // what is on screen stays, dimmed, until the new answer draws. fresh: skip kept results.
  // moved: Back, Forward or the host's navigate(); the page on screen may follow it by itself.
  async function show(fullPath, { keep = false, fresh = false, moved = false } = {}) {
    if (unmounted) return;
    if (moved && intercept && shown !== null && pathOf(shown) === pathOf(fullPath) && intercept(fullPath)) {
      shown = fullPath;
      return;
    }
    intercept = null;
    result = null;
    // Back, Forward and a reload return to the entry's place; a link begins at the top.
    if (!moved) write(); // the page on screen, drawn again: what it said it has open stays
    const back = owns && (moved || !started) ? entryOf() : null;
    open = { ...(entryOf().open || {}) };
    last = null;
    keep = keep || (started && shown !== null && pageOf(shown) === pageOf(fullPath));
    const first = !started; // nothing on screen yet
    started = true;
    stop();
    stop = () => {};
    controller?.abort();
    controller = new AbortController();
    const { signal } = controller;
    const api = client(signal);
    shown = fullPath;
    const call = ++showing;
    const stale = () => unmounted || call !== showing;
    settling = back ? call : 0;
    const holds = []; // parts the page is still reading that were open when the reader left (memory.hold)
    // Once the page has drawn: down to where the reader was, and scrolls are noted again. Where a
    // part that was open is still being read, once more when it is in: it may be above that place,
    // and the page may have moved meanwhile without the reader (room it was lent and gave back, a
    // browser that keeps a row in view while the page grows). Only the reader's own hand makes the
    // place theirs: a wheel, a finger, a key, a press. From then on the page is left where they put it.
    const settle = () => {
      if (settling !== call) return;
      const top = Number(back.top) || 0;
      const put = () => {
        if (moved || top > 0) scrollBack(shell.main, top);
      };
      const end = () => requestAnimationFrame(() => {
        if (settling === call) settling = 0;
      });
      put();
      if (!holds.length) {
        end();
        return;
      }
      const signs = ["wheel", "touchstart", "touchmove", "keydown", "mousedown", "pointerdown"];
      const keys = new Set(["ArrowUp", "ArrowDown", "PageUp", "PageDown", "Home", "End", " ", "Tab"]); // the keys that move a page
      let theirs = false;
      const taken = (event) => {
        if (event.type === "keydown" ? !keys.has(event.key) : event.button > 2) return; // not the key or the mouse button that went Back
        theirs = true;
        release();
        if (settling === call) settling = 0; // their scrolling is noted from here on
      };
      const release = () => {
        for (const sign of signs) window.removeEventListener(sign, taken, true);
      };
      for (const sign of signs) window.addEventListener(sign, taken, { capture: true, passive: true });
      Promise.race([Promise.allSettled(holds), new Promise((resolve) => setTimeout(resolve, 10000))]).then(() => {
        release();
        if (theirs || settling !== call || unmounted) return;
        put();
        end();
      });
    };
    await styled;
    if (stale()) return;
    const main = shell.main;
    const untitled = () => { if (settings.chrome === "full") document.title = "ml"; };
    if (keep) main.classList.add("refreshing");
    else if (first || settings.print) {
      main.replaceChildren(el("p", { class: "muted late" }, "Loading…"));
      untitled();
    } else turns.begin({ returns: moved }); // the page being left stays until this one draws
    shell.busy(true);
    const route = parse(fullPath, settings.basePath);
    if (route.page === "dashboard" && route.old) {
      go(href(settings.basePath, route), { replace: true });
      return;
    }

    const [project, listing] = await Promise.allSettled([api.get("/project"), api.get("/dashboards")]);
    if (stale()) return;
    const info = project.status === "fulfilled" ? project.value : null;
    if (info) label = (info.source && info.source.label) || (info.target && info.target.label) || label;
    if (info) builtAt = info.builtAt || null;
    const list = listing.status === "fulfilled" ? listing.value.dashboards : null;
    const dashboards = Array.isArray(list) ? list : [];
    const features = { ...PAGE, ...SERVED, ...HOSTED, ...((info && info.features) || {}), ...(settings.features || {}) };
    // "/" is the first dashboard at the top of dashboards/, before any in a folder of its own.
    const depth = (d) => Math.max(1, String(d.file || "").split("/").length - 1);
    const current = route.page === "dashboard" ? route.name
      : route.page === "home" && dashboards.length ? dashboards.reduce((a, b) => (depth(b) < depth(a) ? b : a)).name : null;
    // Pages other modules added: the ones this build and this role have.
    const can = { project: info, settings };
    const extra = registeredPages().filter((page) => (!page.feature || features[page.feature]) && allowed(can, page.action));
    const rest = route.page === "missing" || route.page === "explore" ? pathOf(fullPath).slice(settings.basePath.length).replace(/\/+$/, "") || "/" : null;
    const added = rest === null ? null : extra.filter((page) => rest === page.path || rest.startsWith(`${page.path}/`))
      .sort((a, b) => b.path.length - a.path.length)[0] || null;
    // The section the page belongs to: itself, or the page it is a tab of.
    const builtIn = route.page === "metrics" || route.page === "metric" ? "/metrics" : route.page === "explore" ? "/explore" : route.page === "mcp" ? "/mcp" : null;
    const parentOf = (page) => (page.nav && typeof page.nav === "object" ? extra.find((each) => each.path === page.nav.parent) || null : null);
    // Developers, in the sidebar and in the bar of a host that turned `data` on: the tab the shown
    // page is, or is a page under.
    const dataTabs = sidebar || hostData({ settings, features }) ? DATA_TABS.filter((tab) => extra.some((page) => page.path === tab.path)) : [];
    let dataTab = null;
    for (let page = added; page && dataTabs.length && !dataTab; page = parentOf(page)) dataTab = dataTabs.find((tab) => tab.path === page.path) || null;
    const section = dataTab ? "/data" : added ? (added.nav && typeof added.nav === "object" && added.nav.parent) || added.path : builtIn;
    const named = (page) => dataTabs.some((tab) => tab.path === page.path) || (settings.chrome !== "embedded" && page.path === RUNS); // has a place of its own in the sidebar, or is a tab of Developers
    const tabs = section === null ? [] : extra.filter((page) => page.nav && typeof page.nav === "object" && page.nav.parent === section && !named(page));
    const top = extra.filter((page) => page.nav === true && !(page.path in SECTIONS) && !named(page))
      .map((page) => ({ path: page.path, title: page.title, on: section === page.path }));
    const places = {
      data: dataTabs.length ? { href: `${settings.basePath}${dataTabs[0].path}`, on: section === "/data" } : null,
      runs: sidebar && extra.some((page) => page.path === RUNS) ? { href: `${settings.basePath}${RUNS}`, on: section === RUNS } : null,
    };
    shell.draw({ project: info, label, dashboards, route, current, features, pages: top, section, places }, turns.together);
    const parent = extra.find((page) => page.path === section);
    // A tab of Developers draws the place's title and tabs itself; a page under one gets them as the shell's row.
    const dataRow = dataTab && added.path !== dataTab.path
      ? dataTabs.map((tab) => ({ href: `${settings.basePath}${tab.path}`, label: tab.label, on: tab === dataTab })) : null;
    turns.together(() => shell.tabs(dataRow || (tabs.length ? [
      { href: `${settings.basePath}${section}`, label: parent ? parent.title : SECTIONS[section] || section, on: !tabs.includes(added) },
      ...tabs.map((page) => ({ href: `${settings.basePath}${page.path}`, label: page.nav.label || page.title, on: page === added })),
    ] : null)));
    shell.busy(false);
    if (!hooks) { // registerMount: once, now that the server has said what it serves
      hooks = { root: wrapper, settings, features, client, signal: mounted.signal };
      for (const each of registeredMounts()) {
        try { each(hooks); } catch (error) { console.error(error); }
      }
    }
    watch(features);
    const view = {
      api, client, signal, settings, features, project: info, dashboards, main, go, stale, route, host, fresh,
      root: wrapper, path: pathOf(fullPath), setUrl,
      // What the page has open (a shelf shown whole, a folded row, a list): kept with the history
      // entry, so Back returns to it. get(key) is what was kept; set(key, value) keeps it (null drops it).
      memory: {
        get: (key) => (stale() ? undefined : open[key]),
        set: (key, value) => {
          if (stale() || !owns) return;
          if (value == null) delete open[key];
          else open[key] = value;
          note({ open: { ...open } });
        },
        // A part that was open is being read again (its SQL): the page is put back where the
        // reader was once more when `promise` is done.
        hold: (promise) => {
          if (!stale() && settling === call) holds.push(promise);
        },
      },
      // The page has the height it is going to have, and a part of it is still being read (`promise`):
      // the reader is put back where they were now, and not when that part is in.
      placed: (promise) => {
        if (stale()) return;
        holds.push(promise);
        settle();
      },
      reshow: () => { if (!stale()) show(shown, { keep: true }); },
      // What the host offers, for pages and sections other modules add: a proposal when the
      // host opens them; else the project's own files, where ml dev can write them.
      propose: host.propose,
      writes: host.propose ? "propose" : features.openFile ? "file" : null,
      intercept: (follow) => { if (!stale()) intercept = follow; },
      // What the page shows while it asks for what it draws, when that takes a while; on a first
      // visit at once. The same page drawn again keeps what is on screen.
      loading: (make) => {
        if (stale()) return;
        if (turns.going()) turns.loading(make);
        else if (!keep) main.replaceChildren(...make());
      },
      drawing: () => {
        if (stale()) return;
        result = null;
        turns.drawing();
      },
      drawn: (found) => { if (!stale()) drawn(call, found); },
    };
    const done = () => view.drawn({ blocks: 0, errors: 0 });

    try {
      // Before a host's first build only a page that needs none is drawn: Runs, where that build is watched.
      if (project.status === "rejected" && project.reason.code === "not_built" && added && added.unbuilt) {
        await added.render(main, { ...view, entry: added, rest: rest.slice(added.path.length) });
        if (stale()) return;
        main.classList.remove("refreshing");
        done();
        settle();
        return;
      }
      if (project.status === "rejected") throw project.reason;
      if (info.built === false) {
        untitled();
        notBuilt(view, listing.status === "rejected" && listing.reason.code === "not_built" ? listing.reason.message : null);
        done();
        settle();
        return;
      }
      if (listing.status === "rejected") throw listing.reason;
      if (!Array.isArray(list)) throw new Error("The server's answer has no list of dashboards. Reload the page to try again.");
      if (current !== null) {
        await showDashboard(view, current); // says itself when its blocks have drawn
        main.classList.remove("refreshing");
        if (!stale()) settle();
        return;
      }
      if (route.page === "home") {
        untitled();
        main.replaceChildren(el("p", { class: "muted" }, "No dashboards yet. Add a .yml file to dashboards/. The project's README.md shows how."));
      } else if (route.page === "dashboards") {
        await renderDashboardsPage(main, view);
      } else if (route.page === "mcp" && features.mcp) renderMcpPage(main, view);
      else if ((route.page === "metrics" || route.page === "metric") && features.metrics) await renderMetricsPage(main, view, route.name);
      else if (added && (route.page !== "explore" || features.explore)) {
        if (settings.chrome === "full") document.title = (sidebar && FULL_TITLES[added.path]) || added.title;
        if (!keep && !turns.going()) main.replaceChildren();
        await added.render(main, { ...view, entry: added, rest: rest.slice(added.path.length) });
      } else {
        untitled();
        main.replaceChildren(el("p", { class: "muted" }, route.page === "explore" && features.explore ? "Explore isn't built yet in this version of ml."
          : settings.chrome !== "embedded" ? "Nothing here. Pick a page from the menu." : "Nothing here. Pick a dashboard above."));
      }
      if (stale()) return;
      main.classList.remove("refreshing");
      done();
      settle();
    } catch (error) {
      if (stale() || error.code === "aborted") return;
      untitled();
      const state = error.code === "not_built" ? el("p", { class: "muted" }, error.message) : el("div", { class: "error", role: "alert" }, error.message);
      main.classList.remove("refreshing");
      main.replaceChildren(state);
      shell.busy(false);
      view.drawn({ blocks: 0, errors: 1 });
      settle();
    }
  }

  // ml dev's event stream (contracts.md 2.5.6), once the server says it has one:
  // a changed dashboard file or a finished build draws the page again, keeping the
  // view; a change that needs a build or a restart shows the server's sentence.
  function watch(features) {
    if (stopEvents || !features.events || settings.chrome !== "full") return;
    const again = () => { if (shown !== null) show(shown, { keep: true }); };
    stopEvents = listen(settings.apiBase, {
      hello: (data) => {
        if (data.code && code && data.code !== code) return location.reload();
        code = data.code || null;
        shell.banner("down", null);
        // Another build than the one on screen, the first one included: a page loaded before
        // the first build draws when ml dev comes back with it.
        if ((data.builtAt || null) !== builtAt) again();
      },
      dashboardChanged: again,
      catalogChanged: again,
      needsBuild: (data) => shell.banner("needs-build", data.message || "Something changed. Run ml build to apply."),
      needsRestart: (data) => shell.banner("needs-restart", data.message || "Restart ml dev to apply."),
      built: () => {
        shell.banner("needs-build", null);
        again();
      },
      down: (isDown) => shell.banner("down", isDown ? unreachable : null, "warning"),
    }, registeredEvents().map((each) => ({ name: each.name, call: (data) => each.fn(data, hooks) }))); // registerEvent
  }

  // Before the first build. ml dev's page waits for it; a host's says only that.
  function notBuilt(view, said) {
    view.main.classList.remove("refreshing");
    if (settings.chrome !== "full") {
      view.main.replaceChildren(el("div", { class: "banner info not-built", role: "status" }, said || "Not built yet."));
      return;
    }
    view.main.replaceChildren(el("div", { class: "banner info not-built", role: "status" },
      `${notBuiltText(view.project, said)} This page updates when it finishes.`));
    if (view.features.events) return; // the event stream says when the build finishes
    const timer = setInterval(async () => {
      try {
        if ((await view.api.get("/project")).built && !view.stale()) show(shown);
      } catch (_) {
        // still building, or ml dev is restarting; try again
      }
    }, 2000);
    stop = () => clearInterval(timer);
  }

  // Charts are drawn to their card's width, so they are drawn again when the page's
  // width changes: the window, or the host's layout around the element. Beside the sidebar
  // it is the page's own column that is watched: collapsing the sidebar widens it, and the
  // wrapper stays as wide as the window.
  let width = null;
  let resizing;
  const observer = new ResizeObserver((entries) => {
    const now = entries[entries.length - 1].contentRect.width;
    if (now === width) return;
    const first = width === null;
    width = now;
    if (first) return;
    clearTimeout(resizing);
    resizing = setTimeout(() => {
      for (const card of wrapper.querySelectorAll(".card")) if (card.resizes && card.redraw) card.redraw();
    }, 150);
  });

  const onPopState = () => {
    forget();
    show(location.pathname + location.search, { moved: true });
  };
  if (owns) {
    window.addEventListener("popstate", onPopState);
    window.addEventListener("scroll", onScroll, { passive: true, capture: true });
    window.addEventListener("pagehide", write);
    // ml dev's own page puts the reader back itself, once the page has drawn: the browser would
    // try before there is anything to scroll.
    if (settings.chrome === "full" && "scrollRestoration" in history) history.scrollRestoration = "manual";
  }

  styled.then(() => {
    if (unmounted) return;
    shadow.append(wrapper);
    observer.observe(sidebar ? shell.main : wrapper);
    if (!started) show(location.pathname + location.search);
  });

  const handle = {
    // The host's router moved: draws fullPath. The address already on screen needs nothing.
    navigate(fullPath) {
      if (fullPath !== shown) show(fullPath, { moved: true });
    },
    // Runs every block again, keeping what people picked.
    refresh() {
      if (shown !== null) show(shown, { keep: true, fresh: true }); // like the Refresh button: skip kept results
    },
    // Resolves to {blocks, errors} when every block of the page on screen has its data or its
    // error card and the charts have painted. A report's renderer waits for it (print mode).
    // After unmount() it resolves to {blocks: 0, errors: 0, unmounted: true}: nobody waits for ever.
    ready() {
      if (unmounted) return Promise.resolve({ ...GONE });
      if (result) return Promise.resolve(result);
      return new Promise((done) => waiting.push(done));
    },
    unmount() {
      if (unmounted) return;
      unmounted = true;
      stop();
      turns.stop();
      stopEvents?.();
      controller?.abort();
      mounted.abort();
      clearTimeout(resizing);
      observer.disconnect();
      window.removeEventListener("popstate", onPopState);
      window.removeEventListener("scroll", onScroll, { capture: true });
      window.removeEventListener("pagehide", write);
      forget();
      theme.dispose();
      shadow.replaceChildren(); // the page, its styles and those its parts added
      for (const done of waiting.splice(0)) done({ ...GONE });
      if (MOUNTS.get(root) === handle) MOUNTS.delete(root);
    },
  };
  MOUNTS.set(root, handle);
  return handle;
}

// Resolves once the page's font is in, so the first text, and the charts, which are drawn once, are
// in it. A slow or refused file holds nothing up for more than a moment: the system's font stands in.
function fontsIn() {
  if (!document.fonts) return null;
  const host = [...document.fonts].some((face) => face.family.replace(/["']/g, "") === "Inter");
  return Promise.race([
    document.fonts.load(host ? "14px Inter" : '14px "ml-Inter"').catch(() => null),
    new Promise((resolve) => setTimeout(resolve, 400)),
  ]);
}

function addFonts() {
  if (document.getElementById("ml-fonts")) return;
  const style = document.createElement("style");
  style.id = "ml-fonts";
  style.textContent = FONTS.map((font) =>
    `@font-face { font-family: "${font.family}"; src: url("${new URL(font.file, import.meta.url).href}") format("woff2"); ` +
    `font-weight: ${font.weight}; font-display: swap; }`).join("\n");
  document.head.append(style);
}
