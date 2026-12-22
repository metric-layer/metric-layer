// The Metrics list (contract Part 11, D25.1; Part 12, NEW-5.1 and NEW-14.1; boards P11-Search,
// P12-Featured and P12-CatalogStates). index.js registers it with registerMetricsList, so
// /metrics draws this list in place of the page's own; a metric's page stays metrics.js's.
//
// From the top: the search box (it ranks as you type; `/` focuses it), the count line, the
// Featured or All metrics switch, the kind tiles with `Showing 4 of 8 metrics`, the facet
// chips and switches, then the list. Without a search the rows sit under category headings in
// the server's order; with one they are ranked, each says why it matched, and each shows its
// category as a chip that filters. The arrows move a blue outline over the rows and Enter
// opens that metric. Past 50 matches the list pages with Previous and Next.
//
// Everything picked lives in the link, so a reload and Back draw the same list:
//   /metrics?search=churn&set=all&kind=ratio&category=Finance&tag=finance&group=…&model=…
//           &format=currency&certified=true&predicted=true&plan=true&page=2
// `set=all` is All metrics; without it the list is on Featured when the project features
// anything (and on all of them when it features nothing, with no switch).

import { blockMenu } from "../blockmenu.js";
import { emptyState, errorCard, skeleton } from "../blocks/frame.js";
import { el } from "../dom.js";
import { plural, share } from "../format.js";
import { icon } from "../icons.js";
import { allowed, metricActions } from "../registry.js";
import { key as swatch } from "../tooltip.js";
import { OTHER, categoryChip, categoryCounts, categoryHeading, grouped, hasCategories } from "./categories.js";
import { FILTERS, activeFilters, facetBar } from "./facets.js";
import { featuredCounts, featuredSwitch, star } from "./featured.js";
import { PAGE_SIZE, capital, catalogStyles, formatChip, kindTiles, metricPath, num, pageLink, pageOf, pager } from "./tiles.js";

const DIMENSIONS_SHOWN = 6;
const noneFeatured = new Set(); // apiBase of projects known to feature nothing: no second ask for them

// ---- small parts of a row, shared with a metric's page (describe.js) ----

export const certifiedBadge = (metric) => (metric.certified ? el("span", { class: "badge certified" }, icon("check", 12), "Certified") : null);
export const planBadge = (metric) => (metric.plan ? el("span", { class: "badge plan", title: typeof metric.plan === "string" ? `A plan: ${metric.plan}` : "A plan" }, "Plan") : null);

const predictedBadge = (metric) => (metric.predicted ? el("span", { class: "predicted-badge" }, swatch(null, "dash"),
  `predicts ${metric.predicts || "a metric"}${typeof metric.heldOutError === "number" ? ` · held-out error ${share(metric.heldOutError)}` : ""}`) : null);

// The label with the letters the search matched marked, quietly. Words as the server splits
// them: lower case, on spaces, punctuation and "_", a plural s dropped.
function marked(label, search) {
  const words = String(search || "").toLowerCase().split(/[^\p{L}\p{N}]+/u)
    .map((word) => (word.length > 3 && word.endsWith("s") ? word.slice(0, -1) : word)) // the server drops a plural s too
    .filter((word) => word.length > 1);
  const lower = label.toLowerCase();
  const hits = [];
  for (const word of words) {
    for (let at = lower.indexOf(word); at >= 0; at = lower.indexOf(word, at + word.length)) hits.push([at, at + word.length]);
  }
  if (!hits.length) return [label];
  hits.sort((a, b) => a[0] - b[0]);
  const parts = [];
  let done = 0;
  for (const [from, to] of hits) {
    if (from < done) continue;
    if (from > done) parts.push(label.slice(done, from));
    parts.push(el("mark", {}, label.slice(from, to)));
    done = to;
  }
  if (done < label.length) parts.push(label.slice(done));
  return parts;
}

