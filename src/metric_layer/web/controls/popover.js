// A popover under a button, inside the page's own root (so the page's styles and
// theme apply, and nothing is drawn in the host's document). On a phone it is a
// full-screen sheet (ml.css), which keeps the focus inside it. Escape and a
// press outside call the handlers the control gives: a date popover cancels on
// both; a filter applies on a press outside. Focus moves in on open and back to
// the button on close.

import { el, keepFocus } from "../dom.js";
import { icon } from "../icons.js";

let serial = 0;

// openPopover(anchor, {label, className, onOutside, onEscape, signal}) -> {node, close(), isOpen()}
// The caller appends its content to `node`. `anchor` sits in a .control, which
// the popover is placed under.
export function openPopover(anchor, { label, className = "", onOutside = null, onEscape = null, signal = null } = {}) {
  const holder = anchor.closest(".control") || anchor.parentElement;
  const node = el("div", { class: `pop ${className}`.trim(), role: "dialog", "aria-label": label, tabindex: "-1", id: `ml-pop-${++serial}` });
  let open = true;

  function close({ focus = true } = {}) {
    if (!open) return;
    open = false;
    document.removeEventListener("pointerdown", outside, true);
    signal?.removeEventListener("abort", gone);
    node.remove();
    anchor.setAttribute("aria-expanded", "false");
    anchor.removeAttribute("aria-controls");
    if (focus) anchor.focus({ preventScroll: true });
  }
  const gone = () => close({ focus: false });
  // A press anywhere else: in the page, or in the host's document around it.
  function outside(event) {
    const path = event.composedPath();
    if (path.includes(node) || path.includes(anchor)) return;
    if (onOutside) onOutside();
    else close({ focus: false });
  }
  node.addEventListener("keydown", (event) => {
    // On a phone the popover is a sheet over the whole page: the focus stays in it.
    keepFocus(node, event, () => getComputedStyle(node).position === "fixed");
    if (event.key !== "Escape") return;
    event.stopPropagation();
    if (onEscape) onEscape();
    else close();
  });

  holder.append(node);
  anchor.setAttribute("aria-expanded", "true");
  anchor.setAttribute("aria-controls", node.id);
  document.addEventListener("pointerdown", outside, true);
  signal?.addEventListener("abort", gone, { once: true });

  return {
    node,
    close,
    isOpen: () => open,
    // Keeps the popover inside the window, and moves focus in. Call once the content is in.
    place(focus = null) {
      node.style.left = "";
      node.style.right = "";
      const box = node.getBoundingClientRect();
      const width = document.documentElement.clientWidth;
      if (box.right > width - 8) {
        const from = holder.getBoundingClientRect();
        node.style.left = `${Math.max(8 - from.left, width - 8 - box.width - from.left)}px`;
      }
      (focus || node).focus({ preventScroll: true });
    },
  };
}

// A button that opens a short list to choose one from (Compare, a split, the
// dashboards): menuButton({label, options: [{value, label, note}], value, onChange, signal})
// -> the .control element. `label` sits above the button, as on the boards.
// `glyph` names an icon to show alone, for a small square button (the theme).
export function menuButton({ label, options, value, onChange, signal = null, className = "", text = null, hideLabel = false, glyph = null }) {
  const current = options.find((option) => option.value === value);
  const button = glyph
    ? el("button", { type: "button", class: "icon-button", "aria-haspopup": "listbox", "aria-expanded": "false" }, icon(glyph, 16))
    : el("button", { type: "button", class: "trigger", "aria-haspopup": "listbox", "aria-expanded": "false" },
      el("span", { class: "trigger-text" }, text ?? (current ? current.label : "")), icon("chevron", 14));
  button.setAttribute("aria-label", `${label}: ${text ?? (current ? current.label : "")}`);
  let pop = null;
  button.addEventListener("click", () => {
    if (pop && pop.isOpen()) {
      pop.close();
      return;
    }
    pop = openPopover(button, { label, className: "menu", signal });
    const items = options.map((option) => {
      const on = option.value === value;
      const item = el("button", { type: "button", role: "option", "aria-selected": String(on), class: `menu-item${on ? " on" : ""}` },
        el("span", { class: "menu-text" }, option.label, option.note ? el("span", { class: "menu-note" }, option.note) : null),
        on ? icon("check", 14) : null);
      if (option.error) item.append(el("span", { class: "menu-error" }, icon("warning", 12), option.error));
      item.addEventListener("click", () => {
        pop.close();
        if (option.value !== value || option.always) onChange(option.value);
      });
      return item;
    });
    const list = el("div", { class: "menu-list", role: "listbox", "aria-label": label }, items);
    list.addEventListener("keydown", (event) => {
      const at = items.indexOf(list.getRootNode().activeElement);
      const to = event.key === "ArrowDown" ? at + 1 : event.key === "ArrowUp" ? at - 1 : event.key === "Home" ? 0 : event.key === "End" ? items.length - 1 : null;
      if (to === null) return;
      event.preventDefault();
      items[(to + items.length) % items.length].focus();
    });
    pop.node.append(list);
    pop.place(items.find((item) => item.classList.contains("on")) || items[0]);
  });
  return el("div", { class: `control ${className}`.trim() }, hideLabel || glyph ? null : el("span", { class: "control-label" }, label), button);
}
