// The page's filter controls beyond P1-page's category control (contract Part 11, D13;
// Part 12, 12.2.5; boards P11-Filters, P11-FilterBuilder and P11-GrainsFiltersPhone):
// number ranges, yes-or-no filters, metric conditions, segments and + Filter. PD2 owns
// this folder and adds itself through the registries (11.6.5), never by editing
// shell.js, ml.js or dashboard.js. plugins.js imports this file.
//
// Each kind of describe.filters[] entry gets its control (registerFilterControl), and
// each control's part of the link round-trips through registerUrlParam (D13.3, 2.5.5):
//
//   op.<dim>=between  f.<dim>=100  f.<dim>=      a number filter (an empty value is an open end)
//   f.<dim>=true                                  a yes-or-no filter
//   m.<index>=45000                               a metric condition's number
//   s.<index>=1 | 0                               a segment switched on or off
//   w=<base64url JSON>                            + Filter's conditions, at most 2 KB
//
// and each adds itself to a block's request: filters (operator objects), conditions,
// segments and where. What equals the file's default is left out of the link. A
// parameter the page knows but can't use is dropped, and said; one naming nothing the
// page has (m.spend, op.<a dimension that isn't a filter here>, w on a dashboard
// without + Filter) stays in the link as it came, and is never sent.

import { rangeLabel } from "../format.js";
import { registerFilterControl, registerUrlParam } from "../registry.js";
import { toast } from "../toast.js";
import { booleanControl, booleanRequest, booleanValue, defaultBoolean } from "./boolean.js";
import { checkTree, decodeTree, encodeTree, LIMITS, labelBook, learnLabels, plusFilter, SHAPE } from "./builder.js";
import { byLabel, metricControl, readMetricValue } from "./metric.js";
import {
  canonical, defaultNumber, jsonNumber, NUMBER_TEXT, numberControl, numberPick, numberRequest, numberUrl, sameNumber, URL_NUMBER_OPS,
} from "./number.js";
import { segmentControl } from "./segment.js";

// ---- the styles: once in each page's root, next to ml.css ----

