// A metric condition (contract Part 11, D13.1, D13.3 and D13.5; boards P11-Filters
// and P11-GrainsFiltersPhone): `Brands with Gross adds ≥ 45,000` or `Top 10 brands
// by Spend`. It keeps the values of its `by` whose metric passes, counted in the
// page's dates and its other filters (U52), and the rest of the page shows only those.
//
// The file sets the metric, the by and the test; people change the number. So the
// link has m.<index>=45000 and a request has conditions: [{"filter": index, "values":
// [45000]}] (D13.3), index being the filter's place in the file. The operator menu is
// drawn as the board draws it, set by the file and switched off, because D13.3's
// conditions carry a value and no operator.

import { el } from "../dom.js";
import { icon } from "../icons.js";
import { openPopover } from "../controls/popover.js";
import { canonical, NOT_A_NUMBER, opMenu, readNumber, shownNumber } from "./number.js";

export const METRIC_OPS = [
  { value: ">=", label: "at least", symbol: ">=" },
  { value: "<=", label: "at most", symbol: "<=" },
  { value: ">", label: "more than", symbol: ">" },
  { value: "<", label: "less than", symbol: "<" },
  { separator: true },
  { value: "top", label: "top", symbol: "top" },
  { value: "bottom", label: "bottom", symbol: "bottom" },
];
const SYMBOLS = { ">=": "≥", "<=": "≤", ">": ">", "<": "<" }; // filters.SYMBOLS
const MAX_PASSING = 1000; // filters.MAX_PASSING: top and bottom count up to it
export const FIXED_TEST = "The dashboard's file sets this test. You can change the number.";
export const isCount = (op) => op === "top" || op === "bottom";
const countError = (op) => `${op} takes a count from 1 to 1,000, like 10.`; // the server's sentence

const capital = (text) => String(text).charAt(0).toUpperCase() + String(text).slice(1);

// "Brand" -> "brands", "Category" -> "categories", "ID" stays as it is (filters._plural).
export function plural(label) {
  const text = String(label || "");
  const word = /^.[a-z]/.test(text) ? text.charAt(0).toLowerCase() + text.slice(1) : text;
  if (word.endsWith("s")) return word;
  if (/[^aeiou]y$/.test(word)) return `${word.slice(0, -1)}ies`;
  return `${word}s`;
}

// A by's label when describe gives none: the engine's own fallback (engine.dimension_label).
export function byLabel(name) {
  const first = String(name || "").split("__")[0].replace(/_/g, " ");
  return first.charAt(0).toUpperCase() + first.slice(1).toLowerCase();
}

// What the button says: the board's sentence, as filters.describe_condition writes it.
export function metricWords({ op, value, metricLabel, by }) {
  const many = plural(by);
  if (isCount(op)) return `${capital(op)} ${shownNumber(value)} ${many} by ${metricLabel}`;
  return `${capital(many)} with ${metricLabel} ${SYMBOLS[op] || op} ${shownNumber(value)}`;
}

const heading = ({ op, metricLabel, by }) => (isCount(op) ? `${capital(plural(by))} ranked by ${metricLabel}` : `${capital(plural(by))} with ${metricLabel}`);

// A typed value for the test: a number, or a count from 1 to 1,000 for top and bottom.
export function readMetricValue(op, text) {
  const typed = String(text ?? "").trim();
  if (isCount(op)) {
    if (!/^\d{1,4}$/.test(typed) || Number(typed) < 1 || Number(typed) > MAX_PASSING) return { value: null, error: countError(op) };
    return { value: canonical(typed), error: null };
  }
  const found = readNumber(typed);
  if (!found.error && found.value == null) return { value: null, error: NOT_A_NUMBER };
  return found;
}

