"""The dashboards page's API: plain functions over a Workspace, and the table of
its routes.

`ml dev` serves these functions over HTTP (devserver/) and Metric Layer Cloud
serves the same ones from its own server, so a dashboard behaves the same
wherever it is shown. Nothing here knows about HTTP. Each function takes names and
values and returns JSON-friendly data. Problems are ProjectErrors that both servers
map to one table of statuses (error_body): NotFound is 404, BadRequest 400,
NotBuilt 409, a FileError (a problem in a dashboard file) and any other
ProjectError (a value that isn't in the data) 422.

The page asks for one block at a time, by dashboard name and block number, with
the filter values people picked. The block is read from the file here, so the
browser never sends metric names or SQL, and each value it picks must be one the
warehouse holds: the checks are the ones the AI tools use, in tools.py.

Dashboard files are read on every request, so saving a file changes the page on
the next load. The metrics reload when `ml build` writes new ones.
"""

from __future__ import annotations

import difflib
import importlib
import json
import reprlib
from dataclasses import dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Callable, Literal

from . import __version__
from .dashboards import DATE_PRESETS, Block, Dashboard, FileError, check_dashboard, date_range, parse_dashboard
from .project import ProjectError
from .workspace import Workspace, read_text

INTERNAL = "Something went wrong in ml. The terminal running ml dev has the details."
MAX_DEPTH = 64  # how deeply a request's JSON may nest; the page's nests 3 deep


# ---- errors ------------------------------------------------------------------------


class _Suggesting(ProjectError):
    def __init__(self, message: str, suggestions: list[str] | None = None):
        super().__init__(message)
        self.suggestions = suggestions or []


class NotFound(_Suggesting):
    """An unknown dashboard, block, metric or version: 404."""


class BadRequest(_Suggesting):
    """A request with the wrong shape or a value the API doesn't know: 400."""


class NotBuilt(ProjectError):
    """Nothing to read yet, because the project hasn't been built: 409."""


class NotImplementedYet(ProjectError):
    """A route of ROUTES whose function another track hasn't written yet: 501."""


def error_body(error: BaseException) -> tuple[int, dict]:
    """The status and JSON body for an error, the same for every server. Anything
    that isn't a ProjectError is a bug in ml: its details stay in the terminal."""
    body: dict = {"error": str(error)}
    if isinstance(error, BadRequest):
        status, body["code"] = 400, "bad_request"
    elif isinstance(error, NotFound):
        status, body["code"] = 404, "not_found"
    elif isinstance(error, NotBuilt):
        status, body["code"] = 409, "not_built"
    elif isinstance(error, NotImplementedYet):
        status, body["code"] = 501, "not_implemented"
    elif isinstance(error, FileError):
        status, body["code"] = 422, "file_error"
        body["file"], body["line"] = error.file, error.line
    elif isinstance(error, ProjectError):
        status, body["code"] = 422, "invalid_value"
    else:
        status, body = 500, {"error": INTERNAL, "code": "internal"}
    if getattr(error, "suggestions", None):
        body["suggestions"] = list(error.suggestions)
    return status, body


# ---- the route table -----------------------------------------------------------------


@dataclass(frozen=True)
class Route:
    """One route of the page's API. `path` is under the API base: /api in ml dev,
    /api/t/<tenant>/<env> in the cloud, which serves the "local and cloud" rows.
    `function` takes the workspace first, then the path's names, the query's
    values and the JSON body (a parameter called request or body). None means the
    server answers the route itself. The cloud checks `action` for each request
    (view: dashboards, blocks, values; explore: the Metrics page, its explorer and
    every SQL view; save_dashboard: making and editing dashboards from the page)
    and records an audit event for rows with `audit`."""

    method: str
    path: str
    function: Callable[..., dict] | None
    where: Literal["local and cloud", "local"]
    action: Literal["view", "explore", "save_dashboard"] = "view"
    audit: bool = False


# ---- what the page shows (today's routes) -----------------------------------------------


