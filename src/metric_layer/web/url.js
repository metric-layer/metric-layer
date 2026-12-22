// A dashboard's view in its link (contracts.md 2.5.5):
//
//   /dashboards/growth?dates=last_10_weeks&grain=week&compare=previous_year&f.brand__name=Aurora&f.brand__name=Bolt
//
// dates, as_of, grain, compare, f.<dimension> (once per value; empty means All
// when the file's default isn't All), op.<dimension> for exclusions and blanks
// (Part 12, 12.2.5: not_in, in_blank, not_in_blank, is_null, is_not_null),
// refresh and version. What equals the file's default is left out. Parameters
// the page doesn't know (other controls' op., m., s. and w) are kept as they
// came, in their order, so a link written by a newer control survives a round
// trip. A parameter the page knows but can't use is dropped, and said.

import { defaultPick, pickFromUrl, pickToUrl, samePick, URL_OPS } from "./picks.js";

const DAY = /^\d{4}-\d{2}-\d{2}$/;
const OWN = new Set(["dates", "as_of", "grain", "compare", "refresh", "version"]);

// readUrl(query, info) -> {state, rest, dropped}
//   state: {dates, asOf, grain, compare, filters: {dimension: pick}, refresh, version};
//          null (or no entry) where the file's default applies
//   rest: [[key, value]] the page doesn't know;  dropped: sentences for a toast
export function readUrl(query, info) {
  const state = { dates: null, asOf: null, grain: null, compare: null, filters: {}, refresh: null, version: null };
  const rest = [];
  const dropped = [];
  const filters = new Map((info.filters || []).map((filter) => [filter.dimension, filter]));
  const own = (kind) => kind == null || kind === "category" || kind === "entity";
  const values = new Map();
  const ops = new Map();

  for (const [key, value] of query) {
    if (OWN.has(key)) continue;
    const filter = key.startsWith("f.") ? filters.get(key.slice(2)) : null;
    if (key.startsWith("f.") && !filter) dropped.push(`${info.title} has no filter ${key.slice(2)}; it was left out`);
    else if (filter && own(filter.kind)) values.set(filter.dimension, [...(values.get(filter.dimension) || []), value]);
    else if (key.startsWith("op.") && filters.has(key.slice(3)) && own(filters.get(key.slice(3)).kind) && URL_OPS.includes(value)) ops.set(key.slice(3), value);
    else rest.push([key, value]);
  }

  const dates = query.get("dates");
  if (dates) state.dates = dates;
  const asOf = query.get("as_of");
  if (asOf && DAY.test(asOf)) state.asOf = asOf;
  else if (asOf) dropped.push(`"${asOf}" isn't a date; showing today's view`);
  const grain = query.get("grain");
  const grains = (info.grain && info.grain.options) || [];
  if (grain && grains.includes(grain)) state.grain = grain;
  else if (grain) dropped.push(`"${grain}" isn't one of this dashboard's grains; showing the file's default`);
  const compare = query.get("compare");
  const compares = (info.compare && info.compare.options) || [];
  if (compare && compares.includes(compare)) state.compare = compare;
  else if (compare) dropped.push(`"${compare}" isn't a comparison; showing the file's default`);
  state.refresh = query.get("refresh") || null;
  state.version = query.get("version") || null;

  for (const dimension of new Set([...values.keys(), ...ops.keys()])) {
    const filter = filters.get(dimension);
    let pick = pickFromUrl(values.get(dimension) || [], ops.get(dimension) || null);
    if (filter.select === "one") {
      // One value, always: an empty or excluding link can't apply.
      if (pick.op !== "in" || (!pick.values.length && !pick.blank)) continue;
      pick = pick.values.length ? { op: "in", values: [pick.values[0]], blank: false } : pick;
    }
    state.filters[dimension] = pick;
  }
  return { state: normal(state, info), rest, dropped };
}

// The state with everything that equals the file's default taken out.
export function normal(state, info) {
  const next = { ...state, filters: {} };
  if (next.dates && info.dates && next.dates === info.dates.default && !next.asOf) next.dates = null;
  if (next.grain && info.grain && next.grain === info.grain.default) next.grain = null;
  if (next.compare && info.compare && next.compare === info.compare.default) next.compare = null;
  for (const filter of info.filters || []) {
    const pick = state.filters[filter.dimension];
    if (pick && !samePick(pick, defaultPick(filter))) next.filters[filter.dimension] = pick;
  }
  return next;
}

// writeUrl(state, info, rest) -> "?dates=…" or ""
export function writeUrl(state, info, rest = []) {
  const query = new URLSearchParams();
  if (state.dates) query.append("dates", state.dates);
  if (state.asOf) query.append("as_of", state.asOf);
  if (state.grain) query.append("grain", state.grain);
  if (state.compare) query.append("compare", state.compare);
  for (const filter of info.filters || []) {
    const pick = state.filters[filter.dimension];
    if (!pick) continue;
    const { values, op } = pickToUrl(pick);
    if (!values.length && !op) query.append(`f.${filter.dimension}`, ""); // All, where the file's default isn't
    for (const value of values) query.append(`f.${filter.dimension}`, value);
    if (op) query.append(`op.${filter.dimension}`, op);
  }
  if (state.refresh) query.append("refresh", state.refresh);
  if (state.version) query.append("version", state.version);
  for (const [key, value] of rest) query.append(key, value);
  const text = query.toString();
  return text ? `?${text}` : "";
}
