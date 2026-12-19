"""`ml ingest`: loads raw data with dlt into data/raw.duckdb (track P3).

This first version holds the hooks `ml build` calls, so that P3 fills this file
and never edits build.py:

- `prepare_for_build`, before the pipeline step: loads a source's offline sample
  when it has no data yet, and says so through `say`;
- `check_pipeline`, after the pipeline step: refuses a view that reads ingested
  data (the engine and the cloud read the warehouse without data/raw.duckdb);
- `build_info`: what build.json and bundle.json record about each source.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from .files import ProjectError

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target


def run(args) -> None:
    """`ml ingest [SOURCE ...] [--full-refresh] [--target NAME]`."""
    raise ProjectError("ml ingest isn't built yet in this branch.")


def prepare_for_build(project: Project, target: Target, say: Callable[[str], None]) -> list[str]:
    """Loads offline samples for sources with no data yet; returns their names."""
    return []


def check_pipeline(project: Project, target: Target, dbt_manifest: dict) -> None:
    """Refuses views over ingested data, with the file and the fix."""
    return None


def build_info(project: Project, target: Target) -> list[dict]:
    """[{"source", "sample", "loaded_at", "tables"}] for build.json."""
    return []
