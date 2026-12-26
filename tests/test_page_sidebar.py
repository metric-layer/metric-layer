"""ml dev's own frame in a real browser: the sidebar Metric Layer Cloud has, down the left.

Run with: uv run --with playwright pytest -m browser tests/test_page_sidebar.py

What is here:
- the sidebar's places (Dashboards with the dashboards under it, Metrics, Developers, Runs, Connect AI),
  what is lit, and the skip link;
- the three tabs of Developers at their old addresses, a table's page, and the names Runs and Connect AI;
- Collapse sidebar (a rail with tooltips, remembered, no jump on load, charts drawn again),
  the arrow that folds the dashboards, and This computer's menu;
- more than 8 dashboards: the first six, "All 40 dashboards", its search, a broken one;
- a phone: the bar at the top and the sheet, which keeps the focus;
- the grid stacks by the space it has; banners sit over the page's column;
- a host's page (chrome "embedded") keeps its top bar and its names, and print mode has no sidebar.
"""

from __future__ import annotations

import json
import re

import pytest

from test_page import DRAWN, _edit, _focused, opened, settle, site, until  # noqa: F401 (fixtures)

pytestmark = pytest.mark.browser

ROOT = "document.getElementById('ml').shadowRoot"


def _features(page) -> dict:
    return page.evaluate("fetch('/api/project').then((r) => r.json())").get("features", {})


def _side_width(page) -> float:
    return page.locator(".side").bounding_box()["width"]


def _many(count: int, broken: int | None = None):
    """Makes /dashboards answer with `count` dashboards: the project's own, then copies of the first."""
    def change(body):
        first = body["dashboards"][0]
        body["dashboards"] += [{**first, "name": f"extra_{i}", "title": f"Extra {i}", "file": f"dashboards/extra_{i}.yml"}
                               for i in range(count - len(body["dashboards"]))]
        if broken is not None:
            body["dashboards"][broken]["error"] = {"message": "dashboards/x.yml, line 3:\nNo metric named nope."}
    return change


def test_the_sidebar_holds_the_places_and_the_dashboards(site, opened):  # noqa: F811
    o = opened()
    page = o.dashboard(site, "growth")
    features = _features(page)
    listed = page.evaluate("fetch('/api/dashboards').then((r) => r.json()).then((b) => b.dashboards.map((d) => d.title))")
    assert 1 < len(listed) <= 8
    # no top bar: the sidebar is 240 px down the left, with the mark and the project's name
    assert page.locator(".top").count() == 0 and _side_width(page) == 240
    assert page.locator(".side .brand").inner_text().split("\n") == ["Demo"]
    main = page.get_by_role("navigation", name="Main")
    expected = (["Dashboards", *listed, "Metrics"] + (["Explore"] if features.get("explore") else [])
                + ["Developers"] + (["Runs"] if features.get("jobs") else []))
    assert [text for text in main.inner_text().split("\n") if text.strip()] == expected
    assert page.locator(".side-foot").inner_text().split("\n")[:3] == (["Connect AI"] if features.get("mcp") else []) + ["Collapse sidebar", "This computer"][: 3 - int(bool(features.get("mcp")))]
    # the dashboard on screen has the pill; Dashboards is only blue while its list is in view
    current = main.locator("[aria-current=page]")
    assert current.count() == 1 and current.inner_text() == "Growth overview"
    assert "open" in main.get_by_role("link", name="Dashboards", exact=True).get_attribute("class").split()
    # items are 44 px tall, a dashboard's row is indented 40 px
    box = main.get_by_role("link", name="Metrics").bounding_box()
    assert box["height"] == 44
    assert current.evaluate("(node) => getComputedStyle(node).paddingLeft") == "40px"
    # another dashboard, then Metrics: one item lit at a time, and the title follows
    main.get_by_role("link", name="Channels and brands").click()
    settle(page)
    assert page.url.endswith("/dashboards/channels")
    assert main.locator("[aria-current=page]").inner_text() == "Channels and brands"
    main.get_by_role("link", name="Metrics").click()
    page.wait_for_function("() => location.pathname === '/metrics'")
    page.wait_for_function(f"() => {ROOT}.querySelector('.side-nav [aria-current=page]')?.textContent === 'Metrics'")
    assert page.locator(".page-tabs").is_hidden()  # Models and Relationships moved to Developers
    # the keyboard: the skip link comes first and moves to the page
    page.reload()
    page.locator(".side-nav [aria-current=page]").wait_for()
    page.keyboard.press("Tab")
    assert _focused(page) == "Skip to the page"
    page.keyboard.press("Enter")
    assert page.evaluate(f"{ROOT}.activeElement.tagName") == "MAIN"
    assert o.errors == []


