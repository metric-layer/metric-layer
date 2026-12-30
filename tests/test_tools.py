"""The AI tools, the locked engine and bundles, on the sample project.

Tools that save dashboards get a store of their own (a copy of the folder, or a
dict standing in for the hosted service's database), so the shared project keeps
exactly the dashboards `ml demo` made.
"""

from __future__ import annotations

import dataclasses
import inspect
import json
import shutil
from datetime import date, timedelta

import duckdb
import pytest

from metric_layer import tools
from metric_layer.build import build
from metric_layer.bundle import FILE, read_bundle, write_bundle
from metric_layer.cli import main
from metric_layer.engine import Engine
from metric_layer.project import ProjectError, load_project
from metric_layer.scaffold import create_project
from metric_layer.tools import (
    DashboardInfo,
    DashboardStore,
    DashboardVersion,
    FileStore,
    LayeredStore,
    SaveContext,
    VersionConflict,
    Workspace,
)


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
    # type comes from filters.dimension_type once that seam exists (Part 11 item 5); null until then
    assert found["brand__name"] == {"name": "brand__name", "label": "Brand", "kind": "category", "type": "text"}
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
    every = ["brand__name", "channel__name"]  # 5 brands x 8 channels x 800 days
    most = tools.query_metrics(workspace, ["gross_adds"], every, grain="day", limit=50_000)
    assert len(most["rows"]) == tools.MAX_ROWS and most["truncated"]

    with pytest.raises(ProjectError, match="start must be a date like"):
        tools.query_metrics(workspace, "gross_adds", start="last week")
    with pytest.raises(ProjectError, match="grain must be one of"):
        tools.query_metrics(workspace, "gross_adds", grain="fortnight")
    with pytest.raises(ProjectError, match="isn't a time column"):
        tools.query_metrics(workspace, "gross_adds", ["metric_time__fortnight"])
    with pytest.raises(ProjectError, match=r"^Gross adds is stored by day, so it can't be shown by hour\. "):
        tools.query_metrics(workspace, "gross_adds", grain="hour")  # hour is a grain (D11): the metric's refusal


def test_filters_are_values_from_the_warehouse_never_text(workspace):
    for value in ("Aurora' or '1'='1", "Nobody"):
        with pytest.raises(ProjectError, match="isn't a value of brand__name"):
            tools.query_metrics(workspace, "gross_adds", filters={"brand__name": [value]})
    for value in ("{{ 7 * 7 }}", "{% raw %}"):  # refused before any query (12.2.5)
        with pytest.raises(ProjectError, match=r"Values with \{\{ or \{% can\'t be used as filters\."):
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


def test_query_metrics_filters_by_an_entitys_keys(workspace):
    """An entity that names a thing (brand) filters by its keys, through Workspace.where."""
    keys = tools.query_metrics(workspace, "gross_adds", ["brand"])["rows"]
    aurora = next(key for key, _ in keys if "urora" in str(key))
    by_key = tools.query_metrics(workspace, "gross_adds", filters={"brand": [aurora]})
    by_name = tools.query_metrics(workspace, "gross_adds", filters={"brand__name": ["Aurora"]})
    assert by_key["rows"] == by_name["rows"]
    with pytest.raises(ProjectError, match=r"Values with \{\{ or \{% can\'t be used as filters\."):  # before any query (12.2.5)
        tools.query_metrics(workspace, "gross_adds", filters={"brand": ["{{ 7 * 7 }}"]})


def test_filter_values_are_quoted(workspace, monkeypatch):
    monkeypatch.setattr(workspace, "known", lambda name, picks: {"O'Brien", "Aurora"})  # as if the warehouse held it
    [clause] = workspace.where("gross_adds", {"brand__name": ["O'Brien"]})
    assert clause == "{{ Dimension('brand__name') }} = 'O''Brien'"
    [clause] = workspace.where("gross_adds", {"brand__name": ["O'Brien", "Aurora"]})
    assert clause == "{{ Dimension('brand__name') }} in ('O''Brien', 'Aurora')"


