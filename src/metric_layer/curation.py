"""Featured metrics and categories: catalog.yml (contract Part 12, NEW-5 and NEW-14).

A stub from F0-seams-11 that keeps today's behaviour: check() does nothing, and
resolve() features nothing and puts every metric in Other. `ml build`'s check
step calls check() (F-5's hook 6). PD5+ owns this module from that commit on.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Iterable

if TYPE_CHECKING:
    from .project import Project

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"

OTHER = "Other"


@dataclass(frozen=True)
class Placement:
    """Where one metric shows on the Metrics page."""

    featured: bool = False
    featured_from: str | None = None  # "override", "meta", "catalog" or None
    category: str = OTHER
    category_from: str | None = None


@dataclass(frozen=True)
class Curation:
    metrics: dict[str, Placement] = field(default_factory=dict)
    categories: tuple[str, ...] = (OTHER,)  # in the order the page shows them


def check(project: Project, engine: Any) -> None:
    """Checks catalog.yml against the build's metrics (the build's check step and ml check). Nothing yet."""
    return None


def resolve(ws: Any, metrics: Iterable[str] | None = None) -> Curation:
    """Each metric's featured flag and category: none featured, all in Other."""
    names = list(metrics) if metrics is not None else list(ws.engine().metrics)
    return Curation(metrics={name: Placement() for name in names})
