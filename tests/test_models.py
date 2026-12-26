"""The Models page's data (contract Part 12, NEW-14; track PD5+): FACT and DIM,
row estimates, and the routes GET /models, GET /models/{name} and POST
/models/{name}/open.

NEW-14.7's list: FACT/DIM for each rule on fixtures in both YAML styles, and for the
template's models as listed; rowsAbout on DuckDB and compiled for Snowflake; the two
routes' payloads. The page itself is tests/test_page_curation.py's.
"""

from __future__ import annotations

from pathlib import Path

import duckdb
import pandas as pd
import pytest

from metric_layer import catalog, curation, extensions
from metric_layer.files import ProjectError
from metric_layer.workspace import Workspace

extensions.load()


@pytest.fixture
def ws(project):
    workspace = Workspace.for_project(project, locked=True)
    yield workspace
    workspace.close()


def test_the_templates_models_are_labelled_as_new_14_4_lists_them(ws):
    found = {m["name"]: (m["tableType"], m["tableTypeFrom"]) for m in catalog.load(ws).models}
    assert found == {
        "fct_marketing": ("fact", "metrics"), "fct_predicted_gross_adds": ("fact", "metrics"),
        "fct_exchange_rates": ("fact", "metrics"), "fct_spend_fx": ("fact", "metrics"),
        "fct_site_visits": ("fact", "metrics"),
        "dim_brands": ("dimension", "links"), "dim_channels": ("dimension", "links"),
        "dim_currencies": ("dimension", "links"),
        "metricflow_time_spine": ("other", "other"), "metricflow_time_spine_hour": ("other", "other"),
        "currencies": ("other", "other"), "sample_brands": ("other", "other"), "sample_channels": ("other", "other"),
    }
    assert all(t == "fact" for name, (t, _) in found.items() if name.startswith("fct_"))
    assert all(t == "dimension" for name, (t, _) in found.items() if name.startswith("dim_"))


# Both YAML styles: dbt's current one (metrics on a model's semantic model) and the
# older semantic_models: block with measures; each of NEW-14.4's five steps.
SEMANTIC = {
    "semantic_models": [
        {"name": "orders", "node_relation": {"alias": "orders_mart", "relation_name": '"w"."main"."orders_mart"'},
         "entities": [{"name": "order", "type": "primary", "expr": "order_id"}, {"name": "customer", "type": "foreign"}],
         "dimensions": [{"name": "ordered_at", "type": "time"}], "measures": [{"name": "order_total", "agg": "sum"}]},
        {"name": "customers", "node_relation": {"alias": "customers", "relation_name": '"w"."main"."customers"'},
         "entities": [{"name": "customer", "type": "primary", "expr": "customer_id"}],
         "dimensions": [{"name": "region", "type": "categorical", "label": "Region"}], "measures": []},
        {"name": "visits", "node_relation": {"alias": "fct_visits", "relation_name": '"w"."main"."fct_visits"'},
         "entities": [{"name": "visit", "type": "primary"}], "dimensions": [], "measures": []},
        {"name": "tickets", "node_relation": {"alias": "mart_tickets", "relation_name": '"w"."main"."mart_tickets"'},
         "entities": [{"name": "ticket", "type": "primary"}], "dimensions": [], "measures": []},
    ],
    "metrics": [
        {"name": "revenue", "type": "simple", "type_params": {"measure": {"name": "order_total"}}},  # the older style
        {"name": "tickets", "type": "simple", "label": "Tickets",
         "type_params": {"expr": "1", "metric_aggregation_params": {"semantic_model": "tickets", "agg": "sum"}}},
    ],
}


def node(name: str, **more) -> tuple[str, dict]:
    return f"model.p.{name}", {"name": name, "resource_type": "model", "unique_id": f"model.p.{name}", "alias": name,
                               "database": "w", "schema": "main", "original_file_path": f"models/{name}.sql",
                               "relation_name": f'"w"."main"."{name}"', "config": {"materialized": "table"}, **more}


DBT = {
    "nodes": dict([
        node("orders_mart"), node("customers"), node("fct_visits"), node("mart_tickets"),
        node("dim_regions"), node("fact_sessions"), node("staging_orders"),
        node("forced", config={"materialized": "view", "meta": {"table_type": "dimension"}}),
    ]),
    "semantic_models": {
        f"semantic_model.p.{sm['name']}": {"name": sm["name"], "depends_on": {"nodes": [f"model.p.{sm['node_relation']['alias']}"]}}
        for sm in SEMANTIC["semantic_models"]},
}


