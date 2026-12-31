// The menu of every <select> in the page is ours. A browser draws a <select>'s menu itself, where no
// style reaches, so ownMenus() stops it from opening and opens one that looks as the others do
// (popover.js). The <select> stays what it is, with its value, its options and its change event, so
// nothing that uses one needs to know. One call covers a whole root, and what is added to it later.
//
// The menu is in the browser's top layer, beside its <select>: a popover, a dialog or a card never cuts
// it off. The focus stays on the <select>.

import { el } from "../dom.js";
import { icon } from "../icons.js";

const GAP = 6;
const EDGE = 8;
const TALLEST = 360;

export function ownMenus(root, signal = null) {
  let menu = null; // {select, node, rows, at, stop}
  let typed = "";
  let typedAt = 0;

  function close() {
    if (!menu) return;
    const { node, stop } = menu;
    menu = null;
    stop.abort();
    node.remove();
  }

  function choose(at) {
    const { select, rows } = menu;
    const { option } = rows[at];
    close();
    if (option.disabled || option.selected) return;
    select.value = option.value;
    select.dispatchEvent(new Event("input", { bubbles: true }));
    select.dispatchEvent(new Event("change", { bubbles: true }));
  }

  function go(at) {
    const { rows, node } = menu;
    menu.at = Math.max(0, Math.min(rows.length - 1, at));
    rows.forEach((row, index) => row.node.classList.toggle("at", index === menu.at));
    const { offsetTop: top, offsetHeight: height } = rows[menu.at].node;
    if (top < node.scrollTop) node.scrollTop = top - 6;
    else if (top + height > node.scrollTop + node.clientHeight) node.scrollTop = top + height - node.clientHeight + 6;
  }

  function open(select) {
    close();
    const options = [...select.options].filter((option) => !option.hidden);
    if (select.disabled || !options.length) return;
    const rows = options.map((option, at) => ({ option,
      node: el("div", { class: `menu-item${option.selected ? " on" : ""}`, role: "option", "aria-selected": String(option.selected), ...(option.disabled ? { "aria-disabled": "true" } : {}),
        onclick: () => choose(at) }, el("span", { class: "menu-text" }, option.label || option.textContent), option.selected ? icon("check", 14) : null) }));
    const node = el("div", { class: "own-menu", role: "listbox", popover: "manual", "aria-label": select.getAttribute("aria-label") || "Choices" }, rows.map((row) => row.node));
    const stop = new AbortController();
    menu = { select, node, rows, at: 0, stop };
    select.after(node);
    node.showPopover?.();
    const place = () => {
      const from = select.getBoundingClientRect();
      if (!select.isConnected || from.bottom < 0 || from.top > window.innerHeight) return close();
      node.style.minWidth = `${from.width}px`;
      node.style.maxHeight = `${TALLEST}px`;
      const under = window.innerHeight - from.bottom - GAP - EDGE;
      const over = from.top - GAP - EDGE;
      const up = under < Math.min(node.offsetHeight, 220) && over > under;
      node.style.maxHeight = `${Math.max(96, Math.min(TALLEST, up ? over : under))}px`;
      node.style.left = `${Math.max(EDGE, Math.min(from.left, window.innerWidth - node.offsetWidth - EDGE))}px`;
      node.style.top = `${up ? from.top - GAP - node.offsetHeight : from.bottom + GAP}px`;
    };
    place();
    window.addEventListener("scroll", place, { capture: true, signal: stop.signal });
    window.addEventListener("resize", place, { signal: stop.signal });
    // A press anywhere else, in the page or in a host's document around it.
    window.addEventListener("pointerdown", (event) => {
      const path = event.composedPath();
      if (!path.includes(node) && !path.includes(select)) close();
    }, { capture: true, signal: stop.signal });
    node.addEventListener("mousedown", (event) => event.preventDefault()); // the focus stays where it is
    node.addEventListener("pointermove", (event) => {
      const at = rows.findIndex((row) => row.node.contains(event.target));
      if (at >= 0 && at !== menu?.at) go(at);
    });
    go(Math.max(0, options.findIndex((option) => option.selected)));
  }

  const selectOf = (event) => (event.target instanceof Element ? event.target.closest("select:not([multiple], [size])") : null);
  root.addEventListener("mousedown", (event) => {
    const select = event.button === 0 ? selectOf(event) : null;
    if (!select || typeof HTMLElement.prototype.showPopover !== "function") return; // an old browser keeps its own
    event.preventDefault();
    // A phone would open its own picker for a <select> that takes the focus.
    if (!window.matchMedia("(pointer: coarse)").matches) select.focus({ preventScroll: true });
    if (menu?.select === select) close();
    else open(select);
  }, { signal });

  root.addEventListener("keydown", (event) => {
    const select = selectOf(event);
    if (!select || event.metaKey || event.ctrlKey || typeof HTMLElement.prototype.showPopover !== "function") return;
    const { key } = event;
    const mine = () => {
      event.preventDefault();
      event.stopPropagation();
    };
    if (menu?.select !== select) {
      if (![" ", "Enter", "ArrowDown", "ArrowUp"].includes(key)) return;
      mine();
      open(select);
      return;
    }
    if (key === "Tab") return close();
    if (key === "Escape") {
      mine();
      return close();
    }
    if (key === "Enter" || (key === " " && !typed)) {
      mine();
      return choose(menu.at);
    }
    const to = { ArrowDown: menu.at + 1, ArrowUp: menu.at - 1, Home: 0, End: menu.rows.length - 1 }[key];
    if (to !== undefined) {
      mine();
      return go(to);
    }
    if (key.length !== 1) return;
    mine();
    typed = (Date.now() - typedAt < 700 ? typed : "") + key.toLowerCase();
    typedAt = Date.now();
    setTimeout(() => { if (Date.now() - typedAt >= 690) typed = ""; }, 700);
    const at = menu.rows.findIndex((row) => row.option.label.toLowerCase().startsWith(typed));
    if (at >= 0) go(at);
  }, { capture: true, signal });

  signal?.addEventListener("abort", close, { once: true });
}
