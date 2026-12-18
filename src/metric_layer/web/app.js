// Draws an ml dashboard from the description /api/dashboards/<name> returns.
// Each block fetches its own rows. The server reads the block from the file, so
// this page only sends the filter values people pick. All text goes in through
// textContent, never as HTML.

const state = { info: null, filters: {}, dates: null };
const PALETTE = ["#2d5be3", "#0f9d8a", "#7a4fd6", "#d9467a"];
const PREDICTED = "#c2570c";
const SVG = "http://www.w3.org/2000/svg";
const PRESETS = { last_30_days: "Last 30 days", last_90_days: "Last 90 days", next_14_days: "Next 14 days", all: "All dates" };

function el(tag, attrs = {}, ...children) {
  const node = tag.startsWith("svg:") ? document.createElementNS(SVG, tag.slice(4)) : document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (key === "class") node.setAttribute("class", value);
    else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
    else node.setAttribute(key, value);
  }
  for (const child of children.flat()) {
    if (child != null) node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

async function api(path, body) {
  const response = await fetch(path, body ? { method: "POST", body: JSON.stringify(body) } : {});
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || response.statusText);
  return data;
}

function fmt(value, format, compact = false) {
  if (value == null || Number.isNaN(value)) return "–";
  const n = Number(value);
  if (format === "percent") return `${(n * 100).toFixed(1)}%`;
  const money = format === "currency" ? "$" : "";
  if (compact && Math.abs(n) >= 1e6) return `${money}${(n / 1e6).toFixed(1)}M`;
  if (compact && Math.abs(n) >= 1e4 && money) return `${money}${(n / 1e3).toFixed(0)}K`;
  const digits = money && Math.abs(n) < 1000 ? 2 : 0;
  return money + n.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const shortDate = (t) => { const d = new Date(t); return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`; };
const metricLabel = (name) => state.info.metrics[name].label;

async function start() {
  try {
    const list = await api("/api/dashboards");
    const wanted = new URLSearchParams(location.search).get("d");
    const current = list.find((d) => d.name === wanted) || list[0];
    document.getElementById("nav").replaceChildren(
      ...list.map((d) => el("a", { href: `?d=${encodeURIComponent(d.name)}`, class: d === current ? "on" : "" }, d.title)),
    );
    if (!current) return show(el("p", { class: "muted" }, "No dashboards yet. Add a .yml file to dashboards/."));
    state.info = await api(`/api/dashboards/${encodeURIComponent(current.name)}`);
    state.dates = state.info.dates;
    document.getElementById("project").textContent = state.info.project;
    document.title = `${state.info.title} · ml`;
    render();
  } catch (error) {
    show(el("div", { class: "error" }, error.message));
  }
}

function show(...nodes) {
  document.getElementById("page").replaceChildren(...nodes);
}

function render() {
  const info = state.info;
  const controls = info.filters.map((f) =>
    el("label", {}, f.label,
      el("select", { onchange: (e) => { state.filters[f.name] = e.target.value; render(); } },
        el("option", { value: "" }, `All`),
        f.values.map((v) => {
          const option = el("option", { value: v }, v);
          option.selected = state.filters[f.name] === v;
          return option;
        }))),
  );
  const dates = el("select", { onchange: (e) => { state.dates = e.target.value; render(); } },
    info.datePresets.map((p) => {
      const option = el("option", { value: p }, PRESETS[p]);
      option.selected = state.dates === p;
      return option;
    }));
  controls.push(el("label", {}, "Dates", dates));

  const grid = el("div", { class: "grid" });
  info.blocks.forEach((block, index) => {
    const card = el("section", { class: `card ${block.type === "bar" ? "bar-chart" : block.type}` });
    grid.append(card);
    drawBlock(card, block, index);
  });
  show(
    el("div", { class: "head" },
      el("div", {}, el("div", { class: "file" }, info.file), el("h1", {}, info.title)),
      el("div", { class: "controls" }, controls)),
    grid,
  );
}

async function drawBlock(card, block, index) {
  const title = block.title || (block.type === "stat" ? null : block.metrics.map(metricLabel).join(" and "));
  const heading = () => (title ? [el("h2", {}, title)] : []);
  card.replaceChildren(...heading(), el("p", { class: "muted" }, "Loading…"));
  try {
    const data = await api(`/api/dashboards/${encodeURIComponent(state.info.name)}/blocks/${index}`,
      { filters: state.filters, dates: state.dates });
    card.redraw = () => {
      card.replaceChildren(...heading());
      DRAW[block.type](card, block, data);
      for (const note of data.notes) card.append(el("div", { class: "note" }, note));
    };
    card.redraw();
  } catch (error) {
    card.replaceChildren(el("div", { class: "error" }, error.message));
  }
}

const DRAW = {
  stat(card, block, data) {
    const metric = block.metrics[0];
    const info = state.info.metrics[metric];
    if (info.predicted) card.classList.add("predicted");
    card.append(
      el("div", { class: "label" }, block.label || info.label, info.predicted ? el("span", { class: "tag" }, "Predicted") : null),
      el("div", { class: "value" }, fmt(data.rows[0]?.[metric], info.format, true)),
      el("div", { class: "sub" }, PRESETS[data.preset]),
    );
  },

  line(card, block, data) {
    const key = data.groupBy[0];
    const series = block.metrics.map((metric, i) => ({
      metric,
      color: state.info.metrics[metric].predicted ? PREDICTED : PALETTE[i % PALETTE.length],
      dashed: state.info.metrics[metric].predicted,
      points: data.rows.filter((r) => r[metric] != null).map((r) => [Date.parse(r[key]), r[metric]]),
    }));
    card.append(el("div", { class: "legend" }, series.map((s) =>
      el("span", {}, el("span", { class: `key${s.dashed ? " dash" : ""}`, style: s.dashed ? "" : `border-color:${s.color}` }), metricLabel(s.metric)))));

    const all = series.flatMap((s) => s.points);
    if (!all.length) return card.append(el("p", { class: "muted" }, "No rows."));
    const width = Math.max(320, card.clientWidth - 40), height = 280;
    const m = { left: 48, right: 12, top: 10, bottom: 26 };
    const xs = all.map((p) => p[0]), x0 = Math.min(...xs), x1 = Math.max(...xs);
    const top = niceMax(Math.max(...all.map((p) => p[1])));
    const x = (t) => m.left + ((t - x0) / Math.max(1, x1 - x0)) * (width - m.left - m.right);
    const y = (v) => m.top + (1 - v / top) * (height - m.top - m.bottom);
    const format = state.info.metrics[block.metrics[0]].format;

    const svg = el("svg:svg", { width, height, viewBox: `0 0 ${width} ${height}`, role: "img" });
    for (let i = 0; i <= 4; i++) {
      const v = (top * i) / 4;
      svg.append(el("svg:line", { x1: m.left, x2: width - m.right, y1: y(v), y2: y(v), stroke: "#eef0f3" }));
      svg.append(el("svg:text", { x: m.left - 8, y: y(v) + 4, "text-anchor": "end" }, fmt(v, format, true)));
    }
    for (let i = 0; i <= 5; i++) {
      const t = x0 + ((x1 - x0) * i) / 5;
      svg.append(el("svg:text", { x: x(t), y: height - 6, "text-anchor": i === 0 ? "start" : i === 5 ? "end" : "middle" }, shortDate(t)));
    }
    const today = Date.parse(state.info.today);
    if (today > x0 && today < x1) {
      svg.append(el("svg:line", { x1: x(today), x2: x(today), y1: m.top, y2: height - m.bottom, stroke: "#8b93a1", "stroke-dasharray": "3 3" }));
      svg.append(el("svg:text", { x: x(today) - 4, y: m.top + 10, "text-anchor": "end" }, "Today"));
    }
    for (const s of series) {
      const d = s.points.map((p, i) => `${i ? "L" : "M"}${x(p[0]).toFixed(1)} ${y(p[1]).toFixed(1)}`).join(" ");
      svg.append(el("svg:path", { d, fill: "none", stroke: s.color, "stroke-width": 2, "stroke-dasharray": s.dashed ? "5 4" : "none" }));
    }
    card.append(svg);
  },

  table(card, block, data) {
    const rows = [...data.rows].sort((a, b) => (b[block.metrics[0]] ?? 0) - (a[block.metrics[0]] ?? 0));
    const format = (m) => state.info.metrics[m].format;
    card.append(el("table", {},
      el("thead", {}, el("tr", {}, el("th", {}, block.byLabel), block.metrics.map((m) => el("th", {}, metricLabel(m))))),
      el("tbody", {}, rows.map((r) => el("tr", {}, el("td", {}, r[block.by]), block.metrics.map((m) => el("td", {}, fmt(r[m], format(m)))))))));
  },

  bar(card, block, data) {
    const metric = block.metrics[0];
    const rows = [...data.rows].sort((a, b) => (b[metric] ?? 0) - (a[metric] ?? 0));
    const max = Math.max(1, ...rows.map((r) => r[metric] ?? 0));
    for (const r of rows) {
      card.append(el("div", { class: "row" },
        el("div", { class: "row-head" }, el("span", {}, r[block.by]), el("span", {}, fmt(r[metric], state.info.metrics[metric].format))),
        el("div", { class: "track" }, el("div", { class: "fill", style: `width:${(100 * (r[metric] ?? 0)) / max}%` }))));
    }
  },
};

function niceMax(value) {
  if (value <= 0) return 1;
  const step = 10 ** Math.floor(Math.log10(value));
  return [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].map((f) => f * step).find((v) => v >= value);
}

let resizeTimer;
window.addEventListener("resize", () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => document.querySelectorAll(".line").forEach((c) => c.redraw?.()), 150);
});

start();
