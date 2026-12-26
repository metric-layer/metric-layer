// The Metrics list (contract Part 11, D25.1; Part 12, NEW-5.1 and NEW-14.1). index.js registers
// it with registerMetricsList, so /metrics draws this list in place of the page's own; a
// metric's page stays metrics.js's.
//
// Every project gets the same rows: the metric (a bookmark when it is featured), its
// description, how it's calculated, and what it can be grouped by: two dimensions, then `+60`,
// which opens all of them with a box to search them. The rows sit under category headings.
//
// A small project (up to 20 metrics) gets the list and nothing else. A big one also gets a
// search box that leads (`Search 800 metrics`; it always searches every metric, ranks as you
// type, marks the words it matched, and `/` focuses it), a slim list down the side (Featured,
// All metrics, then each category with its count; one click narrows) and one Filter button
// (facets.js). In narrow space the side list is one `Showing: Featured` menu, and under that
// each metric is a short stack. The space is the page's own (a container query), not the
// window's: a sidebar or a host's frame may hold part of the window. The arrows move a blue
// outline over the rows and Enter opens that metric. Past 50 matches the list pages.
//
// Everything picked lives in the link, so a reload and Back draw the same list:
//   /metrics?search=churn&set=featured&kind=ratio&category=Finance&tag=finance&group=…&model=…
//           &format=currency&certified=true&predicted=true&plan=true&page=2
// `set=featured` is the featured metrics only and `set=all` every metric. A link with none of
// these opens a big project on Featured when it features anything, and on every metric
// otherwise; a link with a search or a filter and no `set` means every metric, as it always
// did. A small project's bare link is its whole list; with a search or a filter in its link
// it says what is left out and how to see everything again.

import { blockMenu } from "../blockmenu.js";
import { emptyState, errorCard, skeleton } from "../blocks/frame.js";
import { openPopover } from "../controls/popover.js";
import { el, steadily } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { allowed, metricActions } from "../registry.js";
import { OTHER, categoryCounts, categoryHeading, grouped, hasCategories } from "./categories.js";
import { FILTERS, activeFilters, canFilter, clearChip, filterButton, filterWords } from "./facets.js";
import { bookmark, featuredCounts } from "./featured.js";
import { predictedTag } from "./origin.js";
import { PAGE_SIZE, catalogStyles, formatGlyph, metricPath, num, pageLink, pageOf, pager } from "./tiles.js";

const SMALL = 20; // a project with up to this many metrics gets the list alone
const SPLITS_SHOWN = 2;
const SPLITS_SEARCHED = 12; // a longer list of dimensions gets a box to search it
const COLUMNS = ["Metric", "Description", "How it's calculated", "Group by"];
const sizes = new Map(); // apiBase -> {all, featured}: what the project held when last asked

// ---- small parts of a row, shared with a metric's page (describe.js) ----

export const certifiedBadge = (metric) => (metric.certified ? el("span", { class: "badge certified" }, icon("check", 12), "Certified") : null);
export const planBadge = (metric) => (metric.plan ? el("span", { class: "badge plan", title: typeof metric.plan === "string" ? `A plan: ${metric.plan}` : "A plan" }, "Plan") : null);


// The words of a search as the server splits them: lower case, on spaces, punctuation and
// "_", a plural s dropped.
function wordsOf(search) {
  return String(search || "").toLowerCase().split(/[^\p{L}\p{N}]+/u)
    .map((word) => (word.length > 3 && word.endsWith("s") ? word.slice(0, -1) : word)) // the server drops a plural s too
    .filter((word) => word.length > 1);
}

// A text with the letters the search matched marked. `found.any` is set when something was.
function marked(text, words, found = {}) {
  const lower = text.toLowerCase();
  const hits = [];
  for (const word of words) {
    for (let at = lower.indexOf(word); at >= 0; at = lower.indexOf(word, at + word.length)) hits.push([at, at + word.length]);
  }
  if (!hits.length) return [text];
  found.any = true;
  hits.sort((a, b) => a[0] - b[0]);
  const parts = [];
  let done = 0;
  for (const [from, to] of hits) {
    if (from < done) continue;
    if (from > done) parts.push(text.slice(done, from));
    parts.push(el("mark", {}, text.slice(from, to)));
    done = to;
  }
  if (done < text.length) parts.push(text.slice(done));
  return parts;
}

