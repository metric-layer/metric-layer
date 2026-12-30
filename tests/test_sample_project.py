"""The sample `ml demo` ships: My Business, a small app with traffic, customers and payments
(src/metric_layer/template).

Everything else in this suite runs on tests/fixtures/marketing_project, so the sample can
change freely; these tests hold it to what the README, the docs and the hosted site's
landing page say about it.
"""

from __future__ import annotations

import re
from datetime import date, timedelta
from types import SimpleNamespace

import duckdb
import pytest
import yaml

from conftest import SHIPPED_TEMPLATE
from metric_layer import catalog, dashboard_api
from metric_layer.build import build
from metric_layer.project import load_project
from metric_layer.scaffold import create_project
from metric_layer.workspace import Workspace

CHANNELS = ["Direct", "Email", "Referral", "Search", "Social", "Video"]
LABELS = {
    "revenue": "Revenue", "orders": "Orders", "aov": "Average Order Value", "refunds": "Refunds", "refund_rate": "Refund Rate",
    "renewals": "Renewals", "subscription_revenue": "Subscription Revenue", "impressions": "Impressions", "clicks": "Clicks",
    "click_through_rate": "Click-Through Rate", "visits": "Visits", "marketing_cost": "Marketing Cost",
    "conversion_rate": "Conversion Rate", "cpa": "CPA", "sales": "Sales", "predicted_sales": "Predicted Sales",
    "cancelled_customers": "Cancelled Customers", "churn_rate": "Churn Rate", "lifetime_value": "Lifetime Value",
    "predicted_revenue": "Predicted Revenue", "predicted_ltv": "Predicted Lifetime Value",
    "revenue_converted": "Revenue in the Chosen Currency", "exchange_rate": "Exchange Rate"}
FIVE = ["day", "week", "month", "quarter", "year"]


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    root = create_project(tmp_path_factory.mktemp("sample") / "my-business", zone="America/New_York", template=SHIPPED_TEMPLATE)
    project = load_project(root)
    lines: list[str] = []
    build(project, say=lines.append)
    ws = Workspace.for_project(project)
    yield SimpleNamespace(root=root, ws=ws, engine=ws.engine(), today=ws.today(), warehouse=project.warehouse, lines=lines)
    ws.close()


def raw(sample, sql):
    with duckdb.connect(str(sample.warehouse), read_only=True) as connection:
        return connection.execute(sql).fetchall()


def test_it_has_the_metrics_people_know_with_names_in_capitals(sample):
    assert {name: info.label for name, info in sample.engine.metrics.items()} == LABELS


def test_its_code_is_easy_to_find_and_read(sample):
    """The marts are plain selects, each with its metadata and simple metrics in a file of the same name
    beside it; metrics.yml has the calculated ones; the made-up data has a folder of its own; and ml's
    macros are ml's, written by the build."""
    models = SHIPPED_TEMPLATE / "pipeline" / "models"
    assert sorted(p.name for p in models.iterdir() if p.name != ".DS_Store") == [
        "calendar", "currencies", "exports.yml", "marts", "metrics.yml", "sample_data"]
    for table in [*(models / "marts").glob("*.sql"), *(models / "currencies").glob("*.sql")]:
        [model] = yaml.safe_load(table.with_suffix(".yml").read_text(encoding="utf-8"))["models"]
        assert model["name"] == table.stem and model["description"]
        assert {m["type"] for m in model.get("metrics", ())} <= {"simple"}, table.name
        if table.parent.name == "marts":
            text = table.read_text(encoding="utf-8")
            assert len(text.splitlines()) <= 15 and "{%" not in text, table.name
    calculated = yaml.safe_load((models / "metrics.yml").read_text(encoding="utf-8"))["metrics"]
    assert {m["type"] for m in calculated} == {"ratio", "derived"}
    assert not list((SHIPPED_TEMPLATE / "pipeline").rglob("macros/**/*.sql"))
    assert sorted(p.name for p in (sample.root / "pipeline" / "macros").rglob("*.sql")) == ["ml_calendar.sql", "ml_today.sql"]


