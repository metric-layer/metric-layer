"""Filters: how ml writes a request's filters into MetricFlow's where templates
(contract Part 11, D13; Part 12, 12.2.5).

One JSON shape everywhere (D13.3): block requests, /explore, query_metrics and
/api/v1/query send

    {"filters": {"brand__name": ["Aurora"],                                # in
                 "channel__group_name": {"op": "not_in", "values": ["Display"], "blank": true},
                 "order__amount": {"op": "between", "values": [100, null]}},
     "where": {"any": [{"dimension": "channel__group_name", "op": "in", "values": ["Social"]},
                       {"metric": "gross_adds", "by": "brand", "op": "top", "values": [10]}]},
     "conditions": [{"filter": 4, "values": [45000]}], "segments": [5]}

and ml writes every clause itself (rule 22): every name through the engine's
template() and every text value through its literal() (literals.py), which
refuses template delimiters before a value reaches any query; every number is
parsed to a Decimal and written with format(value, "f"). A text value must be one
the warehouse holds (one bound query per name); a number dimension's type comes
from one bound query, cached per build.

A filter names a category dimension (brand__name) or an entity that names a
thing (brand: its values are its keys), written `{{ Entity('brand') }}` (2.4.4;
2.7.5; G132). An entity that identifies single rows of a metric's table (fact) is
refused.
"""

from __future__ import annotations

import math
import re
import weakref
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Callable, Mapping, Sequence

from .files import ProjectError, UsageError, suggestion
from .planner import is_name

if TYPE_CHECKING:
    from .workspace import Workspace

ROW_ENTITY = "{name} identifies single rows, so it can't be a filter. Filter by one of its dimensions instead."
TEXT_OPS = ("in", "not_in", "is_null", "is_not_null")
NUMBER_OPS = ("between", ">=", "<=", ">", "<", "=", "!=")
OPS = TEXT_OPS + NUMBER_OPS
METRIC_OPS = (">=", "<=", ">", "<", "top", "bottom")
SYMBOLS = {">=": "≥", "<=": "≤", ">": ">", "<": "<", "=": "=", "!=": "≠"}
MAX_DEPTH = 3  # any / all, nested (D13.2)
MAX_CONDITIONS = 20  # conditions in one tree
MAX_VALUES = 200  # values in one in or not_in (as 2.4.4's picks)
MAX_PASSING = 1000  # values passing a metric condition
NUMBER_TEXT = re.compile(r"-?\d{1,15}(?:\.\d{1,6})?\Z")
BLANK_ONLY = 'Use op: is_null for "blank only".'
NO_DATES = "A metric condition needs the dates it is read over, and this request doesn't give them yet."
PLUS_FILTER_METRIC = "+ Filter adds conditions on dimensions. A metric condition comes from the dashboard's file."


class _Shape(ProjectError):
    """A request or file shaped wrong: 400 from the page's API, a sentence elsewhere."""


# ---- the shapes ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FilterRequest:
    """A request's filters, as Workspace.where and the page's API take them.
    `filters` maps each dimension or entity to its picked values (a list: in) or an
    operator object ({"op", "values", "blank"}); `where` is an any/all tree in the
    request form; `conditions` set the file's metric conditions by filter index;
    `segments` list the file's segments switched on (None: the file's defaults)."""

    filters: dict = field(default_factory=dict)
    where: dict | None = None
    conditions: tuple = ()
    segments: tuple | None = None


@dataclass(frozen=True)
class Leaf:
    """One condition on a dimension or an entity."""

    dimension: str
    op: str
    values: tuple = ()  # text for in and not_in; Decimal (or None: an open end) for numbers; bool for booleans
    blank: bool = False


@dataclass(frozen=True)
class MetricLeaf:
    """Metric condition: keep the `by` values whose `metric` passes (D13.5)."""

    metric: str
    by: str
    op: str
    value: Decimal
    label: str | None = None


@dataclass(frozen=True)
class Tree:
    kind: str  # "any" or "all"
    items: tuple  # Leaf, MetricLeaf or Tree


class Clauses(list):
    """Filter clauses, with the notes their writing gave (a tree that doesn't apply,
    values left out of a metric condition), and `nothing`: a metric condition let no
    value through, so a query with these clauses keeps no row and ml skips it (D13.5)."""

    def __init__(self, items: Sequence[str] = (), notes: Sequence[str] = (), nothing: bool = False):
        super().__init__(items)
        self.notes = list(notes)
        self.nothing = nothing


# ---- reading values -------------------------------------------------------------------------


def number(value: object, where: str) -> Decimal:
    """A number a person or a tool gave: finite, at most 15 digits before the point
    and 6 after, written as digits (D13.2). Text like "1e999", "0x10", " 1", "1,000",
    "NaN" or "1; drop table x" is refused, so no input can become anything but a number."""
    if isinstance(value, bool):
        raise ProjectError(f"{where} takes a number, like 250 or 99.5, not {str(value).lower()}.")
    if isinstance(value, int):
        found = Decimal(value)
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise ProjectError(f"{where} takes a number, like 250 or 99.5, not {value}.")
        found = Decimal(repr(value))
    elif isinstance(value, Decimal):
        found = value
    elif isinstance(value, str) and NUMBER_TEXT.match(value):
        found = Decimal(value)
    else:
        shown = str(value)[:40]
        raise ProjectError(f"{where} takes a number, like 250 or 99.5, not {shown!r}.")
    if not found.is_finite():
        raise ProjectError(f"{where} takes a number, like 250 or 99.5, not {found}.")
    sign, digits, exponent = found.as_tuple()
    after = max(-exponent, 0) if isinstance(exponent, int) else 0
    before = max(len(digits) + (exponent if isinstance(exponent, int) else 0), 0)
    if before > 15 or after > 6:
        raise ProjectError(f"{where} takes a number with at most 15 digits before the point and 6 after, "
                           f"not {format(found, 'f')}.")
    return found


def _write_number(value: Decimal) -> str:
    """Digits, one point and one minus: never an exponent."""
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".") or "0"
    return text


def _values(values: object, where: str) -> list:
    if values is None:
        return []
    if isinstance(values, (str, int, float, bool)) or values is None:
        return [values]
    if not isinstance(values, (list, tuple)):
        raise _Shape(f"The values of {where} are a list, like [\"Aurora\"].")
    return list(values)


def _text(value: object, where: str) -> str:
    if isinstance(value, bool) or value is None or isinstance(value, (dict, list)):
        raise _Shape(f'The values of {where} are text, like ["Aurora"].')
    if isinstance(value, float) and not math.isfinite(value):
        raise _Shape(f'The values of {where} are text, like ["Aurora"].')
    return value if isinstance(value, str) else _write_number(number(value, where))


def _name(name: object) -> str:
    if not isinstance(name, str) or not is_name(name):
        raise _Shape(f"{str(name)[:80]!r} isn't a dimension name.")
    return name


# ---- leaves and trees -------------------------------------------------------------------------


def leaf(name: object, given: object) -> Leaf:
    """One `filters` entry: a list of values (in), or {"op", "values", "blank"}."""
    name = _name(name)
    if not isinstance(given, Mapping):
        values = [_text(v, name) for v in _values(given, name)]
        return _checked(Leaf(name, "in", tuple(values)))
    unknown = [key for key in given if key not in ("op", "values", "blank")]
    if unknown:
        raise _Shape(f"Unknown setting {str(unknown[0])[:40]} in {name}'s filter. The settings are op, values and blank.")
    op = given.get("op", "in")
    if op not in OPS:
        raise _Shape(f"{str(op)[:40]} isn't a filter operator. Use one of: {', '.join(OPS)}.")
    blank = given.get("blank", False)
    if not isinstance(blank, bool):
        raise _Shape("blank is true or false.")
    return _checked(_leaf(name, op, _values(given.get("values"), name), blank))


