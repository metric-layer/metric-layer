"""One plain sentence that says what a block or a query shows (contract Part 12,
12.2.10), built from labels by rules, never by AI:

    <metrics>[ by <x>][, grouped by <split>][, <grain>], <range> (<dates>)[, compared with
    <comparison>][, where <conditions>][, <top or bottom n>][, as of <date>].

`Gross adds and predicted gross adds, weekly, last 10 weeks (12 Oct – 18 Dec).`

The page uses it as each chart's accessible name and in About this block; tool
results carry it so an AI can say what it ran. It reads only `Engine.metrics` and
labels, imports no MetricFlow and writes English only.
"""

from __future__ import annotations

from datetime import date
from typing import Mapping, Sequence

from . import ranges

MAX_LENGTH = 300
GRAIN_WORDS = {"hour": "hourly", "day": "daily", "week": "weekly", "month": "monthly", "quarter": "quarterly",
               "year": "yearly", "minute": "by minute", "second": "by second"}
ROLES = {"line": "line", "area": "area", "column": "columns", "bar": "bars"}
NUMBER_OPS = {">=": "is at least", "<=": "is at most", ">": "is more than", "<": "is less than", "=": "is",
              "!=": "isn't"}


def _lower_first(label: str) -> str:
    """'Gross adds' -> 'gross adds', but 'CPA' and 'Net Revenue' stay as they are (the engine's rule)."""
    if len(label) > 1 and label[1].isupper() or any(word[:1].isupper() for word in label.split()[1:]):
        return label
    return label[:1].lower() + label[1:]


def _sentence_label(engine, name: str) -> str | None:
    """A metric's own words for the middle of a sentence (config.meta.sentence_label),
    for a label that starts with a name: "Facebook spend" stays as it is."""
    info = engine.metrics.get(name)
    meta = getattr(info, "meta", None) or {}
    own = meta.get("sentence_label") if isinstance(meta, Mapping) else None
    return str(own) if own else None


def _metric_label(engine, name: str, middle: bool = False) -> str:
    info = engine.metrics.get(name)
    if info is None:
        return name
    own = _sentence_label(engine, name)
    if own:
        return own
    return _lower_first(info.label) if middle else info.label


def _join(words: Sequence[str]) -> str:
    words = [w for w in words if w]
    if len(words) <= 1:
        return "".join(words)
    return f"{', '.join(words[:-1])} and {words[-1]}"


def _either(words: Sequence[str], last: str = "or") -> str:
    words = list(words)
    if len(words) <= 1:
        return "".join(words)
    return f"{', '.join(words[:-1])} {last} {words[-1]}"


def _dimension(engine, name: str) -> str:
    if name.startswith("metric_time__"):  # a table's date column
        return "date"
    return _lower_first(engine.dimension_label(name))


def _number(value: object) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return str(value)
    if float(value).is_integer():
        return f"{int(value):,}"
    return f"{value:,}"


def _plural(word: str) -> str:
    if word.endswith(("s", "x", "ch", "sh")):
        return word + "es"
    if word.endswith("y") and word[-2:-1] not in ("a", "e", "i", "o", "u"):
        return word[:-1] + "ies"
    return word + "s"


def metrics_text(engine, metrics: Sequence[str], roles: Mapping[str, str] | None = None) -> str:
    """'Gross adds, spend and CPA'; with roles, 'Spend (columns) and CPA (line, right axis)'."""
    words = []
    for i, name in enumerate(dict.fromkeys(metrics)):
        label = _metric_label(engine, name, middle=i > 0)
        if roles and name in roles:
            label += f" ({roles[name]})"
        words.append(label)
    return _join(words)


def range_text(range: ranges.DateRange | None) -> str:  # noqa: A002 (the contract's name)
    """'last 10 weeks (12 Oct – 18 Dec)'; a range whose label is its dates says them once."""
    if range is None:
        return ""
    label = _lower_first(range.label)
    if range.phrase.startswith(("between_", "on_")) or range.start is None or range.end is None:
        return label
    dates = ranges.span(range.start, range.end, range.today)
    return f"{label} ({dates})"


def compare_text(compared: ranges.DateRange | None) -> str:
    """'the previous 90 days (22 Jun – 19 Sep)', from ranges.compare's result."""
    if compared is None:
        return ""
    dates = ranges.span(compared.start, compared.end, compared.today)
    if compared.label == dates:
        return dates
    label = compared.label if compared.label.startswith("the ") else f"the {compared.label}"
    return f"{label} ({dates})"


def _values(values: Sequence[object]) -> list[str]:
    return [_number(v) for v in values]


def _yes_no(values: Sequence[object]) -> list[str] | None:
    """A yes-or-no dimension's values as its control words them (D13: "is yes", "is
    no"), never "paid is True"; None when the values aren't true and false."""
    words = []
    for value in values:
        text = str(value).strip().lower() if isinstance(value, (bool, str)) else None
        if text not in ("true", "false"):
            return None
        words.append("yes" if text == "true" else "no")
    return words or None


