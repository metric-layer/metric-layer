// The page of one thing that holds rows, in ml dev's own frame: a fact, a dimension, another
// table, a step, a seed, a raw table or a model (a prediction made in Python, a forecast). A table
// of the project is at /models/{name} (../models/card.js asks for its columns and calls this); a
// raw table and a model have no page elsewhere, so theirs is Lineage with them in focus
// (/relationships?focus=source.shop.orders, page.js).
//
// Top to bottom, the same for every kind:
//
//   what it is      its tile in its kind's colour, its name, its kind, Predicted when it is, what
//                   the project says of it, and a line of facts: where it is in the warehouse, how
//                   it is kept, its rows, the file that makes it (a press opens it, or copies its path)
//   where it sits   the line of stops with this thing in the middle: how much is behind it and how
//                   much is built on it; each number opens the list, nearest first (parts.js's strip)
//   How it's made   a sentence, `name = input + input + 3 more`, the shortest way back to the raw
//                   data in one line, and the SQL, folded
//   shelves         Counted from it (metrics), Group by (the tables it joins), Groups the numbers of
//                   (the tables that join it), Built from it (tables), Shown on (dashboards)
//   What's in it    its columns, grouped by what each is for: the key, links to other tables, dates,
//                   what metrics count, what you group by, and the rest
//   folded          Joins (column to column, and the way to edit them), What a change reaches,
//                   Where it lives (the warehouse, its files, tags), then what other modules add
//                   (registerModelSection)

import { el, steadily } from "../dom.js";
import { plural } from "../format.js";
import { icon } from "../icons.js";
import { copyText } from "../logs.js";
import { toast } from "../toast.js";
import { sqlPart } from "../metrics/calculation.js";
import { drawn, num, pageLink } from "../metrics/tiles.js";
import { dataTitle } from "../pages/data.js";
import { metricsUsing } from "../models/columns.js";
import { kindOf } from "../models/types.js";
import { GROUPS, built, byBuilt, children, groupOf, inputs, isData, isTable, joinsIn, joinsOut, kindWord, label, reach, soft, systemOf, tablesPath, tidy, what } from "./graph.js";
import { filterBox, has, scard, shelf, short, some, strip, thing, thingRows, tile, wayback } from "./parts.js";

const MADE = { incremental: "A table, added to on each run", view: "A view", table: "A table, rebuilt on each run", ephemeral: "Worked out on the way, never stored",
  seed: "Loaded from a CSV file", snapshot: "A snapshot, kept on each run", materialized_view: "A view the warehouse keeps up to date" };
const KINDS = { many_to_one: "many to one", one_to_many: "one to many", one_to_one: "one to one", many_to_many: "many to many" };
const kindText = (kind) => KINDS[kind] || String(kind || "").replace(/_/g, " ");
const list = (value) => (Array.isArray(value) ? value : []);
const sameName = (a, b) => String(a ?? "").toLowerCase() === String(b ?? "").toLowerCase();
const bare = (text) => String(text ?? "").toLowerCase().replace(/[^a-z0-9]+/g, "");
// "warehouse"."main"."dim_channels" as people say it: warehouse.main.dim_channels.
const said = (relation) => String(relation || "").replace(/"([^"]+)"/g, "$1");
let made = 0;

// ---- a file: its name; a press opens it where ml dev can, else copies its path ----
function fileChip(view, path, says, open = null) {
  const name = String(path).split("/").pop();
  const can = Boolean(open && view.features.openFile);
  const button = el("button", { type: "button", class: "thing-file", title: `${says}: ${path}${can ? "" : " (press to copy the path)"}` }, icon("file", 13), el("span", {}, name));
  button.setAttribute("aria-label", `${says}: ${path}. ${can ? "Open the file" : "Copy the path"}`);
  button.addEventListener("click", async () => {
    const root = button.closest(".ml");
    if (!can) {
      copyText(root, String(path), "Path copied.");
      return;
    }
    try {
      await open();
    } catch (error) {
      if (error.code === "aborted") return;
      if (error.path) copyText(root, error.path, "No editor opened it. Path copied.");
      else toast(root, error.message);
    }
  });
  return button;
}

