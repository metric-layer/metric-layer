"""The dashboards page's API: plain functions over a Workspace, and the table of
its routes (contract 2.5.4).

`ml dev` serves these functions over HTTP (devserver/) and Metric Layer Cloud
serves the same ones from its own server, so a dashboard behaves the same
wherever it is shown. Nothing here knows about HTTP. Each function takes names and
values and returns JSON-friendly data. Problems are ProjectErrors that both servers
map to one table of statuses (error_body): NotFound is 404, BadRequest 400,
NotBuilt 409, a FileError (a problem in a dashboard file) and any other
ProjectError (a value that isn't in the data) 422.

The page asks for one block at a time, by dashboard name and block number, with
the dates, grain, comparison and filter values people picked. The block is read
from the file here, so the browser never sends metric names or SQL, and each value
it picks must be one the warehouse holds. Every date is resolved by
metric_layer.ranges and every number comes from the engine, so stats, lines and
tables agree (2.4.2 rule 7). Each answer carries the facts of its status line:
the rows returned, the server's milliseconds and each query's purpose and time.

Dashboard files are read on every request, so saving a file changes the page on
the next load. The metrics reload when `ml build` writes new ones.
"""

from __future__ import annotations

import difflib
import importlib
import inspect
import json
import math
import os
import re
import reprlib
import sys
import threading
import time as clock
from dataclasses import dataclass, field, replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Literal, Mapping, Sequence

from . import __version__, chartopts, grainwords, summary
from . import ranges as _ranges
from .dashboards import (
    Block, Dashboard, FileError, Filter, check_dashboard, columns_of, date_column, filter_kind, limit_of, min_version,
    parse_dashboard, sort_of, stack_of, spark_periods,
)
from .project import ProjectError
from .workspace import Workspace, read_text

INTERNAL = "Something went wrong in ml. The terminal running ml dev has the details."
MAX_DEPTH = 64  # how deeply a request's JSON may nest; the page's nests 3 deep
METRIC_TIME = "metric_time"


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


class Gone(Exception):
    """The page that asked went away: the block stops before its next query."""


CANCEL = threading.local()  # .event: set by the server when the asking page has gone


def _check_gone() -> None:
    event = getattr(CANCEL, "event", None)
    if event is not None and event.is_set():
        raise Gone()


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
        for key in ("path",):  # extra facts a route gives with its error (POST /open's path)
            if getattr(error, key, None):
                body[key] = getattr(error, key)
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


def lazy(reference: str, method: str, path: str, parameters: Sequence[str] = ()) -> Callable[..., dict]:
    """A route function that lives in a module another track writes
    ("metric_layer.explore:run"): it answers 501 until that module exists."""
    module, _, name = reference.partition(":")

    def call(ws: Workspace, **arguments: Any) -> dict:
        try:
            function = getattr(importlib.import_module(module), name)
        except (ImportError, AttributeError):
            raise NotImplementedYet(f"{method} {path} isn't built yet in this branch.") from None
        return function(ws, **arguments)

    kind = inspect.Parameter.KEYWORD_ONLY
    call.__signature__ = inspect.Signature(
        [inspect.Parameter("ws", inspect.Parameter.POSITIONAL_ONLY), *(inspect.Parameter(p, kind, default=None)
                                                                       for p in parameters)])
    call.__name__ = name
    call.reference = reference
    return call


# ---- the build ---------------------------------------------------------------------------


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
    if getattr(ws, "kind", None) == "dbt_cloud":  # Part 12, NEW-1.9
        return f"Not synced yet. Run {command}."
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
    writes it, from another ml, or one MetricFlow refuses, such as a metric named
    twice) is NotBuilt, with the first line of why, never the file's text."""
    try:
        return ws.engine()
    except ProjectError as error:
        if isinstance(error, (NotBuilt, FileError)):
            raise
        raise NotBuilt(f"The last build can't be read ({_why(error)}). Run ml build.") from None
    except Exception as error:
        if not (_unreadable_build(error) or _metricflow_error(error)):
            raise
        raise NotBuilt(f"The last build can't be read ({_why(error)}). Run ml build.") from None


def _metricflow_error(error: BaseException) -> bool:
    """An error MetricFlow raised reading a manifest pydantic accepted: two metrics
    with one name, a measure it can't place (the F0-web review's note)."""
    module = type(error).__module__ or ""
    return module.startswith(("metricflow", "dbt_semantic_interfaces", "metricflow_semantic_interfaces"))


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


def _warehouse_unreadable(error: BaseException) -> bool:
    """A database error opening or reading the warehouse itself (a lock another
    program holds, a file cut short), not a metric's SQL: the F0-web review's ROB-2."""
    if type(error).__name__ in ("IOException", "SerializationException"):
        return True
    text = str(error)
    return any(mark in text for mark in ("Could not set lock", "Could not read enough bytes", "not a valid DuckDB",
                                         "database file", "Conflicting lock"))


def _why(error: BaseException) -> str:
    if isinstance(error, OSError):
        return error.strerror or type(error).__name__
    lines = str(error).strip().splitlines()
    return clip(lines[0], 160) if lines else type(error).__name__


def _reading(ws: Workspace, function: Callable[[], Any]) -> Any:
    """Runs a read of the warehouse, turning a warehouse that can't be opened or
    read into a 409 that says why, with no traceback."""
    from .warehouse import DatabaseError

    try:
        return function()
    except DatabaseError as error:
        if not _warehouse_unreadable(error):
            raise
        raise NotBuilt(f"The last build can't be read ({_why(error)}). Close the program using it, or run ml build.") \
            from None


# ---- what the page shows: the project and the list ----------------------------------------


def project_info(ws: Workspace, features: dict | None = None, served_target: object | None = None,
                 build_command: str | None = None) -> dict:
    """The project's name, target and build, for the top bar. `features` is what
    the server offers; the page's mount() options win over it. What the build
    recorded (build.json) wins over what this machine can tell. `served_target`
    is the Target served, for before its first build; `build_command` builds it
    ("ml build --target prod"), for the page to say."""
    built = is_built(ws)
    info = _build_info(ws) if built else {}
    data = info.get("data") if isinstance(info.get("data"), dict) else None
    built_at = (info.get("built_at") or _built_at(ws)) if built else None
    synced = info.get("source") == "dbt_cloud" or getattr(ws, "kind", None) == "dbt_cloud"
    target = info.get("target") or _target(served_target)
    offered = {"changeColors": True, **dict(features or {})}  # Q-EC1 answered (round 5): on by default
    if info.get("exports") and offered.get("exports") is not False:
        # The Exports view (D30.3): on when the build recorded exports, unless the server says no
        # (in the cloud, a role that may not explore). ml dev's features are fixed at start; builds aren't.
        offered["exports"] = True
    return {
        "name": ws.name,
        "title": ws.title,  # for people: the sidebar and the menus; `name` is the one in addresses
        "mlVersion": __version__,
        "target": target,
        "built": built,
        "olderBuild": older_build(ws),
        "buildCommand": build_command,
        "builtAt": built_at,
        "today": ws.today().isoformat(),
        "now": ws.now().isoformat(),
        "calendar": _calendar(ws),
        "timezone": info.get("timezone") or ws.timezone,
        "weekStart": "monday",
        "dataRange": {"first": data.get("first"), "last": data.get("last")} if data else None,
        "samples": _samples(info.get("ingestion")),
        "git": {key: (info.get("git") or {}).get(key) for key in ("repo", "sha", "branch")},
        "files": dict(ws.files),  # where a bookmark and a forecast are set
        "features": offered,
        "platform": {"win32": "windows", "darwin": "macos"}.get(sys.platform, "linux"),
        "units": _ranges.units(ws, _ranges.available_grains(ws)),
        "source": {"kind": "dbt_cloud" if synced else "build",
                   "label": (target or {}).get("label") if isinstance(target, dict) else None,
                   "verb": "Synced" if synced else "Built", "at": built_at},
    }


WAREHOUSES = {"duckdb": "DuckDB", "snowflake": "Snowflake", "dbt_cloud": "dbt Cloud"}


def warehouse(ws: Workspace, served_target: object | None = None, build_command: str | None = None) -> dict:
    """Where the project builds and what every number is read from: Developers > Warehouse. What the
    build recorded (build.json) wins over ml.yml, since the page shows that build; `served_target`
    adds what only this computer knows (the files, and where each setting came from). Never a secret."""
    info = _build_info(ws) if is_built(ws) else {}
    built = info.get("warehouse") if isinstance(info.get("warehouse"), dict) else {}
    target = info.get("target") if isinstance(info.get("target"), dict) else _target(served_target) or {}
    kind = built.get("type") or target.get("type") or "duckdb"
    name = target.get("name") or "local"
    chosen = "ml.yml"
    if build_command and "--target" in build_command:  # not the one ml.yml names (devserver/app.py's _build_command)
        chosen = "ML_TARGET" if os.environ.get("ML_TARGET") == name else "--target"
    body: dict[str, Any] = {"type": kind, "label": WAREHOUSES.get(kind, kind), "target": name, "chosenBy": chosen,
                            "builtAt": (info.get("built_at") or _built_at(ws)) if info else None,
                            "file": None, "bytes": None, "raw": None, "settings": []}
    if kind == "duckdb":
        body["bytes"] = _size(_warehouse_file(ws))
        path, raw = getattr(served_target, "path", None), getattr(served_target, "raw_path", None)
        if path is not None and raw is not None:  # a bundle's file is the host's own: it has no name here
            root = raw.parent.parent  # raw_path is always <project>/data/raw.duckdb
            body["file"] = _from(root, path)
            if _size(raw) is not None:
                body["raw"] = {"file": _from(root, raw), "bytes": _size(raw)}
        return body
    settings, origins = getattr(served_target, "settings", {}), getattr(served_target, "origins", {})
    keys = ("host", "environment_id") if kind == "dbt_cloud" else ("account", "database", "schema", "warehouse", "role")
    for key in keys:
        value = built.get(key) or settings.get(key)
        if value:
            body["settings"].append({"name": key, "value": str(value), "from": origins.get(key)})
    return body


def _size(path: Path | None) -> int | None:
    try:
        return path.stat().st_size if path is not None else None
    except OSError:
        return None


def _from(root: Path, path: Path) -> str:
    return Path(os.path.relpath(path, root)).as_posix()


def _calendar(ws: Workspace) -> dict | None:
    """GET /project's calendar (Part 11, D11.8): a fiscal calendar's kind, start and
    label; the calendar year is {"kind": "calendar"}."""
    from . import calendar

    return calendar.describe(ws).get("calendar") or {"kind": "calendar"}


def _samples(ingestion: object) -> list[str]:
    """The sources still on their offline samples, from build.json's ingestion."""
    if not isinstance(ingestion, list):
        return []
    return [str(i["source"]) for i in ingestion if isinstance(i, dict) and i.get("sample") and i.get("source")]


def samples_behind(ws: Workspace, metrics: Iterable[str], dimensions: Iterable[str] = ()) -> list[str]:
    """The sources still on their offline samples that these metrics or dimensions
    read, so a page says it only where sample data shows."""
    held = _samples(_build_info(ws).get("ingestion"))
    if not held:
        return []
    from . import catalog

    reached = catalog.sources_behind(catalog.load(ws), metrics, dimensions)
    return [source for source in held if source in reached]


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
        entry = {"name": name, "title": name, "description": None, "file": where, "origin": "file", "editable": False,
                 "version": None, "kind": "blocks", "error": None}
        try:
            about = ws.store.info(name)
        except Exception as error:  # a store row that can't be read is that dashboard's problem
            entry["error"] = {"message": f"{where}: its details can't be read ({clip(error, 120)}).", "line": None}
        else:
            entry.update(origin=about.origin, editable=about.editable,
                         version=about.version.version if about.version else None)
        try:
            dashboard = _parse(ws.store.read(name) or "", name, where)
            entry["title"], entry["description"], entry["kind"] = dashboard.title, dashboard.description, dashboard.kind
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


# ---- describe -------------------------------------------------------------------------------


def describe(ws: Workspace, name: str, version: int | None = None, build_command: str | None = None) -> dict:
    """What the page needs to draw a dashboard (2.5.4): its title and file, the
    date presets resolved, the grain and comparison options, the filters with
    their values, the blocks with their options and summaries, and the labels,
    formats and forecasts of its metrics. `build_command` is what a 409 says to
    run (ml dev fills it)."""
    dashboard = _dashboard(ws, name, version, build_command)
    engine = _engine(ws)
    today = ws.today()
    info = _build_info(ws)
    store = _store_info(ws, name)
    data = _data_range(ws)
    used = list(dict.fromkeys(m for b in dashboard.blocks
                              for m in [*(getattr(b, "metrics", ()) or ()), getattr(b, "sublabel", None)] if m))
    now, calendar = ws.now(), ws.calendar
    page = _page_range(dashboard, None, today, now=now, calendar=calendar)
    followed = any(_follows_grain(dashboard, b) for b in dashboard.blocks)
    available = set(_ranges.available_grains(ws, used))
    grains = [g for g in dashboard.grains if g in available]  # Hour where a metric is stored by hour (D11.1)

    def preset(phrase: str) -> dict:
        try:
            found = _ranges.resolve(phrase, today, now=now, calendar=calendar)
        except _ranges.RangeError as error:
            raise FileError(dashboard.file, dashboard.lines.get("dates", 1), str(error)) from None
        return {"phrase": found.phrase, "label": found.label, "start": _iso(found.start), "end": _iso(found.end),
                "grains": [g for g in grains if _ranges.grain_allowed(found, g)], **_ranges.extras(found)}

    blocks = []
    for index, block in enumerate(dashboard.blocks):
        blocks.append(_describe_block(ws, engine, dashboard, block, index, today, page))
    return {
        "project": ws.name,
        "name": dashboard.name,
        "title": dashboard.title,
        "description": dashboard.description,
        "file": dashboard.file,
        "origin": store["origin"],
        "editable": store["editable"],
        "version": version if version is not None else store["version"],
        "kind": dashboard.kind,
        "formatVersion": dashboard.version,
        # The higher of what the file's version: needs and what its features need, as save_dashboard
        # says it (contracts.md 2.7.4): ml 0.1 refuses a version 2 file that uses nothing from 0.2.
        "minMl": f"0.{max(dashboard.version, min_version(dashboard))}",
        "today": today.isoformat(),
        "dataRange": {"first": _iso(data[0]), "last": _iso(data[1])} if data else None,
        "dates": {"default": dashboard.dates, "presets": [preset(p) for p in dashboard.presets]},
        "grain": {"default": dashboard.grain, "options": grains, "followed": followed,
                  "labels": {g: grain_label(g) for g in grains}},
        "compare": {"default": dashboard.compare, "options": list(_ranges.COMPARE)},
        "time": dashboard.time,
        "colors": dashboard.colors,
        "changeColors": dashboard.change_colors,
        "filters": [_describe_filter(ws, engine, f) for f in dashboard.filter_specs] + _plus_filter(ws, dashboard),
        "blocks": blocks,
        "metrics": {m: _metric_payload(ws, engine, m, info) for m in used if m in engine.metrics},
        "provenance": _provenance(ws, dashboard),
        "freshness": _freshness(ws, dashboard),
        "samples": samples_behind(ws, used, _dimensions_used(dashboard)),
    }