def _condition(engine, name: str, condition: object) -> str:
    """One dimension's condition in words: 'channel group is Social or Paid Search'."""
    who = _dimension(engine, name)
    if isinstance(condition, (list, tuple)) or isinstance(condition, str):
        condition = {"op": "in", "values": [condition] if isinstance(condition, str) else list(condition)}
    if not isinstance(condition, Mapping):
        return f"{who} is {(_yes_no([condition]) or [condition])[0]}"
    op = condition.get("op", "in")
    values = _yes_no(condition.get("values") or []) or _values(condition.get("values") or [])
    blank = bool(condition.get("blank"))
    if op == "in":
        if len(values) > 3:
            words = f"is one of {len(values)} values"
            return f"{who} {words}{' or blank' if blank else ''}"
        return f"{who} is {_either(values + (['blank'] if blank else []))}"
    if op == "not_in":
        if blank:
            listed = f"one of {len(values)} values" if len(values) > 3 else _join(values)
            return f"{who} is all but {listed} and isn't blank"
        if len(values) == 1:
            return f"{who} isn't {values[0]}"
        if len(values) > 3:
            return f"{who} isn't one of {len(values)} values"
        return f"{who} is all but {_join(values)}"
    if op == "is_null":
        return f"{who} is blank"
    if op == "is_not_null":
        return f"{who} isn't blank"
    if op == "between":
        low, high = (list(condition.get("values") or []) + [None, None])[:2]
        if low is not None and high is not None:
            return f"{who} is between {_number(low)} and {_number(high)}"
        if low is not None:
            return f"{who} is at least {_number(low)}"
        if high is not None:
            return f"{who} is at most {_number(high)}"
        return f"{who} is any value"
    if op in NUMBER_OPS and values:
        return f"{who} {NUMBER_OPS[op]} {values[0]}"
    return f"{who} {op} {_join(values)}".rstrip()


def _metric_condition(engine, leaf: Mapping) -> str:
    """'brands with gross adds of at least 45,000', 'top 10 brands by spend'."""
    things = _plural(_dimension(engine, str(leaf.get("by", "row"))))
    metric = _metric_label(engine, str(leaf.get("metric")), middle=True)
    op = leaf.get("op")
    values = _values(leaf.get("values") or [])
    if op in ("top", "bottom") and values:
        return f"{op} {values[0]} {things} by {metric}"
    if op == "between" and len(values) >= 2:
        return f"{things} with {metric} between {values[0]} and {values[1]}"
    if op in NUMBER_OPS and values:
        words = NUMBER_OPS[op].replace("is ", "", 1) if op not in ("=", "!=") else {"=": "of", "!=": "other than"}[op]
        return f"{things} with {metric} of {words} {values[0]}".replace("of of ", "of ")
    return f"{things} by {metric}"


def _leaf(engine, leaf: object) -> str:
    if not isinstance(leaf, Mapping):
        return str(leaf)
    if "segment" in leaf:
        return str(leaf.get("label") or leaf["segment"])
    if "metric" in leaf:
        return _metric_condition(engine, leaf)
    return _condition(engine, str(leaf.get("dimension")), leaf)


def _tree(engine, node: object, depth: int = 0) -> str:
    if isinstance(node, Mapping) and ("any" in node or "all" in node):
        group = "any" if "any" in node else "all"
        parts = [_tree(engine, child, depth + 1) for child in node[group] or []]
        if not parts:
            return ""
        if len(parts) == 1:
            return parts[0]
        if depth >= 2:
            return f"({_either(parts, 'or' if group == 'any' else 'and')})"
        first = "either" if group == "any" else "both"
        joined = f" {'or' if group == 'any' else 'and'} ".join(parts)
        return f"{first} {joined}"
    return _leaf(engine, node)


def _count(node: object) -> int:
    if isinstance(node, Mapping) and ("any" in node or "all" in node):
        return sum(_count(child) for child in node.get("any") or node.get("all") or [])
    return 1


def conditions_text(engine, filters: Mapping | None, where: dict | None) -> str:
    """The page filters and the where tree in words, top-level conditions joined
    with ', and': 'channel group is Social or Paid Search, and brand isn't Aurora'."""
    parts = []
    for name, condition in (filters or {}).items():
        if condition in (None, "", [], ()):
            continue
        parts.append(_condition(engine, str(name), condition))
    if where:
        top = where.get("all") if isinstance(where, Mapping) and "all" in where and "any" not in where else None
        if top is not None:
            parts += [p for p in (_tree(engine, child, 1) for child in top) if p]
        else:
            text = _tree(engine, where)
            if text:
                parts.append(text)
    return ", and ".join(parts)