def project_info(ws: Workspace, features: dict | None = None, served_target: object | None = None,
                 build_command: str | None = None) -> dict:
    """The project's name, target and build, for the top bar. `features` is what
    the server offers; the page's mount() options win over it. What the build
    recorded (build.json) wins over what this machine can tell. `served_target`
    is the Target served, for before its first build; `build_command` builds it
    ("ml build --target prod"), for the page to say. Two keys beyond 2.5.4's: built is
    false with olderBuild when an older ml built the project (2.1), and
    buildCommand (null in the cloud, whose bundles are built)."""
    built = is_built(ws)
    info = _build_info(ws) if built else {}
    data = info.get("data") if isinstance(info.get("data"), dict) else None
    return {
        "name": ws.name,
        "mlVersion": __version__,
        "target": info.get("target") or _target(served_target),
        "built": built,
        "olderBuild": older_build(ws),
        "buildCommand": build_command,
        "builtAt": (info.get("built_at") or _built_at(ws)) if built else None,
        "today": ws.today().isoformat(),
        "timezone": info.get("timezone") or ws.timezone,
        "weekStart": "monday",
        "dataRange": {"first": data.get("first"), "last": data.get("last")} if data else None,
        "samples": _samples(info.get("ingestion")),
        "git": {key: (info.get("git") or {}).get(key) for key in ("repo", "sha", "branch")},
        "features": dict(features or {}),
    }


def _samples(ingestion: object) -> list[str]:
    """The sources still on their offline samples, from build.json's ingestion."""
    if not isinstance(ingestion, list):
        return []
    return [str(i["source"]) for i in ingestion if isinstance(i, dict) and i.get("sample") and i.get("source")]


def _target(target: object | None) -> dict:
    if target is None:
        return {"name": "local", "type": "duckdb", "label": "local · duckdb"}
    return {"name": target.name, "type": target.type, "label": target.label}


def list_dashboards(ws: Workspace) -> dict:
    """Every dashboard by name and title, built or not. A dashboard with a problem
    is listed with its error and line; it never blanks the list. Before the first
    build only the files' own format is checked, since there are no metrics yet,
    and the same while the build can't be read (describe then says why)."""
    engine = None
    if is_built(ws):
        try:
            engine = _engine(ws)
        except NotBuilt:
            pass
    found = []
    for name in ws.store.names():
        where = ws.store.where(name)
        entry = {"name": name, "title": name, "file": where, "origin": "file", "editable": False,
                 "version": None, "error": None}
        try:
            about = ws.store.info(name)
        except Exception as error:  # a store row that can't be read is that dashboard's problem
            entry["error"] = {"message": f"{where}: its details can't be read ({clip(error, 120)}).", "line": None}
        else:
            entry.update(origin=about.origin, editable=about.editable,
                         version=about.version.version if about.version else None)
        try:
            dashboard = _parse(ws.store.read(name) or "", name, where)
            entry["title"] = dashboard.title
            if engine is not None:
                check_dashboard(dashboard, engine)
        except FileError as error:
            entry["error"] = {"message": str(error), "line": error.line}
        except (OSError, ValueError) as error:  # a folder named like a dashboard, or not UTF-8 text
            unreadable = _unreadable(where, error)
            entry["error"] = {"message": str(unreadable), "line": unreadable.line}
        except ProjectError as error:
            entry["error"] = {"message": str(error), "line": None}
        found.append(entry)
    return {"dashboards": found}


def describe(ws: Workspace, name: str, version: int | None = None, build_command: str | None = None) -> dict:
    """What the page needs to draw a dashboard: its title, file, filters with
    their values, date presets, blocks and the labels and formats of its metrics.
    `build_command` is what a 409 says to run (ml dev fills it)."""
    dashboard = _dashboard(ws, name, version, build_command)
    engine = _engine(ws)
    used = {m for b in dashboard.blocks for m in b.metrics}
    return {
        "project": ws.name,
        "name": dashboard.name,
        "title": dashboard.title,
        "file": dashboard.file,
        "dates": dashboard.dates,
        "datePresets": [p for p in DATE_PRESETS if p != "next_14_days"],
        "today": ws.today().isoformat(),
        "filters": [
            {"name": f, "label": engine.dimension_label(f), "values": ws.values(f)}
            for f in dashboard.filters
        ],
        "blocks": [
            {"index": i, "type": b.type, "metrics": b.metrics, "title": b.title, "label": b.label, "by": b.by,
             "byLabel": engine.dimension_label(b.by) if b.by else None, "grain": b.grain, "dates": b.dates}
            for i, b in enumerate(dashboard.blocks)
        ],
        "metrics": {
            m: {"label": engine.metrics[m].label, "format": engine.metrics[m].format,
                "predicted": engine.metrics[m].predicted}
            for m in sorted(used)
        },
    }


