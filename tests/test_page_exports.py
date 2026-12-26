"""The Exports view in a real browser (contract Part 11, D30.3; track PP-export).

Run with:  uv run --with playwright pytest -m browser tests/test_page_exports.py

`ml dev` serves a copy of the built template, and Chromium opens the Exports view: the nav
item, a card for each export, Download CSV, an export that left the build, a failing answer,
a build without exports, a role that may not explore, a phone and the dark theme.

The template has one export, so most tests answer the page's data here: `mock_api` is the one
place that stands in for /project's features.exports, GET /exports and GET
/exports/<name>.csv, with four exports (a view, HTML in a label, a table bigger than a
download). test_ml_dev_answers_for_itself takes ml dev's own answers and downloads the
template's export. Set MOCKED to False to let ml dev answer the others too; the tests that need
an answer ml dev wouldn't give (no exports, a failure, an export that has gone) put their own
answer on the page either way.

With ML_EXPORTS_SHOTS set to a folder, the page's screenshots are saved there.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from pathlib import Path

import pytest

from test_page import Opened, _serve, _stop

pytestmark = pytest.mark.browser

MOCKED = True  # False: ml dev's own /project, /exports and /exports/<name>.csv
SHOTS = Path(os.environ["ML_EXPORTS_SHOTS"]) if os.environ.get("ML_EXPORTS_SHOTS") else None

HTML_LABEL = "Spend <b>by day</b><img src=x onerror=alert(1)>"
EXPORTS = [
    {"name": "kpis_weekly", "saved_query": "kpis_by_week", "label": "Weekly KPIs by brand",
     "description": "Gross adds, spend and CPA by week and brand, for spreadsheets and BI tools.",
     "as": "table", "schema": "exports", "relation": "exports.kpis_weekly", "rows": 65,
     "columns": ["metric_time__week", "brand__name", "gross_adds", "spend", "cpa"],
     "dates": {"phrase": "last_13_weeks", "start": "2026-09-21", "end": "2026-12-18"},
     "download": "/exports/kpis_weekly.csv"},
    {"name": "cpa_by_brand", "saved_query": "cpa_by_brand", "label": "CPA by brand", "description": None,
     "as": "view", "schema": None, "relation": "cpa_by_brand", "rows": 5,
     "columns": ["brand__name", "gross_adds", "spend", "cpa"], "dates": None,
     "download": "/exports/cpa_by_brand.csv"},
    {"name": "channel_spend_daily", "saved_query": "spend_by_channel_day", "label": HTML_LABEL,
     "description": "<script>alert(2)</script>", "as": "table", "schema": "exports",
     "relation": "exports.channel_spend_daily", "rows": None,
     "columns": ["metric_time__day", "channel_group", "spend", "<i>gross_adds</i>"],
     "dates": {"phrase": "last_90_days", "start": "2026-09-20", "end": "2026-12-18"},
     "download": "/exports/channel_spend_daily.csv"},
    {"name": "visits_hourly", "saved_query": "visits_by_hour", "label": None, "description": None,
     "as": "table", "schema": "exports", "relation": "exports.visits_hourly", "rows": 2_400_000,
     "columns": ["metric_time__hour", "brand__name", "visits"], "dates": None,
     "download": "/exports/visits_hourly.csv"},
]
LIMITS = {"rows": 1_000_000, "bytes": 104_857_600, "seconds": 300}  # ml's own: 100 MB
CSV = "metric_time__week,brand__name,gross_adds,spend,cpa\n2026-12-14,Acme,120,3400.5,28.34\n"
JOBS_YML = "version: 1\njobs:\n  refresh:\n    steps: [ml build]\n"
GONE = "This export isn't in the current build. Reload the page."


def _json(route, body, status=200):
    route.fulfill(status=status, content_type="application/json", body=json.dumps(body))


def mock_project(target, **changes):
    """/project as ml dev answers it, with `changes` on top (features are merged)."""
    def answer(route):
        body = route.fetch().json()
        body["features"] = {**body.get("features", {}), **changes.get("features", {})}
        body.update({key: value for key, value in changes.items() if key != "features"})
        _json(route, body)
    target.route("**/api/project", answer)


def mock_exports(target, exports=EXPORTS, *, status=200, error=None):
    body = {"error": error, "code": "internal"} if error else {"exports": exports, "limits": LIMITS}
    target.route("**/api/exports", lambda route: _json(route, body, status))


def mock_api(context):
    """Four exports where the template has one (see MOCKED)."""
    mock_project(context, features={"exports": True}, today="2026-12-18")
    mock_exports(context)

    def csv(route):
        name = route.request.url.rsplit("/", 1)[-1]
        route.fulfill(status=200, body=CSV, headers={
            "Content-Type": "text/csv; charset=utf-8", "Content-Disposition": f'attachment; filename="{name}"'})
    context.route("**/api/exports/*.csv", csv)


@pytest.fixture(scope="module")
def exports_site(project, tmp_path_factory):
    """ml dev on a copy of the built template, with a job so that the nav has Jobs too."""
    root = tmp_path_factory.mktemp("page-exports") / "demo"
    shutil.copytree(project.root, root, ignore=shutil.ignore_patterns(".lock", "building"))
    (root / "jobs.yml").write_text(JOBS_YML, encoding="utf-8")
    process, base = _serve(root)
    yield base
    _stop(process)


@pytest.fixture
def opened(browser):
    made: list[Opened] = []

    def make(**options) -> Opened:
        o = Opened(browser, **options)
        made.append(o)
        if MOCKED:
            mock_api(o.context)
        return o

    yield make
    for each in made:
        each.close()


def _open(o: Opened, base: str):
    o.page.goto(f"{base}/exports")
    o.page.locator(".exports-item").first.wait_for(timeout=30_000)
    return o.page


def _shot(page, name: str) -> None:
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.wait_for_timeout(200)
        page.screenshot(path=str(SHOTS / name), full_page=True)


def test_the_nav_and_a_card_for_each_export(exports_site, opened):
    o = opened()
    page = _open(o, exports_site)

    # the sidebar: Dashboards, Metrics, Explore, Developers, Runs, with Developers lit; Exports is its third tab
    links = page.locator(".side-nav > ul > li > a, .side-nav .nav-row > a").all_inner_texts()
    order = ["Dashboards", "Metrics", "Explore", "Developers", "Runs"]
    assert links == [name for name in order if name in links], links
    assert links[0] == "Dashboards" and links[links.index("Developers") + 1] == "Runs", links
    assert page.locator(".side-nav [aria-current=page]").inner_text() == "Developers"
    tabs = page.get_by_role("navigation", name="Developers").get_by_role("link")
    assert [text.split("\n")[0] for text in tabs.all_inner_texts()] == ["Overview", "Tables", "Exports"]
    tab = tabs.nth(2)
    assert tab.get_attribute("aria-current") == "page" and tab.get_attribute("href") == "/exports"
    assert page.locator("h1").inner_text() == "Developers"
    assert page.title() == "Exports · Developers"

    # "Written" is the build's time, the one This computer's menu shows
    page.get_by_role("button", name="This computer").click()
    built = page.locator(".side-facts .built").inner_text().split(" · ")[0]
    page.keyboard.press("Escape")
    assert re.fullmatch(r"Built (today|\d{1,2} \w{3}), \d\d:\d\d", built), built
    stamp = page.locator(".exports-count").inner_text().split(" · built ")[1]
    assert re.fullmatch(r"\d{1,2} \w{3}, \d\d:\d\d", stamp) and stamp.endswith(built[-5:]), (stamp, built)
    assert page.locator(".exports-count").inner_text() == f"4 exports · built {stamp}"

    cards = page.locator(".exports-item")
    assert cards.count() == len(EXPORTS)
    assert [card.get_attribute("data-export") for card in cards.all()] == [each["name"] for each in EXPORTS]

    def facts(card) -> dict[str, str]:
        return dict(tuple(fact.inner_text().split("\n", 1)) for fact in card.locator(".exports-fact").all())

    weekly = cards.nth(0)
    assert weekly.locator("h2").inner_text() == "Weekly KPIs by brand"
    assert weekly.locator(".exports-kind").inner_text() == "table"
    assert weekly.locator(".exports-relation").inner_text() == "exports.kpis_weekly"
    assert weekly.locator(".exports-description").inner_text() == EXPORTS[0]["description"]
    assert facts(weekly) == {
        "Saved query": "kpis_by_week", "Rows": "65", "Dates": "Last 13 weeks · 21 Sep – 18 Dec",
        "Written": f"With the build of {stamp}"}
    assert weekly.locator(".exports-chip").all_inner_texts() == EXPORTS[0]["columns"]
    assert weekly.locator(".exports-notice").count() == 0

    # a view, without a schema, a description or dates
    view = cards.nth(1)
    assert view.locator(".exports-kind").inner_text() == "view"
    assert view.locator(".exports-relation").inner_text() == "cpa_by_brand"
    assert view.locator(".exports-description").count() == 0
    assert facts(view)["Dates"] == "All dates" and facts(view)["Rows"] == "5"

    # a label, a description and a column that hold HTML stay text; rows nobody counted aren't 0
    html = cards.nth(2)
    assert html.locator("h2").inner_text() == HTML_LABEL
    assert html.locator(".exports-description").inner_text() == "<script>alert(2)</script>"
    assert html.locator(".exports-chip").last.inner_text() == "<i>gross_adds</i>"
    assert page.locator(".exports b, .exports img, .exports script, .exports i").count() == 0
    assert facts(html)["Rows"] == "Unknown"
    assert facts(html)["Dates"] == "Last 90 days · 20 Sep – 18 Dec"

    # no label: the export's name; more rows than a download holds: said before the download
    big = cards.nth(3)
    assert big.locator("h2").inner_text() == "visits_hourly"
    assert facts(big)["Rows"] == "2,400,000"
    assert "first 1,000,000 rows" in big.locator(".exports-notice.warn").inner_text()

    # the cards beside the list
    side = page.locator(".exports-side").inner_text()
    assert "ml export" in side and "so that Last 13 weeks moves with today" in side
    assert "select * from exports.kpis_weekly" in side
    assert "A download stops at 1,000,000 rows, 100 MB or 5 minutes" in side
    assert o.dialogs == [] and o.errors == [], (o.dialogs, o.errors)
    _shot(page, "ml-dev-exports-1280.png")


def test_ml_dev_answers_for_itself(exports_site, browser):
    """Nothing stood in for: ml dev's own /project (features.exports from the build), GET
    /exports and the template's export, downloaded by the browser (D30.7: 65 rows)."""
    o = Opened(browser)
    try:
        page = _open(o, exports_site)
        assert page.get_by_role("navigation", name="Developers").get_by_role("link", name="Exports").count() == 1
        card = page.locator(".exports-item")
        assert card.count() == 1 and card.get_attribute("data-export") == "kpis_weekly"
        assert card.locator("h2").inner_text() == "Weekly KPIs by brand"
        assert card.locator(".exports-relation").inner_text() == "exports.kpis_weekly"
        assert card.locator(".exports-chip").all_inner_texts() == EXPORTS[0]["columns"]
        facts = dict(tuple(fact.inner_text().split("\n", 1)) for fact in card.locator(".exports-fact").all())
        assert (facts["Rows"], facts["Dates"]) == ("65", "Last 13 weeks · 21 Sep – 18 Dec")
        assert "A download stops at 1,000,000 rows, 100 MB or 5 minutes" in page.locator(".exports-side").inner_text()
        with page.expect_download(timeout=30_000) as started:
            card.locator(".exports-download").click()
        lines = Path(started.value.path()).read_text(encoding="utf-8").splitlines()
        assert lines[0] == "metric_time__week,brand__name,gross_adds,spend,cpa" and len(lines) == 66
        assert lines[1].startswith("2026-09-21,Aurora,")
        assert o.dialogs == [] and o.errors == [], (o.dialogs, o.errors)
        _shot(page, "ml-dev-exports-template-1280.png")
    finally:
        o.close()