# ---- dashboards --------------------------------------------------------------------


def test_list_and_get_dashboards(workspace):
    assert {"name": "growth", "title": "Growth overview", "origin": "file", "editable": True, "version": None} in tools.list_dashboards(workspace)["dashboards"]
    growth = tools.get_dashboard(workspace, "growth")
    assert growth["yaml"].startswith("# A dashboard is a list of blocks")
    assert growth["filters"] == ["brand__name", "channel__group_name"]
    table = growth["blocks"][5]
    assert (table["type"], table["title"], table["by"]) == ("table", "By brand", "brand__name")
    assert {"gross_adds", "spend", "cpa"} <= set(table["metrics"])
    json.dumps(growth)  # a tool's answer is JSON
    with pytest.raises(ProjectError, match="No dashboard named growt. Did you mean growth"):
        tools.get_dashboard(workspace, "growt")
    with pytest.raises(ProjectError, match="No dashboard named"):
        tools.get_dashboard(workspace, "../ml.yml")


def test_save_dashboard_hands_who_is_saving_to_the_checks(workspace, monkeypatch):
    """Part 11 item 7: save_dashboard passes its SaveContext to the dashboard checks,
    so a registered top-level key (react:, D18.2) can refuse a save by who makes it."""
    from metric_layer import dashboards

    seen = []

    def check(dashboard, engine, context):
        seen.append(context.source)
        if context.source == "mcp":
            raise dashboards.DashboardError(dashboard.file, 6, "Save this one from its repository.")

    monkeypatch.setitem(dashboards.KEYS, "from_repo_only",
                        dashboards.Registered("from_repo_only", lambda value, raw, file: value, check))
    text = GOOD.replace("version: 1", "version: 2") + "from_repo_only: true\n"
    refused = tools.save_dashboard(workspace, "spend", text, context=SaveContext(source="mcp"))
    assert refused == {"saved": False, "name": "spend", "line": 6,
                       "error": "dashboards/spend.yml, line 6\nSave this one from its repository."}
    assert tools.save_dashboard(workspace, "spend", text, context=SaveContext(source="web"))["saved"]
    assert seen == ["mcp", "web"]


def test_grains_are_the_ones_this_project_has(workspace, monkeypatch):
    """Part 11 item 6: list_dimensions lists the grains ranges.available_grains
    offers that the metric can be shown by (ranges.grains_from, D11.6), and query_metrics says
    with a sentence when a grain the schema offers isn't available here."""
    from metric_layer import ranges

    base = workspace.engine().metrics["spend"].base_grain
    offered = ranges.available_grains(workspace)
    assert tools.list_dimensions(workspace, "spend")["grains"] == [
        g for g in ranges.grains_from(base, workspace.calendar) if g in offered]
    monkeypatch.setattr(ranges, "available_grains", lambda ws: ["day", "week", "month"])
    assert tools.list_dimensions(workspace, "spend")["grains"] == ["day", "week", "month"]
    monkeypatch.setattr(ranges, "available_grains", lambda ws: ["week", "month"])
    assert tools.list_dimensions(workspace, "spend")["grains"] == ["week", "month"]
    for asked in ({"grain": "day"}, {"group_by": ["metric_time__year"]}):
        with pytest.raises(ProjectError, match=r"can't be shown by (day|year)\. Use grain: week, month\."):
            tools.query_metrics(workspace, ["spend"], **asked)
    assert tools.query_metrics(workspace, ["spend"], grain="week", limit=1)["columns"][0] == "metric_time__week"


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
    assert saved == {"saved": True, "name": "spend", "where": "dashboards/spend.yml", "title": "Spend", "replaced": False,
                     "version": None, "minMl": "0.1"}
    assert (folder / "spend.yml").read_text(encoding="utf-8") == GOOD
    assert {"growth", "spend"} <= {d["name"] for d in tools.list_dashboards(workspace)["dashboards"]}
    assert tools.save_dashboard(workspace, "spend", GOOD)["replaced"]

    files = sorted(p.name for p in folder.iterdir())
    for name in ("../escape", "Spend", "a/b", "", "x" * 65):
        with pytest.raises(ProjectError, match="can't be a dashboard name"):
            tools.save_dashboard(workspace, name, GOOD)
    assert sorted(p.name for p in folder.iterdir()) == files and "spend.yml" in files  # nothing else written


