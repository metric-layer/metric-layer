// Words and small parts every Relationships module shares (contract Part 11, D15; boards
// P11-Relationships and P11-RelationshipStates): how a kind and a column type are written,
// the rules for names and labels as the server checks them, a sentence with its table and
// column names in the code font, the coloured notice, and the page's stylesheet.

import { el } from "../dom.js";
import { catalogStyles } from "../metrics/tiles.js";

const KINDS = { many_to_one: "many to one", one_to_many: "one to many", one_to_one: "one to one", many_to_many: "many to many" };
export const kindText = (kind) => KINDS[kind] || String(kind || "").replace(/_/g, " ");

// A warehouse type as the page writes it: varchar, bigint.
export const typeText = (type) => String(type || "").toLowerCase() || "unknown type";

// Column names are compared without regard to case: a warehouse may spell a column
// CHANNEL_NAME where the YAML says channel_name (Snowflake does).
export const sameName = (a, b) => String(a ?? "").toLowerCase() === String(b ?? "").toLowerCase();

// What a column of the map is used as, from the map's own fields: the server has already
// matched the column to its entity and dimension, whatever the case.
export const entityOf = (model, column) => (column.entity
  ? model.entities.find((each) => each.name === column.entity && sameName(each.column, column.name)) || model.entities.find((each) => each.name === column.entity) || null
  : null);
export const dimensionOf = (model, column) => (column.dimension ? model.dimensions.find((each) => each.name === column.dimension) || null : null);

export const columnName = (at) => `${at.model}.${at.column}`;
export const mono = (text, attrs = {}) => el("span", { ...attrs, class: `rel-mono${attrs.class ? ` ${attrs.class}` : ""}` }, ...[].concat(text));

// "Gross adds and Spend"; "Gross adds, Spend and 3 more".
export function someOf(list, shown = 2) {
  if (list.length <= 1) return list.join("");
  if (list.length <= shown) return `${list.slice(0, -1).join(", ")} and ${list[list.length - 1]}`;
  return `${list.slice(0, shown).join(", ")} and ${list.length - shown} more`;
}

// dbt's rule for a name (D15.4): lowercase letters, digits and _, no __.
export const NAME_RULE = "Names use lowercase letters, digits and _, and no __.";
export const nameProblem = (name) => (/^[a-z][a-z0-9_]*$/.test(name) && !name.includes("__") ? null : NAME_RULE);

// A label is plain text (D15.4): one line, 80 characters, and no template marks, because
// dbt renders Jinja inside YAML. The server checks it again when it writes.
export function labelProblem(label) {
  if (/\{\{|\{%|\{#/.test(label)) return "Labels can't contain {{ or {%.";
  if (label.length > 80 || /[\r\n]/.test(label)) return "Labels are one line, at most 80 characters.";
  return null;
}

// A column ml can write into YAML as it is; `Order Date` is one the server refuses.
export const plainColumn = (name) => /^[A-Za-z_][A-Za-z0-9_]*$/.test(name);

// "group_code" -> "Group code": the label a new dimension starts with.
export function labelFor(column) {
  const words = String(column).replace(/[_\s]+/g, " ").trim().toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

// "dim_channel_groups" -> "channel_groups": the semantic model's name a table starts with.
export function modelNameFor(table, taken = []) {
  const base = String(table).toLowerCase().replace(/^(dim|fct|fact|stg|int)_/, "").replace(/[^a-z0-9_]+/g, "_").replace(/_{2,}/g, "_").replace(/^[^a-z]+|_+$/g, "") || "model";
  let name = base;
  for (let n = 2; taken.includes(name); n += 1) name = `${base}_${n}`;
  return name;
}

// A sentence from the server, with the names it mentions in the code font. Text only:
// nothing in it is read as markup.
export function sentence(text, names = []) {
  const known = [...new Set(names.filter(Boolean))].sort((a, b) => b.length - a.length);
  const out = [];
  let rest = String(text || "");
  while (rest) {
    let at = -1;
    let found = null;
    for (const name of known) {
      const index = rest.indexOf(name);
      if (index >= 0 && (at < 0 || index < at)) {
        at = index;
        found = name;
      }
    }
    if (found === null) {
      out.push(rest);
      break;
    }
    if (at > 0) out.push(rest.slice(0, at));
    out.push(mono(found));
    rest = rest.slice(at + found.length);
  }
  return out;
}

const MARKS = {
  ok: ["M8 1.5 A6.5 6.5 0 1 0 8 14.5 A6.5 6.5 0 1 0 8 1.5", "M5 8.2 L7.2 10.4 L11 6"],
  warn: ["M8 2 L14.5 13.5 H1.5 Z M8 6.5 V9.5 M8 11.6 V11.7"],
  bad: ["M8 1.5 A6.5 6.5 0 1 0 8 14.5 A6.5 6.5 0 1 0 8 1.5", "M5.7 5.7 L10.3 10.3 M10.3 5.7 L5.7 10.3"],
};

// A coloured box: ok (green), warn (amber), bad (red), info (blue) or quiet (grey).
// The first three carry a mark as well, so the colour isn't the only sign.
export function notice(tone, ...children) {
  const mark = MARKS[tone]
    ? el("svg:svg", { width: 16, height: 16, viewBox: "0 0 16 16", "aria-hidden": "true", class: "rel-notice-mark" },
      MARKS[tone].map((d) => el("svg:path", { d, fill: "none", stroke: "currentColor", "stroke-width": 1.5, "stroke-linecap": "round", "stroke-linejoin": "round" })))
    : null;
  const node = el("div", { class: `rel-notice ${tone}` }, mark, el("div", { class: "rel-notice-text" }, children.flat(3)));
  if (tone === "bad") node.setAttribute("role", "alert");
  return node;
}

const sheets = new WeakMap();

// Links relationships.css into the root `node` lives in, once, after the catalog's sheet
// (whose FACT and DIM chips these pages use). Resolves when both have loaded.
export function relationshipStyles(node) {
  const root = node.getRootNode();
  const holder = root instanceof Document ? root.head : root;
  const linked = holder.querySelector("link[data-ml-relationships]");
  if (linked && sheets.has(linked)) return sheets.get(linked);
  const catalog = catalogStyles(node);
  const sheet = el("link", { rel: "stylesheet", href: new URL("./relationships.css", import.meta.url).href, "data-ml-relationships": "" });
  const loaded = new Promise((resolve) => {
    sheet.addEventListener("load", resolve);
    sheet.addEventListener("error", resolve);
  });
  const ready = Promise.all([catalog, loaded]);
  sheets.set(sheet, ready);
  const after = holder.querySelector("link[data-ml-catalog]");
  if (after) after.after(sheet);
  else holder.append(sheet);
  return ready;
}

export const relationshipsPath = (view, table = null) =>
  `${view.settings.basePath}/relationships${table ? `?${new URLSearchParams({ table })}` : ""}`;
