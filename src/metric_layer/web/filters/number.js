// The range control of a number filter (contract Part 11, D13.1 and D13.3; boards
// P11-Filters and P11-GrainsFiltersPhone): `Order amount  100 – 500`. Its popover
// has the operator menu (between, at least, at most, more than, less than, equals,
// not equals, then is blank and isn't blank), one or two inputs, and the data's
// lowest and highest values as hints (GET /values/{dimension}?stats=true).
//
// A number is what the server reads as one (filters.number): digits, one point and
// a minus, at most 15 digits before the point and 6 after. Anything else (1,000,
// 1e9, 0x10) is refused in the popover with its sentence and never sent. An empty
// input is an open end: "between 100 and (empty)" says "at least 100".
//
// What is picked has one shape here, the link and the request share it:
//
//   {op: "between", values: ["100", null]}     values are the digits as typed (tidied), null an open end
//   {op: ">=", values: ["250"]}                one value for the other operators
//   {op: "is_null", values: []}                blank only; is_not_null: no blanks
//
// The operator menu (opMenu) and the inputs (numberInputs) are shared with the
// metric condition (metric.js) and the AND/OR builder (builder.js).

import { el } from "../dom.js";
import { icon } from "../icons.js";
import { openPopover } from "../controls/popover.js";
import { textTip } from "../controls/switches.js";
import { attachTip } from "../tooltip.js";

export const NUMBER_TEXT = /^-?\d{1,15}(?:\.\d{1,6})?$/; // filters.NUMBER_TEXT
export const NOT_A_NUMBER = "Type a number with digits only, like 1000 or 99.5.";
export const TOO_LONG = "A number has at most 15 digits before the point and 6 after.";
const lowestFirst = (low, high) => `The lowest value comes first: ${shownNumber(low)} is more than ${shownNumber(high)}.`;

export const NUMBER_OPS = [
  { value: "between", label: "between" },
  { value: ">=", label: "at least", symbol: ">=" },
  { value: "<=", label: "at most", symbol: "<=" },
  { value: ">", label: "more than", symbol: ">" },
  { value: "<", label: "less than", symbol: "<" },
  { value: "=", label: "equals", symbol: "=" },
  { value: "!=", label: "not equals", symbol: "!=" },
];
export const BLANK_OPS = [
  { value: "is_null", label: "is blank" },
  { value: "is_not_null", label: "isn't blank" },
];
export const URL_NUMBER_OPS = [...NUMBER_OPS.map((option) => option.value), "is_null", "is_not_null"];
export const isBlankOp = (op) => op === "is_null" || op === "is_not_null";

// The operators a number filter offers: describe's `ops` (D13.6) when it names some,
// then is blank and isn't blank, which every dimension has (D13.1).
export function numberOptions(ops = null) {
  const named = Array.isArray(ops) && ops.some((op) => NUMBER_OPS.some((option) => option.value === op))
    ? NUMBER_OPS.filter((option) => ops.includes(option.value)) : NUMBER_OPS;
  return [...named, { separator: true }, ...BLANK_OPS];
}

// ---- numbers ----

// 007 -> 7, 1.50 -> 1.5, -0 -> 0: the digits the server would write for the same number.
export function canonical(text) {
  const found = /^(-?)(\d+)(?:\.(\d+))?$/.exec(String(text));
  if (!found) return String(text);
  const whole = found[2].replace(/^0+(?=\d)/, "");
  const part = (found[3] || "").replace(/0+$/, "");
  const body = part ? `${whole}.${part}` : whole;
  return found[1] && body !== "0" ? `-${body}` : body;
}

// A typed number, or why it can't be one: {value: "250" | null (empty), error: sentence | null}.
export function readNumber(text) {
  const typed = String(text ?? "").trim();
  if (!typed) return { value: null, error: null };
  if (NUMBER_TEXT.test(typed)) return { value: canonical(typed), error: null };
  if (/^-?\d+(?:\.\d+)?$/.test(typed)) return { value: null, error: TOO_LONG };
  return { value: null, error: NOT_A_NUMBER };
}

