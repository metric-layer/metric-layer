"""Saved-query exports (contract Part 11, D30): the specs read from dbt's manifests,
the build step, ml export, GET /exports and the CSV download."""

from __future__ import annotations

import json
import re
from datetime import date
from types import SimpleNamespace

import pytest

from metric_layer.files import FileError, ProjectError

TODAY = date(2026, 12, 18)  # conftest's ML_TODAY

# D30.3's example entry, as build.json records it
KPIS = {"name": "kpis_weekly", "saved_query": "kpis_by_week", "as": "table", "schema": "exports",
        "relation": "exports.kpis_weekly", "rows": 65,
        "columns": ["metric_time__week", "brand__name", "gross_adds", "spend", "cpa"],
        "dates": {"phrase": "last_13_weeks", "start": "2026-09-21", "end": "2026-12-18"}}


def test_a_route_function_may_answer_with_a_response_of_its_own():
    """devserver/dashboards.py's endpoint sends a route function's own Starlette Response
    as it is, for a download that streams (GET /exports/{name}.csv, D30.3); any other
    answer is JSON, as before."""
    from starlette.applications import Starlette
    from starlette.responses import StreamingResponse
    from starlette.routing import Route as Path
    from starlette.testclient import TestClient

    from metric_layer.dashboard_api import BOTH, Route
    from metric_layer.devserver.dashboards import endpoint

    def download(ws, name: str):
        return StreamingResponse(iter([b"a,b\n", f"{name},2\n".encode()]), media_type="text/csv; charset=utf-8",
                                 headers={"Content-Disposition": f'attachment; filename="{name}.csv"'})

    def answer(ws, name: str):
        return {"name": name}

    ctx = SimpleNamespace(workspace=None)
    app = Starlette(routes=[Path("/d/{name}", endpoint(ctx, Route("GET", "/d/{name}", download, BOTH, "explore"))),
                            Path("/j/{name}", endpoint(ctx, Route("GET", "/j/{name}", answer, BOTH)))])
    with TestClient(app) as client:
        got = client.get("/d/kpis")
        assert got.status_code == 200 and got.headers["content-type"] == "text/csv; charset=utf-8"
        assert got.headers["content-disposition"] == 'attachment; filename="kpis.csv"'
        assert got.text == "a,b\nkpis,2\n"
        got = client.get("/j/kpis")
        assert got.json() == {"name": "kpis"} and got.headers["cache-control"] == "no-store"


def test_the_exports_view_is_on_when_the_build_has_exports(project_copy):
    """dashboard_api.project_info's features.exports (D30.3): on when build.json lists
    exports, unless the server says no (in the cloud, a role that may not explore). ml
    dev's own features are fixed when it starts; the build changes under it."""
    from metric_layer import dashboard_api
    from metric_layer.workspace import Workspace

    file = project_copy.target().build_info
    info = json.loads(file.read_text(encoding="utf-8"))
    for exports, offered, expected in [
        ([], {"events": True}, {"changeColors": True, "events": True}),
        ([KPIS], {"events": True}, {"changeColors": True, "events": True, "exports": True}),
        ([KPIS], {"exports": False}, {"changeColors": True, "exports": False}),
    ]:
        file.write_text(json.dumps({**info, "exports": exports}), encoding="utf-8")
        assert dashboard_api.project_info(Workspace.for_project(project_copy), offered)["features"] == expected


# What dbt 1.12 writes for the template's exports.yml plus a second saved query (checked on a
# build): the semantic manifest has no config.meta and no file, and fills an unset schema with
# the target's; dbt's manifest.json has both, and each export's unrendered_config.
SEMANTIC = {"saved_queries": [
    {"name": "kpis_by_week", "label": "Weekly KPIs by brand", "description": "Gross adds, spend and CPA.",
     "query_params": {"metrics": ["gross_adds", "spend", "cpa"],
                      "group_by": ["TimeDimension('metric_time', 'week')", "Dimension('brand__name')"],
                      "order_by": [], "limit": None, "where": None},
     "exports": [{"name": "kpis_weekly", "config": {"export_as": "table", "schema_name": "exports",
                                                    "alias": "kpis_weekly"}}]},
    {"name": "spend_by_channel", "label": None, "description": None,
     "query_params": {"metrics": ["spend"], "group_by": ["Dimension('channel__group_name')"]},
     "exports": [{"name": "spend_channels", "config": {"export_as": "table", "schema_name": "main",
                                                       "alias": "spend_channels"}},
                 {"name": "spend_channels_view", "config": {"export_as": "view", "schema_name": "main",
                                                            "alias": "spend_view"}}]},
]}
DBT = {
    "saved_queries": {
        "saved_query.pipeline.kpis_by_week": {
            "name": "kpis_by_week", "original_file_path": "models/exports.yml",
            "config": {"meta": {"ml_dates": "last_13_weeks"}, "export_as": None, "schema": None},
            "exports": [{"name": "kpis_weekly", "unrendered_config": {"export_as": "table", "schema": "exports",
                                                                      "alias": "kpis_weekly"}}]},
        "saved_query.pipeline.spend_by_channel": {
            "name": "spend_by_channel", "original_file_path": "models/exports.yml",
            "config": {"meta": {}, "export_as": None, "schema": None},
            "exports": [{"name": "spend_channels", "unrendered_config": {"export_as": "table"}},
                        {"name": "spend_channels_view", "unrendered_config": {"export_as": "view", "alias": "spend_view"}}]},
    },
    "nodes": {
        "model.pipeline.fct_marketing": {"resource_type": "model", "name": "fct_marketing", "schema": "main",
                                         "alias": "fct_marketing", "config": {"materialized": "table"}},
        "model.pipeline.int_spend": {"resource_type": "model", "name": "int_spend", "schema": "main",
                                     "alias": "int_spend", "config": {"materialized": "ephemeral"}},
        "seed.pipeline.brands": {"resource_type": "seed", "name": "brands", "schema": "main", "alias": "brands",
                                 "config": {"materialized": "seed"}},
    },
}
EXPORTS_YML = """\
saved_queries:
  - name: kpis_by_week
    label: Weekly KPIs by brand
    description: Gross adds, spend and CPA.
    query_params:
      metrics: [gross_adds, spend, cpa]
      group_by:
        - "TimeDimension('metric_time', 'week')"
        - "Dimension('brand__name')"
    config:
      meta:
        ml_dates: last_13_weeks
    exports:
      - name: kpis_weekly
        config:
          export_as: table
          schema: exports
          alias: kpis_weekly
  - name: spend_by_channel
    query_params:
      metrics: [spend]
      group_by: ["Dimension('channel__group_name')"]
    exports:
      - name: spend_channels
        config:
          export_as: table
      - name: spend_channels_view
        config:
          export_as: view
          alias: spend_view
"""


