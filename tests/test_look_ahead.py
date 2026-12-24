"""Dates that look both ways: "last 12 months and next 2 months".

One range for the whole page. What happened is read, totalled and compared up to today; only
forecasts use the days after it, and they show only as far as the dates go. By a longer grain
than its own, a forecast shows whole periods, starting with where the one we are in is heading
(docs/dashboards.md, "Predicted metrics"). Also here: a table's date column. The grammar's own
tests are in test_ranges.py; the control's are in the page tests.
"""

from __future__ import annotations

from datetime import date

import pytest

from metric_layer import dashboard_api
from metric_layer.dashboards import DashboardError, parse_dashboard
from metric_layer.workspace import Workspace

from test_page import opened, settle, site  # noqa: F401 (fixtures)

BOARD = """\
version: 2
title: Ahead
dates: last_90_days
grain: {default: day, options: [day, week, month, quarter, year]}
filters: [brand__name]
compare: previous_period
blocks:
  - stat: gross_adds
  - line: [gross_adds, predicted_gross_adds]
  - stat: predicted_gross_adds
  - table: [gross_adds, predicted_gross_adds]
    by: brand__name
  - bar: predicted_gross_adds
    by: brand__name
  - line: predicted_gross_adds
  - line: predicted_gross_adds
    by: brand__name
  - stat: predicted_gross_adds
    dates: next_7_days
"""
STAT, LINE, NEXT, TABLE, BAR, ALONE, SPLIT, PINNED = range(8)


@pytest.fixture(scope="module")
def board(project):
    """run(index, **request) on a forecast of 14 days after Friday 18 Dec 2026, and the engine."""
    ws = Workspace.for_project(project)
    dashboard = parse_dashboard(BOARD, "ahead", "dashboards/ahead.yml")

    def run(index: int, **request) -> dict:
        return dashboard_api.run_block(ws, dashboard, dashboard.blocks[index], request, index)

    run.engine = ws.engine()
    yield run
    ws.close()


def total(board, metric: str, start: date, end: date) -> float:
    return float(board.engine.query([metric], [], start=start, end=end)[metric].iloc[0])


def test_what_happened_is_the_same_whether_or_not_the_dates_look_ahead(board):
    back, both = board(STAT, dates="last_30_days"), board(STAT, dates="last_30_days_and_next_14_days")
    for key in ("value", "compare", "range", "summary"):
        assert back[key] == both[key], key
    rows = [[{k: v for k, v in row.items() if k != "predicted_gross_adds"} for row in board(TABLE, dates=dates)["rows"]]
            for dates in ("last_30_days", "last_30_days_and_next_14_days")]
    assert rows[0] == rows[1]


def test_a_forecast_shows_only_when_the_dates_look_ahead(board):
    line = board(LINE, dates="last_30_days")
    assert [s["key"] for s in line["series"]] == ["gross_adds"] and line["forecast"] is None and line["notes"] == []
    assert "queryEnd" not in line["range"] and line["rows"][-1]["period"] == "2026-12-18"
    # with nothing else to show, a block says how to see it
    for index in (NEXT, BAR, ALONE):
        answer = board(index, dates="last_30_days")
        assert not answer.get("value") and not answer.get("rows")
        assert answer["notes"] == ["Predicted gross adds shows when the dates look ahead, like last_30_days_and_next_30_days."]
    table = board(TABLE, dates="last_30_days")
    assert all(row.get("predicted_gross_adds") is None for row in table["rows"]) and table["rows"]


def test_dates_in_the_past_have_no_forecast(board):
    line = board(LINE, dates="between_2026-10-01_2026-12-10")  # the last days were tried on, but nobody looks ahead
    assert [s["key"] for s in line["series"]] == ["gross_adds"] and line["forecast"] is None and line["notes"] == []


