// The page's small icons: 16 px line drawings in the current colour. The sidebar's are drawn
// on a 24 px box with a thinner line, as Metric Layer Cloud's sidebar draws its own.

import { el } from "./dom.js";

const PATHS = {
  info: "M8 7.2 V11.2 M8 5 V5.1 M8 1.8 A6.2 6.2 0 1 0 8 14.2 A6.2 6.2 0 1 0 8 1.8",
  warning: "M8 2.2 L14.2 13.2 H1.8 Z M8 6.6 V9.6 M8 11.4 V11.5",
  calendar: "M2.5 3.5 H13.5 V13.5 H2.5 Z M2.5 6.5 H13.5 M5.2 2 V4.6 M10.8 2 V4.6",
  chevron: "M4.5 6.2 L8 9.8 L11.5 6.2",
  right: "M6.2 4.5 L9.8 8 L6.2 11.5",
  back: "M13 8 H3 M6.6 4.4 L3 8 L6.6 11.6",
  check: "M3.5 8.4 L6.6 11.4 L12.5 4.8",
  search: "M7 2.5 A4.5 4.5 0 1 0 7 11.5 A4.5 4.5 0 1 0 7 2.5 M10.4 10.4 L13.5 13.5",
  x: "M4 4 L12 12 M12 4 L4 12",
  refresh: "M13 8 A5 5 0 1 1 11.4 4.3 M11.6 1.8 V4.6 H8.8",
  menu: "M2.5 4.5 H13.5 M2.5 8 H13.5 M2.5 11.5 H13.5",
  download: "M8 2.5 V10 M5 7.2 L8 10.2 L11 7.2 M3 13 H13",
  copy: "M5.5 5.5 H13 V13 H5.5 Z M3 10.5 V3 H10.5",
  file: "M4 2 H9.5 L12.5 5 V14 H4 Z M9.5 2 V5 H12.5",
  folder: "M2 4.5 H6.2 L7.7 6 H14 V12.5 H2 Z",
  database: "M3 4.2 C3 2.6 13 2.6 13 4.2 V11.8 C13 13.4 3 13.4 3 11.8 Z M3 4.2 C3 5.8 13 5.8 13 4.2 M3 8 C3 9.6 13 9.6 13 8",
  sun: "M8 5.2 A2.8 2.8 0 1 0 8 10.8 A2.8 2.8 0 1 0 8 5.2 M8 1.5 V3 M8 13 V14.5 M1.5 8 H3 M13 8 H14.5 M3.4 3.4 L4.5 4.5 M11.5 11.5 L12.6 12.6 M3.4 12.6 L4.5 11.5 M11.5 4.5 L12.6 3.4",
  moon: "M13 9.6 A5.6 5.6 0 1 1 6.4 3 A4.4 4.4 0 0 0 13 9.6 Z",
  monitor: "M2 3 H14 V11 H2 Z M6 13.5 H10 M8 11 V13.5",
  plus: "M8 3.5 V12.5 M3.5 8 H12.5",
  minus: "M3.5 8 H12.5",
  code: "M5.5 4.5 L2 8 L5.5 11.5 M10.5 4.5 L14 8 L10.5 11.5",
  dots: "M3.5 8 H3.6 M8 8 H8.1 M12.5 8 H12.6",
  expand: "M2.5 6 V2.5 H6 M10 2.5 H13.5 V6 M13.5 10 V13.5 H10 M6 13.5 H2.5 V10",
  image: "M2.5 3 H13.5 V13 H2.5 Z M2.5 10.5 L6 7.5 L9 10 L11 8.5 L13.5 10.5 M10.6 5.6 V5.7",
  clock: "M8 1.8 A6.2 6.2 0 1 0 8 14.2 A6.2 6.2 0 1 0 8 1.8 M8 4.6 V8 L10.3 9.4",
  // what a column holds (models/types.js)
  hash: "M6.4 2.8 L5 13.2 M11 2.8 L9.6 13.2 M2.9 6 H13.4 M2.6 10 H13.1",
  letter: "M3.4 5 V3.2 H12.6 V5 M8 3.2 V12.8 M6.2 12.8 H9.8",
  toggle: "M5 4.4 H11 A3.6 3.6 0 0 1 11 11.6 H5 A3.6 3.6 0 0 1 5 4.4 Z M11 6.6 A1.4 1.4 0 1 0 11 9.4 A1.4 1.4 0 1 0 11 6.6",
  nested: "M6.2 2.6 C4.4 2.6 4.8 4.2 4.8 5.6 C4.8 7 4.2 8 2.8 8 C4.2 8 4.8 9 4.8 10.4 C4.8 11.8 4.4 13.4 6.2 13.4 M9.8 2.6 C11.6 2.6 11.2 4.2 11.2 5.6 C11.2 7 11.8 8 13.2 8 C11.8 8 11.2 9 11.2 10.4 C11.2 11.8 11.6 13.4 9.8 13.4",
  key: "M6 7.2 A2.6 2.6 0 1 0 6 12.4 A2.6 2.6 0 1 0 6 7.2 M8 8 L13 3 M11 5 L12.6 6.6",
  // what a thing in the lineage is (lineage/graph.js): a shape for each kind, told apart without colour
  fact: "M2.5 3.5 H13.5 V12.5 H2.5 Z M2.5 6.5 H13.5 M6.5 6.5 V12.5",
  dimension: "M8 2.2 L13.8 8 L8 13.8 L2.2 8 Z",
  step: "M3.2 4.2 L7 8 L3.2 11.8 M8.6 4.2 L12.4 8 L8.6 11.8",
  table: "M2.5 3.5 H13.5 V12.5 H2.5 Z",
  seed: "M4 2 H9.5 L12.5 5 V14 H4 Z M9.5 2 V5 H12.5 M6.2 8.4 H10.2 M6.2 10.9 H10.2",
  metric: "M3.2 13 V8.6 M8 13 V3.4 M12.8 13 V6.4",
  dashboard: "M2.5 3 H13.5 V13 H2.5 Z M2.5 6.6 H13.5 M7.2 6.6 V13",
  trend: "M2.5 11.8 L6 8.2 L8.8 9.8 L13.5 4.4 M10.6 4.4 H13.5 V7.3",
  arrow: "M3 8 H13 M9.4 4.4 L13 8 L9.4 11.6",
};

