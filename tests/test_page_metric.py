"""A metric's page, top to bottom, in a real browser (web/metrics.js, web/metrics/more.js).

Run with:  uv run --with playwright pytest tests/test_page_metric.py -m browser

`ml dev` serves a copy of the built marketing sample (ML_TODAY is 2026-12-18) and Chromium
opens it at 1280 and 390 px, in light and in dark. How it's calculated, the page's first card,
is in test_page_calculation.py.

What is here:
- what it is: the category above the name, no file path or code name, a Predicted tag;
- How it's doing: the number and its change are the dashboard's stat card's, it opens on the
  last 90 days by week against the 90 days before, a link's own view still wins, and a split
  chart keeps the number for the whole;
- the card's menu: the table, hours, conditions, the SQL with rows and milliseconds, the CSV,
  Recent explores, and only what applies;
- the rest folded: summaries, Group by grouping the chart, a search past a dozen, rows with
  nothing to say left out, the open rows remembered, and everything the old cards showed now
  in Ask for it and Where it's defined;
- everyday words outside those two rows; the keyboard; a phone; names that are markup;
- mounted by a host in a narrow frame, where the page goes by its own width; an older server.
"""

from __future__ import annotations

import json
import re
import shutil
import signal
import urllib.request

import pytest
from test_web import free_port, start_ml_dev, wait_for

pytestmark = pytest.mark.browser

ROOT = "document.getElementById('ml').shadowRoot"
SHAPES = [(1280, "light"), (1280, "dark"), (390, "light"), (390, "dark")]
EVIL = "<img src=x onerror=alert(1)>"
DEVELOPER_WORDS = re.compile(r"\b(kind|simple|ratio|derived|cumulative|base grain|entity|semantic model|held-out|numerator|denominator)\b", re.I)


@pytest.fixture(scope="module")
def site(project, tmp_path_factory):
    root = tmp_path_factory.mktemp("page-metric") / "demo"
    shutil.copytree(project.root, root, ignore=shutil.ignore_patterns(".lock", "building"))
    port = free_port()
    process = start_ml_dev(root, port)
    wait_for(port, process)
    yield f"http://127.0.0.1:{port}"
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=10)
    except Exception:  # noqa: BLE001 - it didn't stop in time: stop it for good
        process.kill()


class Opened:
    def __init__(self, browser, width: int, scheme: str):
        self.width = width
        self.scheme = scheme
        self.phone = width < 641
        self.context = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme, has_touch=self.phone,
                                           accept_downloads=True)
        self.context.grant_permissions(["clipboard-read", "clipboard-write"])
        self.page = self.context.new_page()
        self.errors: list[str] = []
        self.dialogs: list[str] = []
        self.explores: list[dict] = []
        self.page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("dialog", lambda d: (self.dialogs.append(d.message), d.dismiss()))
        self.page.on("request", lambda r: self.explores.append(r.post_data_json) if r.url.endswith("/api/explore") else None)


@pytest.fixture(params=SHAPES, ids=[f"{width}-{scheme}" for width, scheme in SHAPES])
def opened(request, browser):
    width, scheme = request.param
    made = Opened(browser, width, scheme)
    yield made
    made.context.close()
    assert made.errors == []
    assert made.dialogs == []


def api(base: str, path: str, body: dict | None = None) -> dict:
    request = urllib.request.Request(f"{base}/api{path}", data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(request, timeout=60) as response:
        return json.load(response)


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def location(page) -> str:
    return page.evaluate("location.pathname + location.search")


def fits(o: Opened) -> bool:
    return o.page.evaluate("document.documentElement.scrollWidth") <= o.width


def go(page, base: str, path: str):
    """Opens a metric's page and waits for its chart or table; returns the How it's doing card."""
    page.goto(f"{base}/metrics/{path}")
    card = page.locator(".doing-card")
    card.locator(".explore-result canvas, .explore-result table, .explore-result .empty").first.wait_for()
    settled(page)
    return card


def settled(page) -> None:
    page.wait_for_function(f"() => !{ROOT}.querySelector('.explore-result.stale') && !{ROOT}.querySelector('.explore-result .skeleton')")


def grains(card) -> list[str]:
    return [button.get_attribute("data-grain") for button in card.get_by_role("group", name="Grain").get_by_role("button").all()]


def menu(page, item: str | None = None) -> list[str]:
    """Opens the card's menu; picks `item`, or returns what it offers and closes it."""
    page.locator(".doing-card .card-head .block-menu-button").click()
    if item is not None:
        page.get_by_role("menuitem", name=item, exact=True).click()
        return []
    found = page.get_by_role("menuitem").all_inner_texts()
    page.keyboard.press("Escape")
    return found


def row(page, key: str, open_: bool = True):
    """A folded row's body, opened (or its head, with open_=False)."""
    fold = page.locator(f".more-card .fold[data-fold={key}]")
    head = fold.locator(".fold-head")
    if not open_:
        return head
    if head.get_attribute("aria-expanded") != "true":
        head.click()
    return fold.locator(".fold-body")


def changed(page, name: str, change) -> None:
    """Answers GET /api/metrics/{name} with the server's own answer, changed."""
    def answer(route):
        found = route.fetch().json()
        change(found)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(found))

    page.route(f"**/api/metrics/{name}", answer)


