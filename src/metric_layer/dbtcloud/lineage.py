"""Lineage from dbt Cloud's Discovery API (contract Part 12, NEW-1.4, NEW-1.5).

`ml dbt-cloud sync` reads the environment's semantic models and applied models
(`environment(id) { definition { semanticModels } applied { models } }`, pages of
500) and writes lineage.json in the shape P7 serves for a build (2.4.10):
metric -> semantic model -> model -> upstream models, seeds, snapshots and
sources. Field names are confirmed on a real account later (V-CS3); when they
differ, or the token lacks the Metadata Only permission, lineage is skipped with
a sentence, never failed.

Nodes name no file: they live in dbt Cloud's project, not in this repository.
"""

from __future__ import annotations

from typing import Callable, Iterable, Mapping

from ..planner import is_name
from .client import Client, DbtCloudError

FORMAT = 1
KINDS = ("metric", "semantic_model", "model", "seed", "snapshot", "source")
MAX_PAGES = 200
SKIPPED_TOKEN = "the token can't read the Discovery API (Metadata Only permission)."
SKIPPED_HOST = "Set discovery_host (dbt Cloud › Account settings › Access URLs) to see lineage."


class Skipped(Exception):
    """Lineage was skipped; the message says why."""


def fetch(client: Client, deadline: float | None = None,
          on_page: Callable[[str, int, int], None] | None = None) -> tuple[list[dict], list[dict]]:
    """(semantic models, models) from the Discovery API. Raises Skipped when it
    can't be read."""
    if not client.settings.discovery_host:
        raise Skipped(SKIPPED_HOST)
    found: dict[str, list[dict]] = {"semantic_models": [], "models": []}
    try:
        for kind in found:
            after, page = None, 0
            while page < MAX_PAGES:
                page += 1
                if deadline is not None and client._clock() >= deadline:
                    raise client.deadline_error()
                result = client.discovery_page(kind, after)
                edges = result.get("edges") if isinstance(result, dict) else None
                found[kind] += [e["node"] for e in edges or [] if isinstance(e, dict) and isinstance(e.get("node"), dict)]
                if on_page is not None:
                    on_page(kind, page, len(found[kind]))
                info = result.get("pageInfo") or {}
                if not info.get("hasNextPage") or not info.get("endCursor"):
                    break
                after = str(info["endCursor"])
    except DbtCloudError as error:
        if error.kind == "token":
            raise Skipped(SKIPPED_TOKEN) from None
        if error.kind == "deadline":
            raise
        raise Skipped(f"the Discovery API didn't answer as ml expects ({error})") from None
    return found["semantic_models"], found["models"]


def graph(snapshot: Mapping, semantic_models: Iterable[Mapping], models: Iterable[Mapping]) -> dict:
    """lineage.json: {"format", "nodes", "edges"}, from the snapshot (metrics and
    their semantic models) and the Discovery API's semantic models (for their
    parents) and applied models."""
    semantic_models, models = list(semantic_models), list(models)
    nodes: dict[str, dict] = {}
    edges: set[tuple[str, str]] = set()
    by_unique: dict[str, str] = {}

    def add(node: dict) -> str:
        nodes.setdefault(node["id"], node)
        return node["id"]

    for model in snapshot.get("semantic_models") or []:
        add({"id": f"semantic_model.{model['name']}", "kind": "semantic_model", "name": model["name"], "file": None,
             "link": f"/models/{model['name']}"})
    for metric in snapshot.get("metrics") or []:
        node = add({"id": f"metric.{metric['name']}", "kind": "metric", "name": metric["name"],
                    "label": metric.get("label") or metric["name"], "tags": [], "file": None})
        inputs = [ref["name"] for ref in (metric.get("type_params") or {}).get("inputs") or [] if is_name(ref.get("name"))]
        for name in inputs:  # a metric made of others is drawn from them, as dbt's own graph has it
            edges.add((f"metric.{name}", node))
        for model in metric.get("semantic_models") or [] if not inputs else []:
            if f"semantic_model.{model}" in nodes:
                edges.add((f"semantic_model.{model}", node))
    for model in models:
        name = model.get("name")
        if not is_name(name):
            continue
        node = add({"id": f"model.{name}", "kind": "model", "name": name, "file": None,
                    "materialized": model.get("materializedType") if isinstance(model.get("materializedType"), str)
                    else None, "link": f"/models/{name}"})
        if isinstance(model.get("uniqueId"), str):
            by_unique[model["uniqueId"]] = node
    for model in models:  # upstream of each model: models, seeds, snapshots and sources
        child = by_unique.get(model.get("uniqueId")) if isinstance(model.get("uniqueId"), str) else None
        if child is None:
            continue
        for parent in model.get("parents") or []:
            parent_id = _parent(parent, nodes, by_unique)
            if parent_id is not None:
                edges.add((parent_id, child))
    for model in semantic_models:
        child = f"semantic_model.{model.get('name')}"
        if child not in nodes:
            continue
        for parent in model.get("parents") or []:
            parent_id = _parent(parent, nodes, by_unique)
            if parent_id is not None:
                edges.add((parent_id, child))
    edges = {(a, b) for a, b in edges if a in nodes and b in nodes}
    return {"format": FORMAT, "nodes": sorted(nodes.values(), key=lambda n: (KINDS.index(n["kind"]), n["id"])),
            "edges": sorted([list(e) for e in edges])}


def _parent(parent: object, nodes: dict, by_unique: Mapping[str, str]) -> str | None:
    if not isinstance(parent, Mapping):
        return None
    unique = parent.get("uniqueId")
    if isinstance(unique, str) and unique in by_unique:
        return by_unique[unique]
    kind = str(parent.get("resourceType") or "").lower()
    name = parent.get("name")
    if kind not in ("model", "seed", "snapshot", "source") or not isinstance(name, str):
        return None
    shown = name if kind == "source" else name
    if kind != "source" and not is_name(name):
        return None
    if kind == "source" and not all(is_name(part) for part in name.split(".")):
        return None
    node_id = f"{kind}.{shown}"
    nodes.setdefault(node_id, {"id": node_id, "kind": kind, "name": shown, "file": None})
    return node_id


def counts(semantic_models: list[dict], models: list[dict]) -> str:
    """'88 semantic models, 380 measures, 140 models'."""
    measures = sum(len(m.get("measures") or []) for m in semantic_models)
    parts = [(len(semantic_models), "semantic model"), (measures, "measure"), (len(models), "model")]
    return ", ".join(f"{n:,} {word}{'s' * (n != 1)}" for n, word in parts)