// ---- a row that opens, as a metric's page folds its rows ----
function fold(title, summary, body, page) {
  const id = `thing-fold-${++made}`;
  const content = el("div", { class: "fold-body", id, role: "region", "aria-label": title });
  content.hidden = true;
  const head = el("button", { type: "button", class: "fold-head", "aria-expanded": "false", "aria-controls": id },
    el("span", { class: "fold-title" }, title), el("span", { class: "fold-sum" }, summary), icon("chevron", 16));
  let filled = false;
  const node = el("div", { class: "fold" }, el("h2", { class: "fold-heading" }, head), content);
  head.addEventListener("click", () => {
    const open = content.hidden;
    steadily(node, page, () => {
      if (open && !filled) {
        filled = true;
        content.append(...[body()].flat(3).filter(Boolean));
      }
      content.hidden = !open;
      head.setAttribute("aria-expanded", String(open));
    }, head);
  });
  return node;
}

// ---- How it's made: the sentence ----
function madeLine(view, graph, node, page) {
  const group = groupOf(node);
  const from = inputs(graph, node.id);
  const line = el("p", { class: "made-line" });
  const subject = () => el("span", { class: "made-subject" }, soft(label(node)));
  const word = (text) => el("span", { class: "made-op" }, text);
  if (group === "source") {
    line.append(subject(), word("comes in as it is from"), el("span", { class: "made-code" }, systemOf(node)));
    return line;
  }
  if (!from.length) {
    line.append(subject(), word(group === "seed" ? "is a CSV file kept in the project" : "is where this part of the project starts"));
    return line;
  }
  const draw = (all) => {
    const shown = all ? from : from.slice(0, 4);
    const more = from.length > shown.length ? el("button", { type: "button", class: "made-more" }, `+ ${num(from.length - shown.length)} more`) : null;
    if (more) {
      more.setAttribute("aria-label", `${num(from.length - shown.length)} more inputs: show them`);
      more.addEventListener("click", () => {
        steadily(line, page, () => draw(true));
        line.querySelectorAll("a")[shown.length]?.focus({ preventScroll: true });
      });
    }
    line.replaceChildren(...[subject(), word("="), ...shown.flatMap((each, at) => [at ? word("+") : null, thing(view, each, { boxed: true })]), more].filter(Boolean));
  };
  draw(false);
  return line;
}

