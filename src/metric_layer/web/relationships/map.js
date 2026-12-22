// The map (contract Part 11, D15.1; board P11-Relationships): one box for each semantic
// model, and an arrow from each foreign entity to the primary entity it points to, labelled
// `brand · many to one`.
//
// Where things sit is worked out here, from the models and links alone, so the same project
// always draws the same map:
//
//   columns   a model nothing links to is in the first column (the facts); a model is one
//             column right of the furthest model that links to it (the dimensions)
//   rows      the first column keeps the server's order, joined models first; every other
//             column is ordered by where its arrows come from, so few arrows cross
//   arrows    leave the box at the foreign entity's own line, run to a channel of their own
//             between the columns, and arrive at a place of their own on the target
//   far links a link that skips a column runs under the boxes; one that points back or at
//             its own table isn't drawn, and the page says how many (the Links list has all)

import { el } from "../dom.js";
import { plural } from "../format.js";
import { TYPE_LABELS } from "../models/list.js";
import { kindText, sameName } from "./words.js";

const EDGE = 16; // the canvas's padding
const TOP = 24;
const FIRST_WIDTH = 296; // the first column's boxes
const WIDTH = 256;
const GUTTER = 244; // between two columns: channels, then the arrows' labels
const GAP = 32; // between two boxes of a column
const PAD = 13; // a box's padding and border
const TITLE = 22;
const LINE = 20;
const SLOT = 30; // between two arrows arriving at one box: room for a label
const CHANNELS = [16, 60]; // where a gutter's channels sit, from its left edge
const LABEL_FROM = 72;
const RADIUS = 6;

const boxHeight = (model, arriving) => Math.max(PAD * 2 + TITLE + LINE * (2 + Math.max(1, model.entities.length)), SLOT * (arriving + 1));
const entityY = (box, index) => box.y + PAD + TITLE + LINE + LINE * index + LINE / 2;

