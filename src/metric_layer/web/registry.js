// Where other modules add to the page (contract Part 11, 11.6.5, and Part 12,
// 12.5.2). A track fills its own module, which plugins.js imports; that module
// calls these functions when it is imported, and the page reads the lists when
// it draws. ml.js exports every one of them:
//
//   import { registerPage, registerOverlay } from "./ml.js";
//
//   registerBlock(type, render, {span, resizes, bare, exportRows, exportImage})
//   registerOverlay(name, apply)            apply(option, payload, ctx): add series or marks to a chart's option
//   registerCell(kind, render)              render(value, ctx) -> Node | text, for a table column of that kind
//   registerFilterControl(kind, render)     render(ctx, {filter, page, change}) -> Node | null
//   registerUrlParam(prefix, read, write, {request})
//   registerPage({path, title, nav, action, feature, render})
//   registerMount(fn)                       fn(ctx), once after the page mounts and /project has answered
//   registerEvent(name, fn)                 fn(data, ctx) for the server's event `name`, on the page's one stream
//   registerMetricSection(name, render)     render(metric, ctx) -> Node | null
//   registerMetricsList(render)             render(main, ctx): /metrics' list, instead of the page's own
//   registerMetricBadge(name, render)       render(metric, ctx) -> Node | null, beside a metric's title
//   registerMetricAction({label, action, onClick})
//   registerDashboardBody(kind, render)     render(body, page): a dashboard whose kind isn't "blocks"
//   registerExplorerControl(name, render)   render(ctx, {metric, state, request, setRequest}) -> Node | null
//   registerSqlTab(name, render)            render(query, view) -> Node
//
// plugins.js is ml.js's first import, and a module it imports may import ml.js
// back, so these functions can be called before any other module of the page
// has run. That is why the lists live behind a function and a `var`, and why
// every helper here is a function declaration: those exist as soon as the
// modules are linked, before this file's own body runs.

var lists; // eslint-disable-line no-var

function all() {
  if (!lists) {
    lists = {
      blocks: new Map(), // type -> {render, span, resizes, bare, exportRows, exportImage}
      overlays: [], // [{name, apply}], in registration order
      cells: new Map(), // kind -> render
      filterControls: new Map(), // kind -> render
      urlParams: [], // [{prefix, read, write, request}]
      pages: [], // [{path, title, nav, action, feature, render}]
      mounts: [], // [fn]
      events: [], // [{name, fn}]
      metricSections: [], // [{name, render}]
      metricsList: null, // render(main, view) for /metrics, or null for the page's own list
      metricBadges: [], // [{name, render}]
      metricActions: [], // [{label, action, onClick}]
      dashboardBodies: new Map(), // kind -> render
      explorerControls: [], // [{name, render}]
      sqlTabs: [], // [{name, render, text}]; sql.js puts SQL and Request first
    };
  }
  return lists;
}

function need(value, type, what) {
  if (typeof value !== type || (type === "string" && !value)) throw new TypeError(`${what} must be a ${type}.`);
}

// Adds to a list, or replaces the entry with the same name: importing a module twice changes nothing.
function put(list, key, entry) {
  const at = list.findIndex((each) => each[key] === entry[key]);
  if (at < 0) list.push(entry);
  else list[at] = entry;
}

// ---- blocks ----

// render(card, block, data, page, slots) draws a block type (blocks/index.js says what the
// arguments are). options.exportRows(block, data, page) -> {headers, rows} gives the block's
// CSV (export/csv.js); options.exportImage names how its picture is made (export/png.js).
export function registerBlock(type, render, options = {}) {
  need(type, "string", "registerBlock's type");
  need(render, "function", "registerBlock's render");
  all().blocks.set(type, {
    render,
    span: options.span ?? null,
    resizes: Boolean(options.resizes),
    bare: Boolean(options.bare),
    exportRows: typeof options.exportRows === "function" ? options.exportRows : null,
    exportImage: typeof options.exportImage === "function" ? options.exportImage : null,
  });
}
export const blocks = () => all().blocks;

// ---- charts and tables ----

