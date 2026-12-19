"""The query planner: splits one request for several metrics into the MetricFlow
requests that can answer it, so every number is exact (contract 2.4.2, rules 4,
9, 10 and 11).

Why it is needed:

- One MetricFlow request holds one base grain, and MetricFlow applies a `where`
  clause to every metric in it. A day filter on a weekly metric, or a currency
  filter on a metric without currencies, fails the whole request. So metrics are
  grouped by base grain and by the set of filters that apply to them (a metric's
  `one_of` default included), and the groups' frames are joined on the columns
  asked for.
- MetricFlow widens a date range to whole periods at week, month, quarter and
  year grain. So every request with dates also filters the time dimension at the
  metric's own base grain, from `date` objects. For a metric stored by week or
  month, the lower bound is the first day of the period holding the range's
  start (MetricFlow compares each period's first day with the bound), so a range
  starting on a Thursday keeps that week.
- Cumulative metrics with a window or grain-to-date, and metrics with a time
  offset, only mean something over time: MetricFlow refuses them without a time
  group-by. Asked for one number, ml queries them by day (their base grain) over
  the range and keeps the range's last day.

Filters reach MetricFlow only as text ml writes: dimension names that look like
names, and quoted values that the workspace has checked exist (rule 3 of 2.0).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from datetime import date
from typing import TYPE_CHECKING, Mapping, Sequence

from .files import ProjectError
from .ranges import GRAINS, period_start, span

if TYPE_CHECKING:
    from .engine import Engine

# Dimension names go inside a filter template, and in the cloud the metrics file
# comes from a customer's build, so a name must look like one before it gets there.
DIMENSION_NAME = re.compile(r"^[a-z_][a-z0-9_]*(__[a-z0-9_]+)*$")
# MetricFlow renders filters as Jinja templates, so a value must not open or close
# a template tag; a backslash breaks Snowflake's quoting.
UNSAFE = ("{{", "}}", "{%", "%}", "{#", "#}", "\\")
METRIC_TIME = "metric_time"


def unsafe(value: str) -> bool:
    return any(part in str(value) for part in UNSAFE)


def quote(value: str) -> str:
    """A value as SQL text inside a MetricFlow filter."""
    value = str(value)
    if unsafe(value):
        raise ProjectError(f"{value!r} can't be used as a filter value: it holds template text ({{{{, {{% or {{#) or a backslash.")
    return "'%s'" % value.replace("'", "''")


def filter_clause(name: str, values: Sequence[str], entity: bool = False) -> str:
    """`{{ Dimension('brand__name') }} in ('Aurora', 'Bolt')`, from checked parts."""
    if not DIMENSION_NAME.match(name):
        raise ProjectError(f"{name!r} isn't a dimension name.")
    kind = "Entity" if entity else "Dimension"
    quoted = [quote(v) for v in values]
    if not quoted:
        raise ProjectError(f"Pick at least one value of {name}.")
    if len(quoted) == 1:
        return "{{ %s('%s') }} = %s" % (kind, name, quoted[0])
    return "{{ %s('%s') }} in (%s)" % (kind, name, ", ".join(quoted))


def day_filter(time: str, grain: str, start: date | None, end: date | None) -> list[str]:
    """Rule 4: the range as a filter on the time dimension at the metric's base grain."""
    if not DIMENSION_NAME.match(time) or grain not in GRAINS:
        raise ProjectError(f"{time}__{grain} isn't a time dimension.")
    column = "{{ TimeDimension('%s', '%s') }}" % (time, grain)
    clauses = []
    if start is not None:
        clauses.append(f"{column} >= '{period_start(start, grain).isoformat()}'")
    if end is not None:
        clauses.append(f"{column} <= '{end.isoformat()}'")
    return clauses


def mentions(clause: str, name: str) -> bool:
    """Whether a filter ml wrote is about this dimension or entity."""
    return re.search(r"\(\s*'%s'\s*[,)]" % re.escape(name), clause) is not None


def pins_one_value(template: str, dimension: str) -> bool:
    """Whether a metric's own filter keeps exactly one value of the dimension:
    `{{ Dimension('currency__code') }} = 'USD'` and nothing else."""
    pattern = r"\s*\{\{\s*Dimension\(\s*'%s'\s*\)\s*\}\}\s*=\s*'[^']*'\s*" % re.escape(dimension)
    return re.fullmatch(pattern, template) is not None


def picks_several(clause: str) -> bool:
    """Whether a filter ml wrote keeps more than one value (filter_clause's `in`)."""
    return re.search(r"\}\}\s+in\s+\(", clause) is not None


@dataclass(frozen=True)
class Part:
    """One MetricFlow request of a plan."""

    metrics: tuple[str, ...]
    group_by: tuple[str, ...]  # what is compiled: the request's columns, plus the time column of a one-number part
    where: tuple[str, ...]
    start: date | None  # MetricFlow's own time constraint (metric_time only)
    end: date | None
    keep_last: str | None = None  # a one-number part: keep this time column's last period, then drop it
    keep_on: date | None = None  # that period's first day; None = the last day of the metric's data
    keep_grain: str | None = None
    clip: tuple[str, str] | None = None  # (time column, grain): rows after the metric's data are dropped
    order_by: tuple[str, ...] = ()
    limit: int | None = None


