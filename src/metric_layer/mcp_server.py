"""The tools of tools.py as an MCP server, for every place an AI uses them.

`ml mcp` serves it over stdio and `ml dev` over HTTP at /mcp and on its MCP page;
Metric Layer Cloud builds one per environment for its MCP endpoint, and its AI
dashboard builder calls the same server in process through ToolRunner. Names,
schemas, checks and errors are therefore the same everywhere (contracts.md 2.7.2,
2.7.3).

make_server builds each registered tool (tools.register_tool) from the tool's own
signature: its arguments after the workspace, with their annotations, are the
tool's input, and a `context` parameter is filled with who is saving. A
ProjectError, from a tool or from before_call, goes back to the client as a tool
error with its message, never as an HTTP status; anything else is a bug in ml, and
the SDK keeps its details out of the answer. Every server can write an activity
log (activity_log) with one line per call.
"""

from __future__ import annotations

import inspect
import json
import os
import sys
import threading
import time
import typing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from mcp import Client
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.types import CallToolResult, TextContent, ToolAnnotations

from . import __version__, tools
from .files import ProjectError
from .project import Project, find_project
from .workspace import SaveContext, Workspace

__all__ = ["CallRecord", "ToolResult", "ToolRunner", "activity_log", "clear_log", "find_for_mcp", "log_file",
           "make_server", "read_log", "run", "serve"]

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)
SERVER_FILLED = ("context",)  # parameters the server fills, never the client
LOG_LIMIT = 1_000_000  # bytes in data/logs/mcp.jsonl before it rotates to mcp.jsonl.1
ARGUMENTS_LIMIT = 2048  # characters of a call's arguments kept in the log


@dataclass(frozen=True)
class CallRecord:
    """One tool call, for after_call (the activity log, the cloud's audit).
    `client` is the client's name when the SDK gives it, else the HTTP User-Agent."""

    tool: str
    arguments: dict
    ok: bool
    error: str | None
    ms: int
    rows: int | None
    client: str | None = None


@dataclass(frozen=True)
class ToolResult:
    """A tool call's answer for an LLM tool-use loop."""

    is_error: bool
    text: str  # what the model reads: compact JSON or the error message
    structured: dict | None


def make_server(
    workspace: Workspace,
    *,
    name: str = "ml",
    instructions: str | None = None,
    before_call: Callable[[str, dict], None] | None = None,
    after_call: Callable[[CallRecord], None] | None = None,
    save_context: Callable[[], SaveContext] | None = None,
) -> MCPServer:
    """An MCP server with every registered tool over `workspace`.

    before_call(tool, arguments) runs first and raises ProjectError to refuse (a
    viewer saving); after_call(record) gets every call, refused ones included;
    save_context() says who saves (default: source "mcp", no author). The hooks
    take no request object: a server reads its own request context inside them.
    `instructions` defaults to tools.GUIDE. Building one takes a few milliseconds,
    so build one per workspace (and per start: its HTTP session manager runs once).
    """
    server = MCPServer(name, instructions=instructions or tools.GUIDE, version=__version__, log_level="WARNING")
    for entry in tools.REGISTRY.values():
        server.add_tool(
            _tool(entry, workspace, before_call, after_call, save_context),
            name=entry.name,
            description=tools.description(entry.function),
            annotations=READ if entry.read_only else WRITE,
        )
    return server


def _tool(entry: tools.RegisteredTool, workspace: Workspace, before_call, after_call, save_context):
    """The registered tool as the SDK calls it: the tool's arguments by name, and the
    request's Context for the client's name."""
    function = entry.function
    hints = typing.get_type_hints(function, include_extras=True)
    parameters = list(inspect.signature(function).parameters.values())[1:]  # after the workspace
    shown = [p.replace(annotation=hints.get(p.name, p.annotation)) for p in parameters if p.name not in SERVER_FILLED]
    filled = [p.name for p in parameters if p.name in SERVER_FILLED]

    def call(ctx: Context | None = None, **arguments: Any) -> CallToolResult:
        started = time.perf_counter()
        record: dict = {"ok": False, "error": None, "rows": None}
        try:
            if before_call is not None:
                before_call(entry.name, dict(arguments))
            kwargs = dict(arguments)
            if "context" in filled:
                kwargs["context"] = save_context() if save_context is not None else SaveContext(source="mcp")
            value = function(workspace, **kwargs)
            saved_not = isinstance(value, dict) and value.get("saved") is False
            record.update(ok=not saved_not, error=value.get("error") if saved_not else None,
                          rows=len(value["rows"]) if isinstance(value, dict) and isinstance(value.get("rows"), list) else None)
            # Compact JSON for the model to read, and the same value as structured content.
            return CallToolResult(content=[TextContent(type="text", text=json.dumps(value, default=str))],
                                  structured_content=value)
        except ProjectError as error:
            # The sentence itself, as a tool error: raising ToolError would prefix "Error executing tool …".
            record["error"] = str(error)
            return CallToolResult(content=[TextContent(type="text", text=str(error))], is_error=True)
        except Exception:
            record["error"] = "Something went wrong in ml."
            raise
        finally:
            if after_call is not None:
                ms = round((time.perf_counter() - started) * 1000)
                try:
                    after_call(CallRecord(entry.name, dict(arguments), record["ok"], record["error"], ms,
                                          record["rows"], _client(ctx)))
                except Exception:  # a log that can't be written never fails the call
                    pass

    call.__name__ = entry.name
    call.__doc__ = function.__doc__
    context = inspect.Parameter("ctx", inspect.Parameter.KEYWORD_ONLY, annotation=Context, default=None)
    call.__signature__ = inspect.Signature([*shown, context], return_annotation=CallToolResult)
    call.__annotations__ = {**{p.name: p.annotation for p in shown}, "ctx": Context, "return": CallToolResult}
    return call


