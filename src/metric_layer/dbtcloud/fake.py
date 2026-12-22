"""A fake dbt Cloud Semantic Layer and Discovery API (contract Part 12, NEW-1.5).

A small Starlette app that answers the operations ml uses: `environmentInfo`,
`metricsPaginated`, `savedQueriesPaginated`, `createQuery`, `query` and
`compileSql` at /api/graphql, and the Discovery API's semantic models and models
at /graphql, by running a built ml project's local engine. It binds only to
127.0.0.1, needs the token it was started with, refuses any operation whose
environment isn't the one it was started with, and can be told to fail (401, 403,
429, 500, slow, FAILED, a Discovery API that refuses the token) for tests. It is
how CS1 and CS2 are proved before any dbt Cloud account exists, and how the
parity tests compare numbers.

ml's own predicted metrics are left out: a dbt Cloud project has none (NEW-1.2).

    with serve(project, port=8123, environment_id=123456, token="fake-token") as server:
        server.settings   # a DbtCloudSettings: http://127.0.0.1:8123, environment 123456
        server.fake.fail("429", times=2)

Run on its own, against a built project, for a demo:

    python -m metric_layer.dbtcloud.fake PROJECT_FOLDER --port 8123
"""

from __future__ import annotations

import base64
import json
import re
import sys
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Iterator, Mapping

if TYPE_CHECKING:
    from ..project import Project
    from ..targets import DbtCloudSettings

PAGE_ROWS = 1024
FAILURES = ("401", "403", "429", "500", "slow", "FAILED", "discovery_403", "discovery_error")
DEFAULT_STATUSES = ("SUCCESSFUL",)  # at once; tests of polling pass ("COMPILED", "RUNNING", "SUCCESSFUL")


# ---- a GraphQL reader for the documents ml sends -----------------------------------------------------------

_TOKEN = re.compile(r"""
    (?P<space>[\s,]+|\#[^\n]*)
  | (?P<string>"(?:[^"\\\n]|\\.)*")
  | (?P<number>-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)
  | (?P<name>[_A-Za-z][_0-9A-Za-z]*)
  | (?P<punct>\.\.\.|[!$():=@\[\]{}|&])
""", re.VERBOSE)


class GraphQLError(ValueError):
    pass


def _tokens(text: str) -> list[tuple[str, str]]:
    found, at = [], 0
    while at < len(text):
        match = _TOKEN.match(text, at)
        if match is None:
            raise GraphQLError(f"Syntax Error: unexpected character {text[at]!r}.")
        at = match.end()
        kind = match.lastgroup
        if kind != "space":
            found.append((kind, match.group()))
    return found


@dataclass
class Field:
    name: str
    alias: str
    arguments: dict = field(default_factory=dict)
    selections: list["Field"] = field(default_factory=list)


class _Reader:
    def __init__(self, text: str, variables: Mapping | None):
        self.tokens = _tokens(text)
        self.at = 0
        self.variables = dict(variables or {})

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def take(self, value: str | None = None) -> tuple[str, str]:
        token = self.peek()
        if token is None or (value is not None and token[1] != value):
            raise GraphQLError(f"Syntax Error: expected {value or 'more'}, found {token[1] if token else 'the end'}.")
        self.at += 1
        return token

    def document(self) -> tuple[str, list[Field]]:
        kind = "query"
        token = self.peek()
        if token and token[0] == "name" and token[1] in ("query", "mutation"):
            kind = self.take()[1]
            token = self.peek()
            if token and token[0] == "name":
                self.take()
            if self.peek() and self.peek()[1] == "(":  # variable definitions: read and skip
                depth = 0
                while True:
                    value = self.take()[1]
                    depth += value == "("
                    depth -= value == ")"
                    if depth == 0:
                        break
        return kind, self.selections()

    def selections(self) -> list[Field]:
        self.take("{")
        found = []
        while self.peek() and self.peek()[1] != "}":
            found.append(self.field())
        self.take("}")
        return found

    def field(self) -> Field:
        kind, name = self.take()
        if kind != "name":
            raise GraphQLError(f"Syntax Error: expected a field, found {name}.")
        alias = name
        if self.peek() and self.peek()[1] == ":":
            self.take(":")
            name = self.take()[1]
        arguments = {}
        if self.peek() and self.peek()[1] == "(":
            self.take("(")
            while self.peek()[1] != ")":
                key = self.take()[1]
                self.take(":")
                arguments[key] = self.value()
            self.take(")")
        selections = self.selections() if self.peek() and self.peek()[1] == "{" else []
        return Field(name, alias, arguments, selections)

    def value(self) -> Any:
        kind, text = self.take()
        if kind == "string":
            return json.loads(text)
        if kind == "number":
            return float(text) if any(c in text for c in ".eE") else int(text)
        if text == "$":
            return self.variables.get(self.take()[1])
        if kind == "name":
            return {"true": True, "false": False, "null": None}.get(text, text)
        if text == "[":
            items = []
            while self.peek()[1] != "]":
                items.append(self.value())
            self.take("]")
            return items
        if text == "{":
            found = {}
            while self.peek()[1] != "}":
                key = self.take()[1]
                self.take(":")
                found[key] = self.value()
            self.take("}")
            return found
        raise GraphQLError(f"Syntax Error: unexpected {text}.")


