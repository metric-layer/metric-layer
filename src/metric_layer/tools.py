"""The six tools an AI uses to explore metrics and make dashboards, as plain
functions with JSON-friendly inputs and outputs.

`ml mcp` serves them to Claude over stdio, `ml dev` shares their checks, and the
hosted service imports them for its MCP endpoint and its AI chat. They all work
over a Workspace: the metrics, the warehouse and a dashboard store. The store is
swappable: here it is the project's dashboards/ folder, and the hosted service
keeps dashboards that AI makes in its database.

Every input is a name or a value, never SQL or free text. MetricFlow evaluates
template expressions inside filter text, so filters are written here, from
dimension names the engine knows and values the warehouse holds.

The docstrings of the six tools are what an AI reads, so they are written for it.
"""

from __future__ import annotations

import inspect
import json
from datetime import date

import pandas as pd

from .dashboards import GRAINS, FileError, check_dashboard, parse_dashboard
from .files import ProjectError, suggestion
from .planner import DIMENSION_NAME, UNSAFE
from .workspace import (  # moved to workspace.py; kept importable from here
    NAME,
    DashboardInfo,
    DashboardStore,
    DashboardVersion,
    FileStore,
    LayeredStore,
    SaveContext,
    VersionConflict,
    Workspace,
    write_text,
)

__all__ = [
    "GUIDE", "TOOLS", "MAX_ROWS", "MAX_YAML", "NAME", "DIMENSION_NAME", "UNSAFE", "DashboardInfo", "DashboardStore",
    "DashboardVersion", "FileStore", "LayeredStore", "SaveContext", "VersionConflict", "Workspace", "description",
    "get_dashboard", "list_dashboards", "list_dimensions", "list_metrics", "query_metrics", "save_dashboard",
]

MAX_ROWS = 1000
MAX_YAML = 100_000  # characters in one dashboard file

GUIDE = """\
These tools read metrics from a data project's semantic layer and save dashboards.
You never write SQL: you ask for metrics by name, split by dimensions by name.

To make a dashboard:
1. list_metrics to see which metrics exist, their labels and formats.
2. list_dimensions for the metrics you want, to see what they can be split and filtered by.
3. query_metrics to look at the numbers and check the dashboard will show something useful.
4. save_dashboard with the dashboard's YAML. If it has a problem, nothing is saved and you
   get the line and the fix; correct it and save again.
Use list_dashboards and get_dashboard to see existing dashboards and copy their style.

Formats: count, currency, or percent (a fraction: 0.25 means 25%).
A predicted metric (predicted: true) forecasts the metric named in `predicts`. Show it on a
line block next to that metric, and use `dates: next_14_days` on a block to show only the
days ahead.
"""


# ---- the six tools ---------------------------------------------------------------


def list_metrics(workspace: Workspace) -> dict:
    """Lists every metric: its name, label, description and format (count, currency or
    percent). predicted is true for forecasts, and predicts names the metric a forecast
    is of. Start here: every other tool takes these names."""
    engine = workspace.engine()
    return {
        "metrics": [
            {
                "name": m.name,
                "label": m.label,
                "description": m.description,
                "format": m.format,
                "predicted": m.predicted,
                "predicts": m.predicts,
            }
            for m in engine.metrics.values()
        ]
    }


def list_dimensions(workspace: Workspace, metric: str) -> dict:
    """Lists what one metric can be split by (group_by, a block's `by`) and filtered by.
    kind is category (split and filter, like brand__name), time (split only) or entity
    (split only; gives the key, like brand). For time series use `grain` instead: day,
    week, month, quarter or year."""
    engine = workspace.engine()
    engine.check_metric(metric)
    rows = engine.row_entities(metric)
    found = []
    for name in engine.dimensions(metric):
        if name.startswith("metric_time") or name.split("__")[0] in rows:
            continue
        kind = "time" if name in engine.time_dimensions else "category"
        found.append({"name": name, "label": engine.dimension_label(name), "kind": kind})
    for name in engine.entities(metric):
        if name not in rows:
            found.append({"name": name, "label": f"{engine.dimension_label(name)} key", "kind": "entity"})
    return {"metric": metric, "dimensions": found, "grains": list(GRAINS)}


