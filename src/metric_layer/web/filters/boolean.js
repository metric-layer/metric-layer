// A yes-or-no filter (contract Part 11, D13.3 and D13.4): true, false or All, in a
// menu like Compare's. In the link it is f.<dim>=true or false (an empty f.<dim>= is
// All where the file's default isn't); a request carries {"op": "=", "values": [true]},
// and ml writes `{{ Dimension('order__is_paid') }} = true`. The words are the
// builder board's: Yes and No ("is yes", "is no" in a condition).

import { el } from "../dom.js";
import { menuButton } from "../controls/popover.js";
import { removeButton } from "./number.js";

export const BOOLEAN_CHOICES = [
  { value: "all", label: "All" },
  { value: "true", label: "Yes" },
  { value: "false", label: "No" },
];

// "true", "false", or null for All: from a file's default ([true], "true") or a link.
export function booleanValue(given) {
  const one = Array.isArray(given) ? given[0] : given;
  const text = String(one ?? "").trim().toLowerCase();
  return text === "true" || text === "false" ? text : null;
}

export const defaultBoolean = (filter) => booleanValue(filter.default);
export const booleanWords = (value) => (value === "true" ? "Yes" : value === "false" ? "No" : "All");

// As a block request carries it; All is an empty pick, as a category filter's is.
export const booleanRequest = (value) => (value == null ? [] : { op: "=", values: [value === "true"] });
export const booleanLeaf = (dimension, value) => (value == null ? null : { dimension, op: "=", values: [value === "true"] });

// booleanControl(ctx, {label, dimension, value, onChange(value | null), chip, onRemove}) -> the .control element.
// chip: + Filter's form, "Paid: Yes" with a remove button and no All.
export function booleanControl(ctx, { label, dimension, value, onChange, chip = false, onRemove = null }) {
  const words = booleanWords(value);
  const control = menuButton({
    label,
    options: chip ? BOOLEAN_CHOICES.slice(1) : BOOLEAN_CHOICES,
    value: value ?? (chip ? null : "all"),
    signal: ctx.signal,
    className: `control-boolean${chip ? " added-control" : ""}`,
    text: chip ? (value == null ? label : `${label}: ${words}`) : null,
    onChange: (picked) => onChange(picked === "all" ? null : picked),
  });
  control.dataset.dimension = dimension;
  const button = control.querySelector(".trigger");
  button.setAttribute("aria-label", `${label}: ${words}`);
  if (chip) {
    control.querySelector(".control-label")?.setAttribute("aria-hidden", "true");
    button.classList.add("added-chip");
    button.querySelector("svg")?.remove();
    const row = el("div", { class: "chip-row" });
    button.replaceWith(row);
    row.append(button, removeButton(label, words, onRemove));
  }
  control.open = () => button.click();
  return control;
}
