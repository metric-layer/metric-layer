"""The engine and its planner (contract 2.4.2, rules 4, 7, 9, 10 and 11): every
number is exact to the day, stats, lines and tables agree, and requests mixing
base grains, filters or running totals are split and joined right.

Every figure is compared with raw SQL on the same warehouse.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pandas as pd
import pytest

from metric_layer import ranges, tools
from metric_layer.engine import Engine
from metric_layer.planner import filter_clause
from metric_layer.project import ProjectError
from metric_layer.workspace import Workspace

TODAY = date(2026, 12, 18)
BETWEEN = ranges.resolve("between_2026-11-05_2026-12-09", TODAY)


@pytest.fixture(scope="module")
def engine(project):
    workspace = Workspace.for_project(project)
    yield workspace.engine()
    workspace.close()


@pytest.fixture(scope="module")
def weekly(weekly_project):
    workspace = Workspace.for_project(weekly_project)
    yield workspace.engine()
    workspace.close()


def total(raw, project, column: str, start: date, end: date) -> float:
    [(value,)] = raw(project.warehouse, f"select sum({column}) from main.fct_marketing where date between ? and ?", [start, end])
    return float(value)


def test_stats_lines_and_tables_agree(engine, project, raw):
    """Rule 7 on 5 Nov – 9 Dec, a Thursday to a Wednesday: MetricFlow alone would
    widen the weekly and monthly lines to whole periods."""
    span = dict(start=BETWEEN.start, end=BETWEEN.end)
    truth = total(raw, project, "gross_adds", BETWEEN.start, BETWEEN.end)
    stat = engine.query(["gross_adds"], **span)["gross_adds"].iloc[0]
    weekly = engine.query(["gross_adds"], ["metric_time__week"], **span)
    monthly = engine.query(["gross_adds"], ["metric_time__month"], **span)
    table = engine.query(["gross_adds", "spend", "cpa"], ["brand__name"], **span)
    totals = engine.query(["gross_adds", "spend", "cpa"], **span)
    assert stat == truth == weekly["gross_adds"].sum() == monthly["gross_adds"].sum() == table["gross_adds"].sum()
    assert totals["gross_adds"].iloc[0] == stat
    assert pd.Timestamp(weekly["metric_time__week"].min()).date() == date(2026, 11, 2)  # the week holding 5 Nov
    spend = total(raw, project, "ad_spend", BETWEEN.start, BETWEEN.end)
    assert totals["cpa"].iloc[0] == pytest.approx(spend / truth)  # a ratio of totals, never a sum of rows
    assert totals["cpa"].iloc[0] != pytest.approx(table["cpa"].sum())


def test_ml_query_last_30_days_is_exact(engine, project, raw):
    span = ranges.resolve("last_30_days", TODAY)
    assert (span.start, span.end) == (date(2026, 11, 19), TODAY)
    by_week = engine.query(["gross_adds"], ["metric_time__week"], start=span.start, end=span.end)
    assert by_week["gross_adds"].sum() == total(raw, project, "gross_adds", span.start, span.end)


def test_a_weekly_metric_keeps_the_week_a_range_starts_in(weekly):
    """Rule 4's snap: from Thursday 10 Dec, the week of 7 Dec stays in."""
    every = weekly.query(["predicted_gross_adds_weekly"], ["metric_time__week"])
    weeks = sorted(pd.to_datetime(every["metric_time__week"]).dt.date)
    assert weeks[0] == date(2026, 12, 7) and len(weeks) == 6
    start, end = date(2026, 12, 10), date(2026, 12, 30)
    found = weekly.query(["predicted_gross_adds_weekly"], ["metric_time__week"], start=start, end=end)
    assert sorted(pd.to_datetime(found["metric_time__week"]).dt.date) == [date(2026, 12, 7), date(2026, 12, 14),
                                                                        date(2026, 12, 21), date(2026, 12, 28)]
    stat = weekly.query(["predicted_gross_adds_weekly"], start=start, end=end)
    assert stat["predicted_gross_adds_weekly"].iloc[0] == pytest.approx(found["predicted_gross_adds_weekly"].sum())


