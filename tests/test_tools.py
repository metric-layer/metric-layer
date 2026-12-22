"""The AI tools, the locked engine and bundles, on the sample project.

Tools that save dashboards get a store of their own (a copy of the folder, or a
dict standing in for the hosted service's database), so the shared project keeps
exactly the dashboards `ml setup` made.
"""

from __future__ import annotations

import json
import shutil
from datetime import date, timedelta

import duckdb
import pytest

from metric_layer import tools
from metric_layer.bundle import FILE, read_bundle, write_bundle
from metric_layer.cli import main
from metric_layer.engine import Engine
from metric_layer.project import ProjectError, load_project
from metric_layer.scaffold import create_project
from metric_layer.tools import DashboardStore, FileStore, Workspace


def raw(project, sql):
    with duckdb.connect(str(project.warehouse), read_only=True) as connection:
        return connection.execute(sql).fetchall()


@pytest.fixture
def workspace(project, tmp_path):
    """The sample project with its dashboards copied to a folder of its own."""
    folder = tmp_path / "dashboards"
    shutil.copytree(project.dashboards, folder)
    return Workspace(project.manifest, project.warehouse, FileStore(folder), project.name)


class MemoryStore(DashboardStore):
    """What the hosted service does with a database table, in a dict."""

    def __init__(self):
        self.saved: dict[str, str] = {}

    def names(self) -> list[str]:
        return sorted(self.saved)

    def read(self, name: str) -> str | None:
        return self.saved.get(name)

    def write(self, name: str, text: str) -> None:
        self.saved[name] = text

    def where(self, name: str) -> str:
        return f"{name} (saved by AI)"


GOOD = """\
version: 1
title: Spend
filters: [brand__name]
blocks:
  - stat: spend
  - bar: spend
    by: channel__group_name
"""


# ---- metrics and queries ---------------------------------------------------------


def test_list_metrics(workspace):
    metrics = {m["name"]: m for m in tools.list_metrics(workspace)["metrics"]}
    assert {"gross_adds", "spend", "cpa", "predicted_gross_adds"} <= set(metrics)
    assert metrics["spend"]["format"] == "currency"
    assert metrics["cpa"]["description"] == "Spend divided by gross adds"
    assert metrics["predicted_gross_adds"]["predicted"] is True
    assert metrics["predicted_gross_adds"]["predicts"] == "gross_adds"
    json.dumps(metrics)  # all of it fits in JSON


def test_list_dimensions_leaves_out_row_keys(workspace):
    found = {d["name"]: d for d in tools.list_dimensions(workspace, "gross_adds")["dimensions"]}
    assert found["brand__name"] == {"name": "brand__name", "label": "Brand", "kind": "category"}
    assert found["brand"]["kind"] == "entity"
    assert "fact" not in found and "fact__date" not in found and "metric_time__day" not in found
    predicted = {d["name"] for d in tools.list_dimensions(workspace, "predicted_gross_adds")["dimensions"]}
    assert predicted == {"brand__name", "brand"}
    with pytest.raises(ProjectError, match="Did you mean gross_adds"):
        tools.list_dimensions(workspace, "gross_add")


def test_query_metrics_matches_the_warehouse(workspace, project):
    result = tools.query_metrics(workspace, ["gross_adds", "spend"], ["brand__name"])
    assert result["columns"] == ["brand__name", "gross_adds", "spend"]
    assert len(result["rows"]) == 5 and not result["truncated"]
    [(adds,)] = raw(project, "select sum(gross_adds) from main.fct_marketing")
    assert sum(row[1] for row in result["rows"]) == adds

    aurora = tools.query_metrics(workspace, "gross_adds", filters={"brand__name": ["Aurora"]})
    assert aurora["rows"] == [[next(r[1] for r in result["rows"] if r[0] == "Aurora")]]
    two = tools.query_metrics(workspace, "gross_adds", ["brand__name"], filters={"brand__name": ["Aurora", "Bolt"]})
    assert [row[0] for row in two["rows"]] == ["Aurora", "Bolt"]