# ---- what it is ---------------------------------------------------------------------------------


def worn(page, name: str) -> str:
    """One of the page's own colours, as a node that wears it has it."""
    return page.evaluate(f"""(name) => {{
        const node = document.createElement("i");
        node.style.color = `var(${{name}})`;
        {ROOT}.querySelector(".ml").append(node);
        const colour = getComputedStyle(node).color;
        node.remove();
        return colour;
    }}""", name)


def test_the_top_says_what_it_is_in_everyday_words(site, opened):
    o, page = opened, opened.page
    go(page, site, "cpa")
    assert page.locator(".crumbs").get_by_role("link").all_inner_texts() == ["Metrics", "Marketing"]
    assert page.locator("h1").inner_text().strip() == "CPA"
    assert page.locator("h1 .bookmark.on").get_attribute("aria-label") == "Featured"
    description = page.locator(".metric-head .metric-lede")
    assert description.inner_text() == api(site, "/metrics/cpa")["description"]
    assert description.evaluate("(node) => getComputedStyle(node).fontSize") == "16px"
    # the file that defines it is over everything; no code name and no button beside the title
    assert page.locator(".file").first.inner_text() == "pipeline/models/metrics.yml"
    assert page.locator(".metric-head .file, .metric-head .name-chip, .metric-head .actions").count() == 0
    # the cards, in order; the line of stops (where it sits, from raw data to dashboards) is under How it's doing
    assert page.evaluate(f"""() => [...{ROOT}.querySelector('.metric-head').parentElement.children].filter((each) => !each.hidden)
        .map((each) => each.classList[each.classList.length - 1])""") == ["crumbs", "file", "metric-head", "calc-card", "explore-area", "metric-flow", "more-card"]
    assert page.locator(".card h2").all_inner_texts()[:2] == ["How it's calculated", "How it's doing"]
    # outside the file's name and the rows about queries and files the page uses no modelling words
    outside = page.evaluate(f"""() => {{
        const copy = {ROOT}.querySelector('.metric-head').parentElement.cloneNode(true);
        for (const key of ['ask', 'developers']) copy.querySelector(`[data-fold=${{key}}]`)?.remove();
        copy.querySelector('.file')?.remove();
        return copy.textContent;
    }}""")
    assert DEVELOPER_WORDS.findall(outside) == []
    assert fits(o)
    # the category is a link to the list narrowed to it, and stays in the app
    page.evaluate("window.sameDocument = true")
    page.locator(".crumbs").get_by_role("link", name="Marketing").click()
    page.wait_for_function("location.pathname === '/metrics'")
    assert location(page) == "/metrics?category=Marketing" and page.evaluate("window.sameDocument") is True


def test_a_predicted_metric_is_tagged_forecast_and_a_plain_one_has_no_bookmark(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "predicted_gross_adds")
    assert page.locator("h1 .forecast-tag").inner_text() == "Predicted"
    assert page.locator("h1 .forecast-tag").evaluate("(node) => getComputedStyle(node).color") == worn(page, "--predicted")
    assert page.locator(".metric-head .predicted-badge").count() == 0  # the calculation says it in words
    assert card.locator(".doing-number .predicted-key").inner_text() == "Predicted"
    outside = page.evaluate(f"""() => {{
        const copy = {ROOT}.querySelector('.metric-head').parentElement.cloneNode(true);
        for (const key of ['ask', 'developers']) copy.querySelector(`[data-fold=${{key}}]`)?.remove();
        copy.querySelector('.file')?.remove();
        return copy.textContent;
    }}""")
    assert DEVELOPER_WORDS.findall(outside) == []
    found = dict(tuple(squash(text).split(" ", 1)) for text in row(page, "developers").locator(".dev-fact").all_inner_texts() if squash(text).startswith(("Predicts", "Held-out")))
    assert found["Predicts"] == "gross_adds" and re.match(r"error \d+\.\d% a day$", found["Held-out"])
    detail = api(site, "/metrics/channel_count")
    assert detail["featured"] is False
    go(page, site, "channel_count")
    assert page.locator("h1 .bookmark").count() == 0 and page.locator("h1 .forecast-tag").count() == 0
    assert fits(o)


def test_a_metric_the_projects_own_python_predicts_wears_the_same_label(site, opened):
    """`madeBy` is the project's own Python file that predicts a metric. It gets the label of everything
    predicted and says where it comes from, but it is no line into the future: its chart and dates stay."""
    o, page = opened, opened.page
    file = "predictions/customer_ltv/model.py"

    def made(route):
        response = route.fetch()
        body = response.json()
        if "metrics" in body:
            for metric in body["metrics"]:
                if metric["name"] == "channel_count":
                    metric["madeBy"] = file
        elif body.get("name") == "channel_count":
            body["madeBy"] = file
        route.fulfill(response=response, json=body)
    page.route("**/api/metrics?*", made)
    page.route("**/api/metrics/channel_count", made)
    opens: list[dict] = []
    page.route("**/api/open", lambda route: (opens.append(route.request.post_data_json), route.fulfill(json={"opened": True}))[1])
    # the list: the same small label as a forecast's, and its tooltip names the file
    page.goto(f"{site}/metrics")
    page.locator(".mrow").first.wait_for()
    tag = page.locator(".mrow[data-name='channel_count'] .forecast-tag")
    assert tag.inner_text() == "Predicted" and tag.get_attribute("title") == f"Predicted by {file}"
    assert tag.evaluate("(node) => getComputedStyle(node).color") == worn(page, "--predicted")
    assert page.locator(".mlist .forecast-tag").all_inner_texts() == ["Predicted", "Predicted"]  # the forecast, and this one
    # its page: the label, and where it comes from; the file's name opens it
    card = go(page, site, "channel_count")
    assert page.locator("h1 .forecast-tag").inner_text() == "Predicted"
    facts = page.locator(".metric-facts")
    assert f"Predicted by {file}" in squash(facts.inner_text())
    facts.get_by_role("button", name=file).click()
    page.wait_for_function("() => true")
    until = __import__("time").monotonic() + 5
    while not opens and __import__("time").monotonic() < until:
        page.wait_for_timeout(50)
    assert opens == [{"made": "channel_count"}]
    # not a forecast over time: no Predicted key by the number, the usual dates, a solid line's switch
    assert card.locator(".doing-number .predicted-key").count() == 0
    assert o.explores[-1]["dates"] == "last_90_days"
    assert fits(o)


