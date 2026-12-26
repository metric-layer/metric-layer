// The map (contract Part 11, D15.1; board P11-Relationships): one box for each semantic
// model, with its key and the columns that link out, and an arrow from each of those columns
// to the key it points to.
//
// Where things sit is worked out here, from the models and links alone, so the same project
// always draws the same map:
//
//   columns   a model nothing links to is in the first column (the facts); a model is one
//             column right of the furthest model that links to it (the dimensions)
//   rows      the first column keeps the server's order, joined models first; every other
//             column is ordered by where its arrows come from, so few arrows cross
//   arrows    leave the box at the linking column's own line and arrive at the key's own
//             line. Every arrow to one key shares one upright between the columns, a trunk,
//             so a key ten tables point at is one line with ten branches and one label, not
//             ten lines side by side. The trunks of a gutter are put in the order that
//             crosses least.
//   far links a link that skips a column runs under the boxes; one that points back or at
//             its own table isn't drawn, and the page says how many (the Links list has all)
//
// The picked table's arrows are lit in the accent colour, on top of the others, which step
// back: the way to follow one table's links through a busy map.

import { el } from "../dom.js";
import { plural } from "../format.js";
import { TYPE_LABELS, kindChip, predictedTable } from "../models/list.js";
import { kindText, sameName } from "./words.js";

const EDGE = 16; // the canvas's padding
const TOP = 20;
const FIRST_WIDTH = 256; // the first column's boxes
const WIDTH = 232;
const GUTTER = 252; // between two columns: the trunks, then the arrows' labels
const GAP = 20; // between two boxes of a column
const PAD = 13; // a box's padding and border
const TITLE = 22;
const LINE = 20;
const CHANNELS = [24, 80]; // where a gutter's trunks sit, from its left edge
const STEP = 18; // between two trunks, when there is room
const LABEL_FROM = 92;
const RADIUS = 6;
const TRIED = 6; // up to this many trunks, every order is tried

// `head` is how many lines a box has above its columns' lines, its title among them: 2 with the
// table's name under the semantic model's, 1 where the table's name is the title.
const heightOf = (model, head) => PAD * 2 + TITLE + LINE * (head + Math.max(1, model.entities.length));
const lineY = (box, index, head) => box.y + PAD + TITLE + LINE * (head - 1) + LINE * index + LINE / 2;

// Every order of a short list.
function orders(list) {
  if (list.length <= 1) return [list];
  return list.flatMap((each, index) => orders([...list.slice(0, index), ...list.slice(index + 1)]).map((rest) => [each, ...rest]));
}

