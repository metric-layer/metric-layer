"""`ml metrics`, `ml dashboards` and `ml check` (track P5-rest)."""

from __future__ import annotations

from .files import ProjectError


def metrics(args) -> None:
    """`ml metrics [--format table|json] [--target NAME]`."""
    raise ProjectError("ml metrics isn't built yet in this branch.")


def dashboards(args) -> None:
    """`ml dashboards [--format table|json]`."""
    raise ProjectError("ml dashboards isn't built yet in this branch.")


def check(args) -> None:
    """`ml check [--target NAME]`."""
    raise ProjectError("ml check isn't built yet in this branch.")