def test_a_daily_and_a_weekly_metric_in_one_request(weekly, weekly_project):
    """Rule 10: one MetricFlow request holds one base grain, so the planner splits."""
    metrics, grain = ["gross_adds", "predicted_gross_adds_weekly"], ["metric_time__week"]
    span = dict(start=date(2026, 11, 26), end=date(2026, 12, 30))
    plan = weekly.plan(metrics, grain, **span)
    assert len(plan.parts) == 2 and [p.metrics for p in plan.parts] == [("gross_adds",), ("predicted_gross_adds_weekly",)]
    both = weekly.query(metrics, grain, **span, order_by=grain)
    alone = weekly.query(["gross_adds"], grain, **span)
    assert list(both.columns) == ["metric_time__week", *metrics]
    assert both["gross_adds"].sum() == alone["gross_adds"].sum()
    assert len(both) == 6  # the weeks of 23 Nov to 28 Dec
    assert both["predicted_gross_adds_weekly"].notna().sum() == 4  # the prediction's weeks from 7 Dec
    assert list(both["metric_time__week"]) == sorted(both["metric_time__week"])
    with pytest.raises(ProjectError, match=r"Predicted gross adds is stored by week, so it can't be shown by day\. Use grain: week\."):
        weekly.query(metrics, ["metric_time__day"], **span)

    workspace = Workspace.for_project(weekly_project)
    result = tools.query_metrics(workspace, metrics, grain="week", start="2026-11-26", end="2026-12-30")
    assert result["columns"] == ["metric_time__week", *metrics] and len(result["rows"]) == 6
    workspace.close()


def test_a_metric_shown_in_one_currency_beside_one_without(weekly):
    """Rule 10 with filters: spend_in_currency is always filtered to one currency
    (its one_of default, USD), which spend doesn't have."""
    info = weekly.metrics["spend_in_currency"]
    assert info.one_of == {"dimension": "fixture_currency__code", "default": "USD"}
    assert info.currency == {"dimension": "fixture_currency__code", "default": "USD"} and info.format == "currency"
    frame = weekly.query(["spend", "spend_in_currency"], ["brand__name"])
    assert len(weekly.plan(["spend", "spend_in_currency"], ["brand__name"]).parts) == 2
    assert len(frame) == 5 and (frame["spend"] - frame["spend_in_currency"]).abs().max() < 1e-6  # USD's rate is 1
    assert frame.attrs["notes"] == ["Spend in currency is shown in USD. Pick a currency to change it."]
    euros = weekly.query(["spend", "spend_in_currency"], ["brand__name"],
                         where={"spend_in_currency": [filter_clause("fixture_currency__code", ["EUR"])]})
    assert (euros["spend_in_currency"] - 0.9 * euros["spend"]).abs().max() < 1e-3
    assert euros.attrs["notes"] == []


def test_one_value_of_the_currency_or_a_split_by_it(weekly):
    """2.2's one_of: a query keeps exactly one value of the dimension or splits by
    it; `currency: {dimension, default}` implies it, and metrics made of it inherit it."""
    spend = weekly.query(["spend"])["spend"].iloc[0]
    assert weekly.metrics["spend_local"].one_of == {"dimension": "fixture_currency__code", "default": "USD"}
    local = weekly.query(["spend_local"])
    assert local["spend_local"].iloc[0] == pytest.approx(spend)  # USD, not three currencies added up
    assert local.attrs["notes"] == ["Spend in local currency is shown in USD. Pick a currency to change it."]
    split = weekly.query(["spend_in_currency"], ["fixture_currency__code"])
    assert dict(zip(split["fixture_currency__code"], split["spend_in_currency"])) == pytest.approx(
        {"USD": spend, "EUR": 0.9 * spend, "GBP": 0.8 * spend})
    assert split.attrs["notes"] == []
    with pytest.raises(ProjectError, match=r"Spend in currency can be shown for one currency at a time\. Pick one, or group by fixture_currency__code\."):
        weekly.query(["spend_in_currency"], where=[filter_clause("fixture_currency__code", ["EUR", "GBP"])])
    share = weekly.metrics["currency_share"]
    assert share.kind == "ratio" and share.one_of == {"dimension": "fixture_currency__code", "default": "USD"}
    assert weekly.query(["currency_share"])["currency_share"].iloc[0] == pytest.approx(1.0)