def _leaf(name: str, op: str, values: list, blank: bool) -> Leaf:
    if op in ("in", "not_in"):
        return Leaf(name, op, tuple(_text(v, name) for v in values), blank)
    if op in ("is_null", "is_not_null"):
        if values:
            raise _Shape(f"{op} takes no values.")
        return Leaf(name, op, (), blank)
    if op in ("=", "!=") and values and all(isinstance(v, bool) for v in values):
        if len(values) != 1:
            raise _Shape(f"{op} takes one value.")
        return Leaf(name, op, (values[0],), blank)
    if op == "between":
        if len(values) != 2:
            raise _Shape(f"between takes two values, the lowest and the highest; null leaves that end open, like [100, null].")
        return Leaf(name, op, tuple(None if v is None else number(v, name) for v in values), blank)
    if len(values) != 1 or values[0] is None:
        raise _Shape(f"{op} takes one value, like {{\"op\": \"{op}\", \"values\": [250]}}.")
    return Leaf(name, op, (number(values[0], name),), blank)


def _checked(found: Leaf) -> Leaf:
    if found.blank and found.op not in ("in", "not_in"):
        raise _Shape("blank goes with in or not_in.")
    if found.op in ("in", "not_in"):
        if found.blank and not found.values:
            raise _Shape(BLANK_ONLY)
        if len(found.values) > MAX_VALUES:
            raise _Shape(f"Pick at most {MAX_VALUES} values of {found.dimension}; {len(found.values)} were picked.")
    if found.op == "between" and found.values[0] is not None and found.values[1] is not None \
            and found.values[0] > found.values[1]:
        raise _Shape(f"between's lowest value comes first: {_write_number(found.values[0])} is more than "
                     f"{_write_number(found.values[1])}.")
    return found


def tree(given: object, depth: int = 1, count: list | None = None) -> Tree | Leaf | MetricLeaf:
    """A where tree (D13.2, D13.3): {"any": [...]} or {"all": [...]}, at most 3 deep
    and 20 conditions. Leaves in the request form, {"dimension", "op", "values",
    "blank"} and {"metric", "by", "op", "values"}, or the file's, {dimension, in:
    [...]}, {dimension, not_in: [...]}, {dimension, op, value}."""
    count = [0] if count is None else count
    if not isinstance(given, Mapping):
        raise _Shape('where is a tree of conditions, like {"any": [{"dimension": "brand__name", "op": "in", '
                     '"values": ["Aurora"]}]}.')
    groups = [key for key in ("any", "all") if key in given]
    if groups:
        if len(groups) > 1 or any(key not in ("any", "all") for key in _keys(given)):
            raise _Shape("A group is either any or all, with nothing next to it.")
        if depth > MAX_DEPTH:
            raise _Shape(f"Filter trees go {MAX_DEPTH} groups deep at most.")
        items = given[groups[0]]
        if not isinstance(items, (list, tuple)) or not items:
            raise _Shape(f"{groups[0]} is a list of conditions, at least one.")
        return Tree(groups[0], tuple(tree(item, depth + 1, count) for item in items))
    count[0] += 1
    if count[0] > MAX_CONDITIONS:
        raise _Shape(f"A filter tree has at most {MAX_CONDITIONS} conditions.")
    if "metric" in given:
        return metric_leaf(given)
    if "dimension" not in given:
        raise _Shape("Each condition names a dimension (or a metric), like "
                     '{"dimension": "brand__name", "op": "in", "values": ["Aurora"]}.')
    name = _name(given["dimension"])
    keys = set(_keys(given))
    unknown = keys - {"dimension", "op", "values", "value", "in", "not_in", "blank"}
    if unknown:
        raise _Shape(f"Unknown setting {sorted(unknown)[0][:40]} in a condition on {name}.")
    blank = given.get("blank", False)
    if not isinstance(blank, bool):
        raise _Shape("blank is true or false.")
    if "in" in keys or "not_in" in keys:  # the file's form
        if len(keys & {"in", "not_in", "op", "values", "value"}) != 1:
            raise _Shape(f"A condition on {name} has one of in, not_in or op.")
        op = "in" if "in" in keys else "not_in"
        return _checked(_leaf(name, op, _values(given[op], name), blank))
    op = given.get("op", "in")
    if op not in OPS:
        raise _Shape(f"{str(op)[:40]} isn't a filter operator. Use one of: {', '.join(OPS)}.")
    if "value" in keys and "values" in keys:
        raise _Shape(f"A condition on {name} has value or values, not both.")
    values = _values(given["value"], name) if "value" in keys else _values(given.get("values"), name)
    return _checked(_leaf(name, op, values, blank))


def metric_leaf(given: Mapping, default_key: str = "values") -> MetricLeaf:
    """{"metric", "by", "op", "values": [n]}, or the file's {label, metric, by, op, default}."""
    keys = set(_keys(given))
    unknown = keys - {"metric", "by", "op", "values", "value", "default", "label"}
    if unknown:
        raise _Shape(f"Unknown setting {sorted(unknown)[0][:40]} in a metric condition.")
    metric = given.get("metric")
    if not isinstance(metric, str) or not is_name(metric):
        raise _Shape("A metric condition names its metric, like metric: gross_adds.")
    by = given.get("by")
    if not isinstance(by, str) or not is_name(by):
        raise _Shape(f"A metric condition says what it keeps, like by: brand.")
    op = given.get("op")
    if op not in METRIC_OPS:
        raise _Shape(f"A metric condition's op is one of: {', '.join(METRIC_OPS)}.")
    raw = given.get("value", given.get(default_key, given.get("default")))
    values = _values(raw, metric)
    if len(values) != 1 or values[0] is None:
        raise _Shape(f"A metric condition takes one value, like {'10' if op in ('top', 'bottom') else '45000'}.")
    value = number(values[0], f"{metric}'s condition")
    if op in ("top", "bottom") and (value != value.to_integral_value() or not 1 <= value <= MAX_PASSING):
        raise _Shape(f"{op} takes a count from 1 to {MAX_PASSING:,}, like 10.")
    label = given.get("label")
    return MetricLeaf(metric, by, op, value, label if isinstance(label, str) else None)


def _keys(mapping: Mapping) -> list[str]:
    return [key for key in mapping if not (isinstance(key, str) and key.startswith("__"))]


def leaves(node) -> list:
    """Every leaf of a tree (or the leaf itself)."""
    if isinstance(node, Tree):
        return [found for item in node.items for found in leaves(item)]
    return [node]


def request_form(node) -> dict:
    """A leaf or tree back in the request form: what URLs, caches and tools carry."""
    if isinstance(node, Tree):
        return {node.kind: [request_form(item) for item in node.items]}
    if isinstance(node, MetricLeaf):
        return {"metric": node.metric, "by": node.by, "op": node.op, "values": [_json_number(node.value)]}
    found: dict = {"dimension": node.dimension, "op": node.op, "values": [_json_value(v) for v in node.values]}
    if node.blank:
        found["blank"] = True
    if node.op in ("is_null", "is_not_null"):
        del found["values"]
    return found


def _json_value(value: object) -> object:
    if isinstance(value, Decimal):
        return _json_number(value)
    return value


def _json_number(value: Decimal) -> int | float | str:
    """A number for JSON: an int, or a float that reads back as the same number;
    else its digits as text, which number() reads back exactly (15 digits and 6
    after the point can be more than a float holds)."""
    if value == value.to_integral_value():
        return int(value)
    found = float(value)
    return found if Decimal(repr(found)) == value else _write_number(value)


def _numeric(value: Decimal) -> int | float:
    """A number to bind in SQL: an int or a float."""
    return int(value) if value == value.to_integral_value() else float(value)


def _filter_form(found: Leaf) -> list | dict:
    """A `filters` entry in its shortest request form: a list for plain in."""
    if found.op == "in" and not found.blank:
        return list(found.values)
    form = request_form(found)
    del form["dimension"]
    return form


# ---- requests (D13.3) -------------------------------------------------------------------------