def _dimensions_used(dashboard: Dashboard) -> list[str]:
    """The dimensions a dashboard splits or filters by."""
    split = [d for b in dashboard.blocks for d in [getattr(b, "by", None) or ()] for d in ([d] if isinstance(d, str) else d)]
    return list(dict.fromkeys([*split, *(f.dimension for f in dashboard.filter_specs)]))


GRAIN_LABELS = {"hour": "Hour", "day": "Day", "week": "Week", "month": "Month", "quarter": "Quarter", "year": "Year",
                "fiscal_month": "Fiscal month", "fiscal_quarter": "Fiscal quarter", "fiscal_year": "Fiscal year"}
# How long results and filter values are reused when neither the person, the URL
# nor the file says: metric-layer-ai's freshness defaults (Q-ED5, round 5; 12.4.8).
# The result cache that applies them, and the refresh: keys, are track P7's.
DEFAULT_REFRESH = "1d"
DEFAULT_VALUES_REFRESH = "1mo"
MAX_WINDOW = 20  # characters of a window a request names ("6h", "1mo", "live")


def grain_label(grain: str) -> str:
    """A grain as the grain switch names it: Day, Week, Fiscal quarter."""
    return GRAIN_LABELS.get(grain, str(grain).replace("_", " ").capitalize())


def _freshness(ws: Workspace, dashboard: Dashboard) -> dict:
    """The windows for the freshness editor (2.4.10, 12.4.8): what applies when the
    person and the URL choose nothing, the file's own (refresh:, values_refresh:)
    and the defaults (the environment's, then 1 day and 1 month)."""
    extra = dashboard.extra or {}
    own, values = extra.get("refresh"), extra.get("values_refresh")
    default = getattr(ws, "default_refresh", None) or DEFAULT_REFRESH
    return {"refresh": own or default, "valuesRefresh": values or DEFAULT_VALUES_REFRESH,
            "fileRefresh": own, "fileValuesRefresh": values,
            "defaults": {"refresh": default, "valuesRefresh": DEFAULT_VALUES_REFRESH}}


def _store_info(ws: Workspace, name: str) -> dict:
    try:
        about = ws.store.info(name)
    except Exception:  # noqa: BLE001 (the list says what's wrong with it)
        return {"origin": "file", "editable": False, "version": None}
    return {"origin": about.origin, "editable": about.editable,
            "version": about.version.version if about.version else None}


def _describe_filter(ws: Workspace, engine, spec: Filter) -> dict:
    from . import filters as filtering

    if "#" in spec.dimension:  # a metric condition or a segment (D13.6): no values to list
        return filtering.describe_entry(ws, spec)
    values = _reading(ws, lambda: ws.values(spec.dimension))
    return {
        "dimension": spec.dimension,
        "label": spec.label or engine.dimension_label(spec.dimension),
        "kind": _reading(ws, lambda: filtering.plain_kind(ws, spec, filter_kind(engine, spec.dimension))),
        "select": spec.select,
        "default": list(spec.default),
        "blank": spec.blank,
        "values": values,
        "truncated": len(values) >= _max_values(),
        "ops": _filter_ops(),
        "exclude": False,
        **{key: value for key, value in spec.extra.items()},
        **_reading(ws, lambda: filtering.number_facts(ws, spec)),  # a number filter's min, max and step (D13.6)
    }


def _plus_filter(ws: Workspace, dashboard: Dashboard) -> list[dict]:
    """+ Filter's entry in describe.filters[] (D13.1), from the filters module."""
    from . import filters as filtering

    return filtering.plus_filter(ws, dashboard)


def _filter_ops() -> list[str]:
    """The operators a category filter's picks can use here: D13's once Part 11's
    filters module writes them (PD2), else in alone, so the page offers Exclude
    only where the server applies it."""
    return ["in", "not_in", "is_null", "is_not_null"] if operators_built() else ["in"]


def _max_values() -> int:
    from .workspace import MAX_VALUES

    return MAX_VALUES


def _describe_block(ws: Workspace, engine, dashboard: Dashboard, block: Block, index: int, today: date,
                    page: _ranges.DateRange) -> dict:
    """A block's options as the page draws them, with its summary for the file's
    defaults. A block of a type another module adds gives what it has."""
    found = {"index": index, "key": str(index), "type": block.type, "metrics": list(getattr(block, "metrics", []))}
    if not isinstance(block, Block):
        for key, value in vars(block).items():
            if key not in found and key != "line" and _plain(value):
                found[key] = value
        found.setdefault("span", None)
        found.setdefault("height", None)
        found["summary"] = ""
        return found
    chart = dict(block.chart or {})
    found.update({
        "label": block.label, "title": block.title, "subtitle": block.subtitle,
        "sparkline": block.sparkline, "compare": block.compare or ("page" if block.type == "stat" else None),
        "note": block.note, "dates": block.dates, "grain": block.grain, "time": block.time or dashboard.time,
        "filters": block.filters, "by": block.by,
        "byLabel": _by_label(engine, block.by),
        "span": None, "height": None,
    })
    if block.type == "table":
        found["columns"] = [_column_payload(engine, c) for c in columns_of(block)]
        found["totals"] = block.totals is not False
        found["sort"] = sort_of(block)
        found["limit"] = limit_of(block)
    if block.type == "bar":
        found.update(sort=sort_of(block), limit=limit_of(block), sublabel=block.sublabel)
    if block.type in chartopts.TIME_CHARTS:
        found.update(stack=stack_of(block), limit=limit_of(block), sort=sort_of(block),
                     yZero=block.y_zero is not False if block.type != "column" else None,
                     forecastStyle=(block.forecast_style or "dashed") if block.type == "line" else None)
    if block.type == "footnote":
        found.update(text=block.text, forecastNote=block.forecast_note is not False)
    if chart:
        found["chart"] = _camel(chart)
    if block.extra:
        found["extra"] = block.extra
    try:
        now, calendar = ws.now(), ws.calendar
        block_range = _ranges.resolve(block.dates, today, now=now, calendar=calendar) if block.dates else page
        grain = block.grain or dashboard.grain
        compare = _stat_compare(block, dashboard.compare) if block.type == "stat" else "none"
        metric = engine.metrics.get(block.metrics[0]) if block.type == "stat" and block.metrics else None
        if metric is not None and metric.predicted and not block.dates:  # a predicted stat shows the days ahead
            ahead = _ahead_of(ws, engine, dashboard, block, block_range, today, opened=True)
            block_range = _days_ahead(*window_ahead(ws, engine, block.metrics[0], today, ahead), today) or block_range
            compare = "none" if block.compare in (None, "page") else compare
        elif not any(engine.metrics[m].predicted for m in block.metrics if m in engine.metrics):
            block_range = block_range.past or block_range
        compared = _ranges.compare(block_range, compare, today, now=now, calendar=calendar) \
            if compare != "none" else None
        from . import filters as filtering

        filters = filtering.default_picks({f.dimension: f for f in dashboard.filter_specs}, block.filters)
        found["summary"] = summary.block_summary(engine, block, range=block_range, grain=grain, compare=compared,
                                                 filters=filters, where=filtering.summary_tree(ws, dashboard, block),
                                                 as_of=None)
    except ProjectError:
        found["summary"] = ""
    return found


def _plain(value: object) -> bool:
    try:
        json.dumps(value)
    except (TypeError, ValueError):
        return False
    return True


def _camel(mapping: Mapping) -> dict:
    """Option names as the payloads spell them: right_type -> rightType."""
    def camel(key: str) -> str:
        head, *rest = key.split("_")
        return head + "".join(word.capitalize() for word in rest)

    return {camel(str(k)): v for k, v in mapping.items()}


def _by_label(engine, by: object) -> str | list[str] | None:
    if isinstance(by, str):
        return engine.dimension_label(by)
    if isinstance(by, list):
        return [engine.dimension_label(b) for b in by]
    return None


def _column_payload(engine, column: dict, spark: Mapping | None = None) -> dict:
    """A table's column. `spark` is what a sparkline column shows when that isn't what the
    file says: its grain, periods, and label in the words of that grain."""
    column = {**column, **(spark or {})}
    kind = column.get("kind")
    metric = column.get("metric")
    info = engine.metrics.get(metric) if metric else None
    if kind == "sparkline" and info is not None and not column.get("label"):
        column["label"] = grainwords.auto_label(info.label, column["grain"])
    found = {"key": column["key"], "kind": kind, "metric": metric,
             "label": column.get("label") or (info.label if info else column["key"])}
    if kind == "sparkline":
        found.update(grain=column["grain"], periods=column["periods"])
    elif info is not None:
        found.update(format=info.format, predicted=info.predicted)
    for key, value in column.items():
        found.setdefault(key, value)
    return found


def _metric_payload(ws: Workspace, engine, name: str, info: dict | None = None) -> dict:
    """A metric as describe and the Metrics page show it: label, format, the
    forecast facts of a predicted metric (2.4.9) and which way is good (12.2.8).
    `adds`: its days add up, so part of a week is less than a week (a rate's isn't)."""
    metric = engine.metrics[name]
    found = {
        "label": metric.label, "format": metric.format, "decimals": metric.decimals, "currency": metric.currency,
        "oneOf": dict(metric.one_of) if metric.one_of else None, "predicted": metric.predicted,
        "predicts": metric.predicts, "baseGrain": metric.base_grain, "needsTime": metric.needs_time,
        "kind": metric.kind, "adds": _adds(metric),
    }
    _with_good(found, ws, engine, name)
    if metric.predicted:
        forecast = _forecast_info(ws, name, info)
        found.update(
            method=forecast.get("method"),
            heldOutError=forecast.get("held_out_error"),
            heldOutTotalError=forecast.get("held_out_total_error"),
            forecast={"heldOutFirst": forecast.get("held_out_first"), "aheadFirst": forecast.get("ahead_first"),
                      "last": forecast.get("last")},
            heldOutTrainedThrough=forecast.get("held_out_trained_through"),
            trainedThrough=forecast.get("trained_through"),
        )
    return found


# The one word list the guess uses (Part 12, 12.2.8), down words first. P7-api's
# formats.GOOD_WORDS holds it once formats.py is merged; this is the same list.
GOOD_WORDS = {"down": ("cost", "spend", "cpa", "cac", "churn", "refund", "error", "latency"),
              "up": ("revenue", "profit", "margin", "sales", "gross_adds", "conversion", "user")}


def _matches(parts: list[str], word: str) -> bool:
    """A word matches a part it starts (refunds, churned); gross_adds matches two
    parts in a row."""
    pieces = word.split("_")
    return any(all(parts[i + j].startswith(piece) for j, piece in enumerate(pieces))
               for i in range(len(parts) - len(pieces) + 1))


def guess_good(name: str, label: str = "") -> str | None:
    """Which way is good, guessed from a metric's name where nobody said (Q-EC1,
    round 5): the name split at underscores, down words checked first, so
    revenue_churn and cost_per_user guess down, net_revenue and conversions up,
    and exchange_rate nothing."""
    words = getattr(_formats(), "GOOD_WORDS", None) or GOOD_WORDS
    parts = [part for part in str(name).lower().split("_") if part]
    for good in ("down", "up"):
        if any(_matches(parts, word) for word in words.get(good, ())):
            return good
    return None


def _formats():
    try:
        return importlib.import_module(".formats", __package__)
    except ImportError:
        return None


def _good(ws: Workspace, engine, name: str) -> str | None:
    return _good_from(ws, engine, name)[0]


def _with_good(found: dict, ws: Workspace, engine, name: str) -> dict:
    """`good`, and `goodGuessed: true` when nobody set it and it came from the
    metric's name (P1-page's request; absent when an admin set it)."""
    good, guessed = _good_from(ws, engine, name)
    found["good"] = good
    if guessed:
        found["goodGuessed"] = True
    return found


def _good_from(ws: Workspace, engine, name: str) -> tuple[str | None, bool]:
    """Which way is good for a metric (12.2.8), and whether it was guessed: what
    P7's formats module resolves (an override, the metric's meta, formats.yml's
    rules, then the guess) when it is merged; until then the metric's own meta
    (admins set it), then the guess from its name. `neutral` turns the guess off:
    never coloured. A predicted metric takes its metric's."""
    module = _formats()
    provenance = getattr(module, "provenance", None) if module is not None else None
    if provenance is not None:
        try:
            entry = (provenance(ws, name) or {}).get("good") or {}
        except ProjectError:
            entry = {}
        value = entry.get("value")
        if value in ("up", "down"):
            return value, entry.get("from") == "guess"
        if value == "neutral" or entry:
            return None, False
    metric = engine.metrics.get(name)
    if metric is None:
        return None, False
    source = engine.metrics.get(metric.predicts) if metric.predicts else None
    for info in (metric, source):
        good = (info.meta or {}).get("good") if info is not None else None
        if good in ("up", "down"):
            return good, False
        if good == "neutral":
            return None, False
    target = source or metric
    guessed = guess_good(target.name, target.label)
    return guessed, guessed is not None


def _forecast_info(ws: Workspace, name: str, info: dict | None = None) -> dict:
    """build.json's record of the prediction that makes a metric, or {}."""
    info = info if info is not None else _build_info(ws)
    for entry in info.get("predictions") or []:
        if isinstance(entry, dict) and entry.get("name") == name:
            return entry
    return {}


def _data_range(ws: Workspace) -> tuple[date, date] | None:
    data = _build_info(ws).get("data")
    if not isinstance(data, dict):
        return None
    try:
        return date.fromisoformat(str(data.get("first"))), date.fromisoformat(str(data.get("last")))
    except ValueError:
        return None


def _provenance(ws: Workspace, dashboard: Dashboard) -> str:
    """`dashboards/growth.yml · local · duckdb · built 18 Dec, 11:40` (in the cloud:
    `… · production · built 18 Dec, 11:40 from main@47b7927`)."""
    info = _build_info(ws)
    parts = [dashboard.file]
    target = info.get("target") if isinstance(info.get("target"), dict) else {}
    parts.append(str(info.get("environment") or target.get("label") or "local · duckdb"))
    built = info.get("built_at") or _built_at(ws)
    if built:
        try:
            moment = datetime.fromisoformat(str(built))
            zone = info.get("timezone") or ws.timezone
            if zone and moment.tzinfo is not None:
                from zoneinfo import ZoneInfo

                moment = moment.astimezone(ZoneInfo(zone))
            text = f"built {moment.day} {moment.strftime('%b')}, {moment.strftime('%H:%M')}"
        except ValueError:
            text = f"built {built}"
        git = info.get("git") if isinstance(info.get("git"), dict) else {}
        if info.get("environment") and git.get("sha"):
            text += f" from {git.get('branch') or 'commit'}@{str(git['sha'])[:7]}"
        parts.append(text)
    return " · ".join(parts)


