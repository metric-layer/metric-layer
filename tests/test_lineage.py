"""Lineage (lineage.py): what lineage.json holds, and the graph GET /lineage gives a page to walk."""

from __future__ import annotations

import json

import pytest

from conftest import SHIPPED_TEMPLATE
from metric_layer import catalog, extensions, lineage
from metric_layer.build import build
from metric_layer.project import load_project
from metric_layer.scaffold import create_project
from metric_layer.workspace import Workspace

extensions.load()


@pytest.fixture(scope="module")
def ws(tmp_path_factory):
    root = create_project(tmp_path_factory.mktemp("lineage") / "my-business", zone="America/New_York", template=SHIPPED_TEMPLATE)
    project = load_project(root)
    build(project, say=lambda line: None)
    workspace = Workspace.for_project(project)
    yield workspace
    workspace.close()


@pytest.fixture(scope="module")
def graph(ws):
    return lineage.project_lineage(ws)


def around(graph, name):
    return ({a for a, b in graph["edges"] if b == name}, {b for a, b in graph["edges"] if a == name})


def test_from_the_data_that_comes_in_to_the_dashboards(graph):
    """Everything on the way to one number: a CSV file, made-up tables, the fact, its metric, a dashboard."""
    seen, pending = set(), ["dashboard.overview"]
    while pending:
        current = pending.pop()
        if current not in seen:
            seen.add(current)
            pending += around(graph, current)[0]
    assert {"metric.cpa", "metric.sales", "model.fct_transactions", "model.sample_payments", "model.sample_customers", "model.sample_traffic",
            "seed.sample_channels", "seed.sample_plans"} <= seen
    assert around(graph, "source.exchange_rates.rates") == (set(), {"model.fct_exchange_rates"})
    assert around(graph, "metric.cpa")[0] == {"metric.marketing_cost", "metric.sales"}


def test_your_own_python_and_the_forecasts_stand_where_the_data_goes_through_them(graph):
    file = "python.predictions/customer_ltv/model.py"
    assert around(graph, file) == ({"metric.revenue", "metric.renewals", "metric.cancelled_customers"}, {"model.fct_customer_ltv"})
    assert around(graph, "forecast.predicted_sales") == ({"metric.sales"}, {"model.fct_predicted_sales"})
    nodes = {n["id"]: n for n in graph["nodes"]}
    assert nodes[file]["writes"] == ["customer_ltv"] and nodes[file]["file"] == "predictions/customer_ltv/model.py"  # a page names it for its table
    assert {i for i, n in nodes.items() if n.get("predicted")} == {
        "model.fct_customer_ltv", "model.fct_predicted_sales", "model.fct_predicted_revenue",
        "metric.predicted_ltv", "metric.predicted_sales", "metric.predicted_revenue"}


def test_a_table_says_what_it_is_for_and_its_links_which_column_joins(graph):
    roles = {n["name"]: n["role"] for n in graph["nodes"] if "role" in n}
    assert roles["fct_transactions"] == "fact" and roles["dim_customers"] == "dimension"
    assert {name for name, role in roles.items() if role == "step"} == {"sample_customers", "sample_payments", "sample_traffic"}
    assert {name for name, role in roles.items() if role == "seed"} == {"currencies", "sample_channels", "sample_plans"}
    assert {name for name, role in roles.items() if role == "other"} == {"metricflow_time_spine", "metricflow_time_spine_hour"}
    assert {"from": "model.fct_transactions", "to": "model.dim_customers", "column": "customer_id", "key": "customer_id",
            "entity": "customer", "kind": "many_to_one"} in graph["links"]