# The block request of contracts.md 2.5.4. Every key is optional; a missing one
# (or null) means the file's default.
REQUEST_KEYS = ("dates", "grain", "compare", "filters", "asOf", "version", "refresh")


@dataclass(frozen=True)
class BlockRun:
    """What a block type's run function gets: the dashboard and the block, read
    from the file, and the request, checked. `start` and `end` are the date
    range's first and last day (None for an open end); `filters` holds the values
    people picked, by dimension, each already one of the dashboard's filters."""

    ws: Workspace
    dashboard: Dashboard
    block: Block
    index: int
    preset: str
    start: date | None
    end: date | None
    filters: dict[str, list[str]]


RUNS: dict[str, Callable[[BlockRun], dict]] = {}


def register_block(type: str, run: Callable[[BlockRun], dict]) -> None:
    """Adds a block type, so a new type (track P7) plugs in without editing this
    file. run(BlockRun) returns the block's JSON, with "notes" (a list of text)."""
    RUNS[type] = run


def block(ws: Workspace, name: str, index: int, request: dict | None = None, build_command: str | None = None) -> dict:
    """One block's rows for a request like
    {"dates": "last_30_days", "filters": {"brand__name": ["Aurora", "Bolt"]}}.
    A filter value may also be one string, and "", null or [] means All. asOf
    moves "today"; grain and compare must be ones the dashboard offers."""
    request = _request(request)
    dashboard = _dashboard(ws, name, _whole(request.get("version"), "version"), build_command)
    if not 0 <= index < len(dashboard.blocks):
        count = len(dashboard.blocks)
        raise NotFound(f"{name} has no block {index}. It has {count} block{'s' * (count != 1)}, 0 to {count - 1}.")
    dates = request.get("dates")
    if dates is not None and (not isinstance(dates, str) or dates not in DATE_PRESETS):
        close = difflib.get_close_matches(dates, DATE_PRESETS, n=3) if isinstance(dates, str) else []
        hint = f" Did you mean {close[0]}?" if close else ""
        raise BadRequest(f"{shown(dates)} isn't a date range. Use one of: {', '.join(DATE_PRESETS)}.{hint}", close)
    if request.get("grain") is not None:
        raise BadRequest(f"{name} doesn't offer a grain switch: each block keeps the grain in its file.")
    if request.get("compare") not in (None, "none"):
        raise BadRequest(f"{name} doesn't offer comparisons.")
    if request.get("refresh") not in (None, True, False):
        raise BadRequest("refresh is true or false.")
    today = ws.today(_day(request.get("asOf"), "asOf"))
    picked = _picked(request.get("filters"), dashboard)

    block = dashboard.blocks[index]
    run = RUNS.get(block.type)
    if run is None:
        raise NotImplementedYet(f"{block.type} blocks aren't built yet in this branch.")
    preset = block.dates or dates or dashboard.dates
    start, end = date_range(preset, today)
    return run(BlockRun(ws, dashboard, block, index, preset, start, end, picked))


def _metric_rows(run: BlockRun) -> dict:
    """stat, line, table and bar: the block's metrics for the date range, by time
    (line) or by the block's dimension (table, bar). A picked filter that doesn't
    apply to a metric is left out for that metric, with a note."""
    ws, block = run.ws, run.block
    engine = _engine(ws)
    group_by = {"stat": [], "line": [f"metric_time__{block.grain}"]}.get(block.type, [block.by])
    merged, notes = None, []
    for metric in block.metrics:
        filters = {}
        for dimension, values in run.filters.items():
            if dimension not in engine.dimensions(metric):
                notes.append(f"{engine.dimension_label(dimension)} doesn't apply to {engine.metrics[metric].label}.")
                continue
            filters[dimension] = values
        where = ws.where(metric, filters)
        frame = engine.query(metric, group_by, start=run.start, end=run.end, where=where)
        merged = frame if merged is None else (
            merged.merge(frame, on=group_by, how="outer") if group_by else merged.join(frame)
        )
    if group_by:
        merged = merged.sort_values(group_by[0])
    rows = json.loads(merged.to_json(orient="records", date_format="iso"))
    return {"preset": run.preset, "groupBy": group_by, "rows": rows, "notes": notes}


