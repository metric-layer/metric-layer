// The Exports page (contract Part 11, D30; boards P11-Exports and P11-ExportsStates): each
// saved-query export of the build as a card with its relation in the warehouse, table or
// view, its saved query, rows, dates and columns, and Download CSV. It adds itself through
// registerPage (11.6.5), shown when the server says features.exports and the role may
// explore; plugins.js imports it. exports.css holds its styles.
//
// GET /exports draws the page (D30.3). When a build lands, ml.js draws the page again, so
// the module listens to nothing. "Written" is the build's time, from /project: the contract
// records no time per export.
//
// Download CSV is a plain link to GET /exports/<name>.csv, so the browser streams the file
// to disk itself, however big it is. A click first asks GET /exports again, which is small:
// when the export has left the build since the page was drawn, the card says so instead of
// the browser showing the server's 404.
//
// Everything from the saved queries and the warehouse is drawn as text. The module first
// came as a stub from F0-seams-11, which is why it still ends with an empty export.

import { skeleton } from "./blocks/frame.js";
import { el } from "./dom.js";
import { plural, rangeLabel } from "./format.js";
import { registerPage } from "./ml.js";
import { dataHead, dataTitle, inData } from "./pages/data.js";
import { instantLabel } from "./shell.js";

const INTRO = "Saved queries written to the warehouse as tables or views, through the same engine as every metric.";
const GONE = "This export isn't in the current build. Reload the page.";
// The template's example (D30.1), for a build without exports.
const EXAMPLE = `# pipeline/models/exports.yml
saved_queries:
  - name: kpis_by_week
    label: Weekly KPIs by brand
    query_params:
      metrics: [revenue, orders, aov]
      group_by:
        - "TimeDimension('metric_time', 'week')"
        - "Dimension('brand__name')"
    config:
      meta:
        ml_dates: last_13_weeks
    exports:
      - name: kpis_weekly
        config:
          export_as: table
          schema: exports`;

// ---- small pieces ----

// The board's 18 px drawings, which icons.js doesn't have.
const GLYPHS = {
  table: "M3 4 H15 V14 H3 Z M3 7.5 H15 M7.5 7.5 V14",
  build: "M14.6 9 A5.6 5.6 0 1 1 12.8 4.9 M13 2.2 V5.2 H10",
  read: "M7.5 4 H4 V14 H14 V10.5 M10 3.5 H14.5 V8 M14.2 3.8 L8.5 9.5",
  download: "M9 3 V11.5 M5.5 8 L9 11.5 L12.5 8 M4 14.5 H14",
  warning: "M9 3 L16 15 H2 Z M9 7.5 V11 M9 13 V13.2",
};
function glyph(name, size = 16, width = 1.5) {
  return el("svg:svg", { width: size, height: size, viewBox: "0 0 18 18", "aria-hidden": "true", class: "icon" },
    el("svg:path", { d: GLYPHS[name], fill: "none", stroke: "currentColor", "stroke-width": width, "stroke-linecap": "round", "stroke-linejoin": "round" }));
}
const mono = (text) => el("span", { class: "mono" }, text);
const label = (text) => el("span", { class: "exports-label" }, text);
const list = (value) => (Array.isArray(value) ? value : []);
const count = (n) => n.toLocaleString("en-US");
const fact = (name, ...value) => el("div", { class: "exports-fact" }, label(name), el("span", { class: "exports-value" }, value.flat()));
const sideNote = (drawing, title, ...children) => el("section", { class: "exports-note" },
  el("h2", {}, el("span", { class: "exports-note-mark" }, glyph(drawing, 15, 1.6)), title), children);
const command = (text) => el("pre", { class: "exports-pre" }, text);
const notice = (tone, ...children) => el("div", { class: `exports-notice ${tone}`, ...(tone === "bad" ? { role: "alert" } : {}) },
  glyph("warning"), el("div", { class: "exports-notice-text" }, children));

// What a column holds has its kind's colour, as everywhere: a metric's name never has two underscores
// (dbt refuses one), and a dimension's column always has, or is the metrics' own time.
const holds = (column) => (/__|^metric_time$/.test(column) ? ["dimension", "Dimension"] : ["metric", "Metric"]);

// "last_13_weeks" -> "Last 13 weeks".
const phraseLabel = (phrase) => String(phrase).replace(/_/g, " ").replace(/^./, (c) => c.toUpperCase());

