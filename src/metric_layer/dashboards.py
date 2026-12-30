"""Dashboard files: reads dashboards/*.yml, keeping line numbers so that errors
point at the right line, and checks every metric and dimension against the engine.

Two versions (contract 2.4.5). Version 1 is the first format: a title, a
description, filters as a list of names, one of four date presets, and stat,
line, table, bar and footnote blocks with their first options. Version 2 adds
filter settings, any date phrase with presets, a grain switch, comparisons,
another time dimension, area and column charts, sparklines, splits on lines,
per-block filters and the chart options. A file that uses anything from version 2
must say so, so an older ml fails with a clear message instead of "Unknown
setting"; `min_version()` tells writers which version a dashboard needs.

Filters are dimension names people pick values for, never free text, because
MetricFlow evaluates template expressions inside filter text.

Other modules plug in without editing this file: block types (`register_block`),
block options (`register_option`), table columns (`register_column`), filter
settings (`register_filter`) and top-level keys (`register_key`). Keys that a
later ml adds are known by name (`LATER_KEYS`), so this ml says which ml they need.
"""

from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping, NoReturn

from . import __version__, chartopts, colors, ranges
from .files import FileError, LineLoader, check_keys, items, load_yaml, suggestion, unknown_setting
from .planner import is_name, quote
from .project import Project, ProjectError

if TYPE_CHECKING:
    from .engine import Engine

__all__ = [
    "Block", "Dashboard", "DashboardError", "FileError", "Filter", "LineLoader", "BLOCK_TYPES", "DATE_PRESETS",
    "GRAINS", "LATER_KEYS", "check_block", "check_dashboard", "columns_of", "limit_of", "sort_of", "stack_of", "load_all", "load_dashboard", "min_version",
    "parse_block", "parse_dashboard", "register_block", "register_column", "register_filter", "register_key",
    "register_option",
]

VERSIONS = (1, 2)
LATEST = 2
BLOCK_TYPES = ("stat", "line", "area", "column", "table", "bar", "footnote")
V1_TYPES = ("stat", "line", "table", "bar", "footnote")
V1_OPTIONS = ("label", "title", "by", "grain", "dates")  # version 1 took these on every block
V1_GRAINS = ("day", "week", "month", "quarter", "year")  # version 1's grains; hours and fiscal ones need version 2
DATE_PRESETS = ("last_30_days", "last_90_days", "next_14_days", "all")  # version 1's dates, as written
GRAINS = ranges.GRAINS  # the grains (ranges' list: no module keeps its own)
TOP_LEVEL = ("version", "title", "description", "filters", "dates", "grain", "compare", "time", "blocks",
             "colors", "change_colors")
V1_TOP = ("version", "title", "description", "filters", "dates", "blocks")
COMMON = ("title", "subtitle", "label", "dates", "grain", "time", "filters")
TYPE_OPTIONS = {
    "stat": ("sparkline", "compare", "note"),
    "line": ("by", "y_zero", "forecast_style", "limit", "sort"),
    "area": ("by", "stack", "y_zero", "limit", "sort"),
    "column": ("by", "stack", "limit", "sort"),
    "table": ("by", "totals", "sort", "limit"),
    "bar": ("by", "sort", "limit", "sublabel"),
    "footnote": ("forecast_note",),
}
FILTER_KEYS = ("dimension", "label", "select", "default", "blank")
DEFAULT_DATES = "last_90_days"
DEFAULT_LIMITS = {"table": 100, "bar": 20, "series": 10, "x": 20}
MAX_LIMIT = 1000
MAX_PICKS = 200
MAX_BY = 12  # columns a table groups by: a list of payments names who, what and when
STAT_COMPARE = ("page", *ranges.COMPARE)
BAR_SORTS = ("desc", "asc", "label")
FORECAST_STYLES = ("dashed", "area")
SPARKLINE = {"grain": "week", "periods": 12}  # a file that sets periods itself adds "fixed": True


def spark_periods(grain: str) -> int:
    """How many periods a sparkline shows when nothing says: 12, and four weeks of days, since
    12 days start and end anywhere in a week and hide its shape."""
    return 28 if grain == "day" else SPARKLINE["periods"]


UPGRADE = "curl -LsSf https://metric-layer.github.io/install.sh | sh"
# Keys a later ml adds, known by name so a file that uses one is told which ml it
# needs instead of "Unknown setting" (Part 11's 11.6.5 item 18). The user chose one
# release (U57, round 5): v0.2.0 ships every key, so the list is empty. With two
# releases it would hold Part 11's keys: compare (on charts), band,
# "forecast_style: band", target, running, where, op, exclude, metric, segment,
# react and metrics (with react).
LATER_KEYS: tuple[str, ...] = ()
LATER_ML = "0.3"
_LATER_BLOCK = ("compare", "band", "target", "running", "where")
_LATER_COLUMN = ("compare", "target", "band")
_LATER_FILTER = ("op", "exclude", "metric", "segment")
_LATER_TOP = ("react", "metrics")


def _is_later(key: str) -> bool:
    return key in LATER_KEYS

DashboardError = FileError
Fail = Callable[[str, str], NoReturn]


# ---- registries ------------------------------------------------------------------------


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


