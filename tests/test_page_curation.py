"""The catalog on the page, in a real browser (track PD5+: Part 11's D25, Part 12's NEW-5 and NEW-14).

Run with:  uv run --with playwright pytest tests/test_page_curation.py -m browser

`ml dev` serves a copy of the built template (9 metrics, 4 featured, 3 categories, 13 models
and seeds) and a copy of the 500-metric big_catalog project, and Chromium opens them.
ML_TODAY is 2026-12-18 (conftest). Every test runs at 1280 and 390 px, in light and in dark,
and ends with no console error. As in test_page.py, when Playwright's package is newer than
the Chromium in its cache, the newest cached headless Chromium is used, or the one
ML_BROWSER_EXECUTABLE names.

What is here:
- the Metrics list opens on Featured; the switch changes the link and the list; stars;
- kind tiles filter and clear; category headings and counts; category chips filter;
- search ranks and says why ("synonym: new signups"); `/`, the arrows and Enter;
- facets narrow (chips at 1280 px, the Filters sheet at 390 px); pages of 50;
- a metric's page: About, Related metrics, Used by, Example query with Copy, the badges;
- the shared picker (mounted from a test-only page, the way test_page.py serves its plug-in):
  it opens on Featured, All metrics is one click away, the keyboard, the format lock;
- the Models page: FACT and DIM labels, tiles, search; a model's page: links out and in, the
  metrics defined on it, Open the file's Copy path, and the sections other tracks register.
"""

from __future__ import annotations

import json
import re
import shutil
import signal
import urllib.parse
import urllib.request
from pathlib import Path

import pytest
from test_web import free_port, start_ml_dev, wait_for

pytestmark = pytest.mark.browser

# The page's root: everything is drawn inside #ml's shadow root.
ROOT = "document.getElementById('ml').shadowRoot"
FEATURED = {"gross_adds", "predicted_gross_adds", "spend", "cpa"}  # the template's catalog.yml
SHAPES = [(1280, "light"), (1280, "dark"), (390, "light"), (390, "dark")]


# ---- the browser and the servers ----------------------------------------------------------


# `browser` is tests/conftest.py's: one Playwright for every browser test file in a run.


def _serve(source: Path, folder: Path):
    root = folder / "demo"
    shutil.copytree(source, root, ignore=shutil.ignore_patterns(".lock", "building"))
    port = free_port()
    process = start_ml_dev(root, port)
    wait_for(port, process)
    return process, f"http://127.0.0.1:{port}"


def _stop(process) -> None:
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=10)
    except Exception:  # noqa: BLE001 - it didn't stop in time: stop it for good
        process.kill()


@pytest.fixture(scope="module")
def site(project, tmp_path_factory):
    """ml dev on a copy of the built template."""
    process, base = _serve(project.root, tmp_path_factory.mktemp("curation"))
    yield base
    _stop(process)


@pytest.fixture(scope="module")
def big_site(big_catalog, tmp_path_factory):
    """ml dev on a copy of the 500-metric project (tags, owners, synonyms, certified, hidden)."""
    process, base = _serve(big_catalog.root, tmp_path_factory.mktemp("curation-big"))
    yield base
    _stop(process)


class Opened:
    """A page at one width and theme, with its console errors and its requests."""

    def __init__(self, browser, width: int, scheme: str):
        self.width = width
        self.scheme = scheme
        self.phone = width < 641
        self.context = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme)
        self.context.grant_permissions(["clipboard-read", "clipboard-write"])
        self.page = self.context.new_page()
        self.errors: list[str] = []
        self.requests: list[str] = []
        self.page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("request", lambda r: self.requests.append(r.url))


@pytest.fixture(params=SHAPES, ids=[f"{width}-{scheme}" for width, scheme in SHAPES])
def opened(request, browser):
    width, scheme = request.param
    made = Opened(browser, width, scheme)
    yield made
    made.context.close()


def api(base: str, path: str) -> dict:
    with urllib.request.urlopen(f"{base}/api{path}", timeout=30) as response:
        return json.load(response)


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def names(page) -> list[str]:
    """The metrics listed, in order."""
    return page.evaluate(f"[...{ROOT}.querySelectorAll('.catalog-table tr[data-name]')].map((row) => row.dataset.name)")


def listed(page, count: int) -> None:
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.catalog-table tr[data-name]').length === {count}")


def location(page) -> str:
    return page.evaluate("location.pathname + location.search")


def fits(o: Opened) -> bool:
    """Nothing is wider than the window."""
    return o.page.evaluate("document.documentElement.scrollWidth") <= o.width


def focused(page) -> str | None:
    return page.evaluate(f"{ROOT}.activeElement ? ({ROOT}.activeElement.getAttribute('aria-label') || {ROOT}.activeElement.textContent) : null")


def tiles(page) -> list[str]:
    return [squash(text) for text in page.locator(".tiles .tile").all_inner_texts()]


def theme(page) -> str:
    """The theme the page is drawn in ("light" or "dark"): it follows the system's."""
    return page.evaluate(f"getComputedStyle({ROOT}.querySelector('.ml')).getPropertyValue('--theme').trim()")


# ---- the Metrics list: Featured, tiles, categories --------------------------------------------


