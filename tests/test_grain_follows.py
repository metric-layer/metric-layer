"""The page's grain switch moves the whole dashboard: every chart over time and every
sparkline, whatever grain the file gives them, and the words that name that grain.

A block's `grain:` and a sparkline's are where it starts (docs/dashboards.md, "The grain and
comparisons"). Also here: the project's name for people (ml.yml's `title:`), and where a
bookmark and a forecast are said to be set. The page draws what these answers say; its own
tests are at the end.
"""

from __future__ import annotations

import pytest

from metric_layer import dashboard_api, grainwords
from metric_layer.dashboard_api import block, describe
from metric_layer.files import FileError
from metric_layer.project import friendly_title, load_project
from metric_layer.scaffold import create_project
from metric_layer.workspace import FileStore, Workspace

from test_page import opened, settle, site  # noqa: F401 (fixtures)

PINNED = """\
version: 2
title: Pinned
dates: last_90_days
grain: {default: day, options: [day, week, month, quarter, year]}
filters: [brand__name]
blocks:
  - stat: gross_adds
    sparkline: week
  - stat: spend
    sparkline: {grain: week, periods: 6}
  - line: gross_adds
    by: brand__name
    grain: week
    title: Gross adds by week
    subtitle: Each point is one week, WEEKLY totals per week.
  - table:
      - {sparkline: gross_adds, label: Weekly gross adds}
      - {sparkline: spend}
      - gross_adds
    by: brand__name
    title: By brand
  - line: gross_adds
    grain: week
    dates: last_10_weeks
    title: Weekly gross adds, the last 10 weeks
  - stat: gross_adds
    sparkline: week
    dates: last_10_weeks
  - bar: gross_adds
    by: brand__name
"""


def _ws(project, tmp_path, **files: str) -> Workspace:
    """The project's own build, with these dashboards in place of its own."""
    folder = tmp_path / "boards"
    folder.mkdir(exist_ok=True)
    for name, text in files.items():
        (folder / f"{name}.yml").write_text(text, encoding="utf-8")
    return Workspace.for_project(project).with_store(FileStore(folder, "dashboards"))


def _sparks(answer: dict) -> list[dict]:
    return [c for c in answer["columns"] if c["kind"] == "sparkline"]


# ---- the rule -----------------------------------------------------------------------------


def test_blocks_start_at_their_own_grain(project, tmp_path):
    ws = _ws(project, tmp_path, pinned=PINNED)
    # nothing picked, and the page's own default picked, are the same: what the file says
    for request in ({}, {"grain": "day"}, {"grain": "day", "dates": "last_30_days"}):
        assert block(ws, "pinned", 0, request)["sparkline"]["grain"] == "week"
        assert len(block(ws, "pinned", 0, request)["sparkline"]["points"]) == 12
        line = block(ws, "pinned", 2, request)
        assert line["grain"] == "week" and "titles" not in line
        first, second = _sparks(block(ws, "pinned", 3, request))
        assert (first["grain"], first["label"], first["periods"]) == ("week", "Weekly gross adds", 12)
        assert (second["grain"], second["label"]) == ("week", "Weekly Spend")  # no label in the file


@pytest.mark.parametrize("grain, adjective", [("month", "Monthly"), ("quarter", "Quarterly"), ("year", "Yearly")])
def test_a_picked_grain_moves_every_block(project, tmp_path, grain, adjective):
    ws = _ws(project, tmp_path, pinned=PINNED)
    request = {"grain": grain, "dates": "last_12_months"}
    stat = block(ws, "pinned", 0, request)["sparkline"]
    assert stat["grain"] == grain and stat["points"]
    line = block(ws, "pinned", 2, request)
    assert line["grain"] == grain
    assert line["titles"] == {"title": f"Gross adds by {grain}",
                              "subtitle": f"Each point is one week, {adjective.upper()} totals per {grain}."}
    table = block(ws, "pinned", 3, request)
    assert [(c["grain"], c["label"]) for c in _sparks(table)] == [
        (grain, f"{adjective} gross adds"), (grain, f"{adjective} Spend")]
    assert "titles" not in table  # "By brand" names no grain
    # the table's line and the stat's are the same periods, and add up brand by brand
    by_period: dict[str, float] = {}
    for row in table["rows"]:
        for period, value in row["spark:gross_adds"]:
            by_period[period] = by_period.get(period, 0) + value
    assert by_period == pytest.approx(dict(stat["points"]))


