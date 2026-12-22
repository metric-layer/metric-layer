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
- A metric stored by hour, minute or second (Part 11, D11.6 rule 1; Part 12,
  12.2.11 rule 1) gets the range's instants as bounds at its own grain, written
  from aware `datetime` objects with the zone's offset, so a repeated hour isn't
  ambiguous and a range that runs to now stops at the current hour. A range of
  whole days keeps the day filter (at day grain), so hourly and daily metrics
  still share a request (rule 7).
- Cumulative metrics with a window or grain-to-date, and metrics with a time
  offset, only mean something over time: MetricFlow refuses them without a time
  group-by. Asked for one number, ml queries them by day (their base grain) over
  the range and keeps the range's last day.

Filters reach MetricFlow only as text ml writes: dimension names that look like
names, and quoted values that the workspace has checked exist (rule 3 of 2.0).
"""

from __future__ import annotations

import operator
import re
from dataclasses import dataclass, replace
from datetime import date, datetime
from typing import TYPE_CHECKING, Mapping, Sequence

from . import literals
from .files import ProjectError
from .ranges import GRAINS, RANK, SUBDAY, floor, period_start, span

if TYPE_CHECKING:
    from .engine import Engine

# Dimension names go inside a filter template, and in the cloud the metrics file
# comes from a customer's build, so a name must look like one before it gets there.
# Linear on purpose: the old `(__[a-z0-9_]+)*` group matched nothing more and
# backtracked exponentially on a run of underscores. \Z, unlike $, refuses a
# trailing newline; MAX_NAME bounds the work for any name.
DIMENSION_NAME = re.compile(r"^[a-z_][a-z0-9_]*\Z")
MAX_NAME = 250


def is_name(value: object) -> bool:
    """Whether `value` can be written into a template as a dimension or entity name."""
    return isinstance(value, str) and len(value) <= MAX_NAME and DIMENSION_NAME.match(value) is not None
# MetricFlow renders filters as Jinja templates, so a value must not open or close
# a template tag; a backslash breaks Snowflake's quoting. literals.py is the one
# writer of values into templates; these are its rules.
UNSAFE = (*literals.JINJA_MARKS, "\\")
METRIC_TIME = "metric_time"


def unsafe(value: str) -> bool:
    return any(part in str(value) for part in UNSAFE)


def has_line_break(value: object) -> bool:
    """Any character str.splitlines() splits on. MetricFlow re-indents a long
    where-text with Jinja's indent, which would change the value (2.7.5)."""
    return any(ch in literals.LINE_BREAKS for ch in str(value))


LINE_BREAK_REFUSED = literals.LINE_BREAK_REFUSED


def quote(value: str, dialect: str = "duckdb") -> str:
    """A value as SQL text inside a MetricFlow filter, through literals.literal,
    the one writer: it refuses template text, a backslash and a line break."""
    return literals.literal(str(value), dialect)


def filter_clause(name: str, values: Sequence[str], entity: bool = False) -> str:
    """`{{ Dimension('brand__name') }} in ('Aurora', 'Bolt')`, from checked parts."""
    if not is_name(name):
        raise ProjectError(f"{str(name)[:80]!r} isn't a dimension name.")
    kind = "Entity" if entity else "Dimension"
    quoted = [quote(v) for v in values]
    if not quoted:
        raise ProjectError(f"Pick at least one value of {name}.")
    if len(quoted) == 1:
        return "{{ %s('%s') }} = %s" % (kind, name, quoted[0])
    return "{{ %s('%s') }} in (%s)" % (kind, name, ", ".join(quoted))


def day_filter(time: str, grain: str, start: date | None, end: date | None) -> list[str]:
    """Rule 4: the range as a filter on the time dimension at the metric's base grain."""
    if not is_name(time) or grain not in GRAINS:
        raise ProjectError(f"{time}__{grain} isn't a time dimension.")
    if grain in SUBDAY:  # whole days of a metric stored finer than a day: the day filter
        grain = "day"
    column = "{{ TimeDimension('%s', '%s') }}" % (time, grain)
    clauses = []
    if start is not None:
        clauses.append(f"{column} >= {literals.literal(period_start(start, grain).isoformat())}")
    if end is not None:
        clauses.append(f"{column} <= {literals.literal(end.isoformat())}")
    return clauses