def test_download_csv_is_a_link_the_browser_follows(exports_site, opened):
    o = opened()
    page = _open(o, exports_site)
    link = page.locator('.exports-item[data-export="kpis_weekly"] .exports-download')
    assert link.inner_text() == "Download CSV"
    assert link.get_attribute("href") == "/api/exports/kpis_weekly.csv"
    assert link.get_attribute("download") is not None
    assert link.get_attribute("aria-label") == "Download CSV: Weekly KPIs by brand"
    with page.expect_download(timeout=30_000) as started:
        link.click()
    download = started.value
    assert download.suggested_filename == "kpis_weekly.csv"
    assert download.url == f"{exports_site}/api/exports/kpis_weekly.csv"
    if not MOCKED:  # Chromium cancels a download whose answer the test made up, once it has started
        assert Path(download.path()).read_text(encoding="utf-8").startswith("metric_time__week,")
    # the page stays where it was, with nothing said
    assert page.url == f"{exports_site}/exports"
    assert page.locator(".exports-item").count() == len(EXPORTS)
    assert page.locator(".exports-notice.bad").count() == 0
    assert link.get_attribute("aria-busy") is None
    # by the keyboard too
    link.focus()
    with page.expect_download(timeout=30_000) as again:
        page.keyboard.press("Enter")
    assert again.value.suggested_filename == "kpis_weekly.csv"
    assert o.dialogs == [] and o.errors == [], (o.dialogs, o.errors)