def normalize(filters: Mapping | None = None, where: Mapping | None = None, conditions: object = None,
              segments: object = None) -> FilterRequest:
    """D13.3's request shapes, checked and in one form: what query_metrics, the
    page's API, ml query and /api/v1/query hand on, and what result caches key on.
    Raises ProjectError with a sentence for anything shaped wrong."""
    if filters is not None and not isinstance(filters, Mapping):
        raise _Shape('filters maps dimension names to values, like {"brand__name": ["Aurora"]}.')
    picked: dict = {}
    for name, given in (filters or {}).items():
        picked[_name(name)] = _filter_form(leaf(name, given))
    found_where = request_form(tree(where)) if where else None
    return FilterRequest(filters=picked, where=found_where, conditions=_conditions(conditions),
                         segments=_segments(segments))


def _conditions(given: object) -> tuple:
    if given in (None, [], ()):
        return ()
    if not isinstance(given, (list, tuple)):
        raise _Shape('conditions is a list, like [{"filter": 4, "values": [45000]}].')
    found = []
    for item in given:
        if not isinstance(item, Mapping) or set(_keys(item)) - {"filter", "values"} \
                or not isinstance(item.get("filter"), int) or isinstance(item.get("filter"), bool):
            raise _Shape('Each condition sets a filter by its index, like {"filter": 4, "values": [45000]}.')
        values = _values(item.get("values"), "the condition")
        if len(values) != 1:
            raise _Shape("A metric condition takes one value, like 45000.")
        found.append({"filter": item["filter"], "values": [_json_number(number(values[0], "The condition"))]})
    return tuple(found)


def _segments(given: object) -> tuple | None:
    if given is None:
        return None
    if not isinstance(given, (list, tuple)) or not all(isinstance(i, int) and not isinstance(i, bool) for i in given):
        raise _Shape("segments lists the segments switched on by their filter index, like [5].")
    return tuple(dict.fromkeys(given))


def parse_request(body: Mapping | None, dashboard=None) -> FilterRequest:
    """The filters of a block, explore or values request (D13.3), checked: 400 for
    anything shaped wrong. With a dashboard, each name under filters is one of its
    page filters, and conditions and segments name its metric conditions and
    segments by index. Empty values are dropped: an empty pick is All."""
    from .dashboard_api import BadRequest

    body = body or {}
    raw = body.get("filters")
    if raw is not None and not isinstance(raw, Mapping):
        raise BadRequest('filters maps dimension names to values, like {"brand__name": ["Aurora"]}.')
    names = list(getattr(dashboard, "filters", None) or [])
    kept = {}
    for name, value in (raw or {}).items():
        if dashboard is not None and name not in names:
            known = ", ".join(names) or "none"
            raise BadRequest(f"{dashboard.name} has no filter {str(name)[:60]}. Its filters: {known}."
                             f"{suggestion(str(name), names)}")
        if not isinstance(value, Mapping):  # a pick: text values, as every ml has sent them
            chosen = value if isinstance(value, list) else [] if value is None else [value]
            if not all(isinstance(v, str) for v in chosen):
                raise BadRequest(f'The values of {str(name)[:60]} must be text, like ["Aurora"].')
            value = [v for v in chosen if v != ""]
            if not value:
                continue
        kept[name] = value
    try:
        found = normalize(kept, body.get("where") or None, body.get("conditions"), body.get("segments"))
    except _Shape as error:
        raise BadRequest(str(error)) from None
    if dashboard is not None:
        _check_indexes(found, dashboard)
        if found.where and any(isinstance(each, MetricLeaf) for each in leaves(tree(found.where))):
            raise BadRequest(PLUS_FILTER_METRIC)
    return found


def _check_indexes(found: FilterRequest, dashboard) -> None:
    from .dashboard_api import BadRequest

    specs = list(getattr(dashboard, "filter_specs", None) or [])
    for item in found.conditions:
        at = item["filter"]
        if not 0 <= at < len(specs) or not _extra(specs[at]).get("metric"):
            raise BadRequest(f"{dashboard.name} has no metric condition at filter {at}.")
        extra = _extra(specs[at])
        try:  # a count from 1 to 1,000 for top and bottom, a number for the others: as in the file
            metric_leaf({"metric": extra["metric"], "by": extra["by"], "op": extra["op"], "values": item["values"]})
        except ProjectError as error:
            raise BadRequest(str(error)) from None
    for at in found.segments or ():
        if not 0 <= at < len(specs) or not _extra(specs[at]).get("segment"):
            raise BadRequest(f"{dashboard.name} has no segment at filter {at}.")


def _extra(spec) -> Mapping:
    return getattr(spec, "extra", None) or {}


# ---- what a metric can be filtered by ---------------------------------------------------------


def filter_names(ws: Workspace, metric: str) -> tuple[list[str], set[str]]:
    """What a metric can be filtered by, and the entities it refuses (2.4.4): its
    category dimensions and the entities that name a thing, never time (dates:
    covers it) or an entity that identifies single rows of its table."""
    engine = ws.engine()
    rows = engine.row_entities(metric)
    names = [d for d in engine.dimensions(metric) if d not in engine.time_dimensions]
    reached = engine.entity_paths(metric)  # channel__channel_group: a key two joins away
    names += [reached.get(e, e) for e in engine.entities(metric) if e not in rows]
    return names, rows


def applies(ws: Workspace, metric: str, node) -> bool:
    """Whether a condition (or a whole tree) applies to a metric: every name in it
    is one the metric can be filtered by (D13.4)."""
    usable = set(filter_names(ws, metric)[0])
    for found in leaves(node):
        name = found.by if isinstance(found, MetricLeaf) else found.dimension
        if name not in usable:
            return False
    return True


# ---- writing clauses (D13.4; 12.2.5) -----------------------------------------------------------


@dataclass
class _Writer:
    ws: Workspace
    metric: str
    template: Callable[[str], str]
    literal: Callable[[str], str]
    dates: tuple | None = None
    query: Callable | None = None  # runs a metric condition's query (a block's records it)
    # the dimension filters (and segments) a metric condition's own query keeps, for its metric
    base: Callable[[str], Sequence[str]] = lambda metric: ()
    notes: list = field(default_factory=list)
    memo: dict | None = None  # a block run's passing values, by condition, dates and base
    empty: set = field(default_factory=set)  # the metric conditions no value passed

    def leaf(self, found: Leaf) -> str | None:
        name = found.dimension
        kind = dimension_type(self.ws, name)
        if found.op in NUMBER_OPS and not (kind == "boolean" and found.op in ("=", "!=")) and kind != "number":
            if not getattr(getattr(self.ws.engine(), "capabilities", None), "bound_sql", True):  # NEW-1.13
                raise ProjectError("Number filters need the dimension's type, which dbt Cloud doesn't report.")
            raise ProjectError(f"{name} holds {'true or false' if kind == 'boolean' else 'text'}, so it takes "
                               f"in, not_in, is_null or is_not_null.")
        x = self.template(name)
        if found.op in ("in", "not_in"):
            values = [v for v in dict.fromkeys(found.values)]
            written = [self.literal(v) for v in values]  # refuses template delimiters before any query
            missing = [v for v in values if v not in self.ws.known(name, values)] if values else []
            if missing:
                raise ProjectError(f"{missing[0]!r} isn't a value of {name}.")
            if kind == "boolean":
                written = [_boolean(v, name) for v in values]
            empty = (found.blank or not values) and kind == "text" and has_empty_text(self.ws, name)
            if found.op == "in":
                if not written:
                    return None  # nothing picked: All
                picked = f"{x} = {written[0]}" if len(written) == 1 else f"{x} in ({', '.join(written)})"
                if not found.blank:
                    return picked
                return f"({picked} or {x} is null{f' or {x} = {_empty()}' if empty else ''})"
            if not written:
                return None if not found.blank else self.leaf(Leaf(name, "is_not_null"))
            excluded = f"{x} not in ({', '.join(written)})"
            if found.blank:
                return f"({excluded} and {x} is not null{f' and {x} <> {_empty()}' if empty else ''})"
            return f"({excluded} or {x} is null)"
        if found.op in ("is_null", "is_not_null"):
            empty = kind == "text" and has_empty_text(self.ws, name)
            if found.op == "is_null":
                return f"({x} is null or {x} = {_empty()})" if empty else f"{x} is null"
            return f"({x} is not null and {x} <> {_empty()})" if empty else f"{x} is not null"
        if kind == "boolean":
            value = "true" if found.values[0] else "false"
            return f"{x} = {value}" if found.op == "=" else f"({x} <> {value} or {x} is null)"
        if found.op == "between":
            low, high = found.values
            parts = ([f"{x} >= {_write_number(low)}"] if low is not None else []) + \
                    ([f"{x} <= {_write_number(high)}"] if high is not None else [])
            if not parts:
                return None
            return parts[0] if len(parts) == 1 else f"({parts[0]} and {parts[1]})"
        value = _write_number(found.values[0])
        if found.op == "!=":
            return f"({x} <> {value} or {x} is null)"  # as not_in: no value isn't this value
        return f"{x} {found.op} {value}"

    def node(self, node) -> str | None:
        if isinstance(node, Leaf):
            return self.leaf(node)
        if isinstance(node, MetricLeaf):
            return self.metric_leaf(node)
        written = [found for found in (self.node(item) for item in node.items) if found is not None]
        if not written:
            return None
        if len(written) == 1:
            return written[0]
        return "(" + f" {'or' if node.kind == 'any' else 'and'} ".join(written) + ")"

    def metric_leaf(self, found: MetricLeaf) -> str:
        """D13.5: the `by` values whose metric passes in these dates, with the
        dimension filters that apply, written as an in on `by`. A block run reads
        each condition once (memo), for its rows and totals queries alike."""
        if self.dates is None:
            raise ProjectError(NO_DATES)
        base = tuple(self.base(found.metric))
        key = (found.metric, found.by, found.op, found.value, tuple(self.dates), base)
        if self.memo is not None and key in self.memo:
            values, note = self.memo[key]
        else:
            values, note = passing(self.ws, found, self.dates, base, self.literal, self.query)
            if self.memo is not None:
                self.memo[key] = (values, note)
        if not values:
            self.empty.add(found)
        if note:
            self.notes.append(note)
        x = self.template(found.by)
        if not values:
            return f"({x} is null and {x} is not null)"  # nothing passes: no rows
        written = [self.literal(v) for v in values]
        return f"{x} = {written[0]}" if len(written) == 1 else f"{x} in ({', '.join(written)})"


