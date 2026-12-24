"""Which periods a chart draws: whole ones, plus the one we are in so far.

One rule for every metric and every kind of chart (docs/dashboards.md, "The grain and
comparisons"; web/blocks/timechart.js). A period the dates cut short isn't drawn, since beside
whole ones its total reads as a fall: the footer says it was left out and the download keeps
it. ML_TODAY is Friday 18 Dec 2026.
"""

from __future__ import annotations

import pytest

from test_page import _download_csv, _rows, opened, settle, site  # noqa: F401 (fixtures)

pytestmark = pytest.mark.browser

# A chart's periods, what its axis writes under each one it names, and each series' points: "whole",
# "open" (the open marker) or "joined" (where the lighter line starts).
DRAWN = """async (selector) => {
  const echarts = await import("/assets/vendor/echarts.esm.min.js");
  const host = document.getElementById("ml").shadowRoot.querySelector(selector);
  const chart = echarts.getInstanceByDom(host) || echarts.getInstanceByDom(host.firstElementChild);
  const option = chart.getOption(), axis = option.xAxis[0];
  const kind = (d) => (d == null ? null : typeof d !== "object" ? "whole" : d.symbol === "none" ? "joined" : "open");
  return {
    periods: axis.data,
    labels: axis.data.filter((_, i) => axis.axisLabel.interval(i)).map((p) => axis.axisLabel.formatter(p)),
    series: Object.fromEntries(option.series.filter((s) => s.id && (s.data || []).length).map((s) => [s.id.replace("\\u0000", "~"), s.data.map(kind)])),
  };
}"""


def chart(o, site, address: str, block: str = ".b-line") -> dict:
    page = o.dashboard(site, address)
    page.wait_for_timeout(150)
    return {**page.evaluate(DRAWN, f"{block} .chart"), "said": page.locator(f"{block} .card-aside").all_inner_texts()}


def test_whole_months_and_this_one_so_far(site, opened):  # noqa: F811
    found = chart(opened(), site, "growth?dates=last_90_days&grain=month")
    assert found["periods"] == ["2026-10-01", "2026-11-01", "2026-12-01"]  # the dates start on 20 Sep
    assert found["labels"] == ["Oct", "Nov", "Dec so far"]
    assert found["series"] == {"gross_adds": ["whole", "whole", None], "gross_adds~partial": [None, "joined", "open"]}
    assert found["said"] == ["Open marker: Dec 2026 so far (18 of 31 days) · Sep 2026 (only 11 of 30 days) left out"]


def test_the_download_still_has_the_month_that_was_left_out(site, opened):  # noqa: F811
    page = opened().dashboard(site, "growth?dates=last_90_days&grain=month")
    rows = _rows(_download_csv(page, page.locator(".b-line"))[1])
    assert [row[:2] for row in rows[1:]] == [["2026-09-01", "11 of 30 days"], ["2026-10-01", ""], ["2026-11-01", ""], ["2026-12-01", "18 of 31 days"]]


def test_the_axis_always_names_the_period_we_are_in(site, opened):  # noqa: F811
    """With more weeks than labels, the labels count from this one, not from the first."""
    found = chart(opened(), site, "growth?dates=last_12_months&grain=week")
    assert len(found["periods"]) > 40 and len(found["labels"]) < 15
    assert found["labels"][-1] == "14 Dec so far"


def test_beside_a_forecast_so_far_and_where_it_is_heading(site, opened):  # noqa: F811
    found = chart(opened(), site, "growth?dates=last_90_days_and_next_14_days&grain=month")
    assert found["labels"] == ["Oct", "Nov", "Dec so far"]
    assert found["series"]["gross_adds~partial"] == [None, "joined", "open"]
    assert found["series"]["predicted_gross_adds"][-1] == "whole"  # December to its end


def test_dates_in_the_past_draw_whole_periods_and_no_forecast(site, opened):  # noqa: F811
    o = opened()
    found = chart(o, site, "growth?dates=between_2026-08-15_2026-11-15&grain=month")
    assert found["labels"] == ["Sep", "Oct"] and found["series"] == {"gross_adds": ["whole", "whole"]}
    assert found["said"] == ["Aug 2026 (only 17 of 31 days) and Nov 2026 (only 15 of 30 days) left out"]
    assert o.page.locator(".b-line .legend, .b-line .regions").count() == 0
    whole = chart(o, site, "growth?dates=previous_3_months&grain=month")
    assert whole["labels"] == ["Sep", "Oct", "Nov"] and whole["said"] == []


def test_a_range_inside_one_period_is_still_drawn(site, opened):  # noqa: F811
    found = chart(opened(), site, "growth?dates=between_2026-11-02_2026-11-28&grain=week")
    assert found["periods"][0] == "2026-11-02" and found["periods"][-1] == "2026-11-16"  # 23 – 29 Nov is cut
    alone = chart(opened(), site, "growth?dates=between_2026-11-03_2026-11-07&grain=week")
    assert alone["periods"] == ["2026-11-02"] and alone["series"]["gross_adds~partial"] == ["open"]
    assert alone["said"] == ["Open marker: week of 2 Nov (5 of 7 days)"]  # nothing else to draw: shown, and said


def test_columns_follow_the_same_rule(site, opened):  # noqa: F811
    found = chart(opened(), site, "channels?dates=last_90_days&grain=month", ".b-column")
    assert found["labels"] == ["Oct", "Nov", "Dec so far"]
    assert found["said"] == ["Lighter column: Dec 2026 so far (18 of 31 days) · Sep 2026 (only 11 of 30 days) left out"]
