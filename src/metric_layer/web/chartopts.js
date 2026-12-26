// ECharts options, built in one place (contracts Part 12, 12.2.2). Every chart
// renderer, P7's included, builds its option from these parts and passes the
// block's display options through display(): legend, grid, axes, labels,
// decimals, ticks and opacity mean the same on every chart.
//
// Nothing here turns data into HTML or rich text: label formatters return plain
// strings, and rich text is never switched on, so a value like {a|b} or <img>
// shows as typed.

import { inkOn, mix } from "./colors.js";
import { fmt } from "./format.js";

// A block's display options, with their defaults (2.4.5, 12.2.2). `chart` is the
// block's `chart` mapping from the describe payload; a side is "left" or "right".
export function display(chart = {}) {
  const c = chart || {};
  const both = (value, x, y) => (value && typeof value === "object" ? { x: value.x ?? true, y: value.y ?? true }
    : value === false ? { x: false, y: false } : { x, y });
  const side = (value, which, fallback) => (value && typeof value === "object" ? value[which] ?? fallback : value ?? fallback);
  return {
    legend: c.legend !== false,
    grid: both(c.grid, false, true), // true keeps the horizontal lines only
    axes: both(c.axes, true, true),
    labels: c.labels ?? false, // true, false or "percent"
    decimals: (which) => side(c.decimals, which, null),
    ticks: (which) => side(c.ticks, which, null),
    opacity: (which, fallback) => side(c.opacity, which, fallback),
    colors: c.colors ?? null,
  };
}

const text = (t, extra = {}) => ({ color: t.muted, fontFamily: t.font, fontSize: 12, ...extra });

// The parts every chart shares: no animation on redraws, the page's font, room
// for the axis labels.
export function base(t, { top = 12, right = 8, bottom = 0, left = 0 } = {}) {
  return {
    animation: false,
    textStyle: { fontFamily: t.font, color: t.muted },
    grid: { top, right, bottom, left, containLabel: true },
    xAxis: [],
    yAxis: [],
    series: [],
  };
}

// The horizontal axis: one category per period or value. `band` leaves room for
// columns; lines and areas run edge to edge.
export function categoryAxis(t, d, { categories, label, band = false, width = 0, named = 0 }) {
  // About one label per 96 px, the period at `named` always among them (the first, unless said).
  const step = Math.max(1, Math.ceil(categories.length / Math.max(2, Math.floor((width || 880) / 96))));
  return {
    type: "category",
    data: categories,
    boundaryGap: band || categories.length === 1, // one period alone sits in the middle
    axisLine: { show: d.axes.x, lineStyle: { color: t.axis } },
    axisTick: { show: false },
    axisLabel: {
      show: d.axes.x,
      ...text(t),
      margin: 10,
      hideOverlap: true,
      interval: (index) => (index - named) % step === 0,
      formatter: (value) => label(value),
      ...(!band ? { alignMinLabel: "left", alignMaxLabel: "right" }
        : named > 0 && named === categories.length - 1 && step > 1 ? { alignMaxLabel: "right" } : {}), // narrow columns: "24 Dec so far" would run off the edge
    },
    splitLine: { show: d.grid.x, lineStyle: { color: t.grid } },
    axisPointer: { label: { show: false } },
  };
}

// How far apart the labels of an axis fitted to these numbers are, as ECharts picks it: about
// `parts` round steps of 1, 2, 3, 5 or 10. Null when there is nothing to tell apart.
export function axisStep(values, parts = 4) {
  const numbers = values.filter((value) => value != null && Number.isFinite(Number(value))).map(Number);
  const span = numbers.length ? Math.max(...numbers) - Math.min(...numbers) : 0;
  if (!(span > 0)) return null;
  const unit = 10 ** Math.floor(Math.log10(span / parts));
  const times = span / parts / unit;
  return unit * (times < 1.5 ? 1 : times < 2.5 ? 2 : times < 4 ? 3 : times < 7 ? 5 : 10);
}

// A vertical axis. `info` is the metric whose numbers it shows; `percent` is a
// 100% stack's axis; `values` are the numbers drawn, for an axis that fits them.
export function valueAxis(t, d, { side = "left", info = null, zero = true, percent = false, only = true, values = [] }) {
  const decimals = d.decimals(side);
  const step = zero ? null : axisStep(values, d.ticks(side) || 4);
  return {
    type: "value",
    position: side,
    scale: !zero,
    ...(percent ? { min: 0, max: 100, interval: 25 } : {}),
    ...(d.ticks(side) ? { splitNumber: d.ticks(side) } : { splitNumber: 4 }),
    axisLine: { show: false },
    axisTick: { show: false },
    axisLabel: {
      show: d.axes.y,
      ...text(t),
      margin: 10,
      formatter: (value) => (percent ? `${value}%` : fmt(value, info, { compact: "axis", decimals, step })),
    },
    // With two axes, only the left one draws grid lines.
    splitLine: { show: d.grid.y && (side === "left" || only), lineStyle: { color: t.grid } },
  };
}

