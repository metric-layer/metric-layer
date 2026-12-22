// A sparkline: a tiny hand-written SVG line with its own scale (contracts.md
// 2.4.5, 2.5.9). It shows whole periods only: the week that holds today has fewer
// days than the others, so drawing it would end every line in a fall that didn't
// happen. When that leaves fewer than two points, all of them are drawn, and the
// last one is marked open.

import { el } from "./dom.js";

const cut = (point, partial) => {
  const found = partial && partial[point[0]];
  return Boolean(found) && (found.toDate || found.days < found.of);
};

// The points a sparkline draws, for a label that describes the same line.
export function sparkPoints(points, partial = {}) {
  const all = (points || []).filter((p) => p && p[1] != null && !Number.isNaN(Number(p[1])));
  const whole = all.filter((p) => !cut(p, partial));
  return whole.length > 1 ? whole : all;
}

// sparkline([["2026-09-28", 55123], …], {"2026-12-14": {days, of, toDate}}, {width, height, label})
export function sparkline(points, partial = {}, { width = 132, height = 36, label = null } = {}) {
  const found = sparkPoints(points, partial);
  const svg = el("svg:svg", { class: "spark", width, height, viewBox: `0 0 ${width} ${height}` });
  if (label) {
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", label);
  } else {
    svg.setAttribute("aria-hidden", "true");
  }
  if (found.length < 2) return svg;
  const values = found.map((p) => Number(p[1]));
  const low = Math.min(...values), high = Math.max(...values);
  const pad = 5; // room for the marker
  const x = (i) => pad + (i * (width - 2 * pad)) / (found.length - 1);
  const y = (v) => (high === low ? height / 2 : pad + (1 - (v - low) / (high - low)) * (height - 2 * pad));
  svg.append(el("svg:path", { d: values.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(" ") }));
  const open = cut(found[found.length - 1], partial);
  svg.append(el("svg:circle", { cx: x(found.length - 1).toFixed(1), cy: y(values[values.length - 1]).toFixed(1), r: 3, class: open ? "" : "whole" }));
  return svg;
}
