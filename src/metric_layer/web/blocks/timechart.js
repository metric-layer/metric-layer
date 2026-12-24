// Lines, areas and columns (contracts.md 2.4.5 and Part 12, 12.2.2): one renderer
// for the three, because a block can mix them (columns on the left axis, a line on
// the right) and they share everything else: series split by a dimension, stacks
// and 100% stacks, a second axis, a dimension instead of time on the horizontal
// axis, partial periods, predictions, the tooltip and the legend.
//
// The payload (2.5.4) has `series` ({key, metric, label, value?, predicted, axis,
// type, stack}) and `rows` ({period | x, <key>: number | null}). Periods are
// category labels, never parsed as dates by the chart (2.4.7).
//
// How things are drawn:
// - A partial period (a week the range cuts short, the period that holds today)
//   gets an open marker. When the metric adds up (revenue, orders) no line runs to it,
//   since a total of three days next to whole weeks reads as a fall; a rate's, an
//   average's or a prediction's is joined by a lighter line. The tooltip says how many days it covers.
//   Today itself is one when its metric is stored by the hour (`now`).
// - A predicted series is dashed orange (forecast_style: area adds a faint fill).
//   Its held-out days overlap the actuals, so you can see how it tracks them; the
//   Today marker and the tinted days ahead show where the actuals stop.

import { el } from "../dom.js";
import { mountChart } from "../charts.js";
import { base, categoryAxis, columnSeries, display, lighter, lineSeries, openMarker, todayMarker, valueAxis } from "../chartopts.js";
import { inkOn, mix, resolve, seriesColors, valueColors } from "../colors.js";
import { BLANK, dayLabel, diffDays, fmt, partialText, periodLabel, periodName, periodTitle, share } from "../format.js";
import { legend } from "../legend.js";
import { overlays } from "../registry.js";
import { tipNode } from "../tooltip.js";
import { chip, emptyState, testedText } from "./frame.js";

const MARKERS_UP_TO = 40; // more points than this and only partial periods get a marker
const GHOST = "\u0000partial";

