"""The sample `ml setup` ships: a made-up online store (src/metric_layer/template).

Everything else in this suite runs on tests/fixtures/marketing_project, so the store can
change freely; these tests hold it to what the README, the docs and the hosted site's
landing page say about it.
"""

from __future__ import annotations

import re
from types import SimpleNamespace

import duckdb
import pytest

from conftest import SHIPPED_TEMPLATE
from metric_layer import catalog, dashboard_api
from metric_layer.build import build
from metric_layer.project import load_project
from metric_layer.scaffold import create_project
from metric_layer.workspace import Workspace

BRANDS = ["Fernbuddy", "Moonmug", "Snackhound", "Sockadoodle"]
METRICS = {"revenue", "orders", "aov", "refunds", "refund_rate", "predicted_revenue", "revenue_converted", "exchange_rate"}


@pytest.fixture(scope="module")
def store(tmp_path_factory):
    root = create_project(tmp_path_factory.mktemp("store") / "demo", zone="America/New_York", template=SHIPPED_TEMPLATE)
    project = load_project(root)
    lines: list[str] = []
    build(project, say=lines.append)
    ws = Workspace.for_project(project)
    yield SimpleNamespace(ws=ws, engine=ws.engine(), today=ws.today(), warehouse=project.warehouse, lines=lines)
    ws.close()


def raw(store, sql):
    with duckdb.connect(str(store.warehouse), read_only=True) as connection:
        return connection.execute(sql).fetchall()


def test_the_store_has_the_metrics_people_know(store):
    assert set(store.engine.metrics) == METRICS
    labels = {name: info.label for name, info in store.engine.metrics.items()}
    assert (labels["revenue"], labels["orders"], labels["aov"]) == ("Revenue", "Orders", "Avg order value")
    assert (labels["refunds"], labels["refund_rate"]) == ("Refunds", "Refund rate")


def test_every_metric_is_what_its_name_says(store):
    frame = store.engine.query(["revenue", "orders", "aov", "refunds", "refund_rate"], ["brand__name"]).set_index("brand__name")
    assert sorted(frame.index) == BRANDS
    for brand, orders, revenue, refunds in raw(
            store, "select brand_name, count(*), sum(amount), sum(refunded_amount) from main.fct_orders group by 1"):
        row = frame.loc[brand]
        assert row["orders"] == orders and row["revenue"] == pytest.approx(float(revenue))
        assert row["refunds"] == pytest.approx(float(refunds))
        assert row["aov"] == pytest.approx(float(revenue) / orders)
        assert row["refund_rate"] == pytest.approx(float(refunds) / float(revenue))


def test_one_row_per_order_on_the_projects_clock(store):
    [(rows, ids, off_day)] = raw(store, """
        select count(*), count(distinct order_id),
               count(*) filter (cast(ordered_at at time zone 'America/New_York' as date) <> order_date)
        from main.fct_orders""")
    assert rows == ids and 100_000 < rows < 400_000
    assert off_day == 0  # an order's hour never moves it to another day, whatever the clocks do
    # money is in cents, so a day's total downloads as 4269.12, not 4269.119999999999
    days = store.engine.query(["revenue"], ["metric_time__day"])["revenue"]
    assert all(round(float(v), 2) == float(v) for v in days)


def test_there_is_something_to_find(store):
    """Sockadoodle's refund rate climbs in the last five weeks; no other brand's does."""
    engine = store.engine
    late = engine.query(["refund_rate"], ["brand__name"], start=store.today.replace(day=5), end=store.today).set_index("brand__name")
    rates = late["refund_rate"]
    assert rates["Sockadoodle"] > 0.10
    assert max(rates[brand] for brand in BRANDS if brand != "Sockadoodle") < 0.07
    before = engine.query(["refund_rate"], ["brand__name"], start=store.today.replace(month=9, day=1),
                          end=store.today.replace(month=10, day=31)).set_index("brand__name")["refund_rate"]
    assert before.max() < 0.06


def test_the_forecast_follows_a_growing_store(store):
    [line] = [line for line in store.lines if "predicted_revenue" in line]
    assert float(re.search(r"held-out error ([\d.]+)%", line)[1]) < 12
    assert "112 rows" in line  # 4 brands, 14 days held out and 14 ahead


def test_a_metric_by_timestamp_joins_its_daily_forecast(store):
    """Orders carry a time and the forecast a day: pandas refused to join the two."""
    both = store.engine.query(["revenue", "predicted_revenue"], ["metric_time__day", "brand__name"]).dropna()
    assert len(both) == 4 * 14
    weekly = store.engine.query(["revenue", "predicted_revenue"], ["metric_time__week"]).dropna()
    assert 2 <= len(weekly) <= 3


def test_every_block_of_every_dashboard_draws(store):
    names = [d["name"] for d in dashboard_api.list_dashboards(store.ws)["dashboards"]]
    assert names == ["overview", "revenue_by_currency", "sales_by_channel", "today"]  # the overview is the home page
    for name in names:
        described = dashboard_api.describe(store.ws, name)
        for index, block in enumerate(described["blocks"]):
            answer = dashboard_api.block(store.ws, name, index, {})
            shown = answer.get("value") if block["type"] == "stat" else answer.get("rows")
            assert answer["type"] == block["type"] and shown, (name, index)