def test_every_metric_is_what_its_name_says(sample):
    asked = ["revenue", "orders", "aov", "refund_rate", "visits", "clicks", "impressions", "marketing_cost", "sales",
             "click_through_rate", "conversion_rate", "cpa", "cancelled_customers", "renewals", "churn_rate", "lifetime_value"]
    frame = sample.engine.query(asked, ["channel__name"]).set_index("channel__name")
    assert sorted(frame.index) == CHANNELS
    paid = {name: row for name, *row in raw(sample, """
        select channel_name, count(*), sum(amount), sum(refunded_amount), count(*) filter (transaction_type = 'Renewal')
        from main.fct_transactions join main.dim_channels using (channel_id) group by 1""")}
    seen = {name: row for name, *row in raw(sample, """
        select channel_name, sum(impressions), sum(clicks), sum(visits), sum(marketing_cost)
        from main.fct_traffic join main.dim_channels using (channel_id) group by 1""")}
    joined = {name: row for name, *row in raw(sample, """
        select channel_name, count(*), count(cancelled_on) from main.dim_customers join main.dim_channels using (channel_id) group by 1""")}
    for channel in CHANNELS:
        row = frame.loc[channel]
        orders, revenue, refunds, renewals = paid[channel]
        impressions, clicks, visits, cost = seen[channel]
        new, left = joined[channel]
        assert (row["orders"], row["visits"], row["sales"], row["cancelled_customers"]) == (orders, visits, new, left)
        assert row["revenue"] == pytest.approx(float(revenue)) and row["aov"] == pytest.approx(float(revenue) / orders)
        assert row["refund_rate"] == pytest.approx(float(refunds) / float(revenue))
        assert row["conversion_rate"] == pytest.approx(new / visits)
        assert row["churn_rate"] == pytest.approx(left / (left + renewals))
        assert row["lifetime_value"] == pytest.approx(row["aov"] / row["churn_rate"])
        if impressions:
            assert row["click_through_rate"] == pytest.approx(clicks / impressions)
        if cost is not None:
            assert row["cpa"] == pytest.approx(float(cost) / new)
        else:  # email and direct cost nothing: blank, not zero
            assert channel in ("Direct", "Email") and row["cpa"] != row["cpa"]


def test_one_row_per_payment_on_the_projects_clock(sample):
    [(rows, ids, off_day, orphans)] = raw(sample, """
        select count(*), count(distinct transaction_id),
               count(*) filter (cast(paid_at at time zone 'America/New_York' as date) <> paid_on),
               count(*) filter (customer_id not in (select customer_id from main.dim_customers))
        from main.fct_transactions""")
    assert rows == ids and 200_000 < rows < 450_000
    assert off_day == 0 and orphans == 0  # an hour never moves a payment to another day, whatever the clocks do
    # money is in cents, so a day's total downloads as 4269.12, not 4269.119999999999
    days = sample.engine.query(["revenue"], ["metric_time__day"])["revenue"]
    assert all(round(float(v), 2) == float(v) for v in days)
    # nobody pays after leaving, and everybody starts with a New payment
    assert raw(sample, """select count(*) from main.fct_transactions join main.dim_customers using (customer_id)
        where paid_on >= cancelled_on or paid_on < started_on""") == [(0,)]
    assert raw(sample, "select count(*) from main.fct_transactions where transaction_type = 'New'") == raw(
        sample, "select count(*) from main.dim_customers")


def test_it_has_four_years_that_grow(sample):
    [(first, last)] = raw(sample, "select min(date_day), max(date_day) from main.sample_traffic")
    assert first == date(2023, 1, 1) and last == sample.today
    quarters = sample.engine.query(["revenue"], ["metric_time__quarter"], order_by=["metric_time__quarter"])["revenue"].astype(float)
    whole = list(quarters)[:-1]
    assert len(whole) == 15 and whole == sorted(whole)


