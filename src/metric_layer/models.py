"""ML models: the @model decorator and query() that model code imports, and the
step of `ml build` that runs every model and stores what it returns.

A model is a function in ml/<name>/model.py marked with @model(output=...). It
reads metrics with query() and returns a pandas DataFrame, which is stored as the
table ml.<output>. dbt models read that table as a source.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Sequence

import duckdb
import pandas as pd

from .engine import Engine
from .project import Project, ProjectError

OUTPUT_SCHEMA = "ml"
_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")


@dataclass(frozen=True)
class Model:
    function: Callable[[], pd.DataFrame]
    output: str
    file: Path


_registered: list[Model] = []
_engine: Engine | None = None


def model(output: str) -> Callable:
    """Marks a function as a model whose returned DataFrame becomes ml.<output>."""
    if not _NAME.match(output):
        raise ProjectError(f"@model output {output!r} must be lowercase letters, digits and _.")

    def register(function: Callable[[], pd.DataFrame]) -> Callable[[], pd.DataFrame]:
        file = Path(sys.modules[function.__module__].__file__ or "")
        _registered.append(Model(function, output, file))
        return function

    return register


def query(metrics: Sequence[str] | str, group_by: Sequence[str] = (), **options) -> pd.DataFrame:
    """Reads metrics through the metric engine, as a pandas DataFrame."""
    if _engine is None:
        raise ProjectError("query() works inside a model while `ml build` runs it.")
    return _engine.query(metrics, group_by, **options)


def discover(project: Project) -> list[Model]:
    """Imports every ml/*/model.py and returns the models they register."""
    _registered.clear()
    for path in sorted(project.ml.glob("*/model.py")):
        name = f"ml_project_models.{path.parent.name}"
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except Exception as error:
            raise ProjectError(f"{path.relative_to(project.root)} failed to load: {error}") from error
    return list(_registered)


def run_models(project: Project, models: list[Model], connection: duckdb.DuckDBPyConnection) -> list[tuple[Model, int]]:
    """Runs each model against the warehouse being built and stores its output."""
    global _engine
    _engine = Engine(project.manifest, project.building_warehouse, connection=connection)
    connection.execute(f"create schema if not exists {OUTPUT_SCHEMA}")
    done = []
    try:
        for item in models:
            where = item.file.relative_to(project.root)
            try:
                frame = item.function()
            except ProjectError:
                raise
            except Exception as error:
                raise ProjectError(f"{where}: {type(error).__name__}: {error}") from error
            if not isinstance(frame, pd.DataFrame):
                raise ProjectError(f"{where}: the model must return a pandas DataFrame.")
            connection.register("model_output", frame)
            connection.execute(
                f'create or replace table {OUTPUT_SCHEMA}."{item.output}" as select * from model_output'
            )
            connection.unregister("model_output")
            done.append((item, len(frame)))
    finally:
        _engine = None
    return done
