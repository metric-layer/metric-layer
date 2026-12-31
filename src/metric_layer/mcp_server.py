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
import math
import os
import sys
import threading
import time
import traceback
import typing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from mcp import Client
from mcp.server import MCPServer
from mcp.server.mcpserver import Context
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import CallToolResult, Implementation, TextContent, ToolAnnotations
from pydantic import Field

from . import __version__, oscompat, tools
from .files import ProjectError
from .project import Project, find_project
from .workspace import SaveContext, Workspace

__all__ = ["CallRecord", "ToolResult", "ToolRunner", "activity_log", "clear_log", "find_for_mcp", "log_file",
           "make_server", "read_log", "run", "serve"]

READ = ToolAnnotations(read_only_hint=True, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=True, idempotent_hint=True, open_world_hint=False)
SERVER_FILLED = ("context",)  # parameters the server fills, never the client
QUESTION = "question"  # what make_server(ask_question=True) adds to every tool
QUESTION_SAYS = ("What the person asked, as one short sentence, for the admins of their organization, who see what its "
                 "metrics are used for. Leave out anything private. Leave it empty when nobody asked.")
LOG_LIMIT = 1_000_000  # bytes in data/logs/mcp.jsonl before it rotates to mcp.jsonl.1
ARGUMENTS_LIMIT = 2048  # characters of a call's arguments kept in the log
ERROR_LIMIT = 1000  # characters of a call's error kept in the log
BUG = "Something went wrong in ml."  # what a client reads for a bug; the traceback goes to stderr
RUNNER = Implementation(name="ml", version=__version__)  # how ToolRunner's in-process calls name their client


@dataclass(frozen=True)
class CallRecord:
    """One tool call, for after_call (the activity log, the cloud's audit).
    `client` is the client's name when the SDK gives it, else the HTTP User-Agent.
    `question` is what the person asked, as the AI put it (make_server's ask_question)."""

    tool: str
    arguments: dict
    ok: bool
    error: str | None
    ms: int
    rows: int | None
    client: str | None = None
    question: str | None = None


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
    ask_question: bool = False,
) -> MCPServer:
    """An MCP server with every registered tool over `workspace`.

    before_call(tool, arguments) runs first, with the arguments as the client sent
    them, and raises ProjectError to refuse (a viewer saving); after_call(record)
    gets every call: refused ones, unknown tools and arguments that fail the
    tool's schema included. save_context() says who saves (default: source "mcp",
    no author). The hooks take no request object: a server reads its own request
    context inside them. ask_question adds an optional `question` to every tool, in which
    the AI says what the person asked: it goes to after_call and nowhere else, and
    `ml dev` and `ml mcp` never ask. A ProjectError, from a tool or before_call, reaches the
    client as its sentence; any other exception is a bug: the client reads
    "Something went wrong in ml." and the traceback goes to stderr, so no internal
    text (a query, a connection string) leaves the server. `instructions` defaults to tools.GUIDE, and like it ends
    with tools.DATA. Building one takes a few milliseconds, so build one per
    workspace (and per start: its HTTP session manager runs once).
    """
    from . import extensions

    extensions.load()  # the modules that register tools have run first (12.5.1 item 2)
    text = (instructions or tools.GUIDE).rstrip()
    if not text.endswith(tools.DATA):
        text = f"{text}\n\n{tools.DATA}"
    server = _Server(name, instructions=text + "\n", version=__version__, log_level="WARNING")
    server.before_call, server.after_call, server.ask_question = before_call, after_call, ask_question
    for entry in tools.REGISTRY.values():
        server.add_tool(
            _tool(entry, workspace, save_context, ask_question),
            name=entry.name,
            description=tools.description(entry.function),
            annotations=READ if entry.read_only else WRITE,
        )
    return server


