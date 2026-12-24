"""A sparkline read point by point (web/sparkline.js), in a real browser: the tiny line of a
stat and of a table's column answers the pointer, a finger and the keyboard with a marker on
the nearest point and a tooltip that names its period and value as the big chart does.

Run with: uv run --with playwright pytest -m browser tests/test_page_sparkline.py

ML_TODAY is 2026-12-18 (conftest), so the week of 14 Dec is the one to date and a line ends
on the week of 7 Dec.
"""

from __future__ import annotations

import json
from datetime import date, timedelta

import pytest

from test_page import DRAWN, PRINT, hover, opened, query, site  # noqa: F401 (fixtures)
from test_page_embed import embed

pytestmark = pytest.mark.browser

MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
ROOT = "document.getElementById('ml').shadowRoot"

# The points a line draws, in the window's pixels, read back from its path.
DRAWN_POINTS = """(svg) => {
  const box = svg.getBoundingClientRect(), view = svg.viewBox.baseVal;
  const pairs = svg.querySelector("path").getAttribute("d").split(/[ML]/).filter(Boolean).map((pair) => pair.trim().split(" ").map(Number));
  return pairs.map(([x, y]) => [box.left + (x * box.width) / view.width, box.top + (y * box.height) / view.height]);
}"""

# The marker's centre, in the window's pixels.
MARK = """(svg) => {
  const box = svg.querySelector(".spark-mark").getBoundingClientRect();
  return [box.left + box.width / 2, box.top + box.height / 2];
}"""


def week(period: str) -> str:
    """A week as a tooltip titles it (format.js's periodTitle): "30 Nov – 6 Dec", "7 – 13 Dec"."""
    first = date.fromisoformat(period)
    last = first + timedelta(days=6)
    if first.month == last.month:
        return f"{first.day} – {last.day} {MONTHS[last.month - 1]}"
    return f"{first.day} {MONTHS[first.month - 1]} – {last.day} {MONTHS[last.month - 1]}"


def served(page, dashboard: str, index: int) -> dict:
    return page.evaluate(
        "([d, i]) => fetch(`/api/dashboards/${d}/blocks/${i}`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'})"
        ".then((r) => r.json())", [dashboard, index])


def whole(points: list, partial: dict) -> list:
    return [p for p in points if p[1] is not None and p[0] not in partial]


def tips(page) -> list[str]:
    return [" | ".join(text.split("\n")) for text in page.locator(".tip.follow").all_inner_texts()]


def at_rest(page) -> dict:
    """What reading a line adds to the page: nothing of it may be there when no line is read."""
    return page.evaluate(f"""() => {{
      const root = {ROOT};
      return {{
        tips: root.querySelectorAll(".tip.follow").length,
        marks: root.querySelectorAll(".spark-mark, .spark-guide").length,
        said: root.querySelectorAll(".spark-said").length,
        inside: [...new Set([...root.querySelectorAll("svg.spark")].map((svg) => [...svg.children].map((child) => child.tagName).join(" ")))],
      }};
    }}""")


def near(a, b, slack: float = 1.0) -> bool:
    return abs(a[0] - b[0]) <= slack and abs(a[1] - b[1]) <= slack


# ---- the pointer ------------------------------------------------------------------------------