def query_metrics(
    workspace: Workspace,
    metrics: list[str] | str,
    group_by: list[str] | None = None,
    grain: str | None = None,
    start: str | date | None = None,
    end: str | date | None = None,
    filters: dict[str, list[str] | str] | None = None,
    limit: int = 200,
) -> dict:
    """Reads metrics by name and returns columns and rows. group_by takes names from
    list_dimensions. grain (day, week, month, quarter or year) adds a time column,
    metric_time__<grain>, first. start and end are dates like 2026-01-31; both are
    included. filters keeps only some values of a dimension, like
    {"brand__name": ["Aurora", "Bolt"]}: the values must exist in the data, and every
    metric in the query must have that dimension. Returns at most `limit` rows (200
    unless set, never more than 1000); truncated says whether there were more."""
    engine = workspace.engine()
    metrics = _names(metrics, "metrics")
    if not metrics:
        raise ProjectError("Name at least one metric. list_metrics has them.")
    for name in metrics:
        engine.check_metric(name)
    columns = _names(group_by, "group_by")
    if grain is not None:
        if grain not in GRAINS:
            raise ProjectError(f"grain must be one of: {', '.join(GRAINS)}.")
        columns.insert(0, f"metric_time__{grain}")
    columns = list(dict.fromkeys(columns))
    times = {f"metric_time__{g}" for g in GRAINS}
    for name in columns:
        if name.startswith("metric_time") and name not in times:
            raise ProjectError(f"{name} isn't a time column. Use grain: {', '.join(GRAINS)}.")
        engine.check_dimension(name, metrics)
    if not isinstance(filters or {}, dict):
        raise ProjectError('filters maps dimension names to values, like {"brand__name": ["Aurora"]}.')
    picked = {str(d): v if isinstance(v, list) else [v] for d, v in (filters or {}).items()}
    if isinstance(limit, bool) or not isinstance(limit, int):
        raise ProjectError(f"limit must be a whole number of rows, up to {MAX_ROWS}.")
    where: list[str] = []
    for name in metrics:
        try:
            clauses = workspace.where(name, picked)
        except ProjectError as error:
            if len(metrics) > 1 and "can't be filtered" in str(error):
                raise ProjectError(f"{error} Query {name} on its own, without that filter.") from error
            raise
        where += [c for c in clauses if c not in where]
    limit = max(1, min(limit, MAX_ROWS, getattr(getattr(workspace, "limits", None), "max_rows", MAX_ROWS)))
    frame = engine.query(
        metrics,
        columns,
        start=_day(start, "start"),
        end=_day(end, "end"),
        where=where,
        order_by=columns,
        limit=limit + 1,
    )
    truncated = len(frame) > limit
    names, rows = _json_rows(frame.head(limit))
    return {"columns": names, "rows": rows, "truncated": truncated}


def list_dashboards(workspace: Workspace) -> dict:
    """Lists every dashboard by name and title. A dashboard with a problem, such as a
    metric that no longer exists, has an error saying which line."""
    found = []
    for name in workspace.store.names():
        try:
            found.append({"name": name, "title": workspace.dashboard(name).title})
        except FileError as error:
            found.append({"name": name, "title": name, "error": str(error)})
    return {"dashboards": found}


def get_dashboard(workspace: Workspace, name: str) -> dict:
    """Returns one dashboard's YAML, to read or to change and save again, and what it
    shows: title, dates, filters and blocks. If it has a problem, error says which line."""
    try:
        text = workspace.store.read(name)
    except FileError as error:  # a file that can't be read as text: no YAML to show
        return {"name": name, "yaml": None, "error": str(error), "line": error.line}
    if text is None:
        raise ProjectError(f"No dashboard named {name}.{suggestion(str(name), workspace.store.names())}")
    found: dict = {"name": name, "yaml": text}
    try:
        dashboard = workspace.dashboard(name)
    except FileError as error:
        return {**found, "error": str(error), "line": error.line}
    blocks = [
        {k: v for k, v in vars(b).items() if v is not None and k != "line" and (k != "grain" or b.type == "line")}
        for b in dashboard.blocks
    ]
    return {**found, "title": dashboard.title, "dates": dashboard.dates, "filters": dashboard.filters, "blocks": blocks}


