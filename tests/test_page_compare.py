"""Comparisons on the page, in a real browser (contract Part 11, D12; track PD1).

Run with:  uv run --with playwright pytest -m browser tests/test_page_compare.py

`ml dev` serves a copy of the built template whose first brand is named
<img src=x onerror=alert(1)> (built again), with tests/fixtures/pd1/compare/compare_page.yml:
a compared line, bar, table and column, last 10 weeks by week against the 10 weeks
before. ML_TODAY is 2026-12-18 (conftest).

- the comparison is a dashed line in its metric's colour, lighter, and its legend
  entry hides and isolates it like any series;
- the tooltip shows both values, as text nodes; compareNotes() says the period's
  comparison as D12.1 writes it ("Week of 14 Dec: … (5 of 7 days) · previous: week of
  5 Oct, … (5 of 7 days) · ↗ …%");
- a bar gets a dashed tick at its previous value, named in the key and the tooltip;
- a table shows the change under each value and under the total, in neutral ink;
- the brand named <img src=x onerror=alert(1)> shows as text in a compared tooltip:
  no element, no script, no request.

With ML_PD1_SHOTS=<folder>, the first test saves pictures of a compared line and its
tooltip (and of the bars and the table) there.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
from pathlib import Path

import pytest

from metric_layer.build import build
from metric_layer.project import load_project
from test_web import free_port, start_ml_dev, wait_for

pytestmark = pytest.mark.browser

FIXTURES = Path(__file__).parent / "fixtures" / "pd1" / "compare"
HTML_BRAND = "<img src=x onerror=alert(1)>"
NAME = "compare_page"

# Every card has drawn (or failed): none is still loading.
DRAWN = """() => {
  const root = document.getElementById("ml")?.shadowRoot;
  const cards = root ? [...root.querySelectorAll(".card")] : [];
  return cards.length > 0 && cards.every((card) => card.dataset.state);
}"""

# A chart's ECharts option as drawn: each series' id, name, dash, colour and values.
OPTION = """async (selector) => {
  const echarts = await import("/assets/vendor/echarts.esm.min.js");
  const node = document.getElementById("ml").shadowRoot.querySelector(selector);
  const option = echarts.getInstanceByDom(node).getOption();
  return {
    series: option.series.map((s) => ({
      id: s.id, name: s.name, type: s.type, z: s.z,
      dash: s.lineStyle ? s.lineStyle.type : null,
      color: (s.lineStyle && s.lineStyle.color) || (s.itemStyle && s.itemStyle.color) || null,
      data: (s.data || []).map((d) => (d && typeof d === "object" && !Array.isArray(d) ? { value: d.value, symbol: d.symbol || null } : d)),
    })),
    selected: option.legend[0].selected,
  };
}"""


# ---- the server (the browser is conftest's: one Chromium for the whole run) -------------------


@pytest.fixture(scope="module")
def site(project, tmp_path_factory):
    """ml dev on the template with an HTML brand and the comparison dashboard, built again."""
    root = tmp_path_factory.mktemp("page-compare") / "demo"
    shutil.copytree(project.root, root, ignore=shutil.ignore_patterns(".lock", "building"))
    seeds = root / "pipeline" / "seeds" / "sample_brands.csv"
    text = seeds.read_text(encoding="utf-8")
    assert "1,Aurora" in text
    seeds.write_text(text.replace("1,Aurora", f"1,{HTML_BRAND}"), encoding="utf-8")
    shutil.copy(FIXTURES / f"{NAME}.yml", root / "dashboards" / f"{NAME}.yml")
    lines: list[str] = []
    build(load_project(root), say=lines.append)
    assert not any("✗" in line for line in lines), lines
    port = free_port()
    process = start_ml_dev(root, port)
    wait_for(port, process)
    yield f"http://127.0.0.1:{port}"
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=10)
    except Exception:  # noqa: BLE001
        process.kill()


class Opened:
    """A page with what went wrong on it: console errors, page errors, dialogs, requests."""

    def __init__(self, browser, *, width=1280, height=900, scheme="light"):
        self.context = browser.new_context(viewport={"width": width, "height": height}, color_scheme=scheme,
                                           timezone_id=os.environ.get("ML_BROWSER_TIMEZONE") or None)
        self.page = self.context.new_page()
        self.errors: list[str] = []
        self.dialogs: list[str] = []
        self.requests: list[str] = []
        self.page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("dialog", lambda d: (self.dialogs.append(d.message), d.dismiss()))
        self.page.on("request", lambda r: self.requests.append(r.url))

    def dashboard(self, base: str, name: str = NAME):
        self.page.goto(f"{base}/dashboards/{name}")
        self.page.wait_for_function(DRAWN, timeout=30_000)
        self.page.wait_for_timeout(200)  # charts paint on the next frame
        return self.page

    def close(self):
        self.context.close()


@pytest.fixture
def opened(browser):
    made: list[Opened] = []

    def make(**options) -> Opened:
        made.append(Opened(browser, **options))
        return made[-1]

    yield make
    for each in made:
        each.close()


def hover(page, locator, x: float, y: float = 0.5) -> None:
    """Moves the mouse to a point of an element, given as fractions of its box."""
    locator.scroll_into_view_if_needed()
    box = locator.bounding_box()
    page.mouse.move(box["x"] + box["width"] * x - 3, box["y"] + box["height"] * y)
    page.mouse.move(box["x"] + box["width"] * x, box["y"] + box["height"] * y)
    page.wait_for_timeout(250)


def answer(page, index: int) -> dict:
    """A block's answer from the API, as the page fetched it."""
    return page.evaluate(f"""fetch('/api/dashboards/{NAME}/blocks/{index}', {{method: 'POST',
        headers: {{'Content-Type': 'application/json'}}, body: '{{}}'}}).then((r) => r.json())""")


