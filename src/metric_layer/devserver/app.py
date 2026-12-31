"""`ml dev`'s web app: the dashboards page, its JSON API and, while ml dev runs,
the MCP endpoint, for one project or several.

The API's routes come from dashboard_api.ROUTES, the table Metric Layer Cloud
serves too, so the two servers can't drift: a test checks that this app serves
every row and nothing else under /api. With one project the API is under /api
and the page at /. With several, each project's API is under /api/p/<name>, its
page under /p/<name> and its MCP endpoint at /p/<name>/mcp.

Other modules plug in without editing this file. Each of devserver/dashboards.py,
events.py, mcp.py, scheduler.py and react.py defines two hooks, called once per
project with its Context:
`routes(ctx)` returns Starlette routes (with full paths, from ctx.api and
ctx.base), and `lifespan(ctx)` returns an async context manager that runs while
the app does. A ProjectError from a lifespan's start (alone, or the only kind
of error in a task group's) is printed as is and ml dev doesn't start. On
Ctrl+C, uvicorn gives open requests and streams 2 seconds, then the lifespans
end; `ml dev` ends its process once they have (4 seconds after Ctrl+C at the
latest, whatever is still running), so a lifespan's clean-up has about 2
seconds and is the only clean-up: atexit handlers don't run. A row of ROUTES
that no module serves answers 501 until its owner writes it. `features` in
/api/project says which local-only rows are really served, so the page shows
only what works.

Every request passes the local-only guard (contracts.md 2.5.3) and gets an
X-Request-Id, which error bodies repeat as requestId.
"""

from __future__ import annotations

import asyncio
import importlib.util
import os
import secrets
import subprocess
import sys
import time
from collections import deque
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Sequence
from urllib.parse import quote

from starlette.applications import Starlette
from starlette.datastructures import Headers, MutableHeaders
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, PlainTextResponse, RedirectResponse, Response
from starlette.routing import BaseRoute, Match, Mount, Route
from starlette.websockets import WebSocketClose

from .. import dashboard_api, web
from ..dashboard_api import ROUTES, clip, error_body
from ..project import Project, ProjectError
from ..workspace import Workspace, project_files
from . import dashboards, events, mcp, react, scheduler

MODULES = (dashboards, events, mcp, scheduler, react)  # W-2, W-5: each serves its own routes and lifespan
# A module behind a switch is left out when the switch is off (ml dev --no-mcp).
SWITCHES = {events: "watch", mcp: "mcp"}

# The local-only rows of ROUTES behind each feature the page can show.
FEATURES = {"openFile": ("POST", "/open"), "events": ("GET", "/events"), "mcp": ("GET", "/mcp/tools"),
            "logs": ("GET", "/logs")}

INDEX = web.FOLDER / "index.html"
REPORTED = "_ml_reported"  # set on an error whose traceback ml dev has printed, so uvicorn doesn't print it again
STOPPED = "ml dev stopped before this finished. Start it again, then reload the page."


class Logbook:
    """What GET /api/logs gives (the old app's Download logs, F82): the last 500
    lines of ml dev's own log and the last 50 failed requests, kept in memory;
    nothing leaves the machine."""

    LINES, FAILED = 500, 50

    def __init__(self) -> None:
        self.lines: deque[str] = deque(maxlen=self.LINES)
        self.failed: deque[dict] = deque(maxlen=self.FAILED)

    def line(self, text: str) -> None:
        self.lines.append(text)

    def request(self, request: Request, status: int, body: dict) -> None:
        self.failed.append({
            "at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
            "requestId": request_id(request), "method": request.method, "path": request.url.path,
            "body": getattr(request.state, "json_body", None), "status": status, "response": body,
        })
        self.line(f"{time.strftime('%H:%M:%S')}  {request.method} {request.url.path}   {status} {body.get('code', '')}")


