"""`ml init [PATH] [--dashboards]`: ml inside an existing dbt project (track P5-rest)."""

from __future__ import annotations

from .files import ProjectError


def run(args) -> None:
    raise ProjectError("ml init isn't built yet in this branch.")