def test_a_node_says_enough_for_a_page_to_introduce_it(graph):
    """How a metric is calculated and where it is filed, how a table is kept, and where a raw table is in the warehouse."""
    nodes = {n["id"]: n for n in graph["nodes"]}
    assert nodes["metric.cpa"]["expression"] == "Marketing Cost ÷ Sales" and nodes["metric.cpa"]["category"] == "Marketing"
    assert nodes["metric.predicted_sales"]["expression"] == "Forecast of Sales"
    assert all(n["expression"] and n["category"] for n in graph["nodes"] if n["kind"] == "metric")
    # a metric's type, in dbt's words
    assert (nodes["metric.revenue"]["metricKind"], nodes["metric.cpa"]["metricKind"], nodes["metric.lifetime_value"]["metricKind"]) == ("simple", "ratio", "derived")
    assert all(n["metricKind"] for n in graph["nodes"] if n["kind"] == "metric") and "metricKind" not in nodes["model.fct_transactions"]
    assert nodes["model.fct_transactions"]["materialized"] == "table" and nodes["seed.sample_plans"]["materialized"] == "seed"
    assert nodes["source.exchange_rates.rates"]["relation"] == '"raw"."exchange_rates"."rates"'
    assert "expression" not in nodes["model.fct_transactions"] and "materialized" not in nodes["metric.cpa"]


def test_a_raw_table_keeps_what_the_project_says_of_it():
    """lineage.json: a raw table's description and its place in the warehouse, where dbt's manifest holds them."""
    found = lineage.graph({"sources": {
        "source.p.shop.orders": {"name": "orders", "source_name": "shop", "description": "Orders, as the shop sends them",
                                 "relation_name": '"raw"."shop"."orders"', "original_file_path": "models/_sources.yml"},
        "source.p.shop.refunds": {"name": "refunds", "source_name": "shop", "original_file_path": "models/_sources.yml"}},
        "nodes": {"model.p.stg_orders": {"name": "stg_orders", "resource_type": "model", "config": {"materialized": "view"},
                                         "depends_on": {"nodes": ["source.p.shop.orders"]}}}})
    nodes = {n["id"]: n for n in found["nodes"]}
    assert nodes["source.shop.orders"]["description"] == "Orders, as the shop sends them" and nodes["source.shop.orders"]["relation"] == '"raw"."shop"."orders"'
    assert "description" not in nodes["source.shop.refunds"] and "relation" not in nodes["source.shop.refunds"]
    assert nodes["model.stg_orders"]["materialized"] == "view" and found["edges"] == [["source.shop.orders", "model.stg_orders"]]


def test_every_edge_and_link_joins_two_nodes_once(graph):
    ids = [n["id"] for n in graph["nodes"]]
    assert len(ids) == len(set(ids)) and not any(i.startswith("semantic_model.") for i in ids)
    pairs = [tuple(e) for e in graph["edges"]]
    assert len(pairs) == len(set(pairs)) and {end for pair in pairs for end in pair} <= set(ids)
    assert {end for link in graph["links"] for end in (link["from"], link["to"])} <= set(ids)


def test_a_metrics_own_lineage_is_what_is_upstream_of_it(ws):
    found = lineage.metric_lineage(ws, "cpa")
    names = {n["id"] for n in found["nodes"]}
    assert {"metric.cpa", "metric.sales", "semantic_model.traffic", "model.fct_traffic", "seed.sample_channels"} <= names
    assert "metric.revenue" not in names and "model.fct_exchange_rates" not in names
    with pytest.raises(Exception, match="No metric named nothing"):
        lineage.metric_lineage(ws, "nothing")


def test_a_build_from_before_lineage_shows_what_its_catalog_knows(ws):
    file = catalog.file_for(ws).with_name("lineage.json")
    text = file.read_text(encoding="utf-8")
    assert json.loads(text)["format"] == lineage.FORMAT
    file.unlink()
    try:
        found = lineage.project_lineage(ws)
        assert around(found, "model.fct_transactions")[0] == {"model.sample_payments"}
        assert "dashboard.overview" in around(found, "metric.cpa")[1]
    finally:
        file.write_text(text, encoding="utf-8")


def test_the_tables_come_in_groups_and_seeds_and_steps_are_never_offered(ws):
    found = catalog.models_route(ws)
    assert found["facets"]["roles"] == [["fact", 8], ["dimension", 3], ["step", 3], ["seed", 3], ["other", 2]]
    order = [m["role"] for m in found["models"]]
    assert order == sorted(order, key=catalog.ROLES.index)
    assert {m["name"] for m in catalog.models_route(ws, role="seed")["models"]} == {"currencies", "sample_channels", "sample_plans"}
    with pytest.raises(Exception, match="role is fact, dimension, step, seed or other"):
        catalog.models_route(ws, role="staging")
