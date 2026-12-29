"""The file watcher and GET /api/events, the stream that tells the page a
dashboard changed, a build finished or the pipeline needs one (contract 2.5.6).

A thread per project checks modification times every second (no new
dependency). It looks at the folders people edit, skips what ml and dbt write
(GENERATED_FOLDERS) except the files named below, and turns each change into a
line in the terminal and an event for the page:

    dashboards/*.yml         dashboard-changed   reloads that dashboard and the list
    pipeline/**              needs-build         "pipeline/ changed. Run ml build to apply."
    predictions/**           needs-build         the same, for predictions/
    ingestion/**             needs-build         "ingestion/ changed. Run ml ingest, then ml build."
    data/raw.duckdb          needs-build         "New data from ml ingest. Run ml build to use it."
    data/build.json          built               clears the banners and reloads everything
    data/targets/*/sync.json built               (dbt Cloud: synced)
    ml.yml                   needs-restart       "ml.yml changed. Restart ml dev to apply."
    jobs.yml                 (none)              the terminal only

Other modules add rules with `register_watch(glob, action)` (an action may
return an event name to send) and send their own events with
`publish(event, data)`. On connect the stream says `hello` with the build time
and any pending needs-build; the page reconnects on its own.

ml.yml's `formats:` and `catalog:` keys can move formats.yml and catalog.yml: then
the files they name are watched in their place, by the same rules, and never count
as a dashboard or a pipeline/ change (MOVABLE).

With ML_LIVE_CODE=1, which `make dev` sets for people working on ml itself, `hello`
also carries `code`, a mark of the pages ml serves (web/) and of this process. It is
sent again when a page changes, and the browser reloads when the mark is a new one.

Serves nothing unless ctx.watch is on (app.py only collects this module then).
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import os
import re
import threading
import time
import zlib
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.routing import BaseRoute, Route

if TYPE_CHECKING:
    from .app import Context

INTERVAL = 1.0  # seconds between checks
HEARTBEAT = 15.0  # seconds between keep-alive comments on an idle stream
LIVE_CODE = os.environ.get("ML_LIVE_CODE") == "1"  # scripts/live.py: ml's own code is being worked on
WEB = Path(__file__).resolve().parents[1] / "web"
# What ml and dbt write: never a reason to reload, except the files named in FILES.
GENERATED_FOLDERS = ("pipeline/target", "pipeline/logs", "pipeline/dbt_packages", "pipeline/models/predictions",
                     "pipeline/models/ingestion", "pipeline/models/plans", "pipeline/macros/ml", "data")
WATCHED_FOLDERS = ("dashboards", "pipeline", "predictions", "ingestion")
WATCHED_FILES = ("ml.yml", "jobs.yml", "formats.yml", "catalog.yml", "data/raw.duckdb", "data/build.json")
SKIPPED_NAMES = {".git", ".venv", "venv", "node_modules", "__pycache__", ".DS_Store"}
MAX_FILES = 20_000  # a folder this big isn't watched further


@dataclass
class Watch:
    """A rule another module adds: files matching `glob` (relative to the
    project, with /) call `action(path, ctx)`, which may return an event name."""

    glob: str
    action: Callable[[str, "Context"], str | None]


WATCHES: list[Watch] = []


def register_watch(glob: str, action: Callable[[str, "Context"], str | None]) -> None:
    """Adds a rule: React files recompile, plans/ needs a build, formats.yml and
    catalog.yml send catalog-changed (Parts 11 and 12)."""
    WATCHES.append(Watch(glob, action))


def _catalog_changed(path: str, ctx: "Context") -> str:
    say(ctx, f"{path} changed", "reloaded")
    return "catalog-changed"


for _glob in ("formats.yml", "catalog.yml"):  # number formats and the catalog apply without a build
    register_watch(_glob, _catalog_changed)


# The files ml.yml can move (its formats: and catalog: keys): the default name the rules
# know each by, and the Project field that says where it is.
MOVABLE = {"formats.yml": "formats_file", "catalog.yml": "catalog_file"}


def moved(ctx: "Context") -> dict[str, str]:
    """The files ml.yml's formats: and catalog: keys put somewhere else, by path
    relative to the project (with /), each with the default name whose rules it
    follows: {"config/catalog.yml": "catalog.yml"}."""
    project = getattr(ctx, "project", None)
    found: dict[str, str] = {}
    for name, attribute in MOVABLE.items():
        path = getattr(project, attribute, None)
        if path is None:
            continue
        try:
            relative = Path(os.path.relpath(path, project.root)).as_posix()
        except ValueError:  # on another drive (Windows)
            relative = Path(path).as_posix()
        if relative != name:
            found[relative] = name
    return found


# Checks other modules add: True when a change is that module's own doing, so it raises no
# banner and no line (D24.3: a running job's ingest and build; the job's own line says reloaded).
QUIET: list[Callable[["Context", str], bool]] = []


def _quiet(ctx: "Context", path: str) -> bool:
    return any(check(ctx, path) for check in QUIET)


@dataclass
class Stream:
    """One page listening, with the loop its queue belongs to."""

    queue: asyncio.Queue
    loop: asyncio.AbstractEventLoop


@dataclass
class Hub:
    """One project's listeners, what they missed, and the watcher's terminal lines."""

    ctx: "Context"
    streams: list[Stream] = field(default_factory=list)
    pending: dict | None = None  # the needs-build a new page should see
    lock: threading.Lock = field(default_factory=threading.Lock)

    def send(self, event: str, data: dict) -> None:
        with self.lock:
            streams = list(self.streams)
        for stream in streams:
            try:
                stream.loop.call_soon_threadsafe(stream.queue.put_nowait, (event, data))
            except RuntimeError:  # the loop has closed: that page is gone
                pass


HUBS: list[Hub] = []


EVENT_NAME = re.compile(r"^[a-z][a-z0-9_.-]{0,63}\Z")
# Listeners besides the pages' streams (a module, a test): each gets every event.
_listeners: list[Callable[[str, dict], None]] = []
_listeners_lock = threading.Lock()


def publish(event: str, data: dict, project: str | None = None) -> None:
    """Sends a server-sent event to every page listening (W-4; D24), or to one
    project's, by name: another module's own events, such as a job's progress.
    Safe from any thread. What the stream couldn't send is refused here."""
    if not isinstance(event, str) or not EVENT_NAME.match(event):
        raise ValueError(f"{event!r} can't be an event name: lowercase letters, digits, ., _ and -, up to 64.")
    if not isinstance(data, dict):
        raise TypeError(f"An event's data is a dict, not {type(data).__name__}.")
    # As the stream writes it (_event): UTF-8 JSON, so a lone surrogate is refused here, not
    # when the stream fails to write it.
    json.dumps(data, ensure_ascii=False).encode("utf-8")
    with _listeners_lock:
        listeners = list(_listeners)
    for listener in listeners:
        listener(event, data)
    for hub in list(HUBS):
        if project is None or hub.ctx.name == project:
            hub.send(event, data)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def say(ctx: "Context", what: str, outcome: str = "") -> None:
    """`11:42:07  dashboards/growth.yml changed   reloaded`, in the terminal and
    in the lines GET /api/logs keeps."""
    line = f"{time.strftime('%H:%M:%S')}  {what}" + (f"   {outcome}" if outcome else "")
    print(line, flush=True)
    book = getattr(ctx, "logbook", None)
    if book is not None:
        book.line(line)


