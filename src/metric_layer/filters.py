"""Filters: how ml writes a request's filters into MetricFlow's where templates
(contract Part 11, D13; Part 12, 12.2.5).

A stub from F0-seams-11 that keeps today's behaviour: a dictionary of lists,
each list meaning `in` (one value: `=`). PD2 owns this module from that commit on
and adds operators (not_in, numbers, is_null), AND/OR trees, metric conditions and
segments, behind the same call.

`Workspace.where` hands every filter here with the engine's two writers: every
name goes through `template(name)` and every text value through `literal(value)`
(literals.py on MetricFlow engines). No other code writes a value into a template.

A filter names a category dimension (brand__name) or an entity that names a
thing (brand, currency: its values are its keys), written `{{ Entity('brand') }}`
(2.4.4; 2.7.5; G132). An entity that identifies single rows of a metric's table
(fact) is refused. PD2's module keeps both, and Workspace.where's tests hold it to
them: they are the contract, not this stub's behaviour.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Callable, Mapping, Sequence

from .files import ProjectError, suggestion
from .planner import is_name

if TYPE_CHECKING:
    from .workspace import Workspace

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"

ROW_ENTITY = "{name} identifies single rows, so it can't be a filter. Filter by one of its dimensions instead."


def filter_names(ws: Workspace, metric: str) -> tuple[list[str], set[str]]:
    """What a metric can be filtered by, and the entities it refuses (2.4.4): its
    category dimensions and the entities that name a thing, never time (dates:
    covers it) or an entity that identifies single rows of its table."""
    engine = ws.engine()
    rows = engine.row_entities(metric)
    names = [d for d in engine.dimensions(metric) if d not in engine.time_dimensions]
    names += [e for e in engine.entities(metric) if e not in rows]
    return names, rows


def where_clauses(
    ws: Workspace,
    metric: str,
    filters: Mapping[str, Sequence[str]] | None,
    where: Mapping | None = None,
    *,
    template: Callable[[str], str] | None = None,
    literal: Callable[[str], str] | None = None,
) -> list[str]:
    """Filter clauses for one metric. Each name must be a dimension or entity the
    metric can be filtered by (filter_names), and each value one the warehouse
    holds (one bound query per name), so no text from outside reaches MetricFlow's
    templates unchecked."""
    from .workspace import MAX_PICKS

    if where:
        raise ProjectError("Filter trees (where) aren't built yet in this branch.")
    engine = ws.engine()
    template = template or engine.template
    literal = literal or engine.literal
    clauses: list[str] = []
    usable, rows = filter_names(ws, metric)
    for dimension, values in (filters or {}).items():
        if not isinstance(dimension, str) or not is_name(dimension):
            raise ProjectError(f"{str(dimension)[:80]!r} isn't a dimension name.")
        if dimension in rows:
            raise ProjectError(ROW_ENTITY.format(name=dimension))
        if dimension not in usable:
            raise ProjectError(f"{metric} can't be filtered by {dimension}.{suggestion(dimension, usable)}")
        if isinstance(values, Mapping):
            raise ProjectError(f"Filters with an operator, like {dimension}'s, aren't built yet in this branch.")
        values = [values] if isinstance(values, str) else [str(v) for v in values]
        if len(values) > MAX_PICKS:
            raise ProjectError(f"Pick at most {MAX_PICKS} values of {dimension}; {len(values)} were picked.")
        found = ws.known(dimension, values)  # bound parameters: any text is safe here
        for value in values:
            if value not in found:
                raise ProjectError(f"{value!r} isn't a value of {dimension}.")
        if not values:
            continue
        written = [literal(value) for value in values]  # refuses template delimiters and backslashes
        name = template(dimension)
        clauses.append(f"{name} = {written[0]}" if len(written) == 1 else f"{name} in ({', '.join(written)})")
    return clauses


# ---- requests (11.6.5 P1-api items 7 and 13; D13.3) ---------------------------------------


@dataclass(frozen=True)
class FilterRequest:
    """A request's filters, as Workspace.where takes them. `filters` maps each
    dimension or entity to its picked values; PD2 adds operator objects there, and
    fills `where` (an any/all tree), `conditions` and `segments` (D13.3)."""

    filters: dict = field(default_factory=dict)
    where: dict | None = None
    conditions: tuple = ()
    segments: tuple = ()


def parse_request(body: Mapping | None, dashboard=None) -> FilterRequest:
    """The filters of a block, explore or values request (D13.3). The stub keeps
    today's shape: {"filters": {"brand__name": ["Aurora"]}}, each name one of the
    dashboard's filters when there is a dashboard; empty values are dropped.
    where, conditions, segments and operator objects are refused (400) until PD2."""
    from .dashboard_api import BadRequest

    body = body or {}
    for key in ("where", "conditions", "segments"):
        if body.get(key):
            raise BadRequest(f"{key} in a request isn't built yet in this branch.")
    filters = body.get("filters")
    if filters is None:
        return FilterRequest()
    if not isinstance(filters, Mapping):
        raise BadRequest('filters maps dimension names to values, like {"brand__name": ["Aurora"]}.')
    names = list(getattr(dashboard, "filters", None) or [])
    picked: dict[str, list[str]] = {}
    for name, value in filters.items():
        if dashboard is not None and name not in names:
            known = ", ".join(names) or "none"
            raise BadRequest(f"{dashboard.name} has no filter {str(name)[:60]}. Its filters: {known}.{suggestion(str(name), names)}")
        if isinstance(value, Mapping):
            raise BadRequest(f"Filters with an operator, like {str(name)[:60]}'s, aren't built yet in this branch.")
        chosen = value if isinstance(value, list) else [] if value is None else [value]
        if not all(isinstance(v, str) for v in chosen):
            raise BadRequest(f'The values of {str(name)[:60]} must be text, like ["Aurora"].')
        chosen = [v for v in chosen if v != ""]
        if chosen:
            picked[name] = chosen
    return FilterRequest(filters=picked)


def stats(ws: Workspace, dimension: str) -> dict:
    """`GET /values/{dimension}?stats=true` (D13.4): the dimension's type, min, max
    and nulls. The stub answers 400 until PD2."""
    from .dashboard_api import BadRequest

    raise BadRequest("Value statistics (stats=true) aren't built yet in this branch.")


def parse_cli(text: str) -> tuple[str, list[str]]:
    """One `ml query --filter` (D13.3). The stub keeps today's DIM=VALUE: one name,
    one value. Operators (!=, >=, =null) and comma lists come with PD2."""
    from .files import UsageError

    name, equals, value = str(text).partition("=")
    name = name.strip()
    if not equals or not name or not value:
        raise UsageError(f"--filter takes DIM=VALUE, like brand__name=Aurora, not {str(text)[:60]!r}.")
    if name.endswith(("!", ">", "<")) or value.startswith("="):
        raise UsageError(f"--filter with an operator, like {str(text)[:60]!r}, isn't built yet in this branch.")
    if not is_name(name):
        raise UsageError(f"{name[:80]!r} isn't a dimension name.")
    return name, [value]