// apply(option, payload, ctx) changes the ECharts option of a line, area, column or bar
// chart before it is drawn: once for each chart, and once for each panel of small multiples.
// payload is the block's answer; ctx is {block, page, theme, width, categories, series, panel}.
//
// A `bar` block isn't a canvas: the page draws its bars as elements (blocks/bar.js). Its
// overlays get an option in the same shape, which stands for the bars (ctx.bars is true):
//
//   {grid: {}, xAxis: {type: "value", min: 0, max}, yAxis: {type: "category", data: [each row's name]},
//    series: [{id: <metric>, name: <its label>, type: "bar", data: [each row's value]}]}
//
// and what they add is read back and drawn on the bars:
//
//   a series of type "bar"       a thin bar under each row's bar, in the row's own colour, lighter
//                                and dashed (a comparison); itemStyle.color gives another colour
//   a series of type "scatter",  a tick across a row's bar at its value, dotted dark grey (a target);
//   or markPoint.data items      itemStyle.color and lineStyle.type ("dotted" | "dashed" | "solid") change it
//   markLine.data: [{xAxis: n}]  the same tick on every row at n, with its value in the key under the bars
//
// A data item is a number aligned to the rows, {value}, [value, row], {coord: [value, row]} or
// {xAxis: value, yAxis: row}, where row is a row's name or its index. A mark's `name` is shown in
// the row's tooltip, to screen readers and in a key under the bars; the scale grows to hold a mark
// past the longest bar. Colours must be "#rrggbb" or rgb(…). Anything else an overlay adds to a bar
// block's option (lines, areas, graphics, axis changes) is ignored.
export function registerOverlay(name, apply) {
  need(name, "string", "registerOverlay's name");
  need(apply, "function", "registerOverlay's apply");
  put(all().overlays, "name", { name, apply });
}
export const overlays = () => all().overlays;

// render(value, {column, row, block, data, page, total}) -> Node | text | null: a table cell
// whose column kind isn't dimension, metric or sparkline. total is true in the Total row.
export function registerCell(kind, render) {
  need(kind, "string", "registerCell's kind");
  need(render, "function", "registerCell's render");
  all().cells.set(kind, render);
}
export const cells = () => all().cells;

// ---- controls and the link ----

// render(ctx, {filter, page, change}) -> Node | null: the control for describe.filters[].kind.
// The category and entity control is the page's own and can't be replaced.
export function registerFilterControl(kind, render) {
  need(kind, "string", "registerFilterControl's kind");
  need(render, "function", "registerFilterControl's render");
  if (kind === "category" || kind === "entity") throw new Error(`The ${kind} control is the page's own.`);
  all().filterControls.set(kind, render);
}
export const filterControls = () => all().filterControls;

// A control's part of the link. prefix is "m.", "s.", "op." (every parameter that starts
// with it) or a whole name like "w".
//   read(entries, info) -> value | null     entries: [[name, value]] from the link, in order
//   write(value, info) -> [[name, value]]   what goes back into the link
//   options.request(value, body, info)      adds the value to a block's request
// The value lives in page.state.extra[prefix]; a control changes it with
// change({extra: {[prefix]: value}}). Parameters nobody registered still round-trip as they came.
export function registerUrlParam(prefix, read, write, options = {}) {
  need(prefix, "string", "registerUrlParam's prefix");
  need(read, "function", "registerUrlParam's read");
  need(write, "function", "registerUrlParam's write");
  put(all().urlParams, "prefix", { prefix, read, write, request: typeof options.request === "function" ? options.request : null });
}
export const urlParams = () => all().urlParams;

// ---- pages ----

// A page under basePath. render(main, ctx) draws it; ctx is the page's view with
// ctx.host ({propose, applyOverride, removeOverride, savePreference, ...}), ctx.propose,
// ctx.writes ("propose" | "file" | null) and ctx.rest (the path after the page's own).
//   nav: true                     an item in the navigation (ml dev's sidebar, a host's top bar), named by title
//   nav: {parent: "/metrics", label: "Models"}   a tab of its parent
//   action: "view" | "explore" | "save_dashboard"   hidden from roles that can't
//   feature: "jobs"               hidden unless features.jobs is on
//   names: ["run"]                the parts of its address that name one thing: /jobs?run=1 is a page of its
//                                 own, which begins at its top, and not /jobs with another pick
export function registerPage(page) {
  need(page && page.path, "string", "registerPage's path");
  need(page.render, "function", "registerPage's render");
  if (!page.path.startsWith("/")) throw new Error(`registerPage's path must start with "/": ${page.path}`);
  put(all().pages, "path", {
    path: page.path.replace(/\/+$/, "") || "/",
    title: String(page.title || page.path),
    nav: page.nav ?? false,
    action: page.action || "view",
    feature: page.feature || null,
    names: Array.isArray(page.names) ? page.names : [],
    unbuilt: Boolean(page.unbuilt), // a host draws it before its first build too
    render: page.render,
  });
}
export const pages = () => all().pages;