// ---- What's in it: the columns, grouped by what each is for ----
function columnsCard(view, graph, node, model, page) {
  const columns = list(model && model.columns);
  const card = el("section", { class: "card cols-card", "aria-label": "What's in it" });
  const title = el("div", { class: "card-titles" }, el("h2", {}, "What's in it"));
  if (!columns.length) {
    card.append(el("div", { class: "card-head" }, title), el("p", { class: "cols-none" }, node.kind === "source" ? "Raw data comes in as it is: its columns aren't described in the project."
      : groupOf(node) === "predicted" ? "What it writes is read by the tables built on it." : "Its columns aren't known yet. Run ml build."));
    return card;
  }
  const entities = list(model.entities);
  const dimensions = list(model.dimensions);
  const defined = list(model.metricsDefined);
  const out = list(model.links && model.links.out);
  const entityOf = (column) => (column.entity ? entities.find((each) => each.name === column.entity && sameName(each.column, column.name)) || entities.find((each) => each.name === column.entity) || { name: column.entity, type: "primary" } : null);
  const dimensionOf = (column) => {
    if (!column.dimension) return null;
    const name = String(column.dimension);
    return dimensions.find((each) => each.name === name) || dimensions.find((each) => String(each.name).endsWith(`__${name}`)) || { name, label: null, type: null };
  };
  // The tables a column points to: the joins the graph holds from it, the one its name says first
  // (customer_id: customers before customer_orders); else the table its entity belongs to.
  const targets = (column) => {
    const stem = bare(String(column.name).replace(/_(id|key|slug|code|sk)$/i, ""));
    const near = (each) => (bare(each.name) === stem || bare(each.name) === `${stem}s` ? 0 : stem && bare(each.name).includes(stem) ? 1 : 2);
    const joined = joinsOut(graph, node.id).filter((each) => sameName(each.column, column.name)).map((each) => graph.nodes.get(each.to)).filter(Boolean);
    if (joined.length) return [...new Set(joined)].sort((a, b) => near(a) - near(b) || String(a.name).length - String(b.name).length);
    const entity = entityOf(column);
    if (!entity || entity.type !== "foreign") return [];
    const name = (out.find((each) => each.entity === entity.name) || {}).to;
    return [name ? ["model", "seed", "snapshot"].map((kind) => graph.nodes.get(`${kind}.${name}`)).find(Boolean) || { name } : { name: entity.name }];
  };
  const counted = new Map(columns.map((column) => [column.name, metricsUsing(defined, column.name)]).filter(([, users]) => users.length));
  const dated = (column) => (dimensionOf(column) || {}).type === "time" || ["clock", "calendar"].includes(kindOf(column.type).glyph);
  const groups = [
    ["Key", (column) => { const entity = entityOf(column); return Boolean(entity && entity.type !== "foreign"); }],
    ["Links to other tables", (column) => Boolean(targets(column).length)],
    ["Dates", dated],
    ["Counted by metrics", (column) => counted.has(column.name)],
    ["Group by", (column) => Boolean(column.dimension)],
    ["Everything else", () => true],
  ];
  const placed = new Set();
  const sorted = groups.map(([name, test]) => [name, columns.filter((column) => !placed.has(column.name) && test(column) && placed.add(column.name))]).filter(([, found]) => found.length);
  const typeWord = (column) => (column.type ? el("span", { class: "col-word", title: kindOf(column.type).says || "" }, String(column.type).toLowerCase().replace(/^timestamp with time zone$/, "timestamptz")) : null);
  const row = (column, group) => {
    const entity = entityOf(column);
    const to = targets(column);
    const users = counted.get(column.name) || [];
    const others = (names) => el("span", { class: "col-more", title: names.join(", ") }, `+${names.length}`);
    const dimension = dimensionOf(column);
    const glyph = entity && entity.type !== "foreign" ? "key" : kindOf(column.type).glyph || (dated(column) ? "calendar" : null);
    const says = column.description || (dimension && dimension.label && bare(dimension.label) !== bare(column.name) ? `Group by ${dimension.label}` : "");
    const metric = (each) => {
      const found = graph.nodes.get(`metric.${each.name}`);
      return found ? thing(view, found, { size: 18 }) : el("span", {}, each.label || each.name);
    };
    // What it is for: the table it links to, and the metrics that count it (a column can be both).
    const linked = to.length ? [el("span", { class: "sr" }, "Links to "), icon("arrow", 12), to[0].id ? thing(view, to[0], { size: 18 }) : el("span", {}, to[0].name),
      to.length > 1 ? others(to.slice(1).map((each) => each.name)) : null] : [];
    const most = to.length ? 1 : 2;
    const used = users.length ? [el("span", { class: "sr" }, to.length ? ", counted by " : "Counted by "), ...users.slice(0, most).map(metric),
      users.length > most ? others(users.slice(most).map((each) => each.label || each.name)) : null] : [];
    return el("li", { class: "col-row" },
      el("span", { class: "col-type", ...(glyph === "key" ? { title: "The column that names one row" } : kindOf(column.type).says ? { title: kindOf(column.type).says } : {}) }, glyph ? icon(glyph, 14) : null),
      el("span", { class: "col-name", title: column.name }, column.name),
      el("span", { class: "col-says", ...(says ? { title: says } : {}) }, says),
      el("span", { class: `col-use${to.length || users.length ? " is-link" : ""}` }, to.length || users.length ? [...linked, ...used] : typeWord(column)));
  };
  const body = el("div", {});
  let want = "";
  const opened = new Set();
  const draw = () => {
    const parts = sorted.map(([name, found]) => {
      const hits = want ? found.filter((column) => has(column.name, want) || has(column.description, want)) : found;
      if (!hits.length) return null;
      const limit = want || opened.has(name) || hits.length <= 8 ? hits.length : 6;
      const more = limit < hits.length ? el("button", { type: "button", class: "lin-more" }, `Show all ${num(hits.length)}`) : null;
      if (more) {
        more.setAttribute("aria-label", `Show all ${num(hits.length)}: ${name}`);
        more.addEventListener("click", () => {
          opened.add(name);
          steadily(body, page, draw);
        });
      }
      return el("div", { class: "cols-group" }, el("h3", { class: "cols-title" }, name, el("small", {}, num(hits.length))),
        el("ul", { class: "cols-list" }, hits.slice(0, limit).map((column) => row(column, name))), more);
    }).filter(Boolean);
    body.replaceChildren(...(parts.length ? parts : [el("p", { class: "cols-none" }, `No column matches "${want}".`)]));
  };
  const filter = columns.length > 12 ? filterBox(`Find in ${num(columns.length)} columns`, (text) => {
    want = text;
    steadily(body, page, draw);
  }) : el("span", { class: "cols-count" }, plural(columns.length, "column"));
  card.append(el("div", { class: "card-head" }, title, filter), body);
  draw();
  return card;
}

