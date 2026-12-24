// The date button and its popover (contracts.md 2.4.8; board 2): the file's
// presets, a custom editor (relative, period, to date, dates, all dates), an
// "As of" day, and a preview from GET /ranges as the person edits.
//
// The server resolves every phrase: the page only spells the phrase the editor
// describes (last_10_weeks, this_month, between_2026-01-01_2026-03-31) and asks
// /ranges for its label and days. The units are /project's `units`; nothing
// here lists them. Days come from <input type="date">, whose value is already
// "2026-12-18", so no date is ever parsed here.
//
// A preset fills the editor and waits for Apply (board 2). Apply or Enter
// applies; Cancel, Escape or a press outside closes with nothing changed.

import { el } from "../dom.js";
import { dayLabel, plural, rangeLabel } from "../format.js";
import { icon } from "../icons.js";
import { menuButton, openPopover } from "./popover.js";

const FIRST_DAY = "1900-01-01";
const LAST_DAY = "2199-12-31";
const DAY = /^\d{4}-\d{2}-\d{2}$/;
const single = (unit) => unit.replace(/s$/, "");
const capital = (text) => text.charAt(0).toUpperCase() + text.slice(1);

// The days a range covers, as the button and the lists show them. An open or
// unlimited range borrows the data's first and last days.
export function rangeDays(range, { today, dataRange }) {
  const data = dataRange || {};
  if (range.phrase === "all" || (range.start == null && range.end == null)) return data.first && data.last ? rangeLabel(data.first, data.last, today) : "";
  if (range.times) return range.times; // hours, minutes and seconds: "14:16 – 14:30" (the payload's, 12.2.11)
  return rangeLabel(range.start, range.end, today);
}

// What the button says: "Last 10 weeks · 12 Oct – 18 Dec". A fixed range's label is its days already.
export function rangeWords(range, about) {
  const days = rangeDays(range, about);
  const fixed = /^(on|between)_/.test(range.phrase || "");
  return { label: range.label || range.phrase, days: fixed || !days || days === range.label ? "" : days };
}

function select(label, options, value, onChange) {
  const node = el("select", { "aria-label": label, class: "field" },
    options.map((option) => {
      const item = el("option", { value: option.value }, option.label);
      if (option.disabled) item.disabled = true;
      return item;
    }));
  node.value = value;
  node.addEventListener("change", () => onChange(node.value));
  return node;
}

function dayInput(label, value, onChange) {
  const node = el("input", { type: "date", "aria-label": label, class: "field", min: FIRST_DAY, max: LAST_DAY });
  node.value = value || "";
  node.addEventListener("input", () => onChange(DAY.test(node.value) ? node.value : null));
  return node;
}

// The file's ranges as a plain menu, for a web page that embeds a dashboard and has no answers
// for a range of the visitor's own (dashboard.js, `embed.dates`).
export function presetMenu(presets, { range, onPick, signal, ...about }) {
  const words = (preset) => rangeWords(preset, about);
  const now = words(range);
  return menuButton({
    label: "Dates", value: range.phrase, signal, className: "control-dates",
    text: [now.label, now.days].filter(Boolean).join(" · "),
    options: presets.map((preset) => ({ value: preset.phrase, label: words(preset).label, note: words(preset).days })),
    onChange: (phrase) => onPick(presets.find((preset) => preset.phrase === phrase)),
  });
}

// dateControl(ctx, options) -> the .control element.
//   ctx: {api, signal};  options: {range, asOf, presets, units, today, dataRange, file, onApply({phrase, asOf, range})}
export function dateControl(ctx, options) {
  const { range, today, dataRange } = options;
  const about = { today, dataRange };
  const words = rangeWords(range, about);
  const asOfText = options.asOf ? `as of ${dayLabel(options.asOf, today, { year: true })}` : "";
  const button = el("button", { type: "button", class: "trigger date-trigger", "aria-haspopup": "dialog", "aria-expanded": "false" },
    icon("calendar", 15),
    el("span", { class: "trigger-text" }, el("strong", {}, words.label),
      words.days ? el("span", { class: "trigger-days trigger-range" }, ` · ${words.days}`) : null,
      asOfText ? el("span", { class: "trigger-days" }, ` · ${asOfText}`) : null),
    icon("chevron", 14));
  button.setAttribute("aria-label", `Dates: ${[words.label, words.days, asOfText].filter(Boolean).join(", ")}`);
  let pop = null;
  button.addEventListener("click", () => {
    if (pop && pop.isOpen()) pop.close();
    else pop = openEditor(ctx, button, options, about);
  });
  return el("div", { class: "control control-dates" }, el("span", { class: "control-label" }, "Dates"), button);
}