const STYLE = `
.ml .op-control { position: relative; gap: 0; }
.ml .op-trigger { width: 100%; max-width: none; min-width: 0; }
.ml .op-trigger[aria-disabled="true"] { color: var(--muted); background: var(--sunken); cursor: default; }
.ml .op-pop { min-width: 100%; width: max-content; }
.ml .op-item { flex-wrap: nowrap; gap: 16px; }
.ml .op-end { display: inline-flex; align-items: center; gap: 8px; margin-left: auto; }
.ml .op-symbol { font: 12px var(--mono); color: var(--muted); }
.ml .op-item.on .op-symbol { color: inherit; }

.ml .number-pop { width: 320px; max-width: calc(100vw - 16px); }
.ml .number-body, .ml .metric-body { display: flex; flex-direction: column; gap: 10px; padding: 14px 14px 12px; }
.ml .number-heading { font-size: 12px; font-weight: 500; color: var(--muted); }
.ml .number-fields:empty { display: none; }
.ml .number-pair { display: flex; align-items: center; gap: 8px; }
.ml .number-dash { flex: none; color: var(--muted); }
.ml .number-input { width: 100%; min-width: 0; font-variant-numeric: tabular-nums; }
.ml .number-input.bad, .ml .builder-row.no-values .builder-value .trigger, .ml .builder-row.no-dimension .builder-dimension .trigger { border-color: var(--bad); box-shadow: 0 0 0 1px var(--bad); }
.ml .number-error, .ml .builder-problem { display: flex; align-items: flex-start; gap: 6px; font-size: 12px; color: var(--error); }
.ml .number-error svg, .ml .builder-problem svg { flex: none; margin-top: 2px; }
.ml .number-hints { display: flex; justify-content: space-between; gap: 12px; font-size: 12px; color: var(--muted); font-variant-numeric: tabular-nums; }

.ml .control-metric .trigger { max-width: 360px; }
.ml .metric-pop { width: 340px; max-width: calc(100vw - 16px); }
.ml .metric-head { font-size: 14px; font-weight: 600; }
.ml .metric-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 8px; }
.ml .metric-note { display: flex; align-items: flex-start; gap: 6px; margin: 0; font-size: 12px; color: var(--muted); }
.ml .metric-note svg { flex: none; margin-top: 2px; }

.ml .segment-box { display: flex; align-items: center; min-height: 44px; border: 1px solid var(--control-line); border-radius: 8px; background: var(--card); }
.ml .segment-box.on { border-color: var(--accent); box-shadow: 0 0 0 1px var(--accent); background: var(--accent-bg); }
.ml .segment-switch { display: flex; align-items: center; gap: 10px; min-height: 42px; min-width: 0; padding: 0 4px 0 12px; border: none; border-radius: 8px 0 0 8px; background: none; color: var(--ink); font-size: 14px; font-weight: 500; text-align: left; }
.ml .segment-box.on .segment-switch { color: var(--accent-ink); }
.ml .segment-name { min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.ml .segment-knob { position: relative; flex: none; width: 34px; height: 20px; border-radius: 999px; background: var(--control-line); transition: background 0.15s; }
.ml .segment-knob::after { content: ""; position: absolute; top: 2px; left: 2px; width: 16px; height: 16px; border-radius: 50%; background: var(--card); box-shadow: 0 1px 2px rgba(20, 22, 26, 0.25); transition: left 0.15s; }
.ml .segment-box.on .segment-knob { background: var(--accent); }
.ml .segment-box.on .segment-knob::after { left: 16px; }
.ml .segment-info { display: grid; place-items: center; flex: none; width: 36px; min-height: 42px; margin-left: auto; border: none; border-radius: 0 8px 8px 0; background: none; color: var(--muted); }
.ml .segment-info:hover, .ml .segment-info[aria-expanded="true"] { color: var(--ink); }
.ml .segment-pop { width: 340px; max-width: calc(100vw - 16px); }
.ml .segment-body { display: flex; flex-direction: column; gap: 6px; padding: 14px 16px 10px; }
.ml .segment-title { margin: 0; font-size: 14px; font-weight: 600; }
.ml .segment-lead { margin: 0; font-size: 13px; color: var(--muted); }
.ml .segment-list { display: flex; flex-direction: column; gap: 6px; margin: 4px 0 0; padding-left: 20px; font-size: 14px; overflow-wrap: anywhere; }
.ml .segment-list .joiner { color: var(--muted); }
.ml .segment-file { display: flex; align-items: flex-start; gap: 6px; margin: 0; padding: 10px 16px 14px; border-top: 1px solid var(--line); font-size: 12px; color: var(--muted); }
.ml .segment-file svg { flex: none; margin-top: 2px; }

.ml .plus-filter { display: contents; }
/* + Filter's chips and button have no label of their own: they line up with the buttons beside them. */
.ml .added-control > .control-label, .ml .control-plus > .control-label { display: none; }
.ml .controls > .plus-filter > .control { align-self: flex-end; }
.ml .chip-row { display: flex; align-items: stretch; min-width: 0; max-width: 360px; border: 1px solid color-mix(in srgb, var(--accent) 45%, transparent); border-radius: 8px; background: var(--accent-bg); }
.ml .added-chip { min-width: 0; border: none; background: none; box-shadow: none; color: var(--accent-ink); padding-right: 6px; }
.ml .added-chip:hover { border: none; }
.ml .added-chip[aria-expanded="true"] { box-shadow: none; text-decoration: underline; text-underline-offset: 3px; }
.ml .added-static { display: flex; align-items: center; cursor: default; }
.ml .chip-row:focus-within { box-shadow: 0 0 0 1px var(--accent); }
.ml .chip-remove { display: grid; place-items: center; flex: none; width: 40px; border: none; border-radius: 0 8px 8px 0; background: none; color: var(--accent-ink); }
.ml .chip-remove:hover { background: color-mix(in srgb, var(--accent) 12%, transparent); }
.ml .control-plus .trigger { min-width: 0; justify-content: flex-start; gap: 8px; border-style: dashed; color: var(--accent-ink); background: none; }
.ml .control-plus .trigger[aria-disabled="true"], .ml .plus-button[aria-disabled="true"] { color: var(--faint); background: var(--sunken); cursor: default; }
.ml .tip.float.ml-filter-tip { z-index: 61; }

.ml .control-advanced .trigger { max-width: 260px; }
.ml .builder-pop { width: min(780px, calc(100vw - 16px)); }
.ml .builder-head { display: flex; align-items: center; justify-content: space-between; gap: 12px; padding: 10px 10px 4px 20px; }
.ml .builder-head h2 { margin: 0; font-size: 18px; font-weight: 600; }
.ml .builder-scroll { display: flex; flex-direction: column; gap: 12px; padding: 8px 20px 16px; }
.ml .builder-group { display: flex; flex-direction: column; gap: 10px; padding: 12px; border: 1px solid var(--line); border-radius: 10px; background: var(--card); }
.ml .builder-group.nested { background: var(--sunken); }
.ml .builder-group.nested .builder-group.nested { background: var(--card); }
.ml .builder-match { display: flex; align-items: center; gap: 12px; }
.ml .builder-match .seg { flex: none; }
.ml .builder-of { font-size: 13px; color: var(--muted); }
.ml .builder-match .builder-remove { margin-left: auto; }
.ml .builder-condition { display: flex; flex-direction: column; gap: 4px; }
.ml .builder-row { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 132px) minmax(0, 1.8fr) 44px; align-items: start; gap: 8px; }
.ml .builder-row .control-label { display: none; }
.ml .builder-row .trigger { max-width: none; min-width: 0; width: 100%; }
.ml .builder-row .builder-dimension { grid-column: 1; }
.ml .builder-row .builder-op { grid-column: 2; }
.ml .builder-row .builder-value { grid-column: 3; }
.ml .builder-row .builder-remove { grid-column: 4; border-color: transparent; background: none; color: var(--muted); }
.ml .builder-row .builder-remove:hover, .ml .builder-match .builder-remove:hover { background: var(--sunken); color: var(--ink); }
.ml .builder-match .builder-remove { border-color: transparent; background: none; color: var(--muted); }
.ml .builder-wait { align-self: center; color: var(--muted); }
.ml .builder-row.fixed { grid-template-columns: minmax(0, 1fr) 44px; }
.ml .builder-fixed { display: flex; align-items: center; min-height: 44px; padding: 0 12px; border: 1px solid var(--line); border-radius: 8px; background: var(--sunken); font-size: 14px; overflow-wrap: anywhere; }
.ml .builder-problem { padding-left: 2px; }
.ml .builder-adds { display: flex; flex-wrap: wrap; gap: 8px; }
.ml .plus-button { display: inline-flex; align-items: center; gap: 8px; min-height: 44px; padding: 0 14px; border: 1px dashed var(--control-line); border-radius: 8px; background: none; color: var(--accent-ink); font-size: 14px; font-weight: 500; }
.ml .plus-button:hover:not([aria-disabled="true"]) { background: var(--accent-bg); }
.ml .builder-empty { margin: 0; font-size: 13px; color: var(--muted); }
.ml .builder-reads { margin: 0; padding: 10px 12px; border-radius: 8px; background: var(--sunken); font-size: 14px; line-height: 1.5; overflow-wrap: anywhere; }
.ml .builder-reads-label { color: var(--muted); }
.ml .builder-long { margin: 0; }
.ml .builder-foot { gap: 12px; }
.ml .builder-counts { font-size: 13px; color: var(--muted); font-variant-numeric: tabular-nums; }

@media (max-width: 640px) {
  .ml .number-input, .ml .metric-input { font-size: 16px; }
  .ml .chip-row { max-width: none; width: 100%; }
  .ml .control-plus .trigger { width: 100%; }
  .ml .segment-box { width: 100%; }
  .ml .control-metric .trigger { max-width: none; }
  /* The small popovers come up from the bottom over a dimmed page; the builder fills the screen. */
  .ml .pop.number-pop, .ml .pop.metric-pop, .ml .pop.segment-pop { top: auto; bottom: 0; max-height: 92vh; overflow-y: auto; border-radius: 16px 16px 0 0; box-shadow: 0 0 0 100vmax rgba(20, 22, 26, 0.45); }
  .ml .pop.number-pop .pop-foot, .ml .pop.metric-pop .pop-foot { flex-direction: row; justify-content: flex-end; }
  .ml .pop.number-pop .pop-buttons > *, .ml .pop.metric-pop .pop-buttons > * { flex: 0 0 auto; }
  .ml .pop.builder-pop { overflow-y: auto; }
  /* A menu inside a sheet opens in place, and the sheet grows to show all of it. */
  .ml .number-pop .op-pop, .ml .metric-pop .op-pop, .ml .builder-pop .op-pop { position: static; width: auto; margin-top: 6px; box-shadow: none; }
  .ml .builder-pop .builder-head { padding: 12px 8px 4px 16px; }
  .ml .builder-scroll { padding: 8px 12px 16px; }
  .ml .builder-group { padding: 10px; }
  .ml .builder-of { display: none; }
  .ml .builder-row { grid-template-columns: minmax(0, 0.9fr) minmax(0, 1.1fr) 44px; padding: 8px; border: 1px solid var(--line); border-radius: 8px; background: var(--card); }
  .ml .builder-row .builder-dimension { grid-column: 1 / 3; grid-row: 1; }
  .ml .builder-row .builder-remove { grid-column: 3; grid-row: 1; }
  .ml .builder-row .builder-op { grid-column: 1; grid-row: 2; }
  .ml .builder-row .builder-value { grid-column: 2 / 4; grid-row: 2; }
  .ml .builder-row .number-pair { gap: 4px; }
  .ml .builder-row.fixed { padding: 0; border: none; }
  .ml .builder-foot { flex-direction: row !important; align-items: center !important; justify-content: space-between; }
}
`;