// ---- the shelves: what it connects to ----
function shelves(view, graph, node, page) {
  const kids = children(graph, node.id).map((id) => graph.nodes.get(id));
  const metrics = byBuilt(graph, kids.filter((each) => each.kind === "metric"));
  const tables = byBuilt(graph, kids.filter(isData));
  const out = joinsOut(graph, node.id);
  const into = joinsIn(graph, node.id);
  const boards = reach(graph, node.id, "down").map((id) => graph.nodes.get(id)).filter((each) => each.kind === "dashboard");
  const by = (link) => [el("span", { class: "mono" }, `by ${link.column}`)];
  const found = [
    shelf(page, "Counted from it", plural(metrics.length, "metric"), metrics, (each) => scard(view, graph, each, [built(graph, each.id) ? el("span", {}, `${num(built(graph, each.id))} made from it`) : null].filter(Boolean))),
    shelf(page, "Group by", `${plural(out.length, "table")} it joins, so its numbers can be grouped by them`, out, (link) => scard(view, graph, graph.nodes.get(link.to), by(link)),
      { named: (link) => `${label(graph.nodes.get(link.to))} ${link.column}` }),
    shelf(page, "Groups the numbers of", `${plural(into.length, "table")} that ${into.length === 1 ? "joins" : "join"} it`, byBuilt(graph, [...new Set(into.map((link) => link.from))].map((id) => graph.nodes.get(id))), (each) => scard(view, graph, each)),
    shelf(page, "Built from it", plural(tables.length, "table"), tables, (each) => scard(view, graph, each)),
    shelf(page, "Shown on", plural(boards.length, "dashboard"), boards, (each) => scard(view, graph, each)),
  ].filter(Boolean);
  return found.length ? el("div", { class: "shelves" }, found) : null;
}

