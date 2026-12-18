"""Predicted metrics, declared in predictions/predictions.yml. One entry is the whole loop:

    version: 1
    predictions:
      predicted_gross_adds:
        metric: gross_adds       # the metric to predict
        by: [brand]              # one series per brand
        grain: day               # day, week or month
        horizon: 14              # periods to predict after the last actual one
        holdout: 14              # last actual periods also predicted, to show accuracy
        method: weekday_average  # built in, or a file in predictions/ like my_forecast.py

`ml build` then:
1. before dbt runs, writes the dbt files that put the table on the semantic layer,
   in pipeline/models/predictions/ (made fresh by every build, not committed);
2. after the dbt models, reads the metric per entity and period through the
   semantic layer, runs the method, and stores the result as predictions.<name>;
3. builds the dbt model fct_<name> on that table, which makes the metric <name>.

The table is joined to each entity in `by`, so every dimension of those entities
applies to the predicted metric (brand__name, or any other brand attribute), and
the semantic layer adds it up to any coarser time grain. The predicted metric
takes its label and format from the metric it predicts.
"""

from __future__ import annotations

import calendar
import importlib.util
import re
import shutil
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

import duckdb
import pandas as pd
import yaml

from .dashboards import FileError, LineLoader
from .engine import Engine, suggestion
from .methods import BUILT_IN
from .project import Project, ProjectError

FILE = "predictions.yml"
GENERATED = Path("models") / "predictions"
NOTE = "Written by ml build from predictions/predictions.yml. Edit that file, not this one.\n"
HEADERS = {".yml": "# " + NOTE, ".sql": "-- " + NOTE}
# Predictions and @model output are stored in this schema, and dbt models read them
# as source('predictions', '<table>'): ml build declares that source.
SOURCE = "predictions"
SCHEMA = "predictions"
GRAINS = ("day", "week", "month")
KEYS = ("metric", "by", "grain", "horizon", "holdout", "method", "label", "description")
_NAME = re.compile(r"^[a-z_][a-z0-9_]*$")


@dataclass(frozen=True)
class Prediction:
    name: str
    metric: str
    by: tuple[str, ...]
    grain: str
    horizon: int
    holdout: int
    method: str
    file: str
    lines: dict
    label: str | None = None
    description: str | None = None

    def fail(self, key: str, message: str) -> None:
        raise FileError(self.file, self.lines.get(key, self.lines.get("__line__", 1)), message)


@dataclass(frozen=True)
class Result:
    prediction: Prediction
    rows: int
    error: float | None  # held-out error of each period's total, as a fraction


def load_predictions(project: Project) -> list[Prediction]:
    path = project.predictions / FILE
    if not path.exists():
        return []
    file = str(path.relative_to(project.root))
    try:
        raw = yaml.load(path.read_text(), Loader=LineLoader)
    except yaml.YAMLError as error:
        line = getattr(getattr(error, "problem_mark", None), "line", 0) + 1
        raise FileError(file, line, "This isn't valid YAML.") from error
    if raw is None:
        return []
    if not isinstance(raw, dict):
        raise FileError(file, 1, "Start with `version: 1` and a `predictions:` mapping.")
    lines = raw["__lines__"]
    for key in raw:
        if not key.startswith("__") and key not in ("version", "predictions"):
            raise FileError(file, lines[key], f"Unknown setting {key}.{suggestion(key, ['version', 'predictions'])}")
    if raw.get("version") != 1:
        raise FileError(file, lines.get("version", 1), "Start the file with `version: 1`.")
    entries = raw.get("predictions") or {}
    if not isinstance(entries, dict):
        raise FileError(file, lines.get("predictions", 1), "predictions: is a mapping from each new metric's name to its settings.")
    found = []
    for name, entry in entries.items():
        if name.startswith("__"):
            continue
        line = entries["__lines__"][name]
        if not _NAME.match(name):
            raise FileError(file, line, f"{name} must be lowercase letters, digits and _, like predicted_gross_adds.")
        if not isinstance(entry, dict):
            raise FileError(file, line, f"Give {name} its settings: metric, by, grain, horizon.")
        found.append(_prediction(name, entry, file))
    return found


