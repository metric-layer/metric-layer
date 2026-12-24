// The MCP page: the status line, the connect cards, the tool playground and the
// live log (contracts.md 2.6.3). ml dev draws the whole page with renderMcpPage;
// the cloud's "Try the tools" mounts only the playground, with mountPlayground,
// from wherever it loads this file. Everything on screen is built as text nodes:
// names, values and errors can come from AI or the warehouse, and never become markup.

import { el } from "./dom.js";
import { createApi } from "./api.js";
// registry.js rather than ml.js, which re-exports it: a host that mounts only the playground
// (the cloud's Try the tools) loads mcp.js, mcp.css, dom.js, api.js and registry.js, which
// imports nothing, and not the whole page.
import { registerEvent } from "./registry.js";

const CSS = new URL("./mcp.css", import.meta.url).href;
const SAVE = "save_dashboard";
const KEPT = 50; // calls kept in the browser when there is no server log
const UNREACHABLE = "Can't reach the server. Is it still running?";

// ---- small pieces ----------------------------------------------------------------------------

function icon(size, ...paths) {
  return el("svg:svg", { "aria-hidden": "true", width: size, height: size, viewBox: "0 0 14 14", class: "mcp-icon" },
    paths.map((d) => el("svg:path", { d, fill: "none", stroke: "currentColor", "stroke-width": "1.4", "stroke-linecap": "round", "stroke-linejoin": "round" })));
}
const ICONS = {
  copy: () => icon(14, "M6 4.5 H10.5 A1.5 1.5 0 0 1 12 6 V10.5 A1.5 1.5 0 0 1 10.5 12 H6 A1.5 1.5 0 0 1 4.5 10.5 V6 A1.5 1.5 0 0 1 6 4.5 Z", "M9.5 2 H3.5 A1.5 1.5 0 0 0 2 3.5 V9.5"),
  eye: () => icon(13, "M1.5 7 C3 4.2 4.8 3 7 3 C9.2 3 11 4.2 12.5 7 C11 9.8 9.2 11 7 11 C4.8 11 3 9.8 1.5 7 Z", "M5.3 7 A1.7 1.7 0 1 0 8.7 7 A1.7 1.7 0 1 0 5.3 7"),
  pencil: () => icon(13, "M2.5 11.5 L3 9 L9.5 2.5 L11.5 4.5 L5 11 Z"),
  check: () => icon(14, "M3 7.5 L6 10.5 L11.5 4"),
  cross: () => icon(12, "M3.5 3.5 L10.5 10.5 M10.5 3.5 L3.5 10.5"),
  right: () => icon(12, "M5.5 3 L9.5 7 L5.5 11"),
  down: () => icon(12, "M3 5.5 L7 9.5 L11 5.5"),
};

const code = (text) => el("code", { class: "mcp-code" }, text);
const pretty = (value) => (typeof value === "string" ? value : JSON.stringify(value, null, 2));
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function codeBox(text, extra = "") {
  return el("div", { class: `mcp-pre ${extra}`.trim(), tabindex: "0", role: "group", "aria-label": "Code" }, el("pre", {}, text));
}

// The stylesheet, and a box that shows once it has loaded (or failed, or took too long).
function styled(box) {
  const link = el("link", { rel: "stylesheet", href: CSS });
  box.hidden = true;
  const show = () => { box.hidden = false; };
  link.addEventListener("load", show);
  link.addEventListener("error", show);
  setTimeout(show, 1500);
  return link;
}

async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch (_) {
    try {
      const area = el("textarea", { class: "mcp-offscreen", "aria-hidden": "true" });
      area.value = text;
      document.body.append(area);
      area.select();
      const done = document.execCommand("copy");
      area.remove();
      return done;
    } catch (__) {
      return false;
    }
  }
}

function copyButton(text, label) {
  const word = el("span", {}, "Copy");
  let timer = 0;
  return el("button", {
    type: "button", class: "mcp-btn", "aria-label": label,
    onclick: async () => {
      const done = await copyText(typeof text === "function" ? text() : text);
      word.textContent = done ? "Copied" : "Couldn't copy";
      clearTimeout(timer);
      timer = setTimeout(() => { word.textContent = "Copy"; }, 1600);
    },
  }, ICONS.copy(), word);
}

const two = (n) => String(n).padStart(2, "0");

function parseDate(text) {
  const date = new Date(text);
  return Number.isNaN(date.getTime()) ? null : date;
}

// "18 Dec, 11:40", in the browser's own time zone.
function dayAndTime(text) {
  const date = parseDate(text);
  if (!date) return String(text || "");
  const month = date.toLocaleString("en-GB", { month: "short" });
  return `${date.getDate()} ${month}, ${two(date.getHours())}:${two(date.getMinutes())}`;
}

function clock(text, seconds = true) {
  const date = parseDate(text);
  if (!date) return String(text || "");
  return `${two(date.getHours())}:${two(date.getMinutes())}${seconds ? `:${two(date.getSeconds())}` : ""}`;
}

function shortDay(text) {
  const date = parseDate(`${text}T00:00:00`);
  return date ? `${date.getDate()} ${date.toLocaleString("en-GB", { month: "short" })}` : String(text);
}

const numberFormat = new Intl.NumberFormat("en-US", { maximumFractionDigits: 4 });

function firstSentence(text) {
  const flat = String(text || "").split(/\n\s*\n/)[0].replace(/\s+/g, " ").trim();
  // Up to the first full stop, or the first colon that isn't inside brackets.
  let depth = 0;
  for (let i = 0; i < flat.length; i += 1) {
    const c = flat[i];
    if (c === "(") depth += 1;
    else if (c === ")") depth -= 1;
    else if ((c === "." || (c === ":" && depth <= 0)) && (i + 1 === flat.length || flat[i + 1] === " ")) return `${flat.slice(0, i)}.`;
  }
  return flat;
}

function badge(kind, ...children) {
  return el("span", { class: `mcp-badge mcp-badge-${kind}` }, children);
}

// ---- the page (ml dev) -----------------------------------------------------------------------