// layout(models, links) -> {width, height, boxes, arrows, undrawn}
//   boxes:  [{model, x, y, w, h}]
//   arrows: [{link, d, head: [x, y], label: {x, y, w}, first}]; `first` is the one arrow of
//           those sharing a trunk whose label is shown
export function layout(models, links, { head = 2 } = {}) {
  const boxHeight = (model) => heightOf(model, head);
  const entityY = (box, index) => lineY(box, index, head);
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
    const box = { model, x: columnX[k], y, w: k === 0 ? FIRST_WIDTH : WIDTH, h: boxHeight(model), column: k };
    boxes.set(model.name, box);
    return box;
  };
  const sourceY = (link) => {
    const box = boxes.get(link.from.model);
    const at = box.model.entities.findIndex((entity) => sameName(entity.column, link.from.column) && entity.name === link.entity);
    return entityY(box, Math.max(0, at));
  };
  // An arrow arrives at the line of the key it points to.
  const targetY = (link) => {
    const box = boxes.get(link.to.model);
    const { entities } = box.model;
    let at = entities.findIndex((entity) => entity.name === link.entity && sameName(entity.column, link.to.column));
    if (at < 0) at = entities.findIndex((entity) => entity.name === link.entity);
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
    const order = here.map((model) => ({ model, middle: middle(model), height: boxHeight(model) }))
      .sort((a, b) => a.middle - b.middle);
    // Each box sits level with the middle of where its arrows come from, as far as the boxes
    // above and below it leave room, and inside the height of the column before when they
    // all fit there: the arrows fan out, and none runs far.
    const tops = [];
    for (const each of order) {
      const top = Math.max(y, Math.round(each.middle - each.height / 2));
      tops.push(top);
      y = top + each.height + GAP;
    }
    const before = Math.max(0, ...[...boxes.values()].filter((box) => box.column === k - 1).map((box) => box.y + box.h));
    const used = order.reduce((sum, each) => sum + each.height + GAP, -GAP);
    if (TOP + used <= before) {
      let limit = before;
      for (let index = order.length - 1; index >= 0; index -= 1) {
        tops[index] = Math.min(tops[index], limit - order[index].height);
        limit = tops[index] - GAP;
      }
    }
    order.forEach((each, index) => place(each.model, k, tops[index]));
  }

  let bottom = Math.max(TOP, ...[...boxes.values()].map((box) => box.y + box.h));

  // Each gutter's uprights. The arrows to one key share one, a trunk; an arrow that skips a
  // column has two of its own, in the gutter it leaves by and in the one it arrives by, and
  // runs between them in a lane under the boxes.
  const gutters = Array.from({ length: count }, () => []);
  const far = drawn.filter((link) => level.get(link.to.model) - level.get(link.from.model) > 1);
  const lanes = new Map(far.map((link, index) => [link, bottom + 20 + index * 8]));
  if (far.length) bottom += 20 + far.length * 8;
  const trunkOf = new Map(); // a link -> its trunk
  for (const link of drawn) {
    const from = level.get(link.from.model);
    const to = level.get(link.to.model);
    const lane = lanes.get(link);
    if (lane === undefined) {
      const key = `${link.to.model} ${link.entity}`;
      let trunk = gutters[from].find((each) => each.key === key);
      if (!trunk) {
        trunk = { key, to: targetY(link), from: [], links: [] };
        gutters[from].push(trunk);
      }
      trunk.from.push(sourceY(link));
      trunk.links.push(link);
      trunkOf.set(link, trunk);
    } else {
      const out = { key: `out ${links.indexOf(link)}`, to: lane, from: [sourceY(link)], links: [link] };
      const back = { key: `in ${links.indexOf(link)}`, to: targetY(link), from: [], enters: lane, links: [link] };
      gutters[from].push(out);
      gutters[to - 1].push(back);
      trunkOf.set(link, [out, back]);
    }
  }
  // How many times the lines of a gutter cross, with its trunks in this order (left to right).
  // A branch crosses every trunk left of its own that passes its height; a trunk's last run
  // to the key crosses every trunk right of it that passes the key's height.
  const span = (trunk) => {
    const all = [...trunk.from, trunk.to, ...(trunk.enters === undefined ? [] : [trunk.enters])];
    return [Math.min(...all), Math.max(...all)];
  };
  const crossings = (order) => {
    let found = 0;
    order.forEach((trunk, at) => {
      order.forEach((other, where) => {
        if (other === trunk) return;
        const [low, high] = span(other);
        if (where < at) found += trunk.from.filter((y) => y > low && y < high).length;
        else if (trunk.to > low && trunk.to < high) found += 1;
      });
    });
    return found;
  };
  gutters.forEach((trunks, k) => {
    const start = columnX[k] + (k === 0 ? FIRST_WIDTH : WIDTH);
    let best = [...trunks].sort((a, b) => a.to - b.to);
    if (trunks.length > 1 && trunks.length <= TRIED) {
      let least = crossings(best);
      for (const order of orders(trunks)) {
        const found = crossings(order);
        if (found < least) {
          least = found;
          best = order;
        }
      }
    }
    const step = best.length > 1 ? Math.min(STEP, (CHANNELS[1] - CHANNELS[0]) / (best.length - 1)) : 0;
    best.forEach((trunk, index) => {
      trunk.x = Math.round(start + CHANNELS[0] + step * index);
    });
  });

  const corner = (x, fromY, toY) => {
    // A turn out of a horizontal line into a vertical one and back, rounded when there is room.
    const r = Math.min(RADIUS, Math.abs(toY - fromY) / 2);
    const way = toY > fromY ? 1 : -1;
    return r < 1 ? `H ${x} V ${toY}` : `H ${x - r} Q ${x} ${fromY} ${x} ${fromY + way * r} V ${toY - way * r} Q ${x} ${toY} ${x + r} ${toY}`;
  };
  const labelled = new Set();
  const arrows = drawn.map((link) => {
    const from = boxes.get(link.from.model);
    const to = boxes.get(link.to.model);
    const startY = sourceY(link);
    const endY = targetY(link);
    const lane = lanes.get(link);
    const trunk = trunkOf.get(link);
    let d = `M ${from.x + from.w} ${startY} `;
    if (lane === undefined) d += corner(trunk.x, startY, endY);
    else {
      const out = trunk[0].x;
      const back = trunk[1].x;
      d += `H ${out - RADIUS} Q ${out} ${startY} ${out} ${startY + RADIUS} V ${lane - RADIUS} Q ${out} ${lane} ${out + RADIUS} ${lane} `;
      d += `H ${back - RADIUS} Q ${back} ${lane} ${back} ${lane - RADIUS} V ${endY + RADIUS} Q ${back} ${endY} ${back + RADIUS} ${endY}`;
    }
    d += ` H ${to.x - 7}`;
    const gutter = to.x - GUTTER;
    // One label for the arrows that share a trunk: they say the same thing.
    const said = `${link.to.model} ${link.entity} ${link.kind}`;
    const first = !labelled.has(said);
    labelled.add(said);
    return { link, d, head: [to.x - 1, endY], label: { x: gutter + LABEL_FROM, y: endY - 21, w: GUTTER - LABEL_FROM - 12 }, first };
  });

  const last = columnX[count - 1] + (count === 1 ? FIRST_WIDTH : WIDTH);
  return { width: last + EDGE, height: bottom + TOP, boxes: [...boxes.values()], arrows, undrawn };
}

