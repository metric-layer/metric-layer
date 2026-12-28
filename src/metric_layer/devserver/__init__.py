"""`ml dev`: serves the dashboards page, its API and the MCP endpoint on this
machine only, with uvicorn.

It starts even before the first build: the page says to run `ml build` and
updates when the build finishes. A busy port gets a message instead of a
traceback, and when that port is already ml dev for the same project, it says so.
Ctrl+C stops it as soon as uvicorn has (within 4 seconds, even with a query
still running), and at once when pressed twice.
"""

from __future__ import annotations

import argparse
import asyncio
import itertools
import json
import logging
import os
import signal
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path
from typing import Sequence

from ..project import Project, ProjectError, find_project

HOST = "127.0.0.1"
GRACE = 2  # seconds uvicorn gives open requests and streams when ml dev stops
CLEAN_UP = 2  # seconds after that for the parts' lifespans to end, before the process ends anyway


def run(args: argparse.Namespace) -> None:
    """`ml dev [PROJECT ...] [--port N] [--open] [--target NAME] [--bundle DIR] [--no-mcp]`."""
    before = _end_on_signal(None)  # Ctrl+C while ml dev loads (DuckDB's import can't take a KeyboardInterrupt)
    try:
        _run(args)
    finally:  # only reached without a signal: a failed start, or a test
        _put_back(before)


def _run(args: argparse.Namespace) -> None:
    paths = getattr(args, "projects", None) or getattr(args, "project", None) or []
    paths = [paths] if isinstance(paths, (str, Path)) else list(paths)
    bundle = getattr(args, "bundle", None)
    if bundle and paths:
        raise ProjectError("ml dev serves either a bundle or projects. Leave out one of them.")
    projects = None if bundle else [find_project(Path(p)) for p in paths] or [find_project()]
    serve(
        projects[0] if projects and len(projects) == 1 else projects,
        port=4000 if getattr(args, "port", None) is None else args.port,
        target=getattr(args, "target", None),
        open_browser=bool(getattr(args, "open", False)),
        bundle=Path(bundle) if bundle else None,
        mcp=not getattr(args, "no_mcp", False),
        ends_process=True,
    )


def serve(project: Project | Sequence[Project] | None, port: int = 4000, target: object | None = None,
          open_browser: bool = False, bundle: Path | None = None, mcp: bool = True, *,
          ends_process: bool = False) -> None:
    """Runs until Ctrl+C. `project` may be several projects; with `bundle`, it is
    None and the bundle is served locked, with no watcher and no Open the file.
    `target` is a target's name (resolved in each project) or a Target.

    `ends_process` is for `ml dev` itself (run, and server.py until cli.py calls
    run): Ctrl+C then ends the process as soon as uvicorn has stopped, within
    GRACE + CLEAN_UP seconds even with a query still running in a worker thread
    (Python would wait for it), and a second Ctrl+C ends it at once. Without it,
    serve() only returns (or raises KeyboardInterrupt) once uvicorn has stopped,
    and leaves the process and its signal handlers alone."""
    import uvicorn

    from ..workspace import Workspace
    from .app import create_app

    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ProjectError(f"{port} isn't a port. Use a number from 1 to 65535, like ml dev --port 4001.")
    if bundle is not None:
        workspaces, projects, targets = [Workspace.for_bundle(bundle)], [None], [None]
    else:
        projects = [project] if isinstance(project, Project) else list(project or [])
        if not projects:
            raise ProjectError("Name a project for ml dev to serve.")
        targets = [_target(p, target) for p in projects]
        workspaces = [Workspace.for_project(p, t) for p, t in zip(projects, targets)]

    sock = _bind(port, projects)
    try:
        app = create_app(workspaces, project=projects, port=port, mcp=mcp, watch=bundle is None, target=targets)
        config = uvicorn.Config(app, host=HOST, port=port, log_level="warning", access_log=False,
                                lifespan="on", timeout_graceful_shutdown=GRACE)
        server = _server(config, app, ends_process)
        stopped = threading.Event()
        threading.Thread(target=_when_started, args=(server, stopped, app, port, bundle, open_browser),
                         daemon=True).start()
        before: dict = {}
        if ends_process:
            threading.Thread(target=_end_after_signal, args=(server, stopped), daemon=True).start()
            before = _end_on_signal(server)
        quiet = _Quiet(app)
        logging.getLogger("uvicorn.error").addFilter(quiet)
        try:
            server.run(sockets=[sock])
        except SystemExit:  # how newer uvicorns end a failed start
            if server.started:
                raise
        finally:
            if server.stop_signal is None:  # no Ctrl+C: put everything back (after one, the process ends)
                stopped.set()
                _put_back(before)
            logging.getLogger("uvicorn.error").removeFilter(quiet)
        if app.state.startup_error is not None:
            raise app.state.startup_error
        if not server.started:
            raise ProjectError("ml dev couldn't start. The lines above say why.")
    finally:
        sock.close()


