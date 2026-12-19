"""Lineage: each metric's semantic model, the model behind it, and everything
upstream, written by `ml build` to the target's folder as lineage.json for the
Metrics catalog (2.4.10, track P7).

This first version is the hook build.py calls; P7 fills it.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target


def write(project: Project, target: Target, dbt_manifest: dict) -> None:
    """Writes lineage.json for the build being finished, to
    `target.building / "lineage.json"`; the build moves it into the target's folder
    with the warehouse, the metrics and build.json, and only if every step passed.
    Nothing yet."""
    return None
