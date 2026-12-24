"""The fixtures F0-seams-11 adds for Parts 11 and 12 (tests/conftest.py) do what
their tracks will rely on."""

from __future__ import annotations

import importlib
import json
import subprocess
import sys
from datetime import date

import pytest

from metric_layer.engine import Engine
from metric_layer.files import ProjectError
from metric_layer.project import load_project


def _engine(project) -> Engine:
    return Engine(project.manifest, project.warehouse, timezone=project.zone())


def test_hourly_project(hourly_project, raw):
    engine = _engine(hourly_project)
    try:
        assert engine.metrics["visits"].label == "Site visits"
        frame = engine.query(["visits"], ["metric_time__day"], start=date(2026, 12, 18), end=date(2026, 12, 18))
        expected = raw(hourly_project.warehouse,
                       "select sum(visits) from fct_site_visits where visit_at >= '2026-12-18 08:00:00+00' "
                       "and visit_at < '2026-12-19 08:00:00+00'")[0][0]
        assert int(frame["visits"].iloc[0]) == expected
    finally:
        engine.close()
    hours = raw(hourly_project.warehouse,
                "select count(distinct visit_at) from fct_site_visits where visit_at >= '2026-11-01 07:00:00+00' "
                "and visit_at < '2026-11-02 08:00:00+00'")[0][0]
    assert hours == 25  # the fall-back day has 25 hours
    assert hourly_project.zone() == "America/Los_Angeles"


def test_fiscal_project(fiscal_project):
    for kind, setting in (("months", "fiscal_year_starts: february"), ("weeks", "fiscal_weeks: 4-4-5")):
        folder = getattr(fiscal_project, kind)
        assert setting in (folder / "ml.yml").read_text(encoding="utf-8")
        calendar = importlib.import_module("metric_layer.calendar")
        if getattr(calendar, "STUB", None):
            with pytest.raises(ProjectError, match="Fiscal calendars"):
                load_project(folder)
        else:
            assert load_project(folder).calendar.kind == kind


def test_big_catalog(big_catalog):
    engine = _engine(big_catalog)
    try:
        synthetic = [name for name in engine.metrics if "_metric_" in name]
        assert len(synthetic) == 500
        meta = engine.metrics["signup_metric_000"].meta
        assert meta["certified"] is True and list(meta["synonyms"]) == ["signups booked", "new signups"]
        assert sum(1 for name in synthetic if engine.metrics[name].meta.get("hidden")) == 50
        assert sum(1 for name in engine.dimensions("signup_metric_000") if name.startswith("account__trait_")) == 60
    finally:
        engine.close()
    manifest = json.loads((big_catalog.data / "dbt_manifest.json").read_text(encoding="utf-8"))
    # dbt 1.12 keeps a metric's tags in its config (its top-level tags stay empty)
    tags = {tuple(m["config"].get("tags", [])) for m in manifest["metrics"].values() if "_metric_" in m["name"]}
    assert len(tags) == 5


def test_plans_project(plans_project):
    plans = plans_project.plans / "plans.yml"
    assert "gross_adds_target:" in plans.read_text(encoding="utf-8")
    rows = (plans_project.plans / "gross_adds_target.csv").read_text(encoding="utf-8").splitlines()
    assert rows[0] == "period,brand,value" and len(rows) == 61
    assert (plans_project.pipeline / "models" / "fct_spend_budget.sql").is_file()


def test_react_project(react_project):
    for name in ("funnel.yml", "funnel.jsx", "plain.yml", "plain.js"):
        assert (react_project.dashboards / name).is_file()
    assert "react: funnel.jsx" in (react_project.dashboards / "funnel.yml").read_text(encoding="utf-8")