// "1,000,000 rows, 100 MB or 5 minutes", from what the server says its limits are. Bytes count in
// binary units, as the server's own sentences do: its 100 MB is 104,857,600 bytes.
export function limitsText(limits) {
  const parts = [];
  const number = (value) => (typeof value === "number" && Number.isFinite(value) && value > 0 ? value : null);
  const rows = number(limits && limits.rows);
  const bytes = number(limits && limits.bytes);
  const seconds = number(limits && limits.seconds);
  if (rows) parts.push(`${count(rows)} ${rows === 1 ? "row" : "rows"}`);
  const MB = 1024 * 1024;
  if (bytes) parts.push(bytes >= 1024 * MB ? `${count(Math.round(bytes / MB / 102.4) / 10)} GB` : `${count(Math.max(1, Math.round(bytes / MB)))} MB`);
  if (seconds) parts.push(seconds % 60 === 0 ? plural(seconds / 60, "minute") : plural(seconds, "second"));
  if (parts.length < 2) return parts.join("");
  return `${parts.slice(0, -1).join(", ")} or ${parts[parts.length - 1]}`;
}

// ---- the styles, once per page ----

const STYLED = new WeakMap(); // the shadow root -> its stylesheet, and a promise of it
function styles(root) {
  const home = root.getRootNode();
  if (!STYLED.get(home)?.sheet.parentNode) { // none yet, or one a page unmounted from here took away
    const sheet = el("link", { rel: "stylesheet", href: new URL("./exports.css", import.meta.url).href });
    STYLED.set(home, { sheet, ready: new Promise((resolve) => {
      sheet.addEventListener("load", resolve);
      sheet.addEventListener("error", resolve);
    }) });
    (home instanceof Document ? home.head : home).append(sheet);
  }
  return STYLED.get(home).ready;
}

// ---- the page ----

