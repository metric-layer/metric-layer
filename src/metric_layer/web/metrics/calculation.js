// How it's calculated: the first card of a metric's page.
//
//   calculationCard(metric, view) -> the card, or null when the server sent no `calculation`
//                                    (an older build: the page keeps its Definition rows)
//
// `metric.calculation` is {root, metrics: {name: {label, formula, where, notes, source, …}}}
// (calculation.py). The card writes the root's formula as a sentence, "Avg order value =
// Revenue ÷ Orders". Every metric in it is a button that opens that metric's own formula in
// a panel underneath, and so on down to a column of a table, where the panel names the table
// (a link to its page) and offers the SQL that makes it (GET /models/{model}/sql, asked for
// only when someone opens it).
//
// A name the answer doesn't hold (hidden, past the server's cap) or one already open above
// (a cycle) is written as plain text, never a button that opens nothing. All text is set as
// text (dom.js), so a label can't become markup.

import { el } from "../dom.js";
import { icon } from "../icons.js";
import { copyText } from "../logs.js";
import { catalogStyles, metricPath, modelPath, pageLink } from "./tiles.js";

const BOUND = 28; // words this short stay on the line of what they lead into ("Sum of", "× (1 −")
const FOLDED_LINES = 9; // the SQL's lines shown before "Show all"
let made = 0; // for ids: a panel and the buttons that open it

const list = (value) => (Array.isArray(value) ? value : []);
const words = (value) => String(value ?? "").replace(/\s+/g, " ").trim();

// ---- the formula, as a sentence that wraps well ----

// A formula's parts in the groups that wrap together: an operator never ends a line alone,
// and a closing bracket never starts one. Each is {before, part, after} or {text}.
function grouped(parts) {
  const found = [];
  let lead = "";
  let last = null;
  parts.forEach((part, index) => {
    if (part && typeof part.text === "string") {
      let text = part.text;
      const closing = last ? text.match(/^\s*[)\]]+[,.]?/) : null;
      if (closing) {
        last.after += words(closing[0]);
        text = text.slice(closing[0].length);
      }
      const follows = parts.slice(index + 1).some((each) => each && typeof each.text !== "string");
      if (follows) lead += text;
      else if (words(text)) found.push({ text: words(text) });
      return;
    }
    if (!part || (!part.metric && part.code == null)) return;
    const before = words(lead);
    lead = "";
    if (before.length > BOUND) found.push({ text: before });
    last = { before: before.length > BOUND ? "" : before, part, after: "" };
    found.push(last);
  });
  if (words(lead)) found.push({ text: words(lead) });
  return found;
}

// "Channel is Website and refunded_amount is more than 0", SQL without plain words as code.
function conditions(where) {
  const found = [];
  list(where).forEach((each, index) => {
    if (index) found.push(" and ");
    if (each && each.code != null) found.push(el("code", { class: "calc-col" }, String(each.code)));
    else {
      // A condition that starts with a column's own name: that word is set as code.
      const text = words(each && each.text);
      const column = each && typeof each.column === "string" && each.column && text.startsWith(`${each.column} `) ? each.column : null;
      found.push(el("span", { class: "calc-cond" }, column ? [el("code", { class: "calc-col" }, column), text.slice(column.length)] : text));
    }
  });
  return found;
}

// ---- the SQL that makes a table ----