def _snowflake(tmp_path, monkeypatch, schema="ML_PROD"):
    from metric_layer.targets import Target

    monkeypatch.delenv("SNOWFLAKE_SCHEMA", raising=False)
    monkeypatch.delenv("SNOWFLAKE_DATABASE", raising=False)
    return Target("prod", "snowflake", "prod · snowflake", tmp_path, None, None,
                  settings={"database": "ANALYTICS", "schema": schema})


def test_specs_read_both_of_dbts_manifests(project_copy):
    """The semantic manifest gives the exports; dbt's manifest.json adds ml_dates, the
    file, and whether `schema` was written (D30.2: without it, the target's own)."""
    from metric_layer.exports import specs

    (project_copy.pipeline / "models" / "exports.yml").write_text(EXPORTS_YML, encoding="utf-8")
    found = specs(SEMANTIC, DBT, project=project_copy)
    assert [(s.name, s.saved_query, s.export_as, s.schema, s.alias, s.dates) for s in found] == [
        ("kpis_weekly", "kpis_by_week", "table", "exports", "kpis_weekly", "last_13_weeks"),
        ("spend_channels", "spend_by_channel", "table", None, "spend_channels", None),
        ("spend_channels_view", "spend_by_channel", "view", None, "spend_view", None),
    ]
    assert {s.file for s in found} == {"pipeline/models/exports.yml"}
    assert [s.line for s in found] == [14, 24, 27]
    assert found[0].lines == {"ml_dates": 12, "name": 14, "export_as": 16, "schema": 17, "alias": 18}
    assert found[2].line_of("alias") == 30 and found[1].line_of("alias") == 24  # unset: the export's line
    assert (found[0].label, found[0].description, found[1].label) == ("Weekly KPIs by brand", "Gross adds, spend and CPA.",
                                                                      None)
    # Without dbt's manifest: no dates, no file, and the schema as the semantic manifest has it.
    alone = specs(SEMANTIC)
    assert [(s.schema, s.dates, s.file, s.line) for s in alone] == [("exports", None, "", 0), ("main", None, "", 0),
                                                                    ("main", None, "", 0)]
    # A saved query's own config.schema applies to the exports that don't set one.
    shared = json.loads(json.dumps(DBT))
    shared["saved_queries"]["saved_query.pipeline.spend_by_channel"]["config"]["schema"] = "shared"
    assert [s.schema for s in specs(SEMANTIC, shared)] == ["exports", "shared", "shared"]
    assert specs(None) == specs({}) == specs({"saved_queries": "nope"}) == []


def test_where_exports_land(project_copy, tmp_path, monkeypatch):
    """D30.2: DuckDB writes `schema: x` as x and no schema as main; Snowflake as <SCHEMA>_X
    and <SCHEMA>, in upper case, so environments never overwrite each other's (U71)."""
    from metric_layer.exports import relation, specs

    found = specs(SEMANTIC, DBT)
    assert [relation(s, project_copy.target()) for s in found] == [
        "exports.kpis_weekly", "main.spend_channels", "main.spend_view"]
    assert [relation(s, _snowflake(tmp_path, monkeypatch)) for s in found] == [
        "ML_PROD_EXPORTS.KPIS_WEEKLY", "ML_PROD.SPEND_CHANNELS", "ML_PROD.SPEND_VIEW"]