def _empty() -> str:
    return "''"


def _boolean(value: str, name: str) -> str:
    lowered = str(value).strip().lower()
    if lowered not in ("true", "false"):
        raise ProjectError(f"{name} holds true or false, not {str(value)[:40]!r}.")
    return lowered


def where_clauses(
    ws: Workspace,
    metric: str,
    filters: Mapping | None,
    where: Mapping | None = None,
    *,
    template: Callable[[str], str] | None = None,
    literal: Callable[[str], str] | None = None,
    dates: tuple | None = None,
) -> Clauses:
    """Filter clauses for one metric. Each name under `filters` must be a
    dimension or entity the metric can be filtered by (filter_names), and each text
    value one the warehouse holds, so no text from outside reaches MetricFlow's
    templates unchecked. Every name in `where` (a tree) must be one of the metric's
    too, so a tool never gives unfiltered numbers for a tree it couldn't use (a
    dashboard skips such a tree with a note instead: page_clauses). A metric
    condition in the tree is read over `dates` ((start, end), either None for open);
    its notes come back on the clauses."""
    engine = ws.engine()
    writer = _Writer(ws, metric, template or engine.template, literal or engine.literal, dates)
    usable, rows = filter_names(ws, metric)
    clauses: list[str] = []
    for name, given in (filters or {}).items():
        if not isinstance(name, str) or not is_name(name):
            raise ProjectError(f"{str(name)[:80]!r} isn't a dimension name.")
        if name in rows:
            raise ProjectError(ROW_ENTITY.format(name=name))
        if name not in usable:
            raise ProjectError(f"{metric} can't be filtered by {name}.{suggestion(name, usable)}")
        written = writer.leaf(leaf(name, given))
        if written is not None:
            clauses.append(written)
    given = dict(filters or {})

    def base(other: str) -> list[str]:  # D13.5: the condition's metric, with the filters that apply to it
        own = set(filter_names(ws, other)[0])
        return list(where_clauses(ws, other, {n: v for n, v in given.items() if n in own}, template=writer.template,
                                  literal=writer.literal))

    writer.base = base
    if where:
        found = tree(where) if not isinstance(where, (Tree, Leaf, MetricLeaf)) else where
        _check_names(ws, found, rows)
        for each in leaves(found):
            name = each.by if isinstance(each, MetricLeaf) else each.dimension
            if name not in usable:
                raise ProjectError(f"{metric} can't be filtered by {name}, so the filter tree can't be used with it."
                                   f"{suggestion(name, usable)}")
        written = writer.node(found)
        if written is not None:
            clauses.append(written)
        return Clauses(clauses, writer.notes, _never(found, writer.empty))
    return Clauses(clauses, writer.notes)


def _never(node, empty: set) -> bool:
    """Whether a written node keeps no row: a metric condition no value passed, or
    a group one decides (all: any of its parts; any: every part)."""
    if isinstance(node, MetricLeaf):
        return node in empty
    if isinstance(node, Tree):
        parts = [_never(item, empty) for item in node.items]
        return any(parts) if node.kind == "all" else all(parts)
    return False


def nothing_passes(where, metrics: Sequence[str]) -> bool:
    """Whether a query's where keeps no row for every one of its metrics, because a
    metric condition let no value through (D13.5): then ml skips the query. `where`
    is one metric's clauses or a dict of each metric's, as the engine takes them."""
    if isinstance(where, Mapping):
        return bool(metrics) and all(getattr(where.get(m), "nothing", False) for m in metrics)
    return bool(getattr(where, "nothing", False))


def _check_names(ws: Workspace, node, rows: set[str]) -> None:
    for found in leaves(node):
        name = found.by if isinstance(found, MetricLeaf) else found.dimension
        if name in rows:
            raise ProjectError(ROW_ENTITY.format(name=name))
        if isinstance(found, MetricLeaf):
            ws.engine().check_metric(found.metric)
            usable, refused = filter_names(ws, found.metric)
            if found.by in refused:
                raise ProjectError(f"{found.by} identifies single rows, so a metric condition can't keep it (2.4.4). "
                                   f"Use one of its dimensions as by.")
            if found.by not in usable:
                raise ProjectError(f"{found.metric} can't be grouped by {found.by}, so a metric condition can't keep it."
                                   f"{suggestion(found.by, usable)}")


# ---- metric conditions (D13.5) -----------------------------------------------------------------


def passing(ws: Workspace, found: MetricLeaf, dates: tuple | None, base: Sequence[str] = (),
            literal: Callable[[str], str] | None = None, query: Callable | None = None) -> tuple[list[str], str | None]:
    """The `by` values whose metric passes over `dates`, with the clauses `base`
    that apply: one query (purpose "condition"). Values holding template delimiters
    are left out with a note: values typed by the project's own users can land in
    the data (rule 22). Raises when more than 1,000 pass."""
    if dates is None:
        raise ProjectError(NO_DATES)
    engine = ws.engine()
    engine.check_metric(found.metric)
    start, end = dates
    run = query or engine.query  # a block's run records it for the status line (purpose "condition")
    frame = run([found.metric], [found.by], start=start, end=end, where=list(base))
    column = found.by if found.by in frame.columns else frame.columns[0]
    frame = frame[[column, found.metric]].dropna(subset=[column])
    label = _plural(engine.dimension_label(found.by))
    if found.op in ("top", "bottom"):
        count = int(found.value)
        if found.value != count or not 1 <= count <= MAX_PASSING:
            raise ProjectError(f"{found.op} takes a count from 1 to {MAX_PASSING:,}, like 10.")
        ordered = frame.sort_values(found.metric, ascending=found.op == "bottom", na_position="last", kind="stable")
        chosen = [str(v) for v in ordered[column].head(count)]
    else:
        threshold = float(found.value)
        compare = {">=": frame[found.metric] >= threshold, "<=": frame[found.metric] <= threshold,
                   ">": frame[found.metric] > threshold, "<": frame[found.metric] < threshold}[found.op]
        chosen = [str(v) for v in frame[compare.fillna(False)][column]]
        if len(chosen) > MAX_PASSING:
            raise ProjectError(f"More than {MAX_PASSING:,} {label} pass. Narrow it, or use top.")
    write = literal or engine.literal
    usable = []
    for value in chosen:
        try:
            write(value)
        except ProjectError:
            continue
        usable.append(value)
    note = None
    left_out = len(chosen) - len(usable)
    if left_out:
        note = f"{left_out} {_singular(label) if left_out == 1 else label} couldn't be used in this filter."
    if not chosen:
        name = engine.metrics[found.metric].label
        what = _singular(label)
        note = f"No {what} has {name} {SYMBOLS.get(found.op, found.op)} {_shown_number(found.value)} in this range."
    return usable, note


