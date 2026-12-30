// How an AI tool is connected to this project's MCP server: its address, then the steps for the
// tool that is picked. One part for two places: ml dev's MCP page (mcp.js), and the cloud's, which
// mounts it with mountConnect() from wherever it loads this file. It imports only dom.js.
//
//   connectPart({url, name, signIn, local, stdio, status}) -> a node
//     url      the server's address, over HTTP
//     name     what the server is called in the tool ("ml")
//     signIn   whose account a person signs in with ("My Business"); null where there is no sign-in
//     signInFor  who the server lets sign in: the ids of the tools below, and "codex" apart from
//              "chatgpt"; the others use a service key. Left out: every tool may
//     clientIds  {cursor, gemini}: the client ID a person puts in the tool's settings to sign in,
//              for a tool that doesn't offer its own; from the server, when it wants one
//     local    the address is this computer's: a tool that runs on its maker's servers can't reach it
//     stdio    {command, args} that starts the server without ml dev, for a tool that runs commands
//     status   a line under the address: {text, ok}
//
// The steps follow each tool's own documentation. Where a tool can't reach the address, the page
// says so in place of steps.

import { el } from "./dom.js";

const CSS = new URL("./mcp.css", import.meta.url).href;
const PICKED = "ml:mcp-tool"; // the tool picked last, kept in this browser

function icon(...paths) {
  return el("svg:svg", { "aria-hidden": "true", width: 14, height: 14, viewBox: "0 0 14 14", class: "mcp-icon" },
    paths.map((d) => el("svg:path", { d, fill: "none", stroke: "currentColor", "stroke-width": "1.4", "stroke-linecap": "round", "stroke-linejoin": "round" })));
}
const COPY = () => icon("M6 4.5 H10.5 A1.5 1.5 0 0 1 12 6 V10.5 A1.5 1.5 0 0 1 10.5 12 H6 A1.5 1.5 0 0 1 4.5 10.5 V6 A1.5 1.5 0 0 1 6 4.5 Z", "M9.5 2 H3.5 A1.5 1.5 0 0 0 2 3.5 V9.5");
const DONE = () => icon("M3 7.5 L6 10.5 L11.5 4");

const say = (text) => el("strong", {}, text);
const mono = (text) => el("span", { class: "mcp-path" }, text);

// Something to copy whole: an address, a command, or a few lines for a settings file.
function copyBox(text, label) {
  const word = el("span", {}, "Copy");
  const mark = el("span", { class: "mcp-copy-mark" }, COPY());
  let timer = 0;
  const button = el("button", {
    type: "button", class: "mcp-copy", "aria-label": label,
    onclick: async () => {
      let done = true;
      try {
        await navigator.clipboard.writeText(text);
      } catch (_) {
        done = false;
        const range = document.createRange(); // the text is picked, so that a key copies it
        range.selectNodeContents(pre);
        const selection = window.getSelection();
        selection.removeAllRanges();
        selection.addRange(range);
      }
      word.textContent = done ? "Copied" : "Press Ctrl+C";
      mark.replaceChildren(done ? DONE() : COPY());
      clearTimeout(timer);
      timer = setTimeout(() => {
        word.textContent = "Copy";
        mark.replaceChildren(COPY());
      }, 1600);
    },
  }, mark, word);
  const pre = el("pre", { tabindex: "0" }, text);
  return el("div", { class: "mcp-copybox" }, pre, button);
}

// A path with a space in it is one word to a terminal.
const quoted = (text) => (/^[\w./:\\-]+$/.test(text) ? text : `"${text}"`);

// ---- the tools ----

const KEY = "mlk_…"; // where a service key goes