// ---- the folded rows ----
function folds(view, graph, node, model, page, why = "") {
  const { basePath } = view.settings;
  const group = groupOf(node);
  const out = joinsOut(graph, node.id);
  const into = joinsIn(graph, node.id);
  const parts = [];

  // Joins, column to column, and the way to change them (the forms stay a page away).
  const canEdit = Boolean(view.writes && isTable(node) && ["fact", "dimension", "other"].includes(group));
  if (out.length || into.length || canEdit) {
    const names = [...out.map((link) => label(graph.nodes.get(link.to))), ...into.map((link) => label(graph.nodes.get(link.from)))];
    parts.push(fold("Joins", names.length ? `${some([...new Set(names)])} · column to column` : "It joins no other table yet", () => {
      const row = (link, other, text) => el("li", { class: "thing-row is-join" }, thing(view, other), el("span", { class: "thing-why mono" }, text), el("span", { class: "thing-right" }, kindText(link.kind)));
      const edit = canEdit ? pageLink(view, `${basePath}/relationships?edit=1&table=${encodeURIComponent(node.name)}`, "Edit links", { class: "plain small" }) : null;
      return [
        out.length || into.length ? el("ul", { class: "thing-rows" },
          out.map((link) => row(link, graph.nodes.get(link.to), `${link.column} → ${link.key}`)),
          into.map((link) => row(link, graph.nodes.get(link.from), `${link.column} → ${link.key} here`))) : el("p", { class: "thing-none" }, "It joins no other table, and none joins it."),
        edit ? el("div", { class: "fold-tools" }, edit) : null,
      ];
    }, page));
  }

  // A dimension feeds nothing, yet a change to it reaches every table that joins to it: the tables
  // that join to this thing, or to anything built from it, and what those carry.
  const within = new Set([node.id, ...reach(graph, node.id, "down")]);
  const joined = [...new Set([...within].flatMap((each) => joinsIn(graph, each).map((link) => link.from)))].filter((each) => !within.has(each));
  if (joined.length) {
    const past = new Set(joined.flatMap((each) => reach(graph, each, "down")).filter((each) => !within.has(each)));
    const of = (kind) => [...past].filter((each) => graph.nodes.get(each).kind === kind).length;
    const carried = of("metric") ? `, with ${plural(of("metric"), "metric")}${of("dashboard") ? ` on ${plural(of("dashboard"), "dashboard")}` : ""}` : "";
    const down = within.size - 1;
    const says = `${down ? `${plural(down, "thing")} ${down === 1 ? "is" : "are"} built from it` : "Nothing is built from it"} · ${plural(joined.length, "table")} ${joined.length === 1 ? "joins" : "join"} to ${down ? "that" : "it"}${carried}`;
    parts.push(fold("What a change reaches", says, () => [
      el("p", { class: "reach-says" }, `A change to ${label(node)} reaches what is built from it (the line above counts those), and the tables that join to it or to something built from it${carried}.`),
      thingRows(view, graph, byBuilt(graph, joined.map((each) => graph.nodes.get(each))), { right: () => "joins to it", page }),
    ], page));
  }

  // Where it lives: the warehouse, its files, and the small print.
  const api = () => view.client(view.signal);
  const file = model ? model.file || model.sqlFile : node.file;
  const relation = (model && model.relation) || node.relation || null;
  const defined = list(model && model.metricsDefined);
  const rows = [
    relation ? ["In the warehouse", el("span", { class: "mono" }, said(relation))] : null,
    file ? [group === "seed" ? "Loaded from" : group === "source" ? "Named in" : "Made by", fileChip(view, file, group === "seed" ? "The CSV file it is loaded from" : group === "source" ? "The file that names it" : "The file that makes it",
      model ? () => api().post(`/models/${encodeURIComponent(model.name)}/open`, {}) : null)] : null,
    model && model.yamlFile ? ["Described in", [fileChip(view, model.yamlFile, "The file that describes it", () => api().post(`/models/${encodeURIComponent(model.name)}/open`, { file: "yaml" })),
      model.semanticModel ? el("span", { class: "muted" }, `as the semantic model ${model.semanticModel}`) : null]] : null,
    model && model.madeBy ? ["Predicted by", fileChip(view, model.madeBy, "The Python file that predicts it", defined[0] ? () => api().post("/open", { made: defined[0].name }) : null)] : null,
    // A table Links can set up says so; a seed, a step or a raw table has nothing to set up.
    model && !model.semanticModel && group === "other" && model.resourceType === "model" && !model.yamlFile
      ? ["Metrics", ["Not set up for metrics. ", pageLink(view, `${basePath}/relationships?edit=1`, "Set it up", { class: "catalog-link" })]] : null,
    // Why it is a fact, a dimension or neither: the rule that labelled it.
    why && ["fact", "dimension", "other"].includes(group) ? ["Kind", `${GROUPS[group].one}: ${why}`] : null,
    model && list(model.tags).length ? ["Tags", list(model.tags).map((tag) => el("span", { class: "chip" }, tag))] : null,
    model && model.group ? ["Group", String(model.group)] : null,
  ].filter(Boolean);
  if (rows.length) {
    parts.push(fold("Where it lives", [relation ? said(relation) : null, file].filter(Boolean).join(" · ") || "In the project",
      () => el("dl", { class: "lives" }, rows.map(([name, value]) => el("div", {}, el("dt", {}, name), el("dd", {}, value)))), page));
  }
  return parts.length ? el("section", { class: "card more-card", "aria-label": `More about ${label(node)}` }, parts) : null;
}