def test_min_ml_is_the_higher_of_the_files_version_and_its_features(workspace, monkeypatch):
    """contracts.md 2.7.4 (decided 22 Dec): minMl, from save_dashboard and from describe alike, is
    the higher of what the file's `version:` needs and what the features it uses need. ml 0.1
    refuses a `version: 2` file, so one that uses nothing from 0.2 still says 0.2."""
    from metric_layer import dashboard_api, dashboards

    two = GOOD.replace("version: 1", "version: 2")
    for name, text, expected in (("first_format", GOOD, "0.1"), ("plain_two", two, "0.2"),
                                 ("uses_two", two + "grain: week\n", "0.2")):
        saved = tools.save_dashboard(workspace, name, text)
        assert (saved["saved"], saved["minMl"]) == (True, expected), name
        assert dashboard_api.describe(workspace, name)["minMl"] == expected, name

    # What the features need counts too, should a version 1 file ever need more than 0.1.
    monkeypatch.setattr(dashboards, "min_version", lambda dashboard: 2)
    monkeypatch.setattr(dashboard_api, "min_version", lambda dashboard: 2)
    assert tools.save_dashboard(workspace, "first_format", GOOD)["minMl"] == "0.2"
    assert dashboard_api.describe(workspace, "first_format")["minMl"] == "0.2"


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
    assert {"bundle.json", "dashboards", "dbt", "semantic_manifest.json", "warehouse.duckdb"} <= {p.name for p in folder.iterdir()}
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


def test_a_bundle_keeps_the_folders_dashboards_are_in(tmp_path):
    root = create_project(tmp_path / "fresh")
    (root / "dashboards" / "marketing").mkdir()
    (root / "dashboards" / "growth.yml").rename(root / "dashboards" / "marketing" / "growth.yml")
    project = load_project(root)
    build(project, say=lambda line: None)
    folder = tmp_path / "bundle"
    for _ in range(2):  # and an earlier one with folders is replaced whole
        info = write_bundle(project, folder)
    assert "dashboards/marketing/growth.yml" in [each["file"] for each in info["dashboards"]]
    assert (folder / "dashboards" / "marketing" / "growth.yml").exists() and read_bundle(folder) == info
    assert tools.get_dashboard(Workspace.for_bundle(folder), "growth")["title"] == "Growth overview"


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


# ---- 2.7.1: the tools' new arguments and fields -------------------------------------------


def test_list_metrics_says_today_the_data_and_how_forecasts_did(project, ml_today):
    workspace = Workspace.for_project(project)  # with its build.json
    result = tools.list_metrics(workspace)
    built = json.loads((project.root / "data" / "build.json").read_text(encoding="utf-8"))
    assert result["today"] == workspace.today().isoformat()
    assert result["dataRange"] == {"first": built["data"]["first"], "last": built["data"]["last"]}
    assert result["truncated"] is False and "cursor" not in result
    metrics = {m["name"]: m for m in result["metrics"]}
    spend = metrics["spend"]
    assert {"currency", "oneOf", "needsTime"} <= set(spend) and spend["oneOf"] is None
    assert (spend["heldOutError"], spend["heldOutTotalError"], spend["forecast"]) == (None, None, None)
    forecast, made = metrics["predicted_gross_adds"], built["predictions"][0]
    assert (forecast["heldOutError"], forecast["heldOutTotalError"]) == (made["held_out_error"], made["held_out_total_error"])
    assert forecast["forecast"] == {"heldOutFirst": made["held_out_first"], "aheadFirst": made["ahead_first"],
                                    "last": made["last"]}