def describe_condition(ws: Workspace, found: MetricLeaf) -> str:
    """How a page says a metric condition: Brands with Gross adds ≥ 45,000; Top 10 brands by Spend."""
    engine = ws.engine()
    label = _plural(engine.dimension_label(found.by))
    name = engine.metrics[found.metric].label if found.metric in engine.metrics else found.metric
    if found.op in ("top", "bottom"):
        return f"{found.op.capitalize()} {int(found.value)} {label} by {name}"
    return f"{label.capitalize()} with {name} {SYMBOLS[found.op]} {_shown_number(found.value)}"


def _shown_number(value: Decimal) -> str:
    whole = value == value.to_integral_value()
    return f"{int(value):,}" if whole else f"{float(value):,}"


def _plural(label: str) -> str:
    word = label[:1].lower() + label[1:] if label[1:2].islower() else label
    if word.endswith("s"):
        return word
    if word.endswith("y") and len(word) > 1 and word[-2] not in "aeiou":
        return word[:-1] + "ies"
    return word + "s"


def _singular(label: str) -> str:
    if label.endswith("ies"):
        return label[:-3] + "y"
    return label[:-1] if label.endswith("s") and not label.endswith("ss") else label


# ---- types, blanks and statistics (D13.4; 12.2.5) -----------------------------------------------

_TYPES: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # engine -> (data stamp, {name: type})
_EMPTY: weakref.WeakKeyDictionary = weakref.WeakKeyDictionary()  # engine -> (data stamp, {name: holds ''})


def _cache(store: weakref.WeakKeyDictionary, ws: Workspace) -> dict:
    """One build's answers, kept with its engine and dropped when the data served
    changes: a build that changes only data keeps the engine."""
    engine = ws.engine()
    stamp_of = getattr(ws, "_data_stamp", None)
    stamp = stamp_of() if callable(stamp_of) else None
    held = store.get(engine)
    if held is None or held[0] != stamp:
        held = (stamp, {})
        store[engine] = held
    return held[1]


def _column(ws: Workspace, name: str) -> tuple[str, str]:
    """The dimension's compiled values query and its quoted column."""
    from .dialects import quote_alias

    if not is_name(name):
        raise ProjectError(f"{str(name)[:80]!r} isn't a dimension name.")
    engine = ws.engine()
    column = quote_alias(name, ws.warehouse.dialect if ws.warehouse is not None else "duckdb")
    return engine.compile([], [name]), column


def dimension_type(ws: Workspace, name: str) -> str:
    """text, number or boolean (D13.4): one bound query over the dimension's
    compiled values query, cached per build. An engine with its own answer (dbt
    Cloud) gives it; one without bound queries says text."""
    engine = ws.engine()
    cache = _cache(_TYPES, ws)
    if name in cache:
        return cache[name]
    own = getattr(engine, "dimension_type", None)
    if callable(own):
        found = str(own(name) or "text")
    elif not getattr(getattr(engine, "capabilities", None), "bound_sql", True) or ws.warehouse is None:
        found = "text"
    else:
        compiled, column = _column(ws, name)
        frame = ws._query(f"select {column} as v from ({compiled}) q where {column} is not null limit 1", [])
        found = _type_of(frame)
    cache[name] = found
    return found


def _type_of(frame) -> str:
    """The column's type: its dtype first (numpy's bool is no Python bool), then,
    for a column of objects, the value's own type (Snowflake's decimals)."""
    import pandas as pd

    series = frame["v"] if "v" in frame.columns else pd.Series(dtype=object)
    if pd.api.types.is_bool_dtype(series):
        return "boolean"
    if pd.api.types.is_numeric_dtype(series):
        return "number"
    if len(series):
        value = series.iloc[0]
        if isinstance(value, bool):
            return "boolean"
        if isinstance(value, (int, float, Decimal)):
            return "number"
    return "text"


def has_empty_text(ws: Workspace, name: str) -> bool:
    """Whether a text dimension holds '' (12.2.5, Q-EC10): one bound query, cached
    per build. Then blank also means empty text for it."""
    engine = ws.engine()
    cache = _cache(_EMPTY, ws)
    if name in cache:
        return cache[name]
    own = getattr(engine, "has_empty_text", None)
    if callable(own):
        found = bool(own(name))
    elif not getattr(getattr(engine, "capabilities", None), "bound_sql", True) or ws.warehouse is None:
        found = False
    else:
        frame = ws._query(f"select v from ({ws._values_sql(name)}) d where v = ? limit 1", [""])
        found = len(frame) > 0
    cache[name] = found
    return found


def stats(ws: Workspace, dimension: str) -> dict:
    """`GET /values/{dimension}?stats=true` (D13.4): the dimension's label, type,
    lowest and highest values (numbers only), how many of its rows have no value,
    and a step for the range control. One bound query on the serving connection."""
    from .dashboard_api import BadRequest

    if not isinstance(dimension, str) or not is_name(dimension):
        raise BadRequest(f"{str(dimension)[:80]!r} isn't a dimension name.")
    engine = ws.engine()
    known = {d for m in engine.metrics for d in engine.dimensions(m) if d not in engine.time_dimensions}
    known |= {e for m in engine.metrics for e in engine.entities(m)}
    if dimension not in known:
        raise BadRequest(f"No category dimension named {dimension}.{suggestion(dimension, sorted(known))}")
    kind = dimension_type(ws, dimension)
    found = {"dimension": dimension, "label": engine.dimension_label(dimension), "type": kind,
             "min": None, "max": None, "nulls": 0, "step": None}
    if not getattr(getattr(engine, "capabilities", None), "bound_sql", True) or ws.warehouse is None:
        return found
    compiled, column = _column(ws, dimension)
    if kind == "number":
        frame = ws._query(f"select min(v) as lo, max(v) as hi, count(*) - count(v) as nulls "
                          f"from (select {column} as v from ({compiled}) q) d", [])
        low, high = frame["lo"].iloc[0], frame["hi"].iloc[0]
        found["min"], found["max"] = _plain_number(low), _plain_number(high)
        found["step"] = _step(found["min"], found["max"])
    else:
        frame = ws._query(f"select count(*) - count(v) as nulls from (select {column} as v from ({compiled}) q) d", [])
    found["nulls"] = int(frame["nulls"].iloc[0] or 0)
    return found


def _plain_number(value: object) -> int | float | None:
    if value is None:
        return None
    try:
        number_value = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number_value):
        return None
    return int(number_value) if number_value == int(number_value) else number_value


def _step(low: object, high: object) -> int | float:
    """1 for whole numbers, else a tenth, hundredth… as fine as the data's ends."""
    places = 0
    for value in (low, high):
        if isinstance(value, float):
            text = repr(value)
            places = max(places, len(text.split(".")[1]) if "." in text and "e" not in text else 2)
    return 1 if places == 0 else float(Decimal(1).scaleb(-min(places, 6)))


# ---- SQL blocks (PD-3.7) -------------------------------------------------------------------------


