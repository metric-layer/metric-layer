"""`ml build` in three steps:

1. pipeline: every dbt model that doesn't read a prediction.
2. predictions: each prediction in predictions/predictions.yml (and each @model function)
   writes its table, then dbt builds the models that read those tables, which is
   what makes each prediction a metric.
3. check: every metric runs and every dashboard names real metrics.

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
from .predictions import SOURCE, load_predictions, run_predictions, write_dbt_files
from .project import Project, ProjectError

# The dbt selector for every model downstream of a prediction or an @model output:
# both are tables in the source predictions.
AFTER_PREDICTIONS = [f"source:{SOURCE}+"]


def _counts(counts) -> str:
    parts = [(counts.get("model", 0), "model"), (counts.get("seed", 0), "sample table"), (counts.get("test", 0), "test")]
    return ", ".join(f"{n} {word}{'' if n == 1 else 's'}" for n, word in parts if n)


def build(project: Project, say: Callable[[str], None] = print) -> None:
    target = project.building_warehouse
    target.parent.mkdir(parents=True, exist_ok=True)
    for leftover in (target, target.with_name(target.name + ".wal")):
        leftover.unlink(missing_ok=True)

    def step(number: int, name: str, detail: str) -> None:
        say(f"  ✓ {number}/3  {name:<12} {detail}")

    predictions = load_predictions(project)
    models = discover(project)
    tables = [p.name for p in predictions] + [m.output for m in models]
    twice = sorted({name for name in tables if tables.count(name) > 1})
    if twice:
        raise ProjectError(
            f"Two predictions or @model functions both make the table {SOURCE}.{twice[0]}. "
            "Rename one of them."
        )
    write_dbt_files(project, predictions, [m.output for m in models])

    counts = run_dbt(project, ["build", "--exclude", *AFTER_PREDICTIONS], target)
    step(1, "pipeline", _counts(counts))

    written = []
    if predictions or models:
        with duckdb.connect(str(target)) as connection:
            if predictions:
                engine = Engine(project.manifest, target, connection=connection)
                for result in run_predictions(project, predictions, engine, connection):
                    error = f", held-out error {result.error:.1%}" if result.error is not None else ""
                    written.append(f"{result.prediction.name} ({result.rows:,} rows{error})")
            if models:
                written += [f"{m.output} ({rows:,} rows)" for m, rows in run_models(project, models, connection)]
    # The models that read predictions belong to this step: one per prediction is
    # generated (it makes the prediction a metric), and any others are the project's own.
    counts = run_dbt(project, ["build", "--select", *AFTER_PREDICTIONS], target)
    own = counts.get("model", 0) - len(predictions)
    if own > 0:
        written.append(f"{own} pipeline model{'' if own == 1 else 's'} built on them")
    step(2, "predictions", ", ".join(written) or "none in predictions/")

    engine = Engine(project.manifest, target)
    with duckdb.connect(str(target), read_only=True) as connection:
        checker = Engine(project.manifest, target, connection=connection)
        for name in engine.metrics:
            checker.query(name, limit=1)
    dashboards = load_all(project)
    for dashboard in dashboards:
        check_dashboard(dashboard, engine)
    plural = "" if len(dashboards) == 1 else "s"
    step(3, "check", f"{len(engine.metrics)} metrics run, {len(dashboards)} dashboard{plural} valid")

    project.warehouse.parent.mkdir(parents=True, exist_ok=True)
    os.replace(target, project.warehouse)
