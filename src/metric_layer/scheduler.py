"""A local scheduler: jobs.yml's schedules on this computer (contract Part 11, D24).

A stub from F0-seams-11. `ml schedule` and `ml dev --schedule` say they aren't
built yet. PP-sched owns this module from that commit on.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Literal

from .files import ProjectError

if TYPE_CHECKING:
    from .project import Project

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"

NOT_BUILT = "ml schedule isn't built yet in this branch."


@dataclass
class LocalRun:
    id: str  # "20261222-153000-daily"
    job: str
    trigger: Literal["schedule", "after", "commit", "manual"]
    scheduled_for: datetime | None
    status: Literal["queued", "waiting", "running", "succeeded", "failed", "canceled", "timed_out", "skipped"]
    started_at: datetime | None
    finished_at: datetime | None
    steps: list[dict]  # from the run's events file, 1-based
    log: Path


class Scheduler:
    def __init__(self, project: Project, environment: str = "local", on_commit: bool = False,
                 catch_up: bool = False, say: Callable[[str], None] = print,
                 publish: Callable[[str, dict], None] | None = None,
                 clock: Callable[[], datetime] | None = None):
        raise ProjectError(NOT_BUILT)


def run(args: Any) -> None:
    """`ml schedule`"""
    raise ProjectError(NOT_BUILT)
