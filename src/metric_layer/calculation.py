"""How a metric is calculated, in parts a page can link and words a person can read.

`calculation(ws, "aov")` answers for a metric and everything it is made of, each once:

    {"root": "aov", "metrics": {
      "aov":     {"label": "Avg order value", "formula": [{"metric": "revenue", "label": "Revenue"},
                  {"text": " ÷ "}, {"metric": "orders", "label": "Orders"}], "where": [], "notes": [], …},
      "revenue": {"label": "Revenue", "formula": [{"text": "Sum of "}, {"code": "amount"}],
                  "source": {"model": "fct_orders", "sqlFile": "pipeline/models/fct_orders.sql", …}, …}}}

`formula` is what stands right of the equals sign: parts that are plain text, another metric
(with its own `shift`, "7 days earlier", and `where`), or a column's SQL (`code`). `where` holds
the filters, each {"text": "Channel is Website"} (with `column` when it starts with a raw column's
name), or {"code": …} for SQL that has no plain words.
`notes` are sentences (what a running total starts from, how an empty day counts). `words` is the
formula as one line of text, for lists, the terminal and AI tools.

It reads the build's semantic manifest (or dbt Cloud's snapshot), so it covers every kind of
metric: simple, ratio, derived, cumulative, conversion, and the ones ml predicts. SQL is only
read, with sqlglot, and what sqlglot can't read is shown as it was written, never guessed at.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Callable, Iterable, Mapping
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .workspace import Workspace

MAX_METRICS = 200  # one page's worth of nested metrics; a layer that deep has a problem of its own
AGGREGATIONS = {"sum": "Sum of ", "count": "Count of ", "count_distinct": "Count of different ", "average": "Average of ",
                "avg": "Average of ", "min": "Smallest ", "max": "Largest ", "median": "Median of ",
                "sum_boolean": "Count of rows where "}
REFERENCE = re.compile(r"\{\{\s*((?:Dimension|TimeDimension|Entity|Metric)\s*\(.*?\)(?:\s*\.\s*\w+\s*\([^)]*\))*)\s*\}\}", re.S)
DAY = re.compile(r"\d{4}-\d{2}-\d{2}$")


# ---- the whole tree -----------------------------------------------------------------------------


def calculation(ws: Workspace, name: str) -> dict:
    """The metric and every metric it is made of, each with its formula."""
    book = _book(ws)
    found: dict[str, dict] = {}
    pending = [name]
    while pending and len(found) < MAX_METRICS:
        metric = pending.pop(0)
        if metric in found or metric not in book.definitions:
            continue
        found[metric] = book.entry(metric)
        pending += found[metric]["inputs"]
    return {"root": name, "metrics": found}


def words(ws: Workspace, name: str) -> str:
    """A metric's formula as one line: "Revenue ÷ Orders", "Sum of amount"."""
    book = _book(ws)
    return book.entry(name)["words"] if name in book.definitions else ""


def method_note(ws: Workspace, name: str) -> str | None:
    """What a forecast's method does, in a sentence ("Each day is the average of the same
    weekday over the last 6 weeks."), for a list to show when nobody described the metric.
    None for a metric that isn't a forecast, or whose method has no sentence."""
    from .methods import METHOD_WORDS

    return METHOD_WORDS.get(str((_book(ws).forecasts.get(name) or {}).get("method") or ""))


def _book(ws: Workspace) -> _Book:
    """The build's definitions, read once for each build: they are kept on its catalog. The
    engine is not: the catalog is cached for longer than a workspace lives, and an engine
    holds its warehouse."""
    from . import catalog

    held, engine = catalog.load(ws), ws.engine()
    build = held.__dict__.get("_definitions")
    if build is None:
        build = _Build(ws, engine)
        object.__setattr__(held, "_definitions", build)  # a frozen dataclass: its fields never change
    return _Book(engine, held, build)


class _Build:
    """What a build's files say about its metrics, and the entries worked out so far."""

    def __init__(self, ws: Workspace, engine: Any):
        semantic = _manifest(engine, ws)
        self.definitions = {m["name"]: m for m in semantic.get("metrics") or [] if isinstance(m, dict) and m.get("name")}
        self.semantic_models = {m.get("name"): m for m in semantic.get("semantic_models") or [] if isinstance(m, dict)}
        self.measures = {m.get("name"): (m, sm) for sm in self.semantic_models.values() for m in sm.get("measures") or []}
        self.forecasts = _forecasts(ws)
        self.entries: dict[str, dict] = {}


