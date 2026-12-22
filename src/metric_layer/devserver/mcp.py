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
import threading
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
from ..files import ProjectError
from ..mcp_server import ToolRunner, activity_log, clear_log, log_entry, log_file, make_server, read_log

if TYPE_CHECKING:
    from .app import Context

LOG_LIMIT = 1000  # calls GET /api/mcp/log returns at most
POLL = 0.5  # seconds between looks at mcp.jsonl, for the live log's events
SEND_AT_MOST = 100  # new lines sent as events per look; the page shows 100
_SERVERS: dict[int, object] = {}  # id(ctx) -> its HTTP server, for lifespan(ctx); dropped with ctx


class _MemoryLog:
    """A bundle's activity log: a bundle has no project folder to write to, so its
    calls stay in memory while ml dev runs, newest first."""

    def __init__(self, project: str):
        self.project = project
        self.calls: deque[dict] = deque(maxlen=LOG_LIMIT)

    def hook(self, transport: str):
        def write(record) -> None:
            entry = log_entry(record, transport)
            self.calls.appendleft(entry)
            _send(entry, self.project)

        return write


def _send(entry: dict, project: str) -> None:
    """The live log's event (2.6.3 item 4): one call, as the log keeps it, to the
    pages of the project it was made in (ml dev may serve several)."""
    from . import events

    try:
        events.publish("mcp-call", entry, project=project)
    except Exception:  # noqa: BLE001 - the live log never fails a call or stops the watcher
        pass


class _LogWatcher:
    """Sends each new line of mcp.jsonl as an `mcp-call` event. ml mcp in another
    process writes only to the file, so the file is what the page follows, for
    every transport. It starts at the file's end, sends whole lines only (a writer
    may be mid-line), and starts again at 0 when the file is rotated or cleared."""

    def __init__(self, path: Path, send, interval: float | None = None):
        self.path, self.send = path, send
        self.interval = POLL if interval is None else interval
        self.stopped = threading.Event()
        self.offset, self.inode = 0, None
        try:
            stat = path.stat()
            self.offset, self.inode = stat.st_size, stat.st_ino
        except OSError:  # not written yet
            pass
        self.thread = threading.Thread(target=self._run, name="ml-mcp-log", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.stopped.set()
        self.thread.join(timeout=2)

    def _run(self) -> None:
        while not self.stopped.wait(self.interval):
            try:
                self.check()
            except Exception:  # noqa: BLE001 - the live log never takes ml dev down
                pass

    def check(self) -> None:
        try:
            stat = self.path.stat()
        except OSError:  # cleared, or rotated and not written again yet
            self.offset, self.inode = 0, None
            return
        if stat.st_ino != self.inode or stat.st_size < self.offset:
            self.offset, self.inode = 0, stat.st_ino
        if stat.st_size <= self.offset:
            return
        with open(self.path, "rb") as file:
            file.seek(self.offset)
            data = file.read(stat.st_size - self.offset)
        end = data.rfind(b"\n") + 1
        self.offset += end
        for line in data[:end].decode("utf-8", errors="replace").splitlines()[-SEND_AT_MOST:]:
            try:
                entry = json.loads(line, parse_constant=str)
            except ValueError:
                continue
            if isinstance(entry, dict):
                self.send(entry)


def routes(ctx: Context) -> list[BaseRoute]:
    if not ctx.mcp:
        return []
    memory = _MemoryLog(ctx.name) if ctx.project is None else None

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
    watcher = None
    if ctx.mcp and ctx.watch and ctx.project is not None:  # the live log's events (2.6.3 item 4)
        watcher = _LogWatcher(log_file(ctx.project), lambda entry: _send(entry, ctx.name))
        watcher.start()
    try:
        server = _SERVERS.get(id(ctx))  # a second start of the same app fails loudly: its session manager ran
        if server is None:
            yield
            return
        async with server.session_manager.run():
            yield
    finally:
        if watcher is not None:
            watcher.stop()


# ---- the MCP page's routes ---------------------------------------------------------------


def _tools(ctx: Context, runner: ToolRunner):
    """GET /api/mcp/tools: the tools as the server lists them, and what the connect
    cards show, with this machine's real paths."""

    async def endpoint(request: Request) -> Response:
        listed = await runner.specs()
        registry = tools.REGISTRY
        found = [{"name": t["name"], "description": t["description"], "inputSchema": t["input_schema"],
                  "readOnly": registry[t["name"]].read_only if t["name"] in registry else False} for t in listed]
        return _json({"tools": found, "connect": connect(ctx), "status": status(ctx)})

    return endpoint


def connect(ctx: Context) -> dict:
    """The connect cards' facts: the HTTP address, this ml, the project folder and
    Claude Desktop's config (contracts.md 2.6.3)."""
    ml = _ml_path()
    folder = str(ctx.project.root) if ctx.project is not None else None
    desktop = {"mcpServers": {"ml": {"command": ml, "args": ["mcp", "--project", folder]}}} if ml and folder else None
    return {"httpUrl": f"http://localhost:{ctx.port}{ctx.mcp_path}", "mlPath": ml, "projectPath": folder,
            "desktopConfig": desktop, "platform": _platform(), "mcpJson": _declares_ml(ctx),
            "bundle": ctx.project is None}  # a bundle has no folder for ml mcp: HTTP only, while ml dev runs


def status(ctx: Context) -> dict:
    """The MCP page's status line (2.6.3 item 1): whether the tools have built
    metrics, when they were built, and how many metrics and dashboards they see."""
    from ..dashboard_api import project_info

    ws = ctx.workspace
    info = project_info(ws)
    metrics = None
    if info["built"]:
        try:
            metrics = sum(1 for m in ws.engine().metrics.values() if not (m.meta or {}).get("hidden"))
        except (ProjectError, ValueError, OSError):  # an older ml's build, or a manifest cut short: not built
            info["built"] = False
    return {"built": info["built"], "builtAt": info["builtAt"], "metrics": metrics,
            "dashboards": len(ws.store.names())}


def _declares_ml(ctx: Context) -> bool | None:
    """Whether the project's .mcp.json (ml setup writes it) declares the ml server,
    so the Claude Code card can say no command is needed; None for a bundle."""
    if ctx.project is None:
        return None
    try:
        declared = json.loads((ctx.project.root / ".mcp.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    servers = declared.get("mcpServers") if isinstance(declared, dict) else None
    return isinstance(servers, dict) and "ml" in servers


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
