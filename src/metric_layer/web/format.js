// Numbers, dates and labels as the page shows them.

export const PRESETS = { last_30_days: "Last 30 days", last_90_days: "Last 90 days", next_14_days: "Next 14 days", all: "All dates" };

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];

// 1234 -> "1,234"; currency -> "$1,234"; percent (a fraction) -> "12.5%". compact
// shortens big numbers: "$12K", "1.2M".
export function fmt(value, format, compact = false) {
  if (value == null || Number.isNaN(value)) return "–";
  const n = Number(value);
  if (format === "percent") return `${(n * 100).toFixed(1)}%`;
  const money = format === "currency" ? "$" : "";
  if (compact && Math.abs(n) >= 1e6) return `${money}${(n / 1e6).toFixed(1)}M`;
  if (compact && Math.abs(n) >= 1e4 && money) return `${money}${(n / 1e3).toFixed(0)}K`;
  const digits = money && Math.abs(n) < 1000 ? 2 : 0;
  return money + n.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
}

// A time in milliseconds -> "18 Dec".
export const shortDate = (t) => { const d = new Date(t); return `${d.getUTCDate()} ${MONTHS[d.getUTCMonth()]}`; };

// The top of a chart's scale: a round number at or above the largest value.
export function niceMax(value) {
  if (value <= 0) return 1;
  const step = 10 ** Math.floor(Math.log10(value));
  return [1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].map((f) => f * step).find((v) => v >= value);
}