def test_an_export_that_left_the_build_says_so(exports_site, opened):
    """The build changed while the page was open: the server answers 404 for the file. The page
    asks for the list first, so the card says it and the browser never shows the 404."""
    o = opened()
    page = _open(o, exports_site)
    mock_exports(page, [each for each in EXPORTS if each["name"] != "kpis_weekly"])
    page.route("**/api/exports/kpis_weekly.csv", lambda route: _json(
        route, {"error": "No export named kpis_weekly in this build.", "code": "not_found"}, 404))
    card = page.locator('.exports-item[data-export="kpis_weekly"]')
    downloads: list = []
    page.on("download", downloads.append)
    card.locator(".exports-download").click()
    alert = card.get_by_role("alert")
    alert.wait_for(timeout=30_000)
    assert alert.inner_text().split("\n") == ["exports.kpis_weekly", GONE]
    assert card.locator(".exports-download").is_hidden()
    page.wait_for_timeout(300)
    assert downloads == [] and not any(url.endswith(".csv") for url in o.requests), o.requests
    assert page.url == f"{exports_site}/exports"
    # the other exports still download
    with page.expect_download(timeout=30_000) as started:
        page.locator('.exports-item[data-export="cpa_by_brand"] .exports-download').click()
    assert started.value.suggested_filename == "cpa_by_brand.csv"
    assert o.dialogs == [] and o.errors == [], (o.dialogs, o.errors)


