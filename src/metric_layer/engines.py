"""Which engine serves which kind of warehouse (contract Part 12, 12.5.1 item 7).

`Workspace.engine()` asks this registry for the factory of its warehouse type
and calls it with the workspace. DuckDB and Snowflake are served by MetricFlow
(engine.py), as before this registry existed; CS1 registers `dbt_cloud`:

    from metric_layer import engines
    engines.register("dbt_cloud", lambda workspace: DbtCloudEngine(...))

Created by F0-seams-11 with the workspace's seams; frozen with workspace.py.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any, Callable

from .files import ProjectError

if TYPE_CHECKING:
    from .workspace import Workspace

EngineFactory = Callable[["Workspace"], Any]

_factories: dict[str, EngineFactory] = {}
_lock = threading.Lock()


def register(kind: str, factory: EngineFactory) -> None:
    """Serves workspaces whose warehouse type is `kind` with `factory(workspace)`.
    Registering a kind again replaces its factory."""
    if not isinstance(kind, str) or not kind or not callable(factory):
        raise ValueError("register needs a warehouse type and a function that makes its engine.")
    with _lock:
        _factories[kind] = factory


def factory(kind: str) -> EngineFactory | None:
    with _lock:
        return _factories.get(kind)


def kinds() -> list[str]:
    with _lock:
        return sorted(_factories)


def create(workspace: Workspace) -> Any:
    """The engine for a workspace's warehouse type."""
    from . import extensions

    extensions.load()  # CS1's dbt_cloud engine registers when dbtcloud is imported
    make = factory(workspace.kind)
    if make is None:
        raise ProjectError(f"Serving {workspace.kind} isn't built yet in this branch.")
    return make(workspace)


def _metricflow(workspace: Workspace) -> Any:
    from .engine import Engine

    return Engine(workspace.manifest, workspace.warehouse)


register("duckdb", _metricflow)
register("snowflake", _metricflow)