// The item style of a point in a partial period: an open marker in the series' colour.
export const openMarker = (t, color) => ({ symbol: "circle", symbolSize: 8, itemStyle: { color: t.card, borderColor: color, borderWidth: 2, opacity: 1 } });

function labels(t, d, { format, inside = false, fill = null }) {
  if (!d.labels) return { show: false };
  return {
    show: true,
    position: inside ? "inside" : "top",
    distance: 6,
    color: inside && fill ? inkOn(fill) : t.ink2,
    fontFamily: t.font,
    fontSize: 11,
    formatter: (item) => format(item),
  };
}

// A line. spec: {name, data, color, axis, dashed, area (fill opacity or null),
// stack, symbols (show a marker on every point), format(item) for labels, z}.
export function lineSeries(t, d, spec) {
  const fill = spec.area != null;
  return {
    name: spec.name,
    type: "line",
    data: spec.data,
    yAxisIndex: spec.axis === "right" ? 1 : 0,
    stack: spec.stack || undefined,
    connectNulls: false,
    symbol: spec.symbols ? "circle" : "none",
    symbolSize: 7,
    showSymbol: true,
    showAllSymbol: true,
    z: spec.z ?? 3,
    itemStyle: { color: spec.color },
    lineStyle: { color: spec.color, width: spec.width ?? 2, type: spec.dashed ? [5, 4] : "solid", cap: "round", join: "round" },
    areaStyle: fill ? { color: spec.color, opacity: spec.area } : undefined,
    emphasis: { focus: "series", lineStyle: { width: spec.width ?? 2 }, areaStyle: fill ? { opacity: Math.min(1, spec.area + 0.1) } : undefined },
    blur: { lineStyle: { opacity: 0.2 }, itemStyle: { opacity: 0.2 }, areaStyle: fill ? { opacity: spec.area * 0.3 } : undefined },
    label: spec.quiet ? { show: false } : labels(t, d, { format: spec.format }),
    labelLayout: { hideOverlap: true },
    silent: Boolean(spec.quiet),
    tooltip: spec.quiet ? { show: false } : undefined,
  };
}

// Columns. spec: {name, data, color, axis, stack, opacity, format(item) for labels}.
export function columnSeries(t, d, spec) {
  return {
    name: spec.name,
    type: "bar",
    data: spec.data,
    yAxisIndex: spec.axis === "right" ? 1 : 0,
    stack: spec.stack || undefined,
    barMaxWidth: 36,
    barMinHeight: 0,
    z: 2,
    itemStyle: { color: spec.color, opacity: spec.opacity ?? 1, borderRadius: spec.stack ? 0 : [2, 2, 0, 0] },
    emphasis: { focus: "series" },
    blur: { itemStyle: { opacity: 0.2 } },
    label: labels(t, d, { format: spec.format, inside: Boolean(spec.stack), fill: spec.color }),
    labelLayout: { hideOverlap: true },
  };
}

// A column in a partial period: the same colour, lighter.
export const lighter = (t, color) => mix(color, t.card, 0.6);

// The Today marker and the tinted days ahead, on a hidden axis that counts the
// categories, so the marker can sit between two periods (a Friday in a week).
// `at` is today's place in categories (13.57 is 4 days into the 14th); `count`
// is how many categories there are; `band` as in categoryAxis.
export function todayMarker(t, { at, count, band = false, tint = true, label = "Today" }) {
  const min = band ? -0.5 : 0, max = band ? count - 0.5 : Math.max(1, count - 1);
  return {
    axis: { type: "value", min, max, show: false, axisPointer: { show: false } },
    series: {
      type: "line",
      xAxisIndex: 1,
      yAxisIndex: 0,
      data: [],
      silent: true,
      z: 1,
      tooltip: { show: false },
      markLine: {
        silent: true,
        symbol: "none",
        animation: false,
        lineStyle: { color: t.today, width: 1.5, type: [6, 4] },
        label: { show: true, formatter: label, position: "end", color: t.muted, fontFamily: t.font, fontSize: 12, distance: 4 },
        data: [{ xAxis: at }],
      },
      markArea: tint && at < max ? {
        silent: true,
        animation: false,
        itemStyle: { color: t.tint },
        data: [[{ xAxis: at }, { xAxis: max }]],
      } : undefined,
    },
  };
}