def time_filter(time: str, grain: str, start_at: datetime | None, end_at: datetime | None) -> list[str]:
    """D11.6 rule 1 and 12.2.11 rule 1: the range's instants as bounds on a metric
    stored by hour, minute or second, at that grain, with the zone's offset:
    {{ TimeDimension('metric_time', 'hour') }} >= '2026-12-17 15:00:00-08:00'. Each
    bound is the first instant of its period, and MetricFlow compares the time at
    that grain, so an end at 10:20:30 keeps 10:20:30.4 (V-EC9)."""
    if not is_name(time) or grain not in SUBDAY:
        raise ProjectError(f"{time}__{grain} isn't a time dimension finer than a day.")
    column = "{{ TimeDimension('%s', '%s') }}" % (time, grain)
    clauses = []
    for moment, sign in ((start_at, ">="), (end_at, "<=")):
        if moment is None:
            continue
        if moment.tzinfo is None:
            raise ProjectError("Times in a range need their zone.")
        clauses.append(f"{column} {sign} {literals.literal(floor(moment, grain).isoformat(sep=' '))}")
    return clauses


def whole_days(start_at: datetime | None, end_at: datetime | None) -> bool:
    """Whether a range's instants are whole days (midnight to a day's last second)."""
    starts = start_at is None or (start_at.hour, start_at.minute, start_at.second) == (0, 0, 0)
    ends = end_at is None or (end_at.hour, end_at.minute, end_at.second) == (23, 59, 59)
    return starts and ends


def template_parts(name: str, entities) -> tuple[str, str, tuple[str, ...]]:
    """(kind, name, entity_path) of a dimension or entity as MetricFlow's where
    templates take it (Part 12, 12.2.5). MetricFlow refuses a name two joins away
    as it is, so `e1__…__ek__d` is written `Dimension('ek__d', entity_path=[e1, …])`
    and an entity reached the same way, `e1__…__ek`, `Entity('ek', entity_path=[…])`.
    Entity names can't hold __, so the name alone decides it:
    brand__name → Dimension('brand__name'); brand → Entity('brand');
    channel__channel_group__owner → Dimension('channel_group__owner', ['channel'])."""
    parts = name.split("__")
    if parts[-1] in entities and (len(parts) > 1 or name in entities):
        return "Entity", parts[-1], tuple(parts[:-1])
    if len(parts) <= 2:
        return "Dimension", name, ()
    return "Dimension", "__".join(parts[-2:]), tuple(parts[:-2])


def template_text(name: str, entities) -> str:
    """The template call for a name: {{ Dimension('brand__name') }},
    {{ Dimension('channel_group__owner', entity_path=['channel']) }}."""
    if not is_name(name):
        raise ProjectError(f"{str(name)[:80]!r} isn't a dimension name.")
    kind, short, path = template_parts(name, entities)
    if path:
        return "{{ %s('%s', entity_path=[%s]) }}" % (kind, short, ", ".join(f"'{p}'" for p in path))
    return "{{ %s('%s') }}" % (kind, short)


def mentions(clause: str, name: str) -> bool:
    """Whether a filter ml wrote is about this dimension or entity, written as it
    is or with its entity path (12.2.5)."""
    if re.search(r"\(\s*'%s'\s*[,)]" % re.escape(name), clause) is not None:
        return True
    parts = name.split("__")
    for cut in (1, 2):  # an entity reached through others, or a dimension two joins away
        short, path = "__".join(parts[-cut:]), parts[:-cut]
        if not path:
            continue
        listed = r"\s*,\s*".join("'%s'" % re.escape(p) for p in path)
        pattern = r"\(\s*'%s'\s*,\s*entity_path\s*=\s*\[\s*%s\s*\]\s*\)" % (re.escape(short), listed)
        if re.search(pattern, clause) is not None:
            return True
    return False


