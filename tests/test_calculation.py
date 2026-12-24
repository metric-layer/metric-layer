"""How a metric is calculated, in parts and words (src/metric_layer/calculation.py): every kind of
metric, nested several levels, with filters and time windows said in words."""

from __future__ import annotations

import shutil

import pytest

from metric_layer import calculation, catalog, dashboard_api
from metric_layer.build import build
from metric_layer.project import load_project
from metric_layer.workspace import Workspace

INSIDE = """\
      - name: website_spend
        label: Website spend
        type: simple
        agg: sum
        expr: ad_spend
        filter: "{{ Dimension('channel__name') }} = 'Paid search' and {{ TimeDimension('metric_time', 'day') }} >= '2026-01-01'"
      - name: big_days
        label: Big days
        type: simple
        agg: sum
        expr: "case when gross_adds > 10 then 1 else 0 end"
      - name: rows_seen
        label: Rows
        type: simple
        agg: count
        expr: fact_id
"""
OUTSIDE = """
metrics:
  - name: adds_7d
    label: Adds, last 7 days
    type: cumulative
    input_metric: gross_adds
    window: 7 days
  - name: adds_mtd
    label: Adds, month to date
    type: cumulative
    input_metric: gross_adds
    grain_to_date: month
  - name: adds_total
    label: Adds, all time
    type: cumulative
    input_metric: gross_adds
  - name: adds_growth
    label: Adds growth
    type: derived
    expr: (now - before) / nullif(before, 0)
    input_metrics:
      - {name: gross_adds, alias: now}
      - {name: gross_adds, alias: before, offset_window: 7 days}
  - name: search_cpa
    label: Search CPA
    type: ratio
    numerator: {name: spend, filter: "{{ Dimension('channel__name') }} = 'Paid search'"}
    denominator: gross_adds
  - name: margin_per_cpa
    label: Margin per CPA
    type: derived
    expr: (gross_billings - spend) / cpa
    input_metrics:
      - name: gross_billings
      - name: spend
      - name: cpa
"""


@pytest.fixture(scope="module")
def ws(project, tmp_path_factory):
    root = tmp_path_factory.mktemp("calculation") / "demo"
    shutil.copytree(project.root, root, ignore=shutil.ignore_patterns(".lock", "building"))
    file = root / "pipeline" / "models" / "metrics.yml"
    text = file.read_text(encoding="utf-8")
    text = text.replace("\n  - name: dim_brands\n", "\n" + INSIDE + "\n  - name: dim_brands\n", 1) + OUTSIDE
    file.write_text(text, encoding="utf-8", newline="\n")
    loaded = load_project(root)
    build(loaded, say=lambda line: None)
    found = Workspace.for_project(loaded)
    yield found
    found.close()


def words(ws, name):
    return calculation.words(ws, name)


def test_every_kind_reads_as_a_sentence(ws):
    assert {name: words(ws, name) for name in (
        "gross_adds", "channel_count", "rows_seen", "cpa", "adds_7d", "adds_mtd", "adds_total", "adds_growth", "margin_per_cpa",
        "predicted_gross_adds")} == {
        "gross_adds": "Sum of gross_adds",
        "channel_count": "Count of different channel_name",
        "rows_seen": "Count of fact_id",  # MetricFlow keeps it as sum(case when fact_id is not null then 1 else 0 end)
        "cpa": "Spend ÷ Gross adds",
        "adds_7d": "Running total of Gross adds over the last 7 days",
        "adds_mtd": "Running total of Gross adds since the start of the month",
        "adds_total": "Running total of Gross adds since the first day of data",
        "adds_growth": "(Gross adds − Gross adds 7 days earlier) ÷ Gross adds 7 days earlier",
        "margin_per_cpa": "(Gross billings − Spend) ÷ CPA",
        "predicted_gross_adds": "Forecast of Gross adds",
    }


def test_filters_are_said_in_words(ws):
    assert words(ws, "website_spend") == "Sum of ad_spend, where Channel is Paid search and Date is on or after 1 Jan 2026"
    assert words(ws, "big_days") == "Count of rows, where gross_adds is more than 10"  # a condition inside the SQL
    assert words(ws, "search_cpa") == "Spend (Channel is Paid search) ÷ Gross adds"  # one input's own filter


