"""Relationships: entities and joins edited from a UI (contract Part 11, D15).

A stub from F0-seams-11 that keeps today's behaviour: nothing to edit yet. PD6
owns this module from that commit on, registers its routes (extensions.py imports
it at start) and writes YAML through yamlio.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from .files import ProjectError

if TYPE_CHECKING:
    from .project import Project

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"

NOT_BUILT = "Editing relationships isn't built yet in this branch."


def map(ws: Any) -> dict:  # noqa: A001 - the contract's name
    raise ProjectError(NOT_BUILT)


def check(ws: Any, change: dict) -> list[str]:
    raise ProjectError(NOT_BUILT)


def apply_to_text(yaml_text: str, change: dict, style: Any = None) -> str:
    """The file's text with the change made (pure; rule 22; line endings kept)."""
    raise ProjectError(NOT_BUILT)


def apply(project: Project, change: dict) -> list[str]:
    raise ProjectError(NOT_BUILT)
