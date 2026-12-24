// A sparkline: a tiny hand-written SVG line with its own scale (contracts.md
// 2.4.5, 2.5.9). It shows whole periods only: the week that holds today has fewer
// days than the others, so drawing it would end every line in a fall that didn't
// happen. When that leaves fewer than two points, all of them are drawn, and the
// last one is marked open.
//
// A line drawn with `tip` can be read point by point (sparkTips, below): the
// pointer, a finger or the arrow keys pick a point, a marker sits on it, and a
// tooltip names its period and value in the big chart's words. Nothing is added
// to the page until then, so a line at rest is the same picture as before.

import { el } from "./dom.js";
import { fmt, partialText, periodTitle } from "./format.js";
import { pointTip, tipNode } from "./tooltip.js";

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

// What a line's tooltip reads: the line -> {found, xs, ys, width, height, partial, grain, info, name, labels, today}.
const DRAWN = new WeakMap();

// sparkline([["2026-09-28", 55123], …], {"2026-12-14": {days, of, toDate}}, {width, height, label, tip, tabindex})
//   tip: {grain, info, name, labels, today} makes the line readable by sparkTips: the grain
//     and the server's labels name a period, the metric's info formats a value, and `name`
//     says what the value is. tabindex: 0 for a tab stop, -1 for one that the arrow keys reach.
export function sparkline(points, partial = {}, { width = 132, height = 36, label = null, tip = null, tabindex = null } = {}) {
  const found = sparkPoints(points, partial);
  const svg = el("svg:svg", { class: "spark", width, height, viewBox: `0 0 ${width} ${height}` });
  if (label) {
    svg.setAttribute("role", "img");
    svg.setAttribute("aria-label", label);
  } else {
    svg.setAttribute("aria-hidden", "true");
  }
  if (found.length < 2) return svg;
  const open = cut(found[found.length - 1], partial);
  svg.append(el("svg:path", {}), el("svg:circle", { r: 3, class: open ? "" : "whole" }));
  SHAPES.set(svg, { found, partial, height, tip });
  shape(svg, width);
  if (tip) {
    svg.classList.add("live"); // a finger slides along it; the page still scrolls up and down (ml.css)
    if (tabindex != null) svg.setAttribute("tabindex", String(tabindex));
  }
  return svg;
}

// Draws a line's path and marker for a width, and what its tooltip reads.
const SHAPES = new WeakMap(); // the line -> {found, partial, height, tip}
function shape(svg, width) {
  const { found, partial, height, tip } = SHAPES.get(svg);
  const values = found.map((p) => Number(p[1]));
  const low = Math.min(...values), high = Math.max(...values);
  const pad = 5; // room for the marker
  const x = (i) => pad + (i * (width - 2 * pad)) / (found.length - 1);
  const y = (v) => (high === low ? height / 2 : pad + (1 - (v - low) / (high - low)) * (height - 2 * pad));
  svg.setAttribute("viewBox", `0 0 ${width} ${height}`);
  svg.querySelector("path").setAttribute("d", values.map((v, i) => `${i ? "L" : "M"}${x(i).toFixed(1)} ${y(v).toFixed(1)}`).join(" "));
  const marker = svg.querySelector("circle");
  marker.setAttribute("cx", x(found.length - 1).toFixed(1));
  marker.setAttribute("cy", y(values[values.length - 1]).toFixed(1));
  if (tip) DRAWN.set(svg, { ...tip, found, partial, width, height, xs: values.map((_, i) => x(i)), ys: values.map(y) });
}

// Keeps a line as wide as the room its card gives it, at one height: drawn again for each width,
// so a wide one isn't a tall one. Returns what stops it.
export function fitSparkline(svg) {
  if (!SHAPES.has(svg) || typeof ResizeObserver !== "function") return () => {};
  let drawn = 0;
  const watch = new ResizeObserver(([entry]) => {
    const width = Math.round(entry.contentRect.width);
    if (width < 24 || width === drawn) return;
    drawn = width;
    shape(svg, width);
  });
  watch.observe(svg);
  return () => watch.disconnect();
}

// ---- reading a line point by point --------------------------------------------------------

// A point's tooltip, titled and marked as the big chart's is (blocks/timechart.js): the
// period's title, "to date" on the period that holds today, and the days a cut period covers.
function pointTipNode(drawn, index) {
  const [period, value] = drawn.found[index];
  const p = drawn.partial && drawn.partial[period];
  const short = Boolean(p) && p.days < p.of;
  return tipNode({
    title: periodTitle(period, drawn.grain, { labels: drawn.labels, today: drawn.today }),
    chip: p && p.toDate ? "to date" : short ? "partial" : null,
    groups: [{ rows: [{ name: drawn.name, value: fmt(value, drawn.info) }] }],
    notes: short ? [partialText(period, drawn.grain, p, null, drawn.today, drawn.labels)] : [],
  });
}