# ---- watching ---------------------------------------------------------------------------


def _skipped(relative: str) -> bool:
    if relative in WATCHED_FILES or fnmatch.fnmatch(relative, "data/targets/*/sync.json") \
            or fnmatch.fnmatch(relative, "data/targets/*/build.json"):
        return False
    if "/ml_generated/" in f"{relative}/":  # a dbt project people already had (Project.generated)
        return True
    return any(relative == folder or relative.startswith(folder + "/") for folder in GENERATED_FOLDERS)


# Where dbt reads a project's files from, and the folder each defaults to.
DBT_PATHS = (("model-paths", "models"), ("seed-paths", "seeds"), ("macro-paths", "macros"), ("snapshot-paths", "snapshots"),
             ("test-paths", "tests"))
DBT_FILES = ("dbt_project.yml", "packages.yml", "dependencies.yml")


def moved_pipeline(project) -> dict[str, Path]:
    """Where to look when ml.yml's `pipeline:` isn't ./pipeline, as in a project `ml init` set up,
    whose dbt project is often the folder ml.yml is in: only the folders and files dbt reads,
    each by the name the rules know it by ({"pipeline/models": …}). {} otherwise."""
    if project is None or getattr(project, "pipeline", None) is None or "pipeline" in (getattr(project, "parts", None) or {}):
        return {}
    folder = Path(project.pipeline)
    if folder.resolve() == (project.root / "pipeline").resolve():
        return {}
    from ..dbtsteps import _project_yaml

    config, found = _project_yaml(project), {}
    for key, default in DBT_PATHS:
        value = config.get(key) or [default]
        for name in value if isinstance(value, list) else [value]:
            path = (folder / str(name)).resolve()
            if path != folder.resolve():  # a project that keeps its models at its root isn't watched whole
                found[f"pipeline/{Path(str(name)).as_posix().strip('./')}"] = path
    return {**found, **{f"pipeline/{name}": folder / name for name in DBT_FILES}}


