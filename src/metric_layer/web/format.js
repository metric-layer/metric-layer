// Numbers, dates and labels as the page shows them (contracts.md 2.4.6, 2.4.7).
//
// Dates are calendar days. A day or a period arrives as "2026-12-18" (or, for
// hours, "2026-12-18T14:00:00-08:00") and is read field by field: never with
// new Date(string), which means UTC midnight and moves the day for anyone west
// of UTC. The server resolves every range (the page asks /ranges); the only
// arithmetic here counts days on the calendar, in UTC fields, to name the days a
// partial period covers.

const MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];
const SYMBOLS = { USD: "$", EUR: "€", GBP: "£", JPY: "¥" };
const DASH = "–";
export const BLANK = "(blank)";

const grouped = (n, digits) => n.toLocaleString("en-US", { minimumFractionDigits: digits, maximumFractionDigits: digits });
const trimmed = (n, digits) => n.toLocaleString("en-US", { minimumFractionDigits: 0, maximumFractionDigits: digits });

// The currency code a metric's numbers are in: `currency` is a code, or
// {dimension, default} when a filter picks it (the default until one does).
function code(info) {
  const currency = info && info.currency;
  if (typeof currency === "string") return currency;
  if (currency && typeof currency === "object" && typeof currency.default === "string") return currency.default;
  return "USD";
}

function money(info, text, negative) {
  const currency = code(info);
  const symbol = SYMBOLS[currency];
  return `${negative ? "-" : ""}${symbol || `${currency} `}${text}`;
}

// fmt(1234, {format: "count"}) -> "1,234"; currency -> "$1,234"; percent (a
// fraction) -> "12.5%". `info` is a metric's entry from the describe payload
// ({format, decimals, currency}) or a format's name.
// compact: "stat" shortens big numbers as stats do ("$18.9M", "$12K");
// "axis" as axes do ("60K", "$1.5M"). decimals overrides the metric's own. `step` is how far
// apart an axis's labels are: they get the decimals that tell two of them apart ("1.55%", "1.60%").
export function fmt(value, info, { compact = false, decimals = null, step = null } = {}) {
  if (value == null || value === "" || Number.isNaN(Number(value))) return DASH;
  const meta = typeof info === "string" ? { format: info } : info || {};
  const format = meta.format || "count";
  const n = Number(value);
  const set = decimals ?? meta.decimals ?? null;
  const fine = (unit, least) => (step ? Math.max(least, Math.min(6, Math.ceil(-Math.log10(step / unit) - 1e-9))) : least);
  if (format === "percent") return `${grouped(n * 100, decimals ?? fine(0.01, set ?? 1))}%`;
  const isMoney = format === "currency";
  const abs = Math.abs(n);
  const wrap = (text) => (isMoney ? money(meta, text, n < 0) : `${n < 0 ? "-" : ""}${text}`);
  if (compact === "axis") {
    if (abs >= 1e9) return wrap(`${trimmed(abs / 1e9, fine(1e9, 1))}B`);
    if (abs >= 1e6) return wrap(`${trimmed(abs / 1e6, fine(1e6, 1))}M`);
    if (abs >= 1e3) return wrap(`${trimmed(abs / 1e3, fine(1e3, 1))}K`);
    return wrap(set != null ? grouped(abs, decimals ?? fine(1, set)) : trimmed(abs, fine(1, 2)));
  }
  if (compact === "stat") {
    if (abs >= 1e9) return wrap(`${grouped(abs / 1e9, 1)}B`);
    if (abs >= 1e6) return wrap(`${grouped(abs / 1e6, 1)}M`);
    if (abs >= 1e4 && isMoney) return wrap(`${grouped(abs / 1e3, 0)}K`);
  }
  let digits = set;
  if (digits == null) {
    if (isMoney) digits = abs < 1000 ? 2 : 0;
    else digits = abs < 100 && !Number.isInteger(n) ? 2 : 0;
  }
  return wrap(grouped(abs, digits));
}

