"""`ml build --bundle DIR`: copies what a build made into one folder, so another
machine can serve it without the project, dbt or the ML code.

A bundle holds the warehouse, the metrics (dbt's semantic manifest) and the
dashboard files, plus bundle.json saying what is in it. The hosted service builds
each push in a separate job and uploads this folder; its API then opens it with
`Workspace.for_bundle`, locked.

The warehouse keeps its own file name, because DuckDB names the database after
the file and the compiled SQL refers to that name.
"""

from __future__ import annotations

import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .dashboards import load_all
from .engine import Engine
from .project import Project, ProjectError

FILE = "bundle.json"
MANIFEST = "semantic_manifest.json"
DASHBOARDS = "dashboards"
_WAREHOUSE = re.compile(r"^[A-Za-z0-9_.-]+\.duckdb$")


def check_target(project: Project, folder: Path) -> Path:
    """Refuses a folder that holds anything but an earlier bundle, before a build
    starts, because the bundle replaces the whole folder."""
    folder = folder.resolve()
    if folder == project.root or folder in project.root.parents:
        raise ProjectError(f"--bundle {folder} would replace the project itself. Pick a new folder, like ./bundle.")
    if folder.is_file():
        raise ProjectError(f"--bundle {folder} is a file. Pick a folder.")
    if folder.is_dir() and any(folder.iterdir()) and not (folder / FILE).is_file():
        raise ProjectError(
            f"--bundle {folder} has files in it and isn't a bundle (no {FILE}).\n"
            "ml replaces only a folder it made itself. Pick a new or empty folder."
        )
    return folder


def write_bundle(project: Project, folder: Path) -> dict:
    """Copies the built warehouse, metrics and dashboards into a fresh folder."""
    folder = check_target(project, folder)
    engine = Engine(project.manifest, project.warehouse)
    dashboards = load_all(project)
    if folder.exists():
        shutil.rmtree(folder)
    (folder / DASHBOARDS).mkdir(parents=True)
    shutil.copy2(project.warehouse, folder / project.warehouse.name)
    shutil.copy2(project.manifest, folder / MANIFEST)
    for path in sorted(project.dashboards.glob("*.yml")):
        shutil.copy2(path, folder / DASHBOARDS / path.name)
    info = {
        "ml_version": __version__,
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "project": project.name,
        "warehouse": project.warehouse.name,
        "metrics": list(engine.metrics),
        "dashboards": [d.name for d in dashboards],
    }
    (folder / FILE).write_text(json.dumps(info, indent=2) + "\n")
    return info


def read_bundle(folder: Path) -> dict:
    """Reads bundle.json. A bundle comes from a build of someone else's code, so
    the warehouse name is checked to be a plain file name inside the folder."""
    path = folder / FILE
    if not path.is_file():
        raise ProjectError(f"{folder} isn't a bundle: it has no {FILE}. Make one with `ml build --bundle DIR`.")
    try:
        info = json.loads(path.read_text())
    except json.JSONDecodeError as error:
        raise ProjectError(f"{path} isn't valid JSON (line {error.lineno}). Make the bundle again.") from error
    warehouse = info.get("warehouse") if isinstance(info, dict) else None
    if not isinstance(warehouse, str) or not _WAREHOUSE.match(warehouse):
        raise ProjectError(f"{path}: warehouse must be a file name like warehouse.duckdb. Make the bundle again.")
    return info