def test_developers_has_three_tabs_at_the_old_addresses(site, opened):  # noqa: F811
    o = opened()
    page = o.page
    page.goto(f"{site}/models")
    page.locator(".tlist-row[data-name]").first.wait_for()
    assert page.locator("h1").inner_text() == "Developers" and page.title() == "Tables · Developers"
    assert page.locator(".side-nav [aria-current=page]").inner_text() == "Developers"
    tabs = page.get_by_role("navigation", name="Developers").get_by_role("link")
    page.wait_for_function(f"() => {ROOT}.querySelector('.line-tabs a[aria-current=page] .line-tab-count').textContent !== ''")
    assert [text.split("\n")[0] for text in tabs.all_inner_texts()] == ["Overview", "Tables", "Exports"]
    assert tabs.nth(1).get_attribute("aria-current") == "page" and tabs.nth(0).get_attribute("href") == "/relationships"
    # the place opens on its first tab, Overview
    assert page.locator(".side-nav").get_by_role("link", name="Developers").get_attribute("href") == "/relationships"
    # the tab counts what the list holds under All tables: every table of the project and what a model writes, not the raw data
    held = [node for node in page.evaluate("fetch('/api/lineage').then((r) => r.json())")["nodes"] if node["kind"] not in ("metric", "dashboard", "source")]
    assert tabs.nth(1).inner_text().split("\n")[1] == str(len(held)) == page.locator(".rail-item[data-value=all] .rail-count").inner_text()
    # the list under a heading for each kind, laid out like the Metrics list; a row reads the way the data flows
    assert page.locator(".tlist-head [role=columnheader]").all_text_contents() == ["Table", "Description", "Upstream", "Downstream", "Rows"]
    assert page.locator(".tlist-rows").evaluate_all("(nodes) => nodes.map((node) => node.getAttribute('aria-label'))") == ["Facts", "Dimensions", "Models", "Other tables", "Seeds"]
    row = page.locator(".tlist-row[data-name=fct_marketing]")
    assert row.get_attribute("data-role") == "fact" and row.get_by_role("link").get_attribute("href") == "/models/fct_marketing"
    assert page.locator(".tlist .type-chip").count() == 0
    # search and the side list still filter, and live in the link
    page.get_by_role("searchbox", name="Search tables").fill("dim_")
    page.wait_for_function("() => location.search.includes('search=dim_')")
    page.wait_for_function(f"() => [...{ROOT}.querySelectorAll('.tlist-row[data-name]')].every((row) => row.dataset.name.startsWith('dim_'))")
    page.get_by_role("searchbox", name="Search tables").fill("")
    page.wait_for_function("() => !location.search.includes('search')")
    page.get_by_role("navigation", name="Which tables to list").get_by_role("button", name="Dimensions").click()
    page.wait_for_function("() => location.search.includes('role=dimension')")
    # a table's page: Developers › Tables › its kind, with its kind as a pill beside its name
    page.goto(f"{site}/models/fct_marketing")
    page.locator(".crumbs").wait_for()
    assert page.locator(".crumbs").inner_text().replace("\n", " ").split() == ["Developers", "Tables", "Facts"]
    assert page.title() == "fct_marketing · Tables · Developers" and page.locator("h1 .kind-pill").inner_text() == "Fact"
    assert page.locator(".side-nav [aria-current=page]").inner_text() == "Developers"
    page.locator(".crumbs").get_by_role("link", name="Tables").click()
    page.wait_for_function("() => location.pathname === '/models'")
    # Overview: the project as a line of stops and shelves; changing links is one quiet link away
    page.get_by_role("navigation", name="Developers").get_by_role("link", name="Overview").click()
    page.locator(".lin-page .flowline").wait_for()
    assert page.url.endswith("/relationships") and page.title() == "Overview · Developers"
    assert page.locator("h1").inner_text() == "Developers" and page.locator(".crumbs").count() == 0
    assert page.get_by_role("button", name="Link two tables").count() == 0
    assert page.get_by_role("navigation", name="Developers").locator("[aria-current=page]").inner_text() == "Overview"
    page.get_by_role("link", name="Edit links").click()
    page.locator(".rel-layout").wait_for()
    assert page.url.endswith("/relationships?edit=1")
    assert page.get_by_role("button", name="Link two tables").is_visible() and page.get_by_role("button", name="Add a table").is_visible()
    # Exports: the cards and the how-to cards
    page.get_by_role("navigation", name="Developers").get_by_role("link", name="Exports").click()
    page.locator(".exports-item").first.wait_for()
    assert page.url.endswith("/exports") and page.title() == "Exports · Developers"
    assert page.locator("h1").inner_text() == "Developers"
    assert page.get_by_role("link", name="Download CSV").count() >= 1 and "Read them anywhere" in page.locator(".exports-side").inner_text()
    assert page.locator(".side-nav [aria-current=page]").inner_text() == "Developers"
    assert o.errors == []


def test_developers_has_no_exports_tab_when_the_server_has_none(site, opened):  # noqa: F811
    o = opened()
    page = o.page
    _edit(page, "**/api/project", lambda body: body["features"].update(exports=False))
    page.goto(f"{site}/relationships")
    page.locator(".lin-page .flowline").wait_for()
    assert [text.split("\n")[0] for text in page.get_by_role("navigation", name="Developers").get_by_role("link").all_inner_texts()] == ["Overview", "Tables"]
    # a role that may not explore has no Developers at all
    o2 = opened()
    _edit(o2.page, "**/api/project", lambda body: body.update(can={"explore": False}))
    o2.dashboard(site, "growth")
    assert o2.page.get_by_role("navigation", name="Main").get_by_role("link", name="Developers").count() == 0
    assert o.errors == [] and o2.errors == []


def test_jobs_is_runs_and_mcp_is_connect_ai(site, opened):  # noqa: F811
    o = opened()
    page = o.page
    features = None
    page.goto(f"{site}/jobs")
    page.locator(".jobs").wait_for()
    features = _features(page)
    assert features.get("jobs") and features.get("mcp")
    assert page.locator("h1").inner_text() == "Runs" and page.title() == "Runs"
    assert page.locator(".side-nav [aria-current=page]").inner_text() == "Runs"
    assert "jobs.yml" in page.locator(".jobs-head").inner_text()  # the file keeps its name
    page.locator(".side-foot").get_by_role("link", name="Connect AI").click()
    page.locator(".mcp-page").wait_for()
    assert page.url.endswith("/mcp") and page.locator("h1").inner_text() == "Connect AI" and page.title() == "Connect AI"
    assert page.locator(".side-foot [aria-current=page]").inner_text() == "Connect AI"
    assert o.errors == []