def test_notes_say_what_the_formula_leaves_out(ws):
    entries = {name: calculation.calculation(ws, name)["metrics"][name]["notes"] for name in ("adds_7d", "predicted_gross_adds")}
    assert entries["adds_7d"] == ["By week or longer, each point is the total on its first day."]
    assert entries["predicted_gross_adds"][0] == "Each day is the average of the same weekday in its history."
    assert entries["predicted_gross_adds"][1].startswith("Tried on recent days it hadn't seen, it was off by ")


def test_a_metric_opens_down_to_its_columns(ws):
    """margin per CPA is made of CPA, which is made of spend: each metric once, down to a table and its SQL."""
    found = calculation.calculation(ws, "margin_per_cpa")
    assert found["root"] == "margin_per_cpa" and list(found["metrics"]) == ["margin_per_cpa", "gross_billings", "spend", "cpa", "gross_adds"]
    top = found["metrics"]["margin_per_cpa"]
    assert [p.get("metric") or p.get("text") for p in top["formula"]] == ["(", "gross_billings", " − ", "spend", ") ÷ ", "cpa"]
    assert top["asWritten"] == "(gross_billings - spend) / cpa" and top["source"] is None
    assert found["metrics"]["cpa"]["inputs"] == ["spend", "gross_adds"]
    spend = found["metrics"]["spend"]
    assert spend["formula"] == [{"text": "Sum of "}, {"code": "ad_spend"}] and spend["inputs"] == []
    assert (spend["source"]["model"], spend["source"]["sqlFile"]) == ("fct_marketing", "pipeline/models/fct_marketing.sql")
    made = catalog.model_sql(ws, "fct_marketing")
    assert made["file"] == "pipeline/models/fct_marketing.sql" and "select" in made["sql"].lower()
    with pytest.raises(dashboard_api.NotFound, match="No model named nothing"):
        catalog.model_sql(ws, "nothing")


def test_the_page_and_the_list_carry_it(ws):
    page = catalog.metric_route(ws, "cpa")
    assert page["calculation"]["root"] == "cpa" and set(page["calculation"]["metrics"]) == {"cpa", "spend", "gross_adds"}
    assert page["expression"] == "Spend ÷ Gross adds"
    listed = {m["name"]: m["expression"] for m in catalog.metrics_route(ws)["metrics"]}
    assert listed["cpa"] == "Spend ÷ Gross adds" and listed["spend"] == "Sum of ad_spend"
    # a forecast also carries what its method does, for a list to show when nobody described it
    notes = {m["name"]: m["methodNote"] for m in catalog.metrics_route(ws)["metrics"]}
    assert notes["predicted_gross_adds"] == "Each day is the average of the same weekday in its history."
    assert notes["cpa"] is None and notes["gross_adds"] is None
    assert {m["name"]: m["expression"] for m in catalog.model_route(ws, "fct_marketing")["metricsDefined"]}["cpa"] == "Spend ÷ Gross adds"


# ---- reading SQL, with no build ----

NAMES = {"Dimension('order__status')": "Status", "Dimension('order__is_new')": "New customer", "Dimension('order__total')": "Order total",
         "TimeDimension('metric_time', 'day')": "Date"}


@pytest.mark.parametrize("template, said", [
    ("{{ Dimension('order__status') }} = 'paid'", ["Status is paid"]),
    ("{{ Dimension('order__status') }} != 'paid'", ["Status is not paid"]),
    ("{{Dimension('order__status')}} in ('paid', 'sent', 'done')", ["Status is paid, sent or done"]),
    ("{{ Dimension('order__status') }} not in ('test')", ["Status is not test"]),
    ("{{ Dimension('order__status') }} is null", ["Status is blank"]),
    ("{{ Dimension('order__status') }} is not null and {{ Dimension('order__total') }} >= 20.5", ["Status is not blank", "Order total is at least 20.5"]),
    ("{{ Dimension('order__is_new') }}", ["New customer is true"]),
    ("not {{ Dimension('order__is_new') }}", ["New customer is not true"]),
    ("{{ Dimension('order__is_new') }} = false", ["New customer is false"]),
    ("{{ TimeDimension('metric_time', 'day') }} < cast('2026-02-01' as date)", ["Date is before 1 Feb 2026"]),
    ("{{ Dimension('order__status') }} = 'a' or {{ Dimension('order__status') }} = 'b'", ["Status is a, or Status is b"]),
    ("{{ Dimension('order__status') }} like 'gift%'", ["Status starts with gift"]),
    ("lower({{ Dimension('order__status') }}) = 'paid'", ["Status is paid"]),
])
def test_conditions(template, said):
    found = calculation._conditions(template, lambda call: NAMES[call])
    assert found == [{"text": text} for text in said]


