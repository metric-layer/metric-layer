"""Predictions (contract 2.4.9): two fits, errors over whole periods only, and a
metric renamed under a dashboard, predictions.yml or @model code failing the build
with that file's line."""

from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

from metric_layer.build import build
from metric_layer.files import ProjectError
from metric_layer.predictions import Prediction, _whole, run_predictions

TODAY = date(2026, 12, 18)


class FakeEngine:
    """The engine run_predictions asks: one simple metric's daily history."""

    def __init__(self, values: dict[date, float]):
        self.values = values
        info = SimpleNamespace(predicts=None, kind="simple", agg="sum")
        self.metrics = {"gross_adds": info}

    def entities(self, metric):
        return []

    def dimensions(self, metric):
        return ["metric_time__day"]

    def time_range(self, metric):
        return min(self.values), max(self.values)

    def query(self, metrics, group_by, **options):
        column = group_by[0]
        grain = column.rpartition("__")[2]
        frame = pd.DataFrame({"day": list(self.values), "gross_adds": list(self.values.values())})
        if grain == "week":
            frame["day"] = [d - timedelta(days=d.weekday()) for d in frame["day"]]
        frame = frame.groupby("day", as_index=False)["gross_adds"].sum()
        return frame.rename(columns={"day": column})


class Context:
    def __init__(self):
        self.tables = {}
        self.target = SimpleNamespace(predictions_schema="predictions")

    def write_table(self, schema, name, frame):
        self.tables[name] = frame.copy()


def prediction(grain="day", holdout=14, horizon=14, method="weekday_average") -> Prediction:
    return Prediction("predicted", "gross_adds", (), grain, horizon, holdout, method, "predictions/predictions.yml",
                      {"__line__": 2})


def history(days=120, last=TODAY, bump=1.0, recent=14):
    first = last - timedelta(days=days - 1)
    values = {}
    for i in range(days):
        day = first + timedelta(days=i)
        values[day] = (100.0 + 10 * day.weekday()) * (bump if (last - day).days < recent else 1.0)
    return values


def run(values, **options):
    context = Context()
    project = SimpleNamespace(predictions=Path("/nowhere"), root=Path("/"))
    [result] = run_predictions(project, [prediction(**options)], FakeEngine(values), context)
    return result, context.tables["predicted"].set_index("period")["predicted"]


def test_two_fits():
    """The held-out days come from a fit trained before them; the days ahead from
    a fit trained on all the history, so changing the last 14 days changes the
    days ahead but not the held-out days."""
    plain, plain_rows = run(history())
    bumped, bumped_rows = run(history(bump=2.0))
    held_out = [TODAY - timedelta(days=13 - i) for i in range(14)]
    ahead = [TODAY + timedelta(days=1 + i) for i in range(14)]
    assert plain.held_out_trained_through == date(2026, 12, 4) and plain.trained_through == TODAY
    assert (plain.held_out_first, plain.ahead_first, plain.last) == (held_out[0], ahead[0], ahead[-1])
    assert [plain_rows[d] for d in held_out] == [bumped_rows[d] for d in held_out]
    assert all(bumped_rows[d] > plain_rows[d] for d in ahead)
    assert plain.held_out_error == pytest.approx(0.0) and plain.held_out_total_error == pytest.approx(0.0)
    assert bumped.held_out_error == pytest.approx(0.5)  # the held-out fit knew nothing of the doubling
    assert bumped.held_out_total_error == pytest.approx(0.5)


def test_a_weekly_prediction_skips_the_partial_week():
    """The current week (Monday 14 to Friday 18 Dec) is partial: its total is
    5 of 7 days, so comparing it with a whole week's prediction would inflate the
    error. Only whole weeks count."""
    values = history(days=140)
    result, rows = run(values, grain="week", holdout=3, horizon=2, method="recent_average")
    weeks = [date(2026, 11, 30), date(2026, 12, 7), date(2026, 12, 14)]
    assert result.held_out_first == weeks[0] and result.ahead_first == date(2026, 12, 21)
    assert result.held_out_error == pytest.approx(0.0)  # equal whole weeks: no error, the partial one skipped
    assert result.trained_through == TODAY and result.held_out_trained_through == date(2026, 11, 29)
    assert _whole(date(2026, 12, 14), "week", date(2026, 8, 21), TODAY) is False
    assert _whole(date(2026, 8, 17), "week", date(2026, 8, 21), TODAY) is False  # a partial first week
    assert _whole(date(2026, 8, 24), "week", date(2026, 8, 21), TODAY) is True
    assert _whole(date(2026, 12, 18), "day", None, None) is True


def test_holdout_needs_history():
    with pytest.raises(ProjectError, match="holdout leaves no history"):
        run(history(days=10), holdout=10)


# ---- a renamed metric fails the build with each file's line (R54) ----------------------


def renamed(project_copy) -> Path:
    metrics = project_copy.pipeline / "models" / "metrics.yml"
    text = metrics.read_text(encoding="utf-8")
    metrics.write_text(text.replace("      - name: gross_adds\n", "      - name: gross_add\n")
                       .replace("denominator: gross_adds", "denominator: gross_add"), encoding="utf-8")
    # The template's saved query follows the rename, as dbt requires (D30.1); otherwise dbt
    # refuses it first: "Saved_Query ... depends on a metric named 'gross_adds' which was not found".
    exports = project_copy.pipeline / "models" / "exports.yml"
    exports.write_text(exports.read_text(encoding="utf-8").replace("metrics: [gross_adds,", "metrics: [gross_add,"),
                       encoding="utf-8")
    return metrics


def failed(project) -> str:
    lines: list[str] = []
    with pytest.raises(ProjectError) as found:
        build(project, say=lines.append)
    return str(found.value)


def test_a_renamed_metric_fails_in_predictions_yml_with_its_line(project_copy):
    renamed(project_copy)
    message = failed(project_copy)
    assert message.startswith("predictions/predictions.yml, line ") and "No metric named gross_adds" in message
    assert "Did you mean gross_add?" in message


def test_a_renamed_metric_fails_in_model_code_with_its_line(project_copy):
    renamed(project_copy)
    (project_copy.predictions / "predictions.yml").write_text("version: 1\npredictions: {}\n", encoding="utf-8")
    folder = project_copy.predictions / "mine"
    folder.mkdir()
    (folder / "model.py").write_text(
        "from metric_layer import model, query\n"
        "\n"
        "\n"
        "@model(output='mine')\n"
        "def mine():\n"
        "    frame = query(['gross_adds'], ['metric_time__day'])\n"
        "    return frame\n", encoding="utf-8")
    for dashboard in project_copy.dashboards.glob("*.yml"):
        dashboard.unlink()
    message = failed(project_copy)
    assert message.startswith("predictions/mine/model.py, line 6\n"), message
    assert "No metric named gross_adds. Did you mean gross_add?" in message


def test_a_renamed_metric_fails_in_a_dashboard_with_its_line(project_copy):
    renamed(project_copy)
    (project_copy.predictions / "predictions.yml").write_text("version: 1\npredictions: {}\n", encoding="utf-8")
    message = failed(project_copy)
    assert message.startswith("dashboards/channels.yml, line ") or message.startswith("dashboards/growth.yml, line ")
    assert "No metric named gross_adds" in message