def test_start_at_zero_is_a_switch_that_lives_in_the_link(site, opened):
    o, page = opened, opened.page
    picture = "(card) => card.querySelector('.explore-result canvas').toDataURL()"
    card = go(page, site, "gross_adds")
    switch = card.get_by_role("switch", name="Start at zero")
    # on, and a bare link says so
    assert switch.get_attribute("aria-checked") == "true" and "zero" not in location(page)
    assert switch.evaluate("(node) => node.getBoundingClientRect().height") >= 44
    from_zero = card.evaluate(picture)
    # off by the keyboard: the axis fits the numbers, the link says so, and nothing is asked again
    asked = len(o.explores)
    switch.focus()
    page.keyboard.press("Space")
    page.wait_for_function("() => location.search.includes('zero=off')")
    assert switch.get_attribute("aria-checked") == "false" and location(page) == "/metrics/gross_adds?zero=off"
    settled(page)
    fitted = card.evaluate(picture)
    assert fitted != from_zero and len(o.explores) == asked
    # a reload keeps it, with grouped lines too
    card = go(page, site, "gross_adds?zero=off&by=brand__name")
    switch = card.get_by_role("switch", name="Start at zero")
    assert switch.get_attribute("aria-checked") == "false"
    assert location(page) == "/metrics/gross_adds?by=brand__name&zero=off"
    grouped = card.evaluate(picture)
    switch.click()
    page.wait_for_function("() => !location.search.includes('zero')")
    settled(page)
    assert switch.get_attribute("aria-checked") == "true" and card.evaluate(picture) != grouped
    # Back undoes it
    page.go_back()
    page.wait_for_function("() => location.search.includes('zero=off')")
    card = page.locator(".doing-card")
    card.locator(".explore-result canvas").first.wait_for()
    assert card.get_by_role("switch", name="Start at zero").get_attribute("aria-checked") == "false"
    # a ratio opens fitted to its numbers; its link says when it starts at zero instead
    card = go(page, site, "cpa")
    switch = card.get_by_role("switch", name="Start at zero")
    assert switch.get_attribute("aria-checked") == "false" and "zero" not in location(page)
    switch.click()
    page.wait_for_function("() => location.search.includes('zero=on')")
    card = go(page, site, "cpa?zero=on")
    assert card.get_by_role("switch", name="Start at zero").get_attribute("aria-checked") == "true"
    # a table has no axis, so no switch; the link keeps the choice for the chart
    card = go(page, site, "gross_adds?zero=off&show=table")
    assert card.get_by_role("switch").count() == 0 and card.locator(".chart-options").is_hidden()
    assert location(page) == "/metrics/gross_adds?show=table&zero=off"
    assert fits(o)


def test_sample_data_synonyms_and_owner_are_said_under_the_description(site, opened):
    o, page = opened, opened.page

    def change(found):
        found["samples"] = ["exchange_rates"]
        found["synonyms"] = ["cost per signup", "acquisition cost"]
        found["owner"] = "growth-team"

    changed(page, "cpa", change)
    go(page, site, "cpa")
    assert squash(page.locator(".metric-facts").inner_text()) == "Also called cost per signup and acquisition cost Owner growth-team Bookmarked in catalog.yml"
    note = page.locator(".metric-head .sample-note")
    assert note.get_attribute("role") == "note" and "This metric shows sample data for exchange rates" in note.inner_text()
    assert fits(o)


# ---- How it's doing ---------------------------------------------------------------------------