def owner(dimension: str) -> str | None:
    """The entity a dimension belongs to: fixture_currency for fixture_currency__code.
    A split or a filter by it picks the dimension's values too (one key, one code)."""
    entity = dimension.rpartition("__")[0]
    return entity or None


def picks(clause: str, dimension: str) -> bool:
    """Whether a filter ml wrote picks values of the dimension, by name or by its entity."""
    entity = owner(dimension)
    return mentions(clause, dimension) or (entity is not None and mentions(clause, entity))


def pins_one_value(template: str, dimension: str) -> bool:
    """Whether a metric's own filter keeps exactly one value of the dimension:
    `{{ Dimension('currency__code') }} = 'USD'` (or `{{ Entity('currency') }} = 'USD'`)
    and nothing else."""
    entity = owner(dimension)
    for kind, name in (("Dimension", dimension), ("Entity", entity)):
        if name is None:
            continue
        pattern = r"\s*\{\{\s*%s\(\s*'%s'\s*\)\s*\}\}\s*=\s*'[^']*'\s*" % (kind, re.escape(name))
        if re.fullmatch(pattern, template) is not None:
            return True
    return False


@dataclass(frozen=True)
class Part:
    """One MetricFlow request of a plan."""

    metrics: tuple[str, ...]
    group_by: tuple[str, ...]  # what is compiled: the request's columns, plus the time column of a one-number part
    where: tuple[str, ...]
    # MetricFlow's own time constraint: only for a request without metrics (a
    # dimension's values). Metric requests carry ml's exact day filter instead,
    # because MetricFlow's constraint ends at the start of the last day (cutting
    # metrics stored by hour short) and clamps dates outside 2000-2040.
    start: date | None
    end: date | None
    keep_last: str | None = None  # a one-number part: keep this time column's last period, then drop it
    keep_on: date | None = None  # that period's first day; None = the last day of the metric's data
    keep_grain: str | None = None
    clip: tuple[str, str] | None = None  # (time column, grain): rows after the metric's data are dropped
    order_by: tuple[str, ...] = ()
    limit: int | None = None
    grain: str | None = None  # the base grain its metrics are stored by
    reason: str | None = None  # why it is a request of its own: "grain", "filters" or "running"


