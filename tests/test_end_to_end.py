"""End to end: ml setup, ml build, then metrics, dashboards and the dev server's
answers, all on the sample project.

The sample data's dates run up to today, so these tests compare the engine with
raw SQL on the same warehouse rather than with fixed figures.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import duckdb
import pytest

from metric_layer import dashboard_api
from metric_layer.build import build
from metric_layer.cli import main
from metric_layer.dashboards import DashboardError, check_dashboard, load_all
from metric_layer.engine import Engine
from metric_layer.project import ProjectError, load_project
from metric_layer.scaffold import create_project
from metric_layer.workspace import Workspace


def raw(project, sql):
    with duckdb.connect(str(project.warehouse), read_only=True) as connection:
        return connection.execute(sql).fetchall()


def test_setup_refuses_a_folder_with_files(tmp_path):
    (tmp_path / "keep.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(ProjectError):
        create_project(tmp_path)


def test_build_swaps_in_the_new_warehouse(project):
    assert project.warehouse.exists()
    assert not project.building_warehouse.exists()


def test_engine_totals_match_raw_tables(project):
    engine = Engine(project.manifest, project.warehouse)
    by_brand = engine.query(["gross_adds", "spend"], ["brand__name"])
    [(adds, spend)] = raw(project, "select sum(gross_adds), sum(ad_spend) from main.fct_marketing")
    assert by_brand["gross_adds"].sum() == adds
    assert by_brand["spend"].sum() == spend
    assert len(by_brand) == 5


def test_prediction_is_written_and_becomes_a_metric(project):
    [(rows, first, last)] = raw(project, "select count(*), min(period), max(period) from predictions.predicted_gross_adds")
    assert rows == 5 * 28
    assert (last - first).days == 27
    engine = Engine(project.manifest, project.warehouse)
    info = engine.metrics["predicted_gross_adds"]
    assert info.predicted and info.predicts == "gross_adds"
    assert info.label == "Predicted gross adds" and info.format == "count"
    both = engine.query(["gross_adds", "predicted_gross_adds"], ["metric_time__day"])
    overlap = both.dropna()
    assert 10 <= len(overlap) <= 14  # the held-out days have actuals and predictions


def test_prediction_takes_every_dimension_of_its_entity_and_any_grain(project):
    engine = Engine(project.manifest, project.warehouse)
    by_brand = engine.query(["predicted_gross_adds"], ["brand__name"])
    by_week = engine.query(["predicted_gross_adds"], ["metric_time__week"])
    total = engine.query(["predicted_gross_adds"])
    assert len(by_brand) == 5
    assert by_brand["predicted_gross_adds"].sum() == pytest.approx(total["predicted_gross_adds"].sum())
    assert by_week["predicted_gross_adds"].sum() == pytest.approx(total["predicted_gross_adds"].sum())
    assert "channel__name" not in engine.dimensions("predicted_gross_adds")


def test_prediction_files_point_at_the_line_and_a_fix(project, tmp_path):
    from metric_layer.predictions import check_prediction, load_predictions

    engine = Engine(project.manifest, project.warehouse)
    copy = load_project(project.root)
    path = project.predictions / "predictions.yml"
    original, original_bytes = path.read_text(encoding="utf-8"), path.read_bytes()
    try:
        path.write_text(original.replace("by: [brand]", "by: [brand__name]"), encoding="utf-8")
        [prediction] = load_predictions(copy)
        with pytest.raises(ProjectError, match=r"line 8\n.*use brand"):
            check_prediction(prediction, engine)
        path.write_text(original.replace("metric: gross_adds", "metric: cpa"), encoding="utf-8")
        [prediction] = load_predictions(copy)
        with pytest.raises(ProjectError, match="Only sum and count metrics"):
            check_prediction(prediction, engine)
        path.write_text(original.replace("grain: day", "grain: hour"), encoding="utf-8")
        with pytest.raises(ProjectError, match=r"line 9\n.*grain must be one of"):
            load_predictions(copy)
        path.write_text(original.replace("horizon:", "horizn:"), encoding="utf-8")
        with pytest.raises(ProjectError, match="Did you mean horizon"):
            load_predictions(copy)
    finally:
        path.write_bytes(original_bytes)  # the very bytes: on Windows write_text would put \r\n in the shared project


def test_a_custom_method_and_removing_predictions(tmp_path):
    from metric_layer.predictions import write_dbt_files, load_predictions

    root = create_project(tmp_path / "custom")
    loaded = load_project(root)
    (root / "predictions" / "flat.py").write_text(
        "import pandas as pd\n"
        "def predict(history, periods):\n"
        "    keys = history.groupby('brand', as_index=False)['value'].mean()\n"
        "    return pd.concat([keys.assign(period=p) for p in periods])\n", encoding="utf-8"
    )
    path = root / "predictions" / "predictions.yml"
    path.write_text(path.read_text(encoding="utf-8").replace("method: weekday_average", "method: flat.py"), encoding="utf-8")
    build(loaded, say=lambda line: None)
    engine = Engine(loaded.manifest, loaded.warehouse)
    by_day = engine.query(["predicted_gross_adds"], ["metric_time__day", "brand"])
    days = by_day["metric_time__day"].map(lambda value: str(value)[:10])
    for fit in (by_day[days <= "2026-12-18"], by_day[days > "2026-12-18"]):  # the held-out fit, then the one ahead (2.4.9)
        assert fit.groupby("brand")["predicted_gross_adds"].nunique().max() == 1  # flat per brand

    folder = loaded.pipeline / "models" / "predictions"
    assert folder.exists()
    path.unlink()
    write_dbt_files(loaded, load_predictions(loaded))
    assert not folder.exists()


def test_a_model_function_writes_a_table_next_to_the_predictions(tmp_path):
    root = create_project(tmp_path / "models")
    folder = root / "predictions" / "brand_totals"
    folder.mkdir()
    (folder / "model.py").write_text(
        "from metric_layer import model, query\n"
        "@model(output='brand_totals')\n"
        "def totals():\n"
        "    return query(['gross_adds'], ['brand'])\n", encoding="utf-8"
    )
    # A pipeline model reads it as a source without declaring one.
    (root / "pipeline" / "models" / "brand_count.sql").write_text(
        "select count(*) as brands from {{ source('predictions', 'brand_totals') }}\n", encoding="utf-8"
    )
    loaded = load_project(root)
    lines: list[str] = []
    build(loaded, say=lines.append)
    step = next(line for line in lines if " 2/4 " in line)  # sample notices may come first; 4/4 is the export
    assert "brand_totals (5 rows), 1 pipeline model built on them" in step
    with duckdb.connect(str(loaded.warehouse), read_only=True) as connection:
        assert connection.execute("select brands from brand_count").fetchall() == [(5,)]
        schemas = {row[0] for row in connection.sql("select distinct table_schema from information_schema.tables").fetchall()}
    assert "predictions" in schemas and "ml" not in schemas

    (folder / "model.py").write_text((folder / "model.py").read_text(encoding="utf-8").replace("brand_totals", "predicted_gross_adds"), encoding="utf-8")
    with pytest.raises(ProjectError, match=r"both make the table predictions\.predicted_gross_adds"):
        build(loaded, say=lambda line: None)


def test_dashboard_errors_name_the_line_and_a_fix(project, tmp_path):
    engine = Engine(project.manifest, project.warehouse)
    for dashboard in load_all(project):
        check_dashboard(dashboard, engine)

    broken = tmp_path / "copy"
    create_project(broken)
    path = broken / "dashboards" / "growth.yml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("- stat: gross_adds\n", "- stat: gross_add\n", 1), encoding="utf-8")
    line = text.splitlines().index("  - stat: gross_adds") + 1
    bad = next(d for d in load_all(load_project(broken)) if d.name == "growth")
    with pytest.raises(DashboardError, match=rf"line {line}\nNo metric named gross_add\. Did you mean gross_adds\?"):
        check_dashboard(bad, engine)


def test_server_filters_only_with_real_values(project):
    ws = Workspace.for_project(project)
    described = dashboard_api.describe(ws, "growth")
    brands = next(f for f in described["filters"] if f["dimension"] == "brand__name")["values"]
    assert brands == ["Aurora", "Bolt", "Comet", "Delta", "Ember"]

    table = dashboard_api.block(ws, "growth", 5, {"dates": "all"})["rows"]
    aurora = dashboard_api.block(ws, "growth", 0, {"filters": {"brand__name": "Aurora"}, "dates": "all"})["value"]
    assert aurora == next(r["gross_adds"] for r in table if r["brand__name"] == "Aurora")

    with pytest.raises(ProjectError):
        dashboard_api.block(ws, "growth", 0, {"filters": {"brand__name": "{{ 7 * 7 }}"}})


def test_filters_that_do_not_apply_are_reported(project):
    result = dashboard_api.block(Workspace.for_project(project), "growth", 3, {
        "filters": {"channel__group_name": "Social"}, "dates": "last_90_days_and_next_14_days"})
    assert result["notes"] == ["Channel group doesn't apply to Predicted gross adds."]
    assert result["range"]["phrase"] == "next_14_days"  # a predicted stat shows the days ahead (2.4.2 rule 3)


def test_query_command(project, capsys, monkeypatch):
    monkeypatch.chdir(project.root / "dashboards")  # works from inside the project
    assert main(["query", "gross_adds", "--by", "brand__name"]) == 0
    assert "Aurora" in capsys.readouterr().out
    assert main(["query", "gross_add"]) == 1
    assert "Did you mean gross_adds?" in capsys.readouterr().err


def test_commands_outside_a_project(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert main(["build"]) == 1
    assert "No ml.yml" in capsys.readouterr().err