def test_it_shows_as_far_as_the_dates_go(board):
    line = board(LINE, dates="last_30_days_and_next_7_days")
    ahead = [r["period"] for r in line["rows"] if r["predicted_gross_adds"] is not None]
    assert (ahead[0], ahead[-1]) == ("2026-12-05", "2026-12-25")  # the 14 days it was tried on, then 7
    assert line["range"]["queryEnd"] == line["forecast"]["last"] == "2026-12-25"
    expected = total(board, "predicted_gross_adds", date(2026, 12, 19), date(2026, 12, 25))
    stat, table, bar = (board(index, dates="last_30_days_and_next_7_days") for index in (NEXT, TABLE, BAR))
    assert stat["value"] == pytest.approx(expected) and stat["range"]["label"] == "Next 7 days"
    assert table["totals"]["predicted_gross_adds"] == pytest.approx(expected)
    assert sum(row["predicted_gross_adds"] for row in bar["rows"]) == pytest.approx(expected)
    # past the forecast's last day, it stops there and says so
    far = board(LINE, dates="last_30_days_and_next_2_months")
    assert far["range"]["queryEnd"] == "2027-01-01"
    assert far["notes"] == ["Predicted gross adds ends on 1 Jan 2027, before the dates do."]


def test_a_block_can_pin_its_own_days_ahead(board):
    stat = board(PINNED, dates="last_30_days")
    assert stat["range"]["phrase"] == "next_7_days"
    assert stat["value"] == pytest.approx(total(board, "predicted_gross_adds", date(2026, 12, 19), date(2026, 12, 25)))


@pytest.mark.parametrize("grain, current, last, ends", [
    ("week", "2026-12-14", "2026-12-21", "2026-12-27"), ("month", "2026-12-01", "2026-12-01", "2026-12-31"),
    ("quarter", "2026-10-01", "2026-10-01", "2026-12-31"), ("year", "2026-01-01", "2026-01-01", "2026-12-31")])
def test_by_a_longer_grain_it_shows_where_the_period_is_heading(board, grain, current, last, ends):
    """Whole periods only: the week that 1 January cuts, and January, are left out."""
    line = board(LINE, dates="last_12_months_and_next_14_days", grain=grain)
    ahead = {r["period"]: r["predicted_gross_adds"] for r in line["rows"] if r["predicted_gross_adds"] is not None}
    assert (min(ahead), max(ahead)) == (current, last)
    assert line["forecast"]["whole"] and line["forecast"]["heading"] == current and line["range"]["queryEnd"] == ends
    first = date.fromisoformat(current)
    so_far = next(r["gross_adds"] for r in line["rows"] if r["period"] == current)
    assert line["forecast"]["soFar"] == {"predicted_gross_adds": so_far}
    rest = total(board, "predicted_gross_adds", date(2026, 12, 19), min(date.fromisoformat(ends), dashboard_api._ranges.period_end(first, grain)))
    today = max(0, total(board, "predicted_gross_adds", date(2026, 12, 18), date(2026, 12, 18))
                - total(board, "gross_adds", date(2026, 12, 18), date(2026, 12, 18)))
    assert ahead[current] == pytest.approx(so_far + today + rest)
    # split, the parts add up to the same whole
    split = board(SPLIT, dates="last_12_months_and_next_14_days", grain=grain)
    [row] = [r for r in split["rows"] if r["period"] == current]
    assert sum(v for k, v in row.items() if k != "period" and v) == pytest.approx(ahead[current], rel=0.02)


def test_a_period_the_dates_dont_finish_has_no_forecast(board):
    line = board(LINE, dates="last_12_months_and_next_7_days", grain="month")
    assert [s["key"] for s in line["series"]] == ["gross_adds"] and line["forecast"] is None
    assert line["notes"] == ["No forecast by month yet: these dates end before this month does. Look further ahead, or show it by day."]