const STYLED = new WeakSet(); // roots that have the style

function attach(root) {
  if (!root || STYLED.has(root) || typeof root.querySelector !== "function") return;
  if (root.querySelector(":scope > style[data-ml-filters]")) {
    STYLED.add(root);
    return;
  }
  const style = document.createElement("style");
  style.setAttribute("data-ml-filters", "");
  style.textContent = STYLE;
  (root instanceof Document ? root.head : root).append(style);
  STYLED.add(root);
}

// Puts the style in the root a control is drawn into: the dashboard's (page.main is in
// it already), else the node's own once it is placed. A root that is emptied and drawn
// again (mount() on the same element) gets it again.
function placeStyle(node, main) {
  const now = main && main.isConnected ? main.getRootNode() : null;
  if (now && now !== main) {
    if (!now.querySelector(":scope > style[data-ml-filters]")) STYLED.delete(now);
    attach(now);
    return;
  }
  queueMicrotask(() => {
    const root = node && node.isConnected ? node.getRootNode() : null;
    if (root && root !== node) {
      if (!root.querySelector(":scope > style[data-ml-filters]")) STYLED.delete(root);
      attach(root);
    } else {
      requestAnimationFrame(() => node && node.isConnected && attach(node.getRootNode()));
    }
  });
}

// What the link said that the page couldn't use, kept until a control can say it (a toast).
const NOTES = new WeakMap(); // describe payload -> [sentences]
function note(info, text) {
  if (!info || typeof info !== "object") return;
  const list = NOTES.get(info) || [];
  if (!list.includes(text)) list.push(text);
  NOTES.set(info, list);
}