// A share of a whole, 0 to 1 -> "34.1%".
export const share = (fraction, digits = 1) => (fraction == null || Number.isNaN(fraction) ? DASH : `${grouped(fraction * 100, digits)}%`);

export const plural = (n, one, many = `${one}s`) => `${grouped(n, 0)} ${n === 1 ? one : many}`;

// A name from code as a person would write it: paid_media, paid-media and paidMedia are "Paid Media".
// A word that already has a capital stays as it is ("SEO"). The same rule as friendly_title in
// project.py, which names categories and projects.
export function friendlyTitle(name) {
  const words = String(name).split(/[\s_-]+/).filter(Boolean)
    .flatMap((word) => (/^[a-z][a-z0-9]+(?:[A-Z][a-z0-9]+)+$/.test(word) ? word.match(/[A-Z]?[a-z0-9]+/g) : [word]));
  return words.map((word) => (word === word.toLowerCase() ? word.charAt(0).toUpperCase() + word.slice(1) : word)).join(" ") || String(name);
}

// ---- calendar days ----------------------------------------------------------------------

// "2026-12-18" or "2026-12-18T14:00:00-08:00" -> {y, m, d, hour, minute}, read
// field by field; null for anything else.
export function parseDay(text) {
  const found = /^(\d{4})-(\d{2})-(\d{2})(?:T(\d{2}):(\d{2}))?/.exec(String(text ?? ""));
  if (!found) return null;
  const [, y, m, d, hour, minute] = found;
  return { y: +y, m: +m, d: +d, hour: hour == null ? null : +hour, minute: minute == null ? null : +minute };
}

