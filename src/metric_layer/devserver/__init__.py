"""`ml dev`: serves the dashboards page, its API and the MCP endpoint on this
machine only, with uvicorn.

It starts even before the first build: the page says to run `ml build` and
updates when the build finishes. A busy port gets a message instead of a
traceback, and when that port is already ml dev for the same project, it says so.
"""

from __future__ import annotations

import argparse
import json
import socket
import threading
import urllib.request
import webbrowser
from pathlib import Path
from typing import Sequence

from ..project import Project, ProjectError, find_project

HOST = "127.0.0.1"


def run(args: argparse.Namespace) -> None:
    """`ml dev [PROJECT ...] [--port N] [--open] [--target NAME] [--bundle DIR] [--no-mcp]`."""
    paths = getattr(args, "projects", None) or getattr(args, "project", None) or []
    paths = [paths] if isinstance(paths, (str, Path)) else list(paths)
    bundle = getattr(args, "bundle", None)
    if bundle and paths:
        raise ProjectError("ml dev serves either a bundle or projects. Leave out one of them.")
    projects = None if bundle else [find_project(Path(p)) for p in paths] or [find_project()]
    serve(
        projects[0] if projects and len(projects) == 1 else projects,
        port=getattr(args, "port", None) or 4000,
        target=getattr(args, "target", None),
        open_browser=bool(getattr(args, "open", False)),
        bundle=Path(bundle) if bundle else None,
        mcp=not getattr(args, "no_mcp", False),
    )


def serve(project: Project | Sequence[Project] | None, port: int = 4000, target: object | None = None,
          open_browser: bool = False, bundle: Path | None = None, mcp: bool = True) -> None:
    """Runs until Ctrl+C. `project` may be several projects; with `bundle`, it is
    None and the bundle is served locked, with no watcher and no Open the file."""
    import uvicorn

    from ..tools import Workspace
    from .app import create_app

    if target is not None:
        raise ProjectError("ml dev --target isn't built yet in this branch.")
    if bundle is not None:
        workspaces, projects = [Workspace.for_bundle(bundle)], [None]
    else:
        projects = [project] if isinstance(project, Project) else list(project or [])
        if not projects:
            raise ProjectError("Name a project for ml dev to serve.")
        workspaces = [Workspace.for_project(p) for p in projects]

    sock = _bind(port, projects)
    try:
        app = create_app(workspaces, project=projects, port=port, mcp=mcp, watch=bundle is None)
        _print_start(app, port, bundle)
        config = uvicorn.Config(app, host=HOST, port=port, log_level="warning", access_log=False,
                                lifespan="on", timeout_graceful_shutdown=2)
        server = uvicorn.Server(config)
        if open_browser:
            threading.Thread(target=_open_when_started, args=(server, f"http://localhost:{port}"), daemon=True).start()
        server.run(sockets=[sock])
    finally:
        sock.close()


def _bind(port: int, projects: list[Project | None]) -> socket.socket:
    """The listening socket, bound here so a busy port is a message, not a traceback."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((HOST, port))
    except OverflowError:
        sock.close()
        raise ProjectError(f"{port} isn't a port. Use a number from 1024 to 65535, like ml dev --port 4001.") from None
    except PermissionError:
        sock.close()
        raise ProjectError(f"Port {port} needs administrator rights. Try ml dev --port 4000.") from None
    except OSError as error:
        sock.close()
        running = _running_here(port, projects)
        if running:
            raise ProjectError(f"ml dev is already running for {running} at http://localhost:{port}.") from None
        raise ProjectError(f"Port {port} is busy. Try ml dev --port {port + 1}.") from error
    return sock


def _running_here(port: int, projects: list[Project | None]) -> str | None:
    """The project's name, if the busy port is ml dev serving the same project."""
    try:
        with urllib.request.urlopen(f"http://{HOST}:{port}/api/health", timeout=1) as response:
            health = json.load(response)
    except Exception:
        return None
    if not isinstance(health, dict) or health.get("app") != "ml dev":
        return None
    roots = {str(p.root) for p in projects if p is not None}
    for served in health.get("projects") or []:
        if isinstance(served, dict) and served.get("root") in roots:
            return str(served.get("name"))
    return None


def _print_start(app, port: int, bundle: Path | None) -> None:
    from ..dashboard_api import is_built

    contexts = app.state.contexts
    url = f"http://localhost:{port}"
    names = ", ".join(ctx.name for ctx in contexts)
    where = f"bundle {bundle}" if bundle else "local · duckdb"
    lines = ["", f"  ml dev · {names} ({where})", ""]
    if len(contexts) == 1:
        ctx = contexts[0]
        lines.append(f"  Dashboards  {url}")
        if ctx.features.get("mcp"):
            lines.append(f"  MCP         {url}/mcp")
            lines.append(f"              claude mcp add --transport http ml {url}/mcp")
    else:
        width = max(len(ctx.name) for ctx in contexts) + 2
        for ctx in contexts:
            lines.append(f"  {ctx.name.ljust(width)}{url}{ctx.base}")
    if any(ctx.features.get("events") for ctx in contexts):
        lines.append("  Watching    dashboards/ pipeline/ predictions/ ingestion/")
    for ctx in contexts:
        if not is_built(ctx.workspace):
            who = "" if len(contexts) == 1 else f"{ctx.name}: "
            lines.append(f"  {who}Not built yet. Run ml build in another terminal; the page updates when it finishes.")
    lines += ["", "  Ctrl+C stops.", ""]
    print("\n".join(lines), flush=True)


def _open_when_started(server, url: str) -> None:
    import time

    for _ in range(100):
        if server.started:
            webbrowser.open(url)
            return
        if server.should_exit:
            return
        time.sleep(0.1)