@dataclass(frozen=True)
class Registered:
    """A key another module adds to the format (Part 11, 11.6.5 items 1 to 4).

    - option: parse(value, item, file) -> value kept in block.extra[key];
      check(block, engine, dashboard).
    - column: parse(mapping, file) -> a column dict with "kind" and "key";
      check(column, block, engine, dashboard).
    - filter: parse(mapping, file) -> settings kept in filter.extra;
      check(filter, engine, dashboard, workspace).
    - key: parse(value, raw, file) -> value kept in dashboard.extra[key];
      check(dashboard, engine, context), where context is the save's SaveContext
      (None for a build), so a key can refuse saves from the AI, MCP or the web."""

    key: str
    parse: Callable[..., Any]
    check: Callable[..., None] | None = None
    types: tuple[str, ...] = ()
    replaces_blocks: bool = False


BLOCKS: dict[str, BlockType] = {}
OPTIONS: dict[str, Registered] = {}
COLUMNS: dict[str, Registered] = {}
FILTERS: dict[str, Registered] = {}
KEYS: dict[str, Registered] = {}


def register_block(type: str, parse: Callable[[dict, str], object], check: Callable | None = None) -> None:  # noqa: A002
    """Adds a block type to the dashboard format (2.4.10's registry)."""
    if type in BLOCK_TYPES:
        raise ValueError(f"{type} is a built-in block type.")
    BLOCKS[type] = BlockType(type, parse, check)


def register_option(block_types, key: str, parse: Callable, check: Callable | None = None) -> None:
    """Adds an option to some block types (PD1's compare on charts, PD3's band...)."""
    types = (block_types,) if isinstance(block_types, str) else tuple(block_types)
    for kind in types:
        OPTIONS[f"{kind}:{key}"] = Registered(key, parse, check, (kind,))


def register_column(key: str, parse: Callable, check: Callable | None = None) -> None:
    """Adds a table column told apart by a key ({compare: spend}, {target: ...})."""
    COLUMNS[key] = Registered(key, parse, check)


def register_filter(key: str, parse: Callable, check: Callable | None = None) -> None:
    """Adds a setting to filter entries ({dimension, op: not_in}, {metric: ...})."""
    FILTERS[key] = Registered(key, parse, check)


def register_key(key: str, parse: Callable, check: Callable | None = None, replaces_blocks: bool = False) -> None:
    """Adds a top-level key; with replaces_blocks the key makes a dashboard of its
    own kind, which has no blocks (PD7's react)."""
    KEYS[key] = Registered(key, parse, check, replaces_blocks=replaces_blocks)


def _later(key: str) -> str:
    return f"{key} needs ml {LATER_ML} or newer. Upgrade ml, or remove the key."


# ---- the model --------------------------------------------------------------------------


@dataclass(frozen=True)
class Filter:
    """One filter at the top of the page. `default` is empty for All."""

    dimension: str
    line: int
    label: str | None = None
    select: str = "many"  # "many" or "one"
    default: tuple[str, ...] = ()
    blank: bool = False  # (blank) ticked too (Part 12, 12.2.5)
    extra: Mapping = field(default_factory=dict)  # registered settings (op, exclude, metric, segment)


@dataclass
class Block:
    """One block. Every value is plain data (text, numbers, lists, dicts), so a
    block can be turned into JSON as it is. None means "the default": a block with
    no `dates` or `grain` follows the page's."""

    type: str
    metrics: list[str]
    line: int
    title: str | None = None
    label: str | None = None
    by: str | list[str] | None = None
    grain: str | None = None
    dates: str | None = None
    subtitle: str | None = None
    time: str | None = None
    filters: list[str] | None = None  # the page filters that apply; None = all of them
    sparkline: dict | None = None  # stat: {grain, periods}
    compare: str | None = None  # stat: page, none, previous_period or previous_year
    note: str | None = None
    columns: list[dict] | None = None  # table: [{kind, key, metric, label, grain, periods}]
    totals: bool | None = None
    sort: str | None = None
    limit: int | None = None
    sublabel: str | None = None
    stack: bool | str | None = None
    y_zero: bool | None = None
    forecast_style: str | None = None
    text: str | None = None  # footnote
    forecast_note: bool | None = None
    chart: dict | None = None  # chartopts: display and axis options
    extra: dict | None = None  # registered options


@dataclass
class Dashboard:
    name: str
    file: str
    title: str
    dates: str  # the default range, a canonical phrase
    filters: list[str] = field(default_factory=list)  # the filters' dimensions
    blocks: list[Block] = field(default_factory=list)
    lines: dict = field(default_factory=dict)
    version: int = 1
    description: str | None = None
    presets: list[str] = field(default_factory=ranges.presets_default)
    grain: str = "day"
    grains: list[str] = field(default_factory=lambda: list(GRAINS))
    compare: str = "none"
    time: str = "metric_time"
    filter_specs: list[Filter] = field(default_factory=list)
    colors: dict | None = None
    change_colors: bool = True
    kind: str = "blocks"
    extra: dict = field(default_factory=dict)
    needs: list[tuple[int, str]] = field(default_factory=list)  # (line, what) of each version 2 feature used


def date_range(preset: str, today: date) -> tuple[date | None, date | None]:
    """The first API's range: last-N-days ranges stay open at the end. Kept until
    dashboard_api moves to ranges.resolve (this branch's next step)."""
    found = ranges.resolve(preset, today)
    return found.start, None if preset.startswith("last_") else found.end


def min_version(dashboard: Dashboard) -> int:
    """The lowest format version a dashboard needs: 2 when it uses anything
    added in ml 0.2."""
    return 2 if dashboard.needs else 1


# ---- reading --------------------------------------------------------------------------------


def load_all(project: Project) -> list[Dashboard]:
    from .workspace import FileStore

    return [load_dashboard(project, path) for path in FileStore(project.dashboards).paths(strict=True)]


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