def test_running_totals_and_offsets_as_one_number(weekly, weekly_project, raw):
    """Rule 11: asked for one number, they give the range's last day."""
    assert [weekly.metrics[m].needs_time for m in ("gross_adds", "cpa", "channel_count")] == [False] * 3
    assert [weekly.metrics[m].needs_time for m in ("gross_adds_7d", "gross_adds_mtd", "gross_adds_week_ago")] == [True] * 3
    start, end = TODAY - timedelta(days=29), TODAY
    truths = {
        "gross_adds_7d": total(raw, weekly_project, "gross_adds", end - timedelta(days=6), end),
        "gross_adds_mtd": total(raw, weekly_project, "gross_adds", date(2026, 12, 1), end),
        "gross_adds_week_ago": total(raw, weekly_project, "gross_adds", end - timedelta(days=7), end - timedelta(days=7)),
    }
    for metric, truth in truths.items():
        frame = weekly.query([metric], start=start, end=end)
        assert list(frame.columns) == [metric] and len(frame) == 1
        assert frame[metric].iloc[0] == pytest.approx(truth), metric
        assert "on 18 Dec" in frame.attrs["notes"][0]
    stats = weekly.query(["gross_adds", *truths], start=start, end=end)
    assert stats["gross_adds"].iloc[0] == total(raw, weekly_project, "gross_adds", start, end)
    assert stats["gross_adds_7d"].iloc[0] == pytest.approx(truths["gross_adds_7d"])
    by_brand = weekly.query(["gross_adds_7d", "gross_adds"], ["brand__name"], start=start, end=end)
    assert len(by_brand) == 5 and by_brand["gross_adds_7d"].sum() == pytest.approx(truths["gross_adds_7d"])
    line = weekly.query(["gross_adds_7d"], ["metric_time__day"], start=start, end=end)
    assert len(line) == 30 and line["gross_adds_7d"].iloc[-1] == pytest.approx(truths["gross_adds_7d"])  # lines unaffected


def test_running_totals_on_an_open_range_end_with_the_data(weekly, weekly_project, raw):
    """With no end date, "the last day" is the data's last day: MetricFlow's time
    spine gives running totals and offsets values for days after it."""
    week = total(raw, weekly_project, "gross_adds", TODAY - timedelta(days=6), TODAY)
    assert weekly.query(["gross_adds_7d"])["gross_adds_7d"].iloc[0] == pytest.approx(week)
    assert weekly.query(["gross_adds_7d"], start=date(2026, 12, 1))["gross_adds_7d"].iloc[0] == pytest.approx(week)
    earlier = total(raw, weekly_project, "gross_adds", TODAY - timedelta(days=7), TODAY - timedelta(days=7))
    assert weekly.query(["gross_adds_week_ago"])["gross_adds_week_ago"].iloc[0] == pytest.approx(earlier)
    assert weekly.last_day("gross_adds_mtd") == TODAY and weekly.last_day("gross_adds") == TODAY
    workspace = Workspace.for_project(weekly_project)
    assert tools.query_metrics(workspace, "gross_adds_7d")["rows"] == [[pytest.approx(week)]]
    workspace.close()
    built = json.loads((weekly_project.data / "build.json").read_text(encoding="utf-8"))
    assert built["data"]["last"] == "2026-12-18" and built["data"]["first"] <= "2026-08-21"


def test_all_time_running_totals(weekly, weekly_project, raw):
    """A cumulative metric with no window is a running total too: one number is
    its value on the range's last day, and an open line stops with the data."""
    assert weekly.metrics["gross_adds_total"].needs_time
    [(everything,)] = raw(weekly_project.warehouse, "select sum(gross_adds) from main.fct_marketing")
    assert weekly.query(["gross_adds_total"])["gross_adds_total"].iloc[0] == pytest.approx(everything)
    start, end = TODAY - timedelta(days=29), TODAY
    assert weekly.query(["gross_adds_total"], start=start, end=end)["gross_adds_total"].iloc[0] == pytest.approx(everything)
    early = weekly.query(["gross_adds_total"], start=date(2026, 9, 1), end=date(2026, 9, 30))["gross_adds_total"].iloc[0]
    assert early == pytest.approx(total(raw, weekly_project, "gross_adds", date(2024, 10, 1), date(2026, 9, 30)))
    line = weekly.query(["gross_adds_total"], ["metric_time__day"], start=start)
    assert pd.to_datetime(line["metric_time__day"]).dt.date.max() == TODAY and len(line) == 30
    built = json.loads((weekly_project.data / "build.json").read_text(encoding="utf-8"))
    assert built["data"]["last"] == "2026-12-18" and built["data"]["first"] <= "2026-08-21"