def _target(project: Project, target: object | None):
    """The Target to serve: a name from --target, resolved in the project (an
    unknown one is a ProjectError naming the targets), else its default."""
    return project.target(target) if isinstance(target, str) else target or project.target()


# ---- the port ------------------------------------------------------------------------------


def _bind(port: int, projects: list[Project | None]) -> socket.socket:
    """The socket ml dev will listen on, bound here so a busy port is a message,
    not a traceback. macOS lets 127.0.0.1 be bound while another program listens
    on every address or on ::1, and localhost would then reach that program, so
    first the port must not answer on either loopback address."""
    if in_use(port):
        _busy(port, projects)
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    try:
        sock.bind((HOST, port))
    except PermissionError:
        sock.close()
        raise ProjectError(f"Port {port} needs administrator rights. Try ml dev --port 4000.") from None
    except OSError:
        sock.close()
        _busy(port, projects)
    return sock


def _busy(port: int, projects: list[Project | None]):
    running = _running_here(port, projects)
    if running:
        raise ProjectError(f"ml dev is already running for {running} at http://localhost:{port}.")
    raise ProjectError(f"Port {port} is busy. Try ml dev --port {port + 1}.")


def in_use(port: int) -> bool:
    """Whether another program answers on the port, on either loopback address."""
    return _answers("127.0.0.1", port) or _answers("::1", port)


def _answers(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.5):
            return True
    except OSError:
        return False


def _running_here(port: int, projects: list[Project | None]) -> str | None:
    """The project's name, if the busy port is ml dev serving the same project."""
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # never through a proxy
    try:
        with direct.open(f"http://{HOST}:{port}/api/health", timeout=1) as response:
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


# ---- starting and stopping -------------------------------------------------------------------


def _server(config, app, ends_process: bool):
    """uvicorn's server, noting when Ctrl+C (or SIGTERM) asks it to stop: the
    app answers requests it cuts off with JSON, and with ends_process the
    watchdog ends the process GRACE + CLEAN_UP seconds later at the latest, and
    a second signal ends it at once, with the first one's exit code (130 for
    Ctrl+C). Without ends_process a second signal is uvicorn's: it stops
    waiting for requests and the lifespans' clean-up."""
    import uvicorn

    class Server(uvicorn.Server):
        stop_signal: int | None = None
        stop_at: float | None = None

        def __init__(self, config):
            super().__init__(config)
            self.presses = itertools.count()

        def handle_exit(self, sig, frame):
            # next() is one step, so a second signal handled inside this one can't count as first too.
            if next(self.presses) == 0:
                self.stop_signal = int(sig)
                self.stop_at = time.monotonic() + GRACE + CLEAN_UP
                app.state.stopping = True
            elif ends_process:
                _exit_now(128 + (self.stop_signal or int(sig)))
            super().handle_exit(sig, frame)

    return Server(config)


def _end_on_signal(server) -> dict:
    """Puts handlers that end the process at once under uvicorn's, and returns
    the ones they replace. uvicorn puts its own over them while it serves, gives
    them back when it has stopped and raises the signals it caught again: so a
    Ctrl+C ends ml dev as soon as uvicorn has stopped, and there is no moment
    when Python's handler (a KeyboardInterrupt traceback while Python waits for
    a worker thread) or asyncio's (a press that does nothing) has the signal."""
    if threading.current_thread() is not threading.main_thread():
        return {}

    def end(sig, frame):
        _exit_now(128 + ((server and server.stop_signal) or int(sig)))

    stops = (signal.SIGINT, signal.SIGTERM) + ((signal.SIGBREAK,) if hasattr(signal, "SIGBREAK") else ())  # Ctrl+Break: Windows
    return {sig: signal.signal(sig, end) for sig in stops}


def _put_back(handlers: dict) -> None:
    for sig, handler in handlers.items():
        if handler is not None:
            signal.signal(sig, handler)


def _end_after_signal(server, stopped: threading.Event) -> None:
    """The watchdog: ends the process GRACE + CLEAN_UP seconds after Ctrl+C,
    whatever is still running (a lifespan's clean-up that hangs)."""
    while not stopped.wait(0.1):
        if server.stop_at is not None and time.monotonic() >= server.stop_at:
            _exit_now(128 + server.stop_signal)


