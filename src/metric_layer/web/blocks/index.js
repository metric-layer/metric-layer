// The block types the page can draw. registerBlock(type, render) adds one; a type
// that isn't registered yet is loaded from ./<type>.js, a module that registers
// itself, so a new block type is one new file here and no change elsewhere.
//
// render(card, block, data, page) draws into the block's card: block is the
// block from the dashboard's description, data the block's rows from the API,
// and page has info (the description), metricLabel(name) and the api.

import { stat } from "./stat.js";
import { line } from "./line.js";
import { table } from "./table.js";
import { bar } from "./bar.js";

const registry = new Map();

export function registerBlock(type, render) {
  registry.set(type, render);
}

export async function blockRenderer(type) {
  if (!registry.has(type) && /^[a-z][a-z0-9_]*$/.test(type)) {
    try {
      await import(`./${type}.js`);
    } catch (_) {
      // not a block this version of the page knows
    }
  }
  const render = registry.get(type);
  if (!render) throw new Error(`This version of the page can't draw ${type} blocks.`);
  return render;
}

registerBlock("stat", stat);
registerBlock("line", line);
registerBlock("table", table);
registerBlock("bar", bar);
