// The one place the page touches the chart library (Apache ECharts, vendored in
// vendor/). mountChart draws a chart into an element inside the page's shadow
// root and keeps it right: it follows its container's size, and it is let go
// when its block is. Charts are canvases, so their colours are read from the
// page's tokens when they are drawn (colors.js); the dashboard draws its blocks
// again when the theme changes.
//
// Charts never turn data into HTML (contracts.md 2.5.9): the tooltip formatter
// returns a DOM node built with textContent (tooltip.js), the legend is the
// page's own buttons (legend.js), and labels are plain strings.

import * as echarts from "./vendor/echarts.esm.min.js";
import { theme } from "./colors.js";

// mountChart(host, build, options) -> handle
//   host: an element with a height, already in the page.
//   build(t, width): the chart for theme `t` (colors.js theme()) at `width` px:
//     {option, tooltip(index, shown) -> Node | null, names: [series name]}
//     `option` is an ECharts option without tooltip settings; `names` are the
//     series the legend can highlight and show or hide.
//   options: {renderer: "canvas" | "svg", pointer: "line" | "shadow",
//             still: true for a picture: no animation, no tooltip, no hover}
// handle: {highlight(name), downplay(), show([name] | null), shown() -> Set | null (all),
//          chart, dispose()}
export function mountChart(host, build, { renderer = "canvas", pointer = "line", still = false, shown = null } = {}) {
  const chart = echarts.init(host, null, { renderer });
  let only = shown ? new Set(shown) : null; // the names shown; null shows them all
  let names = [];
  let tooltip = () => null;
  let width = 0;

  function draw() {
    const t = theme(host);
    width = host.clientWidth;
    const built = build(t, width);
    names = built.names || [];
    tooltip = built.tooltip || (() => null);
    const selected = Object.fromEntries(names.map((name) => [name, only === null || only.has(name)]));
    chart.setOption({
      ...built.option,
      ...(still ? { animation: false } : {}),
      legend: { show: false, data: names, selected },
      tooltip: still ? { show: false } : {
        trigger: "axis",
        confine: true,
        backgroundColor: "transparent",
        borderWidth: 0,
        padding: 0,
        extraCssText: "box-shadow: none;",
        transitionDuration: 0,
        axisPointer: pointer === "shadow"
          ? { type: "shadow", shadowStyle: { color: t.muted, opacity: 0.08 } }
          : { type: "line", lineStyle: { color: t.muted, width: 1, type: "solid" } },
        formatter: (params) => {
          const first = Array.isArray(params) ? params[0] : params;
          return first ? tooltip(first.dataIndex, only) || "" : "";
        },
      },
    }, { notMerge: true });
  }

  draw();

  // The container's size: the window, the host's layout, a scroll bar appearing.
  let frame = 0;
  const sized = new ResizeObserver(() => {
    cancelAnimationFrame(frame);
    frame = requestAnimationFrame(() => {
      if (host.clientWidth <= 0 || host.clientHeight <= 0) return;
      chart.resize();
      // How many axis labels fit depends on the width, so a real change builds the option again.
      if (Math.abs(host.clientWidth - width) > 40) draw();
    });
  });
  sized.observe(host);

  return {
    chart,
    highlight(name) {
      chart.dispatchAction({ type: "highlight", seriesName: name });
    },
    downplay() {
      chart.dispatchAction({ type: "downplay", seriesName: names });
    },
    // Shows only the series named; null shows them all again.
    show(wanted) {
      only = wanted === null ? null : new Set(wanted);
      for (const each of names) {
        chart.dispatchAction({ type: only === null || only.has(each) ? "legendSelect" : "legendUnSelect", name: each });
      }
    },
    shown: () => only,
    redraw: draw,
    dispose() {
      cancelAnimationFrame(frame);
      sized.disconnect();
      chart.dispose();
    },
  };
}