def _text(value: object, key: str, fail: Fail) -> str | None:
    """A title, label or note as text: YAML reads `2026-12-18` as a date and `.nan`
    as a number, and those are still words on the page (the F0-web review's SEC-5)."""
    if value is None:
        return None
    if isinstance(value, (dict, list)):
        fail(key, f"{key} is text, like Gross adds by brand.")
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _phrase(value: object, key: str, fail: Fail) -> str:
    if not isinstance(value, str):
        fail(key, f"{key} is a date range, like last_30_days. {ranges.EXAMPLES}")
    try:
        return ranges.canonical(value)
    except ranges.RangeError as error:
        fail(key, str(error))
        raise AssertionError from None  # fail raises


def _grain(value: object, key: str, fail: Fail) -> str:
    if value not in GRAINS:
        fail(key, f"{key} must be one of: {', '.join(GRAINS)}.{suggestion(str(value), list(GRAINS))}")
    return value


def _limit(value: object, key: str, fail: Fail) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_LIMIT:
        fail(key, f"limit must be a whole number from 1 to {MAX_LIMIT}.")
    return value


def _name(value: object, key: str, fail: Fail, what: str = "a dimension like brand__name") -> str:
    if not isinstance(value, str) or not value:
        fail(key, f"{key} is {what}.")
    return value


def parse_dashboard(text: str, name: str, file: str) -> Dashboard:
    """Reads one dashboard from its YAML text. `file` is what errors call it, so a
    dashboard kept in a database rather than a file still gets line numbers."""
    _registered()
    raw = load_yaml(text, file)
    if not isinstance(raw, dict):
        raise DashboardError(file, 1, "A dashboard file must be a mapping with a title and blocks.")
    lines = raw["__lines__"]

    def fail(key: str, message: str) -> NoReturn:
        raise DashboardError(file, lines.get(key, 1), message)

    version = raw.get("version")
    if isinstance(version, int) and not isinstance(version, bool) and version > LATEST:
        fail("version", f"{file} uses dashboard format version {version}, which needs a newer ml "
                        f"(you have {__version__}). Upgrade with: {UPGRADE}")
    if version not in VERSIONS or isinstance(version, bool):
        fail("version", "Start the file with `version: 2` (or `version: 1`, the first format).")
    needs: list[tuple[int, str]] = []

    def need(key: str, what: str | None = None, line: int | None = None) -> None:
        needs.append((line or lines.get(key, 1), what or key))

    replacing = [k for k, _ in items(raw) if k in KEYS and KEYS[k].replaces_blocks]
    for key, _ in items(raw):
        if key in TOP_LEVEL or key in KEYS:
            continue
        if key in _LATER_TOP and _is_later(key):
            fail(key, _later(key))
        fail(key, unknown_setting(key, TOP_LEVEL))
    for key in TOP_LEVEL + tuple(KEYS):
        if key in raw and key not in V1_TOP:
            need(key)

    dates, presets = DEFAULT_DATES, ranges.presets_default()
    if "dates" in raw:
        value = raw["dates"]
        if isinstance(value, dict):
            need("dates", "dates with presets")
            check_keys(value, ("default", "presets"), lambda k, m: _fail_in(file, value, k, m))
            dates = _phrase(value.get("default", DEFAULT_DATES), "dates", fail)
            if "presets" in value:
                listed = value["presets"]
                if not isinstance(listed, list) or not listed:
                    fail("dates", "presets is a list of date ranges, like [last_7_days, last_30_days, all].")
                presets = list(dict.fromkeys(_phrase(p, "dates", lambda k, m: _fail_in(file, value, "presets", m))
                                             for p in listed))
        else:
            dates = _phrase(value, "dates", fail)
            if value not in DATE_PRESETS:
                need("dates", f"dates: {value}")

    grain, grains = "day", list(GRAINS)
    if "grain" in raw:
        value = raw["grain"]
        if isinstance(value, dict):
            check_keys(value, ("default", "options"), lambda k, m: _fail_in(file, value, k, m))
            if "options" in value:
                options = value["options"]
                if not isinstance(options, list) or not options:
                    _fail_in(file, value, "options", "options is a list of grains, like [day, week, month].")
                grains = [_grain(g, "grain", lambda k, m: _fail_in(file, value, "options", m)) for g in options]
                grains = [g for g in GRAINS if g in grains]
            grain = _grain(value.get("default", grains[0] if "day" not in grains else "day"), "grain",
                           lambda k, m: _fail_in(file, value, "default", m))
            if grain not in grains:
                _fail_in(file, value, "default", f"The default grain {grain} isn't one of the options: {', '.join(grains)}.")
        else:
            grain = _grain(value, "grain", fail)
        if problem := ranges.pinned_grain_problem(dates, grain):  # 12.2.11 rule 3
            fail("grain", problem)
    compare = raw.get("compare", "none")
    if compare not in ranges.COMPARE:
        fail("compare", f"compare is one of: {', '.join(ranges.COMPARE)}.{suggestion(str(compare), list(ranges.COMPARE))}")
    time = _name(raw.get("time", "metric_time"), "time", fail, "a time dimension, like metric_time")
    palette = colors.parse_colors(raw["colors"], lambda m: fail("colors", m)) if "colors" in raw else None
    change_colors = raw.get("change_colors", True)
    if not isinstance(change_colors, bool):
        fail("change_colors", "change_colors is true or false.")

    specs = _filters(raw, file, need, fail)
    names = [f.dimension for f in specs]

    extra = {}
    for key in KEYS:
        if key in raw:
            extra[key] = KEYS[key].parse(raw[key], raw, file)
    blocks = raw.get("blocks")
    if replacing:
        if blocks is not None:
            fail("blocks", f"A {replacing[0]} dashboard has no blocks. Remove blocks:, or {replacing[0]}:.")
        blocks = []
    elif not isinstance(blocks, list) or not blocks:
        fail("blocks", "Add at least one block under blocks:.")
    parsed = [parse_block(item, file, version, lines.get("blocks", 1), needs) for item in blocks]
    for block in parsed:  # 12.2.11 rule 3: a block's pinned hours, minutes or seconds against its range
        if block.grain and (problem := ranges.pinned_grain_problem(block.dates or dates, block.grain)):
            raise DashboardError(file, block.line, problem)
    for block in parsed:
        scope = getattr(block, "filters", None)
        for dimension in scope or ():
            if dimension not in names:
                known = ", ".join(names) or "none"
                raise DashboardError(file, block.line, f"This block's filters must be the page's filters. "
                                                       f"{dimension} isn't one; the page's: {known}.")

    dashboard = Dashboard(
        name=name, file=file, title=_text(raw.get("title"), "title", fail) or name, dates=dates, filters=names,
        blocks=parsed, lines=lines, version=version, description=_text(raw.get("description"), "description", fail),
        presets=presets, grain=grain, grains=grains, compare=compare, time=time, filter_specs=specs,
        colors=palette if isinstance(palette, dict) else None, change_colors=change_colors,
        kind=replacing[0] if replacing else "blocks", extra=extra, needs=sorted(needs),
    )
    if version == 1 and dashboard.needs:
        line, what = dashboard.needs[0]
        raise DashboardError(file, line, f"{what} needs version: 2. Change the first line to version: 2 "
                                         "(needs ml 0.2 or later).")
    return dashboard