class _Book:
    """One request's reader of the build: the engine knows the labels."""

    def __init__(self, engine: Any, catalog: Any, build: _Build):
        self.engine, self.catalog, self._kept = engine, catalog, build.entries
        self.definitions, self.semantic_models = build.definitions, build.semantic_models
        self.measures, self.forecasts = build.measures, build.forecasts

    # ---- names ----

    def label(self, metric: str) -> str:
        info = (getattr(self.engine, "metrics", None) or {}).get(metric)
        found = getattr(info, "label", None) or (self.definitions.get(metric) or {}).get("label")
        return str(found or _readable(metric))

    def dimension(self, name: str) -> str:
        """A dimension's label, or its own name in words: order__is_new is "Is new", and brand__name "Brand"."""
        try:
            given = self.engine.dimension_label(name)  # reads every metric's labels, once
        except Exception:  # noqa: BLE001 - a name the engine can't place reads as itself
            given = None
        *path, last = name.split("__")
        if name in (getattr(self.engine, "dimension_labels", None) or {}) and given:
            return str(given)
        return _readable(path[-1] if path and last in ("name", "code", "id", "key") else last)

    # ---- one metric ----

    def entry(self, name: str) -> dict:
        if name not in self._kept:
            self._kept[name] = self._entry(name)
        return self._kept[name]

    def _entry(self, name: str) -> dict:
        definition = self.definitions[name]
        params = _mapping(definition.get("type_params"))
        info = (getattr(self.engine, "metrics", None) or {}).get(name)
        kind = str(definition.get("type") or getattr(info, "kind", None) or "simple").lower()
        meta = {**_mapping(_mapping(definition.get("config")).get("meta")), **_mapping(getattr(info, "meta", None))}
        predicts = getattr(info, "predicts", None) or meta.get("predicts") or None
        where, notes, source, as_written = self.conditions(definition.get("filter")), [], None, None
        if predicts and predicts in self.definitions:
            formula, notes = self._forecast(name, predicts)
            source = self._source(name, params)
        elif kind == "ratio":
            top, bottom = self._inputs(params, "numerator"), self._inputs(params, "denominator")
            formula = [*(top or [_text("?")]), _text(" ÷ "), *(bottom or [_text("?")])]
        elif kind == "derived":
            as_written = str(params.get("expr") or "") or None
            formula = self._derived(as_written or "", self._inputs(params, "metrics"))
        elif kind == "cumulative":
            formula, notes = self._cumulative(params)
        elif kind == "conversion":
            formula, notes = self._conversion(params)
        else:
            formula, held, notes, as_written = self._simple(definition, params)
            where = [*where, *held]
            source = self._source(name, params)
        notes += self._always_one(name, meta, info)
        inputs = list(dict.fromkeys(p["metric"] for p in formula if p.get("metric") and p["metric"] in self.definitions))
        return {
            "name": name, "label": self.label(name),
            "description": getattr(info, "description", None) or definition.get("description") or "",
            "kind": kind, "format": getattr(info, "format", None), "predicted": bool(predicts),
            "formula": formula, "words": _line(formula, where), "where": where, "notes": notes,
            "source": source, "asWritten": as_written, "inputs": inputs,
            "file": (self.catalog.metric(name) or {}).get("file"),
        }

    # ---- the kinds ----

    def _inputs(self, params: Mapping, key: str) -> list[dict]:
        """The input metrics under `key`, each as a part with its own filter and offset. The
        manifest holds them there; dbt Cloud's snapshot names them there and holds the rest in `inputs`."""
        given = params.get(key)
        given = given if isinstance(given, list) else [given] if given else []
        detailed = {}
        for item in params.get("inputs") or []:
            if isinstance(item, Mapping):
                detailed.setdefault(item.get("name"), []).append(item)
        found = []
        for item in given:
            if isinstance(item, str):
                item = detailed[item].pop(0) if detailed.get(item) else {"name": item}
            if isinstance(item, Mapping) and item.get("name"):
                found.append(self._part(item))
        return found

    def _part(self, item: Mapping) -> dict:
        part = {"metric": str(item["name"]), "label": self.label(str(item["name"]))}
        shift = _shift(item)
        if shift:
            part["shift"] = shift
        where = self.conditions(item.get("filter"))
        if where:
            part["where"] = where
        if item.get("alias"):
            part["alias"] = str(item["alias"])
        return part

    def _derived(self, expr: str, inputs: list[dict]) -> list[dict]:
        by_name: dict[str, dict] = {}
        for part in inputs:
            alias = part.pop("alias", None)
            by_name[str(alias or part["metric"]).lower()] = part
        try:
            import sqlglot

            tree = sqlglot.parse_one(expr)
            found = _merged(_arithmetic(tree, lambda column: by_name.get(column.lower())))
        except Exception:  # noqa: BLE001 - SQL sqlglot can't read is shown as written, its metrics still linked
            found = []
            for piece in re.split(r"(\w+)", expr):
                found.append(dict(by_name[piece.lower()]) if piece.lower() in by_name else _text(piece))
            found = _merged(found)
        return found or [_text(expr)]

    def _cumulative(self, params: Mapping) -> tuple[list[dict], list[str]]:
        rolling = _mapping(params.get("cumulative_type_params"))
        parts = self._inputs({"metric": rolling.get("metric") or params.get("inputs") or params.get("metrics")}, "metric")[:1]
        if not parts:  # the older style names a measure
            parts = [_code(_named(params.get("measure")) or "?")]
        window = _window(rolling.get("window") or params.get("window"))
        to_date = rolling.get("grain_to_date") or params.get("grain_to_date")
        span = (f" over the last {window}" if window else f" since the start of the {_readable(str(to_date)).lower()}" if to_date
                else " since the first day of data")
        how = {"last": "its last day", "average": "the average of its days"}.get(str(rolling.get("period_agg") or "").lower(),
                                                                                  "its first day")
        return [_text("Running total of "), *parts, _text(span)], [f"By week or longer, each point is the total on {how}."
                                                                   if how != "the average of its days"
                                                                   else "By week or longer, each point is the average of its days' totals."]

    def _conversion(self, params: Mapping) -> tuple[list[dict], list[str]]:
        given = _mapping(params.get("conversion_type_params"))

        def one(kind: str) -> dict:
            metric, measure = given.get(f"{kind}_metric"), given.get(f"{kind}_measure")
            if isinstance(metric, Mapping) and metric.get("name"):
                return self._part(metric)
            return _text(_readable(_named(measure) or "?"))

        window, entity = _window(given.get("window")), given.get("entity")
        rate = str(given.get("calculation") or "conversion_rate").lower() == "conversion_rate"
        formula = [_text("Share of " if rate else "Number of "), one("base"), _text(" followed by "), one("conversion")]
        if window:
            formula.append(_text(f" within {window}"))
        return formula, [f"Counted for the same {_readable(str(entity)).lower()}."] if entity else []

    def _forecast(self, name: str, predicts: str) -> tuple[list[dict], list[str]]:
        from .methods import method_words

        about = self.forecasts.get(name) or {}
        said = method_words(about.get("method"))
        notes = [said] if said else []
        error = about.get("held_out_error")
        if isinstance(error, (int, float)):
            notes.append(f"Tried on recent days it hadn't seen, it was off by {error * 100:.1f}% a day.")
        return [_text("Forecast of "), {"metric": predicts, "label": self.label(predicts)}], notes

    def _simple(self, definition: Mapping, params: Mapping) -> tuple[list[dict], list[dict], list[str], str | None]:
        """A column added up, counted or averaged: (formula, the conditions inside its SQL, notes, the SQL as written)."""
        measure, _ = self.measures.get(_named(params.get("measure")), (None, None))
        aggregation = _mapping(params.get("metric_aggregation_params"))
        agg = str(aggregation.get("agg") or _mapping(measure).get("agg") or definition.get("agg") or "").lower()
        expr = params.get("expr") or _mapping(measure).get("expr") or _named(params.get("measure")) or ""
        expr = str(expr).strip()
        where = self.conditions(_mapping(params.get("measure")).get("filter"))
        agg, column, inside = _case(agg, expr)
        percentile = _mapping(aggregation.get("agg_params") or _mapping(measure).get("agg_params")).get("percentile")
        lead = f"{_ordinal(percentile)} percentile of " if agg == "percentile" and percentile else \
            AGGREGATIONS.get(agg, f"{_readable(agg)} of " if agg else "")
        notes = []
        if agg == "count" and column in ("1", "*", ""):
            formula = [_text("Count of rows")]
        else:
            formula = [_text(lead), _code(column or str(definition.get("name")))]
        kept = _mapping(aggregation.get("non_additive_dimension") or _mapping(measure).get("non_additive_dimension"))
        if kept:
            which = "first" if str(kept.get("window_choice") or "").lower() == "min" else "last"
            notes.append(f"Not added up over time: each period shows its {which} value.")
        filled = params.get("fill_nulls_with")
        filled = _mapping(params.get("measure")).get("fill_nulls_with") if filled is None else filled
        if filled is not None:
            notes.append(f"A day with nothing counts as {filled}.")
        written = expr if expr not in ("", column) else None  # only what the formula leaves out
        return [p for p in formula if p.get("text") != ""], [*where, *inside], notes, written

    def _always_one(self, name: str, meta: Mapping, info: Any) -> list[str]:
        """A metric that can't add across a dimension's values always shows one of them (one_of)."""
        from .engine import _lower_first

        rule = getattr(info, "one_of", None) or meta.get("one_of")
        if not isinstance(rule, Mapping) or not rule.get("dimension"):
            return []
        default = f", or {rule['default']} until then" if rule.get("default") else ""
        return [f"Always for one {_lower_first(self.dimension(str(rule['dimension'])))}: the one you pick{default}."]

    def _source(self, name: str, params: Mapping) -> dict | None:
        """The table a simple metric's column is in, and the SQL file that makes it."""
        aggregation = _mapping(params.get("metric_aggregation_params"))
        entry = self.catalog.metric(name) or {}
        semantic = aggregation.get("semantic_model") or entry.get("semanticModel")
        model = self.catalog.model(entry.get("model")) if entry.get("model") else None
        if not semantic and not model:
            return None
        return {"model": (model or {}).get("name"), "semanticModel": semantic,
                "relation": (model or {}).get("relation") or _mapping(_mapping(self.semantic_models.get(semantic)).get("node_relation")).get("relation_name"),
                "sqlFile": (model or {}).get("sqlFile"), "description": (model or {}).get("description") or "",
                "time": aggregation.get("agg_time_dimension"), "sources": list((model or {}).get("sources") or [])}

    # ---- filters ----

    def conditions(self, given: object) -> list[dict]:
        """A definition's filter as conditions, all of which must hold."""
        found = []
        for template in _templates(given):
            found += _conditions(template, self._named_in_filter)
        return found

    def _named_in_filter(self, call: str) -> str:
        """"Dimension('order__status')" as people know it: "Status"."""
        node = ast.parse(call.strip(), mode="eval").body
        grain = None
        while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):  # Dimension('x').grain('day')
            if node.func.attr == "grain" and node.args:
                grain = ast.literal_eval(node.args[0])
            node = node.func.value
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or not node.args:
            raise ValueError(call)
        name = str(ast.literal_eval(node.args[0]))
        if node.func.id == "Metric":
            by = next((ast.literal_eval(k.value) for k in node.keywords if k.arg == "group_by"),
                      ast.literal_eval(node.args[1]) if len(node.args) > 1 else [])
            by = [by] if isinstance(by, str) else list(by)
            each = " and ".join(self.dimension(str(b)).lower() for b in by)
            return f"{self.label(name)}{f' for each {each}' if each else ''}"
        if name == "metric_time":
            return "Date" if grain in (None, "day") else f"Date by {grain}"
        return self.dimension(name)