def _condition_count(filters: Mapping | None, where: dict | None) -> int:
    count = sum(1 for c in (filters or {}).values() if c not in (None, "", [], ()))
    return count + (_count(where) if where else 0)


def _sentence(parts: list[str], conditions: str, count: int, tail: list[str]) -> str:
    def build(where: str) -> str:
        body = ", ".join(p for p in [*parts, where, *tail] if p)
        return body[:1].upper() + body[1:] + "."

    text = build(f"where {conditions}" if conditions else "")
    if len(text) > MAX_LENGTH and conditions:
        text = build(f"where {count} condition{'s' * (count != 1)} hold{'s' * (count == 1)}")
    return text


def _top(engine, sort: str | None, limit: int | None, metrics: Sequence[str]) -> str:
    """'top 10 by spend' or 'bottom 5 by CPA', when a limit cuts rows sorted by a metric."""
    if limit is None or not sort:
        return ""
    name = sort.lstrip("-")
    if name not in engine.metrics or name not in metrics:
        return ""
    which = "top" if sort.startswith("-") else "bottom"
    return f"{which} {limit} by {_metric_label(engine, name, middle=True)}"


def _grain_text(engine, grain: str | None, time: str | None) -> str:
    if not grain:
        return ""
    words = GRAIN_WORDS.get(grain, f"by {grain.replace('_', ' ')}")
    if time and time != "metric_time":
        words += f" by {_dimension(engine, time)}"
    return words


def _as_of(as_of: date | None) -> str:
    return f"as of {as_of.day} {as_of.strftime('%b')} {as_of.year}" if as_of else ""


def block_summary(engine, block, *, range: ranges.DateRange | None, grain: str | None,  # noqa: A002
                  compare: ranges.DateRange | None, filters: Mapping | None, where: dict | None,
                  as_of: date | None) -> str:
    """The sentence for one block, with the range, grain and comparison it runs
    with (describe passes the file's defaults)."""
    kind = getattr(block, "type", "")
    if kind == "footnote":
        return ""
    metrics = list(getattr(block, "metrics", None) or [])
    chart = getattr(block, "chart", None) or {}
    right = list(chart.get("right", ()))
    roles = None
    if right:
        left_role = ROLES.get(kind, kind)
        right_role = f"{ROLES.get(chart.get('right_type', kind), chart.get('right_type', kind))}, right axis"
        roles = {m: (right_role if m in right else left_role) for m in metrics}
        if left_role == "columns" and right_role.startswith("columns"):
            roles = {m: ("right axis" if m in right else "left axis") for m in metrics}
    words = metrics_text(engine, metrics, roles)
    by = getattr(block, "by", None)
    x = chart.get("x") if chart.get("x") not in (None, "time") else None
    dimensions = [x] if x else ([by] if isinstance(by, str) else list(by or []))
    split = ""
    if kind in ("line", "area", "column") and by and not x:
        dimensions, split = [], f"grouped by {_dimension(engine, by)}"
    if dimensions:
        words += f" by {_join([_dimension(engine, d) for d in dimensions])}"
    parts = [words, split]
    if kind in ("line", "area", "column") and not x:
        parts.append(_grain_text(engine, grain, getattr(block, "time", None)))
    parts.append(range_text(range))
    if compare is not None:
        parts.append(f"compared with {compare_text(compare)}")
    tail = []
    if kind in ("table", "bar") or x:
        from .dashboards import sort_of

        sort = sort_of(block) if hasattr(block, "columns") else getattr(block, "sort", None)
        if kind == "bar":
            sort = {"desc": f"-{metrics[0]}", "asc": metrics[0]}.get(sort or "desc") if metrics else None
        tail.append(_top(engine, sort, getattr(block, "limit", None), metrics))
    tail.append(_as_of(as_of))
    return _sentence(parts, conditions_text(engine, filters, where), _condition_count(filters, where), tail)


def query_summary(engine, metrics: Sequence[str], group_by: Sequence[str], *, grain: str | None,
                  range: ranges.DateRange | None, filters: Mapping | None, where: dict | None,  # noqa: A002
                  order_by: Sequence[str] = (), limit: int | None = None) -> str:
    """The sentence for a query (ml query, query_metrics, the explorer)."""
    dimensions = [d for d in group_by if not (d.startswith("metric_time") or d.rpartition("__")[2] in GRAIN_WORDS)]
    words = metrics_text(engine, metrics)
    if dimensions:
        words += f" by {_join([_dimension(engine, d) for d in dimensions])}"
    parts = [words, _grain_text(engine, grain, None), range_text(range)]
    sort = next((o for o in order_by if isinstance(o, str) and o.lstrip("-") in metrics), None)
    tail = [_top(engine, sort, limit, metrics)]
    return _sentence(parts, conditions_text(engine, filters, where), _condition_count(filters, where), tail)