def parse(text: str, variables: Mapping | None = None) -> tuple[str, list[Field]]:
    """(operation type, root fields) of a GraphQL document."""
    reader = _Reader(text, variables)
    found = reader.document()
    if reader.peek() is not None:
        raise GraphQLError("Syntax Error: one operation per request.")
    return found


# ---- what the fake knows, from the built project ------------------------------------------------------------


def _upper(value: object) -> str:
    return str(getattr(value, "value", value)).upper()


class FakeDbtCloud:
    """The fake's state: the local engine it answers from, its failures and log."""

    def __init__(self, project: Project, *, environment_id: int, token: str, dialect: str = "DUCKDB",
                 statuses: tuple[str, ...] = DEFAULT_STATUSES, upper_columns: bool = True, target: str | None = None,
                 include_predicted: bool = False):
        from ..workspace import Workspace

        self.project = project
        self.target = project.target(target) if target else project.target()
        self.workspace = Workspace.for_project(project, self.target, locked=True)
        self.engine = self.workspace.engine()
        self.environment_id = int(environment_id)
        self.token = token
        self.dialect = dialect
        self.statuses = tuple(statuses)
        self.upper_columns = upper_columns
        self.include_predicted = include_predicted  # tests: a weekly prediction as a plain weekly metric
        self.extra_metrics: list[dict] = []  # tests: metrics added as they are, such as a name that isn't one
        self.log: list[dict] = []
        self._lock = threading.Lock()
        self._fail: dict[str, int] = {}
        self._queries: dict[str, dict] = {}
        self._metrics: list[dict] | None = None
        self._models: list[dict] | None = None

    # ---- failures --------------------------------------------------------------

    def fail(self, mode: str, times: int = 1_000_000) -> None:
        """Fails the next `times` requests that `mode` applies to (every one by
        default): 401 or 403 (the token), 429 (with Retry-After: 0), 500, slow
        (queries never finish), FAILED (queries fail), discovery_403 and
        discovery_error (the Discovery API refuses)."""
        if mode not in FAILURES:
            raise ValueError(f"fail() takes one of {', '.join(FAILURES)}.")
        with self._lock:
            self._fail[mode] = times

    def heal(self) -> None:
        with self._lock:
            self._fail.clear()

    def _failing(self, mode: str) -> bool:
        with self._lock:
            left = self._fail.get(mode, 0)
            if left <= 0:
                return False
            self._fail[mode] = left - 1
            return True

    # ---- the schema, from the local engine ---------------------------------------

    def _manifest(self) -> Any:
        return self.engine._lookup.semantic_manifest

    def metrics(self) -> list[dict]:
        """metricsPaginated's items, as dbt Cloud's Semantic Layer gives them."""
        if self._metrics is not None:
            return self._metrics + list(self.extra_metrics)
        from ..planner import METRIC_TIME
        from ..ranges import GRAINS

        engine = self.engine
        found = []
        for metric in self._manifest().metrics:
            meta = dict((metric.config.meta if metric.config else None) or {})
            if meta.get("predicted") and not self.include_predicted:
                continue  # ml's own predictions: a dbt Cloud project has none
            name = metric.name
            info = engine.metrics[name]
            times = engine.time_dimensions_of(name)
            dimensions = []
            for dimension in engine.dimensions(name):
                if dimension.startswith(f"{METRIC_TIME}__"):
                    dimensions.append({"name": METRIC_TIME, "qualifiedName": METRIC_TIME, "type": "TIME",
                                       "label": None, "description": None,
                                       "queryableGranularities": _grains_from(info.base_grain, GRAINS)})
                elif dimension in engine.time_dimensions:
                    dimensions.append({"name": dimension.rpartition("__")[2], "qualifiedName": dimension,
                                       "type": "TIME", "label": engine.dimension_labels.get(dimension) or None,
                                       "description": None,
                                       "queryableGranularities": _grains_from(times.get(dimension, "day"), GRAINS)})
                else:
                    dimensions.append({"name": dimension.rpartition("__")[2], "qualifiedName": dimension,
                                       "type": "CATEGORICAL", "label": engine.dimension_labels.get(dimension) or None,
                                       "description": None, "queryableGranularities": []})
            rows = engine.row_entities(name)
            entities = [{"name": e, "type": "PRIMARY" if e in rows else "FOREIGN", "description": None}
                        for e in engine.entities(name)]
            params = metric.type_params
            aggregation = params.metric_aggregation_params
            measures = []
            if aggregation is not None:  # dbt 1.12's YAML: the aggregation is the metric's own
                measures.append({"name": name, "agg": _upper(aggregation.agg), "expr": params.expr})
            elif params.measure is not None:
                measures.append({"name": params.measure.name, "agg": info.agg.upper() if info.agg else None,
                                 "expr": params.expr})
            found.append({
                "name": name, "label": metric.label or name, "description": metric.description or None,
                "type": _upper(metric.type),
                "queryableGranularities": _grains_from(info.base_grain, GRAINS),
                "requiresMetricTime": bool(info.needs_time),
                "dimensions": dimensions, "entities": entities, "measures": measures,
                "filter": _filter(metric.filter),
                "typeParams": _type_params(params),
                "config": {"meta": meta},
            })
        self._metrics = found
        return found + list(self.extra_metrics)

    def semantic_models(self) -> list[dict]:
        """The Discovery API's semantic models. A model's measures are those of the
        older YAML, or, in dbt 1.12's, the metrics that aggregate on it."""
        if self._models is not None:
            return self._models
        dbt = self._dbt_manifest()
        parents_of = {}
        for item in (dbt.get("semantic_models") or {}).values():
            if isinstance(item, dict):
                parents_of[item.get("name")] = [self._node(n, dbt) for n in (item.get("depends_on") or {}).get("nodes") or []]
        measures: dict[str, list[dict]] = {}
        for metric in self._manifest().metrics:
            aggregation = metric.type_params.metric_aggregation_params
            if aggregation is not None:
                measures.setdefault(aggregation.semantic_model, []).append(
                    {"name": metric.name, "agg": _upper(aggregation.agg), "expr": metric.type_params.expr})
        found = []
        for model in self._manifest().semantic_models:
            own = [{"name": m.name, "agg": _upper(m.agg), "expr": m.expr} for m in model.measures or []]
            found.append({
                "name": model.name, "uniqueId": f"semantic_model.fake.{model.name}", "description": model.description,
                "entities": [{"name": e.name, "type": _upper(e.type)} for e in model.entities or []],
                "measures": own or measures.get(model.name, []),
                "dimensions": [{"name": d.name, "type": _upper(d.type)} for d in model.dimensions or []],
                "parents": [p for p in parents_of.get(model.name, []) if p],
            })
        self._models = found
        return found

    def models(self) -> list[dict]:
        """The Discovery API's applied models, from dbt's manifest the build kept."""
        dbt = self._dbt_manifest()
        found = []
        for unique_id, item in (dbt.get("nodes") or {}).items():
            if not isinstance(item, dict) or item.get("resource_type") != "model":
                continue
            found.append({"name": item.get("name"), "uniqueId": unique_id,
                          "materializedType": (item.get("config") or {}).get("materialized"),
                          "filePath": item.get("original_file_path"),
                          "parents": [p for p in (self._node(n, dbt) for n in (item.get("depends_on") or {}).get("nodes")
                                                  or []) if p]})
        return sorted(found, key=lambda m: str(m["uniqueId"]))

    def _dbt_manifest(self) -> dict:
        for path in (self.target.dbt_manifest, self.project.dbt_manifest if hasattr(self.project, "dbt_manifest") else None):
            if path is None:
                continue
            try:
                found = json.loads(Path(path).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if isinstance(found, dict) and "nodes" in found:
                return found
        return {}

    @staticmethod
    def _node(unique_id: str, dbt: dict) -> dict | None:
        for group, kind in (("nodes", None), ("sources", "source")):
            item = (dbt.get(group) or {}).get(unique_id)
            if isinstance(item, dict):
                name = item.get("name") if kind != "source" else f"{item.get('source_name')}.{item.get('name')}"
                return {"uniqueId": unique_id, "name": name, "resourceType": kind or item.get("resource_type")}
        return None

    def saved_queries(self) -> list[dict]:
        found = []
        for query in getattr(self._manifest(), "saved_queries", None) or []:
            params = query.query_params
            group_by = []
            for item in params.group_by or []:
                text = str(item).strip()
                match = re.fullmatch(r"\{\{\s*TimeDimension\('([^']+)',\s*'([^']+)'\)\s*\}\}", text)
                if match:
                    group_by.append({"name": match.group(1), "grain": match.group(2).upper()})
                    continue
                match = re.fullmatch(r"\{\{\s*(?:Dimension|Entity)\('([^']+)'\)\s*\}\}", text)
                group_by.append({"name": match.group(1) if match else text, "grain": None})
            found.append({"name": query.name, "label": query.label, "description": query.description,
                          "queryParams": {"metrics": [{"name": m} for m in params.metrics or []], "groupBy": group_by,
                                          "where": _filter(params.where), "limit": getattr(params, "limit", None)}})
        return found

    # ---- running queries ----------------------------------------------------------

    def _request(self, arguments: Mapping) -> Any:
        from metricflow.engine.metricflow_engine import MetricFlowQueryRequest

        order = arguments.get("orderBy") or arguments.get("order") or []
        names = []
        for item in order:
            target = item.get("metric") or item.get("groupBy") or {}
            name = target.get("name")
            if target.get("grain"):
                name = f"{name}__{str(target['grain']).lower()}"
            names.append(("-" if item.get("descending") else "") + str(name))
        group_by = [f"{g['name']}__{str(g['grain']).lower()}" if g.get("grain") else g["name"]
                    for g in arguments.get("groupBy") or []]
        return MetricFlowQueryRequest.create(
            saved_query_name=arguments.get("savedQuery"),
            metric_names=[m["name"] for m in arguments.get("metrics") or []] or ([] if not arguments.get("savedQuery") else None),
            group_by_names=group_by or None,
            where_constraints=[w["sql"] for w in arguments.get("where") or []] or None,
            order_by_names=names or None,
            limit=arguments.get("limit"),
        )

    def compile(self, arguments: Mapping) -> str:
        with self.engine._compiling:
            return self.engine._mf.explain(self._request(arguments)).sql_statement.sql

    def execute(self, arguments: Mapping) -> dict:
        """Runs a createQuery: {"columns", "rows", "types", "sql"}."""
        sql = self.compile(arguments)
        metrics = [m["name"] for m in arguments.get("metrics") or []]
        frame = self.engine.warehouse.run(sql, metrics)
        table = json.loads(frame.to_json(orient="table", date_format="iso", index=False, double_precision=15))
        fields = [f for f in table["schema"]["fields"] if f["name"] != "index"]
        if self.upper_columns:
            for item in fields:
                item["name"] = item["name"].upper()
            rows = [{k.upper(): v for k, v in row.items()} for row in table["data"]]
        else:
            rows = table["data"]
        for item in fields:  # pandas calls string columns "any"; dbt says string
            if item.get("type") == "any":
                item["type"] = "string"
        return {"fields": fields, "rows": rows, "sql": sql}


def _grains_from(base: str, grains) -> list[str]:
    grains = list(grains)
    start = grains.index(base) if base in grains else 0
    return [g.upper() for g in grains[start:]]


def _filter(value: Any) -> dict | None:
    filters = [f.where_sql_template for f in getattr(value, "where_filters", None) or []]
    return {"whereFilters": [{"whereSqlTemplate": f} for f in filters]} if filters else None


def _ref(ref: Any) -> dict | None:
    if ref is None:
        return None
    window = getattr(ref, "offset_window", None)
    return {"name": ref.name, "alias": getattr(ref, "alias", None), "filter": _filter(getattr(ref, "filter", None)),
            "offsetWindow": {"count": window.count, "granularity": _upper(window.granularity)} if window else None,
            "offsetToGrain": _upper(ref.offset_to_grain) if getattr(ref, "offset_to_grain", None) else None}


def _type_params(params: Any) -> dict:
    cumulative = getattr(params, "cumulative_type_params", None)
    window = (cumulative.window if cumulative else None) or params.window
    to_date = (cumulative.grain_to_date if cumulative else None) or params.grain_to_date
    found = {"expr": params.expr, "grainToDate": _upper(to_date) if to_date else None,
             "window": {"count": window.count, "granularity": _upper(window.granularity)} if window else None,
             "measure": _ref(params.measure), "numerator": _ref(params.numerator),
             "denominator": _ref(params.denominator), "metrics": [_ref(m) for m in params.metrics or []]}
    if cumulative is not None and getattr(cumulative, "metric", None) is not None:
        found["cumulativeTypeParams"] = {"metric": _ref(cumulative.metric),
                                         "window": found["window"], "grainToDate": found["grainToDate"]}
    return found


# ---- the API ---------------------------------------------------------------------------------------------------

INTROSPECTION = {
    "Query": {"fields": [{"name": n} for n in ("environmentInfo", "metricsPaginated", "savedQueriesPaginated",
                                                "query", "dimensionsPaginated")]},
    "Metric": {"fields": [{"name": n} for n in ("name", "label", "description", "type", "queryableGranularities",
                                                 "queryableTimeGranularities", "requiresMetricTime", "dimensions",
                                                 "entities", "measures", "filter", "typeParams", "config")]},
    "Dimension": {"fields": [{"name": n} for n in ("name", "qualifiedName", "type", "label", "description",
                                                    "queryableGranularities", "queryableTimeGranularities")]},
    "Mutation": {"fields": [
        {"name": "createQuery", "args": [{"name": n} for n in ("environmentId", "metrics", "groupBy", "where",
                                                                 "orderBy", "limit", "savedQuery")]},
        {"name": "compileSql", "args": [{"name": n} for n in ("environmentId", "metrics", "groupBy", "where",
                                                                "orderBy", "limit", "savedQuery")]}]},
    "QueryResult": {"fields": [{"name": "jsonResult", "args": [{"name": "orient"}, {"name": "encoded"}]}]},
    "GroupByInput": {"inputFields": [{"name": "name", "type": {"kind": "NON_NULL", "name": None,
                                                               "ofType": {"kind": "SCALAR", "name": "String"}}},
                                     {"name": "grain", "type": {"kind": "ENUM", "name": "TimeGranularity",
                                                                "ofType": None}}]},
}


class _Answer(Exception):
    def __init__(self, status: int, body: dict, headers: dict | None = None):
        self.status, self.body, self.headers = status, body, headers or {}


def _error(message: str) -> dict:
    return {"data": None, "errors": [{"message": message}]}


def _page(items: list, page: int, size: int) -> dict:
    size = max(1, min(int(size or 100), 500))
    total = max(1, -(-len(items) // size))
    start = (max(1, int(page or 1)) - 1) * size
    return {"items": items[start:start + size], "pageNum": page, "pageSize": size, "totalItems": len(items),
            "totalPages": total}


class Api:
    """The two GraphQL endpoints."""

    def __init__(self, fake: FakeDbtCloud):
        self.fake = fake

    def _authorize(self, headers: Mapping[str, str], discovery: bool) -> None:
        fake = self.fake
        if fake._failing("401"):
            raise _Answer(401, {"errors": [{"message": "Unauthorized"}]})
        if fake._failing("403"):
            raise _Answer(403, {"errors": [{"message": "Forbidden"}]})
        if discovery and fake._failing("discovery_403"):
            raise _Answer(403, {"errors": [{"message": "Forbidden: this token can't read metadata"}]})
        if headers.get("authorization") != f"Bearer {fake.token}":
            raise _Answer(401, {"errors": [{"message": "Unauthorized"}]})
        if fake._failing("429"):
            raise _Answer(429, {"errors": [{"message": "Too many requests"}]}, {"Retry-After": "0"})
        if fake._failing("500"):
            raise _Answer(500, {"errors": [{"message": "Internal server error"}]})

    def _environment(self, arguments: Mapping, key: str = "environmentId") -> None:
        found = arguments.get(key)
        if found is None or int(found) != self.fake.environment_id:
            raise _Answer(200, _error(f"No environment found with id {found}: the environment doesn't exist or its "
                                      "Semantic Layer isn't set up."))

    def answer(self, body: Mapping, headers: Mapping[str, str], discovery: bool) -> tuple[int, dict, dict]:
        try:
            self._authorize(headers, discovery)
            try:
                kind, fields = parse(str(body.get("query") or ""), body.get("variables"))
            except GraphQLError as error:
                raise _Answer(400, _error(str(error))) from None
            data = {}
            for item in fields:
                self.fake.log.append({"operation": item.name, "arguments": item.arguments, "discovery": discovery})
                data[item.alias] = (self._discovery if discovery else self._semantic_layer)(kind, item)
            return 200, {"data": data}, {}
        except _Answer as answer:
            return answer.status, answer.body, answer.headers

    def _semantic_layer(self, kind: str, item: Field) -> Any:
        fake, arguments = self.fake, item.arguments
        if item.name == "__type":
            return INTROSPECTION.get(arguments.get("name"))
        if kind == "query" and item.name == "environmentInfo":
            self._environment(arguments)
            return {"dialect": fake.dialect}
        if kind == "query" and item.name == "metricsPaginated":
            self._environment(arguments)
            return _page(fake.metrics(), arguments.get("pageNum") or 1, arguments.get("pageSize") or 100)
        if kind == "query" and item.name == "savedQueriesPaginated":
            self._environment(arguments)
            return _page(fake.saved_queries(), arguments.get("pageNum") or 1, arguments.get("pageSize") or 100)
        if kind == "mutation" and item.name == "createQuery":
            self._environment(arguments)
            query_id = uuid.uuid4().hex
            failed = fake._failing("FAILED")
            with fake._lock:
                fake._queries[query_id] = {"arguments": dict(arguments), "polls": 0, "result": None,
                                           "failed": failed}
            return {"queryId": query_id}
        if kind == "query" and item.name == "query":
            self._environment(arguments)
            return self._poll(str(arguments.get("queryId")), int(arguments.get("pageNum") or 1),
                              self._json_arguments(item))
        if kind == "mutation" and item.name == "compileSql":
            self._environment(arguments)
            try:
                return {"sql": fake.compile(arguments)}
            except Exception as error:  # noqa: BLE001 - MetricFlow's message, as dbt Cloud would give it
                raise _Answer(200, _error(" ".join(str(error).split())[:2000])) from None
        raise _Answer(200, _error(f"Cannot query field '{item.name}' on type '{kind.title()}'."))

    @staticmethod
    def _json_arguments(item: Field) -> dict:
        for child in item.selections:
            if child.name == "jsonResult":
                return child.arguments
        return {}

    def _poll(self, query_id: str, page: int, json_arguments: Mapping) -> dict:
        fake = self.fake
        with fake._lock:
            entry = fake._queries.get(query_id)
        if entry is None:
            raise _Answer(200, _error(f"No query with id {query_id}."))
        if fake._failing("slow"):
            return {"queryId": query_id, "status": "RUNNING", "error": None, "sql": None, "totalPages": None,
                    "jsonResult": None}
        with fake._lock:
            polls = entry["polls"]
            entry["polls"] += 1
        status = fake.statuses[min(polls, len(fake.statuses) - 1)]
        if status != "SUCCESSFUL":
            return {"queryId": query_id, "status": status, "error": None, "sql": None, "totalPages": None,
                    "jsonResult": None}
        if entry["failed"]:
            return {"queryId": query_id, "status": "FAILED", "error": "Database error: the warehouse ran out of patience.",
                    "sql": None, "totalPages": None, "jsonResult": None}
        if entry["result"] is None:
            try:
                entry["result"] = fake.execute(entry["arguments"])
            except Exception as error:  # noqa: BLE001 - a query MetricFlow refuses fails as dbt Cloud's would
                entry["failed"] = True
                return {"queryId": query_id, "status": "FAILED", "error": " ".join(str(error).split())[:2000],
                        "sql": None, "totalPages": None, "jsonResult": None}
        result = entry["result"]
        total = max(1, -(-len(result["rows"]) // PAGE_ROWS))
        rows = result["rows"][(page - 1) * PAGE_ROWS:page * PAGE_ROWS]
        table = {"schema": {"fields": result["fields"], "pandas_version": "1.4.0"}, "data": rows}
        value: Any = table
        if json_arguments.get("encoded") is not False:
            value = base64.b64encode(json.dumps(table).encode("utf-8")).decode("ascii")
        return {"queryId": query_id, "status": "SUCCESSFUL", "error": None, "sql": result["sql"],
                "totalPages": total, "jsonResult": value}

    def _discovery(self, kind: str, item: Field) -> Any:
        fake = self.fake
        if fake._failing("discovery_error"):
            raise _Answer(200, _error("Cannot query field 'semanticModels' on type 'EnvironmentDefinition'."))
        if item.name != "environment":
            raise _Answer(200, _error(f"Cannot query field '{item.name}' on type 'Query'."))
        self._environment(item.arguments, "id")
        found: dict = {}
        for part in item.selections:
            for child in part.selections:
                items = fake.semantic_models() if child.name == "semanticModels" else \
                    fake.models() if child.name == "models" else None
                if items is None:
                    raise _Answer(200, _error(f"Cannot query field '{child.name}' on type '{part.name}'."))
                first = max(1, min(int(child.arguments.get("first") or 500), 500))
                start = int(child.arguments.get("after") or 0)
                page = items[start:start + first]
                found.setdefault(part.alias, {})[child.alias] = {
                    "edges": [{"node": node} for node in page],
                    "pageInfo": {"hasNextPage": start + first < len(items),
                                 "endCursor": str(start + first) if start + first < len(items) else None}}
        return found


def app(fake: FakeDbtCloud):
    """The Starlette app of a fake."""
    from starlette.applications import Starlette
    from starlette.requests import Request
    from starlette.responses import JSONResponse
    from starlette.routing import Route

    api = Api(fake)

    async def endpoint(request: Request, discovery: bool) -> JSONResponse:
        try:
            body = json.loads((await request.body()).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            return JSONResponse(_error("Body must be JSON."), status_code=400)
        if not isinstance(body, dict):
            return JSONResponse(_error("Body must be a JSON object."), status_code=400)
        headers = {k.lower(): v for k, v in request.headers.items()}
        from starlette.concurrency import run_in_threadpool

        status, answer, extra = await run_in_threadpool(api.answer, body, headers, discovery)
        return JSONResponse(answer, status_code=status, headers=extra)

    async def semantic_layer(request: Request) -> JSONResponse:
        return await endpoint(request, False)

    async def discovery(request: Request) -> JSONResponse:
        return await endpoint(request, True)

    return Starlette(routes=[Route("/api/graphql", semantic_layer, methods=["POST"]),
                             Route("/graphql", discovery, methods=["POST"])])


@dataclass
class Server:
    """A running fake: its settings, the fake itself, and its address."""

    fake: FakeDbtCloud
    port: int
    settings: DbtCloudSettings

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"


@contextmanager
def serve(project: Project, *, port: int, environment_id: int = 123456, token: str = "fake-token",
          dialect: str = "DUCKDB", statuses: tuple[str, ...] = DEFAULT_STATUSES, upper_columns: bool = True,
          target: str | None = None, include_predicted: bool = False) -> Iterator[Server]:
    """Runs the fake on 127.0.0.1:`port` in a thread, for as long as the block runs."""
    import uvicorn

    from ..targets import DbtCloudSettings

    fake = FakeDbtCloud(project, environment_id=environment_id, token=token, dialect=dialect, statuses=statuses,
                        upper_columns=upper_columns, target=target, include_predicted=include_predicted)
    config = uvicorn.Config(app(fake), host="127.0.0.1", port=int(port), log_level="error", lifespan="off",
                            access_log=False)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, name="ml-fake-dbt-cloud", daemon=True)
    thread.start()
    started = time.monotonic()
    while not server.started:
        if not thread.is_alive() or time.monotonic() - started > 20:
            server.should_exit = True
            raise RuntimeError(f"The fake dbt Cloud server didn't start on 127.0.0.1:{port}.")
        time.sleep(0.02)
    host = f"127.0.0.1:{int(port)}"
    settings = DbtCloudSettings(host=host, environment_id=int(environment_id), token=token, discovery_host=host,
                                scheme="http")
    try:
        yield Server(fake, int(port), settings)
    finally:
        server.should_exit = True
        thread.join(10)
        fake.workspace.close()


# ---- helpers for tests and demos -----------------------------------------------------------------------------

TEMPLATE = Path(__file__).resolve().parent.parent / "template_dbt_cloud"


def free_port() -> int:
    """A free port on 127.0.0.1."""
    import socket

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def new_project(root: Path, zone: str = "UTC") -> Project:
    """A dbt Cloud project from ml's template_dbt_cloud/, as `ml setup NAME
    --dbt-cloud` makes one (scaffold.py's renames and names)."""
    import shutil

    from .. import scaffold
    from ..project import load_project

    root = Path(root)
    shutil.copytree(TEMPLATE, root, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    for stored, real in scaffold.RENAMES.items():
        if (root / stored).exists():
            (root / stored).rename(root / real)
    for name in scaffold.NAMED_FILES:
        path = root / name
        project_name = json.dumps(root.name) if name == "ml.yml" else root.name
        text = path.read_text(encoding="utf-8").replace("__NAME__", project_name).replace("__TIMEZONE__", zone)
        path.write_text(text, encoding="utf-8", newline="\n")
    return load_project(root)


def synced(project: Project, server: Server, **options: Any):
    """`ml dbt-cloud sync` of the project's dbt Cloud target against a running
    fake: (what sync returned, the lines it printed)."""
    from .client import Client
    from .sync import sync

    lines: list[str] = []
    target = options.pop("target", None) or project.target()
    client = Client(server.settings, local=True)
    try:
        return sync(project, target, client=client, say=lines.append, **options), lines
    finally:
        client.close()


def workspace(project: Project, server: Server):
    """The project's workspace on the fake: what Workspace.for_project builds when
    DBT_CLOUD_* point at it."""
    from ..workspace import FileStore, Workspace

    target = project.target()
    try:
        label = project.dashboards.relative_to(project.root).as_posix()
    except ValueError:
        label = project.dashboards.as_posix()
    found = Workspace(target.snapshot, None, FileStore(project.dashboards, label), project.name,
                      timezone=project.zone(), kind="dbt_cloud", credentials=server.settings, calendar=project.calendar)
    found._build_info_file = target.folder / "sync.json"
    return found


def main(argv: list[str] | None = None) -> int:
    """`python -m metric_layer.dbtcloud.fake PROJECT [--port N] [--environment-id N] [--token T]`."""
    import argparse

    from ..project import load_project

    parser = argparse.ArgumentParser(prog="python -m metric_layer.dbtcloud.fake",
                                     description="A fake dbt Cloud Semantic Layer on 127.0.0.1, answering from a "
                                                 "built ml project.")
    parser.add_argument("project", help="a built ml project's folder")
    parser.add_argument("--port", type=int, default=8123)
    parser.add_argument("--environment-id", type=int, default=123456)
    parser.add_argument("--token", default="fake-token")
    parser.add_argument("--target", default=None)
    args = parser.parse_args(argv)
    project = load_project(Path(args.project))
    with serve(project, port=args.port, environment_id=args.environment_id, token=args.token,
               target=args.target) as server:
        print(f"\n  Fake dbt Cloud on {server.url} (environment {args.environment_id}), answering from {project.name}.")
        print("  Point a project at it:")
        print(f"    export DBT_CLOUD_HOST=127.0.0.1:{server.port} DBT_CLOUD_ENVIRONMENT_ID={args.environment_id} "
              f"DBT_CLOUD_TOKEN={args.token} DBT_CLOUD_ALLOW_LOCAL=true")
        print("\n  Ctrl+C stops.\n", flush=True)
        try:
            while True:
                time.sleep(3600)
        except KeyboardInterrupt:
            print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