def _prediction(name: str, entry: dict, file: str) -> Prediction:
    lines = {**entry["__lines__"], "__line__": entry["__line__"]}

    def fail(key: str, message: str) -> None:
        raise FileError(file, lines.get(key, entry["__line__"]), message)

    for key in entry:
        if not key.startswith("__") and key not in KEYS:
            fail(key, f"Unknown setting {key}.{suggestion(key, list(KEYS))}")
    metric = entry.get("metric")
    if not isinstance(metric, str) or not metric:
        fail("metric", f"Name the metric that {name} predicts, like `metric: gross_adds`.")
    by = entry.get("by") or []
    if isinstance(by, str):
        by = [by]
    if not isinstance(by, list) or not all(isinstance(b, str) and _NAME.match(b) for b in by):
        fail("by", "by is a list of entities, like [brand].")
    grain = entry.get("grain", "day")
    if grain not in GRAINS:
        fail("grain", f"grain must be one of: {', '.join(GRAINS)}.")
    numbers = {}
    for key, default, low in (("horizon", 14, 1), ("holdout", 0, 0)):
        value = entry.get(key, default)
        if not isinstance(value, int) or isinstance(value, bool) or not low <= value <= 366:
            fail(key, f"{key} must be a whole number of {grain}s from {low} to 366.")
        numbers[key] = value
    method = entry.get("method", "weekday_average" if grain == "day" else "recent_average")
    if not isinstance(method, str) or not (method in BUILT_IN or method.endswith(".py")):
        fail("method", f"method is one of {', '.join(BUILT_IN)}, or a file in predictions/ like my_forecast.py.")
    if method == "weekday_average" and grain != "day":
        fail("method", "weekday_average works on daily data. Use recent_average, or grain: day.")
    return Prediction(
        name=name,
        metric=metric,
        by=tuple(by),
        grain=grain,
        horizon=numbers["horizon"],
        holdout=numbers["holdout"],
        method=method,
        file=file,
        lines=lines,
        label=entry.get("label"),
        description=entry.get("description"),
    )


# ---- 1. dbt files, written before dbt runs --------------------------------------


def write_dbt_files(project: Project, predictions: list[Prediction], outputs: list[str] = ()) -> None:
    """Writes pipeline/models/predictions/, or removes it if there is nothing in it.

    The source lists every prediction and every @model output (`outputs`); each
    prediction also gets a model and a metric.
    """
    folder = project.pipeline / GENERATED
    if folder.exists():
        for path in folder.rglob("*"):
            if path.is_file() and not path.read_text(errors="replace").startswith(HEADERS.get(path.suffix, NOTE)):
                where = path.relative_to(project.root)
                raise ProjectError(f"{where} wasn't written by ml build. ml build owns {GENERATED}/: move your file elsewhere.")
        shutil.rmtree(folder)
    if not predictions and not outputs:
        return
    folder.mkdir(parents=True)
    models = []
    for p in predictions:
        model = f"fct_{p.name}"
        (folder / f"{model}.sql").write_text(f"{HEADERS['.sql']}select * from {{{{ source('{SOURCE}', '{p.name}') }}}}\n")
        metric = {"name": p.name, "type": "simple", "agg": "sum", "expr": "predicted"}
        if p.label:
            metric["label"] = p.label
        if p.description:
            metric["description"] = p.description
        metric["config"] = {"meta": {"predicted": True, "predicts": p.metric}}
        models.append(
            {
                "name": model,
                "semantic_model": {"enabled": True, "name": model},
                "agg_time_dimension": "period",
                "columns": [
                    {"name": "row_id", "entity": {"type": "primary", "name": f"{p.name}_row"}},
                    *({"name": e, "entity": {"type": "foreign", "name": e}} for e in p.by),
                    {"name": "period", "granularity": p.grain, "dimension": {"type": "time"}},
                ],
                "metrics": [metric],
            }
        )
    document = {
        "version": 2,
        "sources": [{"name": SOURCE, "schema": SCHEMA, "tables": [{"name": n} for n in [p.name for p in predictions] + list(outputs)]}],
    }
    if models:
        document["models"] = models
    (folder / "_predictions.yml").write_text(HEADERS[".yml"] + yaml.safe_dump(document, sort_keys=False))


# ---- 2. checks and the run, after the first dbt step ----------------------------


def check_prediction(p: Prediction, engine: Engine) -> None:
    if p.metric not in engine.metrics:
        p.fail("metric", f"No metric named {p.metric}.{suggestion(p.metric, list(engine.metrics))}")
    source = engine.metrics[p.metric]
    if source.predicts:
        p.fail("metric", f"{p.metric} is itself predicted. Predict the metric it is built on.")
    if source.kind != "simple" or source.agg not in ("sum", "count"):
        kind = f"a {source.agg} metric" if source.kind == "simple" else f"a {source.kind} metric"
        p.fail("metric", f"Only sum and count metrics can be predicted for now, and {p.metric} is {kind}.")
    existing = engine.metrics.get(p.name)
    if existing is not None and existing.predicts != p.metric:
        p.fail("__line__", f"A metric named {p.name} already exists in the pipeline. Give the prediction another name.")
    entities = [e for e in engine.entities(p.metric) if e in _joinable(engine, p.metric)]
    for name in p.by:
        if name not in entities:
            if "__" in name:
                entity = name.split("__")[0]
                hint = f" Predictions are made per entity: use {entity}, and every {entity} dimension, like {name}, applies."
            else:
                hint = suggestion(name, entities)
            p.fail("by", f"{p.metric} can't be predicted by {name}.{hint}")


def _joinable(engine: Engine, metric: str) -> set[str]:
    """Entities with dimensions of their own: the ones a prediction can be joined to."""
    return {d.split("__")[0] for d in engine.dimensions(metric) if not d.startswith("metric_time")}


