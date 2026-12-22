// Comparisons on charts (contract Part 11, D12): the comparison range as a dashed,
// lighter line on lines, areas and columns, and a tick at each bar's previous value.
//
// The server sends what to draw (comparisons.py, D12.4), so the page does no date
// arithmetic here: a series {key: "gross_adds@previous", of: "gross_adds", compare:
// true, label: "Gross adds · previous 10 weeks"}; on each row the partner period's
// value ("gross_adds@previous"), the change ("gross_adds@change") and the partner
// period itself ("@previous"); and the block's `compare` with the comparison range's
// partial periods. A bar's rows carry `previous` and `change`.
//
// - A compared series is a dashed line in its metric's own colour, lighter, on the
//   metric's axis. The page draws every series of the payload and lists it in the
//   legend, where clicking hides or isolates it by its key; this overlay draws the
//   compared ones again in their own style, under the metric's line. A partner period
//   that is partial (a week the comparison range cuts short) gets an open marker.
// - A bar gets a dashed tick at its previous value, named by the comparison
//   ("Previous 10 weeks") in the row's tooltip, for screen readers and in the key
//   under the bars.
// - Changes are neutral ink: never green or red (2.4.3).
//
// compareNotes() and barChange() say a comparison in words, for a tooltip or a
// bar's label: "Week of 14 Dec: 41,020 (5 of 7 days) · previous: week of 5 Oct,
// 39,400 (5 of 7 days) · ↗ 4.1%". They return text, which the page puts in text
// nodes, so a name from the data never becomes markup.

import { display, lineSeries } from "../chartopts.js";
import { mix } from "../colors.js";
import { changeText, fmt, periodName } from "../format.js";
import { registerOverlay } from "../registry.js";

const GHOST = "\u0000partial"; // timechart.js's second series of a line, for partial periods
const PREVIOUS = "@previous";
const CHANGE = "@change";
const ARROWS = { up: "\u2197", down: "\u2198", flat: "\u2192" }; // ↗ ↘ →
const LIGHTER = 0.4; // how far a comparison's colour moves toward the card
const HEX = /^#[0-9a-f]{6}$/i;

const number = (value) => (value == null || value === "" || Number.isNaN(Number(value)) ? null : Number(value));
const text = (value) => (typeof value === "string" ? value : "");

// The partial flag of a period, as words: " (5 of 7 days)"; "" for a whole period.
function partOf(flags) {
  if (!flags || typeof flags !== "object" || typeof flags.of !== "number") return "";
  for (const unit of ["days", "minutes", "seconds"]) {
    if (typeof flags[unit] === "number" && flags[unit] < flags.of) return ` (${flags[unit]} of ${flags.of} ${unit})`;
  }
  return "";
}

// Whether a partner period is drawn with an open marker: cut short, or holding today.
function open(flags, grain) {
  return Boolean(partOf(flags)) || Boolean(flags && flags.toDate && grain !== "day");
}

function colourOf(series) {
  const line = series && series.lineStyle && series.lineStyle.color;
  const item = series && series.itemStyle && series.itemStyle.color;
  const found = typeof line === "string" ? line : typeof item === "string" ? item : null;
  return found && HEX.test(found) ? found : null;
}

// The compared series of an answer: the ones the server marked, with the series they compare.
function comparedOf(payload) {
  const listed = Array.isArray(payload && payload.series) ? payload.series : [];
  return listed.filter((s) => s && s.compare === true && typeof s.key === "string" && typeof s.of === "string");
}

// ---- lines, areas and columns ----

function lines(option, payload, ctx) {
  const compared = comparedOf(payload);
  if (!compared.length || !Array.isArray(option.series) || !ctx.theme) return;
  const t = ctx.theme;
  const d = display(ctx.block && ctx.block.chart);
  const rows = Array.isArray(payload.rows) ? payload.rows : [];
  const flags = (payload.compare && payload.compare.partial) || {};
  const grain = payload.grain || "day";
  for (const s of compared) {
    const own = option.series.find((each) => each && each.id === s.of);
    const colour = mix(colourOf(own) || t.accent, t.card, LIGHTER);
    // What the page drew for it makes way: the comparison has its own style.
    option.series = option.series.filter((each) => !(each && (each.id === s.key || each.id === `${s.key}${GHOST}`)));
    const spec = { name: s.key, color: colour, axis: s.axis === "right" ? "right" : "left", dashed: true, area: null,
      width: 2, symbols: false, format: () => "", z: 2 };
    option.series.push({
      ...lineSeries(t, d, spec),
      id: s.key,
      label: { show: false },
      data: rows.map((row) => {
        const value = number(row && row[s.key]);
        if (value === null) return null;
        if (!open(flags[row[PREVIOUS]], grain)) return value;
        return { value, symbol: "circle", symbolSize: 7, itemStyle: { color: t.card, borderColor: colour, borderWidth: 2, opacity: 1 } };
      }),
    });
  }
}