def test_query_metrics_time_dates_and_limits(workspace, ml_today):
    today = ml_today
    start, end = (today - timedelta(days=60)).isoformat(), (today - timedelta(days=1)).isoformat()
    weekly = tools.query_metrics(workspace, ["gross_adds"], grain="week", start=start, end=end)
    assert weekly["columns"] == ["metric_time__week", "gross_adds"]
    assert len(weekly["rows"]) >= 8
    assert all(len(row[0]) == 10 for row in weekly["rows"])  # dates like 2026-01-05
    assert weekly["rows"] == sorted(weekly["rows"])

    daily = tools.query_metrics(workspace, ["gross_adds"], ["brand__name"], grain="day", limit=3)
    assert len(daily["rows"]) == 3 and daily["truncated"]
    every = ["brand__name", "channel__name"]  # 5 brands x 8 channels x 120 days
    most = tools.query_metrics(workspace, ["gross_adds"], every, grain="day", limit=50_000)
    assert len(most["rows"]) == tools.MAX_ROWS and most["truncated"]

    with pytest.raises(ProjectError, match="start must be a date like"):
        tools.query_metrics(workspace, "gross_adds", start="last week")
    with pytest.raises(ProjectError, match="grain must be one of"):
        tools.query_metrics(workspace, "gross_adds", grain="hour")
    with pytest.raises(ProjectError, match="isn't a time column"):
        tools.query_metrics(workspace, "gross_adds", ["metric_time__hour"])


def test_filters_are_values_from_the_warehouse_never_text(workspace):
    for value in ("{{ 7 * 7 }}", "Aurora' or '1'='1", "Nobody", "{% raw %}"):
        with pytest.raises(ProjectError, match="isn't a value of brand__name"):
            tools.query_metrics(workspace, "gross_adds", filters={"brand__name": [value]})
    # An entity that names a thing filters by its keys (2.4.4; G132); one that names single rows can't.
    by_entity = tools.query_metrics(workspace, "gross_adds", filters={"brand": ["Aurora"]})
    assert by_entity["rows"] == tools.query_metrics(workspace, "gross_adds", filters={"brand__name": ["Aurora"]})["rows"]
    with pytest.raises(ProjectError, match="fact identifies single rows, so it can't be a filter"):
        tools.query_metrics(workspace, "gross_adds", filters={"fact": ["1"]})
    with pytest.raises(ProjectError, match="predicted_gross_adds can't be filtered by channel__group_name.*on its own"):
        tools.query_metrics(
            workspace, ["gross_adds", "predicted_gross_adds"], filters={"channel__group_name": ["Social"]}
        )
    with pytest.raises(ProjectError, match="metrics must be a list of names"):
        tools.query_metrics(workspace, [["gross_adds"]])


def test_filter_values_are_quoted(workspace, monkeypatch):
    monkeypatch.setattr(workspace, "known", lambda name, picks: {"O'Brien", "Aurora"})  # as if the warehouse held it
    [clause] = workspace.where("gross_adds", {"brand__name": ["O'Brien"]})
    assert clause == "{{ Dimension('brand__name') }} = 'O''Brien'"
    [clause] = workspace.where("gross_adds", {"brand__name": ["O'Brien", "Aurora"]})
    assert clause == "{{ Dimension('brand__name') }} in ('O''Brien', 'Aurora')"


# ---- dashboards --------------------------------------------------------------------


def test_list_and_get_dashboards(workspace):
    assert {"name": "growth", "title": "Growth overview"} in tools.list_dashboards(workspace)["dashboards"]
    growth = tools.get_dashboard(workspace, "growth")
    assert growth["yaml"].startswith("# A dashboard is a list of blocks")
    assert growth["filters"] == ["brand__name", "channel__group_name"]
    assert growth["blocks"][5] == {
        "type": "table", "metrics": ["gross_adds", "spend", "cpa"], "title": "By brand", "by": "brand__name"
    }
    with pytest.raises(ProjectError, match="No dashboard named growt. Did you mean growth"):
        tools.get_dashboard(workspace, "growt")
    with pytest.raises(ProjectError, match="No dashboard named"):
        tools.get_dashboard(workspace, "../ml.yml")


