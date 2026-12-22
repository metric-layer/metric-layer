// Show SQL (contracts.md 2.5.4, 2.5.7; board 3): what a block or an explore
// would run. One entry per query (rows, compare, totals, sparkline, forecast),
// each with two tabs: SQL, as MetricFlow compiled it, and Request, the
// MetricFlow request in words. Copy copies the tab on screen.
//
// TABS is the list of tabs: SQL and Request, then the ones other modules add
// with registerSqlTab(name, render(query, view) -> Node) (registry.js).

import { el } from "./dom.js";
import { icon } from "./icons.js";
import { copyText } from "./logs.js";
import { sqlTabs } from "./registry.js";

const code = (text) => el("pre", { class: "sql-code", tabindex: "0" }, el("code", {}, text));

export const TABS = sqlTabs();
TABS.unshift(
  { name: "SQL", text: (query) => String(query.sql ?? ""), render: (query) => code(String(query.sql ?? "")) },
  { name: "Request", text: (query) => JSON.stringify(query.request ?? {}, null, 2), render: (query) => code(JSON.stringify(query.request ?? {}, null, 2)) },
);

// A tab another module draws; one that fails says so in the panel.
function tabBody(tab, query, view) {
  try {
    return tab.render(query, view) || el("p", { class: "muted sql-note" }, "Nothing to show.");
  } catch (error) {
    console.error(error);
    return el("p", { class: "muted sql-note" }, `The ${tab.name} tab couldn't be drawn.`);
  }
}

const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

// sqlPanel(view, load) -> Node.  load() resolves to {queries: [{purpose, metrics, request, sql}]}
export function sqlPanel(view, load) {
  const panel = el("div", { class: "sql-panel" }, el("p", { class: "muted sql-note", role: "status" }, "Loading the SQL…"));
  load().then((found) => {
    const queries = Array.isArray(found && found.queries) ? found.queries : [];
    if (!queries.length) {
      panel.replaceChildren(el("p", { class: "muted sql-note" }, "This block runs no query."));
      return;
    }
    let query = 0;
    let tab = 0;
    const body = el("div", { class: "sql-body" });
    const draw = () => {
      const tabs = TABS.map((each, index) => {
        const node = el("button", { type: "button", role: "tab", class: `sql-tab${index === tab ? " on" : ""}`, "aria-selected": String(index === tab) }, each.name);
        node.addEventListener("click", () => {
          tab = index;
          draw();
          panel.querySelectorAll(".sql-tab")[index]?.focus();
        });
        return node;
      });
      const which = queries.length > 1 ? el("div", { class: "sql-queries", role: "group", "aria-label": "Query" }, queries.map((each, index) => {
        const node = el("button", { type: "button", class: `chip-button${index === query ? " on" : ""}`, "aria-pressed": String(index === query) }, capital(String(each.purpose || `query ${index + 1}`)));
        node.addEventListener("click", () => {
          query = index;
          draw();
          panel.querySelectorAll(".chip-button")[index]?.focus();
        });
        return node;
      })) : null;
      const shown = TABS[tab] || TABS[0];
      const copy = el("button", { type: "button", class: "plain small" }, icon("copy", 14), "Copy");
      copy.addEventListener("click", () => copyText(panel.closest(".ml"), shown.text ? shown.text(queries[query]) : body.textContent, `${shown.name} copied.`));
      body.replaceChildren(tabBody(shown, queries[query], view));
      panel.replaceChildren(
        el("div", { class: "sql-head" },
          el("div", { class: "sql-tabs", role: "tablist", "aria-label": "SQL or request" }, tabs),
          which,
          el("span", { class: "sql-meta" }, `Compiled by MetricFlow · ${queries[query].purpose || "rows"}`),
          copy),
        body);
    };
    draw();
  }, (error) => {
    if (error.code === "aborted") return;
    panel.replaceChildren(el("div", { class: "error", role: "alert" }, icon("warning", 16), el("div", { class: "error-text" }, el("div", { class: "error-message" }, error.message))));
  });
  return panel;
}

// A Show SQL button that opens and closes a panel placed by `place(panel | null)`.
export function sqlToggle(view, load, place) {
  let panel = null;
  const button = el("button", { type: "button", class: "plain small sql-toggle", "aria-expanded": "false" }, icon("code", 14), "Show SQL");
  button.addEventListener("click", () => {
    panel = panel ? null : sqlPanel(view, load);
    button.setAttribute("aria-expanded", String(Boolean(panel)));
    button.lastChild.textContent = panel ? "Hide SQL" : "Show SQL";
    place(panel);
  });
  return button;
}