def test_the_list_opens_on_featured_and_the_switch_changes_the_link_and_the_list(site, opened):
    o, page = opened, opened.page
    page.goto(f"{site}/metrics")
    listed(page, 4)
    assert set(names(page)) == FEATURED
    assert page.evaluate(f"{ROOT}.querySelector('link[data-ml-catalog]') !== null")
    assert page.locator(".head .description").inner_text() == "9 metrics, 4 featured, in 3 categories."
    assert squash(page.locator(".showing").inner_text()) == "Showing 4 of 9 metrics"
    switch = page.get_by_role("group", name="Which metrics to list")
    featured, everything = switch.get_by_role("button", name="Featured"), switch.get_by_role("button", name="All metrics")
    assert [squash(text) for text in switch.get_by_role("button").all_inner_texts()] == ["Featured 4", "All metrics 9"]
    assert featured.get_attribute("aria-pressed") == "true" and everything.get_attribute("aria-pressed") == "false"
    assert page.locator(".category-name").all_inner_texts() == ["Growth", "Marketing"]  # Currencies has nothing featured
    assert location(page) == "/metrics"
    assert theme(page) == o.scheme

    everything.click()
    listed(page, 9)
    assert location(page) == "/metrics?set=all"
    assert everything.get_attribute("aria-pressed") == "true"
    assert page.locator(".category-name").all_inner_texts() == ["Growth", "Marketing", "Currencies"]
    assert [squash(text) for text in page.locator(".category-heading").all_inner_texts()] == ["Growth 3", "Marketing 4", "Currencies 2"]
    assert squash(page.locator(".showing").inner_text()) == "Showing 9 of 9 metrics"
    # the server's order: catalog.yml's categories, and its listing inside each
    assert names(page)[:3] == ["gross_adds", "predicted_gross_adds", "gross_billings"]
    # a star on every row: filled for the featured ones, each saying where the setting comes from
    stars = page.locator(".catalog-table tr[data-name] .star")
    assert stars.count() == 9
    assert sorted(stars.evaluate_all("(all) => all.map((each) => each.getAttribute('aria-label'))")) == ["Featured"] * 4 + ["Not featured"] * 5
    star = page.locator(".catalog-table tr[data-name='gross_adds'] .star")
    assert star.get_attribute("role") == "img" and star.get_attribute("title") == "Featured: set in catalog.yml"
    assert "on" in star.get_attribute("class").split()
    assert page.locator(".catalog-table tr[data-name='gross_billings'] .star.on").count() == 0
    assert page.locator(".catalog-table .star").evaluate_all("(all) => all.every((each) => each.tagName === 'SPAN')")  # an indicator, not a button
    assert fits(o)

    # the choice is in the link: a reload draws All metrics again, and Back returns to Featured
    page.reload()
    listed(page, 9)
    assert page.get_by_role("button", name="All metrics").get_attribute("aria-pressed") == "true"
    page.get_by_role("group", name="Which metrics to list").get_by_role("button", name="Featured").click()
    listed(page, 4)
    assert location(page) == "/metrics"
    page.go_back()
    listed(page, 9)
    assert location(page) == "/metrics?set=all"
    assert o.errors == []


def test_nothing_featured_hides_the_switch_and_lists_every_metric(site, opened):
    o, page = opened, opened.page

    def none(route):
        response = route.fetch()
        body = response.json()
        if "featured=true" in route.request.url:
            body.update(metrics=[], total=0)
        body["featured"] = 0
        body["facets"]["featured"] = [["true", 0], ["false", body["all"]]]
        for metric in body["metrics"]:
            metric.update(featured=False, featuredFrom=None)
        route.fulfill(response=response, json=body)
    page.route("**/api/metrics?*", none)
    page.goto(f"{site}/metrics")
    listed(page, 9)
    assert page.get_by_role("group", name="Which metrics to list").count() == 0
    assert page.locator(".head .description").inner_text() == "9 metrics, in 3 categories."
    assert page.locator(".catalog-table .star.on").count() == 0
    assert o.errors == []


def test_the_list_opens_on_featured_again_when_the_project_starts_featuring(site, opened):
    """Review, finding 2: the page learnt the project featured nothing; once it
    features metrics again (catalog.yml changed, an override) the list asks for the
    featured ones, never labels every metric Featured. No reload in between, so the
    page keeps what it learnt."""
    o, page = opened, opened.page

    def none(route):
        response = route.fetch()
        body = response.json()
        if "featured=true" in route.request.url:
            body.update(metrics=[], total=0)
        body["featured"] = 0
        body["facets"]["featured"] = [["true", 0], ["false", body["all"]]]
        route.fulfill(response=response, json=body)
    page.route("**/api/metrics?*", none)
    page.goto(f"{site}/metrics")
    listed(page, 9)
    page.evaluate("window.stillHere = true")
    page.unroute("**/api/metrics?*", none)
    tabs = page.get_by_role("navigation", name="Sections")
    tabs.get_by_role("link", name="Models").click()
    page.locator(".models-table").wait_for()
    tabs.get_by_role("link", name="Metrics").click()
    listed(page, 4)
    assert page.evaluate("window.stillHere") is True  # the same page: its module state is what was tested
    switch = page.get_by_role("group", name="Which metrics to list")
    assert switch.get_by_role("button", name=re.compile("^Featured")).get_attribute("aria-pressed") == "true"
    assert page.locator("section.catalog-card").get_attribute("aria-label") == "Featured metrics"
    assert o.errors == []