def test_bad_names_and_collisions_are_refused_at_their_lines(project_copy, tmp_path, monkeypatch):
    """D30.2's refusals, before anything is written: names and aliases, a schema that
    isn't a name, ml_dates that isn't a range, two exports writing one relation, and an
    export writing a dbt model's or seed's relation (an ephemeral model writes none)."""
    from metric_layer.exports import problems, specs

    (project_copy.pipeline / "models" / "exports.yml").write_text(EXPORTS_YML, encoding="utf-8")
    target = project_copy.target()
    assert problems(specs(SEMANTIC, DBT, project=project_copy), DBT, target) == []

    def refused(change) -> list[str]:
        semantic, dbt = json.loads(json.dumps(SEMANTIC)), json.loads(json.dumps(DBT))
        change(semantic, dbt)
        return [f"{e.file}:{e.line} {e.message}" for e in problems(specs(semantic, dbt, project=project_copy), dbt,
                                                                   target)]

    def alias(index, value):
        def change(semantic, dbt):
            semantic["saved_queries"][1]["exports"][index]["config"]["alias"] = value
        return change

    file = "pipeline/models/exports.yml"
    assert refused(alias(1, "Spend View")) == [
        f"{file}:30 Spend View can't be an export's alias. Use lowercase letters, digits and _, starting with a letter "
        "or _, at most 63 characters."]
    assert refused(alias(1, "spend_channels")) == [
        f"{file}:30 spend_channels_view would write main.spend_channels, which the export spend_channels already "
        "writes. Give it another alias."]
    assert refused(alias(0, "fct_marketing")) == [
        f"{file}:24 spend_channels would write main.fct_marketing, which the model fct_marketing already uses. "
        "Give it another alias."]
    assert refused(alias(0, "brands")) == [
        f"{file}:24 spend_channels would write main.brands, which the seed brands already uses. Give it another alias."]
    assert refused(alias(0, "int_spend")) == []  # ephemeral: no relation

    def rename(semantic, dbt):
        semantic["saved_queries"][0]["exports"][0]["name"] = "9lives"
        dbt["saved_queries"]["saved_query.pipeline.kpis_by_week"]["exports"][0]["name"] = "9lives"
    yml = project_copy.pipeline / "models" / "exports.yml"
    yml.write_text(EXPORTS_YML.replace("- name: kpis_weekly", "- name: 9lives"), encoding="utf-8")
    assert refused(rename) == [f"{file}:14 9lives can't be an export's name. Use lowercase letters, digits and _, "
                               "starting with a letter or _, at most 63 characters."]
    yml.write_text(EXPORTS_YML, encoding="utf-8")

    def dates(semantic, dbt):
        dbt["saved_queries"]["saved_query.pipeline.kpis_by_week"]["config"]["meta"]["ml_dates"] = "last_13_wekes"
    (message,) = refused(dates)
    assert message.startswith(f"{file}:12 ml_dates: ")

    def schema(semantic, dbt):
        dbt["saved_queries"]["saved_query.pipeline.kpis_by_week"]["exports"][0]["unrendered_config"]["schema"] = "my-x"
    assert refused(schema) == [f"{file}:17 my-x can't be an export's schema. Use lowercase letters, digits and _, "
                               "starting with a letter or _, at most 63 characters."]

    # Snowflake compares the final names: an atomic build's manifest names its copies.
    snowflake = _snowflake(tmp_path, monkeypatch)
    copies = json.loads(json.dumps(DBT))
    copies["nodes"]["model.pipeline.fct_marketing"]["schema"] = "ML_PROD__ML_B1A2B3C4D"
    semantic = json.loads(json.dumps(SEMANTIC))
    semantic["saved_queries"][1]["exports"][0]["config"]["alias"] = "fct_marketing"
    assert [str(e) for e in problems(specs(semantic, copies), copies, snowflake)] == [  # no line known: the file
        "models/exports.yml: spend_channels would write ML_PROD.FCT_MARKETING, which the model fct_marketing already "
        "uses. Give it another alias."]


def test_an_atomic_snowflake_build_copies_only_the_schemas_exports_name(project_copy, monkeypatch):
    """PP-swap's prepare (warehouse.py) plans a copy for each export's own schema. dbt
    parses an atomic build under the copy's schema and fills that into an export without
    `schema`, so only dbt's manifest.json tells which exports named one (D30.2)."""
    from metric_layer import dbt, snowswap
    from metric_layer.targets import schema_names
    from metric_layer.warehouse import SnowflakeBuild

    copy = "ML_PROD__ML_B1A2B3C4D"
    semantic = json.loads(json.dumps(SEMANTIC))
    for query in semantic["saved_queries"]:  # as dbt parse fills them in under the copy
        for export in query["exports"]:
            if export["config"]["schema_name"] == "main":
                export["config"]["schema_name"] = copy

    parsed = {"manifest": DBT}

    def parse(context, args):
        assert list(args) == ["parse"]
        project_copy.dbt_target.mkdir(parents=True, exist_ok=True)
        (project_copy.dbt_target / "manifest.json").write_text(json.dumps(parsed["manifest"]), encoding="utf-8")
        (project_copy.dbt_target / "semantic_manifest.json").write_text(json.dumps(semantic), encoding="utf-8")
        return {}

    planned = []

    class Planned(Exception):
        pass

    def plan(settings, build_id, manifest, *, also=()):
        planned.append(list(also))
        raise Planned

    monkeypatch.setattr(dbt, "run_dbt", parse)
    monkeypatch.setattr(snowswap, "plan", plan)
    context = SimpleNamespace(project=project_copy, names=schema_names({"database": "ANALYTICS", "schema": "ML_PROD"}, {}),
                              settings=None, build_id="1A2B3C4D", _preparing=False, _where=lambda: "ANALYTICS.ML_PROD")
    try:
        SnowflakeBuild._prepare(context)
    except Planned:
        pass
    assert planned == [["ML_PROD_EXPORTS"]]
    # A schema that isn't a name gets no copy; the exports step refuses it at its line.
    parsed["manifest"] = json.loads(json.dumps(DBT))
    parsed["manifest"]["saved_queries"]["saved_query.pipeline.spend_by_channel"]["exports"][0]["unrendered_config"][
        "schema"] = "my-x"
    try:
        SnowflakeBuild._prepare(context)
    except Planned:
        pass
    assert planned[1] == ["ML_PROD_EXPORTS"]


# ---- the build's step and ml export, on the template ----------------------------------------------


def _served(project) -> dict:
    return json.loads(project.target().build_info.read_text(encoding="utf-8"))


