"""The metric catalog: catalog.json, search and describe (contract Part 11, D25;
Part 12's PD5+, 12.3.1 and 12.3.3).

`ml build` writes catalog.json (write, hook 5) from the build's own files: the
semantic manifest, dbt's manifest.json (tags, group, owner, files, models) and,
for each semantic model, one query for the dates its data covers; then two
read-only questions to the warehouse's own tables for the models' column types and
row estimates. `ml dbt-cloud sync` calls write() too, with its engine. Sections
other modules register (register_section) add their own keys.

`load(ws)` reads it, cached per build, or builds one from the semantic manifest
for bundles made before it existed (no tags, group, owner or ranges). `search`
ranks in memory, with no SQL: words are lower case, split on spaces, punctuation
and _, with a plural s dropped; name and label weigh 4, synonyms 3, tags and
group 2, description and semantic model 1, dimensions 0.5; an exact name or
label adds 10; prefixes and small typos count; certified metrics win ties, then
names. Hidden metrics are left out of lists and search but stay queryable.
`describe` is what a metric's page and describe_metric add.

The tools search_metrics and describe_metric register here (D25.5); the featured
set and categories come from curation.py (catalog.yml, Part 12).
"""

from __future__ import annotations

import difflib
import json
import math
import re
import threading
from collections import Counter, OrderedDict
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any

from pydantic import Field

from .files import ProjectError
from .workspace import (
    Workspace,  # at run time: ml dev and the MCP server read the routes' and tools' hints
)

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target

FORMAT = 1
FILE = "catalog.json"
KINDS = ("simple", "ratio", "derived", "cumulative", "conversion")
FORMATS = ("count", "number", "currency", "percent")
OWN_KEYS = frozenset({"format", "metrics", "models"})  # catalog.json's keys that sections can't take


@dataclass(frozen=True)
class Catalog:
    """catalog.json's content (D25.3): metric entries in its camelCase keys, the
    models (D15.3, NEW-14.4), and the keys registered sections wrote."""

    metrics: tuple[dict, ...]
    models: tuple[dict, ...] = ()
    format: int = FORMAT
    source: str = "manifest"  # "file" when read from catalog.json; "manifest" for the fallback
    sections: Mapping[str, Any] = field(default_factory=dict)

    def metric(self, name: str) -> dict | None:
        return _index(self).by_name.get(name)

    def model(self, name: str) -> dict | None:
        return next((m for m in self.models if m.get("name") == name), None)


@dataclass(frozen=True)
class SearchResult:
    total: int
    metrics: tuple[dict, ...]
    facets: dict = field(default_factory=dict)
    next_cursor: str | None = None


# ---- sections other modules add (Part 12, 12.5.3) --------------------------------------------

_SECTIONS: dict[str, Callable[..., Any]] = {}


def register_section(name: str, writer: Callable[..., Any]) -> None:
    """Adds a key to catalog.json at build: writer(project, target, dbt_manifest,
    engine) -> a JSON value (CC5's `sources`). A writer that fails leaves its key
    out and the build goes on; the key is in Catalog.sections when loaded."""
    if not isinstance(name, str) or not re.fullmatch(r"[a-z][A-Za-z0-9_]*", name) or name in OWN_KEYS:
        raise ValueError(f"{name!r} can't be a catalog section's name.")
    _SECTIONS[name] = writer


# ---- writing catalog.json (hook 5) --------------------------------------------------------------


def path(target: Target) -> Path:
    """Where a build's catalog.json lives (the target's data folder)."""
    return target.folder / FILE


def write(project: Project, target: Target, dbt_manifest: dict, engine: Any, into: Path | None = None) -> str | None:
    """Writes catalog.json for this build into target.building, which the build
    moves in with the rest only if every step passes, or into the folder `into`
    names (`ml dbt-cloud sync`, which has no build to move it: NEW-1.4). Returns its
    path. A question the warehouse can't answer (a range, row estimates, column
    types) leaves that field null rather than failing the build. dbt Cloud's engine
    reads sl_snapshot.json, whose metrics this reads as it reads a semantic
    manifest's."""
    semantic = _semantic_manifest(engine, project)
    data = build_catalog(semantic, dbt_manifest or {}, engine, project=project)
    _final_relations(data, target)
    for name, writer in list(_SECTIONS.items()):
        try:
            data[name] = writer(project, target, dbt_manifest, engine)
        except Exception as error:  # noqa: BLE001 - a section never fails the build
            import sys

            print(f"  ! catalog.json's {name} section was left out: {error}", file=sys.stderr)
    out = (Path(into) if into is not None else target.building) / FILE
    out.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(data, ensure_ascii=False, separators=(",", ":"), default=str)
    temporary = out.with_name(out.name + ".writing")
    temporary.write_text(text, encoding="utf-8", newline="\n")
    temporary.replace(out)
    return str(out)


def _final_relations(data: dict, target: Any) -> None:
    """An all-or-nothing Snowflake build (D23) runs dbt in copies of its schemas
    (ML_PROD__ML_B<id>), which the swap renames: models name the schema they will
    be served from."""
    if getattr(target, "type", None) != "snowflake":
        return
    try:
        from .targets import schema_names

        names = schema_names(target)
    except Exception:  # noqa: BLE001 - names that can't be made leave the relations as dbt wrote them
        return

    def final(relation: str) -> str:
        parts = []
        for part in relation.split("."):
            bare = part.strip('"')
            if names.build_id_of(bare):
                part = f'"{names.final(bare)}"' if part.startswith('"') else names.final(bare)
            parts.append(part)
        return ".".join(parts)

    for model in data.get("models") or []:
        if isinstance(model.get("relation"), str):
            model["relation"] = final(model["relation"])