const DESKTOP_FILE = {
  macos: ["~/Library/Application Support/Claude/claude_desktop_config.json", "macOS"],
  windows: ["%APPDATA%\\Claude\\claude_desktop_config.json", "Windows"],
  linux: ["~/.config/Claude/claude_desktop_config.json", "Linux"],
};

function connectCard(title, chip, copy, ...body) {
  return el("section", { class: "mcp-card mcp-connect" },
    el("div", { class: "mcp-connect-head" },
      el("div", { class: "mcp-connect-title" }, el("h3", {}, title), badge("plain", chip)),
      copy),
    body);
}

function connectCards(connect) {
  const http = `claude mcp add --transport http ml ${connect.httpUrl || ""}`;
  const stdio = "claude mcp add ml -- ml mcp";
  const [file, system] = DESKTOP_FILE[connect.platform] || DESKTOP_FILE.linux;
  const desktop = connect.desktopConfig ? JSON.stringify(connect.desktopConfig, null, 2) : null;
  if (connect.bundle) { // ml mcp needs a project folder: a bundle is reached over HTTP while ml dev runs
    const only = () => el("p", { class: "mcp-note" }, "ml dev is serving a bundle, which has no project folder for ",
      code("ml mcp"), ". Connect over HTTP while ml dev runs.");
    return el("div", { class: "mcp-connect-grid" },
      connectCard("Claude Code, over HTTP", "while ml dev runs", copyButton(http, "Copy the command for Claude Code over HTTP"),
        codeBox(http),
        el("p", { class: "mcp-note" }, "Works only while ", code("ml dev"), " is running. No sign-in on this machine.")),
      connectCard("Claude Code, in a folder", "stdio", null, only()),
      connectCard("Claude Desktop", "stdio", null, only()),
      connectCard("claude.ai", "not from here", null,
        el("p", { class: "mcp-body" }, "It can't reach localhost; connect the project to Metric Layer Cloud and use its MCP address.")));
  }
  return el("div", { class: "mcp-connect-grid" },
    connectCard("Claude Code, in this folder", "stdio", copyButton(stdio, "Copy the command for Claude Code in this folder"),
      codeBox(stdio),
      connect.projectPath ? el("p", { class: "mcp-note" }, "Run it in ", el("span", { class: "mcp-path" }, connect.projectPath), ".") : null,
      connect.mcpJson
        ? el("p", { class: "mcp-note mcp-tick" }, el("span", { class: "mcp-ok-ink" }, ICONS.check()),
          el("span", {}, code(".mcp.json"), " (written by ", code("ml setup"), ") already declares it, so Claude Code finds ml when it opens this folder."))
        : null),
    connectCard("Claude Code, over HTTP", "while ml dev runs", copyButton(http, "Copy the command for Claude Code over HTTP"),
      codeBox(http),
      el("p", { class: "mcp-note" }, "Works only while ", code("ml dev"), " is running. No sign-in on this machine.")),
    desktop
      ? connectCard("Claude Desktop", "stdio", copyButton(desktop, "Copy the configuration for Claude Desktop"),
        codeBox(desktop),
        el("p", { class: "mcp-note" }, "Add it to ", el("span", { class: "mcp-path" }, file), ` on ${system}. The paths are this machine's.`))
      : connectCard("Claude Desktop", "stdio", null,
        el("p", { class: "mcp-note mcp-warn" }, "ml wasn't found on PATH, so there's no configuration to copy. Install ml so that ", code("ml"),
          " runs in a terminal, then reload this page."),
        el("p", { class: "mcp-note" }, "The configuration goes in ", el("span", { class: "mcp-path" }, file), ` on ${system}.`)),
    connectCard("claude.ai", "not from here", null,
      el("p", { class: "mcp-body" }, "It can't reach localhost; connect the project to Metric Layer Cloud and use its MCP address."),
      el("p", { class: "mcp-note" }, "In the cloud, each environment has its own address, on its MCP page.")));
}

function statusCard(status, connect) {
  const built = Boolean(status && status.built);
  const line = built
    ? [`Built ${dayAndTime(status.builtAt)}`, plural(status.metrics ?? 0, "metric"), plural(status.dashboards ?? 0, "dashboard")].join(" · ")
    : "Run ml build first; the tools need built metrics.";
  return el("div", { class: "mcp-card mcp-status" },
    el("div", { class: "mcp-status-line", title: built ? String(status.builtAt || "") : "" },
      el("span", { class: `mcp-dot ${built ? "mcp-dot-ok" : "mcp-dot-wait"}`, "aria-hidden": "true" }), line),
    el("div", { class: "mcp-status-how" },
      el("span", {}, "stdio ", code("ml mcp")),
      connect && connect.httpUrl ? el("span", {}, "HTTP ", code(connect.httpUrl)) : null));
}

// The live log follows the page's one event stream (ml.js's, Part 11 D24): this module opens none
// of its own. Each mcp-call reads the shown log again, and so does each hello, for the calls made
// while the stream was down. A page's wrapper -> the refresh of the MCP page shown in it.
const SHOWN = new WeakMap();
for (const name of ["mcp-call", "hello"]) registerEvent(name, (data, ctx) => SHOWN.get(ctx.root)?.());