// drawThing(main, view, graph, node, {model, sections, path})
//   model      the answer of GET /models/{name}, for a table of the project; null for the rest
//   sections   what other modules add to a table's page (registerModelSection)
//   path       the tab of Data this page belongs to, for the window's title
//   why        why a table is a fact, a dimension or neither ("because its semantic model holds metrics")
export function drawThing(main, view, graph, node, { model = null, sections = [], path = "/models", why = "" } = {}) {
  const group = groupOf(node);
  dataTitle(view, path, label(node));
  const written = String((model && model.description) || node.description || "");
  const description = tidy(written);
  // All of it keeps the paragraphs and lists the project wrote, without the Markdown marks around
  // them; a line that only goes on with a sentence (it starts in small letters) joins the one before.
  const whole = written.replace(/\*\*|__|`/g, "").replace(/^#+\s*/gm, "").replace(/[ \t]+/g, " ").replace(/ ?\n ?/g, "\n").replace(/\n{3,}/g, "\n\n")
    .replace(/([^\n])\n(?=[a-z(])/g, "$1 ").trim();
  const rowsAbout = model && typeof model.rowsAbout === "number" ? model.rowsAbout : typeof node.rows === "number" ? node.rows : null;
  const materialized = model ? model.materialized : node.materialized;
  const relation = (model && model.relation) || node.relation || null;
  const file = model ? model.file || model.sqlFile : node.file;
  const predicted = Boolean(node.predicted || group === "predicted" || (model && model.madeBy));

  // What the project says of it: two lines, and the rest on request.
  const lede = el("p", { class: `thing-what${description ? " clamp" : ""}` }, description || what(node) || GROUPS[group].says);
  const all = el("button", { type: "button", class: "thing-what-more", "aria-expanded": "false" }, "Show all of it");
  all.hidden = true;
  all.addEventListener("click", () => {
    const open = lede.classList.contains("clamp");
    // Opened, the words stay where they start and the button goes down with their end; closed,
    // the button stays under the finger, so the reader isn't left further down the page.
    steadily(lede.parentNode, main, () => {
      lede.classList.toggle("clamp", !open);
      lede.classList.toggle("is-whole", open);
      lede.textContent = open ? whole : description;
      all.textContent = open ? "Show less" : "Show all of it";
      all.setAttribute("aria-expanded", String(open));
    }, open ? lede : all);
  });

  const head = el("header", { class: "thing-head" },
    el("nav", { class: "crumbs", "aria-label": "Breadcrumb" },
      pageLink(view, tablesPath(view), "Data"), icon("right", 12), pageLink(view, tablesPath(view), "Tables"), icon("right", 12),
      pageLink(view, tablesPath(view, { role: group }), GROUPS[group].many)),
    el("div", { class: "thing-hero" }, tile(node, 44, true), el("div", { class: "thing-hero-text" },
      el("h1", {}, el("span", { class: "metric-title" }, soft(label(node))), el("span", { class: "kind-pill", title: GROUPS[group].says }, kindWord(node)),
        predicted ? el("span", { class: "forecast-tag", title: model && model.madeBy ? `Predicted by ${model.madeBy}` : "Made by a prediction" }, "Predicted") : null),
      lede, all)),
    el("p", { class: "thing-facts" }, [
        relation ? el("span", { class: "mono", title: "Where it is in the warehouse" }, soft(said(relation))) : null,
        MADE[materialized] ? el("span", {}, MADE[materialized]) : group === "seed" ? el("span", {}, MADE.seed) : null,
        rowsAbout !== null ? el("span", {}, `About ${short(rowsAbout)} ${rowsAbout === 1 ? "row" : "rows"}`) : null,
        file ? fileChip(view, file, group === "seed" ? "The CSV file it is loaded from" : group === "source" ? "The file that names it" : group === "predicted" ? "The file that predicts it" : "The file that makes it",
          model ? () => view.client(view.signal).post(`/models/${encodeURIComponent(model.name)}/open`, {}) : null) : null,
    ].filter(Boolean)));

  const sql = model && model.resourceType !== "seed" && (model.file || model.sqlFile) ? sqlPart({ model: model.name, sqlFile: model.sqlFile || model.file }, view) : null;
  const madeCard = el("section", { class: "card made-card", "aria-label": "How it's made" },
    el("div", { class: "card-head" }, el("div", { class: "card-titles" }, el("h2", {}, "How it's made"))),
    madeLine(view, graph, node, main), wayback(view, graph, node, main),
    sql ? el("div", { class: "calc-node" }, el("div", { class: "calc-folds" }, sql[0]), sql[1]) : null);

  const rest = model ? sections.filter((section) => section.name !== "joins").map((section) => drawn(section.render, model, view)).filter(Boolean) : [];
  main.replaceChildren(el("div", { class: "lin thing-page" }, ...[
    head,
    strip(view, graph, node, main),
    madeCard,
    shelves(view, graph, node, main) || el("div", { class: "shelves" }),
    columnsCard(view, graph, node, model, main),
    folds(view, graph, node, model, main, why),
    rest.length ? el("div", { class: "model-sections thing-sections" }, rest) : null,
  ].filter(Boolean)));
  // "Show all of it" only when the description is cut.
  if (description && lede.scrollHeight > lede.clientHeight + 2) all.hidden = false;
  else if (description) lede.classList.remove("clamp");
}