def _table(project, relation: str):
    import duckdb

    with duckdb.connect(str(project.target().path), read_only=True) as connection:
        return connection.execute(f"select * from {relation}").df()


def test_the_template_builds_its_export(project):
    """D30.1's example: the fourth step, build.json's entry (D30.3), and a table that
    equals the engine's answer for the same saved query: CPA per week and brand, not
    a sum of cells (D30.6)."""
    from datetime import date

    from metric_layer.workspace import Workspace

    info = _served(project)
    assert info["steps"][-1] == {"name": "exports", "detail": "1 table: exports.kpis_weekly (65 rows)"}
    assert info["exports"] == [{**KPIS, "label": "Weekly KPIs by brand",
                                "description": "Gross adds, spend and CPA by week and brand, for spreadsheets and BI "
                                               "tools."}]
    table = _table(project, "exports.kpis_weekly")
    answer = Workspace.for_project(project).engine().query(
        ["gross_adds", "spend", "cpa"], ["metric_time__week", "brand__name"], start=date(2026, 9, 21), end=date(2026, 12, 18))
    key = ["metric_time__week", "brand__name"]
    assert list(table.columns) == KPIS["columns"] and len(table) == len(answer) == 65
    assert table[key].astype(str).values.tolist() == answer.sort_values(key)[key].astype(str).values.tolist()  # in order
    merged = table.merge(answer, on=key, suffixes=("", "_engine"))
    for metric in ("gross_adds", "spend", "cpa"):
        assert ((merged[metric] - merged[f"{metric}_engine"]).abs() < 1e-9).all()
    assert not (merged["cpa"] - merged["spend"] / merged["gross_adds"]).abs().gt(1e-9).any()
    assert table["metric_time__week"].min().date() == date(2026, 9, 21)


def test_ml_export_writes_again_on_the_current_build(project_copy, monkeypatch):
    """ml export (D30.1) on DuckDB: a copy of the build, written and swapped in; ml_dates
    moves with today (ML_TODAY); build.json's entry follows; the build's other files
    stay as they were."""
    from metric_layer import exports

    target = project_copy.target()
    catalog = (target.folder / "catalog.json").read_bytes()
    monkeypatch.setenv("ML_TODAY", "2026-11-30")  # a Monday: last_13_weeks is 7 Sep to 30 Nov
    lines: list[str] = []
    written = exports.export(project_copy, target, [], lines.append)
    assert [line.rsplit(" · ", 1)[0] for line in lines[1:-1]] == [
        "  ✓ kpis_weekly   table exports.kpis_weekly · 65 rows · last_13_weeks (7 Sep – 30 Nov)"]
    assert re.fullmatch(r"\n  Exporting from the build of \d+ \w{3}, \d\d:\d\d \(local · duckdb\)\n", lines[0])
    assert lines[-1] == "\n  Done. 1 export written."
    dates = {"phrase": "last_13_weeks", "start": "2026-09-07", "end": "2026-11-30"}
    assert written[0]["dates"] == dates and _served(project_copy)["exports"][0]["dates"] == dates
    table = _table(project_copy, "exports.kpis_weekly")
    assert str(table["metric_time__week"].min().date()) == "2026-09-07" and len(table) == 65
    assert (target.folder / "catalog.json").read_bytes() == catalog
    assert not target.building_warehouse.exists()

    with pytest.raises(ProjectError, match=r"^No export named kpis_wekly\. Did you mean kpis_weekly\?$"):
        exports.export(project_copy, target, ["kpis_wekly"], lines.append)
    target.build_info.unlink()
    with pytest.raises(ProjectError, match=r"^Nothing built yet for target local\. Run ml build first; ml export "
                                           r"writes into the current build\.$"):
        exports.export(project_copy, target, [], lines.append)


def test_a_failed_ml_export_changes_nothing(project_copy, monkeypatch):
    """DuckDB: the copy goes and the served build stays as it was."""
    from metric_layer import exports

    target = project_copy.target()
    before = (target.path.stat().st_mtime_ns, target.build_info.read_bytes())

    def fail(*args, **kwargs):
        raise exports.ProjectError("pipeline/models/exports.yml, line 14\nkpis_weekly couldn't be written.")

    monkeypatch.setattr(exports, "_write", fail)
    with pytest.raises(ProjectError, match=r"couldn't be written\.\nNothing was changed\.$"):
        exports.export(project_copy, target, [], lambda line: None)
    assert (target.path.stat().st_mtime_ns, target.build_info.read_bytes()) == before
    assert not target.building_warehouse.exists() and not (target.building / "build.json").exists()


def test_a_refused_export_fails_the_build_before_the_swap(project_copy):
    """D30.2 and D30.6: an export that would overwrite a dbt model fails the exports
    step at its line, and the served build stays as it was."""
    from metric_layer.build import build

    target = project_copy.target()
    before = (target.path.stat().st_mtime_ns, target.build_info.read_bytes())
    file = project_copy.pipeline / "models" / "exports.yml"
    file.write_text(file.read_text(encoding="utf-8").replace("schema: exports ", "schema: main ")
                    .replace("alias: kpis_weekly ", "alias: fct_marketing "), encoding="utf-8")
    lines: list[str] = []
    with pytest.raises(ProjectError) as raised:
        build(project_copy, say=lines.append)
    assert str(raised.value).startswith("pipeline/models/exports.yml, line 18\nkpis_weekly would write "
                                        "main.fct_marketing, which the model fct_marketing already uses. Give it "
                                        "another alias.")
    assert "Nothing was changed." in str(raised.value)
    assert [line for line in lines if line.startswith("  ✗")] == ["  ✗ 4/4  exports"]
    assert (target.path.stat().st_mtime_ns, target.build_info.read_bytes()) == before