// layout(models, links) -> {width, height, boxes, arrows, undrawn}
//   boxes:  [{model, x, y, w, h}]
//   arrows: [{link, d, head: [x, y], label: {x, y, w}}]
export function layout(models, links) {
  const byName = new Map(models.map((model) => [model.name, model]));
  const real = links.filter((link) => byName.has(link.from.model) && byName.has(link.to.model));
  const incoming = new Map(models.map((model) => [model.name, []]));
  for (const link of real) if (link.from.model !== link.to.model) incoming.get(link.to.model).push(link);

  // The column of each model: the longest chain of links that reaches it.
  const level = new Map();
  const walking = new Set();
  const levelOf = (name) => {
    if (level.has(name)) return level.get(name);
    if (walking.has(name)) return 0; // a circle of links: stop here
    walking.add(name);
    const found = incoming.get(name).reduce((most, link) => Math.max(most, levelOf(link.from.model) + 1), 0);
    walking.delete(name);
    level.set(name, found);
    return found;
  };
  for (const model of models) levelOf(model.name);

  const drawn = [];
  const undrawn = [];
  for (const link of real) (level.get(link.to.model) > level.get(link.from.model) ? drawn : undrawn).push(link);
  const arriving = new Map(models.map((model) => [model.name, drawn.filter((link) => link.to.model === model.name)]));
  const leaving = new Set(drawn.map((link) => link.from.model));

  const count = Math.max(0, ...level.values()) + 1;
  const columnX = [];
  for (let k = 0, x = EDGE; k < count; k += 1) {
    columnX.push(x);
    x += (k === 0 ? FIRST_WIDTH : WIDTH) + GUTTER;
  }
  const boxes = new Map();
  const place = (model, k, y) => {
    const box = { model, x: columnX[k], y, w: k === 0 ? FIRST_WIDTH : WIDTH, h: boxHeight(model, arriving.get(model.name).length), column: k };
    boxes.set(model.name, box);
    return box;
  };
  const sourceY = (link) => {
    const box = boxes.get(link.from.model);
    const at = box.model.entities.findIndex((entity) => sameName(entity.column, link.from.column) && entity.name === link.entity);
    return entityY(box, Math.max(0, at));
  };

  for (let k = 0; k < count; k += 1) {
    const here = models.filter((model) => level.get(model.name) === k);
    let y = TOP;
    if (k === 0) {
      // The server's order, with the models that join nothing last.
      for (const model of [...here.filter((each) => leaving.has(each.name)), ...here.filter((each) => !leaving.has(each.name))]) {
        y += place(model, k, y).h + GAP;
      }
      continue;
    }
    const middle = (model) => {
      const from = arriving.get(model.name).map(sourceY);
      return from.reduce((sum, each) => sum + each, 0) / (from.length || 1);
    };
    const order = here.map((model) => ({ model, middle: middle(model), height: boxHeight(model, arriving.get(model.name).length) }))
      .sort((a, b) => a.middle - b.middle);
    // Spread over the height of the column before, so the arrows fan out; one box alone
    // sits level with where its arrows come from.
    const before = Math.max(0, ...[...boxes.values()].filter((box) => box.column === k - 1).map((box) => box.y + box.h)) - TOP;
    const used = order.reduce((sum, each) => sum + each.height, 0);
    const gap = order.length > 1 ? Math.max(GAP, Math.floor((before - used) / (order.length - 1))) : GAP;
    if (order.length === 1) y = Math.max(TOP, Math.round(order[0].middle - order[0].height / 2));
    for (const each of order) y = place(each.model, k, y).y + each.height + gap;
  }

  let bottom = Math.max(TOP, ...[...boxes.values()].map((box) => box.y + box.h));
  // Where each arrow arrives: its own place on the target, in the order the arrows come from.
  const targetY = new Map();
  for (const [name, list] of arriving) {
    const box = boxes.get(name);
    [...list].sort((a, b) => sourceY(a) - sourceY(b)).forEach((link, index, all) => {
      targetY.set(link, Math.round(box.y + (box.h * (index + 1)) / (all.length + 1)));
    });
  }

  // Each gutter's channels: one for each arrow that turns in it. An arrow that skips a
  // column turns twice, in the gutter it leaves by and in the one it arrives by, and runs
  // between them in a lane under the boxes.
  const gutters = Array.from({ length: count }, () => []);
  const far = drawn.filter((link) => level.get(link.to.model) - level.get(link.from.model) > 1);
  const lanes = new Map(far.map((link, index) => [link, bottom + 20 + index * 8]));
  if (far.length) bottom += 20 + far.length * 8;
  for (const link of drawn) {
    const from = level.get(link.from.model);
    const to = level.get(link.to.model);
    const lane = lanes.get(link);
    if (lane === undefined) gutters[from].push({ link, part: "whole", from: sourceY(link), to: targetY.get(link) });
    else {
      gutters[from].push({ link, part: "out", from: sourceY(link), to: lane });
      gutters[to - 1].push({ link, part: "in", from: lane, to: targetY.get(link) });
    }
  }
  const channel = new Map(); // `${part}` of a link -> its x
  gutters.forEach((turns, k) => {
    const start = columnX[k] + (k === 0 ? FIRST_WIDTH : WIDTH);
    // Going down, the highest start takes the channel furthest right; going up, the lowest.
    const down = turns.filter((turn) => turn.to >= turn.from).sort((a, b) => a.from - b.from);
    const up = turns.filter((turn) => turn.to < turn.from).sort((a, b) => b.from - a.from);
    const ordered = [...down, ...up];
    const step = ordered.length > 1 ? Math.min(10, (CHANNELS[1] - CHANNELS[0]) / (ordered.length - 1)) : 0;
    const right = CHANNELS[0] + step * (ordered.length - 1);
    ordered.forEach((turn, index) => channel.set(`${turn.part}:${links.indexOf(turn.link)}`, Math.round(start + right - step * index)));
  });

  const corner = (x, fromY, toY) => {
    // A turn out of a horizontal line into a vertical one and back, rounded when there is room.
    const r = Math.min(RADIUS, Math.abs(toY - fromY) / 2);
    const way = toY > fromY ? 1 : -1;
    return r < 1 ? `H ${x} V ${toY}` : `H ${x - r} Q ${x} ${fromY} ${x} ${fromY + way * r} V ${toY - way * r} Q ${x} ${toY} ${x + r} ${toY}`;
  };
  const arrows = drawn.map((link) => {
    const key = links.indexOf(link);
    const from = boxes.get(link.from.model);
    const to = boxes.get(link.to.model);
    const startY = sourceY(link);
    const endY = targetY.get(link);
    const lane = lanes.get(link);
    let d = `M ${from.x + from.w} ${startY} `;
    if (lane === undefined) d += corner(channel.get(`whole:${key}`), startY, endY);
    else {
      const out = channel.get(`out:${key}`);
      const back = channel.get(`in:${key}`);
      d += `H ${out - RADIUS} Q ${out} ${startY} ${out} ${startY + RADIUS} V ${lane - RADIUS} Q ${out} ${lane} ${out + RADIUS} ${lane} `;
      d += `H ${back - RADIUS} Q ${back} ${lane} ${back} ${lane - RADIUS} V ${endY + RADIUS} Q ${back} ${endY} ${back + RADIUS} ${endY}`;
    }
    d += ` H ${to.x - 7}`;
    const gutter = to.x - GUTTER;
    return { link, d, head: [to.x - 1, endY], label: { x: gutter + LABEL_FROM, y: endY - 24, w: GUTTER - LABEL_FROM - 10 } };
  });

  const last = columnX[count - 1] + (count === 1 ? FIRST_WIDTH : WIDTH);
  return { width: last + EDGE, height: bottom + TOP, boxes: [...boxes.values()], arrows, undrawn };
}

