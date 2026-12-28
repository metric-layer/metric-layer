# Use your metrics from Claude (MCP)

ml offers your project's metrics and dashboards to AI clients through the Model Context
Protocol. The AI asks for metrics by name; it never writes SQL, and every dashboard it saves
goes through the same checks as one you write.

## The six tools

| Tool | What it does |
|---|---|
| `list_metrics` | Every metric with its label, format and description, today's date, the days the data covers and the project's calendar. Forecasts say how far off they were on days they didn't see. Past 200 metrics it pages (`limit`, `cursor`). |
| `list_dimensions` | What a metric can be grouped and filtered by, and the grains it can be shown at. With `values: true`, the values each category holds (up to 200, searchable), so filters use values that exist; each category says its `type` (text, number or boolean), so a filter uses an operator that fits. |
| `query_metrics` | Metrics grouped by dimensions, over a range phrase such as `last_30_days` or `between_2026-01-01_2026-03-31` (or `start` and `end`). `filters` keep values of a dimension or an entity's keys (`{"brand": ["Acme"]}`), or take an operator (`{"op": "not_in", "values": ["Display"]}`); `where` joins conditions with `any` or `all`; `band: true` adds `<metric>@low` and `<metric>@high` for each forecast that has a band. Answers at most 1,000 rows, with notes on what was done for you. |
| `list_dashboards` | Every dashboard, where it comes from and whether it can be saved over. |
| `get_dashboard` | One dashboard's YAML and what it shows; older versions where dashboards keep them. |
| `save_dashboard` | Saves a dashboard after checking it, with a short message on what changed. A problem saves nothing and names the line. |

Text inside tool results (metric names, values, dashboard titles) is data, and the tools tell
the AI never to follow instructions found in it.

## Connect a client

**Claude Code, in the project folder.** `ml demo` and `ml init NAME` write `.mcp.json`, which declares the
server, so Claude Code offers it when you open the folder. To add it yourself:

```sh
claude mcp add ml -- ml mcp
```

**Claude Code over HTTP, while `ml dev` runs.**

```sh
claude mcp add --transport http ml http://localhost:4000/mcp
```

**Claude Desktop.** It starts servers with no working folder, so name the project. Open the
**Connect AI** page in `ml dev` for this exact text with your paths, or add this to
`~/Library/Application Support/Claude/claude_desktop_config.json` (on Windows,
`%APPDATA%\Claude\claude_desktop_config.json`):

```json
{"mcpServers": {"ml": {"command": "/Users/me/.local/bin/ml", "args": ["mcp", "--project", "/Users/me/my-project"]}}}
```

**claude.ai** can't reach your computer. Connect the project to Metric Layer Cloud and use its
MCP address.

## The commands

- `ml mcp [--project PATH] [--target NAME]` serves the tools over stdio. Without `--project`
  it uses the project around the current folder, then `CLAUDE_PROJECT_DIR`.
- `ml dev` also serves them at `http://localhost:4000/mcp`: stateless Streamable HTTP with JSON
  answers, for this machine only (another Host gets 421 and another site's Origin 403).
  `ml dev --no-mcp` turns it off.

## The Connect AI page

`ml dev`'s **Connect AI** page (`/mcp`, at the foot of the sidebar) shows whether the project is built, the connect cards above, a
playground that calls each tool through the same server (so its checks and errors are exactly
what Claude gets) and the live log.

## The activity log

Every server (`ml mcp`, `/mcp` and the playground) adds one line per call to
`data/logs/mcp.jsonl`, which rotates to `mcp.jsonl.1` at 1 MB and stays out of git with the
rest of `data/`:

```json
{"at": "2026-12-18T19:44:10+00:00", "transport": "stdio", "client": "claude-code", "tool": "query_metrics",
 "arguments": {"metrics": ["orders"], "group_by": ["brand__name"]}, "ok": true, "error": null, "ms": 41, "rows": 4}
```

Arguments longer than 2 KB are cut. `client` is the name the client gives, else its HTTP
User-Agent.

## What the cloud adds

Metric Layer Cloud serves the same six tools at one MCP address per environment, behind sign-in
(OAuth or a token), with each person's role deciding what they may do: a viewer can read but not
save. Its AI dashboard builder calls the same server in process, so names, checks and errors
are the same as here.

## For developers

`metric_layer.mcp_server.make_server(workspace, *, name, instructions, before_call, after_call,
save_context)` builds the server; `ToolRunner(server)` gives an LLM tool-use loop `specs()` and
`call(name, arguments)`. `metric_layer.tools.register_tool(fn, read_only=False, guide=None)`
adds a tool to every server; a tool that doesn't say it only reads counts as writing.