# ---- Snowflake: views name the final schemas -------------------------------------------------------


def _fake_snowflake():
    """A Snowflake build's warehouse that compiles and records, and runs nothing."""
    from metric_layer.warehouse import Warehouse

    class Fake(Warehouse):
        dialect = "snowflake"

        def __init__(self):
            self.statements_run: list[str] = []

        def statements(self):
            return SimpleNamespace(execute=lambda sql: self.statements_run.append(sql) or [])

        def query(self, sql, params=(), limits=None, *, metrics=()):
            import pandas as pd

            self.statements_run.append(sql)
            if sql.startswith("select count(*)"):
                return pd.DataFrame({"n": [65]})
            return pd.DataFrame(columns=["metric_time__week", "brand__name", "gross_adds", "spend", "cpa"])

    return Fake()


def _relations(manifest: dict, schema: str) -> dict:
    """The semantic manifest with every model under ANALYTICS.<schema>."""
    found = json.loads(json.dumps(manifest))
    for model in found["semantic_models"]:
        alias = model["node_relation"]["alias"]
        model["node_relation"].update(database="ANALYTICS", schema_name=schema,
                                      relation_name=f"ANALYTICS.{schema}.{alias}")
    return found


def test_views_on_snowflake_name_the_final_schemas(project_copy, tmp_path, monkeypatch):
    """D30.2 (fake connector): in an all-or-nothing build a table is made from the
    build's copies, in its schema's copy; a view is made in the copy too, but from
    SQL that names the final schemas, so it stays right after the swap."""
    from metric_layer import exports
    from metric_layer.engine import Engine
    from metric_layer.targets import schema_names
    from metric_layer.warehouse import Warehouse

    built = json.loads(project_copy.target().manifest.read_text(encoding="utf-8"))
    copy = "ML_PROD__ML_B1A2B3C4D"
    semantic = _relations(built, copy)
    query = next(q for q in semantic["saved_queries"] if q["name"] == "kpis_by_week")
    query["exports"].append({"name": "kpis_view", "config": {"export_as": "view", "schema_name": copy,
                                                             "alias": "kpis_view"}})
    dbt_manifest = json.loads((project_copy.dbt_target / "manifest.json").read_text(encoding="utf-8"))
    node = next(n for n in dbt_manifest["saved_queries"].values() if n["name"] == "kpis_by_week")
    node["exports"].append({"name": "kpis_view", "unrendered_config": {"export_as": "view"}})
    project_copy.dbt_manifest.write_text(json.dumps(semantic), encoding="utf-8")
    (project_copy.dbt_target / "manifest.json").write_text(json.dumps(dbt_manifest), encoding="utf-8")
    building = tmp_path / "building"
    building.mkdir()
    (building / "semantic_manifest.json").write_text(json.dumps(_relations(built, "ML_PROD")), encoding="utf-8")

    fake = _fake_snowflake()
    names = schema_names({"database": "ANALYTICS", "schema": "ML_PROD"}, {})
    ctx = SimpleNamespace(atomic=True, manifest=building / "semantic_manifest.json", warehouse=lambda: fake,
                          schema_for=lambda final: names.build("1A2B3C4D", final), exports=[],
                          settings=SimpleNamespace(database="ANALYTICS"), today=TODAY, timezone="UTC")

    class Compiling(Warehouse):  # the engine's queries never run here
        dialect = "snowflake"

        def query(self, *args, **kwargs):
            raise AssertionError("compile only")

    engine = Engine(project_copy.dbt_manifest, Compiling())
    line = exports.run_for_build(project_copy, _snowflake(tmp_path, monkeypatch), ctx, engine, lambda line: None)
    assert line == "1 table, 1 view: ML_PROD_EXPORTS.KPIS_WEEKLY (65 rows), ML_PROD.KPIS_VIEW"
    made = [s for s in fake.statements_run if s.startswith("create or replace")]
    assert made[0].startswith(f"create or replace table ANALYTICS.{copy}_EXPORTS.KPIS_WEEKLY copy grants as\n")
    assert f"ANALYTICS.{copy}." in made[0]  # this build's data
    assert made[1].startswith(f"create or replace view ANALYTICS.{copy}.KPIS_VIEW copy grants as\n")
    assert "ANALYTICS.ML_PROD." in made[1] and "__ML_B" not in made[1].split(" as\n", 1)[1]
    assert [(e["relation"], e["rows"]) for e in ctx.exports] == [("ML_PROD_EXPORTS.KPIS_WEEKLY", 65),
                                                                  ("ML_PROD.KPIS_VIEW", None)]


# ---- planning: dbt's syntax, splits and caps -------------------------------------------------------


def test_saved_query_requests_read_dbts_syntax():
    """group_by and order_by objects become the planner's names; without an order of
    its own a table's rows go by its group-by columns; limit and where are kept."""
    from metric_layer.exports import _name, _request

    assert _name("TimeDimension('metric_time', 'week')") == ("metric_time__week", False)
    assert _name("Dimension('brand__name')") == ("brand__name", False)
    assert _name("Dimension('order__placed_at').grain('month')") == ("order__placed_at__month", False)
    assert _name("Metric('spend').descending(True)") == ("spend", True)
    assert _name(" Entity('customer') ") == ("customer", False)
    assert _name("-spend") == ("spend", True) and _name("spend") == ("spend", False)
    query = SEMANTIC["saved_queries"][0]
    assert _request(query, None, None) == (["gross_adds", "spend", "cpa"], ["metric_time__week", "brand__name"], {
        "start": None, "end": None, "where": [], "time": "metric_time", "order_by": ["metric_time__week", "brand__name"]})
    ordered = {"query_params": {"metrics": ["spend"], "group_by": ["Dimension('channel__group_name')"],
                                "where": {"where_filters": [{"where_sql_template": "{{ Dimension('brand__name') }} = 'A'"}]},
                                "order_by": ["Metric('spend').descending(True)"], "limit": 10}}
    assert _request(ordered, None, None)[2] == {"start": None, "end": None, "time": "metric_time",
                                                "where": ["{{ Dimension('brand__name') }} = 'A'"],
                                                "order_by": ["-spend"], "limit": 10}


