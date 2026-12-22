"""The metric catalog: catalog.json, search and describe (contract Part 11, D25).

A stub from F0-seams-11 that keeps today's behaviour: no catalog.json is written,
and the catalog is built from the engine's metrics, as D25.3 says old bundles get
(no tags, group or data ranges). PD5 owns this module from that commit on and
adds the file, search and describe behind the same calls.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .files import ProjectError

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target
    from .workspace import Workspace

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"

FORMAT = 1


@dataclass(frozen=True)
class Catalog:
    """catalog.json's content (D25.3): metric entries in its camelCase keys, and models (D15.3)."""

    metrics: tuple[dict, ...]
    models: tuple[dict, ...] = ()
    format: int = FORMAT
    source: str = "manifest"  # "file" once catalog.json is written; "manifest" for the fallback


@dataclass(frozen=True)
class SearchResult:
    total: int
    metrics: tuple[dict, ...]
    facets: dict = field(default_factory=dict)
    next_cursor: str | None = None


def write(project: Project, target: Target, dbt_manifest: dict, engine: Any) -> str | None:
    """Writes catalog.json for this build (hook 5 of ml build). The stub writes nothing."""
    return None


def path(target: Target) -> Path:
    """Where a build's catalog.json lives (the target's data folder)."""
    return target.folder / "catalog.json"


def load(ws: Workspace) -> Catalog:
    """The workspace's catalog: built from the engine's metrics (the stub)."""
    engine = ws.engine()
    metrics = []
    for name, info in engine.metrics.items():
        meta = info.meta or {}
        metrics.append({
            "name": name,
            "label": info.label,
            "description": info.description,
            "kind": info.kind,
            "agg": info.agg,
            "format": info.format,
            "baseGrain": info.base_grain,
            "predicts": info.predicts,
            "hidden": bool(meta.get("hidden", False)),
        })
    return Catalog(metrics=tuple(metrics))


SEARCH_LIMIT, MAX_SEARCH_LIMIT = 50, 200
SEARCH_FIELDS = {"kind": "kind", "format": "format", "predicted": "predicts"}  # what the stub's entries carry
NOT_YET = ("tag", "group", "model", "certified", "plan")  # PD5's facets


def search(ws: Workspace, query: str = "", **filters: Any) -> SearchResult:
    """`GET /metrics?search=...` (11.6.5 P1-api item 8). The stub: a case-insensitive
    substring of the name or label, kind, format and predicted as given, hidden
    metrics left out, in the metrics' order, `limit` (50, at most 200) at a time
    from `cursor`. PD5 adds the facets and the other filters behind this call."""
    for key in NOT_YET:
        if filters.get(key) not in (None, "", [], ()):
            raise ProjectError(f"Searching metrics by {key} isn't built yet in this branch.")
    unknown = sorted(set(filters) - set(SEARCH_FIELDS) - set(NOT_YET) - {"limit", "cursor", "search"})
    if unknown:
        raise ProjectError(f"Metrics can't be searched by {unknown[0]}.")
    text = str(filters.get("search") or query or "").strip().lower()
    try:
        limit = SEARCH_LIMIT if filters.get("limit") in (None, "") else int(filters["limit"])
        start = int(filters.get("cursor") or 0)
    except (TypeError, ValueError):
        raise ProjectError("limit and cursor are whole numbers.") from None
    if not 1 <= limit <= MAX_SEARCH_LIMIT or start < 0:
        raise ProjectError(f"limit is a whole number from 1 to {MAX_SEARCH_LIMIT}, and cursor one from 0.")
    found = []
    for entry in load(ws).metrics:
        if entry.get("hidden"):
            continue
        if text and text not in str(entry["name"]).lower() and text not in str(entry.get("label") or "").lower():
            continue
        if any(filters.get(key) not in (None, "") and _matches(entry.get(field), filters[key])
               is False for key, field in SEARCH_FIELDS.items()):
            continue
        found.append(entry)
    page = found[start : start + limit]
    more = start + limit < len(found)
    return SearchResult(total=len(found), metrics=tuple(page), next_cursor=str(start + limit) if more else None)


def _matches(value: object, wanted: object) -> bool:
    if isinstance(value, bool) or wanted in ("true", "false"):
        return bool(value) == (str(wanted).lower() == "true" if isinstance(wanted, str) else bool(wanted))
    return str(value) == str(wanted)


def describe(ws: Workspace, name: str) -> dict:
    raise ProjectError("Describing a metric isn't built yet in this branch.")