def test_a_download_while_the_server_fails_says_why(exports_site, opened):
    o = opened()
    page = _open(o, exports_site)
    mock_exports(page, status=500, error="The warehouse didn't answer.")
    card = page.locator('.exports-item[data-export="kpis_weekly"]')
    card.locator(".exports-download").click()
    alert = card.get_by_role("alert")
    alert.wait_for(timeout=30_000)
    assert alert.inner_text() == "The warehouse didn't answer."
    assert card.locator(".exports-download").is_visible()  # try again once it answers
    assert not any(url.endswith(".csv") for url in o.requests), o.requests
    mock_exports(page)
    with page.expect_download(timeout=30_000) as started:
        card.locator(".exports-download").click()
    assert started.value.suggested_filename == "kpis_weekly.csv"
    assert card.get_by_role("alert").count() == 0


def test_a_failing_list_shows_the_servers_error(exports_site, opened):
    o = opened()
    mock_exports(o.page, status=500, error="exports.yml couldn't be read.")
    o.page.goto(f"{exports_site}/exports")
    error = o.page.locator(".page > .error[role=alert]")
    error.wait_for(timeout=30_000)
    assert error.inner_text() == "exports.yml couldn't be read."
    assert o.page.locator(".exports-item").count() == 0
    # Developers stays in the sidebar: the build has exports, the answer failed
    assert o.page.locator(".side-nav").get_by_role("link", name="Developers").count() == 1
    assert o.dialogs == []


