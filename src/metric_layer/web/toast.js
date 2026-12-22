// Short messages at the bottom of the page: a parameter that was dropped from
// the link, something copied. They are said to screen readers and leave on
// their own.

import { el } from "./dom.js";
import { icon } from "./icons.js";

export function toast(root, text, { ms = 7000 } = {}) {
  if (!root) return;
  let stack = root.querySelector(":scope > .toasts");
  if (!stack) {
    stack = el("div", { class: "toasts", role: "status", "aria-live": "polite" });
    root.append(stack);
  }
  const node = el("div", { class: "toast" }, icon("info", 14), el("span", {}, text));
  stack.append(node);
  setTimeout(() => node.remove(), ms);
}
