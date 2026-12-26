"""Chart options in dashboard files (contract 2.4.5 and Part 12, 12.2.2): the parsers
and checks for the display options every chart takes, and for the axis options of
the core time charts. Shared with P7's blocks, which allow the options that apply to
them with `allow()`.

Display options: legend, grid, axes, labels, decimals, ticks, opacity and colors
(tooltips are always on, Q-EC13, so tooltip is refused with its sentence). Axis options, on
line, area and column: x (time, or a dimension), right (metrics on a right-hand
axis), right_type, right_by, right_stack, and sort when x is a dimension.

`parse(item, kind, fail)` turns a block's mapping into a dict of the options it
sets, checked for shape; `check(block, engine, fail)` checks the names against the
metrics. `fail(key, message)` raises the file's error on the key's line. Values are
plain (bools, numbers, strings, small dicts), so they go into payloads as they are.

Imports nothing heavy.
"""

from __future__ import annotations

from typing import Callable, Mapping, NoReturn, Sequence

from . import colors

TIME_CHARTS = ("line", "area", "column")
CORE = (*TIME_CHARTS, "bar")
CHARTS = (*CORE, "pie", "scatter", "treemap")
# Which block types each option applies to. P7 adds its own types with allow().
APPLIES: dict[str, set[str]] = {
    "legend": set(CHARTS),
    "grid": {*CORE, "scatter"},
    "axes": {*CORE, "scatter"},
    "tooltip": set(CHARTS),
    "labels": {*CORE, "pie", "treemap", "scatter"},
    "decimals": {*CHARTS, "table", "pivot"},
    "ticks": {*TIME_CHARTS, "scatter"},
    "opacity": {*TIME_CHARTS, "scatter", "treemap"},
    "colors": set(CHARTS),
    "x": set(TIME_CHARTS),
    "right": set(TIME_CHARTS),
    "right_type": set(TIME_CHARTS),
    "right_by": set(TIME_CHARTS),
    "right_stack": set(TIME_CHARTS),
}
KEYS = tuple(APPLIES)
MAX_RIGHT = 2
TOOLTIP_OPTION = False  # Q-EC13, answered (round 5): tooltips are always on, with no switch
STACKS = (True, False, "percent")

Fail = Callable[[str, str], NoReturn]


def allow(option: str, *types: str) -> None:
    """Lets another module's block types take an option (P7's pie, scatter, ...)."""
    APPLIES.setdefault(option, set()).update(types)


def applies(option: str, kind: str) -> bool:
    return kind in APPLIES.get(option, ())


def _bool(value: object, key: str, fail: Fail) -> bool:
    if not isinstance(value, bool):
        fail(key, f"{key} is true or false.")
    return value


def _sides(value: object, key: str, fail: Fail, parse_one: Callable[[object], object]) -> object:
    """A value, or {left: …, right: …} for the two axes."""
    if isinstance(value, Mapping):
        sides = {k: v for k, v in value.items() if not str(k).startswith("__")}
        if not sides or set(sides) - {"left", "right"}:
            fail(key, f"{key} takes one value, or left: and right:, like {key}: {{left: 0, right: 2}}.")
        return {side: parse_one(v) for side, v in sides.items()}
    return parse_one(value)


def _whole(value: object, low: int, high: int, key: str, fail: Fail) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        fail(key, f"{key} must be a whole number from {low} to {high}.")
    return value


def _opacity(value: object, fail: Fail) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        fail("opacity", "opacity must be from 0.1 to 1, in steps of 0.1.")
    tenths = round(float(value) * 10)
    if not 1 <= tenths <= 10 or abs(float(value) * 10 - tenths) > 1e-9:
        fail("opacity", "opacity must be from 0.1 to 1, in steps of 0.1.")
    return tenths / 10


def _directions(value: object, key: str, fail: Fail) -> bool | dict:
    """grid and axes: true, false, or {x: bool, y: bool}."""
    if isinstance(value, Mapping):
        found = {k: v for k, v in value.items() if not str(k).startswith("__")}
        if not found or set(found) - {"x", "y"} or not all(isinstance(v, bool) for v in found.values()):
            fail(key, f"{key} is true, false, or {{x: true, y: false}}.")
        return {"x": found.get("x", True), "y": found.get("y", True)}
    return _bool(value, key, fail)


def _names(value: object, key: str, fail: Fail) -> list[str]:
    names = [value] if isinstance(value, str) else value
    if not isinstance(names, list) or not names or not all(isinstance(n, str) and n for n in names):
        fail(key, f"{key} takes a metric name, or a list of them.")
    return list(dict.fromkeys(names))