// A key names one row; a link is a column that points at another table's key.
const roleOf = (entity) => (entity.type === "foreign" ? "Link" : "Key");

// "10 metrics · 4 to group by": what a table holds, in the words of the other pages of Developers.
function holds(model) {
  const metrics = model.metrics.length;
  const columns = model.dimensions.length;
  if (!metrics) return columns ? `${plural(columns, "column")} to group by` : "Nothing to group by yet";
  return `${plural(metrics, "metric")}${columns ? ` · ${columns} to group by` : ""}`;
}

// drawMap({models, links}, {selected, onSelect}) -> {node, select(name)}
// `plain` (the page that edits links, in Developers): a box is titled with the table's name and wears its kind's chip.
export function drawMap(data, { selected = null, onSelect, plain = false }) {
  const plan = layout(data.models, data.links, { head: plain ? 1 : 2 });
  const labelOf = new Map(data.models.map((model) => [model.name, plain ? model.name : model.semanticModel || model.name]));
  const buttons = new Map();

  const boxes = plan.boxes.map((box) => {
    const { model } = box;
    const type = model.tableType in TYPE_LABELS ? model.tableType : "other";
    const button = el("button", {
      type: "button", class: `rel-box${predictedTable(model) ? " predicted" : ""}`, "aria-pressed": String(model.name === selected),
      style: `left: ${box.x}px; top: ${box.y}px; width: ${box.w}px; height: ${box.h}px`,
    },
    el("span", { class: "rel-box-title" }, el("b", {}, plain ? model.name : model.semanticModel || model.name),
      plain ? kindChip(type) : type === "other" ? null : el("span", { class: `rel-kind ${type}` }, TYPE_LABELS[type])),
    plain ? null : el("span", { class: "rel-box-line rel-box-table" }, model.name),
    model.entities.length
      ? model.entities.map((entity) => el("span", { class: `rel-box-line rel-box-entity ${entity.type === "foreign" ? "is-link" : "is-key"}`,
        title: entity.type === "foreign" ? `${entity.column} points to the key ${entity.name}` : `${entity.column} names one row (the key ${entity.name})` },
      el("span", { class: "rel-role" }, roleOf(entity)), " ", el("b", {}, entity.column)))
      : el("span", { class: "rel-box-line" }, "No key yet, so no links"),
    el("span", { class: "rel-box-line rel-box-counts" }, holds(model)));
    button.dataset.model = model.name;
    button.addEventListener("click", () => onSelect(model.name));
    buttons.set(model.name, button);
    return button;
  });

  // Every arrow's line and head, and its label: one label is shown for the arrows that share
  // a trunk, and the others are there for a screen reader, which hears each link.
  const drawn = plan.arrows.map((arrow) => {
    const { link } = arrow;
    const line = el("svg:path", { d: arrow.d, class: "rel-line" });
    const head = el("svg:path", { d: `M ${arrow.head[0]} ${arrow.head[1]} l -8 -4.5 v 9 z`, class: "rel-head" });
    const label = el("div", { class: `rel-arrow-label${arrow.first ? "" : " sr"}`, title: `${link.entity} · ${kindText(link.kind)}`,
      ...(arrow.first ? { style: `left: ${arrow.label.x}px; top: ${arrow.label.y}px; width: ${arrow.label.w}px` } : {}) },
    el("span", { class: "sr" }, `From ${labelOf.get(link.from.model)} to ${labelOf.get(link.to.model)}: `), `${link.entity} · ${kindText(link.kind)}`);
    label.dataset.from = `${link.from.model}.${link.from.column}`;
    return { link, line, head, label, said: `${link.to.model} ${link.entity} ${link.kind}` };
  });
  const lines = el("svg:svg", { class: "rel-lines", width: plan.width, height: plan.height, viewBox: `0 0 ${plan.width} ${plan.height}`, "aria-hidden": "true" },
    drawn.flatMap((each) => [each.line, each.head]));
  const labels = drawn.map((each) => each.label);
  // The picked table's arrows are lit and drawn last, so they lie on top where trunks are shared.
  const light = (name) => {
    const lit = new Set();
    for (const each of drawn) {
      const on = each.link.from.model === name || each.link.to.model === name;
      each.line.classList.toggle("on", on);
      each.head.classList.toggle("on", on);
      if (on) lit.add(each.said);
    }
    for (const each of drawn) each.label.classList.toggle("on", lit.has(each.said));
    lines.append(...drawn.filter((each) => each.line.classList.contains("on")).flatMap((each) => [each.line, each.head]));
  };

  const canvas = el("div", { class: "rel-canvas", style: `width: ${plan.width}px; height: ${plan.height}px` }, lines, boxes, labels);
  const scroller = el("div", { class: "rel-map", role: "group", "aria-label": plain ? "Map of tables and their links" : "Map of semantic models and their links", tabindex: "0" }, canvas);
  const swipe = el("p", { class: "rel-swipe", hidden: "" }, "Swipe sideways to see the rest of the map.");
  const node = el("div", { class: "rel-map-wrap" }, scroller, swipe,
    plan.undrawn.length
      ? el("p", { class: "rel-swipe" }, `${plural(plan.undrawn.length, "link")} ${plan.undrawn.length === 1 ? "points" : "point"} back at an earlier table, so ${plan.undrawn.length === 1 ? "it isn't" : "they aren't"} drawn here. The Links list has ${plan.undrawn.length === 1 ? "it" : "them"}.`)
      : null,
    el("p", { class: "rel-legend" },
      el("b", {}, "Key"), ": the column that names one row. ", el("b", {}, "Link"), ": a column that points to another table's key. An arrow runs from each link to its key; the picked table's arrows are lit."));
  light(selected);

  return {
    node,
    // Says whether the map is wider than its card, once it is on the page.
    measure() {
      swipe.hidden = scroller.scrollWidth <= scroller.clientWidth + 1;
    },
    width: plan.width,
    select(name) {
      for (const [model, button] of buttons) button.setAttribute("aria-pressed", String(model === name));
      light(name);
    },
  };
}
