// The one metric picker (contract Part 12, NEW-5.1 and 12.5.6; board P12-CatalogStates,
// "The picker"). Metric conditions (PD2), the plan editor (PD4), Explore and the layout
// editor's Add block all embed this one; nothing else in the product picks a metric.
//
//   import { metricPicker } from "../metrics/picker.js"; // from a module one folder down, like web/explore/
//
//   const picker = metricPicker(view, {
//     label: "Add a metric",          // the button's words and the dialog's name
//     text: null,                     // other words for the button (the metric picked now); default: label
//     selected: ["gross_adds"],       // names already chosen: marked "Added"
//     multiple: false,                // true: a pick adds or takes away and the picker stays open;
//                                     // false: a pick closes it
//     format: null,                   // "count" | "currency" | "percent" | "number": only metrics of this
//                                     // format can be picked; the others stay listed, greyed, saying why
//     formatReason: null,             // (metric) => the sentence for a metric the lock refuses;
//                                     // default: "Spend is currency; only count metrics fit here."
//     exclude: [],                    // names never listed
//     onPick(metric, {selected}) {},  // metric: the entry of GET /metrics ({name, label, format, kind,
//                                     // category, featured, …}); selected: false when `multiple` took it away
//     onClose() {},                   // the picker closed: a pick, Escape, a press outside, close()
//     className: "",                  // added to the element
//   });
//   parent.append(picker.element);    // a .control holding the button; the popover opens under it
//   picker.open(); picker.close(); picker.isOpen();
//   picker.update({selected, format, exclude, text, …});   // new options; an open picker draws again
//   picker.destroy();                 // closes it and takes the element out of the page
//
// `view` is the page's view: `view.api.get` reads GET /metrics and `view.signal` closes the
// picker when the page goes. The element must be in the page (inside its shadow root) when
// the picker opens; catalog.css is linked there on the first open.
//
// What it shows: a search box (the server ranks, 150 ms after the last key), the Featured or
// All metrics switch (it opens on Featured when the project features anything, and has no
// switch when it features nothing), kind chips with counts, then the metrics: under category
// headings without a search, ranked with one. On a phone it is a sheet over the page.
//
// Keyboard: the focus stays in the search box. The arrows move the outline, Home and End
// (with nothing typed) jump to the ends, Enter picks, Escape closes and gives the button its
// focus back. Tab reaches the switch, the chips and Show more.

import { el } from "../dom.js";
import { icon } from "../icons.js";
import { openPopover } from "../controls/popover.js";
import { OTHER, grouped, hasCategories } from "./categories.js";
import { bookmark, featuredCounts, featuredSwitch } from "./featured.js";
import { catalogStyles, formatGlyph, kindItems, num } from "./tiles.js";

const PAGE = 50;
let serial = 0;

