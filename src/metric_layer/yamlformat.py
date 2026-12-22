"""`ml format`: a fixed key order, spacing and lowercased enums for ml's YAML
(contract Part 12, NEW-21).

A stub from F0-seams-11: `ml format` says it isn't built yet, and
assert_formatted() lets every text through until CC1 fills it. CC1 owns this
module (and yamlio.py) from that commit on.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .files import ProjectError

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"


@dataclass(frozen=True)
class FileResult:
    path: str
    changed: bool
    changes: tuple[str, ...]  # "key order", "2 values lowercased", "spacing"
    error: str | None
    diff: str | None


def detect_kind(path: str, data: Any) -> str | None:
    """"dbt", "ml.yml", "jobs", "dashboard", ...; None: leave the file alone."""
    return None


def format_text(text: str, kind: str) -> tuple[str, tuple[str, ...]]:
    return text, ()


def format_paths(root: Path, paths: list[Path] | None, check: bool, diff: bool) -> list[FileResult]:
    raise ProjectError("ml format isn't built yet in this branch.")


def assert_formatted(text: str, kind: str) -> None:
    """Every writer's tests call it. Lets everything through until CC1."""
    return None


def run(args: Any) -> None:
    raise ProjectError("ml format isn't built yet in this branch.")