def sql_params(filters: Mapping, dimension: str) -> dict:
    """A number filter as a SQL block binds it: {"filter_min", "filter_max"}, None
    for an open end or no filter (`{{ filter_min('order__amount') }}`)."""
    given = (filters or {}).get(dimension)
    low = high = None
    if isinstance(given, Mapping):
        found = leaf(dimension, given)
        if found.op == "between":
            low, high = found.values
        elif found.op in (">=", ">"):
            low = found.values[0]
        elif found.op in ("<=", "<"):
            high = found.values[0]
        elif found.op == "=":
            low = high = found.values[0]
    return {"filter_min": None if low is None else _numeric(low),
            "filter_max": None if high is None else _numeric(high)}


# ---- ml query --filter (D13.3; 12.2.5) -----------------------------------------------------------

_CLI = re.compile(r"(?P<name>[A-Za-z_][A-Za-z0-9_]*)\s*(?P<op>!=|>=|<=|=|>|<)(?P<value>.*)\Z", re.S)


def parse_cli(text: str) -> tuple[str, list[str] | dict]:
    """One `ml query --filter`: DIM=a,b (in), DIM!=a (not_in), DIM>=100, DIM<=,
    DIM>, DIM<, DIM=null (is_null) and DIM!=null (is_not_null). In a list after = or
    !=, the word null means blank: brand__name=Aurora,null is "Aurora or blank".
    A plain pick comes back as a list, anything else as an operator object."""
    match = _CLI.match(str(text).strip())
    if not match or not match.group("value"):
        raise UsageError(f"--filter takes DIM=VALUE, like brand__name=Aurora or order__amount>=100, "
                         f"not {str(text)[:60]!r}.")
    name, op, value = match.group("name"), match.group("op"), match.group("value")
    if not is_name(name):
        raise UsageError(f"{name[:80]!r} isn't a dimension name.")
    if op in ("=", "!="):
        items = [part.strip() for part in value.split(",")]
        blank = "null" in items
        values = [part for part in items if part != "null"]
        if any(part == "" for part in values):
            raise UsageError(f"--filter {str(text)[:60]!r} has an empty value in its list.")
        if not values:
            return name, {"op": "is_null" if op == "=" else "is_not_null"}
        if op == "=" and not blank:
            return name, values
        found = {"op": "in" if op == "=" else "not_in", "values": values}
        if blank:
            found["blank"] = True
        return name, found
    if not NUMBER_TEXT.match(value.strip()):
        raise UsageError(f"--filter {name}{op} takes a number, like {name}{op}100, not {value[:40]!r}.")
    return name, {"op": op, "values": [value.strip()]}


# ---- dashboards: the filter settings of D13.2 --------------------------------------------------------


def page_leaf(spec) -> Leaf | None:
    """A page filter's file default as a leaf: in, or what op and exclude say."""
    extra = _extra(spec)
    op = extra.get("op")
    default = list(getattr(spec, "default", ()) or ())
    if op in ("is_null", "is_not_null"):
        return Leaf(spec.dimension, op)
    if extra.get("exclude"):
        return Leaf(spec.dimension, "not_in", tuple(default), bool(getattr(spec, "blank", False))) if default else None
    if op in NUMBER_OPS:
        raw = list(extra.get("default", default))
        if op == "between":
            values = tuple(None if v is None else number(v, spec.dimension) for v in (raw + [None, None])[:2])
            return Leaf(spec.dimension, "between", values) if any(v is not None for v in values) else None
        return Leaf(spec.dimension, op, (number(raw[0], spec.dimension),)) if raw else None
    if not default:
        return None
    return Leaf(spec.dimension, "in", tuple(default), bool(getattr(spec, "blank", False)))


def _parse_op(entry: Mapping, file: str) -> dict:
    from .dashboards import DashboardError

    line = entry.get("__lines__", {}).get("op", entry.get("__line__", 1))
    op = entry.get("op")
    if op not in OPS:
        raise DashboardError(file, line, f"op is one of: {', '.join(OPS)}.")
    if op == "in":
        raise DashboardError(file, line, "A filter picks values without op: leave op: in out.")
    if op == "not_in":
        raise DashboardError(file, line, "Write op: not_in as exclude: true, with the values to leave out under default.")
    default = entry.get("default")
    if op in ("is_null", "is_not_null"):
        if default is not None:
            kept = "with no value" if op == "is_null" else "that have a value"
            raise DashboardError(file, entry.get("__lines__", {}).get("default", line),
                                 f"op: {op} keeps the rows {kept}, so it takes no default.")
        # describe's words for the page's pick: "blank only" (in, blank) or "no blanks" (not_in, blank)
        return {"op": op, "kind": "category", "blank": True, "exclude": op == "is_not_null"}
    found = {"op": op, "kind": "number", "ops": list(NUMBER_OPS)}
    if default is not None:
        raw = default if isinstance(default, list) else [default]
        where = entry.get("__lines__", {}).get("default", line)
        try:
            checked = _leaf(str(entry.get("dimension")), op, raw, False)
        except ProjectError as error:
            raise DashboardError(file, where, str(error)) from None
        found["default"] = [_json_value(v) for v in checked.values]
    return found


def _parse_exclude(entry: Mapping, file: str) -> dict:
    from .dashboards import DashboardError

    line = entry.get("__lines__", {}).get("exclude", entry.get("__line__", 1))
    if not isinstance(entry.get("exclude"), bool):
        raise DashboardError(file, line, "exclude is true or false.")
    if entry.get("exclude") and entry.get("op") not in (None, "in", "not_in"):
        raise DashboardError(file, line, "exclude goes with picked values, not with op.")
    return {"exclude": entry["exclude"]}


def _parse_metric(entry: Mapping, file: str) -> dict:
    from .dashboards import DashboardError

    line = entry.get("__line__", 1)
    try:
        found = metric_leaf(entry, default_key="default")
    except ProjectError as error:
        raise DashboardError(file, line, str(error)) from None
    return {"metric": found.metric, "by": found.by, "op": found.op, "value": _json_number(found.value),
            "kind": "metric", "ops": list(METRIC_OPS)}


def _parse_segment(entry: Mapping, file: str) -> dict:
    from .dashboards import DashboardError

    lines = entry.get("__lines__", {})
    line = entry.get("__line__", 1)
    unknown = [key for key in _keys(entry) if key not in ("segment", "default", "any", "all", "label")]
    if unknown:
        raise DashboardError(file, lines.get(unknown[0], line), f"Unknown setting {unknown[0]} in a segment. "
                                                                 f"A segment has segment, default and any or all.")
    name = entry.get("segment")
    if not isinstance(name, str) or not name.strip():
        raise DashboardError(file, lines.get("segment", line), "A segment has a name, like segment: Social or big orders.")
    default = entry.get("default", "off")
    if default is True or default is False:  # YAML reads on and off as true and false
        default = "on" if default else "off"
    if default not in ("on", "off"):
        raise DashboardError(file, lines.get("default", line), "A segment's default is on or off.")
    groups = [key for key in ("any", "all") if key in entry]
    if len(groups) != 1:
        raise DashboardError(file, line, "A segment has any: or all:, the conditions it keeps.")
    try:
        found = tree({groups[0]: entry[groups[0]]})
    except ProjectError as error:
        raise DashboardError(file, lines.get(groups[0], line), str(error)) from None
    return {"segment": name.strip(), "default": default, "where": request_form(found), "kind": "segment"}


def _check_op(spec, engine, dashboard, workspace) -> None:
    """A number operator needs a number dimension: checked against the data when
    the check has the warehouse (ml build)."""
    from .dashboards import DashboardError

    extra = _extra(spec)
    op = extra.get("op")
    if workspace is None or op not in NUMBER_OPS or extra.get("metric") or "#" in str(spec.dimension):
        return  # a metric condition's op is about its metric (_check_metric)
    kind = dimension_type(workspace, spec.dimension)
    if kind != "number":
        raise DashboardError(dashboard.file, spec.line, _TEXT_OPS.format(name=spec.dimension, holds=_holds(kind)))


_TEXT_OPS = "{name} holds {holds}, so it takes in, not_in, is_null or is_not_null."