function openEditor(ctx, button, options, about) {
  const units = (options.units || []).filter((unit) => unit && unit.unit);
  const usable = units.filter((unit) => unit.available !== false);
  const unitLabel = (name) => (units.find((unit) => unit.unit === name) || {}).label || name;
  const first = (usable[0] || units[0] || { unit: "days" }).unit;
  const toDate = units.slice(1); // the finest unit has no "to date"
  const presets = options.presets || [];

  // Hours, minutes and seconds lead the list when a metric is stored by them (D11.9); the
  // defaults stay days, months and months, as they are without them.
  const named = (list, name, otherwise) => (list.find((unit) => unit.unit === name) || otherwise || { unit: first }).unit;
  const form = { mode: null, dir: "last", n: 30, unit: named(usable, "days"), include: true, which: "this",
    punit: named(usable, "months", usable[2] || usable[0]), tunit: named(toDate, "months", toDate[1] || toDate[0]),
    op: "between", d1: null, d2: null };
  let phrase = options.range.phrase;
  let asOf = options.asOf || null;
  // The preview knows what it resolved (`key`: the phrase and the as-of day), so Apply never
  // applies the range before the one that is typed.
  const keyOf = (text) => `${text}|${asOf || ""}`;
  let preview = { state: "ok", range: options.range, key: `${options.range.phrase}|${options.asOf || ""}` };
  let asked = 0;
  let timer = null;
  let applying = false; // Apply was pressed before the preview caught up: apply when it does

  // ---- the phrase the editor describes, and the editor a phrase fills ----
  function phraseOf() {
    if (form.mode === "relative") {
      const n = Math.min(999, Math.max(1, Math.round(Number(form.n)) || 1));
      if (form.dir === "last") return `${form.include ? "last" : "previous"}_${n}_${form.unit}`;
      return `next_${n}_${form.unit}${form.include ? "_incl" : ""}`;
    }
    if (form.mode === "period") {
      const unit = single(form.punit);
      if (unit === "day") return { this: "today", previous: "yesterday", next: "tomorrow" }[form.which];
      return `${form.which}_${unit}`;
    }
    if (form.mode === "todate") return `this_${single(form.tunit)}`;
    if (form.mode === "dates") {
      if (!form.d1 || (form.op === "between" && !form.d2)) return null;
      return form.op === "between" ? `between_${form.d1}_${form.d2}` : `${form.op}_${form.d1}`;
    }
    if (form.mode === "all") return "all";
    return phrase;
  }
  function fill(text) {
    const has = (unit) => units.some((each) => each.unit === unit);
    let found = /^(last|previous|next)_(\d+)_([a-z]+?)(_incl)?$/.exec(text);
    if (found && has(found[3])) {
      Object.assign(form, { mode: "relative", dir: found[1] === "next" ? "next" : "last", n: Number(found[2]), unit: found[3],
        include: found[1] === "last" || Boolean(found[4]) });
      return;
    }
    const days = { today: "this", yesterday: "previous", tomorrow: "next" };
    if (days[text] && has("days")) {
      Object.assign(form, { mode: "period", which: days[text], punit: "days" });
      return;
    }
    found = /^(this|previous|next)_([a-z]+)$/.exec(text);
    if (found && has(`${found[2]}s`)) {
      Object.assign(form, { mode: "period", which: found[1], punit: `${found[2]}s` });
      return;
    }
    found = /^(on|before|after)_(\d{4}-\d{2}-\d{2})$/.exec(text);
    if (found) {
      Object.assign(form, { mode: "dates", op: found[1], d1: found[2] });
      return;
    }
    found = /^between_(\d{4}-\d{2}-\d{2})_(\d{4}-\d{2}-\d{2})$/.exec(text);
    if (found) {
      Object.assign(form, { mode: "dates", op: "between", d1: found[1], d2: found[2] });
      return;
    }
    form.mode = text === "all" ? "all" : null;
  }
  fill(phrase);

  // ---- the popover ----
  const pop = openPopover(button, { label: "Dates", className: "date-pop", signal: ctx.signal });
  const cancel = () => {
    clearTimeout(timer);
    pop.close();
  };
  // Apply, or Enter in a field: what is typed is applied. While an edit is still waiting to be
  // resolved (the fields wait a moment before asking), the preview shows the range before it:
  // then the server is asked first, and its answer is applied.
  function apply() {
    clearTimeout(timer);
    const wanted = phraseOf();
    if (wanted && preview.state === "ok" && preview.range && preview.key === keyOf(wanted)) {
      pop.close();
      options.onApply({ phrase: preview.range.phrase, asOf, range: preview.range });
      return;
    }
    ask({ thenApply: true });
  }

  function ask({ thenApply = false } = {}) {
    applying = thenApply === true;
    const wanted = phraseOf();
    if (!wanted) {
      applying = false;
      preview = { state: "error", message: form.op === "between" ? "Pick both dates." : "Pick a date." };
      sync();
      return;
    }
    phrase = wanted;
    const call = ++asked;
    const key = keyOf(wanted);
    preview = { state: "loading", range: preview.range };
    sync();
    const query = `phrase=${encodeURIComponent(wanted)}${asOf ? `&as_of=${encodeURIComponent(asOf)}` : ""}`;
    ctx.api.get(`/ranges?${query}`).then((found) => {
      if (call !== asked || !pop.isOpen()) return;
      preview = { state: "ok", range: found, asked: wanted, key };
      sync();
      if (applying) apply();
    }, (error) => {
      if (call !== asked || !pop.isOpen() || error.code === "aborted") return;
      applying = false;
      preview = { state: "error", message: error.message };
      sync();
    });
  }
  const edited = (mode) => {
    if (mode) form.mode = mode;
    rebuild();
    clearTimeout(timer);
    timer = setTimeout(ask, 120);
  };

  // Presets: the file's quick list, each with its days.
  const presetButtons = presets.map((preset) => {
    const node = el("button", { type: "button", class: "preset" },
      el("span", {}, preset.label), el("span", { class: "preset-days" }, rangeDays(preset, about)));
    node.addEventListener("click", () => {
      fill(preset.phrase);
      phrase = preset.phrase;
      rebuild();
      ask();
    });
    return node;
  });
  const presetColumn = el("div", { class: "date-presets" },
    el("div", { class: "pop-heading" }, options.file ? `Presets from ${options.file.split("/").pop()}` : "Presets"),
    presets.length ? presetButtons : el("div", { class: "muted pop-empty" }, "This dashboard lists no presets."));

  // The custom editor: one row per way of saying a range.
  const rows = el("div", { class: "date-rows", role: "radiogroup", "aria-label": "Custom range" });
  const asOfInput = dayInput("As of", asOf, (value) => {
    asOf = value;
    clearTimeout(timer);
    timer = setTimeout(ask, 120);
  });
  asOfInput.addEventListener("change", () => {
    if (!asOfInput.value) asOf = null;
  });
  const todayText = dayLabel(options.today, null, { year: true });
  const custom = el("div", { class: "date-custom" },
    el("div", { class: "pop-heading" }, "Custom range"),
    rows,
    el("div", { class: "date-asof" },
      el("label", { class: "date-asof-label" }, el("span", {}, "As of"), asOfInput),
      el("span", { class: "hint" }, `Empty means today, ${todayText}. Relative ranges resolve as if this day were today.`)));

  function row(mode, name, fields, note = null) {
    const on = form.mode === mode;
    const radio = el("input", { type: "radio", name: "ml-date-mode", class: "radio" });
    radio.checked = on;
    radio.addEventListener("change", () => edited(mode));
    return el("div", { class: `date-row${on ? " on" : ""}` },
      el("label", { class: "date-row-name" }, radio, el("span", {}, name)),
      el("div", { class: "date-fields" }, fields),
      note ? el("div", { class: "date-row-note" }, note) : null);
  }

  function rebuild() {
    // The rows are drawn again, so the field in use is found again by its name.
    const active = rows.getRootNode().activeElement;
    const held = active && rows.contains(active) ? active.getAttribute("aria-label") || (active.type === "radio" ? "radio" : active.type === "checkbox" ? "checkbox" : null) : null;
    const unitOptions = units.map((unit) => ({ value: unit.unit, label: unit.label || unit.unit, disabled: unit.available === false }));
    const singles = units.map((unit) => ({ value: unit.unit, label: single(unit.label || unit.unit), disabled: unit.available === false }));
    const number = el("input", { type: "text", inputmode: "numeric", class: "field stepper-value", "aria-label": "How many", maxlength: "3" });
    number.value = String(form.n);
    const step = (by) => {
      form.n = Math.min(999, Math.max(1, (Math.round(Number(form.n)) || 1) + by));
      edited("relative");
    };
    number.addEventListener("input", () => {
      const n = Number(number.value.replace(/\D/g, ""));
      if (n >= 1) {
        form.n = Math.min(999, n);
        form.mode = "relative";
        clearTimeout(timer);
        timer = setTimeout(() => {
          sync();
          ask();
        }, 250);
      }
    });
    number.addEventListener("blur", () => { number.value = String(form.n); });
    const less = el("button", { type: "button", class: "stepper-button", "aria-label": "One fewer", onclick: () => step(-1) }, icon("minus", 14));
    const more = el("button", { type: "button", class: "stepper-button", "aria-label": "One more", onclick: () => step(1) }, icon("plus", 14));
    less.disabled = form.n <= 1;
    more.disabled = form.n >= 999;
    const include = el("input", { type: "checkbox", class: "check" });
    include.checked = form.include;
    include.addEventListener("change", () => {
      form.include = include.checked;
      edited("relative");
    });
    const current = single(unitLabel(form.unit));
    const includeLabel = current === "day" ? "Include today" : `Include current ${current}`;

    const dateFields = [select("How the dates limit the range", [
      { value: "on", label: "On" }, { value: "before", label: "Before" }, { value: "after", label: "After" }, { value: "between", label: "Between" },
    ], form.op, (value) => { form.op = value; edited("dates"); }),
    dayInput(form.op === "between" ? "First day" : "Day", form.d1, (value) => { form.d1 = value; form.mode = "dates"; markRows(); clearTimeout(timer); timer = setTimeout(ask, 120); })];
    if (form.op === "between") dateFields.push(dayInput("Last day", form.d2, (value) => { form.d2 = value; form.mode = "dates"; markRows(); clearTimeout(timer); timer = setTimeout(ask, 120); }));

    const data = options.dataRange || {};
    rows.replaceChildren(
      row("relative", "Relative", [
        select("Last or next", [{ value: "last", label: "Last" }, { value: "next", label: "Next" }], form.dir, (value) => { form.dir = value; edited("relative"); }),
        el("div", { class: "stepper" }, less, number, more),
        select("Unit", unitOptions, form.unit, (value) => { form.unit = value; edited("relative"); }),
        el("label", { class: "check-row" }, include, el("span", {}, includeLabel)),
      ]),
      row("period", "Period", [
        select("Which period", [{ value: "this", label: "This" }, { value: "previous", label: "Previous" }, { value: "next", label: "Next" }], form.which,
          (value) => { form.which = value; edited("period"); }),
        select("Period", singles, form.punit, (value) => { form.punit = value; edited("period"); }),
      ]),
      toDate.length ? row("todate", "To date", [
        select("To date", toDate.map((unit) => ({ value: unit.unit, label: `${capital(single(unit.label || unit.unit))} to date`, disabled: unit.available === false })),
          form.tunit, (value) => { form.tunit = value; edited("todate"); }),
      ]) : null,
      row("dates", "Dates", dateFields, form.mode === "dates" && form.op === "between" ? "Both days are included." : null),
      row("all", "All dates", [el("span", { class: "hint" },
        data.first && data.last ? `The data's first day to its last: ${rangeLabel(data.first, data.last, options.today)}` : "The data's first day to its last")]),
    );
    if (held) {
      const again = held === "radio" ? rows.querySelector(".date-row.on input.radio") : held === "checkbox" ? rows.querySelector("input.check")
        : [...rows.querySelectorAll("[aria-label]")].find((node) => node.getAttribute("aria-label") === held && !node.disabled);
      again?.focus({ preventScroll: true });
    }
    sync();
  }
  const markRows = () => {
    const modes = ["relative", "period", ...(toDate.length ? ["todate"] : []), "dates", "all"];
    [...rows.children].forEach((node, index) => {
      node.classList.toggle("on", modes[index] === form.mode);
      node.querySelector("input.radio").checked = modes[index] === form.mode;
    });
  };

  // The preview and the buttons, at the bottom of the popover or the sheet.
  const previewText = el("div", { class: "date-preview", "aria-live": "polite" });
  const applyButton = el("button", { type: "button", class: "primary", onclick: apply }, "Apply");
  const foot = el("div", { class: "pop-foot" }, previewText,
    el("div", { class: "pop-buttons" }, el("button", { type: "button", class: "plain", onclick: cancel }, "Cancel"), applyButton));

  function sync() {
    presetButtons.forEach((node, index) => {
      const on = presets[index].phrase === phrase && preview.state !== "error";
      node.classList.toggle("on", on);
      node.setAttribute("aria-pressed", String(on));
    });
    applyButton.disabled = preview.state !== "ok";
    if (preview.state === "error") {
      previewText.replaceChildren(el("span", { class: "date-preview-error" }, preview.message));
      return;
    }
    const shown = preview.range;
    const words = rangeWords(shown, about);
    const count = typeof shown.days === "number" ? plural(shown.days, "day") : "";
    previewText.classList.toggle("loading", preview.state === "loading");
    previewText.replaceChildren(
      el("div", {}, el("strong", {}, words.label), [words.days, count].filter(Boolean).length ? el("span", { class: "muted" }, ` ${[words.days, count].filter(Boolean).join(" · ")}`) : null),
      el("code", { class: "phrase" }, shown.phrase));
  }

  // On a phone the popover is a sheet with two tabs, so neither needs a long scroll.
  const body = el("div", { class: "date-body" }, presetColumn, custom);
  const tabs = ["Presets", "Custom"].map((name, index) => el("button", { type: "button", role: "tab", class: "seg" }, name));
  const showTab = (index) => {
    tabs.forEach((tab, at) => {
      tab.classList.toggle("on", at === index);
      tab.setAttribute("aria-selected", String(at === index));
    });
    body.dataset.tab = index === 0 ? "presets" : "custom";
  };
  tabs.forEach((tab, index) => tab.addEventListener("click", () => showTab(index)));
  showTab(presets.some((preset) => preset.phrase === phrase) || !presets.length ? 0 : 1);
  if (!presets.length) showTab(1);

  pop.node.append(
    el("div", { class: "sheet-head" }, el("h2", {}, "Dates"),
      el("button", { type: "button", class: "icon-button", "aria-label": "Close", onclick: cancel }, icon("x", 16))),
    el("div", { class: "segmented sheet-tabs", role: "tablist", "aria-label": "Presets or a custom range" }, tabs),
    body, foot);
  pop.node.addEventListener("keydown", (event) => {
    if (event.key !== "Enter" || event.target.closest("button, select")) return;
    event.preventDefault();
    // Enter in the stepper or a date field applies what is typed, once it has resolved.
    apply();
  });
  rebuild();
  pop.place(presetButtons.find((node) => node.classList.contains("on")) || presetButtons[0] || null);
  return pop;
}
