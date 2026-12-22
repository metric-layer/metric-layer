"""All-or-nothing builds on Snowflake: build into copies, then swap (contract Part 11, D23).

A stub from F0-seams-11. The Snowflake BuildContext calls it (begin_build,
dbt_env, finish, final_manifest), so build.py stays the same for both warehouses.
Only warehouse.py and rawstore.py import the connector: this module takes a
connection-like object. PP-swap owns it from that commit on.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable

from .files import ProjectError

if TYPE_CHECKING:
    from .project import Project
    from .targets import SnowflakeSettings

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"

NOT_BUILT = "All-or-nothing Snowflake builds aren't built yet in this branch."


@dataclass(frozen=True)
class SwapPlan:
    database: str
    schemas: tuple[tuple[str, str], ...]  # (final, build) pairs, main schema last
    keep_previous: bool


def preflight(conn: Any, settings: SnowflakeSettings, dbt_manifest: dict | None) -> list[str]:
    raise ProjectError(NOT_BUILT)


def plan(settings: SnowflakeSettings, build_id: str, dbt_manifest: dict) -> SwapPlan:
    raise ProjectError(NOT_BUILT)


def prepare(conn: Any, plan: SwapPlan, say: Callable[[str], None]) -> None:
    raise ProjectError(NOT_BUILT)


def swap(conn: Any, plan: SwapPlan, say: Callable[[str], None]) -> None:
    raise ProjectError(NOT_BUILT)


def discard(conn: Any, plan: SwapPlan) -> None:
    raise ProjectError(NOT_BUILT)


def rewrite_manifest(manifest: dict, plan: SwapPlan) -> dict:
    raise ProjectError(NOT_BUILT)


def write_ref_macro(project: Project) -> Path:
    raise ProjectError(NOT_BUILT)


def swap_raw(conn: Any, settings: SnowflakeSettings, source: str, load: Callable[[str], None],
             checks: Callable[[str], list[str]], say: Callable[[str], None]) -> None:
    raise ProjectError(NOT_BUILT)