export function timeChart(card, block, data, page, slots) {
  const series = data.series || [];
  const rows = data.rows || [];
  const byDimension = Boolean(data.x);
  const grain = data.grain || "day";
  const today = data.today || page.info.today;
  if (!rows.length || !series.some((s) => rows.some((r) => r[s.key] != null))) {
    card.append(emptyState());
    return;
  }

  const d = display(block.chart);
  const metrics = page.info.metrics || {};
  const infoOf = (s) => metrics[s.metric] || { format: "count" };
  const categories = rows.map((r) => (byDimension ? (r.x == null || r.x === "" ? BLANK : String(r.x)) : r.period));
  const each = d.colors === "each" && byDimension && series.length === 1;
  const overrides = [d.colors, page.info.colors].filter((m) => m && typeof m === "object");
  // A comparison (D12.1) takes no colour of its own: its metric's, lighter (as overlays/compare.js draws it).
  const tokens = seriesColors(series.filter((s) => !s.compare), overrides);
  for (const s of series) if (s.compare && tokens.has(s.of)) tokens.set(s.key, tokens.get(s.of));
  const shade = (t, s) => (s.compare ? mix(resolve(t, tokens.get(s.key)) || t.accent, t.card, 0.4) : resolve(t, tokens.get(s.key)));
  const eachTokens = each ? valueColors(categories, [page.info.colors]) : null;
  const sides = ["left", "right"].filter((side) => series.some((s) => (s.axis || "left") === side));
  const onSide = (side) => series.filter((s) => (s.axis || "left") === side);
  const band = series.some((s) => s.type === "column");
  const partial = byDimension ? {} : data.partial || {};
  // The first held-out day, when it falls inside a period: that period holds only
  // part of the prediction (a week grain's first predicted week).
  const heldOutFirst = !byDimension && data.forecast ? data.forecast.heldOutFirst || null : null;
  const startsInside = (period, s) => Boolean(s.predicted && heldOutFirst && grain !== "day" && period < heldOutFirst);
  const isPartial = (period, s) => {
    const p = partial[period];
    return startsInside(period, s) || (Boolean(p) && (p.days < p.of || (p.toDate && (grain !== "day" || Boolean(p.now)) && !s.predicted)));
  };
  const percentSide = (side) => onSide(side).some((s) => s.stack === "percent");
  // A value as the chart plots it: a share of its row in a 100% stack.
  const total = (row, side) => onSide(side).reduce((sum, s) => sum + (Number(row[s.key]) || 0), 0);
  const plotted = (row, s) => {
    const value = row[s.key];
    if (value == null) return null;
    if (s.stack !== "percent") return value;
    const whole = total(row, s.axis || "left");
    return whole ? (100 * value) / whole : null;
  };
  const text = (value, s, compact = false) => fmt(value, infoOf(s), { decimals: d.decimals(s.axis || "left"), compact });
  const labelFor = (period) => (byDimension ? period : periodLabel(period, grain, { labels: data.labels, today }));

  // ---- what the tooltip says for one period or value ----
  function tooltip(index, colors) {
    const row = rows[index];
    if (!row) return null;
    const period = categories[index];
    const p = partial[period];
    const groups = sides.map((side) => {
      const list = onSide(side).filter((s) => row[s.key] != null);
      if (list.some((s) => s.value != null)) list.sort((a, b) => row[b.key] - row[a.key]);
      return {
        label: sides.length > 1 ? axisLabel(side) : null,
        rows: list.map((s) => ({
          color: each ? resolve(colors.t, eachTokens.get(period)) : colors.of(s),
          shape: shapeOf(s),
          name: s.label,
          value: s.stack === "percent" ? share(row[s.key] / (total(row, side) || NaN)) : text(row[s.key], s),
          extra: s.stack === "percent" ? text(row[s.key], s) : null,
        })),
      };
    }).filter((group) => group.rows.length);
    const notes = [];
    if (p && p.days < p.of) notes.push(partialText(period, grain, p, data.range, today, data.labels));
    else if (p && p.now && series.some((s) => !s.predicted && row[s.key] != null)) notes.push(`Actuals to ${p.now}.`);
    else if (p && p.toDate && grain !== "day" && series.some((s) => !s.predicted && row[s.key] != null)) notes.push(`Actuals to ${dayLabel(today, today)}.`);
    if (series.some((s) => row[s.key] != null && startsInside(period, s))) notes.push(`Predicted from ${dayLabel(heldOutFirst, today)}.`);
    for (const overlay of overlays()) {  // what overlays add (D12.1: a comparison's values and change)
      if (typeof overlay.apply.tooltipNotes === "function") notes.push(...(overlay.apply.tooltipNotes(data, index, page) || []));
    }
    return tipNode({
      title: byDimension ? period : periodTitle(period, grain, { labels: data.labels, today }),
      chip: p && p.toDate ? "to date" : p && p.days < p.of ? "partial" : null,
      groups,
      notes,
    });
  }

  const shapeOf = (s) => (s.predicted || s.compare ? "dash" : s.type === "line" ? "line" : "square");
  const axisName = (side) => {
    const names = [...new Set(onSide(side).map((s) => s.metric))];
    return names.length === 1 ? (metrics[names[0]] || {}).label || names[0] : null;
  };
  const axisLabel = (side) => {
    const name = axisName(side);
    const word = side === "left" ? "Left" : "Right";
    return name ? `${word} · ${name}` : word;
  };

  // ---- the chart, for the theme the page is in ----
  function build(t, width) {
    const colorOf = (s) => shade(t, s);
    const option = base(t, { top: d.labels ? 24 : 12 });
    option.xAxis.push(categoryAxis(t, d, { categories, label: labelFor, band, width }));
    for (const side of sides.length ? sides : ["left"]) {
      const first = onSide(side)[0];
      option.yAxis.push(valueAxis(t, d, {
        side,
        info: first ? infoOf(first) : null,
        zero: block.yZero !== false,
        percent: percentSide(side),
        only: sides.length === 1,
      }));
    }
    if (sides.length === 1 && sides[0] === "right") option.yAxis.unshift(valueAxis(t, d, { side: "left" }));
    if (option.yAxis.length > 1) option.yAxis[1].alignTicks = true;

    const markers = rows.length <= MARKERS_UP_TO;
    for (const s of series) {
      const side = s.axis || "left";
      const color = colorOf(s);
      const stack = s.stack ? side : null;
      const values = rows.map((row) => plotted(row, s));
      const labelText = (item) => {
        const row = rows[item.dataIndex];
        const value = row ? row[s.key] : null;
        if (value == null) return "";
        if (s.stack === "percent" || d.labels === "percent") return share(value / (total(row, side) || NaN), 0);
        return text(value, s, "axis");
      };
      if (s.type === "column") {
        option.series.push({
          ...columnSeries(t, d, { name: s.key, color, axis: side, stack, opacity: d.opacity(side, 1), format: labelText }),
          id: s.key,
          data: values.map((value, i) => {
            const fill = each ? resolve(t, eachTokens.get(categories[i])) : color;
            if (value == null) return null;
            if (isPartial(categories[i], s)) {
              const pale = lighter(t, fill);
              return { value, itemStyle: { color: pale }, ...(stack && d.labels ? { label: { color: inkOn(pale) } } : {}) };
            }
            return each ? { value, itemStyle: { color: fill } } : value;
          }),
        });
        continue;
      }
      // A line or an area. Partial periods go to a second series of open markers with
      // the same name, so the legend treats the two as one.
      const cut = values.map((value, i) => value != null && isPartial(categories[i], s));
      const ghost = cut.some(Boolean);
      const area = s.type === "area" ? d.opacity(side, stack ? 0.85 : 0.25)
        : s.predicted && block.forecastStyle === "area" ? 0.14 : null;
      const spec = {
        name: s.key, color, axis: side, stack, dashed: s.predicted, area,
        width: s.type === "area" && stack ? 1 : 2, symbols: markers && !(s.type === "area" && stack), format: labelText,
        z: s.type === "area" ? 1 : 3,
      };
      option.series.push({ ...lineSeries(t, d, spec), id: s.key, data: values.map((value, i) => (cut[i] ? null : value)) });
      if (ghost) {
        const pale = mix(color, t.card, 0.55);
        const joined = s.predicted || !infoOf(s).adds;
        option.series.push({
          ...lineSeries(t, d, { ...spec, color: pale, stack: stack ? `${stack}${GHOST}` : null, area: area == null ? null : s.predicted ? area : area * 0.45, symbols: false, quiet: true }),
          id: `${s.key}${GHOST}`,
          data: values.map((value, i) => {
            if (value == null) return null;
            if (cut[i]) return { value, ...openMarker(t, color) };
            return joined && (cut[i - 1] || cut[i + 1]) ? { value, symbol: "none" } : null;
          }),
        });
      }
    }

    // Where today is, when the chart has a prediction: the actuals stop there.
    const predicted = !byDimension && series.some((s) => s.predicted);
    if (predicted && today) {
      let index = -1;
      categories.forEach((period, i) => {
        if (period <= today) index = i;
      });
      if (index >= 0 && today <= (data.range.queryEnd || data.range.end || today)) {
        const next = categories[index + 1];
        const span = grain === "day" ? 1 : next ? diffDays(categories[index], next) : (partial[categories[index]] || {}).of || 7;
        const at = index + (grain === "day" ? 0 : Math.min(1, diffDays(categories[index], today) / span));
        const marker = todayMarker(t, { at, count: categories.length, band });
        option.grid.top = Math.max(option.grid.top, 26);
        option.xAxis.push(marker.axis);
        option.series.push(marker.series);
      }
    }
    // What other modules add (a comparison line, a band, a target), in the order they registered.
    for (const overlay of overlays()) {
      try {
        overlay.apply(option, data, { block, page, theme: t, width, categories, series, panel: slots.panel ?? null });
      } catch (error) {
        console.error(error); // one overlay failing leaves the chart as it was
      }
    }
    return {
      option,
      names: series.map((s) => s.key),
      tooltip: (index) => tooltip(index, { t, of: colorOf }),
    };
  }

  // ---- the card: chips, legend, region labels, the chart ----
  const forecast = data.forecast;
  if (forecast && typeof forecast.heldOutError === "number") slots.chips.append(chip(testedText(forecast.heldOutError), forecast.methodNote || null));

  let handle = null;
  const t = slots.theme();
  let groups = [];
  if (d.legend && !each && (series.length > 1 || series[0].predicted)) {
    groups = sides.map((side) => {
      const split = onSide(side).some((s) => s.value != null);
      const alone = sides.length > 1 && !split;
      return {
        side,
        label: sides.length > 1 && split ? axisLabel(side) : null,
        items: onSide(side).map((s) => ({
          name: s.key,
          label: alone ? `${s.label}, ${side} axis` : s.label,
          color: shade(t, s),
          shape: shapeOf(s),
        })),
      };
    });
    card.append(legend(groups, () => handle));
  }
  if (forecast && forecast.last && !byDimension) {
    card.append(el("div", { class: "regions", "aria-hidden": "true" },
      el("span", {}, "Actual"), el("span", {}, `Predicted to ${dayLabel(forecast.last, today)}`)));
  }
  // The chart's accessible name is the server's sentence about the block (Part 12, 12.2.10).
  const host = el("div", { class: "chart", role: "img", "aria-label": data.summary || block.summary || "Chart" });
  card.append(host);
  // In print mode (a report's picture or PDF) charts are SVG: sharp at any size.
  const print = Boolean(host.closest(".ml[data-print]"));
  handle = mountChart(host, build, { pointer: band ? "shadow" : "line", renderer: print ? "svg" : "canvas", still: print });
  slots.onDispose(() => handle.dispose());
  slots.chart?.(handle, groups);

  // What the lighter marks mean, in the footer.
  const cutPeriods = categories.filter((period) => partial[period] && series.some((s) => isPartial(period, s)));
  if (cutPeriods.length) {
    const mark = band && series.every((s) => s.type === "column") ? "Lighter column" : "Open marker";
    if (cutPeriods.length === 1) {
      const p = partial[cutPeriods[0]];
      const days = p.days < p.of ? ` (${p.days} of ${p.of} days)` : "";
      slots.aside(`${mark}: ${periodName(cutPeriods[0], grain, today, data.labels)}${p.toDate ? ", to date" : ""}${days}`);
    } else {
      slots.aside(`${mark}s: partial ${grain}s`);
    }
  }
}