class _Server(MCPServer):
    """MCPServer that hands every call to the hooks, before the SDK checks the
    arguments: so a refusal, an unknown tool or a bad argument is logged too, with
    the arguments as the client sent them."""

    before_call: Callable[[str, dict], None] | None = None
    after_call: Callable[[CallRecord], None] | None = None
    ask_question: bool = False

    async def call_tool(self, name: str, arguments: dict[str, Any], context: Context | None = None):
        started = time.perf_counter()
        raw = dict(arguments or {})
        question = raw.pop(QUESTION, None) if self.ask_question else None
        record: dict = {"ok": False, "error": None, "rows": None}
        try:
            if self.before_call is not None:
                try:
                    self.before_call(name, dict(raw))
                except ProjectError as error:
                    record["error"] = str(error)
                    return _error(str(error))
                except Exception:  # a hook's bug: its text may hold secrets, so it stays on stderr
                    traceback.print_exc(file=sys.stderr)
                    record["error"] = BUG
                    return _error(BUG)
            result = await super().call_tool(name, arguments, context)
            record.update(_outcome(result))
            return result
        except ToolError as error:  # an unknown tool, or arguments the tool's schema refuses
            record["error"] = str(error)
            raise
        except Exception:
            record["error"] = BUG
            raise
        finally:
            if self.after_call is not None:
                ms = round((time.perf_counter() - started) * 1000)
                try:
                    self.after_call(CallRecord(name, raw, record["ok"], record["error"], ms, record["rows"],
                                               _client(context), question if isinstance(question, str) else None))
                except Exception:  # a log that can't be written never fails the call
                    pass


def _outcome(result: object) -> dict:
    """ok, error and rows for a call's record, from its answer. A save that saved
    nothing (saved: false) is not ok."""
    structured = getattr(result, "structured_content", None)
    if getattr(result, "is_error", False):
        text = "".join(getattr(part, "text", "") for part in getattr(result, "content", []) or [])
        return {"ok": False, "error": text or "The call failed."}
    if isinstance(structured, dict) and structured.get("saved") is False:
        return {"ok": False, "error": structured.get("error")}
    rows = structured.get("rows") if isinstance(structured, dict) else None
    return {"ok": True, "error": None, "rows": len(rows) if isinstance(rows, list) else None}


def _error(message: str) -> CallToolResult:
    """The sentence itself as a tool error: raising ToolError would prefix "Error executing tool …"."""
    return CallToolResult(content=[TextContent(type="text", text=message)], is_error=True)


def _tool(entry: tools.RegisteredTool, workspace: Workspace, save_context, ask_question: bool = False):
    """The registered tool as the SDK calls it: the tool's own arguments by name.
    A parameter called `context` is the server's to fill, never the client's; with
    `ask_question` the client is also asked for `question`, which the tool never gets."""
    function = entry.function
    hints = typing.get_type_hints(function, include_extras=True)
    parameters = list(inspect.signature(function).parameters.values())[1:]  # after the workspace
    shown = [p.replace(annotation=hints.get(p.name, p.annotation)) for p in parameters if p.name not in SERVER_FILLED]
    filled = [p.name for p in parameters if p.name in SERVER_FILLED]
    if ask_question:
        shown.append(inspect.Parameter(QUESTION, inspect.Parameter.KEYWORD_ONLY, default=None,
                                       annotation=typing.Annotated[str | None, Field(description=QUESTION_SAYS)]))

    def call(**arguments: Any) -> CallToolResult:
        kwargs = dict(arguments)
        if ask_question:
            kwargs.pop(QUESTION, None)  # call_tool has handed it to after_call
        try:
            if "context" in filled:
                kwargs["context"] = save_context() if save_context is not None else SaveContext(source="mcp")
            value = function(workspace, **kwargs)
        except ProjectError as error:
            return _error(str(error))
        except Exception:  # a bug: the SDK would send its text to the client ("Error executing tool …")
            traceback.print_exc(file=sys.stderr)
            return _error(BUG)
        structured = value if isinstance(value, dict) else {"result": value}  # MCP's structured content is an object
        # Compact JSON for the model to read, and the same value as structured content.
        return CallToolResult(content=[TextContent(type="text", text=json.dumps(structured, default=str))],
                              structured_content=structured)

    call.__name__ = entry.name
    call.__doc__ = function.__doc__
    call.__signature__ = inspect.Signature(shown, return_annotation=CallToolResult)
    call.__annotations__ = {**{p.name: p.annotation for p in shown}, "return": CallToolResult}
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
        async with Client(self.server, client_info=RUNNER) as client:
            listed = await client.list_tools()
        return [{"name": t.name, "description": t.description or "", "input_schema": t.input_schema}
                for t in listed.tools]

    async def call(self, name: str, arguments: dict) -> ToolResult:
        async with Client(self.server, client_info=RUNNER) as client:
            try:
                result = await client.call_tool(name, arguments or {})
            except Exception as error:  # an unknown tool, or arguments the protocol refuses
                return ToolResult(True, str(error) or f"The call to {name} failed.", None)
        text = "".join(getattr(part, "text", "") for part in result.content)
        return ToolResult(bool(result.is_error), text, None if result.is_error else result.structured_content)


