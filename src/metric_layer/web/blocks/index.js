// The block types the page can draw. registerBlock(type, render, options) adds
// one; a type that isn't registered yet is loaded from ./<type>.js, a module that
// registers itself, so a new block type is one new file here and no change
// elsewhere.
//
// render(card, block, data, page, slots) draws into the block's card: block is
// the block from the dashboard's description, data the block's answer from the
// API, and page has info (the description), features, metricLabel(name) and the
// api. slots are the card's own parts:
//   slots.chips            an element for small facts ("Off by 6.9% a day when tested")
//   slots.aside(text)      what the drawing means, on the right of the footer
//   slots.onDispose(fn)    runs when the card is drawn again or goes away
//   slots.theme()          the page's colours now (colors.js), for canvases
//   slots.chart(handle, legend)   a chart block hands over its chart (charts.js)
//                          and legend groups, for Download PNG
//   slots.full             true when the block is drawn full screen
// Options:
//   span     the card's width in twelfths of the grid (full width unless set)
//   resizes  true to be drawn again when the card's width changes
//   bare     true when the block draws its whole card itself (a stat, a
//            footnote): no title, notes or footer are added around it
//   exportRows(block, data, page) -> {headers, rows}   the block's rows for
//            Download CSV (export/csv.js); a type without it has no CSV
//   exportImage(card, block, data, page) -> painter    the block's picture for
//            Download PNG (export/png.js); a type without it has no PNG
//
// The list itself lives in registry.js, with the page's other seams.

import { blocks, registerBlock as register } from "../registry.js";
import { chartImage } from "../export/png.js";
import { stat, statRows } from "./stat.js";
import { timeChart, timeChartRows } from "./timechart.js";
import { table, tableRows } from "./table.js";
import { bar, barImage, barRows } from "./bar.js";
import { footnote } from "./footnote.js";

// The same function ml.js exports (registry.js keeps the list).
export function registerBlock(type, render, options = {}) {
  register(type, render, options);
}

// {render, span, resizes, bare, exportRows, exportImage} for a type, loading its module first if need be.
export async function blockType(type) {
  const registry = blocks();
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

// The page's own types; a type another module registered first stays that module's.
const own = (type, render, options) => {
  if (!blocks().has(type)) registerBlock(type, render, options);
};
own("stat", stat, { bare: true, exportRows: statRows });
own("line", timeChart, { exportRows: timeChartRows, exportImage: chartImage });
own("area", timeChart, { exportRows: timeChartRows, exportImage: chartImage });
own("column", timeChart, { exportRows: timeChartRows, exportImage: chartImage });
own("table", table, { exportRows: tableRows });
own("bar", bar, { exportRows: barRows, exportImage: barImage });
own("footnote", footnote, { bare: true });