# ---- reading SQL ---------------------------------------------------------------------------------


def _conditions(template: str, name_of: Callable[[str], str]) -> list[dict]:
    names: list[str] = []

    def held(match: re.Match) -> str:
        try:
            names.append(name_of(match.group(1)))
        except (ValueError, SyntaxError):
            names.append(match.group(1))
        return f"ml_ref_{len(names) - 1}"

    text = REFERENCE.sub(held, template)

    def shown(sql: str) -> str:
        return re.sub(r'"?\bml_ref_(\d+)\b"?', lambda m: names[int(m.group(1))], sql, flags=re.I)

    try:
        import sqlglot

        tree = sqlglot.parse_one(text)
    except Exception:  # noqa: BLE001 - shown as it was written
        return [{"code": " ".join(shown(text).split())}] if text.strip() else []
    return [_condition(part, shown) for part in _all_of(tree)]


def _all_of(node: Any) -> list:
    from sqlglot import exp

    node = node.unnest() if isinstance(node, exp.Paren) else node
    return [*_all_of(node.left), *_all_of(node.right)] if isinstance(node, exp.And) else [node]


def _condition(node: Any, shown: Callable[[str], str]) -> dict:
    said = _said(node, shown)
    if not said:
        return {"code": " ".join(shown(node.sql()).split())}
    first = said.split(" ")[0]
    return {"text": said, "column": first} if any(c.name == first for c in _columns(node)) else {"text": said}