# ---- block requests -------------------------------------------------------------------------

# The block request of contracts.md 2.5.4. Every key is optional; a missing one
# (or null) means the file's default.
REQUEST_KEYS = ("dates", "grain", "compare", "filters", "asOf", "version", "refresh", "where", "conditions",
                "segments")


@dataclass(frozen=True)
class Settings:
    """What one block runs with: the request over the file's defaults."""

    today: date  # the as-of date, or today
    as_of: date | None
    range: _ranges.DateRange  # the block's range: pinned, or the page's
    grain: str  # the block's grain: the one picked, else its own, else the page's
    compare: str  # none, previous_period or previous_year: the stat's own, or the page's
    filters: dict[str, object]  # the page filters that apply to this block, with their picks
    changed: frozenset[str]  # filters whose pick isn't the file's default
    refresh: bool = False
    now: datetime | None = None  # now in the project's zone: hours count from it (Part 11, D11)
    calendar: Any = None  # the project's calendar.Calendar: fiscal periods (Part 11, D11)
    request: Any = None  # filters.FilterRequest: where, conditions and segments too (D13.3)
    picked: str | None = None  # the grain somebody picked, when this block follows it (_follows_grain)
    ahead: _ranges.DateRange | None = None  # the dates as given, when they go past today; only forecasts use those days


@dataclass
class BlockRun:
    """What a block type's run function gets: the dashboard and the block, read
    from the file, and the request, checked. `start` and `end` are the range's
    first and last day (None for an open end); `filters` holds the values people
    picked, by dimension, each one of the dashboard's filters that applies to the
    block. `settings` has everything else (grain, comparison, as-of)."""

    ws: Workspace
    dashboard: Dashboard
    block: Any
    index: int
    preset: str
    start: date | None
    end: date | None
    filters: dict[str, list[str]]
    settings: Settings | None = None
    sql: bool = False  # a SQL view: compile each query instead of running it
    queries: list[dict] = field(default_factory=list)  # each query's purpose and time (or SQL)
    added_notes: list[str] = field(default_factory=list)  # notes the queries and filters gave
    shown: _ranges.DateRange | None = None  # the range a block showed, when not the page's (a forecast window)
    planner: dict | None = None  # how the planner split a request, when it did (NEW-22.3)
    conditions: dict = field(default_factory=dict)  # metric conditions' passing values, read once a run (D13.5)

    def query(self, purpose: str, metrics: Sequence[str], group_by: Sequence[str] = (), **options) -> Any:
        """Runs (or, for the SQL view, compiles) one engine query, recording its
        purpose and time for the status line."""
        return _query(self, purpose, metrics, group_by, **options)


RUNS: dict[str, Callable[[BlockRun], dict]] = {}
ENRICHERS: list[tuple[tuple[str, ...], Callable[[BlockRun, dict], None]]] = []


def register_block(type: str, run: Callable[[BlockRun], dict]) -> None:  # noqa: A002
    """Adds a block type, so a new type (track P7) plugs in without editing this
    file. run(BlockRun) returns the block's JSON, with "notes" (a list of text)."""
    RUNS[type] = run


def register_enricher(block_types: str | Sequence[str], function: Callable[[BlockRun, dict], None]) -> None:
    """After a block's own result is ready, `function(run, result)` may add keys,
    row fields, notes and queries (with their purpose) to it (Part 11: comparisons,
    bands, targets)."""
    types = (block_types,) if isinstance(block_types, str) else tuple(block_types)
    ENRICHERS.append((types, function))


def block(ws: Workspace, name: str, index: int, request: dict | None = None, build_command: str | None = None) -> dict:
    """One block's answer for a request like {"dates": "last_10_weeks", "grain":
    "week", "compare": "previous_period", "filters": {"brand__name": ["Aurora"]}}.
    A filter value may also be one string, and "", null or [] means All. asOf moves
    "today"; grain and compare must be ones the dashboard offers."""
    request = _request(request)
    dashboard = _dashboard(ws, name, _whole(request.get("version"), "version"), build_command)
    return run_block(ws, dashboard, _block_at(dashboard, name, index), request, index)


def block_sql(ws: Workspace, name: str, index: int, request: dict | None = None,
              build_command: str | None = None) -> dict:
    """What a block would run, for the same request: each query's purpose, its
    MetricFlow request in words and its SQL (2.5.4)."""
    request = _request(request)
    dashboard = _dashboard(ws, name, _whole(request.get("version"), "version"), build_command)
    found = run_block(ws, dashboard, _block_at(dashboard, name, index), request, index, sql=True)
    return {"queries": found["queries"]}


def _block_at(dashboard: Dashboard, name: str, index: int) -> Any:
    if not 0 <= index < len(dashboard.blocks):
        count = len(dashboard.blocks)
        span = f", 0 to {count - 1}" if count else ""
        raise NotFound(f"{name} has no block {index}. It has {count} block{'s' * (count != 1)}{span}.")
    return dashboard.blocks[index]


def run_block(ws: Workspace, dashboard: Dashboard, block: Any, request: dict | None = None, index: int = 0,
              sql: bool = False) -> dict:
    """Runs one block of a dashboard with a request (public: Explore runs its
    blocks through here, Part 12's 12.5.2 item 11). A build that lands while the
    block runs would mix two builds in one answer (the F0-web review's ROB-3), so
    a block whose data changed underneath it runs once more."""
    request = _request(request)
    engine = _engine(ws)
    run = _run(ws, engine, dashboard, block, request, index, sql)
    started = clock.perf_counter()
    for attempt in range(2):
        before = _stamp(ws)
        result = _reading(ws, lambda: _execute(run))
        if sql or attempt or _stamp(ws) == before:
            break
        run = _run(ws, _engine(ws), dashboard, block, request, index, sql)
    result["ms"] = round((clock.perf_counter() - started) * 1000)
    return result


def _stamp(ws: Workspace) -> object:
    """What changes when a build lands: the workspace's own data stamp, else the
    built metrics' time and the warehouse's stamp."""
    own = getattr(ws, "_data_stamp", None)
    try:
        if callable(own):
            return own()
        stamp = getattr(ws.warehouse, "stamp", None)
        manifest = ws.manifest.stat().st_mtime_ns if ws.manifest.exists() else None
        return manifest, stamp() if callable(stamp) else None
    except Exception:  # noqa: BLE001 (a stamp that can't be read: no rerun)
        return None


def _run(ws: Workspace, engine, dashboard: Dashboard, block: Any, request: dict, index: int, sql: bool) -> BlockRun:
    settings = _settings(ws, engine, dashboard, block, request)
    picked = {k: v for k, v in settings.filters.items()}
    return BlockRun(ws, dashboard, block, index, settings.range.phrase, settings.range.start, settings.range.end,
                    picked, settings, sql)


def _execute(run: BlockRun) -> dict:
    block = run.block
    runner = RUNS.get(block.type)
    if runner is None:
        raise NotImplementedYet(f"{block.type} blocks aren't built yet in this branch.")
    run.queries.clear()
    run.added_notes.clear()
    run.planner = None
    result = runner(run)
    result.setdefault("type", block.type)
    for types, enrich in ENRICHERS:
        if block.type in types:
            enrich(run, result)
    notes = list(dict.fromkeys([*result.get("notes", []), *run.added_notes]))
    result["notes"] = notes
    result.setdefault("truncated", False)
    result["queries"] = [*run.queries, *result.get("queries", [])] if not run.sql else list(run.queries)
    result.setdefault("rows", 0)
    if run.planner is not None and not run.sql:
        result["planner"] = run.planner
    if run.settings is not None and "summary" not in result and isinstance(block, Block):
        result["summary"] = _summary(run)
    if run.settings is not None and run.settings.picked and isinstance(block, Block):
        titles = _titles(run, result)
        if titles:
            result["titles"] = titles
    return result


def _titles(run: BlockRun, result: Mapping) -> dict:
    """The file's title and subtitle in the words of the grain a block shows, when somebody
    picked another one than they name: "Orders by week" is "Orders by quarter". Only what
    changed, so an answer without `titles` keeps the file's."""
    block = run.block
    if block.type in chartopts.TIME_CHARTS and result.get("grain"):
        was, now = block.grain or run.dashboard.grain, result["grain"]
    elif columns := _spark_columns(block):
        was = columns[0]["grain"]
        now = next((c["grain"] for c in result.get("columns", ()) if c.get("key") == columns[0]["key"]), was)
    else:
        return {}
    names = _names_of(run.ws.engine(), block.metrics)
    said = {key: grainwords.follow(getattr(block, key), was, now, names) for key in ("title", "subtitle")}
    return {key: text for key, text in said.items() if text != getattr(block, key)}


def _names_of(engine, metrics: Iterable[str]) -> list[str]:
    """The metrics' names and labels: words a title borrows from them stay (grainwords.follow)."""
    return [text for m in metrics for text in (m, engine.metrics[m].label if m in engine.metrics else "")]


def _summary(run: BlockRun) -> str:
    from . import filters as filtering

    s = run.settings
    engine = run.ws.engine()
    compared = None
    if run.block.type == "stat" and s.compare != "none" and run.shown is None and not _shows_ahead(run, run.block.metrics[0]):
        try:
            compared = _ranges.compare(s.range, s.compare, s.today, now=s.now, calendar=s.calendar)
        except _ranges.RangeError:
            compared = None
    try:
        ahead = s.ahead if any(engine.metrics[m].predicted for m in run.block.metrics if m in engine.metrics) else None
        if ahead is not None and ahead.phrase == s.range.phrase:  # version 1: the file's words
            ahead = None
        return summary.block_summary(engine, run.block, range=run.shown or ahead or s.range, grain=s.grain, compare=compared,
                                     filters=s.filters, where=filtering.summary_tree(run.ws, run.dashboard, run.block,
                                                                                     s.request), as_of=s.as_of)
    except ProjectError:
        return ""


def _query(run: BlockRun, purpose: str, metrics: Sequence[str], group_by: Sequence[str] = (), **options) -> Any:
    """`within` (default: the block's range) bounds a query that reads that range's
    own days by its first and last instant: ranges of hours (Part 11, D11.6)."""
    import pandas as pd

    _check_gone()
    within = options.pop("within", run.settings.range if run.settings is not None else None)
    if within is not None:
        options.update(_ranges.instants(within, options.get("start"), options.get("end")))
    engine = run.ws.engine()
    metrics = list(dict.fromkeys(metrics))
    group_by = list(dict.fromkeys(group_by))
    from . import filters as filtering

    if purpose != "condition" and filtering.nothing_passes(options.get("where"), metrics):
        frame = pd.DataFrame(columns=[*group_by, *metrics])  # no value passed a metric condition: no query (D13.5)
        frame.attrs["notes"] = []
        return frame
    if run.sql:
        requests = getattr(engine, "requests", None)
        if requests is None:  # an engine without MetricFlow's parts (dbt Cloud): its compiled text
            run.queries.append({"purpose": purpose, "metrics": metrics,
                                "request": {"metrics": metrics, "groupBy": group_by, "where": [],
                                            "start": _iso(options.get("start")), "end": _iso(options.get("end"))},
                                "sql": engine.compile(metrics, group_by, **options), "plan": None})
            requests = lambda *args, **kwargs: []  # noqa: E731
        for part, explained in requests(metrics, group_by, **options):
            run.queries.append({
                "purpose": purpose, "metrics": list(part.metrics),
                "request": {"metrics": list(part.metrics), "groupBy": list(part.group_by), "where": list(part.where),
                            "start": _iso(options.get("start")), "end": _iso(options.get("end")),
                            "orderBy": list(part.order_by), "limit": part.limit},
                "sql": explained.sql, "plan": _plan_tree(engine, explained, part)})
        frame = pd.DataFrame(columns=[*group_by, *metrics])
        frame.attrs["notes"] = []
        return frame
    started = clock.perf_counter()
    frame = engine.query(metrics, group_by, **options)
    run.queries.append({"purpose": purpose, "ms": round((clock.perf_counter() - started) * 1000)})
    run.added_notes.extend(frame.attrs.get("notes", []))
    requests = frame.attrs.get("requests") or []
    if len(requests) > 1 and (run.planner is None or len(requests) > run.planner["requests"]):
        run.planner = {"requests": len(requests), "why": _split_why(engine, requests),
                       "joinOn": list(frame.attrs.get("join_on") or [])}
    return frame


GRAIN_WORDS = {"day": "daily", "week": "weekly", "month": "monthly", "quarter": "quarterly", "year": "yearly"}


def _split_why(engine, requests: list[dict]) -> str:
    """Why one query became several MetricFlow requests, for the SQL view's note:
    "Gross adds is daily and Predicted visits is weekly." (NEW-22.3)."""
    def label(request: dict) -> str:
        name = request["metrics"][0]
        return engine.metrics[name].label if name in engine.metrics else name

    grains = {}
    for request in requests:
        grains.setdefault(request.get("grain"), request)
    if len(grains) > 1:
        words = [f"{label(r)} is {GRAIN_WORDS.get(g, str(g))}" for g, r in grains.items()]
        return " and ".join(words[:2]) + "."
    running = next((r for r in requests if r.get("reason") == "running"), None)
    if running is not None:
        return f"{label(running)} adds up over time, so it is read by {running.get('grain') or 'day'}."
    return f"{label(requests[-1])} has filters of its own."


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
    asked = request.get("refresh")
    if asked not in (None, True, False) and not (isinstance(asked, str) and 0 < len(asked) <= MAX_WINDOW):
        raise BadRequest("refresh is true, false, or the person's window, like 6h.")
    return request


def _today(ws: Workspace, request: dict) -> tuple[date, date | None]:
    as_of = _day(request.get("asOf"), "asOf")
    if as_of is not None and not _ranges.FIRST_DAY <= as_of <= _ranges.LAST_DAY:
        raise BadRequest(f"asOf must be a date from {_ranges.FIRST_DAY} to {_ranges.LAST_DAY}, like 2026-12-18.")
    return ws.today(as_of), as_of


def _phrase(value: object, key: str = "dates") -> _ranges.Spec:
    if not isinstance(value, str):
        raise BadRequest(f"{key} must be a date range, like last_30_days. {_ranges.EXAMPLES}")
    try:
        return _ranges.parse(value)
    except _ranges.RangeError as error:
        raise BadRequest(str(error), error.suggestions) from None