def test_fake_esbuild(fake_esbuild, tmp_path):
    import os

    program = os.environ["ML_ESBUILD"]
    entry, out = tmp_path / "plain.js", tmp_path / "out" / "plain.js"
    entry.write_text("export default 1;\n", encoding="utf-8")
    out.parent.mkdir()
    version = subprocess.run([program, "--version"], capture_output=True, text=True, encoding="utf-8", check=True)
    assert version.stdout.strip() == "0.28.2"
    subprocess.run([program, str(entry), "--bundle", f"--outfile={out}"], check=True)
    assert out.read_text(encoding="utf-8") == "export default 1;\n"
    calls = [json.loads(line) for line in fake_esbuild.read_text(encoding="utf-8").splitlines()]
    assert calls[0] == ["--version"] and calls[1][1] == "--bundle"


@pytest.mark.git
def test_git_part_repo(git_part_repo, tmp_path, monkeypatch):
    for key, value in git_part_repo.env.items():
        monkeypatch.setenv(key, value)
    first = git_part_repo.sha()
    clone = tmp_path / "clone"
    subprocess.run(["git", "clone", "-q", "--branch", "v1.0.0", git_part_repo.url, str(clone)], check=True,
                   capture_output=True)
    assert (clone / "dbt" / "dbt_project.yml").is_file()
    moved = git_part_repo.commit({"dbt/README.md": "changed\n"})
    assert moved != first and git_part_repo.sha() == moved


def test_fake_snowflake(fake_snowflake):
    fake_snowflake.script(r"^show schemas", [("ML_PROD",)], ["name"])
    fake_snowflake.fail(pattern=r"^drop schema")
    cursor = fake_snowflake.cursor()
    assert cursor.execute("show schemas in database ANALYTICS").fetchall() == [("ML_PROD",)]
    cursor.execute("create schema ML_PROD__ML_BUILD clone ML_PROD")
    with pytest.raises(RuntimeError):
        cursor.execute("drop schema ML_PROD__ML_BUILD")
    assert fake_snowflake.sql == ["show schemas in database ANALYTICS", "create schema ML_PROD__ML_BUILD clone ML_PROD",
                                  "drop schema ML_PROD__ML_BUILD"]
    assert list(cursor.execute("show schemas").fetch_pandas_all()["name"]) == ["ML_PROD"]


def test_recording_warehouse(recording_warehouse, project):
    from metric_layer.workspace import FileStore, Workspace

    workspace = Workspace(project.manifest, recording_warehouse, FileStore(project.dashboards), project.name,
                          locked=True, timezone=project.zone())
    with recording_warehouse.guard():
        assert workspace.engine().query(["gross_adds"]).iloc[0]["gross_adds"] > 0
        assert workspace.values("brand__name")
        import duckdb

        with pytest.raises(AssertionError, match="rule 21"):
            duckdb.connect()
        with pytest.raises(AssertionError, match="rule 21"):  # DuckDB's default connection too (review B)
            duckdb.sql(f"attach '{project.warehouse.as_posix()}' as w2 (read_only)")
    kinds = {call[0] for call in recording_warehouse.calls}
    assert kinds == {"query"} and len(recording_warehouse.calls) == 2  # the metric, then the values
    with pytest.raises(AssertionError, match="rule 21"):
        with recording_warehouse.cursor():
            pass


def test_crlf_metrics_yml(crlf_metrics_yml):
    data = crlf_metrics_yml.read_bytes()
    assert b"\r\n" in data and b"\n" not in data.replace(b"\r\n", b"")


def test_two_hop_project(two_hop_project):
    engine = _engine(two_hop_project)
    try:
        frame = engine.query(["gross_adds"], ["channel__channel_group__owner"])
        assert set(frame["channel__channel_group__owner"].dropna()) == {"Brand team", "Performance team"}
    finally:
        engine.close()


def test_blank_groups_project(blank_groups_project, raw):
    engine = _engine(blank_groups_project)
    try:
        frame = engine.query(["gross_adds"], ["channel__group_name"])
        # The template's numbers for its 800 days.
        assert int(frame["gross_adds"].sum()) == 6_432_889
        assert int(frame[frame["channel__group_name"].isna()]["gross_adds"].sum()) == 862_058
        assert int(frame[frame["channel__group_name"] == "Social"]["gross_adds"].sum()) == 2_387_977
    finally:
        engine.close()
    assert raw(blank_groups_project.warehouse, "select count(*) from fct_marketing where brand_name = ''")[0][0] > 0


