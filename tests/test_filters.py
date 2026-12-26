"""PD2 (contract Part 11, D13; Part 12, 12.2.5): the filters ml writes. Every
operator's clause, checked against the rows it should keep; blank values; numbers;
AND/OR trees and their limits; metric conditions over the dates shown; and rule
22's payloads refused on every path, and dropped from a metric condition."""

from __future__ import annotations

import json
import re
import shutil
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

import duckdb
import pytest

from metric_layer import filters
from metric_layer.build import build
from metric_layer.files import ProjectError, UsageError
from metric_layer.project import load_project
from metric_layer.scaffold import create_project
from metric_layer.workspace import Workspace

from pathlib import Path

FIXTURES = Path(__file__).parent / "fixtures" / "pd2"
REFUSED = "Values with {{ or {% can't be used as filters."
PAYLOADS = ("{{ env_var('X') }}", 'x{{ "\\x27" }} or 1=1 --', '{{ "%c" % 39 }}',
            '{{ "%c"|format(39) }} or 1=1 or {{ "%c"|format(39) }}', "{# c #}", "{% raw %}x{% endraw %}")
LAST_30 = (date(2026, 11, 19), date(2026, 12, 18))
X = "channel__group_name"


@pytest.fixture(scope="session")
def orders_project(tmp_path_factory):
    """The template plus PD2's orders: order__amount (a number, every 50th order
    without one) and order__is_paid (a boolean), linked to brand and channel."""
    root = create_project(tmp_path_factory.mktemp("projects") / "orders")
    for name in ("fct_orders.sql", "orders.yml"):
        shutil.copy(FIXTURES / name, root / "pipeline" / "models" / name)
    loaded = load_project(root)
    build(loaded, say=lambda line: None)
    return loaded


def workspace(project) -> Workspace:
    return Workspace.for_project(project)


@pytest.fixture
def orders(orders_project):
    ws = workspace(orders_project)
    yield ws
    ws.close()


@pytest.fixture
def demo(project):
    ws = workspace(project)
    yield ws
    ws.close()


def total(ws: Workspace, metric: str, clauses) -> float:
    value = float(ws.engine().query([metric], where=list(clauses))[metric].iloc[0])
    return 0.0 if value != value else value  # a sum over no rows is null


def rows(ws: Workspace, condition: str) -> float:
    """What filtering the raw rows keeps (the experiment): orders joined to their channel."""
    sql = ("select count(*) as n from fct_orders o join dim_channels c on c.channel_name = o.channel_name "
           f"where {condition}")
    return float(ws._query(sql, [])["n"].iloc[0])


# ---- every operator's SQL (D13.4) ---------------------------------------------------------------


NUMBER_CASES = [
    ({"op": "between", "values": [100, 200]}, "({x} >= 100 and {x} <= 200)", "o.amount between 100 and 200"),
    ({"op": "between", "values": [100, None]}, "{x} >= 100", "o.amount >= 100"),
    ({"op": "between", "values": [None, 50]}, "{x} <= 50", "o.amount <= 50"),
    ({"op": ">=", "values": [250]}, "{x} >= 250", "o.amount >= 250"),
    ({"op": "<=", "values": ["99.5"]}, "{x} <= 99.5", "o.amount <= 99.5"),
    ({"op": ">", "values": [250]}, "{x} > 250", "o.amount > 250"),
    ({"op": "<", "values": [10]}, "{x} < 10", "o.amount < 10"),
    ({"op": "=", "values": [37]}, "{x} = 37", "o.amount = 37"),
    ({"op": "!=", "values": [37]}, "({x} <> 37 or {x} is null)", "(o.amount <> 37 or o.amount is null)"),
    ({"op": "is_null"}, "{x} is null", "o.amount is null"),
    ({"op": "is_not_null"}, "{x} is not null", "o.amount is not null"),
]


@pytest.mark.parametrize("given, clause, raw", NUMBER_CASES)
def test_number_operators_write_their_sql(orders, given, clause, raw):
    x = "{{ Dimension('order__amount') }}"
    written = orders.where("orders", {"order__amount": given})
    assert written == [clause.format(x=x)]
    assert total(orders, "orders", written) == rows(orders, raw)


def test_text_boolean_and_entity_operators(orders):
    g, b, p = "{{ Dimension('channel__group_name') }}", "{{ Entity('brand') }}", "{{ Dimension('order__is_paid') }}"
    cases = [
        ({X: ["Social"]}, f"{g} = 'Social'", "c.group_name = 'Social'"),
        ({X: ["Social", "Display"]}, f"{g} in ('Social', 'Display')", "c.group_name in ('Social', 'Display')"),
        ({X: {"op": "not_in", "values": ["Social"]}}, f"({g} not in ('Social') or {g} is null)",
         "(c.group_name <> 'Social' or c.group_name is null)"),
        ({"brand": {"op": "not_in", "values": ["Aurora"]}}, f"({b} not in ('Aurora') or {b} is null)",
         "o.brand_name <> 'Aurora'"),
        ({"order__is_paid": {"op": "=", "values": [True]}}, f"{p} = true", "o.is_paid"),
        ({"order__is_paid": {"op": "=", "values": [False]}}, f"{p} = false", "not o.is_paid"),
        ({"order__is_paid": ["true"]}, f"{p} = true", "o.is_paid"),
    ]
    for given, clause, raw in cases:
        written = orders.where("orders", given)
        assert written == [clause], given
        assert total(orders, "orders", written) == rows(orders, raw), given


def test_an_or_across_two_semantic_models_keeps_what_the_raw_rows_do(orders):
    """The experiment (D13.7): channels and orders are two semantic models."""
    tree = {"any": [{"dimension": X, "op": "in", "values": ["Social"]},
                    {"dimension": "order__amount", "op": ">=", "values": [250]},
                    {"all": [{"dimension": "brand__name", "in": ["Aurora"]},
                             {"dimension": "channel__name", "not_in": ["TikTok"]}]}]}
    written = orders.where("orders", None, tree)
    assert len(written) == 1 and written[0].startswith("(") and " or " in written[0]
    raw = ("c.group_name = 'Social' or o.amount >= 250 or "
           "(o.brand_name = 'Aurora' and (c.channel_name <> 'TikTok' or c.channel_name is null))")
    assert total(orders, "orders", written) == rows(orders, raw)


