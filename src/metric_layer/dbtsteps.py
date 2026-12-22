"""dbt tests, source freshness, snapshots and other dbt commands (contract Part 11, D29).

A stub from F0-seams-11 that keeps today's behaviour: `ml build` calls
prepare_pipeline() before dbt runs (hook 2: `dbt deps` once built) and, with
--test, test_build() after the check (hook 7); the commands it owns say they
aren't built yet. PP-steps owns this module from that commit on.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Callable

from .files import FileError, ProjectError

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target
    from .warehouse import BuildContext

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"


def prepare_pipeline(project: Project, target: Target, ctx: BuildContext, say: Callable[[str], None]) -> None:
    """Gets the pipeline ready before dbt runs (dbt deps when packages.yml exists). Nothing yet."""
    return None


def test_refusal(project: Project, target: Target) -> str | None:
    """Why `ml build --test` can't run for this target, said before anything is
    built; None when it can."""
    return "ml build --test isn't built yet in this branch."


def test_build(project: Project, target: Target, ctx: BuildContext, say: Callable[[str], None]) -> str | None:
    """`ml build --test`: dbt's tests on the new build before it is swapped in."""
    raise ProjectError("ml build --test isn't built yet in this branch.")


def check(project: Project) -> list[FileError]:
    """Problems for ml check. None yet."""
    return []


def run_test(args: Any) -> None:
    raise ProjectError("ml test isn't built yet in this branch.")


def run_freshness(args: Any) -> None:
    raise ProjectError("ml freshness isn't built yet in this branch.")


def run_snapshot(args: Any) -> None:
    raise ProjectError("ml snapshot isn't built yet in this branch.")


def run_dbt_command(args: Any) -> None:
    raise ProjectError("ml dbt isn't built yet in this branch.")
