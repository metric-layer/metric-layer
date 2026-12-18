"""`ml build`: dbt models, then ML models, then the dbt models that read what the
ML models wrote, then a check of every metric and dashboard.

Everything is built into a new DuckDB file in data/building/ and moved into place
only when every step has passed. DuckDB allows one writer at a time, so this lets
`ml dev` keep serving the previous file meanwhile, and a failed build changes
nothing.
"""

from __future__ import annotations

import os
from typing import Callable

import duckdb

from .dashboards import check_dashboard, load_all
from .dbt import run_dbt
from .engine import Engine
from .models import discover, run_models
from .project import Project

# dbt selector for every model downstream of a table the ML models write.
AFTER_ML = "source:ml+"


def _counts(counts) -> str:
    parts = [(counts.get("model", 0), "model"), (counts.get("seed", 0), "sample table"), (counts.get("test", 0), "test")]
    return ", ".join(f"{n} {word}{'' if n == 1 else 's'}" for n, word in parts if n)


def build(project: Project, say: Callable[[str], None] = print) -> None:
    target = project.building_warehouse
    target.parent.mkdir(parents=True, exist_ok=True)
    for leftover in (target, target.with_name(target.name + ".wal")):
        leftover.unlink(missing_ok=True)

    def step(number: int, name: str, detail: str) -> None:
        say(f"  ✓ {number}/4  {name:<18} {detail}")

    counts = run_dbt(project, ["build", "--exclude", AFTER_ML], target)
    step(1, "dbt models", _counts(counts))

    models = discover(project)
    if models:
        with duckdb.connect(str(target)) as connection:
            results = run_models(project, models, connection)
        written = ", ".join(f"ml.{m.output} ({rows:,} rows)" for m, rows in results)
        step(2, "ml models", written)
    else:
        step(2, "ml models", "none in ml/")

    counts = run_dbt(project, ["build", "--select", AFTER_ML], target)
    step(3, "dbt models (ML)", _counts(counts) or "none")

    engine = Engine(project.manifest, target)
    with duckdb.connect(str(target), read_only=True) as connection:
        checker = Engine(project.manifest, target, connection=connection)
        for name in engine.metrics:
            checker.query(name, limit=1)
    dashboards = load_all(project)
    for dashboard in dashboards:
        check_dashboard(dashboard, engine)
    plural = "" if len(dashboards) == 1 else "s"
    step(4, "check", f"{len(engine.metrics)} metrics run, {len(dashboards)} dashboard{plural} valid")

    project.warehouse.parent.mkdir(parents=True, exist_ok=True)
    os.replace(target, project.warehouse)