def _columns(node: Any) -> list:
    from sqlglot import exp

    return list(node.find_all(exp.Column))


def _said(node: Any, shown: Callable[[str], str]) -> str | None:
    """One condition in words, or None when it has none."""
    from sqlglot import exp

    if isinstance(node, exp.Paren):
        return _said(node.unnest(), shown)
    if isinstance(node, exp.Or):
        both = _said(node.left, shown), _said(node.right, shown)
        return f"{both[0]}, or {both[1]}" if all(both) else None
    if isinstance(node, exp.Not):
        inner = node.this.unnest() if isinstance(node.this, exp.Paren) else node.this
        if isinstance(inner, exp.In):
            return _in(inner, shown, "is not")
        if isinstance(inner, exp.Is) and isinstance(inner.expression, exp.Null):
            return _subject(inner.this, shown, "is not blank")
        if isinstance(inner, exp.Column):
            return _subject(inner, shown, "is not true")
        return None
    if isinstance(node, exp.In):
        return _in(node, shown, "is")
    if isinstance(node, exp.Is):
        return _subject(node.this, shown, "is blank") if isinstance(node.expression, exp.Null) else \
            _subject(node.this, shown, f"is {'true' if node.expression.this else 'false'}") if isinstance(node.expression, exp.Boolean) else None
    if isinstance(node, exp.Column):
        return _subject(node, shown, "is true")
    if isinstance(node, exp.Between):
        low, high = _value(node.args.get("low"), shown), _value(node.args.get("high"), shown)
        return _subject(node.this, shown, f"is between {low} and {high}") if low and high else None
    if isinstance(node, exp.Like) and isinstance(node.expression, exp.Literal):
        like = str(node.expression.this)
        bare = like.strip("%")
        if not bare or "%" in bare or "_" in bare:
            return None
        verb = "contains" if like.startswith("%") and like.endswith("%") else "starts with" if like.endswith("%") else \
            "ends with" if like.startswith("%") else "is"
        return _subject(node.this, shown, f"{verb} {bare}")
    plain = {exp.EQ: "is", exp.NEQ: "is not", exp.GT: "is more than", exp.GTE: "is at least", exp.LT: "is less than", exp.LTE: "is at most"}
    dated = {exp.GT: "is after", exp.GTE: "is on or after", exp.LT: "is before", exp.LTE: "is on or before"}
    verb = plain.get(type(node))
    if verb is None:
        return None
    value = _value(node.expression, shown)
    if value is None:
        return None
    if _day(node.expression) and type(node) in dated:
        verb = dated[type(node)]
    return _subject(node.this, shown, f"{verb} {value}")