def test_a_block_that_pins_its_dates_keeps_its_grain(project, tmp_path):
    ws = _ws(project, tmp_path, pinned=PINNED)
    line = block(ws, "pinned", 4, {"grain": "quarter", "dates": "last_12_months"})
    assert line["grain"] == "week" and "titles" not in line
    assert block(ws, "pinned", 5, {"grain": "quarter"})["sparkline"]["grain"] == "week"


def test_a_sparkline_covers_the_dates_picked(project, tmp_path):
    ws = _ws(project, tmp_path, pinned=PINNED)

    def periods(index: int = 0, **request) -> int:
        return block(ws, "pinned", index, request)["sparkline"]["periods"]

    assert periods(grain="week", dates="last_90_days") == 14  # 20 Sep is in the week of 14 Sep
    assert periods(grain="week", dates="last_7_days") == 12  # never fewer than the file's
    assert periods(grain="month", dates="previous_24_months") == 24
    assert periods(1, grain="month", dates="previous_24_months") == 6  # the file says 6
    assert block(ws, "pinned", 1, {"grain": "month"})["sparkline"]["points"][-1][0] == "2026-12-01"
    first = dashboard_api._data_range(ws)[0]
    months = (2026 - first.year) * 12 + 12 - first.month + 1
    assert periods(grain="month", dates="all") == months  # an open range starts with the data

    weekly = _ws(project, tmp_path, weekly=PINNED.replace("default: day", "default: week"))
    answer = block(weekly, "weekly", 0, {"grain": "day", "dates": "last_12_months"})["sparkline"]
    assert answer["periods"] == dashboard_api.MOST_POINTS == 90 and answer["points"][-1][0] == "2026-12-18"


def test_a_metric_stored_by_week_stays_by_week(weekly_project, tmp_path):
    predicted = next(m for m, info in Workspace.for_project(weekly_project).engine().metrics.items() if info.base_grain == "week")
    text = (f"version: 2\ntitle: x\ndates: between_2026-10-01_2026-12-31\ngrain: {{default: month, options: [day, week, month]}}\nblocks:\n"
            f"  - line: {predicted}\n    title: By month\n    grain: month\n")
    ws = _ws(weekly_project, tmp_path, x=text)
    answer = block(ws, "x", 0, {"grain": "day"})
    assert answer["grain"] == "week" and answer["titles"] == {"title": "By week"}  # the grain shown, not the one asked for


def test_hours_and_named_periods(hourly_project, tmp_path):
    text = ("version: 2\ntitle: x\ndates: today\ngrain: {default: day, options: [hour, day]}\nblocks:\n"
            "  - stat: visits\n    sparkline: day\n  - line: visits\n    grain: day\n    title: Daily visits\n")
    ws = _ws(hourly_project, tmp_path, x=text)
    spark = block(ws, "x", 0, {"grain": "hour"})["sparkline"]
    assert spark["grain"] == "hour" and spark["periods"] == 24
    assert spark["labels"][spark["points"][-1][0]].endswith(":00")  # an hour has a name of its own
    assert block(ws, "x", 1, {"grain": "hour"})["titles"] == {"title": "Hourly visits"}
    # a range too long for hours: the page turns the switch off, and an old link still gets an answer
    assert block(ws, "x", 0, {"grain": "hour", "dates": "last_7_days"})["sparkline"]["periods"] == 90


def test_the_switch_is_drawn_when_it_changes_something(project, tmp_path):
    def followed(blocks: str, version: int = 2) -> bool:
        folder = tmp_path / f"case{len(list(tmp_path.iterdir()))}"
        folder.mkdir()
        return describe(_ws(project, folder, x=f"version: {version}\ntitle: x\nblocks:\n{blocks}"), "x")["grain"]["followed"]

    assert followed("  - line: spend\n    grain: week\n")
    assert followed("  - stat: spend\n    sparkline: true\n")
    assert followed("  - table: [{sparkline: spend}, spend]\n    by: brand__name\n")
    assert followed("  - line: spend\n    dates: last_30_days\n")  # its dates are pinned, not its grain
    assert not followed("  - line: spend\n    dates: last_30_days\n    grain: week\n")
    assert not followed("  - stat: spend\n    dates: last_30_days\n    sparkline: week\n")
    assert not followed("  - stat: spend\n  - bar: spend\n    by: brand__name\n")
    assert not followed("  - line: spend\n    x: brand__name\n")  # not over time
    assert not followed("  - line: spend\n    grain: week\n", version=1)  # version 1 shows what it showed


