// The block types the page can draw. registerBlock(type, render, options) adds
// one; a type that isn't registered yet is loaded from ./<type>.js, a module that
// registers itself, so a new block type is one new file here and no change
// elsewhere.
//
// render(card, block, data, page, slots) draws into the block's card: block is
// the block from the dashboard's description, data the block's answer from the
// API, and page has info (the description), features, metricLabel(name) and the
// api. slots are the card's own parts:
//   slots.chips            an element for small facts ("Held-out error 6.9% a day")
//   slots.aside(text)      what the drawing means, on the right of the footer
//   slots.onDispose(fn)    runs when the card is drawn again or goes away
//   slots.theme()          the page's colours now (colors.js), for canvases
// Options:
//   span     the card's width in twelfths of the grid (full width unless set)
//   resizes  true to be drawn again when the card's width changes
//   bare     true when the block draws its whole card itself (a stat, a
//            footnote): no title, notes or footer are added around it

import { stat } from "./stat.js";
import { timeChart } from "./timechart.js";
import { table } from "./table.js";
import { bar } from "./bar.js";
import { footnote } from "./footnote.js";

const registry = new Map();

export function registerBlock(type, render, options = {}) {
  registry.set(type, { render, span: options.span ?? null, resizes: Boolean(options.resizes), bare: Boolean(options.bare) });
}

// {render, span, resizes, bare} for a type, loading its module first if need be.
export async function blockType(type) {
  if (!registry.has(type) && /^[a-z][a-z0-9_]*$/.test(type)) {
    try {
      await import(`./${type}.js`);
    } catch (error) {
      throw new Error(`This version of the page can't draw ${type} blocks (${error.message}).`);
    }
  }
  const found = registry.get(type);
  if (!found) throw new Error(`This version of the page can't draw ${type} blocks.`);
  return found;
}

registerBlock("stat", stat, { bare: true });
registerBlock("line", timeChart);
registerBlock("area", timeChart);
registerBlock("column", timeChart);
registerBlock("table", table);
registerBlock("bar", bar);
registerBlock("footnote", footnote, { bare: true });