def test_a_kind_tile_filters_and_a_second_click_clears(site, opened):
    o, page = opened, opened.page
    page.goto(f"{site}/metrics?set=all")
    listed(page, 9)
    assert tiles(page) == ["All 9", "Simple 8", "Ratio 1"]
    group = page.get_by_role("group", name="Kind", exact=True)
    assert group.get_by_role("button", name="All").get_attribute("aria-pressed") == "true"
    assert all(box["height"] >= 44 for box in page.locator(".tiles .tile").evaluate_all("(all) => all.map((each) => each.getBoundingClientRect().toJSON())"))
    ratio = group.get_by_role("button", name="Ratio")
    ratio.click()
    listed(page, 1)
    assert names(page) == ["cpa"] and location(page) == "/metrics?set=all&kind=ratio"
    assert ratio.get_attribute("aria-pressed") == "true"
    assert squash(page.locator(".showing").inner_text()) == "Showing 1 of 9 metrics"
    assert tiles(page) == ["All 9", "Simple 8", "Ratio 1"]  # the counts don't follow the tiles' own filter
    ratio.click()
    listed(page, 9)
    assert location(page) == "/metrics?set=all" and ratio.get_attribute("aria-pressed") == "false"

    # the counts follow the Featured switch
    page.get_by_role("group", name="Which metrics to list").get_by_role("button", name="Featured").click()
    listed(page, 4)
    assert tiles(page) == ["All 4", "Simple 3", "Ratio 1"]
    # and the search: a kind the project has stays on the row, empty, so the row doesn't jump
    page.get_by_label("Search metrics").fill("predicted")
    page.wait_for_function(f"() => {ROOT}.querySelector('.tiles .tile[data-value=ratio]')?.disabled === true")
    assert tiles(page) == ["All 1", "Simple 1", "Ratio 0"]
    assert fits(o) and o.errors == []


def test_category_chips_filter_and_headings_go_while_searching(site, opened):
    o, page = opened, opened.page
    page.goto(f"{site}/metrics?set=all")
    listed(page, 9)
    assert page.locator(".catalog-table .category-chip").count() == 0  # the headings say it
    page.get_by_label("Search metrics").fill("spend")
    page.locator(".match-note").first.wait_for()
    found = api(site, "/metrics?search=spend")
    listed(page, found["total"])
    assert names(page) == [metric["name"] for metric in found["metrics"]]  # ranked, as the server ranks
    assert names(page)[0] == "spend"
    assert page.locator(".category-name").count() == 0
    assert page.locator(".catalog-table tr[data-name] .category-chip").count() == found["total"]
    assert page.locator(".head .description").inner_text() == f'9 metrics · {found["total"]} match "spend"'
    # the switch and the tiles stay while searching
    assert page.get_by_role("group", name="Which metrics to list").count() == 1 and page.locator(".tiles .tile").count() >= 2
    chip = page.locator(".catalog-table tr[data-name='spend']").get_by_role("button", name="Category: Marketing")
    chip.click()
    page.wait_for_function("() => location.search.includes('category=Marketing')")
    inside = api(site, "/metrics?search=spend&category=Marketing")
    listed(page, inside["total"])
    assert set(names(page)) == {metric["name"] for metric in inside["metrics"]}
    assert all(metric["category"] == "Marketing" for metric in inside["metrics"])
    chip = page.locator(".catalog-table tr[data-name='spend']").get_by_role("button", name="Category: Marketing")
    assert chip.get_attribute("aria-pressed") == "true"
    if not o.phone:
        assert squash(page.locator("[data-facet=category]").inner_text()) == "Category: Marketing"
    chip.click()
    listed(page, found["total"])
    assert "category" not in location(page)
    assert fits(o) and o.errors == []


# ---- search, the keyboard, facets and pages (the 500-metric project) ---------------------------


def test_search_ranks_says_why_and_the_keyboard_opens_a_metric(big_site, opened):
    o, page = opened, opened.page
    page.goto(f"{big_site}/metrics?set=all")
    listed(page, 50)
    whole = api(big_site, "/metrics?limit=1")["all"]
    assert whole > 400
    # `/` focuses the search, from anywhere that isn't a field
    assert focused(page) != "Search metrics"
    page.keyboard.press("/")
    assert focused(page) == "Search metrics"
    page.keyboard.type("new signups")
    page.locator(".match-note", has_text="synonym: new signups").first.wait_for()
    found = api(big_site, "/metrics?search=new+signups")
    listed(page, min(50, found["total"]))
    assert names(page) == [metric["name"] for metric in found["metrics"]]
    verb = "matches" if found["total"] == 1 else "match"
    assert page.locator(".head .description").inner_text() == f'{whole} metrics · {found["total"]} {verb} "new signups"'
    assert page.get_by_label("Search metrics").input_value() == "new signups"  # typing "/" in the field is typing
    first = page.locator(".catalog-table tr[data-name]").first
    assert "synonym: new signups" in first.locator(".match-note").all_inner_texts()
    assert location(page) == "/metrics?set=all&search=new+signups"

    # an exact name comes first, with its reasons
    page.get_by_label("Search metrics").fill("churn_metric_056")
    page.wait_for_function(f"() => {ROOT}.querySelector('.catalog-table tr[data-name]')?.dataset.name === 'churn_metric_056'")
    assert "name" in page.locator(".catalog-table tr[data-name]").first.locator(".match-note").all_inner_texts()
    assert page.locator(".catalog-table tr[data-name='churn_metric_056'] .badge.certified").count() == 1  # 56 is certified
    assert page.locator(".catalog-table tr[data-name='churn_metric_056'] mark").count() >= 1

    # the arrows move a visible outline; Enter opens that metric
    page.get_by_label("Search metrics").fill("churn")
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.catalog-table tr[data-name]').length === 50 && {ROOT}.querySelector('.catalog-table tr.active')")
    order = names(page)
    active = f"{ROOT}.querySelector('.catalog-table tr.active')?.dataset.name"
    assert page.evaluate(active) == order[0]  # the best match, so Enter alone opens it
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    assert page.evaluate(active) == order[2]
    page.keyboard.press("ArrowUp")
    assert page.evaluate(active) == order[1]
    assert page.locator(".catalog-table tr.active").count() == 1
    if not o.phone:
        assert page.locator(".catalog-table tr.active").evaluate("(row) => getComputedStyle(row).outlineStyle") == "solid"
    assert focused(page) == "Search metrics"  # the focus stays in the field: typing goes on
    page.keyboard.press("Enter")
    page.wait_for_function(f"() => location.pathname === '/metrics/{order[1]}'")
    page.locator("h1", has_text="Churn metric").wait_for()
    # Back returns to the search as it was
    page.go_back()
    listed(page, 50)
    assert page.get_by_label("Search metrics").input_value() == "churn"
    assert fits(o) and o.errors == []