@dataclass(frozen=True)
class Plan:
    parts: tuple[Part, ...]
    metrics: tuple[str, ...]
    group_by: tuple[str, ...]
    order_by: tuple[str, ...]
    limit: int | None
    notes: tuple[str, ...]
    end: date | None = None  # the range's last day: rows of periods starting after it are dropped
    time: str = METRIC_TIME  # the time dimension the range is on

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
    start_at: datetime | None = None,
    end_at: datetime | None = None,
    partial_days: bool = False,
) -> Plan:
    """Plans a request. `where` is either clauses for every metric, or a mapping
    from each metric to its own clauses. `time` is the time dimension the range
    filters (rule 9): metric_time, or another one every metric has. `start_at` and
    `end_at` (aware) are the range's instants (ranges.DateRange): metrics stored by
    hour, minute or second are bounded by them unless they are whole days."""
    metrics = list(dict.fromkeys(metrics))
    group_by = list(dict.fromkeys(group_by))
    for name in metrics:
        engine.check_metric(name)
    if time != METRIC_TIME:
        if not is_name(time):
            raise ProjectError(f"{time!r} isn't a time dimension.")
        for name in metrics:
            if time not in engine.time_dimensions_of(name):
                known = sorted(engine.time_dimensions_of(name))
                raise ProjectError(f"{engine.metrics[name].label} has no time dimension {time}. It has: {', '.join(known)}.")
    group_by = [_with_grain(engine, name, metrics) for name in group_by]
    for name in group_by:
        engine.check_dimension(name, metrics)
    if limit is not None:
        try:
            if isinstance(limit, bool):
                raise TypeError
            limit = operator.index(limit)  # numpy integers too
        except TypeError:
            raise ProjectError(f"limit must be a whole number from 0, not {limit!r}.") from None
        if limit < 0:
            raise ProjectError(f"limit must be a whole number from 0, not {limit!r}.")
    constraint = (start, end) if time == METRIC_TIME else (None, None)
    if not metrics:  # the values of a dimension: one request, no metric to plan for, no day filter
        clauses = list(where.get("", ()) if isinstance(where, Mapping) else where)
        part = Part((), tuple(group_by), tuple(clauses), *constraint, order_by=tuple(order_by), limit=limit)
        return Plan((part,), (), tuple(group_by), tuple(order_by), limit, ())
    timed = any(engine.is_time_column(name, metrics) for name in group_by)
    order = _order(engine, order_by, metrics, group_by)

    groups: dict[tuple, list[str]] = {}  # (grain, one number, filters) -> metrics, in request order
    clauses_of: dict[tuple, tuple[str, ...]] = {}
    notes: list[str] = []
    for name in metrics:
        info = engine.metrics[name]
        own = list(where.get(name, ()) if isinstance(where, Mapping) else where)
        if info.one_of and not _splits(info.one_of["dimension"], group_by):
            # one value of the dimension, or split by it (2.2): else the default, with a note
            dimension, default = info.one_of["dimension"], info.one_of["default"]
            picked = [c for c in own if picks(c, dimension)]
            if any(not pins_one_value(c, dimension) for c in picked):  # in, not_in, blank, ranges, trees
                label = engine.dimension_label(dimension).lower()
                raise ProjectError(f"{info.label} can be shown for one {label} at a time. Pick one, or split by {dimension}.")
            if not picked:
                own.append(filter_clause(dimension, [default]))
                notes.append(f"{info.label} is shown in {default}. Pick a {engine.dimension_label(dimension).lower()} to change it.")
        grain = engine.time_dimensions_of(name).get(time) or info.base_grain
        if grain in SUBDAY and (start_at is not None or end_at is not None) and not whole_days(start_at, end_at):
            own += time_filter(time, grain, start_at, end_at)
        else:
            if grain in SUBDAY:  # whole days: the day filter, shared with daily metrics (D11.6 rule 7)
                grain = "day" if not timed_finer(engine, group_by, metrics) else grain
            elif partial_days and start is not None and end is not None:  # D11.5: a range of hours, by day
                word = {"day": "daily", "week": "weekly", "month": "monthly", "quarter": "quarterly",
                        "year": "yearly"}.get(grain, f"stored by {grain.replace('_', ' ')}")
                notes.append(f"{info.label} is {word}, so it shows whole days: {span(start, end, _today(engine))}.")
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
            if grain in SUBDAY and end_at is not None:  # the range's last hour (minute, second): its instant
                keep_on = floor(end_at, grain)
            else:
                keep_on = period_start(end, grain) if end is not None else None
            parts.append(Part(tuple(names), (column, *group_by), clauses_of[key], None, None,
                              keep_last=column, keep_on=keep_on, keep_grain=grain, grain=grain, reason="running"))
            notes += [_one_number_note(engine, metric, end, keep_on if isinstance(keep_on, datetime) else None)
                      for metric in names]
        else:
            clip = None
            if key[3] is not None:  # a running total over an open range: its rows stop with its data
                column = next((c for c in group_by if engine.is_time_column(c, names) and "__" in c), None)
                if column is not None and column.rpartition("__")[2] in GRAINS:
                    clip = (column, column.rpartition("__")[2])
            parts.append(Part(tuple(names), tuple(group_by), clauses_of[key], None, None, clip=clip, grain=grain,
                              reason="running" if clip else None))
    # Every name must be a column of the result, refused before MetricFlow sees it
    # (Part 12, 12.2.6); after the given keys the other group-by columns break ties,
    # so the same query always returns the same rows. Blanks go last either way.
    unknown = [item for item, column in order if column is None and isinstance(item, str)]
    if unknown:
        columns = [*group_by, *metrics]
        raise ProjectError(f"Can't order by {unknown[0].lstrip('-')}: it isn't in this query. "
                           f"Order by one of: {', '.join(columns)}.")
    order_by = [column or item for item, column in order]  # a MetricFlow object (TimeDimension) as it is
    if order_by and all(isinstance(o, str) for o in order_by):
        keys = {o.lstrip("-") for o in order_by}
        order_by += [c for c in group_by if c not in keys]
    if len(parts) == 1 and not parts[0].keep_last and not parts[0].clip:  # one request: its SQL sorts and limits
        parts[0] = replace(parts[0], order_by=tuple(order_by), limit=limit)
    elif any(not isinstance(o, str) for o in order_by):
        raise ProjectError("A query planned as several requests sorts by column names, like -gross_adds.")
    return Plan(tuple(parts), tuple(metrics), tuple(group_by), tuple(order_by), limit, tuple(dict.fromkeys(notes)),
                end, time)