def test_collapse_is_a_rail_that_is_remembered_and_charts_follow(site, opened):  # noqa: F811
    o = opened()
    page = o.dashboard(site, "growth")
    canvas = page.locator(".b-line .chart canvas").first
    before = canvas.bounding_box()["width"]
    button = page.get_by_role("button", name="Collapse sidebar")
    assert button.get_attribute("aria-pressed") == "false"
    button.click()
    assert _side_width(page) == 64 and button.get_attribute("aria-pressed") == "true"
    assert page.evaluate("localStorage.getItem('ml:/api:sidebar')") == "collapsed"
    # the chart is drawn again for the wider column, though the window is as wide as before
    page.wait_for_function("(before) => document.getElementById('ml').shadowRoot.querySelector('.b-line .chart canvas').getBoundingClientRect().width > before + 100", arg=before)
    # the icons keep their names, and say them beside the rail
    metrics = page.get_by_role("navigation", name="Main").get_by_role("link", name="Metrics")
    assert metrics.bounding_box()["width"] == 47  # the 64 px rail, less its line and 8 px each side
    metrics.hover()
    assert page.locator(".tip.dark").inner_text() == "Metrics"
    assert page.locator(".tip.dark").bounding_box()["x"] > 64
    page.mouse.move(600, 400)
    assert page.locator(".tip.dark").count() == 0
    # Dashboards opens the list of them, and a pick goes there
    page.get_by_role("navigation", name="Main").get_by_role("link", name="Dashboards").click()
    menu = page.get_by_role("dialog", name="Dashboards")
    assert menu.locator("[aria-current=page]").inner_text() == "Growth overview"
    page.keyboard.press("ArrowDown")
    page.keyboard.press("Escape")
    assert menu.count() == 0 and _focused(page) == "Dashboards"
    page.get_by_role("navigation", name="Main").get_by_role("link", name="Dashboards").click()
    menu.get_by_role("button", name="Channels and brands").click()
    settle(page)
    assert page.url.endswith("/dashboards/channels")
    # a reload opens on the rail: the attribute is there before the page is first shown
    page.add_init_script("""new MutationObserver(() => {
      const wrapper = document.getElementById("ml")?.shadowRoot?.querySelector(".ml");
      if (wrapper && window.firstSidebar === undefined) window.firstSidebar = wrapper.getAttribute("data-sidebar");
    }).observe(document, { childList: true, subtree: true });
    const attach = Element.prototype.attachShadow;
    Element.prototype.attachShadow = function (init) {
      const root = attach.call(this, init);
      new MutationObserver(() => {
        const wrapper = root.querySelector(".ml");
        if (wrapper && window.firstSidebar === undefined) window.firstSidebar = wrapper.getAttribute("data-sidebar");
      }).observe(root, { childList: true });
      return root;
    };""")
    page.reload()
    page.wait_for_function(DRAWN, timeout=30_000)
    assert page.evaluate("window.firstSidebar") == "collapsed" and _side_width(page) == 64
    # and back
    page.get_by_role("button", name="Collapse sidebar").click()
    assert _side_width(page) == 240 and page.evaluate("localStorage.getItem('ml:/api:sidebar')") is None
    assert o.errors == []


def test_the_arrow_folds_the_dashboards_and_is_remembered(site, opened):  # noqa: F811
    o = opened()
    page = o.dashboard(site, "growth")
    main = page.get_by_role("navigation", name="Main")
    fold = main.get_by_role("button", name="Dashboards list")
    assert fold.get_attribute("aria-expanded") == "true" and fold.bounding_box()["height"] >= 28
    fold.click()
    fold = main.get_by_role("button", name="Dashboards list")
    assert fold.get_attribute("aria-expanded") == "false" and main.get_by_role("link", name="Growth overview").count() == 0
    assert _focused(page) == "Dashboards list"  # the keyboard stays on the arrow
    # with the list away, Dashboards itself carries the pill
    assert main.locator("[aria-current=page]:visible").inner_text() == "Dashboards"
    page.reload()
    page.wait_for_function(DRAWN, timeout=30_000)
    assert main.get_by_role("link", name="Growth overview").count() == 0
    main.get_by_role("button", name="Dashboards list").click()
    assert main.get_by_role("link", name="Growth overview").is_visible()
    assert page.evaluate("localStorage.getItem('ml:/api:dashboards')") is None
    assert o.errors == []


def test_this_computer_says_when_and_where_and_holds_the_theme_and_refresh(site, opened):  # noqa: F811
    o = opened()
    page = o.dashboard(site, "growth")
    project = page.evaluate("fetch('/api/project').then((r) => r.json())")
    here = page.get_by_role("button", name="This computer")
    line = here.locator(".here-line").inner_text()
    assert line.startswith(f"{project['source']['verb']} ") and line[-5:-3].isdigit() and line[-3] == ":"
    here.click()
    menu = page.get_by_role("dialog", name="This computer")
    box, anchor = menu.bounding_box(), here.bounding_box()
    assert box["y"] + box["height"] <= anchor["y"] and box["y"] >= 0  # over the button, inside the window
    theme = menu.get_by_role("group", name="Theme")
    assert theme.get_by_role("button").all_inner_texts() == ["System", "Light", "Dark"]
    assert _focused(page) == "System" and theme.get_by_role("button", name="System").get_attribute("aria-pressed") == "true"
    facts = menu.locator(".side-facts").inner_text()
    assert line in facts and "Data: a DuckDB file on this computer." in facts
    # the theme changes at once, the menu stays, and the pick is kept
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    assert _focused(page) == "Dark"
    page.keyboard.press("Enter")
    assert page.evaluate(f"{ROOT}.querySelector('.ml').dataset.theme") == "dark"
    assert theme.get_by_role("button", name="Dark").get_attribute("aria-pressed") == "true" and menu.is_visible()
    assert page.evaluate("localStorage.getItem('ml:/api:theme')") == "dark"
    # Refresh the numbers runs every block again
    o.requests.clear()
    menu.get_by_role("button", name="Refresh the numbers").click()
    assert menu.count() == 0
    cards = page.locator(".card").count()
    asked = lambda: len([url for url in o.requests if "/blocks/" in url])  # noqa: E731
    until(page, lambda: asked() >= cards)  # until then the old cards are still on screen, and look settled
    settle(page)
    assert asked() == cards == page.locator(".card").count()
    # Escape closes the menu and the keyboard goes back to the button
    here.click()
    page.keyboard.press("Escape")
    assert menu.count() == 0 and page.evaluate(f"{ROOT}.activeElement.className") == "here"
    assert o.errors == []