def test_fact_and_dim_for_each_rule_in_both_styles():
    built = catalog.build_catalog(SEMANTIC, DBT, ranges=False, warehouse=False)
    found = {m["name"]: (m["tableType"], m["tableTypeFrom"]) for m in built["models"]}
    assert found == {
        "forced": ("dimension", "meta"),  # 1. the model's own table_type
        "orders_mart": ("fact", "metrics"),  # 2. measures, in the older semantic_models: style
        "mart_tickets": ("fact", "metrics"),  # 2. metrics, in dbt's current style
        "customers": ("dimension", "links"),  # 3. a primary entity others use as a foreign one, no metrics
        "fct_visits": ("fact", "name"), "fact_sessions": ("fact", "name"), "dim_regions": ("dimension", "name"),  # 4.
        "staging_orders": ("other", "other"),  # 5.
    }
    models = {m["name"]: m for m in built["models"]}
    assert models["orders_mart"]["style"] == "semantic_models" and models["mart_tickets"]["style"] == "models"
    assert models["orders_mart"]["metrics"] == ["revenue"] and models["customers"]["metrics"] == []
    assert models["staging_orders"]["style"] is None and models["forced"]["materialized"] == "view"
    assert {m["name"]: m["semanticModel"] for m in built["metrics"]} == {"revenue": "orders", "tickets": "tickets"}
    assert [m["name"] for m in built["models"]][:4] == ["fact_sessions", "fct_visits", "mart_tickets", "orders_mart"]


def test_a_table_says_the_settings_the_project_set_for_it():
    """`config` is how a table is kept, as the project set it: a default of dbt's that nobody wrote is left out."""
    key, kept = node("orders_by_day", config={
        "materialized": "incremental", "incremental_strategy": "merge", "unique_key": "id", "on_schema_change": "ignore",
        "cluster_by": ["day", "shop"], "full_refresh": None, "transient": True, "tags": [], "enabled": True},
        unrendered_config={"materialized": "incremental", "incremental_strategy": "merge", "unique_key": "id", "cluster_by": ["day", "shop"]})
    assert catalog._settings(kept) == {"incremental_strategy": "merge", "unique_key": "id", "cluster_by": ["day", "shop"]}
    assert list(catalog._settings(kept)) == ["incremental_strategy", "unique_key", "cluster_by"]  # in the order a page says them
    # a manifest that doesn't say what was written gives every setting that has a value
    del kept["unrendered_config"]
    assert catalog._settings(kept) == {"incremental_strategy": "merge", "unique_key": "id", "on_schema_change": "ignore",
                                       "cluster_by": ["day", "shop"], "transient": True}
    assert catalog._settings({"config": {"materialized": "table", "transient": False, "unique_key": ""}}) == {}
    built = catalog.build_catalog(SEMANTIC, {**DBT, "nodes": {**DBT["nodes"], key: kept}}, ranges=False, warehouse=False)
    models = {m["name"]: m for m in built["models"]}
    assert models["orders_by_day"]["materialized"] == "incremental" and models["orders_by_day"]["config"]["incremental_strategy"] == "merge"
    assert models["orders_mart"]["config"] == {}  # a plain table set nothing


def test_a_bad_table_type_names_its_file():
    dbt = {"nodes": dict([node("mart_orders", patch_path="pipeline://models/marts.yml",
                               config={"meta": {"table_type": "facts"}})])}
    with pytest.raises(ProjectError, match=r"^pipeline/models/marts.yml: table_type on mart_orders must be fact, "
                                           r"dimension or other.$"):
        curation._check_table_types(dbt)
    curation._check_table_types({"nodes": dict([node("ok", config={"meta": {"table_type": "other"}})])})


class Recording:
    """A warehouse that records what it is asked and answers from a table of frames."""

    def __init__(self, dialect: str, answers: list[pd.DataFrame]):
        self.dialect, self.answers, self.calls = dialect, list(answers), []

    def query(self, sql, params=(), limits=None, *, metrics=()):
        self.calls.append((sql, list(params)))
        return self.answers.pop(0)