def test_searching_on_featured_says_what_all_metrics_holds(big_site, opened):
    o, page = opened, opened.page
    page.goto(f"{big_site}/metrics")
    featured = api(big_site, "/metrics?featured=true")["total"]
    listed(page, featured)
    page.get_by_label("Search metrics").fill("churn")
    found = api(big_site, "/metrics?search=churn&featured=true")
    counts = dict(found["facets"]["featured"])
    assert counts["false"] > 0
    more = page.get_by_role("button", name=f'{counts["false"]} more in All metrics')
    if found["total"] == 0:
        more = page.get_by_role("button", name=re.compile(r"match(es)? in All metrics"))
    more.wait_for()
    assert page.get_by_role("group", name="Which metrics to list").count() == 1  # the switch stays while searching
    more.click()
    listed(page, min(50, counts.get("true", 0) + counts["false"]))
    assert location(page) == "/metrics?search=churn&set=all"
    assert o.errors == []


def test_facets_narrow_the_list(big_site, opened):
    o, page = opened, opened.page
    page.goto(f"{big_site}/metrics?set=all")
    listed(page, 50)
    whole = api(big_site, "/metrics?limit=1")
    finance = api(big_site, "/metrics?tag=finance&limit=1")
    both = api(big_site, "/metrics?tag=finance&certified=true&limit=1")
    assert 0 < both["total"] < finance["total"] < whole["total"]
    if o.phone:
        # one Filters button opens a sheet with every facet; Certified stays beside it
        assert page.locator("[data-facet=tag]").is_hidden()
        page.get_by_role("button", name="Filters").click()
        sheet = page.get_by_role("dialog", name="Filters")
        assert sheet.evaluate("(node) => getComputedStyle(node).position") == "fixed"
        assert [text for text in sheet.locator(".filters-heading").all_inner_texts()][:2] == ["Category", "Tags"]
        sheet.get_by_role("button", name=re.compile(r"^finance")).click()
        show = sheet.get_by_role("button", name=f'Show {finance["total"]} metrics')
        show.wait_for()
        assert "tag=finance" not in location(page)  # nothing changes until the button is pressed
        show.click()
    else:
        assert [squash(text) for text in page.locator(".facet-chip").all_inner_texts()] == ["Category", "Tags", "Semantic model", "Format", "Kind"]
        assert page.locator("[data-facet=group]").count() == 0  # no groups in this project: nothing to offer
        page.locator("[data-facet=tag]").click()
        options = page.get_by_role("listbox", name="Tags").get_by_role("option")
        assert [squash(text) for text in options.all_inner_texts()] == [f"{tag} {n}" for tag, n in whole["facets"]["tags"]]
        options.filter(has_text="finance").click()
    page.wait_for_function("() => location.search.includes('tag=finance')")
    page.wait_for_function(f"() => {ROOT}.querySelector('.showing').textContent.startsWith('Showing {finance['total']} of')")
    assert location(page) == "/metrics?set=all&tag=finance"
    assert all("finance" in metric["tags"] for metric in api(big_site, "/metrics?tag=finance")["metrics"])
    if not o.phone:
        assert squash(page.locator("[data-facet=tag]").inner_text()) == "Tags: finance"
    # a switch narrows further; Certified shows as a badge on every row left
    certified = page.locator(".facet-switch[data-switch=certified]")
    assert squash(certified.inner_text()) == f'Certified {finance["facets"]["certified"]}'
    certified.click()
    page.wait_for_function(f"() => {ROOT}.querySelector('.showing').textContent.startsWith('Showing {both['total']} of')")
    assert location(page) == "/metrics?set=all&tag=finance&certified=true"
    assert page.locator(".facet-switch[data-switch=certified]").get_attribute("aria-pressed") == "true"
    rows = page.locator(".catalog-table tr[data-name]").count()
    assert rows == min(50, both["total"]) and page.locator(".catalog-table tr[data-name] .badge.certified").count() == rows
    # a reload keeps the filters; Clear all takes them away
    page.reload()
    page.wait_for_function(f"() => {ROOT}.querySelector('.showing')?.textContent.startsWith('Showing {both['total']} of')")
    page.get_by_role("button", name="Clear all").click()
    page.wait_for_function(f"() => {ROOT}.querySelector('.showing').textContent.startsWith('Showing {whole['total']} of')")
    assert location(page) == "/metrics?set=all"
    assert fits(o) and o.errors == []