def run_predictions(
    project: Project, predictions: list[Prediction], engine: Engine, connection: duckdb.DuckDBPyConnection
) -> list[Result]:
    connection.execute(f"create schema if not exists {SCHEMA}")
    results = []
    for p in predictions:
        check_prediction(p, engine)
        method = _method(project, p)
        history = _history(p, engine)
        if history.empty:
            p.fail("metric", f"{p.metric} has no data yet, so there is nothing to predict from.")
        last = history["period"].max()
        periods = _periods(last, p)
        training = history[history["period"] < periods[0]]
        if training.empty:
            p.fail("holdout", f"holdout leaves no history to learn from. Make it smaller than the {len(history['period'].unique())} {p.grain}s of data.")
        try:
            predicted = method(training.reset_index(drop=True), periods)
        except Exception as error:
            p.fail("method", f"{p.method} failed: {type(error).__name__}: {error}")
        predicted = _clean(p, predicted, periods)
        _store(connection, p, predicted)
        results.append(Result(p, len(predicted), _held_out_error(p, history, predicted, periods)))
    return results


def _shown(project: Project, path: Path) -> str:
    """A path as the user would type it: relative to the project when it is inside."""
    try:
        return path.relative_to(project.root).as_posix()
    except ValueError:
        return str(path)


def _method(project: Project, p: Prediction) -> Callable:
    if p.method in BUILT_IN:
        return BUILT_IN[p.method]
    path = project.predictions / p.method
    shown = _shown(project, path)
    if not path.is_file():
        p.fail("method", f"{shown} doesn't exist.")
    spec = importlib.util.spec_from_file_location(f"ml_project_methods.{path.stem}", path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except Exception as error:
        p.fail("method", f"{shown} failed to load: {type(error).__name__}: {error}")
    if not callable(getattr(module, "predict", None)):
        p.fail("method", f"{shown} needs a function predict(history, periods).")
    return module.predict


def _history(p: Prediction, engine: Engine) -> pd.DataFrame:
    time = f"metric_time__{p.grain}"
    frame = engine.query([p.metric], [time, *p.by])
    frame = frame.rename(columns={time: "period", p.metric: "value"})
    frame["period"] = pd.to_datetime(frame["period"]).dt.date
    frame["value"] = frame["value"].astype(float).fillna(0.0)
    return frame[["period", *p.by, "value"]].sort_values(["period", *p.by]).reset_index(drop=True)


def _shift(day: date, grain: str, n: int) -> date:
    if grain == "day":
        return day + timedelta(days=n)
    if grain == "week":
        return day + timedelta(weeks=n)
    month = day.month - 1 + n
    year, month = day.year + month // 12, month % 12 + 1
    return date(year, month, min(day.day, calendar.monthrange(year, month)[1]))


def _periods(last: date, p: Prediction) -> list[date]:
    first = _shift(last, p.grain, 1 - p.holdout)
    return [_shift(first, p.grain, n) for n in range(p.holdout + p.horizon)]


def _clean(p: Prediction, frame: object, periods: list[date]) -> pd.DataFrame:
    columns = ["period", *p.by, "value"]
    if not isinstance(frame, pd.DataFrame):
        p.fail("method", f"{p.method} must return a pandas DataFrame with columns {', '.join(columns)}.")
    missing = [c for c in columns if c not in frame.columns]
    if missing:
        p.fail("method", f"{p.method} returned no {', '.join(missing)} column. It needs {', '.join(columns)}.")
    frame = frame[columns].copy()
    frame["period"] = pd.to_datetime(frame["period"]).dt.date
    frame = frame[frame["period"].isin(periods)]
    try:
        frame["value"] = pd.to_numeric(frame["value"]).astype(float)
    except (TypeError, ValueError):
        p.fail("method", f"{p.method} returned values that aren't numbers.")
    return frame.reset_index(drop=True)


def _store(connection: duckdb.DuckDBPyConnection, p: Prediction, frame: pd.DataFrame) -> None:
    parts = [frame[e].astype(str) for e in p.by] + [frame["period"].astype(str)]
    row_id = parts[0].str.cat(parts[1:], sep="|") if len(parts) > 1 else parts[0]
    table = pd.DataFrame({"row_id": row_id, "period": frame["period"]})
    for e in p.by:
        table[e] = frame[e]
    table["predicted"] = frame["value"]
    connection.register("prediction_output", table)
    connection.execute(f'create or replace table {SCHEMA}."{p.name}" as select * from prediction_output')
    connection.unregister("prediction_output")


def _held_out_error(p: Prediction, history: pd.DataFrame, predicted: pd.DataFrame, periods: list[date]) -> float | None:
    """The average error of each held-out period's total, as a fraction of the actual."""
    if not p.holdout:
        return None
    held_out = set(periods[: p.holdout])
    actual = history[history["period"].isin(held_out)].groupby("period")["value"].sum()
    guess = predicted[predicted["period"].isin(held_out)].groupby("period")["value"].sum()
    both = pd.concat([actual.rename("actual"), guess.rename("guess")], axis=1).dropna()
    both = both[both["actual"] > 0]
    if both.empty:
        return None
    return float(((both["guess"] - both["actual"]).abs() / both["actual"]).mean())
