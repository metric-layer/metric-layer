// A line block: metrics over time, one line each, or one per value with `by`.
// Lines, areas and columns share one renderer (timechart.js), because a block can
// mix them: columns on the left axis and a line on the right.

export { timeChart as line } from "./timechart.js";
