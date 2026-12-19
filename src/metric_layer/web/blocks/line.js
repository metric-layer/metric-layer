// Metrics over time as an SVG line chart: solid for actuals, dashed for predicted
// metrics, with a Today marker. Colours are the design tokens --series-1 to
// --series-4 and --predicted.

import { el } from "../dom.js";
import { fmt, niceMax, shortDate } from "../format.js";

const SERIES = 4;

export function line(card, block, data, page) {
  const metrics = page.info.metrics;
  const key = data.groupBy[0];
  const series = block.metrics.map((metric, i) => ({
    metric,
    color: metrics[metric].predicted ? "var(--predicted)" : `var(--series-${(i % SERIES) + 1})`,
    dashed: metrics[metric].predicted,
    points: data.rows.filter((r) => r[metric] != null).map((r) => [Date.parse(r[key]), r[metric]]),
  }));
  card.append(el("div", { class: "legend" }, series.map((s) =>
    el("span", {}, el("span", { class: `key${s.dashed ? " dash" : ""}`, style: s.dashed ? "" : `border-color:${s.color}` }), page.metricLabel(s.metric)))));

  const all = series.flatMap((s) => s.points);
  if (!all.length) return card.append(el("p", { class: "muted" }, "No rows."));
  const width = Math.max(320, card.clientWidth - 40), height = 280;
  const m = { left: 48, right: 12, top: 10, bottom: 26 };
  const xs = all.map((p) => p[0]), x0 = Math.min(...xs), x1 = Math.max(...xs);
  const top = niceMax(Math.max(...all.map((p) => p[1])));
  const x = (t) => m.left + ((t - x0) / Math.max(1, x1 - x0)) * (width - m.left - m.right);
  const y = (v) => m.top + (1 - v / top) * (height - m.top - m.bottom);
  const format = metrics[block.metrics[0]].format;

  const svg = el("svg:svg", { width, height, viewBox: `0 0 ${width} ${height}`, role: "img" });
  for (let i = 0; i <= 4; i++) {
    const v = (top * i) / 4;
    svg.append(el("svg:line", { x1: m.left, x2: width - m.right, y1: y(v), y2: y(v), style: "stroke: var(--chart-grid)" }));
    svg.append(el("svg:text", { x: m.left - 8, y: y(v) + 4, "text-anchor": "end" }, fmt(v, format, true)));
  }
  for (let i = 0; i <= 5; i++) {
    const t = x0 + ((x1 - x0) * i) / 5;
    svg.append(el("svg:text", { x: x(t), y: height - 6, "text-anchor": i === 0 ? "start" : i === 5 ? "end" : "middle" }, shortDate(t)));
  }
  const today = Date.parse(page.info.today);
  if (today > x0 && today < x1) {
    svg.append(el("svg:line", { x1: x(today), x2: x(today), y1: m.top, y2: height - m.bottom, style: "stroke: var(--chart-today)", "stroke-dasharray": "3 3" }));
    svg.append(el("svg:text", { x: x(today) - 4, y: m.top + 10, "text-anchor": "end" }, "Today"));
  }
  for (const s of series) {
    const d = s.points.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)} ${y(p[1]).toFixed(1)}`).join(" ");
    svg.append(el("svg:path", { d, fill: "none", style: `stroke: ${s.color}`, "stroke-width": 2, "stroke-dasharray": s.dashed ? "5 4" : "none" }));
  }
  card.append(svg);
}