def test_a_metric_that_would_add_currencies_together_is_refused(tmp_path):
    from conftest import FX_MODELS, WEEKLY_METRICS  # noqa: F401  (the fixture's model files)
    from metric_layer.build import build
    from metric_layer.project import load_project
    from metric_layer.scaffold import create_project

    root = create_project(tmp_path / "mixed")
    metrics = root / "pipeline" / "models" / "metrics.yml"
    mixed = FX_MODELS + """      - name: spend_local_per_add
        label: Spend in local currency per add
        type: ratio
        numerator: spend_local
        denominator: gross_adds
"""
    metrics.write_text(metrics.read_text(encoding="utf-8") + mixed, encoding="utf-8")
    (root / "pipeline" / "seeds" / "fixture_fx_rates.csv").write_text("currency_code,rate\nUSD,1.0\nEUR,0.9\n", encoding="utf-8")
    (root / "pipeline" / "models" / "dim_fixture_currencies.sql").write_text("select currency_code from {{ ref('fixture_fx_rates') }}\n", encoding="utf-8")
    (root / "pipeline" / "models" / "fct_fixture_spend_fx.sql").write_text(
        "select row_number() over () as fx_id, m.date, m.brand_name, r.currency_code, m.ad_spend * r.rate as spend_converted\n"
        "from {{ ref('fct_marketing') }} m cross join {{ ref('fixture_fx_rates') }} r\n", encoding="utf-8")
    with pytest.raises(ProjectError, match=r"spend_local_per_add is made of spend_local, which is in one fixture_currency__code at a time.*give spend_local a filter"):
        build(load_project(root), say=lambda line: None)


def test_only_a_filter_that_keeps_one_value_makes_a_mix_safe():
    from metric_layer.planner import pins_one_value

    dimension = "fixture_currency__code"
    assert pins_one_value("{{ Dimension('fixture_currency__code') }} = 'USD'", dimension)
    assert pins_one_value("  {{Dimension( 'fixture_currency__code' )}}='EUR' ", dimension)
    for template in ("{{ Dimension('fixture_currency__code') }} in ('EUR', 'GBP')",
                     "{{ Dimension('fixture_currency__code') }} != 'USD'",
                     "{{ Dimension('fixture_currency__code') }} is not null",
                     "{{ Dimension('fixture_currency__code') }} = 'USD' or {{ Dimension('fixture_currency__code') }} = 'EUR'",
                     "{{ Dimension('brand__name') }} = 'Aurora'"):
        assert not pins_one_value(template, dimension), template


def test_time_without_a_grain_takes_the_metrics_grain(weekly):
    frame = weekly.query(["gross_adds", "predicted_gross_adds_weekly"], ["metric_time"], start=date(2026, 12, 7), end=TODAY)
    assert list(frame.columns) == ["metric_time__week", "gross_adds", "predicted_gross_adds_weekly"] and len(frame) == 2


def test_a_line_finer_than_a_metric_is_refused_with_its_line(weekly):
    from metric_layer.dashboards import DashboardError, check_dashboard, parse_dashboard

    dashboard = parse_dashboard("version: 1\nblocks:\n  - stat: gross_adds\n  - line: [gross_adds, predicted_gross_adds_weekly]\n",
                                "weekly", "dashboards/weekly.yml")
    with pytest.raises(DashboardError, match=r"^dashboards/weekly\.yml, line 4\nPredicted gross adds is stored by week, so it can't be shown by day\. Use grain: week\.$"):
        check_dashboard(dashboard, weekly)
    weekly_line = parse_dashboard("version: 1\nblocks:\n  - line: [gross_adds, predicted_gross_adds_weekly]\n    grain: week\n",
                                  "weekly", "dashboards/weekly.yml")
    check_dashboard(weekly_line, weekly)


def test_another_time_dimension(engine, project, raw):
    """Rule 9: the range filters the block's time dimension, and lines group by it."""
    assert engine.time_dimensions_of("gross_adds") == {"metric_time": "day", "fact__date": "day"}
    engine.check_dimension("fact__date__week", ["gross_adds"])
    span = dict(start=BETWEEN.start, end=BETWEEN.end, time="fact__date")
    weekly = engine.query(["gross_adds"], ["fact__date__week"], **span)
    assert weekly["gross_adds"].sum() == total(raw, project, "gross_adds", BETWEEN.start, BETWEEN.end)
    with pytest.raises(ProjectError, match="has no time dimension fact__date"):
        engine.query(["predicted_gross_adds"], ["fact__date__week"], **span)


