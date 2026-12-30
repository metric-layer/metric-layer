// Builds DOM nodes. Text goes in as text nodes and attributes as attributes, never
// as HTML, so names and values from files, AI or the warehouse can't become markup.

const SVG = "http://www.w3.org/2000/svg";

// el("div", {class: "card", onclick: f}, "text", child, [more]); "svg:path" for SVG.
export function el(tag, attrs = {}, ...children) {
  const node = tag.startsWith("svg:") ? document.createElementNS(SVG, tag.slice(4)) : document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.setAttribute("class", value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child != null) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

// Keeps the keyboard's focus inside a dialog that covers the page (the phone's drawer, a
// popover shown as a sheet, full screen): Tab from the last control goes to the first, and
// Shift+Tab from the first to the last. Call it from the dialog's keydown; `when()` may say
// the dialog isn't covering the page right now (a popover on a wide screen).
export function keepFocus(node, event, when = () => true) {
  if (event.key !== "Tab" || !when()) return;
  const list = [...node.querySelectorAll("button, [href], input, select, textarea, [tabindex]:not([tabindex='-1'])")]
    .filter((each) => !each.disabled && each.getClientRects().length);
  if (!list.length) {
    event.preventDefault();
    return;
  }
  const active = node.getRootNode().activeElement;
  const edge = event.shiftKey ? list[0] : list[list.length - 1];
  if (active === edge || !node.contains(active)) {
    event.preventDefault();
    (event.shiftKey ? list[list.length - 1] : list[0]).focus();
  }
}

// What scrolls `node`: a box a host put the page in, or the window.
export function scrollerOf(node) {
  for (let at = node; at; at = at.parentNode || at.host) {
    if (at instanceof Element && at !== document.documentElement && at !== document.body
      && at.scrollHeight > at.clientHeight + 1 && /auto|scroll/.test(getComputedStyle(at).overflowY)) return at;
  }
  return document.scrollingElement || document.documentElement;
}

// How much of the page is in view. Safari on a phone or a tablet folds its toolbar away as the
// reader scrolls, and the window is then taller than clientHeight says: room worked out from that
// alone is too short, and the page slides up a little more with every scroll it causes.
const inView = (scroller) => (scroller === (document.scrollingElement || document.documentElement) ? Math.max(scroller.clientHeight, window.innerHeight) : scroller.clientHeight);

const spare = new WeakMap(); // page -> what gives back the room it was lent

// Draws a part of the page again without moving what the reader is looking at. A part that is
// emptied and filled makes the page shorter for a moment, and a browser that is scrolled down then
// moves up and stays there (Safari above all). So the part keeps its height while `draw` runs. When
// the new content is shorter for good (a search that leaves three rows), `page` keeps enough room
// below for the same scroll position, and gives it back as the reader scrolls up. `anchor` is what
// stays where it is on screen when `node` is above what the reader is looking at.
export function steadily(node, page, draw, anchor = null) {
  if (!node.isConnected) return draw();
  const scroller = scrollerOf(node);
  let top = scroller.scrollTop;
  const held = anchor && anchor.isConnected ? anchor.getBoundingClientRect().top + top : null;
  spare.get(page)?.();
  node.style.minHeight = `${node.offsetHeight}px`;
  try {
    return draw();
  } finally {
    node.style.minHeight = "";
    if (held !== null) top = Math.max(0, top + anchor.getBoundingClientRect().top + scroller.scrollTop - held);
    if (scroller.scrollTop !== top || top + inView(scroller) > scroller.scrollHeight) {
      // How far the page's end is from where the window's end has to be. (A page shorter than the
      // window says it is as high as the window, so scrollHeight alone can't tell.)
      const own = page.offsetHeight;
      const above = scroller === (document.scrollingElement || document.documentElement) ? 0 : scroller.getBoundingClientRect().top;
      const end = page.getBoundingClientRect().bottom - above + scroller.scrollTop;
      const lack = Math.ceil(top + inView(scroller) - end);
      if (lack > 0) page.style.minHeight = `${own + lack}px`;
      scroller.scrollTop = top;
      if (lack > 0) lend(page, scroller, own, lack, top);
    }
  }
}

// Puts the reader back where they were (Back, Forward, a reload): `top` down what scrolls `page`.
// A page that is not that long yet (a part of it is still being read) is lent the room, as
// steadily() lends it, and gives it back as the reader scrolls up.
export function scrollBack(page, top) {
  if (!page.isConnected) return;
  const scroller = scrollerOf(page);
  spare.get(page)?.();
  const own = page.offsetHeight;
  const above = scroller === (document.scrollingElement || document.documentElement) ? 0 : scroller.getBoundingClientRect().top;
  const end = page.getBoundingClientRect().bottom - above + scroller.scrollTop;
  const lack = Math.ceil(top + inView(scroller) - end);
  if (lack > 0) page.style.minHeight = `${own + lack}px`;
  scroller.scrollTop = top;
  if (lack > 0) lend(page, scroller, own, lack, top);
}

function lend(page, scroller, own, lack, top) {
  const target = scroller === (document.scrollingElement || document.documentElement) ? window : scroller;
  const back = () => {
    target.removeEventListener("scroll", trim);
    page.style.minHeight = "";
    spare.delete(page);
  };
  const trim = () => {
    const left = lack - Math.max(0, top - scroller.scrollTop);
    if (left <= 0 || scroller.scrollTop <= 0) back();
    else page.style.minHeight = `${own + left}px`;
  };
  target.addEventListener("scroll", trim, { passive: true });
  spare.set(page, back);
}
