"""Targets, budgets and plans as metrics (contract Part 11, D26).

A stub from F0-seams-11 that keeps today's behaviour: no plans. `ml build` calls
write_dbt_files() before dbt runs and run() after the predictions (hooks 2 and 4);
both do nothing here. PD4 owns this module from that commit on.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .files import ProjectError

if TYPE_CHECKING:
    from .project import Project
    from .warehouse import BuildContext

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"

GENERATED = "pipeline/models/plans"  # ml's generated plan models (git-ignored)


def write_dbt_files(project: Project) -> None:
    """Writes pipeline/models/plans/ for the plans in plans/ (hook 2). Nothing yet."""
    return None


def run(project: Project, engine: Any, context: BuildContext) -> str | None:
    """Writes each plan's table (hook 4). Returns the text the predictions step adds
    ("plans: gross_adds_target (365 days)"), or None when there are no plans."""
    return None


def apply_rows(csv_text: str, rows: list[dict]) -> str:
    """A plan's CSV with rows changed, line endings kept (pure; N34)."""
    raise ProjectError("Editing plans isn't built yet in this branch.")