def test_the_number_and_its_change_are_the_dashboards_card(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "gross_adds")
    assert card.get_by_role("heading", name="How it's doing").is_visible()
    number = card.locator(".doing-number")
    mine = [number.locator(".stat-value").inner_text(), number.locator(".change .figure").inner_text(), squash(number.locator(".change .sr").inner_text())]
    assert number.locator(".doing-dates").inner_text() == "20 Sep – 18 Dec"
    # it opened on the last 90 days by week, against the 90 days before
    assert card.locator(".date-trigger").inner_text().replace("\n", "") == "Last 90 days · 20 Sep – 18 Dec"
    assert grains(card) == ["day", "week", "month", "quarter", "year"]
    assert card.get_by_role("group", name="Grain").locator("[aria-pressed=true]").inner_text() == "Week"
    assert o.explores[-1] == {"metrics": ["gross_adds"], "by": [], "dates": "last_90_days", "grain": "week", "limit": 500, "compare": "previous_period"}
    assert location(page) == "/metrics/gross_adds"
    headline = api(site, "/explore", o.explores[-1])["headline"]
    assert headline["compare"]["label"] == "vs previous 90 days" and "vs previous 90 days" in mine[2]
    # the dashboard's stat card for the same days says the same
    page.goto(f"{site}/dashboards/growth?dates=last_90_days&compare=previous_period")
    # by its whole title: until this card is drawn, "Cost per gross add" would match a looser one
    stat = page.locator(".b-stat").filter(has=page.locator(".stat-head", has_text=re.compile(r"^\s*Gross adds"))).first
    stat.locator(".change .figure").wait_for()
    assert [stat.locator(".stat-value").inner_text(), stat.locator(".change .figure").inner_text(), squash(stat.locator(".change .sr").inner_text())] == mine

    # split, the chart has a line for each brand and the number is still the whole
    card = go(page, site, "gross_adds?by=brand__name")
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.explore-result .legend button').length >= 5")
    assert card.locator(".doing-number .stat-value").inner_text() == mine[0]
    assert fits(o)


def test_a_links_own_view_still_wins(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "cpa?dates=last_10_weeks&grain=month&by=brand__name&show=table&f.channel__group_name=Social")
    assert card.locator(".date-trigger").inner_text().replace("\n", "") == "Last 10 weeks · 12 Oct – 18 Dec"
    assert card.get_by_role("group", name="Grain").locator("[aria-pressed=true]").inner_text() == "Month"
    assert card.get_by_role("button", name="Group by: Brand").count() == 1
    assert card.get_by_role("button", name="Channel group: Social").count() == 1
    assert card.locator("thead th").all_inner_texts()[0] == "Month" and card.locator("canvas").count() == 0
    sent = o.explores[-1]
    assert (sent["dates"], sent["grain"], sent["by"], sent["filters"]) == ("last_10_weeks", "month", ["brand__name"], {"channel__group_name": ["Social"]})
    assert card.locator(".doing-number .doing-dates").inner_text() == "12 Oct – 18 Dec"
    assert "vs previous 10 weeks" in squash(card.locator(".doing-number .change").inner_text())
    assert location(page) == "/metrics/cpa?dates=last_10_weeks&grain=month&f.channel__group_name=Social&by=brand__name&show=table"
    # the controls change the link and ask again
    card.get_by_role("group", name="Grain").get_by_role("button", name="Week", exact=True).click()
    page.wait_for_function("() => !location.search.includes('grain=')")  # by week is how the page opens: the link doesn't say it
    settled(page)
    assert o.explores[-1]["grain"] == "week" and card.locator("thead th").all_inner_texts()[0] == "Week of"
    assert fits(o)


def test_the_menu_holds_what_is_used_less_and_only_what_applies(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "cpa")
    button = card.locator(".card-head .block-menu-button")
    assert button.get_attribute("aria-label") == "More: CPA" and button.get_attribute("aria-haspopup") == "menu"
    assert menu(page) == ["Show as a table", "Add conditions", "Show the SQL", "Download CSV", "Recent explores"]
    assert card.locator(".status").count() == 0 and card.locator(".control-show, .control-advanced").count() == 0

    # the table, and back
    menu(page, "Show as a table")
    assert card.locator("thead th").all_inner_texts() == ["Week of", "CPA"] and card.locator("tbody tr").count() == 14
    assert location(page) == "/metrics/cpa?show=table"
    assert menu(page)[0] == "Show as a chart"
    menu(page, "Show as a chart")
    card.locator("canvas").wait_for()
    assert location(page) == "/metrics/cpa"

    # the SQL, with how much came back and how long it took
    menu(page, "Show the SQL")
    card.locator(".sql-panel .sql-code").wait_for()
    assert re.match(r"14 rows · \d+ ms$", card.locator(".doing-sql .status").inner_text())
    assert "SELECT" in card.locator(".sql-panel .sql-code").inner_text().upper()
    assert "Hide the SQL" in menu(page)
    menu(page, "Hide the SQL")
    assert card.locator(".sql-panel").count() == 0

    # the CSV: the rows of the chart
    with page.expect_download() as download:
        menu(page, "Download CSV")
    assert download.value.suggested_filename == "metric-cpa-2026-09-20_2026-12-18.csv"
    lines = open(download.value.path(), "rb").read().decode("utf-8-sig").strip().split("\r\n")
    assert lines[0] == "Week of,CPA" and len(lines) == 15 and lines[1].startswith("2026-09-14,")

    # conditions: the builder's control comes into the row, and opens
    menu(page, "Add conditions")
    assert card.locator(".control-advanced").count() == 1
    page.keyboard.press("Escape")
    assert "Add conditions" not in menu(page)

    # Recent explores opens the row of that name, where the list is
    menu(page, "Recent explores")
    recent = page.locator(".more-card .dev-recent")
    assert recent.is_visible() and row(page, "recent", open_=False).get_attribute("aria-expanded") == "true"
    assert recent.locator(".recent").first.inner_text().split("\n")[:2] == ["CPA", "Last 90 days · week"]
    assert page.evaluate(f"{ROOT}.activeElement.classList.contains('recent')")
    assert fits(o)