for _type in ("stat", "line", "table", "bar"):
    register_block(_type, _metric_rows)


# ---- routes other tracks fill in -------------------------------------------------------
# Each has its contract's signature (contracts.md 2.5.4) and answers 501 until then.


def block_sql(ws: Workspace, name: str, index: int, request: dict | None = None) -> dict:
    """What a block would run: its MetricFlow requests and SQL."""
    raise NotImplementedYet("POST /dashboards/{name}/blocks/{index}/sql isn't built yet in this branch.")


def values(ws: Workspace, dimension: str, search: str | None = None, limit: int | None = None) -> dict:
    """A dimension's values, searched in the warehouse."""
    raise NotImplementedYet("GET /values/{dimension} isn't built yet in this branch.")


def metrics(ws: Workspace) -> dict:
    """Every metric, for the Metrics page."""
    raise NotImplementedYet("GET /metrics isn't built yet in this branch.")


def metric(ws: Workspace, name: str) -> dict:
    """One metric with its definition and model."""
    raise NotImplementedYet("GET /metrics/{name} isn't built yet in this branch.")


def lineage(ws: Workspace, name: str) -> dict:
    """What a metric is made from: semantic models, dbt models and sources."""
    raise NotImplementedYet("GET /metrics/{name}/lineage isn't built yet in this branch.")


def queries(ws: Workspace) -> dict:
    """The project's named queries."""
    raise NotImplementedYet("GET /queries isn't built yet in this branch.")


def explore(ws: Workspace, body: dict | None = None) -> dict:
    """The Metrics page's explorer: metrics by name, split and filtered."""
    raise NotImplementedYet("POST /explore isn't built yet in this branch.")


def explore_sql(ws: Workspace, body: dict | None = None) -> dict:
    """The SQL an explore would run."""
    raise NotImplementedYet("POST /explore/sql isn't built yet in this branch.")


def ranges(ws: Workspace, phrase: str | None = None, as_of: str | None = None) -> dict:
    """A date phrase, resolved to its first and last day."""
    raise NotImplementedYet("GET /ranges isn't built yet in this branch.")


BOTH, LOCAL = "local and cloud", "local"

ROUTES: list[Route] = [
    Route("GET", "/health", None, BOTH),
    Route("GET", "/project", project_info, BOTH),
    Route("GET", "/dashboards", list_dashboards, BOTH),
    Route("GET", "/dashboards/{name}", describe, BOTH),
    Route("POST", "/dashboards/{name}/blocks/{index}", block, BOTH),
    Route("POST", "/dashboards/{name}/blocks/{index}/sql", block_sql, BOTH),
    Route("GET", "/values/{dimension}", values, BOTH),
    Route("GET", "/metrics", metrics, BOTH),
    Route("GET", "/metrics/{name}", metric, BOTH),
    Route("GET", "/metrics/{name}/lineage", lineage, BOTH),
    Route("GET", "/queries", queries, BOTH),
    Route("POST", "/explore", explore, BOTH),
    Route("POST", "/explore/sql", explore_sql, BOTH),
    Route("GET", "/ranges", ranges, BOTH),
    Route("GET", "/events", None, LOCAL),
    Route("POST", "/open", None, LOCAL),
    Route("GET", "/mcp/tools", None, LOCAL),
    Route("POST", "/mcp/call", None, LOCAL),
    Route("GET", "/mcp/log", None, LOCAL),
    Route("DELETE", "/mcp/log", None, LOCAL),
    Route("GET", "/logs", None, LOCAL),
]
EXPLORE = {"/dashboards/{name}/blocks/{index}/sql", "/metrics", "/metrics/{name}", "/metrics/{name}/lineage",
           "/queries", "/explore", "/explore/sql"}
ROUTES = [Route(r.method, r.path, r.function, r.where, "explore" if r.path in EXPLORE else "view") for r in ROUTES]


def routes() -> list[Route]:
    """The route table, after every module that registers rows has run
    (extensions.load): what ml dev and the cloud's page API serve. Call this, not
    ROUTES, when building a server (12.5.1 item 2: loaded from the entry points,
    never at import)."""
    from . import extensions

    extensions.load()
    return ROUTES