def test_no_exports_at_all(exports_site, opened):
    o = opened()
    mock_exports(o.page, [])
    o.page.goto(f"{exports_site}/exports")
    none = o.page.locator(".exports-none")
    none.wait_for(timeout=30_000)
    text = none.inner_text()
    assert text.startswith("No exports yet\nAdd an exports: block to a saved query and run ml build:")
    assert "export_as: table" in text
    assert o.page.locator(".exports-item, .exports-side, .exports-count").count() == 0
    assert o.page.locator("h1").inner_text() == "Developers"
    assert o.page.get_by_role("navigation", name="Developers").locator("[aria-current=page]").inner_text().split("\n")[0] == "Exports"
    assert o.dialogs == [] and o.errors == [], (o.dialogs, o.errors)


@pytest.mark.parametrize("project_says", [{"features": {"exports": False}}, {"can": {"explore": False}}],
                         ids=["feature-off", "may-not-explore"])
def test_without_the_feature_or_the_role_there_is_no_exports_page(exports_site, opened, project_says):
    o = opened()
    mock_project(o.page, **project_says)
    asked: list[str] = []
    o.page.on("request", lambda request: asked.append(request.url) if "/api/exports" in request.url else None)
    o.page.goto(f"{exports_site}/exports")
    o.page.get_by_text("Nothing here. Pick a page from the menu.").wait_for(timeout=30_000)
    links = o.page.locator(".side-nav > ul > li > a, .side-nav .nav-row > a").all_inner_texts()
    assert "Dashboards" in links and "Exports" not in links, links
    if "Developers" in links:  # the feature is off, the role may explore: Developers keeps its other tabs
        o.page.locator(".side-nav").get_by_role("link", name="Developers").click()
        o.page.get_by_role("navigation", name="Developers").wait_for()
        assert [text.split("\n")[0] for text in o.page.get_by_role("navigation", name="Developers").get_by_role("link").all_inner_texts()] == ["Overview", "Tables"]
    assert o.page.locator(".exports").count() == 0 and asked == []
    assert o.dialogs == [] and o.errors == [], (o.dialogs, o.errors)


def test_a_phone_has_the_same_cards_and_nothing_scrolls_sideways(exports_site, opened):
    o = opened(width=390, height=844)
    page = _open(o, exports_site)
    assert page.locator(".exports-item").count() == len(EXPORTS)
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    # one column: every card is as wide as the page allows, the side cards after the exports
    boxes = [card.bounding_box() for card in page.locator(".exports-card").all()]
    assert len(boxes) == len(EXPORTS) + 3
    assert all(box["x"] == boxes[0]["x"] and box["width"] == boxes[0]["width"] for box in boxes), boxes
    assert [box["y"] for box in boxes] == sorted(box["y"] for box in boxes)
    assert all(box["x"] >= 0 and box["x"] + box["width"] <= 390 for box in boxes)
    button = page.locator(".exports-download").first.bounding_box()
    assert button["height"] >= 44  # a finger's target
    # the sidebar is a sheet, with Developers lit in it; its tabs stay on the page
    page.get_by_role("button", name="Open menu").click()
    assert page.get_by_role("dialog", name="Menu").locator(".side-nav [aria-current=page]").inner_text() == "Developers"
    page.keyboard.press("Escape")
    assert page.get_by_role("navigation", name="Developers").locator("[aria-current=page]").inner_text().split("\n")[0] == "Exports"
    assert o.dialogs == [] and o.errors == [], (o.dialogs, o.errors)
    _shot(page, "ml-dev-exports-390.png")


def test_the_dark_theme(exports_site, opened):
    o = opened(scheme="dark")
    page = _open(o, exports_site)
    colour = "(node) => getComputedStyle(node).backgroundColor"
    assert page.locator(".exports-item").first.evaluate(colour) == "rgb(23, 26, 32)"  # --card, dark
    assert page.locator(".exports-kind").first.evaluate(colour) == "rgb(35, 40, 48)"
    assert page.locator(".exports-notice.warn").evaluate(colour) == "rgb(51, 40, 15)"
    assert page.locator(".exports-pre").first.evaluate(colour) == "rgb(28, 32, 39)"
    assert page.locator(".exports-item h2").first.evaluate("(node) => getComputedStyle(node).color") == "rgb(242, 244, 247)"
    assert o.dialogs == [] and o.errors == [], (o.dialogs, o.errors)
    _shot(page, "ml-dev-exports-1280-dark.png")