def test_hours_are_behind_the_menu_for_a_metric_kept_by_the_hour(site, opened):
    o, page = opened, opened.page
    hourly = next(m["name"] for m in api(site, "/metrics?set=all")["metrics"] if api(site, f"/metrics/{m['name']}")["baseGrain"] == "hour")
    card = go(page, site, hourly)
    grain = card.get_by_role("group", name="Grain")
    assert "hour" not in grains(card) and grain.locator("[aria-pressed=true]").inner_text() == "Week"
    card = go(page, site, f"{hourly}?dates=last_7_days")
    assert "By the hour" in menu(page)
    menu(page, "By the hour")
    page.wait_for_function("() => location.search.includes('grain=hour')")
    settled(page)
    grain = card.get_by_role("group", name="Grain")
    assert grain.locator("[aria-pressed=true]").inner_text() == "Hour" and o.explores[-1]["grain"] == "hour"
    assert "By the hour" not in menu(page)
    grain.get_by_role("button", name="Day", exact=True).click()
    page.wait_for_function("() => location.search.includes('grain=day')")
    assert "hour" not in grains(card)
    # a link written before the menu still opens by the hour
    card = go(page, site, f"{hourly}?dates=last_7_days&grain=hour")
    assert card.get_by_role("group", name="Grain").locator("[aria-pressed=true]").inner_text() == "Hour"
    assert fits(o)


def test_an_older_server_without_the_headline_still_draws_the_chart(site, opened):
    o, page = opened, opened.page

    def explore(route):
        if "compare" in (route.request.post_data_json or {}):
            route.fulfill(status=400, content_type="application/json", body=json.dumps({"error": "Unknown key: compare.", "code": "bad_request"}))
        else:
            route.continue_()

    page.route("**/api/explore", explore)
    card = go(page, site, "cpa")
    assert card.locator("canvas").count() == 1 and not card.locator(".doing-number").is_visible()
    assert [("compare" in body) for body in o.explores] == [True, False]
    card.get_by_role("group", name="Grain").get_by_role("button", name="Month").click()
    page.wait_for_function("() => location.search.includes('grain=month')")
    settled(page)
    assert "compare" not in o.explores[-1] and len(o.explores) == 3  # it isn't asked for again
    o.errors[:] = [each for each in o.errors if "400" not in each]  # the browser's own line for the refusal


# ---- the rest, folded ---------------------------------------------------------------------------


def test_the_rest_is_folded_with_a_summary_and_split_it_by_splits_the_chart(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "cpa")
    rows = page.locator(".more-card .fold")
    assert [squash(text) for text in rows.locator(".fold-head").all_inner_texts()] == [
        "Group by Brand, Channel group, Channel",
        "Used in Channels and brands, Growth overview",
        "Related metrics Gross adds, Spend, Channels, Gross billings",
        "Ask for it ml query cpa --by brand__name --grain month --dates last_12_months",
        "Where it's defined fct_marketing · pipeline/models/metrics.yml",
        "Recent explores The last 10, kept in this browser",
    ]
    heads = rows.locator(".fold-head")
    assert {head.get_attribute("aria-expanded") for head in heads.all()} == {"false"}
    assert page.locator(".more-card .fold-body:visible").count() == 0
    assert rows.locator("h2").count() == 6  # each row is a heading

    # Split it by: the labels; a click splits the chart above, a second takes the split away
    head = row(page, "split", open_=False)
    head.click()
    body = page.locator(f".more-card #{head.get_attribute('aria-controls')}")
    assert head.get_attribute("aria-expanded") == "true" and body.is_visible()
    options = body.get_by_role("group", name="Group the chart by").get_by_role("button")
    # each dimension is under the entity it belongs to, and the entity itself groups by its key
    groups = body.locator(".split-groups > .split-group")
    assert groups.evaluate_all("(nodes) => nodes.map((node) => [node.getAttribute('aria-label'), [...node.querySelectorAll('.split-option')].map((each) => each.dataset.dimension)])") == [
        ["Brand", ["brand", "brand__name"]], ["Channel", ["channel", "channel__group_name", "channel__name"]]]
    dimensions = api(site, "/metrics/cpa")["dimensions"]
    assert sorted(options.locator(".split-name").all_inner_texts()) == sorted(each["name"] for each in dimensions if each["kind"] != "time")
    # the dates are named once, under them
    assert body.locator(".split-also .split-name").all_inner_texts() == [each["name"] for each in dimensions if each["kind"] == "time"]
    pressed = lambda: [option.get_attribute("data-dimension") for option in options.all() if option.get_attribute("aria-pressed") == "true"]  # noqa: E731
    pick = lambda name: body.locator(f".split-option[data-dimension={name}]")  # noqa: E731
    assert body.get_by_role("searchbox").count() == 0
    pick("brand__name").click()
    page.wait_for_function("() => location.search === '?by=brand__name'")
    settled(page)
    assert card.get_by_role("button", name="Group by: Brand").count() == 1 and o.explores[-1]["by"] == ["brand__name"]
    assert pressed() == ["brand__name"]
    # picked in the control above, the row follows
    card.get_by_role("button", name="Group by: Brand").click()
    page.get_by_role("dialog", name="Pick a dimension").locator(".dim-option[data-name=channel__name]").click()
    page.wait_for_function("() => location.search === '?by=channel__name'")
    assert pressed() == ["channel__name"]
    pick("channel__name").click()
    page.wait_for_function("() => location.search === ''")
    assert pressed() == []

    # Used in and Related metrics: links, with why in plain words
    assert [squash(text) for text in row(page, "used").locator("li").all_inner_texts()] == ["Channels and brands dashboard", "Growth overview dashboard"]
    assert row(page, "used").get_by_role("link", name="Growth overview").get_attribute("href") == "/dashboards/growth"
    why = {"an input": "part of its calculation", "made from it": "calculated from it", "shares its inputs": "shares a part with it", "same semantic model": "from the same table"}
    related = api(site, "/metrics/cpa")["related"]
    assert [squash(text) for text in row(page, "related").locator("li").all_inner_texts()] == [f"{each['label']} {why[each['why']]}" for each in related]
    assert {each["why"] for each in related} == {"an input", "same semantic model"}
    assert fits(o)

    # the rows left open are open the next time, on any metric
    go(page, site, "spend")
    assert [head.get_attribute("aria-expanded") for head in page.locator(".more-card .fold-head").all()] == ["true", "true", "true", "false", "false", "false"]
    assert json.loads(page.evaluate("localStorage.getItem('ml:/api:metric-rows')")) == ["split", "used", "related"]
    row(page, "used", open_=False).click()
    go(page, site, "cpa")
    assert [head.get_attribute("aria-expanded") for head in page.locator(".more-card .fold-head").all()] == ["true", "false", "true", "false", "false", "false"]
    # Used in says what predicts a metric, and what it is a target for
    go(page, site, "gross_adds")
    assert [squash(text) for text in row(page, "used").locator("li").all_inner_texts()][-1] == "predicted_gross_adds a forecast of it"