def register_route(route: Route) -> None:
    """Adds a row from another module without editing this file (track P1-api and
    Parts 11 and 12); a row with the same method and path is replaced."""
    for i, row in enumerate(ROUTES):
        if (row.method, row.path) == (route.method, route.path):
            ROUTES[i] = route
            return
    ROUTES.append(route)


# ---- helpers ---------------------------------------------------------------------------


def is_built(ws: Workspace) -> bool:
    """Whether `ml build` has written the metrics and, for DuckDB, the warehouse."""
    file = _warehouse_file(ws)
    return ws.manifest.exists() and (file is None or file.exists())


def older_build(ws: Workspace) -> bool:
    """Whether an older ml built the project: its warehouse is there but not the
    built copy of the metrics (contracts.md 2.1)."""
    file = _warehouse_file(ws)
    return file is not None and file.exists() and not ws.manifest.exists()


def not_built_message(ws: Workspace, command: str = "ml build") -> str:
    if older_build(ws):
        return f"Built with an older ml. Run {command} once."
    return f"Not built yet. Run {command}."


def _warehouse_file(ws: Workspace) -> Path | None:
    """The DuckDB file; None for a warehouse that isn't a file (Snowflake)."""
    return getattr(ws.warehouse, "path", None)


def _build_info(ws: Workspace) -> dict:
    """build.json of the build being served (bundle.json for a bundle), or {}."""
    info = ws.build_info()
    return info if isinstance(info, dict) else {}


def _built_at(ws: Workspace) -> str | None:
    file = _warehouse_file(ws)
    try:
        stamp = file.stat().st_mtime if file is not None else ws.manifest.stat().st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat(timespec="seconds")


def _engine(ws: Workspace):
    """The workspace's metrics. A build that can't be read (cut short while dbt
    writes it, or written by another ml) is NotBuilt, with the first line of why,
    never the file's text. Anything else is a bug, and stays one."""
    try:
        return ws.engine()
    except Exception as error:
        if not _unreadable_build(error):
            raise
        raise NotBuilt(f"The last build can't be read ({_why(error)}). Run ml build.") from None


def _unreadable_build(error: BaseException) -> bool:
    """Whether loading the metrics failed on the build's files themselves: gone,
    not readable, not UTF-8, not JSON, or not a manifest this ml reads."""
    if isinstance(error, (OSError, UnicodeDecodeError, json.JSONDecodeError)):
        return True
    kinds: list[type] = []
    for module in ("pydantic", "pydantic.v1"):  # MetricFlow reads the manifest with either API
        try:
            kinds.append(importlib.import_module(module).ValidationError)
        except (ImportError, AttributeError):
            pass
    return isinstance(error, tuple(kinds))


def _why(error: BaseException) -> str:
    if isinstance(error, OSError):
        return error.strerror or type(error).__name__
    lines = str(error).strip().splitlines()
    return clip(lines[0], 120) if lines else type(error).__name__


def clip(text: object, limit: int = 60) -> str:
    """Text from a request or an error, cut to `limit` characters for a message."""
    text = str(text)
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _parse(text: str, name: str, where: str) -> Dashboard:
    """parse_dashboard, with a value YAML itself can't build (the date
    2026-02-30, !!int "", !!timestamp hello, !!bool maybe) as the file's problem:
    PyYAML raises a plain ValueError, TypeError, AttributeError, IndexError or
    KeyError for those, without the line."""
    try:
        return parse_dashboard(text, name, where)
    except (ValueError, TypeError, AttributeError, LookupError) as error:
        raise _unreadable(where, error, value=True) from None


def _unreadable(where: str, error: BaseException, value: bool = False) -> FileError:
    """A dashboard file that can't be read as text (or, with `value`, has a value
    YAML can't build), as the error describe raises and the list shows: on its
    first line, since it has no other."""
    if value:
        message = f"A value in this file can't be read ({_why(error)})."
    elif isinstance(error, UnicodeDecodeError):
        message = "This file isn't UTF-8 text. Save it as UTF-8."
    elif isinstance(error, IsADirectoryError):
        message = "This is a folder, not a file."
    elif isinstance(error, OSError):
        message = f"This file can't be read: {error.strerror or type(error).__name__}."
    else:
        message = f"This file can't be read: {_why(error)}."
    return FileError(where, 1, message)