def test_a_column_keeps_what_the_projects_yaml_says_of_it():
    """A column the project describes carries those words, on one line, whatever case the warehouse
    gives its name; a column it says nothing of carries none."""
    unique, made = node("fct_orders", database="ANALYTICS", schema="ML_PROD")
    made["columns"] = {"order_id": {"name": "order_id", "description": "One order,\n  counted once"}, "status": {"name": "status", "description": ""}}
    found = catalog.build_catalog(
        {"semantic_models": [], "metrics": []}, {"nodes": {unique: made}, "semantic_models": {}},
        type("E", (), {"warehouse": Recording("snowflake", [
            pd.DataFrame([["ANALYTICS", "ML_PROD", "FCT_ORDERS", "ORDER_ID", "NUMBER"],
                          ["ANALYTICS", "ML_PROD", "FCT_ORDERS", "STATUS", "TEXT"]]),
            pd.DataFrame([["ANALYTICS", "ML_PROD", "FCT_ORDERS", 10]])])})(), ranges=False)
    assert found["models"][0]["columns"] == [{"name": "ORDER_ID", "type": "NUMBER", "description": "One order, counted once"},
                                             {"name": "STATUS", "type": "TEXT"}]


def test_row_estimates_and_column_types_on_duckdb_and_compiled_for_snowflake(tmp_path):
    from metric_layer.warehouse import DuckDbWarehouse

    path = tmp_path / "warehouse.duckdb"
    with duckdb.connect(str(path)) as connection:
        connection.execute("create table fct_orders as select range as order_id, 'x' as status from range(1234)")
        connection.execute("create view dim_status as select distinct status from fct_orders")
    nodes = dict([node("fct_orders", database="warehouse"), node("dim_status", database="warehouse")])
    warehouse = DuckDbWarehouse(path, locked=True)
    try:
        columns, rows = catalog._warehouse_facts(type("E", (), {"warehouse": warehouse})(), nodes)
    finally:
        warehouse.close()
    assert rows == {("warehouse", "main", "fct_orders"): 1234}  # a view has no estimate
    assert columns[("warehouse", "main", "fct_orders")] == [("order_id", "BIGINT"), ("status", "VARCHAR")]
    assert columns[("warehouse", "main", "dim_status")] == [("status", "VARCHAR")]

    roles = catalog.build_catalog(  # review, finding 5: Snowflake's upper-case names still find their roles
        {"semantic_models": [{"name": "orders", "node_relation": {"alias": "fct_orders"},
                              "entities": [{"name": "order", "type": "primary", "expr": "order_id"}],
                              "dimensions": [{"name": "status", "type": "categorical", "expr": "status"}],
                              "measures": []}], "metrics": []},
        {"nodes": dict([node("fct_orders", database="ANALYTICS", schema="ML_PROD")]),
         "semantic_models": {"semantic_model.p.orders": {"name": "orders", "depends_on": {"nodes": ["model.p.fct_orders"]}}}},
        type("E", (), {"warehouse": Recording("snowflake", [
            pd.DataFrame([["ANALYTICS", "ML_PROD", "FCT_ORDERS", "ORDER_ID", "NUMBER"],
                          ["ANALYTICS", "ML_PROD", "FCT_ORDERS", "STATUS", "TEXT"]]),
            pd.DataFrame([["ANALYTICS", "ML_PROD", "FCT_ORDERS", 10]])])})(), ranges=False)
    assert roles["models"][0]["columns"] == [{"name": "ORDER_ID", "type": "NUMBER", "entity": "order"},
                                             {"name": "STATUS", "type": "TEXT", "dimension": "order__status"}]

    snowflake = Recording("snowflake", [
        pd.DataFrame([["ANALYTICS", "ML_PROD", "FCT_ORDERS", "ORDER_ID", "NUMBER"]]),
        pd.DataFrame([["ANALYTICS", "ML_PROD", "FCT_ORDERS", 4800]])])
    nodes = dict([node("fct_orders", database="ANALYTICS", schema="ML_PROD")])
    columns, rows = catalog._warehouse_facts(type("E", (), {"warehouse": snowflake})(), nodes)
    assert rows == {("analytics", "ml_prod", "fct_orders"): 4800}
    assert columns == {("analytics", "ml_prod", "fct_orders"): [("ORDER_ID", "NUMBER")]}
    (types_sql, types_params), (rows_sql, rows_params) = snowflake.calls
    assert types_params == rows_params == ["ml_prod"]  # bound, never written into the text
    assert "information_schema.columns" in types_sql and "lower(table_schema) in (?)" in types_sql
    assert "information_schema.tables" in rows_sql and "row_count" in rows_sql and "table_type = 'BASE TABLE'" in rows_sql
    refused = Recording("snowflake", [])  # a warehouse that refuses: no types, no estimates, no failure
    refused.query = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no privilege"))
    assert catalog._warehouse_facts(type("E", (), {"warehouse": refused})(), nodes) == ({}, {})


