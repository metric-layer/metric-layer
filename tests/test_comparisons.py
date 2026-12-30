"""Comparisons on charts and in tables (contract Part 11, D12; track PD1).

- Every row of 2.4.3's table at day, week and month grain, with both comparisons:
  the comparison range, each period paired with its partner (counted here, not with
  ranges.buckets) and the partner's value and change checked against the raw table;
  open ranges say why they have none.
- Month-end clamping (this_month on 31 Mar 2027: 29 to 31 Mar have no partner) and
  a leap year; partial flags on both sides; `compare: page` following the page.
- Predicted series never get a comparison (2.4.2 rule 12); a predicted bar or table
  column compares with the actual metric only when the file names a comparison.
- The refusals, each on its line; small multiples (P7's `split`, stood in for here)
  with a comparison in each panel; a percent metric's change in points; bars and
  tables, totals from the engine; the Show SQL view.
- Hours and fiscal periods, paired by ranges.buckets with the settings' now and
  calendar, on a stand-in engine that answers the compare query (an hour across a
  clock change, fiscal quarters of a year from February).

long_project is the template with 900 days of sample data ending 31 Mar 2027, so every
comparison of the table has data, and a percent metric, spend_share. Requests pass
asOf: "today" is the table's Friday 18 Dec 2026 unless a row says otherwise.
"""

from __future__ import annotations

import shutil
from dataclasses import replace
from datetime import date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import duckdb
import pandas as pd
import pytest

from metric_layer import comparisons, dashboard_api, dashboards, ranges
from metric_layer.build import build
from metric_layer.calendar import Calendar
from metric_layer.dashboards import Registered, min_version, parse_dashboard
from metric_layer.files import FileError
from metric_layer.project import load_project
from metric_layer.scaffold import create_project
from metric_layer.workspace import Workspace

FIXTURES = Path(__file__).parent / "fixtures" / "pd1" / "compare"
TODAY = date(2026, 12, 18)
LAST = date(2027, 3, 31)  # the long project's sample data ends here
DAY = timedelta(days=1)
OPEN = "Comparing needs a range with a start and an end."

SPEND_SHARE = """\
      - name: spend_share
        label: Spend share of billings
        type: ratio
        numerator: spend
        denominator: gross_billings
        config: {meta: {format: percent}}
"""


# ---- the project and the raw numbers ------------------------------------------------------------