def snapshot(root: Path, also: tuple[str, ...] = (), pipeline: dict[str, Path] | None = None) -> dict[str, tuple[int, int]]:
    """Each watched file's modification time and size, by path relative to the
    project (with /). `also` adds files by such a path: where ml.yml moved one.
    `pipeline` (moved_pipeline) is where the dbt project's files are when they
    aren't in ./pipeline; they count as pipeline/ all the same."""
    found: dict[str, tuple[int, int]] = {}
    for name in (*WATCHED_FILES, *also):
        _stat(root, name, found)
    targets = root / "data" / "targets"
    if targets.is_dir():
        for folder in sorted(targets.iterdir()):
            for name in ("sync.json", "build.json"):
                _stat(root, f"data/targets/{folder.name}/{name}", found)
    places = {top: root / top for top in WATCHED_FOLDERS if not (pipeline and top == "pipeline")}
    for top, base in {**places, **(pipeline or {})}.items():
        if base.is_file():
            _stat_file(base, top, found)
        if not base.is_dir():
            continue
        for current, folders, files in os.walk(base):
            relative_dir = (Path(top) / Path(current).relative_to(base)).as_posix()
            folders[:] = [f for f in folders if f not in SKIPPED_NAMES and not f.startswith(".")
                          and not _skipped(f"{relative_dir}/{f}")]
            for name in files:
                if name.startswith(".") or name in SKIPPED_NAMES:
                    continue
                _stat_file(Path(current) / name, f"{relative_dir}/{name}", found)
                if len(found) > MAX_FILES:
                    return found
    return found


def _stat(root: Path, relative: str, found: dict) -> None:
    _stat_file(root / relative, relative, found)


def _stat_file(path: Path, relative: str, found: dict) -> None:
    try:
        info = path.stat()
    except OSError:
        return
    found[relative] = (info.st_mtime_ns, info.st_size)


def changes(before: dict, after: dict) -> list[str]:
    """Paths added, changed or removed between two snapshots, sorted."""
    return sorted({p for p in set(before) | set(after) if before.get(p) != after.get(p)})


