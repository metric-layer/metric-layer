// Full screen (contract Part 12, 12.2.9; board P12-BlockMenu): a block over the
// whole window, inside the page's own root: its title, the block at full size
// with its legend and status line, and Close. It is an overlay, not the
// browser's fullscreen API (iPhone Safari has that for video only), so the
// browser's tabs and address bar stay. Focus moves in and is kept in; Escape
// and Close ask the caller to close, which also puts the focus back.

import { el } from "./dom.js";
import { icon } from "./icons.js";

// openFullscreen(root, {title, className, onClose}) -> {node, body, close()}
//   root: the page's .ml element.  body: where the caller draws the block.
//   onClose(): Escape or Close was used; the caller decides (the link changes), then calls close().
export function openFullscreen(root, { title, className = "", onClose }) {
  const closeButton = el("button", { type: "button", class: "plain fullscreen-close", onclick: () => onClose() }, icon("x", 14), "Close");
  const body = el("section", { class: `full-card ${className}`.trim() });
  const node = el("div", { class: "fullscreen", role: "dialog", "aria-modal": "true", "aria-label": `${title}, full screen` },
    el("div", { class: "fullscreen-head" }, el("h2", {}, title), closeButton), body);
  const focusable = () => [...node.querySelectorAll("button, [href], input, select, textarea, [tabindex]:not([tabindex='-1'])")]
    .filter((each) => !each.disabled && each.getClientRects().length);
  node.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      if (event.defaultPrevented) return;
      event.preventDefault();
      onClose();
      return;
    }
    if (event.key !== "Tab") return;
    const list = focusable();
    if (!list.length) return;
    const active = node.getRootNode().activeElement;
    const edge = event.shiftKey ? list[0] : list[list.length - 1];
    if (active === edge || !node.contains(active)) {
      event.preventDefault();
      (event.shiftKey ? list[list.length - 1] : list[0]).focus();
    }
  });
  root.append(node);
  root.classList.add("has-fullscreen");
  closeButton.focus({ preventScroll: true });
  let open = true;
  return {
    node, body,
    isOpen: () => open,
    close() {
      if (!open) return;
      open = false;
      node.remove();
      if (!root.querySelector(":scope > .fullscreen")) root.classList.remove("has-fullscreen");
    },
  };
}
