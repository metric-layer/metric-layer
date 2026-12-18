"""Finds an ml project and reads its ml.yml.

A project is the folder that holds ml.yml. Every command except `ml setup` works
from anywhere inside it, the way git does.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

CONFIG_FILE = "ml.yml"


class ProjectError(Exception):
    """A problem the user can fix: printed as is, without a traceback."""


@dataclass(frozen=True)
class Project:
    root: Path
    name: str
    pipeline: Path
    predictions: Path
    dashboards: Path
    warehouse: Path

    @property
    def manifest(self) -> Path:
        """The metrics file dbt writes on every parse or build."""
        return self.pipeline / "target" / "semantic_manifest.json"

    @property
    def building_warehouse(self) -> Path:
        # Same file name in another folder: DuckDB names the database after the
        # file, and compiled SQL refers to that name, so it must not change.
        return self.warehouse.parent / "building" / self.warehouse.name


def find_project(start: Path | None = None) -> Project:
    here = (start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        if (folder / CONFIG_FILE).is_file():
            return load_project(folder)
    raise ProjectError(
        "No ml.yml here or in any folder above.\n"
        "Run `ml setup <name>` to create a project, or cd into one."
    )


def load_project(root: Path) -> Project:
    config = yaml.safe_load((root / CONFIG_FILE).read_text()) or {}
    warehouse = config.get("warehouse") or {}
    if warehouse.get("type", "duckdb") != "duckdb":
        raise ProjectError(
            f"{CONFIG_FILE}: warehouse type {warehouse.get('type')!r} isn't supported yet. "
            "Only duckdb works for now."
        )
    return Project(
        root=root,
        name=str(config.get("name") or root.name),
        pipeline=root / config.get("pipeline", "pipeline"),
        predictions=root / config.get("predictions", "predictions"),
        dashboards=root / config.get("dashboards", "dashboards"),
        warehouse=root / warehouse.get("path", "data/warehouse.duckdb"),
    )