export function renderMcpPage(root, ctx) {
  const view = ctx;
  const { signal } = view;
  const apiBase = view.settings.apiBase || "/api";
  const top = el("div", { class: "mcp-top" }, el("p", { class: "mcp-sub" }, "Loading…"));
  const host = el("div", { class: "mcp-playground-host" });
  const own = view.settings.chrome === "full"; // ml dev's own frame: the sidebar calls this page Connect AI
  if (own) document.title = "Connect AI · ml";
  const page = el("div", { class: "mcp-page" },
    el("div", { class: "mcp-head" },
      el("h1", {}, own ? "Connect AI" : "MCP"),
      el("p", { class: "mcp-sub" }, "Claude can read this project's metrics and dashboards, and save dashboards, through these tools.")),
    top, host);
  root.replaceChildren(styled(page), page);

  const playground = mountPlayground(host, {
    apiBase,
    headers: view.settings.headers,
    credentials: view.settings.credentials,
    onError: view.settings.onError,
    unreachable: "Can't reach ml dev. Is it still running?",
    log: { url: `${apiBase}/mcp/log?limit=100`, clear: true },
    writeLabel: "writes a file",
  });

  view.api.get("/mcp/tools").then((answer) => {
    const connect = answer.connect || {};
    top.replaceChildren(
      statusCard(answer.status, connect),
      el("section", { class: "mcp-section" }, el("h2", {}, "Connect Claude"), connectCards(connect)));
  }).catch((error) => {
    if (error.code === "aborted") return;
    top.replaceChildren(el("p", { class: "mcp-error", role: "alert" }, error.message));
  });

  // The log follows the page's event stream where ml dev's own page has one (SHOWN, above: ml.js
  // listens when the server streams events and the page has the full chrome); otherwise it is
  // read again every two seconds while the page is shown.
  let stop;
  const live = Boolean(view.features && view.features.events) && view.settings.chrome === "full" && typeof EventSource === "function";
  if (live) {
    const again = () => playground.refresh();
    SHOWN.set(view.root, again);
    stop = () => { if (SHOWN.get(view.root) === again) SHOWN.delete(view.root); }; // a newer MCP page may be shown already
  } else {
    const timer = setInterval(() => {
      if (document.visibilityState !== "hidden") playground.refresh();
    }, 2000);
    stop = () => clearInterval(timer);
  }
  const leave = () => {
    stop();
    playground.destroy();
  };
  if (signal.aborted) leave();
  else signal.addEventListener("abort", leave, { once: true });
}

// ---- forms from a tool's JSON schema ---------------------------------------------------------

// What a property is, with anyOf [X, null] read as an optional X.
function describe(schema) {
  let s = schema || {};
  if (Array.isArray(s.anyOf)) {
    const real = s.anyOf.filter((option) => option && option.type !== "null");
    if (real.length === 1) s = { ...s, ...real[0], anyOf: undefined };
  }
  if (Array.isArray(s.enum)) return { kind: "enum", s, word: "one of" };
  if (s.type === "string") return { kind: "text", s, word: "text" };
  if (s.type === "integer") return { kind: "number", s, word: "integer" };
  if (s.type === "number") return { kind: "number", s, word: "number" };
  if (s.type === "boolean") return { kind: "boolean", s, word: "yes or no" };
  if (s.type === "array" && s.items && s.items.type === "string") return { kind: "names", s, word: "list of names" };
  if (s.type === "object" && holdsLists(s.additionalProperties)) return { kind: "filters", s, word: "names, each with values" };
  return { kind: "json", s, word: "JSON" };
}

function holdsLists(extra) {
  if (!extra || typeof extra !== "object") return false;
  return extra.type === "array" || (Array.isArray(extra.anyOf) && extra.anyOf.some((option) => option && option.type === "array"));
}

const hint = (value) => (value === undefined || value === null || typeof value === "object" ? "" : String(value));

// Each control answers read(): its value, or undefined when it is empty and so left
// out of the arguments (the server then applies its default). read() throws a
// sentence when what was typed can't be sent.
function control(kind, s, id, helpId, name) {
  const common = { id, class: "mcp-input", ...(helpId ? { "aria-describedby": helpId } : {}) };
  if (kind === "enum") {
    const select = el("select", common, el("option", { value: "" }, "None"),
      s.enum.map((value, index) => el("option", { value: String(index) }, String(value))));
    return { node: select, read: () => (select.value === "" ? undefined : s.enum[Number(select.value)]) };
  }
  if (kind === "number") {
    const input = el("input", { ...common, type: "number", inputmode: s.type === "integer" ? "numeric" : "decimal",
      step: s.type === "integer" ? "1" : "any", placeholder: hint(s.default), autocomplete: "off" });
    if (s.minimum !== undefined) input.setAttribute("min", s.minimum);
    if (s.maximum !== undefined) input.setAttribute("max", s.maximum);
    return {
      node: input,
      read: () => {
        if (input.value.trim() === "") {
          if (input.validity && input.validity.badInput) throw "This isn't a number.";
          return undefined;
        }
        return Number(input.value);
      },
    };
  }
  if (kind === "boolean") {
    const input = el("input", { ...common, class: "mcp-check", type: "checkbox" });
    input.checked = s.default === true;
    return { node: input, inline: true, read: () => (input.checked === (s.default === true) ? undefined : input.checked) };
  }
  if (kind === "names") return namesEditor(common, name);
  if (kind === "filters") return filtersEditor(id, helpId, name);
  if (kind === "json") {
    const area = el("textarea", { ...common, class: "mcp-input mcp-area mcp-mono", rows: "3", spellcheck: "false", placeholder: "{ }" });
    return {
      node: area, wide: true,
      read: () => {
        if (area.value.trim() === "") return undefined;
        try {
          return JSON.parse(area.value);
        } catch (_) {
          throw "This isn't valid JSON.";
        }
      },
    };
  }
  // A whole file (save_dashboard's yaml) gets room for its lines.
  if (name === "yaml" || s.format === "multiline") {
    const area = el("textarea", { ...common, class: "mcp-input mcp-area mcp-mono", rows: "10", spellcheck: "false", placeholder: hint(s.default) });
    return { node: area, wide: true, read: () => (area.value === "" ? undefined : area.value) };
  }
  const input = el("input", { ...common, type: "text", placeholder: hint(s.default), autocomplete: "off", spellcheck: "false" });
  return { node: input, read: () => (input.value.trim() === "" ? undefined : input.value.trim()) };
}

