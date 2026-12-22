// One metric split by one dimension, as horizontal bars in the order the server
// sends (the file's sort and limit): the label, an optional second value under
// it ("Social · 3 channels"), the number, and a bar. Hovering a bar shows its
// values in a tooltip. When the block's `by` is one of the page's filters,
// clicking a row sets that filter to the row's value (contracts.md 2.4.4).
//
// Bars are drawn as elements, not on a canvas, so overlays (registerOverlay)
// get an option in ECharts' shape that stands for the bars, and what they add
// to it is read back and drawn here: a comparison as a thin lighter bar under
// each bar, a target as a dotted tick. registry.js says which additions count.

import { el } from "../dom.js";
import { display } from "../chartopts.js";
import { resolve, theme as themeOf, valueColors } from "../colors.js";
import { overlays } from "../registry.js";
import { clip, fillBar } from "../export/png.js";
import { BLANK, fmt, share } from "../format.js";
import { attachTip, tipNode } from "../tooltip.js";
import { emptyState } from "./frame.js";

// ---- what overlays add ----

const number = (value) => (value == null || value === "" || Number.isNaN(Number(value)) ? null : Number(value));
// A colour an overlay names is used only when it is a plain colour: it goes into a style.
const paint = (value) => (typeof value === "string" && (/^#[0-9a-f]{3,8}$/i.test(value) || /^rgba?\([\d\s.,%/]+\)$/i.test(value)) ? value : null);
const STROKES = ["dotted", "dashed", "solid"];
const stroke = (style) => (style && STROKES.includes(style.type) ? style.type : "dotted");

// The option an overlay is handed for a bar block: the rows are the y axis'
// categories, the values the first series, along a value x axis that starts at 0.
function optionFor(names, values, largest, info, metric) {
  return {
    grid: {},
    xAxis: { type: "value", min: 0, max: largest },
    yAxis: { type: "category", data: [...names], inverse: true },
    series: [{ id: metric, name: info.label, type: "bar", data: [...values] }],
  };
}

// Reads back what the overlays added (registry.js lists what counts):
//   ghosts: [{name, color, values}]  a `bar` series: a thin lighter bar under each row's bar
//   ticks:  [{name, color, stroke, values}]  a `scatter` series or markPoint items: a tick on a row
//   lines:  [{name, color, stroke, value}]  a markLine at an x value: the same tick on every row
// `values` has one entry for each row, null where the overlay gave none.
function marksOf(option, own, names, t) {
  const count = names.length;
  const grey = t.read("ink-2") || t.ink;
  const rowOf = (category) => (typeof category === "number" ? category : names.indexOf(String(category)));
  // One data item -> [row, value]: 5, {value: 5}, [5, "Social"], {coord: [5, "Social"]}, {xAxis: 5, yAxis: "Social"}.
  const point = (item, index) => {
    let found = item;
    if (found && typeof found === "object" && !Array.isArray(found)) {
      if (Array.isArray(found.coord)) return [rowOf(found.coord[1]), number(found.coord[0])];
      if ("xAxis" in found && "yAxis" in found) return [rowOf(found.yAxis), number(found.xAxis)];
      found = found.value;
    }
    return Array.isArray(found) ? [rowOf(found[1]), number(found[0])] : [index, number(found)];
  };
  const spread = (data) => {
    const values = Array.from({ length: count }, () => null);
    (Array.isArray(data) ? data : []).forEach((item, index) => {
      const [row, value] = point(item, index);
      if (row >= 0 && row < count && value !== null) values[row] = value;
    });
    return values;
  };
  const ghosts = [], ticks = [], lines = [];
  for (const series of Array.isArray(option.series) ? option.series : []) {
    if (!series || typeof series !== "object") continue;
    const name = series === own ? "" : String(series.name ?? "");
    if (series !== own && series.type === "bar") ghosts.push({ name, color: paint((series.itemStyle || {}).color), values: spread(series.data) });
    if (series !== own && series.type === "scatter") {
      ticks.push({ name, color: paint((series.itemStyle || {}).color) || grey, stroke: stroke(series.lineStyle || series.itemStyle), values: spread(series.data) });
    }
    const points = series.markPoint && Array.isArray(series.markPoint.data) ? series.markPoint.data : [];
    if (points.length) {
      // Items with the same name are one mark with a value for each row.
      const sets = new Map();
      for (const item of points) {
        const label = String((item && item.name) ?? name);
        if (!sets.has(label)) sets.set(label, []);
        sets.get(label).push(item);
      }
      for (const [label, items] of sets) {
        ticks.push({ name: label, color: paint((series.markPoint.itemStyle || {}).color) || grey, stroke: stroke(series.markPoint.lineStyle || series.markPoint.itemStyle), values: spread(items) });
      }
    }
    for (const item of series.markLine && Array.isArray(series.markLine.data) ? series.markLine.data : []) {
      const value = item && !Array.isArray(item) ? number(item.xAxis) : null;
      if (value === null) continue;
      const style = item.lineStyle || series.markLine.lineStyle || {};
      lines.push({ name: String(item.name ?? name), color: paint(style.color) || grey, stroke: stroke(style), value });
    }
  }
  return { ghosts, ticks, lines };
}

// What the block's drawing and its picture share: each row's name and colour, and the overlays' marks.
function parts(block, data, page, t, width = 0) {
  const metric = block.metrics[0];
  const info = page.info.metrics[metric] || { label: metric, format: "count" };
  const by = data.by || block.by;
  const rows = data.rows || [];
  const d = display(block.chart);
  const name = (row) => (row[by] == null || row[by] === "" ? BLANK : String(row[by]));
  let largest = Math.max(...rows.map((r) => Math.abs(Number(r[metric]) || 0)), 0) || 1;
  // colors: each gives every bar its value's colour; a mapping colours the values
  // (or the metric) it names; otherwise bars are the accent.
  const maps = [d.colors, page.info.colors].filter((m) => m && typeof m === "object");
  const each = d.colors === "each" ? valueColors(rows.map(name), [page.info.colors]) : null;
  const colorOf = (row) => {
    if (each) return resolve(t, each.get(name(row)));
    for (const map of maps) {
      for (const key of [`${metric}|${name(row)}`, name(row), metric]) {
        if (Object.prototype.hasOwnProperty.call(map, key)) return resolve(t, map[key]);
      }
    }
    return t.accent;
  };
  // What other modules add (a comparison, a target), in the order they registered.
  let marks = { ghosts: [], ticks: [], lines: [] };
  if (rows.length && overlays().length) {
    const names = rows.map(name);
    const option = optionFor(names, rows.map((row) => number(row[metric])), largest, info, metric);
    const own = option.series[0];
    for (const overlay of overlays()) {
      try {
        overlay.apply(option, data, { block, page, theme: t, width, categories: names, series: [{ key: metric, metric, label: info.label }], panel: null, bars: true });
      } catch (error) {
        console.error(error); // one overlay failing leaves the bars as they were
      }
    }
    marks = marksOf(option, own, names, t);
    // A mark past the longest bar still fits: the scale grows to hold it.
    for (const set of [...marks.ghosts, ...marks.ticks]) for (const value of set.values) if (value !== null) largest = Math.max(largest, Math.abs(value));
    for (const line of marks.lines) largest = Math.max(largest, Math.abs(line.value));
  }
  return { metric, info, by, rows, d, name, largest, colorOf, marks };
}

export function bar(card, block, data, page, slots) {
  const t = slots.theme();
  const { metric, info, by, rows, d, name, largest, colorOf, marks } = parts(block, data, page, t, card.clientWidth || 0);
  if (!rows.length) {
    card.append(emptyState());
    return;
  }
  const decimals = d.decimals("left");
  const sum = rows.reduce((total, r) => total + (Number(r[metric]) || 0), 0);
  const text = (value) => fmt(value, info, { decimals });
  const along = (value) => `${(100 * Math.abs(value)) / largest}%`;
  const tick = (mark, value) => {
    const node = el("span", { class: `bar-tick ${mark.stroke}`, "aria-hidden": "true" });
    node.style.left = along(value);
    node.style.setProperty("--key", mark.color);
    return node;
  };

  const pick = slots.filterBy ? slots.filterBy(by) : null;
  const list = el("div", { class: `bars${d.axes.y ? "" : " no-axis"}`, role: "list" });
  rows.forEach((row, index) => {
    const value = row[metric];
    const color = colorOf(row);
    const fill = el("div", { class: `bar-fill${Number(value) < 0 ? " negative" : ""}` });
    fill.style.width = along(Number(value) || 0);
    fill.style.setProperty("--key", color);
    const sub = row.sublabel && row.sublabel.text ? el("span", { class: "bar-sub" }, ` · ${row.sublabel.text}`) : null;
    const percent = d.labels === "percent" && sum ? ` · ${share((Number(value) || 0) / sum)}` : "";
    const change = overlays().map((overlay) => typeof overlay.apply.barLabel === "function"  // D12.1: "Social  269K  ↗ 4.1%"
      ? overlay.apply.barLabel(row, data, info) : null).filter(Boolean).join("  ");
    // What the overlays say about this row: drawn on the bar, named in the tooltip and for screen readers.
    const ghosts = marks.ghosts.filter((mark) => mark.values[index] !== null);
    const ticks = [...marks.ticks.filter((mark) => mark.values[index] !== null).map((mark) => ({ ...mark, value: mark.values[index] })), ...marks.lines];
    const said = [...ghosts.map((mark) => ({ ...mark, value: mark.values[index] })), ...ticks].filter((mark) => mark.name);
    const track = el("div", { class: "bar-track" }, value == null ? null : fill, ticks.map((mark) => tick(mark, mark.value)));
    const under = ghosts.map((mark) => {
      const node = el("div", { class: "bar-ghost", "aria-hidden": "true" });
      node.style.width = along(mark.values[index]);
      node.style.setProperty("--key", mark.color || color);
      return node;
    });
    const item = el("div", { class: "bar-row", role: "listitem" },
      el("div", { class: "bar-head" },
        el("span", { class: "bar-label" }, pick
          ? el("button", { type: "button", class: "pick-button", "aria-label": `${name(row)}: filter the page to it`, "aria-pressed": String(pick.picked(row[by])) }, name(row))
          : name(row), sub),
        el("span", { class: "bar-value" }, text(value), percent, change ? el("span", { class: "bar-change" }, `  ${change}`) : null,
          said.length ? el("span", { class: "sr" }, said.map((mark) => `, ${mark.name} ${text(mark.value)}`).join("")) : null)),
      track, under);
    item.dataset.value = name(row);
    if (pick) {
      item.classList.add("clickable");
      if (pick.picked(row[by])) item.classList.add("picked");
      item.addEventListener("click", () => pick.set(row[by]));
    }
    const hide = attachTip(item, () => tipNode({
      title: name(row),
      groups: [{ rows: [
        { color, name: info.label, value: text(value) },
        ...(row.sublabel && row.sublabel.value != null
          ? [{ name: page.metricLabel(row.sublabel.metric), value: fmt(row.sublabel.value, page.info.metrics[row.sublabel.metric] || "count") }] : []),
        ...said.map((mark) => ({ color: mark.color || color, shape: "dash", name: mark.name, value: text(mark.value) })),
      ] }],
    }));
    slots.onDispose(hide);
    list.append(item);
  });
  card.append(list);
  // The marks' names, once, under the bars: a mark is never told apart by its colour alone.
  const named = [
    ...marks.ghosts.filter((mark) => mark.name).map((mark) => ({ shape: "ghost", color: mark.color || t.accent, text: mark.name })),
    ...marks.ticks.filter((mark) => mark.name).map((mark) => ({ shape: `tick ${mark.stroke}`, color: mark.color, text: mark.name })),
    ...marks.lines.filter((mark) => mark.name).map((mark) => ({ shape: `tick ${mark.stroke}`, color: mark.color, text: `${mark.name} ${text(mark.value)}` })),
  ];
  if (named.length) {
    card.append(el("div", { class: "bar-keys" }, named.map((each) => {
      const swatch = el("span", { class: `bar-key ${each.shape}`, "aria-hidden": "true" });
      swatch.style.setProperty("--key", each.color);
      return el("span", { class: "bar-key-item" }, swatch, each.text);
    })));
  }
}

// Download CSV: the `by` label, the metric, and the sublabel's metric when the block has one.
// Headers are labels: the sublabel's comes from the answer or the dashboard's description when
// they give it, else from the metric's own page (page.labelFor asks GET /metrics/{name}).
export function barRows(block, data, page) {
  const metric = block.metrics[0];
  const by = data.by || block.by;
  const rows = data.rows || [];
  const sub = rows.find((row) => row.sublabel && row.sublabel.metric);
  const made = (label) => ({
    headers: [[].concat(block.byLabel || by)[0], page.metricLabel(metric), ...(sub ? [label] : [])],
    rows: rows.map((row) => [row[by] ?? null, row[metric] ?? null, ...(sub ? [row.sublabel ? row.sublabel.value ?? null : null] : [])]),
  });
  if (!sub) return made(null);
  const other = sub.sublabel.metric;
  const known = (typeof sub.sublabel.label === "string" && sub.sublabel.label) || (page.info.metrics[other] || {}).label;
  if (known || typeof page.labelFor !== "function") return made(known || other);
  return page.labelFor(other).then(made);
}

// Download PNG: the page draws bars itself, so their picture is drawn the same way on a canvas.
export function barImage(card, block, data, page) {
  const t = themeOf(card);
  const width = Math.max(320, Math.round(card.querySelector(".bars")?.clientWidth || 560));
  const { metric, info, rows, d, name, largest, colorOf, marks } = parts(block, data, page, t, width);
  const step = marks.ghosts.length ? 50 : 44;
  const dashes = { dotted: [2, 2], dashed: [5, 3], solid: [] };
  return {
    width, height: rows.length * step, legend: [],
    draw(ctx, x, y) {
      rows.forEach((row, index) => {
        const top = y + index * step;
        const sub = row.sublabel && row.sublabel.text ? ` · ${row.sublabel.text}` : "";
        ctx.textBaseline = "alphabetic";
        ctx.textAlign = "left";
        ctx.font = `500 13px ${t.font}`;
        ctx.fillStyle = t.ink;
        ctx.fillText(clip(ctx, name(row) + sub, width - 110), x, top + 16);
        ctx.font = `600 13px ${t.font}`;
        ctx.textAlign = "right";
        ctx.fillText(fmt(row[metric], info, { decimals: d.decimals("left") }), x + width, top + 16);
        ctx.textAlign = "left";
        ctx.fillStyle = t.hair;
        fillBar(ctx, x, top + 24, width, 8);
        if (row[metric] != null) {
          ctx.fillStyle = colorOf(row);
          fillBar(ctx, x, top + 24, Math.max(2, (width * Math.abs(Number(row[metric]) || 0)) / largest), 8);
        }
        // The overlays' marks, as on the page: a lighter bar under the bar, a tick across it.
        for (const mark of marks.ghosts) {
          if (mark.values[index] === null) continue;
          ctx.save();
          ctx.globalAlpha = 0.55;
          ctx.fillStyle = mark.color || colorOf(row);
          ctx.fillRect(x, top + 35, Math.max(2, (width * Math.abs(mark.values[index])) / largest), 3);
          ctx.restore();
        }
        for (const mark of [...marks.ticks.map((each) => ({ ...each, value: each.values[index] })), ...marks.lines]) {
          if (mark.value == null) continue;
          const at = x + Math.min(width - 1, (width * Math.abs(mark.value)) / largest);
          ctx.save();
          ctx.strokeStyle = mark.color;
          ctx.lineWidth = 2;
          ctx.setLineDash(dashes[mark.stroke]);
          ctx.beginPath();
          ctx.moveTo(at, top + 20);
          ctx.lineTo(at, top + 36);
          ctx.stroke();
          ctx.restore();
        }
      });
    },
  };
}