// Every render of this folder's controls: the style, and what the link couldn't do.
export function styled(render) {
  return (ctx, args = {}) => {
    const node = render(ctx, args);
    const page = args.page || null;
    placeStyle(node, page && page.main);
    if (page && page.info && NOTES.has(page.info)) {
      for (const text of NOTES.get(page.info).splice(0)) toast(page.root, text);
    }
    return node;
  };
}

// ---- the filters, as describe gives them ----

const filtersOf = (info) => (info && Array.isArray(info.filters) ? info.filters : []);
const named = (info, kinds) => new Map(filtersOf(info).filter((filter) => kinds.includes(filter.kind) && typeof filter.dimension === "string").map((filter) => [filter.dimension, filter]));
const labelOf = (filter) => filter.label || filter.dimension;
const indexOf = (info, kind, text) => {
  if (!/^\d{1,4}$/.test(text)) return -1;
  const at = Number(text);
  return filtersOf(info)[at] && filtersOf(info)[at].kind === kind ? at : -1;
};
const builderOf = (info) => filtersOf(info).find((filter) => filter.kind === "builder") || null;
const onDashboard = (info) => Boolean(info) && typeof info.file === "string";
// + Filter's tree can be used where a dashboard offers + Filter, and in the explorer.
const treeAllowed = (info) => !onDashboard(info) || Boolean(builderOf(info));