def _in(node: Any, shown: Callable[[str], str], verb: str) -> str | None:
    values = [_value(item, shown) for item in node.expressions]
    if not values or any(v is None for v in values):
        return None  # a subquery, or a value that is an expression
    listed = values[0] if len(values) == 1 else f"{', '.join(values[:-1])} or {values[-1]}"
    return _subject(node.this, shown, f"{verb} {listed}")


def _subject(node: Any, shown: Callable[[str], str], rest: str) -> str | None:
    from sqlglot import exp

    while isinstance(node, (exp.Paren, exp.Cast, exp.Lower, exp.Upper, exp.Trim)):
        node = node.this
    return f"{shown(node.name)} {rest}" if isinstance(node, exp.Column) else None


def _day(node: Any) -> str | None:
    from sqlglot import exp

    while isinstance(node, exp.Cast):
        node = node.this
    text = str(node.this) if isinstance(node, exp.Literal) and node.is_string else ""
    return text if DAY.match(text) else None


def _value(node: Any, shown: Callable[[str], str]) -> str | None:
    from sqlglot import exp

    day = _day(node)
    if day:
        try:
            found = date.fromisoformat(day)
        except ValueError:
            return day
        return f"{found.day} {found:%b %Y}"
    while isinstance(node, (exp.Paren, exp.Cast)):
        node = node.this
    if isinstance(node, exp.Literal):
        return str(node.this) if str(node.this).strip() else "empty"
    if isinstance(node, exp.Boolean):
        return "true" if node.this else "false"
    if isinstance(node, exp.Neg) and isinstance(node.this, exp.Literal):
        return f"-{node.this.this}"
    if isinstance(node, exp.Column):
        return shown(node.name)
    return None