def test_values_must_exist_and_text_dimensions_take_text_operators(orders):
    with pytest.raises(ProjectError, match=r"^'Zeta' isn't a value of brand__name\.$"):
        orders.where("orders", {"brand__name": {"op": "not_in", "values": ["Zeta"]}})
    with pytest.raises(ProjectError, match=r"^brand__name holds text, so it takes in, not_in, is_null or is_not_null\.$"):
        orders.where("orders", {"brand__name": {"op": ">=", "values": [5]}})
    with pytest.raises(ProjectError, match=r"order__is_paid holds true or false"):
        orders.where("orders", {"order__is_paid": {"op": ">", "values": [0]}})


@pytest.mark.parametrize("bad", ["1; drop table x", "1e999", "0x10", " 1", "1,000", "NaN", "Infinity", "'1'",
                                 float("nan"), float("inf"), True, "1" * 16, "1.1234567"])
def test_number_inputs_are_refused(orders, bad):
    with pytest.raises(ProjectError, match="order__amount takes a number"):
        orders.where("orders", {"order__amount": {"op": ">=", "values": [bad]}})


# ---- blank (12.2.5) -------------------------------------------------------------------------------


def test_the_blank_table_on_blank_groups(blank_groups_project):
    """12.2.5's seven rows: exclude keeps blank rows unless (blank) is ticked."""
    ws = workspace(blank_groups_project)
    try:
        def of(given):
            return total(ws, "gross_adds", ws.where("gross_adds", {X: given}) if given else [])

        every, social, blank = of(None), of(["Social"]), of({"op": "is_null"})
        assert blank > 0 and social > 0
        assert of(["Social", "Paid Search"]) == social + of(["Paid Search"])
        assert of({"op": "in", "values": ["Social"], "blank": True}) == social + blank
        assert of({"op": "not_in", "values": ["Social"]}) == every - social  # blanks kept
        assert of({"op": "not_in", "values": ["Social"], "blank": True}) == every - social - blank
        assert of({"op": "is_not_null"}) == every - blank
    finally:
        ws.close()


def test_empty_text_is_blank_only_where_a_dimension_holds_it(project_copy):
    with duckdb.connect(str(project_copy.warehouse)) as connection:
        connection.execute("update dim_channels set group_name = '' where channel_name = 'Email'")
    ws = workspace(project_copy)
    try:
        g = "{{ Dimension('channel__group_name') }}"
        assert filters.has_empty_text(ws, X) and not filters.has_empty_text(ws, "brand__name")
        assert ws.where("gross_adds", {X: {"op": "is_null"}}) == [f"({g} is null or {g} = '')"]
        assert ws.where("gross_adds", {X: {"op": "is_not_null"}}) == [f"({g} is not null and {g} <> '')"]
        assert ws.where("gross_adds", {X: {"op": "in", "values": ["Social"], "blank": True}}) == [
            f"({g} = 'Social' or {g} is null or {g} = '')"]
        assert ws.where("gross_adds", {X: {"op": "not_in", "values": ["Social"], "blank": True}}) == [
            f"({g} not in ('Social') and {g} is not null and {g} <> '')"]
        email = total(ws, "gross_adds", ws.where("gross_adds", {"channel__name": ["Email"]}))
        assert total(ws, "gross_adds", ws.where("gross_adds", {X: {"op": "is_null"}})) == email
        assert ws.where("gross_adds", {"brand__name": {"op": "is_null"}}) == ["{{ Dimension('brand__name') }} is null"]
    finally:
        ws.close()


def test_blank_with_no_values_is_refused():
    with pytest.raises(ProjectError, match='^Use op: is_null for "blank only".$'):
        filters.normalize({X: {"op": "in", "values": [], "blank": True}})
    with pytest.raises(ProjectError, match="blank goes with in or not_in"):
        filters.normalize({"order__amount": {"op": ">=", "values": [1], "blank": True}})


def test_a_dimension_two_joins_away(two_hop_project):
    ws = workspace(two_hop_project)
    try:
        name = "channel__channel_group__owner"
        written = ws.where("gross_adds", {name: {"op": "not_in", "values": ["Brand team"]}})
        short = "{{ Dimension('channel_group__owner', entity_path=['channel']) }}"
        assert written == [f"({short} not in ('Brand team') or {short} is null)"]
        assert sorted(ws.values(name)) == ["Brand team", "Performance team"]
        kept = total(ws, "gross_adds", written)
        brand_team = total(ws, "gross_adds", ws.where("gross_adds", {name: ["Brand team"]}))
        assert kept + brand_team == total(ws, "gross_adds", [])
    finally:
        ws.close()


# ---- trees and their limits (D13.2) ---------------------------------------------------------------


def _deep(levels: int) -> dict:
    node = {"dimension": X, "op": "in", "values": ["Social"]}
    for _ in range(levels):
        node = {"any": [node]}
    return node


def test_tree_limits():
    filters.tree(_deep(3))
    with pytest.raises(ProjectError, match="Filter trees go 3 groups deep at most."):
        filters.tree(_deep(4))
    many = {"any": [{"dimension": X, "op": "in", "values": ["Social"]}] * 20}
    filters.tree(many)
    with pytest.raises(ProjectError, match="A filter tree has at most 20 conditions."):
        filters.tree({"any": many["any"] + many["any"][:1]})
    with pytest.raises(ProjectError, match="Pick at most 200 values"):
        filters.normalize({"brand__name": [f"b{i}" for i in range(201)]})
    for bad, message in ((["x"], "where is a tree"), ({"any": []}, "at least one"), ({"any": [1], "all": [1]}, "either any or all"),
                         ({"any": [{"dimension": X, "op": "like", "values": ["x"]}]}, "isn't a filter operator"),
                         ({"any": [{"dimension": "a b", "op": "in", "values": ["x"]}]}, "isn't a dimension name")):
        with pytest.raises(ProjectError, match=message):
            filters.tree(bad)


