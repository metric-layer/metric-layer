"""Lineage: how everything in a project connects, from the data that comes in to the dashboards.

`ml build` writes lineage.json into the target's folder (2.4.10), from dbt's manifest: each source,
seed, model and snapshot, the semantic models on them and the metrics counted from those, with an
edge for each step the data takes. The project's own Python files (@model) and its forecasts stand
between the metrics they read and the tables they make. `ml dbt-cloud sync` writes the same file
from the Discovery API (dbtcloud/lineage.py).

GET /lineage answers the whole graph as a page explores it: the semantic models folded into their
tables, and what the build's other files know added: what a table is for (its role), its rows, the
links that join it to other tables, and the dashboards each metric is on. A project with hundreds
of tables is some 100 KB, so a page can walk it without asking again.
GET /metrics/{name}/lineage answers one metric with everything upstream of it.
"""

from __future__ import annotations

import json
from collections import defaultdict
from typing import TYPE_CHECKING, Iterable

from .workspace import Workspace  # the server reads the routes' types when it starts

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target

FILE = "lineage.json"
FORMAT = 1
KINDS = ("metric", "semantic_model", "model", "seed", "snapshot", "forecast", "python", "source")
TABLES = ("model", "seed", "snapshot")


def write(project: Project, target: Target, dbt_manifest: dict) -> None:
    """Writes lineage.json for the build being finished, to `target.building`; the build moves it
    into the target's folder with the rest, and only if every step passed."""
    from . import models
    from .predictions import load_predictions

    data = graph(dbt_manifest or {}, files=models.files(project), reads=models.reads(project),
                 forecasts={p.name: p.metric for p in load_predictions(project)})
    out = target.building / FILE
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8", newline="\n")


def graph(manifest: dict, *, files: dict[str, str] | None = None, reads: dict[str, list[str]] | None = None,
          forecasts: dict[str, str] | None = None) -> dict:
    """{"format", "nodes", "edges"} from dbt's manifest. `files`: the Python file that makes each
    @model output, `reads`: the metrics each asked for, `forecasts`: the metric each one predicts."""
    from .predictions import SOURCE

    files, reads, forecasts = files or {}, reads or {}, forecasts or {}
    nodes: dict[str, dict] = {}
    edges: set[tuple[str, str]] = set()
    ids: dict[str, str] = {}  # dbt's unique_id -> ours

    def add(node: dict, unique: str | None = None) -> str:
        nodes.setdefault(node["id"], node)
        if unique:
            ids[unique] = node["id"]
        return node["id"]

    def each(section: str) -> Iterable[tuple[str, dict]]:
        found = manifest.get(section)
        return [(k, v) for k, v in found.items() if isinstance(v, dict) and v.get("name")] if isinstance(found, dict) else []

    for unique, source in each("sources"):
        table = str(source["name"])
        if source.get("source_name") == SOURCE and table in files:  # what a Python file of the project's own made
            node = add({"id": f"python.{files[table]}", "kind": "python", "name": files[table], "file": files[table], "writes": []}, unique)
            nodes[node]["writes"].append(table)  # the tables this file writes: a page names it for its table, not its file
            edges |= {(f"metric.{metric}", node) for metric in reads.get(table, [])}
        elif source.get("source_name") == SOURCE and table in forecasts:
            node = add({"id": f"forecast.{table}", "kind": "forecast", "name": table, "file": "predictions/predictions.yml"}, unique)
            edges.add((f"metric.{forecasts[table]}", node))
        else:
            name = f"{source.get('source_name')}.{table}"
            add({"id": f"source.{name}", "kind": "source", "name": name, "file": _file(source.get("original_file_path")),
                 **({"description": str(source["description"])} if source.get("description") else {}),
                 **({"relation": str(source["relation_name"])} if source.get("relation_name") else {})}, unique)
    for unique, node in each("nodes"):
        kind = node.get("resource_type")
        if kind in TABLES:
            add({"id": f"{kind}.{node['name']}", "kind": kind, "name": node["name"], "file": _file(node.get("original_file_path")),
                 "materialized": (node.get("config") or {}).get("materialized")}, unique)
    for unique, model in each("semantic_models"):
        add({"id": f"semantic_model.{model['name']}", "kind": "semantic_model", "name": model["name"],
             "file": _file(model.get("original_file_path"))}, unique)
    for unique, metric in each("metrics"):
        add({"id": f"metric.{metric['name']}", "kind": "metric", "name": metric["name"], "label": metric.get("label") or metric["name"],
             "file": _file(metric.get("original_file_path"))}, unique)
    for section in ("nodes", "semantic_models", "metrics"):
        for unique, node in each(section):
            if unique in ids:
                edges |= {(ids[parent], ids[unique]) for parent in (node.get("depends_on") or {}).get("nodes") or [] if parent in ids}
    return {"format": FORMAT, "nodes": sorted(nodes.values(), key=lambda n: (KINDS.index(n["kind"]), n["id"])),
            "edges": sorted([list(e) for e in edges if e[0] in nodes and e[1] in nodes and e[0] != e[1]])}