def _case(agg: str, expr: str) -> tuple[str, str, list[dict]]:
    """An aggregation as people would say it: (how, column, conditions).

    MetricFlow writes a count as sum(case when order_id is not null then 1 else 0 end), and people
    write a filter as sum(case when paid then amount end); both read back as what they mean."""
    if agg == "sum" and expr.strip() in ("1", "1.0"):
        return "count", "1", []
    if not re.match(r"\s*case\b", expr, re.I) and agg != "sum_boolean":
        return agg, expr, []
    try:
        import sqlglot
        from sqlglot import exp

        tree = sqlglot.parse_one(expr)
        if agg == "sum_boolean":
            return "count", "1", [_condition(part, str) for part in _all_of(tree)]
        ifs, other = tree.args.get("ifs") or [], tree.args.get("default")
        if not isinstance(tree, exp.Case) or tree.this is not None or len(ifs) != 1:
            return agg, expr, []
        nothing = other is None or isinstance(other, exp.Null) or (isinstance(other, exp.Literal) and str(other.this) in ("0", "0.0"))
        if not nothing or (agg not in ("sum", "count", "count_distinct") and not (other is None or isinstance(other, exp.Null))):
            return agg, expr, []  # an average over zeros is another number
        test, then = ifs[0].this, ifs[0].args["true"]
        one = isinstance(then, exp.Literal) and str(then.this) in ("1", "1.0")
        if one and agg in ("sum", "count"):
            blank = test.this if isinstance(test, exp.Not) else None
            if isinstance(blank, exp.Is) and isinstance(blank.expression, exp.Null):  # MetricFlow's own count
                return "count", blank.this.sql(), []
            return "count", "1", [_condition(part, str) for part in _all_of(test)]
        return agg, then.sql(), [_condition(part, str) for part in _all_of(test)]
    except Exception:  # noqa: BLE001 - shown as written
        return agg, expr, []


SIGNS = {"Div": (" ÷ ", 2), "Mul": (" × ", 2), "Sub": (" − ", 1), "Add": (" + ", 1)}


def _arithmetic(node: Any, metric: Callable[[str], dict | None], above: int = 0, right: bool = False) -> list[dict]:
    """A derived metric's expression as parts, with the guards people don't read taken off:
    nullif(x, 0) and coalesce(x, 0) are x, and so are x * 1.0 and a cast. The expression as it
    was written stays in `asWritten`."""
    from sqlglot import exp

    name = type(node).__name__
    if isinstance(node, exp.Column) and not node.table:
        found = metric(node.name)
        return [dict(found)] if found else [_code(node.name)]
    if name in SIGNS:
        sign, level = SIGNS[name]
        if name in ("Mul", "Div") and _is_one(node.expression):
            return _arithmetic(node.this, metric, above, right)
        if name == "Mul" and _is_one(node.this):
            return _arithmetic(node.expression, metric, above, right)
        parts = [*_arithmetic(node.this, metric, level), _text(sign), *_arithmetic(node.expression, metric, level, True)]
        return [_text("("), *parts, _text(")")] if level < above or (right and level == above) else parts
    if isinstance(node, exp.Paren):
        return _arithmetic(node.this, metric, above, right)  # parentheses come back where the order needs them
    if isinstance(node, (exp.Nullif, exp.Coalesce)):
        others = [node.expression] if isinstance(node, exp.Nullif) else node.expressions
        if len(others) == 1 and isinstance(others[0], exp.Literal) and str(others[0].this) in ("0", "0.0"):
            return _arithmetic(node.this, metric, above, right)
    if isinstance(node, exp.Cast):
        return _arithmetic(node.this, metric, above, right)
    if isinstance(node, exp.Neg):
        return [_text("−"), *_arithmetic(node.this, metric, 3)]
    if isinstance(node, exp.Literal):
        return [_text(str(node.this))]
    # Anything else (a case, round, greatest) as SQL, with its metrics still linked.
    found = []
    for piece in re.split(r"(\w+)", node.sql()):
        part = metric(piece)
        found.append(dict(part) if part else _code(piece))
    return found