def _semantic_manifest(engine: Any, project: Project | None) -> dict:
    for candidate in (getattr(engine, "manifest", None), getattr(project, "dbt_manifest", None)):
        if candidate is None:
            continue
        try:
            found = json.loads(Path(candidate).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(found, dict) and "metrics" in found:
            return found
    return {"metrics": [], "semantic_models": []}


def build_catalog(semantic: dict, dbt_manifest: dict, engine: Any = None, *, project: Any = None,
                  ranges: bool = True, warehouse: bool = True) -> dict:
    """catalog.json's content, from the two manifests and the engine. `ranges`
    and `warehouse` (both on at build) ask the warehouse for data ranges and for
    the models' column types and row estimates."""
    sms = {m.get("name"): m for m in semantic.get("semantic_models") or [] if isinstance(m, dict)}
    defs = {m.get("name"): m for m in semantic.get("metrics") or [] if isinstance(m, dict)}
    dbt_metrics = _dbt_by_name(dbt_manifest, "metrics")
    dbt_sms = _dbt_by_name(dbt_manifest, "semantic_models")
    nodes = dbt_manifest.get("nodes") if isinstance(dbt_manifest.get("nodes"), dict) else {}
    if not nodes:  # an old bundle: the semantic models' own relations stand for the models
        nodes = {f"model.{sm.get('node_relation', {}).get('alias')}": {
            "name": (sm.get("node_relation") or {}).get("alias"), "resource_type": "model",
            "unique_id": f"model.{(sm.get('node_relation') or {}).get('alias')}",
            "relation_name": (sm.get("node_relation") or {}).get("relation_name"),
            "alias": (sm.get("node_relation") or {}).get("alias")} for sm in sms.values()
            if (sm.get("node_relation") or {}).get("alias")}
    groups = {g.get("name"): g for g in (dbt_manifest.get("groups") or {}).values() if isinstance(g, dict)}
    model_of_sm = {name: _model_of(name, sm, dbt_sms.get(name), nodes) for name, sm in sms.items()}
    infos = getattr(engine, "metrics", None) or {}

    leaves = {name: _leaves(name, defs) for name in defs}
    measures = {m.get("name"): sm_name for sm_name, sm in sms.items() for m in sm.get("measures") or []}
    sm_of_metric = {name: _semantic_model_of(name, defs, leaves, measures) for name in defs}
    model_ranges = _model_ranges(engine, defs, sm_of_metric) if ranges and engine is not None else {}
    made_by = _made_by(nodes, dbt_manifest, project)

    metrics = []
    for name, definition in defs.items():
        info = infos.get(name)
        dbt = dbt_metrics.get(name) or {}
        meta = _meta(definition, dbt, info)
        group = dbt.get("group") or (dbt.get("config") or {}).get("group") or None
        tags = _strings(list(dbt.get("tags") or []) + list((dbt.get("config") or {}).get("tags") or [])
                        + _list(meta.get("tags")))
        owner = meta.get("owner") if isinstance(meta.get("owner"), str) else None
        if not owner and group and isinstance(groups.get(group), dict):
            found = (groups[group].get("owner") or {})
            owner = found.get("name") or found.get("email") or None
        sm = sm_of_metric.get(name)
        params = definition.get("type_params") or {}
        aggregation = params.get("metric_aggregation_params") or {}
        entry = {
            "name": name,
            "label": (getattr(info, "label", None) or definition.get("label") or name),
            "description": (getattr(info, "description", None) if info is not None else None)
                           or definition.get("description") or "",
            "kind": getattr(info, "kind", None) or str(definition.get("type") or "simple").lower(),
            "agg": getattr(info, "agg", None) or (str(aggregation.get("agg")).lower() if aggregation.get("agg") else None),
            "expr": params.get("expr"),
            "format": getattr(info, "format", None) or _format(meta),
            "tags": tags,
            "group": group,
            "owner": owner,
            "certified": meta.get("certified") is True,
            "synonyms": _strings(_list(meta.get("synonyms"))),
            "hidden": meta.get("hidden") is True,
            "semanticModel": sm,
            "model": model_of_sm.get(sm, {}).get("name") if sm else None,
            "file": _file(dbt.get("original_file_path")),
            "baseGrain": getattr(info, "base_grain", None) or "day",
            "dimensions": _dimensions(engine, name) or _snapshot_dimensions(definition, semantic) or
            _sm_dimensions(sm, sms),
            "inputs": _inputs(definition),
            "dataRange": model_ranges.get(sm),
            "predicts": getattr(info, "predicts", None) or meta.get("predicts") or None,
            # The project's own Python file that predicts it. A metric counted straight from that file's
            # table that isn't a prediction itself says `predicted: false`.
            "madeBy": made_by.get(model_of_sm.get(sm, {}).get("unique_id"))
            if definition.get("type") == "simple" and meta.get("predicted") is not False else None,
            "plan": _plan(meta),
            "targetFor": meta.get("target_for") if isinstance(meta.get("target_for"), str) else None,
            # Part 12 (NEW-5.4, NEW-14.2): the build-time parts; curation.resolve adds the rest when asked.
            "metaFeatured": meta.get("featured") if isinstance(meta.get("featured"), bool) else None,
            "metaCategory": meta.get("category") if isinstance(meta.get("category"), str) else None,
        }
        metrics.append(entry)

    models = _models(nodes, sms, model_of_sm, dbt_sms, defs, sm_of_metric, engine if warehouse else None, made_by)
    return {"format": FORMAT, "metrics": metrics, "models": models}


def _dbt_by_name(manifest: dict, key: str) -> dict[str, dict]:
    found = manifest.get(key) if isinstance(manifest.get(key), dict) else {}
    return {node.get("name"): node for node in found.values() if isinstance(node, dict) and node.get("name")}


def _list(value: object) -> list:
    if value is None:
        return []
    return list(value) if isinstance(value, (list, tuple)) else [value]


# dbt's settings that say how a table is kept, in the order a table's page lists them.
SETTINGS = ("incremental_strategy", "unique_key", "on_schema_change", "incremental_predicates", "merge_update_columns",
            "merge_exclude_columns", "full_refresh", "target_lag", "snowflake_warehouse", "refresh_mode", "initialize", "on_configuration_change",
            "strategy", "updated_at", "check_cols", "partition_by", "cluster_by", "sort", "dist", "transient", "secure")


def _settings(node: dict) -> dict:
    """How the project said a table is kept: the SETTINGS it set in dbt's config, with the values
    dbt worked out. A default nobody set is left out: dbt lists what was written in a file as
    `unrendered_config`, and only those keys count; a manifest without that list gives every
    setting that has a value."""
    config = node.get("config") if isinstance(node.get("config"), dict) else {}
    asked = node.get("unrendered_config") if isinstance(node.get("unrendered_config"), dict) else None
    found = {}
    for key in SETTINGS:
        value = config.get(key)
        if asked is not None and key not in asked:
            continue
        if value is None or value == "" or value == [] or value == {} or (value is False and asked is None):
            continue
        found[key] = [str(each) for each in value] if isinstance(value, (list, tuple)) else value if isinstance(value, (str, bool, int, float, dict)) else str(value)
    return found


def _strings(values: Iterable[object]) -> list[str]:
    seen: list[str] = []
    for value in values:
        if isinstance(value, str) and value.strip() and value.strip() not in seen:
            seen.append(value.strip())
    return seen


def _meta(definition: dict, dbt: dict, info: Any) -> dict:
    meta = getattr(info, "meta", None)
    if isinstance(meta, Mapping) and meta:
        return dict(meta)
    for found in ((definition.get("config") or {}).get("meta"), definition.get("meta"), (dbt.get("config") or {}).get("meta"),
                  dbt.get("meta")):
        if isinstance(found, dict) and found:
            return dict(found)
    return {}


def _format(meta: dict) -> str:
    value = meta.get("format")
    return value if value in FORMATS else "count"


def _plan(meta: dict) -> Any:
    """D26: a plan's own facts (its file and periods) when the metric is one."""
    value = meta.get("plan")
    if value is None or value is False:
        return None
    return value if isinstance(value, (dict, str)) else True


def _file(original: object) -> str | None:
    if not isinstance(original, str) or not original:
        return None
    text = f"pipeline/{original.replace(chr(92), '/')}"
    if "parts" in text:
        from . import parts

        text = parts.display_name(text)
    return text


def _named(value: object) -> str | None:
    """A metric named as text (dbt Cloud's snapshot) or as {"name": …} (the semantic manifest)."""
    if isinstance(value, str) and value:
        return value
    if isinstance(value, dict) and isinstance(value.get("name"), str):
        return value["name"]
    return None


def _inputs(definition: dict) -> list[str]:
    """The metrics a ratio, derived or cumulative metric is made of."""
    params = definition.get("type_params") or {}
    kind = str(definition.get("type") or "").lower()
    if kind == "ratio":
        return [n for n in (_named(params.get("numerator")), _named(params.get("denominator"))) if n]
    if kind == "derived":
        return [n for n in (_named(m) for m in params.get("metrics") or []) if n]
    if kind == "cumulative":
        found = (params.get("cumulative_type_params") or {}).get("metric") or params.get("metrics") or []
        found = found if isinstance(found, list) else [found]
        return [n for n in (_named(m) for m in found) if n]
    return []  # simple and conversion metrics are made of columns and measures, not metrics


def _leaves(name: str, defs: dict, seen: set | None = None) -> list[str]:
    seen = set() if seen is None else seen
    if name in seen or name not in defs:
        return []
    seen.add(name)
    inputs = _inputs(defs[name])
    if not inputs:
        return [name]
    found: list[str] = []
    for item in inputs:
        found += [leaf for leaf in _leaves(item, defs, seen) if leaf not in found]
    return found


def _semantic_model_of(name: str, defs: dict, leaves: dict, measures: dict) -> str | None:
    """The semantic model a metric reads: its own, or its first leaf's (the older
    measures style names a measure, whose semantic model holds it)."""
    listed = (defs.get(name) or {}).get("semantic_models")  # dbt Cloud's snapshot names them
    if isinstance(listed, list) and listed and isinstance(listed[0], str):
        return listed[0]
    for leaf in [name, *leaves.get(name, [])]:
        params = (defs.get(leaf) or {}).get("type_params") or {}
        found = (params.get("metric_aggregation_params") or {}).get("semantic_model")
        if found:
            return found
        measure = params.get("measure")
        if isinstance(measure, dict) and measures.get(measure.get("name")):
            return measures[measure["name"]]
    return None


def _model_of(name: str, sm: dict, dbt_sm: dict | None, nodes: dict) -> dict:
    """The dbt node (model, seed or snapshot) behind a semantic model."""
    for node_id in ((dbt_sm or {}).get("depends_on") or {}).get("nodes") or []:
        node = nodes.get(node_id)
        if isinstance(node, dict) and node.get("resource_type") in ("model", "seed", "snapshot"):
            return node
    alias = (sm.get("node_relation") or {}).get("alias")
    for node in nodes.values():
        if isinstance(node, dict) and node.get("resource_type") in ("model", "seed", "snapshot") and \
                (node.get("alias") or node.get("name")) == alias:
            return node
    return {}


def _snapshot_dimensions(definition: dict, semantic: dict) -> list[dict]:
    """dbt Cloud's snapshot: a metric lists its dimensions by name; their labels are stored once."""
    known = semantic.get("dimensions") if isinstance(semantic.get("dimensions"), dict) else {}
    found = []
    for name in definition.get("dimensions") or []:
        facts = known.get(name) if isinstance(name, str) else None
        if isinstance(facts, dict) and str(facts.get("type") or "").upper() == "CATEGORICAL":
            found.append({"name": name, "label": facts.get("label") or name})
    return found


def _sm_dimensions(sm: str | None, sms: dict) -> list[dict]:
    """A semantic model's own categorical dimensions (the fallback without an engine)."""
    found = []
    model = sms.get(sm) or {}
    primary = next((e.get("name") for e in model.get("entities") or [] if e.get("type") == "primary"), None)
    for dimension in model.get("dimensions") or []:
        if dimension.get("type") == "time":
            continue
        key = f"{primary}__{dimension.get('name')}" if primary else dimension.get("name")
        found.append({"name": key, "label": dimension.get("label") or str(dimension.get("name")).replace("_", " ").capitalize()})
    return found


def _dimensions(engine: Any, name: str) -> list[dict] | None:
    """What a metric can be grouped by, as the Metrics page lists them: categorical
    dimensions with their labels (time and the metric's own row keys left out).
    None when the engine can't say (the snapshot's or the semantic model's own then)."""
    if engine is None or not callable(getattr(engine, "dimensions", None)):
        return None
    try:
        rows = engine.row_entities(name)
        times = getattr(engine, "time_dimensions", set()) or set()
        found = []
        for dimension in engine.dimensions(name):
            if dimension.startswith("metric_time") or dimension in times or dimension.split("__")[0] in rows:
                continue
            found.append({"name": dimension, "label": engine.dimension_label(dimension)})
        return found
    except Exception:  # noqa: BLE001 - a metric the engine can't place keeps its model's own
        return None


def _model_ranges(engine: Any, defs: dict, sm_of_metric: dict) -> dict[str, dict]:
    """One query per semantic model (D25.3): the first and last day its first
    metric has a value. A model whose query fails has no range."""
    if not callable(getattr(engine, "time_range", None)) or getattr(engine, "warehouse", None) is None:
        return {}
    first_metric: dict[str, str] = {}
    for name, sm in sm_of_metric.items():
        if sm and sm not in first_metric and str((defs.get(name) or {}).get("type") or "").lower() == "simple":
            first_metric[sm] = name
    found = {}
    for sm, metric in first_metric.items():
        try:
            span = engine.time_range(metric)
        except Exception:  # noqa: BLE001, S112 - a range is extra; the build's check reports real problems
            continue
        if span:
            found[sm] = {"first": span[0].isoformat(), "last": span[1].isoformat()}
    return found


# ---- models (D15.3, NEW-14.4) ----------------------------------------------------------------------

TABLE_TYPES = ("fact", "dimension", "other")
ROLES = ("fact", "dimension", "step", "seed", "other")


def _made_by(nodes: dict, dbt_manifest: dict, project: Any) -> dict[str, str]:
    """dbt models that read what a Python model of the project's own returned (@model), by the file
    that made it: {"model.shop.fct_customer_ltv": "predictions/customer_ltv/model.py"}."""
    from . import models
    from .predictions import SOURCE

    files = models.files(project) if project is not None else {}
    sources = dbt_manifest.get("sources") if isinstance(dbt_manifest.get("sources"), dict) else {}
    outputs = {key: files[source["name"]] for key, source in sources.items()
               if source.get("source_name") == SOURCE and source.get("name") in files}
    return {node_id: outputs[parent] for node_id, node in nodes.items() if outputs and isinstance(node, dict)
            for parent in (node.get("depends_on") or {}).get("nodes") or [] if parent in outputs}


def _models(nodes: dict, sms: dict, model_of_sm: dict, dbt_sms: dict, defs: dict, sm_of_metric: dict,
            engine: Any, made_by: dict) -> list[dict]:
    sm_by_node = {}
    for sm_name, node in model_of_sm.items():
        if node.get("unique_id"):
            sm_by_node.setdefault(node["unique_id"], sm_name)
    metrics_of_sm: dict[str, list[str]] = {}  # every metric whose data comes from it, a ratio of its own included
    for name, sm in sm_of_metric.items():
        if sm:
            metrics_of_sm.setdefault(sm, []).append(name)
    # Entities other semantic models use as foreign keys (NEW-14.4 step 3).
    foreign = {e.get("name") for sm in sms.values() for e in sm.get("entities") or [] if e.get("type") == "foreign"}
    columns, rows = _warehouse_facts(engine, nodes) if engine is not None else ({}, {})
    found = []
    for node_id, node in nodes.items():
        if not isinstance(node, dict) or node.get("resource_type") not in ("model", "seed", "snapshot"):
            continue
        sm_name = sm_by_node.get(node_id)
        sm = sms.get(sm_name) or {}
        meta = node.get("meta") or (node.get("config") or {}).get("meta") or {}
        entities = [{"name": e.get("name"), "type": e.get("type"), "column": e.get("expr") or e.get("name")}
                    for e in sm.get("entities") or []]
        primary = next((e["name"] for e in entities if e["type"] == "primary"), None) or sm.get("primary_entity")
        dimensions = []
        for d in sm.get("dimensions") or []:
            key = f"{primary}__{d.get('name')}" if primary and d.get("type") != "time" else d.get("name")
            dimensions.append({"name": key, "label": d.get("label") or str(d.get("name")).replace("_", " ").capitalize(),
                               "type": d.get("type"), "column": d.get("expr") or d.get("name")})
        held = metrics_of_sm.get(sm_name, [])
        measures = sm.get("measures") or []
        table_type, table_from = _table_type(node, meta, held or measures, entities, foreign)
        relation = node.get("relation_name")
        cols = columns.get(_relation_key(node)) or []
        entity_columns = {str(e["column"]).lower(): e["name"] for e in entities}  # Snowflake: ORDER_ID
        patch = str(node.get("patch_path") or "").split("://", 1)[-1] or None
        sm_file = (dbt_sms.get(sm_name) or {}).get("original_file_path") if sm_name else None
        dimension_columns = {str(d["column"]).lower(): d["name"] for d in dimensions}
        # What the project's YAML says of a column, where it says anything.
        said = {str(name).lower(): " ".join(str(column.get("description") or "").split())
                for name, column in (node.get("columns") or {}).items() if isinstance(column, dict)}
        found.append({
            "name": node.get("name"),
            "resourceType": node.get("resource_type"),
            "description": node.get("description") or "",
            "relation": relation,
            "sqlFile": _file(node.get("original_file_path")),
            "madeBy": made_by.get(node_id),
            "yamlFile": _file(patch),
            # where the semantic model is written (an older project's semantic_models: can be anywhere; PD6 edits it)
            "semanticModelFile": _file(sm_file),
            "style": _style(sm_name, measures, sm_file, patch),
            "semanticModel": sm_name,
            "primaryEntity": primary,
            "entities": entities,
            "dimensions": dimensions,
            "metrics": held,
            "materialized": (node.get("config") or {}).get("materialized") or node.get("resource_type"),
            "config": _settings(node),
            "tableType": table_type,
            "tableTypeFrom": table_from,
            "rowsAbout": rows.get(_relation_key(node)),
            "columns": [{"name": c, "type": t,
                         **({"entity": entity_columns[c.lower()]} if c.lower() in entity_columns else {}),
                         **({"dimension": dimension_columns[c.lower()]} if c.lower() in dimension_columns else {}),
                         **({"description": said[c.lower()]} if said.get(c.lower()) else {})}
                        for c, t in cols],
            "tags": _strings(node.get("tags") or []),
            "group": node.get("group") or (node.get("config") or {}).get("group") or None,
            "sources": _sources(node_id, nodes),
            "parents": _parents(node, nodes),
        })
    feeds = {parent for model in found for parent in model["parents"]}
    for model in found:
        model["role"] = role_of(model["resourceType"], model, model["name"] in feeds)
    kinds, resources = {"fact": 0, "dimension": 1, "other": 2}, {"model": 0, "snapshot": 1, "seed": 2}
    found.sort(key=lambda m: (kinds.get(m["tableType"], 3), resources.get(m["resourceType"], 3), str(m["name"])))
    return found


def role_of(resource: str | None, model: dict, feeds: bool = False) -> str:
    """What a table is for, as people sort them: a fact, a dimension, a seed (a CSV file that comes
    with the project), a step (a table with no semantic model that other tables are built from:
    staging and whatever is in between), or other. Seeds and steps are never offered to be set up
    or linked: the tables built from them are."""
    if resource == "seed":
        return "seed"
    if model.get("tableType") in ("fact", "dimension"):
        return model["tableType"]
    return "step" if feeds and not model.get("semanticModel") and "time_spine" not in str(model.get("name")) else "other"


def _table_type(node: dict, meta: dict, held: list, entities: list[dict], foreign: set) -> tuple[str, str]:
    """NEW-14.4: the model's own table_type, then metrics (or measures), then links
    other models make to its primary entity, then the name, then other."""
    value = meta.get("table_type") if isinstance(meta, dict) else None
    if value in TABLE_TYPES:
        return value, "meta"
    if held:
        return "fact", "metrics"
    primary = next((e["name"] for e in entities if e["type"] == "primary"), None)
    if primary and primary in foreign:
        return "dimension", "links"
    name = str(node.get("name") or "")
    if name.startswith(("fct_", "fact_")):
        return "fact", "name"
    if name.startswith("dim_"):
        return "dimension", "name"
    return "other", "other"


def _style(sm_name: str | None, measures: list, sm_file: str | None, patch: str | None) -> str | None:
    """How a semantic model is written: "models" (dbt's current style, on the model's
    own entry) or "semantic_models" (the older list). The current style has no
    measures and lives in the model's own YAML file; an older one has measures or
    sits in another file. (One in the same file with no measures reads as current.)"""
    if not sm_name:
        return None
    moved = sm_file is not None and (patch is None or Path(sm_file).as_posix() != Path(patch).as_posix())
    return "semantic_models" if measures or moved else "models"


def _parents(node: dict, nodes: dict) -> list[str]:
    """The models, seeds and snapshots a node selects from directly, by name (PD6's
    suggestions skip a table's own upstream)."""
    names = {str((nodes.get(parent) or {}).get("name")) for parent in (node.get("depends_on") or {}).get("nodes") or []
             if (nodes.get(parent) or {}).get("resource_type") in ("model", "seed", "snapshot")}
    return sorted(names)


def _sources(node_id: str, nodes: dict) -> list[str]:
    """The dbt sources upstream of a node (ingested tables), as source.table."""
    found, pending, seen = [], [node_id], set()
    while pending:
        current = pending.pop()
        if current in seen:
            continue
        seen.add(current)
        for parent in ((nodes.get(current) or {}).get("depends_on") or {}).get("nodes") or []:
            if parent.startswith("source."):
                parts = parent.split(".")
                text = ".".join(parts[-2:]) if len(parts) >= 4 else parent
                if text not in found:
                    found.append(text)
            elif parent in nodes:
                pending.append(parent)
    return sorted(found)


def _relation_key(node: dict) -> tuple[str, str, str]:
    return (str(node.get("database") or "").lower(), str(node.get("schema") or "").lower(),
            str(node.get("alias") or node.get("name") or "").lower())


def _warehouse_facts(engine: Any, nodes: dict) -> tuple[dict, dict]:
    """Every model's columns with their warehouse types, and its rows as the
    warehouse estimates them without a scan (NEW-14.5, V-CC6): two queries in all.
    Views have no estimate."""
    warehouse = getattr(engine, "warehouse", None)
    if warehouse is None or not callable(getattr(warehouse, "query", None)):
        return {}, {}
    dialect = getattr(warehouse, "dialect", "duckdb")
    keys = {_relation_key(n) for n in nodes.values() if isinstance(n, dict) and n.get("resource_type") in ("model", "seed", "snapshot")}
    schemas = sorted({k[1] for k in keys if k[1]})
    columns: dict[tuple, list] = {}
    rows: dict[tuple, int | None] = {}
    if not schemas:
        return columns, rows
    marks = ", ".join("?" for _ in schemas)  # both warehouses bind ? marks
    try:
        if dialect == "duckdb":
            frame = warehouse.query(
                "select table_catalog, table_schema, table_name, column_name, data_type from information_schema.columns "
                f"where lower(table_schema) in ({marks}) order by table_catalog, table_schema, table_name, ordinal_position",
                schemas)
        else:
            frame = warehouse.query(
                "select table_catalog, table_schema, table_name, column_name, data_type from information_schema.columns "
                f"where lower(table_schema) in ({marks}) order by 1, 2, 3, ordinal_position", schemas)
        for catalog_name, schema, table, column, kind in frame.itertuples(index=False):
            key = (str(catalog_name).lower(), str(schema).lower(), str(table).lower())
            if key in keys:
                columns.setdefault(key, []).append((str(column), str(kind).upper()))
    except Exception:  # noqa: BLE001 - types are extra; a refused question leaves them out
        columns = {}
    try:
        if dialect == "duckdb":
            frame = warehouse.query(
                f"select database_name, schema_name, table_name, estimated_size from duckdb_tables() "
                f"where lower(schema_name) in ({marks})", schemas)
        else:
            frame = warehouse.query(
                "select table_catalog, table_schema, table_name, row_count from information_schema.tables "
                f"where lower(table_schema) in ({marks}) and table_type = 'BASE TABLE'", schemas)
        for catalog_name, schema, table, count in frame.itertuples(index=False):
            key = (str(catalog_name).lower(), str(schema).lower(), str(table).lower())
            if key in keys and count is not None and not (isinstance(count, float) and math.isnan(count)):
                rows[key] = int(count)  # NaN: no estimate
    except Exception:  # noqa: BLE001
        rows = {}
    return columns, rows


# ---- loading (cached per build) ----------------------------------------------------------------------

_cache: OrderedDict[tuple, Catalog] = OrderedDict()
_cache_lock = threading.Lock()
_CACHE_SIZE = 16


def file_for(ws: Workspace) -> Path:
    """catalog.json beside the metrics the workspace serves (a target's folder or a bundle)."""
    folder = getattr(ws, "folder", None)
    return (Path(folder) if folder is not None else Path(ws.manifest).parent) / FILE


def load(ws: Workspace) -> Catalog:
    """The workspace's catalog: catalog.json, or one built from the semantic
    manifest (D25.3's old bundles: no tags, group, owner or ranges). Cached until
    either file changes."""
    from .workspace import _stamp

    found = file_for(ws)
    key = (str(found), _stamp(found), str(ws.manifest), _stamp(Path(ws.manifest)))
    with _cache_lock:
        if key in _cache:
            _cache.move_to_end(key)
            return _cache[key]
    catalog = _read(found) if key[1] is not None else None
    if catalog is None:
        catalog = _fallback(ws)
    with _cache_lock:
        _cache[key] = catalog
        while len(_cache) > _CACHE_SIZE:
            _cache.popitem(last=False)
    return catalog


def _read(found: Path) -> Catalog | None:
    try:
        data = json.loads(found.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("format") != FORMAT or not isinstance(data.get("metrics"), list):
        return None  # a newer or broken file: the fallback serves rather than guess
    metrics = tuple(m for m in data["metrics"] if isinstance(m, dict) and isinstance(m.get("name"), str))
    models = tuple(m for m in data.get("models") or [] if isinstance(m, dict) and isinstance(m.get("name"), str))
    sections = {k: v for k, v in data.items() if k not in OWN_KEYS}
    return Catalog(metrics=metrics, models=models, source="file", sections=sections)


def _fallback(ws: Workspace) -> Catalog:
    try:
        semantic = json.loads(Path(ws.manifest).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        semantic = None
    engine = None
    try:
        engine = ws.engine()
    except Exception:
        if semantic is None:
            raise
    if not isinstance(semantic, dict) or "metrics" not in semantic:  # dbt Cloud's snapshot: the engine's metrics
        metrics = []
        for name, info in (getattr(engine, "metrics", None) or {}).items():
            meta = dict(getattr(info, "meta", None) or {})
            metrics.append({"name": name, "label": info.label, "description": info.description, "kind": info.kind,
                            "agg": info.agg, "format": info.format, "tags": _strings(_list(meta.get("tags"))),
                            "group": None, "owner": meta.get("owner") if isinstance(meta.get("owner"), str) else None,
                            "certified": meta.get("certified") is True, "synonyms": _strings(_list(meta.get("synonyms"))),
                            "hidden": meta.get("hidden") is True, "semanticModel": None, "model": None, "file": None,
                            "baseGrain": info.base_grain, "dimensions": [], "inputs": [], "dataRange": None,
                            "predicts": info.predicts, "plan": _plan(meta), "targetFor": None,
                            "metaFeatured": meta.get("featured") if isinstance(meta.get("featured"), bool) else None,
                            "metaCategory": meta.get("category") if isinstance(meta.get("category"), str) else None})
        return Catalog(metrics=tuple(metrics))
    data = build_catalog(semantic, {}, engine, ranges=False, warehouse=False)
    return Catalog(metrics=tuple(data["metrics"]), models=tuple(data["models"]))


# ---- search (D25.4) ------------------------------------------------------------------------------------

SEARCH_LIMIT, MAX_SEARCH_LIMIT = 50, 200
WEIGHTS = {"name": 4.0, "label": 4.0, "synonym": 3.0, "tag": 2.0, "group": 2.0, "description": 1.0,
           "semantic model": 1.0, "dimension": 0.5}
EXACT = 10.0
PREFIX, TYPO = 0.8, 0.6  # of a field's weight: a word that starts the field's word, or one a typo away
TYPO_RATIO = 0.85
_WORD = re.compile(r"[^\W_]+")
FILTERS = ("tag", "group", "model", "kind", "format", "certified", "predicted", "plan", "featured", "category")


_POSSESSIVE = re.compile(r"['\u2019]s\b")


def words(text: object) -> list[str]:
    """Lower case, split on spaces, punctuation and _, with a plural s dropped (and a
    possessive 's: spend's is spend)."""
    return [_singular(w) for w in _WORD.findall(_POSSESSIVE.sub("", str(text or "").lower()))]


def _singular(word: str) -> str:
    if len(word) > 3 and word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


@dataclass
class _Index:
    """What search reads, made once per catalog: each metric's words by field, and
    the words' postings (word -> [(metric, field, text)])."""

    entries: list[dict]  # the visible metrics, in catalog order
    by_name: dict[str, dict]
    postings: dict[str, list[tuple[int, str, str]]]
    vocabulary: dict[int, list[str]]  # word length -> words, for typos
    names: dict[str, int]  # normalized name or label -> metric


def _index(catalog: Catalog) -> _Index:
    """The catalog's search index, made once and kept on the catalog itself, so it
    lives exactly as long as the catalog does (load()'s cache holds at most 16)."""
    found = catalog.__dict__.get("_search_index")
    if found is not None:
        return found
    entries = [m for m in catalog.metrics if not m.get("hidden")]
    by_name = {m["name"]: m for m in catalog.metrics}
    postings: dict[str, list[tuple[int, str, str]]] = {}
    names: dict[str, int] = {}

    def post(i: int, kind: str, text: object, shown: str | None = None) -> None:
        for word in dict.fromkeys(words(text)):  # in the text's order: the same reasons under any hash seed
            postings.setdefault(word, []).append((i, kind, shown if shown is not None else str(text)))

    for i, entry in enumerate(entries):
        post(i, "name", entry["name"])
        post(i, "label", entry.get("label"))
        for synonym in entry.get("synonyms") or []:
            post(i, "synonym", synonym)
        for tag in entry.get("tags") or []:
            post(i, "tag", tag)
        if entry.get("group"):
            post(i, "group", entry["group"])
        post(i, "description", entry.get("description"))
        if entry.get("semanticModel"):
            post(i, "semantic model", entry["semanticModel"])
        for dimension in entry.get("dimensions") or []:
            label = dimension.get("label") or dimension.get("name")
            post(i, "dimension", f"{label} {dimension.get('name') or ''}", str(label))
        for text in (entry["name"], entry.get("label")):
            if text:
                names.setdefault(" ".join(words(text)), i)
    vocabulary: dict[int, list[str]] = {}
    for word in postings:
        vocabulary.setdefault(len(word), []).append(word)
    index = _Index(entries, by_name, postings, vocabulary, names)
    object.__setattr__(catalog, "_search_index", index)  # a frozen dataclass: its fields never change
    return index


def _matching(index: _Index, word: str) -> dict[str, float]:
    """The catalog's words a query word matches, with how well: itself 1, a word it
    starts 0.8, a word a small typo away 0.6 (both of 4 letters or more)."""
    found: dict[str, float] = {}
    if word in index.postings:
        found[word] = 1.0
    for length, candidates in index.vocabulary.items():
        if length > len(word):
            for candidate in candidates:
                if candidate.startswith(word):
                    found.setdefault(candidate, PREFIX)
    if len(word) >= 4:
        matcher = difflib.SequenceMatcher(None, "", word, autojunk=False)  # the word is b: its index is made once
        for length in range(max(4, len(word) - 2), len(word) + 3):
            for candidate in index.vocabulary.get(length, ()):
                if candidate in found:
                    continue
                matcher.set_seq1(candidate)
                if matcher.real_quick_ratio() >= TYPO_RATIO and matcher.quick_ratio() >= TYPO_RATIO and \
                        matcher.ratio() >= TYPO_RATIO:
                    found[candidate] = TYPO
    return found


def _rank(index: _Index, query: str) -> list[tuple[int, float, list[str]]]:
    """(metric, score, matched) for every visible metric that matches every query word."""
    asked = words(query)
    if not asked:
        return [(i, 0.0, []) for i in range(len(index.entries))]
    totals: dict[int, float] = {}
    reasons: dict[int, dict[str, None]] = {}
    matched_all: set[int] | None = None
    for word in dict.fromkeys(asked):
        best: dict[tuple[int, str, str], float] = {}
        for candidate, quality in _matching(index, word).items():
            for i, kind, shown in index.postings[candidate]:
                key = (i, kind, shown)
                if quality > best.get(key, 0.0):
                    best[key] = quality
        per_field: dict[tuple[int, str], tuple[float, str]] = {}
        for (i, kind, shown), quality in best.items():
            current = per_field.get((i, kind))
            if current is None or quality > current[0]:
                per_field[(i, kind)] = (quality, shown)
        hit: set[int] = set()
        for (i, kind), (quality, shown) in per_field.items():
            totals[i] = totals.get(i, 0.0) + WEIGHTS[kind] * quality
            hit.add(i)
            reasons.setdefault(i, {})[_reason(kind, shown)] = None
        matched_all = hit if matched_all is None else matched_all & hit
    whole = " ".join(asked)
    exact = index.names.get(whole)
    found = []
    for i in matched_all or ():
        score = totals[i]
        entry = index.entries[i]
        if exact == i or " ".join(words(entry["name"])) == whole or " ".join(words(entry.get("label"))) == whole:
            score += EXACT
        found.append((i, round(score, 2), sorted(reasons.get(i, {}), key=_reason_order)))
    return found


_REASON_ORDER = ("name", "label", "synonym", "tag", "group", "description", "semantic model", "dimension")


def _reason_order(reason: str) -> tuple[int, str]:
    kind = reason.split(":", 1)[0]
    return (_REASON_ORDER.index(kind) if kind in _REASON_ORDER else len(_REASON_ORDER), reason)


def _reason(kind: str, shown: str) -> str:
    if kind in ("name", "label", "description"):
        return kind
    return f"{kind}: {shown}"


def search(ws: Workspace, query: str = "", **filters: Any) -> SearchResult:
    """`GET /metrics?search=…` (D25.4, NEW-5.4, NEW-14): the visible metrics that
    match every word of `query`, ranked, filtered by tag (one or several: all
    must be there), group, model (semantic model), kind, format, certified,
    predicted, plan, featured and category, `limit` (50, at most 200) at a time
    from `cursor`. Each entry gains `score` and `matched`; facets count the
    matches, each ignoring its own filter. Without a query the order is the
    Metrics page's: categories in catalog.yml's order, the featured metrics first in
    each, then the catalog's."""
    from . import curation

    unknown = sorted(set(filters) - set(FILTERS) - {"limit", "cursor", "search", "tags"})
    if unknown:
        raise ProjectError(f"Metrics can't be searched by {unknown[0]}.")
    text = str(filters.get("search") or query or "").strip()
    if len(text) > 200:
        raise ProjectError("A search is at most 200 characters.")
    try:
        limit = SEARCH_LIMIT if filters.get("limit") in (None, "") else int(filters["limit"])
        start = int(filters.get("cursor") or 0)
    except (TypeError, ValueError):
        raise ProjectError("limit and cursor are whole numbers.") from None
    if isinstance(filters.get("limit"), bool) or not 1 <= limit <= MAX_SEARCH_LIMIT or start < 0:
        raise ProjectError(f"limit is a whole number from 1 to {MAX_SEARCH_LIMIT}, and cursor one from 0.")
    catalog = load(ws)
    index = _index(catalog)
    placed = curation.resolve(ws, [m["name"] for m in index.entries], catalog=catalog)
    wanted = _wanted(filters)
    ranked = _rank(index, text)
    rows = []
    for i, score, matched in ranked:
        entry = index.entries[i]
        place = placed.metrics.get(entry["name"])
        rows.append((i, score, matched, entry, place, _failed(entry, place, wanted)))
    passing = [row for row in rows if not row[5]]
    if text:
        passing.sort(key=lambda r: (-r[1], not r[3].get("certified"), r[3]["name"]))
    else:
        order = placed.order
        last = (len(placed.categories) + 1, True, 0, 0)
        passing.sort(key=lambda r: (order.get(r[3]["name"], last), r[0]))
    facets = _facets(rows, placed)
    page = passing[start:start + limit]
    metrics = tuple({**r[3], "score": r[1], "matched": r[2], **_placement(r[4])} for r in page)
    more = start + limit < len(passing)
    return SearchResult(total=len(passing), metrics=metrics, facets=facets,
                        next_cursor=str(start + limit) if more else None)


_search = search


def _placement(place: Any) -> dict:
    if place is None:
        return {"featured": False, "featuredFrom": None, "category": "Other", "categoryFrom": None}
    return {"featured": place.featured, "featuredFrom": place.featured_from, "category": place.category,
            "categoryFrom": place.category_from}


def _truth(value: object, key: str) -> bool | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        return value
    text = str(value).lower()
    if text in ("true", "1", "yes"):
        return True
    if text in ("false", "0", "no"):
        return False
    raise ProjectError(f"{key} is true or false.")


def _wanted(filters: Mapping[str, Any]) -> dict:
    tags = filters.get("tags")
    tag = filters.get("tag")
    found_tags: list[str] = []
    for value in (tags, tag):
        if value in (None, "", [], ()):
            continue
        for item in value if isinstance(value, (list, tuple)) else str(value).split(","):
            item = str(item).strip()
            if item and item.lower() not in found_tags:
                found_tags.append(item.lower())
    wanted: dict[str, Any] = {"tag": found_tags}
    for key in ("group", "model", "kind", "format", "category"):
        value = filters.get(key)
        wanted[key] = None if value in (None, "") else str(value)
    if wanted["kind"] is not None and wanted["kind"].lower() not in KINDS:
        raise ProjectError(f"kind is one of {', '.join(KINDS)}.")
    for key in ("certified", "predicted", "plan", "featured"):
        wanted[key] = _truth(filters.get(key), key)
    return wanted


_NONE: frozenset = frozenset()


def _predicted(entry: dict) -> bool:
    """A forecast from predictions.yml, or a metric a Python model of the project's own predicts."""
    return bool(entry.get("predicts") or entry.get("madeBy"))


def _failed(entry: dict, place: Any, wanted: dict) -> frozenset:
    """The filters a metric fails (none, most of the time)."""
    failed = []
    if wanted["tag"]:
        tags = {t.lower() for t in entry.get("tags") or []}
        if not all(t in tags for t in wanted["tag"]):
            failed.append("tag")
    if wanted["group"] is not None and (entry.get("group") or "") != wanted["group"]:
        failed.append("group")
    if wanted["model"] is not None and (entry.get("semanticModel") or "") != wanted["model"]:
        failed.append("model")
    if wanted["kind"] is not None and (entry.get("kind") or "").lower() != wanted["kind"].lower():
        failed.append("kind")
    if wanted["format"] is not None and (entry.get("format") or "") != wanted["format"]:
        failed.append("format")
    if wanted["certified"] is not None and bool(entry.get("certified")) != wanted["certified"]:
        failed.append("certified")
    if wanted["predicted"] is not None and _predicted(entry) != wanted["predicted"]:
        failed.append("predicted")
    if wanted["plan"] is not None and (entry.get("plan") is not None) != wanted["plan"]:
        failed.append("plan")
    if wanted["featured"] is not None and bool(place is not None and place.featured) != wanted["featured"]:
        failed.append("featured")
    if wanted["category"] is not None and (place.category if place is not None else "Other").lower() != \
            wanted["category"].lower():
        failed.append("category")
    return frozenset(failed) if failed else _NONE


def _facets(rows: list, placed: Any) -> dict:
    """Counts of the matches by tag, group, semantic model, kind, format, featured
    and category. Each counts the matches that pass every other filter, so a
    facet shows what each of its values would leave (NEW-5.4: both numbers of the
    Featured switch, and every tag while one is picked)."""
    def others(failed: frozenset, key: str) -> bool:
        return not failed or (len(failed) == 1 and key in failed)

    counters = {key: Counter() for key in ("tags", "groups", "models", "kinds", "formats", "featured", "categories",
                                           "certified", "predicted", "plan")}
    for _, _, _, entry, place, failed in rows:
        if len(failed) > 1:
            continue
        if others(failed, "tag"):
            for tag in entry.get("tags") or []:
                counters["tags"][tag] += 1
        if others(failed, "group") and entry.get("group"):
            counters["groups"][entry["group"]] += 1
        if others(failed, "model") and entry.get("semanticModel"):
            counters["models"][entry["semanticModel"]] += 1
        if others(failed, "kind"):
            counters["kinds"][(entry.get("kind") or "simple").lower()] += 1
        if others(failed, "format"):
            counters["formats"][entry.get("format") or "count"] += 1
        if others(failed, "featured"):
            counters["featured"]["true" if place is not None and place.featured else "false"] += 1
        if others(failed, "category"):
            counters["categories"][place.category if place is not None else "Other"] += 1
        if others(failed, "certified") and entry.get("certified"):
            counters["certified"]["true"] += 1
        if others(failed, "predicted") and _predicted(entry):
            counters["predicted"]["true"] += 1
        if others(failed, "plan") and entry.get("plan") is not None:
            counters["plan"]["true"] += 1

    def ranked(counter: Counter) -> list[list]:
        return [[value, n] for value, n in sorted(counter.items(), key=lambda item: (-item[1], str(item[0])))]

    order = {name: i for i, name in enumerate(placed.categories)}
    facets = {key: ranked(counters[key]) for key in ("tags", "groups", "models", "formats")}
    facets["kinds"] = [[kind, counters["kinds"][kind]] for kind in KINDS if counters["kinds"][kind]] + \
        [[k, n] for k, n in sorted(counters["kinds"].items()) if k not in KINDS]
    facets["featured"] = [[value, counters["featured"][value]] for value in ("true", "false")]  # both, zeros too
    facets["categories"] = [[name, n] for name, n in sorted(counters["categories"].items(),
                                                             key=lambda item: (order.get(item[0], len(order)), item[0]))]
    for key in ("certified", "predicted", "plan"):
        facets[key] = counters[key]["true"]
    return facets


# ---- describe (D25.5) ----------------------------------------------------------------------------------

def describe(ws: Workspace, name: str) -> dict:
    """What describe_metric answers and GET /metrics/{name} adds: the catalog's
    facts, the definition in words, grains, dimensions, the dashboards and plans
    that use it, related metrics and an example query. A hidden metric is
    described too: it stays queryable by name."""
    from . import calculation, curation, dashboard_api

    engine = dashboard_api._engine(ws)
    if name not in engine.metrics:
        close = difflib.get_close_matches(str(name), list(engine.metrics), n=1)
        hint = f" Did you mean {close[0]}?" if close else ""
        raise dashboard_api.NotFound(f"No metric named {dashboard_api.clip(name)}.{hint}", close)
    catalog = load(ws)
    entry = catalog.metric(name) or {}
    info = engine.metrics[name]
    definition = engine.definition(name)
    details = definition.get("definition") or {}
    model = definition.get("model") or {}
    place = curation.resolve(ws, [name], catalog=catalog).metrics.get(name)
    grains = _grains(ws, info)
    dimensions = []
    for dimension in engine.dimensions(name):
        if dimension.startswith("metric_time"):
            continue
        kind = "time" if dimension in (getattr(engine, "time_dimensions", None) or set()) else "category"
        dimensions.append({"name": dimension, "label": engine.dimension_label(dimension), "kind": kind,
                           "type": _dimension_type(engine, dimension) if kind == "category" else "time"})
    dashboards = sorted(dashboard_api._dashboards_using(ws).get(name, []))
    plans = sorted(m["name"] for m in catalog.metrics if m.get("targetFor") == name)
    predicted_by = sorted(m["name"] for m in catalog.metrics if m.get("predicts") == name)
    example = _example(name, info, dimensions, grains)
    model_entry = catalog.model(entry.get("model")) if entry.get("model") else None
    return {
        "name": name,
        "label": info.label,
        "description": info.description,
        "synonyms": list(entry.get("synonyms") or []),
        "tags": list(entry.get("tags") or []),
        "group": entry.get("group"),
        "owner": entry.get("owner"),
        "certified": bool(entry.get("certified")),
        "hidden": bool(entry.get("hidden")),
        "format": info.format,
        "kind": info.kind,
        "definition": {"type": details.get("type") or info.kind, "expression": calculation.words(ws, name),
                       "inputs": list(details.get("inputs") or entry.get("inputs") or []),
                       "filter": details.get("filter"), "window": _window(details)},
        "baseGrain": info.base_grain,
        "grains": grains,
        "dimensions": dimensions,
        "semanticModel": model.get("semanticModel") or entry.get("semanticModel"),
        "model": entry.get("model"),
        "relation": model.get("relation"),
        "file": model.get("file") or entry.get("file"),
        "sources": list((model_entry or {}).get("sources") or []),
        "dataRange": entry.get("dataRange"),
        "dashboards": dashboards,
        "predicts": info.predicts,
        "predictedBy": predicted_by,
        "madeBy": entry.get("madeBy"),
        "targetFor": entry.get("targetFor"),
        "plans": plans,
        "plan": entry.get("plan"),
        "related": related(catalog, name),
        "example": example,
        **_placement(place),
    }


def _grains(ws: Workspace, info: Any) -> list[str]:
    """The grains a metric can be shown by, as list_dimensions has them: those
    ranges.grains_from allows for its stored grain and the project's calendar (D11.6
    rule 5) that ranges.available_grains offers the project (Part 11 item 6). A
    calendar-year project gets no fiscal grains."""
    from . import ranges

    base = getattr(info, "base_grain", None) or "day"
    offered = ranges.available_grains(ws)
    return [g for g in ranges.grains_from(base, ws.calendar) if g in offered]


def _dimension_type(engine: Any, dimension: str) -> str | None:
    found = getattr(engine, "dimension_type", None)
    if callable(found):
        try:
            return found(dimension)
        except Exception:  # noqa: BLE001
            return None
    return None


def _window(details: dict) -> str | None:
    for key in ("window", "grain_to_date"):
        value = details.get(key)
        if value:
            return str(value)
    return None


def sources_behind(catalog: Catalog, metrics: Iterable[str], dimensions: Iterable[str] = ()) -> set[str]:
    """The ingestion sources whose data reaches these metrics, through what they are
    made of and what they predict, or the tables their dimensions come from."""
    models: set[str] = set()
    pending, seen = list(metrics), set()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        entry = catalog.metric(name) or {}
        if entry.get("model"):
            models.add(entry["model"])
        pending += [*(entry.get("inputs") or []), *([entry["predicts"]] if entry.get("predicts") else [])]
    held = {}  # "brand__name", or the entity "brand" itself -> its model
    for model in catalog.models:
        if model.get("primaryEntity"):
            held[model["primaryEntity"]] = model["name"]
        for dimension in model.get("dimensions") or []:
            held.setdefault(dimension.get("name"), model["name"])
    for dimension in dimensions:
        found = held.get("__".join(str(dimension).split("__")[-2:]))  # the last hop: order__brand__name is brand__name
        if found:
            models.add(found)
    return {str(source).split(".")[0] for name in models for source in (catalog.model(name) or {}).get("sources") or []}


def related(catalog: Catalog, name: str, limit: int = 8) -> list[dict]:
    """Its inputs, metrics made from it, metrics sharing its inputs, then others in
    its semantic model (hidden ones left out)."""
    entry = catalog.metric(name) or {}
    visible = [m for m in catalog.metrics if not m.get("hidden") and m["name"] != name]
    inputs = set(entry.get("inputs") or [])
    found: dict[str, str] = {}
    for m in visible:
        if m["name"] in inputs:
            found.setdefault(m["name"], "an input")
    for m in visible:
        if name in (m.get("inputs") or []):
            found.setdefault(m["name"], "made from it")
    for m in visible:
        if inputs and inputs & set(m.get("inputs") or []):
            found.setdefault(m["name"], "shares its inputs")
    for m in visible:
        if entry.get("semanticModel") and m.get("semanticModel") == entry.get("semanticModel"):
            found.setdefault(m["name"], "same semantic model")
    labels = {m["name"]: m.get("label") or m["name"] for m in visible}
    return [{"name": n, "label": labels[n], "why": why} for n, why in list(found.items())[:limit]]


def _example(name: str, info: Any, dimensions: list[dict], grains: list[str]) -> dict:
    """A query to copy: the metric by its first category dimension, by month (or
    its base grain when coarser), over the last 12 months."""
    by = next((d["name"] for d in dimensions if d.get("kind") == "category"), None)
    grain = "month" if "month" in grains else grains[0]
    dates = "last_12_months" if grain in ("month", "quarter", "year") else "last_30_days"
    return {"metrics": [name], "group_by": [by] if by else [], "grain": grain, "dates": dates}


def example_command(example: dict) -> str:
    """`ml query …` for an example (the metric page's copy box)."""
    parts = ["ml query", *(example.get("metrics") or [])]
    for by in example.get("group_by") or []:
        parts += ["--by", by]
    if example.get("grain"):
        parts += ["--grain", str(example["grain"])]
    if example.get("dates"):
        parts += ["--dates", str(example["dates"])]
    return " ".join(parts)


# ---- routes: the Metrics page's list and a metric (D25.4), the Models page (NEW-14.5) ------------------------


def metrics_route(ws: Workspace, search: str | None = None, tag: str | None = None, group: str | None = None,
                  model: str | None = None, kind: str | None = None, format: str | None = None,
                  certified: str | None = None, predicted: str | None = None, plan: str | None = None,
                  featured: str | None = None, category: str | None = None, limit: str | None = None,
                  cursor: str | None = None) -> dict:
    """GET /metrics: P1-api's entries for the ranked page of metrics, each with its
    score, why it matched, tags, group, owner, certified, synonyms, plan and where
    the Metrics page puts it (featured, category); the facets; the totals."""
    from . import calculation, curation, dashboard_api

    engine = dashboard_api._engine(ws)
    given = {"tag": tag, "group": group, "model": model, "kind": kind, "format": format, "certified": certified,
             "predicted": predicted, "plan": plan, "featured": featured, "category": category, "limit": limit,
             "cursor": cursor}
    filters = {k: v for k, v in given.items() if v not in (None, "")}
    found = _search(ws, search or "", **filters)  # the query parameter is called search too
    info = dashboard_api._build_info(ws)
    used = dashboard_api._dashboards_using(ws)
    entries = []
    for entry in found.metrics:
        if entry["name"] not in engine.metrics:
            continue
        shown = dashboard_api._metric_entry(ws, engine, entry["name"], info, used)
        shown.update({key: entry.get(key) for key in _LIST_FIELDS})
        shown["expression"] = calculation.words(ws, entry["name"])
        shown["methodNote"] = calculation.method_note(ws, entry["name"]) if shown.get("predicted") else None
        entries.append(shown)
    catalog = load(ws)
    visible = sum(1 for m in catalog.metrics if not m.get("hidden"))
    placed = curation.resolve(ws, catalog=catalog)
    return {"metrics": entries, "total": found.total, "nextCursor": found.next_cursor, "facets": found.facets,
            "all": visible, "featured": sum(1 for m in catalog.metrics if not m.get("hidden") and
                                            placed.metrics.get(m["name"]) and placed.metrics[m["name"]].featured),
            "categories": list(placed.categories), "semanticModels": len({m.get("semanticModel") for m in catalog.metrics
                                                                          if m.get("semanticModel")}),
            "models": len(catalog.models), "projectKinds": _project_kinds(catalog)}


def _project_kinds(catalog: Catalog) -> list[str]:
    """The kinds the project's visible metrics have, in the tiles' order (NEW-14.1:
    Derived, Cumulative and Conversion show when a project has them)."""
    found = {str(m.get("kind") or "simple").lower() for m in catalog.metrics if not m.get("hidden")}
    return [kind for kind in KINDS if kind in found] + sorted(found - set(KINDS))


_LIST_FIELDS = ("score", "matched", "tags", "group", "owner", "certified", "synonyms", "plan", "semanticModel", "madeBy",
                "featured", "featuredFrom", "category", "categoryFrom")


def metric_route(ws: Workspace, name: str) -> dict:
    """GET /metrics/{name}: P1-api's metric with D25.4's additions (synonyms, owner,
    certified, tags, group, related, dashboards, plans, example), how it is calculated,
    down to the columns (calculation.py), and where the Metrics page puts it."""
    from . import calculation, dashboard_api

    entry = dashboard_api.metric(ws, name)
    described = describe(ws, name)
    for key in ("synonyms", "owner", "certified", "tags", "group", "related", "plans", "plan", "predictedBy", "madeBy",
                "targetFor", "example", "dataRange", "sources", "featured", "featuredFrom", "category",
                "categoryFrom", "hidden"):
        entry[key] = described.get(key)
    entry["example"] = {**described["example"], "command": example_command(described["example"])}
    entry["expression"] = described["definition"]["expression"]
    entry["modelName"] = (load(ws).metric(name) or {}).get("model")
    entry["samples"] = dashboard_api.samples_behind(ws, [name])
    entry["calculation"] = calculation.calculation(ws, name)
    return entry


MODELS_LIMIT, MAX_MODELS_LIMIT = 50, 200


def _shown_metrics(model: dict, catalog: Catalog) -> list[str]:
    """The metrics a model holds, hidden ones left out (D25.2: they leave lists)."""
    return [m for m in model.get("metrics") or [] if not (catalog.metric(m) or {}).get("hidden")]


def _model_row(model: dict, catalog: Catalog) -> dict:
    return {"name": model["name"], "resourceType": model.get("resourceType"), "semanticModel": model.get("semanticModel"),
            "tableType": model.get("tableType"), "tableTypeFrom": model.get("tableTypeFrom"),
            "role": model.get("role") or role_of(model.get("resourceType"), model), "materialized": model.get("materialized"), "rowsAbout": model.get("rowsAbout"),
            "metrics": len(_shown_metrics(model, catalog)), "dimensions": len(model.get("dimensions") or []),
            "description": model.get("description") or "", "sqlFile": model.get("sqlFile"), "madeBy": model.get("madeBy")}


def models_route(ws: Workspace, search: str | None = None, type: str | None = None, role: str | None = None,
                 limit: str | None = None, cursor: str | None = None) -> dict:
    """GET /models (NEW-14.5): the build's dbt models and seeds, FACT, DIM or other,
    matching every word of `search` in the name, semantic model, description or
    file; `type` is fact, dimension or other, and
    `role` also tells steps and seeds apart (role_of). Facet counts ignore the type filter."""
    if type not in (None, "") and type not in TABLE_TYPES:
        raise ProjectError("type is fact, dimension or other.")
    if role not in (None, "") and role not in ROLES:
        raise ProjectError("role is fact, dimension, step, seed or other.")
    try:
        size = MODELS_LIMIT if limit in (None, "") else int(limit)
        start = int(cursor or 0)
    except (TypeError, ValueError):
        raise ProjectError("limit and cursor are whole numbers.") from None
    if not 1 <= size <= MAX_MODELS_LIMIT or start < 0:
        raise ProjectError(f"limit is a whole number from 1 to {MAX_MODELS_LIMIT}, and cursor one from 0.")
    asked = words(search or "")
    catalog = load(ws)
    matching = []
    for model in catalog.models:
        text = set(words(" ".join(str(model.get(k) or "") for k in ("name", "semanticModel", "description", "sqlFile"))))
        if all(any(w == word or w.startswith(word) for w in text) for word in asked):
            matching.append(model)
    counts = Counter(m.get("tableType") or "other" for m in matching)
    roles = {m["name"]: _model_row(m, catalog)["role"] for m in matching}
    shown = [m for m in matching if type in (None, "") or m.get("tableType") == type]
    if role not in (None, ""):
        shown = [m for m in shown if roles[m["name"]] == role]
    order = {name: at for at, name in enumerate(ROLES)}
    shown.sort(key=lambda m: order[roles[m["name"]]])  # facts, dimensions, steps, seeds, the rest; stable in each
    by_role = Counter(roles.values())
    page = shown[start:start + size]
    return {"total": len(shown), "all": len(catalog.models), "models": [_model_row(m, catalog) for m in page],
            "facets": {"tableTypes": [[kind, counts[kind]] for kind in TABLE_TYPES if counts[kind]],
                       "roles": [[name, by_role[name]] for name in ROLES if by_role[name]]},
            "nextCursor": str(start + size) if start + size < len(shown) else None}


def model_route(ws: Workspace, name: str) -> dict:
    """GET /models/{name}: a model's page (NEW-14.1): its row, relation, files,
    primary entity, links out and in, dimensions, the metrics defined on it, its
    columns with their types, and where its lineage is."""
    from . import calculation
    from .dashboard_api import NotFound, clip

    catalog = load(ws)
    model = catalog.model(name)
    if model is None:
        close = difflib.get_close_matches(str(name), [m["name"] for m in catalog.models], n=1)
        hint = f" Did you mean {close[0]}?" if close else ""
        raise NotFound(f"No model named {clip(name)}.{hint}", close)
    primaries = {}
    for other in catalog.models:
        for entity in other.get("entities") or []:
            if entity.get("type") == "primary":
                primaries.setdefault(entity.get("name"), other)
    links_out = []
    for entity in model.get("entities") or []:
        if entity.get("type") != "foreign":
            continue
        to = primaries.get(entity.get("name"))
        links_out.append({"entity": entity.get("name"), "to": to.get("name") if to else None,
                          "semanticModel": to.get("semanticModel") if to else None,
                          "label": _label(to.get("semanticModel")) if to else None, "kind": "many_to_one"})
    links_in = []
    primary = model.get("primaryEntity")
    if primary:
        for other in catalog.models:
            if other is model:
                continue
            if any(e.get("type") == "foreign" and e.get("name") == primary for e in other.get("entities") or []):
                links_in.append({"entity": primary, "from": other.get("name"), "semanticModel": other.get("semanticModel"),
                                 "kind": "many_to_one"})
    labels = {m["name"]: m for m in catalog.metrics}
    defined = []
    for metric in _shown_metrics(model, catalog):
        entry = labels.get(metric) or {}
        defined.append({"name": metric, "label": entry.get("label") or metric, "agg": entry.get("agg"),
                        "expr": entry.get("expr"), "kind": entry.get("kind"), "format": entry.get("format"),
                        "hidden": bool(entry.get("hidden")), "expression": calculation.words(ws, metric)})
    first = next((m["name"] for m in defined if not m["hidden"]), None)
    return {**_model_row(model, catalog), "relation": model.get("relation"), "file": model.get("sqlFile"),
            "yamlFile": model.get("yamlFile"), "primaryEntity": primary, "entities": model.get("entities") or [],
            "links": {"out": links_out, "in": links_in},
            "dimensions": [{"name": d.get("name"), "label": d.get("label"), "type": d.get("type")}
                           for d in model.get("dimensions") or []],
            "metricsDefined": defined, "columns": model.get("columns") or [], "sources": model.get("sources") or [],
            "tags": model.get("tags") or [], "group": model.get("group"), "config": model.get("config") or {},
            "lineage": f"/metrics/{first}/lineage" if first else None}


def _label(semantic_model: object) -> str | None:
    if not semantic_model:
        return None
    text = str(semantic_model).replace("_", " ")
    return text[:1].upper() + text[1:]


MAX_SQL = 200_000  # characters of a model's file; more than that is no page's business


def model_sql(ws: Workspace, name: str) -> dict:
    """GET /models/{name}/sql: the file that makes a model, as its author wrote it, so a metric's
    calculation can be read down to the table. From dbt's manifest, kept with the build."""
    from .dashboard_api import NotFound, clip

    if load(ws).model(name) is None:
        raise NotFound(f"No model named {clip(name)}.")
    try:
        held = json.loads((Path(ws.manifest).parent / "dbt_manifest.json").read_text(encoding="utf-8"))
        nodes = held.get("nodes") or {}
    except (OSError, ValueError, AttributeError):
        nodes = {}
    node = next((n for n in nodes.values() if isinstance(n, dict) and n.get("name") == name and n.get("raw_code")), None)
    if node is None:
        raise NotFound(f"This build kept no SQL for {clip(name)}.")
    return {"name": name, "file": _file(node.get("original_file_path")), "sql": str(node["raw_code"])[:MAX_SQL]}


class OpenModelFailed(ProjectError):
    """No editor could open the model's file: 422 with its path, so the page offers Copy path."""

    def __init__(self, path: Path):
        super().__init__("Couldn't open an editor.")
        self.path = str(path)


def open_model(ws: Workspace, name: str, body: dict | None = None) -> dict:
    """POST /models/{name}/open (ml dev): opens the model's SQL file the way POST
    /open opens a metric's; {"file": "yaml"} the file that describes it. The name goes through the catalog: no path from the
    browser is ever opened."""
    from . import curation
    from .dashboard_api import NotFound, clip

    model = load(ws).model(name)
    if model is None:
        raise NotFound(f"No model named {clip(name)}.")
    root = curation.project_root(ws)
    file = model.get("yamlFile" if isinstance(body, dict) and body.get("file") == "yaml" else "sqlFile")
    if root is None or not file or ":" in file:
        raise ProjectError(f"ml can't tell which file defines {name} here. Run ml build, then try again.")
    from .devserver import app as devserver
    from .project import load_project

    project = load_project(root)
    found = devserver._on_disk(project, file).resolve()
    if not any(found.is_relative_to(Path(folder).resolve()) for folder in (root, project.pipeline)) or not found.is_file():
        raise ProjectError(f"{file} isn't in this project any more. Run ml build, then try again.")

    try:
        devserver._editor(found)
    except devserver.OpenFailed:
        raise OpenModelFailed(found) from None
    return {"opened": True, "path": str(found)}


# ---- ml metrics (PD-3.6; Part 12's ★, categories, --featured, --category, --kind) ---------------------------


def cli_metrics(ws: Workspace, search: str | None = None, tags: Iterable[str] = (), featured: bool = False,
                category: str | None = None, kind: str | None = None) -> dict:
    """What `ml metrics` lists: every visible metric, or those its flags keep, in
    the Metrics page's order (ranked when searching), with the counts its heading
    needs. `--format json` prints this."""
    filters: dict[str, Any] = {"limit": MAX_SEARCH_LIMIT}
    if tags:
        filters["tags"] = list(tags)
    if featured:
        filters["featured"] = True
    if category:
        filters["category"] = category
    if kind:
        filters["kind"] = kind.lower()
    found, metrics, cursor = None, [], None
    while True:
        page = _search(ws, search or "", **filters, **({"cursor": cursor} if cursor else {}))
        found = found or page
        metrics += page.metrics
        cursor = page.next_cursor
        if not cursor:
            break
    every = _search(ws, "", limit=1)
    featured_count = dict(every.facets.get("featured") or []).get("true", 0)
    return {"search": search or None, "tags": list(tags), "featured": featured, "category": category,
            "kind": kind.lower() if kind else None,
            "total": every.total, "featuredTotal": featured_count, "matched": len(metrics),
            "metrics": [{key: m.get(key) for key in ("name", "label", "format", "kind", "certified", "predicts", "madeBy",
                                                     "featured", "category", "tags", "matched", "score")} for m in metrics]}


def cli_lines(listed: dict) -> list[str]:
    """`ml metrics`' lines, from cli_metrics: a heading with the counts, then each
    metric (★ when featured) with its label, format, kind and what it predicts;
    grouped under categories unless searching, when each row ends with why it
    matched."""
    total, shown = listed["total"], listed["metrics"]
    searching = bool(listed.get("search"))
    narrowed = []
    if listed.get("tags"):
        narrowed.append(f"tag{'s' if len(listed['tags']) > 1 else ''} {', '.join(listed['tags'])}")
    if listed.get("kind"):
        narrowed.append(f"kind {listed['kind']}")
    if listed.get("category"):
        narrowed.append(f"category {listed['category']}")
    if not shown:
        what = f'match "{listed["search"]}"' if searching else "match"
        if narrowed:
            what += " with " + " and ".join(narrowed)
        if listed.get("featured"):
            what += " among the featured ones"
        return [f"  No metrics {what}. ml metrics lists all {total:,}."]
    metrics = "metric" if total == 1 else "metrics"
    if searching:
        verb = "matches" if len(shown) == 1 else "match"
        heading = f'{len(shown):,} of {total:,} {metrics} {verb} "{listed["search"]}"'
        heading += " · featured" if listed.get("featured") else ""
    elif listed.get("featured") and not narrowed:
        heading = f"{len(shown):,} featured of {total:,} {metrics}"
    elif listed.get("featured") or narrowed:
        heading = f"{len(shown):,} of {total:,} {metrics}" + (" · featured" if listed.get("featured") else "")
    else:
        featured = listed.get("featuredTotal") or 0
        heading = f"{total:,} {metrics}" + (f", {featured:,} featured" if featured else "")
    lines = [f"  ml metrics · {' · '.join([heading, *narrowed])}"]
    name_width = max(len(m["name"]) for m in shown) + 3
    label_width = min(max(len(str(m.get("label") or "")) for m in shown), 40) + 3

    def row(m: dict) -> str:
        star = "★" if m.get("featured") else " "
        label = str(m.get("label") or m["name"])
        label = label if len(label) <= 40 else label[:39] + "…"
        kind = str(m.get("kind") or "simple")
        extras = [kind] + (["certified"] if m.get("certified") else []) + \
            ([f"predicts {m['predicts']}"] if m.get("predicts") else []) + \
            ([f"predicted by {m['madeBy']}"] if m.get("madeBy") else [])
        return f"    {star} {m['name']:<{name_width}}{label:<{label_width}}{m.get('format') or ''!s:<10}{' · '.join(extras)}"

    if searching:  # ranked, each row ending with why it matched, in one column
        rows = [row(m) for m in shown]
        width = max(len(text) for text in rows) + 2
        return lines + [f"{text:<{width}}{(m.get('matched') or [''])[0]}".rstrip() for text, m in zip(rows, shown)]
    groups: dict[str, list[dict]] = {}
    for m in shown:
        groups.setdefault(m.get("category") or "Other", []).append(m)
    if list(groups) == ["Other"]:
        return lines + [row(m).rstrip() for m in shown]
    for name, members in groups.items():
        lines.append(f"  {name}")
        lines += [row(m).rstrip() for m in members]
    return lines


# ---- the two MCP tools (D25.5), and list_metrics' fields ---------------------------------------------------

DESCRIPTION_LIMIT = 200
SEARCH_GUIDE = ("In large projects, find metrics with search_metrics and read one with describe_metric before "
                "querying it.")


def search_metrics(
    workspace: Workspace,
    query: Annotated[str, Field(description="Words to look for in names, labels, synonyms, tags and descriptions, "
                                            "like churn or new customers. Empty lists every metric.",
                                max_length=200)] = "",
    tags: Annotated[list[str] | None, Field(description="Only metrics with every one of these tags.",
                                            max_length=20)] = None,
    limit: Annotated[int, Field(description="Most metrics to return, 1 to 50.", ge=1, le=50, strict=True)] = 20,
    featured: Annotated[bool | None, Field(description="true: only featured metrics; false: only the others.")] = None,
    category: Annotated[str | None, Field(description="Only metrics in this category, like Growth.",
                                          max_length=40)] = None,
) -> dict:
    """Finds metrics by words, best matches first: name, label, synonyms, tags, description and
    dimensions count, and small typos still match. matched says why each one matched
    (name, label, synonym: cancellations, tag: finance, dimension: Brand). Hidden metrics are
    left out. facets counts the matches' tags. Use it in projects with many metrics, then
    describe_metric to read one before querying it."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
        raise ProjectError("limit must be a whole number from 1 to 50.")
    filters: dict[str, Any] = {"limit": limit}
    if tags:
        if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
            raise ProjectError("tags is a list of tag names.")
        filters["tags"] = tags
    if featured is not None:
        filters["featured"] = featured
    if category:
        filters["category"] = category
    found = search(workspace, query or "", **filters)
    metrics = [{
        "name": m["name"], "label": m.get("label"), "description": _cut(m.get("description")),
        "format": m.get("format"), "kind": m.get("kind"), "tags": list(m.get("tags") or []),
        "predicted": bool(m.get("predicts")), "plan": m.get("plan") is not None,
        "certified": bool(m.get("certified")), "featured": bool(m.get("featured")),
        "category": m.get("category"), "matched": list(m.get("matched") or []),
    } for m in found.metrics]
    return {"query": query or "", "total": found.total, "metrics": metrics,
            "facets": {"tags": found.facets.get("tags", [])}, "truncated": found.total > len(metrics)}


def describe_metric(
    workspace: Workspace,
    name: Annotated[str, Field(description="A metric's name, as list_metrics or search_metrics give it.",
                               max_length=200)],
) -> dict:
    """Reads one metric in full: its definition in words, synonyms, tags, owner, whether it is
    certified, its grains and dimensions (what it can be grouped and filtered by), the semantic
    model and dbt model behind it, the dates its data covers, the dashboards and plans that use
    it, related metrics, and an example query whose metrics, group_by, grain and dates
    query_metrics takes as they are."""
    from .dashboard_api import NotFound

    if not isinstance(name, str) or not name:
        raise ProjectError("name is a metric's name.")
    try:
        return describe(workspace, name)
    except NotFound as missing:
        raise ProjectError(str(missing)) from None


def _cut(text: object, limit: int = DESCRIPTION_LIMIT) -> str:
    text = str(text or "")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _metric_fields(workspace: Workspace, info: Any) -> dict:
    """list_metrics' entries gain tags and certified (Part 11, P2-py item 2)."""
    entry = load(workspace).metric(info.name) or {}
    return {"tags": list(entry.get("tags") or []), "certified": bool(entry.get("certified"))}


def _register() -> None:
    from . import dashboard_api, tools
    from .dashboard_api import Route

    tools.register_tool(search_metrics, read_only=True, guide=SEARCH_GUIDE)
    if "describe_metric" not in tools.REGISTRY:  # curation registers it again with its guide sentence
        tools.register_tool(describe_metric, read_only=True)
    if _metric_fields not in tools.METRIC_FIELDS:
        tools.register_metric_fields(_metric_fields)
    # GET /metrics and /metrics/{name}: P1-api's rows, replaced by ones that keep its entries and add D25's fields.
    dashboard_api.register_route(Route("GET", "/metrics", metrics_route, "local and cloud", "explore"))
    dashboard_api.register_route(Route("GET", "/metrics/{name}", metric_route, "local and cloud", "explore"))


_register()

