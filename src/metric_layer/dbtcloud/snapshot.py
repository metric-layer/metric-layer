"""sl_snapshot.json: what `ml dbt-cloud sync` fetched from dbt Cloud's Semantic
Layer (contract Part 12, NEW-1.4), and what the dbt Cloud engine serves from.

Format 1. Dimensions are stored once; metrics list their names:

    {"format": 1, "synced_at": "2026-12-19T06:02:11+00:00", "ml_version": "0.2.0",
     "host": "semantic-layer.cloud.getdbt.com", "environment_id": 123456, "dialect": "SNOWFLAKE",
     "metrics": [{"name": "cpa", "label": "Cost per acquisition", "description": "…", "type": "RATIO",
                  "grains": ["DAY", "WEEK", …], "dimensions": ["brand__name", "metric_time"],
                  "entities": ["brand", "fact"], "row_entities": ["fact"], "semantic_models": ["marketing"],
                  "filter": null, "agg": null, "requires_metric_time": false,
                  "type_params": {"numerator": "spend", "denominator": "gross_adds", "expr": null, "window": null,
                                  "grain_to_date": null, "metrics": [], "measure": null, "inputs": [{…}]},
                  "meta": {"format": "currency", "decimals": 2}}],
     "dimensions": {"brand__name": {"label": "Brand", "type": "CATEGORICAL", "grains": []}, …},
     "entities": {"brand": {"type": "PRIMARY", "dimension_like": true}, …},
     "saved_queries": [{"name", "label", "description", "metrics", "group_by": [{"name", "grain"}], "where",
                        "order_by", "limit"}],
     "semantic_models": [{"name", "description", "entities": [{"name", "type"}], "measures": [{"name", "agg",
                          "expr"}], "dimensions": [{"name", "type"}]}],
     "api": {"order": "orderBy"},
     "skipped": [{"kind": "metric", "name": "Total Revenue", "reason": "…"}],
     "counts": {"metrics", "dimensions", "entities", "measures", "semantic_models", "saved_queries"}}

Beyond the contract's sample: `row_entities` (the entities dbt Cloud lists as
PRIMARY for the metric: grouping by one gives single rows, so lists for people
leave them out, as the local engine does), `inputs` (a ratio's, derived's or
cumulative's input metrics with their own filters and offsets), `agg` and
`requires_metric_time`, and `api` (the argument names the sync found, V-CS1).

Everything here came from dbt Cloud, so it is untrusted (NEW-1.8): names must
match DIMENSION_NAME (others are skipped and listed), labels are cut to 200
characters and descriptions to 2,000, and the file is checked again when read.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable, Mapping

from ..files import ProjectError
from ..planner import is_name

FORMAT = 1
FILE = "sl_snapshot.json"
MAX_FILE = 32 * 1024 * 1024  # bundle.py's MAX_METRICS_FILE
MAX_LABEL = 200
MAX_DESCRIPTION = 2_000
MAX_META = 64 * 1024  # a metric's meta, as JSON
MAX_ITEMS = 10_000  # metrics, dimensions, entities, saved queries, semantic models (engine.MAX_MANIFEST_ITEMS)
METRIC_TYPES = ("SIMPLE", "RATIO", "DERIVED", "CUMULATIVE", "CONVERSION")
DIMENSION_TYPES = ("CATEGORICAL", "TIME")
ENTITY_TYPES = ("PRIMARY", "UNIQUE", "FOREIGN", "NATURAL")
# dbt's TimeGranularity, finest first. ml shows the ones ranges.GRAINS has.
DBT_GRAINS = ("NANOSECOND", "MICROSECOND", "MILLISECOND", "SECOND", "MINUTE", "HOUR", "DAY", "WEEK", "MONTH",
              "QUARTER", "YEAR")
NAME_REASON = "names must be lowercase letters, digits and _"
METRIC_TIME = "metric_time"


def ml_grains(grains: Iterable[object]) -> list[str]:
    """dbt's grain names as ml's ("DAY" -> "day"), finest first, keeping only those
    ml shows (ranges.GRAINS: custom grains such as fiscal_quarter are left out)."""
    from ..ranges import GRAINS

    found = {str(g).lower() for g in grains or () if isinstance(g, str)}
    return [g for g in GRAINS if g in found]


def _list(value: object) -> list:
    """A list from dbt Cloud's answer or the file, or [] for anything else."""
    return value if isinstance(value, list) else []