def save_dashboard(workspace: Workspace, name: str, yaml: str) -> dict:
    """Saves a dashboard after checking it. Pass the whole file as YAML. If it has a
    problem, nothing is saved and you get the error and its line: fix it and save
    again. Saving under an existing name replaces that dashboard. name is lowercase
    letters, digits, - and _, like spend_by_channel.

    The format (version 1):

        version: 1
        title: Growth overview
        filters: [brand__name, channel__group_name]   # optional: dimensions people pick values of
        dates: last_90_days                           # last_30_days, last_90_days, next_14_days or all
        blocks:
          - stat: gross_adds                          # one number for the date range
            label: Gross adds                         # optional: replaces the metric's label
          - stat: predicted_gross_adds
            label: Gross adds, next 14 days
            dates: next_14_days                       # a block can set its own date range
          - line: [gross_adds, predicted_gross_adds]  # one or more metrics over time
            grain: week                               # day (the default), week, month, quarter or year
            title: Gross adds per week
          - table: [gross_adds, spend, cpa]           # metrics split by one dimension
            by: brand__name
            title: By brand
          - bar: spend                                # one metric split by one dimension
            by: channel__group_name

    Blocks are stat, line, table and bar. stat and bar show one metric; table and bar
    need `by`. Every name must come from list_metrics and list_dimensions. A filter
    must apply to at least one metric on the dashboard, and is skipped for metrics it
    doesn't apply to. Filters are dimensions to pick values from, never free text."""
    if not isinstance(name, str) or not NAME.match(name) or len(name) > 64:
        raise ProjectError(
            f"{name!r} can't be a dashboard name. Use lowercase letters, digits, - and _, like spend_by_channel."
        )
    if len(yaml) > MAX_YAML:
        raise ProjectError(f"That dashboard is {len(yaml):,} characters. Keep it under {MAX_YAML:,}.")
    where = workspace.store.where(name)
    try:
        dashboard = parse_dashboard(yaml, name, where)
        check_dashboard(dashboard, workspace.engine())
    except FileError as error:
        return {"saved": False, "name": name, "error": str(error), "line": error.line}
    replaced = workspace.store.read(name) is not None
    write_text(workspace.store, name, yaml if yaml.endswith("\n") else yaml + "\n")
    return {"saved": True, "name": name, "where": where, "title": dashboard.title, "replaced": replaced}


TOOLS = {f.__name__: f for f in (list_metrics, list_dimensions, query_metrics, list_dashboards, get_dashboard, save_dashboard)}
# The modules that register tools and fields run from the entry points that list
# them (mcp_server.make_server), never when this module is imported (12.5.1 item 2).


def description(tool) -> str:
    """A tool's docstring as an AI client is shown it."""
    return inspect.cleandoc(tool.__doc__ or "")


# ---- helpers ---------------------------------------------------------------------


def _names(value: object, key: str) -> list[str]:
    """A name or a list of names, as a list, refusing anything else."""
    items = [value] if isinstance(value, str) else value if isinstance(value, list) else [] if value is None else None
    if items is None or not all(isinstance(item, str) for item in items):
        raise ProjectError(f"{key} must be a list of names, like [\"gross_adds\"].")
    return list(items)


def _day(value: str | date | None, key: str) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError:
        raise ProjectError(f"{key} must be a date like 2026-01-31, not {value!r}.") from None


def _json_rows(frame: pd.DataFrame) -> tuple[list[str], list[list]]:
    """Columns and rows that JSON can carry: dates as text, missing values as null."""
    frame = frame.copy()
    for column in frame.columns:
        if pd.api.types.is_datetime64_any_dtype(frame[column]):
            stamps = frame[column].dropna()
            midnight = bool((stamps == stamps.dt.normalize()).all())
            frame[column] = frame[column].dt.strftime("%Y-%m-%d" if midnight else "%Y-%m-%dT%H:%M:%S")
    data = json.loads(frame.to_json(orient="split", index=False, date_format="iso"))
    return data["columns"], data["data"]