def test_another_warehouse_is_named_as_it_is(site, opened):  # noqa: F811
    o = opened()
    page = o.page

    def snowflake(body):
        body["target"] = {"name": "prod", "type": "snowflake", "label": "prod · snowflake"}
        body["source"]["label"] = "prod · snowflake"
    _edit(page, "**/api/project", snowflake)
    o.dashboard(site, "growth")
    page.get_by_role("button", name="This computer").click()
    assert "Data: Snowflake, the prod target." in page.locator(".side-facts").inner_text()
    assert "DuckDB" not in page.locator(".side-facts").inner_text()
    assert o.errors == []


def test_past_eight_dashboards_the_first_six_and_a_way_to_all(site, opened):  # noqa: F811
    o = opened()
    page = o.page
    _edit(page, "**/api/dashboards", _many(40, broken=2))
    o.dashboard(site, "growth")
    names = page.evaluate("fetch('/api/dashboards').then((r) => r.json()).then((b) => b.dashboards.map((d) => [d.name, d.title]))")
    main = page.get_by_role("navigation", name="Main")
    rows = main.locator(".nav-boards a")
    place = [name for name, _ in names].index("growth")
    assert rows.count() == (6 if place < 6 else 7)  # the first six, and the one on screen
    more = main.get_by_role("button", name="All 40 dashboards")
    assert more.get_attribute("aria-expanded") == "false"
    # a broken one keeps its warning, and says why
    broken = main.locator(".nav-boards a.broken")
    assert broken.count() == 1 and broken.locator("svg").count() == 1
    assert broken.locator(".sr").inner_text().strip() == "(dashboards/x.yml, line 3: · No metric named nope.)"
    broken.hover()
    assert page.locator(".tip.dark").inner_text() == "dashboards/x.yml, line 3: · No metric named nope."
    # all of them, in a list that scrolls by itself, with a search
    more.click()
    assert rows.count() == 40 and _focused(page) == "Find a dashboard"
    scroller = main.locator(".nav-boards")
    assert scroller.evaluate("(node) => node.scrollHeight > node.clientHeight")
    assert main.get_by_role("link", name="Metrics").is_visible()  # the places under it stay in reach
    page.keyboard.type("extra 3")
    assert rows.all_inner_texts() == [title for _, title in names if "extra 3" in title.lower()] and rows.count() > 1
    page.keyboard.type("zzz")
    assert rows.count() == 0 and main.locator(".nav-none").inner_text() == "No dashboard matches."
    main.get_by_role("searchbox", name="Find a dashboard").fill("channels")
    assert rows.all_inner_texts() == ["Channels and brands"]
    rows.first.click()
    settle(page)
    assert page.url.endswith("/dashboards/channels")
    assert main.locator("[aria-current=page]").inner_text() == "Channels and brands"
    assert rows.count() == 1 and main.get_by_role("searchbox", name="Find a dashboard").input_value() == "channels"  # the list stays as it was
    main.get_by_role("button", name="Show fewer").click()
    place = [name for name, _ in names].index("channels")
    assert rows.count() == (6 if place < 6 else 7) and "Channels and brands" in rows.all_inner_texts()  # the one on screen stays listed
    assert o.errors == []