// What a metric can be grouped by, as names: an entity's key and time are left out (every
// metric has time, and a key is for joining, not for reading).
function splitNames(metric) {
  const seen = new Set();
  for (const dimension of metric.dimensions || []) {
    if (dimension.kind === "entity" || dimension.kind === "time") continue;
    seen.add(String(dimension.label || dimension.name));
  }
  return [...seen];
}

// "Sum of amount" is words. "Sum of case when plan = 'Add-on' then 0 else amount end" is words and
// then SQL: the SQL goes in the code font, so it reads as code and wraps as code, not as a
// sentence that got cut. The text is the server's, unchanged.
function calcWords(expression) {
  const found = /^([A-Z][a-z]+(?: [a-z]+)? of )(.+)$/s.exec(expression);
  if (!found || /, where /.test(found[2]) || !/[()=<>'"*/]|\bcase\b| [-+] /i.test(found[2])) return [expression];
  return [found[1], el("code", { class: "m-sql" }, found[2])];
}

// ---- the list ----

export async function renderMetricsList(main, view) {
  await catalogStyles(main);
  if (view.stale()) return;
  const { basePath, apiBase } = view.settings;
  const query = new URLSearchParams(view.route.query);
  if (view.settings.chrome === "full") document.title = "Metrics";
  const actions = metricActions().filter((action) => allowed(view, action.action));

  const input = el("input", { type: "search", class: "field search-field", placeholder: "Search metrics", "aria-label": "Search metrics", autocomplete: "off", spellcheck: "false" });
  input.value = query.get("search") || "";
  const filterSlot = el("div", { class: "filter-slot" });
  const finder = el("div", { class: "finder", hidden: "" }, el("div", { class: "search-box finder-search" }, icon("search", 16), input), filterSlot);
  const chosen = el("div", { class: "chosen" });
  const pick = el("div", { class: "showing-slot" });
  const rail = el("nav", { class: "rail", "aria-label": "Which metrics to list" });
  const body = el("div", { class: "metrics-body" }, skeleton());
  const pages = el("div", { class: "pager-slot" });
  const catalog = el("div", { class: "catalog" }, rail, el("div", { class: "catalog-main" }, body, pages));
  const box = el("div", { class: "catalog-box" }, pick, catalog);
  const count = el("div", { class: "sr", role: "status", "aria-live": "polite" }); // what the list holds now
  const said = el("div", { class: "sr", role: "status", "aria-live": "polite" }); // the row the arrows are on
  let asked = 0;
  let timer = null;
  let rows = []; // the metric rows on screen, in order
  let active = -1; // the row with the outline
  let beside = null; // the counts for the side list: {key, facets}
  let empty = null; // what the empty list was told, while it is empty
  let fromFeatured = false; // the search was typed on Featured: clearing the box goes back there

  const pathFor = () => {
    const text = query.toString();
    return `${basePath}/metrics${text ? `?${text}` : ""}`;
  };
  const searched = () => (query.get("search") || "").trim();
  // Nothing in the link says which metrics to list.
  const bare = () => !searched() && !activeFilters(query).length && !query.get("set") && pageOf(query) === 1;
  const isBig = (known) => Boolean(known && known.all > SMALL);

  // Is the list the featured metrics only? The link says so, or a big project's bare link.
  function onFeatured(known) {
    const set = query.get("set");
    if (set === "featured") return !known || known.featured > 0; // a project that features nothing lists every metric
    if (set || !bare()) return false;
    return isBig(known) && known.featured > 0;
  }

  // What the server is asked: the link's search and filters, Featured or not, and the page.
  //   filters    the Filter panel's choices, in place of the link's (the category stays the link's)
  //   whole      true: every category and Featured or not, for the side list's counts
  function asking({ filters = null, featured = false, limit = PAGE_SIZE, whole = false } = {}) {
    const params = new URLSearchParams();
    if (searched()) params.set("search", searched());
    for (const param of FILTERS) {
      if (param === "category" && whole) continue;
      const value = filters && param !== "category" ? filters[param] : query.get(param);
      if (value) params.set(param, value);
    }
    if (featured && !whole) params.set("featured", "true");
    params.set("limit", String(limit));
    if (!filters && !whole && pageOf(query) > 1) params.set("cursor", String((pageOf(query) - 1) * PAGE_SIZE));
    return `/metrics?${params}`;
  }

  // A change of what is picked: into the link (a new entry in history, so Back undoes it), then the list.
  function change(patch, { replace = false } = {}) {
    const known = sizes.get(apiBase);
    const was = onFeatured(known); // what the link means now, before it changes
    for (const [param, value] of Object.entries(patch)) {
      if (value == null || value === "") query.delete(param);
      else query.set(param, value);
    }
    if (!("page" in patch)) query.delete("page");
    // A bare link opens a big project on Featured. So a list that is on Featured because its
    // link is bare says so before the link gains anything, and a list of every metric says
    // so when its link would become bare: neither changes which metrics it lists by accident.
    if (!("set" in patch) && !query.get("set")) {
      if (was) query.set("set", "featured");
      else if (bare() && isBig(known) && known.featured > 0) query.set("set", "all");
    }
    view.setUrl(pathFor(), { replace });
    return load();
  }
  const clearAll = () => change({ search: null, set: null, ...Object.fromEntries(FILTERS.map((param) => [param, null])) });

  async function load() {
    const call = ++asked;
    let known = sizes.get(apiBase) || null;
    let featured = onFeatured(known); // what the list is asked for: the featured ones, or all
    let answer;
    try {
      answer = await view.api.get(asking({ featured }));
      known = { all: typeof answer.all === "number" ? answer.all : Number(answer.total) || 0, featured: Number(answer.featured) || 0 };
      sizes.set(apiBase, known);
      if (onFeatured(known) !== featured) {
        // The project turned out bigger or smaller, or to feature something or nothing: ask for what it shows.
        featured = !featured;
        answer = await view.api.get(asking({ featured }));
      }
    } catch (error) {
      if (error.code === "aborted" || call !== asked || view.stale()) return;
      body.replaceChildren(errorCard(error, view));
      pages.replaceChildren();
      return;
    }
    if (call !== asked || view.stale()) return;
    const key = asking({ whole: true, limit: 1 });
    if (!featured && !query.get("category")) beside = { key, facets: answer.facets }; // the list's own answer has the counts
    steadily(box, main, () => draw(answer, featured, known));
    if (isBig(known) && (!beside || beside.key !== key)) counts(call, key, answer, featured, known);
  }

  // The side list's counts: how many metrics the search and the filters leave in Featured, in
  // all and in each category. Asked for apart when the list itself is narrowed to one of them.
  async function counts(call, key, answer, featured, known) {
    try {
      const whole = await view.api.get(key);
      if (call !== asked || view.stale()) return;
      beside = { key, facets: whole.facets };
    } catch (_) {
      return; // the side list keeps the counts it had
    }
    drawSide(answer, featured, known);
    // Nothing in this category matched the search: say what every metric holds.
    if (empty && beside.key === key) body.replaceChildren(nothing({ ...empty, inCategory: query.get("category") && searched() ? featuredCounts(beside.facets).all : 0 }));
  }

  // `featured`: whether this answer is the featured metrics only (what was asked, never guessed after).
  function draw(answer, featured, known) {
    const metrics = Array.isArray(answer.metrics) ? answer.metrics : [];
    const facets = answer.facets && typeof answer.facets === "object" ? answer.facets : {};
    const total = typeof answer.total === "number" ? answer.total : metrics.length;
    const search = searched();
    const category = query.get("category");
    const big = isBig(known);
    const sets = featuredCounts(facets);
    const page = pageOf(query);

    // The search box and Filter: a big project's only.
    finder.hidden = !big;
    input.placeholder = `Search ${plural(known.all, "metric")}`;
    filterSlot.replaceChildren(...(big && canFilter(facets, query) ? [filterButton({
      facets, query, total, signal: view.signal,
      onChange: (patch) => change(patch),
      peek: (filters) => view.api.get(asking({ filters, featured, limit: 1 })),
    })] : []));

    // What narrows the list, each with a way out. A big project's search and category show in
    // their own places; a small project has neither, so they are said here.
    const elsewhere = featured && search ? sets.all - sets.featured : 0;
    const chips = activeFilters(query).filter((param) => !big || param !== "category")
      .map((param) => clearChip(filterWords(param, query.get(param)), () => change({ [param]: null })));
    if (!big && search) chips.unshift(clearChip(`Search: ${search}`, () => change({ search: null })));
    if (featured && query.get("set") === "featured" && (!big || category || search)) chips.push(clearChip("Featured only", () => change({ set: "all" })));
    const parts = [];
    if (!big && chips.length) parts.push(el("span", { class: "chosen-count" }, `Showing ${num(total)} of ${plural(known.all, "metric")}`));
    parts.push(...chips);
    if (chips.length > 1 || (!big && chips.length)) {
      const all = el("button", { type: "button", class: "link clear-filters" }, big ? "Clear all" : `Show all ${plural(known.all, "metric")}`);
      all.addEventListener("click", () => (big ? change(Object.fromEntries(activeFilters(query).filter((param) => param !== "category").map((param) => [param, null]))) : clearAll()));
      parts.push(all);
    }
    if (elsewhere > 0 && metrics.length) {
      const more = el("button", { type: "button", class: "link more-in-all" }, `${num(elsewhere)} more in All metrics`);
      more.addEventListener("click", () => change({ set: "all" }));
      parts.push(more);
    }
    chosen.replaceChildren(...parts);

    drawSide(answer, featured, known);
    pages.replaceChildren(...[pager({ page, total, shown: metrics.length, onPage: (to) => turn(to) })].filter(Boolean));
    count.textContent = !big && !chips.length ? "" : search ? `${plural(total, "metric")} ${total === 1 ? "matches" : "match"} "${search}"` : plural(total, "metric");

    rows = [];
    active = -1;
    empty = metrics.length ? null : { search, all: known.all, elsewhere, page, inCategory: 0 };
    if (empty) {
      body.replaceChildren(nothing(empty));
      return;
    }
    // Headings: every category in turn. Not for a search (ranked), one category, or Featured in a big project (a short list).
    const headings = !search && !category && hasCategories(answer) && !(big && featured);
    const inEach = categoryCounts(facets);
    const words = wordsOf(search);
    const row = (metric) => {
      const node = metricRow(metric, words);
      rows.push(node);
      return node;
    };
    const groups = headings
      ? grouped(metrics).map((group, index) => el("div", { class: "mgroup", role: "rowgroup" },
        el("div", { class: "mgroup-head", role: "row" }, el("div", { role: "cell", "aria-colspan": String(COLUMNS.length) },
          categoryHeading(group.name, null, { continued: index === 0 && page > 1 && continues(group.name, inEach, page) }))),
        group.metrics.map(row)))
      : [el("div", { class: "mgroup", role: "rowgroup" }, metrics.map(row))];
    body.replaceChildren(el("section", { class: "card mlist-card" },
      el("div", { class: "mlist", role: "table", "aria-label": search ? "Matching metrics" : category || (featured ? "Featured metrics" : "All metrics") },
        el("div", { class: "mhead-group", role: "rowgroup" }, el("div", { class: "mhead", role: "row" }, COLUMNS.map((text) => el("div", { role: "columnheader" }, text)))),
        groups)));
    if (search) mark(0, { quiet: true }); // Enter opens the best match
  }

  // The side list (and, in narrow space, the same choices as one menu): Featured, All metrics,
  // then the categories. A big project's only; nothing when there is only "All metrics" to pick.
  // Until the counts for this search and these filters are in, it keeps the ones it had, so it
  // doesn't jump while you type; what is picked is always right.
  function drawSide(answer, featured, known) {
    const names = hasCategories(answer) ? (Array.isArray(answer.categories) ? answer.categories : [...categoryCounts(answer.facets).keys()]) : [];
    if (!isBig(known) || (!known.featured && !names.length)) {
      rail.replaceChildren();
      pick.replaceChildren();
      catalog.classList.remove("with-rail");
      return;
    }
    const facets = beside ? beside.facets : null; // null: the first counts are still on their way
    const sets = facets ? featuredCounts(facets) : null;
    const inEach = facets ? categoryCounts(facets) : null;
    const narrowed = Boolean(searched() || activeFilters(query).some((param) => param !== "category"));
    const category = query.get("category");
    const now = category || (featured ? "featured" : "all");
    const options = [
      known.featured > 0 ? { value: "featured", label: "Featured", count: sets ? sets.featured : null, lead: bookmark({ featured: true }, { size: 14 }), go: () => change({ set: "featured", category: null }) } : null,
      { value: "all", label: "All metrics", count: sets ? sets.all : null, go: () => change({ set: "all", category: null }) },
      // A search or a filter leaves some categories empty: those step aside, but never the one picked.
      ...names.filter((name) => name === category || !narrowed || !inEach || inEach.get(name) > 0)
        .map((name, index) => ({ value: name, label: name, count: inEach ? inEach.get(name) || 0 : null, first: index === 0, go: () => change({ category: name, set: null }) })),
    ].filter(Boolean);
    const current = options.find((option) => option.value === now) || { label: now, count: null };

    const item = (option) => {
      const on = option.value === now;
      const node = el("button", { type: "button", class: `rail-item${on ? " on" : ""}`, ...(on ? { "aria-current": "true" } : {}) },
        el("span", { class: "rail-lead" }, option.lead || null, el("span", { class: "rail-text" }, option.label)),
        option.count == null ? null : el("span", { class: "rail-count" }, num(option.count)));
      node.dataset.value = option.value;
      node.addEventListener("click", () => {
        if (!on) option.go();
      });
      return node;
    };
    const kept = rail.getRootNode().activeElement;
    const focus = kept && rail.contains(kept) ? kept.dataset.value : null;
    rail.replaceChildren(...options.flatMap((option) => [option.first ? el("div", { class: "rail-label" }, "Categories") : null, item(option)]).filter(Boolean));
    if (focus != null) [...rail.querySelectorAll(".rail-item")].find((each) => each.dataset.value === focus)?.focus({ preventScroll: true });
    catalog.classList.add("with-rail");
    // The side list scrolls on its own when it is taller than the window: keep what is picked in sight.
    const picked = rail.querySelector(".rail-item.on");
    if (picked && (picked.offsetTop < rail.scrollTop || picked.offsetTop + picked.offsetHeight > rail.scrollTop + rail.clientHeight)) {
      rail.scrollTop = picked.offsetTop - rail.clientHeight / 2;
    }

    // The same choices as one menu, for narrow space (catalog.css shows one or the other).
    const button = el("button", { type: "button", class: "trigger showing-pick", "aria-haspopup": "listbox", "aria-expanded": "false" },
      el("span", { class: "trigger-text" }, el("span", { class: "showing-word" }, "Showing"), " ", current.label),
      el("span", { class: "showing-end" }, current.count == null ? null : el("span", { class: "rail-count" }, num(current.count)), icon("chevron", 14)));
    button.setAttribute("aria-label", `Showing: ${current.label}`);
    let pop = null;
    button.addEventListener("click", () => {
      if (pop && pop.isOpen()) {
        pop.close();
        return;
      }
      pop = openPopover(button, { label: "Which metrics to list", className: "menu showing-pop", signal: view.signal });
      const items = options.map((option) => {
        const on = option.value === now;
        const node = el("button", { type: "button", role: "option", "aria-selected": String(on), class: `menu-item${on ? " on" : ""}` },
          el("span", { class: "rail-lead" }, option.lead || null, option.label),
          option.count == null ? null : el("span", { class: "pick-count" }, num(option.count)));
        node.addEventListener("click", () => {
          pop.close();
          if (!on) option.go();
        });
        return node;
      });
      const list = el("div", { class: "menu-list", role: "listbox", "aria-label": "Which metrics to list" },
        items.flatMap((node, index) => [options[index].first ? el("div", { class: "pop-heading", role: "presentation" }, "Categories") : null, node]).filter(Boolean));
      list.addEventListener("keydown", (event) => {
        const at = items.indexOf(list.getRootNode().activeElement);
        const to = event.key === "ArrowDown" ? at + 1 : event.key === "ArrowUp" ? at - 1 : event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : null;
        if (to === null) return;
        event.preventDefault();
        items[(to + items.length) % items.length].focus();
      });
      pop.node.append(list);
      pop.place(items.find((node) => node.classList.contains("on")) || items[0]);
    });
    const had = pick.contains(pick.getRootNode().activeElement);
    pick.replaceChildren(el("div", { class: "control showing-control" }, button));
    if (had) button.focus({ preventScroll: true });
  }

  // Does page `page` start in the middle of this category? It does when the categories before
  // it don't end on a page boundary; the heading then says "continued".
  function continues(name, inEach, page) {
    let before = 0;
    for (const [each, n] of inEach) {
      if (each === name) break;
      before += n;
    }
    return before < (page - 1) * PAGE_SIZE;
  }

  function nothing({ search, all, elsewhere, page, inCategory }) {
    if (!all) return emptyState("No metrics yet. Add one in pipeline/models/ (docs/metrics.md).");
    if (page > 1) return action("No metrics on this page.", "Go to the first page", () => turn(1));
    if (search && elsewhere > 0) return action(`No featured metric matches "${search}".`, `${plural(elsewhere, "match", "matches")} in All metrics`, () => change({ set: "all" }));
    if (search && inCategory > 0) return action(`No metric in ${query.get("category")} matches "${search}".`, `${plural(inCategory, "match", "matches")} in All metrics`, () => change({ category: null, set: "all" }));
    if (search) {
      const filtered = activeFilters(query).length || query.get("set") === "featured";
      return action(`No metric matches "${search}"${filtered ? " with these filters" : ""}. Try a synonym, or clear the search.`, "Clear search", () => {
        input.value = "";
        change({ search: null });
        if (!finder.hidden) input.focus();
      });
    }
    return action("No metrics match these filters.", "Clear all", () => clearAll());
  }
  function action(text, label, run) {
    const button = el("button", { type: "button", class: "plain" }, label);
    button.addEventListener("click", run);
    return el("div", { class: "empty with-action" }, el("span", {}, text), button);
  }

  // Why a search found this metric, when its name on the row doesn't show it: a synonym, a
  // tag, the table it is counted from. "name" is the name in the files, which the row doesn't print.
  function whyMatched(metric, inLabel, inDescription) {
    if (inLabel) return null;
    const reasons = (Array.isArray(metric.matched) ? metric.matched : []).map(String)
      .filter((reason) => reason !== "label" && !(reason === "description" && inDescription))
      .map((reason) => (reason === "name" ? `name: ${metric.name}` : reason === "description" ? "its description" : reason));
    return reasons.length ? el("div", { class: "m-why" }, `Matches ${reasons.join(" · ")}`) : null;
  }

  // "Brand, Channel +60": the +60 opens every dimension, with a box to search a long list.
  function splitCell(metric, label) {
    const names = splitNames(metric);
    const cell = el("div", { class: "m-split", role: "cell" });
    if (!names.length) return cell;
    const shown = names.slice(0, SPLITS_SHOWN).join(", ");
    cell.append(el("span", { class: "split-names", title: shown }, shown));
    const rest = names.length - SPLITS_SHOWN;
    if (rest <= 0) return cell;
    const button = el("button", { type: "button", class: "split-count", "aria-haspopup": "dialog", "aria-expanded": "false", title: "See every way to group it" }, `+${num(rest)}`);
    button.setAttribute("aria-label", `${num(rest)} more ways to group ${label}`);
    let pop = null;
    button.addEventListener("click", () => {
      if (pop && pop.isOpen()) {
        pop.close();
        return;
      }
      const title = `Group ${label} by`;
      pop = openPopover(button, { label: title, className: "menu split-pop", signal: view.signal });
      const items = names.map((name) => el("li", { title: name }, name));
      const list = el("ul", { class: "split-list", "aria-label": title, tabindex: "0" }, items);
      const none = el("div", { class: "pick-note", role: "status" });
      none.hidden = true;
      pop.node.append(el("div", { class: "pop-heading" }, title));
      let first = list;
      if (names.length > SPLITS_SEARCHED) {
        const find = el("input", { type: "search", class: "field search-field", placeholder: `Search ${num(names.length)}`, "aria-label": `Search the ${num(names.length)} ways to group ${label}`, autocomplete: "off", spellcheck: "false" });
        find.addEventListener("input", () => {
          const needle = find.value.trim().toLowerCase();
          let left = 0;
          for (const item of items) {
            item.hidden = Boolean(needle) && !item.textContent.toLowerCase().includes(needle);
            if (!item.hidden) left += 1;
          }
          none.hidden = left > 0;
          none.textContent = left ? "" : `Nothing matches "${find.value.trim()}".`;
        });
        pop.node.append(el("div", { class: "search-box" }, icon("search", 14), find));
        first = find;
      }
      pop.node.append(list, none);
      pop.place(first);
      // Near the window's bottom edge it opens upwards, when there is room above.
      const at = pop.node.getBoundingClientRect();
      if (at.bottom > window.innerHeight - 8 && button.getBoundingClientRect().top - at.height - 14 > 0) pop.node.classList.add("up");
    });
    cell.append(" ", el("span", { class: "split-more" }, button));
    return cell;
  }

  function metricRow(metric, words) {
    const label = metric.label || metric.name;
    const menu = actions.length ? blockMenu({
      title: label, label: `Actions: ${label}`, signal: view.signal,
      groups: [actions.map((each) => ({ label: each.label, glyph: "right", run: () => run(each, metric) }))],
    }) : null;
    // A forecast nobody described says what its method does (the server's sentence), when there is one.
    const description = String(metric.description || (metric.predicted && metric.methodNote) || "");
    const expression = String(metric.expression || "");
    const inLabel = {};
    const inDescription = {};
    const name = marked(label, words, inLabel);
    const about = marked(description, words, inDescription);
    const node = el("div", { class: "mrow", role: "row" },
      el("div", { class: "m-name", role: "rowheader" },
        bookmark(metric, { size: 16, off: "space", view }),
        formatGlyph(metric.format),
        el("div", { class: "m-main" },
          el("div", { class: "m-title" },
            pageLink(view, metricPath(view, metric.name), el("span", {}, name), { class: "metric-link" }),
            predictedTag(metric, view), certifiedBadge(metric), planBadge(metric)),
          words.length ? whyMatched(metric, inLabel.any, inDescription.any) : null),
        menu),
      el("div", { class: "m-desc", role: "cell" }, description ? el("span", { class: "clamp", title: description }, about) : null),
      el("div", { class: "m-calc", role: "cell" }, expression ? el("span", { class: "clamp", title: expression }, calcWords(expression)) : null),
      splitCell(metric, label));
    node.dataset.name = metric.name;
    node.dataset.label = label;
    // The whole row opens the metric, except its own controls and a drag that selects text.
    node.addEventListener("click", (event) => {
      if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      if (event.target.closest("a, button, input, .pop")) return;
      if (String(window.getSelection() || "")) return;
      open(node);
    });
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
      if (!view.stale() && box.getBoundingClientRect().top < 0) box.scrollIntoView({ block: "start" });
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
    if (view.stale() || !main.contains(body) || event.defaultPrevented || event.metaKey || event.ctrlKey || event.altKey) return;
    const root = main.getRootNode();
    const host = root.host || null;
    const outer = document.activeElement;
    if (outer && outer !== document.body && outer !== host && !main.contains(outer)) return; // the focus is in the host's own page
    const focus = root.activeElement || null;
    const typing = Boolean(focus && focus.matches("input, textarea, select, [contenteditable]"));
    if (event.key === "/" && !typing) {
      if (finder.hidden) return; // a small project has no search box
      event.preventDefault();
      input.focus();
      input.select();
      return;
    }
    if (focus && focus !== input && !body.contains(focus)) return; // a menu, the side list, a popover: its own keys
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
    timer = setTimeout(() => {
      const text = input.value.trim();
      if (text && !searched()) {
        // A search starts from every metric: it leaves Featured and the category it was typed in.
        fromFeatured = onFeatured(sizes.get(apiBase));
        change({ search: text, category: null, ...(fromFeatured ? { set: null } : {}) }, { replace: true });
      } else if (!text && fromFeatured) {
        fromFeatured = false;
        change({ search: null, set: null }, { replace: true });
      } else change({ search: text || null }, { replace: true });
    }, 180);
  });
  view.signal.addEventListener("abort", () => clearTimeout(timer), { once: true });

  main.replaceChildren(
    el("div", { class: "head" }, el("div", { class: "head-text" }, el("h1", {}, "Metrics"))),
    finder, chosen, box, count, said);
  await load();
}