def _fail_in(file: str, mapping: object, key: str, message: str) -> NoReturn:
    line = mapping.get("__lines__", {}).get(key, mapping.get("__line__", 1)) if isinstance(mapping, dict) else 1
    raise DashboardError(file, line, message)


def _filters(raw: dict, file: str, need: Callable, fail: Fail) -> list[Filter]:
    listed = raw.get("filters") or []
    if not isinstance(listed, list):
        fail("filters", "filters is a list of dimension names, like [brand__name], or of settings for each.")
    line = raw["__lines__"].get("filters", 1)
    found: list[Filter] = []
    for entry in listed:
        if isinstance(entry, str):
            spec = Filter(dimension=entry, line=line)
        elif isinstance(entry, dict):
            need("filters", "A filter with settings", entry.get("__line__", line))
            spec = _filter(entry, file)
        else:
            fail("filters", "Each filter is a dimension name, like brand__name, or its settings, "
                            "like {dimension: brand__name, label: Brand}.")
        if spec.dimension in [f.dimension for f in found]:
            raise DashboardError(file, spec.line, f"{spec.dimension} is listed twice under filters.")
        found.append(spec)
    return found


def _filter(entry: dict, file: str) -> Filter:
    lines = entry["__lines__"]
    start = entry["__line__"]

    def fail(key: str, message: str) -> NoReturn:
        raise DashboardError(file, lines.get(key, start), message)

    own = next((key for key in ("metric", "segment") if key in entry and key in FILTERS), None)
    if own is not None:  # D13.2: a metric condition or a segment; its registered setting checks every key
        if "dimension" in entry:
            fail("dimension", f"A {'metric condition' if own == 'metric' else 'segment'} has no dimension.")
        return Filter(dimension=f"{own}#{start}", line=start, label=_text(entry.get("label"), "label", fail),
                      extra=FILTERS[own].parse(entry, file) or {})

    for key, _ in items(entry):
        if key in FILTER_KEYS or key in FILTERS:
            continue
        if key in _LATER_FILTER and _is_later(key):
            fail(key, _later(key))
        fail(key, unknown_setting(key, FILTER_KEYS))
    if "dimension" not in entry:
        fail("", "A filter with settings needs dimension:, like {dimension: brand__name, label: Brand}.")
    dimension = _name(entry["dimension"], "dimension", fail)
    select = entry.get("select", "many")
    if select not in ("many", "one"):
        fail("select", "select is many or one.")
    default = entry.get("default") if not ("op" in entry and "op" in FILTERS) else None
    values: list = []
    if default is not None:
        values = default if isinstance(default, list) else [default]
        if not all(isinstance(v, (str, int, float)) and not isinstance(v, bool) for v in values):
            fail("default", "A default is a value, or a list of values, like [Social, Paid Search].")
        values = [str(v) for v in values]
        if select == "one" and len(values) != 1:
            fail("default", "A filter with select: one has one default value.")
        if len(values) > MAX_PICKS:
            fail("default", f"A filter picks at most {MAX_PICKS} values.")
        for value in values:
            try:
                quote(value)  # template delimiters, backslashes and line breaks are refused, with the line
            except ProjectError as error:
                fail("default", str(error))
    if select == "one" and not values:
        fail("select", "A filter with select: one needs a default, the value it starts on.")
    blank = entry.get("blank", False)
    if not isinstance(blank, bool):
        fail("blank", "blank is true or false.")
    if blank and not values:
        fail("blank", 'Use op: is_null for "blank only".')
    extra = {}
    for key in FILTERS:
        if key in entry:
            extra.update(FILTERS[key].parse(entry, file) or {})
    return Filter(dimension=dimension, line=start, label=_text(entry.get("label"), "label", fail), select=select,
                  default=tuple(dict.fromkeys(values)), blank=blank, extra=extra)