def test_rows_with_nothing_to_say_are_left_out_and_a_long_list_can_be_searched(site, opened):
    o, page = opened, opened.page

    def change(found):
        found["dashboards"], found["related"], found["plans"], found["predictedBy"] = [], [], [], []
        found["dimensions"] = [{"name": f"order__way_{n:02d}", "label": f"Way {n:02d}", "kind": "category"} for n in range(15)] + [
            {"name": "order", "label": "Order key", "kind": "entity"}, {"name": "metric_time", "label": "Time", "kind": "time"}]

    changed(page, "cpa", change)
    go(page, site, "cpa")
    assert page.locator(".more-card .fold-title").all_inner_texts() == ["Group by", "Ask for it", "Where it's defined", "Recent explores"]
    assert squash(row(page, "split", open_=False).locator(".fold-sum").inner_text()) == "Way 00, Way 01, Way 02 and 12 more"
    body = row(page, "split")
    search = body.get_by_role("searchbox", name="Search 16 ways to group")
    assert body.locator(".split-option:visible").count() == 16  # and the entity they belong to
    search.fill("way 1")
    assert body.locator(".split-option:visible .split-label").all_inner_texts() == ["Order", "Way 10", "Way 11", "Way 12", "Way 13", "Way 14"]
    search.fill("way_07")  # the name finds it too
    assert body.locator(".split-option:visible .split-label").all_inner_texts() == ["Order", "Way 07"]
    search.fill("zzz")
    assert body.locator(".split-option:visible").count() == 0 and body.locator(".split-none").inner_text() == "Nothing matches “zzz”."
    assert fits(o)

    def bare(found):
        change(found)
        found["dimensions"] = [{"name": "metric_time", "label": "Time", "kind": "time"}]

    page.unroute("**/api/metrics/cpa")
    changed(page, "cpa", bare)
    go(page, site, "cpa")
    assert page.locator(".more-card .fold-title").all_inner_texts() == ["Ask for it", "Where it's defined", "Recent explores"]


def test_the_last_rows_say_how_to_ask_for_it_and_where_it_is_defined_once(site, opened):
    """What the page above already says (type, aggregation, expression, filter, format, category, grains,
    and where it sits between raw data and dashboards) isn't said again; what is left is how to ask
    for it, where it is defined, and the explores run here."""
    o, page = opened, opened.page
    detail = api(site, "/metrics/cpa")
    go(page, site, "cpa")
    assert page.locator(".more-card .fold-title", has_text="For developers").count() == 0
    # Ask for it: the name a query uses, the command and the AI tool's arguments, each with Copy
    ask = row(page, "ask")
    assert squash(ask.locator(".ask-name").inner_text()) == "Its name in queries cpa Copy"
    ask.get_by_role("button", name="Copy: the name in queries").click()
    page.locator(".toast", has_text="Name copied.").wait_for()
    assert page.evaluate("navigator.clipboard.readText()") == "cpa"
    assert ask.locator(".dev-example pre").first.inner_text() == detail["example"]["command"]
    ask.get_by_role("button", name="Copy: In a terminal").click()
    page.locator(".toast", has_text="Command copied.").wait_for()
    assert page.evaluate("navigator.clipboard.readText()") == detail["example"]["command"]
    assert ask.get_by_role("button", name="Copy: For an AI tool (MCP arguments)").count() == 1
    # Where it's defined: the table and the file as links, and only what the page doesn't say elsewhere
    # (what it is built from and where it is used is the line of stops above: tests/test_page_relationships.py)
    source = row(page, "developers")
    facts = {squash(fact.locator("dt").inner_text()): squash(fact.locator("dd").inner_text()) for fact in source.locator(".dev-fact").all()}
    assert facts == {
        "Counted from": "fct_marketing its columns, links and SQL are on the table's page",
        "Defined in": "pipeline/models/metrics.yml",
        "Change": "Down is good (guessed from the name)",
    }
    # the file is the same link as on a table's page: a press opens it in an editor, or copies its path
    file = source.locator(".dev-file .thing-file")
    assert file.get_attribute("aria-label") == "The file that defines it: pipeline/models/metrics.yml. Open the file"
    assert source.get_by_role("link", name="See what it is built from, and where it is used").count() == 0
    assert source.get_by_role("link", name="fct_marketing", exact=True).get_attribute("href") == "/models/fct_marketing"
    assert source.locator(".rel-joins").count() == 0  # the table's page draws its links
    # Recent explores: its own row
    assert row(page, "recent").locator(".dev-recent .recent").first.inner_text().split("\n")[:2] == ["CPA", "Last 90 days · week"]
    assert fits(o)