def timed_finer(engine: Engine, group_by: Sequence[str], metrics: Sequence[str]) -> bool:
    """Whether the request groups by a time finer than a day (metric_time__hour)."""
    return any(c.rpartition("__")[2] in SUBDAY and engine.is_time_column(c, metrics) for c in group_by)


def _splits(dimension: str, group_by: Sequence[str]) -> bool:
    """A split by the dimension, or by the entity it belongs to."""
    entity = owner(dimension)
    return dimension in group_by or (entity is not None and entity in group_by)


def _order(engine: Engine, order_by: Sequence[str], metrics: Sequence[str],
           group_by: Sequence[str]) -> list[tuple[str, str | None]]:
    """Each order_by item with the column it sorts by, keeping a leading "-", or
    None when it names none: a column as named (case aside), or a time dimension
    named without a grain (the grain the query groups it by)."""
    columns = [*group_by, *metrics]
    by_lower = {column.lower(): column for column in columns}
    found = []
    for item in order_by:
        if not isinstance(item, str):  # a MetricFlow object, such as TimeDimension: MetricFlow judges it
            found.append((item, None))
            continue
        if item in ("", "-"):
            raise ProjectError(f"Can't order by {item!r}. Order by one of: {', '.join(columns)}.")
        descending = item.startswith("-")
        name = item[1:] if descending else item
        column = by_lower.get(name.lower())
        if column is None:
            grains = [c for c in group_by if c.rpartition("__")[0].lower() == name.lower() and c.rpartition("__")[2] in GRAINS]
            column = grains[0] if len(grains) == 1 else None
        if column is None and name not in metrics:
            mapped = _with_grain(engine, name, metrics)
            column = mapped if mapped in columns else None
        found.append((item, ("-" if descending else "") + column if column else None))
    return found


def _with_grain(engine: Engine, name: str, metrics: Sequence[str]) -> str:
    """A time dimension named without a grain (metric_time, fact__date) gets the
    coarsest base grain of the metrics, so every part names the same column."""
    if not metrics:
        return f"{name}__day" if name == METRIC_TIME else name
    times = [engine.time_dimensions_of(m) for m in metrics]
    if not all(name in t for t in times):
        return name
    grain = max((t[name] for t in times), key=lambda g: RANK.get(g, 0))
    return f"{name}__{grain}"


def _today(engine: Engine) -> date:
    """Today, for labels: ML_TODAY, else today in the warehouse's zone."""
    import os
    from datetime import datetime

    from .project import today_override

    fixed = today_override(os.environ)
    if fixed is not None:
        return fixed
    zone = getattr(getattr(engine, "warehouse", None), "timezone", None)  # not part of EngineAPI
    if zone:
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo(zone)).date()
    return date.today()


def _one_number_note(engine: Engine, metric: str, end: date | None, moment: datetime | None = None) -> str:
    info = engine.metrics[metric]
    day = f"on {span(end, end, _today(engine))}" if end is not None else "on the last day of the data"
    if moment is not None:  # by hour, minute or second: the last one's time
        day += f" at {moment.strftime('%H:%M:%S' if moment.second else '%H:%M')}"
    what = f" ({info.time_note})" if info.time_note else ""
    return f"{info.label}: value {day}{what}."