def test_a_tools_tree_must_apply_as_its_filters_must(orders):
    """A tool never gives unfiltered numbers for a tree it couldn't use: the tree is
    refused, as a filter is (2.4.4); a dashboard skips it with a note instead (review)."""
    from metric_layer import tools

    tree = {"any": [{"dimension": "order__amount", "op": ">=", "values": [250]}]}
    with pytest.raises(ProjectError, match="^gross_adds can't be filtered by order__amount, so the filter tree can't "
                                           "be used with it."):
        orders.where("gross_adds", None, tree)
    assert orders.where("orders", None, tree) == ["{{ Dimension('order__amount') }} >= 250"]
    with pytest.raises(ProjectError, match="Query gross_adds on its own, without that filter."):
        tools.query_metrics(orders, ["orders", "gross_adds"], where=tree)


def test_normalize_gives_one_form(orders):
    found = filters.normalize({"brand__name": "Aurora", X: {"op": "not_in", "values": ["Social"], "blank": True},
                               "order__amount": {"op": "between", "values": ["100", None]}},
                              {"any": [{"dimension": X, "in": ["Social"]}, {"dimension": "order__amount", "op": ">=", "value": 250}]})
    assert found.filters == {"brand__name": ["Aurora"], X: {"op": "not_in", "values": ["Social"], "blank": True},
                             "order__amount": {"op": "between", "values": [100, None]}}
    assert found.where == {"any": [{"dimension": X, "op": "in", "values": ["Social"]},
                                   {"dimension": "order__amount", "op": ">=", "values": [250]}]}
    assert filters.normalize(found.filters, found.where) == found


def test_numbers_keep_every_digit(orders):
    """15 digits and 6 after the point can be more than a float holds: such a
    number goes on as its digits, so a request reads back the same (review)."""
    exact = "999999999999999.999999"
    found = filters.normalize({"order__amount": {"op": ">=", "values": [exact]}})
    assert found.filters["order__amount"] == {"op": ">=", "values": [exact]}
    assert filters.normalize(found.filters) == found
    assert filters.normalize({"order__amount": {"op": "<", "values": ["99.5"]}}).filters["order__amount"] == {
        "op": "<", "values": [99.5]}
    assert orders.where("orders", found.filters) == [f"{{{{ Dimension('order__amount') }}}} >= {exact}"]


# ---- metric conditions use the dates shown (D13.5) --------------------------------------------------


def _condition(op: str, value: int) -> dict:
    return {"all": [{"metric": "gross_adds", "by": "brand", "op": op, "values": [value]}]}


def test_a_metric_condition_reads_the_dates_shown(demo):
    """Bolt passes 150,000 gross adds over all time but has fewer in the 30 days shown."""
    def passing(op, value, dates):
        leaf = filters.tree(_condition(op, value)).items[0]
        return sorted(filters.passing(demo, leaf, dates)[0])

    every = demo.engine().query(["gross_adds"], ["brand"])
    shown = demo.engine().query(["gross_adds"], ["brand"], start=LAST_30[0], end=LAST_30[1])
    bolt_all = float(every[every["brand"] == "Bolt"]["gross_adds"].iloc[0])
    bolt_shown = float(shown[shown["brand"] == "Bolt"]["gross_adds"].iloc[0])
    threshold = int(bolt_shown) + 1
    assert bolt_all >= threshold
    assert "Bolt" in passing(">=", threshold, (None, None))
    assert "Bolt" not in passing(">=", threshold, LAST_30)
    top = shown.sort_values("gross_adds", ascending=False)["brand"].head(2)
    assert passing("top", 2, LAST_30) == sorted(top)
    written = filters.where_clauses(demo, "gross_adds", None, _condition("top", 2), dates=LAST_30)
    assert written == ["{{ Entity('brand') }} in (%s)" % ", ".join(f"'{b}'" for b in top)]
    nothing = filters.where_clauses(demo, "gross_adds", None, _condition(">=", 10**9), dates=LAST_30)
    assert nothing.notes == ["No brand has Gross adds ≥ 1,000,000,000 in this range."]
    assert total(demo, "gross_adds", nothing) == 0


def test_a_metric_condition_needs_the_dates_and_a_usable_by(demo):
    with pytest.raises(ProjectError, match="needs the dates"):
        demo.where("gross_adds", None, _condition("top", 2))
    with pytest.raises(ProjectError, match="fact identifies single rows"):
        filters.where_clauses(demo, "gross_adds", None,
                              {"all": [{"metric": "gross_adds", "by": "fact", "op": "top", "values": [3]}]}, dates=LAST_30)
    with pytest.raises(ProjectError, match="top takes a count from 1 to 1,000"):
        filters.tree({"all": [{"metric": "gross_adds", "by": "brand", "op": "top", "values": [0]}]})


def test_more_than_a_thousand_passing_values_is_refused(demo, monkeypatch):
    monkeypatch.setattr(filters, "MAX_PASSING", 2)
    with pytest.raises(ProjectError, match=r"^More than 2 brands pass\. Narrow it, or use top\.$"):
        filters.where_clauses(demo, "gross_adds", None, _condition(">=", 0), dates=LAST_30)


# ---- rule 22: template delimiters (D13.4; 12.1.4 item 1) ---------------------------------------------


def test_payloads_are_refused_on_every_operator(demo, monkeypatch):
    monkeypatch.setattr(Workspace, "known", lambda self, name, picks: set(picks))  # as if each were in the data
    for value in PAYLOADS:
        for given in ([value], {"op": "in", "values": [value], "blank": True}, {"op": "not_in", "values": [value]},
                      {"op": "not_in", "values": [value], "blank": True}):
            with pytest.raises(ProjectError, match=REFUSED.replace("{", r"\{").replace("}", r"\}")):
                demo.where("gross_adds", {"brand__name": given})
        with pytest.raises(ProjectError, match=r"Values with \{\{ or \{% can't"):
            demo.where("gross_adds", None, {"any": [{"dimension": "brand__name", "op": "in", "values": [value]}]})
        with pytest.raises(ProjectError, match="takes a number"):
            filters.leaf("brand__name", {"op": ">=", "values": [value]})


