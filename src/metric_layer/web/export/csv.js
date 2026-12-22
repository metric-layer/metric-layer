// Download CSV (contract Part 12, 12.2.9): exactly the rows a block shows, built
// in the browser from the block's answer. Nothing new leaves the server.
//
// - Headers are the labels people see. Numbers are written unformatted, at full
//   precision; days are YYYY-MM-DD as the server sent them.
// - A text cell that starts with = + - @, a tab or a carriage return gets a
//   leading ', so a spreadsheet doesn't run it as a formula. Numbers are never
//   touched, so -5 stays a number.
// - UTF-8 with a byte-order mark (for Excel), CRLF line ends, RFC 4180 quoting.
//
// A block type gives its rows with registerBlock's exportRows(block, data, page)
// -> {headers: [text], rows: [[text | number | null]]}.

import { el } from "../dom.js";

const RISKY = /^[=+\-@\t\r]/;

function cell(value) {
  if (value == null) return "";
  if (typeof value === "number") return Number.isFinite(value) ? String(value) : "";
  if (typeof value === "boolean") return value ? "true" : "false";
  let text = String(value);
  if (RISKY.test(text)) text = `'${text}`;
  return /[",\r\n]/.test(text) ? `"${text.replace(/"/g, '""')}"` : text;
}

// The file's text, byte-order mark included.
export function toCsv(headers, rows) {
  return `\uFEFF${[headers, ...rows].map((row) => row.map(cell).join(",")).join("\r\n")}\r\n`;
}

// Lowercase ASCII letters, digits and hyphens, at most `max` characters.
export function slug(text, max = 40) {
  const plain = String(text ?? "").normalize("NFKD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
  return plain.replace(/[^a-z0-9]+/g, "-").replace(/^-+|-+$/g, "").slice(0, max).replace(/-+$/, "");
}

// growth-gross-adds-by-brand-2026-09-20_2026-12-18.csv; a block cut at 1,000 rows ends -first-1000-rows.
export function fileName({ dashboard, title, range = null, truncated = null, extension }) {
  const parts = [slug(dashboard, 60), slug(title)].filter(Boolean);
  if (range && range.start && range.end) parts.push(`${String(range.start).slice(0, 10)}_${String(range.end).slice(0, 10)}`);
  if (truncated) parts.push(`first-${truncated}-rows`);
  return `${parts.join("-") || "ml"}.${extension}`;
}

// Saves a blob as a file: an <a download> on a blob: URL, inside the page's root.
export function saveBlob(root, blob, name) {
  const url = URL.createObjectURL(blob);
  const link = el("a", { href: url, download: name, hidden: "" });
  (root || document.body).append(link);
  link.click();
  link.remove();
  setTimeout(() => URL.revokeObjectURL(url), 10000);
}

export function downloadCsv(root, { headers, rows }, name) {
  saveBlob(root, new Blob([toCsv(headers, rows)], { type: "text/csv;charset=utf-8" }), name);
}
