"""The MCP endpoint while ml dev runs, at /mcp (/p/<name>/mcp with several
projects), and the MCP page's routes under /api/mcp/ (contracts.md 2.6.2, 2.6.3).

/mcp is the SDK's stateless Streamable HTTP endpoint with JSON responses, over the
same Workspace as the page, with no auth: app.py's local-only guard and the SDK's
own transport security both allow only this machine's Host and Origin. The page's
tool playground calls a second server built the same way, in process, so its
validation and errors are exactly what Claude gets. Every call, over HTTP or from
the playground, goes to the project's activity log (mcp_server.activity_log).

app.py calls the two hooks once per project: routes(ctx) builds the servers and
returns their routes, lifespan(ctx) runs the HTTP server's session manager (it
runs once, so each app gets fresh servers). Nothing is served unless ctx.mcp is
on (ml dev --no-mcp turns it off). GET /mcp from a browser gets the page (app.py),
so the address people paste into Claude also opens the MCP page.
"""

from __future__ import annotations

import json
import shutil
import sys
import time
import weakref
from collections import deque
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

from mcp.server.transport_security import TransportSecuritySettings
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import BaseRoute, Route

from .. import tools
from ..dashboard_api import BadRequest, clip, too_deep
from ..mcp_server import ToolRunner, activity_log, clear_log, log_entry, make_server, read_log

if TYPE_CHECKING:
    from .app import Context

LOG_LIMIT = 1000  # calls GET /api/mcp/log returns at most
_SERVERS: dict[int, object] = {}  # id(ctx) -> its HTTP server, for lifespan(ctx); dropped with ctx


class _MemoryLog:
    """A bundle's activity log: a bundle has no project folder to write to, so its
    calls stay in memory while ml dev runs, newest first."""

    def __init__(self):
        self.calls: deque[dict] = deque(maxlen=LOG_LIMIT)

    def hook(self, transport: str):
        return lambda record: self.calls.appendleft(log_entry(record, transport))


def routes(ctx: Context) -> list[BaseRoute]:
    if not ctx.mcp:
        return []
    memory = _MemoryLog() if ctx.project is None else None

    def log(transport: str):
        return memory.hook(transport) if memory is not None else activity_log(ctx.project, transport)

    http = make_server(ctx.workspace, after_call=log("http"))
    hosts = [f"127.0.0.1:{ctx.port}", f"localhost:{ctx.port}", f"[::1]:{ctx.port}"]
    endpoint = http.streamable_http_app(
        streamable_http_path=ctx.mcp_path, stateless_http=True, json_response=True,
        transport_security=TransportSecuritySettings(
            enable_dns_rebinding_protection=True, allowed_hosts=hosts,
            allowed_origins=[f"http://{host}" for host in hosts]),
    )
    _SERVERS[id(ctx)] = http
    weakref.finalize(ctx, _SERVERS.pop, id(ctx), None)
    playground = make_server(ctx.workspace, after_call=log("playground"))
    runner = ToolRunner(playground)
    return [
        *endpoint.routes,  # exactly ctx.mcp_path, with no trailing-slash redirect
        Route(ctx.api + "/mcp/tools", _tools(ctx, runner), methods=["GET"]),
        Route(ctx.api + "/mcp/call", _call(runner), methods=["POST"]),
        Route(ctx.api + "/mcp/log", _log(ctx, memory), methods=["GET", "DELETE"]),
    ]


@asynccontextmanager
async def lifespan(ctx: Context):
    server = _SERVERS.get(id(ctx))  # a second start of the same app fails loudly: its session manager ran
    if server is None:
        yield
        return
    async with server.session_manager.run():
        yield


# ---- the MCP page's routes ---------------------------------------------------------------