def test_describe_opens_on_the_files_dates(project_copy):
    (project_copy.dashboards / "ahead.yml").write_text(BOARD.replace("dates: last_90_days\n", "dates: last_90_days_and_next_7_days\n", 1),
                                                       encoding="utf-8")
    ws = Workspace.for_project(project_copy)
    try:
        described = dashboard_api.describe(ws, "ahead")
        assert described["dates"]["default"] == "last_90_days_and_next_7_days"
        said = [block["summary"] for block in described["blocks"]]
        assert "last 90 days (" in said[STAT] and "next" not in said[STAT]
        assert "last 90 days and next 7 days" in said[LINE] and "next 7 days" in said[NEXT]
        for index in range(len(described["blocks"])):
            assert dashboard_api.block(ws, "ahead", index, {})["summary"] == said[index]
    finally:
        ws.close()


def test_what_happened_is_the_same_everywhere_else_too(project, monkeypatch, capsys):
    """The terminal, the AI tools and a metric's page read dates that look ahead up to now."""
    import json

    from metric_layer import tools
    from metric_layer.cli import main

    ws = Workspace.for_project(project)
    monkeypatch.chdir(project.root)
    try:
        answers = []
        for dates in ("last_30_days", "last_30_days_and_next_14_days"):
            assert main(["query", "gross_adds", "--dates", dates, "--format", "json"]) == 0
            page = dashboard_api.explore(ws, {"metrics": ["gross_adds"], "dates": dates, "compare": "previous_period"})
            told = tools.query_metrics(ws, ["gross_adds"], dates=dates)
            answers.append((json.loads(capsys.readouterr().out)["rows"], page["rows"], page["headline"]["value"], page["headline"]["compare"],
                            told["rows"], told["range"]))
        assert answers[0] == answers[1]
        both = tools.query_metrics(ws, ["gross_adds", "predicted_gross_adds"], dates="last_30_days_and_next_14_days", grain="day")
        assert both["range"]["end"] == "2027-01-01"
    finally:
        ws.close()


# ---- a table's date column ------------------------------------------------------------------


def run_table(project, by: str, **more) -> dict:
    ws = Workspace.for_project(project)
    options = "".join(f"    {key}: {value}\n" for key, value in more.items())
    dashboard = parse_dashboard(f"version: 2\nblocks:\n  - table: gross_adds\n    by: {by}\n{options}", "dated", "dashboards/dated.yml")
    try:
        dashboard_api.check_dashboard(dashboard, ws.engine())
        return dashboard_api.run_block(ws, dashboard, dashboard.blocks[0], {"dates": "last_7_days", "grain": "week"}, 0)
    finally:
        ws.close()


def test_a_table_lists_dates(project):
    table = run_table(project, "[metric_time__day, brand__name]", sort="-metric_time__day", limit=5)
    assert [(c["key"], c["kind"], c["label"]) for c in table["columns"]][:2] == [
        ("metric_time__day", "time", "Date"), ("brand__name", "dimension", "Brand")]
    assert table["columns"][0]["grain"] == "day"  # its own, whatever the page's grain is
    days = [row["metric_time__day"] for row in table["rows"]]
    assert days[0] == "2026-12-18" and days == sorted(days, reverse=True) and len(days) == 5 and table["truncated"]
    again = run_table(project, "[metric_time__day, brand__name]", sort="-metric_time__day", limit=5)
    assert again["rows"] == table["rows"]  # rows that share a day keep their order
    assert "by date and brand" in table["summary"].lower()
    weeks = run_table(project, "metric_time__week")
    assert weeks["columns"][0]["label"] == "Week" and all(date.fromisoformat(r["metric_time__week"]).weekday() == 0 for r in weeks["rows"])


@pytest.mark.parametrize("by, says", [
    ("metric_time", "needs its grain, like metric_time__day"),
    ("metric_time__fortnight", "metric_time__fortnight isn't a time column"),
])
def test_a_date_column_needs_a_grain(project, by, says):
    with pytest.raises(DashboardError, match=says):
        run_table(project, by)


def test_a_dated_table_takes_no_sparklines(project):
    with pytest.raises(DashboardError, match="so it takes no sparklines"):
        ws = Workspace.for_project(project)
        dashboard_api.check_dashboard(parse_dashboard(
            "version: 2\nblocks:\n  - table: [{sparkline: gross_adds}, gross_adds]\n    by: metric_time__day\n", "dated", "d.yml"), ws.engine())