def _client(ctx: Context | None) -> str | None:
    """The client's name from its initialize request, else the HTTP User-Agent."""
    if ctx is None:
        return None
    try:
        params = ctx.session.client_params
        info = getattr(params, "client_info", None) if params is not None else None
        if info is not None and info.name:
            return str(info.name)[:100]
    except Exception:
        pass
    try:
        headers = ctx.headers
    except Exception:
        headers = None
    agent = headers.get("user-agent") if headers else None
    return agent[:100] if agent else None


class ToolRunner:
    """The MCP server's tools for an LLM tool-use loop, through the SDK's in-process
    client: specs() for the Messages API's `tools`, call() for each tool_use block.
    Each call opens a short in-process session, so a runner needs no closing."""

    def __init__(self, server: MCPServer):
        self.server = server

    async def specs(self) -> list[dict]:
        """[{"name", "description", "input_schema"}]: the Messages API's tool format."""
        async with Client(self.server) as client:
            listed = await client.list_tools()
        return [{"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
                for t in listed.tools]

    async def call(self, name: str, arguments: dict) -> ToolResult:
        async with Client(self.server) as client:
            try:
                result = await client.call_tool(name, arguments or {})
            except Exception as error:  # an unknown tool, or arguments the protocol refuses
                return ToolResult(True, str(error) or f"The call to {name} failed.", None)
        text = "".join(getattr(part, "text", "") for part in result.content)
        return ToolResult(bool(result.is_error), text, None if result.is_error else result.structured_content)


# ---- the activity log -----------------------------------------------------------------

_LOCKS: dict[Path, threading.Lock] = {}


def log_file(project: Project) -> Path:
    """data/logs/mcp.jsonl: git-ignored, like everything in data/."""
    return project.data / "logs" / "mcp.jsonl"


def activity_log(project: Project, transport: str) -> Callable[[CallRecord], None]:
    """An after_call hook that appends one JSON line per call to log_file(project),
    rotating to mcp.jsonl.1 at 1 MB. transport is stdio, http or playground."""
    path = log_file(project)
    lock = _LOCKS.setdefault(path, threading.Lock())

    def write(record: CallRecord) -> None:
        arguments: object = record.arguments
        text = json.dumps(arguments, default=str)
        if len(text) > ARGUMENTS_LIMIT:
            arguments = text[: ARGUMENTS_LIMIT - 1] + "…"
        line = json.dumps({
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "transport": transport, "client": record.client, "tool": record.tool, "arguments": arguments,
            "ok": record.ok, "error": record.error, "ms": record.ms, "rows": record.rows,
        }, default=str)
        with lock:
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                if path.stat().st_size >= LOG_LIMIT:
                    os.replace(path, path.with_name(path.name + ".1"))
            except FileNotFoundError:
                pass
            with open(path, "a", encoding="utf-8") as file:
                file.write(line + "\n")

    return write


def read_log(project: Project, limit: int = 100) -> list[dict]:
    """The last `limit` calls, newest first, from mcp.jsonl and then mcp.jsonl.1."""
    path = log_file(project)
    found: list[dict] = []
    for part in (path, path.with_name(path.name + ".1")):
        try:
            lines = part.read_text(encoding="utf-8").splitlines()
        except (FileNotFoundError, UnicodeDecodeError):
            continue
        for line in reversed(lines):
            try:
                found.append(json.loads(line))
            except ValueError:
                continue
            if len(found) >= limit:
                return found
    return found


def clear_log(project: Project) -> None:
    path = log_file(project)
    with _LOCKS.setdefault(path, threading.Lock()):
        for part in (path, path.with_name(path.name + ".1")):
            part.unlink(missing_ok=True)


# ---- ml mcp -----------------------------------------------------------------------------


def find_for_mcp(folder: Path | str | None = None) -> Project:
    """The project named by --project (Claude Desktop starts servers with no working
    folder), else the one around the current folder, as for every command, else
    Claude Code's CLAUDE_PROJECT_DIR."""
    if folder:
        return find_project(Path(folder))
    try:
        return find_project()
    except ProjectError:
        folder = os.environ.get("CLAUDE_PROJECT_DIR")
        if not folder:
            raise
        return find_project(Path(folder))


def serve(project: Project, target=None) -> None:
    """Runs until the client closes stdin. stdout carries the protocol, so
    anything for people goes to stderr."""
    target = target or project.target()
    if not target.manifest.exists():
        print(f"ml mcp: {project.name} isn't built yet. Run `ml build`; until then the tools say so.", file=sys.stderr)
    server = make_server(Workspace.for_project(project, target), after_call=activity_log(project, "stdio"))
    server.run("stdio")


def run(args) -> None:
    """`ml mcp [--project PATH] [--target NAME]`."""
    project = find_for_mcp(getattr(args, "project", None))
    serve(project, project.target(getattr(args, "target", None)))