def _replace_once(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert text.count(old) == 1, f"{path.name} changed: this fixture can't find {old!r}"
    path.write_text(text.replace(old, new), encoding="utf-8", newline="\n")


def _long(root: Path, calendar: str | None = None):
    """The template with 900 days of sample data up to 31 Mar 2027 and spend_share (a
    percent), with the comparison dashboard; `calendar` is ml.yml's calendar section."""
    create_project(root)
    _replace_once(root / "pipeline" / "models" / "fct_marketing.sql", "generate_series(800)", "generate_series(900)")
    _replace_once(root / "pipeline" / "models" / "metrics.yml",
                  "        expr: gross_billings\n        config: {meta: {format: currency}}\n",
                  "        expr: gross_billings\n        config: {meta: {format: currency}}\n" + SPEND_SHARE)
    if calendar:
        with (root / "ml.yml").open("a", encoding="utf-8", newline="\n") as file:
            file.write(calendar)
    shutil.copy(FIXTURES / "pd1_compare.yml", root / "dashboards" / "pd1_compare.yml")
    loaded = load_project(root)
    lines: list[str] = []
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("ML_TODAY", LAST.isoformat())  # the sample data ends on the build's today
        build(loaded, say=lines.append)
    assert not any("✗" in line for line in lines) and any("dashboards valid" in line for line in lines), lines
    return loaded


@pytest.fixture(scope="module")
def long_project(tmp_path_factory):
    """The long sample, built once for this file."""
    return _long(tmp_path_factory.mktemp("projects") / "long")


@pytest.fixture(scope="module")
def raw_days(long_project) -> pd.DataFrame:
    """The sample's raw rows, summed by day, brand and channel group (read before any
    workspace opens the file)."""
    with duckdb.connect(str(long_project.warehouse), read_only=True) as connection:
        frame = connection.execute(
            "select date, brand_name, group_name, sum(gross_adds) as gross_adds, sum(ad_spend) as spend, "
            "sum(gross_billings) as billings from main.fct_marketing group by 1, 2, 3").df()
    frame["date"] = pd.to_datetime(frame["date"]).dt.date
    return frame


@pytest.fixture(scope="module")
def ws(long_project, raw_days):
    workspace = Workspace.for_project(long_project)
    yield workspace
    workspace.close()


def raw(frame: pd.DataFrame, first: date, last: date, column: str = "gross_adds", **where) -> float | int | None:
    """A sum over days first..last (or spend ÷ billings for spend_share), from the raw
    rows; None when no day of it has data."""
    inside = frame[(frame["date"] >= first) & (frame["date"] <= last)]
    for name, value in where.items():
        inside = inside[inside[name] == value]
    if not len(inside):
        return None
    if column == "spend_share":
        return float(inside["spend"].sum()) / float(inside["billings"].sum())
    return int(inside[column].sum())


def periods(start: date, end: date, grain: str) -> list[tuple[date, date, date, int]]:
    """The grain's periods over start..end, counted here rather than by ranges.buckets:
    (the period's first day, the first and last day of it inside, its length in days)."""
    found, day = [], start
    while day <= end:
        if grain == "day":
            first, following = day, day + DAY
        elif grain == "week":
            first = day - timedelta(days=day.weekday())
            following = first + timedelta(days=7)
        else:
            first = day.replace(day=1)
            following = (first + timedelta(days=32)).replace(day=1)
        found.append((first, max(first, start), min(following - DAY, end), (following - first).days))
        day = following
    return found


def change(current, previous, percent: bool = False) -> float | None:
    """2.4.3's change, written out: points for percent metrics, empty without a previous value."""
    if percent:
        return None if current is None or previous is None else round(float(current) - float(previous), 6)
    if current is None or previous in (None, 0):
        return None
    return round((float(current) - float(previous)) / abs(float(previous)), 6)


def flags(found: dict) -> dict:
    """Partial flags without a false toDate (ranges.Bucket.payload may say it or not)."""
    return {period: {k: v for k, v in each.items() if not (k == "toDate" and v is False)}
            for period, each in found.items()}


def ask(ws, index: int, **request) -> dict:
    request.setdefault("asOf", TODAY.isoformat())
    return dashboard_api.block(ws, "pd1_compare", index, request)


def keys(result: dict) -> list[str]:
    return [s["key"] for s in result["series"]]


def compares(result: dict) -> int:
    return sum(q["purpose"] == "compare" for q in result["queries"])


# ---- every row of 2.4.3's table -----------------------------------------------------------------

# (phrase, today, the range, previous_period, previous_year), as 2.4.3's table writes them.
TABLE = [
    ("last_30_days", TODAY, ("2026-11-19", "2026-12-18"), ("2026-10-20", "2026-11-18"), ("2025-11-20", "2025-12-19")),
    ("last_10_weeks", TODAY, ("2026-10-12", "2026-12-18"), ("2026-08-03", "2026-10-09"), ("2025-10-13", "2025-12-19")),
    ("previous_month", TODAY, ("2026-11-01", "2026-11-30"), ("2026-10-01", "2026-10-31"), ("2025-11-01", "2025-11-30")),
    ("previous_3_months", TODAY, ("2026-09-01", "2026-11-30"), ("2026-06-01", "2026-08-31"),
     ("2025-09-01", "2025-11-30")),
    ("this_month", TODAY, ("2026-12-01", "2026-12-18"), ("2026-11-01", "2026-11-18"), ("2025-12-01", "2025-12-18")),
    ("this_month", LAST, ("2027-03-01", "2027-03-31"), ("2027-02-01", "2027-02-28"), ("2026-03-01", "2026-03-31")),
    ("this_quarter", TODAY, ("2026-10-01", "2026-12-18"), ("2026-07-01", "2026-09-18"), ("2025-10-01", "2025-12-18")),
    ("year_to_date", TODAY, ("2026-01-01", "2026-12-18"), ("2025-01-01", "2025-12-18"), ("2025-01-01", "2025-12-18")),
    ("last_12_months", TODAY, ("2026-01-01", "2026-12-18"), ("2025-01-01", "2025-12-18"), ("2025-01-01", "2025-12-18")),
    ("between_2026-01-01_2026-03-31", TODAY, ("2026-01-01", "2026-03-31"), ("2025-10-03", "2025-12-31"),
     ("2025-01-01", "2025-03-31")),
    ("on_2026-12-10", TODAY, ("2026-12-10", "2026-12-10"), ("2026-12-09", "2026-12-09"), ("2025-12-11", "2025-12-11")),
    ("today", TODAY, ("2026-12-18", "2026-12-18"), ("2026-12-17", "2026-12-17"), ("2025-12-19", "2025-12-19")),
    ("yesterday", TODAY, ("2026-12-17", "2026-12-17"), ("2026-12-16", "2026-12-16"), ("2025-12-18", "2025-12-18")),
]


@pytest.mark.parametrize("grain", ["day", "week", "month"])
@pytest.mark.parametrize("how", ["previous_period", "previous_year"])
@pytest.mark.parametrize("phrase, today, shown, period, year", TABLE,
                         ids=[f"{row[0]}@{row[1].isoformat()}" for row in TABLE])
def test_every_row_of_the_comparison_table(ws, raw_days, phrase, today, shown, period, year, how, grain):
    result = ask(ws, 0, dates=phrase, grain=grain, compare=how, asOf=today.isoformat())
    start, end = (date.fromisoformat(d) for d in (period if how == "previous_period" else year))
    assert result["compare"]["how"] == how
    assert result["compare"]["range"] == {"start": start.isoformat(), "end": end.isoformat()}
    assert keys(result) == ["gross_adds", "gross_adds@previous"] and compares(result) == 1
    mine = periods(*(date.fromisoformat(d) for d in shown), grain)
    theirs = periods(start, end, grain)
    rows = {row["period"]: row for row in result["rows"]}
    assert sorted(rows) == [p[0].isoformat() for p in mine]  # one row for each period of the range
    expected = {}
    for index, (first, inside, last, _) in enumerate(mine):
        row = rows[first.isoformat()]
        assert row["gross_adds"] == raw(raw_days, inside, last)
        if index >= len(theirs):  # a period with no partner has no comparison
            assert "@previous" not in row and row["gross_adds@previous"] is None and row["gross_adds@change"] is None
            continue
        partner, partner_inside, partner_last, size = theirs[index]
        previous = raw(raw_days, partner_inside, partner_last)
        assert previous is not None  # the long project has data for every comparison of the table
        assert row["@previous"] == partner.isoformat()
        assert row["gross_adds@previous"] == previous
        assert row["gross_adds@change"] == change(row["gross_adds"], previous)
        days = (partner_last - partner_inside).days + 1
        holds_today = partner <= today < partner + timedelta(days=size)  # the week of 14 Dec, for yesterday
        if days < size or holds_today:
            expected[partner.isoformat()] = {"days": days, "of": size, **({"toDate": True} if holds_today else {})}
    assert flags(result["compare"]["partial"]) == expected
    assert OPEN not in result["notes"]


@pytest.mark.parametrize("phrase", ["before_2026-12-01", "after_2026-12-01", "all"])
def test_an_open_range_says_why_it_has_no_comparison(ws, phrase):
    result = ask(ws, 0, dates=phrase, grain="month", compare="previous_period")
    assert result["notes"] == [OPEN]
    assert "compare" not in result and keys(result) == ["gross_adds"] and compares(result) == 0
    assert not any(key.startswith("@") or "@" in key for row in result["rows"] for key in row)


def test_labels_say_what_is_compared(ws):
    weeks = ask(ws, 0, dates="last_10_weeks", grain="week")
    assert weeks["compare"]["label"] == "vs previous 10 weeks"
    assert weeks["series"][1] == {"key": "gross_adds@previous", "metric": "gross_adds", "of": "gross_adds",
                                  "compare": True, "label": "Gross adds · previous 10 weeks", "predicted": False,
                                  "axis": "left", "type": "line", "stack": False, "changeKind": "ratio"}
    month = ask(ws, 0, dates="this_month", grain="day")
    assert month["compare"]["label"] == "vs 1 – 18 Nov" and month["series"][1]["label"] == "Gross adds · 1 – 18 Nov"
    year = ask(ws, 0, dates="this_month", grain="day", compare="previous_year")
    assert year["series"][1]["label"] == "Gross adds · the same days last year"


# ---- month ends, leap years, partial periods -------------------------------------------------------


def test_month_end_clamping_leaves_the_last_days_without_a_partner(ws, raw_days):
    """this_month on Wednesday 31 Mar 2027 compares 1 – 28 Feb: 29 to 31 Mar have none (D12.3)."""
    result = ask(ws, 0, dates="this_month", grain="day", asOf=LAST.isoformat())
    rows = result["rows"]
    assert [row["period"] for row in rows] == [f"2027-03-{d:02d}" for d in range(1, 32)]
    assert [row.get("@previous") for row in rows] == [f"2027-02-{d:02d}" for d in range(1, 29)] + [None] * 3
    assert [row["gross_adds@previous"] is None for row in rows] == [False] * 28 + [True] * 3
    assert rows[27]["gross_adds@previous"] == raw(raw_days, date(2027, 2, 28), date(2027, 2, 28))
    assert result["compare"] == {"how": "previous_period", "label": "vs 1 – 28 Feb",
                                 "range": {"start": "2027-02-01", "end": "2027-02-28"}, "partial": {}}
    assert "@previous" not in rows[30] and rows[30]["partial" if False else "gross_adds"] is not None
    # by week the fifth week of March (29 – 31 Mar) has no partner; by month, March meets February
    weeks = ask(ws, 0, dates="this_month", grain="week", asOf=LAST.isoformat())
    assert [row.get("@previous") for row in weeks["rows"]] == ["2027-02-01", "2027-02-08", "2027-02-15", "2027-02-22", None]
    month = ask(ws, 0, dates="this_month", grain="month", asOf=LAST.isoformat())
    assert [(row["period"], row["@previous"]) for row in month["rows"]] == [("2027-03-01", "2027-02-01")]


def test_a_leap_day_has_no_partner_and_periods_without_data_still_show_the_comparison(ws, raw_days):
    """February 2028 against February 2027 (12 months back, clamped): 29 Feb 2028 has no
    partner. The range is past the data, so its rows hold only the comparison."""
    result = ask(ws, 0, dates="between_2028-02-01_2028-02-29", grain="day", compare="previous_year")
    assert result["compare"]["range"] == {"start": "2027-02-01", "end": "2027-02-28"}
    rows = result["rows"]
    assert [row["period"] for row in rows] == [f"2028-02-{d:02d}" for d in range(1, 29)]
    assert all(row["gross_adds"] is None and row["gross_adds@change"] is None for row in rows)
    assert [row["gross_adds@previous"] for row in rows] == [
        raw(raw_days, day, day) for day in (date(2027, 2, d) for d in range(1, 29))]
    assert result["rowCount"] == 28


def test_partial_flags_on_both_sides(ws):
    weeks = ask(ws, 0, dates="last_10_weeks", grain="week")
    assert flags(weeks["partial"]) == {"2026-12-14": {"days": 5, "of": 7, "toDate": True}}
    assert flags(weeks["compare"]["partial"]) == {"2026-10-05": {"days": 5, "of": 7}}
    assert weeks["rows"][-1]["period"] == "2026-12-14" and weeks["rows"][-1]["@previous"] == "2026-10-05"
    months = ask(ws, 0, dates="last_30_days", grain="month")
    assert flags(months["partial"]) == {"2026-11-01": {"days": 12, "of": 30},
                                        "2026-12-01": {"days": 18, "of": 31, "toDate": True}}
    assert flags(months["compare"]["partial"]) == {"2026-10-01": {"days": 12, "of": 31},
                                                   "2026-11-01": {"days": 18, "of": 30}}
    assert [(row["period"], row["@previous"]) for row in months["rows"]] == [("2026-11-01", "2026-10-01"),
                                                                            ("2026-12-01", "2026-11-01")]


def test_compare_page_follows_the_page_and_a_blocks_own_stays(ws):
    page = ask(ws, 0)  # the file's own compare: previous_period
    assert page["compare"]["how"] == "previous_period"
    off = ask(ws, 0, compare="none")
    assert "compare" not in off and keys(off) == ["gross_adds"] and compares(off) == 0
    assert not any("@" in key for row in off["rows"] for key in row)
    assert ask(ws, 0, compare="previous_year")["compare"]["how"] == "previous_year"
    own = ask(ws, 2, compare="none")  # compare: previous_year on the block
    assert own["compare"]["how"] == "previous_year" and keys(own) == ["gross_adds", "gross_adds@previous"]
    plain = ask(ws, 7, compare="previous_year")  # no compare: on the block: as before
    assert "compare" not in plain and keys(plain) == ["gross_adds"] and compares(plain) == 0


def test_the_comparison_query_is_in_show_sql(ws):
    queries = dashboard_api.block_sql(ws, "pd1_compare", 0, {"dates": "previous_month", "grain": "week",
                                                             "asOf": TODAY.isoformat()})["queries"]
    found = [q for q in queries if q["purpose"] == "compare"]
    assert len(found) == 1 and found[0]["request"]["start"] == "2026-10-01" and found[0]["request"]["end"] == "2026-10-31"
    assert "2026-10-31" in found[0]["sql"]


# ---- other blocks ----------------------------------------------------------------------------------


def test_a_percent_metrics_change_is_in_points(ws, raw_days):
    result = ask(ws, 1, dates="previous_3_months", grain="month")
    assert keys(result) == ["gross_adds", "spend_share", "gross_adds@previous", "spend_share@previous"]
    assert [s.get("changeKind") for s in result["series"][2:]] == ["ratio", "points"]
    for row, (first, last), (before, until) in zip(
            result["rows"], [("2026-09-01", "2026-09-30"), ("2026-10-01", "2026-10-31"), ("2026-11-01", "2026-11-30")],
            [("2026-06-01", "2026-06-30"), ("2026-07-01", "2026-07-31"), ("2026-08-01", "2026-08-31")]):
        now = raw(raw_days, date.fromisoformat(first), date.fromisoformat(last), "spend_share")
        previous = raw(raw_days, date.fromisoformat(before), date.fromisoformat(until), "spend_share")
        assert row["spend_share"] == pytest.approx(now) and row["spend_share@previous"] == pytest.approx(previous)
        assert row["spend_share@change"] == change(row["spend_share"], row["spend_share@previous"], percent=True)
        assert abs(row["spend_share@change"]) < 1  # a difference of shares, not a ratio of them


def test_a_chart_along_a_dimension_compares_value_by_value(ws, raw_days):
    result = ask(ws, 3, dates="previous_month")
    assert result["compare"] == {"how": "previous_period", "label": "vs 1 – 31 Oct",
                                 "range": {"start": "2026-10-01", "end": "2026-10-31"}}
    assert keys(result) == ["gross_adds", "gross_adds@previous"]
    for row in result["rows"]:
        previous = raw(raw_days, date(2026, 10, 1), date(2026, 10, 31), group_name=row["x"])
        assert row["gross_adds@previous"] == previous and "@previous" not in row
        assert row["gross_adds@change"] == change(row["gross_adds"], previous)


def test_a_bar_has_each_rows_previous_value_and_change(ws, raw_days):
    result = ask(ws, 4, dates="last_30_days")
    assert result["compare"] == {"how": "previous_period", "label": "vs previous 30 days",
                                 "range": {"start": "2026-10-20", "end": "2026-11-18"}, "changeKind": "ratio"}
    assert len(result["rows"]) == 5 and compares(result) == 1
    for row in result["rows"]:
        previous = raw(raw_days, date(2026, 10, 20), date(2026, 11, 18), group_name=row["channel__group_name"])
        assert row["previous"] == previous and row["change"] == change(row["gross_adds"], previous)
    assert "previous" not in ask(ws, 4, dates="last_30_days", compare="none")["rows"][0]


def test_a_table_column_shows_the_change_in_rows_and_the_total(ws, raw_days):
    result = ask(ws, 5, dates="previous_month")
    columns = {c["key"]: c for c in result["columns"]}
    assert columns["gross_adds"]["kind"] == "change" and columns["gross_adds"]["label"] == "Gross adds"
    assert columns["gross_adds"]["compare"] == {"how": "previous_period", "label": "vs 1 – 31 Oct",
                                                "range": {"start": "2026-10-01", "end": "2026-10-31"},
                                                "changeKind": "ratio"}
    assert columns["spend"]["kind"] == "metric" and "compare" not in columns["spend"]
    assert columns["spend_share"]["kind"] == "change" and columns["spend_share"]["label"] == "Spend share"
    assert columns["spend_share"]["compare"]["how"] == "previous_year"  # its own
    assert columns["spend_share"]["compare"]["changeKind"] == "points"
    assert compares(result) == 4  # each comparison: its rows and its total
    for row in result["rows"]:
        brand = row["brand__name"]
        previous = raw(raw_days, date(2026, 10, 1), date(2026, 10, 31), brand_name=brand)
        assert row["gross_adds@previous"] == previous
        assert row["gross_adds@change"] == change(row["gross_adds"], previous)
        share = raw(raw_days, date(2025, 11, 1), date(2025, 11, 30), "spend_share", brand_name=brand)
        assert row["spend_share@previous"] == pytest.approx(share)
        assert row["spend_share@change"] == change(row["spend_share"], row["spend_share@previous"], percent=True)
        assert "spend@previous" not in row
    totals = result["totals"]
    assert totals["gross_adds@previous"] == raw(raw_days, date(2026, 10, 1), date(2026, 10, 31))
    assert totals["gross_adds@change"] == change(totals["gross_adds"], totals["gross_adds@previous"])
    # the total of a ratio comes from the engine: spend ÷ billings over everything, not a sum of rows
    assert totals["spend_share@previous"] == pytest.approx(raw(raw_days, date(2025, 11, 1), date(2025, 11, 30), "spend_share"))
    # with the page's comparison off, the page's column is a plain metric again; the other keeps its own
    off = {c["key"]: c for c in ask(ws, 5, dates="previous_month", compare="none")["columns"]}
    assert off["gross_adds"]["kind"] == "metric" and off["gross_adds"]["compare"] is None
    assert off["spend_share"]["kind"] == "change"


def test_a_table_without_by_compares_its_one_row(ws, raw_days):
    result = ask(ws, 6, dates="previous_month")
    [row] = result["rows"]
    assert row["gross_adds@previous"] == raw(raw_days, date(2026, 10, 1), date(2026, 10, 31))
    assert row["gross_adds@change"] == change(row["gross_adds"], row["gross_adds@previous"])
    assert result["totals"] is None and result["columns"][0]["kind"] == "change"


def test_describe_shows_each_blocks_compare(ws):
    blocks = dashboard_api.describe(ws, "pd1_compare")["blocks"]
    assert [b.get("extra") for b in blocks[:5]] == [{"compare": "page"}, {"compare": "page"},
                                                    {"compare": "previous_year"}, {"compare": "page"},
                                                    {"compare": "page"}]
    assert blocks[5]["columns"][0]["compare"] == "page" and blocks[5]["columns"][0]["label"] == "Gross adds"


# ---- predicted metrics (2.4.2 rule 12) -------------------------------------------------------------

PREDICTED = """\
version: 2
compare: previous_period
blocks:
  - line: [gross_adds, predicted_gross_adds]
    compare: page
  - bar: predicted_gross_adds
    by: brand__name
    compare: page
  - bar: predicted_gross_adds
    by: brand__name
    compare: previous_period
  - table:
      - {metric: predicted_gross_adds, compare: page}
    by: brand__name
  - table:
      - {metric: predicted_gross_adds, compare: previous_period, label: Next 14 days}
    by: brand__name
  - line: predicted_gross_adds
    compare: previous_period
"""


def test_predicted_series_never_get_a_comparison(project):
    ws = Workspace.for_project(project)  # the template: a forecast of 14 days after 18 Dec 2026
    try:
        dashboard = parse_dashboard(PREDICTED, "predicted", "dashboards/predicted.yml")

        def run(index: int, **request) -> dict:
            return dashboard_api.run_block(ws, dashboard, dashboard.blocks[index], {"dates": "last_30_days_and_next_14_days", **request},
                                           index)

        line = run(0)
        assert keys(line) == ["gross_adds", "predicted_gross_adds", "gross_adds@previous"]
        assert not any(key.startswith("predicted_gross_adds@") for row in line["rows"] for key in row)
        assert compares(line) == 1
        # a line of a prediction alone has nothing to compare, even when the file asks
        alone = run(5)
        assert keys(alone) == ["predicted_gross_adds"] and "compare" not in alone and compares(alone) == 0
        # a predicted bar or column: off with compare: page, the actual metric when the file names one
        for index in (1, 3):
            found = run(index)
            assert "compare" not in found and compares(found) == 0
            assert not any("previous" in key for row in found["rows"] for key in row)
        engine = ws.engine()
        expected = engine.query(["gross_adds"], ["brand__name"], start=date(2026, 12, 5), end=date(2026, 12, 18))
        actual = {r["brand__name"]: int(r["gross_adds"]) for _, r in expected.iterrows()}
        bar = run(2)
        assert bar["compare"]["label"] == "vs actual 5 – 18 Dec"
        assert bar["compare"]["range"] == {"start": "2026-12-05", "end": "2026-12-18"}  # the 14 days before tomorrow
        assert {row["brand__name"]: row["previous"] for row in bar["rows"]} == actual
        table = run(4)
        column = next(c for c in table["columns"] if c["key"] == "predicted_gross_adds")
        assert column["kind"] == "change" and column["compare"]["label"] == "vs actual 5 – 18 Dec"
        assert {row["brand__name"]: row["predicted_gross_adds@previous"] for row in table["rows"]} == actual
        assert table["totals"]["predicted_gross_adds@previous"] == sum(actual.values())
    finally:
        ws.close()


# ---- the format: version 2, the refusals with their lines --------------------------------------


def parse(text: str):
    return parse_dashboard(text, "x", "dashboards/x.yml")


def test_compare_needs_version_2_and_defaults_to_none():
    line = parse("version: 2\nblocks:\n  - line: gross_adds\n    compare: page\n  - line: spend\n")
    assert line.blocks[0].extra == {"compare": "page"} and not line.blocks[1].extra and min_version(line) == 2
    table = parse("version: 2\nblocks:\n  - table: [spend, {metric: gross_adds, compare: previous_year}]\n"
                  "    by: brand__name\n")
    assert dashboards.columns_of(table.blocks[0])[1] == {"kind": "metric", "key": "gross_adds", "metric": "gross_adds",
                                                         "label": "", "compare": "previous_year"}
    assert parse("version: 2\nblocks:\n  - line: gross_adds\n    by: brand__name\n    compare: none\n"
                 ).blocks[0].extra == {"compare": "none"}  # none asks for nothing, so nothing is refused
    for text, words in [
        ("version: 1\nblocks:\n  - line: gross_adds\n    compare: page\n", "compare needs version: 2."),
        ("version: 1\nblocks:\n  - bar: spend\n    by: brand__name\n    compare: page\n", "compare needs version: 2."),
    ]:
        with pytest.raises(FileError, match=words):
            parse(text)


REFUSALS = [
    ("version: 2\nblocks:\n  - line: gross_adds\n    by: brand__name\n    compare: page\n", 5,
     "compare and by can't be used together on a line. Use split: for one chart per value, each with its comparison."),
    ("version: 2\nblocks:\n  - area: gross_adds\n    by: brand__name\n    compare: previous_year\n", 5,
     "compare and by can't be used together on an area. Use split: for one chart per value, each with its comparison."),
    ("version: 2\nblocks:\n  - column: gross_adds\n    compare: page\n    by: brand__name\n", 4,
     "compare and by can't be used together on a column. Use split: for one chart per value, each with its comparison."),
    ("version: 2\nblocks:\n  - line: gross_adds\n    right: [cpa]\n    right_by: brand__name\n    compare: page\n", 6,
     "compare and right_by can't be used together on a line."),
    ("version: 2\nblocks:\n  - column: [gross_adds, spend]\n    stack: true\n    compare: page\n", 5,
     "compare can't be used on a chart with stack: true. Use stack: false."),
    ("version: 2\nblocks:\n  - area: [gross_adds, spend]\n    stack: percent\n    compare: page\n", 5,
     "compare can't be used on a chart with stack: percent. Use stack: false."),
    ("version: 2\nblocks:\n  - column: gross_adds\n    right: [spend, cpa]\n    right_type: column\n"
     "    right_stack: true\n    compare: page\n", 7, "compare can't be used on a chart with right_stack: true."),
    ("version: 2\nblocks:\n  - line: [a, b, c, d, e]\n    compare: page\n", 4,
     "compare works on charts of at most 4 metrics. This line has 5."),
    ("version: 2\nblocks:\n  - line: [a, b, c, d]\n    right: [e]\n    compare: previous_period\n", 5,
     "compare works on charts of at most 4 metrics. This line has 5."),
    ("version: 2\nblocks:\n  - line: gross_adds\n    compare: previous_quarter\n", 4,
     "compare is one of: none, page, previous_period, previous_year."),
    ("version: 2\nblocks:\n  - bar: spend\n    by: brand__name\n    compare: true\n", 5,
     "compare is one of: none, page, previous_period, previous_year."),
    ("version: 2\nblocks:\n  - table:\n      - spend\n      - {compare: page}\n    by: brand__name\n", 5,
     "A compared column names its metric, like {metric: gross_adds, compare: page}."),
    ("version: 2\nblocks:\n  - table:\n      - spend\n      - metric: gross_adds\n        compare: pge\n"
     "    by: brand__name\n", 6, "compare is one of: none, page, previous_period, previous_year. Did you mean page?"),
    ("version: 2\nblocks:\n  - table:\n      - spend\n      - metric: gross_adds\n        compare: page\n"
     "        sparkline: true\n    by: brand__name\n", 7, "Unknown setting sparkline."),
]


@pytest.mark.parametrize("text, line, words", REFUSALS)
def test_refusals_say_their_line(text, line, words):
    with pytest.raises(FileError) as found:
        parse(text)
    assert found.value.line == line, str(found.value)
    assert words in found.value.message, found.value.message


# ---- small multiples: each panel gets its own comparison ----------------------------------------------


def test_small_multiples_get_a_comparison_each(ws, raw_days, monkeypatch):
    """P7's `split:` (2.4.10) isn't in this branch, so it is stood in for: the option, and
    an answer in P7's shape, a panel per brand ({value, label, series, rows}) sharing one
    list of series. The comparison runs once, grouped by the split, and fills each panel."""
    monkeypatch.setitem(dashboards.OPTIONS, "line:split",
                        Registered("split", lambda value, item, file: [value] if isinstance(value, str) else value,
                                   None, ("line",)))
    original = dashboard_api.RUNS["line"]

    def panels(run):
        brands = ["Aurora", "Bolt", "Comet"]
        each = [original(replace(run, filters={"brand__name": [brand]}, queries=[], added_notes=[])) for brand in brands]
        found = dict(each[0])
        found.update(split="brand__name", rows=sum(len(e["rows"]) for e in each))
        found["rowCount"] = found["rows"]
        found["panels"] = [{"value": brand, "label": brand, "series": found["series"], "rows": e["rows"]}
                           for brand, e in zip(brands, each)]
        return found

    monkeypatch.setitem(dashboard_api.RUNS, "line", panels)
    dashboard = parse_dashboard("version: 2\nblocks:\n  - line: gross_adds\n    split: brand__name\n    compare: page\n",
                                "multiples", "dashboards/multiples.yml")
    result = dashboard_api.run_block(ws, dashboard, dashboard.blocks[0],
                                     {"dates": "last_10_weeks", "grain": "week", "compare": "previous_period",
                                      "asOf": TODAY.isoformat()})
    assert keys(result) == ["gross_adds", "gross_adds@previous"] and compares(result) == 1
    assert all(panel["series"] is result["series"] or keys(panel) == keys(result) for panel in result["panels"])
    theirs = periods(date(2026, 8, 3), date(2026, 10, 9), "week")
    for panel in result["panels"]:
        assert len(panel["rows"]) == 10
        for row, (partner, first, last, _) in zip(panel["rows"], theirs):
            previous = raw(raw_days, first, last, brand_name=panel["value"])
            assert row["@previous"] == partner.isoformat() and row["gross_adds@previous"] == previous
            assert row["gross_adds@change"] == change(row["gross_adds"], previous)
    assert flags(result["compare"]["partial"]) == {"2026-10-05": {"days": 5, "of": 7}}


# ---- hours and fiscal periods ---------------------------------------------------------------------
#
# The page API resolves ranges without `now` and the calendar today, so it can't ask for an
# hour or a fiscal comparison yet. Here a range is resolved the way it will be, and the
# comparison runs on a stand-in engine that answers the compare query with a frame.

LOS_ANGELES = ZoneInfo("America/Los_Angeles")


class StandInEngine:
    """One metric, stored at `grain`, and the compare query's answer."""

    time_dimensions: set = set()

    def __init__(self, frame: pd.DataFrame, grain: str):
        self.metrics = {"visits": SimpleNamespace(label="Site visits", format="count", predicted=False, predicts=None,
                                                  base_grain=grain)}
        self.frame, self.asked = frame, []

    def time_dimensions_of(self, metric: str) -> dict:
        return {"metric_time": self.metrics[metric].base_grain}

    def row_entities(self, metric: str) -> set:
        return set()

    def entity_paths(self, metric: str) -> dict:
        return {}

    def dimensions(self, metric: str) -> list:
        return []

    def entities(self, metric: str) -> list:
        return []

    def template(self, name: str) -> str:  # filters.page_clauses reads these two; these tests write no filter
        return "{{ Dimension('" + name + "') }}"

    def literal(self, value: str) -> str:
        return f"'{value}'"

    def query(self, metrics, group_by, **options) -> pd.DataFrame:
        self.asked.append((list(metrics), list(group_by), options))
        frame = self.frame.copy()
        frame.attrs["notes"] = []
        return frame


def _stand_in_run(engine, shown: ranges.DateRange, grain: str, today: date, now=None,
                  calendar=None) -> dashboard_api.BlockRun:
    """A block's run as the page API makes it, with the stand-in engine."""
    dashboard = parse_dashboard("version: 2\nblocks:\n  - line: visits\n    compare: page\n", "x", "dashboards/x.yml")
    settings = dashboard_api.Settings(today, None, shown, grain, "previous_period", {}, frozenset(), now=now,
                                      calendar=calendar)
    workspace = SimpleNamespace(engine=lambda: engine, timezone="America/Los_Angeles")
    return dashboard_api.BlockRun(workspace, dashboard, dashboard.blocks[0], 0, shown.phrase, shown.start, shown.end,
                                  {}, settings)


def _answer(shown, grain, today, **context) -> dict:
    """The chart's own answer, as the API gives it: a row for each period of the range."""
    own = ranges.buckets(shown, grain, today, **context)
    return {"type": "line", "grain": grain, "rows": [{"period": b.key, "visits": 100 + i} for i, b in enumerate(own)],
            "series": [{"key": "visits", "metric": "visits", "label": "Site visits", "predicted": False, "axis": "left",
                        "type": "line", "stack": False}], "truncated": False, "rowCount": len(own)}


def test_hours_compare_hour_by_hour_across_a_clock_change():
    """Today on 1 Nov 2026 in Los Angeles has two 01:00s: by 12:30 it holds 14 hours and
    the same hours of yesterday 13. Each hour meets the same hour yesterday; the second
    01:00 meets none (the review's finding 7: "the same hours yesterday")."""
    now = datetime(2026, 11, 1, 12, 30, tzinfo=LOS_ANGELES)
    today = now.date()
    shown = ranges.resolve("today", today, now=now)
    compared = ranges.compare(shown, "previous_period", today, now=now)
    theirs = ranges.buckets(compared, "hour", today, now=now)
    # the warehouse answers in UTC; the payload keys hours in the project's zone
    frame = pd.DataFrame({"metric_time__hour": [pd.Timestamp(b.start_at).tz_convert("UTC") for b in theirs],
                          "visits": [10 * (i + 1) for i in range(len(theirs))]})
    engine = StandInEngine(frame, "hour")
    result = _answer(shown, "hour", today, now=now)
    comparisons._chart(_stand_in_run(engine, shown, "hour", today, now), result)
    rows = result["rows"]
    assert len(rows) == 14 and len(theirs) == 13
    assert [row["period"][11:] for row in rows[:4]] == ["00:00:00-07:00", "01:00:00-07:00", "01:00:00-08:00",
                                                        "02:00:00-08:00"]
    keys = [b.key for b in theirs]
    assert [row.get("@previous") for row in rows] == [*keys[:2], None, *keys[2:]]
    assert rows[3]["@previous"] == "2026-10-31T02:00:00-07:00"  # 02:00 meets yesterday's 02:00
    assert [row["visits@previous"] for row in rows] == [10, 20, None, *(10 * (i + 1) for i in range(2, 13))]
    assert rows[0]["visits@change"] == change(100, 10)
    assert result["compare"]["range"] == {"start": "2026-10-31", "end": "2026-10-31",
                                          "startAt": "2026-10-31T00:00:00-07:00", "endAt": "2026-10-31T12:30:00-07:00"}
    assert flags(result["compare"]["partial"]) == {"2026-10-31T12:00:00-07:00": {"minutes": 30, "of": 60}}
    assert result["labels"]["2026-10-31T00:00:00-07:00"] == "31 Oct 00:00"
    assert result["labels"]["2026-11-01T01:00:00-08:00"] == "01:00 (2nd)"
    [(metrics, group_by, options)] = engine.asked
    assert metrics == ["visits"] and group_by == ["metric_time__hour"]
    assert (options["start"], options["end"]) == (date(2026, 10, 31), date(2026, 10, 31))
    assert (options["start_at"], options["end_at"]) == (compared.start_at, compared.end_at)  # within the comparison


def test_fiscal_periods_compare_period_by_period():
    """A fiscal year from February: the last 4 fiscal quarters to date against the 4
    before, each named by the calendar ("Q1 FY27")."""
    calendar = Calendar(kind="months", start_month=2, named_by="end")
    shown = ranges.resolve("last_4_fiscal_quarters", TODAY, calendar=calendar)
    assert (shown.start, shown.end) == (date(2026, 2, 1), TODAY)
    compared = ranges.compare(shown, "previous_period", TODAY, calendar=calendar)
    assert (compared.start, compared.end) == (date(2025, 2, 1), date(2025, 12, 18))
    starts = [date(2025, 2, 1), date(2025, 5, 1), date(2025, 8, 1), date(2025, 11, 1)]
    frame = pd.DataFrame({"metric_time__fiscal_quarter": pd.to_datetime(starts), "visits": [1000, 2000, 3000, 400]})
    engine = StandInEngine(frame, "day")
    result = _answer(shown, "fiscal_quarter", TODAY, calendar=calendar)
    comparisons._chart(_stand_in_run(engine, shown, "fiscal_quarter", TODAY, calendar=calendar), result)
    assert [row["period"] for row in result["rows"]] == ["2026-02-01", "2026-05-01", "2026-08-01", "2026-11-01"]
    assert [row["@previous"] for row in result["rows"]] == [d.isoformat() for d in starts]
    assert [row["visits@previous"] for row in result["rows"]] == [1000, 2000, 3000, 400]
    assert flags(result["compare"]["partial"]) == {"2025-11-01": {"days": 48, "of": 92}}
    assert result["labels"]["2025-02-01"] == "Q1 FY26" and result["labels"]["2026-11-01"] == "Q4 FY27"
    assert engine.asked[0][1] == ["metric_time__fiscal_quarter"]


def test_an_hour_comparison_through_the_page_api(hourly_project, monkeypatch, raw):
    """End to end on the hourly fixture (visits stored by hour, Los Angeles): at 12:30 on
    the fall-back day, today by hour against the same hours of yesterday, each partner's
    visits equal to raw SQL over that hour."""
    monkeypatch.setenv("ML_NOW", "2026-11-01T12:30")
    ws = Workspace.for_project(hourly_project)
    try:
        dashboard = parse_dashboard("version: 2\nblocks:\n  - line: visits\n    compare: page\n", "hours",
                                    "dashboards/hours.yml")
        result = dashboard_api.run_block(ws, dashboard, dashboard.blocks[0],
                                         {"dates": "today", "grain": "hour", "compare": "previous_period",
                                          "asOf": "2026-11-01"})
    finally:
        ws.close()
    rows = result["rows"]
    assert result["grain"] == "hour" and len(rows) == 14  # 00:00 to 12:00, with two 01:00s
    assert result["compare"]["range"] == {"start": "2026-10-31", "end": "2026-10-31",
                                          "startAt": "2026-10-31T00:00:00-07:00", "endAt": "2026-10-31T12:30:00-07:00"}
    partners = [row.get("@previous") for row in rows]
    assert partners[:2] == ["2026-10-31T00:00:00-07:00", "2026-10-31T01:00:00-07:00"]
    assert partners[2] is None and partners[3] == "2026-10-31T02:00:00-07:00"  # the same hours; 01:00 (2nd) none
    assert partners[-1] == "2026-10-31T12:00:00-07:00"
    for row in [r for r in rows if r.get("@previous")]:
        start = datetime.fromisoformat(row["@previous"])
        end = min(start + timedelta(hours=1), datetime(2026, 10, 31, 12, 30, 1, tzinfo=LOS_ANGELES))
        [(value,)] = raw(hourly_project.warehouse, "select sum(visits) from main.fct_site_visits where "
                         "visit_at >= cast(? as timestamptz) and visit_at < cast(? as timestamptz)",
                         [start.isoformat(), end.isoformat()])
        assert row["visits@previous"] == value
    assert flags(result["compare"]["partial"]) == {"2026-10-31T12:00:00-07:00": {"minutes": 30, "of": 60}}
    assert result["labels"]["2026-10-31T00:00:00-07:00"] == "31 Oct 00:00"


@pytest.fixture(scope="module")
def fiscal_long(tmp_path_factory):
    """The long sample with a fiscal year from February, named by its end (FY27 runs
    1 Feb 2026 – 31 Jan 2027)."""
    return _long(tmp_path_factory.mktemp("projects") / "fiscal",
                 "calendar:\n  fiscal_year_starts: february\n  fiscal_year_named_by: end\n")


def test_fiscal_periods_through_the_page_api(fiscal_long):
    """End to end with ml.yml's fiscal calendar: the last 4 fiscal quarters by fiscal
    quarter against the 4 before, day for day (D11.7), each named "Q1 FY26"; and this
    fiscal year by month against the same months a year before."""
    with duckdb.connect(str(fiscal_long.warehouse), read_only=True) as connection:
        days = connection.execute("select date, sum(gross_adds) as gross_adds from main.fct_marketing group by 1").df()
    days["date"] = pd.to_datetime(days["date"]).dt.date
    ws = Workspace.for_project(fiscal_long)
    try:
        dashboard = parse_dashboard("version: 2\nblocks:\n  - line: gross_adds\n    compare: page\n", "fiscal",
                                    "dashboards/fiscal.yml")

        def run(**request) -> dict:
            return dashboard_api.run_block(ws, dashboard, dashboard.blocks[0], {"asOf": TODAY.isoformat(), **request})

        quarters = run(dates="last_4_fiscal_quarters", grain="fiscal_quarter", compare="previous_period")
        months = run(dates="this_fiscal_year", grain="month", compare="previous_year")
    finally:
        ws.close()
    assert quarters["compare"]["range"] == {"start": "2025-02-01", "end": "2025-12-18", "fiscal": {"label": "FY26"}}
    assert quarters["compare"]["label"] == "vs previous 4 fiscal quarters"
    partners = [date(2025, 2, 1), date(2025, 5, 1), date(2025, 8, 1), date(2025, 11, 1)]
    assert [row["period"] for row in quarters["rows"]] == ["2026-02-01", "2026-05-01", "2026-08-01", "2026-11-01"]
    assert [row["@previous"] for row in quarters["rows"]] == [d.isoformat() for d in partners]
    ends = [date(2025, 4, 30), date(2025, 7, 31), date(2025, 10, 31), date(2025, 12, 18)]
    assert [row["gross_adds@previous"] for row in quarters["rows"]] == [
        raw(days, first, last) for first, last in zip(partners, ends)]
    assert flags(quarters["compare"]["partial"]) == {"2025-11-01": {"days": 48, "of": 92}}
    assert quarters["labels"]["2025-02-01"] == "Q1 FY26" and quarters["labels"]["2026-11-01"] == "Q4 FY27"
    # this fiscal year (1 Feb – 18 Dec 2026) by month, against 1 Feb – 18 Dec 2025
    assert months["compare"]["range"] == {"start": "2025-02-01", "end": "2025-12-18", "fiscal": {"label": "FY26"}}
    assert [row["@previous"][:7] for row in months["rows"]] == [f"2025-{m:02d}" for m in range(2, 13)]
    assert months["rows"][-1]["gross_adds@previous"] == raw(days, date(2025, 12, 1), date(2025, 12, 18))
