"""Parts of a project that live in other git repositories (contract Part 11, D21).

A stub from F0-seams-11 that keeps today's behaviour: ml.yml may describe a part
in another repository (project.py checks the mapping with its lines), but
resolving one says it isn't built yet. PP-parts owns this module from that commit
on and fills these functions behind the same calls.

Imports no engine code and reads no file at import (2.0 rule 12): the cloud
imports parse_parts and github_repo in its sync path.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal, Mapping

from .files import FileError, ProjectError

if TYPE_CHECKING:
    from .project import Project

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"

PARTS = ("pipeline", "predictions", "dashboards", "ingestion", "queries")
NOT_BUILT = "Parts in other repositories aren't built yet in this branch."


@dataclass(frozen=True)
class PartSpec:
    """A part's mapping in ml.yml."""

    part: str
    git: str
    ref_kind: Literal["branch", "tag", "rev"]
    ref: str
    path: str  # POSIX; "" = the repository's root
    line: int


@dataclass(frozen=True)
class LockedPart:
    """A part's entry in ml.lock."""

    part: str
    git: str
    ref_kind: str
    ref: str
    path: str
    sha: str
    synced_at: str


@dataclass(frozen=True)
class ResolvedPart:
    part: str
    folder: Path  # what Project.pipeline (and so on) points at
    repo: str  # "acme/analytics-dbt", or host/path off GitHub
    sha: str | None  # None for a local ML_PART_<PART> folder
    local: Path | None


@dataclass(frozen=True)
class SyncResult:
    part: str
    sha: str | None
    changed: bool
    message: str


def parse_parts(ml_yml_text: str, lock_text: str | None) -> tuple[dict[str, PartSpec], dict[str, LockedPart]]:
    """The parts ml.yml names and ml.lock pins. The stub finds none."""
    return {}, {}


def github_repo(url: str) -> str | None:
    """"acme/analytics-dbt" for a GitHub address, else None. The stub knows none."""
    return None


def stale(specs: dict[str, PartSpec], locked: dict[str, LockedPart]) -> list[str]:
    return []


def resolve(root: Path, spec: PartSpec, locked: LockedPart | None, env: Mapping[str, str], fetch: bool) -> ResolvedPart:
    """Where a part's files are on this computer (project.py calls it for each mapping)."""
    raise ProjectError(NOT_BUILT)


def sync(project: Project, parts: list[str] | None = None, check: bool = False, say=print) -> list[SyncResult]:
    raise ProjectError(NOT_BUILT)


def info(project: Project) -> list[dict]:
    """build.json's "parts": none until parts are built."""
    return []


def repo_file(project: Project, part: str, path: Path) -> str:
    """A file of a part as its repository names it, with "/" (D21.5): build.json's
    and bundle.json's dashboards[].file when dashboards is a part. The stub: its
    path inside the part's folder."""
    return Path(path).relative_to(project.parts[part].folder).as_posix()


def display(path: Path, project: Project) -> str:
    """A path for messages, with "/" (rule 17)."""
    try:
        return Path(path).relative_to(project.root).as_posix()
    except ValueError:
        return Path(path).as_posix()


def check(project: Project) -> list[FileError]:
    """Problems for ml check. None until parts are built."""
    return []


def run(args: argparse.Namespace) -> None:
    """`ml sync [PART ...] [--check]`"""
    raise ProjectError("ml sync isn't built yet in this branch.")
