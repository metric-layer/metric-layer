"""The macros ml brings (dbtmacros.py): written when a project uses them, never over its own."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from metric_layer import dbtmacros


@pytest.fixture
def project(tmp_path):
    (tmp_path / "pipeline" / "models").mkdir(parents=True)
    (tmp_path / "pipeline" / "dbt_project.yml").write_text("name: shop\n", encoding="utf-8")
    return SimpleNamespace(root=tmp_path, pipeline=tmp_path / "pipeline")


def put(project, path, text):
    file = project.pipeline / path
    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(text, encoding="utf-8")
    return file


def written(project):
    return {p.relative_to(project.pipeline).as_posix() for p in project.pipeline.rglob("macros/**/*.sql")}


def test_a_project_that_uses_none_gets_no_file(project):
    put(project, "models/a.sql", "select '{{ var(\"ml_today\") }}' as day")  # the variable, not the macro
    assert dbtmacros.write(project) == [] and not (project.pipeline / "macros").exists()


@pytest.mark.parametrize("path, text, file", [
    ("models/a.sql", "select {{ ml_today() }} as day", "ml_today.sql"),
    ("models/spine.sql", "select date_day, {{ ml_fiscal_columns('date_day') }} from days", "ml_calendar.sql"),
    ("snapshots/s.sql", "{{ config(target_schema=ml_snapshot_schema()) }}", "ml_snapshots.sql")])
def test_it_writes_the_one_a_project_uses(project, path, text, file):
    put(project, path, text)
    [found] = dbtmacros.write(project)
    assert written(project) == {f"macros/ml/{file}"}
    assert found.read_text(encoding="utf-8") == dbtmacros.HEADER + (dbtmacros.SHIPPED / file).read_text(encoding="utf-8")
    before = found.stat().st_mtime_ns
    dbtmacros.write(project)
    assert found.stat().st_mtime_ns == before  # nothing that watches the folder sees a change


def test_a_projects_own_macro_stays_and_dbt_never_sees_two(project):
    """Projects made by ml 0.4 and earlier have copies of these files."""
    put(project, "models/a.sql", "select {{ ml_today() }} as day")
    dbtmacros.write(project)
    own = put(project, "macros/ml_today.sql", "{% macro ml_today() -%} current_date {%- endmacro %}")
    assert dbtmacros.write(project) == [] and written(project) == {"macros/ml_today.sql"}
    assert "current_date" in own.read_text(encoding="utf-8")


def test_a_file_of_their_own_in_mls_folder_is_never_touched(project):
    put(project, "models/a.sql", "select {{ ml_today() }} as day")
    own = put(project, "macros/ml/ml_today.sql", "{%- macro ml_today() %}current_date{% endmacro %}")
    assert dbtmacros.write(project) == [] and "current_date" in own.read_text(encoding="utf-8")


def test_a_macro_no_longer_used_goes(project):
    model = put(project, "models/a.sql", "select {{ ml_today() }} as day")
    dbtmacros.write(project)
    model.write_text("select 1 as day", encoding="utf-8")
    assert dbtmacros.write(project) == [] and written(project) == set()


def test_every_shipped_macro_is_named(project):
    assert {p.name for p in dbtmacros.SHIPPED.glob("*.sql")} == set(dbtmacros.NAMES)
    for file, names in dbtmacros.NAMES.items():
        assert set(dbtmacros._DEFINED.findall((dbtmacros.SHIPPED / file).read_text(encoding="utf-8"))) == set(names)