// A tool the server doesn't let sign in: with a service key in its settings, where it takes one.
function keyed(tool, { url, name }) {
  const says = ["An admin can let it sign in, on this page. Until then it uses a service key, which an admin makes here too."];
  const headers = { Authorization: `Bearer ${KEY}` };
  const json = (path, value) => ({ says: [...says, " Put it in ", mono(path), "."], code: JSON.stringify(value, null, 2), label: "Copy the settings" });
  const ways = {
    chatgpt: [
      { title: "Codex", says: [...says, " Keep it in the variable ", mono("METRIC_LAYER_KEY"), ", and add this to ", mono("~/.codex/config.toml"), "."],
        code: `[mcp_servers.${name}]\nurl = "${url}"\nbearer_token_env_var = "METRIC_LAYER_KEY"`, label: "Copy the settings" },
      { title: "ChatGPT app and web", note: "They connect by signing in, once an admin approves ChatGPT on this page." },
    ],
    cursor: [json("~/.cursor/mcp.json", { mcpServers: { [name]: { url, headers } } })],
    vscode: [json(".vscode/mcp.json", { servers: { [name]: { type: "http", url, headers } } })],
    gemini: [{ title: "Gemini CLI", ...json("~/.gemini/settings.json", { mcpServers: { [name]: { httpUrl: url, headers } } }) }],
    other: [{ says: ["Give it the address above, and a service key as the header ", mono(`Authorization: Bearer ${KEY}`), ". An admin makes the key on this page."] }],
  };
  return { ...tool, ways: ways[tool.id] || tool.ways };
}

function toolsFor(options) {
  const { signIn, signInFor = null } = options;
  if (!signIn || !signInFor) return everyTool(options);
  return everyTool(options).map((tool) => {
    const other = keyed(tool, options);
    if (tool.id !== "chatgpt") return signInFor.includes(tool.id) ? tool : other;
    // Codex and ChatGPT are let in one by one. What signs in comes first: the first way is the open one.
    const [codex, ...chatgpt] = tool.ways;
    const ways = [[codex, signInFor.includes("codex")], ...chatgpt.map((way) => [way, signInFor.includes("chatgpt")])];
    const left = [signInFor.includes("codex") ? null : other.ways[0], signInFor.includes("chatgpt") ? null : other.ways[1]];
    return { ...tool, ways: [...ways.filter(([, may]) => may).map(([way]) => way), ...left.filter(Boolean)] };
  });
}

function everyTool({ url, name, signIn, local, stdio, clientIds = {} }) {
  const account = signIn ? `Sign in with your ${signIn} account and approve it.` : null;
  const command = (text) => ({ code: text, label: "Copy the command" });
  const file = (value) => ({ code: JSON.stringify(value, null, 2), label: "Copy the settings" });
  const steps = (...list) => ({ steps: list.filter(Boolean) });
  const away = (what) => ({ note: `${what} is reached from its maker's servers, which can't reach this computer. It works with a project on Metric Layer Cloud.` });
  return [
    { id: "claude", label: "Claude", ways: [
      { title: "Claude Code", says: "Run this in a terminal.", ...command(`claude mcp add --transport http ${name} ${url}`),
        after: signIn ? ["Then type ", mono("/mcp"), ` in Claude Code to sign in with your ${signIn} account.`] : null },
      local
        ? !stdio ? { title: "Claude desktop app and claude.ai", ...away("A connector") } : { title: "Claude desktop app", says: ["Add this in ", say("Settings › Developer › Edit Config"), ", then restart the app."], ...file({ mcpServers: { [name]: stdio } }) }
        : { title: "Claude desktop app and claude.ai", ...steps(["Open ", say("Settings › Connectors"), " and choose ", say("Add custom connector"), "."], "Paste the address above.", account) },
    ] },
    { id: "chatgpt", label: "ChatGPT", ways: [
      { title: "Codex", says: "Run this in a terminal.", ...command(`codex mcp add ${name} --url ${url}`),
        after: signIn ? ["If it doesn't open the sign-in by itself, run ", mono(`codex mcp login ${name}`), "."] : null },
      { title: "ChatGPT desktop app", ...steps(["Open ", say("Settings › MCP servers"), " and choose ", say("Add server"), "."], ["Pick ", say("Streamable HTTP"), " and paste the address above."], ["Save, then ", say("Restart"), "."], account) },
      local ? { title: "ChatGPT on the web", ...away("ChatGPT on the web") }
        : { title: "ChatGPT on the web", ...steps(["Open ", say("Plugins"), ", press +, and choose ", say("Add custom MCP server"), "."], "Paste the address above.", account), after: "It depends on your plan, and an admin of your workspace may have to add it." },
    ] },
    { id: "cursor", label: "Cursor", ways: [
      { says: ["Add this to ", mono("~/.cursor/mcp.json"), "."], ...file({ mcpServers: { [name]: { url, ...(clientIds.cursor ? { auth: { CLIENT_ID: clientIds.cursor } } : {}) } } }), after: account },
    ] },
    { id: "vscode", label: "VS Code", ways: [
      { ...steps(["Open the Command Palette and run ", say("MCP: Add Server"), "."], ["Choose ", say("HTTP"), " and paste the address above."], ["Name it ", mono(name), "."], account) },
    ] },
    { id: "gemini", label: "Gemini", ways: [
      clientIds.gemini
        ? { title: "Gemini CLI", says: ["Add this to ", mono("~/.gemini/settings.json"), "."], ...file({ mcpServers: { [name]: { httpUrl: url, oauth: { enabled: true, clientId: clientIds.gemini } } } }),
          after: ["Then type ", mono(`/mcp auth ${name}`), " in Gemini CLI, say yes to continue, and finish in the browser."] }
        : { title: "Gemini CLI", says: "Run this in a terminal.", ...command(`gemini mcp add --transport http ${name} ${url}`), after: account },
    ] },
    { id: "other", label: "Other", ways: [
      { says: ["Any tool that speaks MCP over HTTP needs only the address above.", signIn ? ` ${account}` : ""] },
      stdio && { title: "A tool that starts the server itself", says: "Give it this command. It works without ml dev running.", ...command([stdio.command, ...stdio.args].map(quoted).join(" ")) },
    ] },
  ];
}