// The line the SQL starts on: after the templating that only sets values up.
function firstSqlLine(sql) {
  let at = 0;
  for (;;) {
    const rest = sql.slice(at);
    const space = rest.match(/^\s*/)[0].length;
    const head = rest.slice(space);
    const close = head.startsWith("{#") ? "#}" : /^\{%-?\s*set\b/.test(head) ? "%}" : /^\{\{-?\s*config\b/.test(head) ? "}}" : null;
    const end = close ? rest.indexOf(close, space + 2) : -1;
    if (end < 0) {
      at += space;
      break;
    }
    at += end + 2;
  }
  return at >= sql.length ? 0 : sql.slice(0, at).split("\n").length - 1;
}

function sqlLines(lines) {
  const code = el("code", {});
  lines.forEach((line, index) => {
    const comment = /^\s*--/.test(line) ? 0 : line.search(/\s--\s/);
    if (comment < 0) code.append(line);
    else code.append(line.slice(0, comment), el("span", { class: "calc-sql-comment" }, line.slice(comment)));
    if (index < lines.length - 1) code.append("\n");
  });
  return code;
}

// The folded SQL: a button, and under it the file, with Copy and "Show all N lines".
export function sqlPart(source, view) {
  const model = source.model;
  const id = `calc-sql-${++made}`;
  const box = el("div", { class: "calc-sql", id, role: "group", "aria-label": `The SQL that makes ${model}` });
  box.hidden = true;
  const button = el("button", { type: "button", class: "calc-fold", "aria-expanded": "false", "aria-controls": id },
    icon("right", 14), `The SQL that makes ${model}`);
  let asked = false;

  function draw(found) {
    const text = String(found.sql || "").replace(/\s+$/, "");
    const lines = text.split("\n");
    const start = firstSqlLine(text);
    const folds = start > 0 || lines.length - start > FOLDED_LINES + 3;
    const pre = el("pre", { class: "calc-sql-code", tabindex: "0", "aria-label": `${found.file || model}, SQL` });
    const copy = el("button", { type: "button", class: "plain small calc-sql-copy" }, icon("copy", 14), "Copy");
    copy.setAttribute("aria-label", `Copy the SQL of ${model}`);
    copy.addEventListener("click", () => copyText(copy.closest(".ml"), found.sql || text, "SQL copied."));
    const more = folds ? el("button", { type: "button", class: "plain small calc-sql-more", "aria-expanded": "false" }) : null;
    const show = (all) => {
      box.classList.toggle("cut", folds && !all);
      pre.replaceChildren(sqlLines(all || !folds ? lines : lines.slice(start)));
      pre.scrollTop = 0;
      if (more) {
        more.textContent = all ? "Show fewer lines" : `Show all ${lines.length} lines`;
        more.setAttribute("aria-expanded", String(all));
      }
    };
    if (more) more.addEventListener("click", () => show(more.getAttribute("aria-expanded") !== "true"));
    show(false);
    box.replaceChildren(pre, el("div", { class: "calc-sql-foot" },
      el("span", { class: "calc-sql-file", title: found.file || "" }, found.file || source.sqlFile || ""),
      el("span", { class: "calc-sql-buttons" }, more, copy)));
  }

  button.addEventListener("click", () => {
    const open = box.hidden;
    box.hidden = !open;
    button.setAttribute("aria-expanded", String(open));
    if (!open || asked) return;
    asked = true;
    box.replaceChildren(el("p", { class: "calc-sql-note", role: "status" }, "Reading the SQL…"));
    view.api.get(`/models/${encodeURIComponent(model)}/sql`).then(draw, (error) => {
      box.replaceChildren(el("p", { class: "calc-sql-note", role: "status" }, error && error.status === 404
        ? `This build kept no SQL for ${model}.` : `The SQL for ${model} couldn't be read. ${(error && error.message) || ""}`.trim()));
    });
  });
  return [button, box];
}

// ---- a metric's own expression, when it says more than the formula ----

const shape = (text) => String(text).replace(/\*/g, "×").replace(/\//g, "÷").replace(/-/g, "−").replace(/\s+/g, "").toLowerCase();

function saysMore(entry) {
  const written = words(entry.asWritten);
  if (!written) return false;
  const parts = list(entry.formula);
  const codes = parts.filter((part) => part && part.code != null);
  if (!parts.some((part) => part && part.metric)) return !(codes.length === 1 && words(codes[0].code) === written);
  const formula = parts.map((part) => (part.metric ? "#" : part.code != null ? String(part.code) : String(part.text ?? ""))).join("");
  return shape(written.replace(/[A-Za-z_][\w.]*(?!\w|\s*\()/g, "#")) !== shape(formula);
}

function writtenPart(entry) {
  const id = `calc-written-${++made}`;
  const box = el("div", { class: "calc-written", id }, el("pre", { tabindex: "0" }, el("code", {}, String(entry.asWritten).trim())));
  box.hidden = true;
  const button = el("button", { type: "button", class: "calc-fold", "aria-expanded": "false", "aria-controls": id }, icon("right", 14), "As written");
  button.addEventListener("click", () => {
    box.hidden = !box.hidden;
    button.setAttribute("aria-expanded", String(!box.hidden));
  });
  return [button, box];
}

// ---- one metric: its formula, what it is counted from, and its inputs' panels ----

function node(calc, name, view, above = []) {
  const entry = calc.metrics[name];
  const root = above.length === 0;
  const label = entry.label || name;
  const path = [...above, name];
  const opens = (metric) => Boolean(calc.metrics[metric]) && !path.includes(metric);
  const panels = new Map(); // an input's name -> {panel, buttons, filled}
  const children = el("div", { class: "calc-children" });
  const formula = el("p", { class: `calc-formula${root ? " big" : ""}` });

  const place = () => {
    // The notch of the first open panel points at the button that opened it.
    const first = [...panels.values()].find((each) => !each.panel.hidden);
    for (const each of panels.values()) each.panel.classList.toggle("notched", each === first);
    if (!first) return;
    const button = first.from || first.buttons[0];
    const a = button.getBoundingClientRect();
    const b = first.panel.getBoundingClientRect();
    if (b.width) first.panel.style.setProperty("--notch", `${Math.round(Math.max(18, Math.min(b.width - 18, a.left + a.width / 2 - b.left)))}px`);
  };

  function toggle(metric, button) {
    const held = panels.get(metric);
    const open = held.panel.hidden;
    if (open && !held.filled) {
      held.panel.append(node(calc, metric, view, path));
      held.filled = true;
    }
    held.panel.hidden = !open;
    held.from = button;
    for (const each of held.buttons) each.setAttribute("aria-expanded", String(open));
    place();
  }

  function operand(part) {
    if (part.code != null) return el("code", { class: "calc-col" }, String(part.code));
    const text = part.label || part.metric;
    if (!opens(part.metric)) return el("span", { class: "calc-plain" }, text);
    if (!panels.has(part.metric)) {
      const other = calc.metrics[part.metric];
      const panel = el("section", { class: "calc-sub", id: `calc-panel-${++made}`, "aria-label": `How ${other.label || part.metric} is calculated` });
      panel.hidden = true;
      panels.set(part.metric, { panel, buttons: [], filled: false, from: null });
      children.append(panel);
    }
    const held = panels.get(part.metric);
    const button = el("button", { type: "button", class: "calc-tok", "aria-expanded": "false", "aria-controls": held.panel.id,
      title: `See how ${text} is calculated` }, el("span", { class: "calc-tok-label" }, text), icon("chevron", root ? 16 : 14));
    button.dataset.metric = part.metric;
    button.addEventListener("click", () => toggle(part.metric, button));
    held.buttons.push(button);
    return button;
  }

  const items = [el("span", { class: "calc-group calc-subject" }, el("span", { class: "calc-name" }, label), "\u00a0", el("span", { class: "calc-eq" }, "="))];
  for (const group of grouped(list(entry.formula))) {
    if (group.text != null) {
      items.push(el("span", { class: "calc-text" }, group.text));
      continue;
    }
    const { part } = group;
    items.push(el("span", { class: "calc-group" },
      group.before ? [el("span", { class: `calc-op${/[([]$/.test(group.before) ? " calc-bracket" : ""}` }, group.before), /[([]$/.test(group.before) ? "" : " "] : null,
      operand(part),
      part.shift ? [" ", el("span", { class: "calc-shift" }, words(part.shift))] : null,
      list(part.where).length ? [" ", el("span", { class: "calc-own" }, "(where ", conditions(part.where), ")")] : null,
      group.after ? el("span", { class: "calc-op calc-close" }, group.after) : null));
  }
  items.forEach((item, index) => formula.append(index ? " " : "", item));
  if (list(entry.where).length) formula.append(" ", el("span", { class: "calc-where" }, "where ", conditions(entry.where)));

  const parts = [];
  if (root) parts.push(formula);
  else {
    parts.push(el("div", { class: "calc-top" }, formula,
      pageLink(view, metricPath(view, name), `Open ${label}`, { class: "catalog-link calc-open" })));
    if (entry.description) parts.push(el("p", { class: "calc-desc" }, entry.description));
  }
  const source = entry.source && typeof entry.source === "object" ? entry.source : null;
  const table = source ? source.model || source.semanticModel : null;
  if (table) {
    parts.push(el("p", { class: "calc-from" }, icon("database", 16),
      el("span", {}, entry.predicted ? "Kept in the table " : "From the table ",
        source.model ? pageLink(view, modelPath(view, source.model), source.model, { class: "catalog-link calc-table" }) : el("code", { class: "calc-col" }, table),
        source.time ? [el("span", { class: "calc-dated" }, " · dated by "), el("code", { class: "calc-col" }, String(source.time))] : null)));
  }
  const notes = list(entry.notes).filter(Boolean);
  if (notes.length) parts.push(el("ul", { class: `calc-notes${entry.predicted ? " predicted" : ""}` }, notes.map((note) => el("li", {}, String(note)))));
  const folds = [
    source && source.model && source.sqlFile ? sqlPart(source, view) : null,
    saysMore(entry) ? writtenPart(entry) : null,
  ].filter(Boolean);
  // The inputs' panels come before the folded parts, so the first one sits under the formula it opens from.
  if (panels.size) {
    parts.push(children);
    if (typeof ResizeObserver === "function") new ResizeObserver(place).observe(formula);
  }
  if (folds.length) parts.push(el("div", { class: "calc-folds" }, folds.map(([button]) => button)), ...folds.map(([, box]) => box));
  const made_ = el("div", { class: "calc-node" }, parts);
  made_.dataset.metric = name;
  return made_;
}

// The card. Hidden until catalog.css is in, so it is never drawn unstyled. `below` is one more
// line under the calculation, above its folded parts: the metric page's way back to raw data.
export function calculationCard(metric, view, { below = null } = {}) {
  const calc = metric && metric.calculation;
  if (!calc || typeof calc !== "object" || !calc.metrics || typeof calc.metrics !== "object") return null;
  const entry = calc.metrics[calc.root];
  if (!entry || !list(entry.formula).length) return null;
  const id = `calc-title-${++made}`;
  const root = node(calc, calc.root, view);
  if (below) {
    const folds = [...root.children].find((each) => each.classList.contains("calc-folds"));
    if (folds) root.insertBefore(below, folds);
    else root.append(below);
  }
  const card = el("section", { class: "card calc-card", "aria-labelledby": id },
    el("div", { class: "card-head" }, el("div", { class: "card-titles" }, el("h2", { id }, "How it's calculated"))),
    root);
  card.hidden = true;
  catalogStyles(view.main).then(() => {
    card.hidden = false;
  });
  return card;
}