def test_save_dashboard_checks_before_saving(workspace):
    folder = workspace.store.folder
    bad = GOOD.replace("- stat: spend", "- stat: spnd")
    result = tools.save_dashboard(workspace, "spend", bad)
    assert result == {
        "saved": False,
        "name": "spend",
        "error": "dashboards/spend.yml, line 5\nNo metric named spnd. Did you mean spend?",
        "line": 5,
    }
    assert not (folder / "spend.yml").exists()

    broken = tools.save_dashboard(workspace, "spend", "version: 1\nblocks: [\n")
    assert not broken["saved"] and "isn't valid YAML" in broken["error"]
    dated = tools.save_dashboard(workspace, "spend", GOOD.replace("[brand__name]", "[metric_time__day]"))
    assert dated["line"] == 3 and "Use `dates:`" in dated["error"]

    saved = tools.save_dashboard(workspace, "spend", GOOD)
    assert saved == {"saved": True, "name": "spend", "where": "dashboards/spend.yml", "title": "Spend", "replaced": False}
    assert (folder / "spend.yml").read_text(encoding="utf-8") == GOOD
    assert {"growth", "spend"} <= {d["name"] for d in tools.list_dashboards(workspace)["dashboards"]}
    assert tools.save_dashboard(workspace, "spend", GOOD)["replaced"]

    files = sorted(p.name for p in folder.iterdir())
    for name in ("../escape", "Spend", "a/b", "", "x" * 65):
        with pytest.raises(ProjectError, match="can't be a dashboard name"):
            tools.save_dashboard(workspace, name, GOOD)
    assert sorted(p.name for p in folder.iterdir()) == files and "spend.yml" in files  # nothing else written


def test_a_broken_dashboard_is_listed_with_its_error(workspace):
    (workspace.store.folder / "old.yml").write_text(GOOD.replace("spend", "revenue"), encoding="utf-8")
    old = next(d for d in tools.list_dashboards(workspace)["dashboards"] if d["name"] == "old")
    assert old["name"] == "old" and "line 5\nNo metric named revenue" in old["error"]
    got = tools.get_dashboard(workspace, "old")
    assert got["line"] == 5 and got["yaml"].startswith("version: 1")


def test_the_store_can_be_a_database(project):
    store = MemoryStore()
    workspace = Workspace(project.manifest, project.warehouse, store, project.name)
    assert tools.list_dashboards(workspace) == {"dashboards": []}
    bad = tools.save_dashboard(workspace, "spend", GOOD.replace("by: channel__group_name", "by: channel__group"))
    assert bad["error"].startswith("spend (saved by AI), line 6\n") and "Did you mean channel__group_name" in bad["error"]
    assert tools.save_dashboard(workspace, "spend", GOOD)["saved"]
    assert store.saved == {"spend": GOOD}
    assert tools.get_dashboard(workspace, "spend")["title"] == "Spend"


# ---- the locked engine ---------------------------------------------------------------


def test_locked_engine_runs_metrics_but_reads_no_files(project):
    engine = Engine(project.manifest, project.warehouse, locked=True)
    assert len(engine.query(["gross_adds"], ["brand__name"])) == 5
    with engine.connect() as connection:
        for sql in (
            "select * from read_csv('/etc/hosts')",
            "select * from read_text('/etc/hosts')",
            "set enable_external_access = true",
        ):
            with pytest.raises(duckdb.Error):
                connection.execute(sql)
        with pytest.raises(duckdb.Error):
            connection.execute("create table stolen as select 1")
    with pytest.raises(ValueError):
        Engine(project.manifest, project.warehouse, connection=duckdb.connect(), locked=True)


