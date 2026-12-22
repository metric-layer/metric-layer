"""Data preview of a model (contract Part 12, NEW-23).

A stub from F0-seams-11: `ml preview` says it isn't built yet. CC3 owns this
module from that commit on (extensions.py imports it at start, for its route).
"""

from __future__ import annotations

from typing import Any

from .files import ProjectError

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"


def models(ws: Any) -> list[dict]:
    """What can be previewed. Nothing yet."""
    return []


def rows(ws: Any, model: str, limit: int = 20) -> dict:
    raise ProjectError("Previewing a model isn't built yet in this branch.")


def run(args: Any) -> None:
    raise ProjectError("ml preview isn't built yet in this branch.")