def test_the_list_pages_by_50(big_site, opened):
    o, page = opened, opened.page
    page.goto(f"{big_site}/metrics?set=all")
    listed(page, 50)
    total = api(big_site, "/metrics?limit=1")["total"]
    pager = page.get_by_role("navigation", name="Pages")
    assert squash(pager.locator("span").first.inner_text()) == f"1 – 50 of {total} metrics · 50 a page"
    assert pager.get_by_role("button", name="Previous").is_disabled()
    first = names(page)
    pager.get_by_role("button", name="Next").click()
    page.wait_for_function(f"() => {ROOT}.querySelector('.catalog-table tr[data-name]')?.dataset.name !== '{first[0]}'")
    assert location(page) == "/metrics?set=all&page=2"
    assert any(url.endswith("/api/metrics?limit=50&cursor=50") for url in o.requests)
    second = names(page)
    assert len(second) == 50 and not set(first) & set(second)
    assert second == [metric["name"] for metric in api(big_site, "/metrics?limit=50&cursor=50")["metrics"]]
    assert squash(page.get_by_role("navigation", name="Pages").locator("span").first.inner_text()) == f"51 – 100 of {total} metrics · 50 a page"
    # the page is in the link; a filter starts again from the first page
    page.reload()
    page.wait_for_function(f"() => {ROOT}.querySelector('.catalog-table tr[data-name]')?.dataset.name === '{second[0]}'")
    page.get_by_role("navigation", name="Pages").get_by_role("button", name="Previous").click()
    page.wait_for_function(f"() => {ROOT}.querySelector('.catalog-table tr[data-name]')?.dataset.name === '{first[0]}'")
    assert location(page) == "/metrics?set=all"
    # hidden metrics are in no list
    assert all(metric["name"] != "visit_metric_003" for metric in api(big_site, "/metrics?search=visit_metric_003")["metrics"])
    assert "visit_metric_003" not in first + second
    assert fits(o) and o.errors == []


# ---- a metric's page ------------------------------------------------------------------------


def test_a_metrics_page_shows_about_related_used_by_and_an_example(site, big_site, opened):
    o, page = opened, opened.page
    page.goto(f"{site}/metrics/cpa")
    page.locator(".describe-grid").wait_for()
    cards = page.locator(".describe-grid .describe-card")
    assert cards.locator("h2").all_inner_texts() == ["About", "Related metrics", "Used by", "Example query"]
    about = cards.filter(has=page.get_by_role("heading", name="About"))
    assert squash(about.locator(".describe-row").filter(has_text="Category").inner_text()) == "Category Marketing"
    related = cards.filter(has=page.get_by_role("heading", name="Related metrics"))
    assert squash(related.locator(".describe-item").first.inner_text()) == "Gross adds gross_adds an input"
    used = cards.filter(has=page.get_by_role("heading", name="Used by"))
    assert used.get_by_role("link").all_inner_texts() == ["Channels and brands", "Growth overview"]
    # the example, each with Copy
    detail = api(site, "/metrics/cpa")
    example = cards.filter(has=page.get_by_role("heading", name="Example query"))
    assert example.locator("pre").all_inner_texts() == [
        detail["example"]["command"],
        json.dumps({key: detail["example"][key] for key in ("metrics", "group_by", "grain", "dates")}, separators=(",", ":")),
    ]
    example.get_by_role("button", name="Copy: In a terminal").click()
    page.locator(".toast", has_text="Command copied.").wait_for()
    assert page.evaluate("navigator.clipboard.readText()") == detail["example"]["command"] == "ml query cpa --by brand__name --grain month --dates last_12_months"
    example.get_by_role("button", name="Copy: For Claude (MCP arguments)").click()
    page.locator(".toast", has_text="Arguments copied.").wait_for()
    assert json.loads(page.evaluate("navigator.clipboard.readText()"))["metrics"] == ["cpa"]
    # the star beside the title; no Certified badge on a metric that isn't
    assert page.locator("h1 .star.on").get_attribute("aria-label") == "Featured"
    assert page.locator("h1 .badge.certified").count() == 0
    # a related metric is a link; the metric links to its model's page, which links back
    related.get_by_role("link", name="Gross adds").click()
    page.wait_for_function("() => location.pathname === '/metrics/gross_adds'")
    page.locator(".describe-grid").wait_for()
    used = page.locator(".describe-card").filter(has=page.get_by_role("heading", name="Used by"))
    assert "predicted_gross_adds" in used.inner_text()  # what predicts it
    page.locator(".describe-row").filter(has_text="Model").get_by_role("link", name="fct_marketing").click()
    page.wait_for_function("() => location.pathname === '/models/fct_marketing'")
    page.locator(".model-card").first.wait_for()
    page.locator(".model-card").get_by_role("link", name="CPA").click()
    page.wait_for_function("() => location.pathname === '/metrics/cpa'")
    assert fits(o)

    # synonyms, owner, tags and the Certified badge, on the big catalog
    page.goto(f"{big_site}/metrics/signup_metric_000")
    page.locator(".describe-grid").wait_for()
    about = page.locator(".describe-card").filter(has=page.get_by_role("heading", name="About"))
    rows = {squash(row.split("\n")[0]): squash(" ".join(row.split("\n")[1:])) for row in about.locator(".describe-row").all_inner_texts()}
    assert rows["Synonyms"] == "signups booked new signups" and rows["Owner"] == "growth-team" and rows["Tags"] == "growth"
    assert rows["Model"] == "fct_catalog_sales"
    assert squash(page.locator("h1 .badge.certified").inner_text()) == "Certified"
    assert page.locator(".describe-card h2").all_inner_texts() == ["About", "Related metrics", "Example query"]  # no dashboard uses it: no Used by
    assert fits(o) and o.errors == []


# ---- the shared picker, on a test-only page ---------------------------------------------------