def _file(path: object) -> str | None:
    from .catalog import _file as named

    return named(path)


# ---- serving ----------------------------------------------------------------------------------------


def load(ws: Workspace) -> dict:
    """The build's lineage.json; for a build from before it was written, what catalog.json knows of
    it (tables, metrics and dashboards, without sources)."""
    from . import catalog

    try:
        data = json.loads(catalog.file_for(ws).with_name(FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        data = None
    if isinstance(data, dict) and data.get("format") == FORMAT and isinstance(data.get("nodes"), list) and isinstance(data.get("edges"), list):
        return data
    held = catalog.load(ws)
    nodes, edges = [], []
    kinds = {m["name"]: m.get("resourceType") if m.get("resourceType") in TABLES else "model" for m in held.models}
    for model in held.models:
        nodes.append({"id": f"{kinds[model['name']]}.{model['name']}", "kind": kinds[model["name"]], "name": model["name"], "file": model.get("sqlFile")})
        edges += [[f"{kinds[p]}.{p}", nodes[-1]["id"]] for p in model.get("parents") or [] if p in kinds]
    names = {m["name"] for m in held.metrics}
    for metric in held.metrics:
        nodes.append({"id": f"metric.{metric['name']}", "kind": "metric", "name": metric["name"], "label": metric.get("label"), "file": metric.get("file")})
        inputs = [name for name in metric.get("inputs") or [] if name in names]
        edges += [[f"metric.{name}", nodes[-1]["id"]] for name in inputs]
        if not inputs and metric.get("model") in kinds:
            edges.append([f"{kinds[metric['model']]}.{metric['model']}", nodes[-1]["id"]])
    return {"format": FORMAT, "nodes": nodes, "edges": edges}


def project_lineage(ws: Workspace) -> dict:
    """GET /lineage: {"nodes", "edges", "links"} for a page to walk.

    A node: id, kind (source, seed, model, snapshot, python, forecast, metric, dashboard), name, label,
    description, file. A table adds role, rows, metrics (how many are counted from it), materialized
    and predicted; a raw table adds relation, where the build knows it; a Python file adds writes, the
    tables it writes; a metric adds format, featured, predicted, category, metricKind (dbt's type:
    simple, ratio, derived, cumulative or conversion) and expression (how it is calculated, in
    words). An edge goes the way the data does. A link is a join: {"from", "to",
    "column", "key", "entity", "kind"}, from the table that points to the one it points at."""
    from . import calculation, catalog, curation, dashboard_api
    from . import relationships

    data = load(ws)
    held = catalog.load(ws)
    placed = curation.resolve(ws, catalog=held).metrics
    tables = {m["name"]: m for m in held.models}
    metrics = {m["name"]: m for m in held.metrics}
    fold = {}  # a semantic model -> the table it is on
    kind_of = {node["id"]: node["kind"] for node in data["nodes"]}
    for a, b in data["edges"]:
        if kind_of.get(b) == "semantic_model" and kind_of.get(a) in TABLES:
            fold[b] = a
    nodes: dict[str, dict] = {}
    for node in data["nodes"]:
        kind, name = node["kind"], node["name"]
        if node["id"] in fold:
            continue
        shown = {"id": node["id"], "kind": kind, "name": name, "label": node.get("label") or name,
                 "description": node.get("description") or "", "file": node.get("file")}
        if kind == "source" and node.get("relation"):
            shown["relation"] = node["relation"]
        if kind == "python" and node.get("writes"):
            shown["writes"] = list(node["writes"])
        if kind in TABLES:
            model = tables.get(name) or {}
            shown.update(description=model.get("description") or "", role=model.get("role") or catalog.role_of(kind, model),
                         rows=model.get("rowsAbout"), metrics=len(catalog._shown_metrics(model, held)),
                         materialized=model.get("materialized") or node.get("materialized"),
                         predicted=bool(model.get("madeBy")) or _makes_forecast(name, metrics))
        elif kind == "metric":
            metric = metrics.get(name) or {}
            if metric.get("hidden"):
                continue
            place = placed.get(name)
            shown.update(label=metric.get("label") or shown["label"], description=metric.get("description") or "", format=metric.get("format"),
                         featured=bool(place and place.featured), predicted=catalog._predicted(metric),
                         category=place.category if place and place.category_from else None, metricKind=metric.get("kind"),
                         expression=_said(calculation, ws, name))
        nodes[node["id"]] = shown
    edges = {(fold.get(a, a), fold.get(b, b)) for a, b in data["edges"]}
    for metric, names in dashboard_api._dashboards_using(ws).items():
        for board in names:
            node = nodes.get(f"dashboard.{board}") or _dashboard(ws, board)
            nodes[node["id"]] = node
            edges.add((f"metric.{metric}", node["id"]))
    links = [{"from": f"model.{link['from']['model']}", "to": f"model.{link['to']['model']}", "column": link["from"]["column"],
              "key": link["to"]["column"], "entity": link["entity"], "kind": link["kind"]} for link in relationships.map(ws)["links"]]
    return {"nodes": list(nodes.values()), "edges": sorted([a, b] for a, b in edges if a != b and a in nodes and b in nodes),
            "links": [link for link in links if link["from"] in nodes and link["to"] in nodes]}


def _said(calculation, ws: Workspace, name: str) -> str:
    """How a metric is calculated, in words, as the Metrics list writes it; nothing when it can't be said."""
    try:
        return calculation.words(ws, name) or ""
    except Exception:  # noqa: BLE001 - one metric that can't be put in words leaves the graph whole
        return ""


def _makes_forecast(name: str, metrics: dict[str, dict]) -> bool:
    return any(m.get("model") == name and m.get("predicts") for m in metrics.values())


def _dashboard(ws: Workspace, name: str) -> dict:
    from . import dashboard_api

    parsed = dashboard_api._parse(ws.store.read(name) or "", name, ws.store.where(name))
    return {"id": f"dashboard.{name}", "kind": "dashboard", "name": name, "label": parsed.title or name,
            "description": parsed.description or "", "file": None}


def metric_lineage(ws: Workspace, name: str) -> dict:
    """GET /metrics/{name}/lineage: the metric and everything upstream of it, as lineage.json has it."""
    from . import dashboard_api

    if name not in dashboard_api._engine(ws).metrics:
        raise dashboard_api.NotFound(f"No metric named {dashboard_api.clip(name)}.")
    data = load(ws)
    above = defaultdict(list)
    for a, b in data["edges"]:
        above[b].append(a)
    seen, pending = set(), [f"metric.{name}"]
    while pending:
        current = pending.pop()
        if current not in seen:
            seen.add(current)
            pending += above[current]
    return {"metric": name, "nodes": [n for n in data["nodes"] if n["id"] in seen],
            "edges": [e for e in data["edges"] if e[0] in seen and e[1] in seen]}


def _register() -> None:
    from .dashboard_api import Route, register_route

    register_route(Route("GET", "/lineage", project_lineage, "local and cloud", "explore"))
    register_route(Route("GET", "/metrics/{name}/lineage", metric_lineage, "local and cloud", "explore"))


_register()