def _short_repr() -> reprlib.Repr:
    short = reprlib.Repr()  # set one by one: Repr() takes them as keywords only from Python 3.12
    short.maxstring = short.maxother = 60
    short.maxlevel, short.maxlist, short.maxdict = 2, 4, 4
    return short


_SHORT = _short_repr()


def shown(value: object) -> str:
    """A value from a request, for a message: short, whatever its size or depth."""
    return _SHORT.repr(value)


def too_deep(value: object, limit: int = MAX_DEPTH) -> bool:
    """Whether JSON data nests deeper than `limit`, found without recursion: Python
    3.14's json reads 100,000 levels, which repr() and str() can't print."""
    level, depth = [value], 0
    while level:
        containers = [item for item in level if isinstance(item, (dict, list))]
        if not containers:
            return False
        depth += 1
        if depth > limit:
            return True
        level = [child for item in containers for child in (item.values() if isinstance(item, dict) else item)]
    return False


def _whole(value: object, key: str) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise BadRequest(f"{key} must be a whole number, like 3.")
    return value


def _day(value: object, key: str) -> date | None:
    if value is None:
        return None
    if isinstance(value, str) and len(value) == 10:
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise BadRequest(f"{key} must be a date like 2026-12-18, not {shown(value)}.")


def _dashboard(ws: Workspace, name: str, version: int | None = None, command: str | None = None) -> Dashboard:
    """A dashboard by name, checked against the metrics. Unknown names are
    NotFound with the closest names; nothing can be checked before a build."""
    names = ws.store.names()
    if name not in names:
        close = difflib.get_close_matches(name, names, n=3)
        hint = f" Did you mean {close[0]}?" if close else ""
        raise NotFound(f"No dashboard named {clip(name)}.{hint}", close)
    if version is not None:
        saved = [v.version for v in ws.store.versions(name)]
        if version not in saved:
            why = f" Its newest is version {max(saved)}." if saved else " Only dashboards saved in the cloud have versions."
            raise NotFound(f"{ws.store.where(name)} has no version {version}.{why}")
    if not is_built(ws):
        raise NotBuilt(not_built_message(ws, command or "ml build"))
    where = ws.store.where(name)
    try:
        text = read_text(ws.store, name, version)
    except (OSError, ValueError) as error:  # a folder named like a dashboard, or not UTF-8 text
        raise _unreadable(where, error) from None
    if text is None:  # removed since the names were read
        raise NotFound(f"No dashboard named {name}.")
    dashboard = _parse(text, name, where)
    check_dashboard(dashboard, _engine(ws))  # the metrics' problems aren't the file's
    return dashboard


def _request(request: object) -> dict:
    """The block request, refusing shapes the page never sends."""
    if request is None:
        return {}
    if too_deep(request):
        raise BadRequest("The request is nested too deeply.")
    if not isinstance(request, dict):
        raise BadRequest('The request must be a JSON object, like {"dates": "last_30_days"}.')
    for key in request:
        if key not in REQUEST_KEYS:
            close = difflib.get_close_matches(str(key), REQUEST_KEYS, n=1)
            hint = f" Did you mean {close[0]}?" if close else f" The settings are {', '.join(REQUEST_KEYS)}."
            raise BadRequest(f"Unknown setting {clip(key)} in the request.{hint}", close)
    return request


def _picked(filters: object, dashboard: Dashboard) -> dict[str, list[str]]:
    """The filter values people picked, as lists. Each dimension must be one of
    the dashboard's filters; whether each value is in the data is checked later,
    by Workspace.where."""
    if filters is None:
        return {}
    if not isinstance(filters, dict):
        raise BadRequest('filters maps dimension names to values, like {"brand__name": ["Aurora"]}.')
    picked = {}
    for dimension, value in filters.items():
        if dimension not in dashboard.filters:
            close = difflib.get_close_matches(str(dimension), dashboard.filters, n=3)
            known = ", ".join(dashboard.filters) or "none"
            raise BadRequest(f"{dashboard.name} has no filter {clip(dimension)}. Its filters: {known}.", close)
        chosen = value if isinstance(value, list) else [] if value is None else [value]
        if not all(isinstance(v, str) for v in chosen):
            raise BadRequest(f"The values of {dimension} must be text, like [\"Aurora\"].")
        chosen = [v for v in chosen if v != ""]
        if chosen:
            picked[dimension] = chosen
    return picked