def test_at_rest_a_line_is_the_same_picture(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    assert at_rest(page) == {"tips": 0, "marks": 0, "said": 0, "inside": ["path circle"]}
    cell = page.locator(".b-table tbody svg.spark").first
    assert cell.evaluate("(svg) => [svg.getBoundingClientRect().width, svg.getBoundingClientRect().height]") == [96, 28]
    stat = page.locator(".b-stat svg.spark").first
    assert stat.get_attribute("viewBox") == "0 0 190 36" and stat.get_attribute("role") == "img"  # its row, at this size
    assert stat.evaluate("(svg) => getComputedStyle(svg).touchAction") == "pan-y"  # the page still scrolls from it
    assert o.errors == []


def test_hover_snaps_to_the_nearest_point_and_names_it(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    answer = served(page, "growth", 0)["sparkline"]
    points = whole(answer["points"], answer["partial"])
    assert len(points) == 11 and points[-1][0] == "2026-12-07"
    spark = page.locator(".b-stat svg.spark").first
    drawn = spark.evaluate(DRAWN_POINTS)
    assert len(drawn) == len(points)
    box = spark.bounding_box()

    for index in (0, 4, len(points) - 1):
        # anywhere in the line's box, not only on the stroke: the top edge here, a little off the point
        page.mouse.move(drawn[index][0] + 3, box["y"] + 1)
        page.wait_for_timeout(150)
        period, value = points[index]
        assert tips(page) == [f"{week(period)} | Gross adds | {round(value):,}"]
        assert near(spark.evaluate(MARK), drawn[index])  # the marker sits on the point
        tip = page.locator(".tip.follow").bounding_box()
        # the tooltip is over the point, clear of the line, and inside the window
        assert tip["y"] + tip["height"] <= box["y"] and tip["x"] >= 8 and tip["x"] + tip["width"] <= 1280 - 8
        assert abs(tip["x"] + tip["width"] / 2 - drawn[index][0]) <= 1 or tip["x"] in (8, 1280 - 8 - tip["width"])
    assert page.locator(".tip.follow").count() == 1 and page.locator(".spark-mark").count() == 1

    # a few pixels outside the box still reads the line: it is small
    page.mouse.move(drawn[2][0], box["y"] - 6)
    page.wait_for_timeout(100)
    assert tips(page)[0].startswith(week(points[2][0]))
    # the tooltip keeps its level while the pointer moves along
    top = page.locator(".tip.follow").bounding_box()["y"]
    page.mouse.move(drawn[7][0], box["y"] + box["height"] - 2)
    page.wait_for_timeout(200)
    assert page.locator(".tip.follow").bounding_box()["y"] == top

    # leaving puts all of it away
    page.mouse.move(drawn[2][0], box["y"] - 40)
    page.wait_for_timeout(100)
    assert at_rest(page) == {"tips": 0, "marks": 0, "said": 0, "inside": ["path circle"]}
    assert o.errors == []


def test_a_table_line_reads_from_anywhere_in_its_cell(site, opened):
    o = opened(scheme="dark")
    page = o.dashboard(site, "growth")
    columns = served(page, "growth", 5)
    [column] = [c for c in columns["columns"] if c["kind"] == "sparkline"]
    row = page.locator(".b-table tbody tr").nth(1)
    brand = row.locator("th").inner_text()
    points = whole(next(r for r in columns["rows"] if r["brand__name"] == brand)[column["key"]], column["partial"])
    spark = row.locator("svg.spark")
    spark.scroll_into_view_if_needed()
    drawn = spark.evaluate(DRAWN_POINTS)
    cell = row.locator("td.spark-cell").bounding_box()
    page.mouse.move(drawn[3][0] - 2, cell["y"] + 2)  # in the cell's padding, above the line
    page.mouse.move(drawn[3][0], cell["y"] + 2)
    page.wait_for_timeout(150)
    assert tips(page) == [f"{week(points[3][0])} | {brand} | {round(points[3][1]):,}"]  # the tooltip names the row
    assert near(spark.evaluate(MARK), drawn[3])
    # the next row's line takes over: one tooltip, one marker
    other = page.locator(".b-table tbody tr").nth(2)
    hover(page, other.locator("td.spark-cell"), 0.5)
    assert len(tips(page)) == 1 and other.locator("th").inner_text() in tips(page)[0]
    assert page.locator(".spark-mark").count() == 1 and row.locator(".spark-mark").count() == 0
    # a mouse's click on the line still filters the page, like the rest of the row
    other.locator("svg.spark").click()
    page.wait_for_function("() => location.search.includes('f.brand__name=')")
    assert o.errors == []


def test_the_tooltip_stays_inside_a_small_window(site, opened):
    o = opened(width=390, height=844)
    page = o.dashboard(site, "growth")
    for spark in page.locator(".b-stat svg.spark").all():
        hover(page, spark, 0.98)
        tip = page.locator(".tip.follow").bounding_box()
        line = spark.bounding_box()
        assert tip["x"] >= 8 and tip["x"] + tip["width"] <= 390 - 8
        assert tip["y"] + tip["height"] <= line["y"] or tip["y"] >= line["y"] + line["height"]  # never on the line
    assert page.evaluate("document.documentElement.scrollWidth <= document.documentElement.clientWidth")
    assert o.errors == []


# ---- the keyboard -----------------------------------------------------------------------------


def focus_by_keyboard(page, locator) -> None:
    """Focus as Tab gives it: the element before, then Tab."""
    locator.scroll_into_view_if_needed()
    locator.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    page.wait_for_timeout(150)


def test_the_keyboard_reads_a_stat_line(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    answer = served(page, "growth", 0)["sparkline"]
    points = whole(answer["points"], answer["partial"])
    spark = page.locator(".b-stat svg.spark").first
    assert spark.get_attribute("tabindex") == "0"
    assert spark.get_attribute("aria-label") == f"Gross adds: 11 weeks, latest {round(points[-1][1]):,}"
    drawn = spark.evaluate(DRAWN_POINTS)

    def reads(index: int) -> None:
        page.wait_for_timeout(120)
        text = f"{week(points[index][0])} | Gross adds | {round(points[index][1]):,}"
        assert tips(page) == [text]
        assert near(spark.evaluate(MARK), drawn[index])
        # and it is said to a screen reader, politely
        said = page.locator(".spark-said")
        assert said.get_attribute("aria-live") == "polite"
        assert said.text_content() == f"{week(points[index][0])}: {round(points[index][1]):,}"

    focus_by_keyboard(page, spark)
    reads(10)  # focus shows the latest point
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowLeft")
    reads(8)
    page.keyboard.press("ArrowRight")
    reads(9)
    page.keyboard.press("Home")
    reads(0)
    page.keyboard.press("ArrowLeft")  # it stops at the ends
    reads(0)
    page.keyboard.press("End")
    reads(10)
    page.keyboard.press("Escape")
    assert tips(page) == [] and page.locator(".spark-mark").count() == 0
    assert page.evaluate(f"{ROOT}.activeElement.classList.contains('spark')")  # the focus stays
    page.keyboard.press("ArrowLeft")  # and an arrow brings it back
    reads(10)
    page.keyboard.press("Tab")
    assert tips(page) == []
    assert o.errors == []


def test_escape_hides_the_tooltip_before_it_closes_full_screen(site, opened):
    o = opened()
    page = o.dashboard(site, "growth?full=0")
    spark = page.locator(".fullscreen svg.spark")
    spark.wait_for()
    focus_by_keyboard(page, spark)
    assert len(tips(page)) == 1
    page.keyboard.press("Escape")
    assert tips(page) == [] and page.locator(".fullscreen").count() == 1 and query(page) == "?full=0"
    page.keyboard.press("Escape")
    page.wait_for_function(f"() => !{ROOT}.querySelector('.fullscreen')")
    assert o.errors == []


def test_a_table_is_one_tab_stop_and_the_arrows_move_between_rows(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    body = page.locator(".b-table tbody")
    stops = "(body) => [...body.querySelectorAll('svg.spark')].map((svg) => svg.getAttribute('tabindex'))"
    assert body.evaluate(stops) == ["0", "-1", "-1", "-1", "-1"]
    brands = body.locator("tr th").all_inner_texts()
    assert body.locator("svg.spark").first.get_attribute("aria-label").startswith(f"{brands[0]}, Weekly gross adds: 11 weeks, latest ")
    focus_by_keyboard(page, body.locator("svg.spark").first)
    assert len(tips(page)) == 1 and f"| {brands[0]} |" in tips(page)[0] and tips(page)[0].startswith("7 – 13 Dec")
    page.keyboard.press("ArrowLeft")
    page.keyboard.press("ArrowDown")  # the same week, a row down
    page.wait_for_timeout(150)
    assert len(tips(page)) == 1 and f"| {brands[1]} |" in tips(page)[0] and tips(page)[0].startswith("30 Nov – 6 Dec")
    assert body.evaluate(stops) == ["-1", "0", "-1", "-1", "-1"]
    assert page.evaluate(f"{ROOT}.activeElement.closest('tr').querySelector('th').textContent") == brands[1]
    page.keyboard.press("ArrowUp")
    page.keyboard.press("ArrowUp")  # nothing above the first row
    page.wait_for_timeout(150)
    assert f"| {brands[0]} |" in tips(page)[0] and tips(page)[0].startswith("30 Nov – 6 Dec")
    assert query(page) == ""  # reading filters nothing

    # a sort draws the rows again: the tooltip goes with its line, and the table is one stop again
    hover(page, body.locator("td.spark-cell").nth(2), 0.5)
    assert len(tips(page)) == 1
    page.locator(".b-table thead button", has_text="Spend").press("Enter")
    page.wait_for_timeout(150)
    assert tips(page) == [] and page.locator(".spark-mark").count() == 0
    assert body.evaluate(stops) == ["0", "-1", "-1", "-1", "-1"]
    assert o.errors == []


# ---- a finger ---------------------------------------------------------------------------------


def test_a_tap_reads_the_line_and_does_not_filter(site, browser):
    context = browser.new_context(viewport={"width": 820, "height": 900}, has_touch=True)
    page = context.new_page()
    errors: list[str] = []
    page.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
    page.on("pageerror", lambda e: errors.append(str(e)))
    try:
        page.goto(f"{site}/dashboards/growth")
        page.wait_for_function(DRAWN, timeout=30_000)
        row = page.locator(".b-table tbody tr").nth(1)
        assert "clickable" in row.get_attribute("class")
        brand = row.locator("th").inner_text()
        spark = row.locator("svg.spark")
        spark.scroll_into_view_if_needed()
        drawn = spark.evaluate(DRAWN_POINTS)
        page.touchscreen.tap(drawn[5][0], drawn[5][1] + 4)
        page.wait_for_timeout(400)
        assert len(tips(page)) == 1 and f"| {brand} |" in tips(page)[0]
        assert near(spark.evaluate(MARK), drawn[5])
        assert query(page) == ""  # the row was not clicked
        assert page.evaluate(f"{ROOT}.activeElement") is None  # and no focus ring is drawn around the line
        # the tooltip stays after the finger lifts; a tap on another point moves it
        page.touchscreen.tap(drawn[9][0], drawn[9][1])
        page.wait_for_timeout(300)
        assert len(tips(page)) == 1 and near(spark.evaluate(MARK), drawn[9]) and query(page) == ""
        # a tap elsewhere puts it away
        page.touchscreen.tap(400, 20)
        page.wait_for_timeout(200)
        assert tips(page) == [] and page.locator(".spark-mark").count() == 0
        # scrolling puts it away too
        stat = page.locator(".b-stat svg.spark").first
        stat.scroll_into_view_if_needed()
        box = stat.bounding_box()
        page.touchscreen.tap(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        page.wait_for_timeout(300)
        assert len(tips(page)) == 1 and "Gross adds" in tips(page)[0]
        page.mouse.wheel(0, 200)
        page.wait_for_function(f"() => !{ROOT}.querySelector('.tip.follow')")
        # a tap anywhere else in the row still filters the page
        row.scroll_into_view_if_needed()
        cell = row.locator("td").nth(2).bounding_box()
        page.touchscreen.tap(cell["x"] + cell["width"] / 2, cell["y"] + cell["height"] / 2)
        page.wait_for_function("() => location.search.includes('f.brand__name=')")
        assert errors == []
    finally:
        context.close()


# ---- periods ----------------------------------------------------------------------------------


def test_an_unfinished_last_point_says_to_date(site, opened):
    """With fewer than two whole periods the line draws them all and ends open: the tooltip
    marks that point as the big chart does. The server's own labels name a period when it sends them."""
    o = opened()
    page = o.page

    def two_months(route):
        answer = route.fetch().json()
        answer["sparkline"] = {
            "grain": "month", "points": [["2026-11-01", 1200], ["2026-12-01", 700]],
            "partial": {"2026-12-01": {"days": 18, "of": 31, "toDate": True}}, "labels": {"2026-11-01": "P11 FY27"}}
        route.fulfill(status=200, content_type="application/json", body=json.dumps(answer))

    page.route("**/api/dashboards/growth/blocks/0", two_months)
    o.dashboard(site, "growth")
    spark = page.locator(".b-stat svg.spark").first
    assert spark.locator("circle").count() == 1 and spark.locator("circle.whole").count() == 0  # the open marker
    hover(page, spark, 0.95)
    assert tips(page) == ["Dec 2026 | to date | Gross adds | 700 | Dec 2026: 18 of 31 days (1 – 18 Dec)"]
    assert page.locator(".tip.follow .tip-chip").inner_text() == "to date"
    hover(page, spark, 0.05)
    assert tips(page) == ["P11 FY27 | Gross adds | 1,200"]  # the server's label wins, as on the big chart
    # the keyboard says the same
    focus_by_keyboard(page, spark)
    assert page.locator(".spark-said").text_content() == "Dec 2026: 700, to date, 18 of 31 days"
    assert o.errors == []


# ---- inside a web page, and in a report's picture ---------------------------------------------


def test_a_line_reads_inside_a_web_page(site, opened):
    o = opened()
    page = embed(o, site, embed={"blocks": [0, 1, 5], "controls": ["dates"]})
    spark = page.locator(".b-stat svg.spark").first
    hover(page, spark, 0.5)
    assert len(tips(page)) == 1 and "Gross adds" in tips(page)[0]
    assert page.evaluate("document.querySelectorAll('.tip').length") == 0  # inside the page's own root, with its styles
    assert page.locator(".tip.follow").evaluate("(tip) => getComputedStyle(tip).position") == "fixed"
    page.mouse.move(5, 5)
    page.wait_for_timeout(100)
    assert tips(page) == []
    hover(page, page.locator(".b-table tbody td.spark-cell").first, 0.5)
    assert len(tips(page)) == 1
    assert o.errors == []


def test_print_mode_keeps_the_plain_line(site, opened):
    o = opened(width=1300, height=900)
    page = o.page
    page.goto(f"{site}/assets/index.html")
    page.evaluate(PRINT, ["growth"])
    found = page.evaluate("""() => {
      const lines = [...document.getElementById("host").shadowRoot.querySelectorAll("svg.spark")];
      return { count: lines.length, stops: lines.filter((svg) => svg.hasAttribute("tabindex")).length, live: lines.filter((svg) => svg.classList.contains("live")).length };
    }""")
    assert found == {"count": 8, "stops": 0, "live": 0}
    spark = page.locator("#host .b-stat svg.spark").first
    hover(page, spark, 0.5)
    assert page.locator("#host .tip.follow").count() == 0 and page.locator("#host .spark-mark").count() == 0


CARDS = """() => [...document.getElementById("ml").shadowRoot.querySelectorAll(".b-stat")].map((card) => {
  const box = (name) => card.querySelector(name)?.getBoundingClientRect();
  const row = box(".stat-main"), line = box(".spark"), number = box(".stat-value");
  return line && { row: Math.round(row.width), line: Math.round(line.width), height: Math.round(line.height), under: line.top >= number.bottom - 1,
    left: Math.round(line.left - row.left), view: card.querySelector(".spark").getAttribute("viewBox") };
}).filter(Boolean)"""


@pytest.mark.parametrize("width, under", [(1230, True), (1440, False), (1000, False), (390, False)])
def test_a_line_fills_its_row_when_it_drops_under_the_number(site, opened, width, under):  # noqa: F811
    """Beside the number it keeps to the right; under it, it takes the whole row. All the cards of a
    row do the same, at one height, and the line is drawn for the width it has."""
    page = opened(width=width).dashboard(site, "growth")
    page.wait_for_timeout(100)
    cards = page.evaluate(CARDS)
    assert len(cards) == 3 and all(card["under"] is under and card["height"] == 36 for card in cards), cards
    for card in cards:
        assert card["view"] == f"0 0 {card['line']} 36"
        if under:
            assert card["left"] == 0 and card["line"] == card["row"]
        else:
            assert card["line"] <= 132 and card["left"] + card["line"] == pytest.approx(card["row"], abs=1)
    assert "1 row" not in page.locator(".b-stat").first.inner_text()  # one number is always one row