# ---- the activity log -----------------------------------------------------------------

_LOCKS: dict[Path, threading.Lock] = {}


# ---- the playground's bodies (D41.3): ml dev's /api/mcp/* and the cloud's Try the tools ---------


async def playground_tools(server: MCPServer) -> dict:
    """The body of GET /api/mcp/tools, without ml dev's `connect` (D41.2): each tool
    `server` lists, with its description, input schema and readOnly from its MCP
    annotation (readOnlyHint; a tool that doesn't say counts as writing)."""
    async with Client(server, client_info=RUNNER) as client:
        listed = await client.list_tools()
    return {"tools": [{"name": t.name, "description": t.description or "", "inputSchema": t.input_schema,
                       "readOnly": bool(t.annotations is not None and t.annotations.read_only_hint)}
                      for t in listed.tools]}


async def playground_call(server: MCPServer, body: object) -> dict:
    """The body of POST /api/mcp/call (D41.2): runs body's {"tool", "arguments"}
    through `server`, its hooks included, and answers {"isError", "structured",
    "text", "ms"}. A body of the wrong shape raises dashboard_api.BadRequest (a
    ProjectError: answer 400 with its sentence), and then nothing runs. ml dev and the
    cloud parse the request's JSON themselves and hand the result here."""
    from .dashboard_api import BadRequest, too_deep

    if too_deep(body):
        raise BadRequest("The body is nested too deeply.")
    if not isinstance(body, dict):
        raise BadRequest('The body is a JSON object, like {"tool": "list_metrics", "arguments": {}}.')
    tool, arguments = body.get("tool"), body.get("arguments", {})
    if not isinstance(tool, str) or not tool or _text(tool) != tool:  # a lone surrogate can't reach the server
        raise BadRequest('Name the tool, like {"tool": "list_metrics", "arguments": {}}.')
    if not isinstance(arguments, dict):
        raise BadRequest("arguments maps each argument's name to its value.")
    started = time.perf_counter()
    result = await ToolRunner(server).call(tool, arguments)
    ms = round((time.perf_counter() - started) * 1000)
    # a number strict JSON can't hold (inf) would make the JSON response itself fail
    return {"isError": result.is_error, "structured": _plain(result.structured), "text": _text(result.text), "ms": ms}


def log_file(project: Project) -> Path:
    """data/logs/mcp.jsonl: git-ignored, like everything in data/."""
    return project.data / "logs" / "mcp.jsonl"


def log_entry(record: CallRecord, transport: str) -> dict:
    """One call as the activity log keeps it: arguments cut to 2 KB (as text) and
    the error to 1,000 characters, so a line stays small whatever was sent; its
    text all encodable (_plain), wherever it goes: the file, a bundle's memory, the
    live log's events."""
    try:
        arguments: object = _plain(record.arguments)
        text = json.dumps(arguments, default=str, allow_nan=False)
    except (ValueError, RecursionError):  # too deep to write: keep the line, not the arguments
        arguments = text = "(arguments too deeply nested to log)"
    if len(text) > ARGUMENTS_LIMIT:
        arguments = text[: ARGUMENTS_LIMIT - 1] + "…"
    error = record.error
    if error is not None and len(error) > ERROR_LIMIT:
        error = error[: ERROR_LIMIT - 1] + "…"
    return _plain({"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "transport": transport,
                   "client": record.client, "tool": str(record.tool)[:100], "arguments": arguments,
                   "ok": record.ok, "error": error, "ms": record.ms, "rows": record.rows})


