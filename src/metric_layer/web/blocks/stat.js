// One number for the range (contracts.md 2.4.5; boards 2 and 4): its label, the
// range's dates or the file's note, the value, a sparkline, the change against
// the comparison, and the status line.
//
// A change is green when it moves the good way and red when it moves the bad
// way, for metrics that say which way is good (`good`, round 5 and Part 12,
// 12.2.8); otherwise it stays in neutral ink. The arrow and the figure always
// stay, a change shown as 0.0% is neutral, and "(better)" or "(worse)" is said
// in words for screen readers and in the tooltip. When ml guessed the good
// direction from the metric's name (the metric's goodGuessed, or the
// comparison's guessed), both say "(worse, guessed from the name)".
//
// A predicted metric gets a dashed outline, the Predicted key, its forecast
// window and how far off it was when tested, by the day and in all.

import { el } from "../dom.js";
import { changeText, diffDays, fmt, rangeLabel, share } from "../format.js";
import { fitSparkline, sparkPoints, sparkTips, sparkline } from "../sparkline.js";
import { attachTip, key, tipNode } from "../tooltip.js";
import { notes, status, testedText } from "./frame.js";

const ARROWS = { up: "M4 11.5 L11.5 4 M6 4 H11.5 V9.5", down: "M4 4.5 L11.5 12 M6 12 H11.5 V6.5", flat: "M3 8 H13 M9.5 4.5 L13 8 L9.5 11.5" };

function arrow(way) {
  return el("svg:svg", { width: 12, height: 12, viewBox: "0 0 16 16", "aria-hidden": "true" },
    el("svg:path", { d: ARROWS[way], fill: "none", stroke: "currentColor", "stroke-width": 1.6, "stroke-linecap": "round", "stroke-linejoin": "round" }));
}

export function stat(card, block, data, page, slots) {
  const metric = block.metrics[0];
  const info = page.info.metrics[metric] || { label: metric, format: "count" };
  const today = page.info.today;
  const predicted = Boolean(info.predicted);
  card.classList.toggle("predicted", predicted);

  // A range with no days (a prediction past its forecast answers "No days ahead") shows the server's label.
  const range = data.range || {};
  const dates = range.start == null && range.end == null && range.phrase !== "all" && range.label ? range.label : rangeLabel(range.start, range.end, today);
  const label = block.label || block.title || info.label;
  card.append(el("div", { class: "stat-head" }, el("span", {}, label),
    block.note || !predicted ? el("span", { class: `stat-note${block.note || block.dates ? "" : " page-dates"}` }, block.note || dates) : null));

  const value = el("div", { class: "stat-value" }, fmt(data.value, info, { compact: "stat" }));
  if (data.value != null) value.title = fmt(data.value, info);
  const spark = data.sparkline && Array.isArray(data.sparkline.points) && data.sparkline.points.length > 1
    ? line(card, data.sparkline, { info, label, page, slots }) : null;
  card.append(el("div", { class: "stat-main" }, value,
    predicted ? el("span", { class: "predicted-key" }, key(null, "dash"), "Predicted") : spark));

  const foot = el("div", { class: "stat-foot" });
  const forecast = data.forecast;
  if (forecast && typeof forecast.heldOutError === "number") {
    const window = info.forecast && info.forecast.heldOutFirst && info.forecast.aheadFirst
      ? diffDays(info.forecast.heldOutFirst, info.forecast.aheadFirst) : null;
    const total = typeof forecast.heldOutTotalError === "number"
      ? ` · ${share(forecast.heldOutTotalError)}${window ? ` over ${window} days` : " in total"}` : "";
    foot.append(el("div", { class: "stat-line stat-error" }, `${testedText(forecast.heldOutError)}${total}`));
  }
  const compare = data.compare;
  if (compare) foot.append(el("div", { class: "stat-line" }, change(compare, { data, info, label, today, page, slots })));
  // Under the change: the days it is compared with. A predicted metric shows its
  // forecast window there instead, and a stat with a note its own dates.
  const before = predicted ? dates : compare && compare.range ? rangeLabel(compare.range.start, compare.range.end, today) : block.note ? dates : "";
  foot.append(el("div", { class: "stat-line" }, el("span", {}, before), status({ ...data, rows: null, rowCount: null }, slots.onDispose))); // one number is always one row
  card.append(foot);
  // What the server has to say about this number ("The forecast ends on 1 Jan."), said quietly.
  const said = notes(data.notes);
  if (said) card.append(said);
}