def test_base_grains_and_errors_name_the_metric(engine, weekly):
    assert engine.min_grain("gross_adds") == "day" and weekly.min_grain("predicted_gross_adds_weekly") == "week"
    assert weekly.metrics["predicted_gross_adds_weekly"].base_grain == "week"
    with pytest.raises(ProjectError, match=r"^gross_adds: The given input does not match .* It couldn't place Dimension\('nope__x'\)\.$"):
        engine.query(["gross_adds"], where=["{{ Dimension('nope__x') }} = 'a'"])
    with pytest.raises(ProjectError, match="isn't a time column"):
        engine.query(["gross_adds"], ["metric_time__fortnight"])
    with pytest.raises(ProjectError, match=r"^Gross adds is stored by day, so it can't be shown by hour\. Use grain: day\.$"):
        engine.query(["gross_adds"], ["metric_time__hour"])  # D11.6 rule 4: finer than stored
    with pytest.raises(ProjectError, match="No metric named gross_add. Did you mean gross_adds"):
        engine.query(["gross_add"])


def test_rows_are_sorted_and_cut_after_joining(weekly):
    frame = weekly.query(["gross_adds", "predicted_gross_adds_weekly"], ["brand__name"], order_by=["-gross_adds"], limit=2)
    assert len(frame) == 2 and frame["gross_adds"].is_monotonic_decreasing
    full = weekly.query(["gross_adds"], ["brand__name"])
    assert list(frame["gross_adds"]) == sorted(full["gross_adds"], reverse=True)[:2]
    sql = weekly.compile(["gross_adds", "predicted_gross_adds_weekly"], ["metric_time__week"])
    assert sql.startswith("-- 1 of 2: gross_adds") and "-- 2 of 2: predicted_gross_adds_weekly" in sql


def test_an_empty_semantic_layer(project, tmp_path):
    manifest = json.loads(project.manifest.read_text(encoding="utf-8"))
    manifest["metrics"] = []
    empty = tmp_path / "semantic_manifest.json"
    empty.write_text(json.dumps(manifest), encoding="utf-8")
    engine = Engine(empty, project.warehouse)
    assert engine.metrics == {}
    with pytest.raises(ProjectError, match=r"No metrics yet\. Add one in pipeline/models/, as the project's README\.md shows\."):
        engine.query(["gross_adds"])
    engine.close()


def test_count_metrics_in_dbts_current_format(project_copy, raw):
    """V-CC7: `agg: count` in dbt's current YAML once crashed MetricFlow at query
    time. The engine reads the manifest with dbt's own transforms (count becomes a
    sum), so it builds and counts right; no line error is needed."""
    from metric_layer.build import build

    metrics = project_copy.pipeline / "models" / "metrics.yml"
    text = metrics.read_text(encoding="utf-8")
    marker = "        config: {meta: {format: currency}}\n\n  - name: dim_brands"
    metrics.write_text(text.replace(marker, "        config: {meta: {format: currency}}\n"
                                    "      - {name: rows_counted, label: Rows, type: simple, agg: count, expr: fact_id}\n"
                                    "\n  - name: dim_brands"), encoding="utf-8")
    build(project_copy, say=lambda line: None)
    ws = Workspace.for_project(project_copy)
    try:
        frame = ws.engine().query(["rows_counted"], ["brand__name"], start=date(2026, 12, 12), end=TODAY)
        [(count,)] = raw(project_copy.warehouse, "select count(*) from main.fct_marketing where brand_name = 'Aurora' "
                                                 "and date between '2026-12-12' and '2026-12-18'")
        assert frame.set_index("brand__name")["rows_counted"]["Aurora"] == count
        assert ws.engine().metrics["rows_counted"].agg == "sum"
    finally:
        ws.close()


def test_names_two_joins_away_get_their_entity_path():
    """12.2.5: MetricFlow refuses a two-hop name as it is; the template names the
    last hop and the path, and mentions() still finds the filter."""
    from metric_layer.planner import mentions, template_text

    entities = {"brand", "channel", "channel_group", "fact"}
    assert template_text("brand__name", entities) == "{{ Dimension('brand__name') }}"
    assert template_text("brand", entities) == "{{ Entity('brand') }}"
    assert template_text("channel__channel_group__owner", entities) == \
        "{{ Dimension('channel_group__owner', entity_path=['channel']) }}"
    assert template_text("channel__channel_group", entities) == "{{ Entity('channel_group', entity_path=['channel']) }}"
    assert template_text("a__b__c__d", entities) == "{{ Dimension('c__d', entity_path=['a', 'b']) }}"
    for name in ("brand__name", "channel__channel_group__owner", "channel__channel_group"):
        clause = template_text(name, entities) + " in ('x', 'y')"
        assert mentions(clause, name) and not mentions(clause, "brand__region")
    with pytest.raises(ProjectError):
        template_text("brand'); drop", entities)