// A list of names: type one and press Enter or a comma; Backspace takes the last one back.
function namesEditor(common, name) {
  const names = [];
  const chips = el("span", { class: "mcp-chips" });
  const input = el("input", { ...common, class: "mcp-names-input", type: "text", placeholder: "Add a name", autocomplete: "off", spellcheck: "false" });
  function draw() {
    chips.replaceChildren(...names.map((value, index) => el("span", { class: "mcp-chip" }, value,
      el("button", { type: "button", class: "mcp-chip-x", "aria-label": `Remove ${value} from ${name}`,
        onclick: () => { names.splice(index, 1); draw(); input.focus(); } }, ICONS.cross()))));
  }
  function take() {
    for (const part of input.value.split(",")) {
      const value = part.trim();
      if (value && !names.includes(value)) names.push(value);
    }
    input.value = "";
    draw();
  }
  input.addEventListener("keydown", (event) => {
    if ((event.key === "Enter" || event.key === ",") && input.value.trim() !== "") {
      event.preventDefault();
      take();
    } else if (event.key === "," ) {
      event.preventDefault();
    } else if (event.key === "Backspace" && input.value === "" && names.length) {
      names.pop();
      draw();
    }
  });
  input.addEventListener("blur", take);
  input.addEventListener("paste", () => setTimeout(() => { if (input.value.includes(",")) take(); }));
  const box = el("div", { class: "mcp-names", onclick: (event) => { if (event.target === box) input.focus(); } }, chips, input);
  return { node: box, wide: true, read: () => { take(); return names.length ? [...names] : undefined; } };
}

// "Acme, Inc.", Bolt -> ["Acme, Inc.", "Bolt"]: commas split values, except inside
// double quotes, and "" inside quotes is one quote.
function splitValues(text) {
  const values = [];
  let current = "";
  let quoted = false;
  for (let i = 0; i < text.length; i += 1) {
    const char = text[i];
    if (char === '"' && quoted && text[i + 1] === '"') {
      current += '"';
      i += 1;
    } else if (char === '"') {
      quoted = !quoted;
    } else if (char === "," && !quoted) {
      values.push(current);
      current = "";
    } else {
      current += char;
    }
  }
  values.push(current);
  return values.map((value) => value.trim()).filter(Boolean);
}

// Filters: rows of a dimension or entity name and the values to keep.
function filtersEditor(id, helpId, name) {
  const rows = [];
  const list = el("div", { class: "mcp-filter-rows" });
  function number() {
    rows.forEach((row, index) => {
      row.name.setAttribute("aria-label", `Filter ${index + 1}: dimension or entity`);
      row.values.setAttribute("aria-label", `Filter ${index + 1}: values, comma separated`);
      row.remove.setAttribute("aria-label", `Remove filter ${index + 1}`);
    });
  }
  function add() {
    const row = {
      name: el("input", { class: "mcp-input mcp-filter-name", type: "text", placeholder: "Dimension, like brand__name", autocomplete: "off", spellcheck: "false" }),
      values: el("input", { class: "mcp-input mcp-filter-values", type: "text", placeholder: 'Values, comma separated ("A, B" keeps a comma)', autocomplete: "off", spellcheck: "false" }),
    };
    row.remove = el("button", { type: "button", class: "mcp-btn mcp-btn-square",
      onclick: () => { rows.splice(rows.indexOf(row), 1); row.node.remove(); number(); adder.focus(); } }, ICONS.cross());
    row.node = el("div", { class: "mcp-filter-row" }, row.name, row.values, row.remove);
    rows.push(row);
    list.append(row.node);
    number();
    return row;
  }
  const adder = el("button", { type: "button", class: "mcp-btn mcp-btn-quiet", onclick: () => add().name.focus() }, "+ Add a filter");
  const box = el("div", { class: "mcp-filters", role: "group", id, "aria-labelledby": `${id}-label`, ...(helpId ? { "aria-describedby": helpId } : {}) }, list, adder);
  return {
    node: box, wide: true,
    read: () => {
      const filters = {};
      for (const row of rows) {
        const key = row.name.value.trim();
        const values = splitValues(row.values.value);
        if (!key && !values.length) continue;
        if (!key) throw "A filter has values but no name.";
        filters[key] = [...(filters[key] || []), ...values.filter((value) => !(filters[key] || []).includes(value))];
      }
      return Object.keys(filters).length ? filters : undefined;
    },
  };
}

let forms = 0;

// buildFields(schema) -> {node, read()}: read() returns the arguments, or null after
// marking the fields that can't be sent.
function buildFields(schema) {
  const properties = (schema && schema.properties) || {};
  const required = new Set((schema && schema.required) || []);
  const prefix = `mcp-f${++forms}`;
  const fields = Object.entries(properties).map(([name, property], index) => {
    const { kind, s, word } = describe(property);
    const id = `${prefix}-${index}`;
    const help = property.description || s.description;
    const helpId = help ? `${id}-help` : null;
    const made = control(kind, s, id, helpId, name);
    const problem = el("span", { class: "mcp-field-error", role: "alert" });
    const label = el("label", { for: id, id: `${id}-label`, class: "mcp-label" }, el("span", { class: "mcp-label-name" }, name),
      ` · ${word}${required.has(name) ? ", required" : ""}`);
    if (required.has(name)) for (const target of made.node.matches("input, select, textarea") ? [made.node] : []) target.setAttribute("aria-required", "true");
    const node = el("div", { class: `mcp-field${made.wide ? " mcp-field-wide" : ""}${made.inline ? " mcp-field-inline" : ""}` },
      made.inline ? el("div", { class: "mcp-check-row" }, made.node, label) : [label, made.node],
      help ? el("span", { class: "mcp-help", id: helpId }, help) : null,
      problem);
    return { name, made, problem, node };
  });
  return {
    node: fields.length ? el("div", { class: "mcp-fields" }, fields.map((field) => field.node)) : el("p", { class: "mcp-note" }, "This tool takes no arguments."),
    read() {
      const values = {};
      let first = null;
      for (const field of fields) {
        field.problem.textContent = "";
        try {
          const value = field.made.read();
          if (value !== undefined) values[field.name] = value;
        } catch (sentence) {
          field.problem.textContent = String(sentence);
          first = first || field;
        }
      }
      if (first) {
        const target = first.node.querySelector("input, select, textarea");
        if (target) target.focus();
        return null;
      }
      return values;
    },
  };
}

// ---- the playground --------------------------------------------------------------------------

function storageKey(apiBase) {
  return `ml.mcp.calls:${apiBase}`;
}

function readKept(apiBase) {
  try {
    const kept = JSON.parse(localStorage.getItem(storageKey(apiBase)) || "[]");
    return Array.isArray(kept) ? kept.filter((call) => call && typeof call === "object").slice(0, KEPT) : [];
  } catch (_) {
    return [];
  }
}

