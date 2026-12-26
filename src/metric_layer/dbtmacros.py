"""The dbt macros ml brings to a project: today, fiscal years and where snapshots go.

They are ml's code, so a project doesn't carry them. Before each dbt command ml writes the ones the
project uses to <first macro path>/ml/ (git-ignored, header-marked, like the generated model folders):

- ml_today.sql: ml_today(), today in the project's zone;
- ml_calendar.sql: ml_fiscal_columns(day), the daily time spine's fiscal columns (docs/calendars.md);
- ml_snapshots.sql: ml_snapshot_database() and ml_snapshot_schema() (docs/dbt-steps.md).

A project that has a macro of the same name keeps its own: dbt refuses two, and projects made by ml
0.4 and earlier hold copies of these files. One that uses none of them gets no file.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import TYPE_CHECKING, Iterator

if TYPE_CHECKING:
    from .project import Project

SHIPPED = Path(__file__).parent / "dbt_macros"
HEADER = "{#- Written by ml before it runs dbt, because this project uses it. Edits here are lost. -#}\n"
NAMES = {
    "ml_today.sql": ("ml_today",),
    "ml_calendar.sql": ("ml_fiscal_columns",),
    "ml_snapshots.sql": ("ml_snapshot_database", "ml_snapshot_schema"),
}
SKIPPED = frozenset({"dbt_packages", "dbt_modules", "node_modules", "target", "logs", "venv", "env", "site-packages"})
_DEFINED = re.compile(r"\{%-?\s*macro\s+(ml_\w+)\s*\(")
_CALLED = re.compile(r"\b(ml_\w+)\s*\(")


def write(project: Project) -> list[Path]:
    """Writes the macros the project uses and doesn't have, removes those ml wrote that it no
    longer needs, and returns the files that are there now. A file that is already right keeps its
    time, so nothing that watches the folder sees a change."""
    from .snowswap import _macro_folders

    folder = _macro_folders(project)[0] / "ml"
    called, defined = _names(project.pipeline)
    kept = []
    for file, names in NAMES.items():
        path = folder / file
        if defined.isdisjoint(names) and not called.isdisjoint(names):
            text = HEADER + (SHIPPED / file).read_text(encoding="utf-8")
            if _read(path) != text:
                folder.mkdir(parents=True, exist_ok=True)
                path.write_text(text, encoding="utf-8", newline="\n")
            kept.append(path)
        elif _read(path).startswith(HEADER):
            path.unlink(missing_ok=True)
    return kept


def _names(pipeline: Path) -> tuple[set[str], set[str]]:
    """The ml_ macros the project's own files call, and the ones they define."""
    called: set[str] = set()
    defined: set[str] = set()
    for path in _files(pipeline):
        text = _read(path)
        if "ml_" not in text or text.startswith(HEADER):
            continue
        mine = set(_DEFINED.findall(text))
        defined |= mine
        called |= set(_CALLED.findall(text)) - mine
    return called, defined


def _files(pipeline: Path) -> Iterator[Path]:
    for here, folders, files in os.walk(pipeline):
        folders[:] = [name for name in folders if name not in SKIPPED and not name.startswith(".")]
        yield from (Path(here) / name for name in files if name.endswith((".sql", ".yml", ".yaml")))


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
