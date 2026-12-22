"""Saved-query exports (contract Part 11, D30): the specs read from dbt's manifests,
the build step, ml export, GET /exports and the CSV download."""

from __future__ import annotations

import json
from types import SimpleNamespace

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
    assert [e.message for e in problems(specs(semantic, copies), copies, snowflake)] == [
        "spend_channels would write ML_PROD.FCT_MARKETING, which the model fct_marketing already uses. "
        "Give it another alias."]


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