def test_a_phone_has_a_bar_and_the_sidebar_is_a_sheet(site, opened):  # noqa: F811
    o = opened(width=390, height=844)
    page = o.dashboard(site, "growth")
    inside = lambda selector: page.evaluate(  # noqa: E731
        "(selector) => document.getElementById('ml').shadowRoot.activeElement?.closest(selector) !== null", selector)
    bar = page.locator(".phone-bar")
    assert bar.is_visible() and bar.inner_text().split("\n") == ["Demo"] and page.locator(".side").is_hidden()
    assert bar.evaluate("(node) => getComputedStyle(node).position") == "sticky"
    opener = page.get_by_role("button", name="Open menu")
    assert opener.get_attribute("aria-expanded") == "false"
    opener.click()
    sheet = page.get_by_role("dialog", name="Menu")
    page.wait_for_timeout(300)  # it slides in
    assert sheet.is_visible() and sheet.bounding_box()["x"] == 0 and sheet.bounding_box()["width"] == 300
    assert _focused(page) == "Close menu" and opener.get_attribute("aria-expanded") == "true"
    assert sheet.get_by_role("button", name="Collapse sidebar").count() == 0  # nothing to collapse on a phone
    assert sheet.locator("[aria-current=page]").inner_text() == "Growth overview"
    seen = set()
    for _ in range(30):
        page.keyboard.press("Tab")
        assert inside(".side"), _focused(page)
        seen.add(_focused(page).split("\n")[0])
    assert {"Close menu", "Metrics", "Developers", "Dashboards list"} <= seen  # it went round
    page.keyboard.press("Shift+Tab")
    assert inside(".side")
    # This computer's menu opens inside the sheet; Escape closes the menu first, then the sheet
    sheet.get_by_role("button", name="This computer").click()
    assert page.get_by_role("dialog", name="This computer").is_visible()
    page.keyboard.press("Escape")
    assert page.get_by_role("dialog", name="This computer").count() == 0 and sheet.is_visible()
    page.keyboard.press("Escape")
    assert page.locator(".side").is_hidden() and _focused(page) == "Open menu"
    # the scrim closes it; a link closes it and goes there
    opener.click()
    page.mouse.click(360, 400)
    assert page.locator(".side").is_hidden()
    opener.click()
    sheet.get_by_role("link", name="Metrics").click()
    page.wait_for_function("() => location.pathname === '/metrics'")
    assert page.locator(".side").is_hidden()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390
    # a remembered rail means nothing on a phone
    page.evaluate("localStorage.setItem('ml:/api:sidebar', 'collapsed')")
    held, let_through = [], []
    page.route("**/api/**", lambda route: route.continue_() if let_through else held.append(route))
    page.reload()
    page.get_by_role("button", name="Open menu").click()  # before the page's own answers are in
    let_through.append(True)
    for route in held:
        route.continue_()
    page.locator(".mlist .mrow").first.wait_for(state="attached")
    # the page has come, and the menu is still open
    assert page.get_by_role("dialog", name="Menu").get_by_role("link", name="Metrics").inner_text() == "Metrics"
    # its own width: while it still slides in, the box on the screen can be 299.99998 wide
    assert page.get_by_role("dialog", name="Menu").evaluate("(sheet) => sheet.offsetWidth") == 300
    assert o.errors == []


def test_the_grid_stacks_by_the_space_it_has(site, opened):  # noqa: F811
    def tops(page):
        return page.evaluate(f"[...{ROOT}.querySelectorAll('.b-stat')].slice(0, 4).map((card) => Math.round(card.getBoundingClientRect().top))")

    o = opened(width=1280)
    page = o.dashboard(site, "growth")
    assert len(set(tops(page))) == 1  # four stats across beside the sidebar
    page.set_viewport_size({"width": 1024, "height": 900})
    page.wait_for_timeout(300)
    assert len(set(tops(page))) == 2  # two to a row: the column is 784 px, though the window is past 900
    table = page.locator(".b-table").first.bounding_box()
    grid = page.locator(".grid").first.bounding_box()
    assert table["width"] == grid["width"]
    page.get_by_role("button", name="Collapse sidebar").click()
    page.wait_for_timeout(300)
    assert len(set(tops(page))) == 1  # the rail gives the room back
    assert page.evaluate("document.documentElement.scrollWidth") <= 1024
    assert o.errors == []


def test_banners_sit_over_the_pages_column(site, opened):  # noqa: F811
    o = opened()
    page = o.dashboard(site, "growth")
    shown = """(text) => {
      const root = document.getElementById("ml").shadowRoot;
      const banner = document.createElement("div");
      banner.className = "banner info";
      banner.textContent = text;
      root.querySelector(".banners").append(banner);
    }"""
    page.evaluate(shown, "pipeline/ changed. Run ml build to apply.")
    banner, side, card = page.locator(".banner").bounding_box(), page.locator(".side").bounding_box(), page.locator(".card").first.bounding_box()
    assert banner["x"] == side["width"] and banner["y"] == 0 and banner["x"] + banner["width"] == 1280
    assert banner["y"] + banner["height"] <= card["y"]
    # on a phone it stays in view, under the bar
    o2 = opened(width=390, height=844)
    page2 = o2.dashboard(site, "growth")
    page2.evaluate(shown, "Can't reach ml dev. Is it still running?")
    bar, banner = page2.locator(".phone-bar").bounding_box(), page2.locator(".banner").bounding_box()
    assert banner["y"] == bar["y"] + bar["height"] and banner["width"] == 390
    assert o.errors == [] and o2.errors == []


HOST = """async (options) => {
  const { mount } = await import("/assets/ml.js");
  document.body.replaceChildren();
  const host = document.createElement("div");
  host.id = "ml";
  document.body.append(host);
  localStorage.setItem("ml:/api:sidebar", "collapsed"); // ml dev's own pick: nothing of a host's page reads it
  window.handle = mount(host, { apiBase: "/api", basePath: "", chrome: "embedded", theme: "light", ...options,
    onNavigate: (path) => window.handle.navigate(path) });
  window.handle.navigate(options.at || "/dashboards/growth");
  await window.handle.ready();
}"""


def test_a_hosts_page_keeps_its_top_bar_and_its_names(site, opened):  # noqa: F811
    o = opened()
    page = o.dashboard(site, "growth")
    page.evaluate(HOST, {})
    assert page.locator(".side, .phone-bar, .skip-link, .frame").count() == 0
    assert page.evaluate(f"{ROOT}.querySelector('.ml').hasAttribute('data-sidebar')") is False
    links = [link for link in page.locator(".top nav a").all_inner_texts() if link != "Dashboards"]  # a link up to 6 dashboards, a menu past 6
    assert links == ["Metrics", "Jobs", "Exports", "MCP"]
    assert page.get_by_role("navigation", name="Dashboards").is_visible() or page.locator(".nav-menu").count() == 1
    assert page.locator(".top .pill").inner_text() == "local · duckdb"
    for path, title, tabs in [
        ("/models", "Models", ["Metrics", "Models", "Relationships"]),
        ("/relationships", "Relationships", ["Metrics", "Models", "Relationships"]),
        ("/exports", "Exports", None), ("/jobs", "Jobs", None), ("/mcp", "MCP", None),
    ]:
        page.evaluate("(path) => { window.handle.navigate(path); return window.handle.ready(); }", path)
        page.locator("h1").wait_for()
        assert page.locator("h1").inner_text().split("\n")[0].strip() == title, path
        assert page.locator(".line-tabs").count() == 0
        if tabs:
            assert page.get_by_role("navigation", name="Sections").get_by_role("link").all_inner_texts() == tabs
    page.evaluate("window.handle.navigate('/models'); window.handle.ready()")
    page.locator(".models-table").wait_for()
    assert page.locator(".models-table thead").inner_text().strip().split("\t") == ["Model", "Semantic model", "Type", "Materialized", "Rows", "Metrics", "Dimensions"]
    assert o.errors == []