// The first way is open; another way into the same tool is a line that opens.
function wayPart(way, at) {
  const inside = [
    way.says ? el("p", { class: "mcp-says" }, way.says) : null,
    way.steps ? el("ol", { class: "mcp-steps" }, way.steps.map((step) => el("li", {}, el("span", {}, step)))) : null,
    way.code ? copyBox(way.code, way.label) : null,
    way.note ? el("p", { class: "mcp-note" }, way.note) : null,
    way.after ? el("p", { class: "mcp-note" }, way.after) : null].filter(Boolean);
  if (at === 0) return el("div", { class: "mcp-way" }, way.title ? el("h3", {}, way.title) : null, inside);
  return el("details", { class: "mcp-another" }, el("summary", {}, icon("M5.5 3 L9.5 7 L5.5 11"), way.title), el("div", { class: "mcp-way" }, inside));
}

function remembered() {
  try { return localStorage.getItem(PICKED); } catch (_) { return null; }
}

export function connectPart(options) {
  const tools = toolsFor(options);
  let picked = tools.find((tool) => tool.id === remembered()) || tools[0];
  const body = el("div", { class: "mcp-ways" });
  const row = el("div", { class: "mcp-picks", role: "group", "aria-label": "Which AI tool to connect" });
  const draw = () => {
    for (const button of row.children) button.setAttribute("aria-pressed", String(button.dataset.tool === picked.id));
    body.replaceChildren(...picked.ways.filter(Boolean).map(wayPart));
  };
  row.append(...tools.map((tool) => el("button", {
    type: "button", class: "mcp-pick", "data-tool": tool.id,
    onclick: () => {
      picked = tool;
      try { localStorage.setItem(PICKED, tool.id); } catch (_) { /* private browsing: it is only not kept */ }
      draw();
    },
  }, tool.label)));
  draw();
  const { status } = options;
  return el("section", { class: "mcp-card mcp-connect", "aria-label": "Connect an AI tool" },
    el("div", { class: "mcp-address" }, copyBox(options.url, "Copy the address"),
      status ? el("p", { class: "mcp-note mcp-state" }, el("span", { class: `mcp-dot ${status.ok ? "mcp-dot-ok" : "mcp-dot-wait"}`, "aria-hidden": "true" }), status.text) : null),
    row, body);
}

// The part alone, in a host's page: `root` gets a shadow root of its own, with the styles. The
// host's design tokens (--card, --line, --ink, --muted, --accent…) are read through it.
export function mountConnect(root, options) {
  const shadow = root.shadowRoot || root.attachShadow({ mode: "open" });
  const box = el("div", { class: "mcp-root" });
  const link = el("link", { rel: "stylesheet", href: CSS });
  box.hidden = true;
  const show = () => { box.hidden = false; };
  link.addEventListener("load", show);
  link.addEventListener("error", show);
  shadow.replaceChildren(link, box);
  const draw = (now) => box.replaceChildren(connectPart(now));
  draw(options);
  return { update: draw, unmount: () => shadow.replaceChildren() };
}
