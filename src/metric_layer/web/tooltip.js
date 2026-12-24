// Tooltips, built as DOM nodes with textContent: names and values from files, AI
// or the warehouse can never become markup (contracts.md 2.5.9). Charts hand
// these nodes to ECharts, which accepts an element from a tooltip formatter;
// plain elements of the page (a bar, a stat's change) show them with attachTip.

import { el } from "./dom.js";

// The small mark beside a name: a square (areas, columns, bars), a line, or a dashed line.
export function key(color, shape = "square") {
  const node = el("span", { class: `key${shape === "square" ? "" : ` ${shape}`}`, "aria-hidden": "true" });
  if (color) node.style.setProperty("--key", color);
  return node;
}

// tipNode({title, chip, groups: [{label, rows: [{color, shape, name, value, extra}]}], notes})
export function tipNode({ title, chip = null, groups = [], notes = [] }) {
  const node = el("div", { class: "tip", role: "tooltip" },
    el("div", { class: "tip-head" }, el("span", {}, title), chip ? el("span", { class: "tip-chip" }, chip) : null));
  for (const group of groups) {
    if (group.label) node.append(el("div", { class: "tip-group" }, group.label));
    for (const row of group.rows) {
      node.append(el("div", { class: "tip-row" },
        el("span", { class: "tip-name" }, row.color ? key(row.color, row.shape) : null, row.name),
        el("span", { class: "tip-value" }, row.value, row.extra ? el("span", { class: "tip-extra" }, ` · ${row.extra}`) : null)));
    }
  }
  for (const note of notes) node.append(el("div", { class: "tip-note" }, note));
  return node;
}

// Shows build()'s node beside `target` while the pointer is over it or it has
// the keyboard's focus. Escape hides it, and only it: a second Escape reaches
// whatever the target sits in. The node lives inside the page's own
// root, so the page's styles and theme apply.
export function attachTip(target, build) {
  let shown = null;
  const hide = () => {
    shown?.remove();
    shown = null;
  };
  const show = () => {
    hide();
    const root = target.closest(".ml");
    if (!root) return;
    shown = build();
    if (!shown) return;
    shown.classList.add("float");
    root.append(shown);
    const at = target.getBoundingClientRect();
    const size = shown.getBoundingClientRect();
    const left = Math.max(8, Math.min(at.left, window.innerWidth - size.width - 8));
    const above = at.top - size.height - 8;
    shown.style.left = `${left}px`;
    shown.style.top = `${above >= 8 ? above : at.bottom + 8}px`;
  };
  target.addEventListener("pointerenter", show);
  target.addEventListener("pointerleave", hide);
  target.addEventListener("focus", show);
  target.addEventListener("blur", hide);
  target.addEventListener("keydown", (event) => {
    if (event.key !== "Escape" || !shown) return;
    // Escape hides the tooltip and stops there: what holds it (full screen, a popover) stays open.
    hide();
    event.preventDefault();
    event.stopPropagation();
  });
  return hide;
}

// A tooltip that follows a point (a sparkline's): show(root, node) puts the node in the
// page's root, or its content into the tooltip already there, so moving from point to
// point changes the words without a flicker; place({x, top, bottom}) centres it over
// `x`, above `top`, or under `bottom` when the window has no room above. It is fixed to
// the window and kept inside it, so no card or scroll box clips it, and it never sits on
// the thing between top and bottom.
export function pointTip() {
  let shown = null;
  return {
    show(root, node) {
      if (shown && shown.parentNode === root) {
        shown.replaceChildren(...node.childNodes);
        return;
      }
      shown?.remove();
      shown = node;
      shown.classList.add("float", "follow");
      root.append(shown);
    },
    place({ x, top, bottom }) {
      if (!shown) return;
      const size = shown.getBoundingClientRect();
      const wide = document.documentElement.clientWidth, high = window.innerHeight;
      const left = Math.max(8, Math.min(x - size.width / 2, wide - size.width - 8));
      const above = top - size.height - 8;
      const under = bottom + 8;
      // Whole pixels, so the text never blurs between two.
      shown.style.left = `${Math.round(left)}px`;
      shown.style.top = `${Math.round(above >= 8 || under + size.height > high ? Math.max(8, above) : under)}px`;
    },
    hide() {
      shown?.remove();
      shown = null;
    },
  };
}
