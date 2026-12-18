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

from metric_layer.build import build
from metric_layer.cli import main
from metric_layer.dashboards import DashboardError, check_dashboard, load_all
from metric_layer.engine import Engine
from metric_layer.project import ProjectError, load_project
from metric_layer.scaffold import create_project
from metric_layer.server import App


@pytest.fixture(scope="module")
def project(tmp_path_factory):
    root = create_project(tmp_path_factory.mktemp("projects") / "demo")
    loaded = load_project(root)
    lines: list[str] = []
    build(loaded, say=lines.append)
    assert len(lines) == 4 and all("✓" in line for line in lines)
    return loaded


def raw(project, sql):
    with duckdb.connect(str(project.warehouse), read_only=True) as connection:
        return connection.execute(sql).fetchall()


def test_setup_refuses_a_folder_with_files(tmp_path):
    (tmp_path / "keep.txt").write_text("mine")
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


def test_forecast_is_written_and_becomes_a_metric(project):
    [(rows, first, last)] = raw(project, "select count(*), min(date), max(date) from ml.gross_adds_forecast")
    assert rows == 5 * 28
    assert (last - first).days == 27
    engine = Engine(project.manifest, project.warehouse)
    both = engine.query(["gross_adds", "predicted_gross_adds"], ["metric_time__day"])
    overlap = both.dropna()
    assert 10 <= len(overlap) <= 14  # the held-out days have actuals and predictions
    assert engine.metrics["predicted_gross_adds"].predicted


def test_dashboard_errors_name_the_line_and_a_fix(project, tmp_path):
    engine = Engine(project.manifest, project.warehouse)
    [dashboard] = load_all(project)
    check_dashboard(dashboard, engine)

    broken = tmp_path / "copy"
    create_project(broken)
    path = broken / "dashboards" / "growth.yml"
    text = path.read_text()
    path.write_text(text.replace("- stat: gross_adds\n", "- stat: gross_add\n", 1))
    line = text.splitlines().index("  - stat: gross_adds") + 1
    [bad] = load_all(load_project(broken))
    with pytest.raises(DashboardError, match=rf"line {line}\nNo metric named gross_add\. Did you mean gross_adds\?"):
        check_dashboard(bad, engine)


def test_server_filters_only_with_real_values(project):
    app = App(project)
    described = app.describe("growth")
    brands = next(f for f in described["filters"] if f["name"] == "brand__name")["values"]
    assert brands == ["Aurora", "Bolt", "Comet", "Delta", "Ember"]

    table = app.block("growth", 5, {}, "all")["rows"]
    aurora = app.block("growth", 0, {"brand__name": "Aurora"}, "all")["rows"][0]["gross_adds"]
    assert aurora == next(r["gross_adds"] for r in table if r["brand__name"] == "Aurora")

    with pytest.raises(ProjectError):
        app.block("growth", 0, {"brand__name": "{{ 7 * 7 }}"}, None)


def test_filters_that_do_not_apply_are_reported(project):
    result = App(project).block("growth", 3, {"channel__group_name": "Social"}, None)
    assert result["notes"] == ["Channel group doesn't apply to Predicted gross adds."]
    assert result["preset"] == "next_14_days"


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
