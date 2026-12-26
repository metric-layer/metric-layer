// Short messages at the bottom of the page: a parameter that was dropped from
// the link, something copied. They are said to screen readers and leave on
// their own. A message of a kind ("copy") takes the place of the last of its
// kind, so pressing Copy five times doesn't pile five of them up; messages
// about different things stay together.

import { el } from "./dom.js";
import { icon } from "./icons.js";

export function toast(root, text, { ms = 7000, kind = null } = {}) {
  if (!root) return;
  let stack = root.querySelector(":scope > .toasts");
  if (!stack) {
    stack = el("div", { class: "toasts", role: "status", "aria-live": "polite" });
    root.append(stack);
  }
  const node = el("div", { class: "toast" }, icon("info", 14), el("span", {}, text));
  if (kind) {
    node.dataset.kind = kind;
    for (const last of stack.querySelectorAll(":scope > .toast")) if (last.dataset.kind === kind) last.remove();
  }
  stack.append(node);
  setTimeout(() => node.remove(), ms);
}