// ---- bars ----

// "vs previous 10 weeks" -> "Previous 10 weeks": the tick's name.
function markName(compare) {
  const label = text(compare && compare.label).replace(/^vs /, "");
  return label ? `${label.charAt(0).toUpperCase()}${label.slice(1)}` : "Previous period";
}

function bars(option, payload, ctx) {
  const rows = Array.isArray(payload.rows) ? payload.rows : [];
  const values = rows.map((row) => number(row && row.previous));
  if (!values.some((value) => value !== null) || !Array.isArray(option.series)) return;
  const t = ctx.theme || {};
  const ink = (typeof t.read === "function" && t.read("ink-2")) || t.ink2 || t.ink;
  option.series.push({ type: "scatter", name: markName(payload.compare), itemStyle: { color: ink }, lineStyle: { type: "dashed" }, data: values });
}

function compare(option, payload, ctx) {
  if (!payload || typeof payload !== "object" || !option || typeof option !== "object") return;
  if (ctx && ctx.bars) bars(option, payload, ctx);
  else lines(option, payload, ctx || {});
}
// What the page asks every registered overlay for, besides drawing (its page seams):
// a time chart's tooltip lines and a bar's label, as D12.1 writes them.
compare.tooltipNotes = (payload, index, page) => compareNotes(payload, index, page);
compare.barLabel = (row, payload, info) => barChange(row, payload, info);
registerOverlay("compare", compare);

// ---- in words ----

// A change as the page says it: "↗ 4.1%", "↘ 0.4 pts"; null when there is none (2.4.3).
export function changeWords(change, changeKind) {
  const shown = changeText({ change, changeKind });
  return shown ? `${ARROWS[shown.way]} ${shown.text}` : null;
}

// A bar's change, for its label: "↗ 4.1%" (D12.1: "Social  269K  ↗ 4.1%").
export function barChange(row, payload, info = {}) {
  if (!row || row.change == null) return null;
  const kind = (payload && payload.compare && payload.compare.changeKind) || (info.format === "percent" ? "points" : "ratio");
  return changeWords(row.change, kind);
}

// What a time chart's tooltip says about the comparison at row `index`: one line for
// each compared series whose period has a partner, as D12.1 writes it:
//   "Week of 14 Dec: 41,020 (5 of 7 days) · previous: week of 5 Oct, 39,400 (5 of 7 days) · ↗ 4.1%"
// A chart along a dimension says "Social: 269,412 · previous: 255,110 · ↗ 5.6%".
export function compareNotes(payload, index, page = {}) {
  const rows = Array.isArray(payload && payload.rows) ? payload.rows : [];
  const row = rows[index];
  if (!row || typeof row !== "object") return [];
  const grain = payload.grain || "day";
  const info = (page && page.info) || {};
  const today = payload.today || info.today || null;
  const labels = payload.labels || null;
  const metrics = info.metrics || {};
  const byValue = Boolean(payload.x);
  const named = (period) => periodName(period, grain, today, labels);
  const found = [];
  for (const s of comparedOf(payload)) {
    if (!byValue && row[PREVIOUS] == null) continue; // a period with no partner has no comparison (D12.3)
    const meta = metrics[s.metric] || { format: "count" };
    const kind = s.changeKind || (meta.format === "percent" ? "points" : "ratio");
    const head = byValue ? String(row.x ?? "") : named(row.period);
    const now = `${head.charAt(0).toUpperCase()}${head.slice(1)}: ${fmt(row[s.of], meta)}${byValue ? "" : partOf((payload.partial || {})[row.period])}`;
    const before = byValue ? `previous: ${fmt(row[s.key], meta)}`
      : `previous: ${named(row[PREVIOUS])}, ${fmt(row[s.key], meta)}${partOf(((payload.compare || {}).partial || {})[row[PREVIOUS]])}`;
    const change = changeWords(row[`${s.of}${CHANGE}`], kind);
    found.push([now, before, ...(change ? [change] : [])].join(" \u00b7 "));
  }
  return found;
}