def test_a_view_that_needs_ml_to_join_or_cut_is_refused(project_copy, monkeypatch):
    """D30.2: "kpis_by_week mixes daily and weekly metrics, so it can't be a view. Use
    export_as: table." at export_as's line; the same for other splits."""
    from metric_layer import exports

    def part(grain, **more):
        return SimpleNamespace(grain=grain, keep_last=None, clip=None, **more)

    spec = exports.ExportSpec("kpis_view", "kpis_by_week", "view", None, "kpis_view", None, "pipeline/models/exports.yml",
                              14, lines={"name": 14, "export_as": 16})
    plans = {
        "mixes daily and weekly metrics": SimpleNamespace(parts=(part("day"), part("week")), merged=True),
        "runs as two queries that ml joins": SimpleNamespace(parts=(part("day"), part("day")), merged=True),
        "has a running total that ml cuts to its data": SimpleNamespace(parts=(part("day"),), merged=True),
    }
    for words, plan in plans.items():
        engine = SimpleNamespace(plan=lambda *args, plan=plan, **kwargs: plan)
        with pytest.raises(FileError) as raised:
            exports._plan(spec, SEMANTIC["saved_queries"][0], engine, None, TODAY, None, None)
        assert (raised.value.line, raised.value.message) == (
            16, f"kpis_by_week {words}, so it can't be a view. Use export_as: table.")
    table = exports.ExportSpec("kpis_daily", "kpis_by_week", "table", None, "kpis_daily", None,
                               "pipeline/models/exports.yml", 15, lines={"name": 15})
    assert exports._too_big(table, 1_482_300, 2) == ("kpis_daily would have 1,482,300 rows. An export that joins two "
                                                     "queries can hold at most 1,000,000.")


# ---- serving: GET /exports and the CSV --------------------------------------------------------------


def test_the_routes_ml_dev_serves(project):
    """GET /exports lists the build's exports with their downloads and the limits; GET
    /exports/{name}.csv streams one as an attachment; a name the build doesn't list is
    a 404 (D30.3). Both are explore rows, so the cloud keeps Viewers out (U71)."""
    from starlette.testclient import TestClient

    from metric_layer import dashboard_api
    from metric_layer.devserver.app import create_app
    from metric_layer.workspace import Workspace

    rows = {(r.method, r.path): (r.where, r.action) for r in dashboard_api.routes()}
    assert rows[("GET", "/exports")] == rows[("GET", "/exports/{name}.csv")] == ("local and cloud", "explore")
    app = create_app(Workspace.for_project(project), project=project, port=4000)
    with TestClient(app, base_url="http://127.0.0.1:4000") as client:
        listed = client.get("/api/exports").json()
        assert listed == {"exports": [{**_served(project)["exports"][0], "file": "pipeline/models/exports.yml",
                                       "download": "/exports/kpis_weekly.csv"}],
                          "limits": {"rows": 1_000_000, "bytes": 104_857_600, "seconds": 300}}
        got = client.get("/api/exports/kpis_weekly.csv")
        assert got.status_code == 200 and got.headers["content-type"] == "text/csv; charset=utf-8"
        assert got.headers["content-disposition"] == 'attachment; filename="kpis_weekly.csv"'
        lines = got.text.splitlines()
        assert lines[0] == "metric_time__week,brand__name,gross_adds,spend,cpa" and len(lines) == 66
        assert re.fullmatch(r"2026-09-21,Aurora,\d+,\d+,\d+\.\d+", lines[1])  # whole numbers without .0
        missing = client.get("/api/exports/kpis_wekly.csv")
        assert missing.status_code == 404 and missing.json()["error"] == (
            "No export named kpis_wekly. Did you mean kpis_weekly? The build has: kpis_weekly.")
        assert client.get("/api/exports/..%2Fsecrets.csv").status_code == 404
        assert client.get("/api/project").json()["features"]["exports"] is True