# ---- the words -----------------------------------------------------------------------------


@pytest.mark.parametrize("text, now, said", [
    ("Weekly revenue", "quarter", "Quarterly revenue"),
    ("Revenue, weekly", "month", "Revenue, monthly"),
    ("WEEKLY REVENUE", "day", "DAILY REVENUE"),
    ("Orders by week", "fiscal_quarter", "Orders by fiscal quarter"),
    ("Orders By Week", "quarter", "Orders By Quarter"),
    ("Orders per week and brand", "month", "Orders per month and brand"),
    ("Every week, by brand", "year", "Every year, by brand"),
    ("Weekly revenue", "minute", "Minute-by-minute revenue"),
    # not the grain: one week, another word, a part of a day
    ("This week's revenue", "quarter", "This week's revenue"),
    ("Biweekly and bi-weekly pay", "quarter", "Biweekly and bi-weekly pay"),
    ("The next 14 days", "quarter", "The next 14 days"),
    ("Revenue by week of the year", "quarter", "Revenue by week of the year"),
    ("Refund rate by brand", "quarter", "Refund rate by brand"),
    (None, "quarter", None),
])
def test_words_that_name_the_grain_follow_it(text, now, said):
    assert grainwords.follow(text, "week", now) == said


def test_a_metric_keeps_its_own_name():
    names = ["weekly_active_users", "WAU"]
    assert grainwords.follow("Weekly active users by brand", "week", "quarter", names) == "Weekly active users by brand"
    assert grainwords.follow("Annual spend", "year", "month") == "Monthly spend"
    assert grainwords.auto_label("Revenue", "quarter") == "Quarterly Revenue"
    assert grainwords.auto_label("Avg order value", "day") == "Daily Avg order value"  # the label as it is written
    assert grainwords.auto_label("Daily active users", "week") == "Daily active users"


# ---- the project's name for people, and where a bookmark and a forecast are set ----------------


@pytest.mark.parametrize("name, title", [
    ("my-store", "My Store"), ("my_store", "My Store"), ("jaffle_shop", "Jaffle Shop"), ("acme-BI", "Acme BI"),
    ("iPhone cases", "iPhone Cases"), ("store", "Store"), ("--", "--"), ("2026", "2026"),
])
def test_a_name_made_readable(name, title):
    assert friendly_title(name) == title


def test_the_projects_title(tmp_path):
    def load(text: str):
        (tmp_path / "ml.yml").write_text(text, encoding="utf-8")
        return load_project(tmp_path)

    assert (load("name: my-store\n").name, load("name: my-store\n").title) == ("my-store", "My Store")
    assert load("name: my-store\ntitle: Fern & Co.\n").title == "Fern & Co."
    for bad in ("title: ''\n", "title: on\n", "title: [a]\n"):
        with pytest.raises(FileError, match="title is the project's name as people read it, like My Store.") as error:
            load("name: x\n" + bad)
        assert error.value.line == 2
    made = create_project(tmp_path / "golf-shop", zone="UTC")
    assert load_project(made).name == "golf-shop" and load_project(made).title == "Golf Shop"


def test_the_api_gives_the_title_and_the_files_the_pages_name(project, project_copy):
    info = dashboard_api.project_info(Workspace.for_project(project))
    assert (info["name"], info["title"]) == ("demo", "Demo")
    assert info["files"] == {"catalog": "catalog.yml", "predictions": "predictions/predictions.yml", "project": "ml.yml",
                             "jobs": "jobs.yml", "pipeline": "pipeline/", "models": "pipeline/models/"}
    ml = project_copy.root / "ml.yml"
    ml.write_text(ml.read_text(encoding="utf-8") + "\ntitle: Growth team\ncatalog: settings/metrics.yml\n", encoding="utf-8")
    info = dashboard_api.project_info(Workspace.for_project(load_project(project_copy.root)))
    assert info["title"] == "Growth team" and info["files"]["catalog"] == "settings/metrics.yml"