def test_get_models(ws):
    found = catalog.models_route(ws)
    assert (found["total"], found["all"], found["nextCursor"]) == (13, 13, None)
    assert found["facets"] == {"tableTypes": [["fact", 5], ["dimension", 3], ["other", 5]],
                               "roles": [["fact", 5], ["dimension", 3], ["seed", 3], ["other", 2]]}
    marketing = next(m for m in found["models"] if m["name"] == "fct_marketing")
    assert marketing == {"name": "fct_marketing", "resourceType": "model", "semanticModel": "marketing",
                         "tableType": "fact", "tableTypeFrom": "metrics", "materialized": "table", "rowsAbout": 32000,
                         "metrics": 5, "dimensions": 1, "description": "", "sqlFile": "pipeline/models/fct_marketing.sql", "madeBy": None, "role": "fact"}
    assert [m["name"] for m in found["models"]][:5] == ["fct_exchange_rates", "fct_marketing", "fct_predicted_gross_adds",
                                                        "fct_site_visits", "fct_spend_fx"]
    dims = catalog.models_route(ws, type="dimension")
    assert [m["name"] for m in dims["models"]] == ["dim_brands", "dim_channels", "dim_currencies"]
    assert dims["facets"]["tableTypes"] == found["facets"]["tableTypes"]  # counts ignore the type filter
    searched = catalog.models_route(ws, search="brand")
    assert [m["name"] for m in searched["models"]] == ["fct_predicted_gross_adds", "dim_brands", "sample_brands"]  # the first one by its description
    paged = catalog.models_route(ws, limit="4", cursor="10")
    assert [m["name"] for m in paged["models"]] == [  # seeds, then the rest
        "sample_channels", "metricflow_time_spine", "metricflow_time_spine_hour"] and paged["nextCursor"] is None
    for bad, message in (({"type": "facts"}, "type is fact, dimension or other"),
                         ({"limit": "0"}, "limit is a whole number from 1 to 200"), ({"cursor": "x"}, "whole numbers")):
        with pytest.raises(ProjectError, match=message):
            catalog.models_route(ws, **bad)


def test_get_a_model(ws):
    found = catalog.model_route(ws, "fct_marketing")
    assert (found["relation"], found["file"], found["yamlFile"], found["primaryEntity"]) == (
        '"warehouse"."main"."fct_marketing"', "pipeline/models/fct_marketing.sql", "pipeline/models/metrics.yml", "fact")
    assert found["links"] == {"out": [
        {"entity": "brand", "to": "dim_brands", "semanticModel": "brands", "label": "Brands", "kind": "many_to_one"},
        {"entity": "channel", "to": "dim_channels", "semanticModel": "channels", "label": "Channels", "kind": "many_to_one"}],
        "in": []}
    assert found["dimensions"] == [{"name": "date", "label": "Date", "type": "time"}]
    defined = {m["name"]: m["expression"] for m in found["metricsDefined"]}
    assert defined == {"gross_adds": "Sum of gross_adds", "spend": "Sum of ad_spend", "cpa": "Spend ÷ Gross adds",
                       "channel_count": "Count of different channel_name", "gross_billings": "Sum of gross_billings"}
    assert {"name": "fact_id", "type": "BIGINT", "entity": "fact"} in found["columns"]
    assert found["lineage"] == "/metrics/gross_adds/lineage"
    assert found["config"] == {}  # the sample sets nothing about how the table is kept
    brands = catalog.model_route(ws, "dim_brands")
    assert [link["from"] for link in brands["links"]["in"]] == ["fct_marketing", "fct_predicted_gross_adds", "fct_site_visits", "fct_spend_fx"]
    assert brands["links"]["out"] == [] and brands["lineage"] is None and brands["metricsDefined"] == []
    seed = catalog.model_route(ws, "sample_brands")
    assert seed["resourceType"] == "seed" and seed["file"] == "pipeline/seeds/sample_brands.csv"
    from metric_layer.dashboard_api import NotFound

    with pytest.raises(NotFound, match="No model named fct_marketng. Did you mean fct_marketing?"):
        catalog.model_route(ws, "fct_marketng")