// A model made by a prediction (ml writes those under models/predictions/): the dashed
// orange outline predictions have everywhere.
const predicted = (model) => /(^|\/)predictions\//.test(model.sqlFile || "");

// drawMap({models, links}, {selected, onSelect}) -> {node, select(name)}
export function drawMap(data, { selected = null, onSelect }) {
  const plan = layout(data.models, data.links);
  const labelOf = new Map(data.models.map((model) => [model.name, model.semanticModel || model.name]));
  const buttons = new Map();

  const boxes = plan.boxes.map((box) => {
    const { model } = box;
    const type = model.tableType in TYPE_LABELS ? model.tableType : "other";
    const button = el("button", {
      type: "button", class: `rel-box${predicted(model) ? " predicted" : ""}`, "aria-pressed": String(model.name === selected),
      style: `left: ${box.x}px; top: ${box.y}px; width: ${box.w}px; height: ${box.h}px`,
    },
    el("span", { class: "rel-box-title" }, el("b", {}, model.semanticModel || model.name),
      type === "other" ? null : el("span", { class: `rel-kind ${type}` }, TYPE_LABELS[type])),
    el("span", { class: "rel-box-line rel-box-table" }, model.name),
    model.entities.length
      ? model.entities.map((entity) => el("span", { class: "rel-box-line", title: `${entity.type}: ${entity.name} (${entity.column})` },
        `${entity.type}: `, el("b", {}, entity.name), ` (${entity.column})`))
      : el("span", { class: "rel-box-line" }, "No entities, so no joins"),
    el("span", { class: "rel-box-line rel-box-counts" }, `${plural(model.dimensions.length, "dimension")} · ${plural(model.metrics.length, "metric")}`));
    button.dataset.model = model.name;
    button.addEventListener("click", () => onSelect(model.name));
    buttons.set(model.name, button);
    return button;
  });

  const lines = el("svg:svg", { class: "rel-lines", width: plan.width, height: plan.height, viewBox: `0 0 ${plan.width} ${plan.height}`, "aria-hidden": "true" },
    plan.arrows.flatMap((arrow) => [
      el("svg:path", { d: arrow.d, class: "rel-line" }),
      el("svg:path", { d: `M ${arrow.head[0]} ${arrow.head[1]} l -8 -4.5 v 9 z`, class: "rel-head" }),
    ]));
  const labels = plan.arrows.map((arrow) => {
    const { link } = arrow;
    const node = el("div", { class: "rel-arrow-label", style: `left: ${arrow.label.x}px; top: ${arrow.label.y}px; width: ${arrow.label.w}px`, title: `${link.entity} · ${kindText(link.kind)}` },
      el("span", { class: "sr" }, `From ${labelOf.get(link.from.model)} to ${labelOf.get(link.to.model)}: `), `${link.entity} · ${kindText(link.kind)}`);
    node.dataset.from = `${link.from.model}.${link.from.column}`;
    return node;
  });

  const canvas = el("div", { class: "rel-canvas", style: `width: ${plan.width}px; height: ${plan.height}px` }, lines, boxes, labels);
  const scroller = el("div", { class: "rel-map", role: "group", "aria-label": "Map of semantic models and their links", tabindex: "0" }, canvas);
  const swipe = el("p", { class: "rel-swipe", hidden: "" }, "Swipe sideways to see the rest of the map.");
  const node = el("div", { class: "rel-map-wrap" }, scroller, swipe,
    plan.undrawn.length
      ? el("p", { class: "rel-swipe" }, `${plural(plan.undrawn.length, "link")} ${plan.undrawn.length === 1 ? "points" : "point"} back at an earlier table, so ${plan.undrawn.length === 1 ? "it isn't" : "they aren't"} drawn here. The Links list has ${plan.undrawn.length === 1 ? "it" : "them"}.`)
      : null,
    el("p", { class: "rel-legend" },
      el("b", {}, "primary"), ": the column that names one row. ", el("b", {}, "foreign"), ": a column that points to another table's primary. An arrow runs from the foreign entity to its primary."));

  return {
    node,
    // Says whether the map is wider than its card, once it is on the page.
    measure() {
      swipe.hidden = scroller.scrollWidth <= scroller.clientWidth + 1;
    },
    select(name) {
      for (const [model, button] of buttons) button.setAttribute("aria-pressed", String(model === name));
    },
  };
}