def test_time_range_quotes_columns_as_the_warehouse_spells_them(engine, monkeypatch):
    """Snowflake folds MetricFlow's unquoted aliases to upper case, so the check
    step's wrapper quotes them through dialects.quote_alias (P4's review)."""
    seen = []

    class Snowflake:
        dialect = "snowflake"

        def sql(self, text):
            seen.append(text)
            return pd.DataFrame({"low": [None], "high": [None]})

    monkeypatch.setattr(engine, "warehouse", Snowflake())
    monkeypatch.setattr(engine, "sql", lambda metrics, group_by: ["select 1"])
    assert engine.time_range("gross_adds") is None
    assert seen == ['select min("METRIC_TIME__DAY"), max("METRIC_TIME__DAY") from (select 1) q '
                    'where "GROSS_ADDS" is not null']


class ProtocolOnly:
    """An engine with exactly EngineAPI's members (12.5.2 item 7): the planner
    must plan with nothing else."""

    from metric_layer.engine import Capabilities as _Capabilities

    capabilities = _Capabilities()

    def __init__(self):
        from types import SimpleNamespace

        info = lambda label, grain: SimpleNamespace(label=label, base_grain=grain, needs_time=False,  # noqa: E731
                                                    one_of=None, time_note=None, predicted=False)
        self.metrics = {"gross_adds": info("Gross adds", "day"), "visits": info("Visits", "week")}
        self.time_dimensions = {"metric_time__day", "metric_time__week"}

    def check_metric(self, name):
        if name not in self.metrics:
            raise ProjectError(f"No metric named {name}.")

    def dimensions(self, metric):
        return ["brand__name", f"metric_time__{self.metrics[metric].base_grain}"]

    def entities(self, metric):
        return ["brand"]

    def row_entities(self, metric):
        return set()

    def entity_paths(self, metric):
        return {}

    def dimension_label(self, name):
        return name

    def check_dimension(self, name, metrics):
        base, _, grain = name.rpartition("__")
        if base == "metric_time":
            for metric in metrics:
                stored = self.metrics[metric].base_grain
                if ["day", "week", "month", "quarter", "year"].index(grain) < ["day", "week", "month", "quarter", "year"].index(stored):
                    raise ProjectError(f"{metric} is stored by {stored}.")

    def time_dimensions_of(self, metric):
        return {"metric_time": self.metrics[metric].base_grain}

    def is_time_column(self, name, metrics=()):
        return name.startswith("metric_time")

    def min_grain(self, metric):
        return self.metrics[metric].base_grain

    def template(self, name):
        return "{{ Dimension('%s') }}" % name

    def literal(self, value):
        return "'%s'" % value

    def compile(self, metrics, group_by=(), **options):
        raise AssertionError("the planner never compiles")

    def query(self, metrics, group_by=(), **options):
        raise AssertionError("the planner never queries")

    def shared_dimensions(self, metrics, mode="all"):
        return []


def test_the_planner_needs_only_the_engine_api():
    from metric_layer import planner
    from metric_layer.engine import EngineAPI

    fake = ProtocolOnly()
    assert isinstance(fake, EngineAPI)
    plan = planner.plan(fake, ["gross_adds", "visits"], ["metric_time__week"], start=date(2026, 12, 3),
                        end=date(2026, 12, 18), order_by=["-gross_adds"], limit=5)
    assert [p.metrics for p in plan.parts] == [("gross_adds",), ("visits",)]  # one base grain per request
    daily, weekly = plan.parts
    assert "{{ TimeDimension('metric_time', 'day') }} >= '2026-12-03'" in daily.where
    assert "{{ TimeDimension('metric_time', 'week') }} >= '2026-11-30'" in weekly.where  # the week holding 3 Dec
    assert plan.order_by == ("-gross_adds", "metric_time__week") and plan.limit == 5
    with pytest.raises(ProjectError, match="Can't order by spend: it isn't in this query."):
        planner.plan(fake, ["gross_adds"], ["brand__name"], order_by=["-spend"])