def test_payload_brand_names(project_copy):
    """12.1.4 item 1's regression test: brand names that hold template text are
    refused as filter values and left out of a metric condition, with the note;
    quotes, percent signs and hashes still filter."""
    names = {"Ember": PAYLOADS[3], "Delta": "O'Brien", "Comet": "50% off", "Bolt": "#1 brand"}
    with duckdb.connect(str(project_copy.warehouse)) as connection:
        for old, new in names.items():
            for table in ("dim_brands", "fct_marketing"):
                connection.execute(f"update {table} set brand_name = ? where brand_name = ?", [new, old])
    ws = workspace(project_copy)
    try:
        with pytest.raises(ProjectError, match=r"Values with \{\{ or \{% can't"):
            ws.where("gross_adds", {"brand__name": [PAYLOADS[3]]})
        for name in ("O'Brien", "50% off", "#1 brand"):
            assert total(ws, "gross_adds", ws.where("gross_adds", {"brand__name": [name]})) > 0
        written = filters.where_clauses(ws, "gross_adds", None, _condition("top", 5), dates=LAST_30)
        assert written.notes == ["1 brand couldn't be used in this filter."]
        assert "or 1=1" not in written[0] and "'O''Brien'" in written[0]
    finally:
        ws.close()


# ---- the tools, ml query and value statistics ------------------------------------------------------


def test_query_metrics_takes_operators_and_trees(orders):
    from metric_layer import tools

    tree = {"any": [{"dimension": X, "op": "in", "values": ["Social"]}, {"dimension": "order__amount", "op": ">=", "values": [250]}]}
    found = tools.query_metrics(orders, ["orders"], where=tree)
    assert found["rows"][0][0] == rows(orders, "c.group_name = 'Social' or o.amount >= 250")
    found = tools.query_metrics(orders, ["orders"], filters={X: {"op": "not_in", "values": ["Social"]}})
    assert found["rows"][0][0] == rows(orders, "c.group_name <> 'Social'")
    for value in PAYLOADS[:3]:
        with pytest.raises(ProjectError, match=r"Values with \{\{ or \{% can't"):
            tools.query_metrics(orders, ["orders"], where={"any": [{"dimension": X, "op": "in", "values": [value]}]})