def test_downloads_quote_and_stop_at_their_limits(project_copy, caplog):
    """CSV quoting of commas, quotes and line breaks; the row and byte caps end the
    file with a line that says so; each download is logged (D30.3)."""
    import duckdb

    from metric_layer.exports import Limits, stream_csv
    from metric_layer.workspace import Workspace

    target = project_copy.target()
    with duckdb.connect(str(target.path)) as connection:
        connection.execute("create table exports.tricky as select * from (values "
                           "('a,b', 'say \"hi\"', 1.5), ('line\nbreak', null, 2.0), ('plain', 'x', 3.0)) t(name, note, n)")
    info = _served(project_copy)
    info["exports"].append({**KPIS, "name": "tricky", "relation": "exports.tricky", "rows": 3,
                            "columns": ["name", "note", "n"], "dates": None})
    target.build_info.write_text(json.dumps(info), encoding="utf-8")
    ws = Workspace.for_project(project_copy)

    def text(name, limits=None) -> str:
        return b"".join(stream_csv(ws, name, limits or Limits())).decode("utf-8")

    assert text("tricky") == 'name,note,n\n"a,b","say ""hi""",1.5\n"line\nbreak",,2.0\nplain,x,3.0\n'
    assert text("tricky", Limits(rows=2)) == ('name,note,n\n"a,b","say ""hi""",1.5\n"line\nbreak",,2.0\n'
                                              '"Cut here: a download stops at 2 rows. Read exports.tricky in the '
                                              'warehouse for the whole table."\n')
    cut = text("tricky", Limits(bytes=40))
    assert cut.startswith('name,note,n\n"a,b","say ""hi""",1.5\n"Cut here: a download stops at 40 bytes.')
    assert len(text("kpis_weekly", Limits(rows=10)).splitlines()) == 12  # the header, 10 rows, the cut line
    with caplog.at_level("INFO", logger="metric_layer.exports"):
        text("tricky", Limits(rows=2))
    logged = [r for r in caplog.records if r.name == "metric_layer.exports"]
    assert [(r.export, r.rows, r.cut) for r in logged] == [("tricky", 2, "rows")]


def test_download_limits_come_from_the_cloud_settings():
    from metric_layer.exports import Limits

    assert Limits.from_env({}) == Limits(1_000_000, 104_857_600, 300)
    assert Limits.from_env({"EXPORT_DOWNLOAD_MAX_ROWS": "5000", "EXPORT_DOWNLOAD_MAX_BYTES": " 1048576 ",
                            "EXPORT_DOWNLOAD_SECONDS": "60"}) == Limits(5000, 1_048_576, 60)
    with pytest.raises(ProjectError, match=r"^EXPORT_DOWNLOAD_SECONDS must be a whole number above 0, not '0'\.$"):
        Limits.from_env({"EXPORT_DOWNLOAD_SECONDS": "0"})


# ---- what the review found (PP-export's review, 22 Dec) ---------------------------------------------


def test_exports_keep_out_of_mls_own_schemas_and_names(project_copy, tmp_path, monkeypatch):
    """An export may not write where ml keeps its own tables (predictions and @model
    output, snapshots, ingestion's raw data, __ml copies), take a table name Snowflake
    reserves, overwrite a source in the warehouse, or share its name with another export."""
    from metric_layer.exports import problems, specs, usable_schema

    def refused(change, target=None) -> list[str]:
        semantic, dbt = json.loads(json.dumps(SEMANTIC)), json.loads(json.dumps(DBT))
        change(semantic, dbt)
        return [e.message if isinstance(e, FileError) else str(e)
                for e in problems(specs(semantic, dbt, project=project_copy), dbt, target or project_copy.target())]

    (project_copy.pipeline / "models" / "exports.yml").write_text(EXPORTS_YML, encoding="utf-8")

    def schema(value):
        def change(semantic, dbt):
            dbt["saved_queries"]["saved_query.pipeline.kpis_by_week"]["exports"][0]["unrendered_config"]["schema"] = value
        return change

    assert refused(schema("predictions")) == [
        "predictions can't be an export's schema: ml keeps its own tables in predictions. Use another schema, like exports."]
    snowflake = _snowflake(tmp_path, monkeypatch)
    assert refused(schema("raw_exchange_rates"), snowflake) == [
        "raw_exchange_rates can't be an export's schema: ml keeps its own tables in ML_PROD_RAW_EXCHANGE_RATES. Use "
        "another schema, like exports."]
    for value in ("snapshots", "raw", "kpis__ml_dev"):
        assert len(refused(schema(value))) == 1 and not usable_schema(value)
    assert usable_schema("exports") and usable_schema(None) and usable_schema("rawish")

    def alias(value):
        def change(semantic, dbt):
            semantic["saved_queries"][1]["exports"][0]["config"]["alias"] = value
        return change

    assert refused(alias("order")) == ["order can't name an export's table: Snowflake reserves the word. Give it "
                                       "another alias."]
    assert refused(alias("spend__ml_new")) == ["spend__ml_new can't name an export's table: ml names its own tables "
                                               "with __ml. Give it another alias."]

    def twice(semantic, dbt):
        semantic["saved_queries"][1]["exports"][0]["name"] = "kpis_weekly"
        dbt["saved_queries"]["saved_query.pipeline.spend_by_channel"]["exports"][0]["name"] = "kpis_weekly"
    assert refused(twice) == ["kpis_weekly is already the name of an export of kpis_by_week. Give this one another name."]

    def source(semantic, dbt):
        dbt["sources"] = {
            "source.pipeline.loaded.channels": {"resource_type": "source", "source_name": "loaded", "name": "channels",
                                                "identifier": "spend_channels", "schema": "main", "database": "warehouse"},
            "source.pipeline.raw.rates": {"resource_type": "source", "source_name": "raw", "name": "rates",
                                          "schema": "main", "database": "raw", "identifier": "spend_view"}}
    assert refused(source) == ["spend_channels would write main.spend_channels, which the source loaded.channels "
                               "already uses. Give it another alias."]  # raw.duckdb's own tables are another file


def _served_specs(project, change) -> None:
    """The current build's manifests, changed as `change(semantic, dbt)` says, as if built so."""
    target = project.target()
    semantic = json.loads(target.manifest.read_text(encoding="utf-8"))
    dbt = json.loads(target.dbt_manifest.read_text(encoding="utf-8"))
    change(next(q for q in semantic["saved_queries"] if q["name"] == "kpis_by_week"),
           next(n for n in dbt["saved_queries"].values() if n["name"] == "kpis_by_week"))
    target.manifest.write_text(json.dumps(semantic), encoding="utf-8")
    target.dbt_manifest.write_text(json.dumps(dbt), encoding="utf-8")