def token(page, name: str) -> str:
    return page.evaluate("""(name) => {
        const root = document.getElementById("ml").shadowRoot.querySelector(".ml");
        const probe = document.createElement("span");
        probe.style.color = `var(--${name})`;
        root.append(probe);
        const found = getComputedStyle(probe).color;
        probe.remove();
        return found;
    }""", name)


def mix(colour: str, ground: str, amount: float) -> str:
    """web/colors.js's mix(), written out: `colour` moved toward `ground` by `amount`."""
    a = [int(colour[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(ground[i:i + 2], 16) for i in (1, 3, 5)]
    return "#" + "".join(f"{round(x + (y - x) * amount):02x}" for x, y in zip(a, b))


def percent(change: float) -> str:
    return f"{abs(change) * 100:,.1f}%"


def shots() -> Path | None:
    folder = os.environ.get("ML_PD1_SHOTS")
    if not folder:
        return None
    found = Path(folder)
    found.mkdir(parents=True, exist_ok=True)
    return found


# ---- the comparison line ---------------------------------------------------------------------------


def test_a_compared_line_is_dashed_lighter_and_in_the_legend(site, opened):
    o = opened()
    page = o.dashboard(site)
    data = answer(page, 0)
    assert [s["key"] for s in data["series"]] == ["gross_adds", "gross_adds@previous"]
    card = page.locator(".b-line")
    drawn = page.evaluate(OPTION, ".b-line .chart")
    own = [s for s in drawn["series"] if s["id"] == "gross_adds"]
    compared = [s for s in drawn["series"] if str(s["id"]).startswith("gross_adds@previous")]
    assert len(own) == 1 and [s["id"] for s in compared] == ["gross_adds@previous"]  # the page's own copy made way
    [line] = compared
    assert line["name"] == "gross_adds@previous" and line["type"] == "line"
    assert isinstance(line["dash"], list) and len(line["dash"]) == 2  # dashed
    card_colour = page.evaluate("getComputedStyle(document.getElementById('ml').shadowRoot.querySelector('.ml')).getPropertyValue('--card').trim()")
    assert line["color"] == mix(own[0]["color"], card_colour, 0.4)  # the metric's own colour, lighter
    assert line["z"] < 3  # under the metric's line
    values = [v["value"] if isinstance(v, dict) else v for v in line["data"]]
    assert values == [row["gross_adds@previous"] for row in data["rows"]]
    # the partner of the week that holds today (5 Oct, 5 of 7 days) has an open marker
    assert data["rows"][-1]["@previous"] == "2026-10-05" and line["data"][-1]["symbol"] == "circle"

    # the legend names the comparison, and clicking it shows it alone, like any series
    actual = card.get_by_role("button", name="Gross adds", exact=True)
    previous = card.get_by_role("button", name="Gross adds · previous 10 weeks")
    assert previous.is_visible()
    keys = card.locator(".legend .key")
    assert keys.nth(1).get_attribute("class") == "key dash"  # the comparison's key is dashed (page seams)
    own_key = keys.nth(0).evaluate("(n) => n.style.getPropertyValue('--key')")
    assert keys.nth(1).evaluate("(n) => n.style.getPropertyValue('--key')") == mix(own_key, card_colour, 0.4)
    previous.click()
    page.mouse.move(5, 5)
    page.wait_for_timeout(200)
    assert previous.get_attribute("aria-pressed") == "true" and actual.get_attribute("aria-pressed") == "false"
    assert page.evaluate(OPTION, ".b-line .chart")["selected"] == {"gross_adds": False, "gross_adds@previous": True}
    card.locator(".legend .reset").click()
    actual.click()
    page.mouse.move(5, 5)
    page.wait_for_timeout(200)
    assert page.evaluate(OPTION, ".b-line .chart")["selected"] == {"gross_adds": True, "gross_adds@previous": False}
    card.locator(".legend .reset").click()
    page.wait_for_timeout(200)
    assert page.evaluate(OPTION, ".b-line .chart")["selected"] == {"gross_adds": True, "gross_adds@previous": True}

    # a column chart compares with the same dashed line, over its columns
    columns = page.evaluate(OPTION, ".b-column .chart")
    assert [(s["id"], s["type"]) for s in columns["series"] if str(s["id"]).startswith("gross_adds")] == [
        ("gross_adds", "bar"), ("gross_adds@previous", "line")]
    assert o.errors == [] and o.dialogs == []

    folder = shots()
    if folder:
        card.scroll_into_view_if_needed()
        card.screenshot(path=str(folder / "compared-line.png"))
        hover(page, card.locator(".chart"), 0.985)
        box = card.bounding_box()
        page.screenshot(path=str(folder / "compared-line-tooltip.png"),
                        clip={"x": box["x"] - 8, "y": box["y"] - 8, "width": box["width"] + 16, "height": box["height"] + 16})
        page.mouse.move(5, 5)
        for name in ("bar", "table"):
            block = page.locator(f".b-{name}")
            block.scroll_into_view_if_needed()
            block.screenshot(path=str(folder / f"compared-{name}.png"))


def test_the_tooltip_says_both_values_as_text(site, opened):
    o = opened()
    page = o.dashboard(site)
    data = answer(page, 0)
    last = data["rows"][-1]
    assert (last["period"], last["@previous"]) == ("2026-12-14", "2026-10-05")
    chart = page.locator(".b-line .chart")
    hover(page, chart, 0.985)
    tip = chart.locator(".tip")
    assert tip.count() == 1
    rows = [r.split("\n") for r in tip.locator(".tip-row").all_inner_texts()]
    assert ["Gross adds", f"{last['gross_adds']:,}"] in rows
    assert ["Gross adds · previous 10 weeks", f"{last['gross_adds@previous']:,}"] in rows
    # names and values are text: the tooltip holds nothing but the page's own div and span elements
    assert tip.evaluate("(n) => [...n.querySelectorAll('*')].every((e) => ['DIV', 'SPAN'].includes(e.tagName))")
    shown = tip.locator(".tip-note").all_inner_texts()
    page.mouse.move(5, 5)

    # the period's comparison in words, as D12.1 writes it
    notes = page.evaluate("""async ([data, index]) => {
        const compare = await import("/assets/overlays/compare.js");
        return compare.compareNotes(data, index, { info: { metrics: { gross_adds: { format: "count" } }, today: "2026-12-18" } });
    }""", [data, len(data["rows"]) - 1])
    change = last["gross_adds@change"]
    arrow = "↗" if change > 0 else "↘"
    assert notes == [f"Week of 14 Dec: {last['gross_adds']:,} (5 of 7 days) · previous: week of 5 Oct, "
                     f"{last['gross_adds@previous']:,} (5 of 7 days) · {arrow} {percent(change)}"]
    assert notes[0] in shown  # the tooltip says it (page seams: what overlays add to the tooltip)
    # the CSV names the comparison by its label, once (page seams)
    headers = page.evaluate("""async (data) => (await import("/assets/blocks/timechart.js")).timeChartRows({}, data,
        { metricLabel: () => "Gross adds" }).headers""", data)
    assert headers[-2:] == ["Gross adds", "Gross adds · previous 10 weeks"]
    # a week with no partial on either side says no days; a period with no partner, nothing
    middle = page.evaluate("""async ([data, index]) => (await import("/assets/overlays/compare.js")).compareNotes(data, index,
        { info: { metrics: { gross_adds: { format: "count" } }, today: "2026-12-18" } })""", [data, 5])
    assert middle[0].startswith(f"Week of {int(data['rows'][5]['period'][8:])} Nov: ") and "days)" not in middle[0]
    cut = dict(data, rows=[{k: v for k, v in data["rows"][-1].items() if k != "@previous"}])
    assert page.evaluate("""async (data) => (await import("/assets/overlays/compare.js")).compareNotes(data, 0, {})""", cut) == []
    assert o.errors == []


# ---- bars and tables ---------------------------------------------------------------------------------


def test_a_bar_gets_a_dashed_tick_at_its_previous_value(site, opened):
    o = opened()
    page = o.dashboard(site)
    data = answer(page, 1)
    assert data["compare"]["label"] == "vs previous 10 weeks"
    bars = page.locator(".b-bar")
    rows = data["rows"]
    largest = max(max(r["gross_adds"] for r in rows), max(r["previous"] or 0 for r in rows))
    assert bars.locator(".bar-tick").count() == sum(r["previous"] is not None for r in rows) == 5
    for index, row in enumerate(rows):
        item = bars.locator(".bar-row").nth(index)
        tick = item.locator(".bar-tick")
        assert "dashed" in tick.get_attribute("class")
        at = tick.evaluate("(n) => (n.getBoundingClientRect().left + 1 - n.parentElement.getBoundingClientRect().left) / n.parentElement.getBoundingClientRect().width")
        assert abs(at - row["previous"] / largest) < 0.01
        said = item.locator(".sr").inner_text()
        assert said == f", Previous 10 weeks {row['previous']:,}"
        if row["change"] is not None:  # the label adds the change: "Social  269K  ↗ 4.1%" (page seams)
            arrow = "↗" if row["change"] > 0 else "↘"
            assert item.locator(".bar-change").inner_text().strip() == f"{arrow} {percent(row['change'])}"
    style = bars.locator(".bar-tick").first.evaluate("(n) => [getComputedStyle(n).borderLeftStyle, getComputedStyle(n).borderLeftColor]")
    assert style == ["dashed", token(page, "ink-2")]  # neutral ink
    assert bars.locator(".bar-keys").inner_text() == "Previous 10 weeks"
    hover(page, bars.locator(".bar-row").first, 0.5)
    tip = page.locator(".tip.float").inner_text().split("\n")
    assert tip[tip.index("Previous 10 weeks") + 1] == f"{rows[0]['previous']:,}"
    page.mouse.move(5, 5)
    assert o.errors == []


def test_a_table_shows_the_change_under_each_value_and_the_total(site, opened):
    o = opened()
    page = o.dashboard(site)
    data = answer(page, 2)
    column = next(c for c in data["columns"] if c["key"] == "gross_adds")
    assert column["kind"] == "change" and column["compare"]["label"] == "vs previous 10 weeks"
    table = page.locator(".b-table")
    cells = table.locator("tbody td.cell-change")
    assert cells.count() == len(data["rows"]) == 5
    ink = token(page, "ink-2")
    shown = {}
    for index in range(cells.count()):
        cell = cells.nth(index)
        brand = table.locator("tbody tr").nth(index).locator("th, td").first.inner_text()
        shown[brand] = (cell.locator(".change-value").inner_text(), cell.locator(".figure").inner_text(),
                        cell.locator(".sr").inner_text(), cell.locator(".change").get_attribute("title"))
        change = cell.locator(".change")
        assert change.evaluate("(n) => getComputedStyle(n).color") == ink  # never green or red
        assert "better" not in change.get_attribute("class") and "worse" not in change.get_attribute("class")
    for row in data["rows"]:
        name = row["brand__name"]
        words = "Up" if row["gross_adds@change"] > 0 else "Down"
        assert shown[name] == (f"{row['gross_adds']:,}", percent(row["gross_adds@change"]),
                               f"{words} {percent(row['gross_adds@change'])} vs previous 10 weeks",
                               f"vs previous 10 weeks: {row['gross_adds@previous']:,}")
    total = table.locator("tfoot td.cell-change")
    totals = data["totals"]
    assert total.locator(".change-value").inner_text() == f"{totals['gross_adds']:,}"
    assert total.locator(".figure").inner_text() == percent(totals["gross_adds@change"])
    # the plain column next to it is as it was: a number, no change under it
    spend = table.locator("tbody tr").first.locator("td").last
    assert spend.get_attribute("class") in ("", None) and spend.locator(".change").count() == 0
    assert spend.inner_text() == f"${data['rows'][0]['spend']:,}"
    assert o.errors == []


def test_a_change_with_nothing_to_compare_is_a_dash(site, opened):
    """The earlier value is missing: the change is "–", and screen readers hear why."""
    o = opened()
    page = o.page

    def empty(route):
        response = route.fetch()
        body = response.json()
        for row in [*body["rows"], body["totals"]]:
            row["gross_adds@previous"] = None
            row["gross_adds@change"] = None
        route.fulfill(response=response, json=body)

    page.route(f"**/api/dashboards/{NAME}/blocks/2", empty)
    o.dashboard(site)
    cell = page.locator(".b-table tbody td.cell-change").first
    assert cell.locator(".change").inner_text().split("\n")[0] == "–"
    assert cell.locator(".sr").inner_text() == "No earlier value vs previous 10 weeks"
    assert cell.locator(".change").get_attribute("title") == "vs previous 10 weeks: no earlier value"
    assert o.errors == []


# ---- a name that holds HTML ------------------------------------------------------------------------


def test_a_brand_named_html_stays_text_in_a_compared_tooltip(site, opened):
    o = opened()
    page = o.dashboard(site)
    data = answer(page, 1)
    assert HTML_BRAND in [row["brand__name"] for row in data["rows"]]
    bars = page.locator(".b-bar")
    item = bars.locator(f".bar-row[data-value={json.dumps(HTML_BRAND)}]")
    assert item.count() == 1 and item.locator(".bar-tick").count() == 1  # compared, like the others
    hover(page, item, 0.5)
    tip = page.locator(".tip.float")
    lines = tip.inner_text().split("\n")
    assert lines[0] == HTML_BRAND and "Previous 10 weeks" in lines  # the name, as typed, in a compared tooltip
    assert tip.locator("img").count() == 0
    page.mouse.move(5, 5)
    # in the table too, next to its change
    row = page.locator(".b-table tbody tr", has_text=HTML_BRAND)
    assert row.count() == 1 and row.locator("td.cell-change .figure").count() == 1
    # nowhere on the page is it an element; no script ran and nothing was fetched from it
    assert page.evaluate("document.getElementById('ml').shadowRoot.querySelectorAll('img').length") == 0
    assert o.dialogs == [] and not any(url.rstrip("/").endswith("/x") for url in o.requests)
    assert o.errors == []


def test_the_comparison_draws_in_the_dark_theme(site, opened):
    """In the dark theme the comparison moves toward the dark card: still the metric's
    colour, quieter; the ticks and changes stay neutral ink."""
    o = opened(scheme="dark")
    page = o.dashboard(site)
    drawn = page.evaluate(OPTION, ".b-line .chart")
    own = next(s for s in drawn["series"] if s["id"] == "gross_adds")
    line = next(s for s in drawn["series"] if s["id"] == "gross_adds@previous")
    card = page.evaluate("getComputedStyle(document.getElementById('ml').shadowRoot.querySelector('.ml')).getPropertyValue('--card').trim()")
    assert line["color"] == mix(own["color"], card, 0.4) and isinstance(line["dash"], list)
    ink = token(page, "ink-2")
    assert page.locator(".b-bar .bar-tick").first.evaluate("(n) => getComputedStyle(n).borderLeftColor") == ink
    assert page.locator(".b-table tbody td.cell-change .change").first.evaluate("(n) => getComputedStyle(n).color") == ink
    assert o.errors == [] and o.dialogs == []


def test_the_date_button_shows_the_times_of_a_range_of_hours(site, opened):
    """12.2.11: "Last 24 hours · 17 Dec 13:00 – 18 Dec 12:00" (now is noon of ML_TODAY),
    from the range's times in the payload (page seams), not its days."""
    o = opened()
    page = o.page
    page.goto(f"{site}/dashboards/today?dates=last_24_hours")
    page.wait_for_function(DRAWN, timeout=30_000)
    trigger = page.locator(".date-trigger").inner_text().replace("\n", " ")
    assert "Last 24 hours" in trigger and "13:00 – 18 Dec 12:00" in trigger, trigger
    assert o.errors == []


def test_the_date_editor_keeps_its_default_units_when_hours_lead_the_list(site, opened):
    """With hours first in the unit list (the template's hourly visits, D11.9), the
    custom editor's defaults stay days for Relative, months for Period and months for
    To date, as they are without hours."""
    o = opened()
    page = o.dashboard(site, "today")  # dates: today fills Period (days); Relative and To date keep theirs
    units = page.evaluate("fetch('/api/project').then((r) => r.json()).then((p) => p.units)")
    assert [u["unit"] for u in units if u["available"]][:2] == ["hours", "days"]
    page.locator(".date-trigger").click()
    pop = page.get_by_role("dialog", name="Dates")
    assert pop.get_by_role("combobox", name="Unit", exact=True).input_value() == "days"
    assert pop.get_by_role("combobox", name="To date", exact=True).input_value() == "months"
    page.keyboard.press("Escape")
    page = o.dashboard(site)  # last_10_weeks fills Relative; Period keeps its default
    page.locator(".date-trigger").click()
    pop = page.get_by_role("dialog", name="Dates")
    assert pop.get_by_role("combobox", name="Period", exact=True).input_value() == "months"
    assert o.errors == []