def test_ml_query_filters_and_trees(orders_project, monkeypatch, capsys):
    from metric_layer.cli import main

    monkeypatch.chdir(orders_project.root)
    tree = json.dumps({"any": [{"dimension": X, "op": "in", "values": ["Social"]},
                               {"dimension": "order__amount", "op": ">=", "values": [250]}]})
    assert main(["query", "orders", "--where", tree, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["rows"][0]["orders"] == 193
    assert main(["query", "orders", "--filter", "brand__name=" + PAYLOADS[0]]) == 1
    assert REFUSED in capsys.readouterr().err


def test_parse_cli():
    assert filters.parse_cli("brand__name=Aurora") == ("brand__name", ["Aurora"])
    assert filters.parse_cli("brand__name=Aurora,Bolt") == ("brand__name", ["Aurora", "Bolt"])
    assert filters.parse_cli("brand__name=Aurora,null") == ("brand__name", {"op": "in", "values": ["Aurora"], "blank": True})
    assert filters.parse_cli("channel__group_name!=Owned,null") == (
        "channel__group_name", {"op": "not_in", "values": ["Owned"], "blank": True})
    assert filters.parse_cli("channel__group_name!=Display") == ("channel__group_name", {"op": "not_in", "values": ["Display"]})
    assert filters.parse_cli("brand__region=null") == ("brand__region", {"op": "is_null"})
    assert filters.parse_cli("brand__region!=null") == ("brand__region", {"op": "is_not_null"})
    assert filters.parse_cli("order__amount>=100") == ("order__amount", {"op": ">=", "values": ["100"]})
    assert filters.parse_cli("order__amount<99.5") == ("order__amount", {"op": "<", "values": ["99.5"]})
    for bad in ("brand__name", "=Aurora", "order__amount>=1e9", "order__amount>=1,000", "x=a,,b", "a b=c"):
        with pytest.raises(UsageError):
            filters.parse_cli(bad)


def test_value_statistics_run_on_the_serving_connection(project, recording_warehouse, orders):
    """V51: GET /values/{dimension}?stats=true is one bound query through Warehouse.query."""
    from metric_layer.workspace import FileStore

    ws = Workspace(project.manifest, recording_warehouse, FileStore(project.dashboards), project.name, locked=True,
                   timezone=project.zone())
    found = filters.stats(ws, "channel__group_name")
    assert found == {"dimension": "channel__group_name", "label": "Channel group", "type": "text", "min": None,
                     "max": None, "nulls": 0, "step": None}
    assert any("count(*) - count(v)" in call[1] for call in recording_warehouse.calls)
    amount = filters.stats(orders, "order__amount")
    assert (amount["type"], amount["min"], amount["max"], amount["nulls"], amount["step"]) == ("number", 1, 299, 1, 1)
    from metric_layer.dashboard_api import BadRequest

    with pytest.raises(BadRequest, match="No category dimension named brands"):
        filters.stats(orders, "brands")


def test_types_are_read_once_per_build(orders, monkeypatch):
    calls = []
    real = Workspace._query
    monkeypatch.setattr(Workspace, "_query", lambda self, sql, params: calls.append(sql) or real(self, sql, params))
    filters._TYPES.clear()
    assert filters.dimension_type(orders, "order__amount") == "number"
    assert filters.dimension_type(orders, "order__amount") == "number"
    assert filters.dimension_type(orders, "order__is_paid") == "boolean"
    assert filters.dimension_type(orders, "brand__name") == "text"
    assert len(calls) == 3
    stamp = orders._data_stamp()  # a build that changed only data: the same engine, other data
    monkeypatch.setattr(orders, "_data_stamp", lambda: (stamp[0], "other data"))
    assert filters.dimension_type(orders, "order__amount") == "number"
    assert len(calls) == 4


def test_sql_params_for_sql_blocks():
    assert filters.sql_params({"order__amount": {"op": "between", "values": [100, None]}}, "order__amount") == {
        "filter_min": 100, "filter_max": None}
    assert filters.sql_params({"order__amount": {"op": "<=", "values": ["99.5"]}}, "order__amount") == {
        "filter_min": None, "filter_max": 99.5}
    assert filters.sql_params({}, "order__amount") == {"filter_min": None, "filter_max": None}


def test_requests_are_checked(project):
    from metric_layer.dashboard_api import BadRequest
    from metric_layer.dashboards import parse_dashboard

    dashboard = parse_dashboard("version: 1\ntitle: G\nfilters: [brand__name]\nblocks:\n  - stat: gross_adds\n",
                                "g", "dashboards/g.yml")
    found = filters.parse_request({"filters": {"brand__name": ["Aurora", ""]}, "where": {"any": [
        {"dimension": X, "op": "in", "values": ["Social"]}]}}, dashboard)
    assert found.filters == {"brand__name": ["Aurora"]} and found.where["any"][0]["dimension"] == X
    assert filters.parse_request({"filters": {"brand__name": ""}}, dashboard).filters == {}
    for body, message in (({"filters": {X: ["Social"]}}, "g has no filter channel__group_name"),
                          ({"conditions": [{"filter": 0, "values": [4]}]}, "no metric condition at filter 0"),
                          ({"segments": [0]}, "no segment at filter 0"),
                          ({"where": {"any": [{"dimension": X, "op": "like"}]}}, "isn't a filter operator"),
                          ({"filters": {"brand__name": {"op": "in", "values": [], "blank": True}}}, "blank only")):
        with pytest.raises(BadRequest, match=message):
            filters.parse_request(body, dashboard)


# ---- a dashboard's settings, as filters.py reads them (D13.2-D13.5) -------------------------------


def _board(*specs, metrics=("orders",)):
    """A dashboard as parse_request and page_clauses read one: its filters'
    settings, (dimension, extra, default) each, and its blocks' metrics."""
    found = [SimpleNamespace(dimension=d, label=None, extra=e, default=tuple(default), blank=False, line=1)
             for d, e, default in specs]
    return SimpleNamespace(name="orders", filters=[s.dimension for s in found if "#" not in s.dimension],
                           filter_specs=found, blocks=[SimpleNamespace(metrics=list(metrics), sublabel=None)])


def test_a_block_takes_the_picks_its_caller_resolved(orders):
    """page_clauses applies request.filters as given: the page's API resolves the
    file's defaults and the person's picks, so All (no pick) is no clause (review)."""
    board = _board((X, {"exclude": True}, ["Display"]))
    x = orders.engine().template(X)
    assert list(filters.page_clauses(orders, board, "orders", filters.FilterRequest(), LAST_30)) == []
    asked = filters.FilterRequest(filters={X: {"op": "not_in", "values": ["Display"]}})
    assert list(filters.page_clauses(orders, board, "orders", asked, LAST_30)) == [f"({x} not in ('Display') or {x} is null)"]


def test_a_condition_counts_plus_filter_and_the_blocks_where(orders):
    """D13.5: a metric condition's own query keeps + Filter's and the block's where
    conditions that apply to its metric ("counted in the page's dates and its other
    filters"); one block run reads it once, for its rows and totals (review)."""
    board = _board(("metric#1", {"metric": "orders", "by": "brand", "op": "top", "value": 2}, []))
    social = {"all": [{"dimension": X, "op": "in", "values": ["Social"]}]}
    clause = orders.where("orders", None, social)[0]
    seen = []

    def query(metrics, group_by, **options):
        seen.append(list(options.get("where") or []))
        return orders.engine().query(metrics, group_by, **options)

    memo: dict = {}
    for _ in range(2):
        filters.page_clauses(orders, board, "orders", filters.FilterRequest(where=social), LAST_30, query=query, memo=memo)
    assert seen == [[clause]]
    filters.page_clauses(orders, board, "orders", filters.FilterRequest(), LAST_30, block_where=social, query=query)
    assert seen[-1] == [clause]


def test_a_count_for_top_and_bottom_whoever_asks(orders):
    """A request's conditions take the file's op: top and bottom take a count from 1
    to 1,000, as the file's own value does (review)."""
    from metric_layer.dashboard_api import BadRequest

    board = _board(("metric#1", {"metric": "orders", "by": "channel", "op": "top", "value": 3}, []))
    for value in (0, -2, 2.5, 10**9):
        with pytest.raises(BadRequest, match="top takes a count from 1 to 1,000"):
            filters.parse_request({"conditions": [{"filter": 0, "values": [value]}]}, board)
    assert filters.parse_request({"conditions": [{"filter": 0, "values": [2]}]}, board).conditions == (
        {"filter": 0, "values": [2]},)
    with pytest.raises(ProjectError, match="top takes a count from 1 to 1,000"):
        filters.passing(orders, filters.MetricLeaf("orders", "channel", "top", Decimal(10**9)), LAST_30)


def test_plus_filter_takes_dimension_conditions_of_the_dashboards_metrics(orders):
    """+ Filter (D13.1) adds conditions on the dimensions of the dashboard's
    metrics; a metric condition comes from the file, so a Viewer's + Filter only
    narrows what the dashboard shows (review). The explorer's builder has both."""
    from metric_layer.dashboard_api import BadRequest

    board = _board(metrics=("gross_adds",))
    condition = {"all": [{"metric": "orders", "by": "brand", "op": ">=", "values": [1]}]}
    with pytest.raises(BadRequest, match=re.escape(filters.PLUS_FILTER_METRIC)):
        filters.parse_request({"where": condition}, board)
    assert filters.parse_request({"where": condition}).where == condition
    amount = filters.FilterRequest(where={"all": [{"dimension": "order__amount", "op": ">=", "values": [5]}]})
    with pytest.raises(BadRequest, match="No metric on this dashboard can be filtered by order__amount."):
        filters.page_clauses(orders, board, "gross_adds", amount, LAST_30)


def test_a_files_op_is_a_number_test_or_blank():
    """D13.2's op: a number test, or is_null and is_not_null (the page's "blank
    only" and "no blanks"); in is the plain filter and not_in is exclude (review)."""
    from metric_layer.dashboards import DashboardError

    def entry(**given):
        return {"dimension": X, "__line__": 7, "__lines__": {}, **given}

    for given, message in (({"op": "not_in", "default": ["Display"]}, "Write op: not_in as exclude: true"),
                           ({"op": "in", "default": ["Social"]}, "leave op: in out"),
                           ({"op": "is_null", "default": ["Social"]}, "keeps the rows with no value, so it takes no default")):
        with pytest.raises(DashboardError, match=message):
            filters._parse_op(entry(**given), "dashboards/orders.yml")
    found = filters._parse_op(entry(op="is_not_null"), "dashboards/orders.yml")
    assert found == {"op": "is_not_null", "kind": "category", "blank": True, "exclude": True}
    assert filters.page_leaf(SimpleNamespace(dimension=X, extra=found, default=(), blank=False)) == filters.Leaf(X, "is_not_null")


# ---- on a dashboard (D13.1-D13.6) -------------------------------------------------------------------


@pytest.fixture(scope="session")
def orders_board(orders_project):
    shutil.copy(FIXTURES / "orders_dashboard.yml", orders_project.dashboards / "orders.yml")
    return orders_project


def _block(ws, index: int, **request) -> dict:
    from metric_layer import dashboard_api

    return dashboard_api.block(ws, "orders", index, request)


def _stat(result: dict) -> float:
    value = result.get("value")
    return 0.0 if value is None else float(value)


BASE = "c.group_name <> 'Display' and o.amount >= 100"


def test_describe_lists_every_kind(orders_board):
    from metric_layer import dashboard_api

    ws = workspace(orders_board)
    try:
        found = {f["dimension"]: f for f in dashboard_api.describe(ws, "orders")["filters"]}
        kinds = [f["kind"] for f in found.values()]
        assert kinds == ["category", "category", "number", "metric", "segment", "builder"]
        assert found[X]["exclude"] is True and "not_in" in found[X]["ops"]
        amount = found["order__amount"]
        assert (amount["op"], amount["default"], amount["ops"]) == ("between", [100, None], list(filters.NUMBER_OPS))
        assert (amount["min"], amount["max"], amount["step"]) == (1, 299, 1)
        metric = next(f for f in found.values() if f["kind"] == "metric")
        assert (metric["label"], metric["metric"], metric["by"], metric["op"], metric["value"]) == (
            "Busy brands", "orders", "brand", ">=", 0)
        segment = next(f for f in found.values() if f["kind"] == "segment")
        assert (segment["label"], segment["default"]) == ("Social or big orders", "off")
        builder = found["+filter"]
        assert builder["label"] == "+ Filter" and {"order__amount", "order__is_paid", "brand"} <= {
            o["dimension"] for o in builder["options"]}
    finally:
        ws.close()


def test_a_dashboards_filters_apply_in_its_blocks(orders_board):
    ws = workspace(orders_board)
    try:
        assert _stat(_block(ws, 0)) == rows(ws, BASE)  # exclude and number defaults
        on = _block(ws, 0, segments=[4])
        assert _stat(on) == rows(ws, f"{BASE} and (c.group_name = 'Social' or o.amount >= 250)")
        plus = _block(ws, 0, where={"all": [{"dimension": "order__is_paid", "op": "=", "values": [True]}]})
        assert _stat(plus) == rows(ws, f"{BASE} and o.is_paid")
        picked = _block(ws, 0, filters={"order__amount": {"op": "between", "values": [None, 50]}})
        assert _stat(picked) == rows(ws, "c.group_name <> 'Display' and o.amount <= 50")
        table = _block(ws, 1)
        kept = sum(float(row["orders"]) for row in table["rows"])
        assert kept == rows(ws, f"{BASE} and (c.group_name in ('Social', 'Paid Search') or o.amount >= 250)")
    finally:
        ws.close()


def test_a_metric_condition_on_a_dashboard(orders_board):
    ws = workspace(orders_board)
    try:
        nothing = _block(ws, 0, conditions=[{"filter": 3, "values": [10**6]}])
        assert _stat(nothing) == 0
        assert "No brand has Orders ≥ 1,000,000 in this range." in nothing["notes"]
        assert {query.get("purpose") for query in nothing["queries"]} == {"condition"}  # the second query is skipped
        every = _block(ws, 0, conditions=[{"filter": 3, "values": [0]}])
        assert _stat(every) == rows(ws, BASE)
        top = _block(ws, 1, conditions=[{"filter": 3, "values": [10]}])
        assert len(top["rows"]) <= 5
    finally:
        ws.close()


def test_notes_when_a_filter_doesnt_apply(orders_board):
    ws = workspace(orders_board)
    try:
        gross = _block(ws, 2, segments=[4], filters={"order__amount": {"op": ">=", "values": [5]}})
        assert "Social or big orders doesn't apply to Gross adds." in gross["notes"]
        assert any(note.endswith("doesn't apply to Gross adds.") and "amount" in note.lower() for note in gross["notes"])
        quiet = _block(ws, 2)
        assert not [note for note in quiet["notes"] if "doesn't apply" in note]  # the file's defaults: no note
    finally:
        ws.close()


def test_category_filters_offer_exclude_and_blank(demo):
    """P1-page's category control shows Include / Exclude when ops lists not_in
    (11.6.5 P1-page item 3): with PD2's module, every category filter offers it."""
    from metric_layer import dashboard_api

    described = dashboard_api.describe(demo, "growth")
    categories = [f for f in described["filters"] if f["kind"] in ("category", "entity")]
    assert categories and all(f["ops"] == ["in", "not_in", "is_null", "is_not_null"] for f in categories)
    assert dashboard_api.operators_built()


def test_picking_all_clears_a_default(orders_board):
    """All (an empty pick) clears a filter whose file sets a default (review)."""
    ws = workspace(orders_board)
    try:
        assert _stat(_block(ws, 0, filters={X: []})) == rows(ws, "o.amount >= 100")
        assert _stat(_block(ws, 0, filters={X: [], "order__amount": []})) == rows(ws, "1 = 1")
    finally:
        ws.close()


BLANKS = """version: 2
title: Blanks
dates:
  default: all
filters:
  - dimension: order__amount
    op: is_not_null
  - dimension: channel__group_name
    default: [Social]
    blank: true
blocks:
  - stat: orders
"""


def test_blank_defaults_show_and_untick(orders_board):
    """op: is_not_null is "no blanks" on the page and clears with All; a blank: true
    default stays unticked when the page sends the values alone (review)."""
    from metric_layer import dashboard_api

    (orders_board.dashboards / "blanks.yml").write_text(BLANKS, encoding="utf-8")
    ws = workspace(orders_board)
    try:
        amount = next(f for f in dashboard_api.describe(ws, "blanks")["filters"] if f["dimension"] == "order__amount")
        assert (amount["op"], amount["exclude"], amount["blank"], amount["default"]) == ("is_not_null", True, True, [])

        def block(**request) -> float:
            return _stat(dashboard_api.block(ws, "blanks", 0, request))

        assert block() == rows(ws, "o.amount is not null and c.group_name = 'Social'")
        assert block(filters={"order__amount": []}) == rows(ws, "c.group_name = 'Social'")
        dashboard = ws.dashboard("blanks")
        picked, changed = dashboard_api._picked({X: ["Social"]}, dashboard, {})
        assert picked[X] == ["Social"] and X in changed
        picked, changed = dashboard_api._picked(None, dashboard, {})
        assert picked[X] == {"op": "in", "values": ["Social"], "blank": True} and not changed
    finally:
        ws.close()


def test_ml_build_checks_every_kind(orders_board):
    """ml build's check takes every kind of D13.2, a metric condition's >= included,
    and checks a segment's names, values, types and delimiters (review)."""
    from metric_layer.dashboards import DashboardError, check_dashboard, parse_dashboard

    ws = workspace(orders_board)
    try:
        text = (FIXTURES / "orders_dashboard.yml").read_text(encoding="utf-8")
        check_dashboard(parse_dashboard(text, "orders", "dashboards/orders.yml"), ws.engine(), workspace=ws)
        social = "{dimension: channel__group_name, in: [Social]}"
        for new, message in (("{dimension: channel__groupname, in: [Social]}",
                              "No metric on this dashboard can be filtered by channel__groupname"),
                             ("{dimension: channel__group_name, in: [Socail]}", "Socail isn't a value of channel__group_name"),
                             ('{dimension: brand__name, op: ">=", value: 3}', "brand__name holds text"),
                             ("{dimension: channel__group_name, in: [\"{{ env_var('X') }}\"]}", re.escape(REFUSED))):
            with pytest.raises(DashboardError, match=message):
                check_dashboard(parse_dashboard(text.replace(social, new, 1), "orders", "dashboards/orders.yml"),
                                ws.engine(), workspace=ws)
    finally:
        ws.close()


def test_one_currency_at_a_time_with_every_operator(demo):
    """2.2's one-value rule (one_of, currency:) holds for D13's operators: a rate
    shows for one currency picked, or grouped by currency (review)."""
    from metric_layer import tools

    c = "currency__code"
    for given in ({"filters": {c: {"op": "not_in", "values": ["EUR"]}}}, {"filters": {c: {"op": "is_not_null"}}},
                  {"where": {"any": [{"dimension": c, "op": "in", "values": ["EUR"]},
                                     {"dimension": c, "op": "in", "values": ["GBP"]}]}}):
        with pytest.raises(ProjectError, match="can be shown for one .* at a time"):
            tools.query_metrics(demo, ["exchange_rate"], dates="last_30_days", **given)
    one = tools.query_metrics(demo, ["exchange_rate"], dates="last_30_days", filters={c: ["EUR"]})
    assert one["rows"] and one["rows"][0][0] is not None
    split = tools.query_metrics(demo, ["exchange_rate"], [c], dates="last_30_days",
                                filters={c: {"op": "not_in", "values": ["EUR"]}})
    assert split["rows"] and "EUR" not in [row[0] for row in split["rows"]]


def test_an_explore_keeps_its_tree_and_operators_with_order_by(orders_board):
    """/explore with orderBy applies where and operator filters as without it (review)."""
    from metric_layer import dashboard_api

    ws = workspace(orders_board)
    try:
        social = {"all": [{"dimension": X, "op": "in", "values": ["Social"]}]}
        body = {"metrics": ["orders"], "by": ["brand__name"], "dates": "all", "where": social}
        for asked in (body, {**body, "orderBy": ["-orders"]}):
            found = dashboard_api.explore(ws, asked)
            assert sum(row[-1] for row in found["rows"]) == rows(ws, "c.group_name = 'Social'")
        excluded = dashboard_api.explore(ws, {"metrics": ["orders"], "by": ["brand__name"], "dates": "all",
                                              "filters": {X: {"op": "not_in", "values": ["Social"]}}, "orderBy": ["-orders"]})
        assert sum(row[-1] for row in excluded["rows"]) == rows(ws, "c.group_name <> 'Social'")
    finally:
        ws.close()


def test_the_sql_view_reads_a_metric_condition(orders_board):
    """The SQL view reads a metric condition, so the next query's SQL holds the
    brands that pass rather than none (review)."""
    from metric_layer import dashboard_api

    ws = workspace(orders_board)
    try:
        found = dashboard_api.block_sql(ws, "orders", 0, {"conditions": [{"filter": 3, "values": [0]}]})
        assert "condition" in [q["purpose"] for q in found["queries"]]
        later = " ".join(" ".join(q["request"]["where"]) for q in found["queries"] if q["purpose"] != "condition")
        assert "{{ Entity('brand') }} in (" in later and "is null and" not in later
    finally:
        ws.close()


def test_summaries_say_what_blocks_apply(orders_board):
    """describe's and a block's summaries say the exclude, the range, the segments,
    the metric conditions, the block's where and + Filter, as the blocks apply them (review)."""
    from metric_layer import dashboard_api

    ws = workspace(orders_board)
    try:
        first = dashboard_api.describe(ws, "orders")["blocks"][0]["summary"]
        assert first == ("Orders, all dates, where channel group isn't Display, and order amount is at least 100, "
                         "and brands with orders of at least 0.")
        found = _block(ws, 0, segments=[4], where={"all": [{"dimension": "order__is_paid", "op": "=", "values": [True]}]})
        assert found["summary"].startswith(first[:-1]) and found["summary"].endswith(
            ", and Social or big orders, and paid is yes.")
        table = dashboard_api.describe(ws, "orders")["blocks"][1]["summary"]
        assert "either channel group is Social or Paid Search or order amount is at least 250" in table
    finally:
        ws.close()


def test_tools_read_metric_conditions_over_their_dates(demo, project, monkeypatch, capsys):
    """query_metrics and ml query --where read a tree's metric conditions over the
    request's dates (D13.3's example), with their notes (review)."""
    from metric_layer import tools
    from metric_layer.cli import main

    top = tools.query_metrics(demo, ["gross_adds"], ["brand"], dates="last_30_days", where=_condition("top", 2))
    assert len(top["rows"]) == 2
    nothing = tools.query_metrics(demo, ["gross_adds"], dates="last_30_days", where=_condition(">=", 10**9))
    assert "No brand has Gross adds ≥ 1,000,000,000 in this range." in nothing["notes"]
    monkeypatch.chdir(project.root)
    assert main(["query", "gross_adds", "--by", "brand", "--dates", "last_30_days", "--where",
                 json.dumps(_condition("top", 2)), "--format", "json"]) == 0
    assert len(json.loads(capsys.readouterr().out)["rows"]) == 2


# ---- what a metric is listed with (pd2-polish) ------------------------------------------------------


def test_a_models_own_dimensions_are_listed(orders):
    """list_dimensions and GET /metrics/{name} list what the metric's own model holds
    (order__amount, order__is_paid), never its date (metric_time covers it) or the
    entity that identifies its rows."""
    from metric_layer import dashboard_api, tools

    listed = [d["name"] for d in tools.list_dimensions(orders, "orders")["dimensions"]]
    shown = [d["name"] for d in dashboard_api.metric(orders, "orders")["dimensions"]]
    assert listed == shown
    assert {"order__amount", "order__is_paid", "brand__name", "brand"} <= set(listed)
    assert not {"order__order_date", "order", "metric_time"} & set(listed)


def test_list_dimensions_gives_each_category_its_type(orders):
    """D13.3: list_dimensions says each category dimension's type, so an AI knows
    which operators work (pd2-polish)."""
    from metric_layer import tools

    found = {d["name"]: d for d in tools.list_dimensions(orders, "orders")["dimensions"]}
    assert (found["order__amount"]["type"], found["order__is_paid"]["type"], found["brand__name"]["type"]) == (
        "number", "boolean", "text")
    assert "type" not in found["brand"]  # an entity's values are its keys


def test_no_second_query_when_no_value_passes(demo, project, monkeypatch, capsys):
    """D13.5: when no value passes a metric condition, ml skips the second query;
    query_metrics, the explorer and ml query give no rows, with the note (pd2-polish)."""
    from metric_layer import dashboard_api, tools
    from metric_layer.cli import main

    engine = demo.engine()
    real = engine.query
    asked = []
    monkeypatch.setattr(engine, "query", lambda metrics, *args, **kwargs: asked.append(metrics) or real(metrics, *args, **kwargs))
    none = _condition(">=", 10**9)
    note = "No brand has Gross adds ≥ 1,000,000,000 in this range."
    found = tools.query_metrics(demo, ["gross_adds"], dates="last_30_days", where=none)
    assert found["rows"] == [] and note in found["notes"] and len(asked) == 1  # the condition's own query
    del asked[:]
    explored = dashboard_api.explore(demo, {"metrics": ["gross_adds"], "by": ["brand__name"], "dates": "last_30_days",
                                            "where": none, "orderBy": ["-gross_adds"]})
    assert explored["rows"] == [] and note in explored["notes"] and len(asked) == 1
    monkeypatch.chdir(project.root)
    assert main(["query", "gross_adds", "--dates", "last_30_days", "--where", json.dumps(none), "--format", "json"]) == 0
    printed = capsys.readouterr().out
    assert json.loads(printed)["rows"] == [] and note in printed


def test_summaries_word_yes_or_no_filters(orders):
    """A yes-or-no filter reads as its control says it: paid is yes, paid is no,
    never "paid is True" (pd2-polish)."""
    from metric_layer import summary

    engine = orders.engine()
    for given, words in (({"op": "=", "values": [True]}, "paid is yes"), (["false"], "paid is no"),
                         ({"op": "!=", "values": [True]}, "paid isn't yes"),
                         ({"op": "in", "values": ["true"], "blank": True}, "paid is yes or blank")):
        assert summary.conditions_text(engine, {"order__is_paid": given}, None) == words
    tree = {"all": [{"dimension": "order__is_paid", "op": "=", "values": [False]}]}
    assert summary.conditions_text(engine, None, tree) == "paid is no"


def test_a_label_never_depends_on_what_was_asked_first(orders_project):
    """A fresh engine labels order__is_paid "Paid" before anything asked about orders
    (its labels came with each metric's dimensions, so it said "Order"; pd2-polish)."""
    ws = workspace(orders_project)
    try:
        from metric_layer import engines

        fresh = engines.create(ws)
        assert fresh.dimension_label("order__is_paid") == "Paid"
        assert fresh.dimension_label("brand__name") == "Brand"
    finally:
        ws.close()