# ---- keyboard, a phone, markup -----------------------------------------------------------------


def test_the_keyboard_works_the_rows_and_the_menu(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "cpa")
    head = row(page, "used", open_=False)
    head.focus()
    page.keyboard.press("Enter")
    assert head.get_attribute("aria-expanded") == "true"
    assert head.evaluate("(node) => node.matches(':focus-visible') && getComputedStyle(node).outlineStyle") == "solid"
    page.keyboard.press("Tab")
    assert page.evaluate(f"{ROOT}.activeElement.textContent") == "Channels and brands"
    head.focus()
    page.keyboard.press("Space")
    assert head.get_attribute("aria-expanded") == "false" and not page.locator(f".more-card #{head.get_attribute('aria-controls')}").is_visible()
    # the menu: Enter opens it on its first item, the arrows move, Escape gives the button its focus back
    button = card.locator(".card-head .block-menu-button")
    button.focus()
    page.keyboard.press("Enter")
    page.get_by_role("menu").wait_for()
    assert page.evaluate(f"{ROOT}.activeElement.textContent") == "Show as a table"
    page.keyboard.press("ArrowDown")
    assert page.evaluate(f"{ROOT}.activeElement.textContent") == "Add conditions"
    page.keyboard.press("Escape")
    assert page.get_by_role("menu").count() == 0 and button.evaluate("(node) => node.getRootNode().activeElement === node")
    page.keyboard.press("Enter")
    page.keyboard.press("Enter")
    card.locator("table").wait_for()
    assert location(page) == "/metrics/cpa?show=table"


def test_nothing_is_wider_than_the_window_and_a_finger_can_hit_everything(site, opened):
    o, page = opened, opened.page
    go(page, site, "cpa?by=brand__name")
    for head in page.locator(".more-card .fold-head").all():
        head.click()
    page.locator(".more-card .dev-example pre").first.wait_for()
    assert fits(o)
    wide = page.evaluate(f"""() => {{
        const main = {ROOT}.querySelector('.metric-head').parentElement.getBoundingClientRect();
        return [...{ROOT}.querySelectorAll('.metric-head *, .doing-card *, .more-card *')].filter((each) => each.getClientRects().length && !each.closest('pre, .table-wrap, .sr, .pop'))
          .filter((each) => {{ const box = each.getBoundingClientRect(); return box.left < main.left - 1 || box.right > main.right + 1; }})
          .map((each) => `${{each.tagName}}.${{each.className}}`);
    }}""")
    assert wide == []
    if o.phone:
        short = page.evaluate(f"""() => [...{ROOT}.querySelectorAll('.crumbs a, .metric-head button, .doing-card button, .more-card button, .more-card a')]
            .filter((each) => each.getClientRects().length && getComputedStyle(each).visibility !== 'hidden').map((each) => {{
              const after = getComputedStyle(each, '::after');
              const more = after.content !== 'none' && after.position === 'absolute' ? -(parseFloat(after.top) + parseFloat(after.bottom)) : 0;
              return [(each.getAttribute('aria-label') || each.textContent).trim().slice(0, 40), Math.round(each.getBoundingClientRect().height + more)];
            }}).filter((each) => each[1] < 44)""")
        assert short == []
        # Dates and Grain take the full width of the card
        box = lambda selector: page.locator(selector).first.bounding_box()  # noqa: E731
        assert box(".doing-card .control-dates")["width"] > 300 and box(".doing-card .control-grain")["width"] > 300