def test_subday_project(subday_project, raw):
    engine = _engine(subday_project)
    try:
        frame = engine.query(["events"], ["metric_time__day"], start=date(2026, 12, 18), end=date(2026, 12, 18))
        assert int(frame["events"].iloc[0]) == raw(subday_project.warehouse,
                                                   "select count(*) from fct_events where event_at >= '2026-12-18 08:00:00+00' "
                                                   "and event_at < '2026-12-19 08:00:00+00'")[0][0]
        assert "hourly_visits" in engine.metrics
    finally:
        engine.close()
    repeated = raw(subday_project.warehouse,
                   "select count(*) from fct_events where event_at >= '2026-11-01 08:00:00+00' "
                   "and event_at < '2026-11-01 10:00:00+00' and brand_name = 'Aurora'")[0][0]
    # 01:00 to 01:59 happens twice (08:00 to 09:59 UTC), an event every 7 seconds
    assert repeated == sum(1 for t in range(1793516400, 1793530800, 7) if 1793520000 <= t < 1793527200)
    fractional = raw(subday_project.warehouse,
                     "select count(*) from fct_events where epoch_ms(event_at) % 1000 = 400")[0][0]
    assert fractional == 5


def test_jinja_values_project(jinja_values_project, raw):
    from conftest import JINJA_VALUES, SAFE_ODD_VALUES

    names = {row[0] for row in raw(jinja_values_project.warehouse, "select distinct brand_name from fct_marketing")}
    assert set(JINJA_VALUES) | set(SAFE_ODD_VALUES) <= names


def test_lake_folder(lake_folder, raw):
    assert sorted(p.relative_to(lake_folder).as_posix() for p in lake_folder.rglob("*") if p.is_file()) == [
        "clicks/2026-12-18.jsonl", "events/2026-12-18.parquet", "exports/customers.csv",
        "page_views/2026-12-17.csv", "page_views/2026-12-18.csv"]
    import duckdb

    with duckdb.connect() as connection:
        rows = connection.execute("select count(*) from read_parquet(?)", [(lake_folder / "events" / "2026-12-18.parquet").as_posix()])
        assert rows.fetchone()[0] == 10


def test_raw_only_project(raw_only_project, raw):
    rows = raw(raw_only_project.data / "raw.duckdb",
               "select count(*), count(distinct order_id), count(distinct brand_name) from events.orders")
    assert rows == [(600, 600, 5)]
    assert raw_only_project.manifest.exists()


def test_messy_yaml(messy_yaml):
    for name in messy_yaml.files:
        messy = (messy_yaml.root / name).read_text(encoding="utf-8")
        clean = (messy_yaml.clean / name).read_text(encoding="utf-8")
        assert messy != clean and sorted(messy.split()) != [] and len(messy.splitlines()) <= len(clean.splitlines())
    metrics = (messy_yaml.root / "pipeline" / "models" / "metrics.yml").read_text(encoding="utf-8")
    assert "type: RATIO" in metrics and "      - label: CPA\n        name: cpa\n" in metrics
    assert (messy_yaml.root / "ml.yml").read_text(encoding="utf-8").index("name:") < \
        (messy_yaml.root / "ml.yml").read_text(encoding="utf-8").index("version: 1")


def test_override_workspace(override_workspace):
    assert override_workspace.overrides.settings["cpa"] == {"format": "percent", "decimals": 1}
    assert override_workspace.overrides.id and override_workspace.engine().metrics["cpa"].format == "currency"


def test_dbt_cloud_fake_waits_for_its_track(request):
    if importlib.util.find_spec("metric_layer.dbtcloud.fake") is None:
        with pytest.raises(pytest.skip.Exception):
            request.getfixturevalue("dbt_cloud_fake")
    else:
        server = request.getfixturevalue("dbt_cloud_fake")
        assert server.settings.scheme == "http"
