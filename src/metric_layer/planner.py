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
from dataclasses import dataclass
from datetime import date
from typing import TYPE_CHECKING, Mapping, Sequence

from .files import ProjectError
from .ranges import GRAINS, period_start, span

if TYPE_CHECKING:
    from .engine import Engine

# Dimension names go inside a filter template, and in the cloud the metrics file
# comes from a customer's build, so a name must look like one before it gets there.
DIMENSION_NAME = re.compile(r"^[a-z_][a-z0-9_]*(__[a-z0-9_]+)*$")
# Template syntax MetricFlow would evaluate in a filter; a backslash breaks
# Snowflake's quoting.
UNSAFE = ("{", "}", "%", "\\")
METRIC_TIME = "metric_time"


def quote(value: str) -> str:
    """A value as SQL text inside a MetricFlow filter."""
    value = str(value)
    if any(c in value for c in UNSAFE):
        raise ProjectError(f"{value!r} can't be used as a filter value: it has {{, }}, % or \\ in it.")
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


@dataclass(frozen=True)
class Part:
    """One MetricFlow request of a plan."""

    metrics: tuple[str, ...]
    group_by: tuple[str, ...]  # what is compiled: the request's columns, plus the time column of a one-number part
    where: tuple[str, ...]
    start: date | None  # MetricFlow's own time constraint (metric_time only)
    end: date | None
    keep_last: str | None = None  # a one-number part: keep this time column's last period, then drop it
    keep_on: date | None = None  # that period's first day; None = the latest one found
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
        return len(self.parts) > 1 or any(p.keep_last for p in self.parts)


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
    for name in group_by:
        engine.check_dimension(name, metrics)
    if time != METRIC_TIME:
        if not DIMENSION_NAME.match(time):
            raise ProjectError(f"{time!r} isn't a time dimension.")
        for name in metrics:
            if time not in engine.time_dimensions_of(name):
                known = sorted(engine.time_dimensions_of(name))
                raise ProjectError(f"{engine.metrics[name].label} has no time dimension {time}. It has: {', '.join(known)}.")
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
        if info.one_of and not any(mentions(c, info.one_of["dimension"]) for c in own):
            dimension, default = info.one_of["dimension"], info.one_of["default"]
            own.append(filter_clause(dimension, [default]))
            notes.append(f"{info.label} is shown for {engine.dimension_label(dimension)} {default}, its default.")
        grain = engine.time_dimensions_of(name).get(time) or info.base_grain
        own += day_filter(time, grain, start, end)
        key = (grain, info.needs_time and not timed, frozenset(own))
        groups.setdefault(key, []).append(name)
        clauses_of.setdefault(key, tuple(dict.fromkeys(own)))

    parts = []
    for key, names in groups.items():
        grain, one_number, _ = key
        if one_number:
            column = f"{time}__{grain}"
            keep_on = period_start(end, grain) if end is not None else None
            parts.append(Part(tuple(names), (column, *group_by), clauses_of[key], *constraint,
                              keep_last=column, keep_on=keep_on))
            notes += [_one_number_note(engine, metric, end) for metric in names]
        else:
            parts.append(Part(tuple(names), tuple(group_by), clauses_of[key], *constraint))
    if len(parts) == 1 and not parts[0].keep_last:  # one request: MetricFlow sorts and limits
        only = parts[0]
        parts[0] = Part(only.metrics, only.group_by, only.where, only.start, only.end,
                        order_by=tuple(order_by), limit=limit)
    return Plan(tuple(parts), tuple(metrics), tuple(group_by), tuple(order_by), limit, tuple(dict.fromkeys(notes)))


def _one_number_note(engine: Engine, metric: str, end: date | None) -> str:
    info = engine.metrics[metric]
    day = f"on {span(end, end)}" if end is not None else "on the last day with data"
    what = f" ({info.time_note})" if info.time_note else ""
    return f"{info.label}: the value {day}{what}."
