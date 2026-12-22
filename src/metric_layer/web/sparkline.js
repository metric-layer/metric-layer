// A sparkline: a tiny hand-written SVG line with its own scale (contracts.md
// 2.4.5, 2.5.9). The last point is marked: open when its period is partial (the
// week that holds today), filled when it is whole.

import { el } from "./dom.js";

// sparkline([["2026-09-28", 55123], …], {"2026-12-14": {days, of, toDate}}, {width, height, label})
export function sparkline(points, partial = {}, { width = 132, height = 36, label = null } = {}) {
  const found = (points || []).filter((p) => p && p[1] != null && !Number.isNaN(Number(p[1])));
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
  const last = found[found.length - 1];
  const cut = partial && partial[last[0]];
  const open = Boolean(cut) && (cut.toDate || cut.days < cut.of);
  svg.append(el("svg:circle", { cx: x(found.length - 1).toFixed(1), cy: y(values[values.length - 1]).toFixed(1), r: 3, class: open ? "" : "whole" }));
  return svg;
}