def _holds(kind: str) -> str:
    return "true or false" if kind == "boolean" else "text"


def _usable(engine, metrics: Sequence[str]) -> set[str]:
    """What any of these metrics can be filtered by (filter_names, from the engine)."""
    found: set[str] = set()
    for metric in metrics:
        if metric in engine.metrics:
            rows = engine.row_entities(metric)
            found |= {d for d in engine.dimensions(metric) if d not in engine.time_dimensions}
            found |= {e for e in engine.entities(metric) if e not in rows}
    return found


def _metric_problem(engine, metric: object, by: object) -> str | None:
    """What's wrong with a metric condition's metric and by, in a sentence."""
    if metric not in engine.metrics:
        return f"No metric named {metric}.{suggestion(str(metric), list(engine.metrics))}"
    rows = engine.row_entities(metric)
    if by in rows:
        return ROW_ENTITY.format(name=by)
    if by in engine.time_dimensions or str(by).startswith("metric_time"):
        return f"{by} is a date. Use `dates:` for the date range instead."
    usable = _usable(engine, [str(metric)])
    if by not in usable:
        return f"{metric} can't be grouped by {by}, so a metric condition can't keep it.{suggestion(str(by), sorted(usable))}"
    return None


def _check_metric(spec, engine, dashboard, workspace) -> None:
    from .dashboards import DashboardError

    extra = _extra(spec)
    problem = _metric_problem(engine, extra.get("metric"), extra.get("by"))
    if problem:
        raise DashboardError(dashboard.file, spec.line, problem)


def _check_tree(node, metrics: Sequence[str], engine, workspace, fail: Callable[[str], None], where: str) -> None:
    """A file's condition tree (a segment, a block's where), checked as ml build
    checks a page filter: each name is one the metrics here can be filtered by; a
    metric condition names a metric and a by it can keep; no text value holds a
    template delimiter (rule 22); and with the warehouse (ml build's check), number
    operators have number dimensions and picked values exist."""
    usable = _usable(engine, metrics)
    for each in leaves(node):
        name = each.by if isinstance(each, MetricLeaf) else each.dimension
        if name not in usable:
            fail(f"No metric {where} can be filtered by {name}.{suggestion(name, sorted(usable))}")
        if isinstance(each, MetricLeaf):
            problem = _metric_problem(engine, each.metric, each.by)
            if problem:
                fail(problem)
            continue
        texts = [value for value in each.values if isinstance(value, str)]
        for value in texts:
            try:
                engine.literal(value)
            except ProjectError as error:
                fail(str(error))
        if workspace is None:
            continue
        kind = dimension_type(workspace, name)
        if each.op in NUMBER_OPS and kind != "number" and not (kind == "boolean" and each.op in ("=", "!=")):
            fail(_TEXT_OPS.format(name=name, holds=_holds(kind)))
        if texts and kind == "text":
            found = workspace.known(name, texts)
            for value in texts:
                if value not in found:
                    fail(f"{value} isn't a value of {name}.{suggestion(value, workspace.values(name))}")


def _check_segment(spec, engine, dashboard, workspace) -> None:
    """A segment's conditions are about the dashboard's metrics (D13.2), checked with the line."""
    from .dashboards import DashboardError

    given = _extra(spec).get("where")
    if not given:
        return

    def fail(message: str) -> None:
        raise DashboardError(dashboard.file, spec.line, message)

    _check_tree(tree(given), dashboard_metrics(dashboard), engine, workspace, fail, "on this dashboard")


def dashboard_metrics(dashboard) -> list[str]:
    """The metrics a dashboard shows (describe's list): what + Filter and segments are about."""
    return list(dict.fromkeys(m for block in getattr(dashboard, "blocks", None) or ()
                              for m in [*(getattr(block, "metrics", None) or ()), getattr(block, "sublabel", None)]
                              if isinstance(m, str) and m))


def check_plus_filter(ws: Workspace, dashboard, node) -> None:
    """+ Filter's conditions on a dashboard (D13.1; D13.3): conditions on the
    dimensions of the dashboard's metrics, never a metric condition (those come
    from the file), so a Viewer's + Filter only narrows what the dashboard shows."""
    from .dashboard_api import BadRequest

    engine = ws.engine()
    usable = _usable(engine, dashboard_metrics(dashboard))
    for each in leaves(node):
        if isinstance(each, MetricLeaf):
            raise BadRequest(PLUS_FILTER_METRIC)
        if each.dimension not in usable:
            raise BadRequest(f"No metric on this dashboard can be filtered by {each.dimension}."
                             f"{suggestion(each.dimension, sorted(usable))}")


def _parse_where(value: object, item: Mapping, file: str) -> dict:
    """A block's fixed condition tree (D13.2), in the request form."""
    from .dashboards import DashboardError

    line = item.get("__lines__", {}).get("where", item.get("__line__", 1)) if isinstance(item, Mapping) else 1
    if not isinstance(value, Mapping) or not any(key in value for key in ("any", "all")):
        raise DashboardError(file, line, "where is a group of conditions, like where: {any: [...]}.")
    try:
        return request_form(tree(value))
    except ProjectError as error:
        raise DashboardError(file, line, str(error)) from None


def _check_where(block, engine, dashboard) -> None:
    """A block's where: every name is a dimension or entity of one of its metrics,
    and every value can be written (a block option's check has no warehouse)."""
    from .dashboards import DashboardError

    given = (getattr(block, "extra", None) or {}).get("where")
    if not given:
        return

    def fail(message: str) -> None:
        raise DashboardError(dashboard.file, block.line, message)

    _check_tree(tree(given), list(getattr(block, "metrics", None) or ()), engine, None, fail, "of this block")


def _registered() -> None:
    from . import dashboards

    register = getattr(dashboards, "register_filter", None)
    if register is None:
        return
    register("op", _parse_op, _check_op)
    register("exclude", _parse_exclude)
    register("metric", _parse_metric, _check_metric)
    register("segment", _parse_segment, _check_segment)
    option = getattr(dashboards, "register_option", None)
    if option is not None:  # where: on blocks that show metrics (D13.2)
        option([kind for kind in dashboards.BLOCK_TYPES if kind != "footnote"], "where", _parse_where, _check_where)


_registered()


# ---- a block's clauses on a dashboard (D13.4, D13.5) ----------------------------------------------