def test_list_metrics_pages_hides_and_takes_more_fields(workspace, monkeypatch):
    every = [m["name"] for m in tools.list_metrics(workspace)["metrics"]]
    first = tools.list_metrics(workspace, limit=2)
    assert len(first["metrics"]) == 2 and first["truncated"] and first["cursor"] == "2"
    # With search_metrics registered (Part 11's PD5), the answer points to it.
    assert first["next"] == f"This project has {len(every)} metrics; use search_metrics to find the ones you need."
    paged, page = list(first["metrics"]), first
    while page["truncated"]:
        page = tools.list_metrics(workspace, limit=2, cursor=page["cursor"])
        paged += page["metrics"]
    assert [m["name"] for m in paged] == every
    for odd in ("later", "²"):
        with pytest.raises(ProjectError, match="cursor"):
            tools.list_metrics(workspace, cursor=odd)
    engine = workspace.engine()
    monkeypatch.setitem(engine.metrics, "cpa", dataclasses.replace(engine.metrics["cpa"], meta={"hidden": True}))
    assert "cpa" not in {m["name"] for m in tools.list_metrics(workspace)["metrics"]}
    monkeypatch.setattr(tools, "METRIC_FIELDS", [lambda ws, metric: {"tags": [metric.format]}])
    assert {m["name"]: m["tags"] for m in tools.list_metrics(workspace)["metrics"]}["spend"] == ["currency"]


def test_list_dimensions_lists_values_capped_and_searched(workspace):
    result = tools.list_dimensions(workspace, "gross_adds", values=True, limit=2)
    brand = next(d for d in result["dimensions"] if d["name"] == "brand__name")
    assert brand["values"] == ["Aurora", "Bolt"] and brand["truncated"] is True
    assert result["grains"] == ["day", "week", "month", "quarter", "year"] and result["baseGrain"] == "day"
    only = tools.list_dimensions(workspace, "gross_adds", values=True, dimension="brand__name", search="ur")
    assert {d["name"]: d.get("values") for d in only["dimensions"] if d["kind"] == "category"}["brand__name"] == ["Aurora"]
    assert all("values" not in d for d in only["dimensions"] if d["name"] != "brand__name")
    assert all("values" not in d for d in tools.list_dimensions(workspace, "gross_adds")["dimensions"])
    with pytest.raises(ProjectError, match="gross_adds has no category dimension brand\\."):
        tools.list_dimensions(workspace, "gross_adds", values=True, dimension="brand")
    with pytest.raises(ProjectError, match="limit"):
        tools.list_dimensions(workspace, "gross_adds", values=True, limit=500)


def test_query_metrics_takes_range_phrases(workspace, ml_today):
    phrase = tools.query_metrics(workspace, "gross_adds", dates="last_30_days")
    shown = phrase["range"]
    assert shown["phrase"] == "last_30_days" and shown["label"] and shown["start"] < shown["end"]
    same = tools.query_metrics(workspace, "gross_adds", start=shown["start"], end=shown["end"])
    assert same["rows"] == phrase["rows"] and same["range"]["phrase"] is None and same["range"]["start"] == shown["start"]
    assert tools.query_metrics(workspace, "gross_adds")["range"] is None and phrase["notes"] == []
    with pytest.raises(ProjectError, match="Give dates or start and end, not both."):
        tools.query_metrics(workspace, "gross_adds", dates="last_30_days", start=shown["start"])
    with pytest.raises(ProjectError):
        tools.query_metrics(workspace, "gross_adds", dates="last_fortnight")


def test_one_of_metrics_say_which_value_they_show(weekly_project):
    ws = Workspace.for_project(weekly_project)
    result = tools.query_metrics(ws, "spend_in_currency")
    assert result["notes"] == ["Spend in currency is shown in USD. Pick a currency to change it."]
    listed = {m["name"]: m for m in tools.list_metrics(ws)["metrics"]}
    assert listed["spend_in_currency"]["oneOf"] == {"dimension": "fixture_currency__code", "default": "USD"}