def test_locked_engine_stops_sql_in_metric_definitions(project, tmp_path):
    """A dimension defined as SQL that reads a file: what a hostile project could ship."""
    secret = tmp_path / "secret.txt"
    secret.write_text("top secret", encoding="utf-8")
    manifest = json.loads(project.manifest.read_text(encoding="utf-8"))
    brands = next(m for m in manifest["semantic_models"] if m["name"] == "brands")
    brands["dimensions"][0]["expr"] = f"(select content from read_text('{secret}'))"
    hostile = tmp_path / "semantic_manifest.json"
    hostile.write_text(json.dumps(manifest), encoding="utf-8")

    unlocked = Engine(hostile, project.warehouse).query(["gross_adds"], ["brand__name"])
    assert list(unlocked["brand__name"]) == ["top secret"]
    with pytest.raises(duckdb.PermissionException):
        Engine(hostile, project.warehouse, locked=True).query(["gross_adds"], ["brand__name"])


# ---- bundles ---------------------------------------------------------------------------


def test_bundle_holds_what_a_server_needs(project, tmp_path):
    folder = tmp_path / "bundle"
    info = write_bundle(project, folder)
    assert sorted(p.name for p in folder.iterdir()) == ["bundle.json", "dashboards", "dbt", "semantic_manifest.json", "warehouse.duckdb"]
    assert sorted(p.name for p in (folder / "dashboards").iterdir()) == sorted(p.name for p in project.dashboards.glob("*.yml"))
    assert read_bundle(folder) == info
    assert info["format"] == 1 and info["warehouse"] == {"type": "duckdb", "file": "warehouse.duckdb"}
    assert {"name": "growth", "title": "Growth overview", "file": "dashboards/growth.yml", "kind": "blocks"} in info["dashboards"]
    assert "predicted_gross_adds" in [m["name"] for m in info["metrics"]] and info["built_at"].endswith("+00:00")

    workspace = Workspace.for_bundle(folder)
    assert workspace.locked and workspace.name == "demo"
    rows = tools.query_metrics(workspace, "gross_adds", ["brand__name"])["rows"]
    assert len(rows) == 5
    assert tools.get_dashboard(workspace, "growth")["title"] == "Growth overview"

    (folder / "dashboards" / "growth.yml").unlink()
    write_bundle(project, folder)  # an earlier bundle is replaced whole
    assert (folder / "dashboards" / "growth.yml").exists()


def test_bundle_refuses_folders_it_did_not_make(project, tmp_path):
    (tmp_path / "notes.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(ProjectError, match="isn't a bundle"):
        write_bundle(project, tmp_path)
    assert (tmp_path / "notes.txt").exists()
    with pytest.raises(ProjectError, match="would replace the project"):
        write_bundle(project, project.root)

    forged = tmp_path / "forged"
    forged.mkdir()
    (forged / FILE).write_text(json.dumps({"format": 1, "warehouse": {"type": "duckdb", "file": "../../elsewhere.duckdb"}, "files": {}}), encoding="utf-8")
    with pytest.raises(ProjectError, match="isn't a plain file name"):
        Workspace.for_bundle(forged)


def test_build_bundle_command(tmp_path, monkeypatch, capsys):
    root = create_project(tmp_path / "fresh")
    monkeypatch.chdir(root)
    assert main(["build", "--bundle", str(tmp_path / "out")]) == 0
    assert "Bundle in" in capsys.readouterr().out
    assert read_bundle(tmp_path / "out")["project"] == "fresh"

    (tmp_path / "taken").mkdir()
    (tmp_path / "taken" / "keep.txt").write_text("mine", encoding="utf-8")
    before = load_project(root).warehouse.stat()
    assert main(["build", "--bundle", str(tmp_path / "taken")]) == 1
    out, err = capsys.readouterr()
    assert "isn't a bundle" in err and "Building" not in out  # refused before the build, not after it
    after = load_project(root).warehouse.stat()
    assert (after.st_ino, after.st_mtime_ns) == (before.st_ino, before.st_mtime_ns)


def test_a_dimension_name_that_is_not_a_name_never_reaches_a_filter():
    from metric_layer.tools import DIMENSION_NAME

    assert DIMENSION_NAME.match("brand__name") and DIMENSION_NAME.match("channel__group_name")
    for bad in ["x') }}{{ 7*7 }}{{ Dimension('y", "brand__Name", "a b", "{{x}}", ""]:
        assert not DIMENSION_NAME.match(bad)