@dataclass
class Context:
    """One project the app serves, as the hooks see it."""

    workspace: Workspace
    project: Project | None  # None when ml dev serves a bundle
    name: str
    port: int
    api: str  # "/api", or "/api/p/<name>" when the app serves several projects
    base: str  # "", or "/p/<name>": the page's paths and the MCP endpoint live under it
    local: bool  # serve the local-only rows of ROUTES (events, open, MCP, logs)
    mcp: bool  # serve the MCP endpoint and its routes
    watch: bool  # watch the project's files and send /api/events
    features: dict[str, bool] = field(default_factory=dict)
    served_target: object | None = None  # the Target served (None: the project's default, or a bundle)
    build_command: str | None = None  # what builds it: "ml build", "ml build --target prod"; None for a bundle
    logbook: Logbook = field(default_factory=Logbook)  # GET /api/logs

    @property
    def mcp_path(self) -> str:
        return self.base + "/mcp"


def create_app(workspace: Workspace | Sequence[Workspace], *, project: Project | Sequence[Project | None] | None = None,
               port: int = 4000, local: bool = True, mcp: bool = True, watch: bool = True,
               target: object | Sequence[object | None] | None = None) -> Starlette:
    """The app for one workspace, or several (one per project). Each call builds
    fresh state, so every start and every test gets its own (the MCP session
    manager runs once per app). `local` off serves only what the cloud serves.
    `target` is the Target (or its name) each workspace serves."""
    dashboard_api.routes()  # every module that registers rows has run first (12.5.1 item 2)
    workspaces = [workspace] if isinstance(workspace, Workspace) else list(workspace)
    projects = list(project) if isinstance(project, (list, tuple)) else [project] * len(workspaces)
    targets = list(target) if isinstance(target, (list, tuple)) else [target] * len(workspaces)
    if not workspaces or len(projects) != len(workspaces) or len(targets) != len(workspaces):
        raise ValueError("Give one project (or None) and one target (or None) for each workspace.")
    several = len(workspaces) > 1
    contexts = []
    for ws, proj, tgt in zip(workspaces, projects, targets):
        name = ws.name or (proj.name if proj else "") or "ml"
        base = f"/p/{name}" if several else ""
        if isinstance(tgt, str):
            tgt = proj.target(tgt) if proj is not None else None
        contexts.append(Context(ws, proj, name, port, "/api" + base, base, local, mcp and local, watch and local,
                                served_target=tgt, build_command=_build_command(proj, tgt)))
    _check_names(contexts)

    routes: list[BaseRoute] = [Route("/api/health", _health(contexts), methods=["GET"])] if several else []
    for ctx in contexts:
        routes += _project_routes(ctx)
        routes += _page_routes(ctx)
    if several:
        first = quote(contexts[0].name, safe="")
        routes.append(Route("/", lambda request: RedirectResponse(f"/p/{first}/", status_code=307), methods=["GET"]))
    routes.append(Mount("/assets", app=_NoCache(web.static_app()), name="assets"))

    @asynccontextmanager
    async def lifespan(app: Starlette):
        started = False
        try:
            async with AsyncExitStack() as stack:
                for ctx in contexts:
                    for module in _modules(ctx):
                        await stack.enter_async_context(module.lifespan(ctx))
                started = True
                yield
        except BaseException as error:
            # What left the start, once the parts that had started have ended too: a
            # ProjectError, serve() prints without a traceback; a bug in a clean-up keeps its.
            if not started:
                app.state.startup_error = _only_project_errors(error)
            raise

    app = Starlette(
        routes=routes,
        lifespan=lifespan,
        # Outermost first: the request id, the guard, then the MCP page.
        middleware=[Middleware(_RequestId), Middleware(_LocalOnly, port=port), Middleware(_McpPage, contexts=contexts)],
        exception_handlers={HTTPException: _http_error, ProjectError: _project_error, Exception: _server_error},
    )
    app.state.contexts = contexts
    app.state.startup_error = None  # a ProjectError that stopped the start
    app.state.stopping = False  # set by serve() when Ctrl+C asks the server to stop
    return app