const pack = (key, map, raw) => (Object.keys(map).length || raw.length ? { [key]: map, raw } : null);
const rawOf = (value) => (value && Array.isArray(value.raw) ? value.raw : []);
const sending = (value, key) => (value && value[key] && typeof value[key] === "object" ? value[key] : {});

// ---- m.<index>: a metric condition's number ----

registerUrlParam("m.", (entries, info) => {
  const conditions = {};
  const raw = [];
  for (const [key, text] of entries) {
    const at = indexOf(info, "metric", key.slice(2));
    if (at < 0) {
      raw.push([key, text]);
      continue;
    }
    const filter = filtersOf(info)[at];
    const found = readMetricValue(filter.op, text);
    if (found.error || found.value == null) note(info, `"${text}" can't be used for ${filter.label || "a metric condition"}; the file's number was kept`);
    else conditions[at] = found.value;
  }
  return pack("conditions", conditions, raw);
}, (value) => [...Object.entries(sending(value, "conditions")).map(([at, text]) => [`m.${at}`, text]), ...rawOf(value)], {
  request(value, body, info) {
    const conditions = Object.entries(sending(value, "conditions"))
      .filter(([at]) => indexOf(info, "metric", at) >= 0)
      .map(([at, text]) => ({ filter: Number(at), values: [jsonNumber(text)] }))
      .sort((a, b) => a.filter - b.filter);
    if (conditions.length) body.conditions = conditions;
  },
});

// ---- op.<dim>: a number filter's operator ----

// Numbers have their operator in op.<dim> and their values in f.<dim>. Each of the two
// request hooks keeps what it read next to the request (weak maps keyed by it), so the
// number filter's request is whole whichever of them runs last.
const OPS_READ = new WeakMap(); // request body -> {dimension: op}
const VALUES_READ = new WeakMap(); // request body -> {dimension: [texts]}

function numberFromLink(filter, op, texts) {
  const fallback = defaultNumber(filter);
  if (op == null && texts == null) return fallback;
  const chosen = op ?? fallback.op;
  if (texts == null) return numberPick(chosen, fallback.values);
  return numberPick(chosen, texts.map((text) => (text === "" ? null : canonical(text))));
}

function numberRequests(body, info) {
  const numbers = named(info, ["number"]);
  const ops = OPS_READ.get(body) || {};
  const values = VALUES_READ.get(body) || {};
  for (const dimension of new Set([...Object.keys(ops), ...Object.keys(values)])) {
    const filter = numbers.get(dimension);
    if (!filter) continue;
    body.filters = body.filters || {};
    body.filters[dimension] = numberRequest(numberFromLink(filter, ops[dimension] ?? null, values[dimension] ?? null));
  }
}