def parse_block(item: object, file: str, version: int = LATEST, line: int = 1,
                needs: list[tuple[int, str]] | None = None) -> Block:
    """One block from its YAML mapping (public for Explore and the editor,
    Part 12's 12.5.2 item 11). `needs` collects the version 2 features it uses."""
    needs = needs if needs is not None else []
    if not isinstance(item, dict):
        raise DashboardError(file, line, f"Each block starts with its type: {', '.join(BLOCK_TYPES)}.")
    lines = item["__lines__"]
    start = item["__line__"]

    def fail(key: str, message: str) -> NoReturn:
        raise DashboardError(file, lines.get(key, start), message)

    def need(key: str, what: str | None = None) -> None:
        needs.append((lines.get(key, start), what or key))

    kinds = [key for key, _ in items(item) if key in BLOCK_TYPES or key in BLOCKS]
    if len(kinds) != 1:
        fail("", f"Each block needs exactly one type: {', '.join((*BLOCK_TYPES, *BLOCKS))}.")
    kind = kinds[0]
    if kind in BLOCKS:
        needs.append((start, f"A {kind} block"))
        return BLOCKS[kind].parse(item, file)
    if kind not in V1_TYPES:
        need(kind, f"A {kind} block")

    own = TYPE_OPTIONS[kind]
    registered = {key: OPTIONS[f"{kind}:{key}"] for key in [k.split(":", 1)[1] for k in OPTIONS if k.startswith(f"{kind}:")]}
    allowed = {kind, *COMMON, *own, *registered, *(k for k in chartopts.KEYS if chartopts.applies(k, kind))}
    if version == 1:
        allowed.update(V1_OPTIONS)  # version 1 took these on every block, and ignored what didn't apply
    for key, _ in items(item):
        if key in allowed:
            if key not in (kind, *V1_OPTIONS):
                need(key)
            continue
        if key in chartopts.KEYS:
            chartopts.parse({key: item[key]}, kind, fail)  # says the option does nothing on this type
        if key == "forecast_note":
            fail(key, "forecast_note belongs on a footnote block.")
        if key in _LATER_BLOCK and _is_later(key):
            fail(key, _later(key))
        others = [t for t, options in TYPE_OPTIONS.items() if key in options]
        if others:
            fail(key, f"{key} works on {' and '.join(others)} blocks, not on a {kind}.")
        fail(key, unknown_setting(key, sorted(allowed - {kind})))

    block = Block(type=kind, metrics=[], line=lines[kind])
    block.title = _text(item.get("title"), "title", fail)
    block.label = _text(item.get("label"), "label", fail)
    block.subtitle = _text(item.get("subtitle"), "subtitle", fail)
    if "dates" in item:
        block.dates = _phrase(item["dates"], "dates", fail)
        if item["dates"] not in DATE_PRESETS:
            need("dates", f"dates: {item['dates']}")
    if "grain" in item:
        block.grain = _grain(item["grain"], "grain", fail)
        if block.grain not in V1_GRAINS:
            need("grain", f"grain: {block.grain}")
    elif kind == "line" and version == 1:
        block.grain = "day"  # version 1 lines kept their own grain, day unless set
    if "time" in item:
        block.time = _name(item["time"], "time", fail, "a time dimension, like metric_time")
    if "filters" in item:
        scope = item["filters"]
        if not isinstance(scope, list) or not all(isinstance(s, str) for s in scope):
            fail("filters", "A block's filters is a list of the page's filters, like [brand__name], or [] for none.")
        block.filters = list(dict.fromkeys(scope))

    value = item[kind]
    if kind == "footnote":
        if not isinstance(value, str) or not value.strip():
            fail(kind, "A footnote is text.")
        block.text = value
        if "forecast_note" in item:
            block.forecast_note = item["forecast_note"]
            if not isinstance(block.forecast_note, bool):
                fail("forecast_note", "forecast_note is true or false.")
    elif kind == "table":
        columns = _columns(value, item, file, kind, need, fail)
        block.metrics = list(dict.fromkeys(c["metric"] for c in columns if c.get("metric")))
        if any(c["kind"] != "metric" or c["label"] is not None for c in columns):
            block.columns = columns  # plain metric names stay in metrics alone (columns_of)
    else:
        metrics = [value] if isinstance(value, str) else value
        if not isinstance(metrics, list) or not metrics or not all(isinstance(m, str) and m for m in metrics):
            fail(kind, f"{kind} needs a metric name, or a list of them.")
        if kind in ("stat", "bar") and len(metrics) != 1:
            fail(kind, f"A {kind} block shows one metric.")
        block.metrics = list(dict.fromkeys(metrics))

    if kind in ("table", "bar") or ("by" in item and kind in ("line", "area", "column")):
        _by(block, item, kind, version, need, fail)
    elif "by" in item and kind == "stat" and version == 1:
        block.by = _name(item["by"], "by", fail)  # version 1 took by on any block, and ignored it
    elif "by" in item:
        fail("by", f"by doesn't apply to a {kind}. Remove it.")

    if kind == "stat":
        _stat(block, item, fail)
    if kind in ("line", "area", "column", "bar"):
        block.chart = chartopts.parse(item, kind, fail) or None
        for name in (block.chart or {}).get("right", ()):
            if name not in block.metrics:
                block.metrics.append(name)
        if kind != "bar":
            _series(block, item, kind, fail, version)
    if kind == "table":
        if "totals" in item:
            block.totals = item["totals"]
            if not isinstance(block.totals, bool):
                fail("totals", "totals is true or false.")
        block.limit = _limit(item["limit"], "limit", fail) if "limit" in item else None
        block.chart = chartopts.parse(item, kind, fail) or None
        _table_sort(block, item, fail)
    if kind == "bar":
        block.limit = _limit(item["limit"], "limit", fail) if "limit" in item else None
        if "sort" in item:
            block.sort = item["sort"]
            if block.sort not in BAR_SORTS:
                fail("sort", f"A bar's sort is one of: {', '.join(BAR_SORTS)}.")
        if "sublabel" in item:
            block.sublabel = _name(item["sublabel"], "sublabel", fail, "a metric, like channel_count")
    if registered:
        block.extra = {key: option.parse(item[key], item, file) for key, option in registered.items() if key in item} or None
    return block