def test_names_that_are_markup_stay_text(site, opened):
    o, page = opened, opened.page

    def change(found):
        found["label"], found["description"], found["category"], found["owner"] = EVIL, f"About {EVIL}", EVIL, EVIL
        found["synonyms"], found["tags"], found["group"] = [EVIL], [EVIL], EVIL
        found["related"] = [{"name": "spend", "label": EVIL, "why": EVIL}]
        found["plans"], found["predictedBy"] = [EVIL], [EVIL]
        found["dimensions"] = [{"name": "brand__name", "label": EVIL, "kind": "category"}, *found["dimensions"][1:]]
        found["example"]["command"] = f"ml query {EVIL}"
        found["model"]["file"] = EVIL

    changed(page, "cpa", change)
    go(page, site, "cpa")
    for head in page.locator(".more-card .fold-head").all():
        head.click()
    assert page.locator("h1 .metric-title").inner_text() == EVIL
    assert page.locator(".crumbs a").nth(1).inner_text() == EVIL
    assert page.locator(".crumbs a").nth(1).get_attribute("href") == "/metrics?category=%3Cimg+src%3Dx+onerror%3Dalert%281%29%3E"
    assert page.locator(".split-option[data-dimension=brand__name] .split-label").inner_text() == EVIL
    assert squash(row(page, "related").locator("li").inner_text()) == f"{EVIL} {EVIL}"
    assert page.locator(".doing-card .block-menu-button").get_attribute("aria-label") == f"More: {EVIL}"
    text = page.evaluate(f"{ROOT}.querySelector('.metric-head').parentElement.textContent")
    assert text.count(EVIL) >= 12
    assert page.evaluate(f"{ROOT}.querySelectorAll('.metric-head img, .more-card img, .doing-card img, .crumbs img').length") == 0
    assert fits(o)


# ---- inside a host ------------------------------------------------------------------------------

HOSTED = """async () => {
  const { mount } = await import("/assets/ml.js");
  document.body.replaceChildren();
  const host = document.createElement("div");
  host.id = "ml";
  host.style.width = "560px"; // a narrow frame in a wide window
  document.body.append(host);
  history.replaceState(null, "", "/acme/production/metrics/cpa");
  window.went = [];
  window.handle = mount(host, {
    apiBase: "/api", basePath: "/acme/production", chrome: "embedded",
    features: { openFile: false, events: false, logs: false, mcp: false, sql: false },
    onNavigate: (fullPath) => { window.went.push(fullPath); },
  });
}"""


def test_a_host_mounts_the_page_in_its_own_frame(site, opened):
    o, page = opened, opened.page
    page.goto(f"{site}/metrics")
    page.evaluate(HOSTED)
    card = page.locator(".doing-card")
    card.locator("canvas").wait_for()
    assert page.evaluate(f"{ROOT}.querySelector('.ml').dataset.chrome") == "embedded"
    assert page.locator(".crumbs a").nth(1).get_attribute("href") == "/acme/production/metrics?category=Marketing"
    # no SQL for this role: the menu doesn't offer it; no Open the file either
    page.locator(".doing-card .card-head .block-menu-button").click()
    items = page.get_by_role("menuitem").all_inner_texts()
    page.keyboard.press("Escape")
    assert "Show the SQL" not in items and "Show as a table" in items and "Download CSV" in items
    facts = squash(row(page, "developers").locator(".dev-facts").first.inner_text())
    assert "Defined in pipeline/models/metrics.yml" in facts and "Open the file" not in facts
    # sized by the frame, not the window: at 560 px the controls stack as on a phone
    if not o.phone:
        assert card.locator(".controls").evaluate("(node) => getComputedStyle(node).display") == "grid"
        assert card.locator(".control-dates").bounding_box()["width"] > 400
    assert page.evaluate(f"{ROOT}.querySelector('.metric-head').parentElement.scrollWidth") <= 560
    # a pick goes to the host's router, under its base path
    row(page, "split").locator(".split-option[data-dimension=brand__name]").click()
    page.wait_for_function("() => window.went.length > 0")
    assert page.evaluate("window.went.at(-1)") == "/acme/production/metrics/cpa?by=brand__name"


def test_a_fitted_axis_never_writes_the_same_label_twice(site, opened):
    """Off zero, the numbers can be close together: 1.52% to 1.69%, or $1.21M to $1.24M. An axis's labels
    get the decimals its steps need, and an axis from zero reads as it always did."""
    if opened.width != 1280 or opened.scheme != "light":
        pytest.skip("the words don't change with the shape")
    page = opened.page
    go(page, site, "cpa")
    found = page.evaluate("""async () => {
      const { fmt } = await import("/assets/format.js");
      const { axisStep } = await import("/assets/chartopts.js");
      const axis = (values, info, from, to) => {
        const step = axisStep(values);
        const labels = [];
        for (let at = from; at <= to + step / 1e6; at += step) labels.push(fmt(at, info, { compact: "axis", step }));
        return labels;
      };
      return {
        rate: axis([0.0152, 0.0169], { format: "percent" }, 0.015, 0.017),
        money: axis([1212000, 1238000], { format: "currency" }, 1210000, 1240000),
        ltv: axis([535.2, 570.6], { format: "currency" }, 530, 580),
        fromZero: [0, 0.005, 0.01].map((value) => fmt(value, { format: "percent" }, { compact: "axis" })),
        same: [axisStep([]), axisStep([3, 3]), axisStep([null, 4])],
      };
    }""")
    assert found["rate"] == ["1.50%", "1.55%", "1.60%", "1.65%", "1.70%"]
    assert found["money"] == ["$1.21M", "$1.215M", "$1.22M", "$1.225M", "$1.23M", "$1.235M", "$1.24M"]
    assert found["ltv"] == ["$530", "$540", "$550", "$560", "$570", "$580"]
    assert found["fromZero"] == ["0.0%", "0.5%", "1.0%"] and found["same"] == [None, None, None]
