"""dbt Cloud's Semantic Layer as a source (contract Part 12, NEW-1).

A `dbt_cloud` target, or a dbt Cloud environment in the cloud, reads its metrics
from dbt Cloud through a second engine behind the Workspace (2.0 rule 4), so
every surface keeps working unchanged:

- sync.py: `ml dbt-cloud sync`, which fetches the environment's metrics, saved
  queries and (from the Discovery API) lineage into data/targets/<name>/;
- snapshot.py: the synced metadata, sl_snapshot.json;
- engine.py: DbtCloudEngine, P1-api's EngineAPI over the snapshot and the API;
- client.py: the GraphQL client, its host checks, retries and sentences;
- where.py: the writer of text values into dbt Cloud's where templates;
- lineage.py: the Discovery API's models as lineage.json;
- fake.py: a fake server on 127.0.0.1 for tests and demos.

Importing this package registers the engine for warehouse type dbt_cloud; it is
imported at start by extensions.load(), never by importing metric_layer.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .. import engines
from ..files import ProjectError

if TYPE_CHECKING:
    from ..workspace import Workspace


def _engine(workspace: Workspace) -> Any:
    """The engine for a dbt Cloud workspace: its snapshot, settings and limits. A
    project's own workspace (ml dev, ml query, ml mcp) says DBT_CLOUD_TOKEN in its
    sentences; a bundle's (the cloud's), the environment's settings."""
    from ..targets import DbtCloudSettings
    from .engine import DbtCloudEngine

    settings = workspace.credentials
    if not isinstance(settings, DbtCloudSettings):
        raise ProjectError("Serving dbt Cloud needs the environment's dbt Cloud settings.")
    return DbtCloudEngine(workspace.manifest, settings, workspace.limits, local=workspace.folder is None)


engines.register("dbt_cloud", _engine)
