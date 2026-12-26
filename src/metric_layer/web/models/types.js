// A column's type as the pages show it: a small drawing of what it holds (a number, text, a date, a
// moment, yes or no, something nested), then the warehouse's own word for it. The words differ from
// one warehouse to the next (BIGINT, NUMBER(38,0), VARCHAR, STRING); the drawing says the same thing.

import { el } from "../dom.js";
import { icon } from "../icons.js";

// The first that matches: INTERVAL holds INT, and TIMESTAMP[] is a list.
const KINDS = [
  [/\[\]|^(ARRAY|LIST|STRUCT|MAP|JSON|VARIANT|OBJECT|RECORD|UNION)/, "nested", "Nested values"],
  [/^(TIMESTAMP|DATETIME|TIME|INTERVAL)/, "clock", "A date and time"],
  [/^DATE/, "calendar", "A date"],
  [/^BOOL/, "toggle", "Yes or no"],
  [/INT|^(DECIMAL|NUMERIC|NUMBER|DOUBLE|FLOAT|REAL|BIGNUMERIC)/, "hash", "A number"],
  [/CHAR|^(TEXT|STRING|UUID|ENUM)/, "letter", "Text"],
];

export function kindOf(type) {
  const name = String(type || "").trim().toUpperCase();
  const found = KINDS.find(([test]) => test.test(name));
  return found ? { glyph: found[1], says: found[2] } : { glyph: null, says: null };
}

// "timestamp with time zone" is a long way to say what DuckDB and Postgres also call timestamptz.
const short = (type) => String(type || "").toLowerCase().replace(/^timestamp with time zone$/, "timestamptz");

// The drawing and the word; the full name of the type is on hover.
export function typeMark(type, fallback = "—") {
  const { glyph, says } = kindOf(type);
  const word = short(type) || fallback;
  return el("span", { class: "type-mark", ...(says ? { title: `${says}: ${String(type).toLowerCase()}` } : {}) },
    glyph ? icon(glyph, 14) : el("span", { class: "type-blank", "aria-hidden": "true" }), el("span", {}, word));
}