def test_a_week_has_a_shape(sample):
    """Monday is the biggest day, Tuesday to Thursday are about the same, Friday dips a little and
    the weekend a lot: in sales, in what is spent, and in revenue."""
    start = sample.today - timedelta(days=sample.today.weekday() + 28)  # the last four whole weeks: after the newsletter
    for metric in ("sales", "marketing_cost", "revenue"):
        frame = sample.engine.query([metric], ["metric_time__day"], start=start, end=start + timedelta(days=27))
        days = [0.0] * 7
        for day, value in zip(frame["metric_time__day"], frame[metric]):
            days[day.weekday()] += float(value)
        middle = sum(days[1:4]) / 3
        assert days[0] == max(days) and days[0] > 1.1 * middle, metric
        assert max(days[1:4]) < 1.1 * min(days[1:4]), metric
        assert 0.8 * middle < days[4] < 0.97 * middle, metric
        assert max(days[5:]) < 0.65 * middle, metric


def test_there_is_something_to_find(sample):
    """Social is struggling, Video is taking off, Search is steady, and one week a newsletter wrote about it."""
    def by_channel(start_ago, end_ago):
        return sample.engine.query(["cpa", "sales"], ["channel__name"], start=sample.today - timedelta(days=start_ago),
                                   end=sample.today - timedelta(days=end_ago)).set_index("channel__name").astype(float)

    late, before = by_channel(13, 0), by_channel(83, 56)
    assert late["cpa"]["Social"] > 2.5 * before["cpa"]["Social"] and late["sales"]["Social"] / 14 < 0.75 * before["sales"]["Social"] / 28
    assert late["cpa"]["Video"] < 0.8 * before["cpa"]["Video"] and late["sales"]["Video"] / 14 > 1.8 * before["sales"]["Video"] / 28
    assert late["cpa"]["Search"] == pytest.approx(before["cpa"]["Search"], rel=0.05)
    assert late["cpa"].idxmax() == "Social"
    days = sample.engine.query(["sales"], ["metric_time__day"], start=sample.today - timedelta(days=89), end=sample.today)
    best = days.sort_values("sales").iloc[-1]["metric_time__day"]
    assert best.weekday() == 1 and 49 <= (sample.today - best.date()).days <= 55  # the Tuesday the newsletter came out


