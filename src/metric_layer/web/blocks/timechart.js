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
// - Whole periods, plus the one we are in so far: one rule for every metric and every kind of chart.
//   The one we are in has an open marker (a lighter column), joined by a lighter line, and
//   the axis says it in words: "Dec so far". Today itself is one when its metric is stored
//   by the hour (`now`). A period the dates cut short (the last 5 days of September) isn't
//   drawn: beside whole ones its total reads as a fall. The footer says it was left out, the
//   download still has it, and it is drawn after all when there is nothing else to draw.
// - A predicted series is dashed orange (forecast_style: area adds a faint fill). It is
//   there only when the page's dates look ahead. By day its held-out days overlap the
//   actuals, so you can see how it tracks them. By a longer grain (`forecast.whole`) every
//   point is a whole period, and the first is the one we are in: what came in so far plus
//   the days left, joined to the last whole actual period, so the line shows where it is
//   heading. The Today marker and the tinted days ahead show where the actuals stop.

import { el } from "../dom.js";
import { mountChart } from "../charts.js";
import { base, categoryAxis, columnSeries, display, lighter, lineSeries, openMarker, todayMarker, valueAxis } from "../chartopts.js";
import { inkOn, mix, resolve, seriesColors, valueColors } from "../colors.js";
import { BLANK, dayLabel, diffDays, fmt, partialText, periodLabel, periodName, periodTitle, share } from "../format.js";
import { legend, picked, pickedOf } from "../legend.js";
import { overlays } from "../registry.js";
import { tipNode } from "../tooltip.js";
import { chip, emptyState, testedText } from "./frame.js";

const MARKERS_UP_TO = 40; // more points than this and only partial periods get a marker
const GHOST = "\u0000partial";

// The rows a chart draws, and the periods it leaves out because the dates cut them short. The
// period that holds today isn't one of those: it is cut by the calendar, not by the dates.
function wholePeriods(data) {
  const partial = (!data.x && data.partial) || {};
  const short = (row) => {
    const p = partial[row.period];
    return Boolean(p) && p.days < p.of && !p.toDate;
  };
  const all = data.rows || [];
  const rows = all.filter((row) => !short(row));
  return rows.length ? { rows, left: all.filter(short).map((row) => row.period) } : { rows: all, left: [] };
}