def test_version_1_opens_with_its_whole_forecast_as_before(project_copy):
    """It has no words for looking ahead. Dates somebody picks on the page follow the rule."""
    (project_copy.dashboards / "old.yml").write_text(
        "version: 1\ntitle: Old\ndates: last_30_days\nblocks:\n  - line: [gross_adds, predicted_gross_adds]\n"
        "  - stat: predicted_gross_adds\n", encoding="utf-8")
    ws = Workspace.for_project(project_copy)
    try:
        line = dashboard_api.block(ws, "old", 0, {})
        assert [s["key"] for s in line["series"]] == ["gross_adds", "predicted_gross_adds"] and line["notes"] == []
        assert line["range"]["queryEnd"] == "2027-01-01"
        stat = dashboard_api.block(ws, "old", 1, {})
        assert stat["range"]["phrase"] == "next_14_days"
        assert stat["summary"] == dashboard_api.describe(ws, "old")["blocks"][1]["summary"]
        picked = dashboard_api.block(ws, "old", 0, {"dates": "last_90_days"})
        assert [s["key"] for s in picked["series"]] == ["gross_adds"]
    finally:
        ws.close()


# ---- on the page ----------------------------------------------------------------------------


@pytest.mark.browser
def test_the_chart_draws_the_forecast_only_when_the_dates_look_ahead(site, opened):  # noqa: F811
    o = opened()
    page = o.dashboard(site, "growth")
    assert page.locator(".b-line .legend").count() == 0 or "Predicted" not in page.locator(".b-line .legend").inner_text()
    assert page.locator(".b-line .regions").count() == 0
    page = o.dashboard(site, "growth?dates=last_12_months_and_next_14_days&grain=month")
    assert "Predicted" in page.locator(".b-line .legend").inner_text()
    assert page.locator(".b-line .regions").inner_text().split("\n") == ["Actual", "Predicted to 31 Dec"]
    chart = page.locator(".b-line .chart")
    chart.scroll_into_view_if_needed()
    box = chart.bounding_box()
    page.mouse.move(box["x"] + box["width"] - 14, box["y"] + box["height"] / 2)  # December, the last point
    tip = page.locator(".tip:not([hidden])", has_text="Dec 2026")
    tip.wait_for()
    assert "so far" in tip.inner_text() and "still to come" in tip.inner_text()


@pytest.mark.browser
def test_a_long_list_with_dates_scrolls_and_filters_by_a_cell(site, opened):  # noqa: F811
    """The rows are single things: a click on one filters nothing; a click on a value does."""
    o = opened()
    page = o.page

    def dated(route):
        answer = route.fetch()
        body = answer.json()
        body["columns"] = [{"key": "metric_time__hour", "kind": "time", "grain": "hour", "label": "Date", "labels": None},
                           *[c for c in body["columns"] if c["key"] in ("brand__name", "gross_adds")]]
        first = body["rows"][0]
        body["rows"] = [{**first, "metric_time__hour": f"2026-12-{18 - n // 24:02d}T{23 - n % 24:02d}:00:00-05:00"} for n in range(40)]
        route.fulfill(response=answer, json=body)

    page.route("**/api/dashboards/growth/blocks/5", dated)
    o.dashboard(site, "growth")
    settle(page)
    wrap = page.locator(".b-table .table-wrap")
    assert "tall" in wrap.get_attribute("class") and wrap.get_attribute("tabindex") == "0"
    assert wrap.evaluate("(node) => node.scrollHeight > node.clientHeight")
    row = page.locator(".b-table tbody tr").first
    assert row.locator("th").inner_text() == "18 Dec, 23:00" and "clickable" not in (row.get_attribute("class") or "")
    row.locator("th").click()
    assert "f." not in page.url
    row.locator(".pick-button").click()
    page.wait_for_function("() => location.search.includes('f.brand__name')")