# A host that turns the feature `data` on, mounted as a hosted app mounts the page: its own bar and
# title around it, a router that is handed every address and keeps the history, and what only ml
# dev can do turned off. With options.propose it can open a proposal.
DATA_HOST = """async (options) => {
  const { mount } = await import("/assets/ml.js");
  if (window.handle) window.handle.unmount();
  document.body.replaceChildren();
  const host = document.createElement("div");
  host.id = "ml";
  document.body.append(host);
  document.title = "The host's own title";
  window.proposed = [];
  window.handed = [];
  window.handle = mount(host, { apiBase: "/api", basePath: "", chrome: "embedded", theme: "light",
    features: { openFile: false, mcp: false, events: false, logs: false, jobs: false, data: options.data !== false },
    ...(options.propose ? { propose: async (asked) => { window.proposed.push(asked); return { url: "https://example.com/pull/1", number: 1 }; } } : {}),
    onNavigate: (path, how) => {
      window.handed.push(path);
      history[how && how.replace ? "replaceState" : "pushState"](null, "", path);
      window.handle.navigate(path);
    } });
  window.onpopstate = () => window.handle.navigate(location.pathname + location.search);
  history.replaceState(null, "", options.at || "/models");
  window.handle.navigate(options.at || "/models");
  await window.handle.ready();
}"""


def _local_only(asked: list[str]) -> list[str]:
    """Those of the calls made ("GET /lineage") that only ml dev answers: a host's API has no such route."""
    from metric_layer.dashboard_api import routes

    local = [(route.method, re.compile("^" + re.sub(r"\{[^}]+\}", "[^/]+", route.path) + "$")) for route in routes() if route.where == "local"]
    assert len(local) >= 8  # /open, /events, /logs, the MCP page's, /relationships/apply, /models/{name}/open
    return [each for each in asked if any(each.split(" ")[0] == method and path.match(each.split(" ")[1]) for method, path in local)]


