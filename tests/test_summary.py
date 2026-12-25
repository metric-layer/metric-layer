"""The plain-language sentence for blocks and queries (contract Part 12, 12.2.10):
each row of its table, labels with acronyms, every condition form of D13 and
12.2.5, nested groups and the 300-character cap. Today is Friday 18 Dec 2026."""

from __future__ import annotations

from datetime import date
from types import SimpleNamespace

import pytest

from metric_layer import ranges, summary
from metric_layer.dashboards import parse_dashboard

TODAY = date(2026, 12, 18)
LABELS = {"gross_adds": "Gross adds", "predicted_gross_adds": "Predicted gross adds", "spend": "Spend", "cpa": "CPA",
          "nps": "NPS score"}
DIMENSIONS = {"brand__name": "Brand", "channel__group_name": "Channel group", "channel__name": "Channel",
              "brand": "Brand", "order__amount": "Order amount", "fact__date": "Signup date"}


@pytest.fixture
def engine():
    metrics = {name: SimpleNamespace(label=label, meta={}) for name, label in LABELS.items()}
    metrics["nps"] = SimpleNamespace(label="NPS score", meta={"sentence_label": "Net promoter score"})
    return SimpleNamespace(metrics=metrics, dimension_label=lambda name: DIMENSIONS.get(name, name))


def blocks(text: str):
    return parse_dashboard("version: 2\nblocks:\n" + text, "x", "dashboards/x.yml").blocks


def test_the_contract_rows(engine):
    line, combo, stat, table = blocks("""\
  - line: [gross_adds, predicted_gross_adds]
  - column: spend
    x: brand__name
    right: [cpa]
    sort: -spend
    limit: 10
  - stat: gross_adds
  - table: [gross_adds, spend, cpa]
    by: [channel__group_name, channel__name]
""")
    weeks = ranges.resolve("last_10_weeks", TODAY)
    assert summary.block_summary(engine, line, range=weeks, grain="week", compare=None, filters=None, where=None,
                                 as_of=None) == "Gross adds and predicted gross adds, weekly, last 10 weeks (12 Oct – 18 Dec)."
    months = ranges.resolve("last_3_months", TODAY)
    assert summary.block_summary(
        engine, combo, range=months, grain="day", compare=None,
        filters={"channel__group_name": ["Social", "Paid Search"]}, where=None, as_of=None,
    ) == ("Spend (columns) and CPA (line, right axis) by brand, last 3 months (1 Oct – 18 Dec), "
          "where channel group is Social or Paid Search, top 10 by spend.")
    days = ranges.resolve("last_90_days", TODAY)
    assert summary.block_summary(
        engine, stat, range=days, grain="day", compare=ranges.compare(days, "previous_period", TODAY), filters=None,
        where=None, as_of=None,
    ) == "Gross adds, last 90 days (20 Sep – 18 Dec), compared with the previous 90 days (22 Jun – 19 Sep)."
    assert summary.block_summary(
        engine, table, range=days, grain="day", compare=None,
        filters={"channel__group_name": {"op": "not_in", "values": ["Owned"], "blank": True}}, where=None, as_of=None,
    ) == ("Gross adds, spend and CPA by channel group and channel, last 90 days (20 Sep – 18 Dec), "
          "where channel group is all but Owned and isn't blank.")


def test_grains_time_dimensions_splits_as_of_and_labels(engine):
    split, other_time, bar, acronyms = blocks("""\
  - area: gross_adds
    by: brand__name
  - line: spend
    time: fact__date
  - bar: cpa
    by: brand__name
    sort: asc
    limit: 5
  - line: [cpa, nps, gross_adds]
""")
    month = ranges.resolve("this_month", TODAY)
    assert summary.block_summary(engine, split, range=month, grain="month", compare=None, filters=None, where=None,
                                 as_of=date(2026, 6, 30)) == \
        "Gross adds, grouped by brand, monthly, this month (1 – 18 Dec), as of 30 Jun 2026."
    assert summary.block_summary(engine, other_time, range=month, grain="week", compare=None, filters=None,
                                 where=None, as_of=None) == "Spend, weekly by signup date, this month (1 – 18 Dec)."
    assert summary.block_summary(engine, bar, range=month, grain="day", compare=None, filters=None, where=None,
                                 as_of=None) == "CPA by brand, this month (1 – 18 Dec), bottom 5 by CPA."
    assert summary.block_summary(engine, acronyms, range=month, grain="day", compare=None, filters=None, where=None,
                                 as_of=None) == "CPA, Net promoter score and gross adds, daily, this month (1 – 18 Dec)."
    year = ranges.compare(month, "previous_year", TODAY)
    assert summary.compare_text(year) == "the same days last year (1 – 18 Dec 2025)"
    assert summary.compare_text(ranges.compare(month, "previous_period", TODAY)) == "1 – 18 Nov"
    assert summary.range_text(ranges.resolve("between_2026-01-01_2026-03-31", TODAY)) == "1 Jan – 31 Mar 2026"
    assert summary.range_text(ranges.resolve("all", TODAY)) == "all dates"
    assert summary.GRAIN_WORDS["minute"] == "by minute"