def test_opening_a_models_file(project_copy, monkeypatch):
    from metric_layer.dashboard_api import NotFound
    from metric_layer.devserver import app

    opened = []
    monkeypatch.setattr(app, "_editor", lambda path: opened.append(path))
    workspace = Workspace.for_project(project_copy, locked=True)
    try:
        answer = catalog.open_model(workspace, "fct_marketing")
        assert opened == [(project_copy.root / "pipeline" / "models" / "fct_marketing.sql").resolve()]
        assert answer == {"opened": True, "path": str(opened[0])}
        catalog.open_model(workspace, "fct_marketing", {"file": "yaml"})  # the file that describes it
        assert opened.pop() == (project_copy.root / catalog.load(workspace).model("fct_marketing")["yamlFile"]).resolve()

        def fail(path):
            raise app.OpenFailed(path)

        monkeypatch.setattr(app, "_editor", fail)
        with pytest.raises(catalog.OpenModelFailed) as failed:
            catalog.open_model(workspace, "fct_marketing")
        assert failed.value.path == str(opened[0])  # the page offers Copy path
        with pytest.raises(NotFound):
            catalog.open_model(workspace, "nothing")
        (project_copy.root / "pipeline" / "models" / "fct_marketing.sql").unlink()
        with pytest.raises(ProjectError, match="isn't in this project any more"):
            catalog.open_model(workspace, "fct_marketing")
    finally:
        workspace.close()


def test_the_open_route_answers_422_with_the_path(project_copy, monkeypatch):
    from metric_layer.dashboard_api import error_body
    from metric_layer.devserver import app

    def fail(path):
        raise app.OpenFailed(path)

    monkeypatch.setattr(app, "_editor", fail)
    workspace = Workspace.for_project(project_copy, locked=True)
    try:
        with pytest.raises(catalog.OpenModelFailed) as failed:
            catalog.open_model(workspace, "dim_brands")
    finally:
        workspace.close()
    status, body = error_body(failed.value)
    assert status == 422 and body["path"].endswith(str(Path("pipeline", "models", "dim_brands.sql")))


def test_an_all_or_nothing_snowflake_build_names_the_final_schemas(monkeypatch):
    """D23: dbt builds into copies (ML_PROD__ML_B<id>) that the swap renames, so
    catalog.json's relations name the schemas the build will be served from."""
    from metric_layer import targets

    class Target:
        type = "snowflake"

    real = targets.schema_names
    monkeypatch.setattr(targets, "schema_names", lambda target: real({"schema": "ML_PROD", "database": "ANALYTICS"}))
    data = {"models": [{"relation": "ANALYTICS.ML_PROD__ML_B1A2B3C4D.fct_marketing"},
                       {"relation": '"ANALYTICS"."ML_PROD__ML_B1A2B3C4D_PREDICTIONS"."predicted"'},
                       {"relation": "ANALYTICS.ML_PROD_RAW_RATES.rates"}, {"relation": None}]}
    catalog._final_relations(data, Target())
    assert [m["relation"] for m in data["models"]] == [
        "ANALYTICS.ML_PROD.fct_marketing", '"ANALYTICS"."ML_PROD_PREDICTIONS"."predicted"',
        "ANALYTICS.ML_PROD_RAW_RATES.rates", None]
    duck = {"models": [{"relation": '"warehouse"."main"."x__ml_b1a2b3c4d"'}]}
    catalog._final_relations(duck, type("T", (), {"type": "duckdb"})())
    assert duck["models"][0]["relation"] == '"warehouse"."main"."x__ml_b1a2b3c4d"'  # DuckDB builds swap files, not schemas



def test_hidden_metrics_leave_the_models_page(big_catalog):
    """Review, finding 6: D25.2's hidden metrics leave the Models page's counts and lists too."""
    workspace = Workspace.for_project(big_catalog, locked=True)
    try:
        row = next(m for m in catalog.models_route(workspace)["models"] if m["name"] == "fct_catalog_sales")
        assert row["metrics"] == catalog.metrics_route(workspace, model="catalog_sales")["total"] == 225
        defined = [m["name"] for m in catalog.model_route(workspace, "fct_catalog_sales")["metricsDefined"]]
        assert len(defined) == 225 and "visit_metric_003" not in defined
        assert "visit_metric_003" in catalog.load(workspace).model("fct_catalog_sales")["metrics"]  # catalog.json keeps it
    finally:
        workspace.close()
