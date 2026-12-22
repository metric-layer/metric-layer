"""Saved-query exports to tables and CSV downloads (contract Part 11, D30).

A stub from F0-seams-11 that keeps today's behaviour: no exports. `ml build` asks
specs() whether an exports step applies and calls run_for_build() (hook 9); a
returned line becomes its own numbered step. PP-export owns this module from that
commit on (extensions.py imports it at start, for its routes).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable, Iterator, Literal

from .files import FileError, ProjectError

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target
    from .warehouse import BuildContext

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"


@dataclass(frozen=True)
class ExportSpec:
    name: str
    saved_query: str
    export_as: Literal["table", "view"]
    schema: str | None
    alias: str
    dates: str | None  # config.meta.ml_dates
    file: str
    line: int


def specs(manifest: dict) -> list[ExportSpec]:
    """The exports a semantic manifest's saved queries ask for. None yet."""
    return []


def run_for_build(project: Project, target: Target, ctx: BuildContext, engine: Any, say: Callable[[str], None]) -> str | None:
    """Writes each export's table into the build (hook 9): the step's line, or None."""
    return None


def run(args: Any) -> None:
    raise ProjectError("ml export isn't built yet in this branch.")


def list_exports(ws: Any) -> dict:
    return {"exports": []}


def stream_csv(ws: Any, name: str, limits: Any) -> Iterator[bytes]:
    raise ProjectError("Exports aren't built yet in this branch.")


def check(project: Project) -> list[FileError]:
    return []