def page_clauses(ws: Workspace, dashboard, metric: str, request: FilterRequest, dates: tuple | None,
                 changed: frozenset = frozenset(), template: Callable | None = None,
                 literal: Callable | None = None, *, only: set | None = None, block_where: Mapping | None = None,
                 query: Callable | None = None, memo: dict | None = None, block=None) -> Clauses:
    """All of a block's filter clauses for one metric on a dashboard: the page
    filters as `request.filters` picks them (the caller resolves each filter's file
    default and the person's picks, op, exclude and blank included; All is no
    pick), the segments switched on, the metric conditions over the block's dates,
    the block's where and + Filter's tree. A condition that doesn't apply to the
    metric is skipped, with a note when it isn't the file's default (2.4.4). A
    metric condition's own query keeps the dimension filters, segments, block where
    and + Filter conditions that apply to its metric, never another metric
    condition, so their order never matters (D13.5). `memo` keeps each condition's
    passing values for one block run (its rows and totals queries). With `block`,
    its `filters:` (a scope of the page's) and `where:` stand for `only` and `block_where`."""
    if block is not None:
        scope = getattr(block, "filters", None)
        only = set(scope) if scope is not None else None
        block_where = (getattr(block, "extra", None) or {}).get("where")
    engine = ws.engine()
    template = template or engine.template
    literal = literal or engine.literal
    label = engine.metrics[metric].label
    specs = list(getattr(dashboard, "filter_specs", None) or [])
    memo = {} if memo is None else memo
    picks: dict = {}
    names: dict = {}
    segments_on = []
    conditions = []
    switched = set(request.segments) if request.segments is not None else None
    for at, spec in enumerate(specs):
        extra = _extra(spec)
        if only is not None and not (extra.get("segment") or extra.get("metric")) and spec.dimension not in only:
            continue  # the block's own filters: (a scope of the page's)
        if extra.get("segment"):
            on = (at in switched) if switched is not None else extra.get("default") == "on"
            if on:
                segments_on.append((extra["segment"], tree(extra["where"]), switched is not None))
            continue
        if extra.get("metric"):
            asked = [c["values"][0] for c in request.conditions if c["filter"] == at]
            value = asked[0] if asked else extra.get("value")
            node = MetricLeaf(extra["metric"], extra["by"], extra["op"], number(value, extra["metric"]), spec.label)
            conditions.append((spec.label or describe_condition(ws, node), node, bool(asked)))
            continue
        given = request.filters.get(spec.dimension)
        if given is None:
            continue  # All
        picks[spec.dimension] = _filter_form(leaf(spec.dimension, given))
        names[spec.dimension] = spec.label or engine.dimension_label(spec.dimension)
    fixed = []  # the block's where, and + Filter's conditions
    if block_where:
        fixed.append(("This block's where", tree(block_where), False))
    if request.where:
        plus = tree(request.where)
        check_plus_filter(ws, dashboard, plus)
        fixed.append(("+ Filter", plus, True))

    def writer(other: str) -> _Writer:
        return _Writer(ws, other, template, literal, dates, query=query, base=dimension_clauses, memo=memo)

    def dimension_clauses(other: str) -> list[str]:
        """What a metric condition's own query keeps for its metric `other`: the page
        filters, segments, block where and + Filter conditions that apply to it,
        none holding a metric condition (D13.5)."""
        own = set(filter_names(ws, other)[0])
        found = list(where_clauses(ws, other, {d: v for d, v in picks.items() if d in own}, template=template,
                                   literal=literal))
        for _, node, _ in [*segments_on, *fixed]:
            if applies(ws, other, node) and not any(isinstance(n, MetricLeaf) for n in leaves(node)):
                clause = _Writer(ws, other, template, literal, dates).node(node)
                if clause is not None and clause not in found:
                    found.append(clause)
        return found

    notes: list[str] = []
    usable = set(filter_names(ws, metric)[0])
    for dimension in picks:
        if dimension not in usable and dimension in changed:  # only a pick that isn't the file's default (2.4.4)
            notes.append(f"{names[dimension]} doesn't apply to {label}.")
    clauses = Clauses(where_clauses(ws, metric, {d: v for d, v in picks.items() if d in usable},
                                    template=template, literal=literal))
    for name, node, asked in [*segments_on, *conditions, *fixed]:
        _check_names(ws, node, engine.row_entities(metric))
        if not applies(ws, metric, node):
            if asked:
                notes.append(f"{name} doesn't apply to {label}.")
            continue
        found = writer(metric)
        clause = found.node(node)
        notes += [note for note in found.notes if note not in notes]
        if clause is not None and clause not in clauses:
            clauses.append(clause)
        clauses.nothing = clauses.nothing or _never(node, found.empty)
    clauses.notes = notes
    return clauses


def summary_tree(ws: Workspace, dashboard, block, request: FilterRequest | None = None) -> dict | None:
    """What a block's summary says beside its page filters: the segments switched
    on, the metric conditions with their values, the block's where and + Filter's
    conditions, as one `all` tree in the request form (a segment as {"segment",
    "label"}), for summary.block_summary; only what applies to one of the block's
    metrics, as the block applies it."""
    request = request or FilterRequest()
    switched = set(request.segments) if request.segments is not None else None
    found = []
    for at, spec in enumerate(getattr(dashboard, "filter_specs", None) or []):
        extra = _extra(spec)
        if extra.get("segment"):
            on = (at in switched) if switched is not None else extra.get("default") == "on"
            if on:
                found.append((tree(extra["where"]), {"segment": extra["segment"], "label": spec.label or extra["segment"]}))
        elif extra.get("metric"):
            asked = [c["values"][0] for c in request.conditions if c["filter"] == at]
            node = MetricLeaf(extra["metric"], extra["by"], extra["op"],
                              number(asked[0] if asked else extra.get("value"), extra["metric"]))
            found.append((node, request_form(node)))
    for given in ((getattr(block, "extra", None) or {}).get("where"), request.where):
        if given:
            node = tree(given)
            found.append((node, request_form(node)))
    known = [m for m in getattr(block, "metrics", None) or () if m in ws.engine().metrics]
    found = [(node, form) for node, form in found if any(applies(ws, m, node) for m in known)]
    return {"all": [form for _, form in found]} if found else None


# ---- what the page's API asks of this module (dashboard_api; D13.2, D13.3, D13.6) -------------------


def default_picks(specs: Mapping, scope: Sequence[str] | None = None) -> dict:
    """Each page filter's file default as a request picks it (D13.2): a list for
    in, else the operator form of op, exclude and blank; nothing for a filter
    without one, a metric condition or a segment. With `scope` (a block's
    filters:), only those filters."""
    found = {}
    for dimension, spec in specs.items():
        if "#" in str(dimension) or (scope is not None and dimension not in scope):
            continue
        node = page_leaf(spec)
        if node is not None:
            found[dimension] = _filter_form(node)
    return found


def describe_entry(ws: Workspace, spec) -> dict:
    """describe.filters[] for a metric condition or a segment (D13.6), which list
    no values: its settings, and for a metric condition the page's words for it."""
    engine = ws.engine()
    extra = dict(_extra(spec))
    label = spec.label
    if extra.get("metric"):
        if label is None:
            label = describe_condition(ws, MetricLeaf(extra["metric"], extra["by"], extra["op"],
                                                      number(extra["value"], extra["metric"])))
        extra["byLabel"] = engine.dimension_label(extra["by"])
        metric = engine.metrics.get(extra["metric"])
        extra["metricLabel"] = metric.label if metric is not None else extra["metric"]
    return {"dimension": spec.dimension, "label": label or extra.get("segment"), **extra}


def plain_kind(ws: Workspace, spec, kind: str) -> str:
    """A plain page filter's control: `boolean` (yes or no) for a category
    dimension that holds true or false, else the kind it has (D13.6)."""
    if kind == "category" and not _extra(spec) and dimension_type(ws, spec.dimension) == "boolean":
        return "boolean"
    return kind


def number_facts(ws: Workspace, spec) -> dict:
    """A number filter's lowest and highest values and step (D13.6): the range control's hints."""
    if _extra(spec).get("kind") != "number":
        return {}
    found = stats(ws, spec.dimension)
    return {"min": found["min"], "max": found["max"], "step": found["step"]}


def plus_filter(ws: Workspace, dashboard) -> list[dict]:
    """+ Filter's describe entry (D13.1): what any of the dashboard's metrics can be
    filtered by. Viewers have it, since it needs only view (U107)."""
    engine = ws.engine()
    options: dict[str, dict] = {}
    for metric in dashboard_metrics(dashboard):
        if metric not in engine.metrics:
            continue
        rows = engine.row_entities(metric)
        for name in engine.dimensions(metric):
            if name not in engine.time_dimensions and not name.startswith("metric_time"):
                options.setdefault(name, {"dimension": name, "label": engine.dimension_label(name), "kind": "category"})
        for name in engine.entities(metric):
            if name not in rows:
                options.setdefault(name, {"dimension": name, "label": f"{engine.dimension_label(name)} key",
                                          "kind": "entity"})
    return [{"kind": "builder", "dimension": "+filter", "label": "+ Filter",
             "options": sorted(options.values(), key=lambda option: option["dimension"])}]


def tool_clauses(ws: Workspace, metric: str, filters: Mapping | None, where: Mapping | None, dates: tuple,
                 notes: list) -> list[str]:
    """Workspace.where for a tool's request (the explorer, ml query): a tree's
    metric conditions read over the request's dates (D13.5), their notes added to
    `notes` for the caller to show."""
    found = ws.where(metric, filters, where, dates=dates)
    notes.extend(note for note in getattr(found, "notes", ()) if note not in notes)
    return found  # with its nothing flag (nothing_passes)