def _page_range(dashboard: Dashboard, request: dict | None, today: date, *, now: datetime | None = None,
                calendar: Any = None) -> _ranges.DateRange:
    value = (request or {}).get("dates")
    phrase = _phrase(value) if value is not None else dashboard.dates
    try:
        return _ranges.resolve(phrase, today, now=now, calendar=calendar)
    except _ranges.RangeError as error:
        if value is None:  # the file's own default
            raise FileError(dashboard.file, dashboard.lines.get("dates", 1), str(error)) from None
        raise BadRequest(str(error), error.suggestions) from None


def _stat_compare(block: Any, page: str) -> str:
    own = getattr(block, "compare", None) if getattr(block, "type", None) == "stat" else None
    return page if own in (None, "page") else own


def _follows_grain(dashboard: Dashboard, block: Any) -> bool:
    """Whether the page's grain switch changes a block: a chart over time, or a stat or a
    table with sparklines. A grain the file gives a block is where it starts; it doesn't
    hold the block there."""
    if _keeps_grain(dashboard, block):
        return False
    chart = getattr(block, "chart", None) or {}
    if getattr(block, "type", None) in chartopts.TIME_CHARTS and chartopts.x_dimension(chart) is None:
        return True
    return bool(getattr(block, "sparkline", None)) or bool(_spark_columns(block))


def _keeps_grain(dashboard: Dashboard, block: Any) -> bool:
    """A block that also pins its dates stands apart from the page's time controls, so it
    keeps the grain the file gives it. So do version 1's lines, which never had the switch."""
    own = getattr(block, "grain", None) or getattr(block, "sparkline", None) or _spark_columns(block)
    return bool(own) and (getattr(block, "dates", None) is not None or dashboard.version == 1)


def _spark_columns(block: Any) -> list[dict]:
    return [c for c in getattr(block, "columns", None) or () if isinstance(c, dict) and c.get("kind") == "sparkline"]


def _ahead_of(ws: Workspace, engine, dashboard: Dashboard, block: Any, found: _ranges.DateRange, today: date, *,
              opened: bool) -> _ranges.DateRange | None:
    """A block's dates when they go past today, for its forecasts; None when they stop at today.
    Version 1 has no words for looking ahead, so its dashboards open with the whole forecast, as
    they always did (`opened`: nobody has picked dates)."""
    if found.end is not None and found.end > today:
        return found
    if dashboard.version == 1 and opened and not getattr(block, "dates", None) and (found.end is None or found.end == today):
        predicted = [m for m in getattr(block, "metrics", None) or () if m in engine.metrics and engine.metrics[m].predicted]
        if lasts := [last for m in predicted if (last := forecast_window(ws, engine, m, today)[1])]:
            return replace(found, end=max(lasts), end_at=None, past=found)
    return None


def _settings(ws: Workspace, engine, dashboard: Dashboard, block: Any, request: dict) -> Settings:
    today, as_of = _today(ws, request)
    now, calendar = ws.now(), ws.calendar
    page = _page_range(dashboard, request, today, now=now, calendar=calendar)
    pinned = getattr(block, "dates", None)
    try:
        block_range = _ranges.resolve(pinned, today, now=now, calendar=calendar) if pinned else page
    except _ranges.RangeError as error:  # the file's pinned range: its error, on the block's line
        raise FileError(dashboard.file, getattr(block, "line", 1), str(error)) from None
    # Dates both ways: numbers, totals and comparisons read the part up to today, forecasts the rest.
    ahead = _ahead_of(ws, engine, dashboard, block, block_range, today, opened=request.get("dates") is None)
    block_range = block_range.past or block_range
    grain = request.get("grain")
    if grain is None:
        grain = dashboard.grain
    elif grain not in dashboard.grains:
        close = difflib.get_close_matches(str(grain), dashboard.grains, n=1)
        raise BadRequest(f"{dashboard.name} offers the grains {', '.join(dashboard.grains)}, not {shown(grain)}.", close)
    # The grain somebody picked wins over the block's own; the file's default is no pick.
    picked = grain if grain != dashboard.grain and not _keeps_grain(dashboard, block) else None
    grain = picked or getattr(block, "grain", None) or grain
    compare = request.get("compare")
    if compare is None:
        compare = dashboard.compare
    elif compare not in _ranges.COMPARE:
        close = difflib.get_close_matches(str(compare), _ranges.COMPARE, n=1)
        raise BadRequest(f"compare is one of {', '.join(_ranges.COMPARE)}, not {shown(compare)}.", close)
    picks, changed = _picked(request.get("filters"), dashboard, request)
    scope = getattr(block, "filters", None)
    if scope is not None:
        picks = {k: v for k, v in picks.items() if k in scope}
    from . import filters as filtering

    parsed = filtering.parse_request({key: request.get(key) for key in ("where", "conditions", "segments")}, dashboard)
    return Settings(today, as_of, block_range, grain, _stat_compare(block, compare), picks, frozenset(changed),
                    request.get("refresh") is True, now, calendar, parsed, picked, ahead)


def _picked(filters: object, dashboard: Dashboard, request: Mapping | None = None) \
        -> tuple[dict[str, object], set[str]]:
    """The filter values to apply: each filter's file default, then what the
    request picks ("", null and [] are All), read by Part 11's
    filters.parse_request (D13.3's one parser). A filter the dashboard doesn't
    have is a 400, unless its pick is All: a page that kept a pick from before the
    file changed can still choose All (the F0-web review's stale filter)."""
    from . import filters as filtering

    specs = {f.dimension: f for f in dashboard.filter_specs if "#" not in f.dimension}  # not conditions, segments
    defaults = filtering.default_picks(specs)  # op, exclude and blank too (D13.2)
    picked: dict[str, object] = dict(defaults)
    changed: set[str] = set()
    if filters is not None and not isinstance(filters, dict):
        raise BadRequest('filters maps dimension names to values, like {"brand__name": ["Aurora"]}.')
    kept = {d: v for d, v in (filters or {}).items() if d in specs or not _is_all(v)}
    body = {key: (request or {}).get(key) for key in ("where", "conditions", "segments")}
    found = filtering.parse_request({**body, "filters": kept if filters is not None else None}, dashboard)
    for dimension in kept:
        chosen = found.filters.get(dimension, [])
        spec = specs[dimension]
        if spec.select == "one" and isinstance(chosen, list) and len(chosen) != 1:
            raise BadRequest(f"{spec.label or dimension} takes one value.")
        if isinstance(chosen, list) and len(chosen) > _max_values():
            raise BadRequest(f"Pick at most {_max_values()} values of {dimension}.")
        if chosen:
            picked[dimension] = chosen
        else:
            picked.pop(dimension, None)
        if chosen != defaults.get(dimension, []):
            changed.add(dimension)
    return picked, changed


def _is_all(value: object) -> bool:
    """A pick of All: "", null, [] or a list of empty strings."""
    if value in (None, "", []):
        return True
    return isinstance(value, list) and all(v == "" for v in value)


def operators_built() -> bool:
    """Whether Part 11's filters module writes operators (not_in, blank, numbers):
    not while it is F0-seams-11's stub."""
    try:
        module = importlib.import_module(".filters", __package__)
    except ImportError:
        return False
    return getattr(module, "STUB", None) is None and hasattr(module, "where_clauses")


def _filterable(engine, metric: str) -> set[str]:
    """What a metric can be filtered by: its category dimensions and the entities
    that name a thing (2.4.4)."""
    rows = engine.row_entities(metric)
    names = {d for d in engine.dimensions(metric) if d not in engine.time_dimensions}
    reached = engine.entity_paths(metric)
    return names | {reached.get(e, e) for e in engine.entities(metric) if e not in rows}


def _condition(run: BlockRun, metrics: Sequence[str], group_by: Sequence[str], **options) -> Any:
    """A metric condition's own query (D13.5), recorded as "condition" for the
    status line. The SQL view reads it too, so the next query's SQL holds the
    values that pass rather than none."""
    frame = run.query("condition", metrics, group_by, **options)
    if run.sql:
        frame = _reading(run.ws, lambda: run.ws.engine().query(list(metrics), list(group_by), **options))
    return frame


def _where(run: BlockRun, metrics: Sequence[str]) -> dict[str, list[str]]:
    """Each metric's filter clauses, written by the filters module (D13.4, D13.5):
    the page filters that apply to it, the segments switched on, the metric
    conditions over the block's dates (recorded as "condition" queries), the
    block's where and + Filter. One that doesn't apply is skipped for that metric,
    with a note when it isn't the file's default (2.4.4)."""
    from . import filters as filtering

    request = replace(run.settings.request or filtering.FilterRequest(), filters=dict(run.filters))
    found: dict[str, list[str]] = {}
    for metric in dict.fromkeys(metrics):
        clauses = filtering.page_clauses(run.ws, run.dashboard, metric, request, (run.start, run.end),
                                         run.settings.changed, block=run.block, memo=run.conditions,
                                         query=lambda m, g, **o: _condition(run, m, g, **o))
        run.added_notes.extend(note for note in clauses.notes if note not in run.added_notes)
        found[metric] = clauses  # its nothing flag lets _query skip a query that keeps no row (D13.5)
    return found


# ---- the block types ------------------------------------------------------------------------


def _iso(day: object) -> str | None:
    if day is None:
        return None
    if isinstance(day, datetime):
        return day.date().isoformat()
    if isinstance(day, date):
        return day.isoformat()
    try:
        import pandas as pd

        if pd.isna(day):
            return None
        return pd.Timestamp(day).date().isoformat()
    except (TypeError, ValueError):
        return str(day)


def _number(value: object) -> float | int | None:
    if value is None:
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if math.isnan(number) or math.isinf(number):
        return None
    return int(number) if number.is_integer() and abs(number) < 2**53 else number


def _text(value: object) -> str | None:
    if value is None:
        return None
    try:
        import pandas as pd

        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, (date, datetime)):
        return _iso(value)
    return str(value)


def _range_payload(found: _ranges.DateRange, **extra: object) -> dict:
    payload = {"phrase": found.phrase, "label": found.label, "start": _iso(found.start), "end": _iso(found.end),
               **_ranges.extras(found)}
    payload.update({k: v for k, v in extra.items() if v is not None})
    return payload


def _actual_end(found: _ranges.DateRange, today: date) -> date | None:
    """Ranges end today for actuals (2.4.2 rule 2)."""
    if found.end is None or found.end > today:
        if found.start is None or found.start <= today:
            return today
    return found.end


def _forecast_window(run: BlockRun, metric: str) -> tuple[date | None, date | None]:
    """The predicted days this block shows: the ones its dates reach, and none when they stop at today."""
    return window_ahead(run.ws, run.ws.engine(), metric, run.settings.today, run.settings.ahead)


def window_ahead(ws: Workspace, engine, metric: str, today: date,
                 dates: _ranges.DateRange | None) -> tuple[date | None, date | None]:
    """forecast_window inside a range that goes past today; (None, None) for one that doesn't.
    A forecast by week or month keeps its whole periods only."""
    if dates is None or dates.end is None or dates.end <= today:
        return None, None
    first, last = forecast_window(ws, engine, metric, today)
    if first is None or last is None:
        return None, None
    if last > dates.end:
        last = _ranges.period_start(dates.end + timedelta(days=1), _forecast_grain(ws, engine, metric)) - timedelta(days=1)
    if dates.past is None and dates.start is not None:  # next_month: its own first day
        first = max(first, dates.start)
    return (first, last) if first <= last else (None, None)


def _forecast_grain(ws: Workspace, engine, metric: str) -> str:
    info = engine.metrics.get(metric)
    grain = _forecast_info(ws, metric).get("grain") or (info.base_grain if info is not None else "day")
    return grain if grain in _ranges.GRAINS else "day"


def _nothing_ahead(run: BlockRun, metric: str) -> None:
    """Why a forecast shows nothing, said on the block."""
    label, s = run.ws.engine().metrics[metric].label, run.settings
    if s.ahead is None:
        run.added_notes.append(f"{label} shows when the dates look ahead, like {_look_ahead(s.range)}.")
    else:
        run.added_notes.append(f"{label} has no days ahead of {_ranges.span(s.today, s.today)}.")


def _look_ahead(found: _ranges.DateRange) -> str:
    phrase = found.phrase if found.phrase.startswith(("last_", "this_")) and found.unit not in _ranges.SUBDAY else "last_90_days"
    return _ranges.parse(f"{phrase}_and_next_30_days").phrase


def forecast_window(ws: Workspace, engine, metric: str, today: date) -> tuple[date | None, date | None]:
    """A predicted metric's days ahead (2.4.2 rule 3): from the first predicted
    period that starts after today to the last day of its last period, so a
    weekly prediction sums whole weeks ahead, never the held-out week holding
    today. (None, None) when nothing is predicted after today."""
    entry = _forecast_info(ws, metric)
    grain = _forecast_grain(ws, engine, metric)
    last = _parse_day(entry.get("last")) or engine.last_day(metric)
    if last is None:
        return None, None
    end = _ranges.period_end(last, grain)
    try:
        first = _ranges.period_start(today + timedelta(days=1), grain)
        if first <= today:
            first = _ranges.shift(first, grain, 1)
    except (_ranges.RangeError, OverflowError):
        return None, None
    held_out = _parse_day(entry.get("held_out_first"))
    if held_out is not None and first < held_out:
        first = held_out
    if first > end:
        return None, None
    return first, end


def _days_ahead(start: date | None, end: date | None, today: date) -> _ranges.DateRange | None:
    """The forecast window as a range: "Next 14 days" when it starts tomorrow;
    None when nothing is ahead."""
    if start is None or end is None or end < start:
        return None
    days = (end - start).days + 1
    if start == today + timedelta(days=1) and days <= _ranges.MAX_COUNT:
        return _ranges.resolve(f"next_{days}_days", today)
    return _ranges.resolve(f"between_{start.isoformat()}_{end.isoformat()}", today)


NOTHING_AHEAD = {"phrase": None, "label": "No days ahead", "start": None, "end": None}