def columns_of(block: Block) -> list[dict]:
    """A table's columns: the ones its file sets, or one per metric."""
    if block.columns is not None:
        return block.columns
    return [{"kind": "metric", "key": m, "metric": m, "label": None} for m in block.metrics]


def sort_of(block: Block) -> str | None:
    """A block's sort: its own, else 2.4.5's default (a table and a chart along a
    dimension by their first metric, descending; a bar desc)."""
    if block.sort is not None:
        return block.sort
    if block.type == "bar":
        return "desc"
    if block.type == "table":
        metrics = [c["key"] for c in columns_of(block) if c["kind"] == "metric"]
        by = block.by if isinstance(block.by, list) else [block.by] if block.by else []
        return f"-{metrics[0]}" if metrics else (by[0] if by else None)
    if block.type in chartopts.TIME_CHARTS and chartopts.x_dimension(block.chart or {}):
        return f"-{block.metrics[0]}"
    return None


def stack_of(block: Block) -> bool | str:
    """An area's or column's stacking: its own, else stacked when split."""
    if block.stack is not None:
        return block.stack
    return block.type in ("area", "column") and block.by is not None


def limit_of(block: Block) -> int | None:
    """A block's row or series limit: its own, else 2.4.5's default for its type
    (a table 100, a bar 20, a chart's split 10, a chart along a dimension 20)."""
    if block.limit is not None:
        return block.limit
    if block.type in ("table", "bar"):
        return DEFAULT_LIMITS[block.type]
    if block.type in chartopts.TIME_CHARTS:
        if chartopts.x_dimension(block.chart or {}):
            return DEFAULT_LIMITS["x"]
        if block.by is not None:
            return DEFAULT_LIMITS["series"]
    return None


def _by(block: Block, item: dict, kind: str, version: int, need: Callable, fail: Fail) -> None:
    if "by" not in item:
        if kind == "bar":
            fail(kind, "A bar block needs `by:`, the dimension to group by.")
        if kind == "table" and version == 1:
            fail(kind, "A table block needs `by:`, the dimension to group by.")
        if kind == "table":
            need(kind, "A table without by")
        return
    value = item["by"]
    if kind == "table" and isinstance(value, list):
        if not value or not all(isinstance(v, str) and v for v in value):
            fail("by", "by is a dimension, like brand__name, or a list of them.")
        if len(value) > MAX_BY:
            fail("by", f"A table groups by at most {MAX_BY} dimensions.")
        if len(value) > 1:
            need("by", "A table grouped by several dimensions")
        block.by = list(dict.fromkeys(value)) if len(value) > 1 else value[0]
        if any(date_column(v) for v in value):
            need("by", "A table with a date column")
        return
    block.by = _name(value, "by", fail)
    if kind == "line" and version == 1:
        return  # version 1 took by on a line and ignored it; the page still does (_series_chart)
    if kind == "line":
        need("by", "by on a line")


def date_column(name: str) -> tuple[str, str] | None:
    """A date as a column of a table, metric_time__day: (the time dimension, the grain). The
    grain is the column's own: the page's grain switch doesn't change it."""
    time, _, grain = name.rpartition("__")
    return (time, grain) if time and grain in GRAINS else None


def _stat(block: Block, item: dict, fail: Fail) -> None:
    spark = item.get("sparkline", False)
    if spark is True:
        block.sparkline = dict(SPARKLINE)
    elif isinstance(spark, str):
        block.sparkline = {"grain": _grain(spark, "sparkline", fail), "periods": spark_periods(spark)}
    elif isinstance(spark, dict):
        check_keys(spark, ("grain", "periods"), lambda k, m: fail("sparkline", m))
        periods = spark.get("periods", spark_periods(spark.get("grain", "week")))
        if isinstance(periods, bool) or not isinstance(periods, int) or not 2 <= periods <= 52:
            fail("sparkline", "A sparkline shows 2 to 52 periods.")
        block.sparkline = {"grain": _grain(spark.get("grain", "week"), "sparkline", fail), "periods": periods,
                           **({"fixed": True} if "periods" in spark else {})}
    elif spark is not False:
        fail("sparkline", "sparkline is true, a grain like week, {grain: week, periods: 12}, or false.")
    if "compare" in item:
        block.compare = item["compare"]
        if block.compare not in STAT_COMPARE:
            fail("compare", f"A stat's compare is one of: {', '.join(STAT_COMPARE)}.")
    block.note = _text(item.get("note"), "note", fail)