def _only_project_errors(error: BaseException) -> ProjectError | None:
    """The first ProjectError, if error is one or a group of nothing else (a
    task group's, like the MCP session manager's). A bug among them keeps its
    traceback."""
    found, pending = [], [error]
    while pending:
        item = pending.pop(0)
        if isinstance(item, BaseExceptionGroup):
            pending.extend(item.exceptions)
        elif isinstance(item, ProjectError):
            found.append(item)
        else:
            return None
    return found[0] if found else None


# ---- routes ------------------------------------------------------------------------------


def _project_routes(ctx: Context) -> list[BaseRoute]:
    """/health, the modules' routes, then a 501 for each row no module serves."""
    routes: list[BaseRoute] = [Route(ctx.api + "/health", _health([ctx]), methods=["GET"])]
    if ctx.local:
        routes += [Route(ctx.api + "/logs", _logs(ctx), methods=["GET"]),
                   Route(ctx.api + "/open", _open(ctx), methods=["POST"])]
    for module in _modules(ctx):
        routes += module.routes(ctx)
    served = {(method, route.path) for route in routes if isinstance(route, Route) for method in route.methods or ()}
    for row in ROUTES:
        if row.where == "local" and not ctx.local:
            continue
        if (row.method, ctx.api + row.path) not in served:
            routes.append(Route(ctx.api + row.path, _not_yet(row), methods=[row.method]))
    for feature, (method, path) in FEATURES.items():
        ctx.features[feature] = ctx.local and (method, ctx.api + path) in served
    # Green and red changes by whether up is good: on, by the user's answer to Q-EC1 (round 5).
    ctx.features["changeColors"] = True
    ctx.features["warehouse"] = True  # Developers > Warehouse; a host says for itself who sees it
    ctx.features["explore"] = importlib.util.find_spec("metric_layer.explore") is not None
    return routes


