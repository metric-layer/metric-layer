"""`ml generate`: staging models, semantic models and marts from ingested tables
and relationships (contract Part 12, NEW-24b).

A stub from F0-seams-11: `ml generate` says it isn't built yet. CC5 owns this
module from that commit on (extensions.py imports it at start, for its routes and
its catalog section). Pure planning; no warehouse access.
"""

from __future__ import annotations

from typing import Any

from .files import ProjectError

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"

NOT_BUILT = "ml generate isn't built yet in this branch."


def candidates(catalog: Any, links: Any) -> dict:
    raise ProjectError(NOT_BUILT)


def run(args: Any) -> None:
    raise ProjectError(NOT_BUILT)