def test_a_host_that_turns_data_on_draws_the_pages_of_developers_under_its_own_bar(site, opened):  # noqa: F811
    """The feature `data`: in a host's frame the pages of Developers (Overview, the Tables list, a
    table's page, Exports) and the lineage parts of a metric's page draw as ml dev draws them, under
    the same title and tabs; the host's bar reads Metrics, Developers; and nothing that only ml dev
    can do is offered. The history and the window's title stay the host's."""
    for o in (opened(), opened(width=390, height=844)):
        phone = o.page.viewport_size["width"] < 700
        o.context.grant_permissions(["clipboard-read", "clipboard-write"])
        page = o.page
        page.goto(f"{site}/api/health")  # a page of the same site with nothing of ml dev's own frame on it
        asked: list[str] = []
        page.on("request", lambda request: asked.append(f"{request.method} {request.url.split('/api', 1)[1].split('?')[0]}") if "/api/" in request.url else None)
        page.evaluate(DATA_HOST, {})
        root = page.locator("#ml")
        sections = page.get_by_role("navigation", name="Sections")
        tabs = page.get_by_role("navigation", name="Developers")
        named = lambda: [link.inner_text().split("\n")[0] + ("*" if link.get_attribute("aria-current") == "page" else "") for link in tabs.get_by_role("link").all()]  # noqa: E731
        # the bar's links, the one the page is under marked; on a phone they are in its menu
        bar = lambda: [link.inner_text() + ("*" if link.get_attribute("aria-current") == "page" else "") for link in page.locator(".top nav a").all() if link.inner_text() != "Dashboards"]  # noqa: E731

        # ---- the Tables list, where the host's bar said Models ----
        page.locator(".tlist-page .tlist-row").first.wait_for()
        assert page.locator(".side, .phone-bar, .skip-link, .frame, .models-table").count() == 0
        # the place's own title and tabs, as in ml dev: Overview first, Exports where the host has it
        assert page.locator("h1").all_inner_texts() == ["Developers"] and named() == ["Overview", "Tables*", "Exports"]
        assert [link.get_attribute("href") for link in tabs.get_by_role("link").all()] == ["/relationships", "/models", "/exports"]
        assert sections.count() == 0  # Models and Relationships are no tabs of Metrics here
        if not phone:
            assert bar() == ["Metrics", "Developers*"]  # Exports left the bar: it is a tab of Developers
            assert page.locator(".top nav").get_by_role("link", name="Developers").get_attribute("href") == "/relationships"
        assert "GET /lineage" in asked and "GET /models" not in asked
        # one search bar, the same as everywhere, and "/" puts the cursor in it
        find = page.get_by_role("searchbox", name="Search tables")
        assert find.get_attribute("placeholder") == ("Find a table" if phone else f"Find any of {page.locator('.rail .rail-item .rail-count').first.inner_text()} tables")
        if not phone:
            page.keyboard.press("/")
            assert find.evaluate("(node) => node.getRootNode().activeElement === node")
            find.blur()
        if not phone:
            assert page.locator(".rail .rail-item").first.inner_text().split("\n")[0] == "All tables"
        # a kind is picked: the host's router is handed the address, and the list stays where it is
        if phone:
            page.locator(".showing-slot button").first.click()
            page.get_by_role("option", name=re.compile("^Facts")).click()
        else:
            page.locator(".rail").get_by_role("button", name=re.compile("^Facts")).click()
        page.wait_for_function("() => location.search === '?role=fact'")
        assert page.evaluate("window.handed") == ["/models?role=fact"]
        assert page.locator(".tlist-row[data-name]").count() == page.locator(".tlist-row[data-role=fact]").count() > 0

        # ---- a table's page ----
        page.locator(".tlist-row[data-name=fct_marketing] a.tlist-link").click()
        page.locator(".thing-page .about").wait_for()
        assert page.evaluate("location.pathname") == "/models/fct_marketing" and tabs.count() == 0 and sections.count() == 0
        if not phone:
            assert bar() == ["Metrics", "Developers*"]
        crumbs = page.locator(".thing-head nav.crumbs a")
        assert crumbs.all_inner_texts() == ["Developers", "Tables", "Facts"]  # the place the bar names, as in ml dev
        assert [link.get_attribute("href") for link in crumbs.all()] == ["/relationships", "/models", "/models?role=fact"]
        assert page.locator("h1 .metric-title").inner_text() == "fct_marketing" and page.locator("h1").count() == 1
        assert {"GET /models/fct_marketing"} <= set(asked) and "GET /relationships" not in asked
        # a file is not opened from a host's page: its link copies the path
        file = page.locator(".about .thing-file").first
        assert file.get_attribute("aria-label") == "The file that makes it: pipeline/models/fct_marketing.sql. Copy the path"
        file.click()
        page.wait_for_function("() => navigator.clipboard.readText().then((text) => text === 'pipeline/models/fct_marketing.sql')")
        # no way in to changing links: this host can't open a proposal, and only ml dev writes the files
        page.get_by_role("region", name="More about fct_marketing").get_by_role("button", name=re.compile("^Joins")).click()
        joins = page.get_by_role("region", name="Joins", exact=True)
        joins.locator(".thing-row").first.wait_for()
        assert page.get_by_role("link", name="Edit links").count() == 0 and page.get_by_role("link", name="Set it up").count() == 0
        assert root.get_by_role("button", name=re.compile("Open (the file|in)")).count() == 0

        # ---- Back is the host's: its router returns to the address, the list is drawn from it ----
        page.go_back()
        page.locator(".tlist-page .tlist-row").first.wait_for()
        assert page.evaluate("location.pathname + location.search") == "/models?role=fact"
        assert page.locator(".tlist-row[data-name]").count() == page.locator(".tlist-row[data-role=fact]").count() > 0

        # ---- Overview, where the bar said Relationships ----
        tabs.get_by_role("link", name="Overview").click()
        page.locator(".lin-page .shelf").first.wait_for()
        assert page.evaluate("location.pathname") == "/relationships" and named() == ["Overview*", "Tables", "Exports"]
        assert page.locator("h1").all_inner_texts() == ["Developers"] and page.locator(".rel-page").count() == 0
        assert page.get_by_role("link", name="Edit links").count() == 0
        # a raw table has no page at /models: it is drawn here, under the same bar
        page.evaluate("window.handle.navigate('/relationships?focus=source.exchange_rates.rates'); window.handle.ready()")
        page.locator(".thing-page .about").wait_for()
        assert page.locator(".thing-head nav.crumbs a").all_inner_texts() == ["Developers", "Tables", "Raw tables"]
        assert page.locator(".about .thing-file").first.get_attribute("aria-label").endswith("Copy the path")

        # ---- a metric's page: where it comes from, as ml dev says it ----
        page.evaluate("window.handle.navigate('/metrics/cpa'); window.handle.ready()")
        page.locator(".more-card .fold").first.wait_for()
        assert tabs.count() == 0 and sections.count() == 0
        if not phone:
            assert bar() == ["Metrics*", "Developers"]
        assert page.locator(".calc-card .wayback .wayback-label").inner_text() == "One way back to raw data"
        flow = page.get_by_role("region", name="Where it sits, from raw data to dashboards")
        assert flow.count() == 1
        assert [cap for cap in flow.locator(".flowline-row > li").evaluate_all("(nodes) => nodes.map((node) => node.dataset.cap || '')") if cap] == ["Upstream", "Downstream"]
        assert "Where it's defined" in page.locator(".more-card .fold-title").all_inner_texts()
        assert page.locator(".rel-joins").count() == 0  # the table's page says what it joins

        # ---- the history and the window's title are the host's ----
        assert page.title() == "The host's own title"
        page.mouse.wheel(0, 400)
        page.wait_for_timeout(400)  # past the pause after which ml dev's own frame notes the place
        assert page.evaluate("history.state") is None
        assert _local_only(asked) == [], asked
        assert o.errors == []

        # ---- a host that can open a proposal keeps the way in to changing links ----
        del asked[:]
        page.evaluate(DATA_HOST, {"propose": True, "at": "/models/fct_marketing"})
        page.locator(".thing-page .about").wait_for()
        page.get_by_role("region", name="More about fct_marketing").get_by_role("button", name=re.compile("^Joins")).click()
        assert page.get_by_role("region", name="Joins", exact=True).get_by_role("link", name="Edit links").get_attribute("href") == "/relationships?edit=1&table=fct_marketing"
        page.evaluate("window.handle.navigate('/relationships'); window.handle.ready()")
        page.locator(".lin-page .shelf").first.wait_for()
        page.get_by_role("link", name="Edit links").click()
        page.locator(".rel-page .rel-box").first.wait_for()
        assert page.evaluate("location.pathname + location.search") == "/relationships?edit=1"
        # under the place's title and tabs, as in ml dev: the way back to Overview, then what the page is for
        assert page.locator("h1").all_inner_texts() == ["Developers"] and named() == ["Overview*", "Tables", "Exports"] and page.locator(".crumbs").count() == 0
        assert page.locator(".rel-edit-head").inner_text().split("\n")[-1].strip() == "Edit links: how your tables join, and the columns that link them."
        if not phone:
            assert bar() == ["Metrics", "Developers*"]
        assert page.locator(".rel-page").get_by_role("button", name="Link two tables").count() == 1
        assert page.locator(".rel-back").inner_text().strip() == "Overview" and page.locator(".rel-back").get_attribute("href") == "/relationships"
        assert page.locator(".rel-readonly-note").count() == 0
        assert _local_only(asked) == [], asked

        # ---- off, as a host that says nothing of it: the pages and the names it had ----
        del asked[:]
        page.evaluate(DATA_HOST, {"data": False})
        page.locator(".models-table").wait_for()
        was = [link.inner_text() + ("*" if "on" in (link.get_attribute("class") or "").split() else "") for link in sections.get_by_role("link").all()]
        assert was == ["Metrics", "Models*", "Relationships"] and page.locator("h1").inner_text().split("\n")[0].strip() == "Models"
        assert page.locator(".line-tabs").count() == 0 and page.locator(".top nav").get_by_role("link", name="Developers").count() == 0
        assert page.locator(".tlist-page").count() == 0 and "GET /lineage" not in asked and "GET /models" in asked
        page.evaluate("window.handle.navigate('/relationships'); window.handle.ready()")
        page.locator(".rel-page").wait_for()
        assert page.locator("h1").inner_text().split("\n")[0].strip() == "Relationships" and page.locator(".crumbs a").all_inner_texts() == ["Metrics"]
        assert "GET /lineage" not in asked and page.title() == "The host's own title"
        assert o.errors == []