function dimensionChips(metric) {
  const seen = new Set();
  for (const dimension of metric.dimensions || []) {
    if (dimension.kind === "entity") continue; // an entity's key: the picker lists it, the row doesn't
    seen.add(dimension.kind === "time" ? "Time" : dimension.label || dimension.name);
  }
  const names = [...seen];
  const chips = names.slice(0, DIMENSIONS_SHOWN).map((text) => el("span", { class: "chip" }, text));
  if (names.length > DIMENSIONS_SHOWN) chips.push(el("span", { class: "chip", title: names.slice(DIMENSIONS_SHOWN).join(", ") }, `+${names.length - DIMENSIONS_SHOWN}`));
  return chips;
}

// ---- the list ----

export async function renderMetricsList(main, view) {
  await catalogStyles(main);
  if (view.stale()) return;
  const { basePath, apiBase } = view.settings;
  const query = new URLSearchParams(view.route.query);
  if (view.settings.chrome === "full") document.title = "Metrics · ml";
  const actions = metricActions().filter((action) => allowed(view, action.action));

  const input = el("input", { type: "search", class: "field search-field", placeholder: "Name, label, synonym or tag", "aria-label": "Search metrics", autocomplete: "off", spellcheck: "false" });
  input.value = query.get("search") || "";
  const count = el("p", { class: "description", "aria-live": "polite" });
  const bar = el("div", { class: "catalog-bar" });
  const tileSlot = el("div", { class: "tile-slot" });
  const showing = el("div", { class: "showing" });
  const facetSlot = el("div", { class: "facet-slot" });
  const body = el("div", { class: "metrics-body" }, skeleton());
  const pages = el("div", { class: "pager-slot" });
  const note = el("div", { class: "note-slot" });
  const said = el("div", { class: "sr", role: "status", "aria-live": "polite" });
  let asked = 0;
  let timer = null;
  let rows = []; // the metric rows on screen, in order
  let active = -1; // the row with the outline

  const pathFor = () => {
    const text = query.toString();
    return `${basePath}/metrics${text ? `?${text}` : ""}`;
  };
  const onFeatured = () => query.get("set") !== "all" && !noneFeatured.has(apiBase);

  // What the server is asked: the link's search and filters, the switch and the page.
  function asking(filters = null, { featured = onFeatured(), limit = PAGE_SIZE } = {}) {
    const params = new URLSearchParams();
    const search = (query.get("search") || "").trim();
    if (search) params.set("search", search);
    for (const param of FILTERS) {
      const value = filters ? filters[param] : query.get(param);
      if (value) params.set(param, value);
    }
    if (featured) params.set("featured", "true");
    params.set("limit", String(limit));
    if (!filters && pageOf(query) > 1) params.set("cursor", String((pageOf(query) - 1) * PAGE_SIZE));
    return `/metrics?${params}`;
  }

  // A change of what is picked: into the link (a new entry in history, so Back undoes it), then the list.
  function change(patch, { replace = false } = {}) {
    for (const [param, value] of Object.entries(patch)) {
      if (value == null || value === "") query.delete(param);
      else query.set(param, value);
    }
    if (!("page" in patch)) query.delete("page");
    view.setUrl(pathFor(), { replace });
    return load();
  }

  async function load() {
    const call = ++asked;
    let answer;
    let featured = onFeatured(); // what the list is asked for: the featured ones, or all
    try {
      answer = await view.api.get(asking(null, { featured }));
      if (featured && !(answer.featured > 0)) {
        // Nothing is featured: the list shows every metric, and there is no switch.
        noneFeatured.add(apiBase);
        featured = false;
        answer = await view.api.get(asking(null, { featured }));
      } else if (answer.featured > 0 && noneFeatured.delete(apiBase) && onFeatured()) {
        // The project features metrics again (catalog.yml changed, or an override): open on them.
        featured = true;
        answer = await view.api.get(asking(null, { featured }));
      }
    } catch (error) {
      if (error.code === "aborted" || call !== asked || view.stale()) return;
      body.replaceChildren(errorCard(error, view));
      pages.replaceChildren();
      return;
    }
    if (call !== asked || view.stale()) return;
    draw(answer, featured);
  }

  // `featured`: whether this answer is the featured metrics only (what was asked, never guessed after).
  function draw(answer, featured) {
    const metrics = Array.isArray(answer.metrics) ? answer.metrics : [];
    const facets = answer.facets && typeof answer.facets === "object" ? answer.facets : {};
    const total = typeof answer.total === "number" ? answer.total : metrics.length;
    const all = typeof answer.all === "number" ? answer.all : total;
    const search = (query.get("search") || "").trim();
    const featuredOn = featured && answer.featured > 0;
    const sets = featuredCounts(facets);
    const categories = (Array.isArray(answer.categories) ? answer.categories : []).filter((name) => name !== OTHER).length;

    // The count line: `812 metrics · 23 match "churn"`, or what the project holds.
    count.textContent = search
      ? `${plural(all, "metric")} · ${num(total)} match${total === 1 ? "es" : ""} "${search}"`
      : [plural(all, "metric"), answer.featured > 0 ? `${num(answer.featured)} featured` : null].filter(Boolean).join(", ")
        + (categories ? `, in ${plural(categories, "category", "categories")}.` : ".");

    bar.replaceChildren(...[
      answer.featured > 0 ? featuredSwitch({ ...sets, value: featuredOn ? "featured" : "all", onChange: (set) => change({ set: set === "all" ? "all" : null }) }) : null,
      el("div", { class: "key-hints", "aria-hidden": "true" },
        el("span", { class: "kbd" }, "/"), el("span", {}, "search"),
        el("span", { class: "kbd" }, "↑"), el("span", { class: "kbd" }, "↓"), el("span", {}, "move"),
        el("span", { class: "kbd" }, "Enter"), el("span", {}, "open")),
    ].filter(Boolean));

    tileSlot.replaceChildren(kindTiles(facets.kinds, { key: apiBase, value: query.get("kind"), project: answer.projectKinds, onChange: (kind) => change({ kind }) }));

    // Under the tiles: how much of the catalog is on show, and what the search found past Featured.
    const elsewhere = featuredOn && search ? sets.all - sets.featured : 0;
    const more = elsewhere > 0 ? el("button", { type: "button", class: "link more-in-all" }, `${num(elsewhere)} more in All metrics`) : null;
    more?.addEventListener("click", () => change({ set: "all" }));
    showing.replaceChildren(el("span", {}, `Showing ${num(total)} of ${plural(all, "metric")}`), ...(more ? [el("span", { "aria-hidden": "true" }, "·"), more] : []));

    facetSlot.replaceChildren(facetBar({
      facets, query, total, signal: view.signal,
      onChange: (patch) => change(patch),
      peek: (filters) => view.api.get(asking(filters, { limit: 1 })),
    }));

    const page = pageOf(query);
    pages.replaceChildren(...[pager({ page, total, shown: metrics.length, onPage: (to) => turn(to) })].filter(Boolean));
    note.replaceChildren(...(answer.featured > 0 || categories ? [el("p", { class: "catalog-note" }, icon("file", 14),
      el("span", {}, "The featured set and the categories are in ", el("code", { class: "name-chip" }, "catalog.yml"), ". A metric's own definition wins over it."))] : []));

    rows = [];
    active = -1;
    if (!metrics.length) {
      body.replaceChildren(nothing({ search, all, elsewhere, page }));
      said.textContent = "";
      return;
    }
    const headings = !search && !query.get("category") && hasCategories(answer);
    const counts = categoryCounts(facets);
    const columns = ["Metric", "Kind", "Format", search ? "Why it matched" : "Dimensions", "Dashboards"];
    const tr = (metric) => {
      const node = row(metric, { search, chip: !headings && hasCategories(answer) });
      rows.push(node);
      return node;
    };
    const groups = headings
      ? grouped(metrics).map((group, index) => el("tbody", { class: "category-group" },
        el("tr", { class: "category-row" }, el("th", { colspan: String(columns.length), scope: "rowgroup", class: "text" },
          categoryHeading(group.name, counts.get(group.name) ?? group.metrics.length, { continued: index === 0 && page > 1 && continues(group.name, counts, page) }))),
        group.metrics.map(tr)))
      : [el("tbody", {}, metrics.map(tr))];
    body.replaceChildren(el("section", { class: "card catalog-card", "aria-label": search ? "Matching metrics" : featuredOn ? "Featured metrics" : "All metrics" },
      el("div", { class: "table-wrap" }, el("table", { class: "metrics-table catalog-table" },
        el("thead", {}, el("tr", {}, columns.map((text) => el("th", { scope: "col", class: "text" }, text)))),
        groups))));
    if (search) mark(0, { quiet: true }); // Enter opens the best match
  }

  // Does page `page` start in the middle of this category? It does when the categories before
  // it don't end on a page boundary; the heading then says "continued".
  function continues(name, counts, page) {
    let before = 0;
    for (const [each, n] of counts) {
      if (each === name) break;
      before += n;
    }
    return before < (page - 1) * PAGE_SIZE;
  }

  function nothing({ search, all, elsewhere, page }) {
    if (!all) return emptyState("No metrics yet. Add one in pipeline/models/ (docs/metrics.md).");
    if (page > 1) return action("No metrics on this page.", "Go to the first page", () => turn(1));
    if (search && elsewhere > 0) return action(`No featured metric matches "${search}".`, `${plural(elsewhere, "match", "matches")} in All metrics`, () => change({ set: "all" }));
    if (search) {
      return action(`No metric matches "${search}"${activeFilters(query).length ? " with these filters" : ""}. Try a synonym, or clear the search.`, "Clear search", () => {
        input.value = "";
        change({ search: null });
        input.focus();
      });
    }
    return action("No metrics match these filters.", "Clear all", () => change(Object.fromEntries(FILTERS.map((param) => [param, null]))));
  }
  function action(text, label, run) {
    const button = el("button", { type: "button", class: "plain" }, label);
    button.addEventListener("click", run);
    return el("div", { class: "empty with-action" }, el("span", {}, text), button);
  }

  function row(metric, { search, chip }) {
    const label = metric.label || metric.name;
    const menu = actions.length ? blockMenu({
      title: label, label: `Actions: ${label}`, signal: view.signal,
      groups: [actions.map((each) => ({ label: each.label, glyph: "right", run: () => run(each, metric) }))],
    }) : null;
    const money = typeof metric.currency === "string" ? metric.currency : metric.currency && metric.currency.dimension ? `set by ${metric.currency.dimension}` : null;
    const used = (metric.dashboards || []).map((each) => pageLink(view, `${basePath}/dashboards/${encodeURIComponent(each)}`, each, { class: "mono-link" }));
    const category = metric.category || OTHER;
    const reasons = Array.isArray(metric.matched) ? metric.matched : [];
    const dimensions = search ? [] : dimensionChips(metric);
    const node = el("tr", { class: metric.predicted ? "predicted-row" : "" },
      el("th", { scope: "row", class: "text metric-cell" },
        el("div", { class: "metric-row" },
          star(metric),
          el("div", { class: "metric-main" },
            el("div", { class: "metric-name" },
              pageLink(view, metricPath(view, metric.name), marked(label, search), { class: "metric-link" }),
              certifiedBadge(metric), planBadge(metric),
              el("code", { class: "name-chip" }, metric.name), menu),
            metric.description ? el("div", { class: "metric-description" }, metric.description) : null,
            predictedBadge(metric),
            el("div", { class: "metric-meta" },
              chip ? categoryChip(category, { on: query.get("category") === category, onClick: (name) => change({ category: name }) }) : null,
              (metric.tags || []).map((tag) => el("span", { class: "tag-chip" }, tag)))))),
      el("td", { class: "text", "data-label": "Kind" }, el("div", { class: "cell-stack" }, el("div", {}, capital(metric.kind || "")), metric.agg ? el("div", { class: "cell-sub" }, String(metric.agg).replace(/_/g, " ")) : null)),
      el("td", { class: "text", "data-label": "Format" }, el("div", { class: "cell-stack" }, el("div", {}, formatChip(metric.format)), money ? el("div", { class: "cell-sub" }, money) : null)),
      search
        ? el("td", { class: "text", "data-label": "Why it matched", ...(reasons.length ? {} : { "data-empty": "" }) }, el("div", { class: "match-notes" }, reasons.map((reason) => el("span", { class: "match-note" }, reason))))
        : el("td", { class: "text", "data-label": "Dimensions", ...(dimensions.length ? {} : { "data-empty": "" }) }, el("div", { class: "chips" }, dimensions)),
      el("td", { class: "text", "data-label": "Dashboards" }, used.length ? el("div", { class: "link-list" }, used) : el("span", { class: "muted" }, "None")));
    node.dataset.name = metric.name;
    node.dataset.label = label;
    return node;
  }

  function run(each, metric) {
    try {
      Promise.resolve(each.onClick(metric, view)).catch((error) => console.error(error));
    } catch (error) {
      console.error(error);
    }
  }

  function turn(page) {
    change({ page: page > 1 ? String(page) : null }).then(() => {
      if (!view.stale() && body.getBoundingClientRect().top < 0) tileSlot.scrollIntoView({ block: "start" });
    });
  }

  // ---- the keyboard: `/` focuses the search, the arrows move the outline, Enter opens ----
  function mark(index, { quiet = false } = {}) {
    rows[active]?.classList.remove("active");
    active = Math.max(-1, Math.min(rows.length - 1, index));
    const node = rows[active];
    if (!node) return;
    node.classList.add("active");
    if (quiet) return;
    node.scrollIntoView({ block: "nearest" });
    said.textContent = `${node.dataset.label}, ${active + 1} of ${rows.length}`;
  }
  const open = (node) => view.go(metricPath(view, node.dataset.name));

  function onKey(event) {
    if (view.stale() || !main.contains(input) || event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
    const root = main.getRootNode();
    const host = root.host || null;
    const outer = document.activeElement;
    if (outer && outer !== document.body && outer !== host && !main.contains(outer)) return; // the focus is in the host's own page
    const focus = root.activeElement || null;
    const typing = Boolean(focus && focus.matches("input, textarea, select, [contenteditable]"));
    if (event.key === "/" && !typing) {
      event.preventDefault();
      input.focus();
      input.select();
      return;
    }
    if (focus && focus !== input && !body.contains(focus)) return; // a menu, a tile, a popover: its own keys
    if (focus && focus.closest(".pop")) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      if (!rows.length) return;
      event.preventDefault();
      mark(event.key === "ArrowDown" ? active + 1 : Math.max(0, active - 1));
      if (focus && focus !== input) rows[active].querySelector(".metric-link")?.focus({ preventScroll: true });
    } else if (event.key === "Enter" && (focus === input || !focus) && rows[active]) {
      event.preventDefault();
      open(rows[active]);
    }
  }
  document.addEventListener("keydown", onKey, { signal: view.signal });

  input.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(() => change({ search: input.value.trim() || null }, { replace: true }), 180);
  });
  view.signal.addEventListener("abort", () => clearTimeout(timer), { once: true });

  main.replaceChildren(
    el("div", { class: "head" },
      el("div", { class: "head-text" }, el("h1", {}, "Metrics"), count),
      el("label", { class: "control metrics-search" }, el("span", { class: "control-label" }, "Search metrics"),
        el("div", { class: "search-box" }, icon("search", 15), input, el("span", { class: "kbd", "aria-hidden": "true", title: "Press / to search" }, "/")))),
    bar, tileSlot, showing, facetSlot, body, pages, note, said);
  await load();
}
