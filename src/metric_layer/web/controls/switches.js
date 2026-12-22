// The grain switch and the Compare menu (contracts.md 2.4.8; board 2).
//
// The grain switch draws the file's options with the server's labels
// (describe.grain.options and .labels). A grain is off, with its reason one
// hover, focus or tap away, when the range is shorter than one of its periods
// (2.4.2 rule 8): the server says which grains a range allows.

import { el } from "../dom.js";
import { attachTip } from "../tooltip.js";
import { menuButton } from "./popover.js";

const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

export const grainLabel = (grain, labels) => (labels && typeof labels[grain] === "string" ? labels[grain] : capital(String(grain)));

export const textTip = (text) => el("div", { class: "tip dark", role: "tooltip" }, text);

// grainSwitch({options, labels, value, allowed, rangeLabel, onChange}) -> the .control element
export function grainSwitch({ options, labels = null, value, allowed = null, rangeLabel = "This range", onChange, onDispose = () => {} }) {
  const group = el("div", { class: "segmented", role: "group", "aria-label": "Grain" });
  for (const grain of options) {
    const name = grainLabel(grain, labels);
    const off = Array.isArray(allowed) && !allowed.includes(grain);
    const reason = off ? `${rangeLabel} is shorter than one ${name.toLowerCase()}.` : null;
    const button = el("button", { type: "button", class: `seg${grain === value ? " on" : ""}`, "aria-pressed": String(grain === value) }, name,
      reason ? el("span", { class: "sr" }, `. ${reason}`) : null);
    button.dataset.grain = grain;
    if (off) {
      button.setAttribute("aria-disabled", "true");
      onDispose(attachTip(button, () => textTip(reason)));
    }
    button.addEventListener("click", () => {
      if (off) {
        button.focus(); // a tap shows the reason
        return;
      }
      if (grain !== value) onChange(grain);
    });
    group.append(button);
  }
  return el("div", { class: "control control-grain" }, el("span", { class: "control-label" }, "Grain"), group);
}

const COMPARE = { none: "Off", previous_period: "Previous period", previous_year: "Previous year" };
export const OPEN_RANGE = "Comparing needs a range with a start and an end.";

// compareMenu({options, value, open, onChange, signal}) -> the .control element.
// `open` is true for a range with no start or no end, which can't be compared.
export function compareMenu({ options, value, open = false, onChange, signal }) {
  const control = menuButton({
    label: "Compare",
    options: options.map((option) => ({ value: option, label: COMPARE[option] || capital(String(option).replace(/_/g, " ")) })),
    value, onChange, signal, className: "control-compare",
  });
  if (open && value !== "none") control.append(el("span", { class: "control-note" }, OPEN_RANGE));
  return control;
}