// A number as a request carries it: a JSON number when that is exact, else its digits
// (the server reads both the same way, filters.number).
export function jsonNumber(text) {
  if (text == null) return null;
  const found = Number(text);
  const back = String(found);
  return Number.isFinite(found) && /^-?\d+(?:\.\d+)?$/.test(back) && canonical(back) === text ? found : text;
}

// 1240 -> "1,240"; "-1234.5" -> "-1,234.5". Digits as written, grouped.
export function shownNumber(value) {
  if (value == null || value === "") return "";
  let text = String(value);
  if (typeof value === "number") {
    if (!Number.isFinite(value)) return "";
    text = Number.isInteger(value) ? String(value) : String(Number(value.toFixed(6)));
  }
  const found = /^(-?)(\d+)(\.\d+)?$/.exec(text);
  return found ? `${found[1]}${found[2].replace(/\B(?=(\d{3})+(?!\d))/g, ",")}${found[3] || ""}` : text;
}

// ---- what is picked ----

export function numberPick(op, values = []) {
  if (isBlankOp(op)) return { op, values: [] };
  const list = [].concat(values ?? []).map((value) => (value == null || value === "" ? null : String(value)));
  if (op === "between") return { op, values: [list[0] ?? null, list[1] ?? null] };
  return { op, values: [list[0] ?? null] };
}

export const isAllNumber = (pick) => !isBlankOp(pick.op) && pick.values.every((value) => value == null);

export function sameNumber(a, b) {
  if (isAllNumber(a) && isAllNumber(b)) return true;
  return a.op === b.op && a.values.length === b.values.length && a.values.every((value, at) => value === b.values[at]);
}

// The file's own setting: describe's op and default ([100, null]; null is an open end).
export function defaultNumber(filter) {
  const op = URL_NUMBER_OPS.includes(filter.op) ? filter.op : "between";
  const given = filter.default;
  const list = Array.isArray(given) ? given : given == null || given === "" ? [] : [given];
  return numberPick(op, list.map((value) => {
    const text = value == null ? "" : String(value).trim();
    return NUMBER_TEXT.test(text) ? canonical(text) : null;
  }));
}

// What the button says (board P11-Filters, "The button's words").
export function numberWords(pick) {
  const [a, b] = pick.values.map((value) => (value == null ? null : shownNumber(value)));
  switch (pick.op) {
    case "is_null": return "blank only";
    case "is_not_null": return "no blanks";
    case "between":
      if (a != null && b != null) return `${a} – ${b}`;
      if (a != null) return `at least ${a}`;
      return b != null ? `at most ${b}` : "All";
    case ">=": return a == null ? "All" : `at least ${a}`;
    case "<=": return a == null ? "All" : `at most ${a}`;
    case ">": return a == null ? "All" : `more than ${a}`;
    case "<": return a == null ? "All" : `less than ${a}`;
    case "=": return a == null ? "All" : a;
    case "!=": return a == null ? "All" : `not ${a}`;
    default: return "All";
  }
}

// As a block request carries it (D13.3). All is said outright, both ends open, so a
// file's own range can be taken away.
export function numberRequest(pick) {
  if (isBlankOp(pick.op)) return { op: pick.op };
  if (isAllNumber(pick)) return { op: "between", values: [null, null] };
  return { op: pick.op, values: pick.values.map(jsonNumber) };
}

// A condition of a where tree, or null for All.
export function numberLeaf(dimension, pick) {
  if (isAllNumber(pick)) return null;
  return { dimension, ...numberRequest(pick) };
}

// The link's spelling: op.<dim>=between next to f.<dim>=… (an empty value is an open
// end); All is one empty f.<dim>=; blank only and no blanks have op.<dim> alone.
export function numberUrl(pick) {
  if (isBlankOp(pick.op)) return { op: pick.op, values: null };
  if (isAllNumber(pick)) return { op: null, values: [""] };
  return { op: pick.op, values: pick.values.map((value) => value ?? "") };
}