def test_the_overview_opens_on_the_four_numbers(store):
    blocks = dashboard_api.describe(store.ws, "overview")["blocks"]
    assert [b["metrics"] for b in blocks[:4]] == [["revenue"], ["orders"], ["aov"], ["refund_rate"]]
    assert dashboard_api.block(store.ws, "overview", 0, {})["compare"]["change"] > 0


def test_today_says_it_isnt_over(store):
    """Orders have hours, so today's total runs up to now: the chart gives it a marker of its own
    instead of a line that falls. The forecast is by the day, and the weeks are flagged as before."""
    answer = dashboard_api.block(store.ws, "overview", 4, {})
    assert answer["partial"][store.today.isoformat()] == {"days": 1, "of": 1, "toDate": True, "now": "12:00"}
    weekly = dashboard_api.block(store.ws, "overview", 4, {"grain": "week"})
    assert "now" not in str(weekly["partial"])


def test_every_dashboard_offers_the_five_grains(store):
    """Day to year, the ones a range is too short for greyed out with the reason. Today is by the hour."""
    five = ["day", "week", "month", "quarter", "year"]
    options = {d["name"]: dashboard_api.describe(store.ws, d["name"])["grain"] for d in dashboard_api.list_dashboards(store.ws)["dashboards"]}
    assert {name: grain["options"] for name, grain in options.items()} == {
        "overview": five, "revenue_by_currency": five, "sales_by_channel": five, "today": ["hour", "day"]}
    assert all(grain["followed"] for grain in options.values())
    presets = {p["phrase"]: p["grains"] for p in dashboard_api.describe(store.ws, "overview")["dates"]["presets"]}
    assert presets["last_90_days"] == five[:4] and presets["last_7_days"] == five[:2] and presets["all"] == five


def test_sample_data_is_said_only_where_it_shows(store):
    """Exchange rates are the sample's one source: until ml ingest loads them, only what is
    converted with them says so."""
    assert dashboard_api.project_info(store.ws)["samples"] == ["exchange_rates"]
    said = {d["name"]: dashboard_api.describe(store.ws, d["name"])["samples"] for d in dashboard_api.list_dashboards(store.ws)["dashboards"]}
    assert said == {"overview": [], "revenue_by_currency": ["exchange_rates"], "sales_by_channel": [], "today": []}
    metrics = {name: catalog.metric_route(store.ws, name)["samples"] for name in METRICS}
    assert {name for name, samples in metrics.items() if samples} == {"revenue_converted", "exchange_rate"}


def test_dimensions_are_ones_people_know(store):
    labels = {d["label"] for name in METRICS for d in catalog.describe(store.ws, name)["dimensions"]}
    assert {"Brand", "Channel", "Currency"} <= labels and "Sells" not in labels


def test_featured_metrics_come_first_in_their_category(store):
    listed = [(m["category"], m["name"], m["featured"]) for m in catalog.metrics_route(store.ws)["metrics"]]
    assert listed == [
        ("Sales", "revenue", True), ("Sales", "orders", True), ("Sales", "aov", True), ("Sales", "predicted_revenue", False),
        ("Refunds", "refund_rate", True), ("Refunds", "refunds", False),
        ("Currencies", "revenue_converted", False), ("Currencies", "exchange_rate", False)]


def test_a_metrics_page_has_the_same_number_as_the_dashboard(store):
    """compare in an explore answers the range's one number and its change, from the stat's own code."""
    asked = {"metrics": ["aov"], "dates": "last_90_days", "grain": "week", "compare": "previous_period"}
    page = dashboard_api.explore(store.ws, asked)["headline"]
    card = dashboard_api.block(store.ws, "overview", 2, {})
    assert page["value"] == card["value"] and page["compare"] == card["compare"] and page["range"] == card["range"]
    assert "headline" not in dashboard_api.explore(store.ws, {k: v for k, v in asked.items() if k != "compare"})

    one = {**asked, "filters": {"brand__name": ["Fernbuddy"], "channel__name": {"op": "not_in", "values": ["Stores"]}}, "asOf": "2026-11-30"}
    found = dashboard_api.explore(store.ws, one)["headline"]
    [(value,)] = raw(store, """select sum(amount) / count(*) from main.fct_orders where brand_name = 'Fernbuddy' and channel_name <> 'Stores'
        and order_date between date '2026-09-02' and date '2026-11-30'""")
    assert found["value"] == pytest.approx(float(value))
    with pytest.raises(dashboard_api.BadRequest, match="compare is one of"):
        dashboard_api.explore(store.ws, {**asked, "compare": "yesterday"})


def test_a_forecasts_page_reaches_the_days_ahead(store):
    """An explore stops at today, except a forecast's: its days are the ones ahead."""
    ahead = {"dates": f"between_{store.today}_{store.today.replace(year=store.today.year + 1, month=1, day=1)}", "grain": "day"}
    forecast = dashboard_api.explore(store.ws, {"metrics": ["predicted_revenue"], **ahead, "compare": "previous_period"})
    days = [row[0] for row in forecast["rows"]]
    assert min(days)[:10] == store.today.isoformat() and max(days)[:10] == f"{store.today.year + 1}-01-01"
    assert forecast["headline"]["compare"] is None and forecast["headline"]["value"] > 0
    actual = dashboard_api.explore(store.ws, {"metrics": ["revenue"], **ahead})
    assert [row[0][:10] for row in actual["rows"]] == [store.today.isoformat()]
