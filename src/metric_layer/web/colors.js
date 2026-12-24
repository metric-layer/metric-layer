// Colours for charts (contracts Part 12, 12.2.2). Charts are drawn on a canvas,
// which can't use CSS variables, so the page reads its design tokens from ml.css
// here: a dark theme swaps the tokens and every chart follows.
//
// The colour rule, the same as metric_layer/colors.py's assign():
// - a predicted series is always --predicted (orange means nothing else);
// - a split value prefers the colour fnv1a32(value) mod 8; values are placed in
//   ascending order, a value whose colour is taken uses the next free one, and
//   past eight the colours repeat in order. So a brand keeps its colour in every
//   chart and on both axes;
// - metric series (no split) take series-1, series-2, … in the block's order,
//   left axis first, skipping colours the chart's split values use;
// - `colors:` in the file overrides: cpa|Aurora wins over Aurora, which wins over
//   cpa; a block's mapping wins over the dashboard's.
// A colour from a file is a token name or {light, dark} hex pair that Python has
// already checked (colors.py), so no CSS text from a file ever reaches the page.

export const SERIES = 8;
const TOKENS = new Set(["accent", "ok", "bad", "muted", "predicted", ...Array.from({ length: SERIES }, (_, i) => `series-${i + 1}`)]);
const HEX = /^#[0-9a-f]{6}$/i;

export function fnv1a32(text) {
  let hash = 0x811c9dc5;
  for (const byte of new TextEncoder().encode(String(text))) {
    hash ^= byte;
    hash = Math.imul(hash, 0x01000193) >>> 0;
  }
  return hash;
}

// Text in code point order, as Python sorts it.
function byCodePoint(a, b) {
  const x = Array.from(a), y = Array.from(b);
  for (let i = 0; i < Math.min(x.length, y.length); i++) {
    const d = x[i].codePointAt(0) - y[i].codePointAt(0);
    if (d) return d;
  }
  return x.length - y.length;
}

// Map(value -> 1..8): each split value's series number.
export function assign(values) {
  const taken = new Set();
  const found = new Map();
  let repeat = 0;
  for (const value of [...new Set(values.map(String))].sort(byCodePoint)) {
    if (taken.size === SERIES) {
      found.set(value, (repeat++ % SERIES) + 1);
      continue;
    }
    let slot = fnv1a32(value) % SERIES;
    while (taken.has(slot)) slot = (slot + 1) % SERIES;
    taken.add(slot);
    found.set(value, slot + 1);
  }
  return found;
}

// The tokens as the page shows them now. `node` is any element inside the page.
export function theme(node) {
  const root = node.closest?.(".ml") || node;
  const style = getComputedStyle(root);
  const read = (name) => style.getPropertyValue(`--${name}`).trim();
  return {
    name: read("theme") === "dark" ? "dark" : "light",
    read,
    ink: read("ink"), ink2: read("ink-2"), muted: read("muted"), faint: read("faint"),
    card: read("card"), hair: read("hair"), line: read("line"),
    // What a chart draws in when nothing names a colour: the first series (--chart-accent), which
    // is not always the accent the page's links and buttons use.
    accent: read("chart-accent") || read("accent"), predicted: read("predicted"), tint: read("tint"),
    grid: read("chart-grid"), axis: read("chart-axis"), today: read("chart-today"),
    font: read("font"),
  };
}

// A colour as the canvas needs it: "#rrggbb". `colour` is a token name or a
// {light, dark} pair; anything else falls back to the accent.
export function resolve(t, colour) {
  if (typeof colour === "string" && TOKENS.has(colour)) return t.read(colour) || t.accent;  // "accent" in a file is the page's accent
  if (colour && typeof colour === "object") {
    const hex = colour[t.name];
    if (typeof hex === "string" && HEX.test(hex)) return hex;
  }
  if (typeof colour === "string" && HEX.test(colour)) return colour;
  return t.accent;
}

// Map(series key -> token name or {light, dark}) for a chart's series, each
// {key, metric, value?, predicted?, axis?}. `overrides` are the file's `colors:`
// mappings, the block's first.
export function seriesColors(series, overrides = []) {
  const maps = overrides.filter((m) => m && typeof m === "object");
  const set = (s) => {
    for (const map of maps) {
      for (const key of [s.key, s.value, s.metric]) {
        if (key != null && Object.prototype.hasOwnProperty.call(map, key)) return map[key];
      }
    }
    return null;
  };
  const byValue = assign(series.filter((s) => s.value != null && !s.predicted).map((s) => s.value));
  const used = new Set(byValue.values());
  const free = [];
  for (let n = 1; n <= SERIES; n++) if (!used.has(n)) free.push(n);
  let next = 0;
  const found = new Map();
  const ordered = [...series].sort((a, b) => (a.axis === "right") - (b.axis === "right"));
  for (const s of ordered) {
    const chosen = set(s);
    if (s.predicted) found.set(s.key, "predicted");
    else if (chosen) found.set(s.key, chosen);
    else if (s.value != null) found.set(s.key, `series-${byValue.get(String(s.value))}`);
    else {
      const n = free.length ? free[next % free.length] : (next % SERIES) + 1;
      next++;
      found.set(s.key, `series-${n}`);
    }
  }
  return found;
}

// One colour per value, for `colors: each` and for bars: Map(value -> token).
export function valueColors(values, overrides = []) {
  const numbers = assign(values);
  const found = new Map();
  for (const value of values) {
    const key = String(value);
    const map = overrides.find((m) => m && typeof m === "object" && Object.prototype.hasOwnProperty.call(m, key));
    found.set(key, map ? map[key] : `series-${numbers.get(key)}`);
  }
  return found;
}

function channels(hex) {
  return [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
}

// `colour` mixed towards `ground`: 0 is the colour, 1 the ground. Partial
// periods are drawn in the series' own colour, lighter.
export function mix(colour, ground, amount) {
  if (!HEX.test(colour) || !HEX.test(ground)) return colour;
  const a = channels(colour), b = channels(ground);
  return `#${a.map((v, i) => Math.round(v + (b[i] - v) * amount).toString(16).padStart(2, "0")).join("")}`;
}

// Dark or white text, whichever reads better on a fill (WCAG contrast).
export function inkOn(fill) {
  if (!HEX.test(fill)) return "#ffffff";
  const [r, g, b] = channels(fill).map((v) => {
    const c = v / 255;
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  const luminance = 0.2126 * r + 0.7152 * g + 0.0722 * b;
  return (luminance + 0.05) / 0.05 > 1.05 / (luminance + 0.05) ? "#14161a" : "#ffffff";
}