def test_the_forecasts_are_close_and_reach_two_whole_months_ahead(sample):
    [line] = [line for line in sample.lines if "predicted_revenue" in line]
    errors = re.findall(r"held-out error ([\d.]+)%", line)
    assert "predicted_sales" in line and len(errors) == 2 and all(float(error) < 10 for error in errors)
    assert line.count("848 rows") == 2  # 8 channels, 14 days held out and 92 ahead
    [(last,)] = raw(sample, "select max(period) from predictions.predicted_revenue")
    for month in range(1, 13):  # from any day of the year, the end of the month after next is at most 92 days off
        start = date(2026, month, 1)
        end = date(2026 + (month + 2) // 12, (month + 2) % 12 + 1, 1) - timedelta(days=1)
        assert (end - start).days <= 92
    assert (last if isinstance(last, date) else last.date()) == sample.today + timedelta(days=92)


def test_the_lifetime_value_model_learns_who_stays(sample):
    """predictions/customer_ltv/model.py: a model of one's own that becomes a metric. Whoever left is worth
    what they paid; the others, more. It finds what the plan alone doesn't say: which channels' customers stay."""
    [(customers, left_exact, more)] = raw(sample, """
        select count(*), bool_and(predicted_ltv = paid_so_far) filter (cancelled_on is not null),
               bool_and(predicted_ltv > paid_so_far) filter (cancelled_on is null)
        from main.fct_customer_ltv join main.dim_customers using (customer_id)""")
    assert left_exact and more and [(customers,)] == raw(sample, "select count(*) from main.dim_customers")
    assert raw(sample, "select round(sum(paid_so_far), 2) from main.fct_customer_ltv") == raw(sample, "select sum(amount) from main.fct_transactions")
    value = sample.engine.query(["predicted_ltv"], ["channel__name", "customer__plan"]).set_index(["channel__name", "customer__plan"])["predicted_ltv"]
    for plan in ("Starter", "Pro", "Team"):
        assert value["Referral", plan] > 1.6 * value["Social", plan] and value["Email", plan] > value["Search", plan] > value["Social", plan]


def test_the_predicted_lifetime_value_is_the_same_on_every_computer(sample):
    """Its cents are stored exactly, like every other amount: an average of floats changes in the last digits
    with the order of the rows, which made a build on Windows differ from one on Linux (portability.yml)."""
    answers = {str(raw(sample, f"""
        select channel_id, avg(predicted_ltv), sum(paid_so_far)
        from (select * from main.fct_customer_ltv order by hash(customer_id || '{order}')) group by 1 order by 1""")) for order in range(6)}
    assert len(answers) == 1


def test_a_metric_of_ones_own_model_is_marked_as_predicted(sample):
    """The build sees that a Python file of the project's own made the table: nothing to set by hand. It isn't
    a forecast, so its dates are the page's own."""
    file = "predictions/customer_ltv/model.py"
    listed = {m["name"]: m for m in catalog.metrics_route(sample.ws, predicted="true")["metrics"]}
    assert set(listed) == {"predicted_sales", "predicted_revenue", "predicted_ltv"}
    assert {name: m["madeBy"] for name, m in listed.items()} == {"predicted_sales": None, "predicted_revenue": None, "predicted_ltv": file}
    assert not listed["predicted_ltv"]["predicted"] and catalog.metric_route(sample.ws, "predicted_ltv")["madeBy"] == file
    assert {m["name"] for m in catalog.load(sample.ws).models if m["madeBy"]} == {"fct_customer_ltv"}


def test_every_block_of_every_dashboard_draws(sample):
    listed = {d["file"]: d for d in dashboard_api.list_dashboards(sample.ws)["dashboards"]}
    # two at the top, and the rest in the folder of the team they are for
    assert {file: d["title"] for file, d in listed.items()} == {
        "dashboards/overview.yml": "Company Overview", "dashboards/transactions.yml": "Transactions",
        "dashboards/finance/refunds.yml": "Refunds", "dashboards/finance/revenue_by_plan.yml": "Revenue by Plan",
        "dashboards/finance/subscriptions.yml": "Subscriptions", "dashboards/marketing/channel_performance.yml": "Channel Performance",
        "dashboards/marketing/website_traffic.yml": "Website Traffic", "dashboards/marketing/campaigns/click_through.yml": "Click-Through"}
    assert all(d["description"] for d in listed.values())
    for name in [d["name"] for d in listed.values()]:
        described = dashboard_api.describe(sample.ws, name)
        grains = FIVE if name in ("overview", "transactions") else FIVE[:3]
        assert described["grain"]["options"] == grains and described["grain"]["followed"]
        for index, block in enumerate(described["blocks"]):
            for grain in grains[:4]:
                answer = dashboard_api.block(sample.ws, name, index, {"grain": grain, "dates": "last_4_years"})
                shown = answer.get("value") if block["type"] == "stat" else answer.get("rows")
                assert answer["type"] == block["type"] and shown, (name, index, grain)


def test_the_overview_leads_with_sales(sample):
    blocks = dashboard_api.describe(sample.ws, "overview")["blocks"]
    assert [b["metrics"][0] for b in blocks if b["type"] == "stat"] == [
        "sales", "revenue", "marketing_cost", "cpa", "visits", "conversion_rate", "churn_rate", "lifetime_value"]
    assert [(b["type"], b["title"]) for b in blocks if b["type"] != "stat"] == [
        ("line", "Sales"), ("line", "CPA by Channel"), ("table", "Channels")]
    line = dashboard_api.block(sample.ws, "overview", 8, {})
    assert [s["key"] for s in line["series"]] == ["sales", "predicted_sales"]
    assert len(dashboard_api.block(sample.ws, "overview", 0, {})["sparkline"]["points"]) == 28  # four weeks of days


def test_the_overview_keeps_what_the_landing_page_builds_on(sample):
    """cloud's frontend/demo/build.py picks these by name: change them together."""
    described = dashboard_api.describe(sample.ws, "overview")
    phrases = {p["phrase"] for p in described["dates"]["presets"]}
    assert {"last_30_days", "last_90_days", "last_12_months"} <= phrases
    assert [f["dimension"] for f in described["filters"]][:2] == ["channel__name", "channel__medium"]
    assert sorted(dashboard_api.values(sample.ws, "channel__name")["values"]) == CHANNELS


def test_sample_data_is_said_only_where_it_shows(sample):
    """Exchange rates are the sample's one source: until ml ingest loads them, only what is
    converted with them says so."""
    assert dashboard_api.project_info(sample.ws)["samples"] == ["exchange_rates"]
    for name in ("overview", "transactions"):
        assert dashboard_api.describe(sample.ws, name)["samples"] == []
    metrics = {name: catalog.metric_route(sample.ws, name)["samples"] for name in LABELS}
    assert {name for name, samples in metrics.items() if samples} == {"revenue_converted", "exchange_rate"}


def test_dimensions_are_ones_people_know(sample):
    labels = {d["label"] for name in LABELS for d in catalog.describe(sample.ws, name)["dimensions"]}
    assert {"Channel", "Medium", "Plan", "Country", "Customer", "Type", "Status", "Currency"} <= labels


def test_bookmarks_and_groups_are_on_the_metrics(sample):
    """catalog.yml only orders the groups, so renaming a metric breaks nothing there."""
    listed: dict[str, list] = {}
    for m in catalog.metrics_route(sample.ws)["metrics"]:
        listed.setdefault(m["category"], []).append(m)
    assert list(listed) == ["Sales", "Marketing", "Customers", "Currencies"]
    for metrics in listed.values():
        marks = [m["featured"] for m in metrics]
        assert marks == sorted(marks, reverse=True)  # bookmarked ones first in their group
        assert {m["categoryFrom"] for m in metrics} == {"tag"} and {m["featuredFrom"] for m in metrics} <= {"meta", None}
    assert {m["name"] for metrics in listed.values() for m in metrics if m["featured"]} == {
        "sales", "revenue", "cpa", "visits", "conversion_rate", "lifetime_value"}
    assert {"predicted_sales", "predicted_revenue"} <= {m["name"] for m in listed["Sales"]}
    text = (sample.root / "catalog.yml").read_text(encoding="utf-8")
    assert "categories: [sales, marketing, customers, currencies]" in text
    assert not any(f"{name}," in text or f"{name}]" in text for name in LABELS if name != "sales")


def test_a_metrics_page_has_the_same_number_as_the_dashboard(sample):
    """compare in an explore answers the range's one number and its change, from the stat's own code."""
    asked = {"metrics": ["aov"], "dates": "last_90_days", "grain": "week", "compare": "previous_period"}
    page = dashboard_api.explore(sample.ws, asked)["headline"]
    card = dashboard_api.block(sample.ws, "transactions", 2, {"dates": "last_90_days"})
    assert page["value"] == card["value"] and page["compare"] == card["compare"] and page["range"] == card["range"]
    assert "headline" not in dashboard_api.explore(sample.ws, {k: v for k, v in asked.items() if k != "compare"})

    one = {**asked, "filters": {"channel__name": ["Email"], "customer__plan": {"op": "not_in", "values": ["Team"]}}, "asOf": "2026-11-30"}
    found = dashboard_api.explore(sample.ws, one)["headline"]
    [(value,)] = raw(sample, """select sum(amount) / count(*) from main.fct_transactions t
        join main.dim_channels using (channel_id) join main.dim_customers c on c.customer_id = t.customer_id
        where channel_name = 'Email' and plan <> 'Team' and paid_on between date '2026-09-02' and date '2026-11-30'""")
    assert found["value"] == pytest.approx(float(value))
    with pytest.raises(dashboard_api.BadRequest, match="compare is one of"):
        dashboard_api.explore(sample.ws, {**asked, "compare": "yesterday"})
