// A segment (contract Part 11, D13.1 and D13.3; board P11-Filters, "Segments"): a
// named OR group written in the dashboard's file, which people switch on or off:
// `Social or big orders`. The link remembers a change as s.<index>=1 or 0, index being
// the filter's place in the file, and a request lists the segments switched on
// (segments: [5]). "What is inside" lists its conditions in the builder's words and
// says where to change them.

import { el } from "../dom.js";
import { icon } from "../icons.js";
import { openPopover } from "../controls/popover.js";
import { insideList } from "./builder.js";

// segmentControl(ctx, options) -> the .control element
//   name, index   the segment's name and its place in describe.filters
//   on            switched on now
//   where         its tree (describe's `where`), for "what is inside"
//   file          the dashboard's file, where it is written
//   labels        a labelBook; ready: a promise that more labels have come
//   onToggle(on)
export function segmentControl(ctx, { name, index, on, where, file, labels, ready = null, onToggle }) {
  const toggle = el("button", { type: "button", class: "segment-switch", role: "switch", "aria-checked": String(on) },
    el("span", { class: "segment-knob", "aria-hidden": "true" }), el("span", { class: "segment-name" }, name));
  toggle.addEventListener("click", () => onToggle(!on));
  const info = el("button", { type: "button", class: "segment-info", "aria-haspopup": "dialog", "aria-expanded": "false", "aria-label": `What is in ${name}` }, icon("info", 15));
  const control = el("div", { class: "control control-segment" },
    el("span", { class: "control-label" }, "Segment"),
    el("div", { class: `segment-box${on ? " on" : ""}` }, toggle, info));
  control.dataset.filter = String(index);
  let pop = null;
  info.addEventListener("click", () => {
    if (pop && pop.isOpen()) {
      pop.close();
      return;
    }
    pop = openPopover(info, { label: name, className: "segment-pop", signal: ctx.signal });
    const list = el("ul", { class: "segment-list" });
    const lead = el("p", { class: "segment-lead" });
    const fill = () => {
      if (!where) {
        lead.textContent = "";
        list.replaceChildren();
        return;
      }
      const inside = insideList(where, labels);
      lead.textContent = inside.kind === "any" ? "Rows where any of these is true" : "Rows where all of these are true";
      list.replaceChildren(...inside.items);
    };
    fill();
    ready?.then(() => {
      if (pop.isOpen()) fill();
    });
    pop.node.append(...[
      el("div", { class: "sheet-head" }, el("h2", {}, name),
        el("button", { type: "button", class: "icon-button", "aria-label": "Close", onclick: () => pop.close() }, icon("x", 16))),
      el("div", { class: "segment-body" }, el("h3", { class: "segment-title" }, name), lead, list),
      file ? el("p", { class: "segment-file" }, icon("file", 13), el("span", {}, "Written in ", el("code", {}, file), ". Change it there.")) : null,
    ].filter(Boolean));
    pop.place();
  });
  return control;
}