registerUrlParam("op.", (entries, info) => {
  const numbers = named(info, ["number"]);
  const ops = {};
  const raw = [];
  for (const [key, text] of entries) {
    const filter = numbers.get(key.slice(3));
    if (!filter) raw.push([key, text]);
    else if (URL_NUMBER_OPS.includes(text)) ops[filter.dimension] = text;
    else note(info, `"${text}" isn't a way to filter ${labelOf(filter)}; it was left out`);
  }
  return pack("ops", ops, raw);
}, (value) => [...Object.entries(sending(value, "ops")).map(([dimension, op]) => [`op.${dimension}`, op]), ...rawOf(value)], {
  request(value, body, info) {
    OPS_READ.set(body, sending(value, "ops"));
    numberRequests(body, info);
  },
});

// ---- f.<dim>: a number filter's values, a yes-or-no filter's value ----

registerUrlParam("f.", (entries, info) => {
  const mine = named(info, ["number", "boolean"]);
  const values = {};
  const raw = [];
  for (const [key, text] of entries) {
    const filter = mine.get(key.slice(2));
    if (!filter) raw.push([key, text]);
    else (values[filter.dimension] = values[filter.dimension] || []).push(text);
  }
  for (const [dimension, texts] of Object.entries(values)) {
    const filter = mine.get(dimension);
    if (filter.kind === "boolean") {
      if (texts.length !== 1 || !["true", "false", ""].includes(texts[0])) {
        note(info, `"${texts.join(", ")}" isn't true or false for ${labelOf(filter)}; the filter was left out`);
        delete values[dimension];
      }
      continue;
    }
    const wrong = texts.find((text) => text !== "" && !NUMBER_TEXT.test(text));
    if (wrong !== undefined || texts.length > 2) {
      note(info, `"${wrong ?? texts.join(", ")}" isn't a number for ${labelOf(filter)}; the filter was left out`);
      delete values[dimension];
    }
  }
  return pack("values", values, raw);
}, (value) => [...Object.entries(sending(value, "values")).flatMap(([dimension, texts]) => texts.map((text) => [`f.${dimension}`, text])), ...rawOf(value)], {
  request(value, body, info) {
    const all = sending(value, "values");
    const numbers = {};
    for (const [dimension, filter] of named(info, ["number", "boolean"])) {
      if (!(dimension in all)) continue;
      if (filter.kind === "number") numbers[dimension] = all[dimension];
      else {
        body.filters = body.filters || {};
        body.filters[dimension] = booleanRequest(booleanValue(all[dimension]));
      }
    }
    VALUES_READ.set(body, numbers);
    numberRequests(body, info);
  },
});

// ---- s.<index>: a segment switched on or off ----

const segmentDefault = (filter) => filter.default === "on" || filter.default === true;

registerUrlParam("s.", (entries, info) => {
  const segments = {};
  const raw = [];
  for (const [key, text] of entries) {
    const at = indexOf(info, "segment", key.slice(2));
    if (at < 0) raw.push([key, text]);
    else if (text === "1" || text === "0") segments[at] = text === "1";
    else note(info, `"${text}" can't switch ${filtersOf(info)[at].segment || "a segment"} on or off; it was left as the file sets it`);
  }
  return pack("segments", segments, raw);
}, (value) => [...Object.entries(sending(value, "segments")).map(([at, on]) => [`s.${at}`, on ? "1" : "0"]), ...rawOf(value)], {
  request(value, body, info) {
    const picked = sending(value, "segments");
    const known = Object.keys(picked).filter((at) => indexOf(info, "segment", at) >= 0);
    if (!known.length) return; // the file's defaults
    body.segments = filtersOf(info).map((filter, at) => (filter.kind !== "segment" ? -1 : (at in picked ? picked[at] : segmentDefault(filter)) ? at : -1))
      .filter((at) => at >= 0);
  },
});

// ---- w: + Filter's conditions ----