async function renderExportsPage(main, view) {
  const plain = inData(view);
  if (plain) {
    dataTitle(view, "/exports");
    view.loading(() => [...dataHead(view, "/exports"), skeleton()]);
  }
  await styles(view.root);
  if (view.stale()) return;
  const answer = await view.api.get("/exports");
  if (view.stale()) return;

  const items = list(answer.exports).filter((item) => item && typeof item.name === "string");
  const limits = answer.limits || null;
  const project = view.project || {};
  const source = project.source || {};
  const at = source.at || project.builtAt || null;
  const synced = String(source.verb || "").toLowerCase() === "synced";
  const when = at ? instantLabel(at, project.timezone) : "";

  // A click on Download CSV: is the export still in the build? Then the link goes on as a
  // link, and the browser streams the file. A click for a new tab or window is the browser's.
  function download(item, link, slot) {
    let through = false; // the click this function makes itself, once the export is known to be there
    let asking = false;
    return async (event) => {
      if (through || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (asking) return;
      asking = true;
      link.setAttribute("aria-busy", "true");
      try {
        const now = await view.api.get("/exports");
        if (view.stale()) return;
        if (!list(now.exports).some((each) => each && each.name === item.name && each.download === item.download)) {
          link.hidden = true;
          const said = notice("bad", el("span", { class: "exports-notice-where" }, String(item.relation || item.name)), el("span", {}, GONE));
          said.setAttribute("data-gone", "");
          slot.replaceChildren(said);
          return;
        }
        slot.replaceChildren();
        through = true;
        try { link.click(); } finally { through = false; }
      } catch (error) {
        if (error.code === "aborted" || view.stale()) return;
        slot.replaceChildren(notice("bad", el("span", {}, error.message)));
      } finally {
        asking = false;
        link.removeAttribute("aria-busy");
      }
    };
  }

  function card(item) {
    const title = item.label || item.name;
    const relation = String(item.relation || item.name);
    const columns = list(item.columns);
    const dates = item.dates || null;
    const range = dates && (dates.start || dates.end) ? rangeLabel(dates.start, dates.end, project.today || null) : "";
    const slot = el("div", { class: "exports-slot" });
    const link = typeof item.download === "string" && item.download ? el("a", {
      class: "primary exports-download", href: `${view.settings.apiBase}${item.download}`, download: "",
      "aria-label": `Download CSV: ${title}`,
    }, glyph("download"), "Download CSV") : null;
    if (link) link.addEventListener("click", download(item, link, slot));
    const cut = typeof item.rows === "number" && limits && typeof limits.rows === "number" && limits.rows > 0 && item.rows > limits.rows
      ? notice("warn", el("span", {}, `The CSV holds the first ${count(limits.rows)} rows, and its last line says it was cut. Read the whole table from the warehouse.`))
      : null;
    return el("section", { class: "exports-card exports-item", "data-export": item.name, "aria-label": title },
      el("div", { class: "exports-top" },
        el("span", { class: "exports-tile" }, glyph("table", 22, 1.4)),
        el("div", { class: "exports-titles" },
          el("div", { class: "exports-title" }, el("h2", {}, title),
            el("span", { class: "exports-kind" }, glyph("table", 13, 1.4), item.as === "view" ? "view" : String(item.as || "table"))),
          el("span", { class: "exports-relation" }, relation),
          item.description ? el("span", { class: "exports-description" }, item.description) : null),
        link ? el("div", { class: "exports-act" }, link) : null),
      cut,
      slot,
      el("div", { class: "exports-facts" },
        item.saved_query ? fact("Saved query", mono(item.saved_query)) : null,
        fact("Rows", typeof item.rows === "number" ? count(item.rows) : el("span", { class: "exports-quiet" }, "Unknown")),
        fact("Dates", !dates ? "All dates" : dates.phrase
          ? [phraseLabel(dates.phrase), range ? el("span", { class: "exports-quiet" }, ` · ${range}`) : null] : range || "All dates"),
        when ? fact("Written", `With the ${synced ? "sync" : "build"} of ${when}`) : null),
      columns.length ? el("div", { class: "exports-columns" }, label("Columns"),
        el("div", { class: "exports-chips" }, columns.map((column) => {
          const [kind, said] = holds(String(column));
          return el("span", { class: `exports-chip is-${kind}`, title: said }, String(column));
        }))) : null);
  }

  // The notes beside the list (the board's callouts 6 to 8), one card for the three. ml's own commands are for ml dev;
  // in a host's page nobody has a terminal on the build.
  function side() {
    const notes = [];
    const phrase = (items.find((item) => item.dates && item.dates.phrase) || { dates: {} }).dates.phrase;
    if (view.settings.chrome === "full") {
      notes.push(sideNote("build", "Written at every build",
        el("p", {}, "Exports are the last step of ml build, so a failed export changes nothing."),
        el("p", {}, phrase
          ? `To write them again on the current build, for example daily so that ${phraseLabel(phrase)} moves with today:`
          : "To write them again on the current build:"),
        command("ml export")));
    }
    notes.push(sideNote("read", "Read them anywhere",
      el("p", {}, "They are ordinary warehouse tables, so spreadsheets, BI tools and SQL blocks can read them."),
      command(`select * from ${String(items[0].relation || items[0].name)}`)));
    const most = limitsText(limits);
    notes.push(sideNote("download", "Downloads", el("p", {},
      `UTF-8 CSV with a header row.${most ? ` A download stops at ${most}, and then its last line says it was cut.` : ""}`)));
    return el("div", { class: "exports-card exports-notes" }, notes);
  }

  const counted = items.length ? el("span", { class: "exports-count" }, `${plural(items.length, "export")}${when ? ` · ${synced ? "synced" : "built"} ${when}` : ""}`) : null;
  // Where Developers is drawn (ml dev's own frame, a host's that turned `data` on) this is its
  // Exports tab: the place's title and tabs, then the page's line.
  const head = plain
    ? el("div", { class: "data-top" }, ...dataHead(view, "/exports"), el("div", { class: "data-bar" }, el("p", { class: "description" }, INTRO), counted))
    : el("div", { class: "head exports-head" },
      el("div", { class: "head-text" }, el("h1", {}, "Exports"), el("p", { class: "description" }, INTRO)),
      counted);
  const body = items.length
    ? el("div", { class: "exports-body" }, el("div", { class: "exports-list" }, items.map(card)), el("div", { class: "exports-side" }, side()))
    : el("div", { class: "exports-none" }, el("span", { class: "exports-none-title" }, "No exports yet"),
      el("span", {}, "Add an ", mono("exports:"), " block to a saved query and run ", mono("ml build"), ":"),
      command(EXAMPLE));
  main.replaceChildren(el("div", { class: "exports" }, head, body));
}

registerPage({ path: "/exports", title: "Exports", nav: true, action: "explore", feature: "exports", render: renderExportsPage });

export {};