def test_the_six_tools_keep_their_names_and_required_arguments():
    required = {name: [p.name for p in list(inspect.signature(fn).parameters.values())[1:]
                       if p.default is inspect.Parameter.empty] for name, fn in tools.TOOLS.items()}
    six = {"list_metrics": [], "list_dimensions": ["metric"], "query_metrics": ["metrics"],
           "list_dashboards": [], "get_dashboard": ["name"], "save_dashboard": ["name", "yaml"]}
    assert {name: required[name] for name in six} == six  # other tracks' tools may join them
    assert "list_environments" not in tools.TOOLS  # one MCP address per environment in the cloud
    assert not any("environment" in inspect.signature(fn).parameters for fn in tools.TOOLS.values())
    assert tools.GUIDE.rstrip().endswith(tools.DATA)
    assert all(tools.description(fn).endswith(tools.DATA) for fn in tools.TOOLS.values())


# ---- 2.7.4: versions, who saves, conflicts and the cloud's layers ----------------------------


class VersionedStore(DashboardStore):
    """The cloud's store in a dict: every save is a new version, with who saved it."""

    def __init__(self):
        self.history: dict[str, list[tuple[str, DashboardVersion]]] = {}

    def names(self) -> list[str]:
        return sorted(self.history)

    def read(self, name: str, version: int | None = None) -> str | None:
        saved = self.history.get(name) or []
        if not saved:
            return None
        if version is None:
            return saved[-1][0]
        return next((text for text, v in saved if v.version == version), None)

    def write(self, name: str, text: str, context: SaveContext | None = None) -> DashboardVersion:
        context = context or SaveContext()
        saved = self.history.setdefault(name, [])
        if context.base_version is not None and saved and saved[-1][1].version != context.base_version:
            raise VersionConflict(saved[-1][1].version)
        made = DashboardVersion(len(saved) + 1, "2026-12-18T10:00:00+00:00", context.author, context.source, context.message)
        saved.append((text, made))
        return made

    def info(self, name: str) -> DashboardInfo:
        saved = self.history.get(name) or []
        return DashboardInfo(name, "cloud", True, saved[-1][1] if saved else None)

    def versions(self, name: str) -> list[DashboardVersion]:
        return [v for _, v in reversed(self.history.get(name) or [])]

    def where(self, name: str) -> str:
        return f"{name} (saved in the cloud)"


def test_save_dashboard_keeps_versions_with_who_and_why(project):
    store = VersionedStore()
    ws = Workspace(project.manifest, project.warehouse, store, project.name)
    for number, source in enumerate(("ai", "mcp", "web", "restore", "repo"), start=1):
        context = SaveContext(author="ana@acme.com", source=source, restored_from=1 if source == "restore" else None,
                              git_sha="a1b2c3" if source == "repo" else None)
        saved = tools.save_dashboard(ws, "spend", GOOD.replace("title: Spend", f"title: Spend {number}"),
                                     message=f"take {number}", context=context)
        assert (saved["saved"], saved["version"], saved["minMl"], saved["replaced"]) == (True, number, "0.1", number > 1)
    assert [(v.version, v.source, v.message, v.author) for v in store.versions("spend")] == [
        (n, s, f"take {n}", "ana@acme.com") for n, s in ((5, "repo"), (4, "restore"), (3, "web"), (2, "mcp"), (1, "ai"))]
    old = tools.get_dashboard(ws, "spend", version=2)
    assert (old["title"], old["version"], old["versions"], old["origin"], old["editable"]) == ("Spend 2", 2, 5, "cloud", True)
    assert tools.get_dashboard(ws, "spend")["version"] == 5
    with pytest.raises(ProjectError, match="spend has no version 9. Its newest is version 5."):
        tools.get_dashboard(ws, "spend", version=9)
    assert tools.list_dashboards(ws)["dashboards"] == [
        {"name": "spend", "title": "Spend 5", "origin": "cloud", "editable": True, "version": 5}]
    stale = tools.save_dashboard(ws, "spend", GOOD, context=SaveContext(source="web", base_version=3))
    with pytest.raises(ProjectError, match="can't be a dashboard name"):
        tools.save_dashboard(ws, "spend\n", GOOD)  # the whole name, not up to a line break
    assert stale == {"saved": False, "name": "spend", "conflict": 5,
                     "error": "Someone saved version 5 while you were editing. Reload to see it."}
    tools.save_dashboard(ws, "spend", GOOD, message="  only a message  ")
    assert (store.versions("spend")[0].message, store.versions("spend")[0].source) == ("only a message", "ai")


