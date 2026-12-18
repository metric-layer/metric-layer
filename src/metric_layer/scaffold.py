"""`ml setup`: copies the sample project into a new folder.

The template ships inside the package, so setup works offline and always matches
the installed version of ml.
"""

from __future__ import annotations

import shutil
from pathlib import Path

from .project import ProjectError

TEMPLATE = Path(__file__).parent / "template"

# Stored under other names so packaging tools don't treat them as their own.
RENAMES = {"gitignore": ".gitignore"}
NAMED_FILES = ("ml.yml", "README.md")


def create_project(target: Path) -> Path:
    target = target.resolve()
    if target.exists() and any(target.iterdir()):
        raise ProjectError(f"{target} already exists and isn't empty.")

    shutil.copytree(
        TEMPLATE,
        target,
        dirs_exist_ok=True,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "target", "data", "logs"),
    )
    for stored, real in RENAMES.items():
        if (target / stored).exists():
            (target / stored).rename(target / real)
    for name in NAMED_FILES:
        path = target / name
        path.write_text(path.read_text().replace("__NAME__", target.name))
    return target
