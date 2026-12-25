"""Python models: the @model decorator and query() that model code imports, and the
part of `ml build` that runs every model and stores what it returns.

A model is a function in predictions/<name>/model.py marked with @model(output=...).
It reads metrics with query() and returns a pandas DataFrame, which is stored as the
table predictions.<output>, next to the predictions. dbt models read it as
source('predictions', '<output>'), which ml build declares.
"""

from __future__ import annotations

import importlib.util
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Sequence

import pandas as pd

from .files import FileError
from .project import Project, ProjectError

if TYPE_CHECKING:
    from .engine import Engine
    from .warehouse import BuildContext

_NAME = re.compile(r"^[a-z_][a-z0-9_]*\Z")


@dataclass(frozen=True)
class Model:
    function: Callable[[], pd.DataFrame]
    output: str
    file: Path


_registered: list[Model] = []
_engine: Engine | None = None
_running: Model | None = None  # the model whose code runs now
_reads: dict[str, list[str]] = {}  # output -> the metrics its code asked for in the build that just ran


def model(output: str) -> Callable:
    """Marks a function as a model whose returned DataFrame becomes predictions.<output>."""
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
    if _running is not None:
        asked = _reads.setdefault(_running.output, [])
        asked += [name for name in ([metrics] if isinstance(metrics, str) else metrics) if name not in asked]
    return _engine.query(metrics, group_by, **options)


def discover(project: Project) -> list[Model]:
    """Imports every predictions/*/model.py and returns the models they register."""
    _registered.clear()
    _reads.clear()
    for path in sorted(project.predictions.glob("*/model.py")):
        name = f"ml_project_models.{path.parent.name}"
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        try:
            spec.loader.exec_module(module)
        except Exception as error:
            raise ProjectError(f"{path.relative_to(project.root).as_posix()} failed to load: {error}") from error
    return list(_registered)


def files(project: Project) -> dict[str, str]:
    """The file that makes each output, relative to the project: what the build that just ran
    discover() stores as predictions.<output>."""
    found = {}
    for item in _registered:
        if item.file.is_relative_to(project.root):
            found[item.output] = item.file.relative_to(project.root).as_posix()
    return found


def reads(project: Project) -> dict[str, list[str]]:
    """The metrics each output's code asked query() for in that build: what it is made from."""
    return {output: list(_reads.get(output, [])) for output in files(project)}


def _line_in(error: BaseException, file: Path) -> int | None:
    """The line of `file` the error passed through last: where the model's code
    called query()."""
    import traceback

    try:
        wanted = file.resolve()
    except OSError:
        return None
    found = None
    for frame in traceback.extract_tb(error.__traceback__):
        try:
            if Path(frame.filename).resolve() == wanted:
                found = frame.lineno
        except OSError:
            continue
    return found


def run_models(project: Project, models: list[Model], context: BuildContext) -> list[tuple[Model, int]]:
    """Runs each model against the warehouse being built and stores its output
    in the target's predictions schema, through the build."""
    global _engine, _running
    from .engine import Engine

    _engine = Engine(project.dbt_manifest, context.warehouse())
    done = []
    try:
        for item in models:
            where = item.file.relative_to(project.root).as_posix()
            _running = item
            try:
                frame = item.function()
            except ProjectError as error:
                # A metric the code names that no longer exists (renamed, R54): the
                # user's file and line, from the traceback, like dashboards say theirs.
                line = _line_in(error, item.file)
                if line is None or isinstance(error, FileError):
                    raise
                raise FileError(str(where), line, str(error)) from None
            except Exception as error:
                raise ProjectError(f"{where}: {type(error).__name__}: {error}") from error
            if not isinstance(frame, pd.DataFrame):
                raise ProjectError(f"{where}: the model must return a pandas DataFrame.")
            context.write_table(context.target.predictions_schema, item.output, frame)
            done.append((item, len(frame)))
    finally:
        _engine = _running = None
    return done