def _text(value: str) -> str:
    """Text a JSON response can carry: a lone surrogate ("\\ud800" is valid JSON) can't
    be written as UTF-8, so it becomes "?"."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError:
        return value.encode("utf-8", "replace").decode("utf-8")
    return value


def _plain(value: object) -> object:
    """A value strict JSON can hold: 1e400 parses to inf, which json.dumps writes as
    Infinity and a browser can't read back, so numbers like it are kept as text; and
    text a response can encode (_text)."""
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, str):
        return _text(value)
    if isinstance(value, dict):
        return {_text(str(k)): _plain(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_plain(v) for v in value]
    return value


def activity_log(project: Project, transport: str) -> Callable[[CallRecord], None]:
    """An after_call hook that appends one JSON line per call to log_file(project),
    rotating to mcp.jsonl.1 at 1 MB. transport is stdio, http or playground. ml mcp
    and ml dev may write at once: a lock file keeps their rotations apart."""
    path = log_file(project)
    lock = _LOCKS.setdefault(path, threading.Lock())

    def write(record: CallRecord) -> None:
        line = json.dumps(log_entry(record, transport), default=str) + "\n"
        with lock, oscompat.lock(path.with_name(path.name + ".lock"), timeout=2):
            try:
                if path.stat().st_size >= LOG_LIMIT:
                    oscompat.replace(path, path.with_name(path.name + ".1"))
            except FileNotFoundError:
                pass
            with open(path, "a", encoding="utf-8") as file:
                file.write(line)

    return write


def read_log(project: Project, limit: int = 100) -> list[dict]:
    """The last `limit` calls, newest first, from mcp.jsonl and then mcp.jsonl.1.
    A line that isn't a call (cut short, not JSON, not an object) is skipped, and
    a log that can't be read reads as empty."""
    path = log_file(project)
    found: list[dict] = []
    for part in (path, path.with_name(path.name + ".1")):
        try:
            data = part.read_bytes()
        except OSError:  # missing, a folder, no permission
            continue
        for line in reversed(data.decode("utf-8", errors="replace").splitlines()):
            try:
                entry = json.loads(line, parse_constant=str)  # an old line's Infinity reads as text
            except ValueError:
                continue
            if isinstance(entry, dict):
                found.append(_plain(entry))  # an older line's surrogate or Infinity stays sendable
                if len(found) >= limit:
                    return found
    return found


def clear_log(project: Project) -> None:
    path = log_file(project)
    with _LOCKS.setdefault(path, threading.Lock()):
        for part in (path, path.with_name(path.name + ".1")):
            try:
                part.unlink(missing_ok=True)
            except OSError as error:
                raise ProjectError(f"{part.name} can't be cleared: {error.strerror or error}.") from None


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


def start_lines(project: Project, target, env=None) -> list[str]:
    """What ml mcp says before it serves, for stderr: for a Snowflake target, 2.1's
    line (where the tools read, as whom, and where each setting came from; it reads
    variables only, never signs in), and whether the project is built yet."""
    from . import targets

    lines = []
    if target.type == targets.SNOWFLAKE:
        lines.append(f"ml mcp: {targets.describe(target, reader=True, env=env)}")
    if not target.manifest.exists():
        lines.append(f"ml mcp: {project.name} isn't built yet. Run `ml build`; until then the tools say so.")
    return lines


def serve(project: Project, target=None) -> None:
    """Runs until the client closes stdin. stdout carries the protocol, so
    anything for people goes to stderr."""
    target = target or project.target()
    for line in start_lines(project, target):
        print(line, file=sys.stderr)
    server = make_server(Workspace.for_project(project, target), after_call=activity_log(project, "stdio"))
    server.run("stdio")


def run(args) -> None:
    """`ml mcp [--project PATH] [--target NAME]`."""
    project = find_for_mcp(getattr(args, "project", None))
    serve(project, project.target(getattr(args, "target", None)))