def test_repo_dashboards_cant_be_changed_in_the_cloud(project, tmp_path):
    folder = tmp_path / "repo"
    shutil.copytree(project.dashboards, folder)
    cloud = VersionedStore()
    ws = Workspace(project.manifest, project.warehouse,
                   LayeredStore(FileStore(folder, "dashboards", read_only=True, origin="repo"), cloud), project.name)
    assert tools.save_dashboard(ws, "growth", GOOD) == {
        "saved": False, "name": "growth", "line": None,
        "error": "growth comes from the repo (dashboards/growth.yml), so it can't be changed here. "
                 "Save it under another name, like growth_copy, or change the file in the repo."}
    assert tools.save_dashboard(ws, "growth_copy", GOOD)["saved"]
    cloud.write("growth", GOOD)  # a saved copy under a repo name stays hidden: the repo wins
    listed = {d["name"]: d for d in tools.list_dashboards(ws)["dashboards"]}
    assert sorted(listed) == sorted({path.stem for path in folder.glob("*.yml")} | {"growth_copy"})
    assert (listed["growth"]["origin"], listed["growth"]["editable"], listed["growth"]["title"]) == ("repo", False, "Growth overview")
    assert (listed["growth_copy"]["origin"], listed["growth_copy"]["editable"], listed["growth_copy"]["version"]) == ("cloud", True, 1)
    bundle = Workspace(project.manifest, project.warehouse, FileStore(folder, "dashboards", read_only=True), project.name)
    assert tools.save_dashboard(bundle, "growth", GOOD)["error"] == "dashboards/growth.yml is read-only here. Change the file in the repo instead."


# ---- Part 11's seams in the tools (11.6.5, P2-py's first merge, items 3 to 7) -------------------