def _logs(ctx: Context):
    async def logs(request: Request) -> Response:
        target = (dashboard_api._build_info(ctx.workspace).get("target") or {}).get("label") \
            or (ctx.served_target.label if ctx.served_target is not None else "local · duckdb")
        body = {"mlVersion": dashboard_api.__version__, "project": ctx.name, "target": target,
                "generatedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "lines": list(ctx.logbook.lines), "failedRequests": list(ctx.logbook.failed)}
        return JSONResponse(body, headers={"Cache-Control": "no-store"})

    return logs


class OpenFailed(ProjectError):
    """No editor could open the file: 422 with its path, so the page offers Copy path."""

    def __init__(self, path: Path):
        super().__init__("Couldn't open an editor.")
        self.path = str(path)


def _open(ctx: Context):
    """POST /open {"dashboard": "growth"}, {"metric": "gross_adds"}, {"file": "catalog"},
    {"export": "kpis_weekly"} (the file its saved query is in) or {"made": "predicted_ltv"} (the
    Python file that predicts that metric): names go through the store, the metrics, the exports or
    the files the pages name, so no path from the browser is ever opened."""

    async def open_file(request: Request) -> Response:
        from starlette.concurrency import run_in_threadpool

        from .dashboards import _json_body

        try:
            body = await _json_body(request)
            path = await run_in_threadpool(_file_for, ctx, body)
            await run_in_threadpool(_editor, path)
        except Exception as error:  # noqa: BLE001 (the error table answers)
            return error_response(request, error)
        return JSONResponse({"opened": True, "path": str(path)}, headers={"Cache-Control": "no-store"})

    return open_file


def _file_for(ctx: Context, body: object) -> Path:
    if not isinstance(body, dict) or len(body) != 1 or set(body) - {"dashboard", "metric", "file", "made", "export"}:
        raise dashboard_api.BadRequest('Send {"dashboard": "growth"}, {"metric": "gross_adds"} or {"file": "catalog"}.')
    ws = ctx.workspace
    if "file" in body:
        files = project_files(ctx.project) if ctx.project is not None else {}
        path = files.get(body["file"]) if isinstance(body["file"], str) else None
        if path is None or not path.is_file():
            raise dashboard_api.NotFound(f"There is no {dashboard_api.clip(body['file'])} file here to open.")
        return path
    if "export" in body:
        from .. import exports

        found = next((each["file"] for each in exports.list_exports(ws)["exports"] if each["name"] == body["export"]), None)
        path = _on_disk(ctx.project, found) if found and ctx.project is not None else None
        if path is None or not path.is_file():
            raise dashboard_api.NotFound(f"There is no file here for the export {dashboard_api.clip(body['export'])}.")
        return path
    if "made" in body:
        from .. import catalog

        entry = catalog.load(ws).metric(body["made"]) if isinstance(body["made"], str) else None
        file = (entry or {}).get("madeBy")
        path = ctx.project.root / file if file and ctx.project is not None else None
        if path is None or not path.is_file():
            raise dashboard_api.NotFound(f"There is no Python file here that predicts {dashboard_api.clip(body['made'])}.")
        return path
    if "dashboard" in body:
        name = body["dashboard"]
        if not isinstance(name, str) or name not in ws.store.names():
            raise dashboard_api.NotFound(f"No dashboard named {dashboard_api.clip(name)}.")
        find = getattr(ws.store, "path", None)
        path = find(name) if callable(find) else None
        if path is None or getattr(ws.store, "read_only", False) or ws.store.info(name).origin != "file":
            raise ProjectError(f"{name} isn't a file here, so there's nothing to open.")
        return path
    name = body["metric"]
    engine = dashboard_api._engine(ws)
    if not isinstance(name, str) or name not in engine.metrics:
        raise dashboard_api.NotFound(f"No metric named {dashboard_api.clip(name)}.")
    if getattr(ws, "kind", None) == "dbt_cloud":
        raise ProjectError("This metric is defined in dbt Cloud.")
    file = engine.definition(name)["model"]["file"]
    if not file or ctx.project is None:
        raise ProjectError(f"ml can't tell which file defines {name}. Run ml build, then try again.")
    return _on_disk(ctx.project, file)


def _on_disk(project, file: str) -> Path:
    """A dbt file by the name the catalog gives it, pipeline/models/x.yml, where ml.yml's
    `pipeline:` puts it: with `ml init`, that is often the folder ml.yml is in."""
    if file.startswith("pipeline/"):
        return Path(project.pipeline) / file.removeprefix("pipeline/")
    return project.root / file


def _editor(path: Path) -> None:
    """macOS `open -t`, Linux `xdg-open`, Windows the file's own program."""
    if sys.platform == "darwin":
        command = ["open", "-t", str(path)]
    elif sys.platform.startswith("win"):
        try:
            os.startfile(str(path))  # type: ignore[attr-defined]  # noqa: S606
            return
        except OSError:
            raise OpenFailed(path) from None
    else:
        command = ["xdg-open", str(path)]
    try:
        finished = subprocess.run(command, capture_output=True, timeout=10, check=False)  # noqa: S603
    except (OSError, subprocess.SubprocessError):
        raise OpenFailed(path) from None
    if finished.returncode != 0:
        raise OpenFailed(path)


def _modules(ctx: Context) -> list:
    return [module for module in MODULES if module not in SWITCHES or getattr(ctx, SWITCHES[module])]


def _page_routes(ctx: Context) -> list[BaseRoute]:
    """The page's own paths answer with index.html; ml.js reads the path."""
    paths = ["/dashboards", "/dashboards/{name}", "/metrics", "/metrics/{name}"]
    roots = [ctx.base, ctx.base + "/"] if ctx.base else ["/"]
    return [Route(path, _index, methods=["GET"]) for path in roots + [ctx.base + p for p in paths]]


def _health(contexts: list[Context]):
    payload = {
        "ok": True,
        "app": "ml dev",
        "mlVersion": dashboard_api.__version__,
        "projects": [
            {"name": ctx.name, "root": str(ctx.project.root) if ctx.project else None, "api": ctx.api,
             "page": ctx.base or "/"}
            for ctx in contexts
        ],
    }

    async def health(request: Request) -> Response:
        return JSONResponse(payload, headers={"Cache-Control": "no-store"})

    return health


def _not_yet(row: dashboard_api.Route):
    message = f"{row.method} {row.path} isn't built yet in this branch."

    async def endpoint(request: Request) -> Response:
        return error_response(request, dashboard_api.NotImplementedYet(message))

    return endpoint


async def _index(request: Request) -> Response:
    return FileResponse(INDEX, media_type="text/html", headers={"Cache-Control": "no-cache"})


def _build_command(project: Project | None, target: object | None) -> str | None:
    """What builds what ml dev serves, from any terminal: plain ml build only for
    ml.yml's own target with no ML_TARGET set, else with --target; nothing for a
    bundle, which is built. Only names are compared: the default target isn't
    resolved, so ml dev --target local works even when the default can't be."""
    if project is None:
        return None
    chosen = os.environ.get("ML_TARGET")
    name = target.name if target is not None else (chosen or project.default_target)
    command = "ml dbt-cloud sync" if getattr(target, "type", None) == "dbt_cloud" else "ml build"
    if name == project.default_target and not chosen:
        return command
    return f"{command} --target {name}"


def _check_names(contexts: list[Context]) -> None:
    if len(contexts) < 2:
        return
    seen: set[str] = set()
    for ctx in contexts:
        if ctx.name in seen:
            raise ProjectError(f"Two projects are called {ctx.name}. Give one another name in its ml.yml.")
        if any(c in ctx.name for c in "/{}"):
            raise ProjectError(f"The project name {ctx.name!r} can't be part of a URL. Change it in its ml.yml.")
        seen.add(ctx.name)


# ---- errors ------------------------------------------------------------------------------


def request_id(request: Request) -> str | None:
    return request.scope.get("state", {}).get("request_id")


def error_response(request: Request, error: BaseException) -> JSONResponse:
    """The JSON body of the error table (dashboard_api.error_body). A bug in ml
    prints its traceback in the terminal, as ml dev always has. Each failed
    request is kept for GET /api/logs."""
    status, body = error_body(error)
    if status == 500:
        import traceback

        traceback.print_exception(error)
    body["requestId"] = request_id(request)
    _record(request, status, body)
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


def _record(request: Request, status: int, body: dict) -> None:
    contexts = getattr(request.app.state, "contexts", None) if "app" in request.scope else None
    path = request.url.path
    for ctx in sorted(contexts or [], key=lambda c: len(c.api), reverse=True):
        if path == ctx.api or path.startswith(ctx.api + "/"):
            ctx.logbook.request(request, status, body)
            return


def _page_on_reload(request: Request) -> bool:
    """A browser's reload or deep link to a path only the page's router knows
    (/explore, a page a plugin registered like /jobs or /models/fct_orders): the
    page answers, as it does for its listed paths, and ml.js reads the path. Only
    for a browser's navigation (Accept: text/html), never under /api or /assets,
    for a file's name, or for the MCP endpoint (its own middleware decides)."""
    if request.method not in ("GET", "HEAD") or "text/html" not in request.headers.get("accept", ""):
        return False
    path = request.url.path
    if path in ("/api", "/assets") or path.startswith(("/api/", "/assets/")):
        return False
    if "." in path.rstrip("/").rsplit("/", 1)[-1]:  # favicon.ico, robots.txt, a script: not a page
        return False
    contexts = getattr(request.app.state, "contexts", None) or []
    if any(path == ctx.mcp_path or path.startswith(ctx.mcp_path + "/") for ctx in contexts):
        return False
    if len(contexts) > 1:  # several projects: only under one of their pages
        return any(path.startswith(ctx.base + "/") for ctx in contexts)
    return True


async def _http_error(request: Request, error: HTTPException) -> Response:
    """No route (404) or the wrong method (405): JSON under /api, text elsewhere.
    A 404 that is a browser's reload of a page path gets the page (_page_on_reload)."""
    headers = dict(error.headers or {})
    if error.status_code == 404 and _page_on_reload(request):
        return FileResponse(INDEX, media_type="text/html", headers={"Cache-Control": "no-cache"})
    if not request.url.path.startswith("/api/"):
        text = {404: "Not found", 405: "Method not allowed"}.get(error.status_code, error.detail)
        return PlainTextResponse(text, status_code=error.status_code, headers=headers)
    path, method = request.url.path, request.method
    if error.status_code == 405:
        # Every route at this path, not only the first one Starlette found.
        methods = set()
        for route in request.app.routes:
            if isinstance(route, Route) and route.matches(request.scope)[0] != Match.NONE:
                methods |= set(route.methods or ())
        allowed = ", ".join(sorted(methods - {"HEAD"})) or headers.get("Allow", "")
        headers["Allow"] = ", ".join(sorted(methods)) or headers.get("Allow", "")
        body = {"error": f"{method} isn't allowed on {clip(path, 200)}. Use {allowed}.", "code": "method_not_allowed"}
    elif error.status_code == 404:
        body = {"error": f"Nothing at {method} {clip(path, 200)}.", "code": "not_found"}
    else:
        body = {"error": str(error.detail), "code": "bad_request"}
    body["requestId"] = request_id(request)
    headers["Cache-Control"] = "no-store"
    return JSONResponse(body, status_code=error.status_code, headers=headers)


async def _project_error(request: Request, error: ProjectError) -> Response:
    """A ProjectError a module's route lets out (a 404 from P1's or P2's code):
    the error table's answer, without a traceback in the terminal."""
    return error_response(request, error)


async def _server_error(request: Request, error: Exception) -> Response:
    """A bug in a module's route. Starlette raises the error again after this
    answer, for the server to log; ml dev has printed it already (REPORTED)."""
    response = error_response(request, error)
    try:
        setattr(error, REPORTED, True)
    except AttributeError:
        pass
    if request_id(request):
        response.headers["X-Request-Id"] = request_id(request)
    return response


# ---- middleware (plain ASGI, so streamed responses pass straight through) -----------------


def _json_response(status: int, body: dict, scope) -> Response:
    body["requestId"] = scope.get("state", {}).get("request_id")
    return JSONResponse(body, status_code=status, headers={"Cache-Control": "no-store"})


class _RequestId:
    """Gives every request an id, r-7f3a2c, sent back as X-Request-Id. An API
    request that Ctrl+C cuts off still gets a JSON answer, if none has started.
    When a ProjectError stops the start, uvicorn gets no traceback to print:
    serve() prints the error itself."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            async def send_plain(message):
                if message["type"] == "lifespan.startup.failed" and scope["app"].state.startup_error is not None:
                    message = {**message, "message": ""}
                await send(message)

            await self.app(scope, receive, send_plain)
            return
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        rid = "r-" + secrets.token_hex(3)
        scope.setdefault("state", {})["request_id"] = rid
        started = False

        async def send_with_id(message):
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                headers["X-Request-Id"] = rid
                # No other site may frame ml dev's pages (the F0-web review's SEC-2); its own
                # page may (Part 11's frame routes set their own policy and keep it).
                if "content-security-policy" not in headers:
                    headers["Content-Security-Policy"] = "frame-ancestors 'self'"
                    headers["X-Frame-Options"] = "SAMEORIGIN"
            await send(message)

        if not scope["path"].startswith("/api/"):
            await self.app(scope, receive, send_with_id)
            return
        # In a task of its own: when ml dev stops, this one ends at once, though a query in a worker
        # thread holds its own request until it is done (anyio does so since 4.17).
        work = asyncio.ensure_future(self.app(scope, receive, send_with_id))
        try:
            await asyncio.wait({work})
        except asyncio.CancelledError:
            work.cancel()
            if started or not scope["app"].state.stopping:
                await asyncio.wait({work})
            else:
                work.add_done_callback(lambda done: done.cancelled() or done.exception())  # nobody asks for it now
                response = _json_response(500, {"error": STOPPED, "code": "internal"}, scope)
                await response(scope, receive, send_with_id)
            raise
        work.result()


class _LocalOnly:
    """Stops other websites and DNS rebinding from reading data, opening files or
    saving dashboards: the Host must be this machine at this port (else 421), and
    a request that changes something must come without an Origin or from this
    page (else 403) and, when it has a body, send JSON (else 415). The MCP SDK
    makes the same checks on /mcp."""

    def __init__(self, app, port: int):
        self.app = app
        self.hosts = {f"localhost:{port}", f"127.0.0.1:{port}", f"[::1]:{port}"}
        if port == 80:  # browsers leave the default port out (the F0-web review's SEC-3)
            self.hosts |= {"localhost", "127.0.0.1", "[::1]"}
        self.origins = {f"http://{host}" for host in self.hosts}
        self.port = port

    async def __call__(self, scope, receive, send):
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        hosts = headers.getlist("host")
        host_ok = len(hosts) == 1 and hosts[0].lower() in self.hosts
        if scope["type"] == "websocket":  # nothing is served over WebSockets yet; the same rules when it is
            origin = headers.get("origin")
            if not host_ok or (origin is not None and origin.lower() not in self.origins):
                await WebSocketClose(code=1008)(scope, receive, send)
                return
            await self.app(scope, receive, send)
            return
        if not host_ok:
            response = _json_response(421, {"error": f"ml dev only answers requests for localhost:{self.port}.",
                                            "code": "wrong_host"}, scope)
            await response(scope, receive, send)
            return
        if scope["method"] not in ("GET", "HEAD"):
            origin = headers.get("origin")
            if origin is not None and origin.lower() not in self.origins:
                response = _json_response(403, {"error": "ml dev only takes changes from its own page.",
                                                "code": "wrong_origin"}, scope)
                await response(scope, receive, send)
                return
            if _has_body(headers) and not _is_json(headers.get("content-type")):
                response = _json_response(415, {"error": "Send JSON, with Content-Type: application/json.",
                                                "code": "not_json"}, scope)
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


def _has_body(headers: Headers) -> bool:
    if "transfer-encoding" in headers:
        return True
    try:
        return int(headers.get("content-length") or 0) > 0
    except ValueError:
        return True


def _is_json(content_type: str | None) -> bool:
    return (content_type or "").split(";")[0].strip().lower() == "application/json"


class _McpPage:
    """GET /mcp from a browser (Accept: text/html) gets the page, so the address
    people paste into Claude also opens the MCP page; anything else on /mcp is the
    MCP endpoint. Only while the MCP endpoint is served."""

    def __init__(self, app, contexts: list[Context]):
        self.app = app
        self.paths = {ctx.mcp_path: ctx for ctx in contexts}

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope["method"] in ("GET", "HEAD"):
            ctx = self.paths.get(scope["path"])
            if ctx is not None and ctx.features.get("mcp") and "text/html" in Headers(scope=scope).get("accept", ""):
                response = FileResponse(INDEX, media_type="text/html", headers={"Cache-Control": "no-cache"})
                await response(scope, receive, send)
                return
        await self.app(scope, receive, send)


class _NoCache:
    """The page's files change with an editable install: the browser asks again
    each time, and gets a 304 when nothing changed."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        async def send_no_cache(message):
            if message["type"] == "http.response.start":
                MutableHeaders(scope=message)["Cache-Control"] = "no-cache"
            await send(message)

        await self.app(scope, receive, send_no_cache)