def parse(item: Mapping, kind: str, fail: Fail) -> dict:
    """The chart options a block sets, checked for shape. An option the block's
    type doesn't draw is refused: `labels on a table does nothing. Remove it.`"""
    found: dict = {}
    for key in KEYS:
        if key not in item:
            continue
        if not applies(key, kind):
            fail(key, f"{key} on a {kind} does nothing. Remove it.")
        value = item[key]
        if key == "tooltip":
            if not TOOLTIP_OPTION:
                fail(key, "tooltip isn't an option: tooltips are always on.")
            found[key] = _bool(value, key, fail)
        elif key == "legend":
            found[key] = _bool(value, key, fail)
        elif key in ("grid", "axes"):
            found[key] = _directions(value, key, fail)
        elif key == "labels":
            if value not in (True, False, "percent") or isinstance(value, (int, float)) and not isinstance(value, bool):
                fail(key, "labels is true, false or percent.")
            found[key] = value
        elif key == "decimals":
            found[key] = _sides(value, key, fail, lambda v: _whole(v, 0, 6, "decimals", fail))
        elif key == "ticks":
            found[key] = _sides(value, key, fail, lambda v: _whole(v, 2, 20, "ticks", fail))
        elif key == "opacity":
            found[key] = _sides(value, key, fail, lambda v: _opacity(v, fail))
        elif key == "colors":
            each = kind in ("bar", "column")
            found[key] = colors.parse_colors(value, lambda message: fail(key, message), each=each)
        elif key == "x":
            if not isinstance(value, str) or not value:
                fail(key, "x is time, or a dimension like brand__name.")
            found[key] = value
        elif key == "right":
            right = _names(value, key, fail)
            if len(right) > MAX_RIGHT:
                fail(key, f"At most {MAX_RIGHT} metrics go on the right axis.")
            found[key] = right
        elif key == "right_type":
            if value not in TIME_CHARTS:
                fail(key, f"right_type is one of: {', '.join(TIME_CHARTS)}.")
            found[key] = value
        elif key == "right_by":
            if not isinstance(value, str) or not value:
                fail(key, "right_by is one dimension, like brand__name.")
            found[key] = value
        elif key == "right_stack":
            if value not in STACKS or isinstance(value, (int, float)) and not isinstance(value, bool):
                fail(key, "right_stack is true, false or percent.")
            found[key] = value
    right = found.get("right")
    for key in ("right_type", "right_by", "right_stack"):
        if key in found and not right:
            fail(key, f"{key} needs right:, the metrics on the right axis.")
    if "right_by" in found and len(right) != 1:
        fail("right_by", "right_by splits one right-axis metric. Put one metric under right:.")
    if right:
        found.setdefault("right_type", "line" if kind == "column" else kind)
        if "right_stack" in found and found["right_type"] not in ("area", "column"):
            fail("right_stack", "right_stack works when right_type is area or column.")
        if "right_by" in found:
            found.setdefault("right_stack", True if found["right_type"] in ("area", "column") else False)
    for key in ("decimals", "ticks", "opacity"):
        if isinstance(found.get(key), dict) and "right" in found[key] and not right:
            fail(key, f"{key} sets right:, but the block has no right: metrics.")
    return found


def x_dimension(options: Mapping) -> str | None:
    """The dimension on the horizontal axis, or None for time."""
    x = options.get("x")
    return None if x in (None, "time") else x


def additive(info) -> bool:
    """Whether a metric's values add up (simple, sum or count): pies, treemaps,
    percent labels and stacks of shares need that."""
    return getattr(info, "kind", None) == "simple" and getattr(info, "agg", None) in ("sum", "count")


def check(block, engine, fail: Callable[[str], NoReturn]) -> None:
    """The chart options against the metrics: x and right_by are dimensions of the
    metrics they split, right names metrics, stacks of percents and percent
    labels of metrics that don't add up are refused. `fail(message)` raises on
    the block's line."""
    options = getattr(block, "chart", None) or {}
    metrics = list(block.metrics)
    for name in options.get("right", ()):
        if name not in engine.metrics:
            fail(f"No metric named {name}.{_suggest(name, list(engine.metrics))}")
    x = x_dimension(options)
    if x is not None:
        if getattr(block, "grain", None) is not None:
            fail("grain doesn't apply when x is a dimension. Remove one.")
        for metric in metrics:
            usable = _splits(engine, metric)
            if x not in usable:
                label = engine.metrics[metric].label
                fail(f"{label} can't be grouped by {x}. It has: {', '.join(usable) or 'no dimensions'}.")
    right_by = options.get("right_by")
    if right_by is not None:
        [metric] = options["right"]
        usable = _splits(engine, metric)
        if right_by not in usable:
            fail(f"{engine.metrics[metric].label} can't be grouped by {right_by}. It has: {', '.join(usable) or 'no dimensions'}.")
    right = set(options.get("right", ()))
    left = [m for m in metrics if m not in right]
    stack = getattr(block, "stack", None)
    if stack is None and getattr(block, "type", None) in ("area", "column") and getattr(block, "by", None):
        stack = True  # stacked when split, unless the file says otherwise
    stacks = [(stack, left)]
    if right:
        stacks.append((options.get("right_stack"), sorted(right)))
    for stack, names in stacks:
        if stack in (True, "percent"):
            for metric in names:
                info = engine.metrics[metric]
                if info.format == "percent":
                    fail(f"{info.label} is a percent; stacked percents don't add up. Use stack: false.")
    if options.get("labels") == "percent":
        for metric in metrics:
            info = engine.metrics[metric]
            if not additive(info):
                fail(f"{info.label}'s labels can't be percents: its parts don't add up. Use labels: true.")


def _splits(engine, metric: str) -> list[str]:
    """What a metric can be grouped by on an axis: its category dimensions and the
    entities that name a thing."""
    rows = engine.row_entities(metric)
    names = [d for d in engine.dimensions(metric) if d not in engine.time_dimensions and not d.startswith("metric_time")]
    return names + [e for e in engine.entities(metric) if e not in rows]


def _suggest(name: str, known: Sequence[str]) -> str:
    import difflib

    close = difflib.get_close_matches(str(name), list(known), n=1)
    return f" Did you mean {close[0]}?" if close else ""

