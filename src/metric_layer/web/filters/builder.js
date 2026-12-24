// The AND/OR builder and + Filter (contract Part 11, D13.1 and D13.3; Part 12, 12.2.5
// and 12.2.7; boards P11-FilterBuilder, P11-Filters and P11-GrainsFiltersPhone). One
// tree editor, shared: the Metrics page's explorer opens it as Advanced
// (explore-advanced.js), and a dashboard's + Filter adds one condition at a time to
// the same kind of tree, joined to the others by "and". There is no other.
//
// A tree is D13.3's request form, the one JSON shape everywhere:
//
//   {"all": [{"dimension": "channel__name", "op": "not_in", "values": ["TikTok"]},
//            {"any": [{"dimension": "order__amount", "op": ">=", "values": [250]}, …]}]}
//
// at most 3 groups deep and 20 conditions, 200 values in one condition. A link carries
// it as w=<base64url of that JSON>, at most 2 KB; a request carries it as `where`.
//
// A value condition uses P1-page's category control (controls/filters.js: search,
// Include | Exclude, Select all, Clear and (blank)); a number uses the range control
// (number.js); a yes-or-no dimension is "is yes" or "is no". Which one a dimension
// gets comes from its type (GET /values/{dimension}?stats=true). Dimensions are picked
// in P1-page's grouped picker (controls/dimpicker.js).

import { el } from "../dom.js";
import { BLANK } from "../format.js";
import { icon } from "../icons.js";
import { ALL, isAll, MAX_PICKS, pickText, UNUSABLE } from "../picks.js";
import { attachTip } from "../tooltip.js";
import { dimPicker } from "../controls/dimpicker.js";
import { filterControl } from "../controls/filters.js";
import { openPopover } from "../controls/popover.js";
import { textTip } from "../controls/switches.js";
import { booleanControl, booleanLeaf } from "./boolean.js";
import { byLabel, isCount, readMetricValue } from "./metric.js";
import {
  canonical, checkNumbers, isAllNumber, jsonNumber, NOT_A_NUMBER, NUMBER_TEXT, numberControl, numberInputs, numberLeaf,
  numberOptions, numberPick, opMenu, removeButton, shownNumber, statsFor,
} from "./number.js";

export const LIMITS = { depth: 3, conditions: 20, values: MAX_PICKS, link: 2048 };
// The board's sentences for the limits, and the page's own for a condition not yet whole.
export const DEEP = "Groups can be three levels deep.";
export const FULL = "A filter can hold 20 conditions.";
export const MANY = "A condition can hold 200 values.";
export const UNFINISHED = "Pick at least one value, or remove this condition.";
export const NO_DIMENSION = "Pick a dimension, or remove this condition.";
export const NO_NUMBER = "Type a number, or remove this condition.";
export const LONG_LINK = "These conditions don't fit in the link, which holds 2 KB of them. Remove one, or pick fewer values.";
export const SHAPE = "The link's added filters couldn't be read.";
// The server's sentence (filters.PLUS_FILTER_METRIC): a dashboard's metric conditions come from its file.
export const ONLY_DIMENSIONS = "+ Filter adds conditions on dimensions. A metric condition comes from the dashboard's file.";