def test_the_older_style_names_a_measure():
    """dbt's older format keeps the column on a measure of the semantic model."""
    book = object.__new__(calculation._Book)
    book.measures = {"stock_level": ({"name": "stock_level", "agg": "max", "expr": "on_hand", "non_additive_dimension":
                                      {"name": "day", "window_choice": "max"}}, {"name": "stock"})}
    params = {"measure": {"name": "stock_level", "fill_nulls_with": 0, "filter": None}}
    formula, where, notes, written = book._simple({"name": "stock"}, params)
    assert (formula, where, written) == ([{"text": "Largest "}, {"code": "on_hand"}], [], None)  # nothing more to say
    assert notes == ["Not added up over time: each period shows its last value.", "A day with nothing counts as 0."]


def test_a_conversion_says_who_and_how_soon():
    book = object.__new__(calculation._Book)
    formula, notes = book._conversion({"conversion_type_params": {
        "base_measure": {"name": "site_visits"}, "conversion_measure": {"name": "orders"}, "entity": "customer",
        "calculation": "conversion_rate", "window": {"count": 7, "granularity": "day"}}})
    assert calculation._line(formula, []) == "Share of Site visits followed by Orders within 7 days"
    assert notes == ["Counted for the same customer."]


def test_sql_without_words_stays_sql():
    """Never a guess: what has no plain words is shown as SQL, with the names people know."""
    found = calculation._conditions("date_trunc('month', {{ Dimension('order__status') }}) = current_date", lambda call: NAMES[call])
    assert list(found[0]) == ["code"] and "Status" in found[0]["code"]
    broken = calculation._conditions("((( {{ Dimension('order__status') }} oops", lambda call: NAMES[call])
    assert broken == [{"code": "((( Status oops"}]


@pytest.mark.parametrize("agg, expr, how", [
    ("sum", "case when order_id is not null then 1 else 0 end", ("count", "order_id", [])),
    ("sum", "case when status = 'paid' then amount end", ("sum", "amount", [{"text": "status is paid", "column": "status"}])),
    ("average", "case when paid then amount else 0 end", ("average", "case when paid then amount else 0 end", [])),  # zeros count
    ("sum", "case when a then 1 when b then 2 end", ("sum", "case when a then 1 when b then 2 end", [])),
    ("sum", "1", ("count", "1", [])),
    ("sum_boolean", "is_refunded", ("count", "1", [{"text": "is_refunded is true", "column": "is_refunded"}])),
])
def test_what_an_aggregation_means(agg, expr, how):
    assert calculation._case(agg, expr) == how


@pytest.mark.parametrize("expr, said", [
    ("(a - b) / nullif(b, 0)", "(A − B) ÷ B"),
    ("a / b * 1.0", "A ÷ B"),
    ("a - (b - c)", "A − (B − C)"),
    ("a / (b * c)", "A ÷ (B × C)"),
    ("1 - coalesce(a, 0) / b", "1 − A ÷ B"),
    ("round(a / b, 2)", "ROUND(A / B, 2)"),
])
def test_arithmetic_keeps_its_order(expr, said):
    parts = {name: {"metric": name, "label": name.upper()} for name in "abc"}
    import sqlglot

    found = calculation._merged(calculation._arithmetic(sqlglot.parse_one(expr), parts.get))
    assert calculation._line(found, []) == said
    assert {p["metric"] for p in found if p.get("metric")} == {c for c in "abc" if c in expr.replace("coalesce", "").replace("nullif", "")}


def test_the_cached_build_holds_no_engine(ws):
    """The catalog is cached for longer than a workspace lives, so what is kept on it must not
    hold the engine, and the warehouse with it."""
    words(ws, "cpa")
    kept = catalog.load(ws).__dict__["_definitions"]
    assert "cpa" in kept.entries and ws.engine() not in vars(kept).values()