def handle(ctx: "Context", hub: Hub, paths: list[str]) -> None:
    """Turns one check's changed paths into terminal lines and events."""
    moved_files = moved(ctx)
    plain = [p for p in paths if p not in moved_files]  # a moved formats.yml or catalog.yml is only that
    build_paths = [p for p in paths if p == "data/build.json" or fnmatch.fnmatch(p, "data/targets/*/build.json")]
    synced = [p for p in paths if fnmatch.fnmatch(p, "data/targets/*/sync.json")]
    if build_paths or synced:
        built = _built_at(ctx)
        hub.pending = None
        hub.send("built", {"builtAt": built})
        if not all(_quiet(ctx, p) for p in build_paths + synced):
            say(ctx, "synced" if synced and not build_paths else "build finished", "reloaded")
    for path in plain:
        if path.startswith("dashboards/") and path.endswith(".yml") and "/" not in path[len("dashboards/"):]:
            hub.send("dashboard-changed", {"name": path[len("dashboards/"):-4], "file": path, "at": _now()})
            say(ctx, f"{path} changed", "reloaded")
    dbt = "your dbt project" if getattr(ctx.project, "adopted", False) else "pipeline/"
    groups = (("pipeline/", f"{dbt[0].upper() + dbt[1:] if dbt != 'pipeline/' else dbt} changed. Run ml build to apply.",
               "run ml build to apply"),
              ("predictions/", "predictions/ changed. Run ml build to apply.", "run ml build to apply"),
              ("ingestion/", "ingestion/ changed. Run ml ingest, then ml build.", "run ml ingest, then ml build"))
    for prefix, message, outcome in groups:
        found = [p for p in plain if p.startswith(prefix) and not _skipped(p)]
        if found:
            _needs_build(ctx, hub, found, message)
            say(ctx, f"{dbt if prefix == 'pipeline/' else prefix} changed", outcome)
    raw = ctx.project is None or (ctx.project.root / "data" / "raw.duckdb").exists()
    if "data/raw.duckdb" in paths and raw and not (build_paths or synced) \
            and not _quiet(ctx, "data/raw.duckdb"):  # a build makes an empty one first
        _needs_build(ctx, hub, ["data/raw.duckdb"], "New data from ml ingest. Run ml build to use it.")
        say(ctx, "new data from ml ingest", "run ml build to use it")
    if "ml.yml" in paths:
        hub.send("needs-restart", {"paths": ["ml.yml"], "message": "ml.yml changed. Restart ml dev to apply."})
        say(ctx, "ml.yml changed", "restart ml dev to apply")
    if "jobs.yml" in paths:
        say(ctx, "jobs.yml changed", "ml jobs lists them")
    shadowed = set(moved_files.values())  # a default name ml.yml moved away is no longer the project's file
    for watch in WATCHES:
        for path in paths:
            if path in shadowed:
                continue
            if fnmatch.fnmatch(moved_files.get(path, path), watch.glob):
                try:
                    event = watch.action(path, ctx)
                except Exception as error:  # noqa: BLE001 (one module's rule never stops the watcher)
                    say(ctx, f"{path} changed", f"couldn't be handled: {error}")
                    continue
                if event:
                    hub.send(event, {"paths": [path], "at": _now()})


def _needs_build(ctx: "Context", hub: Hub, paths: list[str], message: str) -> None:
    data = {"paths": paths, "message": message}
    hub.pending = data
    hub.send("needs-build", data)


def _built_at(ctx: "Context") -> str | None:
    try:
        info = ctx.workspace.build_info()
    except Exception:  # noqa: BLE001 (a build.json being written: the next check has it)
        info = {}
    return (info or {}).get("built_at") or _now()


