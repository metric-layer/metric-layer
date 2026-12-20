// The MCP page: connect cards, the tool playground and the live log (contracts.md
// 2.6.3). Track P2-page writes it, with mcp.css. The top bar shows its MCP item,
// and /mcp opens it, only when the server serves MCP (features.mcp).

import { el } from "./dom.js";

export function renderMcpPage(root, ctx) {
  root.replaceChildren(el("p", { class: "muted" }, "The MCP page isn't built yet in this version of ml."));
}