def _text(value: object, limit: int) -> str:
    return str(value)[:limit] if isinstance(value, str) else ""


def _upper(value: object) -> str:
    return str(value).upper() if isinstance(value, str) else ""


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _templates(value: object) -> list[str]:
    """A filter as dbt gives it ({"whereFilters": [{"whereSqlTemplate": "…"}]}, or
    already a list of templates) as its templates."""
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, Mapping):
        value = value.get("whereFilters") or value.get("where_filters") or []
    found = []
    for item in value if isinstance(value, list) else []:
        text = item.get("whereSqlTemplate") or item.get("where_sql_template") if isinstance(item, Mapping) else item
        if isinstance(text, str) and text:
            found.append(text)
    return found


def _ref(value: object) -> dict | None:
    """An input metric or measure: {"name", "filter", "alias", "offset_window", "offset_to_grain"}."""
    if isinstance(value, str):
        value = {"name": value}
    if not isinstance(value, Mapping) or not isinstance(value.get("name"), str):
        return None
    window = value.get("offsetWindow") or value.get("offset_window")
    return {"name": value["name"], "filter": _templates(value.get("filter")), "alias": value.get("alias")
            if isinstance(value.get("alias"), str) else None,
            "offset_window": _window(window), "offset_to_grain": _grain_word(value.get("offsetToGrain")
                                                                              or value.get("offset_to_grain"))}


def _window(value: object) -> dict | None:
    if not isinstance(value, Mapping):
        return None
    count = _int(value.get("count"))
    grain = _grain_word(value.get("granularity"))
    return {"count": count, "granularity": grain} if count is not None and grain else None


def _agg(value: object) -> str | None:
    """An aggregation's name (sum, count_distinct), or None for anything else."""
    text = str(value).lower() if isinstance(value, str) else ""
    return text if is_name(text) and len(text) <= 40 else None


def _grain_word(value: object) -> str | None:
    return str(value).lower()[:40] if isinstance(value, str) and value else None


# ---- reading -----------------------------------------------------------------------------------------


@dataclass
class Snapshot:
    """A checked sl_snapshot.json, with the lookups the engine needs."""

    data: dict
    path: Path | None = None
    metrics: dict[str, dict] = field(init=False)
    dimensions: dict[str, dict] = field(init=False)
    entities: dict[str, dict] = field(init=False)

    def __post_init__(self) -> None:
        self.metrics = {m["name"]: m for m in self.data["metrics"]}
        self.dimensions = dict(self.data["dimensions"])
        self.entities = dict(self.data["entities"])

    @property
    def dialect(self) -> str:
        return str(self.data.get("dialect") or "")

    @property
    def host(self) -> str:
        return str(self.data.get("host") or "")

    @property
    def environment_id(self) -> int | None:
        return _int(self.data.get("environment_id"))

    @property
    def saved_queries(self) -> list[dict]:
        return list(self.data.get("saved_queries") or [])

    @property
    def semantic_models(self) -> list[dict]:
        return list(self.data.get("semantic_models") or [])

    @property
    def api(self) -> dict:
        found = self.data.get("api")
        return dict(found) if isinstance(found, dict) else {}

    @property
    def counts(self) -> dict:
        return dict(self.data.get("counts") or {})