def _exit_now(code: int) -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.flush()
        except Exception:  # a closed pipe, or a write the signal interrupted, can't stop the exit
            pass
    os._exit(code)


class _Quiet(logging.Filter):
    """Leaves out of uvicorn's log what ml dev says better itself: the last line
    of a start that a ProjectError stopped (serve() raises the error; the app
    gives uvicorn no traceback for it), a traceback ml dev has printed already,
    and, once Ctrl+C has asked ml dev to stop, the requests it cut off."""

    def __init__(self, app):
        from .app import REPORTED

        super().__init__()
        self.app, self.reported = app, REPORTED

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        if self.app.state.startup_error is not None and message == "Application startup failed. Exiting.":
            return False
        error = record.exc_info[1] if record.exc_info else None
        if getattr(error, self.reported, False):
            return False
        if self.app.state.stopping:
            return not isinstance(error, asyncio.CancelledError) and "timeout graceful shutdown exceeded" not in message
        return True


def _when_started(server, stopped: threading.Event, app, port: int, bundle: Path | None, open_browser: bool) -> None:
    """Prints the start-up lines once the server listens, then opens the page."""
    while not server.started:
        if stopped.wait(0.02) or server.should_exit:
            return
    _print_start(app, port, bundle)
    if open_browser:
        webbrowser.open(f"http://localhost:{port}")


def _print_start(app, port: int, bundle: Path | None) -> None:
    from ..dashboard_api import is_built, older_build
    from .scheduler import environment_note, start_lines

    contexts = app.state.contexts
    url = f"http://localhost:{port}"
    names = ", ".join(ctx.name for ctx in contexts)
    labels = [f"bundle {bundle}" if bundle else _target_label(ctx) for ctx in contexts]
    same = len(set(labels)) == 1
    lines = ["", f"  ml dev · {names} ({labels[0]})" if same else f"  ml dev · {names}"]
    lines[-1] += environment_note(contexts)  # D24: " · environment production" for another environment's jobs
    for ctx in contexts:  # a Snowflake target: where it reads, as whom, and where each setting came from (2.1)
        target = ctx.served_target
        if target is not None and getattr(target, "type", None) == "snowflake":
            from ..targets import describe

            who = "" if len(contexts) == 1 else f"{ctx.name}: "
            lines.append(f"  {who}{describe(target, reader=True)}")
    lines.append("")
    if len(contexts) == 1:
        ctx = contexts[0]
        lines.append(f"  Dashboards  {url}")
        if ctx.features.get("mcp"):
            lines.append(f"  MCP         {url}/mcp")
            lines.append(f"              claude mcp add --transport http ml {url}/mcp")
    else:
        width = max(len(ctx.name) for ctx in contexts) + 2
        for ctx, label in zip(contexts, labels):
            where = "" if same else f"  ({label})"
            lines.append(f"  {ctx.name.ljust(width)}{url}{ctx.base}{where}")
    lines += start_lines(contexts)  # D24: the Schedules lines
    watched = [ctx for ctx in contexts if ctx.features.get("events")]
    if watched:  # a dbt Cloud project has dashboards/ only: no pipeline, predictions or ingestion (NEW-1.3)
        folders: list[str] = []
        for ctx in watched:
            own = ["dashboards/"] if getattr(ctx.workspace, "kind", None) == "dbt_cloud" else \
                ["your dbt project,", "dashboards/", "predictions/", "ingestion/"] if getattr(ctx.project, "adopted", False) \
                else ["dashboards/", "pipeline/", "predictions/", "ingestion/"]
            folders += [folder for folder in own if folder not in folders]
        lines.append(f"  Watching    {' '.join(folders)}")
    for ctx in contexts:
        if not is_built(ctx.workspace):
            who = "" if len(contexts) == 1 else f"{ctx.name}: "
            command = ctx.build_command or "ml build"
            if older_build(ctx.workspace):  # contracts.md 2.1
                lines.append(f"  {who}Built with an older ml. Run {command} once. The page updates when it finishes.")
            else:
                state = "Not synced yet" if getattr(ctx.workspace, "kind", None) == "dbt_cloud" else "Not built yet"
                lines.append(f"  {who}{state}. Run {command} in another terminal; the page updates when it finishes.")
    lines += ["", "  Ctrl+C stops.", ""]
    print("\n".join(lines), flush=True)


def _target_label(ctx) -> str:
    from ..dashboard_api import project_info

    try:
        return project_info(ctx.workspace, served_target=ctx.served_target)["target"]["label"]
    except Exception:
        return "local · duckdb"

