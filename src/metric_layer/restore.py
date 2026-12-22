"""`ml bundle --restore DIR`: a bundle as this project's current build (contract
Part 11, D29.7).

A stub from F0-seams-11. PP-steps owns this module from that commit on.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from .files import ProjectError

if TYPE_CHECKING:
    from .project import Project

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"


def restore(project: Project, folder: Path) -> dict:
    raise ProjectError("ml bundle --restore isn't built yet in this branch.")


def run(args: Any) -> None:
    raise ProjectError("ml bundle --restore isn't built yet in this branch.")