def load(path: Path) -> Snapshot:
    """The snapshot at `path`, checked. A missing file says to sync."""
    path = Path(path)
    try:
        size = path.stat().st_size
    except OSError:
        raise ProjectError("Nothing synced yet. Run ml dbt-cloud sync first.") from None
    if size > MAX_FILE:
        raise ProjectError(f"{FILE} is {size:,} bytes; ml serves at most {MAX_FILE:,}. Run ml dbt-cloud sync again.")
    try:
        data = json.loads(path.read_bytes().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        raise ProjectError(f"{FILE} can't be read. Run ml dbt-cloud sync again.") from None
    return Snapshot(checked(data), path)


def checked(data: object) -> dict:
    """The snapshot's data with anything a sync wouldn't have written left out:
    names that aren't names, unknown types, overlong text. The wrong format or
    shape raises, saying to sync again."""
    if not isinstance(data, dict):
        raise ProjectError(f"{FILE} can't be read. Run ml dbt-cloud sync again.")
    found = data.get("format")
    if type(found) is not int or found != FORMAT:
        shown = found if type(found) is int else 0
        raise ProjectError(f"{FILE} is format {shown}; this ml reads format {FORMAT}. Run ml dbt-cloud sync again.")
    for key, kind in (("metrics", list), ("dimensions", dict), ("entities", dict)):
        if not isinstance(data.get(key), kind):
            raise ProjectError(f"{FILE} can't be read ({key}). Run ml dbt-cloud sync again.")
        if len(data[key]) > MAX_ITEMS:
            raise ProjectError(f"{FILE} has {len(data[key]):,} {key}; ml serves at most {MAX_ITEMS:,}.")
    dimensions = {name: _checked_dimension(entry) for name, entry in data["dimensions"].items()
                  if is_name(name) and isinstance(entry, dict)}
    entities = {name: _checked_entity(entry) for name, entry in data["entities"].items()
                if is_name(name) and "__" not in name and isinstance(entry, dict)}
    metrics, seen = [], set()
    for entry in data["metrics"]:
        if not isinstance(entry, dict) or not is_name(entry.get("name")) or entry["name"] in seen:
            continue
        seen.add(entry["name"])
        metrics.append(_checked_metric(entry, dimensions, entities))
    out = dict(data)
    out.update(metrics=metrics, dimensions=dimensions, entities=entities,
               saved_queries=[q for q in (_checked_saved_query(q) for q in _list(data.get("saved_queries")) if
                                          isinstance(q, dict)) if q is not None][:MAX_ITEMS],
               semantic_models=[m for m in (_checked_model(m) for m in _list(data.get("semantic_models")) if
                                            isinstance(m, dict)) if m is not None][:MAX_ITEMS])
    return out


def _checked_dimension(entry: dict) -> dict:
    kind = _upper(entry.get("type"))
    return {"label": _text(entry.get("label"), MAX_LABEL), "type": kind if kind in DIMENSION_TYPES else "CATEGORICAL",
            "grains": [g for g in _list(entry.get("grains")) if isinstance(g, str)][:len(DBT_GRAINS) + 20],
            "description": _text(entry.get("description"), MAX_DESCRIPTION)}


def _checked_entity(entry: dict) -> dict:
    kind = _upper(entry.get("type"))
    return {"type": kind if kind in ENTITY_TYPES else "FOREIGN", "dimension_like": entry.get("dimension_like") is True,
            "label": _text(entry.get("label"), MAX_LABEL)}


def _names(values: object, known: Mapping | None = None) -> list[str]:
    found = []
    for value in values if isinstance(values, list) else []:
        if is_name(value) and value not in found and (known is None or value in known):
            found.append(value)
    return found


def _checked_metric(entry: dict, dimensions: Mapping, entities: Mapping) -> dict:
    kind = _upper(entry.get("type"))
    params = entry.get("type_params") if isinstance(entry.get("type_params"), dict) else {}
    meta = entry.get("meta") if isinstance(entry.get("meta"), dict) else {}
    if len(json.dumps(meta, default=str)) > MAX_META:
        meta = {}
    entity_names = _names(entry.get("entities"), entities)
    return {
        "name": entry["name"],
        "label": _text(entry.get("label"), MAX_LABEL) or entry["name"],
        "description": _text(entry.get("description"), MAX_DESCRIPTION),
        "type": kind if kind in METRIC_TYPES else "SIMPLE",
        "grains": [g for g in _list(entry.get("grains")) if isinstance(g, str)][:len(DBT_GRAINS) + 20],
        "dimensions": _names(entry.get("dimensions"), dimensions),
        "entities": entity_names,
        "row_entities": [e for e in _names(entry.get("row_entities")) if e in entity_names],
        "semantic_models": _names(entry.get("semantic_models")),
        "filter": " and ".join(_templates(entry.get("filter"))) or None,
        "agg": _agg(entry.get("agg")),
        "requires_metric_time": entry.get("requires_metric_time") is True,
        "type_params": _checked_params(params),
        "meta": meta,
    }


def _checked_params(params: dict) -> dict:
    inputs = [ref for ref in (_ref(item) for item in _list(params.get("inputs"))) if ref and is_name(ref["name"])]
    return {
        "numerator": params.get("numerator") if is_name(params.get("numerator")) else None,
        "denominator": params.get("denominator") if is_name(params.get("denominator")) else None,
        "expr": _text(params.get("expr"), MAX_DESCRIPTION) or None,
        "window": _window(params.get("window")),
        "grain_to_date": _grain_word(params.get("grain_to_date")),
        "metrics": _names([m.get("name") if isinstance(m, dict) else m for m in _list(params.get("metrics"))]),
        "measure": params.get("measure") if is_name(params.get("measure")) else None,
        "inputs": inputs,
    }


def _checked_saved_query(entry: dict) -> dict | None:
    if not is_name(entry.get("name")):
        return None
    group_by = []
    for item in _list(entry.get("group_by")):
        if isinstance(item, dict) and is_name(item.get("name")):
            grain = item.get("grain")
            group_by.append({"name": item["name"], "grain": grain.upper()[:40] if isinstance(grain, str) else None})
    limit = _int(entry.get("limit"))
    return {"name": entry["name"], "label": _text(entry.get("label"), MAX_LABEL) or None,
            "description": _text(entry.get("description"), MAX_DESCRIPTION) or None,
            "metrics": _names(entry.get("metrics")), "group_by": group_by,
            "where": [w for w in _list(entry.get("where")) if isinstance(w, str)],
            "order_by": [o for o in _list(entry.get("order_by")) if isinstance(o, str)],
            "limit": limit if limit is not None and limit >= 0 else None}


def _checked_model(entry: dict) -> dict | None:
    if not is_name(entry.get("name")):
        return None

    def named(items: object, kinds: tuple[str, ...] | None = None) -> list[dict]:
        found = []
        for item in items if isinstance(items, list) else []:
            if isinstance(item, dict) and is_name(item.get("name")):
                kind = _upper(item.get("type"))
                found.append({"name": item["name"], "type": kind if kinds is None or kind in kinds else None})
        return found

    measures = []
    for item in _list(entry.get("measures")):
        if isinstance(item, dict) and is_name(item.get("name")):
            measures.append({"name": item["name"], "agg": _agg(item.get("agg")),
                             "expr": _text(item.get("expr"), MAX_DESCRIPTION) or None})
    return {"name": entry["name"], "description": _text(entry.get("description"), MAX_DESCRIPTION),
            "entities": named(entry.get("entities"), ENTITY_TYPES), "measures": measures,
            "dimensions": named(entry.get("dimensions"), DIMENSION_TYPES)}


# ---- building it from dbt Cloud's answers -----------------------------------------------------------


@dataclass
class Built:
    """A snapshot being made by a sync, with the lines it skipped."""

    data: dict
    notes: list[str]


def from_api(*, host: str, environment_id: int, dialect: str, metrics: list[dict], saved_queries: list[dict],
             semantic_models: list[dict] | None, synced_at: str, ml_version: str, api: Mapping | None = None) -> Built:
    """The snapshot of dbt Cloud's answers: metrics (metricsPaginated's items, with
    their dimensions and entities), saved queries and, from the Discovery API,
    semantic models (None when lineage was skipped). Bad names are skipped and
    listed; labels and descriptions are cut."""
    skipped: list[dict] = []
    notes: list[str] = []

    def skip(kind: str, name: object, reason: str) -> None:
        shown = str(name)[:80] if name is not None else "(no name)"
        if any(s["kind"] == kind and s["name"] == shown for s in skipped):
            return
        skipped.append({"kind": kind, "name": shown, "reason": reason})
        notes.append(f"Skipped the {kind} {shown}: {reason}.")

    dimensions: dict[str, dict] = {}
    entities: dict[str, dict] = {}
    out_metrics: list[dict] = []
    for item in _list(metrics):
        if not isinstance(item, Mapping):
            continue
        name = item.get("name")
        if not is_name(name):
            skip("metric", name, NAME_REASON)
            continue
        if any(m["name"] == name for m in out_metrics):
            continue
        own_dimensions, own_entities, rows = [], [], []
        for dim in _list(item.get("dimensions")):
            if not isinstance(dim, Mapping):
                continue
            kind = _upper(dim.get("type"))
            qualified = dim.get("qualifiedName") or dim.get("qualified_name") or dim.get("name")
            if not is_name(qualified):
                skip("dimension", qualified, NAME_REASON)
                continue
            grains = [g.upper()[:40] for g in _list(dim.get("queryableGranularities") or dim.get("queryableTimeGranularities")
                                                    or dim.get("grains")) if isinstance(g, str)]
            known = dimensions.setdefault(qualified, {
                "label": _text(dim.get("label"), MAX_LABEL), "type": kind if kind in DIMENSION_TYPES else "CATEGORICAL",
                "grains": [], "description": _text(dim.get("description"), MAX_DESCRIPTION)})
            if qualified != METRIC_TIME:  # metric_time's grains are each metric's own
                known["grains"] = sorted(set(known["grains"]) | set(grains), key=_grain_order)
            own_dimensions.append(qualified)
        for entity in _list(item.get("entities")):
            if not isinstance(entity, Mapping):
                continue
            entity_name = entity.get("name")
            if not is_name(entity_name) or "__" in entity_name:
                skip("entity", entity_name, NAME_REASON)
                continue
            kind = _upper(entity.get("type"))
            entities.setdefault(entity_name, {"type": kind if kind in ENTITY_TYPES else "FOREIGN",
                                              "dimension_like": False, "label": ""})
            own_entities.append(entity_name)
            if kind == "PRIMARY":
                rows.append(entity_name)
        grains = [g.upper()[:40] for g in _list(item.get("queryableGranularities")
                                                or item.get("queryableTimeGranularities")) if isinstance(g, str)]
        params = item.get("typeParams") if isinstance(item.get("typeParams"), Mapping) else {}
        config = item.get("config") if isinstance(item.get("config"), Mapping) else {}
        meta = config.get("meta") if isinstance(config.get("meta"), Mapping) else {}
        measures = [m for m in _list(item.get("measures")) if isinstance(m, Mapping)]
        kind = _upper(item.get("type"))
        out_metrics.append({
            "name": name,
            "label": _text(item.get("label"), MAX_LABEL) or name,
            "description": _text(item.get("description"), MAX_DESCRIPTION),
            "type": kind if kind in METRIC_TYPES else "SIMPLE",
            "grains": sorted(set(grains), key=_grain_order),
            "dimensions": sorted(dict.fromkeys(own_dimensions)),
            "entities": sorted(dict.fromkeys(own_entities)),
            "row_entities": sorted(dict.fromkeys(rows)),
            "semantic_models": [],
            "filter": " and ".join(_templates(item.get("filter"))) or None,
            "agg": _agg(measures[0].get("agg")) if kind == "SIMPLE" and len(measures) == 1 else None,
            "requires_metric_time": item.get("requiresMetricTime") is True,
            "type_params": _params(kind, params),
            "meta": dict(meta),
            "_measures": [m.get("name") for m in measures if is_name(m.get("name"))],
        })

    models = []
    for model in _list(semantic_models):
        checked_model = _checked_model(_model_from_api(model)) if isinstance(model, Mapping) else None
        if checked_model is None:
            if isinstance(model, Mapping):
                skip("semantic model", model.get("name"), NAME_REASON)
            continue
        models.append(checked_model)
    measure_model = {m["name"]: model["name"] for model in models for m in model["measures"]}
    for model in models:  # 2.4.4: an entity may be a filter when it names a thing (a model of it with no measures)
        if model["measures"]:
            continue
        for entity in model["entities"]:
            if entity["type"] == "PRIMARY" and entity["name"] in entities:
                entities[entity["name"]]["dimension_like"] = True
    for metric in out_metrics:
        measures = metric.pop("_measures")
        if metric["type_params"].get("measure"):
            measures = [metric["type_params"]["measure"], *measures]
        metric["semantic_models"] = sorted({measure_model[m] for m in measures if m in measure_model})
        if metric["agg"] is None and metric["type"] == "SIMPLE":
            aggs = {m["agg"] for model in models for m in model["measures"] if m["name"] in measures and m["agg"]}
            metric["agg"] = aggs.pop() if len(aggs) == 1 else None
    by_name = {m["name"]: m for m in out_metrics}
    for _ in range(len(out_metrics)):  # a ratio's, derived's or cumulative's models are its inputs'
        grew = False
        for metric in out_metrics:
            found = set(metric["semantic_models"])
            for ref in metric["type_params"].get("inputs") or []:
                found |= set(by_name.get(ref["name"], {}).get("semantic_models") or [])
            if found != set(metric["semantic_models"]):
                metric["semantic_models"], grew = sorted(found), True
        if not grew:
            break

    out_saved = []
    for query in _list(saved_queries):
        if not isinstance(query, Mapping):
            continue
        entry = _saved_query_from_api(query)
        if entry is None:
            skip("saved query", query.get("name"), NAME_REASON)
            continue
        out_saved.append(entry)

    measures_count = sum(len(m["measures"]) for m in models) if semantic_models is not None else None
    data = {
        "format": FORMAT,
        "synced_at": synced_at,
        "ml_version": ml_version,
        "host": host,
        "environment_id": environment_id,
        "dialect": _upper(dialect) or None,
        "metrics": sorted(out_metrics, key=lambda m: m["name"]),
        "dimensions": dict(sorted(dimensions.items())),
        "entities": dict(sorted(entities.items())),
        "saved_queries": sorted(out_saved, key=lambda q: q["name"]),
        "semantic_models": sorted(models, key=lambda m: m["name"]),
        "api": dict(api or {}),
        "skipped": skipped,
        "counts": {"metrics": len(out_metrics), "dimensions": len(dimensions), "entities": len(entities),
                   "measures": measures_count, "semantic_models": len(models) if semantic_models is not None else None,
                   "saved_queries": len(out_saved)},
    }
    return Built(checked(data) | {"skipped": skipped, "counts": data["counts"], "api": data["api"]}, notes)


def _grain_order(grain: str) -> tuple[int, str]:
    return (DBT_GRAINS.index(grain) if grain in DBT_GRAINS else len(DBT_GRAINS), grain)


def _params(kind: str, params: Mapping) -> dict:
    """typeParams as the snapshot keeps them, with `inputs` holding each input
    metric with its own filter and offset (the engine's rules read them)."""
    numerator, denominator = _ref(params.get("numerator")), _ref(params.get("denominator"))
    derived = [ref for ref in (_ref(m) for m in _list(params.get("metrics"))) if ref]
    cumulative = params.get("cumulativeTypeParams") if isinstance(params.get("cumulativeTypeParams"), Mapping) else {}
    window = _window(cumulative.get("window")) or _window(params.get("window"))
    to_date = _grain_word(cumulative.get("grainToDate")) or _grain_word(params.get("grainToDate"))
    measure = _ref(params.get("measure"))
    inputs: list[dict] = []
    if kind == "RATIO":
        inputs = [ref for ref in (numerator, denominator) if ref]
    elif kind == "DERIVED":
        inputs = derived
    elif kind == "CUMULATIVE":
        source = _ref(cumulative.get("metric"))
        inputs = [source] if source else []
    return {
        "numerator": numerator["name"] if numerator else None,
        "denominator": denominator["name"] if denominator else None,
        "expr": _text(params.get("expr"), MAX_DESCRIPTION) or None,
        "window": window,
        "grain_to_date": to_date,
        "metrics": [ref["name"] for ref in derived],
        "measure": measure["name"] if measure else None,
        "inputs": inputs,
    }


def _model_from_api(model: Mapping) -> dict:
    """A Discovery API semantic model as the snapshot keeps it."""
    return {"name": model.get("name"), "description": model.get("description"),
            "entities": [e for e in _list(model.get("entities")) if isinstance(e, Mapping)],
            "measures": [{"name": m.get("name"), "agg": m.get("agg"), "expr": m.get("expr")}
                         for m in _list(model.get("measures")) if isinstance(m, Mapping)],
            "dimensions": [d for d in _list(model.get("dimensions")) if isinstance(d, Mapping)]}


def _saved_query_from_api(query: Mapping) -> dict | None:
    """savedQueriesPaginated's item: {"name", "label", "description", "queryParams":
    {"metrics": [{"name"}], "groupBy": [{"name", "grain"}], "where": {"whereFilters": […]},
    "orderBy": […], "limit"}}."""
    if not is_name(query.get("name")):
        return None
    params = query.get("queryParams") if isinstance(query.get("queryParams"), Mapping) else {}
    metrics = [m.get("name") if isinstance(m, Mapping) else m for m in _list(params.get("metrics"))]
    group_by = []
    for item in _list(params.get("groupBy")):
        if isinstance(item, Mapping) and is_name(item.get("name")):
            grain = item.get("grain")
            group_by.append({"name": item["name"], "grain": grain.upper() if isinstance(grain, str) else None})
    order = []
    for item in _list(params.get("orderBy")):
        if isinstance(item, str):
            order.append(item)
        elif isinstance(item, Mapping):
            target = item.get("metric") or item.get("groupBy") or {}
            name = target.get("name") if isinstance(target, Mapping) else None
            if is_name(name):
                order.append(("-" if item.get("descending") else "") + name)
    limit = _int(params.get("limit"))
    return {"name": query["name"], "label": _text(query.get("label"), MAX_LABEL) or None,
            "description": _text(query.get("description"), MAX_DESCRIPTION) or None,
            "metrics": _names(metrics), "group_by": group_by, "where": _templates(params.get("where")),
            "order_by": order, "limit": limit}


# ---- what changed --------------------------------------------------------------------------------------

COMPARED = ("label", "description", "type", "grains", "dimensions", "entities", "filter", "type_params", "meta", "agg")


def diff(old: Snapshot | dict | None, new: dict) -> dict:
    """{"added": […], "removed": […], "changed": […]}: metric names, sorted."""
    before = old.metrics if isinstance(old, Snapshot) else {m["name"]: m for m in (old or {}).get("metrics") or []}
    after = {m["name"]: m for m in new.get("metrics") or []}
    changed = [name for name in sorted(set(before) & set(after))
               if any(before[name].get(key) != after[name].get(key) for key in COMPARED)]
    return {"added": sorted(set(after) - set(before)), "removed": sorted(set(before) - set(after)), "changed": changed}


def write(path: Path, data: dict) -> None:
    """Writes the snapshot (a sync writes it into its building folder first)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


def describe_counts(counts: Mapping[str, Any]) -> str:
    """'214 metrics, 1,032 dimensions, 41 entities'."""
    parts = []
    for key, word in (("metrics", "metric"), ("dimensions", "dimension"), ("entities", "entity")):
        number = counts.get(key)
        if isinstance(number, int):
            plural = word if number == 1 else ("entities" if word == "entity" else f"{word}s")
            parts.append(f"{number:,} {plural}")
    return ", ".join(parts)