@pytest.mark.parametrize(
    "condition, words",
    [
        (["Social"], "channel group is Social"),
        (["Social", "Paid Search"], "channel group is Social or Paid Search"),
        (["A", "B", "C"], "channel group is A, B or C"),
        (["A", "B", "C", "D", "E"], "channel group is one of 5 values"),
        ("Social", "channel group is Social"),
        ({"op": "in", "values": ["Social"], "blank": True}, "channel group is Social or blank"),
        ({"op": "not_in", "values": ["Aurora"]}, "channel group isn't Aurora"),
        ({"op": "not_in", "values": ["Owned", "Display"]}, "channel group is all but Owned and Display"),
        ({"op": "not_in", "values": ["Owned"], "blank": True}, "channel group is all but Owned and isn't blank"),
        ({"op": "is_null"}, "channel group is blank"),
        ({"op": "is_not_null"}, "channel group isn't blank"),
        ({"op": ">=", "values": [100]}, "channel group is at least 100"),
        ({"op": "<=", "values": [100]}, "channel group is at most 100"),
        ({"op": ">", "values": [2.5]}, "channel group is more than 2.5"),
        ({"op": "<", "values": [1000]}, "channel group is less than 1,000"),
        ({"op": "between", "values": [100, 500]}, "channel group is between 100 and 500"),
        ({"op": "between", "values": [100, None]}, "channel group is at least 100"),
        ({"op": "between", "values": [None, 500]}, "channel group is at most 500"),
    ],
)
def test_conditions(engine, condition, words):
    assert summary.conditions_text(engine, {"channel__group_name": condition}, None) == words


def test_trees_metric_conditions_segments_and_the_cap(engine):
    where = {"any": [
        {"dimension": "brand", "op": "in", "values": ["Aurora"]},
        {"all": [{"dimension": "channel__name", "op": "is_null"},
                 {"any": [{"dimension": "order__amount", "op": ">=", "values": [250]},
                          {"dimension": "order__amount", "op": "<", "values": [10]}]}]},
    ]}
    assert summary.conditions_text(engine, None, where) == (
        "either brand is Aurora or both channel is blank and (order amount is at least 250 or order amount is less than 10)")
    tops = {"all": [{"metric": "gross_adds", "by": "brand", "op": ">=", "values": [45000]},
                    {"metric": "spend", "by": "brand", "op": "top", "values": [10]},
                    {"segment": 5, "label": "Big brands"}]}
    assert summary.conditions_text(engine, {"brand__name": ["Aurora"]}, tops) == (
        "brand is Aurora, and brands with gross adds of at least 45,000, and top 10 brands by spend, and Big brands")
    assert summary.conditions_text(engine, {"brand__name": [], "channel__name": ""}, None) == ""
    [stat] = blocks("  - stat: gross_adds\n")
    many = {f"channel__group_name": [f"Value number {i} with a long name" for i in range(3)],
            "brand__name": {"op": "not_in", "values": ["A really long brand name"] * 3},
            "channel__name": {"op": "in", "values": ["Another long channel name", "And one more"], "blank": True}}
    deep = {"any": [{"dimension": "order__amount", "op": ">=", "values": [i]} for i in range(6)]}
    text = summary.block_summary(engine, stat, range=ranges.resolve("last_30_days", TODAY), grain=None, compare=None,
                                 filters=many, where=deep, as_of=None)
    assert text == "Gross adds, last 30 days (19 Nov – 18 Dec), where 9 conditions hold."
    assert len(text) <= summary.MAX_LENGTH


def test_query_summary_and_footnotes(engine):
    days = ranges.resolve("last_90_days", TODAY)
    assert summary.query_summary(engine, ["spend", "gross_adds"], ["brand__name"], grain=None, range=days,
                                 filters=None, where=None, order_by=["-spend"], limit=3) == \
        "Spend and gross adds by brand, last 90 days (20 Sep – 18 Dec), top 3 by spend."
    assert summary.query_summary(engine, ["gross_adds"], ["metric_time__week"], grain="week",
                                 range=ranges.resolve("last_10_weeks", TODAY), filters={"brand__name": ["Aurora"]},
                                 where=None) == "Gross adds, weekly, last 10 weeks (12 Oct – 18 Dec), where brand is Aurora."
    [note] = blocks("  - footnote: Just words.\n")
    assert summary.block_summary(engine, note, range=None, grain=None, compare=None, filters=None, where=None,
                                 as_of=None) == ""
