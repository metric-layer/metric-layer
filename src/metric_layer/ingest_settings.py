"""Settings files for ingestion sources, ingestion/<source>.yml (contract Part 11, D22).

A stub from F0-seams-11 that keeps today's behaviour: no settings files are read.
PP-ingest owns this module from that commit on.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .files import FileError

if TYPE_CHECKING:
    from .project import Project

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"


def check(project: Project) -> list[FileError]:
    """Problems for ml check. None yet."""
    return []
