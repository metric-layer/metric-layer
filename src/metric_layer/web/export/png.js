// Download PNG (contract Part 12, 12.2.9): the chart with its title, the summary
// sentence, its legend and a footer, at twice the screen's resolution, on the
// theme's card colour. Everything is drawn as canvas text, never as HTML.
//
// The chart library's own picture (pixel ratio 2) is decoded with an Image
// element and drawn on a canvas; the file is saved with canvas.toBlob and an
// <a download> on a blob: URL. The page never fetches a data: URL (the cloud's
// connect-src 'self' would block it; img-src already allows the decode).
//
// A block type says how its picture is made with registerBlock's
// exportImage(card, block, data, page) -> painter (or a promise of one):
//   {width, height, draw(ctx, x, y), legend: [{label, color, shape}]}
// in CSS pixels; draw paints the block's body at x, y.

import { theme as themeOf } from "../colors.js";
import { saveBlob } from "./csv.js";

const SCALE = 2;
const MAX_SIDE = 8000;
const PAD = 24;

function decode(url) {
  return new Promise((done, failed) => {
    const image = new Image();
    image.onload = () => done(image);
    image.onerror = () => failed(new Error("The chart's picture couldn't be read."));
    image.src = url;
  });
}

// A line, area or column chart: the chart library's picture of it.
export async function chartImage(card) {
  const made = card.chartParts;
  if (!made || !made.handle) throw new Error("This block has no chart to save.");
  const chart = made.handle.chart;
  const shown = made.handle.shown();
  const t = themeOf(card);
  const image = await decode(chart.getDataURL({ type: "png", pixelRatio: SCALE, backgroundColor: t.card }));
  const width = chart.getWidth();
  const height = chart.getHeight();
  return {
    width, height,
    // Only what the picture shows: the legend's own picks.
    legend: (made.legend || []).flatMap((group) => group.items.filter((item) => !shown || shown.has(item.name)).map((item) => ({ label: group.label ? `${item.label} (${group.label})` : item.label, color: item.color, shape: item.shape }))),
    draw: (ctx, x, y) => ctx.drawImage(image, x, y, width, height),
  };
}

// A filled, rounded bar.
export function fillBar(ctx, x, y, width, height, radius = 4) {
  ctx.beginPath();
  if (ctx.roundRect) ctx.roundRect(x, y, width, height, radius);
  else ctx.rect(x, y, width, height);
  ctx.fill();
}

// Text cut with an ellipsis to fit `width`.
export function clip(ctx, text, width) {
  if (ctx.measureText(text).width <= width) return text;
  let cut = text;
  while (cut.length > 1 && ctx.measureText(`${cut}…`).width > width) cut = cut.slice(0, -1);
  return `${cut}…`;
}

// Words broken into lines no wider than `width`.
function wrap(ctx, text, width) {
  const lines = [];
  let line = "";
  for (const word of String(text).split(/\s+/).filter(Boolean)) {
    const next = line ? `${line} ${word}` : word;
    if (line && ctx.measureText(next).width > width) {
      lines.push(line);
      line = word;
    } else {
      line = next;
    }
  }
  if (line) lines.push(line);
  return lines.slice(0, 6);
}

// The legend's items in rows: [[{item, x, width}]].
function legendRows(ctx, items, width) {
  const rows = [[]];
  let x = 0;
  for (const item of items) {
    const size = (item.shape === "square" || !item.shape ? 10 : 18) + 7 + ctx.measureText(item.label).width;
    if (x > 0 && x + size > width) {
      rows.push([]);
      x = 0;
    }
    rows[rows.length - 1].push({ item, x, size });
    x += size + 16;
  }
  return items.length ? rows : [];
}

// renderPng({painter, title, summary, footer, theme}) -> a canvas with the whole picture.
export function renderPng({ painter, title, summary, footer, theme: t }) {
  const width = painter.width + PAD * 2;
  const measure = document.createElement("canvas").getContext("2d");
  measure.font = `400 12px ${t.font}`;
  const sentence = summary ? wrap(measure, summary, painter.width) : [];
  measure.font = `400 13px ${t.font}`;
  const legend = legendRows(measure, painter.legend || [], painter.width);
  const height = PAD + 22 + (sentence.length ? 6 + sentence.length * 17 : 0) + (legend.length ? 10 + legend.length * 22 : 0)
    + 14 + painter.height + 14 + 16 + PAD - 6;
  const scale = Math.min(SCALE, MAX_SIDE / width, MAX_SIDE / height);
  const canvas = document.createElement("canvas");
  canvas.width = Math.round(width * scale);
  canvas.height = Math.round(height * scale);
  const ctx = canvas.getContext("2d");
  ctx.scale(scale, scale);
  ctx.fillStyle = t.card;
  ctx.fillRect(0, 0, width, height);
  ctx.textBaseline = "alphabetic";
  ctx.textAlign = "left";

  let y = PAD + 16;
  ctx.font = `600 16px ${t.font}`;
  ctx.fillStyle = t.ink;
  ctx.fillText(clip(ctx, title, painter.width), PAD, y);
  y += 6;
  ctx.font = `400 12px ${t.font}`;
  ctx.fillStyle = t.muted;
  for (const line of sentence) {
    y += 17;
    ctx.fillText(line, PAD, y);
  }
  if (sentence.length) y += 6;
  if (legend.length) y += 10;
  ctx.font = `400 13px ${t.font}`;
  for (const row of legend) {
    for (const { item, x } of row) {
      const mark = item.shape === "square" || !item.shape ? 10 : 18;
      ctx.fillStyle = item.color || t.predicted;
      ctx.strokeStyle = item.color || t.predicted;
      if (mark === 10) fillBar(ctx, PAD + x, y + 6, 10, 10, 3);
      else {
        ctx.lineWidth = 2;
        ctx.setLineDash(item.shape === "dash" ? [5, 3] : []);
        ctx.beginPath();
        ctx.moveTo(PAD + x, y + 11);
        ctx.lineTo(PAD + x + 18, y + 11);
        ctx.stroke();
        ctx.setLineDash([]);
      }
      ctx.fillStyle = t.ink2;
      ctx.fillText(item.label, PAD + x + mark + 7, y + 16);
    }
    y += 22;
  }
  y += 14;
  painter.draw(ctx, PAD, y);
  y += painter.height + 14;
  ctx.textAlign = "left";
  ctx.textBaseline = "alphabetic";
  ctx.font = `400 11px ${t.font}`;
  ctx.fillStyle = t.muted;
  ctx.fillText(clip(ctx, footer, painter.width), PAD, y + 11);
  return canvas;
}

// Draws the picture and saves it. Resolves once the file has been handed to the browser.
export async function downloadPng(root, parts, name) {
  const canvas = renderPng(parts);
  const blob = await new Promise((done) => canvas.toBlob(done, "image/png"));
  if (!blob) throw new Error("The picture couldn't be made.");
  saveBlob(root, blob, name);
}