# A page as a track embedding the picker writes it: plugins.js imports the module, which
# registers a page that mounts two pickers. What they are told goes to window.picked.
PICKER_PAGE = """
import { registerPage } from "./ml.js";
import { metricPicker } from "./metrics/picker.js";
import { registerModelSection } from "./models/page.js";

window.picked = { one: [], axis: [], closed: 0 };
registerPage({ path: "/picker-test", title: "Picker test", render(main, view) {
  const one = metricPicker(view, {
    label: "Add a metric", selected: ["gross_adds"],
    onPick: (metric, how) => window.picked.one.push([metric.name, how.selected]),
    onClose: () => { window.picked.closed += 1; },
  });
  const axis = metricPicker(view, {
    label: "Add to the left axis", multiple: true, format: "count", exclude: ["channel_count"],
    onPick: (metric, how) => window.picked.axis.push([metric.name, how.selected]),
  });
  const row = document.createElement("div");
  row.className = "controls picker-test";
  row.append(one.element, axis.element);
  main.replaceChildren(row);
  window.pickers = { one, axis };
} });

registerModelSection("broken", () => { throw new Error("a section that fails"); });
registerModelSection("preview", (model, view) => {
  const node = document.createElement("section");
  node.className = "card test-section";
  node.textContent = `Preview rows of ${model.name}: ${typeof view.api.get}`;
  return node;
});
"""


def _with_picker_page(page) -> None:
    def plugins(route):
        response = route.fetch()
        route.fulfill(response=response, body=response.text() + '\nimport "./test-picker.js";\n')
    page.route("**/assets/plugins.js", plugins)
    page.route("**/assets/test-picker.js", lambda route: route.fulfill(status=200, content_type="text/javascript", body=PICKER_PAGE))


def options(page) -> list[str]:
    return page.evaluate(f"[...{ROOT}.querySelectorAll('.metric-pop [role=option]')].map((each) => each.dataset.name)")


def test_the_picker_opens_on_featured_and_the_keyboard_picks(site, opened):
    o, page = opened, opened.page
    _with_picker_page(page)
    page.goto(f"{site}/picker-test")
    button = page.get_by_role("button", name="Add a metric")
    button.click()
    dialog = page.get_by_role("dialog", name="Add a metric")
    dialog.get_by_role("option").first.wait_for()
    assert set(options(page)) == FEATURED and len(options(page)) == 4
    assert any("/api/metrics?featured=true&limit=50" in url for url in o.requests)
    switch = dialog.get_by_role("group", name="Which metrics to list")
    assert [squash(text) for text in switch.get_by_role("button").all_inner_texts()] == ["Featured 4", "All metrics 9"]
    assert switch.get_by_role("button", name="Featured").get_attribute("aria-pressed") == "true"
    assert dialog.locator(".picker-heading").all_inner_texts() == ["Growth", "Marketing"]
    assert [squash(text) for text in dialog.locator(".kind-chip").all_inner_texts()] == ["All 4", "Simple 3", "Ratio 1"]
    assert focused(page) == "Search metrics"  # the focus is in the search box
    assert dialog.get_by_role("option", name=re.compile("Gross adds")).first.get_attribute("aria-selected") == "true"  # already chosen
    assert "Added" in dialog.locator("[role=option][data-name=gross_adds]").inner_text()
    if o.phone:
        assert dialog.evaluate("(node) => getComputedStyle(node).position") == "fixed"  # a sheet over the page
    assert fits(o)

    # All metrics is one click away
    switch.get_by_role("button", name="All metrics").click()
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.metric-pop [role=option]').length === 9")
    assert dialog.locator(".picker-heading").all_inner_texts() == ["Growth", "Marketing", "Currencies"]
    assert options(page) == [metric["name"] for metric in api(site, "/metrics")["metrics"]]
    # a kind chip narrows, and clears
    dialog.get_by_role("button", name="Ratio").click()
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.metric-pop [role=option]').length === 1")
    assert options(page) == ["cpa"]
    dialog.get_by_role("button", name="Ratio").click()
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.metric-pop [role=option]').length === 9")

    # the search asks the server; the arrows move the outline; Enter picks and closes; the focus returns
    search = dialog.get_by_label("Search metrics")
    search.fill("spend")
    found = [metric["name"] for metric in api(site, "/metrics?search=spend")["metrics"]]
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.metric-pop [role=option]').length === {len(found)}")
    assert options(page) == found and any("/api/metrics?search=spend&limit=50" in url for url in o.requests)
    assert dialog.locator(".picker-heading").count() == 0  # ranked: no headings
    active = f"{ROOT}.querySelector('.metric-pop [role=option].active')?.dataset.name"
    assert page.evaluate(active) == found[0]
    assert search.get_attribute("aria-activedescendant") == dialog.locator("[role=option].active").get_attribute("id")
    page.keyboard.press("ArrowDown")
    assert page.evaluate(active) == found[1]
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowUp")
    assert page.evaluate(active) == found[0]
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Enter")
    page.wait_for_function("() => window.picked.one.length === 1")
    assert page.evaluate("window.picked") == {"one": [[found[1], True]], "axis": [], "closed": 1}
    assert page.get_by_role("dialog").count() == 0 and focused(page) == "Add a metric"
    assert button.get_attribute("aria-expanded") == "false"

    # Escape closes it and gives the button its focus back; it opens on Featured again
    page.keyboard.press("Enter")
    page.get_by_role("dialog", name="Add a metric").get_by_role("option").first.wait_for()
    assert len(options(page)) == 4
    page.keyboard.press("Escape")
    page.wait_for_function("() => window.picked.closed === 2")
    assert page.get_by_role("dialog").count() == 0 and focused(page) == "Add a metric"
    assert page.evaluate("window.pickers.one.isOpen()") is False
    assert o.errors == []


