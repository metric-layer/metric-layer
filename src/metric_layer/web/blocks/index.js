// The block types the page can draw. registerBlock(type, render) adds one; a type
// that isn't registered yet is loaded from ./<type>.js, a module that registers
// itself, so a new block type is one new file here and no change elsewhere.
//
// render(card, block, data, page) draws into the block's card: block is the
// block from the dashboard's description, data the block's answer from the API,
// and page has info (the description), metricLabel(name) and the api.
// Options: span, the card's width in twelfths of the grid (a new type's card is
// full width unless it says), and resizes: true to be drawn again when the card's
// width changes, as charts sized in pixels need.

import { stat } from "./stat.js";
import { line } from "./line.js";
import { table } from "./table.js";
import { bar } from "./bar.js";

const registry = new Map();

export function registerBlock(type, render, options = {}) {
  registry.set(type, { render, span: options.span ?? null, resizes: Boolean(options.resizes) });
}

// {render, span, resizes} for a type, loading its module first if need be.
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

registerBlock("stat", stat);
registerBlock("line", line, { resizes: true });
registerBlock("table", table);
registerBlock("bar", bar);