registerUrlParam("w", (entries, info) => {
  if (!treeAllowed(info)) return { tree: null, raw: entries };
  const text = entries[0][1];
  if (text.length > LIMITS.link) {
    note(info, "The link's added filters are longer than 2 KB; they were left out");
    return null;
  }
  // On a dashboard, + Filter's options are the dimensions it can add; the explorer's
  // server checks the names itself (its list of a metric's dimensions isn't every one).
  const builder = builderOf(info);
  const names = builder && Array.isArray(builder.options) && builder.options.length ? new Set(builder.options.map((option) => option.dimension)) : null;
  try {
    return { tree: checkTree(decodeTree(text), { names, metrics: !onDashboard(info) }), raw: [] };
  } catch (error) {
    note(info, error.message === SHAPE ? "The link's added filters couldn't be read; they were left out" : `${error.message} The link's added filters were left out`);
    return null;
  }
}, (value) => (value && value.tree ? [["w", encodeTree(value.tree)]] : rawOf(value)), {
  request(value, body, info) {
    if (value && value.tree && treeAllowed(info)) body.where = value.tree;
  },
});

// ---- the controls ----

// A pick goes to the link and the page draws again; the focus goes back to the control
// unless a press outside closed it (it stays where the press put it).
function apply(page, change, patch, focus) {
  change(patch);
  if (focus) page.main.querySelector(focus)?.focus({ preventScroll: true });
}

const extraOf = (page, prefix) => (page.state && page.state.extra ? page.state.extra[prefix] : null);
const triggerOf = (selector, attribute, value) => `${selector}[data-${attribute}="${CSS.escape(value)}"] .trigger`;

function numberOf(page, filter) {
  const op = sending(extraOf(page, "op."), "ops")[filter.dimension];
  const texts = sending(extraOf(page, "f."), "values")[filter.dimension];
  return numberFromLink(filter, op ?? null, texts ?? null);
}

function numberPatch(page, filter, pick) {
  const dimension = filter.dimension;
  const ops = { ...sending(extraOf(page, "op."), "ops") };
  const values = { ...sending(extraOf(page, "f."), "values") };
  delete ops[dimension];
  delete values[dimension];
  if (!sameNumber(pick, defaultNumber(filter))) {
    const url = numberUrl(pick);
    if (url.op) ops[dimension] = url.op;
    if (url.values) values[dimension] = url.values;
  }
  const rawOps = rawOf(extraOf(page, "op.")).filter(([key]) => key !== `op.${dimension}`);
  const rawValues = rawOf(extraOf(page, "f.")).filter(([key]) => key !== `f.${dimension}`);
  return { extra: { "op.": pack("ops", ops, rawOps), "f.": pack("values", values, rawValues) } };
}

registerFilterControl("number", styled((ctx, { filter, page, change }) => numberControl(ctx, {
  label: labelOf(filter), dimension: filter.dimension, pick: numberOf(page, filter), ops: filter.ops,
  stats: filter.min != null && filter.max != null ? { min: filter.min, max: filter.max } : null,
  onApply: (pick, how) => apply(page, change, numberPatch(page, filter, pick), how.outside ? null : triggerOf(".control-number", "dimension", filter.dimension)),
})));

function booleanOf(page, filter) {
  const texts = sending(extraOf(page, "f."), "values")[filter.dimension];
  return texts == null ? defaultBoolean(filter) : booleanValue(texts[0]);
}

registerFilterControl("boolean", styled((ctx, { filter, page, change }) => booleanControl(ctx, {
  label: labelOf(filter), dimension: filter.dimension, value: booleanOf(page, filter),
  onChange: (value) => {
    const values = { ...sending(extraOf(page, "f."), "values") };
    delete values[filter.dimension];
    if (value !== defaultBoolean(filter)) values[filter.dimension] = [value ?? ""];
    const raw = rawOf(extraOf(page, "f.")).filter(([key]) => key !== `f.${filter.dimension}`);
    apply(page, change, { extra: { "f.": pack("values", values, raw) } }, triggerOf(".control-boolean", "dimension", filter.dimension));
  },
})));

