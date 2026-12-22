// What is picked in one filter, in one shape for the control, the link and the
// request (contracts.md 2.4.4; Part 12, 12.2.5):
//
//   {op: "in" | "not_in", values: ["Social"], blank: false}
//
// "in" keeps the ticked values and "not_in" drops them. `blank` is the (blank)
// item: ticked with "in" it keeps rows with no value too; with "not_in" it drops
// them too (excluding values alone keeps blank rows). Nothing ticked is All.

import { BLANK } from "./format.js";

export const ALL = Object.freeze({ op: "in", values: Object.freeze([]), blank: false });
export const MAX_PICKS = 200;
export const UNUSABLE = "Values with {{ or {% can't be used as filters.";

const list = (value) => (value == null || value === "" ? [] : [].concat(value).map(String));

// The file's own setting for a filter (describe's `default`, `exclude`, `blank`).
export function defaultPick(filter) {
  return { op: filter.exclude ? "not_in" : "in", values: list(filter.default), blank: Boolean(filter.blank) };
}

export const isAll = (pick) => !pick.values.length && !pick.blank;

export function samePick(a, b) {
  if (isAll(a) && isAll(b)) return true;
  return a.op === b.op && a.blank === b.blank && a.values.length === b.values.length
    && [...a.values].sort().every((value, index) => value === [...b.values].sort()[index]);
}

export const canExclude = (filter) => filter.select !== "one" && Array.isArray(filter.ops) && filter.ops.includes("not_in");

// What the filter's button says (12.2.5): "Social, Paid Search", "not Owned",
// "all but 2", "Aurora or blank", "blank only", "no blanks", "not Social, no blanks".
export function pickText(pick) {
  const { values, blank } = pick;
  const n = values.length;
  if (pick.op === "not_in") {
    if (!n) return blank ? "no blanks" : "All";
    const dropped = n === 1 ? `not ${values[0]}` : `all but ${n}`;
    return blank ? `${dropped}, no blanks` : dropped;
  }
  if (!n) return blank ? "blank only" : "All";
  const named = n <= 2 ? values.join(", ") : `${n} selected`;
  return blank ? `${named} or blank` : named;
}

// A pick as a block request carries it. A plain list is the form every ml
// accepts; the operator forms are Part 11's D13 (12.2.5's table).
export function pickRequest(pick) {
  const { values, blank } = pick;
  if (pick.op === "not_in") {
    if (!values.length) return blank ? { op: "is_not_null" } : [];
    return blank ? { op: "not_in", values, blank: true } : { op: "not_in", values };
  }
  if (!values.length) return blank ? { op: "is_null" } : [];
  return blank ? { op: "in", values, blank: true } : values;
}

// The link's spelling: f.<dim>=value for each value, and op.<dim> for anything
// but a plain include.
export function pickToUrl(pick) {
  const { values, blank } = pick;
  let op = null;
  if (pick.op === "not_in") op = !values.length ? (blank ? "is_not_null" : null) : blank ? "not_in_blank" : "not_in";
  else if (blank) op = values.length ? "in_blank" : "is_null";
  return { values, op };
}

export const URL_OPS = ["in_blank", "not_in_blank", "not_in", "is_null", "is_not_null"];

export function pickFromUrl(values, op) {
  const found = values.filter((value) => value !== "");
  if (op === "is_null") return { op: "in", values: [], blank: true };
  if (op === "is_not_null") return { op: "not_in", values: [], blank: true };
  if (op === "in_blank") return { op: "in", values: found, blank: true };
  if (op === "not_in_blank") return { op: "not_in", values: found, blank: true };
  if (op === "not_in") return { op: "not_in", values: found, blank: false };
  return { op: "in", values: found, blank: false };
}

export const valueText = (value) => (value == null || value === "" ? BLANK : String(value));