function writeKept(apiBase, calls) {
  try {
    if (calls.length) localStorage.setItem(storageKey(apiBase), JSON.stringify(calls));
    else localStorage.removeItem(storageKey(apiBase));
  } catch (_) { /* no storage here: the list lasts as long as the page */ }
}

// Long arguments are kept cut, as the server's log keeps them: a string ending in "…".
function keepable(args) {
  const text = JSON.stringify(args);
  return text.length > 2000 ? `${text.slice(0, 2000)}…` : args;
}

const shortArgs = (args) => (typeof args === "string" ? args : JSON.stringify(args ?? {}));

// A failed save is an answer too (saved: false), with the line that was wrong.
function savedProblem(structured) {
  if (!structured || structured.saved !== false) return null;
  const error = String(structured.error || "The dashboard wasn't saved.");
  const line = structured.line;
  if (line === null || line === undefined || new RegExp(`\\bline ${line}\\b`).test(error)) return error;
  return `line ${line}: ${error}`;
}

export function mountPlayground(root, options = {}) {
  const apiBase = (options.apiBase === undefined ? "/api" : String(options.apiBase)).replace(/\/+$/, "");
  const credentials = options.credentials || "same-origin";
  const serverLog = options.log && options.log.url ? options.log : null;
  const confirmSave = options.confirmSave || ((name) => `This writes dashboards/${name}.yml.`);
  const writeLabel = options.writeLabel || "writes";
  const controller = new AbortController();
  const { signal } = controller;
  const report = (error) => {
    if (!options.onError) return;
    try { options.onError({ status: error.status ?? 0, code: error.code ?? null, message: error.message }); } catch (_) { /* the host's problem */ }
  };
  const api = createApi({
    apiBase, headers: options.headers, credentials, onError: options.onError, unreachable: options.unreachable || UNREACHABLE,
  })(signal);

  const shadow = root.shadowRoot || root.attachShadow({ mode: "open" });
  const box = el("div", { class: "mcp-root" });
  shadow.replaceChildren(styled(box), box);

  let destroyed = false;
  let tools = [];
  let selected = null;
  const made = new Map(); // tool name -> its form, kept while another tool is shown
  let calls = serverLog ? [] : readKept(apiBase);
  let drawn = null; // what the call list last drew, so an unchanged list isn't redrawn
  let filter = "";
  const open = new Set(); // the expanded calls
  let logProblem = "";

  // -- the tool list, the form and the result

  const toolList = el("div", { class: "mcp-tools", role: "group", "aria-label": "Tools" }, el("p", { class: "mcp-note" }, "Loading the tools…"));
  const formBox = el("div", { class: "mcp-form-box" });
  const resultStatus = el("div", { class: "mcp-result-status", "aria-live": "polite", "aria-atomic": "true" });
  const resultTools = el("div", { class: "mcp-result-tools" });
  const resultBody = el("div", { class: "mcp-result-body" }, el("p", { class: "mcp-note" }, "Call a tool to see its result here."));
  const result = el("section", { class: "mcp-result", "aria-label": "Result", tabindex: "-1" },
    el("div", { class: "mcp-result-head" }, el("div", { class: "mcp-result-title" }, el("h3", {}, "Result"), resultStatus), resultTools),
    resultBody);

  const reads = (tool) => (tool.readOnly
    ? badge("plain", ICONS.eye(), "read-only")
    : badge("warn", ICONS.pencil(), writeLabel));

  function drawTools() {
    if (!tools.length) {
      toolList.replaceChildren(el("p", { class: "mcp-note" }, "The server has no tools."));
      return;
    }
    toolList.replaceChildren(...tools.map((tool) => el("button", {
      type: "button", class: "mcp-tool", "aria-pressed": String(tool === selected),
      onclick: () => {
        selected = tool;
        drawTools();
        drawForm();
        const pressed = toolList.querySelector('[aria-pressed="true"]');
        if (pressed) pressed.focus();
      },
    },
    el("span", { class: "mcp-tool-top" }, el("span", { class: "mcp-tool-name" }, tool.name), reads(tool)),
    el("span", { class: "mcp-tool-about" }, firstSentence(tool.description)))));
  }

  function makeForm(tool) {
    const fields = buildFields(tool.inputSchema);
    const call = el("button", { type: "submit", class: "mcp-btn mcp-btn-primary" }, `Call ${tool.name}`);
    const reset = el("button", {
      type: "button", class: "mcp-btn",
      onclick: () => {
        made.delete(tool.name);
        drawForm();
        const first = formBox.querySelector("input, select, textarea, button");
        if (first) first.focus();
      },
    }, "Reset");
    const actions = el("div", { class: "mcp-actions" }, call, reset);
    const confirm = el("div", { class: "mcp-confirm", role: "group", "aria-label": "Confirm the save" });
    confirm.hidden = true;
    const fieldset = el("fieldset", { class: "mcp-fieldset" }, fields.node); // disabled while a save is confirmed
    const state = { busy: false };

    function setBusy(busy) {
      state.busy = busy;
      call.disabled = busy;
      call.textContent = busy ? "Calling…" : `Call ${tool.name}`;
    }
    function ask(args) {
      const yes = el("button", { type: "button", class: "mcp-btn mcp-btn-primary", onclick: () => { done(); run(tool, args, setBusy); result.focus(); } }, "Save the dashboard");
      const no = el("button", { type: "button", class: "mcp-btn", onclick: () => { done(); call.focus(); } }, "Cancel");
      function done() {
        confirm.hidden = true;
        confirm.replaceChildren();
        actions.hidden = false;
        fieldset.disabled = false;
      }
      const name = typeof args.name === "string" && args.name ? args.name : "…";
      confirm.replaceChildren(el("p", { class: "mcp-confirm-text", role: "alert" }, String(confirmSave(name))),
        el("div", { class: "mcp-actions" }, yes, no));
      confirm.hidden = false;
      actions.hidden = true;
      fieldset.disabled = true;
      yes.focus();
    }
    const about = String(tool.description || "").trim();
    const short = firstSentence(about);
    const node = el("form", {
      class: "mcp-form", novalidate: "",
      onsubmit: (event) => {
        event.preventDefault();
        if (state.busy || !confirm.hidden) return;
        const args = fields.read();
        if (args === null) return;
        if (tool.name === SAVE) ask(args);
        else run(tool, args, setBusy);
      },
    },
    el("div", { class: "mcp-form-head" },
      el("div", { class: "mcp-form-title" }, el("h3", { class: "mcp-mono" }, tool.name), reads(tool)),
      el("p", { class: "mcp-note" }, short, " The form comes from the tool's own schema."),
      about && about !== short
        ? el("details", { class: "mcp-details" }, el("summary", {}, "The description Claude reads"), el("div", { class: "mcp-about" }, about))
        : null),
    fieldset, confirm, actions);
    return node;
  }

  function drawForm() {
    if (!selected) {
      formBox.replaceChildren();
      return;
    }
    if (!made.has(selected.name)) made.set(selected.name, makeForm(selected));
    formBox.replaceChildren(made.get(selected.name));
  }

  function tableOf(structured) {
    const columns = structured.columns;
    const rows = structured.rows;
    const numeric = columns.map((_, index) => rows.some((row) => typeof row[index] === "number")
      && rows.every((row) => row[index] === null || row[index] === undefined || typeof row[index] === "number"));
    const cell = (value, index) => {
      if (value === null || value === undefined) return el("td", { class: `mcp-empty${numeric[index] ? " mcp-num" : ""}` }, "–");
      if (typeof value === "number") return el("td", { class: "mcp-num" }, numberFormat.format(value));
      return el("td", {}, typeof value === "object" ? JSON.stringify(value) : String(value));
    };
    const range = structured.range;
    const facts = [plural(rows.length, "row"), structured.truncated ? "truncated: there are more rows, raise limit to see them" : "not truncated"];
    if (range && (range.label || range.start)) {
      const days = range.start && range.end ? `${shortDay(range.start)} – ${shortDay(range.end)}` : "";
      facts.push([range.label, days].filter(Boolean).join(", "));
    }
    const notes = Array.isArray(structured.notes) ? structured.notes : [];
    return el("div", { class: "mcp-view" },
      el("div", { class: "mcp-scroll", tabindex: "0", role: "group", "aria-label": "The rows" },
        el("table", { class: "mcp-table" },
          el("thead", {}, el("tr", {}, columns.map((column, index) => el("th", { scope: "col", class: numeric[index] ? "mcp-num" : "" }, String(column))))),
          el("tbody", {}, rows.length
            ? rows.map((row) => el("tr", {}, columns.map((_, index) => cell(row[index], index))))
            : el("tr", {}, el("td", { colspan: String(columns.length || 1), class: "mcp-empty" }, "No rows."))))),
      el("p", { class: "mcp-foot" }, facts.join(" · ")),
      notes.length ? el("ul", { class: "mcp-notes" }, notes.map((note) => el("li", {}, String(note)))) : null);
  }

  // answer: /mcp/call's body; failure: the ApiError when the call itself didn't go through.
  function judge(answer, failure) {
    const structured = answer ? answer.structured : null;
    const problem = failure ? failure.message : answer.isError ? String(answer.text || "The tool refused the call.") : savedProblem(structured);
    return { ok: problem === null, problem };
  }

  function showResult(tool, args, answer, failure) {
    const structured = answer ? answer.structured : null;
    const { ok, problem } = judge(answer, failure);
    resultStatus.replaceChildren(
      badge(ok ? "ok" : "error", ok ? "ok" : "error"),
      answer && answer.ms !== undefined && answer.ms !== null ? el("span", { class: "mcp-ms" }, `${answer.ms} ms`) : null,
      el("span", { class: "mcp-ms" }, el("span", { class: "mcp-mono" }, tool.name), tool.readOnly ? " · only reads" : ` · ${writeLabel}`));

    const json = structured !== null && structured !== undefined ? pretty(structured) : answer && !answer.isError && answer.text ? String(answer.text) : null;
    const jsonView = json === null ? null : codeBox(json, "mcp-pre-tall");
    const isTable = ok && structured && Array.isArray(structured.columns) && Array.isArray(structured.rows);
    const views = el("div", { class: "mcp-views" });
    const lead = [];
    if (!ok) lead.push(el("div", { class: "mcp-error", role: "alert" }, problem));
    else if (structured && structured.saved === true) {
      lead.push(el("p", { class: "mcp-saved" }, el("span", { class: "mcp-ok-ink" }, ICONS.check()),
        el("span", {}, "Saved ", code(String(structured.where || structured.name || "")),
          structured.version !== undefined && structured.version !== null ? ` · version ${structured.version}` : "",
          structured.replaced ? " · replaced the one that was there" : "")));
    }

    resultTools.replaceChildren();
    if (isTable) {
      const table = tableOf(structured);
      const tabs = ["Table", "JSON"].map((name) => el("button", { type: "button", role: "tab", class: "mcp-tab", onclick: () => pick(name) }, name));
      function pick(name) {
        tabs.forEach((tab) => tab.setAttribute("aria-selected", String(tab.textContent === name)));
        views.replaceChildren(name === "Table" ? table : jsonView);
      }
      pick("Table");
      resultTools.append(el("div", { class: "mcp-tabs", role: "tablist", "aria-label": "Show the result as" }, tabs));
    } else if (jsonView) {
      views.replaceChildren(jsonView);
    }
    if (json !== null) resultTools.append(copyButton(json, "Copy the result as JSON"));
    resultBody.replaceChildren(...lead, views,
      el("div", { class: "mcp-sent" }, el("div", { class: "mcp-small-label" }, "Arguments sent"), codeBox(pretty(args))));
    return { ok, problem };
  }

  let latest = 0;
  async function run(tool, args, setBusy) {
    const mine = ++latest;
    setBusy(true);
    resultStatus.replaceChildren(el("span", { class: "mcp-ms" }, `Calling ${tool.name}…`));
    const at = new Date().toISOString();
    let answer = null;
    let failure = null;
    try {
      answer = await api.post("/mcp/call", { tool: tool.name, arguments: args });
    } catch (error) {
      failure = error;
    }
    if (destroyed || (failure && failure.code === "aborted")) return;
    setBusy(false);
    // the newest call's answer is the one shown; an older one only joins the list
    const { ok, problem } = mine === latest ? showResult(tool, args, answer, failure) : judge(answer, failure);
    if (serverLog) {
      refresh();
      return;
    }
    const structured = answer ? answer.structured : null;
    calls = [{
      at, tool: tool.name, arguments: keepable(args), ok, error: ok ? null : problem, ms: answer ? answer.ms ?? null : null,
      rows: ok && structured && Array.isArray(structured.rows) ? structured.rows.length : null,
      note: ok && structured && structured.saved === true && structured.version !== undefined && structured.version !== null ? `Saved version ${structured.version}` : null,
    }, ...calls].slice(0, KEPT);
    writeKept(apiBase, calls);
    drawLog();
  }

  // -- the call list

  const limit = serverLog ? (/[?&]limit=(\d+)/.exec(serverLog.url) || [])[1] : null;
  const logRows = el("tbody", {});
  const logEmpty = el("p", { class: "mcp-log-empty" });
  const logFoot = el("p", { class: "mcp-foot" });
  const logError = el("p", { class: "mcp-error", role: "alert" });
  logError.hidden = true;
  const filterSelect = el("select", { id: "mcp-log-tool", class: "mcp-input", onchange: () => { filter = filterSelect.value; drawLog(true); } });
  const canClear = serverLog ? Boolean(serverLog.clear) : true;
  const clearButton = canClear ? el("button", { type: "button", class: "mcp-btn", onclick: clear }, "Clear") : null;
  const columns = serverLog ? ["Time", "Transport", "Client", "Tool", "Arguments", "Result", "ms"] : ["Time", "Tool", "Arguments", "Result", "ms"];
  const logTable = el("div", { class: "mcp-scroll", tabindex: "0", role: "group", "aria-label": "The calls" },
    el("table", { class: `mcp-table mcp-log-table${serverLog ? "" : " mcp-log-local"}` },
      el("thead", {}, el("tr", {},
        columns.map((name) => el("th", { scope: "col", class: name === "ms" ? "mcp-num" : "" }, name)),
        el("th", { scope: "col", class: "mcp-col-more" }, el("span", { class: "mcp-offscreen" }, "Details")))),
      logRows));
  const logCard = el("section", { class: "mcp-card mcp-log" },
    el("div", { class: "mcp-log-head" },
      el("div", {},
        el("div", { class: "mcp-log-title" }, el("h2", {}, serverLog ? "Live log" : "Your last calls"),
          serverLog ? el("span", { class: "mcp-live" }, el("span", { class: "mcp-dot mcp-dot-ok", "aria-hidden": "true" }), "Live") : null),
        el("p", { class: "mcp-note" }, serverLog
          ? `${limit ? `The last ${limit} calls` : "The latest calls"} from any client, newest first.`
          : `The last ${KEPT} calls from this page, kept in this browser.`)),
      el("div", { class: "mcp-log-controls" },
        el("div", { class: "mcp-field" }, el("label", { for: "mcp-log-tool", class: "mcp-label" }, "Tool"), filterSelect),
        clearButton)),
    logError, logTable, logEmpty, logFoot);

  const keyOf = (call) => [call.at, call.transport, call.client, call.tool, call.ms, shortArgs(call.arguments).length].join("|");

  function drawFilter() {
    const names = [...new Set([...tools.map((tool) => tool.name), ...calls.map((call) => String(call.tool))])];
    if (filter && !names.includes(filter)) names.push(filter);
    filterSelect.replaceChildren(el("option", { value: "" }, "All tools"), ...names.map((name) => el("option", { value: name }, name)));
    filterSelect.value = filter;
  }

  function outcome(call) {
    if (call.ok) {
      const extra = call.rows !== null && call.rows !== undefined ? plural(call.rows, "row") : call.note;
      return el("div", { class: "mcp-outcome" }, badge("ok", "ok"), extra ? el("span", { class: "mcp-ms" }, extra) : null);
    }
    return el("div", { class: "mcp-outcome mcp-outcome-error" }, badge("error", "error"), el("span", { class: "mcp-error-ink" }, String(call.error || "The call failed.")));
  }

  function details(call, span) {
    const cut = typeof call.arguments === "string";
    const facts = [call.ok ? "ok" : "error"];
    if (call.rows !== null && call.rows !== undefined) facts.push(plural(call.rows, "row"));
    if (call.ms !== null && call.ms !== undefined) facts.push(`${call.ms} ms`);
    const fact = (name, ...value) => el("div", {}, el("dt", {}, name), el("dd", {}, value));
    return el("tr", { class: "mcp-detail" }, el("td", { colspan: String(span) }, el("div", { class: "mcp-detail-box" },
      el("div", { class: "mcp-detail-args" },
        el("div", { class: "mcp-small-label" }, cut ? "Arguments (cut: they were too long to keep whole)" : "Full arguments"),
        codeBox(pretty(call.arguments ?? {}), "mcp-pre-card")),
      el("dl", { class: "mcp-detail-facts" },
        fact("At", el("span", { class: "mcp-mono" }, String(call.at || ""))),
        serverLog ? fact("Client", `${call.client || "No client name"} over ${call.transport || "an unknown transport"}`) : null,
        fact("Result", facts.join(" · ")),
        call.ok ? null : fact("Error", el("span", { class: "mcp-error-ink mcp-wrap" }, String(call.error || "The call failed.")))))));
  }

  function drawLog(force = false) {
    const shown = filter ? calls.filter((call) => call.tool === filter) : calls;
    const stamp = JSON.stringify([shown, [...open], filter, tools.length]);
    if (!force && stamp === drawn) return;
    drawn = stamp;
    drawFilter();
    const span = columns.length + 1;
    const rows = [];
    for (const call of shown) {
      const key = keyOf(call);
      const isOpen = open.has(key);
      rows.push(el("tr", { class: isOpen ? "mcp-open" : "" },
        el("td", { class: "mcp-mono mcp-nowrap mcp-c-time", title: String(call.at || "") }, clock(call.at)),
        serverLog ? el("td", { class: "mcp-mono mcp-c-transport" }, String(call.transport || "")) : null,
        serverLog ? el("td", { class: `${call.client ? "mcp-mono" : "mcp-empty"} mcp-c-client`, title: call.client ? "" : "No client name" }, call.client ? String(call.client) : "None") : null,
        el("td", { class: "mcp-mono mcp-strong mcp-c-tool" }, String(call.tool)),
        el("td", { class: "mcp-c-args" }, el("div", { class: "mcp-args mcp-mono" }, shortArgs(call.arguments))),
        el("td", { class: "mcp-c-result" }, outcome(call)),
        el("td", { class: "mcp-num mcp-c-ms" }, call.ms === null || call.ms === undefined ? "" : String(call.ms)),
        el("td", { class: "mcp-col-more" }, el("button", {
          type: "button", class: "mcp-more", "aria-expanded": String(isOpen), "data-key": key,
          "aria-label": `${isOpen ? "Hide" : "Show"} the full arguments of ${call.tool} at ${clock(call.at)}`,
          onclick: (event) => {
            if (isOpen) open.delete(key);
            else open.add(key);
            const at = [...logRows.querySelectorAll(".mcp-more")].indexOf(event.currentTarget);
            drawLog(true);
            const again = logRows.querySelectorAll(".mcp-more")[at];
            if (again) again.focus();
          },
        }, isOpen ? ICONS.down() : ICONS.right()))));
      if (isOpen) rows.push(details(call, span));
    }
    const focused = shadow.activeElement && logRows.contains(shadow.activeElement)
      ? shadow.activeElement.getAttribute("data-key") : null;
    logRows.replaceChildren(...rows);
    if (focused !== null) {
      const same = [...logRows.querySelectorAll(".mcp-more")].find((button) => button.getAttribute("data-key") === focused);
      if (same) same.focus();
    }
    logTable.hidden = !shown.length;
    logEmpty.hidden = Boolean(shown.length);
    logEmpty.textContent = calls.length
      ? `No calls to ${filter} in the list.`
      : serverLog ? "No calls yet. A call from Claude, or from the playground above, shows up here." : "No calls yet. Call a tool above and it shows up here.";
    const oldest = calls.length ? calls[calls.length - 1].at : null;
    logFoot.hidden = !calls.length;
    logFoot.textContent = calls.length
      ? `${plural(calls.length, "call")} since ${clock(oldest, false)}${filter ? ` · ${shown.length} shown` : ""}`
      : "";
    if (clearButton) clearButton.disabled = !calls.length;
  }

  function logFailed(error) {
    const first = !logProblem;
    logProblem = error.message;
    logError.textContent = logProblem;
    logError.hidden = false;
    if (first) report(error); // a list read every two seconds says so once, not every time
  }

  // GET or DELETE on the server's log, with the host's headers and credentials.
  async function logRequest(method, url) {
    const extra = typeof options.headers === "function" ? options.headers() : options.headers || {};
    let response;
    let data = null;
    try {
      response = await fetch(url, { method, credentials, signal, headers: { Accept: "application/json", ...extra } });
      data = await response.json().catch(() => null);
    } catch (_) {
      if (signal.aborted) return null;
      throw Object.assign(new Error(options.unreachable || UNREACHABLE), { status: 0, code: "unreachable" });
    }
    if (signal.aborted) return null;
    if (!response.ok || data === null) {
      throw Object.assign(new Error((data && data.error) || `The server answered ${response.status}.`), { status: response.status, code: (data && data.code) || null });
    }
    return data;
  }

  let reading = false;
  let again = false;
  let generation = 0; // a Clear starts a new one; reads from before it are dropped
  async function refresh() {
    if (destroyed || !serverLog) return;
    if (reading) {
      again = true;
      return;
    }
    reading = true;
    const asked = generation;
    try {
      const data = await logRequest("GET", serverLog.url);
      if (data && asked === generation) {
        calls = Array.isArray(data.calls) ? data.calls : [];
        logProblem = "";
        logError.hidden = true;
        for (const key of [...open]) if (!calls.some((call) => keyOf(call) === key)) open.delete(key);
        drawLog();
      }
    } catch (error) {
      logFailed(error);
    }
    reading = false;
    if (again) {
      again = false;
      refresh();
    }
  }

  async function clear() {
    if (!serverLog) {
      calls = [];
      open.clear();
      writeKept(apiBase, calls);
      drawLog();
      return;
    }
    clearButton.disabled = true;
    generation += 1;
    try {
      const data = await logRequest("DELETE", serverLog.url.split("?")[0]);
      if (data) {
        calls = [];
        open.clear();
        logProblem = "";
        logError.hidden = true;
        drawLog(true);
        refresh();
      }
    } catch (error) {
      logProblem = "";
      logFailed(error);
      clearButton.disabled = !calls.length;
    }
  }

  // -- together

  box.append(
    el("section", { class: "mcp-card mcp-play" },
      el("div", { class: "mcp-play-head" },
        el("h2", {}, "Tool playground"),
        el("p", { class: "mcp-note" }, "Calls go to the same server Claude uses, so checks and errors are the same.")),
      el("div", { class: "mcp-play-cols" }, toolList, formBox, result)),
    logCard);
  drawLog(true);

  function loadTools() {
    toolList.replaceChildren(el("p", { class: "mcp-note" }, "Loading the tools…"));
    api.get("/mcp/tools").then((answer) => {
      if (destroyed) return;
      tools = Array.isArray(answer.tools) ? answer.tools.filter((tool) => tool && typeof tool.name === "string") : [];
      selected = tools[0] || null;
      drawTools();
      drawForm();
      drawLog(true);
    }).catch((error) => {
      if (destroyed || error.code === "aborted") return;
      toolList.replaceChildren(el("p", { class: "mcp-error", role: "alert" }, error.message),
        el("button", { type: "button", class: "mcp-btn", onclick: loadTools }, "Try again"));
    });
  }
  loadTools();
  refresh();

  return {
    refresh,
    destroy() {
      if (destroyed) return;
      destroyed = true;
      controller.abort();
      shadow.replaceChildren();
    },
  };
}