export function metricPicker(view, options = {}) {
  let opts = {
    label: "Add a metric", text: null, selected: [], multiple: false, format: null, formatReason: null,
    exclude: [], onPick: null, onClose: null, className: "", ...options,
  };
  const words = el("span", { class: "trigger-text" }, opts.text ?? opts.label);
  const button = el("button", { type: "button", class: "plain metric-picker-button", "aria-haspopup": "dialog", "aria-expanded": "false" }, icon("plus", 14), words);
  const element = el("div", { class: `control metric-picker ${opts.className}`.trim() }, button);
  let made = null; // the open picker: {pop, redraw}

  function shut({ focus = true } = {}) {
    if (!made) return;
    const { pop, stop } = made;
    made = null;
    stop();
    pop.close({ focus });
    if (typeof opts.onClose === "function") opts.onClose();
  }

  // Why the format lock refuses this metric, or null when it can be picked.
  function refused(metric) {
    const format = metric.format || "count";
    if (!opts.format || format === opts.format) return null;
    if (typeof opts.formatReason === "function") return String(opts.formatReason(metric));
    return `${metric.label || metric.name} is ${format}; only ${opts.format} metrics fit here.`;
  }

  function open() {
    if (made && made.pop.isOpen()) return;
    made = null; // a picker the page closed under us (its signal) is gone
    const id = `ml-metric-picker-${++serial}`;
    const pop = openPopover(button, { label: opts.label, className: "metric-pop", signal: view.signal, onOutside: () => shut({ focus: false }), onEscape: () => shut() });
    let selected = new Set(opts.selected || []);
    const key = (view.settings && view.settings.apiBase) || "";
    const input = el("input", {
      type: "search", class: "field search-field", role: "combobox", "aria-expanded": "true", "aria-controls": id, "aria-autocomplete": "list",
      placeholder: "Name, label or category", "aria-label": "Search metrics", autocomplete: "off", spellcheck: "false",
    });
    const switchSlot = el("div", { class: "picker-switch" });
    const kindSlot = el("div", { class: "picker-kinds", role: "group", "aria-label": "Kind" });
    const listNode = el("div", { class: "picker-list", role: "listbox", id, "aria-label": "Metrics", ...(opts.multiple ? { "aria-multiselectable": "true" } : {}) },
      el("div", { class: "pick-note", role: "status" }, "Loading…"));
    const state = { set: "featured", kind: null, anyFeatured: null, metrics: [], answer: null, failed: null };
    let shown = []; // the metrics listed, in order, with their option nodes
    let active = -1;
    let asked = 0;
    let timer = null;

    const search = () => input.value.trim();
    function path(cursor = null) {
      const params = new URLSearchParams();
      if (search()) params.set("search", search());
      if (state.kind) params.set("kind", state.kind);
      if (state.set === "featured" && state.anyFeatured !== false) params.set("featured", "true");
      params.set("limit", String(PAGE));
      if (cursor) params.set("cursor", cursor);
      return `/metrics?${params}`;
    }

    async function load({ more = null } = {}) {
      const call = ++asked;
      try {
        let answer = await view.api.get(path(more));
        if (state.anyFeatured === null) {
          state.anyFeatured = answer.featured > 0;
          if (!state.anyFeatured) answer = await view.api.get(path(more)); // nothing is featured: every metric, no switch
        }
        if (call !== asked || made?.pop !== pop) return;
        state.metrics = more ? [...state.metrics, ...(answer.metrics || [])] : answer.metrics || [];
        state.answer = answer;
        state.failed = null;
      } catch (error) {
        if (call !== asked || made?.pop !== pop || error.code === "aborted") return;
        state.failed = error.message || "The metrics couldn't be read.";
      }
      draw({ keep: Boolean(more) });
    }

    function mark(index, { scroll = true } = {}) {
      shown[active]?.node.classList.remove("active");
      active = shown.length ? Math.max(0, Math.min(shown.length - 1, index)) : -1;
      const now = shown[active];
      if (!now) {
        input.removeAttribute("aria-activedescendant");
        return;
      }
      now.node.classList.add("active");
      input.setAttribute("aria-activedescendant", now.node.id);
      if (scroll) now.node.scrollIntoView({ block: "nearest" });
    }

    function pick(index) {
      const found = shown[index];
      if (!found) return;
      mark(index, { scroll: false });
      if (found.locked) return; // the row says why
      const { metric } = found;
      if (!opts.multiple) {
        shut();
        if (typeof opts.onPick === "function") opts.onPick(metric, { selected: true });
        return;
      }
      const on = !selected.has(metric.name);
      if (on) selected.add(metric.name);
      else selected.delete(metric.name);
      draw({ keep: true });
      if (typeof opts.onPick === "function") opts.onPick(metric, { selected: on });
    }

    function option(metric, index) {
      const locked = refused(metric);
      const on = selected.has(metric.name);
      const node = el("div", { class: "picker-option", role: "option", id: `${id}-${index}`, "aria-selected": String(on), ...(locked ? { "aria-disabled": "true" } : {}) },
        bookmark(metric, { off: "space", view }),
        el("div", { class: "picker-text" },
          el("div", { class: "picker-title" }, el("span", { class: "picker-label" }, metric.label || metric.name), el("code", { class: "picker-name" }, metric.name)),
          locked ? el("div", { class: "picker-reason" }, locked) : null),
        on ? el("span", { class: "picker-added" }, icon("check", 14), "Added") : null,
        formatGlyph(metric.format));
      node.dataset.name = metric.name;
      node.addEventListener("click", () => {
        pick(index);
        if (made?.pop === pop) input.focus({ preventScroll: true });
      });
      shown.push({ metric, node, locked });
      return node;
    }

    function draw({ keep = false } = {}) {
      const at = keep ? active : -1;
      const top = listNode.scrollTop;
      const answer = state.answer;
      shown = [];
      if (state.failed) {
        listNode.replaceChildren(el("div", { class: "pick-note error-note", role: "alert" }, state.failed));
        mark(-1);
        return;
      }
      if (!answer) return;
      const facets = answer.facets || {};
      const sets = featuredCounts(facets);
      const onFeatured = state.set === "featured" && state.anyFeatured;
      switchSlot.replaceChildren(...(state.anyFeatured ? [featuredSwitch({
        ...sets, value: onFeatured ? "featured" : "all",
        onChange: (set) => {
          state.set = set;
          load();
        },
      })] : []));
      const kinds = kindItems(facets.kinds, { key, pressed: state.kind });
      const total = kinds.reduce((sum, each) => sum + each.count, 0);
      const chip = (value, text, count) => {
        const on = value === state.kind;
        const node = el("button", { type: "button", class: "kind-chip", "aria-pressed": String(on) }, text, el("span", { class: "set-count" }, num(count)));
        node.addEventListener("click", () => {
          state.kind = on || value === null ? null : value;
          load();
        });
        return node;
      };
      kindSlot.replaceChildren(chip(null, "All", total), ...kinds.map((each) => chip(each.value, each.label, each.count)));

      const hide = new Set(opts.exclude || []);
      const metrics = state.metrics.filter((metric) => !hide.has(metric.name));
      const nodes = [];
      if (!search() && hasCategories(answer)) {
        grouped(metrics).forEach((group, index) => {
          const heading = el("div", { class: "picker-heading", id: `${id}-g${index}` }, group.name || OTHER);
          nodes.push(el("div", { class: "picker-group", role: "group", "aria-labelledby": heading.id }, heading, group.metrics.map((metric) => option(metric, shown.length))));
        });
      } else {
        nodes.push(...metrics.map((metric) => option(metric, shown.length)));
      }
      if (!metrics.length) {
        nodes.push(el("div", { class: "pick-note", role: "status" }, search() ? `No ${onFeatured ? "featured " : ""}metric matches "${search()}".` : "No metrics to pick."));
      }
      const next = typeof answer.nextCursor === "string" && answer.nextCursor ? answer.nextCursor : null;
      if (next) {
        const more = el("button", { type: "button", class: "plain small picker-more" }, "Show more");
        more.addEventListener("click", () => {
          more.disabled = true;
          load({ more: next });
        });
        nodes.push(more);
      }
      const elsewhere = onFeatured && search() ? sets.all - sets.featured : 0;
      if (elsewhere > 0) {
        const all = el("button", { type: "button", class: "link picker-more" }, `${num(elsewhere)} more in All metrics`);
        all.addEventListener("click", () => {
          state.set = "all";
          load();
          input.focus({ preventScroll: true });
        });
        nodes.push(all);
      }
      listNode.replaceChildren(...nodes);
      if (keep) {
        listNode.scrollTop = top;
        mark(at, { scroll: false });
      } else {
        const first = shown.findIndex((each) => !each.locked); // the first metric that can be picked
        mark(first < 0 ? 0 : first, { scroll: false });
        listNode.scrollTop = 0;
      }
    }

    input.addEventListener("input", () => {
      clearTimeout(timer);
      timer = setTimeout(() => load(), 150);
    });
    input.addEventListener("keydown", (event) => {
      const to = event.key === "ArrowDown" ? active + 1 : event.key === "ArrowUp" ? active - 1
        : event.key === "Home" && !input.value ? 0 : event.key === "End" && !input.value ? shown.length - 1 : null;
      if (to !== null) {
        event.preventDefault();
        mark(to);
      } else if (event.key === "Enter") {
        event.preventDefault();
        pick(active);
      }
    });

    pop.node.hidden = true; // until catalog.css is in: never unstyled
    pop.node.append(
      el("div", { class: "sheet-head" }, el("h2", {}, opts.label),
        el("button", { type: "button", class: "icon-button", "aria-label": "Close", onclick: () => shut() }, icon("x", 16))),
      el("div", { class: "search-box" }, icon("search", 14), input),
      switchSlot, kindSlot, listNode,
      el("div", { class: "pop-foot picker-foot", "aria-hidden": "true" },
        el("span", { class: "kbd" }, "↑"), el("span", { class: "kbd" }, "↓"), el("span", {}, "move"),
        el("span", { class: "kbd" }, "Enter"), el("span", {}, opts.multiple ? "add or remove" : "pick"),
        el("span", { class: "kbd" }, "Esc"), el("span", {}, "close")));
    made = {
      pop,
      stop: () => clearTimeout(timer),
      redraw: () => draw({ keep: true }),
      select: (names) => { selected = new Set(names || []); },
    };
    catalogStyles(element).then(() => {
      if (made?.pop !== pop) return;
      pop.node.hidden = false;
      pop.place(input);
    });
    load();
  }

  button.addEventListener("click", () => {
    if (made && made.pop.isOpen()) shut();
    else open();
  });

  return {
    element,
    open,
    close: () => shut(),
    isOpen: () => Boolean(made && made.pop.isOpen()),
    update(next = {}) {
      opts = { ...opts, ...next };
      words.textContent = opts.text ?? opts.label;
      if (!made || !made.pop.isOpen()) return;
      if ("selected" in next) made.select(opts.selected); // what is chosen is the embedder's to say
      made.redraw();
    },
    destroy() {
      shut({ focus: false });
      element.remove();
    },
  };
}