export function timeChart(card, block, answer, page, slots) {
  const { rows, left } = wholePeriods(answer);
  const data = { ...answer, rows }; // what the overlays read too
  const series = data.series || [];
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
  const whole = Boolean(!byDimension && data.forecast && data.forecast.whole);
  const heldOutFirst = !byDimension && data.forecast && !whole ? data.forecast.heldOutFirst || null : null;
  const startsInside = (period, s) => Boolean(s.predicted && heldOutFirst && grain !== "day" && period < heldOutFirst);
  const isPartial = (period, s) => {
    if (whole && s.predicted) return false;
    const p = partial[period];
    return startsInside(period, s) || (Boolean(p) && (p.days < p.of || (p.toDate && (grain !== "day" || Boolean(p.now)) && !s.predicted)));
  };
  // The last whole actual period before a forecast by whole periods: where its line starts.
  // It is only drawn from; the tooltip and the CSV read the rows, which don't have it.
  const joinAt = (s) => {
    if (!whole || !s.predicted || s.type === "column" || s.stack) return null;
    const at = rows.findIndex((row) => row[s.key] != null) - 1;
    const actual = series.find((each) => !each.predicted && each.metric === infoOf(s).predicts && (each.value ?? null) === (s.value ?? null));
    return at >= 0 && actual && rows[at][actual.key] != null && !isPartial(categories[at], actual) ? { at, value: rows[at][actual.key] } : null;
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
  // The period we are in, when something actual is drawn for it: the axis says "so far".
  const current = byDimension || ["hour", "minute", "second"].includes(grain) ? -1
    : rows.findIndex((row) => (partial[row.period] || {}).toDate && series.some((s) => !s.predicted && !s.compare && row[s.key] != null && isPartial(row.period, s)));
  const labelFor = (period) => {
    if (byDimension) return period;
    const name = periodLabel(period, grain, { labels: data.labels, today });
    return current >= 0 && period === categories[current] ? `${name} so far` : name;
  };

  // ---- what the tooltip says for one period or value ----
  // It lists the series the legend shows (`shown`: their keys, or null for all of them).
  function tooltip(index, colors, shown = null) {
    const row = rows[index];
    if (!row) return null;
    const on = (s) => shown === null || shown.has(s.key);
    const period = categories[index];
    const p = partial[period];
    const groups = sides.map((side) => {
      const list = onSide(side).filter((s) => row[s.key] != null && on(s));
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
    const coming = whole && data.forecast.heading === period ? series.filter((s) => on(s) && s.predicted && !s.stack && row[s.key] != null && (data.forecast.soFar || {})[s.key] != null) : [];
    if (coming.length === 1) {
      const [s] = coming, sofar = data.forecast.soFar[s.key];
      notes.push(`Predicted: ${text(sofar, s)} so far, ${text(row[s.key] - sofar, s)} still to come.`);
    } else if (coming.length) notes.push("Predicted adds the days left to what came in so far.");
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
    option.xAxis.push(categoryAxis(t, d, { categories, label: labelFor, band, width, named: Math.max(0, current) }));
    for (const side of sides.length ? sides : ["left"]) {
      const first = onSide(side)[0];
      option.yAxis.push(valueAxis(t, d, {
        side,
        info: first ? infoOf(first) : null,
        zero: block.yZero !== false,
        percent: percentSide(side),
        only: sides.length === 1,
        values: rows.flatMap((row) => onSide(side).map((s) => row[s.key])),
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
      const join = joinAt(s);
      option.series.push({ ...lineSeries(t, d, spec), id: s.key,
        data: values.map((value, i) => (join && join.at === i ? { value: join.value, symbol: "none", label: { show: false } } : cut[i] ? null : value)) });
      if (ghost) {
        const pale = mix(color, t.card, 0.55);
        option.series.push({
          ...lineSeries(t, d, { ...spec, color: pale, stack: stack ? `${stack}${GHOST}` : null, area: area == null ? null : s.predicted ? area : area * 0.45, symbols: false, quiet: true }),
          id: `${s.key}${GHOST}`,
          data: values.map((value, i) => {
            if (value == null) return null;
            if (cut[i]) return { value, ...openMarker(t, color) };
            return cut[i - 1] || cut[i + 1] ? { value, symbol: "none" } : null;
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
        if (at < (band ? categories.length - 0.5 : categories.length - 1)) { // else we are in the last period: no days ahead to set apart
          const marker = todayMarker(t, { at, count: categories.length, band });
          option.grid.top = Math.max(option.grid.top, 26);
          option.xAxis.push(marker.axis);
          option.series.push(marker.series);
        }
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
      tooltip: (index, shown) => tooltip(index, { t, of: colorOf }, shown),
    };
  }

  // ---- the card: chips, legend, region labels, the chart ----
  const forecast = data.forecast;
  if (forecast && typeof forecast.heldOutError === "number") slots.chips.append(chip(testedText(forecast.heldOutError), forecast.methodNote || null));

  let handle = null;
  const memory = slots.picked || picked();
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
    const node = legend(groups, () => handle, memory);
    slots.onDispose(node.dispose);
    card.append(node);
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
  handle = mountChart(host, build, { pointer: band ? "shadow" : "line", renderer: print ? "svg" : "canvas", still: print,
    shown: groups.length ? pickedOf(memory, series.map((s) => s.key)) : null });
  slots.onDispose(() => handle.dispose());
  slots.chart?.(handle, groups);

  // What the lighter marks mean, and what was left out, in the footer.
  const said = [];
  const cutPeriods = categories.filter((period) => partial[period] && series.some((s) => isPartial(period, s)));
  if (cutPeriods.length) {
    const mark = band && series.every((s) => s.type === "column") ? "Lighter column" : "Open marker";
    if (cutPeriods.length === 1) {
      const p = partial[cutPeriods[0]];
      const days = p.days < p.of ? ` (${p.days} of ${p.of} days)` : "";
      said.push(`${mark}: ${periodName(cutPeriods[0], grain, today, data.labels)}${p.toDate ? " so far" : ""}${days}`);
    } else {
      said.push(`${mark}s: partial ${grain}s`);
    }
  }
  if (left.length) {
    const short = left.map((period) => `${periodName(period, grain, today, data.labels)} (only ${partial[period].days} of ${partial[period].of} days)`).join(" and ");
    said.push(`${short.charAt(0).toUpperCase()}${short.slice(1)} left out`);
  }
  if (said.length) slots.aside(said.join(" \u00b7 "));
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
