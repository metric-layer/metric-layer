"""Dashboards written as React code (contract Part 11, D18).

A stub from F0-seams-11 that keeps today's behaviour: there are no React
dashboards, so nothing compiles and esbuild is never fetched. `ml build` calls
compile_all() (hook 8); a returned line becomes its own numbered step, counted in
advance from dashboards(). PD7 owns this module from that commit on.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .project import Project

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"

ESBUILD_VERSION = "0.28.2"
ESBUILD_SHA256: dict[str, str] = {}  # platform -> sha256 of the pinned package (PD7)


def dashboards(project: Project) -> list[str]:
    """The React dashboards a build compiles. None here."""
    return []


def compile_all(project: Project, context: Any) -> str | None:
    """Compiles every React dashboard into the build (hook 8): the step's line, or None."""
    return None