// The stat's sparkline, readable point by point (sparkline.js): hover, tap or focus it
// and a tooltip names each period and its value. It is a tab stop, labelled with what
// it shows. A report's picture (print mode) keeps the plain line: nothing there moves.
function line(card, spark, { info, label, page, slots }) {
  if ((page.settings || {}).print) {
    const still = sparkline(spark.points, spark.partial);
    slots.onDispose(fitSparkline(still));
    return still;
  }
  const grain = spark.grain || "period";
  const shown = sparkPoints(spark.points, spark.partial);
  const said = shown.length > 1 ? `${label}: ${shown.length} ${grain}s, latest ${fmt(shown[shown.length - 1][1], info)}` : null;
  const svg = sparkline(spark.points, spark.partial, {
    label: said, tabindex: 0,
    tip: { grain: spark.grain, info, name: label, labels: spark.labels || null, today: page.info.today },
  });
  // The line is small, so a pointer or a finger a few pixels off it still reads it; a
  // control of the card (its menu, the change's own tooltip) keeps its own pointer.
  const near = (target, event) => {
    if (target.closest("button, a, .change")) return null;
    const box = svg.getBoundingClientRect();
    const inside = event.clientX >= box.left - 6 && event.clientX <= box.right + 6 && event.clientY >= box.top - 8 && event.clientY <= box.bottom + 8;
    return inside ? svg : null;
  };
  slots.onDispose(sparkTips(card, near).dispose);
  slots.onDispose(fitSparkline(svg));
  return svg;
}

// "↗ 1.1% vs previous 90 days", coloured by whether that is good. A metric's page shows the
// same line beside its own number (metrics.js).
export function change(compare, { data, info, label, today, page, slots }) {
  const shown = changeText(compare);
  if (!shown) {
    return el("span", { class: "change", title: "There is no earlier value to compare with." }, `– ${compare.label}`);
  }
  // good: neutral (an admin turning a wrong guess off) is the same as no good at all.
  const knows = info.good !== "neutral";
  const direction = !shown.zero && knows && (compare.direction === "better" || compare.direction === "worse") ? compare.direction : null;
  const guessed = Boolean(direction) && (compare.guessed === true || info.goodGuessed === true);
  const coloured = Boolean(direction) && page.features.changeColors !== false && page.info.changeColors !== false;
  const word = direction ? `${direction}${guessed ? ", guessed from the name" : ""}` : null;
  const figure = compare.changeKind === "points" ? shown.text : shown.text;
  const sentence = `${shown.word}${shown.zero ? "" : ` ${figure.replace(/^[+-]/, "")}`} ${compare.label}${word ? ` (${word})` : ""}`;

  const node = el("span", { class: `change${coloured ? ` ${direction}` : ""}`, tabindex: "0" },
    arrow(shown.way),
    el("span", { "aria-hidden": "true" }, el("span", { class: "figure" }, figure), ` ${compare.label}`),
    el("span", { class: "sr" }, sentence));
  if (direction) node.dataset.direction = direction;
  const hide = attachTip(node, () => tipNode({
    title: sentence,
    groups: [{ rows: [
      { name: rangeLabel(data.range.start, data.range.end, today), value: fmt(data.value, info) },
      { name: compare.range ? rangeLabel(compare.range.start, compare.range.end, today) : "Before", value: fmt(compare.value, info) },
    ] }],
    notes: direction ? [guessed
      ? `${info.good === "down" ? "Down" : "Up"} is taken to be good for ${label}: ml guessed that from the name.`
      : `${info.good === "down" ? "Down" : "Up"} is good for ${label}.`] : [],
  }));
  slots.onDispose(hide);
  return node;
}

// Download CSV: Metric, Value, From, To and, with a comparison, Compared value, Change.
export function statRows(block, data, page) {
  const metric = block.metrics[0];
  const info = page.info.metrics[metric] || { label: metric };
  const range = data.range || {};
  const headers = ["Metric", "Value", "From", "To"];
  const row = [block.label || block.title || info.label || metric, data.value ?? null, range.start ?? null, range.end ?? null];
  if (data.compare) {
    headers.push("Compared value", "Change");
    row.push(data.compare.value ?? null, data.compare.change ?? null);
  }
  return { headers, rows: [row] };
}