def _series(block: Block, item: dict, kind: str, fail: Fail, version: int = LATEST) -> None:
    """line, area and column: the split, stacking and the axis."""
    chart = block.chart or {}
    right = set(chart.get("right", ()))
    left = [m for m in block.metrics if m not in right]
    if block.by is not None and len(left) != 1 and version != 1:
        fail("by", f"by splits one metric. This {kind} has {len(left)}: {', '.join(left)}. "
                   "Split one metric, or remove by.")
    x = chartopts.x_dimension(chart)
    if x is not None:
        if block.by is not None:
            fail("x", "A chart with x: a dimension can't also group by. Remove one.")
        if "grain" in item:
            fail("x", "grain doesn't apply when x is a dimension. Remove one.")
        block.limit = _limit(item["limit"], "limit", fail) if "limit" in item else None
        if "sort" in item:
            block.sort = _chart_sort(item["sort"], block, x, fail)
    else:
        if "sort" in item:
            fail("sort", "sort works on a chart whose x is a dimension. Time charts run in time order.")
        block.limit = _limit(item["limit"], "limit", fail) if "limit" in item else None
    if kind in ("area", "column") and "stack" in item:
        stack = item["stack"]
        if stack not in chartopts.STACKS or isinstance(stack, (int, float)) and not isinstance(stack, bool):
            fail("stack", "stack is true, false or percent.")
        block.stack = stack
    if kind in ("line", "area") and "y_zero" in item:
        block.y_zero = item["y_zero"]
        if not isinstance(block.y_zero, bool):
            fail("y_zero", "y_zero is true or false.")
    if kind == "line" and "forecast_style" in item:
        style = item["forecast_style"]
        if style == "band" and _is_later("forecast_style: band"):
            fail("forecast_style", _later("forecast_style: band"))
        if style not in FORECAST_STYLES:
            fail("forecast_style", f"forecast_style is one of: {', '.join(FORECAST_STYLES)}.")
        block.forecast_style = style


def _chart_sort(value: object, block: Block, x: str, fail: Fail) -> str:
    keys = [*block.metrics, x]
    if not isinstance(value, str) or value.lstrip("-") not in keys:
        fail("sort", f"sort names a metric of the chart or its x dimension: {', '.join(keys)}; - for descending.")
    return value


def _columns(value: object, item: dict, file: str, kind: str, need: Callable, fail: Fail) -> list[dict]:
    listed = [value] if isinstance(value, (str, dict)) else value
    if not isinstance(listed, list) or not listed:
        fail(kind, "A table lists its columns: metric names, {metric, label} or {sparkline, label}.")
    columns: list[dict] = []
    for entry in listed:
        if isinstance(entry, str) and entry:
            columns.append({"kind": "metric", "key": entry, "metric": entry, "label": None})
            continue
        if not isinstance(entry, dict):
            fail(kind, "Each table column is a metric name, {metric, label} or {sparkline, label}.")
        need(kind, "A table column with settings")
        line = entry.get("__line__", item["__lines__"].get(kind, item["__line__"]))
        keys = [k for k, _ in items(entry)]

        def fail_here(key: str, message: str, entry: dict = entry, line: int = line) -> NoReturn:
            raise DashboardError(file, entry.get("__lines__", {}).get(key, line), message)

        told = [k for k in keys if k in COLUMNS]
        if told:
            column = COLUMNS[told[0]].parse(entry, file)
            columns.append(column)
            continue
        later = [k for k in keys if k in _LATER_COLUMN and _is_later(k)]
        if later:
            fail_here(later[0], _later(later[0]))
        if "sparkline" in entry:
            check_keys(entry, ("sparkline", "label", "grain", "periods"), fail_here)
            metric = _name(entry["sparkline"], "sparkline", fail_here, "a metric, like gross_adds")
            periods = entry.get("periods", spark_periods(entry.get("grain", "week")))
            if isinstance(periods, bool) or not isinstance(periods, int) or not 2 <= periods <= 52:
                fail_here("periods", "A sparkline shows 2 to 52 periods.")
            columns.append({"kind": "sparkline", "key": f"spark:{metric}", "metric": metric,
                            "label": _text(entry.get("label"), "label", fail_here),
                            "grain": _grain(entry.get("grain", "week"), "grain", fail_here), "periods": periods,
                            **({"fixed": True} if "periods" in entry else {})})
        elif "metric" in entry:
            check_keys(entry, ("metric", "label"), fail_here)
            metric = _name(entry["metric"], "metric", fail_here, "a metric, like gross_adds")
            columns.append({"kind": "metric", "key": metric, "metric": metric,
                            "label": _text(entry.get("label"), "label", fail_here)})
        else:
            fail_here("", "A table column with settings names its metric: {metric: gross_adds, label: Gross adds}.")
    seen = set()
    for column in columns:
        if column["key"] in seen:
            fail(kind, f"{column['key']} is in this table twice.")
        seen.add(column["key"])
    return columns


def _table_sort(block: Block, item: dict, fail: Fail) -> None:
    metrics = [c["key"] for c in columns_of(block) if c["kind"] == "metric"]
    by = block.by if isinstance(block.by, list) else [block.by] if block.by else []
    keys = [*by, *metrics]
    if "sort" not in item:
        return
    sort = item["sort"]
    if not isinstance(sort, str) or sort.lstrip("-") not in keys:
        fail("sort", f"sort names a column of the table, - for descending. Sort by one of: {', '.join(keys)}."
                     f"{suggestion(str(sort).lstrip('-'), keys)}")
    block.sort = sort


# ---- checking against the metrics ----------------------------------------------------------