def test_the_two_files_open_and_nothing_else_does(project, monkeypatch):
    from starlette.testclient import TestClient

    from metric_layer.devserver import app as app_module

    seen: list = []
    monkeypatch.setattr(app_module, "_editor", seen.append)
    app = app_module.create_app(Workspace.for_project(project), project=project, mcp=False, watch=False)
    with TestClient(app, base_url="http://localhost:4000") as client:
        for key in ("catalog", "predictions"):
            assert client.post("/api/open", json={"file": key}).status_code == 200
        assert seen == [project.root / "catalog.yml", project.predictions / "predictions.yml"]
        for bad in ("ml.yml", "../../etc/passwd", ["catalog"], None):
            assert client.post("/api/open", json={"file": bad}).status_code == 404
        assert client.post("/api/open", json={"file": "catalog", "metric": "spend"}).status_code == 400
    assert len(seen) == 2


# ---- the page ------------------------------------------------------------------------------


@pytest.mark.browser
def test_the_page_follows_the_grain(site, opened):  # noqa: F811
    o = opened()
    page = o.dashboard(site, "growth")
    assert page.title() == "Growth overview"  # the page's name, and nothing after it
    column = page.locator(".b-table th.spark-cell")
    assert column.inner_text().split("\n") == ["Trend:", "Weekly gross adds"]
    assert page.locator(".b-stat .spark").first.get_attribute("aria-label").startswith("Gross adds: 11 weeks")
    page.locator(".control-grain").get_by_role("button", name="Month").click()
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelector('.b-table th.spark-cell').textContent.includes('Monthly')")
    settle(page)
    assert column.inner_text().split("\n") == ["Trend:", "Monthly gross adds"]
    assert page.locator(".b-stat .spark").first.get_attribute("aria-label").startswith("Gross adds: 11 months")
    page.locator(".control-grain").get_by_role("button", name="Day").click()  # the page's own: back to the start
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelector('.b-table th.spark-cell').textContent.includes('Weekly')")
    settle(page)
    assert "grain" not in page.url


@pytest.mark.browser
def test_a_charts_title_follows_the_grain(site, opened):  # noqa: F811
    """The title the server says for the grain picked, on the card and in its menu; the file's again after."""
    o = opened()
    page = o.page

    def retitle(route):
        answer = route.fetch()
        body = answer.json()
        if (route.request.post_data_json or {}).get("grain") == "month":
            body["titles"] = {"title": "Gross adds by month"}
        route.fulfill(response=answer, json=body)

    page.route("**/api/dashboards/growth/blocks/4", retitle)
    o.dashboard(site, "growth")
    title = page.locator(".b-line h2")
    assert title.inner_text() == "Gross adds, actual and predicted"
    page.locator(".control-grain").get_by_role("button", name="Month").click()
    page.locator(".b-line h2", has_text="Gross adds by month").wait_for()
    page.locator(".control-grain").get_by_role("button", name="Week").click()
    page.locator(".b-line h2", has_text="Gross adds, actual and predicted").wait_for()


@pytest.mark.browser
def test_a_metrics_page_says_where_its_bookmark_and_forecast_are_set(site, opened):  # noqa: F811
    o = opened()
    page = o.page
    asked: list = []

    def answer(route):
        asked.append(route.request.post_data_json)
        route.fulfill(json={"opened": True, "path": "x"})

    page.route("**/api/open", answer)
    page.goto(f"{site}/metrics/gross_adds")
    facts = page.locator(".metric-facts")
    facts.wait_for()
    assert page.title() == "Gross adds · Metrics"
    assert facts.inner_text() == "Bookmarked in catalog.yml"
    facts.get_by_role("button", name="catalog.yml").click()
    page.goto(f"{site}/metrics/predicted_gross_adds")
    facts.wait_for()
    assert "Forecast set up in predictions/predictions.yml" in facts.inner_text()
    facts.get_by_role("button", name="predictions/predictions.yml").click()
    page.wait_for_timeout(100)
    assert asked == [{"file": "catalog"}, {"file": "predictions"}]
    # the list says the same on the mark and the tag
    page.goto(f"{site}/metrics")
    page.locator(".forecast-tag").first.wait_for()
    assert page.title() == "Metrics"
    assert page.locator(".forecast-tag").first.get_attribute("title") == "Forecast set up in predictions/predictions.yml"
    assert page.locator(".mrow .bookmark.on").first.get_attribute("title") == "Bookmarked in catalog.yml"