// fn(ctx) runs once for each mounted page, after /project has first answered: ctx is
// {root, settings, features, client, signal}, and signal ends with unmount().
export function registerMount(fn) {
  need(fn, "function", "registerMount's fn");
  if (!all().mounts.includes(fn)) all().mounts.push(fn);
}
export const mounts = () => all().mounts;

// fn(data, ctx) is called when ml dev's event stream sends `name` (the same ctx as registerMount's).
// The page keeps one stream (events.js); a module never opens its own.
export function registerEvent(name, fn) {
  need(name, "string", "registerEvent's name");
  need(fn, "function", "registerEvent's fn");
  all().events.push({ name, fn });
}
export const events = () => all().events;

// render(body, page) draws a dashboard whose `kind` isn't "blocks" under its title.
export function registerDashboardBody(kind, render) {
  need(kind, "string", "registerDashboardBody's kind");
  need(render, "function", "registerDashboardBody's render");
  all().dashboardBodies.set(kind, render);
}
export const dashboardBodies = () => all().dashboardBodies;

// ---- the Metrics page and Show SQL ----

// render(metric, ctx) -> Node | null: a section on a metric's page, under its facts.
export function registerMetricSection(name, render) {
  need(name, "string", "registerMetricSection's name");
  need(render, "function", "registerMetricSection's render");
  put(all().metricSections, "name", { name, render });
}
export const metricSections = () => all().metricSections;

// render(main, view) draws /metrics' list in place of the page's own (Part 11's D25 search and
// facets, Part 12's Featured switch, kind tiles and category headings). The last one registered wins.
export function registerMetricsList(render) {
  need(render, "function", "registerMetricsList's render");
  all().metricsList = render;
}
export const metricsList = () => all().metricsList;

// render(metric, ctx) -> Node | null: an item beside a metric's title on its page (a Certified badge, a bookmark).
export function registerMetricBadge(name, render) {
  need(name, "string", "registerMetricBadge's name");
  need(render, "function", "registerMetricBadge's render");
  put(all().metricBadges, "name", { name, render });
}
export const metricBadges = () => all().metricBadges;

// An item in a metric row's menu and a button on the metric's page. onClick(metric, ctx).
export function registerMetricAction(action) {
  need(action && action.label, "string", "registerMetricAction's label");
  need(action.onClick, "function", "registerMetricAction's onClick");
  put(all().metricActions, "label", { label: action.label, action: action.action || "view", onClick: action.onClick });
}
export const metricActions = () => all().metricActions;

// render(ctx, {metric, state, request, setRequest}) -> Node | null: a control in the
// explorer on a metric's page. setRequest(patch) adds to what POST /explore is sent
// (null takes a key away) and runs it again; request() is what was added so far.
export function registerExplorerControl(name, render) {
  need(name, "string", "registerExplorerControl's name");
  need(render, "function", "registerExplorerControl's render");
  put(all().explorerControls, "name", { name, render });
}
export const explorerControls = () => all().explorerControls;

// render(query, view) -> Node: a tab in Show SQL for each query, after SQL and Request.
export function registerSqlTab(name, render) {
  need(name, "string", "registerSqlTab's name");
  need(render, "function", "registerSqlTab's render");
  put(all().sqlTabs, "name", { name, render });
}
export const sqlTabs = () => all().sqlTabs;

// What a role may do: the host's `can` (mount option) over /project's; nothing said means yes.
export function allowed(view, action) {
  const can = { ...((view.project && view.project.can) || {}), ...((view.settings && view.settings.can) || {}) };
  return can[action || "view"] !== false;
}