// The values kept when the operator changes: at most keeps a range's top, at least its bottom.
function carried(op, values) {
  const [a, b] = values.map((value) => (value === "" ? null : value));
  if (op === "between") return values.length === 2 ? [a ?? null, b ?? null] : [a ?? null, null];
  if (values.length < 2) return [a ?? null];
  if (op === "<=" || op === "<") return [b ?? a ?? null];
  return [a ?? b ?? null];
}

// ---- the operator menu ----

// A select-like button and its menu: each operator's words with its symbol in grey, a
// line before the blank ones. disabled: a sentence saying why it can't change.
// opMenu({label, options, value, onChange, signal, disabled}) -> {node, button, value()}
export function opMenu({ label, options, value, onChange, signal = null, disabled = null, className = "" }) {
  let picked = value;
  const chosen = () => options.find((option) => option.value === picked) || options.find((option) => !option.separator);
  const text = el("span", { class: "trigger-text" }, chosen().label);
  const button = el("button", { type: "button", class: "trigger op-trigger", "aria-haspopup": "listbox", "aria-expanded": "false" }, text, icon("chevron", 14));
  const say = () => button.setAttribute("aria-label", `${label}: ${chosen().label}`);
  say();
  const node = el("div", { class: `control op-control ${className}`.trim() }, button);
  if (disabled) {
    button.setAttribute("aria-disabled", "true");
    attachTip(button, () => {
      const tip = textTip(disabled);
      tip.classList.add("ml-filter-tip");
      return tip;
    });
  }
  let pop = null;
  button.addEventListener("click", () => {
    if (disabled) {
      button.focus(); // a tap shows the reason
      return;
    }
    if (pop && pop.isOpen()) {
      pop.close();
      return;
    }
    pop = openPopover(button, { label, className: "menu op-pop", signal });
    const items = [];
    const list = el("div", { class: "menu-list", role: "listbox", "aria-label": label });
    for (const option of options) {
      if (option.separator) {
        list.append(el("div", { class: "menu-separator", "aria-hidden": "true" }));
        continue;
      }
      const on = option.value === picked;
      const item = el("button", { type: "button", role: "option", "aria-selected": String(on), class: `menu-item op-item${on ? " on" : ""}` },
        el("span", { class: "op-label" }, option.label),
        el("span", { class: "op-end" }, option.symbol ? el("span", { class: "op-symbol" }, option.symbol) : null, on ? icon("check", 14) : null));
      item.dataset.op = option.value;
      item.addEventListener("click", () => {
        pop.close();
        if (option.value === picked) return;
        picked = option.value;
        text.textContent = chosen().label;
        say();
        onChange(option.value);
      });
      items.push(item);
      list.append(item);
    }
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
  return { node, button, value: () => picked };
}

// ---- the inputs ----

// What is wrong with typed numbers for an operator, or the pick they make:
// {pick} or {error: sentence, bad: [the indexes of the inputs at fault]}.
export function checkNumbers(op, texts) {
  if (isBlankOp(op)) return { pick: numberPick(op) };
  const found = texts.map((text) => readNumber(text));
  const bad = found.map((each, at) => (each.error ? at : -1)).filter((at) => at >= 0);
  if (bad.length) return { error: found[bad[0]].error, bad };
  const values = found.map((each) => each.value);
  if (op === "between" && values[0] != null && values[1] != null && Number(values[0]) > Number(values[1])) {
    return { error: lowestFirst(values[0], values[1]), bad: [0, 1] };
  }
  return { pick: numberPick(op, values) };
}

// One input for most operators, two for between, none for blank. read() checks what is
// typed and says what is wrong under the inputs; it gives {pick} or {error}. check()
// says nothing; show(found) says it.
// numberInputs({label, pick, onEnter, onInput}) -> {node, error, setOp(op), texts(), check(), show(found), read(), focus()}
export function numberInputs({ label, pick, onEnter = null, onInput = null, onBlur = null }) {
  const node = el("div", { class: "number-fields" });
  const error = el("div", { class: "number-error", role: "alert" });
  error.hidden = true;
  let op = pick.op;
  let typed = pick.values.map((value) => value ?? "");
  let inputs = [];
  const lower = /\s\p{Lu}/u.test(label) ? String(label) : String(label).charAt(0).toLowerCase() + String(label).slice(1);

  const mark = (bad = []) => inputs.forEach((input, at) => {
    const wrong = bad.includes(at);
    input.classList.toggle("bad", wrong);
    if (wrong) input.setAttribute("aria-invalid", "true");
    else input.removeAttribute("aria-invalid");
  });
  const show = (found) => {
    const text = found && found.error ? found.error : null;
    error.replaceChildren(...(text ? [icon("warning", 14), el("span", {}, text)] : []));
    error.hidden = !text;
    mark(text ? found.bad : []);
  };

  function field(value, name) {
    const input = el("input", { type: "text", inputmode: "decimal", class: "field number-input", autocomplete: "off", spellcheck: "false", "aria-label": name });
    input.value = value ?? "";
    input.addEventListener("input", () => {
      typed = inputs.map((each) => each.value);
      if (!error.hidden) show(null);
      onInput?.();
    });
    input.addEventListener("keydown", (event) => {
      if (event.key !== "Enter") return;
      event.preventDefault();
      onEnter?.();
    });
    input.addEventListener("blur", () => onBlur?.());
    return input;
  }

  function draw() {
    if (isBlankOp(op)) {
      inputs = [];
      node.replaceChildren();
    } else if (op === "between") {
      inputs = [field(typed[0], `Lowest ${lower}`), field(typed[1], `Highest ${lower}`)];
      node.replaceChildren(el("div", { class: "number-pair" }, inputs[0], el("span", { class: "number-dash", "aria-hidden": "true" }, "–"), inputs[1]));
    } else {
      inputs = [field(typed[0], label)];
      node.replaceChildren(inputs[0]);
    }
    node.hidden = !inputs.length;
    show(null);
  }
  draw();

  const check = () => checkNumbers(op, inputs.map((input) => input.value));
  return {
    node,
    error,
    inputs: () => inputs,
    setOp(next) {
      typed = carried(next, typed.length ? typed : [""]).map((value) => value ?? "");
      op = next;
      draw();
    },
    texts: () => (isBlankOp(op) ? [] : inputs.map((input) => input.value)),
    check,
    show,
    mark,
    read() {
      const found = check();
      show(found);
      return found;
    },
    focus() {
      (inputs[0] || null)?.focus({ preventScroll: true });
    },
    hasInputs: () => inputs.length > 0,
  };
}

// The data's lowest and highest values under the inputs (boards: "Lowest in the data: 0",
// "Highest: 1,240"). Empty until the statistics come, and when the data has none.
export function numberHints(stats) {
  const node = el("div", { class: "number-hints" });
  const fill = (found) => {
    const ok = found && found.min != null && found.max != null;
    node.replaceChildren(...(ok ? [el("span", {}, `Lowest in the data: ${shownNumber(found.min)}`), el("span", {}, `Highest: ${shownNumber(found.max)}`)] : []));
    node.hidden = !ok;
  };
  fill(null);
  if (stats && typeof stats.then === "function") stats.then(fill, () => fill(null));
  else fill(stats);
  return node;
}

// GET /values/{dimension}?stats=true, asked once for each page (its signal) and dimension:
// {dimension, label, type: "text" | "number" | "boolean", min, max, nulls, step}.
const STATS = new WeakMap();
const ANY = {};
export function statsFor(ctx, dimension) {
  const key = ctx.signal || ANY;
  let asked = STATS.get(key);
  if (!asked) {
    asked = new Map();
    STATS.set(key, asked);
  }
  if (!asked.has(dimension)) {
    const call = ctx.api.get(`/values/${encodeURIComponent(dimension)}?stats=true`);
    call.catch(() => asked.delete(dimension)); // a failure is asked again next time
    asked.set(dimension, call);
  }
  return asked.get(dimension);
}

// ---- the control ----

// numberControl(ctx, options) -> the .control element
//   label, dimension     the filter's label and dimension
//   pick                 what is picked now (the shape above)
//   ops                  describe's ops, or null for all of them
//   stats                {min, max} when describe has them; else they are asked for on open
//   onApply(pick, {outside})   Apply, Enter, ×, or a press outside (with numbers that can be read)
//   chip, onRemove       + Filter's form: "Order amount: 100 – 500" with a remove button
export function numberControl(ctx, { label, dimension, pick, ops = null, stats = null, onApply, chip = false, onRemove = null }) {
  const words = numberWords(pick);
  const shown = !chip ? words : isAllNumber(pick) ? label : `${label}: ${words}`;
  const button = el("button", { type: "button", class: `trigger${chip ? " added-chip" : ""}`, "aria-haspopup": "dialog", "aria-expanded": "false" },
    el("span", { class: "trigger-text" }, shown), chip ? null : icon("chevron", 14));
  button.setAttribute("aria-label", `${label}: ${words}`);
  const control = el("div", { class: `control control-number${chip ? " added-control" : ""}` },
    el("span", { class: "control-label", ...(chip ? { "aria-hidden": "true" } : {}) }, label));
  control.dataset.dimension = dimension;
  if (chip) control.append(el("div", { class: "chip-row" }, button, removeButton(label, words, onRemove)));
  else control.append(button);
  let pop = null;
  button.addEventListener("click", () => {
    if (pop && pop.isOpen()) pop.finish();
    else pop = openRange(ctx, button, { label, dimension, pick, ops, stats, onApply });
  });
  control.open = () => button.click();
  return control;
}

export function removeButton(label, words, onRemove) {
  const node = el("button", { type: "button", class: "chip-remove", "aria-label": `Remove ${label}: ${words}` }, icon("x", 14));
  node.addEventListener("click", (event) => {
    event.stopPropagation();
    onRemove?.();
  });
  return node;
}

function openRange(ctx, button, { label, dimension, pick, ops, stats, onApply }) {
  let op = pick.op;
  const inputs = numberInputs({ label, pick, onEnter: () => finish() });
  const menu = opMenu({
    label: `${label} is`, options: numberOptions(ops), value: op, signal: ctx.signal,
    onChange: (next) => {
      op = next;
      inputs.setOp(next);
      inputs.focus();
    },
  });
  const pop = openPopover(button, {
    label, className: "number-pop", signal: ctx.signal,
    onOutside: () => finish({ outside: true }),
    onEscape: () => pop.close(),
  });
  // Closing by any way but Escape and Cancel applies, as the category control does; with
  // numbers that can't be read, a press outside closes it and changes nothing.
  function finish({ outside = false } = {}) {
    const found = inputs.read();
    if (found.error) {
      if (outside) pop.close({ focus: false });
      return;
    }
    pop.close({ focus: !outside });
    onApply(found.pick, { outside });
  }
  pop.finish = finish;
  const known = stats && stats.min != null && stats.max != null ? stats : statsFor(ctx, dimension);
  pop.node.append(
    el("div", { class: "sheet-head" }, el("h2", {}, label),
      el("button", { type: "button", class: "icon-button", "aria-label": "Close", onclick: () => finish() }, icon("x", 16))),
    el("div", { class: "number-body" },
      el("div", { class: "number-heading" }, `${label} is`), menu.node, inputs.node, inputs.error, numberHints(known)),
    el("div", { class: "pop-foot" }, el("div", { class: "pop-buttons" },
      el("button", { type: "button", class: "plain", onclick: () => pop.close() }, "Cancel"),
      el("button", { type: "button", class: "primary", onclick: () => finish() }, "Apply"))));
  pop.place();
  if (inputs.hasInputs()) inputs.focus();
  else menu.button.focus({ preventScroll: true });
  return pop;
}
