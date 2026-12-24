// The mark: a tile with "ml" on three sheets, violet, pink and amber, as on Metric Layer's
// site and in the cloud's app. The tile and its letters turn over with the theme (--mark-bg
// and --mark-ink in ml.css); the sheets are the same everywhere, in this order, down and to
// the right. The same drawing is in files where it can't be drawn: brand/ (the browser tab's
// icons) and docs/brand/ (the README).

import { el } from "./dom.js";

// "ml" as outlines (JetBrains Mono's, at medium weight), so no font is needed.
const LETTERS = "M29.8 73.46V47.15H34.14V50.51H35.08L34.34 51.51Q34.34 49.3 35.55 47.98Q36.76 46.67 38.74 46.67Q40.89 46.67 42.08 48.34Q43.26 50.01 43.26 52.96L42.1 50.51H43.9L43.14 51.51Q43.14 49.3 44.36 47.98Q45.59 46.67 47.63 46.67Q50.09 46.67 51.48 48.52Q52.88 50.36 52.88 53.44V73.46H48.26V53.55Q48.26 52.08 47.63 51.26Q47 50.45 45.79 50.45Q44.61 50.45 43.95 51.25Q43.29 52.05 43.29 53.51V73.46H39.4V53.55Q39.4 52.05 38.74 51.25Q38.07 50.45 36.86 50.45Q35.65 50.45 35.04 51.25Q34.43 52.05 34.43 53.51V73.46ZM73.83 73.46Q71.39 73.46 69.56 72.47Q67.72 71.48 66.7 69.68Q65.68 67.87 65.68 65.47V43.23H57.04V38.54H70.84V65.47Q70.84 66.99 71.71 67.88Q72.59 68.77 74.05 68.77H82.2V73.46Z";

const sheet = (at, fill) => el("svg:rect", { x: at, y: at, width: 112, height: 112, rx: 24, fill });

// `size` is the whole mark, sheets included; the tile is 28/34 of it. A name for screen
// readers is the caller's: beside the project's name the mark says nothing new.
export function mark(size = 34) {
  return el("svg:svg", { class: "mark", viewBox: "0 0 136 136", width: size, height: size, "aria-hidden": "true" },
    sheet(24, "#ffab1a"), sheet(16, "#ff4f7b"), sheet(8, "#8a63ff"),
    el("svg:rect", { class: "mark-tile", width: 112, height: 112, rx: 24 }), el("svg:path", { class: "mark-ink", d: LETTERS }));
}