const NAME = /^[a-z_][a-z0-9_]*$/; // planner.DIMENSION_NAME
const JINJA = /\{\{|\{%|\{#|\}\}|%\}|#\}/; // a value holding one can't be a filter (Part 12, 12.2.5)
const RANGE = ["between", ">=", "<=", ">", "<", "=", "!="];
const TESTS = [">=", "<=", ">", "<", "top", "bottom"];
const TEXT_CHOICES = [
  { value: "in", label: "is" },
  { value: "not_in", label: "is not" },
  { separator: true },
  { value: "is_null", label: "is blank" },
  { value: "is_not_null", label: "isn't blank" },
];
const YES_NO = [{ value: "true", label: "is yes" }, { value: "false", label: "is no" }];
const NUMBER_WORDS = { ">=": "at least", "<=": "at most", ">": "more than", "<": "less than" };

function fail(text) {
  throw new Error(text);
}
const has = (node, key) => Object.prototype.hasOwnProperty.call(node, key);
const capitalFirst = (text) => String(text).charAt(0).toUpperCase() + String(text).slice(1);
// "Channel group" -> "channel group"; "ID" and "Channel Group", a name in capitals, stay (the engine's rule).
const lowerFirst = (text) => (/^.\p{Lu}|\s\p{Lu}/u.test(text) ? String(text) : String(text).charAt(0).toLowerCase() + String(text).slice(1));

// ---- trees ----

export const isGroup = (node) => Boolean(node) && typeof node === "object" && !Array.isArray(node) && (has(node, "any") || has(node, "all"));
export const groupKind = (node) => (has(node, "any") ? "any" : "all");
export const itemsOf = (node) => node[groupKind(node)];
export const countConditions = (node) => (!node ? 0 : isGroup(node) ? itemsOf(node).reduce((n, item) => n + countConditions(item), 0) : 1);
export const levels = (node) => (isGroup(node) ? 1 + Math.max(0, ...itemsOf(node).map(levels)) : 0);

// A tree a link or a tool gave, checked as the server checks it (filters.tree), in its
// request form: groups at most 3 deep, 20 conditions, 200 values in one condition,
// numbers the server can read, no value holding a template delimiter. `names`, when
// given, are the dimensions the page can filter; `metrics: false` (a dashboard's
// + Filter) refuses metric conditions. Throws an Error with the sentence.
export function checkTree(given, { names = null, metrics = true } = {}) {
  let count = 0;
  const walk = (node, depth) => {
    if (!node || typeof node !== "object" || Array.isArray(node)) fail(SHAPE);
    const kinds = ["any", "all"].filter((key) => has(node, key));
    if (kinds.length) {
      if (kinds.length > 1 || Object.keys(node).length !== 1) fail(SHAPE);
      if (depth > LIMITS.depth) fail(DEEP);
      const items = node[kinds[0]];
      if (!Array.isArray(items) || !items.length) fail(SHAPE);
      return { [kinds[0]]: items.map((item) => walk(item, depth + 1)) };
    }
    count += 1;
    if (count > LIMITS.conditions) fail(FULL);
    if (has(node, "metric") && !metrics) fail(ONLY_DIMENSIONS);
    return has(node, "metric") ? metricCondition(node) : condition(node, names);
  };
  const found = walk(given, 1);
  return isGroup(found) ? found : { all: [found] };
}

function numberIn(value) {
  if (value == null) return null;
  const text = typeof value === "number" ? (Number.isFinite(value) ? String(value) : "") : typeof value === "string" ? value : "";
  if (!NUMBER_TEXT.test(text)) fail(NOT_A_NUMBER);
  return canonical(text);
}

function condition(node, names) {
  if (Object.keys(node).some((key) => !["dimension", "op", "values", "blank"].includes(key))) fail(SHAPE);
  const { dimension } = node;
  if (typeof dimension !== "string" || dimension.length > 250 || !NAME.test(dimension)) fail(SHAPE);
  if (names && !names.has(dimension)) fail(`${dimension} can't be filtered here.`);
  const op = node.op ?? "in";
  const blank = node.blank ?? false;
  const values = node.values ?? [];
  if (typeof blank !== "boolean" || !Array.isArray(values)) fail(SHAPE);
  if (op === "in" || op === "not_in") {
    if (!values.every((value) => typeof value === "string" || (typeof value === "number" && Number.isFinite(value)))) fail(SHAPE);
    const texts = values.map(String);
    if (!texts.length) fail(blank ? SHAPE : UNFINISHED);
    if (texts.length > LIMITS.values) fail(MANY);
    if (texts.some((text) => JINJA.test(text))) fail(UNUSABLE);
    return blank ? { dimension, op, values: texts, blank: true } : { dimension, op, values: texts };
  }
  if (blank) fail(SHAPE);
  if (op === "is_null" || op === "is_not_null") {
    if (values.length) fail(SHAPE);
    return { dimension, op };
  }
  if ((op === "=" || op === "!=") && values.length === 1 && typeof values[0] === "boolean") return { dimension, op, values: [values[0]] };
  if (!RANGE.includes(op)) fail(SHAPE);
  const read = values.map(numberIn);
  if (op === "between") {
    if (read.length !== 2 || read.every((value) => value == null)) fail(SHAPE);
    if (read[0] != null && read[1] != null && Number(read[0]) > Number(read[1])) fail(SHAPE);
  } else if (read.length !== 1 || read[0] == null) {
    fail(SHAPE);
  }
  return { dimension, op, values: read.map(jsonNumber) };
}

function metricCondition(node) {
  if (Object.keys(node).some((key) => !["metric", "by", "op", "values"].includes(key))) fail(SHAPE);
  const { metric, by, op } = node;
  if (typeof metric !== "string" || !NAME.test(metric) || typeof by !== "string" || !NAME.test(by) || !TESTS.includes(op)) fail(SHAPE);
  if (!Array.isArray(node.values) || node.values.length !== 1) fail(SHAPE);
  const value = node.values[0];
  const found = isCount(op) ? readMetricValue(op, typeof value === "number" ? String(value) : value) : { value: numberIn(value) };
  if (found.error || found.value == null) fail(found.error || SHAPE);
  return { metric, by, op, values: [jsonNumber(found.value)] };
}

// The link's w=: base64url (no padding) of the tree's JSON, read as UTF-8.
export function encodeTree(tree) {
  let binary = "";
  for (const byte of new TextEncoder().encode(JSON.stringify(tree))) binary += String.fromCharCode(byte);
  return btoa(binary).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

export function decodeTree(text) {
  if (typeof text !== "string" || !/^[A-Za-z0-9_-]+$/.test(text)) fail(SHAPE);
  try {
    const padded = text.replace(/-/g, "+").replace(/_/g, "/") + "===".slice(0, (4 - (text.length % 4)) % 4);
    const bytes = Uint8Array.from(atob(padded), (char) => char.charCodeAt(0));
    return JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
  } catch (_) {
    return fail(SHAPE);
  }
}

export const fitsLink = (tree) => !tree || encodeTree(tree).length <= LIMITS.link;

// ---- one condition ----

// A category pick (picks.js's shape) as a condition, and back. Nothing ticked is null.
export function leafFromPick(dimension, pick) {
  const values = [...pick.values];
  if (pick.op === "not_in") {
    if (!values.length) return pick.blank ? { dimension, op: "is_not_null" } : null;
    return pick.blank ? { dimension, op: "not_in", values, blank: true } : { dimension, op: "not_in", values };
  }
  if (!values.length) return pick.blank ? { dimension, op: "is_null" } : null;
  return pick.blank ? { dimension, op: "in", values, blank: true } : { dimension, op: "in", values };
}

export function pickFromLeaf(leaf) {
  if (leaf.op === "is_null") return { op: "in", values: [], blank: true };
  if (leaf.op === "is_not_null") return { op: "not_in", values: [], blank: true };
  return { op: leaf.op === "not_in" ? "not_in" : "in", values: (leaf.values || []).map(String), blank: Boolean(leaf.blank) };
}

const numberFromLeaf = (leaf) => numberPick(leaf.op, (leaf.values || []).map((value) => (value == null ? null : canonical(String(value)))));

// What a condition is: text (in, not_in, blank), number, boolean, metric, or a group.
// A boolean with != is kept as it came ("fixed"): the builder offers is yes and is no.
export function leafKind(leaf) {
  if (isGroup(leaf)) return "group";
  if (has(leaf, "metric")) return "metric";
  if ((leaf.op === "=" || leaf.op === "!=") && typeof (leaf.values || [])[0] === "boolean") return leaf.op === "=" ? "boolean" : "fixed";
  return RANGE.includes(leaf.op) ? "number" : "text";
}

// ---- labels ----

const LEARNED = new Map(); // dimension -> label, from the pickers and GET /dimensions
const KINDS = new Map(); // dimension -> category | entity

export function humanize(name) {
  const words = String(name).replace(/__/g, " ").replace(/_/g, " ").trim();
  return words.charAt(0).toUpperCase() + words.slice(1);
}

// labelBook({dimensions: [{dimension | name, label, kind}], metric(name)}) ->
// {of(name), kind(name), by(name), metric(name), learn(dimension)}: describe's labels
// first, then what the pickers taught, then the name in words.
export function labelBook({ dimensions = [], metric = (name) => name } = {}) {
  const own = new Map();
  const kinds = new Map();
  for (const each of dimensions || []) {
    const name = each && (each.dimension || each.name);
    if (typeof name !== "string") continue;
    if (each.label) own.set(name, String(each.label));
    if (each.kind === "category" || each.kind === "entity") kinds.set(name, each.kind);
  }
  const of = (name) => own.get(name) || LEARNED.get(name) || humanize(name);
  return {
    of,
    kind: (name) => kinds.get(name) || KINDS.get(name) || (String(name).includes("__") ? "category" : "entity"),
    by: (name) => (String(name).includes("__") ? of(name) : byLabel(name)),
    metric,
    learn(dimension) {
      if (!dimension || typeof dimension.name !== "string") return;
      if (dimension.label) LEARNED.set(dimension.name, String(dimension.label));
      if (dimension.kind === "category" || dimension.kind === "entity") KINDS.set(dimension.name, dimension.kind);
    },
  };
}

// The labels of every dimension of some metrics (GET /dimensions, mode any), learned once per page.
const ASKED = new WeakMap();
export function learnLabels(ctx, metrics) {
  const names = [...new Set(metrics || [])].filter(Boolean);
  if (!names.length) return Promise.resolve();
  const key = ctx.signal || ASKED;
  let asked = ASKED.get(key);
  if (!asked) {
    asked = new Map();
    ASKED.set(key, asked);
  }
  const id = names.join(",");
  if (!asked.has(id)) {
    asked.set(id, ctx.api.get(`/dimensions?metrics=${names.map(encodeURIComponent).join(",")}&mode=any`).then((found) => {
      for (const group of (found && found.groups) || []) {
        for (const dimension of group.dimensions || []) {
          if (!LEARNED.has(dimension.name) && dimension.label) LEARNED.set(dimension.name, String(dimension.label));
          if (dimension.kind === "category" || dimension.kind === "entity") KINDS.set(dimension.name, dimension.kind);
        }
      }
    }, () => {}));
  }
  return asked.get(id);
}

// text, number or boolean, from the dimension's statistics; text when they can't be read.
export function typeOf(ctx, dimension) {
  return statsFor(ctx, dimension).then((found) => (found && (found.type === "number" || found.type === "boolean") ? found.type : "text"), () => "text");
}

// ---- the sentence a tree reads as (board P11-FilterBuilder, "The sentence it reads as") ----

const orList = (names) => (names.length <= 1 ? names.join("") : `${names.slice(0, -1).join(", ")} or ${names[names.length - 1]}`);
const shown = (value) => (value == null ? null : typeof value === "number" ? shownNumber(value) : NUMBER_TEXT.test(String(value)) ? shownNumber(String(value)) : String(value));

// One condition in words: "channel group is Social or Paid Search", "order amount is
// between 100 and 500", "brand is in the top 10 by Spend". lower: labels in lower case.
export function leafPhrase(leaf, labels, { lower = true } = {}) {
  if (isGroup(leaf)) return groupPhrase(leaf, labels, { lower, nested: true });
  if (has(leaf, "metric")) {
    const by = lower ? lowerFirst(labels.by(leaf.by)) : labels.by(leaf.by);
    const metric = labels.metric(leaf.metric);
    const value = shown(leaf.values[0]);
    return isCount(leaf.op) ? `${by} is in the ${leaf.op} ${value} by ${metric}` : `${by} is one with ${metric} of ${NUMBER_WORDS[leaf.op]} ${value}`;
  }
  const label = labels.of(leaf.dimension);
  const name = lower ? lowerFirst(label) : label;
  const values = (leaf.values || []).map((value) => (typeof value === "string" ? (value === "" ? "blank" : value) : shown(value)));
  const first = values[0];
  const yesNo = typeof (leaf.values || [])[0] === "boolean" ? (leaf.values[0] ? "yes" : "no") : null;
  switch (leaf.op) {
    case "is_null": return `${name} is blank`;
    case "is_not_null": return `${name} isn't blank`;
    case "in": return `${name} is ${orList([...values, ...(leaf.blank ? ["blank"] : [])])}`;
    case "not_in": return `${name} is not ${orList(values)}${leaf.blank ? " and isn't blank" : ""}`;
    case "between":
      if (values[0] != null && values[1] != null) return `${name} is between ${values[0]} and ${values[1]}`;
      return values[0] != null ? `${name} is at least ${values[0]}` : `${name} is at most ${values[1]}`;
    case "=": return `${name} is ${yesNo ?? first}`;
    case "!=": return `${name} is not ${yesNo ?? first}`;
    default: return `${name} is ${NUMBER_WORDS[leaf.op] || leaf.op} ${first}`;
  }
}

// A condition whose own words hold "or" or "and": then its group's parts take commas.
function compound(item) {
  if (isGroup(item)) return true;
  if (has(item, "metric")) return false;
  if (item.op === "in") return (item.values || []).length + (item.blank ? 1 : 0) > 1;
  if (item.op === "not_in") return (item.values || []).length > 1 || Boolean(item.blank);
  return item.op === "between" && item.values[0] != null && item.values[1] != null;
}

// Match all joins with "and", Match any with "or"; a group inside another starts with
// "both" (all) or "either" (any). Three parts or more, or a part that has its own "and"
// or "or", are joined with commas.
export function groupPhrase(group, labels, { lower = true, nested = false } = {}) {
  const kind = groupKind(group);
  const items = itemsOf(group);
  const parts = items.map((item) => leafPhrase(item, labels, { lower }));
  if (parts.length === 1) return parts[0];
  const joiner = kind === "all" ? "and" : "or";
  const body = parts.join(parts.length > 2 || items.some(compound) ? `, ${joiner} ` : ` ${joiner} `);
  return nested ? `${kind === "all" ? "both" : "either"} ${body}` : body;
}

export const readsAs = (tree, labels) => (tree ? `where ${groupPhrase(isGroup(tree) ? tree : { all: [tree] }, labels)}` : "");

// "4 conditions, any of" (the explorer's button); "1 condition".
export function summary(tree) {
  if (!tree) return null;
  const n = countConditions(tree);
  return n === 1 ? "1 condition" : `${n} conditions, ${groupKind(isGroup(tree) ? tree : { all: [] })} of`;
}

// A segment's "what is inside": its top group's items, each in words with the labels as
// they are ("Channel group is Social"; "Brand is Aurora and Channel is not TikTok").
export function insideList(tree, labels) {
  const group = isGroup(tree) ? tree : { all: [tree] };
  const items = itemsOf(group).map((item) => {
    if (!isGroup(item)) return el("li", {}, capitalFirst(leafPhrase(item, labels, { lower: false })));
    const joiner = groupKind(item) === "all" ? "and" : "or";
    const parts = itemsOf(item).map((each) => capitalFirst(leafPhrase(each, labels, { lower: false })));
    return el("li", {}, parts.flatMap((part, at) => (at ? [el("span", { class: "joiner" }, ` ${joiner} `), part] : [part])));
  });
  return { kind: groupKind(group), items };
}

// ---- P1-page's category control, as a chip and in a builder row ----

const categoryFilter = (dimension, label, kind) => ({
  dimension, label, kind: kind === "entity" ? "entity" : "category", select: "many", default: [], values: [],
  blank: false, exclude: false, truncated: false, ops: ["in", "not_in", "is_null", "is_not_null"],
});

function reasonTip(text) {
  const tip = textTip(text);
  tip.classList.add("ml-filter-tip");
  return tip;
}

// A control as + Filter's chip: its label in the button ("Channel: not TikTok") rather
// than above it, and a remove button.
function asChip(control, { label, words, text, onRemove }) {
  control.classList.add("added-control");
  control.querySelector(".control-label")?.setAttribute("aria-hidden", "true");
  const button = control.querySelector(".trigger");
  button.classList.add("added-chip");
  button.querySelector(".trigger-text").textContent = text;
  button.setAttribute("aria-label", `${label}: ${words}`);
  button.querySelector("svg")?.remove();
  const row = el("div", { class: "chip-row" });
  button.replaceWith(row);
  row.append(button, removeButton(label, words, onRemove));
  control.open = () => button.click();
  return control;
}

function categoryChip(ctx, { dimension, label, kind, pick, onApply, onRemove }) {
  const words = pickText(pick);
  const control = filterControl(ctx, { filter: categoryFilter(dimension, label, kind), pick, onApply });
  return asChip(control, { label, words, text: isAll(pick) ? label : `${label}: ${words}`, onRemove });
}

// The value box of a builder row: the values ticked ("Aurora, Bolt", "3 selected"), or "Pick values".
function rowWords(pick) {
  const names = [...pick.values.map((value) => (value === "" ? BLANK : value)), ...(pick.blank ? [BLANK] : [])];
  if (!names.length) return null;
  return names.length <= 2 ? names.join(", ") : `${names.length} selected`;
}

function categoryValue(ctx, { dimension, label, kind, pick, onApply }) {
  const control = filterControl(ctx, { filter: categoryFilter(dimension, label, kind), pick, onApply });
  control.classList.add("builder-value");
  const words = rowWords(pick) || "Pick values";
  control.querySelector(".trigger-text").textContent = words;
  control.querySelector(".trigger").setAttribute("aria-label", `${label}: ${words}`);
  return control;
}

function staticChip(words, onRemove) {
  return el("div", { class: "control added-control" },
    el("span", { class: "control-label", "aria-hidden": "true" }, "Filter"),
    el("div", { class: "chip-row" },
      el("span", { class: "trigger added-chip added-static" }, el("span", { class: "trigger-text" }, words)),
      removeButton("Filter", words, onRemove)));
}

// ---- + Filter (D13.1; board P11-Filters, "+ Filter: a condition on any dimension") ----

// plusFilter(ctx, options) -> a node whose children sit in the row of controls
//   metrics     the dashboard's metrics, for the dimension picker
//   tree        the conditions added so far (the link's w=), or null
//   labels      a labelBook
//   onChange(tree | null, {focus})   a condition was added, changed or removed
//   say(text)   tells the person something (a toast)
export function plusFilter(ctx, { metrics, tree, labels, onChange, say }) {
  const items = !tree ? [] : isGroup(tree) && groupKind(tree) === "all" ? [...itemsOf(tree)] : [tree];
  const node = el("div", { class: "plus-filter" });
  const commit = (next, how = {}) => {
    const found = !next.length ? null : next.length === 1 && isGroup(next[0]) ? next[0] : { all: next };
    if (found && countConditions(found) > LIMITS.conditions) {
      say(FULL);
      return false;
    }
    if (found && levels(found) > LIMITS.depth) { // a condition beside a link's three-level group
      say(DEEP);
      return false;
    }
    if (!fitsLink(found)) {
      say(LONG_LINK);
      return false;
    }
    onChange(found, how);
    return true;
  };

  const chips = items.map((item, at) => {
    const kind = leafKind(item);
    const remove = () => commit(items.filter((_, index) => index !== at), { focus: "add" });
    const replace = (leaf, how = {}) => commit(leaf ? items.map((each, index) => (index === at ? leaf : each)) : items.filter((_, index) => index !== at),
      { focus: how.outside ? null : leaf ? at : "add" });
    let control;
    if (kind === "text" || kind === "number" || kind === "boolean") {
      const dimension = item.dimension;
      const label = labels.of(dimension);
      if (kind === "text") {
        control = categoryChip(ctx, { dimension, label, kind: labels.kind(dimension), pick: pickFromLeaf(item), onRemove: remove,
          onApply: (pick, how) => replace(leafFromPick(dimension, pick), how) });
      } else if (kind === "number") {
        control = numberControl(ctx, { label, dimension, pick: numberFromLeaf(item), chip: true, onRemove: remove,
          onApply: (pick, how) => replace(numberLeaf(dimension, pick), how) });
      } else {
        control = booleanControl(ctx, { label, dimension, value: String(item.values[0]), chip: true, onRemove: remove,
          onChange: (value) => replace(booleanLeaf(dimension, value)) });
      }
    } else {
      control = staticChip(capitalFirst(leafPhrase(item, labels)), remove);
    }
    control.dataset.at = String(at);
    return control;
  });

  const add = dimPicker(ctx, {
    label: "Filter", metrics, text: "Filter", kinds: ["category", "entity"], some: metrics.length > 1, metricLabel: labels.metric,
    className: "control-plus", onPick: (dimension) => start(dimension),
  });
  const trigger = add.querySelector(".trigger");
  add.querySelector(".control-label")?.setAttribute("aria-hidden", "true");
  trigger.querySelector("svg")?.remove();
  trigger.prepend(icon("plus", 14));
  trigger.setAttribute("aria-label", "+ Filter: add a condition on any dimension");
  if (countConditions(tree) >= LIMITS.conditions) {
    trigger.setAttribute("aria-disabled", "true");
    trigger.append(el("span", { class: "sr" }, `. ${FULL}`));
    attachTip(trigger, () => reasonTip(FULL));
    add.addEventListener("click", (event) => {
      if (!event.target.closest(".trigger")) return;
      event.stopPropagation(); // the picker doesn't open
      trigger.focus();
    }, true);
  }

  // A dimension was picked: its control opens at once, as a chip waiting for its values.
  // Applied with something picked, the condition joins the tree; closed with nothing, it goes.
  function start(dimension) {
    if (!dimension) return;
    labels.learn(dimension);
    const name = dimension.name;
    const label = dimension.label || labels.of(name);
    typeOf(ctx, name).then((type) => {
      if (!node.isConnected) return;
      let added = false;
      let pending = null;
      const drop = () => {
        pending?.remove();
        trigger.focus({ preventScroll: true });
      };
      const done = (leaf, how) => {
        if (leaf) added = commit([...items, leaf], { focus: how && how.outside ? null : items.length });
      };
      if (type === "number") {
        pending = numberControl(ctx, { label, dimension: name, pick: numberPick("between"), chip: true, onRemove: drop,
          onApply: (pick, how) => done(numberLeaf(name, pick), how) });
      } else if (type === "boolean") {
        pending = booleanControl(ctx, { label, dimension: name, value: null, chip: true, onRemove: drop,
          onChange: (value) => done(booleanLeaf(name, value)) });
      } else {
        pending = categoryChip(ctx, { dimension: name, label, kind: dimension.kind, pick: { ...ALL, values: [] }, onRemove: drop,
          onApply: (pick, how) => done(leafFromPick(name, pick), how) });
      }
      pending.classList.add("pending");
      node.insertBefore(pending, add);
      const opener = pending.querySelector(".trigger");
      const watch = new MutationObserver(() => {
        if (opener.getAttribute("aria-expanded") !== "false") return;
        watch.disconnect();
        queueMicrotask(() => {
          if (!added && pending.isConnected) drop();
        });
      });
      watch.observe(opener, { attributes: true, attributeFilter: ["aria-expanded"] });
      pending.open();
    });
  }

  node.append(...chips, add);
  return node;
}

// ---- the AND/OR builder (board P11-FilterBuilder) ----

let serial = 0;

function toDraft(node) {
  if (isGroup(node)) return { type: "group", key: ++serial, match: groupKind(node), items: itemsOf(node).map(toDraft) };
  const base = { type: "condition", key: ++serial, dimension: node.dimension };
  switch (leafKind(node)) {
    case "boolean": return { ...base, vtype: "boolean", value: String(node.values[0]) };
    case "number": return { ...base, vtype: "number", op: node.op, texts: node.values.map((value) => (value == null ? "" : String(value))) };
    case "text": return { ...base, vtype: "text", pick: pickFromLeaf(node) };
    default: return { type: "fixed", key: ++serial, leaf: node };
  }
}

const newCondition = () => ({ type: "condition", key: ++serial, dimension: null, vtype: null });

// A condition of the draft as a request's condition, or what keeps it from being one.
function draftLeaf(item) {
  if (item.type === "fixed") return { leaf: item.leaf };
  if (!item.dimension) return { problem: NO_DIMENSION };
  if (!item.vtype) return { problem: null }; // its type is on its way
  if (item.vtype === "boolean") return { leaf: booleanLeaf(item.dimension, item.value || "true") };
  if (item.vtype === "number") {
    const found = checkNumbers(item.op, item.texts || []);
    if (found.error) return { problem: found.error, bad: found.bad, typing: true };
    return isAllNumber(found.pick) ? { problem: NO_NUMBER, bad: [0, 1] } : { leaf: numberLeaf(item.dimension, found.pick) };
  }
  const leaf = leafFromPick(item.dimension, item.pick || ALL);
  return leaf ? { leaf } : { problem: UNFINISHED };
}

function draftTree(group, problems) {
  const items = [];
  for (const item of group.items) {
    if (item.type === "group") {
      const inner = draftTree(item, problems);
      if (inner) items.push(inner);
      continue;
    }
    const found = draftLeaf(item);
    if (found.leaf) items.push(found.leaf);
    else problems.set(item, found);
  }
  return items.length ? { [group.match]: items } : null;
}

const draftCount = (group) => group.items.reduce((n, item) => n + (item.type === "group" ? draftCount(item) : 1), 0);
const draftLevels = (group) => 1 + Math.max(0, ...group.items.filter((item) => item.type === "group").map(draftLevels));
const prune = (group) => {
  group.items = group.items.filter((item) => item.type !== "group" || (prune(item), item.items.length > 0));
};

// openBuilder(ctx, anchor, {tree, metrics, labels, onDone(tree | null, {outside})}) -> the popover
// Done applies once every condition is whole; × applies too, or closes when one isn't;
// Escape changes nothing; a press outside applies, and leaves it open while one isn't.
export function openBuilder(ctx, anchor, { tree, metrics, labels, onDone }) {
  const draft = tree ? toDraft(isGroup(tree) ? tree : { all: [tree] }) : { type: "group", key: ++serial, match: "all", items: [] };
  const rows = new Map(); // condition -> {row, line, inputs}
  const tips = [];
  let after = null;
  const pop = openPopover(anchor, {
    label: "Filters", className: "builder-pop", signal: ctx.signal,
    onOutside: () => finish({ outside: true }),
    onEscape: () => close(),
  });
  // A press in the builder that leaves a number (whose problem line then shows) redraws once
  // it is released: a line appearing under a press can scroll the page (the browser's scroll
  // anchoring), and the release would land beside the button pressed, which then does nothing.
  const pressed = new AbortController();
  ctx.signal?.addEventListener("abort", () => pressed.abort(), { once: true });
  let pressing = false;
  let held = null;
  const release = () => {
    if (!pressing) return;
    pressing = false;
    const run = held;
    held = null;
    if (run) setTimeout(run, 0); // after the click this release makes
  };
  pop.node.addEventListener("pointerdown", () => { pressing = true; }, { capture: true, signal: pressed.signal });
  for (const type of ["pointerup", "pointercancel"]) document.addEventListener(type, release, { capture: true, signal: pressed.signal });
  const whenFree = (run) => {
    if (pressing) held = run;
    else run();
  };
  const body = el("div", { class: "builder-body" });
  const reads = el("p", { class: "builder-reads" });
  const long = el("p", { class: "builder-problem builder-long" }, icon("warning", 14), el("span", {}, LONG_LINK));
  const counts = el("span", { class: "builder-counts" });
  const done = el("button", { type: "button", class: "primary", onclick: () => finish() }, "Done");
  pop.node.append(
    el("div", { class: "builder-head" }, el("h2", {}, "Filters"),
      el("button", { type: "button", class: "icon-button", "aria-label": "Close", onclick: () => finish({ close: true }) }, icon("x", 16))),
    el("div", { class: "builder-scroll" }, body, reads, long),
    el("div", { class: "pop-foot builder-foot" }, counts, done));

  function close(options) {
    for (const hide of tips.splice(0)) hide();
    pressed.abort();
    pop.close(options);
  }
  function state() {
    const problems = new Map();
    const found = draftTree(draft, problems);
    return { tree: found, problems, complete: problems.size === 0, fits: fitsLink(found) };
  }
  function finish({ outside = false, close: closing = false } = {}) {
    const { tree: found, complete, fits } = state();
    if (!complete || !fits) {
      if (closing) close();
      return;
    }
    close({ focus: !outside });
    onDone(found, { outside });
  }
  pop.finish = finish;

  function refresh() {
    const { tree: found, problems, complete, fits } = state();
    reads.replaceChildren(el("span", { class: "builder-reads-label" }, "Reads as: "), readsAs(found, labels));
    reads.hidden = !found;
    long.hidden = fits;
    counts.textContent = `${draftCount(draft)} of ${LIMITS.conditions} conditions · ${draftLevels(draft)} of ${LIMITS.depth} levels`;
    done.disabled = !complete || !fits;
    for (const [item, parts] of rows) {
      const problem = problems.get(item);
      // A number being typed is judged once its input is left.
      const typing = problem && problem.typing && parts.inputs && parts.inputs.inputs().includes(parts.row.getRootNode().activeElement);
      const text = problem && problem.problem && !typing ? problem.problem : null;
      parts.line.replaceChildren(...(text ? [icon("warning", 14), el("span", {}, text)] : []));
      parts.line.hidden = !text;
      parts.row.classList.toggle("no-dimension", text === NO_DIMENSION);
      parts.row.classList.toggle("no-values", text === UNFINISHED);
      parts.inputs?.mark(text && problem.bad ? problem.bad : []);
    }
  }

  function draw() {
    for (const hide of tips.splice(0)) hide();
    rows.clear();
    body.replaceChildren(groupNode(draft, 1, null));
    refresh();
    const run = after;
    after = null;
    run?.();
  }

  // Draws one condition again, the rest staying as they are (a press outside a popover
  // lands on the control it was meant for).
  function drawRow(item) {
    const old = rows.get(item);
    if (!old) return draw();
    rows.delete(item);
    old.wrap.replaceWith(conditionNode(item, old.group));
    refresh();
    const run = after;
    after = null;
    run?.();
    return undefined;
  }

  const find = (item, selector) => body.querySelector(`[data-key="${item.key}"] ${selector}`);

  function addButton(word, reason, onClick) {
    const button = el("button", { type: "button", class: "plus-button" }, icon("plus", 14), el("span", { class: "sr" }, "Add a "), word);
    if (reason) {
      button.setAttribute("aria-disabled", "true");
      button.append(el("span", { class: "sr" }, `. ${reason}`));
      tips.push(attachTip(button, () => reasonTip(reason)));
      button.addEventListener("click", () => button.focus()); // a tap shows the reason
    } else {
      button.addEventListener("click", onClick);
    }
    return button;
  }

  function groupNode(group, depth, parent) {
    const n = draftCount(draft);
    const box = el("div", { class: `builder-group${depth > 1 ? " nested" : ""}`, role: "group", "aria-label": depth === 1 ? "Conditions" : `Group, level ${depth}` });
    box.dataset.key = String(group.key);
    const segs = ["all", "any"].map((match) => {
      const on = group.match === match;
      const seg = el("button", { type: "button", class: `seg${on ? " on" : ""}`, "aria-pressed": String(on) }, match === "all" ? "Match all" : "Match any");
      seg.addEventListener("click", () => {
        if (group.match === match) return;
        group.match = match;
        after = () => body.querySelector(`[data-key="${group.key}"] > .builder-match .seg.on`)?.focus();
        draw();
      });
      return seg;
    });
    box.append(el("div", { class: "builder-match" },
      el("div", { class: "segmented", role: "group", "aria-label": depth === 1 ? "Match" : `Match, level ${depth}` }, segs),
      el("span", { class: "builder-of" }, "of these"),
      depth > 1 ? el("button", { type: "button", class: "icon-button builder-remove", "aria-label": "Remove this group", onclick: () => remove(parent, group) }, icon("x", 16)) : null));
    for (const item of group.items) box.append(item.type === "group" ? groupNode(item, depth + 1, group) : conditionNode(item, group));
    if (depth === 1 && !group.items.length) box.append(el("p", { class: "builder-empty" }, "No conditions yet."));
    const add = (made) => {
      group.items.push(made);
      const fresh = made.type === "group" ? made.items[0] : made;
      after = () => find(fresh, ".builder-dimension .trigger")?.click();
      draw();
    };
    box.append(el("div", { class: "builder-adds" },
      addButton("Condition", n >= LIMITS.conditions ? FULL : null, () => add(newCondition())),
      addButton("Group", depth >= LIMITS.depth ? DEEP : n >= LIMITS.conditions ? FULL : null,
        () => add({ type: "group", key: ++serial, match: "all", items: [newCondition()] }))));
    return box;
  }

  function remove(group, item) {
    group.items.splice(group.items.indexOf(item), 1);
    prune(draft);
    after = () => {
      const still = body.querySelector(`[data-key="${group.key}"] > .builder-adds .plus-button`);
      (still || body.querySelector(".builder-adds .plus-button"))?.focus();
    };
    draw();
  }

  function pickDimension(item, dimension) {
    if (!dimension) return;
    labels.learn(dimension);
    if (dimension.name === item.dimension) return;
    Object.assign(item, { dimension: dimension.name, vtype: null, pick: null, op: null, texts: [], value: null });
    drawRow(item);
    typeOf(ctx, dimension.name).then((type) => {
      if (item.dimension !== dimension.name || !pop.isOpen()) return;
      item.vtype = type;
      if (type === "text") item.pick = { ...ALL, values: [] };
      else if (type === "number") Object.assign(item, { op: "between", texts: ["", ""] });
      else item.value = "true";
      after = () => {
        if (type === "text") find(item, ".builder-value .trigger")?.click();
        else if (type === "number") find(item, ".number-input")?.focus();
        else find(item, ".builder-op .trigger")?.focus();
      };
      drawRow(item);
    });
  }

  function conditionNode(item, group) {
    const row = el("div", { class: "builder-row" });
    const line = el("div", { class: "builder-problem" });
    line.hidden = true;
    const wrap = el("div", { class: "builder-condition" }, row, line);
    wrap.dataset.key = String(item.key);
    const removal = el("button", { type: "button", class: "icon-button builder-remove", "aria-label": "Remove this condition", onclick: () => remove(group, item) }, icon("x", 16));
    if (item.type === "fixed") {
      row.classList.add("fixed");
      row.append(el("div", { class: "builder-fixed" }, capitalFirst(leafPhrase(item.leaf, labels, { lower: false }))), removal);
      rows.set(item, { row, line, wrap, group });
      return wrap;
    }
    const label = item.dimension ? labels.of(item.dimension) : null;
    const parts = [dimPicker(ctx, {
      label: "Dimension", metrics, value: item.dimension, text: label || "Pick a dimension", kinds: ["category", "entity"],
      some: metrics.length > 1, metricLabel: labels.metric, className: "builder-dimension",
      onPick: (dimension) => pickDimension(item, dimension),
    })];
    let inputs = null;
    if (item.vtype === "text") {
      const pick = item.pick || { ...ALL, values: [] };
      const blankOnly = !pick.values.length && pick.blank;
      const op = blankOnly ? (pick.op === "not_in" ? "is_not_null" : "is_null") : pick.op;
      parts.push(opMenu({
        label: `${label}, how`, options: TEXT_CHOICES, value: op, signal: ctx.signal, className: "builder-op",
        onChange: (next) => {
          if (next === "is_null") item.pick = { op: "in", values: [], blank: true };
          else if (next === "is_not_null") item.pick = { op: "not_in", values: [], blank: true };
          else item.pick = { op: next, values: [...pick.values], blank: blankOnly ? false : pick.blank };
          after = () => find(item, next === "in" || next === "not_in" ? ".builder-value .trigger" : ".builder-op .trigger")?.focus();
          drawRow(item);
        },
      }).node);
      if (op === "in" || op === "not_in") {
        parts.push(categoryValue(ctx, {
          dimension: item.dimension, label, kind: labels.kind(item.dimension), pick,
          onApply: (next, how = {}) => {
            item.pick = next;
            if (!how.outside) after = () => find(item, ".builder-value .trigger, .builder-op .trigger")?.focus();
            drawRow(item);
          },
        }));
      }
    } else if (item.vtype === "number") {
      inputs = numberInputs({
        label, pick: numberPick(item.op, item.texts),
        onInput: () => {
          item.texts = inputs.texts();
          refresh();
        },
        onBlur: () => whenFree(refresh),
        onEnter: () => finish(),
      });
      parts.push(opMenu({
        label: `${label}, how`, options: numberOptions(), value: item.op, signal: ctx.signal, className: "builder-op",
        onChange: (next) => {
          item.op = next;
          inputs.setOp(next);
          item.texts = inputs.texts();
          refresh();
          inputs.focus();
        },
      }).node, el("div", { class: "builder-value builder-numbers" }, inputs.node));
    } else if (item.vtype === "boolean") {
      parts.push(opMenu({
        label: `${label}, how`, options: YES_NO, value: item.value || "true", signal: ctx.signal, className: "builder-op",
        onChange: (next) => {
          item.value = next;
          refresh();
        },
      }).node);
    } else if (item.dimension) {
      parts.push(el("span", { class: "builder-op builder-wait", "aria-hidden": "true" }, "…"));
    }
    row.append(...parts, removal);
    rows.set(item, { row, line, inputs, wrap, group });
    return wrap;
  }

  draw();
  pop.place(body.querySelector(".builder-match .seg.on"));
  return pop;
}