@dataclass(frozen=True)
class Plan:
    parts: tuple[Part, ...]
    metrics: tuple[str, ...]
    group_by: tuple[str, ...]
    order_by: tuple[str, ...]
    limit: int | None
    notes: tuple[str, ...]

    @property
    def merged(self) -> bool:
        """Whether ml joins, sorts and cuts the rows itself (more than one part, or
        a one-number part)."""
        return len(self.parts) > 1 or any(p.keep_last or p.clip for p in self.parts)


def plan(
    engine: Engine,
    metrics: Sequence[str],
    group_by: Sequence[str] = (),
    *,
    start: date | None = None,
    end: date | None = None,
    where: Sequence[str] | Mapping[str, Sequence[str]] = (),
    order_by: Sequence[str] = (),
    limit: int | None = None,
    time: str = METRIC_TIME,
) -> Plan:
    """Plans a request. `where` is either clauses for every metric, or a mapping
    from each metric to its own clauses. `time` is the time dimension the range
    filters (rule 9): metric_time, or another one every metric has."""
    metrics = list(dict.fromkeys(metrics))
    group_by = list(dict.fromkeys(group_by))
    for name in metrics:
        engine.check_metric(name)
    if time != METRIC_TIME:
        if not DIMENSION_NAME.match(time):
            raise ProjectError(f"{time!r} isn't a time dimension.")
        for name in metrics:
            if time not in engine.time_dimensions_of(name):
                known = sorted(engine.time_dimensions_of(name))
                raise ProjectError(f"{engine.metrics[name].label} has no time dimension {time}. It has: {', '.join(known)}.")
    group_by = [_with_grain(engine, name, metrics) for name in group_by]
    for name in group_by:
        engine.check_dimension(name, metrics)
    constraint = (start, end) if time == METRIC_TIME else (None, None)
    if not metrics:  # the values of a dimension: one request, no metric to plan for
        clauses = list(where.get("", ()) if isinstance(where, Mapping) else where)
        part = Part((), tuple(group_by), tuple(clauses), *constraint, order_by=tuple(order_by), limit=limit)
        return Plan((part,), (), tuple(group_by), tuple(order_by), limit, ())
    timed = any(engine.is_time_column(name, metrics) for name in group_by)

    groups: dict[tuple, list[str]] = {}  # (grain, one number, filters) -> metrics, in request order
    clauses_of: dict[tuple, tuple[str, ...]] = {}
    notes: list[str] = []
    for name in metrics:
        info = engine.metrics[name]
        own = list(where.get(name, ()) if isinstance(where, Mapping) else where)
        if info.one_of and info.one_of["dimension"] not in group_by:
            # one value of the dimension, or split by it (2.2): else the default, with a note
            dimension, default = info.one_of["dimension"], info.one_of["default"]
            picked = [c for c in own if mentions(c, dimension)]
            if any(picks_several(c) for c in picked):
                label = engine.dimension_label(dimension).lower()
                raise ProjectError(f"{info.label} can be shown for one {label} at a time. Pick one, or split by {dimension}.")
            if not picked:
                own.append(filter_clause(dimension, [default]))
                notes.append(f"{info.label} is shown in {default}. Pick a {engine.dimension_label(dimension).lower()} to change it.")
        grain = engine.time_dimensions_of(name).get(time) or info.base_grain
        own += day_filter(time, grain, start, end)
        one_number = info.needs_time and not timed
        # An open range's last day depends on each metric's data, so each gets its own part.
        key = (grain, one_number, frozenset(own), name if info.needs_time and end is None else None)
        groups.setdefault(key, []).append(name)
        clauses_of.setdefault(key, tuple(dict.fromkeys(own)))

    parts = []
    for key, names in groups.items():
        grain, one_number = key[0], key[1]
        if one_number:
            column = f"{time}__{grain}"
            keep_on = period_start(end, grain) if end is not None else None
            parts.append(Part(tuple(names), (column, *group_by), clauses_of[key], *constraint,
                              keep_last=column, keep_on=keep_on, keep_grain=grain))
            notes += [_one_number_note(engine, metric, end) for metric in names]
        else:
            clip = None
            if key[3] is not None:  # a running total over an open range: its rows stop with its data
                column = next((c for c in group_by if engine.is_time_column(c, names) and "__" in c), None)
                if column is not None and column.rpartition("__")[2] in GRAINS:
                    clip = (column, column.rpartition("__")[2])
            parts.append(Part(tuple(names), tuple(group_by), clauses_of[key], *constraint, clip=clip))
    if len(parts) == 1 and not parts[0].keep_last and not parts[0].clip:  # one request: MetricFlow sorts and limits
        parts[0] = replace(parts[0], order_by=tuple(order_by), limit=limit)
    return Plan(tuple(parts), tuple(metrics), tuple(group_by), tuple(order_by), limit, tuple(dict.fromkeys(notes)))


def _with_grain(engine: Engine, name: str, metrics: Sequence[str]) -> str:
    """A time dimension named without a grain (metric_time, fact__date) gets the
    coarsest base grain of the metrics, so every part names the same column."""
    if not metrics:
        return f"{name}__day" if name == METRIC_TIME else name
    times = [engine.time_dimensions_of(m) for m in metrics]
    if not all(name in t for t in times):
        return name
    grain = max((t[name] for t in times), key=GRAINS.index)
    return f"{name}__{grain}"


def _one_number_note(engine: Engine, metric: str, end: date | None) -> str:
    info = engine.metrics[metric]
    day = f"on {span(end, end, always_year=True)}" if end is not None else "on the last day of the data"
    what = f" ({info.time_note})" if info.time_note else ""
    return f"{info.label}: value {day}{what}."