const iso = (y, m, d) => `${String(y).padStart(4, "0")}-${String(m).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
const serial = (day) => Date.UTC(day.y, day.m - 1, day.d) / 86400000;

// The calendar day `days` after one: addDays("2026-12-28", 4) -> "2027-01-01".
export function addDays(text, days) {
  const day = parseDay(text);
  if (!day) return text;
  const moved = new Date(Date.UTC(day.y, day.m - 1, day.d + days));
  return iso(moved.getUTCFullYear(), moved.getUTCMonth() + 1, moved.getUTCDate());
}

// Whole days from one calendar day to another.
export function diffDays(from, to) {
  const a = parseDay(from), b = parseDay(to);
  return a && b ? Math.round(serial(b) - serial(a)) : 0;
}

const weekday = (day) => WEEKDAYS[new Date(Date.UTC(day.y, day.m - 1, day.d)).getUTCDay()];
const thisYear = (today) => (parseDay(today) || {}).y ?? null;

// "18 Dec", with the year when it isn't today's: "19 Dec 2025".
export function dayLabel(text, today = null, { year = "auto" } = {}) {
  const day = parseDay(text);
  if (!day) return String(text ?? "");
  const show = year === true || (year === "auto" && thisYear(today) !== null && day.y !== thisYear(today));
  return `${day.d} ${MONTHS[day.m - 1]}${show ? ` ${day.y}` : ""}`;
}

// "12 Oct – 18 Dec", "1 – 18 Nov", "19 Dec 2026 – 1 Jan 2027", "20 Nov – 19 Dec 2025".
// The year shows when it isn't today's or the range spans two years. An open end is "…".
export function rangeLabel(start, end, today = null) {
  const a = parseDay(start), b = parseDay(end);
  if (!a && !b) return "All dates";
  if (!a) return `… ${DASH} ${dayLabel(end, today)}`;
  if (!b) return `${dayLabel(start, today)} ${DASH} …`;
  const spans = a.y !== b.y;
  const year = spans || (thisYear(today) !== null && b.y !== thisYear(today));
  if (start === end) return dayLabel(start, today, { year });
  if (spans) return `${dayLabel(start, today, { year: true })} ${DASH} ${dayLabel(end, today, { year: true })}`;
  if (a.m === b.m) return `${a.d} ${DASH} ${b.d} ${MONTHS[b.m - 1]}${year ? ` ${b.y}` : ""}`;
  return `${dayLabel(start, today, { year: false })} ${DASH} ${dayLabel(end, today, { year })}`;
}

const clock = (day) => `${String(day.hour).padStart(2, "0")}:${String(day.minute ?? 0).padStart(2, "0")}`;

// A period on a chart's axis: "12 Oct" (day, week), "Oct" (month, with the year
// each January and when it isn't today's), "Q4 2026", "2026", "14:00". The
// server's own label wins when the payload has one (payload.labels[period]).
export function periodLabel(period, grain, { labels = null, today = null } = {}) {
  if (labels && typeof labels[period] === "string") return labels[period];
  const day = parseDay(period);
  if (!day) return period == null ? BLANK : String(period);
  if (day.hour !== null && (grain === "hour" || grain === "minute" || grain === "second")) return clock(day);
  if (grain === "year") return String(day.y);
  if (grain === "quarter") return `Q${Math.floor((day.m - 1) / 3) + 1} ${day.y}`;
  if (grain === "month") return day.m === 1 || (thisYear(today) !== null && day.y !== thisYear(today)) ? `${MONTHS[day.m - 1]} ${day.y}` : MONTHS[day.m - 1];
  return dayLabel(period, today);
}

// A period as a tooltip names it: "Fri 18 Dec", "14 – 20 Dec" (a week),
// "December 2026" is "Dec 2026", "Q4 2026", "2026", "18 Dec, 14:00".
// The server's own label wins here too ("Q4 FY27" for a fiscal quarter).
export function periodTitle(period, grain, { labels = null, today = null } = {}) {
  if (labels && typeof labels[period] === "string") return labels[period];
  const day = parseDay(period);
  if (!day) return period == null ? BLANK : String(period);
  if (day.hour !== null && (grain === "hour" || grain === "minute" || grain === "second")) return `${dayLabel(period, today)}, ${clock(day)}`;
  if (grain === "year") return String(day.y);
  if (grain === "quarter") return `Q${Math.floor((day.m - 1) / 3) + 1} ${day.y}`;
  if (grain === "month") return `${MONTHS[day.m - 1]} ${day.y}`;
  if (grain === "week") return rangeLabel(period, addDays(period, 6), today);
  return `${weekday(day)} ${dayLabel(period, today)}`;
}

// What a grain's period is called: "week of 14 Dec", "December", "18 Dec".
export function periodName(period, grain, today = null, labels = null) {
  if (labels && typeof labels[period] === "string") return labels[period];
  if (grain === "week") return `week of ${dayLabel(period, today)}`;
  if (grain === "day") return dayLabel(period, today);
  return periodTitle(period, grain, { today });
}

// The days of a partial period that the range covers, as the tooltip says them:
// "14 – 20 Dec: 5 of 7 days (14 – 18 Dec)". `partial` is the payload's
// {days, of, toDate}; the days start at the range's start when that is later
// than the period's own first day.
export function partialText(period, grain, partial, range, today = null, labels = null) {
  const first = range && range.start && range.start > period ? range.start : period;
  const last = addDays(first, partial.days - 1);
  return `${periodTitle(period, grain, { labels, today })}: ${partial.days} of ${partial.of} days (${rangeLabel(first, last, today)})`;
}

// ---- changes ----------------------------------------------------------------------------

// A comparison's change as a stat shows it: {text: "1.1%", way: "up" | "down" |
// "flat", zero}. A ratio is a percentage; for percent metrics the change is a
// difference in points ("+0.4 pts"). `zero` is true when it shows as 0.0, which
// is always neutral.
export function changeText(compare) {
  const change = compare && compare.change;
  if (change == null || Number.isNaN(Number(change))) return null;
  const n = Number(change);
  const points = compare.changeKind === "points";
  const shown = grouped(Math.abs(n) * 100, 1);
  const zero = Number(shown.replace(/,/g, "")) === 0;
  const way = zero ? "flat" : n > 0 ? "up" : "down";
  const sign = zero ? "" : n > 0 ? "+" : "-";
  return { text: points ? `${sign}${shown} pts` : `${shown}%`, way, zero, word: zero ? "No change" : n > 0 ? "Up" : "Down" };
}