// Download CSV. Over time: Period (and Partial, like "4 of 7 days"), then one column per
// series ("Gross adds · Aurora"); a predicted series ends "(predicted)". With a dimension
// on the horizontal axis: its label, then the series.
export function timeChartRows(block, data, page) {
  const series = data.series || [];
  const rows = data.rows || [];
  const byDimension = Boolean(data.x);
  const partial = byDimension ? {} : data.partial || {};
  const cut = (period) => {
    const p = partial[period];
    return p && typeof p.days === "number" && typeof p.of === "number" && p.days < p.of ? `${p.days} of ${p.of} days` : null;
  };
  const anyCut = rows.some((row) => cut(row.period));
  const name = (s) => {
    if (s.compare) return s.label; // "Gross adds · previous 10 weeks" (D12.1)
    const metric = page.metricLabel(s.metric);
    const several = series.filter((each) => each.metric === s.metric).length > 1;
    const text = s.value != null || (several && s.label && s.label !== metric) ? `${metric} \u00b7 ${s.label}` : metric;
    return s.predicted ? `${text} (predicted)` : text;
  };
  const headers = [byDimension ? (data.x && data.x.label) || "Value" : "Period", ...(anyCut ? ["Partial"] : []), ...series.map(name)];
  return {
    headers,
    rows: rows.map((row) => [byDimension ? row.x ?? null : row.period, ...(anyCut ? [cut(row.period)] : []), ...series.map((s) => row[s.key] ?? null)]),
  };
}
