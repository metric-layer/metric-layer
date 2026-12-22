"""Order by (contract Part 12, 12.2.6): result columns only, refused before
MetricFlow sees anything else; blanks last in both directions; ties broken by the
other group-by columns; a plan of several requests sorted in Python the same way
as one request's SQL; `ml query --order`."""

from __future__ import annotations

import argparse
import json
from datetime import date

import pandas as pd
import pytest

from metric_layer import query_command
from metric_layer.project import ProjectError
from metric_layer.workspace import Workspace


@pytest.fixture(scope="module")
def engine(project):
    ws = Workspace.for_project(project)
    yield ws.engine()
    ws.close()


def test_the_top_three_by_spend(engine, project, raw):
    frame = engine.query(["spend", "gross_adds"], ["brand__name"], start=date(2026, 9, 20), end=date(2026, 12, 18),
                         order_by=["-spend"], limit=3)
    truth = raw(project.warehouse, "select brand_name, sum(ad_spend) from main.fct_marketing "
                                   "where date between '2026-09-20' and '2026-12-18' group by 1 order by 2 desc limit 3")
    assert list(frame["brand__name"]) == [name for name, _ in truth]
    assert [round(v) for v in frame["spend"]] == [round(float(v)) for _, v in truth]
    sql = engine.compile(["spend", "gross_adds"], ["brand__name"], order_by=["-spend"], limit=3)
    assert sql.endswith("order by spend desc nulls last, brand__name asc nulls last\nlimit 3")


def test_descending_by_a_dimension_and_ties(engine):
    names = list(engine.query(["gross_adds"], ["brand__name"], order_by=["-brand__name"])["brand__name"])
    assert names == sorted(names, reverse=True)
    # channel_count ties (one channel in most groups): the group name breaks them, ascending
    groups = engine.query(["channel_count"], ["channel__group_name"], order_by=["-channel_count"])
    assert list(groups["channel__group_name"]) == ["Social", "Paid Search", "Affiliate", "Display", "Owned"]
    again = engine.query(["channel_count"], ["channel__group_name"], order_by=["-channel_count"])
    assert list(again["channel__group_name"]) == list(groups["channel__group_name"])  # the same rows every time


def test_a_column_not_in_the_query_is_refused_before_metricflow(engine):
    with pytest.raises(ProjectError) as found:
        engine.query(["gross_adds"], ["metric_time__week", "brand__name"], order_by=["-spend"])
    assert str(found.value) == ("Can't order by spend: it isn't in this query. "
                                "Order by one of: metric_time__week, brand__name, gross_adds.")
    for bad in ("", "-", "nope"):
        with pytest.raises(ProjectError, match="Can't order by"):
            engine.query(["gross_adds"], ["brand__name"], order_by=[bad])


def test_blanks_go_last_in_both_directions(engine):
    """The predicted metric has no value before its held-out days (5 Dec): those
    days come last whether the order is ascending or descending."""
    options = dict(start=date(2026, 12, 1), end=date(2026, 12, 10))
    for order in (["predicted_gross_adds"], ["-predicted_gross_adds"]):
        frame = engine.query(["gross_adds", "predicted_gross_adds"], ["metric_time__day"], order_by=order, **options)
        values = list(frame["predicted_gross_adds"])
        present = [v for v in values if pd.notna(v)]
        assert len(present) == 6 and all(pd.isna(v) for v in values[len(present):]), (order, values)
        assert present == sorted(present, reverse=order[0].startswith("-"))
        blank_days = [str(d)[:10] for d in frame["metric_time__day"][len(present):]]
        assert blank_days == ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04"]  # ties: by the day, ascending


def test_a_plan_of_several_requests_sorts_like_one(weekly_project):
    """A daily and a weekly metric are two requests, joined, then sorted in
    Python with the same rules as one request's SQL."""
    ws = Workspace.for_project(weekly_project)
    try:
        engine = ws.engine()
        weekly = next(n for n, m in engine.metrics.items() if m.base_grain == "week")
        joined = engine.query(["gross_adds", weekly], ["metric_time__week"], order_by=["-gross_adds"], limit=4)
        alone = engine.query(["gross_adds"], ["metric_time__week"], order_by=["-gross_adds"], limit=4)
        assert list(joined["metric_time__week"]) == list(alone["metric_time__week"])
        assert list(joined["gross_adds"]) == list(alone["gross_adds"])
        by_weekly = engine.query(["gross_adds", weekly], ["metric_time__week"], order_by=[weekly])
        values = list(by_weekly[weekly])
        present = [v for v in values if pd.notna(v)]
        assert present == sorted(present) and all(pd.isna(v) for v in values[len(present):])
    finally:
        ws.close()


def test_ml_query_order(project, monkeypatch, capsys):
    monkeypatch.chdir(project.root)
    args = argparse.Namespace(metrics=["spend", "gross_adds"], by=["brand__name"], grain=None, dates="last_90_days",
                              last=None, as_of=None, filter=None, limit=3, sql=False, format="csv", target=None,
                              where=None, output=None, order=["-spend"], plan=False)
    query_command.run(args)
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "brand__name,spend,gross_adds" and len(lines) == 4
    spends = [float(line.split(",")[1]) for line in lines[1:]]
    assert spends == sorted(spends, reverse=True)
    args.order, args.format = ["-spend,brand__name"], "json"  # comma-separated works too
    query_command.run(args)
    data = json.loads(capsys.readouterr().out)
    assert [row["spend"] for row in data["rows"]] == spends
    assert data["summary"] == ("Spend and gross adds by brand, last 90 days (20 Sep – 18 Dec), top 3 by spend.")
    args.order = ["-revenue"]
    with pytest.raises(ProjectError, match="Can't order by revenue: it isn't in this query"):
        query_command.run(args)
