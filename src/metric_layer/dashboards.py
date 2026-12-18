"""Dashboard files: reads dashboards/*.yml, keeping line numbers so that errors
point at the right line, and checks every metric and dimension against the engine.

The format is deliberately small (version 1): a title, filters, a date range and
a list of blocks. Filters are dimension names people pick values for, never free
text, because MetricFlow evaluates template expressions inside filter text.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import yaml

from .engine import Engine, suggestion
from .project import Project, ProjectError

BLOCK_TYPES = ("stat", "line", "table", "bar")
BLOCK_OPTIONS = ("label", "title", "by", "grain", "dates")
DATE_PRESETS = ("last_30_days", "last_90_days", "next_14_days", "all")
GRAINS = ("day", "week", "month", "quarter", "year")
TOP_LEVEL = ("version", "title", "filters", "dates", "blocks")


class FileError(ProjectError):
    """A problem in a project file, with the line it is on."""

    def __init__(self, file: str, line: int, message: str):
        super().__init__(f"{file}, line {line}\n{message}")
        self.file, self.line, self.message = file, line, message


DashboardError = FileError


class LineLoader(yaml.SafeLoader):
    """Adds each mapping's line, and the line of each of its keys."""


def _mapping_with_lines(loader: LineLoader, node: yaml.MappingNode) -> dict:
    mapping = loader.construct_mapping(node, deep=True)
    mapping["__line__"] = node.start_mark.line + 1
    mapping["__lines__"] = {key.value: key.start_mark.line + 1 for key, _ in node.value}
    return mapping


LineLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping_with_lines)


@dataclass
class Block:
    type: str
    metrics: list[str]
    line: int
    title: str | None = None
    label: str | None = None
    by: str | None = None
    grain: str = "day"
    dates: str | None = None


@dataclass
class Dashboard:
    name: str
    file: str
    title: str
    dates: str
    filters: list[str] = field(default_factory=list)
    blocks: list[Block] = field(default_factory=list)
    lines: dict = field(default_factory=dict)


def date_range(preset: str, today: date) -> tuple[date | None, date | None]:
    """Last-N-days ranges stay open at the end, so forecasts after today show too."""
    if preset == "last_30_days":
        return today - timedelta(days=29), None
    if preset == "last_90_days":
        return today - timedelta(days=89), None
    if preset == "next_14_days":
        return today + timedelta(days=1), today + timedelta(days=14)
    return None, None


def load_all(project: Project) -> list[Dashboard]:
    return [load_dashboard(project, path) for path in sorted(project.dashboards.glob("*.yml"))]


def load_dashboard(project: Project, path: Path) -> Dashboard:
    return parse_dashboard(path.read_text(), path.stem, str(path.relative_to(project.root)))


def parse_dashboard(text: str, name: str, file: str) -> Dashboard:
    """Reads one dashboard from its YAML text. `file` is what errors call it, so a
    dashboard kept in a database rather than a file still gets line numbers."""
    try:
        raw = yaml.load(text, Loader=LineLoader)
    except yaml.YAMLError as error:
        line = getattr(getattr(error, "problem_mark", None), "line", 0) + 1
        raise DashboardError(file, line, "This isn't valid YAML.") from error
    if not isinstance(raw, dict):
        raise DashboardError(file, 1, "A dashboard file must be a mapping with a title and blocks.")
    lines = raw["__lines__"]

    def fail(key: str, message: str) -> None:
        raise DashboardError(file, lines.get(key, 1), message)

    _check_keys(raw, TOP_LEVEL, lambda key, msg: fail(key, msg))
    if raw.get("version") != 1:
        fail("version", "Start the file with `version: 1`.")
    dates = raw.get("dates", "last_90_days")
    if dates not in DATE_PRESETS:
        fail("dates", f"dates must be one of: {', '.join(DATE_PRESETS)}.")
    filters = raw.get("filters") or []
    if not isinstance(filters, list) or not all(isinstance(f, str) for f in filters):
        fail("filters", "filters must be a list of dimension names, like brand__name.")
    blocks = raw.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        fail("blocks", "Add at least one block under blocks:.")

    return Dashboard(
        name=name,
        file=file,
        title=str(raw.get("title") or name),
        dates=dates,
        filters=filters,
        blocks=[_block(item, file) for item in blocks],
        lines=lines,
    )


def _check_keys(mapping: dict, allowed: tuple, fail) -> None:
    for key in mapping:
        if isinstance(key, str) and key.startswith("__"):
            continue
        if key not in allowed:
            fail(key, f"Unknown setting {key}.{suggestion(str(key), list(allowed))}")


def _block(item: object, file: str) -> Block:
    if not isinstance(item, dict):
        raise DashboardError(file, 1, f"Each block starts with its type: {', '.join(BLOCK_TYPES)}.")
    lines = item["__lines__"]

    def fail(key: str, message: str) -> None:
        raise DashboardError(file, lines.get(key, item["__line__"]), message)

    kinds = [key for key in item if key in BLOCK_TYPES]
    if len(kinds) != 1:
        fail("", f"Each block needs exactly one type: {', '.join(BLOCK_TYPES)}.")
    kind = kinds[0]
    _check_keys(item, BLOCK_TYPES + BLOCK_OPTIONS, fail)

    metrics = item[kind]
    metrics = [metrics] if isinstance(metrics, str) else metrics
    if not isinstance(metrics, list) or not metrics or not all(isinstance(m, str) for m in metrics):
        fail(kind, f"{kind} needs a metric name, or a list of them.")
    if kind in ("stat", "bar") and len(metrics) != 1:
        fail(kind, f"A {kind} block shows one metric.")
    if kind in ("table", "bar") and not item.get("by"):
        fail(kind, f"A {kind} block needs `by:`, the dimension to split by.")
    if item.get("by") is not None and not isinstance(item["by"], str):
        fail("by", "by is one dimension name, like brand__name.")
    grain = item.get("grain", "day")
    if grain not in GRAINS:
        fail("grain", f"grain must be one of: {', '.join(GRAINS)}.")
    if item.get("dates") is not None and item["dates"] not in DATE_PRESETS:
        fail("dates", f"dates must be one of: {', '.join(DATE_PRESETS)}.")

    return Block(
        type=kind,
        metrics=metrics,
        line=lines[kind],
        title=item.get("title"),
        label=item.get("label"),
        by=item.get("by"),
        grain=grain,
        dates=item.get("dates"),
    )


def check_dashboard(dashboard: Dashboard, engine: Engine) -> None:
    """Checks every name in the file against the metrics dbt defines."""
    used: set[str] = set()
    for block in dashboard.blocks:
        for name in block.metrics:
            if name not in engine.metrics:
                raise DashboardError(
                    dashboard.file, block.line, f"No metric named {name}.{suggestion(name, list(engine.metrics))}"
                )
        if block.by:
            try:
                engine.check_dimension(block.by, block.metrics)
            except ProjectError as error:
                raise DashboardError(dashboard.file, block.line, str(error)) from error
        used.update(block.metrics)
    for name in dashboard.filters:
        line = dashboard.lines.get("filters", 1)
        if not any(name in engine.dimensions(metric) for metric in used):
            known = sorted({d for metric in used for d in engine.dimensions(metric)})
            raise DashboardError(
                dashboard.file, line, f"No metric on this dashboard can be filtered by {name}.{suggestion(name, known)}"
            )
        if name in engine.time_dimensions:
            raise DashboardError(dashboard.file, line, f"{name} is a date. Use `dates:` for the date range instead.")