// The same point in one sentence, for a screen reader: "30 Nov – 6 Dec: $106,181".
function pointText(drawn, index) {
  const [period, value] = drawn.found[index];
  const p = drawn.partial && drawn.partial[period];
  const cutShort = p && p.days < p.of ? `, ${p.days} of ${p.of} days` : "";
  return `${periodTitle(period, drawn.grain, { labels: drawn.labels, today: drawn.today })}: ${fmt(value, drawn.info)}${p && p.toDate ? ", to date" : ""}${cutShort}`;
}

// Says a sentence to a screen reader through one polite live region per page, made the
// first time the keyboard reads a point. The line itself stays role="img" with a label
// that sums it up. A slider would get the arrow keys announced for free, but a slider is
// a control that changes something, and this changes nothing; so the line is a picture
// that can be read, and what the arrow keys land on is said here.
function say(root, text) {
  let region = root.querySelector(":scope > .spark-said");
  if (!region) {
    region = el("div", { class: "sr spark-said", "aria-live": "polite", "aria-atomic": "true" });
    root.append(region);
  }
  region.textContent = text;
}

// Makes every line inside `container` that was drawn with `tip` readable, with one set of
// listeners on the container: a table of hundreds of lines costs the same as one, and the
// marker and the tooltip are made when a point is first read.
//
//   find(target, event) -> the line an event is about, or null. The caller decides how
//     generous that is (a stat: a few pixels around the line; a table: the whole cell).
//   rows: true when the lines sit in rows (a table): Up and Down move to the line above
//     and below, keeping the period, and only one line of the container is a tab stop.
//
// - Pointer: the nearest point to the pointer, anywhere over the line's box.
// - Finger: a tap reads the nearest point and the tooltip stays; sliding moves it; a tap
//   elsewhere, or scrolling, puts it away. The tap's click stops here, so a row that
//   filters the page when clicked doesn't when a finger meant to read its line.
// - Keyboard: focus reads the latest point; Left, Right, Home and End move along the
//   line; Escape hides the tooltip and only it (tooltip.js).
//
// Returns {hide, dispose}.
export function sparkTips(container, find, { rows = false } = {}) {
  const tip = pointTip();
  let at = null; // {svg, index, by: "pointer" | "finger" | "keys"}
  let mark = null, guide = null; // the marker on the point being read, and the hairline through it
  let down = false; // a finger is on a line
  let touched = -Infinity; // when a finger last went down on a line
  let carry = null; // the point to read on the line the keyboard is moving to
  let watched = null;

  const targetOf = (event) => (event.composedPath ? event.composedPath()[0] : event.target);
  const lineOf = (event) => {
    const target = targetOf(event);
    const svg = target instanceof Element && container.contains(target) ? find(target, event) : null;
    return svg && DRAWN.has(svg) ? svg : null;
  };
  const nearest = (svg, event) => {
    const drawn = DRAWN.get(svg), box = svg.getBoundingClientRect();
    const x = ((event.clientX - box.left) * drawn.width) / (box.width || 1);
    const step = drawn.xs[1] - drawn.xs[0];
    return Math.round((x - drawn.xs[0]) / step);
  };

  function place() {
    const drawn = DRAWN.get(at.svg), box = at.svg.getBoundingClientRect();
    // Above the whole line, not above the point: the tooltip then moves along one level, and never sits on the point.
    tip.place({ x: box.left + (drawn.xs[at.index] * box.width) / drawn.width, top: box.top, bottom: box.bottom });
  }

  function hide() {
    if (!at) return;
    at = null;
    mark?.remove();
    guide?.remove();
    mark = guide = null;
    tip.hide();
    unwatch();
  }

  function show(svg, index, by) {
    const drawn = DRAWN.get(svg), root = svg.closest(".ml");
    if (!drawn || !root) return;
    const i = Math.max(0, Math.min(drawn.found.length - 1, index));
    if (at && at.svg === svg && at.index === i) { // the same point: nothing moves
      at.by = by;
      return;
    }
    if (!mark || mark.parentNode !== svg) {
      mark?.remove();
      guide?.remove();
      // The hairline goes under the line and the marker over it. It tells the marker from the dot the line ends in.
      guide = el("svg:line", { class: "spark-guide", y1: 0, y2: drawn.height });
      mark = el("svg:circle", { class: "spark-mark", r: 5 });
      svg.prepend(guide);
      svg.append(mark);
    }
    guide.setAttribute("x1", drawn.xs[i].toFixed(1));
    guide.setAttribute("x2", drawn.xs[i].toFixed(1));
    mark.setAttribute("cx", drawn.xs[i].toFixed(1));
    mark.setAttribute("cy", drawn.ys[i].toFixed(1));
    const first = !at;
    at = { svg, index: i, by };
    tip.show(root, pointTipNode(drawn, i));
    place();
    if (first) watch(svg);
    if (by === "keys") say(root, pointText(drawn, i));
  }

  // While a tooltip shows: a tap elsewhere puts a finger's tooltip away, and scrolling
  // moves the line from under a fixed tooltip, so it goes too (the keyboard's stays with
  // its line: focus itself may scroll the page). Scroll events don't leave a shadow
  // root, so its own root listens as well as the window.
  function watch(svg) {
    const tree = svg.getRootNode();
    const onDown = (event) => {
      if (at && at.by === "finger" && !lineOf(event)) hide();
    };
    const onScroll = () => {
      if (!at) return;
      if (at.by === "keys") place();
      else hide();
    };
    const targets = tree === document ? [window] : [window, tree];
    document.addEventListener("pointerdown", onDown, true);
    for (const each of targets) each.addEventListener("scroll", onScroll, { capture: true, passive: true });
    window.addEventListener("resize", hide);
    watched = () => {
      document.removeEventListener("pointerdown", onDown, true);
      for (const each of targets) each.removeEventListener("scroll", onScroll, { capture: true });
      window.removeEventListener("resize", hide);
    };
  }
  function unwatch() {
    watched?.();
    watched = null;
  }

  const on = {
    pointermove(event) {
      if (event.pointerType === "touch") {
        if (down && at && at.by === "finger") show(at.svg, nearest(at.svg, event), "finger");
        return;
      }
      const svg = lineOf(event);
      if (svg) show(svg, nearest(svg, event), "pointer");
      else if (at && at.by === "pointer") hide();
    },
    pointerleave(event) {
      if (event.pointerType !== "touch" && at && at.by === "pointer") hide();
    },
    pointerdown(event) {
      if (event.pointerType !== "touch") return;
      const svg = lineOf(event);
      if (!svg) return;
      down = true;
      touched = event.timeStamp;
      show(svg, nearest(svg, event), "finger");
    },
    pointerup() {
      down = false;
    },
    // A press on a line doesn't take the keyboard's focus: it would draw the focus ring around a line a finger only read.
    mousedown(event) {
      if (DRAWN.has(event.target.closest?.(".spark"))) event.preventDefault();
    },
    // The browser took the finger for a scroll: the line moves away, and so does the tooltip.
    pointercancel() {
      down = false;
      if (at && at.by === "finger") hide();
    },
    focusin(event) {
      const svg = event.target;
      if (!DRAWN.has(svg)) return;
      // Only the keyboard's focus reads the latest point: a click or a tap focuses the line too, and has its own point.
      if (svg.matches(":focus-visible")) show(svg, carry ?? Infinity, "keys");
      carry = null;
    },
    focusout(event) {
      if (at && at.svg === event.target) hide();
    },
    keydown(event) {
      const svg = event.target;
      const drawn = DRAWN.get(svg);
      if (!drawn || event.altKey || event.ctrlKey || event.metaKey) return;
      const now = at && at.svg === svg ? at.index : drawn.found.length - 1;
      if (event.key === "Escape") {
        if (!at || at.svg !== svg) return;
        // Escape hides the tooltip and stops there: what holds it (full screen) stays open.
        hide();
      } else if (event.key === "ArrowLeft" || event.key === "ArrowRight") {
        show(svg, at && at.svg === svg ? now + (event.key === "ArrowLeft" ? -1 : 1) : now, "keys");
      } else if (event.key === "Home" || event.key === "End") {
        show(svg, event.key === "Home" ? 0 : Infinity, "keys");
      } else if (rows && (event.key === "ArrowUp" || event.key === "ArrowDown")) {
        // The line above or below in the same column, at the same period: one week, read down the rows.
        const column = svg.closest("td, th")?.cellIndex;
        const lines = [...container.querySelectorAll(".spark[tabindex]")].filter((each) => each.closest("td, th")?.cellIndex === column);
        const next = lines[lines.indexOf(svg) + (event.key === "ArrowUp" ? -1 : 1)];
        if (next) {
          svg.setAttribute("tabindex", "-1");
          next.setAttribute("tabindex", "0");
          carry = now;
          next.focus();
        }
      } else {
        return;
      }
      event.preventDefault();
      event.stopPropagation();
    },
  };
  // A finger's tap on a line reads it and does nothing else: the click it ends in stops
  // before the row it sits in (a row's click filters the page). A mouse's click goes on
  // as before: the mouse reads by hovering, and the whole row stays one thing to click.
  const onClick = (event) => {
    const finger = event.pointerType ? event.pointerType === "touch" : event.timeStamp - touched < 700;
    if (finger && lineOf(event)) event.stopPropagation();
  };
  for (const [name, handler] of Object.entries(on)) container.addEventListener(name, handler);
  container.addEventListener("click", onClick, true);

  return {
    hide,
    dispose() {
      hide();
      for (const [name, handler] of Object.entries(on)) container.removeEventListener(name, handler);
      container.removeEventListener("click", onClick, true);
    },
  };
}