def check_block(block: Block, engine: Engine, dashboard: Dashboard | None = None, workspace=None) -> None:
    """Checks one block's names against the metrics (public for Explore and the
    editor, Part 12's 12.5.2 item 11)."""
    file = dashboard.file if dashboard is not None else "block"

    def fail(message: str) -> NoReturn:
        raise DashboardError(file, block.line, message)

    if block.type in BLOCKS:
        if BLOCKS[block.type].check is not None:
            BLOCKS[block.type].check(block, engine, dashboard, workspace)
        return
    for name in block.metrics:
        try:
            engine.check_metric(name)
        except ProjectError as error:
            fail(str(error))
    time = block.time or (dashboard.time if dashboard is not None else "metric_time")
    for name in block.metrics:
        times = engine.time_dimensions_of(name)
        if time not in times:
            fail(f"{engine.metrics[name].label} has no time dimension {time}. It has: {', '.join(sorted(times))}.")
    right = set((block.chart or {}).get("right", ()))
    split = [m for m in block.metrics if m not in right] if block.type in chartopts.TIME_CHARTS else block.metrics
    for dimension in ([block.by] if isinstance(block.by, str) else block.by or []):
        try:
            engine.check_dimension(dimension, split)
        except ProjectError as error:
            fail(str(error))
        if dimension in engine.time_dimensions or dimension.startswith("metric_time"):
            if block.type == "table":
                if date_column(dimension) is not None:
                    continue
                fail(f"{dimension} is a date. As a column of a table it needs its grain, like {dimension}__day.")
            fail(f"{dimension} is a date. Group by time with grain: instead.")
    if block.type == "table" and any(c.get("kind") == "sparkline" for c in block.columns or ()) \
            and any(date_column(d) for d in (block.by if isinstance(block.by, list) else [block.by] if block.by else [])):
        fail("A table with a date column has a row for each date, so it takes no sparklines. Remove one or the other.")
    grains = [g for g in (block.grain, (block.sparkline or {}).get("grain")) if g]
    grains += [c["grain"] for c in block.columns or () if c.get("kind") == "sparkline"]
    for grain in grains:
        try:
            engine.check_dimension(f"{time}__{grain}", block.metrics)
        except ProjectError as error:
            fail(str(error))
    if block.sublabel is not None:
        if block.sublabel not in engine.metrics:
            fail(f"No metric named {block.sublabel}.{suggestion(block.sublabel, list(engine.metrics))}")
        try:
            engine.check_dimension(block.by, [block.sublabel])
        except ProjectError as error:
            fail(str(error))
    chartopts.check(block, engine, fail)
    for key, value in (block.extra or {}).items():
        option = OPTIONS.get(f"{block.type}:{key}")
        if option is not None and option.check is not None:
            option.check(block, engine, dashboard)
    for column in block.columns or ():
        registered = COLUMNS.get(column.get("kind", ""))
        if registered is not None and registered.check is not None:
            registered.check(column, block, engine, dashboard)


def _operators_built() -> bool:
    from .dashboard_api import operators_built

    return operators_built()


def filter_kind(engine: Engine, dimension: str) -> str:
    """category for a dimension, entity for an entity that names a thing."""
    return "entity" if "__" not in dimension and any(dimension in engine.entities(m) for m in engine.metrics) \
        else "category"


def check_dashboard(dashboard: Dashboard, engine: Engine, workspace=None, context=None) -> None:
    """Checks every name in the file against the metrics dbt defines. `workspace`,
    when given (ml build's check step), lets checks look values up in the
    warehouse, such as a filter's default. `context` is the save's SaveContext,
    for registered top-level keys that refuse some saves."""
    _registered()
    used: set[str] = set()
    for block in dashboard.blocks:
        check_block(block, engine, dashboard, workspace)
        used.update(getattr(block, "metrics", ()))
    for spec in dashboard.filter_specs:
        _check_filter(spec, dashboard, engine, used, workspace)
    for key, value in dashboard.extra.items():
        if key in KEYS and KEYS[key].check is not None:
            KEYS[key].check(dashboard, engine, context)


def _check_filter(spec: Filter, dashboard: Dashboard, engine: Engine, used: set[str], workspace) -> None:
    name = spec.dimension

    def fail(message: str) -> NoReturn:
        raise DashboardError(dashboard.file, spec.line, message)

    if "#" in name:  # a metric condition or a segment (D13.2): its own registered check
        own = FILTERS.get(name.split("#", 1)[0])
        if own is not None and own.check is not None:
            own.check(spec, engine, dashboard, workspace)
        return

    if spec.blank and not _operators_built():  # written by Part 11's filters module (D13; 12.2.5)
        fail("blank: true isn't built yet in this branch.")

    if name in engine.time_dimensions or name.startswith("metric_time"):
        fail(f"{name} is a date. Use `dates:` for the date range instead.")
    if not is_name(name):
        fail(f"{str(name)[:80]!r} isn't a dimension name.")
    usable: set[str] = set()
    for metric in used:
        if metric not in engine.metrics:
            continue
        rows = engine.row_entities(metric)
        if name in rows:
            fail(f"{name} identifies single rows, so it can't be a filter. Filter by one of its dimensions instead.")
        usable.update(d for d in engine.dimensions(metric) if d not in engine.time_dimensions)
        usable.update(e for e in engine.entities(metric) if e not in rows)
    if name not in usable:
        known = sorted(d for d in usable if not d.startswith("metric_time"))
        fail(f"No metric on this dashboard can be filtered by {name}.{suggestion(name, known)}")
    for key, value in spec.extra.items():
        if key in FILTERS and FILTERS[key].check is not None:
            FILTERS[key].check(spec, engine, dashboard, workspace)
    if workspace is None or not spec.default:
        return
    found = workspace.known(name, list(spec.default))
    for value in spec.default:
        if value not in found:
            close = difflib.get_close_matches(value, workspace.values(name), n=1)
            hint = f" Did you mean {close[0]}?" if close else ""
            fail(f"Default {value} isn't a value of {name}.{hint}")
