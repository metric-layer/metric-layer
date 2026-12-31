// How one page gives way to the next. The page being left stays on screen until the next one has
// something to show, and that fades in: a press never flashes an empty page, or a skeleton for the
// moment a quick answer takes. What both pages have in the same place (the title and the tabs of
// Developers) stays still, and the line under the tabs slides to the one that was pressed.
//
// ml.js begins a turn when the address moves to another page, and nothing here knows which page
// it is: the first thing the page draws in `main` is what ends the turn.

import { el } from "./dom.js";

const EASE = "cubic-bezier(0.22, 0.8, 0.24, 1)";
const SLOW = 250; // ms a page may take before its skeleton shows
const LATE = 800; // and before a page without one says that it is loading

const still = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches;

// `node` slides from where `from` was (a box, as getBoundingClientRect gives it) to its own place.
export function slide(node, from, pseudoElement = undefined) {
  const to = node.getBoundingClientRect();
  if (still() || !from || !from.width || !to.width) return;
  if (from.left === to.left && from.top === to.top && from.width === to.width) return;
  node.animate([
    { transformOrigin: "0 0", transform: `translate(${from.left - to.left}px, ${from.top - to.top}px) scale(${from.width / to.width}, ${from.height / to.height})` },
    { transformOrigin: "0 0", transform: "none" },
  ], { duration: 280, easing: EASE, pseudoElement });
}

// A part that showed a skeleton (`wait`, a box inside `part`) has its answer, and `draw` fills it
// under that box. The one fades into the other in the same place, so nothing blinks. `draw` leaves
// what has the class `leaving` where it is: put back in, the skeleton would start again.
export function giveWay(parts, draw) {
  for (const [, wait] of parts) wait.classList.add("leaving");
  draw();
  for (const [part, wait] of parts) {
    if (still()) {
      wait.remove();
      continue;
    }
    for (const node of part.children) if (node !== wait) node.animate([{ opacity: 0 }, { opacity: 1 }], { duration: 320, easing: "ease-out" });
    const gone = wait.animate([{ opacity: 1 }, { opacity: 0 }], { duration: 320, easing: "ease-out", fill: "forwards" });
    gone.onfinish = () => wait.remove();
  }
}

// The turns of one page area. toTop() puts the reader at the top of the page that comes in.
export function pageTurns(main, toTop) {
  let watcher = null; // sees the next page's first drawing; null when no turn is under way
  let timer = null;
  let slow = false; // the page has taken SLOW: a skeleton given now shows at once
  let old = []; // what the page being left has on screen
  let line = null; // where the line under its tabs was, when it has tabs: {left, width} in their row
  let focused = false; // the keyboard was on one of those tabs
  let back = false;
  let loading = null; // () => nodes: what a page that takes long shows
  let waits = false; // that is what is being drawn
  let due = []; // what changes together with the page

  const tabs = () => main.querySelector(".line-tabs");
  function note() {
    old = [...main.childNodes];
    const row = tabs();
    const mark = row && row.querySelector(".line-tab-mark");
    line = mark ? { left: mark.getBoundingClientRect().left - row.getBoundingClientRect().left, width: mark.getBoundingClientRect().width } : null;
    focused = Boolean(row && row.contains(main.getRootNode().activeElement));
  }
  function stop() {
    clearTimeout(timer);
    watcher?.disconnect();
    watcher = null;
  }
  function settle() {
    for (const change of due.splice(0)) change();
    toTop();
  }

  // The next page has drawn, and the browser has not painted it yet.
  function arrive() {
    if (!watcher) return;
    const more = waits; // only its skeleton so far: the page itself is still to come
    waits = false;
    clearTimeout(timer);
    for (const node of old) if (node.parentNode === main) node.remove(); // a page that adds to what is there
    settle();
    const row = line && tabs();
    if (row) {
      const mark = row.querySelector(".line-tab-mark");
      const at = row.getBoundingClientRect();
      if (mark) slide(mark, { left: at.left + line.left, width: line.width, top: mark.getBoundingClientRect().top, height: mark.getBoundingClientRect().height });
      if (focused) row.querySelector(".line-tab.on")?.focus({ preventScroll: true });
    }
    if (!still()) {
      const frames = [{ opacity: 0, transform: back ? "none" : "translateY(6px)" }, { opacity: 1, transform: "none" }];
      for (const node of row ? after(row) : [main]) node.animate(frames, { duration: 260, easing: EASE });
    }
    if (more) {
      watcher.takeRecords();
      note();
    } else stop();
  }

  function wait() {
    clearTimeout(timer);
    waits = true;
    main.replaceChildren(...(loading ? loading() : [el("p", { class: "muted" }, "Loading…")]));
  }

  // What comes after `node` on the page: beside it, and beside each box it is in.
  function after(node) {
    const found = [];
    for (let at = node; at && at !== main; at = at.parentNode) {
      for (let next = at.nextElementSibling; next; next = next.nextElementSibling) found.push(next);
    }
    return found;
  }

  return {
    // The reader is on the way to another page; `returns` when by Back or Forward.
    begin({ returns = false } = {}) {
      stop();
      due = [];
      waits = false;
      back = returns;
      loading = null;
      slow = false;
      note();
      watcher = new MutationObserver(arrive);
      watcher.observe(main, { childList: true });
      timer = setTimeout(() => {
        slow = true;
        if (loading) wait();
        else timer = setTimeout(wait, LATE - SLOW);
      }, SLOW);
    },
    going: () => watcher !== null,
    // What to show when the page takes long, instead of "Loading…".
    loading(make) {
      loading = make;
      if (watcher && slow) wait();
    },
    // Changes the frame around the page together with the page: at once when no turn is under way.
    together(change) {
      if (watcher) due.push(change);
      else change();
    },
    // The page is about to draw, and keeps the reader's place while it does (dom.js's steadily):
    // that place is the top of the new page, not where the reader was in the old one.
    drawing() { if (watcher) settle(); },
    stop,
  };
}
