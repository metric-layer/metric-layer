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
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Callable, Literal

from . import __version__
from .dashboards import DATE_PRESETS, Dashboard, FileError, check_dashboard, date_range, parse_dashboard
from .project import ProjectError
from .tools import Workspace

INTERNAL = "Something went wrong in ml. The terminal running ml dev has the details."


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
    server answers the route itself."""

    method: str
    path: str
    function: Callable[..., dict] | None
    where: Literal["local and cloud", "local"]


# ---- what the page shows (today's routes) -----------------------------------------------


def project_info(ws: Workspace, features: dict | None = None) -> dict:
    """The project's name, target and build, for the top bar. `features` is what
    the server offers; the page's mount() options win over it."""
    built = is_built(ws)
    return {
        "name": ws.name,
        "mlVersion": __version__,
        "target": {"name": "local", "type": "duckdb", "label": "local · duckdb"},
        "built": built,
        "builtAt": _built_at(ws) if built else None,
        "today": date.today().isoformat(),
        "timezone": None,
        "weekStart": "monday",
        "dataRange": None,
        "samples": [],
        "git": {"repo": None, "sha": None, "branch": None},
        "features": dict(features or {}),
    }


def list_dashboards(ws: Workspace) -> dict:
    """Every dashboard by name and title, built or not. A dashboard with a problem
    is listed with its error and line; it never blanks the list. Before the first
    build only the files' own format is checked, since there are no metrics yet."""
    engine = ws.engine() if is_built(ws) else None
    found = []
    for name in ws.store.names():
        where = ws.store.where(name)
        entry = {"name": name, "title": name, "file": where, "origin": "file", "editable": True,
                 "version": None, "error": None}
        try:
            dashboard = parse_dashboard(ws.store.read(name) or "", name, where)
            entry["title"] = dashboard.title
            if engine is not None:
                check_dashboard(dashboard, engine)
        except FileError as error:
            entry["error"] = {"message": str(error), "line": error.line}
        found.append(entry)
    return {"dashboards": found}


def describe(ws: Workspace, name: str, version: int | None = None) -> dict:
    """What the page needs to draw a dashboard: its title, file, filters with
    their values, date presets, blocks and the labels and formats of its metrics."""
    dashboard = _dashboard(ws, name, version)
    engine = ws.engine()
    used = {m for b in dashboard.blocks for m in b.metrics}
    return {
        "project": ws.name,
        "name": dashboard.name,
        "title": dashboard.title,
        "file": dashboard.file,
        "dates": dashboard.dates,
        "datePresets": [p for p in DATE_PRESETS if p != "next_14_days"],
        "today": date.today().isoformat(),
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


REQUEST_KEYS = ("dates", "filters")


def block(ws: Workspace, name: str, index: int, request: dict | None = None) -> dict:
    """One block's rows, for the dates and filter values in the request:
    {"dates": "last_30_days", "filters": {"brand__name": ["Aurora", "Bolt"]}}.
    Every key is optional; a missing one means the file's default. A filter value
    may also be one string, and "" or [] means All."""
    request = _request(request)
    dashboard = _dashboard(ws, name)
    if not 0 <= index < len(dashboard.blocks):
        count = len(dashboard.blocks)
        raise NotFound(f"{name} has no block {index}. It has {count} block{'s' * (count != 1)}, 0 to {count - 1}.")
    dates = request.get("dates")
    if dates is not None and (not isinstance(dates, str) or dates not in DATE_PRESETS):
        close = difflib.get_close_matches(str(dates), DATE_PRESETS, n=3)
        hint = f" Did you mean {close[0]}?" if close else ""
        raise BadRequest(f"{dates!r} isn't a date range. Use one of: {', '.join(DATE_PRESETS)}.{hint}", close)
    picked = _picked(request.get("filters"), dashboard)

    engine = ws.engine()
    block = dashboard.blocks[index]
    preset = block.dates or dates or dashboard.dates
    start, end = date_range(preset, date.today())
    group_by = {"stat": [], "line": [f"metric_time__{block.grain}"]}.get(block.type, [block.by])

    merged, notes = None, []
    for metric in block.metrics:
        filters = {}
        for dimension, values in picked.items():
            if dimension not in engine.dimensions(metric):
                notes.append(f"{engine.dimension_label(dimension)} doesn't apply to {engine.metrics[metric].label}.")
                continue
            filters[dimension] = values
        where = ws.where(metric, filters)
        frame = engine.query(metric, group_by, start=start, end=end, where=where)
        merged = frame if merged is None else (
            merged.merge(frame, on=group_by, how="outer") if group_by else merged.join(frame)
        )
    if group_by:
        merged = merged.sort_values(group_by[0])
    rows = json.loads(merged.to_json(orient="records", date_format="iso"))
    return {"preset": preset, "groupBy": group_by, "rows": rows, "notes": notes}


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


# ---- helpers ---------------------------------------------------------------------------


def is_built(ws: Workspace) -> bool:
    """Whether `ml build` has written the metrics and the warehouse."""
    return ws.manifest.exists() and ws.warehouse.exists()


def _built_at(ws: Workspace) -> str | None:
    try:
        stamp = ws.warehouse.stat().st_mtime
    except OSError:
        return None
    return datetime.fromtimestamp(stamp, tz=timezone.utc).isoformat(timespec="seconds")


def _dashboard(ws: Workspace, name: str, version: int | None = None) -> Dashboard:
    """A dashboard by name, checked against the metrics. Unknown names are
    NotFound with the closest names; nothing can be checked before a build."""
    names = ws.store.names()
    if name not in names:
        close = difflib.get_close_matches(name, names, n=3)
        hint = f" Did you mean {close[0]}?" if close else ""
        raise NotFound(f"No dashboard named {name}.{hint}", close)
    if version is not None:
        raise NotFound(f"{ws.store.where(name)} has no version {version}. Only dashboards saved in the cloud have versions.")
    if not is_built(ws):
        raise NotBuilt("Not built yet. Run ml build.")
    return ws.dashboard(name)


def _request(request: object) -> dict:
    """The block request, refusing shapes the page never sends."""
    if request is None:
        return {}
    if not isinstance(request, dict):
        raise BadRequest('The request must be a JSON object, like {"dates": "last_30_days"}.')
    for key in request:
        if key not in REQUEST_KEYS:
            close = difflib.get_close_matches(str(key), REQUEST_KEYS, n=1)
            hint = f" Did you mean {close[0]}?" if close else f" This ml understands {' and '.join(REQUEST_KEYS)}."
            raise BadRequest(f"Unknown setting {key} in the request.{hint}", close)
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
            raise BadRequest(f"{dashboard.name} has no filter {dimension}. Its filters: {known}.", close)
        chosen = value if isinstance(value, list) else [] if value is None else [value]
        if not all(isinstance(v, str) for v in chosen):
            raise BadRequest(f"The values of {dimension} must be text, like [\"Aurora\"].")
        chosen = [v for v in chosen if v != ""]
        if chosen:
            picked[dimension] = chosen
    return picked