def _parse_day(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def _forecast_payload(run: BlockRun, metric: str, keys: Sequence[str]) -> dict:
    entry = _forecast_info(run.ws, metric)
    names = {"heldOutError": "held_out_error", "heldOutTotalError": "held_out_total_error", "method": "method",
             "heldOutTrainedThrough": "held_out_trained_through", "trainedThrough": "trained_through",
             "heldOutFirst": "held_out_first", "aheadFirst": "ahead_first", "last": "last"}
    from .methods import method_words

    return {**{key: entry.get(names[key]) for key in keys}, "methodNote": method_words(entry.get("method"))}


def _shows_ahead(run: BlockRun, metric: str) -> bool:
    """Whether a number is a forecast's days ahead: a predicted metric's, unless the block pins
    its own dates to one side of today."""
    pinned = run.block.dates and not (run.settings.ahead is not None and run.settings.ahead.past is not None)
    return run.ws.engine().metrics[metric].predicted and not pinned


def _stat(run: BlockRun) -> dict:
    """One number for the range, its comparison and its sparkline (2.5.4)."""
    engine = run.ws.engine()
    block, s = run.block, run.settings
    [metric] = block.metrics
    info = engine.metrics[metric]
    time = block.time or run.dashboard.time
    where = _where(run, [metric])
    if _shows_ahead(run, metric):
        start, end = _forecast_window(run, metric)
        shown_range = _days_ahead(start, end, s.today)
        if shown_range is None:  # the dates stop at today, or its forecast ends before tomorrow (an asOf past it)
            _nothing_ahead(run, metric)
            return {"type": "stat", "range": dict(NOTHING_AHEAD), "value": None, "compare": None,
                    "sparkline": None, "rows": 0,
                    "forecast": _forecast_payload(run, metric, ("heldOutError", "heldOutTotalError", "method",
                                                                "heldOutTrainedThrough", "trainedThrough"))}
    else:
        start, end = s.range.start, (s.range.end if info.predicted else _actual_end(s.range, s.today))
        shown_range = s.range
    run.shown = shown_range if shown_range is not s.range else None
    frame = run.query("rows", [metric], [], start=start, end=end, where=where, time=time)
    value = _number(frame[metric].iloc[0]) if len(frame) and metric in frame else None
    result: dict = {"type": "stat", "range": _range_payload(shown_range), "value": value, "compare": None,
                    "sparkline": None, "forecast": None, "rows": 1}
    if info.predicted:
        result["forecast"] = _forecast_payload(run, metric, ("heldOutError", "heldOutTotalError", "method",
                                                             "heldOutTrainedThrough", "trainedThrough"))
    how = s.compare
    if info.predicted and block.compare in (None, "page"):
        how = "none"  # comparisons are off for predicted metrics unless the block sets one (rule 12)
    if how != "none":
        result["compare"] = _stat_compare_payload(run, metric, how, shown_range, value, where, time)
    if block.sparkline:
        result["sparkline"] = _sparkline(run, metric, block.sparkline, shown_range, where, time)
    return result


def _stat_compare_payload(run: BlockRun, metric: str, how: str, shown_range: _ranges.DateRange,
                          value: object, where: dict, time: str) -> dict | None:
    engine = run.ws.engine()
    info = engine.metrics[metric]
    if (engine.time_dimensions_of(metric).get(time) or info.base_grain) not in _ranges.SUBDAY:
        shown_range = _ranges.days_of(shown_range)  # a range of hours shows a daily metric's whole days: compare those
    try:
        compared = _ranges.compare(shown_range, how, run.settings.today, now=run.settings.now,
                                   calendar=run.settings.calendar)
    except _ranges.RangeError as error:
        run.added_notes.append(str(error))
        return None
    if compared is None:
        run.added_notes.append(_ranges.OPEN_RANGE)
        return None
    target, label = metric, f"vs {compared.label}"
    if info.predicted and info.predicts in engine.metrics:  # the actual metric over the comparison range
        target = info.predicts
        label = f"vs actual {_ranges.span(compared.start, compared.end, run.settings.today)}"
        where = _where(run, [target])
    frame = run.query("compare", [target], [], start=compared.start, end=compared.end, where=where, time=time,
                      within=compared)
    previous = _number(frame[target].iloc[0]) if len(frame) and target in frame else None
    change, kind = _change(value, previous, info.format)
    good, guessed = _good_from(run.ws, engine, metric)
    direction = None
    if change is not None and good is not None:
        if abs(change) < (0.0005 if kind == "ratio" else 0.00005):
            direction = "same"
        else:
            direction = "better" if (change > 0) == (good == "up") else "worse"
    found = {"how": how, "label": label, "range": {"start": _iso(compared.start), "end": _iso(compared.end)},
             "value": previous, "change": change, "changeKind": kind, "direction": direction,
             "caption": summary.compare_text(compared)}
    if guessed and direction in ("better", "worse"):
        found["guessed"] = True
    return found


def _change(current: object, previous: object, format: str) -> tuple[float | None, str]:
    """(current − previous) / |previous|, empty when previous is 0 or missing; for
    percent metrics the difference in points (2.4.3)."""
    if format == "percent":
        if current is None or previous is None:
            return None, "points"
        return round(float(current) - float(previous), 6), "points"
    if current is None or previous in (None, 0):
        return None, "ratio"
    return round((float(current) - float(previous)) / abs(float(previous)), 6), "ratio"


def _grain_for(engine, metrics: Sequence[str], grain: str, time: str) -> str:
    """The grain a group of metrics is shown by: the one asked for, unless a metric
    is stored by a coarser one (2.4.2 rule 8)."""
    shown = grain
    for metric in metrics:
        stored = engine.time_dimensions_of(metric).get(time) or engine.metrics[metric].base_grain
        if stored in _ranges.RANK and _ranges.RANK[stored] > _ranges.RANK[shown]:
            shown = stored
    return shown


MOST_POINTS = 90  # a sparkline is about 100 pixels wide: more points than this are noise


def _spark_grain(run: BlockRun, metric: str, options: Mapping, time: str) -> str:
    """The grain a sparkline shows: the one picked, else the file's, or the metric's own
    when it is stored by a coarser one."""
    return _grain_for(run.ws.engine(), [metric], run.settings.picked or options["grain"], time)


def _spark_periods(run: BlockRun, options: Mapping, grain: str, start: date | None, end: date) -> int:
    """How many periods a sparkline shows: what the file says, until somebody picks a grain.
    Then it shows the page's range by that grain (the last 4 years by quarter: 16 or 17
    quarters), never fewer than spark_periods or more than MOST_POINTS. A file that sets
    `periods` itself keeps them."""
    count = int(options["periods"])
    if not run.settings.picked or options.get("fixed") or start is None or start > end:
        return count
    if grain in _ranges.SUBDAY:
        held = ((end - start).days + 1) * {"hour": 24, "minute": 1440, "second": 86400}[grain]
    else:
        held, first = 1, _ranges.period_start(end, grain, run.settings.calendar)
        while first > start and held < MOST_POINTS:
            first, held = _ranges.shift(first, grain, -1, run.settings.calendar), held + 1
    return max(spark_periods(grain), min(held, MOST_POINTS))


def _sparkline(run: BlockRun, metric: str, options: Mapping, shown: _ranges.DateRange, where: dict, time: str,
               by: Sequence[str] = ()) -> Any:
    """A sparkline's periods, ending in the one holding the range's end: {"grain", "periods",
    "points": [[period, value]], "partial": {...}}, and "labels" when the periods have names of
    their own. With `by`, "points" is a mapping from each row's values to its points."""
    engine = run.ws.engine()
    s = run.settings
    grain = _spark_grain(run, metric, options, time)
    data = _data_range(run.ws)
    end = shown.end or (data[1] if data else s.today)
    if not engine.metrics[metric].predicted:
        end = min(end, s.today)
    count = _spark_periods(run, options, grain, shown.start or (data[0] if data else None), end)
    span = _ranges.periods_ending(end, grain, count, s.today, now=s.now, calendar=s.calendar)
    column = f"{time}__{grain}"
    frame = run.query("sparkline", [metric], [column, *by], start=span.start, end=end, where=where, time=time,
                      within=span)
    found = {"grain": grain, "periods": count, "points": [],
             "partial": _partial(span, grain, s.today, now=s.now, calendar=s.calendar)}
    rows: dict[tuple, list] = {}
    if len(frame):
        for _, r in frame.sort_values(column).iterrows():
            key = tuple(_text(r[d]) for d in by)
            rows.setdefault(key, []).append([_period(r[column], grain, run.ws), _number(r[metric])])
    found["points"] = rows if by else rows.get((), [])
    labels = _ranges.labels({period for points in rows.values() for period, _ in points}, grain, s.calendar,
                            run.ws.timezone)
    if labels:
        found["labels"] = labels
    return found


def _partial(span: _ranges.DateRange, grain: str, today: date, *, now: datetime | None = None,
             calendar: Any = None) -> dict:
    """The periods of a span that are partial or hold today: {period: {days, of, toDate}}
    (hours: {minutes, of, toDate}, Part 11, D11.6)."""
    found = {}
    for bucket in _ranges.buckets(span, grain, today, now=now, calendar=calendar):
        if bucket.partial or bucket.to_date:
            found[bucket.key] = bucket.payload()
    return found


def _period(value: object, grain: str, ws: Workspace) -> str | None:
    """A period read from the warehouse, as payloads key it: its first day, or for
    hours its first instant with the zone's offset (Part 11, D11.5)."""
    return _ranges.period_key(value, grain, ws.timezone) or _iso(value)


def _series_chart(run: BlockRun) -> dict:
    """line, area and column: metrics over time (or along a dimension), grouped by `by`, with
    a right axis. A predicted metric shows only when the dates look ahead, as far as they do:
    by its own grain, with its held-out days beside the actuals; by a longer one, as whole
    periods (_whole_periods)."""
    engine = run.ws.engine()
    block, s = run.block, run.settings
    chart = block.chart or {}
    x = chartopts.x_dimension(chart)
    if x is not None:
        return _dimension_chart(run, x)
    time = block.time or run.dashboard.time
    right = list(chart.get("right", ()))
    left = [m for m in block.metrics if m not in right]
    data = _data_range(run.ws)
    start = s.range.start or (data[0] if data else None)
    predicted = [m for m in block.metrics if engine.metrics[m].predicted]
    query_end = s.range.end
    if predicted and s.ahead is None and not block.dates:
        if len(predicted) == len(block.metrics):  # nothing else to show: say why it is empty
            _nothing_ahead(run, predicted[0])
        left, right = ([m for m in side if m not in predicted] for side in (left, right))
        predicted = []
    if predicted and s.ahead is not None:
        lasts = [d for m in predicted if (d := _forecast_window(run, m)[1])]
        if lasts:
            query_end = max([*(d for d in [s.range.end] if d), *lasts])
        for m in predicted:
            last = forecast_window(run.ws, engine, m, s.today)[1]
            if last is not None and last < s.ahead.end:
                run.added_notes.append(f"{engine.metrics[m].label} ends on {_ranges.span(last, last, s.today)}, before the dates do.")
    whole: dict[str, dict] = {}  # predicted metrics shown by a longer grain than theirs: {metric: _whole_periods' answer}
    actual_end = _actual_end(s.range, s.today)
    rows: dict[str, dict] = {}
    series: list[dict] = []
    grains_used = set()
    for metrics, axis in ((left, "left"), (right, "right")):
        if not metrics:
            continue
        kind = block.type if axis == "left" else chart.get("right_type", block.type)
        stack = stack_of(block) if axis == "left" else chart.get("right_stack", False)
        split = block.by if axis == "left" else chart.get("right_by")
        if run.dashboard.version == 1 and block.type == "line":
            split = None  # version 1 lines ignored by
        for metric in metrics:
            info = engine.metrics[metric]
            grain = _grain_for(engine, [metric], s.grain, time)
            if grain != s.grain:
                run.added_notes.append(f"{info.label} is {_grain_word(grain)}, so it is shown by {grain}.")
            grains_used.add(grain)
            end = query_end if info.predicted else actual_end
            column = f"{time}__{grain}"
            where = _where(run, [metric])
            if info.predicted and _by_longer(run, metric, grain):
                whole[metric] = found = _whole_periods(run, metric, grain, time, where, split, bool(stack))
                for value in found["values"]:
                    key = f"{metric}|{value}" if split else metric
                    series.append({"key": key, "metric": metric, "label": value if split else "Predicted" if len(predicted) == 1 else info.label,
                                   **({"value": value} if split else {}), "predicted": True, "axis": axis, "type": kind, "stack": stack})
                    for period, number in found["rows"][value].items():
                        rows.setdefault(period, {})[key] = number
                continue
            if split:
                values = _top_values(run, metric, split, start, end, where, time, limit_of(block) or 10)
                frame = run.query("rows", [metric], [column, split], start=start, end=end, where=where, time=time)
                held = {_text(r[split]) for _, r in frame.iterrows() if _number(r[metric]) is not None} if len(frame) else set()
                for value in (v for v in values if v in held or not held):  # a value with no number has no line, nor a name in the legend
                    key = f"{metric}|{value}"
                    series.append({"key": key, "metric": metric, "label": value, "value": value,
                                   "predicted": info.predicted, "axis": axis, "type": kind, "stack": stack})
                for _, r in frame.iterrows() if len(frame) else ():
                    value = _text(r[split])
                    if value in values:
                        rows.setdefault(_period(r[column], grain, run.ws), {})[f"{metric}|{value}"] = _number(r[metric])
            else:
                purpose = "forecast" if info.predicted else "rows"
                frame = run.query(purpose, [metric], [column], start=start, end=end, where=where, time=time)
                label = info.label
                if info.predicted and len(predicted) == 1:
                    label = "Predicted"  # beside the metric it predicts; two forecasts keep their own names
                series.append({"key": metric, "metric": metric, "label": label, "predicted": info.predicted,
                               "axis": axis, "type": kind, "stack": stack})
                for _, r in frame.iterrows() if len(frame) else ():
                    rows.setdefault(_period(r[column], grain, run.ws), {})[metric] = _number(r[metric])
    keys = [entry["key"] for entry in series]
    ordered = [{"period": period, **{k: rows[period].get(k) for k in keys}} for period in sorted((p for p in rows if p), key=_ranges.period_order)]
    max_rows = run.ws.limits.max_rows
    truncated = len(ordered) > max_rows
    partial = {}
    if whole and set(whole) == set(predicted):  # whole periods only: none of them is cut by the end of the dates
        lasts = [found["last"] for found in whole.values() if found["last"]]
        query_end = max([*lasts, *(d for d in [s.range.end] if d)], default=query_end)
    for grain in sorted(grains_used, key=_ranges.RANK.__getitem__):
        actual_last = actual_end or (data[1] if data else None)
        if start is not None and actual_last is not None and start <= actual_last:
            span = s.range if _ranges.instants(s.range, start, actual_last) else \
                _ranges.DateRange("span", "", start, actual_last, None, True, s.today)  # a range of hours: its own
            partial.update(_partial(span, grain, s.today, now=s.now, calendar=s.calendar))
        if predicted and query_end is not None and (actual_last is None or query_end > actual_last):
            ahead_start = actual_last + timedelta(days=1) if actual_last is not None else start
            if ahead_start is not None and ahead_start <= query_end:
                span = _ranges.DateRange("span", "", ahead_start, query_end, None, False, s.today)
                for period, facts in _partial(span, grain, s.today, now=s.now, calendar=s.calendar).items():
                    partial.setdefault(period, facts)  # the bucket holding today keeps the actuals' days
    if s.today.isoformat() in partial and "day" in grains_used and _by_the_hour(run, block.metrics):
        partial[s.today.isoformat()]["now"] = f"{s.now:%H:%M}"  # today isn't over: its total runs up to now
    result = {
        "type": block.type,
        "range": _range_payload(s.range, queryEnd=_iso(query_end) if query_end != s.range.end else None),
        "grain": s.grain if len(grains_used) <= 1 and s.grain in grains_used else
        (sorted(grains_used, key=_ranges.RANK.__getitem__)[-1] if grains_used else s.grain),
        "series": series, "rows": ordered[:max_rows], "partial": partial, "today": s.today.isoformat(),
        "forecast": None, "truncated": truncated,
    }
    labels = _ranges.labels(rows, result["grain"], s.calendar, run.ws.timezone)
    if labels:
        result["labels"] = labels
    if predicted and any(entry["predicted"] for entry in series):
        result["forecast"] = _forecast_payload(run, predicted[0], ("heldOutError", "heldOutFirst", "aheadFirst", "last"))
        if s.ahead is not None and result["forecast"]["last"]:
            result["forecast"]["last"] = min(result["forecast"]["last"], _iso(query_end) or result["forecast"]["last"])
        if whole:
            result["forecast"].update(whole=True, heading=next((f["heading"] for f in whole.values() if f["heading"]), None),
                                      soFar={(f"{m}|{v}" if v is not None else m): n for m, f in whole.items() for v, n in f["so_far"].items()})
    result["rowCount"] = len(ordered[:max_rows])  # the status line's count: rows here are the periods
    return result


def _by_longer(run: BlockRun, metric: str, grain: str) -> bool:
    """Whether a daily forecast is shown by a longer grain and can be added up into it."""
    info = run.ws.engine().metrics[metric]
    base = run.ws.engine().metrics.get(info.predicts or "")
    return run.settings.ahead is not None and run.settings.ahead.past is not None and base is not None and _adds(base) \
        and _forecast_grain(run.ws, run.ws.engine(), metric) == "day" and _ranges.RANK[grain] > _ranges.RANK["day"]


def _whole_periods(run: BlockRun, metric: str, grain: str, time: str, where: dict, split: str | None, stacked: bool) -> dict:
    """A daily forecast by week, month, quarter or year: only the periods it fills. The one we
    are in is what happened so far plus what is predicted for the rest, today's too ("where this
    quarter is heading"); a period the forecast covers in part would read as a fall, so it is left out.
    {"values": [None] or the split's, "rows": {value: {period: number}}, "heading": the period we
    are in when it is shown, "so_far": {value: its actual part}, "last": the last day shown}."""
    engine, s = run.ws.engine(), run.settings
    first, last = _forecast_window(run, metric)
    empty = {"values": [], "rows": {}, "heading": None, "so_far": {}, "last": None}
    current = _ranges.period_start(s.today, grain, s.calendar)
    ends = _ranges.period_end(s.today, grain, s.calendar)
    if first is None:
        _nothing_ahead(run, metric)
        return empty
    # The days left of this period are all predicted, and the dates hold the ones already gone.
    joins = last >= ends and (first == s.today + timedelta(days=1) or ends == s.today) and (s.range.start is None or s.range.start <= current)
    column, by = f"{time}__{grain}", [split] if split else []
    frame = run.query("forecast", [metric], [column, *by], start=first, end=last, where=where, time=time)
    rows: dict[str | None, dict] = {}
    so_far: dict[str | None, float] = {}
    shown_to = None
    for _, r in frame.iterrows() if len(frame) else ():
        period, value, number = _period(r[column], grain, run.ws), _text(r[split]) if split else None, _number(r[metric])
        day = date.fromisoformat(period[:10])
        until = _ranges.period_end(day, grain, s.calendar)
        if until > last or (day == current and not joins) or number is None or (split and value is None):
            continue
        rows.setdefault(value, {})[period] = number
        shown_to = max(shown_to or until, until)
    heading = current.isoformat() if joins and any(current.isoformat() in found for found in rows.values()) else None
    if heading:
        base = engine.metrics[metric].predicts
        gone = _ranges.resolve(f"between_{current}_{s.today}", s.today, now=s.now, calendar=s.calendar)  # up to now, as the actuals are
        actual = run.query("so_far", [base], by, start=current, end=s.today, where=where, time=time, within=gone)
        def by_value(found, name: str) -> dict:
            pairs = {_text(r[split]) if split else None: _number(r[name]) for _, r in found.iterrows()} if len(found) else {}
            return {value: number for value, number in pairs.items() if number is not None}

        # Today isn't over: what its own prediction still expects of it counts as to come.
        today = {"start": s.today, "end": s.today, "where": where, "time": time}
        now = by_value(run.query("so_far", [base], by, within=_ranges.resolve("today", s.today, now=s.now), **today), base)
        expected = by_value(run.query("so_far", [metric], by, **today), metric)
        for value, number in by_value(actual, base).items():
            if heading in rows.get(value, {}):
                so_far[value] = number
                left = max(0, expected.get(value, 0) - now.get(value, 0))
                rows[value][heading] += left if stacked else left + number  # stacked, the actual part is under it
    if not rows:
        name = grain.replace("_", " ")
        run.added_notes.append(f"No forecast by {name} yet: these dates end before this {name} does. Look further ahead, or show "
                               "it by day.")
        return empty
    order = sorted(rows, key=lambda v: -sum(float(n) for n in rows[v].values()))[:limit_of(run.block) or 10]
    return {"values": order, "rows": rows, "heading": heading, "so_far": so_far, "last": shown_to}


def _by_the_hour(run: BlockRun, metrics: Sequence[str]) -> bool:
    """Whether an actual metric among these is stored finer than a day, so today's total still grows."""
    found = run.ws.engine().metrics
    return any(getattr(found[m], "base_grain", None) in _ranges.SUBDAY for m in metrics if not found[m].predicted)


def _grain_word(grain: str) -> str:
    return {"day": "daily", "week": "weekly", "month": "monthly", "quarter": "quarterly",
            "year": "yearly"}.get(grain, f"stored by {grain}")  # "Site visits is stored by hour" (12.2.11 rule 4)


def _top_values(run: BlockRun, metric: str, by: str, start, end, where: dict, time: str, limit: int) -> list[str]:
    """The `limit` values of `by` with the largest totals of the metric, from the
    engine (a ratio's total is a ratio of totals)."""
    frame = run.query("totals", [metric], [by], start=start, end=end, where=where, time=time,
                      order_by=[f"-{metric}"], limit=limit + 1)
    values = [_text(v) for v in frame[by]] if len(frame) else []
    if len(values) > limit:
        label = run.ws.engine().dimension_label(by).lower()
        run.added_notes.append(f"Showing the {limit} {label} values with the largest totals.")
    return [v for v in values[:limit] if v is not None]


def _dimension_chart(run: BlockRun, x: str) -> dict:
    """A chart along a dimension (12.2.2): one point or column per value, sorted
    and cut; each axis is one query, joined on the x axis."""
    engine = run.ws.engine()
    block, s = run.block, run.settings
    chart = block.chart or {}
    right = list(chart.get("right", ()))
    left = [m for m in block.metrics if m not in right]
    time = block.time or run.dashboard.time
    sort = sort_of(block)
    limit = limit_of(block)
    rows: dict[str, dict] = {}
    series = []
    for metrics, axis in ((left, "left"), (right, "right")):
        if not metrics:
            continue
        kind = block.type if axis == "left" else chart.get("right_type", block.type)
        end = _actual_end(s.range, s.today)
        frame = run.query("rows", metrics, [x], start=s.range.start, end=end, where=_where(run, metrics), time=time)
        for metric in metrics:
            info = engine.metrics[metric]
            series.append({"key": metric, "metric": metric, "label": info.label, "predicted": info.predicted,
                           "axis": axis, "type": kind, "stack": stack_of(block) if axis == "left" else False})
        for _, r in frame.iterrows() if len(frame) else ():
            entry = rows.setdefault(_text(r[x]), {"x": _text(r[x])})
            for metric in metrics:
                entry[metric] = _number(r[metric])
    found = [r for r in rows.values() if r["x"] is not None]
    key = sort.lstrip("-") if sort else None
    descending = bool(sort and sort.startswith("-"))
    if key:
        column = "x" if key == x else key
        present = [r for r in found if r.get(column) is not None]
        missing = [r for r in found if r.get(column) is None]
        present.sort(key=lambda r: (r[column] if column != "x" else str(r[column])), reverse=descending)
        found = present + missing
    truncated = limit is not None and len(found) > limit
    found = found[:limit] if limit is not None else found
    return {"type": block.type, "range": _range_payload(s.range),
            "x": {"kind": "dimension", "name": x, "label": engine.dimension_label(x)},
            "series": series, "rows": found, "rowCount": len(found), "truncated": truncated,
            "sort": {"key": key, "descending": descending} if key else None}


def _table(run: BlockRun) -> dict:
    """Metrics grouped by dimensions (or one row of totals), with sparkline
    columns, predicted columns showing the days ahead, totals from the engine and
    the file's sort and limit (2.5.4)."""
    engine = run.ws.engine()
    block, s = run.block, run.settings
    time = block.time or run.dashboard.time
    by = block.by if isinstance(block.by, list) else [block.by] if block.by else []
    columns = columns_of(block)
    metric_columns = [c for c in columns if c["kind"] == "metric"]
    actual = [c["metric"] for c in metric_columns if not _shows_ahead(run, c["metric"])]
    ahead = [c["metric"] for c in metric_columns if c["metric"] not in actual]
    sort = sort_of(block)
    key = sort.lstrip("-") if sort else None
    descending = bool(sort and sort.startswith("-"))
    limit = limit_of(block) or 100
    max_rows = run.ws.limits.max_rows
    end = _actual_end(s.range, s.today)
    dates = {d: found[1] for d in by if (found := date_column(d))}  # {metric_time__day: day}

    def split(r, d: str) -> str | None:
        return _period(r[d], dates[d], run.ws) if d in dates else _text(r[d])

    rows: dict[tuple, dict] = {}
    order: list[tuple] = []
    truncated = False
    if actual:
        options = {}
        if key in actual or key in by:
            options = {"order_by": [sort], "limit": min(limit, max_rows) + 1}
            if date_column(key):  # many rows share a day: the other columns settle their order, so it never changes
                options["order_by"] += [f"{'-' * descending}{d}" for d in by if d != key]
        frame = run.query("rows", actual, by, start=s.range.start, end=end, where=_where(run, actual), time=time,
                          **options)
        for _, r in frame.iterrows() if len(frame) else ():
            ident = tuple(split(r, d) for d in by)
            rows[ident] = dict(zip(by, ident)) | {m: _number(r[m]) for m in actual}
            order.append(ident)
    windows = {}
    for metric in ahead:
        start, last = _forecast_window(run, metric)
        windows[metric] = (start, last)
        if start is None:
            _nothing_ahead(run, metric)
            for row in rows.values():
                row[metric] = None
            continue
        frame = run.query("forecast", [metric], by, start=start, end=last, where=_where(run, [metric]), time=time)
        for _, r in frame.iterrows() if len(frame) else ():
            ident = tuple(split(r, d) for d in by)
            if ident not in rows:
                if actual:
                    continue  # rows are the actuals' rows; a value with no actuals isn't added
                rows[ident] = dict(zip(by, ident))
                order.append(ident)
            rows[ident][metric] = _number(r[metric])
    found = [rows[i] for i in dict.fromkeys(order)]
    if key and not (key in actual or key in by):  # sorted by a column the engine didn't sort: blanks last
        present = [r for r in found if r.get(key) is not None]
        missing = [r for r in found if r.get(key) is None]
        present.sort(key=lambda r: r[key], reverse=descending)
        found = present + missing
    truncated = len(found) > min(limit, max_rows)
    found = found[: min(limit, max_rows)]
    sparks: dict[str, dict] = {}  # what each sparkline column shows: its grain, periods, label, partial periods
    for column in _spark_columns(block):
        metric, grain = column["metric"], _spark_grain(run, column["metric"], column, time)
        shown = sparks[column["key"]] = {"grain": grain}
        if s.picked:
            shown["label"] = grainwords.follow(column["label"], column["grain"], grain, _names_of(engine, [metric]))
        if found or run.sql:
            spark = _sparkline(run, metric, column, s.range, _where(run, [metric]), time, by=by)
            points = spark["points"] if by else {(): spark["points"]}
            shown.update({key: spark[key] for key in ("periods", "partial", "labels") if key in spark})
            for row in found:
                row[column["key"]] = points.get(tuple(row.get(d) for d in by), [])
    totals = None
    if block.totals is not False and by:
        totals = {}
        if actual:
            frame = run.query("totals", actual, [], start=s.range.start, end=end, where=_where(run, actual), time=time)
            totals.update({m: _number(frame[m].iloc[0]) if len(frame) else None for m in actual})
        for metric in ahead:
            start, last = windows[metric]
            if start is None:
                totals[metric] = None
                continue
            frame = run.query("totals", [metric], [], start=start, end=last, where=_where(run, [metric]), time=time)
            totals[metric] = _number(frame[metric].iloc[0]) if len(frame) else None
    payload_columns = [{"key": d, "kind": "dimension", "label": engine.dimension_label(d)} if d not in dates else
                       {"key": d, "kind": "time", "grain": dates[d], "labels": _ranges.labels({r[d] for r in found}, dates[d], s.calendar, run.ws.timezone)
                        if dates[d] in _ranges.FISCAL else None,
                        "label": "Date" if _ranges.RANK[dates[d]] <= _ranges.RANK["day"] else grain_label(dates[d])} for d in by]
    for column in columns:
        entry = _column_payload(engine, column, sparks.get(column["key"]))
        if column["metric"] in windows:
            start, last = windows[column["metric"]]
            entry["range"] = {"start": _iso(start), "end": _iso(last)} if start else None
        payload_columns.append(entry)
    return {"type": "table", "range": _range_payload(s.range), "by": by, "columns": payload_columns, "rows": found,
            "totals": totals, "sort": {"key": key, "descending": descending} if key else None,
            "rowCount": len(found), "truncated": truncated}


def _bar(run: BlockRun) -> dict:
    """One metric by one dimension, sorted and cut, with a sublabel metric."""
    engine = run.ws.engine()
    block, s = run.block, run.settings
    [metric] = block.metrics
    by = block.by
    time = block.time or run.dashboard.time
    sort = sort_of(block)
    limit = min(limit_of(block) or 20, run.ws.limits.max_rows)
    info = engine.metrics[metric]
    forward = _shows_ahead(run, metric)
    start, end = (_forecast_window(run, metric) if forward
                  else (s.range.start, _actual_end(s.range, s.today)))
    if forward and start is None:
        _nothing_ahead(run, metric)
        return {"type": "bar", "range": dict(NOTHING_AHEAD), "by": by, "rows": [], "rowCount": 0, "truncated": False}
    order = {"desc": [f"-{metric}"], "asc": [metric], "label": [by]}[sort]
    frame = run.query("rows", [metric], [by], start=start, end=end, where=_where(run, [metric]), time=time,
                      order_by=order, limit=limit + 1)
    rows = [{by: _text(r[by]), metric: _number(r[metric])} for _, r in frame.iterrows()] if len(frame) else []
    truncated = len(rows) > limit
    rows = rows[:limit]
    if block.sublabel:
        other = block.sublabel
        label = engine.metrics[other].label
        found = run.query("rows", [other], [by], start=start, end=end, where=_where(run, [other]), time=time)
        values = {_text(r[by]): _number(r[other]) for _, r in found.iterrows()} if len(found) else {}
        for row in rows:
            value = values.get(row[by])
            word = label[:1].lower() + label[1:]
            if value == 1 and word.endswith("s"):
                word = word[:-1]
            text = f"{value:,} {word}" if isinstance(value, int) else (f"{value} {word}" if value is not None else None)
            row["sublabel"] = {"metric": other, "value": value, "text": text}
    return {"type": "bar", "range": _range_payload(s.range), "by": by, "rows": rows, "rowCount": len(rows),
            "truncated": truncated}


def _footnote(run: BlockRun) -> dict:
    """Its text, then a line per predicted metric on the dashboard (unless
    forecast_note: false) and where the numbers come from."""
    engine = run.ws.engine()
    lines = []
    if run.block.forecast_note is not False:
        seen = []
        for block in run.dashboard.blocks:
            for metric in getattr(block, "metrics", None) or ():
                if metric in engine.metrics and engine.metrics[metric].predicted and metric not in seen:
                    seen.append(metric)
        for metric in seen:
            line = _forecast_line(run.ws, engine, metric, run.settings.today)
            if line:
                lines.append(line)
    return {"type": "footnote", "text": run.block.text, "forecasts": lines,
            "provenance": _provenance(run.ws, run.dashboard), "rowCount": 0, "summary": ""}


def _forecast_line(ws: Workspace, engine, metric: str, today: date) -> str | None:
    """`Predicted gross adds: each day is the average of the same weekday in its history. It
    learned from data up to 18 Dec. Tried on 14 days it hadn't seen, it was off by 6.9% a
    day on average, and by 0.4% in total.`"""
    from .methods import method_words

    entry = _forecast_info(ws, metric)
    if not entry:
        return None
    label, said = engine.metrics[metric].label, method_words(entry.get("method"))
    text = f"{label}: {said[:1].lower()}{said[1:]}" if said else f"{label} is a forecast."
    trained = _parse_day(entry.get("trained_through"))
    if trained:
        text += f" It learned from data up to {_ranges.span(trained, trained, today)}."
    error, total = entry.get("held_out_error"), entry.get("held_out_total_error")
    count, grain = entry.get("holdout"), entry.get("grain") or "day"
    if isinstance(error, (int, float)) and isinstance(count, int):
        text += f" Tried on {count} {grain}{'s' * (count != 1)} it hadn't seen, it was off by {error:.1%} a {grain} on average"
        text += f", and by {total:.1%} in total." if isinstance(total, (int, float)) else "."
    return text


for _type, _function in (("stat", _stat), ("line", _series_chart), ("area", _series_chart),
                         ("column", _series_chart), ("table", _table), ("bar", _bar), ("footnote", _footnote)):
    register_block(_type, _function)


# ---- values, metrics, dimensions, explore, ranges ----------------------------------------------


def values(ws: Workspace, dimension: str, search: str | None = None, limit: int | None = None,
           stats: str | None = None, refresh: str | None = None) -> dict:
    """A dimension's values, searched in the warehouse with bound parameters: only
    names that are dimensions or filterable entities of some metric (2.4.4). Adds
    `blank` when rows have no value, and marks values that can't be filters.
    `refresh` is the person's window for filter values (12.4.8), which track P7's
    cache reads."""
    if refresh is not None and not 0 < len(refresh) <= MAX_WINDOW:
        raise BadRequest("refresh is the person's window for filter values, like 1h or build.")
    engine = _engine(ws)
    usable: set[str] = set()
    for metric in engine.metrics:
        try:
            usable |= _filterable(engine, metric)
        except ProjectError:
            continue
    if dimension not in usable:
        close = difflib.get_close_matches(str(dimension), sorted(usable), n=3)
        hint = f" Did you mean {close[0]}?" if close else ""
        raise NotFound(f"{clip(dimension)} isn't a dimension any metric can be filtered by.{hint}", close)
    if stats not in (None, "", "false"):
        from . import filters as filtering

        return filtering.stats(ws, dimension)  # D13.4's statistics, Part 11's filters module
    if limit is not None:
        if not isinstance(limit, int) or isinstance(limit, bool):
            raise BadRequest("limit must be a whole number from 1 to 200.")
        if not 1 <= limit <= _max_values():
            raise BadRequest(f"limit must be a whole number from 1 to {_max_values()}.")
    if search is not None and len(search) > 200:
        raise BadRequest("search is at most 200 characters.")
    wanted = limit or _max_values()
    found = _reading(ws, lambda: ws.values(dimension, search or None, wanted))
    answer = {"dimension": dimension, "label": engine.dimension_label(dimension), "values": found,
              "truncated": len(found) >= wanted, "blank": _reading(ws, lambda: _has_blank(ws, engine, dimension)),
              "usable": {v: False for v in found if not _usable(v)}}
    more = getattr(engine, "values_note", None)  # an engine that fetches at most so many values (dbt Cloud's)
    note = _reading(ws, lambda: more(dimension)) if callable(more) else None
    if note:  # "More than 10,000 values: type the exact value." (Part 12, NEW-1.5)
        answer["more"] = note
    return answer


def _usable(value: str) -> bool:
    """Whether a value can be written into a filter: no template delimiters,
    backslash or line break (12.2.5; the one writer refuses the rest)."""
    from .planner import quote

    try:
        quote(value)
    except ProjectError:
        return False
    return True


def _has_blank(ws: Workspace, engine, dimension: str) -> bool:
    """Whether rows have no value of the dimension (or empty text, Q-EC10): one
    bound query, or the values list where the engine runs none of ml's own."""
    capabilities = getattr(engine, "capabilities", None)
    if capabilities is not None and not capabilities.bound_sql:
        return "" in ws.values(dimension)
    sql = engine.compile([], [dimension])
    text = (f'select 1 as found from ({sql}) q where "{dimension}" is null '
            f"or cast(\"{dimension}\" as varchar) = '' limit 1")
    query = getattr(ws, "_query", None)
    frame = query(text, []) if callable(query) else ws.warehouse.sql(text)
    return len(frame) > 0


def metrics(ws: Workspace, search: str | None = None, tag: str | None = None, group: str | None = None,
            model: str | None = None, kind: str | None = None, format: str | None = None,  # noqa: A002
            certified: str | None = None, predicted: str | None = None, plan: str | None = None,
            featured: str | None = None, category: str | None = None, limit: int | None = None,
            cursor: str | None = None) -> dict:
    """Every metric, for the Metrics page, filtered by the catalog's search (Part 11's
    D25) when it is built, else by text in the name or label."""
    engine = _engine(ws)
    info = _build_info(ws)
    names = list(engine.metrics)
    facets = None
    filters = {k: v for k, v in dict(tag=tag, group=group, model=model, kind=kind, format=format,
                                     certified=certified, predicted=predicted, plan=plan, featured=featured,
                                     category=category).items() if v not in (None, "")}
    from . import catalog

    options = {**filters, **({"limit": limit} if limit else {}), **({"cursor": cursor} if cursor else {})}
    searched = catalog.search(ws, search or "", **options)  # Part 11's catalog (D25), a substring stub until PD5
    names = [m.get("name") for m in searched.metrics if m.get("name") in engine.metrics]
    facets = getattr(searched, "facets", None) or None
    used = _dashboards_using(ws)
    found = [_metric_entry(ws, engine, n, info, used) for n in names]
    result: dict = {"metrics": found, "total": searched.total, "nextCursor": searched.next_cursor}
    if facets:
        result["facets"] = facets
    return result


def _dashboards_using(ws: Workspace) -> dict[str, list[str]]:
    used: dict[str, list[str]] = {}
    for name in ws.store.names():
        try:
            dashboard = _parse(ws.store.read(name) or "", name, ws.store.where(name))
        except (ProjectError, OSError, ValueError):
            continue
        for block in dashboard.blocks:
            for metric in getattr(block, "metrics", None) or ():
                if name not in used.setdefault(metric, []):
                    used[metric].append(name)
    return used


def _adds(metric) -> bool:
    """Whether a metric's periods add up (revenue, orders), so a chart draws no line down to an unfinished one."""
    return metric.kind == "simple" and metric.agg in ("sum", "count", "sum_boolean")


def _metric_entry(ws: Workspace, engine, name: str, info: dict, used: dict) -> dict:
    metric = engine.metrics[name]
    from .engine import listed_dimensions

    dimensions = listed_dimensions(engine, name)  # a model's own dimensions too (order__amount)
    forecast = _forecast_info(ws, name, info) if metric.predicted else {}
    base = metric.base_grain
    return _with_good({
        "name": name, "label": metric.label, "description": metric.description, "format": metric.format,
        "currency": metric.currency, "kind": metric.kind, "agg": metric.agg, "adds": _adds(metric), "predicted": metric.predicted,
        "predicts": metric.predicts, "heldOutError": forecast.get("held_out_error"), "baseGrain": base,
        "grains": _ranges.grains_from(base, ws.calendar),
        "dimensions": dimensions, "dashboards": used.get(name, []),
    }, ws, engine, name)


def metric(ws: Workspace, name: str) -> dict:
    """One metric with its definition and model."""
    engine = _engine(ws)
    if name not in engine.metrics:
        close = difflib.get_close_matches(str(name), list(engine.metrics), n=3)
        hint = f" Did you mean {close[0]}?" if close else ""
        raise NotFound(f"No metric named {clip(name)}.{hint}", close)
    entry = _metric_entry(ws, engine, name, _build_info(ws), _dashboards_using(ws))
    entry.update(engine.definition(name))
    return entry


def lineage(ws: Workspace, name: str) -> dict:
    """What a metric is made from: semantic models, dbt models and sources (P7)."""
    raise NotImplementedYet("GET /metrics/{name}/lineage isn't built yet in this branch.")


def queries(ws: Workspace) -> dict:
    """The project's named queries (P7)."""
    raise NotImplementedYet("GET /queries isn't built yet in this branch.")


def dimensions(ws: Workspace, metrics: str | None = None, mode: str | None = None) -> dict:
    """The dimensions the chosen metrics share, grouped by join path (12.2.7)."""
    engine = _engine(ws)
    names = [m for m in (metrics or "").split(",") if m]
    if not names:
        raise BadRequest("metrics names one or more metrics, like ?metrics=gross_adds,spend.")
    for name in names:
        if name not in engine.metrics:
            close = difflib.get_close_matches(name, list(engine.metrics), n=1)
            raise NotFound(f"No metric named {clip(name)}.{' Did you mean ' + close[0] + '?' if close else ''}", close)
    if mode not in (None, "", "all", "any"):
        raise BadRequest("mode is all or any.")
    found = engine.shared_dimensions(names, mode or "all")
    groups: dict[str, dict] = {}
    counts = {"category": 0, "time": 0, "entity": 0}
    for item in found:
        key = "time" if item.kind == "time" else ".".join(item.path) or item.name
        group = groups.setdefault(key, {"key": key, "label": "Time" if item.kind == "time" else
                                        " › ".join(engine.dimension_label(p) for p in item.path) or item.label,
                                        "path": [] if item.kind == "time" else list(item.path), "dimensions": []})
        entry = {"name": item.name, "label": item.label, "kind": item.kind}
        if item.kind == "time":
            base = item.base_grain or "day"
            entry.update(baseGrain=base, grains=_ranges.grains_from(base, ws.calendar))
        if (mode or "all") == "any":
            entry["metrics"] = list(item.metrics)
        group["dimensions"].append(entry)
        counts[item.kind] = counts.get(item.kind, 0) + 1
    ordered = sorted(groups.values(), key=lambda g: (g["key"] != "time", g["label"]))
    return {"metrics": names, "groups": ordered, "counts": counts}


EXPLORE_KEYS = ("metrics", "by", "dates", "grain", "filters", "limit", "orderBy", "asOf", "where", "compare")


def _explore_request(ws: Workspace, body: object) -> dict:
    body = _request_shape(body, EXPLORE_KEYS, '{"metrics": ["cpa"], "by": ["brand__name"], "dates": "last_30_days"}')
    metrics = body.get("metrics")
    if isinstance(metrics, str):
        metrics = [metrics]
    if not isinstance(metrics, list) or not metrics or not all(isinstance(m, str) for m in metrics):
        raise BadRequest('metrics is a list of metric names, like ["cpa"].')
    by = body.get("by") or []
    by = [by] if isinstance(by, str) else by
    if not isinstance(by, list) or not all(isinstance(b, str) for b in by):
        raise BadRequest('by is a list of dimension names, like ["brand__name"].')
    today, as_of = _today(ws, body)
    phrase = _phrase(body["dates"]) if body.get("dates") is not None else _ranges.parse("last_90_days")
    found = _ranges.resolve(phrase, today, now=ws.now(), calendar=ws.calendar)
    known = _engine(ws).metrics
    if not any(m in known and known[m].predicted for m in metrics):  # what happened is read up to now
        found = found.past or found
    order = body.get("orderBy") or []
    order = [order] if isinstance(order, str) else order
    if not isinstance(order, list) or not all(isinstance(o, str) for o in order):
        raise BadRequest('orderBy is a list of column names, - for descending, like ["-spend"].')
    limit = body.get("limit", 200)
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise BadRequest("limit must be a whole number from 1.")
    grain = body.get("grain")
    if grain is not None and grain not in _ranges.GRAINS:
        raise BadRequest(f"grain must be one of: {', '.join(_ranges.GRAINS)}.")
    compare = body.get("compare")
    if compare is not None and compare not in _ranges.COMPARE:
        raise BadRequest(f"compare is one of {', '.join(_ranges.COMPARE)}, not {shown(compare)}.")
    from . import filters as filtering

    parsed = filtering.parse_request({"filters": body.get("filters"), "where": body.get("where")})
    return {"metrics": metrics, "by": by, "range": found, "grain": grain, "filters": dict(parsed.filters),
            "order": order, "limit": limit, "today": today, "where": parsed.where, "compare": compare,
            "sent": {key: body[key] for key in ("filters", "where", "asOf") if body.get(key)}}


def _request_shape(body: object, keys: Sequence[str], example: str) -> dict:
    if body is None:
        raise BadRequest(f"The body must be a JSON object, like {example}.")
    if too_deep(body):
        raise BadRequest("The request is nested too deeply.")
    if not isinstance(body, dict):
        raise BadRequest(f"The body must be a JSON object, like {example}.")
    for key in body:
        if key not in keys:
            close = difflib.get_close_matches(str(key), keys, n=1)
            hint = f" Did you mean {close[0]}?" if close else f" The settings are {', '.join(keys)}."
            raise BadRequest(f"Unknown setting {clip(key)} in the request.{hint}", close)
    return body


def _explore_end(ws: Workspace, asked: dict) -> date | None:
    """An explore's last day: today at the latest, since tomorrow has no actuals, unless
    every metric asked for is a forecast, whose days are the ones ahead."""
    metrics = _engine(ws).metrics
    if all(m in metrics and metrics[m].predicted for m in asked["metrics"]):
        return asked["range"].end
    return _actual_end(asked["range"], asked["today"])


def explore(ws: Workspace, body: dict | None = None) -> dict:
    """The Metrics page's explorer: metrics by name, split and filtered, through
    tools.query_metrics, so names are checked exactly as for AI; locally also a
    small metric query API for scripts."""
    from . import tools

    asked = _explore_request(ws, body)
    found = asked["range"]
    options = dict(group_by=asked["by"], grain=asked["grain"], start=_iso(found.start),
                   end=_iso(_explore_end(ws, asked)), filters=asked["filters"], limit=asked["limit"])
    parameters = inspect.signature(tools.query_metrics).parameters
    if asked["where"] and "where" not in parameters:
        raise BadRequest("where in an explore isn't built yet in this branch.")
    if asked["order"]:
        if "order_by" not in parameters:
            started = clock.perf_counter()
            return _explore_facts(ws, _explore_frame(ws, asked), asked, started)
        options["order_by"] = asked["order"]
    if asked["where"] and "where" in parameters:
        options["where"] = asked["where"]
    started = clock.perf_counter()
    result = _reading(ws, lambda: tools.query_metrics(ws, asked["metrics"], **options))
    result = dict(result)
    result["range"] = _range_payload(found)
    result.setdefault("notes", [])
    engine = _engine(ws)
    result["summary"] = summary.query_summary(engine, asked["metrics"], asked["by"], grain=asked["grain"],
                                              range=found, filters=asked["filters"], where=asked["where"],
                                              order_by=asked["order"], limit=asked["limit"])
    return _explore_facts(ws, result, asked, started)


def _explore_headline(ws: Workspace, asked: dict) -> dict:
    """The first metric over the whole range and its change against `compare`: a stat
    block of a dashboard made for the question, so a metric's page and a dashboard's
    card never disagree. {"value", "compare", "range", "notes"}, as a stat has them."""
    metric, dimensions = asked["metrics"][0], list(asked["filters"])
    dashboard = parse_dashboard(json.dumps({  # JSON is YAML; the names were checked by the explore itself
        "version": 2, "title": metric, "dates": {"default": asked["range"].phrase}, "blocks": [{"stat": metric}],
        **({"filters": [{"dimension": d} for d in dimensions]} if dimensions else {})}), "explore", "explore")
    found = run_block(ws, dashboard, dashboard.blocks[0], {**asked["sent"], "compare": asked["compare"]})
    return {key: found.get(key) for key in ("value", "compare", "range", "notes")}


def _explore_facts(ws: Workspace, result: dict, asked: dict, started: float) -> dict:
    """What the explorer shows besides the rows, as blocks have it: the partial
    periods and their labels when time is a column, the status line's rows, ms
    and queries, and with `compare` the headline."""
    if asked["compare"]:
        result["headline"] = _explore_headline(ws, asked)
    ms = round((clock.perf_counter() - started) * 1000)
    result["rowCount"] = len(result.get("rows") or [])
    result["ms"] = ms
    result["queries"] = [{"purpose": "rows", "ms": ms}]
    grain, found, today = asked["grain"], asked["range"], asked["today"]
    result["partial"] = {}
    if grain:
        data = _data_range(ws)
        start = found.start or (data[0] if data else None)
        last = _explore_end(ws, asked) or (data[1] if data else None)
        if start is not None and last is not None and start <= last:
            span = found if _ranges.instants(found, start, last) else \
                _ranges.DateRange("span", "", start, last, None, True, today)  # a range of hours: its own
            result["partial"] = _partial(span, grain, today, now=ws.now(), calendar=ws.calendar)
        column = f"{METRIC_TIME}__{grain}"
        columns = list(result.get("columns") or [])
        if column in columns:
            at = columns.index(column)
            keys = [row[at] for row in result.get("rows") or [] if isinstance(row, (list, tuple))]
            labels = _ranges.labels(keys, grain, ws.calendar, ws.timezone)
            if labels:
                result["labels"] = labels
    return result


def _explore_frame(ws: Workspace, asked: dict) -> dict:
    """An explore with orderBy, before query_metrics takes order_by: the engine
    sorts (blanks last) and cuts, with the same checks of names and values."""
    from . import filters as filtering

    engine = _engine(ws)
    found = asked["range"]
    group_by = list(asked["by"])
    if asked["grain"]:
        group_by.insert(0, f"{METRIC_TIME}__{asked['grain']}")
    where = {}
    picked = {str(d): v if isinstance(v, (list, dict)) else [v] for d, v in asked["filters"].items()}
    notes: list[str] = []  # what a tree's metric conditions say (D13.5)
    for metric in asked["metrics"]:
        engine.check_metric(metric)
        try:  # every filter applies to every metric, as for query_metrics
            where[metric] = filtering.tool_clauses(ws, metric, picked, asked["where"], (
                found.start, _explore_end(ws, asked)), notes) if picked or asked["where"] else []
        except ProjectError as error:
            if len(asked["metrics"]) > 1 and "can't be filtered" in str(error):
                raise ProjectError(f"{error} Query {metric} on its own, without that filter.") from error
            raise
    limit = min(asked["limit"], ws.limits.max_rows)
    end = _explore_end(ws, asked)
    if filtering.nothing_passes(where, asked["metrics"]):  # no value passed a metric condition: no query (D13.5)
        import pandas as pd

        frame = pd.DataFrame(columns=[*group_by, *asked["metrics"]])
    else:
        frame = _reading(ws, lambda: engine.query(asked["metrics"], group_by, start=found.start, end=end, where=where,
                                                  order_by=asked["order"], limit=limit + 1,
                                                  **_ranges.instants(found, found.start, end)))
    columns = list(frame.columns)
    time_column = f"{METRIC_TIME}__{asked['grain']}" if asked["grain"] else None
    at = columns.index(time_column) if time_column in columns else None
    rows = [[_period(v, asked["grain"], ws) if i == at else _cell(v) for i, v in enumerate(row)]
            for row in frame.head(limit).itertuples(index=False)]
    return {"columns": columns, "rows": rows, "truncated": len(frame) > limit, "range": _range_payload(found),
            "notes": notes + [n for n in frame.attrs.get("notes", []) if n not in notes],
            "summary": summary.query_summary(engine, asked["metrics"], asked["by"], grain=asked["grain"], range=found,
                                             filters=asked["filters"], where=asked["where"], order_by=asked["order"],
                                             limit=asked["limit"])}


def _cell(value: object) -> object:
    if isinstance(value, (datetime, date)):
        return _iso(value)
    try:
        import pandas as pd

        if isinstance(value, pd.Timestamp):
            return _iso(value)
    except ImportError:
        pass
    number = _number(value) if not isinstance(value, str) else None
    if number is not None:
        return number
    return _text(value)


def explore_sql(ws: Workspace, body: dict | None = None) -> dict:
    """The SQL an explore would run."""
    from . import filters as filtering

    asked = _explore_request(ws, body)
    engine = _engine(ws)
    found = asked["range"]
    group_by = list(asked["by"])
    if asked["grain"]:
        group_by.insert(0, f"{METRIC_TIME}__{asked['grain']}")
    where = {}
    for metric in asked["metrics"]:
        engine.check_metric(metric)
        usable = _filterable(engine, metric)
        own = {d: v for d, v in asked["filters"].items() if d in usable}
        where[metric] = _reading(ws, lambda m=metric, o=own: filtering.tool_clauses(
            ws, m, o, asked["where"], (found.start, _explore_end(ws, asked)), [])) if own or asked["where"] else []
    queries_found = []
    end = _explore_end(ws, asked)
    for part, explained in engine.requests(asked["metrics"], group_by, start=found.start, end=end, where=where,
                                           order_by=asked["order"], limit=asked["limit"],
                                           **_ranges.instants(found, found.start, end)):
        queries_found.append({"purpose": "rows", "metrics": list(part.metrics),
                              "request": {"metrics": list(part.metrics), "groupBy": list(part.group_by),
                                          "where": list(part.where), "start": _iso(found.start), "end": _iso(end),
                                          "orderBy": list(part.order_by), "limit": part.limit},
                              "sql": explained.sql, "plan": _plan_tree(engine, explained, part)})
    return {"queries": queries_found}


def _plan_tree(engine, explained, part) -> dict | None:
    """queryplan.tree of MetricFlow's plan, with the where-clauses ml added and why
    (Part 12, 12.5.2 item 2); null until the query plan view is built, and on an
    engine without plans."""
    capabilities = getattr(engine, "capabilities", None)
    if capabilities is not None and not capabilities.plan:
        return None
    try:
        queryplan = importlib.import_module(".queryplan", __package__)
    except ImportError:
        return None
    tree = getattr(queryplan, "tree", None)
    context_type = getattr(queryplan, "PlanContext", None)
    if tree is None or context_type is None:
        return None
    why = {clause: "exact days" for clause in part.where if "TimeDimension(" in clause}
    why.update({clause: "a filter" for clause in part.where if clause not in why})
    context = context_type(labels={m: engine.metrics[m].label for m in part.metrics if m in engine.metrics},
                           expressions={}, relations={}, ml_where=why)
    try:
        return tree(explained.plan, context)
    except Exception:  # noqa: BLE001 (the plan is a view; the SQL still shows)
        return None


def ranges(ws: Workspace, phrase: str | None = None, as_of: str | None = None) -> dict:
    """A date phrase, resolved to its first and last day (2.5.4's GET /ranges)."""
    if phrase is None or not phrase.strip():
        raise BadRequest(f"phrase names a date range, like last_30_days. {_ranges.EXAMPLES}")
    today, _ = _today(ws, {"asOf": as_of})
    try:
        found = _ranges.resolve(phrase, today, now=ws.now(), calendar=ws.calendar)
    except _ranges.RangeError as error:
        raise BadRequest(str(error), error.suggestions) from None
    data = _data_range(ws) if is_built(ws) else None
    return {"phrase": found.phrase, "label": found.label, "start": _iso(found.start), "end": _iso(found.end),
            "days": found.days(), "describe": found.describe(data),
            "grains": [g for g in _ranges.available_grains(ws) if _ranges.grain_allowed(found, g)],
            **_ranges.extras(found)}



# ---- the table of routes ---------------------------------------------------------------------

BOTH, LOCAL = "local and cloud", "local"
_EXPLORES = "metric_layer.explore"

ROUTES: list[Route] = [
    Route("GET", "/health", None, BOTH),
    Route("GET", "/project", project_info, BOTH),
    Route("GET", "/warehouse", warehouse, BOTH, "explore"),
    Route("GET", "/dashboards", list_dashboards, BOTH),
    Route("GET", "/dashboards/{name}", describe, BOTH),
    Route("POST", "/dashboards/{name}/blocks/{index}", block, BOTH),
    Route("POST", "/dashboards/{name}/blocks/{index}/sql", block_sql, BOTH, "explore"),
    Route("GET", "/values/{dimension}", values, BOTH),
    Route("GET", "/metrics", metrics, BOTH, "explore"),
    Route("GET", "/metrics/{name}", metric, BOTH, "explore"),
    Route("GET", "/metrics/{name}/lineage", lineage, BOTH, "explore"),
    Route("GET", "/queries", queries, BOTH, "explore"),
    Route("POST", "/explore", explore, BOTH, "explore"),
    Route("POST", "/explore/sql", explore_sql, BOTH, "explore"),
    Route("GET", "/ranges", ranges, BOTH),
    Route("GET", "/dimensions", dimensions, BOTH),
    # Part 12's Explore, saved explores and the layout editor (12.2.1, 12.2.3, 12.2.4):
    # 501 until track XC writes their modules.
    Route("POST", "/explore/block", lazy(f"{_EXPLORES}:run", "POST", "/explore/block", ["body"]), BOTH, "explore"),
    Route("POST", "/explore/block/sql", lazy(f"{_EXPLORES}:sql", "POST", "/explore/block/sql", ["body"]), BOTH,
          "explore"),
    Route("POST", "/dashboards", lazy("metric_layer.layout_edit:create", "POST", "/dashboards", ["body"]), BOTH,
          "save_dashboard"),
    Route("POST", "/dashboards/{name}/layout",
          lazy("metric_layer.layout_edit:edit", "POST", "/dashboards/{name}/layout", ["name", "body"]), BOTH,
          "save_dashboard"),
    Route("GET", "/explores", lazy(f"{_EXPLORES}:list_explores", "GET", "/explores", ["saved", "shared", "limit", "cursor"]),
          BOTH, "explore"),
    Route("GET", "/explores/{id}", lazy(f"{_EXPLORES}:get_explore", "GET", "/explores/{id}", ["id"]), BOTH, "explore"),
    Route("DELETE", "/explores/{id}", lazy(f"{_EXPLORES}:delete_explore", "DELETE", "/explores/{id}", ["id"]), BOTH,
          "explore"),
    Route("POST", "/explores/recent", lazy(f"{_EXPLORES}:record_recent", "POST", "/explores/recent", ["body"]), BOTH,
          "explore"),
    Route("POST", "/explores", lazy(f"{_EXPLORES}:save_explore", "POST", "/explores", ["body"]), BOTH,
          "save_dashboard"),
    Route("PATCH", "/explores/{id}", lazy(f"{_EXPLORES}:edit_explore", "PATCH", "/explores/{id}", ["id", "body"]), BOTH,
          "save_dashboard"),
    Route("GET", "/events", None, LOCAL),
    Route("POST", "/open", None, LOCAL),
    Route("GET", "/mcp/tools", None, LOCAL),
    Route("POST", "/mcp/call", None, LOCAL),
    Route("GET", "/mcp/log", None, LOCAL),
    Route("DELETE", "/mcp/log", None, LOCAL),
    Route("GET", "/logs", None, LOCAL),
]


def routes() -> list[Route]:
    """The route table, after every module that registers rows has run
    (extensions.load): what ml dev and the cloud's page API serve. Call this, not
    ROUTES, when building a server (12.5.1 item 2: loaded from the entry points,
    never at import)."""
    from . import extensions

    extensions.load()
    return ROUTES


def register_route(route: Route) -> None:
    """Adds a row from another module without editing this file (Parts 11 and
    12); a row with the same method and path is replaced."""
    for i, row in enumerate(ROUTES):
        if (row.method, row.path) == (route.method, route.path):
            ROUTES[i] = route
            return
    ROUTES.append(route)


# ---- helpers ---------------------------------------------------------------------------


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