def _kind(project, schema: str, table: str) -> str:
    import duckdb

    with duckdb.connect(str(project.target().path), read_only=True) as connection:
        return connection.execute("select table_type from information_schema.tables where table_schema = ? and "
                                  "table_name = ?", [schema, table]).fetchone()[0]


def test_an_export_changes_from_table_to_view_and_back(project_copy):
    """Neither warehouse replaces a table with a view: what the last build made goes first."""
    from metric_layer import exports

    def as_view(query, node):
        query["exports"][0]["config"]["export_as"] = "view"
        node["exports"][0]["unrendered_config"]["export_as"] = "view"

    def as_table(query, node):
        query["exports"][0]["config"]["export_as"] = "table"
        node["exports"][0]["unrendered_config"]["export_as"] = "table"

    target = project_copy.target()
    assert _kind(project_copy, "exports", "kpis_weekly") == "BASE TABLE"
    _served_specs(project_copy, as_view)
    [entry] = exports.export(project_copy, target, [], lambda line: None)
    assert (entry["as"], entry["rows"], _kind(project_copy, "exports", "kpis_weekly")) == ("view", None, "VIEW")
    assert len(_table(project_copy, "exports.kpis_weekly")) == 65
    _served_specs(project_copy, as_table)
    [entry] = exports.export(project_copy, target, [], lambda line: None)
    assert (entry["rows"], _kind(project_copy, "exports", "kpis_weekly")) == (65, "BASE TABLE")


def test_a_table_has_the_engines_column_order(project_copy):
    """engine.query puts the group-by columns first, as asked, then the metrics; a
    table written inside the warehouse does too, whatever order MetricFlow's SQL has."""
    from metric_layer import exports

    def brand_first(query, node):
        query["query_params"]["group_by"] = ["Dimension('brand__name')", "TimeDimension('metric_time', 'week')"]
        query["query_params"]["metrics"] = ["spend", "gross_adds"]

    _served_specs(project_copy, brand_first)
    [entry] = exports.export(project_copy, project_copy.target(), [], lambda line: None)
    columns = ["brand__name", "metric_time__week", "spend", "gross_adds"]
    assert entry["columns"] == columns and list(_table(project_copy, "exports.kpis_weekly").columns) == columns


def test_a_download_that_cant_start_is_an_error_and_head_reads_nothing(project_copy, caplog):
    """The first chunk is read before the answer, so a table the warehouse doesn't have
    is a 422 with a sentence, not a 200 with an empty file. HEAD answers the headers
    without reading the export, and isn't logged as a download."""
    from starlette.testclient import TestClient

    from metric_layer.devserver.app import create_app
    from metric_layer.workspace import Workspace

    info = _served(project_copy)
    info["exports"].append({**KPIS, "name": "gone", "relation": "exports.gone"})
    project_copy.target().build_info.write_text(json.dumps(info), encoding="utf-8")
    app = create_app(Workspace.for_project(project_copy), project=project_copy, port=4000)
    with TestClient(app, base_url="http://127.0.0.1:4000") as client, caplog.at_level("INFO", "metric_layer.exports"):
        gone = client.get("/api/exports/gone.csv")
        assert gone.status_code == 422 and gone.json()["error"].startswith("gone can't be read from the warehouse (")
        head = client.head("/api/exports/kpis_weekly.csv")
        assert head.status_code == 200 and head.content == b""
        assert head.headers["content-disposition"] == 'attachment; filename="kpis_weekly.csv"'
        assert [r.export for r in caplog.records if r.name == "metric_layer.exports"] == ["gone"]  # a failed start


def test_a_download_stops_at_its_time_limit_between_chunks():
    """Snowflake's stream() times only the query; the download keeps its own clock."""
    import time as clock

    import pandas as pd

    from metric_layer.exports import Limits, stream_csv

    class Slow:
        closed = False

        def stream(self, sql, params, batch_rows, limits):
            try:
                for start in range(0, 50, 10):
                    clock.sleep(0.3)
                    yield pd.DataFrame({"n": range(start, start + 10)})
            finally:
                Slow.closed = True

    ws = SimpleNamespace(name="demo", warehouse=Slow(), build_info=lambda: {"exports": [
        {**KPIS, "name": "slow", "relation": "exports.slow"}]})
    text = b"".join(stream_csv(ws, "slow", Limits(seconds=1))).decode("utf-8")
    lines = text.splitlines()
    assert 21 <= len(lines) <= 42 and lines[-1].startswith('"Cut here: this download ran out of time after ')
    assert Slow.closed  # the warehouse's stream goes at once


def test_a_failed_swap_in_ml_export_says_only_what_the_swap_said(project_copy, monkeypatch):
    """ml build's rule (its `swapping`): once the copy is being swapped in, the swap's
    message says what moved and what went back; nothing is added, nothing deleted."""
    from metric_layer import exports
    from metric_layer.warehouse import DuckDbBuild

    def swap_failed(self):
        raise ProjectError("data/warehouse.duckdb couldn't be replaced. Everything was put back as it was.")

    monkeypatch.setattr(DuckDbBuild, "finish", swap_failed)
    target = project_copy.target()
    with pytest.raises(ProjectError) as raised:
        exports.export(project_copy, target, [], lambda line: None)
    assert str(raised.value) == "data/warehouse.duckdb couldn't be replaced. Everything was put back as it was."
    assert target.building_warehouse.exists()  # left for the swap's own account, and the next build