def test_print_mode_and_an_embed_have_no_sidebar(site, opened):  # noqa: F811
    o = opened()
    page = o.dashboard(site, "growth")
    page.evaluate(HOST, {"chrome": "full", "print": True})
    assert page.locator(".side").is_hidden() and page.locator(".phone-bar").is_hidden() and page.locator(".skip-link").is_hidden()
    assert page.locator(".page").bounding_box()["x"] == 0 and page.locator(".ml").bounding_box()["width"] == 1200
    # four stats across, as a report has them, whatever the window
    tops = page.evaluate(f"[...{ROOT}.querySelectorAll('.b-stat')].slice(0, 4).map((card) => Math.round(card.getBoundingClientRect().top))")
    assert len(set(tops)) == 1
    page.evaluate(HOST, {"chrome": "full", "embed": {"blocks": [0, 1], "controls": False}})
    assert page.locator(".side, .phone-bar, .top, .frame").count() == 0 and page.locator(".card").count() == 2
    assert json.loads(page.evaluate(f"JSON.stringify([...{ROOT}.querySelector('.ml').children].map((node) => node.className))")) == ["banners", "page"]
    assert o.errors == []


def test_a_dashboards_controls_share_one_row_beside_the_sidebar(site, opened):
    """Dates, the grains, compare, a filter and + Filter sit on one row on a laptop, not with
    + Filter alone on a second one."""
    for width in (1600, 1440, 1280):
        o = opened(width=width)
        page = o.dashboard(site, "growth")
        tops = page.evaluate("""() => [...document.getElementById("ml").shadowRoot.querySelectorAll(".controls button.trigger, .controls .segmented")]
            .map((node) => Math.round(node.getBoundingClientRect().top))""")
        assert len(tops) >= 5 and len(set(tops)) == 1, (width, tops)
        # on a small laptop the button keeps the range's name; its days stay in its label, and on every card
        dates = page.locator(".date-trigger")
        assert ("20 Sep" in dates.inner_text()) == (width > 1400) and dates.get_attribute("aria-label") == "Dates: Last 90 days, 20 Sep – 18 Dec"
        assert o.errors == []


def test_the_mark_is_in_the_sidebar_the_phone_bar_and_the_tab(site, opened):
    """The same mark as the site's and the cloud's: its tile turns over with the theme, its three
    sheets don't, and the browser's tab has it too."""
    sheets = ["rgb(255, 171, 26)", "rgb(255, 79, 123)", "rgb(138, 99, 255)"]  # amber, pink, violet: violet on top
    fills = "(mark) => [...mark.children].map((node) => getComputedStyle(node).fill)"
    for theme, tile, ink in (("light", "rgb(10, 12, 17)", "rgb(244, 246, 250)"), ("dark", "rgb(244, 246, 250)", "rgb(10, 12, 17)")):
        o = opened()
        o.page.emulate_media(color_scheme=theme)
        page = o.dashboard(site, "growth")
        assert page.locator(".side .brand .mark").evaluate(fills) == [*sheets, tile, ink]
        icons = page.evaluate("""async () => {
          const links = [...document.querySelectorAll("link[rel~=icon], link[rel=apple-touch-icon]")];
          return Promise.all(links.map(async (link) => [(await fetch(link.href)).status, new URL(link.href).pathname]));
        }""")
        assert icons == [[200, "/assets/brand/favicon.ico"], [200, "/assets/brand/icon.svg"], [200, "/assets/brand/apple-touch-icon.png"]]
        assert o.errors == []
    o = opened(width=390, height=844)
    page = o.dashboard(site, "growth")
    assert page.locator(".phone-bar .mark").is_visible()