def test_the_tools_go_through_part_11s_seams(workspace, monkeypatch):
    from metric_layer import calendar, ranges

    # 3: where and operators go to filters' request parser (D13.3, PD2), band to intervals (a note until PD3)
    tree = {"any": [{"dimension": "brand__name", "op": "in", "values": ["Aurora"]}]}
    assert tools.query_metrics(workspace, "gross_adds", where=tree)["rows"] == tools.query_metrics(
        workspace, "gross_adds", filters={"brand__name": ["Aurora"]})["rows"]
    with pytest.raises(ProjectError, match="Each condition names a dimension"):
        tools.query_metrics(workspace, "gross_adds", where={"any": [{"brand__name": ["Aurora"]}]})
    assert tools.query_metrics(workspace, "gross_adds", filters={"brand__name": {"op": "not_in", "values": ["Aurora"]}})["rows"]
    banded = tools.query_metrics(workspace, ["predicted_gross_adds", "gross_adds"], band=True)
    assert banded["notes"] == ["Predicted gross adds has no forecast band.", "Gross adds has no forecast band."]
    assert tools.query_metrics(workspace, "predicted_gross_adds")["notes"] == []
    # once PD3 names a metric's band columns from the whole request, they're read with it and its note goes
    from metric_layer import intervals

    engine, read, asked = workspace.engine(), [], []
    real = engine.query

    def query(names, *args, **kwargs):  # stands in for PD3's engine, which reads <metric>@low and @high
        read.append(list(names))
        frame = real([n for n in names if "@" not in n], *args, **kwargs)
        return frame.assign(**{n: 1.0 for n in names if "@" in n})

    def band_columns(ws, metrics, **request):
        asked.append(request)
        return [f"{m}@{end}" for m in metrics if m == "gross_adds" for end in ("low", "high")]

    monkeypatch.setattr(engine, "query", query)
    monkeypatch.setattr(intervals, "band_columns", band_columns)
    both = tools.query_metrics(workspace, ["gross_adds", "spend"], group_by=["brand__name"], grain="month",
                               filters={"brand__name": ["Aurora"]}, dates="last_30_days", band=True)
    assert read[-1] == ["gross_adds", "spend", "gross_adds@low", "gross_adds@high"]
    assert both["columns"][-2:] == ["gross_adds@low", "gross_adds@high"]
    assert both["notes"] == ["Spend has no forecast band."]
    request = asked[-1]
    assert request["group_by"] == ["metric_time__month", "brand__name"] and request["grain"] == "month"
    assert request["filters"] == {"brand__name": ["Aurora"]} and request["notes"] == []
    assert (request["start"].isoformat(), request["end"].isoformat()) == (both["range"]["start"], both["range"]["end"])
    # a band it can't give comes with its own reason (D14.3), instead of the plain note
    monkeypatch.setattr(intervals, "band_columns", lambda ws, metrics, notes, **request: notes.append(
        "No band for 2 brands together: the band shows for all brands or for one brand.") or [])
    two = tools.query_metrics(workspace, "gross_adds", filters={"brand__name": ["Aurora", "Bolt"]}, band=True)
    assert two["notes"] == ["No band for 2 brands together: the band shows for all brands or for one brand."]
    # 4: calendar's top-level keys ride on list_metrics
    monkeypatch.setattr(calendar, "describe", lambda ws: {"calendar": {"weekStart": "monday"}, "now": "2026-12-18T12:00"})
    listed = tools.list_metrics(workspace)
    assert listed["calendar"] == {"weekStart": "monday"} and listed["now"] == "2026-12-18T12:00"
    # 6: the grains are ranges'
    assert tools.GRAINS == tuple(ranges.GRAINS)
    # 7: the dashboard checks see the workspace and who is saving (react: dashboards, D18.2)
    seen = []
    real = tools.check_dashboard
    monkeypatch.setattr(tools, "check_dashboard", lambda d, e, workspace=None, context=None: seen.append(
        (workspace, context)) or real(d, e, context=context))
    assert tools.save_dashboard(workspace, "spend", GOOD)["saved"] and seen == [(workspace, SaveContext())]


def test_a_grain_is_checked_against_the_metric_when_called(weekly_project):
    # 6: the schema lists every grain; a metric stored by week says so, in a sentence, when asked by day
    ws = Workspace.for_project(weekly_project)
    assert tools.list_dimensions(ws, "predicted_gross_adds_weekly")["grains"] == ["week", "month", "quarter", "year"]
    with pytest.raises(ProjectError, match="is stored by week, so it can't be shown by day. Use grain: week."):
        tools.query_metrics(ws, "predicted_gross_adds_weekly", grain="day")
    assert tools.query_metrics(ws, "predicted_gross_adds_weekly", grain="month")["columns"][0] == "metric_time__month"


def test_query_metrics_checks_every_filter_it_is_sent(workspace):
    # The request parser drops empty values (a URL's "no filter"); a tool call's are checked like any other
    with pytest.raises(ProjectError, match="'' isn't a value of brand__name."):
        tools.query_metrics(workspace, "gross_adds", filters={"brand__name": [""]})
    with pytest.raises(ProjectError, match="gross_adds can't be filtered by brand_name"):
        tools.query_metrics(workspace, "gross_adds", filters={"brand_name": [""]})
    with pytest.raises(ProjectError, match="fact identifies single rows, so it can't be a filter"):
        tools.query_metrics(workspace, "gross_adds", filters={"fact": [""]})
    # an empty list still keeps every value, as before, once its name is checked
    everything = tools.query_metrics(workspace, "gross_adds")["rows"]
    assert tools.query_metrics(workspace, "gross_adds", filters={"brand__name": []})["rows"] == everything
    with pytest.raises(ProjectError, match="can't be filtered by brand_name"):
        tools.query_metrics(workspace, "gross_adds", filters={"brand_name": []})