def _tools(ctx: Context, runner: ToolRunner):
    """GET /api/mcp/tools: the tools as the server lists them, and what the connect
    cards show, with this machine's real paths."""

    async def endpoint(request: Request) -> Response:
        listed = await runner.specs()
        registry = tools.REGISTRY
        found = [{"name": t["name"], "description": t["description"], "inputSchema": t["input_schema"],
                  "readOnly": registry[t["name"]].read_only if t["name"] in registry else False} for t in listed]
        return _json({"tools": found, "connect": connect(ctx)})

    return endpoint


def connect(ctx: Context) -> dict:
    """The connect cards' facts: the HTTP address, this ml, the project folder and
    Claude Desktop's config (contracts.md 2.6.3)."""
    ml = _ml_path()
    folder = str(ctx.project.root) if ctx.project is not None else None
    desktop = {"mcpServers": {"ml": {"command": ml, "args": ["mcp", "--project", folder]}}} if ml and folder else None
    return {"httpUrl": f"http://localhost:{ctx.port}{ctx.mcp_path}", "mlPath": ml, "projectPath": folder,
            "desktopConfig": desktop, "platform": _platform()}


def _call(runner: ToolRunner):
    """POST /api/mcp/call: {"tool", "arguments"} through the same server in process."""

    async def endpoint(request: Request) -> Response:
        body = await _body(request)
        tool, arguments = body.get("tool"), body.get("arguments", {})
        if not isinstance(tool, str) or not tool:
            raise BadRequest('Name the tool, like {"tool": "list_metrics", "arguments": {}}.')
        if not isinstance(arguments, dict):
            raise BadRequest("arguments maps each argument's name to its value.")
        started = time.perf_counter()
        result = await runner.call(tool, arguments)
        ms = round((time.perf_counter() - started) * 1000)
        return _json({"isError": result.is_error, "structured": result.structured, "text": result.text, "ms": ms})

    return endpoint


def _log(ctx: Context, memory: _MemoryLog | None):
    """GET /api/mcp/log?limit=100: the latest calls from any client, newest first.
    DELETE clears it."""

    async def endpoint(request: Request) -> Response:
        if request.method == "DELETE":
            if memory is not None:
                memory.calls.clear()
            else:
                clear_log(ctx.project)
            return _json({"cleared": True})
        raw = request.query_params.get("limit", "100")
        if not (raw.isascii() and raw.isdigit()) or not 1 <= int(raw) <= LOG_LIMIT:
            raise BadRequest(f"limit is a whole number from 1 to {LOG_LIMIT}, not {clip(raw)!r}.")
        calls = list(memory.calls)[: int(raw)] if memory is not None else read_log(ctx.project, int(raw))
        return _json({"calls": calls})

    return endpoint


async def _body(request: Request) -> dict:
    raw = await request.body()
    try:
        body = json.loads(raw) if raw.strip() else {}
    except ValueError:
        raise BadRequest("The body isn't JSON.") from None
    except RecursionError:
        raise BadRequest("The body is nested too deeply.") from None
    if too_deep(body):
        raise BadRequest("The body is nested too deeply.")
    if not isinstance(body, dict):
        raise BadRequest('The body is a JSON object, like {"tool": "list_metrics", "arguments": {}}.')
    return body


def _json(body: dict) -> Response:
    return JSONResponse(body, headers={"Cache-Control": "no-store"})


def _ml_path() -> str | None:
    """The ml this server runs as (Claude Desktop needs a full path), else the one on PATH."""
    started = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
    if started is not None and started.stem in ("ml", "metric-layer") and started.suffix in ("", ".exe") \
            and started.exists():  # ml.exe on Windows (U60 adds metric-layer)
        return str(started.absolute())
    from .. import oscompat

    beside = oscompat.executable("ml")  # the ml next to this Python: never MASM's ml.exe (D19.4)
    return str(beside) if beside.is_file() else shutil.which("ml")


def _platform() -> str:
    return "windows" if sys.platform.startswith("win") else "macos" if sys.platform == "darwin" else "linux"
