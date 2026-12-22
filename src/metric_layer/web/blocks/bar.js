// One metric split by one dimension, as horizontal bars in the order the server
// sends (the file's sort and limit): the label, an optional second value under
// it ("Social · 3 channels"), the number, and a bar. Hovering a bar shows its
// values in a tooltip. When the block's `by` is one of the page's filters,
// clicking a row sets that filter to the row's value (contracts.md 2.4.4).

import { el } from "../dom.js";
import { display } from "../chartopts.js";
import { resolve, theme as themeOf, valueColors } from "../colors.js";
import { clip, fillBar } from "../export/png.js";
import { BLANK, fmt, share } from "../format.js";
import { attachTip, tipNode } from "../tooltip.js";
import { emptyState } from "./frame.js";

// What the block's drawing and its picture share: each row's name and colour.
function parts(block, data, page, t) {
  const metric = block.metrics[0];
  const info = page.info.metrics[metric] || { label: metric, format: "count" };
  const by = data.by || block.by;
  const rows = data.rows || [];
  const d = display(block.chart);
  const name = (row) => (row[by] == null || row[by] === "" ? BLANK : String(row[by]));
  const largest = Math.max(...rows.map((r) => Math.abs(Number(r[metric]) || 0)), 0) || 1;
  // colors: each gives every bar its value's colour; a mapping colours the values
  // (or the metric) it names; otherwise bars are the accent.
  const maps = [d.colors, page.info.colors].filter((m) => m && typeof m === "object");
  const each = d.colors === "each" ? valueColors(rows.map(name), [page.info.colors]) : null;
  const colorOf = (row) => {
    if (each) return resolve(t, each.get(name(row)));
    for (const map of maps) {
      for (const key of [`${metric}|${name(row)}`, name(row), metric]) {
        if (Object.prototype.hasOwnProperty.call(map, key)) return resolve(t, map[key]);
      }
    }
    return t.accent;
  };
  return { metric, info, by, rows, d, name, largest, colorOf };
}

export function bar(card, block, data, page, slots) {
  const t = slots.theme();
  const { metric, info, by, rows, d, name, largest, colorOf } = parts(block, data, page, t);
  if (!rows.length) {
    card.append(emptyState());
    return;
  }
  const decimals = d.decimals("left");
  const sum = rows.reduce((total, r) => total + (Number(r[metric]) || 0), 0);

  const pick = slots.filterBy ? slots.filterBy(by) : null;
  const list = el("div", { class: `bars${d.axes.y ? "" : " no-axis"}`, role: "list" });
  for (const row of rows) {
    const value = row[metric];
    const color = colorOf(row);
    const fill = el("div", { class: `bar-fill${Number(value) < 0 ? " negative" : ""}` });
    fill.style.width = `${(100 * Math.abs(Number(value) || 0)) / largest}%`;
    fill.style.setProperty("--key", color);
    const sub = row.sublabel && row.sublabel.text ? el("span", { class: "bar-sub" }, ` · ${row.sublabel.text}`) : null;
    const percent = d.labels === "percent" && sum ? ` · ${share((Number(value) || 0) / sum)}` : "";
    const item = el("div", { class: "bar-row", role: "listitem" },
      el("div", { class: "bar-head" },
        el("span", { class: "bar-label" }, pick
          ? el("button", { type: "button", class: "pick-button", "aria-label": `${name(row)}: filter the page to it`, "aria-pressed": String(pick.picked(row[by])) }, name(row))
          : name(row), sub),
        el("span", { class: "bar-value" }, fmt(value, info, { decimals }), percent)),
      el("div", { class: "bar-track" }, value == null ? null : fill));
    item.dataset.value = name(row);
    if (pick) {
      item.classList.add("clickable");
      if (pick.picked(row[by])) item.classList.add("picked");
      item.addEventListener("click", () => pick.set(row[by]));
    }
    const hide = attachTip(item, () => tipNode({
      title: name(row),
      groups: [{ rows: [
        { color, name: info.label, value: fmt(value, info, { decimals }) },
        ...(row.sublabel && row.sublabel.value != null
          ? [{ name: page.metricLabel(row.sublabel.metric), value: fmt(row.sublabel.value, page.info.metrics[row.sublabel.metric] || "count") }] : []),
      ] }],
    }));
    slots.onDispose(hide);
    list.append(item);
  }
  card.append(list);
}

// Download CSV: the `by` label, the metric, and the sublabel's metric when the block has one.
export function barRows(block, data, page) {
  const metric = block.metrics[0];
  const by = data.by || block.by;
  const rows = data.rows || [];
  const sub = rows.find((row) => row.sublabel && row.sublabel.metric);
  const headers = [[].concat(block.byLabel || by)[0], page.metricLabel(metric)];
  if (sub) headers.push(page.metricLabel(sub.sublabel.metric));
  return { headers, rows: rows.map((row) => [row[by] ?? null, row[metric] ?? null, ...(sub ? [row.sublabel ? row.sublabel.value ?? null : null] : [])]) };
}

// Download PNG: the page draws bars itself, so their picture is drawn the same way on a canvas.
export function barImage(card, block, data, page) {
  const t = themeOf(card);
  const { metric, info, rows, d, name, largest, colorOf } = parts(block, data, page, t);
  const width = Math.max(320, Math.round(card.querySelector(".bars")?.clientWidth || 560));
  const step = 44;
  return {
    width, height: rows.length * step, legend: [],
    draw(ctx, x, y) {
      rows.forEach((row, index) => {
        const top = y + index * step;
        const sub = row.sublabel && row.sublabel.text ? ` · ${row.sublabel.text}` : "";
        ctx.textBaseline = "alphabetic";
        ctx.textAlign = "left";
        ctx.font = `500 13px ${t.font}`;
        ctx.fillStyle = t.ink;
        ctx.fillText(clip(ctx, name(row) + sub, width - 110), x, top + 16);
        ctx.font = `600 13px ${t.font}`;
        ctx.textAlign = "right";
        ctx.fillText(fmt(row[metric], info, { decimals: d.decimals("left") }), x + width, top + 16);
        ctx.textAlign = "left";
        ctx.fillStyle = t.hair;
        fillBar(ctx, x, top + 24, width, 8);
        if (row[metric] != null) {
          ctx.fillStyle = colorOf(row);
          fillBar(ctx, x, top + 24, Math.max(2, (width * Math.abs(Number(row[metric]) || 0)) / largest), 8);
        }
      });
    },
  };
}