// metricControl(ctx, options) -> the .control element
//   label        the file's label ("Big brands"); the sentence when it has none
//   index        the filter's place in describe.filters (m.<index>)
//   op, value    the file's test and the number in force ("45000")
//   metricLabel  the metric's label, or a promise of it; by: the by's label ("Brand")
//   dates        the page's dates as words, for "Counted in the page's dates (…)"
//   onApply(value, {outside})
export function metricControl(ctx, { label, index, op, value, metricLabel, by, dates, onApply }) {
  let name = typeof metricLabel === "string" ? metricLabel : "";
  const words = () => metricWords({ op, value, metricLabel: name, by });
  const text = el("span", { class: "trigger-text" }, words());
  const button = el("button", { type: "button", class: "trigger", "aria-haspopup": "dialog", "aria-expanded": "false" }, text, icon("chevron", 14));
  const title = label || words();
  const say = () => button.setAttribute("aria-label", `${label || "Metric condition"}: ${words()}`);
  say();
  const control = el("div", { class: "control control-metric" }, el("span", { class: "control-label" }, title), button);
  control.dataset.filter = String(index);
  if (metricLabel && typeof metricLabel.then === "function") {
    metricLabel.then((found) => {
      name = String(found || "");
      text.textContent = words();
      say();
    }, () => {});
  }
  let pop = null;
  button.addEventListener("click", () => {
    if (pop && pop.isOpen()) pop.finish();
    else pop = openTest(ctx, button, { label: label || "Metric condition", op, value, name: () => name, by, dates, onApply });
  });
  return control;
}

function openTest(ctx, button, { label, op, value, name, by, dates, onApply }) {
  const input = el("input", { type: "text", inputmode: isCount(op) ? "numeric" : "decimal", class: "field number-input metric-input", autocomplete: "off", spellcheck: "false" });
  input.value = value ?? "";
  const head = el("div", { class: "metric-head" }, heading({ op, metricLabel: name(), by }));
  input.setAttribute("aria-label", `${heading({ op, metricLabel: name(), by })}, ${METRIC_OPS.find((option) => option.value === op)?.label || op}`);
  const error = el("div", { class: "number-error", role: "alert" });
  error.hidden = true;
  const menu = opMenu({ label: "Test", options: METRIC_OPS, value: op, signal: ctx.signal, disabled: FIXED_TEST, onChange: () => {} });
  const say = (text) => {
    error.replaceChildren(...(text ? [icon("warning", 14), el("span", {}, text)] : []));
    error.hidden = !text;
    input.classList.toggle("bad", Boolean(text));
    if (text) input.setAttribute("aria-invalid", "true");
    else input.removeAttribute("aria-invalid");
  };
  input.addEventListener("input", () => say(null));
  input.addEventListener("keydown", (event) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    finish();
  });
  const pop = openPopover(button, {
    label, className: "metric-pop", signal: ctx.signal,
    onOutside: () => finish({ outside: true }),
    onEscape: () => pop.close(),
  });
  function finish({ outside = false } = {}) {
    const found = readMetricValue(op, input.value);
    if (found.error) {
      if (outside) pop.close({ focus: false });
      else say(found.error);
      return;
    }
    pop.close({ focus: !outside });
    onApply(found.value, { outside });
  }
  pop.finish = finish;
  pop.node.append(
    el("div", { class: "sheet-head" }, el("h2", {}, label),
      el("button", { type: "button", class: "icon-button", "aria-label": "Close", onclick: () => finish() }, icon("x", 16))),
    el("div", { class: "metric-body" }, head,
      el("div", { class: "metric-row" }, menu.node, input), error,
      el("p", { class: "metric-note" }, icon("calendar", 13), el("span", {}, `Counted in the page's dates (${dates}) and its other filters.`))),
    el("div", { class: "pop-foot" }, el("div", { class: "pop-buttons" },
      el("button", { type: "button", class: "plain", onclick: () => pop.close() }, "Cancel"),
      el("button", { type: "button", class: "primary", onclick: () => finish() }, "Apply"))));
  pop.place(input);
  input.select();
  return pop;
}