def test_the_pickers_format_lock_refuses_other_formats_and_says_why(site, opened):
    o, page = opened, opened.page
    _with_picker_page(page)
    page.goto(f"{site}/picker-test")
    page.get_by_role("button", name="Add to the left axis").wait_for()
    page.evaluate("window.pickers.axis.open()")  # an embedder may open it itself
    dialog = page.get_by_role("dialog", name="Add to the left axis")
    dialog.get_by_role("option").first.wait_for()
    dialog.get_by_role("button", name="All metrics").click()
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.metric-pop [role=option]').length === 8")
    assert "channel_count" not in options(page)  # excluded
    formats = {metric["name"]: metric["format"] for metric in api(site, "/metrics")["metrics"]}
    locked = page.evaluate(f"[...{ROOT}.querySelectorAll('.metric-pop [role=option][aria-disabled=true]')].map((each) => each.dataset.name)")
    assert set(locked) == {name for name, format in formats.items() if format != "count" and name != "channel_count"} and "spend" in locked
    spend = dialog.locator("[role=option][data-name=spend]")
    assert spend.locator(".picker-reason").inner_text() == "Spend is currency; only count metrics fit here."
    # a refused metric stays in the list and can't be picked, by the mouse or by Enter
    spend.click(force=True)  # Playwright itself won't press what says aria-disabled
    assert page.evaluate(f"{ROOT}.querySelector('.metric-pop [role=option].active').dataset.name") == "spend"
    page.keyboard.press("Enter")
    assert page.evaluate("window.picked.axis") == [] and page.get_by_role("dialog").count() == 1
    # a count metric is picked; with `multiple` the picker stays open and a second pick takes it away
    adds = dialog.locator("[role=option][data-name=gross_adds]")
    adds.click()
    page.wait_for_function("() => window.picked.axis.length === 1")
    assert page.get_by_role("dialog").count() == 1
    adds = dialog.locator("[role=option][data-name=gross_adds]")
    assert adds.get_attribute("aria-selected") == "true" and "Added" in adds.inner_text()
    adds.click()
    page.wait_for_function("() => window.picked.axis.length === 2")
    assert page.evaluate("window.picked.axis") == [["gross_adds", True], ["gross_adds", False]]
    # the embedder changes the lock: an open picker follows
    page.evaluate("window.pickers.axis.update({ format: 'currency' })")
    page.wait_for_function(f"() => {ROOT}.querySelector('.metric-pop [role=option][data-name=spend]').getAttribute('aria-disabled') === null")
    assert dialog.locator("[role=option][data-name=gross_adds] .picker-reason").inner_text() == "Gross adds is count; only currency metrics fit here."
    assert fits(o)
    page.evaluate("window.pickers.axis.destroy()")
    assert page.get_by_role("dialog").count() == 0 and page.get_by_role("button", name="Add to the left axis").count() == 0
    assert o.errors == []


# ---- the Models page ------------------------------------------------------------------------


def test_the_models_page_labels_fact_and_dim_and_its_tiles_filter(site, opened):
    o, page = opened, opened.page
    page.goto(f"{site}/metrics")
    listed(page, 4)
    tabs = page.get_by_role("navigation", name="Sections")
    # Metrics' tabs start with its own two; other tracks add theirs after (PD6: Relationships)
    assert tabs.get_by_role("link").all_inner_texts()[:2] == ["Metrics", "Models"]
    tabs.get_by_role("link", name="Models").click()
    page.locator(".models-table").wait_for()
    assert location(page) == "/models"
    found = api(site, "/models")
    counts = dict(found["facets"]["tableTypes"])
    assert found["total"] == 13 and counts == {"fact": 5, "dimension": 3, "other": 5}
    assert tiles(page) == ["All 13", "FACT 5", "DIM 3", "Other 5"]
    assert squash(page.locator(".showing").inner_text()) == "Showing 13 of 13 models"
    assert page.locator(".head .description").inner_text() == "10 dbt models and 3 seeds. FACT tables hold metrics; DIM tables are what they link to."
    labels = dict(page.evaluate(f"[...{ROOT}.querySelectorAll('.models-table tbody tr')].map((row) => [row.dataset.name, row.querySelector('.type-chip').textContent])"))
    assert len(labels) == 13
    facts = [name for name in labels if name.startswith("fct_")]
    dims = [name for name in labels if name.startswith("dim_")]
    assert len(facts) == 5 and len(dims) == 3
    assert all(labels[name] == "FACT" for name in facts) and all(labels[name] == "DIM" for name in dims)
    assert labels["metricflow_time_spine"] == "Other"
    row = page.locator(".models-table tr[data-name=fct_marketing]")
    cells = [squash(text) for text in row.locator("th, td").all_inner_texts()]
    assert cells == ["fct_marketing pipeline/models/fct_marketing.sql", "marketing", "FACT", "table", "about 32,000 rows", "5", "1"]
    assert all(box["height"] >= 44 for box in page.locator(".tiles .tile").evaluate_all("(all) => all.map((each) => each.getBoundingClientRect().toJSON())"))
    assert fits(o)

    # a tile filters; a second click clears
    fact = page.get_by_role("group", name="Table type").get_by_role("button", name="FACT")
    fact.click()
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.models-table tbody tr').length === 5")
    assert location(page) == "/models?type=fact" and fact.get_attribute("aria-pressed") == "true"
    assert sorted(page.evaluate(f"[...{ROOT}.querySelectorAll('.models-table tbody tr')].map((row) => row.dataset.name)")) == sorted(facts)
    assert squash(page.locator(".showing").inner_text()) == "Showing 5 of 13 models"
    assert tiles(page) == ["All 13", "FACT 5", "DIM 3", "Other 5"]
    fact.click()
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.models-table tbody tr').length === 13")
    assert location(page) == "/models"
    # the search, by name or semantic model
    page.get_by_label("Search models").fill("brand")
    brands = api(site, "/models?search=brand")
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.models-table tbody tr').length === {brands['total']}")
    assert location(page) == "/models?search=brand"
    assert "dim_brands" in page.evaluate(f"[...{ROOT}.querySelectorAll('.models-table tbody tr')].map((row) => row.dataset.name)")
    assert fits(o) and o.errors == []


