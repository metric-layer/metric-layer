"""Dashboard files: reads dashboards/*.yml, keeping line numbers so that errors
point at the right line, and checks every metric and dimension against the engine.

The format is deliberately small (version 1): a title, filters, a date range and
a list of blocks. Filters are dimension names people pick values for, never free
text, because MetricFlow evaluates template expressions inside filter text.

Block types beyond the built-in ones plug in through `register_block`, so a track
adding blocks (pivots, SQL blocks, layouts) never edits this file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from .files import FileError, LineLoader, check_keys, load_yaml, suggestion
from .project import Project, ProjectError

if TYPE_CHECKING:
    from .engine import Engine

__all__ = [
    "Block", "Dashboard", "DashboardError", "FileError", "LineLoader", "BLOCK_TYPES", "DATE_PRESETS", "GRAINS",
    "check_dashboard", "date_range", "load_all", "load_dashboard", "parse_dashboard", "register_block",
]

BLOCK_TYPES = ("stat", "line", "table", "bar")
BLOCK_OPTIONS = ("label", "title", "by", "grain", "dates")
DATE_PRESETS = ("last_30_days", "last_90_days", "next_14_days", "all")
GRAINS = ("day", "week", "month", "quarter", "year")
TOP_LEVEL = ("version", "title", "filters", "dates", "blocks")

DashboardError = FileError


@dataclass(frozen=True)
class BlockType:
    """A block type another module adds. `parse(item, file)` turns the YAML
    mapping (with `__line__` and `__lines__`) into a block object with `type`,
    `metrics` and `line`, raising FileError; `check(block, engine, dashboard,
    workspace)` checks its names against the metrics, and with the workspace
    (None outside ml build's check step and the servers) looks values, files
    and bound queries up."""

    type: str
    parse: Callable[[dict, str], object]
    check: Callable[[object, Engine, Dashboard, object], None] | None = None


BLOCKS: dict[str, BlockType] = {}


def register_block(type: str, parse: Callable[[dict, str], object], check: Callable | None = None) -> None:  # noqa: A002
    """Adds a block type to the dashboard format (2.4.10's registry)."""
    if type in BLOCK_TYPES:
        raise ValueError(f"{type} is a built-in block type.")
    BLOCKS[type] = BlockType(type, parse, check)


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
    file = path.relative_to(project.root).as_posix()  # paths in messages use / (rule 17)
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise FileError(file, 1, f"This file isn't UTF-8 text (byte {error.start}). Save it as UTF-8.") from None
    return parse_dashboard(text, path.stem, file)


def _registered() -> None:
    """Every module that registers blocks or keys has run (extensions.py)."""
    from . import extensions

    extensions.load()


def parse_dashboard(text: str, name: str, file: str) -> Dashboard:
    """Reads one dashboard from its YAML text. `file` is what errors call it, so a
    dashboard kept in a database rather than a file still gets line numbers."""
    _registered()
    raw = load_yaml(text, file)
    if not isinstance(raw, dict):
        raise DashboardError(file, 1, "A dashboard file must be a mapping with a title and blocks.")
    lines = raw["__lines__"]

    def fail(key: str, message: str) -> None:
        raise DashboardError(file, lines.get(key, 1), message)

    check_keys(raw, TOP_LEVEL, fail)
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


def _block(item: object, file: str) -> Block:
    if not isinstance(item, dict):
        raise DashboardError(file, 1, f"Each block starts with its type: {', '.join(BLOCK_TYPES)}.")
    lines = item["__lines__"]

    def fail(key: str, message: str) -> None:
        raise DashboardError(file, lines.get(key, item["__line__"]), message)

    kinds = [key for key in item if key in BLOCK_TYPES or key in BLOCKS]
    if len(kinds) != 1:
        fail("", f"Each block needs exactly one type: {', '.join((*BLOCK_TYPES, *BLOCKS))}.")
    kind = kinds[0]
    if kind in BLOCKS:
        return BLOCKS[kind].parse(item, file)
    check_keys(item, BLOCK_TYPES + BLOCK_OPTIONS, fail)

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


def check_dashboard(dashboard: Dashboard, engine: Engine, workspace=None) -> None:
    """Checks every name in the file against the metrics dbt defines. `workspace`,
    when given (ml build's check step), lets checks look values up in the
    warehouse, such as a filter's default."""
    _registered()
    used: set[str] = set()
    for block in dashboard.blocks:
        if block.type in BLOCKS:
            if BLOCKS[block.type].check is not None:
                BLOCKS[block.type].check(block, engine, dashboard, workspace)
            used.update(getattr(block, "metrics", ()))
            continue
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
        if block.type == "line":  # a grain finer than a metric is stored by (rule 10)
            try:
                engine.check_dimension(f"metric_time__{block.grain}", block.metrics)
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