class Watcher(threading.Thread):
    """Checks one project's files every INTERVAL seconds until stopped."""

    def __init__(self, ctx: "Context", hub: Hub):
        super().__init__(name=f"ml dev watcher ({ctx.name})", daemon=True)
        self.ctx, self.hub = ctx, hub
        self.stopped = threading.Event()
        self.root = ctx.project.root
        self.also = tuple(moved(ctx))  # where ml.yml put formats.yml and catalog.yml (fixed until a restart)
        self.pipeline = moved_pipeline(ctx.project)  # and the dbt project

    def run(self) -> None:
        last = snapshot(self.root, self.also, self.pipeline)
        code = _code() if LIVE_CODE else None
        while not self.stopped.wait(INTERVAL):
            if LIVE_CODE and _code() != code:
                code = _code()
                say(self.ctx, "ml's pages changed", "reloaded")
                self.hub.send("hello", _hello(self.ctx))
            try:
                now = snapshot(self.root, self.also, self.pipeline)
            except OSError:
                continue
            found = changes(last, now)
            last = now
            if found:
                try:
                    handle(self.ctx, self.hub, found)
                except Exception as error:  # noqa: BLE001 (the watcher keeps going)
                    say(self.ctx, "the watcher hit a problem", str(error)[:200])


# ---- the stream -------------------------------------------------------------------------


def _event(name: str, data: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _hello(ctx: "Context") -> dict:
    data = {"builtAt": _built_at(ctx) if _is_built(ctx) else None}
    return {**data, "code": _code()} if LIVE_CODE else data


def _code() -> str:
    """A mark that changes with any file in web/, and with each start of ml dev."""
    files: dict[str, tuple[int, int]] = {}
    for current, _, names in os.walk(WEB):
        for name in names:
            if not name.startswith(".") and not name.endswith(".pyc"):
                _stat_file(Path(current) / name, os.path.join(current, name), files)
    return f"{os.getpid()}-{zlib.crc32(repr(sorted(files.items())).encode()):08x}"


def routes(ctx: "Context") -> list[BaseRoute]:
    if not ctx.watch or ctx.project is None:
        return []
    hub = _hub(ctx)

    async def events(request: Request) -> Response:
        stream = Stream(asyncio.Queue(), asyncio.get_running_loop())
        with hub.lock:
            hub.streams.append(stream)

        async def body():
            try:
                if LIVE_CODE:
                    yield "retry: 300\n\n"  # come back soon after a restart (milliseconds)
                yield _event("hello", _hello(ctx))
                if hub.pending:
                    yield _event("needs-build", hub.pending)
                while True:
                    try:
                        name, data = await asyncio.wait_for(stream.queue.get(), HEARTBEAT)
                    except asyncio.TimeoutError:
                        if await request.is_disconnected():
                            return
                        yield ": still here\n\n"
                        continue
                    if name == "bye":  # ml dev is stopping
                        return
                    yield _event(name, data)
            finally:
                with hub.lock:
                    if stream in hub.streams:
                        hub.streams.remove(stream)

        headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
        return StreamingResponse(body(), media_type="text/event-stream", headers=headers)

    return [Route(ctx.api + "/events", events, methods=["GET"])]


def _is_built(ctx: "Context") -> bool:
    from .. import dashboard_api

    try:
        return dashboard_api.is_built(ctx.workspace)
    except Exception:  # noqa: BLE001
        return False


def _hub(ctx: "Context") -> Hub:
    for hub in HUBS:
        if hub.ctx is ctx:
            return hub
    hub = Hub(ctx)
    HUBS.append(hub)
    return hub


@asynccontextmanager
async def lifespan(ctx: "Context"):
    if not ctx.watch or ctx.project is None:
        yield
        return
    hub = _hub(ctx)
    watcher = Watcher(ctx, hub)
    watcher.start()
    try:
        yield
    finally:
        watcher.stopped.set()
        with hub.lock:
            streams = list(hub.streams)
        for stream in streams:  # end each open stream, so the server can stop
            try:
                stream.loop.call_soon_threadsafe(stream.queue.put_nowait, ("bye", {}))
            except RuntimeError:
                pass
        if hub in HUBS:
            HUBS.remove(hub)