def test_a_models_page_shows_its_links_metrics_and_columns(site, opened):
    o, page = opened, opened.page
    _with_picker_page(page)  # it registers two model sections, one of which throws
    page.route("**/api/models/fct_marketing/open", lambda route: route.fulfill(
        status=422, json={"error": "No editor opened pipeline/models/fct_marketing.sql.", "code": "open_failed", "path": "/tmp/demo/pipeline/models/fct_marketing.sql"}))
    page.goto(f"{site}/models")
    page.locator(".models-table").wait_for()
    page.get_by_role("link", name="fct_marketing", exact=True).click()
    page.locator(".model-card").first.wait_for()
    assert location(page) == "/models/fct_marketing"
    assert squash(page.locator("h1").inner_text()) == "fct_marketing FACT"
    assert page.get_by_role("navigation", name="Breadcrumb").get_by_role("link").all_inner_texts() == ["Metrics", "Models"]
    assert page.locator(".model-card h2").all_inner_texts() == ["About", "Relationships", "Dimensions", "Metrics defined here", "Columns"]
    about = {squash(row.split("\n")[0]): squash(" ".join(row.split("\n")[1:])) for row in page.locator(".model-card").first.locator(".describe-row").all_inner_texts()}
    assert about["Table"] == '"warehouse"."main"."fct_marketing"' and about["File"] == "pipeline/models/fct_marketing.sql"
    assert about["Semantic model"] == "marketing pipeline/models/metrics.yml" and about["Primary entity"] == "fact"
    assert about["Materialized"] == "table · about 32,000 rows"
    assert about["Type"] == "FACT because its semantic model holds metrics"
    relations = page.locator(".model-card").filter(has=page.get_by_role("heading", name="Relationships"))
    assert [squash(text) for text in relations.locator(".relation").all_inner_texts()] == [
        "Links to: brand · Brands (dim_brands) · many to one", "Links to: channel · Channels (dim_channels) · many to one"]
    assert relations.locator(".relation-none").inner_text() == "No model links here."
    defined = page.locator(".model-card").filter(has=page.get_by_role("heading", name="Metrics defined here"))
    assert [squash(text) for text in defined.locator(".defined-row").all_inner_texts()][:3] == [
        "Gross adds sum of gross_adds", "Spend sum of ad_spend", "CPA spend ÷ gross_adds"]
    columns = page.locator(".columns-table tbody tr")
    assert [squash(text) for text in columns.first.locator("td").all_inner_texts()] == ["fact_id", "BIGINT", "entity: fact"]
    assert columns.count() == len(api(site, "/models/fct_marketing")["columns"])
    # the lineage page isn't built yet, so nothing links to it
    assert page.get_by_role("link", name="See lineage").count() == 0
    # other tracks' sections, under the model's own cards; the one that throws is left out
    assert page.locator(".model-sections .test-section").inner_text() == "Preview rows of fct_marketing: function"
    assert [error for error in o.errors if "a section that fails" not in error] == [] and len(o.errors) == 1
    o.errors.clear()
    # Open the file: when no editor opens, the path can be copied
    page.get_by_role("button", name="Open the file").click()
    page.get_by_role("button", name="Copy path").click()
    page.locator(".toast", has_text="Path copied.").wait_for()
    assert page.evaluate("navigator.clipboard.readText()") == "/tmp/demo/pipeline/models/fct_marketing.sql"
    assert [error for error in o.errors if "422" not in error] == []  # the browser logs the 422 itself
    o.errors.clear()
    assert fits(o)

    # a link out goes to the other model, whose page lists the links in
    relations.get_by_role("link", name="Brands (dim_brands)").click()
    page.wait_for_function("() => location.pathname === '/models/dim_brands'")
    page.locator("h1", has_text="dim_brands").wait_for()
    assert squash(page.locator("h1").inner_text()) == "dim_brands DIM"
    relations = page.locator(".model-card").filter(has=page.get_by_role("heading", name="Relationships"))
    links = [squash(text) for text in relations.locator(".relation").all_inner_texts()]
    assert "marketing links here through brand" in links and len(links) == len(api(site, "/models/dim_brands")["links"]["in"])
    assert relations.locator(".relation-none").inner_text() == "This model links to no other."
    assert "because other models link to it" in page.locator(".model-card").first.inner_text()
    assert page.locator(".model-card h2").all_inner_texts() == ["About", "Relationships", "Dimensions", "Columns"]  # no metrics: no card
    relations.get_by_role("link", name="marketing", exact=True).click()
    page.wait_for_function("() => location.pathname === '/models/fct_marketing'")
    # a seed, and a model that isn't there
    page.goto(f"{site}/models/sample_brands")
    page.locator("h1", has_text="sample_brands").wait_for()
    assert page.locator(".head .description").inner_text() == "A dbt seed."
    assert [error for error in o.errors if "a section that fails" not in error] == []
    o.errors.clear()
    missing = urllib.parse.quote("no such model")
    page.goto(f"{site}/models/{missing}")
    page.locator(".error").wait_for()
    assert fits(o)