def _is_one(node: Any) -> bool:
    from sqlglot import exp

    return isinstance(node, exp.Literal) and not node.is_string and str(node.this) in ("1", "1.0", "1.00")


# ---- small helpers -------------------------------------------------------------------------------


def _text(text: str) -> dict:
    return {"text": text}


def _code(text: str) -> dict:
    return {"code": text}


def _merged(parts: Iterable[dict]) -> list[dict]:
    """Neighbouring pieces of the same sort as one."""
    found: list[dict] = []
    for part in parts:
        for key in ("text", "code"):
            if found and set(part) == {key} and set(found[-1]) == {key}:
                found[-1] = {key: found[-1][key] + part[key]}
                break
        else:
            if any(part.get(key) for key in ("text", "code", "metric")):
                found.append(part)
    return found


def _line(formula: list[dict], where: list[dict]) -> str:
    said = ""
    for part in formula:
        if part.get("metric"):
            said += part["label"] + (f" {part['shift']}" if part.get("shift") else "")
            said += f" ({_listed(part['where'])})" if part.get("where") else ""
        else:
            said += part.get("text") or part.get("code") or ""
    return " ".join(said.split()) + (f", where {_listed(where)}" if where else "")


def _listed(where: list[dict]) -> str:
    return " and ".join(each.get("text") or each.get("code") or "" for each in where)


def _mapping(value: object) -> Mapping:
    return value if isinstance(value, Mapping) else {}


def _named(value: object) -> str | None:
    found = value.get("name") if isinstance(value, Mapping) else value
    return found if isinstance(found, str) and found else None


def _templates(value: object) -> list[str]:
    """The filters of a definition: the manifest's {"where_filters": [{"where_sql_template": …}]},
    a list of templates, or one."""
    if isinstance(value, Mapping):
        value = value.get("where_filters") or []
    if isinstance(value, str):
        value = [value]
    found = []
    for item in value if isinstance(value, list) else []:
        text = item.get("where_sql_template") if isinstance(item, Mapping) else item
        if isinstance(text, str) and text.strip():
            found.append(text)
    return found


def _window(value: object) -> str | None:
    """{"count": 7, "granularity": "day"}, or "7 days": "7 days"."""
    if isinstance(value, Mapping) and value.get("count") and value.get("granularity"):
        count, grain = value["count"], _readable(str(value["granularity"])).lower().rstrip("s")
        return f"{count} {grain}{'' if count == 1 else 's'}"
    return value if isinstance(value, str) and value else None


def _shift(item: Mapping) -> str | None:
    window = _window(item.get("offset_window"))
    if window:
        return f"{window} earlier"
    grain = item.get("offset_to_grain")
    return f"at the start of the {_readable(str(grain)).lower()}" if grain else None


def _ordinal(share: object) -> str:
    number = round(float(share) * 100)  # type: ignore[arg-type]
    ending = "th" if 10 <= number % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(number % 10, "th")
    return f"{number}{ending}"


def _readable(name: str) -> str:
    text = re.sub(r"[_\-]+", " ", str(name)).strip()
    return text[:1].upper() + text[1:]


def _manifest(engine: Any, ws: Any) -> dict:
    """The build's semantic manifest, or dbt Cloud's snapshot: both list `metrics`."""
    for candidate in (getattr(engine, "manifest", None), getattr(ws, "manifest", None)):
        if candidate is None:
            continue
        try:
            found = json.loads(Path(candidate).read_text(encoding="utf-8"))
        except (OSError, ValueError, TypeError):
            continue
        if isinstance(found, dict) and isinstance(found.get("metrics"), list):
            return found
    return {}


def _forecasts(ws: Any) -> dict[str, dict]:
    from .dashboard_api import _build_info

    listed = _build_info(ws).get("predictions")
    return {p["name"]: p for p in listed if isinstance(p, dict) and p.get("name")} if isinstance(listed, list) else {}