registerFilterControl("metric", styled((ctx, { filter, page, change }) => {
  const index = filtersOf(page.info).indexOf(filter);
  const fileValue = String(filter.value ?? (Array.isArray(filter.default) ? filter.default[0] : filter.default) ?? "");
  const own = sending(extraOf(page, "m."), "conditions");
  const value = own[index] ?? (NUMBER_TEXT.test(fileValue) ? canonical(fileValue) : fileValue);
  const known = filter.metricLabel || (page.info.metrics && page.info.metrics[filter.metric] && page.info.metrics[filter.metric].label);
  const range = page.range || {};
  return metricControl(ctx, {
    label: filter.label || null, index, op: filter.op, value,
    metricLabel: known || (typeof page.labelFor === "function" ? page.labelFor(filter.metric) : filter.metric),
    by: filter.byLabel || byLabel(filter.by), dates: range.start || range.end ? rangeLabel(range.start, range.end, page.info.today) : range.label || "All dates",
    onApply: (next, how) => {
      const conditions = { ...own };
      delete conditions[index];
      if (next !== (NUMBER_TEXT.test(fileValue) ? canonical(fileValue) : fileValue)) conditions[index] = next;
      apply(page, change, { extra: { "m.": pack("conditions", conditions, rawOf(extraOf(page, "m."))) } },
        how.outside ? null : triggerOf(".control-metric", "filter", String(index)));
    },
  });
}));

registerFilterControl("segment", styled((ctx, { filter, page, change }) => {
  const index = filtersOf(page.info).indexOf(filter);
  const own = sending(extraOf(page, "s."), "segments");
  const on = index in own ? own[index] : segmentDefault(filter);
  const metrics = Object.keys(page.info.metrics || {});
  const labels = labelsOf(page);
  return segmentControl(ctx, {
    name: filter.segment || filter.label || "Segment", index, on, where: filter.where || null, file: page.info.file,
    labels, ready: learnLabels(ctx, metrics),
    onToggle: (next) => {
      const segments = { ...own };
      delete segments[index];
      if (next !== segmentDefault(filter)) segments[index] = next;
      change({ extra: { "s.": pack("segments", segments, rawOf(extraOf(page, "s."))) } });
      page.main.querySelector(`.control-segment[data-filter="${index}"] .segment-switch`)?.focus({ preventScroll: true });
    },
  });
}));

// The labels of a dashboard's dimensions: + Filter's options, then its filters'.
function labelsOf(page) {
  const dimensions = [];
  const builder = builderOf(page.info);
  for (const option of (builder && builder.options) || []) dimensions.push(option);
  for (const filter of filtersOf(page.info)) {
    if (typeof filter.dimension === "string" && !["builder", "metric", "segment"].includes(filter.kind)) {
      dimensions.push({ dimension: filter.dimension, label: filter.label, kind: filter.kind === "entity" ? "entity" : undefined });
    }
  }
  const metrics = page.info.metrics || {};
  return labelBook({ dimensions, metric: (name) => (metrics[name] && metrics[name].label) || name });
}

// + Filter (D13.1): needs only `view`, so a Viewer has it too (U107, round 5).
registerFilterControl("builder", styled((ctx, { page, change }) => {
  const kept = extraOf(page, "w");
  const metrics = Object.keys(page.info.metrics || {});
  return plusFilter(ctx, {
    metrics, tree: kept && kept.tree ? kept.tree : null, labels: labelsOf(page),
    say: (text) => toast(page.root, text),
    onChange: (next, how = {}) => {
      change({ extra: { w: next ? { tree: next, raw: [] } : null } });
      if (how.focus == null) return;
      const chip = how.focus === "add" ? null : page.main.querySelector(`.plus-filter > [data-at="${how.focus}"] .trigger`);
      (chip || page.main.querySelector(".control-plus .trigger"))?.focus({ preventScroll: true });
    },
  });
}));