const SIDEBAR = {
  dashboards: "M4 3h5a1 1 0 0 1 1 1v7a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Z M15 3h5a1 1 0 0 1 1 1v3a1 1 0 0 1-1 1h-5a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1Z M15 12h5a1 1 0 0 1 1 1v7a1 1 0 0 1-1 1h-5a1 1 0 0 1-1-1v-7a1 1 0 0 1 1-1Z M4 16h5a1 1 0 0 1 1 1v3a1 1 0 0 1-1 1H4a1 1 0 0 1-1-1v-3a1 1 0 0 1 1-1Z",
  metrics: "M3 3v16a2 2 0 0 0 2 2h16 M18 17V9 M13 17V5 M8 17v-3",
  data: "M3 5a9 3 0 1 0 18 0a9 3 0 1 0-18 0 M3 5v14a9 3 0 0 0 18 0V5 M3 12a9 3 0 0 0 18 0",
  developers: "M16 18l6-6-6-6 M8 6l-6 6 6 6",
  runs: "M2 12a10 10 0 1 0 20 0a10 10 0 1 0-20 0 M10 8l6 4-6 4Z",
  plug: "M12 22v-5 M9 8V2 M15 8V2 M18 8v5a4 4 0 0 1-4 4h-4a4 4 0 0 1-4-4V8Z",
  compass: "M2 12a10 10 0 1 0 20 0a10 10 0 1 0-20 0 M16.2 7.8l-2.1 6.3-6.3 2.1 2.1-6.3Z",
  page: "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Z M3 9h18 M9 21V9",
  "panel-close": "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Z M9 3v18 M16 15l-3-3 3-3",
  "panel-open": "M5 3h14a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2Z M9 3v18 M14 9l3 3-3 3",
  laptop: "M20 16V7a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v9 M20 16H4 M20 16l1.28 2.55a1 1 0 0 1-.9 1.45H3.62a1 1 0 0 1-.9-1.45L4 16",
};

export function icon(name, size = 14) {
  const wide = name in SIDEBAR;
  return el("svg:svg", { width: size, height: size, viewBox: wide ? "0 0 24 24" : "0 0 16 16", "aria-hidden": "true", class: "icon" },
    el("svg:path", { d: wide ? SIDEBAR[name] : PATHS[name], fill: "none", stroke: "currentColor", "stroke-width": wide ? 1.5 : name === "dots" ? 2.2 : 1.4, "stroke-linecap": "round", "stroke-linejoin": "round" }));
}
