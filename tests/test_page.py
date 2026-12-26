"""The dashboard page in a real browser (contract 7.2, track P1-page): charts and blocks.

Run with:  uv run --with playwright pytest -m browser

`ml dev` serves a copy of the built template (plus tests/fixtures/dashboards/every_option.yml)
on a free port, and Chromium opens it. ML_TODAY is 2026-12-18 (conftest). The browser's time
zone comes from ML_BROWSER_TIMEZONE when it is set; the date test sets its own two zones.

Playwright's Python package may be newer than the Chromium in its cache. Then the newest
cached headless Chromium is used, or the one ML_BROWSER_EXECUTABLE names.

What is here:
- V21: Apache ECharts works inside a shadow root (tooltip from a DOM-node formatter, legend
  highlight and isolate, resize with its container). Everything else builds on that.
- every block of the template dashboards and of every_option.yml draws, in both themes, with
  no error card and no console error;
- tooltips, legends and the crosshair on the real page; partial periods; the Today marker;
- changes coloured by whether up is good, with the words for screen readers;
- a brand and a metric label that hold HTML show as text, with no request;
- calendar days stay the same days in Pacific/Kiritimati and America/Los_Angeles;
- the seams other modules use (a test plug-in registers each one and sees it called), the block
  menu, Download CSV and PNG, full screen, About this block, the dimension picker and print mode;
- the adversarial review's findings (the last section): overlays on a bar block, an as_of day that
  is no day, the keyboard in a one-value filter, when a multi-select applies, links spelled wrong,
  the server's period labels, the first build, full screen in a host, and what unmount leaves.
"""

from __future__ import annotations

import contextlib
import csv
import io
import json
import os
import re
import shutil
import signal
from pathlib import Path

import pytest

from metric_layer import colors as py_colors
from metric_layer.build import build
from metric_layer.project import load_project
from test_web import free_port, start_ml_dev, wait_for

pytestmark = pytest.mark.browser

FIXTURES = Path(__file__).parent / "fixtures" / "dashboards"  # P1-api's every_option.yml
PAGE_FIXTURES = Path(__file__).parent / "fixtures" / "page"  # this file's own dashboards
TEMPLATE = Path(__file__).parent / "fixtures" / "marketing_project" / "dashboards"
TEMPLATE_DASHBOARDS = sorted(p.stem for p in TEMPLATE.glob("*.yml"))  # growth, channels (and currencies when it exists)
HTML_BRAND = "<img src=x onerror=alert(1)>"
HTML_LABEL = "Gross <b>adds</b><img src=x onerror=alert(2)>"

# Every card has drawn (or failed): none is still loading.
DRAWN = """() => {
  const root = document.getElementById("ml")?.shadowRoot;
  const cards = root ? [...root.querySelectorAll(".card")] : [];
  return cards.length > 0 && cards.every((card) => card.dataset.state);
}"""


# ---- the browser and the servers ----------------------------------------------------------


# `browser` is tests/conftest.py's: one Playwright for every browser test file in a run.


def _serve(root: Path):
    port = free_port()
    process = start_ml_dev(root, port)
    wait_for(port, process)
    return process, f"http://127.0.0.1:{port}"


def _stop(process) -> None:
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=10)
    except Exception:
        process.kill()


@pytest.fixture(scope="session")
def site(project, tmp_path_factory):
    """ml dev on a copy of the built template, with the fixture dashboards added."""
    root = tmp_path_factory.mktemp("page") / "demo"
    shutil.copytree(project.root, root, ignore=shutil.ignore_patterns(".lock", "building"))
    for fixture in [*FIXTURES.glob("*.yml"), *PAGE_FIXTURES.glob("*.yml")]:
        if fixture.stem != "growth_v1":
            shutil.copy(fixture, root / "dashboards" / fixture.name)
    process, base = _serve(root)
    yield base
    _stop(process)


@pytest.fixture(scope="session")
def html_site(project, tmp_path_factory):
    """The template with a brand whose name is HTML and a metric whose label is HTML, built again."""
    root = tmp_path_factory.mktemp("page-html") / "demo"
    shutil.copytree(project.root, root, ignore=shutil.ignore_patterns(".lock", "building"))
    seeds = root / "pipeline" / "seeds" / "sample_brands.csv"
    assert "1,Aurora" in seeds.read_text()
    seeds.write_text(seeds.read_text().replace("1,Aurora", f"1,{HTML_BRAND}"))
    metrics = root / "pipeline" / "models" / "metrics.yml"
    assert "label: Gross adds\n" in metrics.read_text()
    metrics.write_text(metrics.read_text().replace("label: Gross adds\n", f"label: {json.dumps(HTML_LABEL)}\n", 1))
    lines: list[str] = []
    build(load_project(root), say=lines.append)
    assert all("✓" in line for line in lines), lines
    process, base = _serve(root)
    yield base
    _stop(process)


class Opened:
    """A page with what went wrong on it: console errors, page errors, dialogs, requests."""

    def __init__(self, browser, *, width=1280, height=900, scheme="light", timezone=None):
        self.context = browser.new_context(
            viewport={"width": width, "height": height}, color_scheme=scheme,
            timezone_id=timezone or os.environ.get("ML_BROWSER_TIMEZONE") or None)
        self.page = self.context.new_page()
        self.errors: list[str] = []
        self.dialogs: list[str] = []
        self.requests: list[str] = []
        self.page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("dialog", lambda d: (self.dialogs.append(d.message), d.dismiss()))
        self.page.on("request", lambda r: self.requests.append(r.url))

    def dashboard(self, base: str, name: str):
        self.page.goto(f"{base}/dashboards/{name}")
        self.page.wait_for_function(DRAWN, timeout=30_000)
        self.page.wait_for_timeout(150)  # charts paint on the next frame
        return self.page

    def close(self):
        # An answer a test edits (_edit) can still be on its way when the test ends: its error would land in the next one.
        with contextlib.suppress(Exception):  # the page may be gone already
            self.page.unroute_all(behavior="ignoreErrors")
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
    page.wait_for_timeout(200)


def pixels(page, card) -> str:
    """What a card's chart looks like now, as a string that changes when the drawing does."""
    return card.locator(".chart canvas").first.evaluate("(canvas) => canvas.toDataURL()")


# ---- V21: ECharts inside a shadow root ------------------------------------------------------

V21 = """async () => {
  const echarts = await import("/assets/vendor/echarts.esm.min.js");
  document.body.replaceChildren();
  const outer = document.createElement("div");
  outer.id = "outer";
  outer.style.cssText = "width: 700px; margin: 40px";
  document.body.append(outer);
  const shadow = outer.attachShadow({ mode: "open" });
  const host = document.createElement("div");
  host.id = "chart";
  host.style.cssText = "width: 100%; height: 300px";
  shadow.append(host);
  const chart = echarts.init(host);
  chart.setOption({
    animation: false,
    legend: {},
    xAxis: { type: "category", data: ["a", "b", "c", "d"], boundaryGap: false },
    yAxis: { type: "value" },
    tooltip: { trigger: "axis", formatter: (params) => {
      const node = document.createElement("div");
      node.className = "tip";
      node.textContent = params.map((p) => `${p.seriesName}: ${p.value}`).join(" / ");
      return node;
    } },
    series: [
      { name: "<img src=x onerror=alert(1)>", type: "line", data: [1, 4, 2, 5], emphasis: { focus: "series" } },
      { name: "two", type: "line", data: [3, 1, 4, 2], emphasis: { focus: "series" } },
    ],
  });
  new ResizeObserver(() => chart.resize()).observe(host);
  window.proof = chart;
  return echarts.version;
}"""


def test_echarts_works_in_a_shadow_root(site, opened):
    """V21 (contract 2.5.9, 6.6): the tooltip, the legend and resizing all work when the chart
    lives in a shadow root, and a DOM-node tooltip shows a series name as text."""
    o = opened(width=900, height=600)
    page = o.page
    page.goto(f"{site}/assets/index.html")
    assert page.evaluate(V21)
    shadow = "document.getElementById('outer').shadowRoot"
    canvas = f"{shadow}.querySelector('canvas').toDataURL()"

    # a tooltip appears on hover, from a formatter that returns a DOM node
    hover(page, page.locator("#chart"), 0.45)
    assert page.locator("#chart .tip").inner_text() == "<img src=x onerror=alert(1)>: 4 / two: 1"
    assert page.evaluate(f"{shadow}.querySelectorAll('.tip').length") == 1  # inside the shadow root
    assert page.evaluate("document.querySelectorAll('.tip').length") == 0  # and nowhere outside it
    assert page.evaluate(f"{shadow}.querySelectorAll('img').length") == 0
    page.mouse.move(5, 5)
    page.wait_for_timeout(100)

    # the legend highlights and isolates
    plain = page.evaluate(canvas)
    page.evaluate("proof.dispatchAction({ type: 'highlight', seriesName: 'two' })")
    page.wait_for_timeout(100)
    highlighted = page.evaluate(canvas)
    assert highlighted != plain
    page.evaluate("proof.dispatchAction({ type: 'downplay', seriesName: 'two' })")
    page.evaluate("proof.dispatchAction({ type: 'legendUnSelect', name: 'two' })")
    page.wait_for_timeout(100)
    assert page.evaluate("proof.getOption().legend[0].selected.two") is False
    assert page.evaluate(canvas) not in (plain, highlighted)

    # the chart resizes with its container
    assert page.evaluate("proof.getWidth()") == 700
    page.evaluate("document.getElementById('outer').style.width = '400px'")
    page.wait_for_function("() => proof.getWidth() === 400", timeout=5000)
    assert page.evaluate(f"{shadow}.querySelector('canvas').style.width") == "400px"
    assert not o.errors and not o.dialogs


# ---- every block renders ------------------------------------------------------------------------


def test_the_fixture_uses_every_option():
    """every_option.yml (P1-api's fixture) and page_options.yml (this file's) set each block type and
    option of the first pass at least once between them."""
    text = (FIXTURES / "every_option.yml").read_text() + (PAGE_FIXTURES / "page_options.yml").read_text()
    for needle in ("stat:", "line:", "area:", "column:", "bar:", "table:", "footnote:", "sparkline: true",
                   "sparkline: {grain", "compare: previous_year", "compare: none", "note:", "label:", "by: brand__name",
                   "y_zero: false", "forecast_style: area", "limit:", "stack: true", "stack: percent", "stack: false",
                   "sort: desc", "sort: asc", "sort: label", "sort: -spend", "sublabel:", "totals: true", "totals: false",
                   "by: [channel__group_name, channel__name]", "{sparkline: gross_adds", "subtitle:", "dates:",
                   "grain:", "filters: []", "legend: false", "grid:", "axes:", "labels: true", "labels: percent",
                   "decimals:", "ticks:", "opacity:", "colors:", "colors: each", "x: brand__name", "right: [cpa]",
                   "right_type: line", "right_type: area", "right_by:", "right_stack:", "forecast_note: false"):
        assert needle in text, needle


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("name", [*TEMPLATE_DASHBOARDS, "every_option", "page_options"])
def test_every_block_renders(site, opened, name, scheme):
    o = opened(scheme=scheme)
    page = o.dashboard(site, name)
    cards = page.locator(".card")
    blocks = page.evaluate(f"fetch('/api/dashboards/{name}').then((r) => r.json()).then((d) => d.blocks.length)")
    assert cards.count() >= min(5, blocks)  # the template's Today (D11.9) has three blocks
    assert page.locator(".card[data-state=error]").all_inner_texts() == []
    assert page.locator(".error").count() == 0
    assert page.locator(".card[data-state=drawn]").count() == cards.count()
    assert page.locator(".skeleton").count() == 0
    # every chart has drawn something, at the size of its box
    charts = page.locator(".b-line, .b-area, .b-column")
    for i in range(charts.count()):
        chart = charts.nth(i).locator(".chart")
        assert chart.count() == 1, charts.nth(i).inner_text()
        assert chart.locator("canvas").evaluate("(c) => c.width > 100 && c.height > 100")
        assert chart.get_attribute("aria-label")
    # every block but a footnote has its status line
    for i in range(cards.count()):
        if "b-footnote" not in cards.nth(i).get_attribute("class"):
            assert "ms" in cards.nth(i).locator(".status").inner_text()
    assert o.errors == []
    assert o.dialogs == []
    assert page.evaluate("getComputedStyle(document.getElementById('ml').shadowRoot.querySelector('.ml')).getPropertyValue('--theme').trim()") == scheme



def _served_value(page, dashboard: str = "growth", index: int = 0) -> float:
    """A stat block's value as the server answers it with the file's defaults, so tests compare
    the page with the data rather than with a figure the demo may change."""
    return page.evaluate(
        "([d, i]) => fetch(`/api/dashboards/${d}/blocks/${i}`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'})"
        ".then((r) => r.json()).then((data) => data.value)", [dashboard, index])


def _grouped(value: float) -> str:
    return f"{round(value):,}"


AHEAD = "growth?dates=last_90_days_and_next_14_days"  # a forecast shows only when the dates look ahead


def test_growth_draws_what_the_boards_show(site, opened):
    page = opened().dashboard(site, AHEAD)
    stats = page.locator(".b-stat")
    assert stats.count() == 4
    first = stats.nth(0)
    assert first.locator(".stat-head").text_content() == "Gross adds20 Sep – 18 Dec"
    assert first.locator(".stat-head").inner_text() == "Gross adds"  # four in a row: the page's dates give way to the name
    total = _grouped(_served_value(page))
    assert first.locator(".stat-value").inner_text() == total
    assert first.locator("svg.spark path").count() == 1
    assert first.locator("svg.spark circle.whole").count() == 1  # it ends on the last whole week, not the week to date
    assert "vs previous 90 days" in first.locator(".change").inner_text()
    assert "22 Jun – 19 Sep" in first.inner_text()
    spend = _served_value(page, "growth", 1)
    assert stats.nth(1).locator(".stat-value").inner_text() == f"${spend / 1e6:.1f}M"  # stats are compact
    assert stats.nth(2).locator(".stat-note").inner_text() == "Spend ÷ gross adds"
    # a predicted metric: dashed outline, the Predicted key, the forecast window and both held-out errors
    predicted = stats.nth(3)
    assert "predicted" in predicted.get_attribute("class")
    assert predicted.evaluate("(card) => getComputedStyle(card).borderTopStyle") == "dashed"
    assert predicted.locator(".predicted-key").inner_text() == "Predicted"
    text = predicted.inner_text()
    assert "Off by " in text and "a day when tested" in text and "over 14 days" in text
    assert "19 Dec 2026 – 1 Jan 2027" in text

    line = page.locator(".b-line")
    assert line.locator("h2").inner_text() == "Gross adds, actual and predicted"
    assert [b.strip() for b in line.locator(".legend button:not(.reset)").all_inner_texts()] == ["Gross adds", "Predicted"]
    assert line.locator(".legend .key.dash").count() == 1  # the prediction's key is dashed
    assert line.locator(".regions").inner_text().split("\n") == ["Actual", "Predicted to 1 Jan 2027"]
    assert re.fullmatch(r"Off by [\d.]+% a day when tested", line.locator(".chips").inner_text())
    assert line.locator(".chips .chip").get_attribute("title") == "Each day is the average of the same weekday in its history."

    table = page.locator(".b-table")
    assert table.locator("thead th").all_inner_texts()[0] == "Brand"
    assert table.locator("tbody tr").count() == 5
    adds = [float(t.replace(",", "")) for t in table.locator("tbody tr td:nth-of-type(2)").all_inner_texts()]
    assert adds == sorted(adds, reverse=True)  # sort: -gross_adds
    assert table.locator("tbody svg.spark").count() == table.locator("tbody svg.spark circle.whole").count() == 5
    assert "Weekly gross adds: 11 weeks, latest " in table.locator("tbody svg.spark").first.get_attribute("aria-label")
    assert table.locator("tbody td.predicted").count() == 5 and table.locator("thead .key.dash").count() == 1
    assert table.locator("tfoot th").inner_text() == "Total"
    assert table.locator("tfoot td").nth(1).inner_text() == total  # the stat and the total agree
    assert re.fullmatch(r"\$\d{1,3}(,\d{3})+", table.locator("tbody td").nth(2).inner_text())  # tables are full, not compact
    # a header sorts the rows on the page
    table.get_by_role("button", name="CPA").click()
    assert table.locator("thead th[aria-sort=descending]").inner_text().startswith("CPA")
    cpas = [float(t.replace("$", "").replace(",", "")) for t in table.locator("tbody tr td:nth-of-type(4)").all_inner_texts()]
    assert len(cpas) == 5 and cpas == sorted(cpas, reverse=True)
    table.get_by_role("button", name="Brand", exact=True).click()
    assert [r.split("\t")[0].strip() for r in table.locator("tbody tr").all_inner_texts()] == ["Aurora", "Bolt", "Comet", "Delta", "Ember"]

    bars = page.locator(".b-bar .bar-row")
    assert bars.count() == 5
    assert bars.first.locator(".bar-label").inner_text() == "Social · 3 channels"
    assert re.fullmatch(r"\d{1,3}(,\d{3})+", bars.first.locator(".bar-value").inner_text())  # counts are full
    assert bars.first.locator(".bar-fill").evaluate("(n) => n.style.width") == "100%"

    # the footnote: the file's text, the forecast's line and where the numbers come from
    note = page.locator(".b-footnote")
    assert "The forecast is a weekday average of each brand's history." in note.inner_text()
    forecast = note.locator(".forecast-note").inner_text()
    assert forecast.startswith("Predicted gross adds: each day is the average of the same weekday in its history. It learned from data up to 18 Dec. "
                               "Tried on 14 days it hadn't seen, it was off by ")
    assert note.locator(".provenance").inner_text().startswith("dashboards/growth.yml · local · duckdb · built ")


# ---- tooltips, legends, partial periods -----------------------------------------------------------


def test_tooltips_and_the_legend_on_a_time_chart(site, opened):
    o = opened()
    page = o.dashboard(site, AHEAD)
    card = page.locator(".b-line")
    chart = card.locator(".chart")

    # hovering shows a tooltip built by the page, inside the chart
    hover(page, chart, 0.5)
    tip = chart.locator(".tip")
    assert tip.count() == 1
    lines = tip.inner_text().split("\n")
    assert lines[0].split(" ")[0] in ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")  # "Thu 5 Nov"
    assert lines[1] == "Gross adds" and lines[2].replace(",", "").isdigit()
    # the days ahead: only the prediction has a value
    hover(page, chart, 0.97)
    assert chart.locator(".tip").inner_text().split("\n")[1] == "Predicted"
    page.mouse.move(5, 5)
    page.wait_for_timeout(150)

    # the legend: hovering highlights, clicking isolates, Reset brings everything back
    actual = card.get_by_role("button", name="Gross adds", exact=True)
    predicted = card.get_by_role("button", name="Predicted", exact=True)
    reset = card.locator(".legend .reset")
    assert reset.is_hidden()
    plain = pixels(page, card)
    predicted.hover()
    page.wait_for_timeout(150)
    assert pixels(page, card) != plain  # the other series is dimmed
    page.mouse.move(5, 5)
    page.wait_for_timeout(150)
    predicted.click()
    page.mouse.move(5, 5)
    page.wait_for_timeout(150)
    assert actual.get_attribute("aria-pressed") == "false" and predicted.get_attribute("aria-pressed") == "true"
    assert reset.is_visible()
    isolated = pixels(page, card)
    assert isolated != plain
    reset.click()
    page.mouse.move(5, 5)
    page.wait_for_timeout(150)
    assert actual.get_attribute("aria-pressed") == "true" and reset.is_hidden()
    assert pixels(page, card) == plain

    # legend items are big enough to tap
    assert actual.bounding_box()["height"] >= 44

    # the chart follows its container
    wide = chart.locator("canvas").evaluate("(c) => c.getBoundingClientRect().width")
    page.set_viewport_size({"width": 700, "height": 900})
    page.wait_for_function(
        "(wide) => document.getElementById('ml').shadowRoot.querySelector('.b-line .chart canvas').getBoundingClientRect().width < wide - 100",
        arg=wide, timeout=5000)
    box = chart.bounding_box()
    assert abs(chart.locator("canvas").evaluate("(c) => c.getBoundingClientRect().width") - box["width"]) < 2
    assert o.errors == []


def test_partial_periods_and_stacks(site, opened):
    o = opened()
    page = o.dashboard(site, "channels")
    area = page.locator(".b-area")
    # the week that holds today is marked, and the footer says what the mark means
    assert area.locator(".card-foot .card-aside").inner_text() == "Open marker: week of 14 Dec so far (5 of 7 days)"
    hover(page, area.locator(".chart"), 0.985)
    tip = area.locator(".chart .tip")
    assert tip.locator(".tip-head").inner_text().split("\n") == ["14 – 20 Dec", "to date"]
    assert tip.locator(".tip-note").inner_text() == "14 – 20 Dec: 5 of 7 days (14 – 18 Dec)"
    assert tip.locator(".tip-row").count() == 8  # limit: 8 channels
    page.mouse.move(5, 5)

    # a split line names itself, and a brand has one colour wherever it is drawn
    line = page.locator(".b-line")
    assert line.locator("h2").inner_text() == "CPA by Brand"
    assert sorted(b.strip() for b in line.locator(".legend button:not(.reset)").all_inner_texts()) == ["Aurora", "Bolt", "Comet", "Delta", "Ember"]

    # a 100% stack: shares in the tooltip, with the numbers behind them; legend: false hides the legend
    column = page.locator(".b-column")
    assert column.locator(".legend").count() == 0
    assert column.locator(".card-foot .card-aside").inner_text() == "Lighter column: week of 14 Dec so far (5 of 7 days)"
    hover(page, column.locator(".chart"), 0.5)
    values = column.locator(".chart .tip .tip-value").all_inner_texts()
    assert len(values) == 5 and all("%" in v and " · " in v for v in values)
    assert abs(sum(float(v.split("%")[0]) for v in values) - 100) < 0.3

    # two dimensions in a table
    table = page.locator(".b-table")
    assert table.locator("thead th").all_inner_texts()[:2] == ["Channel group", "Channel"]
    assert table.locator("tfoot th").inner_text() == "Total"
    assert o.errors == []


def test_a_brand_keeps_its_colour_and_axes_are_named(site, opened):
    o = opened()
    page = o.dashboard(site, "page_options")

    def colours(title: str) -> dict:
        card = page.locator(".card", has=page.locator("h2", has_text=title)).first
        return card.evaluate("""(card) => Object.fromEntries([...card.querySelectorAll(".legend button:not(.reset)")].map(
            (b) => [(b.closest(".legend-group").getAttribute("aria-label") || "") + "/" + b.textContent.trim(),
                    b.querySelector(".key").style.getPropertyValue("--key")]))""")

    both = colours("Columns with a line on the right")
    assert {k.split("/")[0] for k in both} == {"Left · Spend", "Right · CPA"}  # the legend is grouped by axis
    for brand in ("Aurora", "Bolt", "Comet", "Delta", "Ember"):
        assert both[f"Left · Spend/{brand}"] == both[f"Right · CPA/{brand}"]  # one colour on both axes
    side = colours("Columns side by side")
    assert side["/Ember"] == both["Left · Spend/Ember"]  # and in another chart
    assert len(set(side.values())) == len(side)
    # colours come from the file where it sets them: Aurora is series-1 on this dashboard
    token = page.evaluate("getComputedStyle(document.getElementById('ml').shadowRoot.querySelector('.ml')).getPropertyValue('--series-1').trim()")
    assert both["Left · Spend/Aurora"] == token

    # two metrics, two axes: each item says which axis it is on, and the tooltip groups them
    two = page.locator(".card", has=page.locator("h2", has_text="Two axes"))
    assert [b.strip() for b in two.locator(".legend button:not(.reset)").all_inner_texts()] == ["Spend, left axis", "CPA, right axis"]
    hover(page, two.locator(".chart"), 0.5)
    assert two.locator(".chart .tip .tip-group").all_inner_texts() == ["Left · Spend", "Right · CPA"]
    assert two.locator(".chart .tip .tip-value").all_inner_texts()[1].count(".") == 1  # decimals: {right: 2}
    assert o.errors == []


def test_the_colour_rule_is_pythons(site, opened):
    """web/colors.js assigns split values to the eight series as metric_layer/colors.py does, and the
    eight tokens in ml.css are the ones Python checks for contrast, in both themes."""
    values = ["Aurora", "Bolt", "Comet", "Delta", "Ember", "Social", "Paid Search", "Owned", "Affiliate", "Display",
              "Zürich", "東京", "a", "b", "c", "d", "e", "f", "g", "h", "i", "🙂", ""]
    for scheme in ("light", "dark"):
        o = opened(scheme=scheme)
        page = o.dashboard(site, "growth")
        found = page.evaluate("""async (values) => {
            const colors = await import("/assets/colors.js");
            return Object.fromEntries(colors.assign(values));
        }""", values)
        assert found == py_colors.assign(values)
        tokens = page.evaluate("""() => {
            const style = getComputedStyle(document.getElementById("ml").shadowRoot.querySelector(".ml"));
            return Object.fromEntries(["series-1", "series-2", "series-3", "series-4", "series-5", "series-6", "series-7",
                "series-8", "accent", "ok", "bad", "muted", "card"].map((name) => [name, style.getPropertyValue("--" + name).trim().toUpperCase()]));
        }""")
        index = 0 if scheme == "light" else 1
        assert tokens.pop("card") == py_colors.CARD[scheme]
        assert tokens == {name: pair[index] for name, pair in py_colors.TOKENS.items()}
        for name in ("ok", "bad"):  # a change's colour is text: AA
            assert py_colors.contrast(tokens[name], py_colors.CARD[scheme]) >= 4.5


# ---- changes coloured by good -------------------------------------------------------------------------


def _edit(page, pattern: str, change) -> None:
    """Changes the JSON a route answers with, before the page sees it."""
    def handle(route):
        response = route.fetch()
        body = response.json()
        change(body)
        route.fulfill(response=response, json=body)
    page.route(pattern, handle)


def _token(page, name: str) -> str:
    return page.evaluate("""(name) => {
        const root = document.getElementById("ml").shadowRoot.querySelector(".ml");
        const probe = document.createElement("span");
        probe.style.color = `var(--${name})`;
        root.append(probe);
        const color = getComputedStyle(probe).color;
        probe.remove();
        return color;
    }""", name)


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_changes_are_coloured_by_whether_up_is_good(site, opened, scheme):
    o = opened(scheme=scheme)

    def describe(body):
        # The template sets no `good`, so the server sends its guess for all three (goodGuessed: true).
        body["metrics"]["gross_adds"].update(good="up")  # here: set by an admin, so no flag
        body["metrics"]["gross_adds"].pop("goodGuessed", None)
        body["metrics"]["spend"].update(good="down", goodGuessed=True)  # ml's guess from the name
        body["metrics"]["cpa"].update(good="down")
        body["metrics"]["cpa"].pop("goodGuessed", None)

    def block(index, compare):
        def change(body):
            body["compare"].update(compare)
        _edit(o.page, f"**/api/dashboards/growth/blocks/{index}", change)

    _edit(o.page, "**/api/dashboards/growth", describe)
    block(0, {"change": 0.011, "direction": "better", "guessed": False})
    block(1, {"change": 0.042, "direction": "worse", "guessed": True})
    block(2, {"change": -0.004, "direction": "better", "guessed": False})
    page = o.dashboard(site, "growth")
    stats = page.locator(".b-stat")
    ink = _token(page, "ink-2")

    up = stats.nth(0).locator(".change")
    assert up.get_attribute("class") == "change better"
    assert up.evaluate("(n) => getComputedStyle(n).color") == _token(page, "ok") != ink
    assert up.locator(".sr").inner_text() == "Up 1.1% vs previous 90 days (better)"
    assert up.locator("svg").count() == 1 and "1.1%" in up.inner_text()  # the arrow and the figure stay

    guessed = stats.nth(1).locator(".change")
    assert guessed.get_attribute("class") == "change worse"
    assert guessed.evaluate("(n) => getComputedStyle(n).color") == _token(page, "bad") != ink
    assert guessed.locator(".sr").inner_text() == "Up 4.2% vs previous 90 days (worse, guessed from the name)"
    guessed.hover()
    tip = page.locator(".tip.float")
    assert tip.locator(".tip-head").inner_text() == "Up 4.2% vs previous 90 days (worse, guessed from the name)"
    assert "guessed that from the name" in tip.locator(".tip-note").inner_text()
    page.mouse.move(5, 5)

    down = stats.nth(2).locator(".change")
    assert down.get_attribute("class") == "change better"  # CPA fell, and down is good
    assert down.locator(".sr").inner_text() == "Down 0.4% vs previous 90 days (better)"
    assert o.errors == []


def test_changes_that_stay_neutral(site, opened):
    o = opened()

    def describe(body):
        body["metrics"]["gross_adds"].update(good=None)  # nobody said, and no guess
        body["metrics"]["spend"].update(good="neutral")  # an admin turned the guess off
        body["metrics"]["cpa"].update(good="down")

    def block(index, compare):
        def change(body):
            body["compare"].update(compare)
        _edit(o.page, f"**/api/dashboards/growth/blocks/{index}", change)

    _edit(o.page, "**/api/dashboards/growth", describe)
    block(0, {"change": 0.25, "direction": None})
    block(1, {"change": 0.25, "direction": "worse"})
    block(2, {"change": 0.0002, "direction": "worse"})  # shows as 0.0%
    page = o.dashboard(site, "growth")
    stats = page.locator(".b-stat")
    ink = _token(page, "ink-2")
    for i, words in enumerate(["Up 25.0% vs previous 90 days", "Up 25.0% vs previous 90 days", "No change vs previous 90 days"]):
        change = stats.nth(i).locator(".change")
        assert change.get_attribute("class") == "change"
        assert change.evaluate("(n) => getComputedStyle(n).color") == ink
        assert change.locator(".sr").inner_text() == words
    assert "0.0%" in stats.nth(2).locator(".change").inner_text()
    o.close()

    # features.changeColors off: neutral whatever good says, and the words stay
    o = opened()
    _edit(o.page, "**/api/project", lambda body: body["features"].update(changeColors=False))
    _edit(o.page, "**/api/dashboards/growth", lambda body: body["metrics"]["cpa"].update(good="down", goodGuessed=False))
    _edit(o.page, "**/api/dashboards/growth/blocks/2", lambda body: body["compare"].update(change=0.03, direction="worse", guessed=False))
    page = o.dashboard(site, "growth")
    change = page.locator(".b-stat").nth(2).locator(".change")
    assert change.get_attribute("class") == "change"
    assert change.locator(".sr").inner_text() == "Up 3.0% vs previous 90 days (worse)"
    assert o.errors == []


# ---- data is never HTML ---------------------------------------------------------------------------------


@pytest.mark.parametrize("name", ["growth", "channels"])
def test_html_in_names_shows_as_text(html_site, opened, name):
    """A brand named <img src=x onerror=alert(1)> and a metric label with HTML show as typed in a
    tooltip, a legend, a table and a bar, and nothing is requested or run (contract 2.5.9)."""
    o = opened()
    page = o.dashboard(html_site, AHEAD if name == "growth" else name)
    assert page.locator(".card[data-state=error]").count() == 0
    root = "document.getElementById('ml').shadowRoot"

    if name == "growth":  # the metric's label: the stat, the legend, the tooltip, a table header
        card = page.locator(".b-line")
        assert page.locator(".b-stat").first.locator(".stat-head span").first.inner_text() == HTML_LABEL
        assert HTML_LABEL in [b.strip() for b in card.locator(".legend button").all_inner_texts()]
        hover(page, card.locator(".chart"), 0.4)
        assert card.locator(".chart .tip .tip-name").first.inner_text() == HTML_LABEL
        assert HTML_LABEL in page.locator(".b-table thead").inner_text()
        assert HTML_BRAND in page.locator(".b-table tbody").inner_text()
    else:  # the brand: a legend, a tooltip, a bar and its tooltip
        card = page.locator(".b-line")
        assert HTML_BRAND in [b.strip() for b in card.locator(".legend button").all_inner_texts()]
        hover(page, card.locator(".chart"), 0.4)
        assert HTML_BRAND in card.locator(".chart .tip .tip-name").all_inner_texts()
        bar = page.locator(".b-bar .bar-row", has_text="onerror").first
        assert bar.locator(".bar-label").inner_text() == HTML_BRAND
        bar.hover()
        assert page.locator(".tip.float .tip-head").inner_text() == HTML_BRAND

    assert page.evaluate(f"{root}.querySelectorAll('img, b, script, iframe').length") == 0
    assert page.evaluate("document.querySelectorAll('img, b, iframe').length") == 0
    assert o.dialogs == []
    assert [u for u in o.requests if u.rstrip("/").endswith("/x") or "onerror" in u] == []
    assert all(u.startswith(html_site) for u in o.requests), o.requests  # nothing leaves the page's own server
    assert o.errors == []


# ---- calendar days ---------------------------------------------------------------------------------------


@pytest.mark.parametrize("timezone", ["Pacific/Kiritimati", "America/Los_Angeles"])
def test_days_are_the_same_days_in_every_time_zone(site, opened, timezone):
    """Dates are read field by field (contract 2.4.7): a browser 14 hours ahead of UTC and one 8
    hours behind show the same days."""
    o = opened(timezone=timezone)
    page = o.dashboard(site, AHEAD)
    assert page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone") == timezone
    stats = page.locator(".b-stat")
    assert stats.nth(0).locator(".stat-note").inner_text() == "20 Sep – 18 Dec"
    assert "22 Jun – 19 Sep" in stats.nth(0).inner_text()
    assert "19 Dec 2026 – 1 Jan 2027" in stats.nth(3).inner_text()
    card = page.locator(".b-line")
    assert card.locator(".regions").inner_text().split("\n")[1] == "Predicted to 1 Jan 2027"
    chart = card.locator(".chart")

    def titles(xs):
        found = set()
        for x in xs:
            hover(page, chart, x)
            if chart.locator(".tip .tip-head").count():
                found.add(chart.locator(".tip .tip-head").inner_text())
        return found

    assert "Fri 1 Jan 2027" in titles([0.985, 0.99])  # the last predicted day, at the right edge of the plot
    # the range's first day, at the left edge of the plot: how wide the axis is there depends on the fonts
    assert "Sun 20 Sep" in titles([0.02 + 0.005 * step for step in range(13)])
    hover(page, chart, 0.5)
    middle = chart.locator(".tip .tip-head").inner_text()
    assert middle in ("Sun 8 Nov", "Mon 9 Nov", "Tue 10 Nov", "Wed 11 Nov"), middle  # each weekday is that day's own
    assert o.errors == []


# ---- when a block fails, or has nothing ----------------------------------------------------------------------


def test_the_error_card_and_the_empty_state(site, opened):
    o = opened()
    page = o.page
    failed = {"error": "dashboards/growth.yml, line 31\nNo metric named predicted_gross_add. Did you mean predicted_gross_adds?",
              "code": "file_error", "file": "dashboards/growth.yml", "line": 31, "requestId": "r-7f3a2c"}
    page.route("**/api/dashboards/growth/blocks/4", lambda route: route.fulfill(status=422, json=failed))

    def emptied(body):
        body.update(rows=[], rowCount=0)
    _edit(page, "**/api/dashboards/growth/blocks/5", emptied)
    _edit(page, "**/api/dashboards/growth/blocks/6", emptied)
    o.dashboard(site, "growth")

    card = page.locator(".card[data-state=error]")
    assert card.count() == 1
    assert card.locator("h2").inner_text() == "Gross adds, actual and predicted"  # it keeps its title
    assert card.locator(".error-where").inner_text() == "dashboards/growth.yml, line 31"
    assert card.locator(".error-message").inner_text() == "No metric named predicted_gross_add. Did you mean predicted_gross_adds?"
    assert card.locator(".error-id").inner_text() == "request r-7f3a2c"
    assert card.locator("[role=alert]").count() == 1
    # the other blocks still draw; the ones with no rows say so
    assert page.locator(".card[data-state=drawn]").count() == 7
    assert page.locator(".b-table .empty").inner_text() == "No data in this range."
    assert page.locator(".b-bar .empty").inner_text() == "No data in this range."
    assert page.locator(".b-stat .stat-value").first.inner_text() == _grouped(_served_value(page))
    # the browser logs the 422 itself; the page adds nothing of its own
    assert [e for e in o.errors if "422" not in e] == []


# ==== pass 2: controls, the link, page chrome, the Metrics page, embedding ======================================

ZETA = """version: 2
title: Zeta
filters:
  - {filter}
dates:
  default: last_30_days
blocks:
  - stat: gross_adds
  - table: [gross_adds, spend]
    by: brand__name
"""


@pytest.fixture
def own_site(project, tmp_path):
    """ml dev on a copy of the built template that a test may edit."""
    root = tmp_path / "demo"
    shutil.copytree(project.root, root, ignore=shutil.ignore_patterns(".lock", "building"))
    (root / "dashboards" / "zeta.yml").write_text(ZETA.format(filter="channel__group_name"))
    process, base = _serve(root)
    yield base, root
    _stop(process)


SETTLED = """() => {
  const root = document.getElementById("ml").shadowRoot;
  const cards = [...root.querySelectorAll(".card")];
  return cards.length > 0 && !root.querySelector(".refreshing")
    && cards.every((card) => card.dataset.state && !card.hasAttribute("aria-busy"));
}"""


def settle(page) -> None:
    """Every card has drawn its newest answer: none is loading, none is waiting on a pick. Still so a
    moment later, because just after a click or Back the old cards are there and look drawn."""
    while True:
        page.wait_for_function(SETTLED, timeout=30_000)
        page.wait_for_timeout(150)
        if page.evaluate(SETTLED):
            return


def shows(page, dates: str) -> None:
    """The dates' button says this: Back has reached the page, whose cards are still the ones before it until then."""
    page.wait_for_function("(dates) => document.getElementById('ml').shadowRoot.querySelector('.date-trigger')?.textContent === dates", arg=dates)


def query(page) -> str:
    return page.evaluate("location.search")


def until(page, check, timeout: int = 15_000) -> None:
    """Waits for something the test itself sees (a request it recorded), not the page."""
    waited = 0
    while not check():
        assert waited < timeout, "waited too long"
        page.wait_for_timeout(50)
        waited += 50


def test_the_date_popover_sets_the_range_and_back_restores_it(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    trigger = page.locator(".date-trigger")
    assert trigger.text_content() == "Last 90 days · 20 Sep – 18 Dec"
    trigger.click()
    pop = page.get_by_role("dialog", name="Dates")
    assert pop.locator(".pop-heading").first.inner_text() == "Presets from growth.yml"
    assert pop.locator(".preset.on").inner_text().split("\n") == ["Last 90 days", "20 Sep – 18 Dec"]
    # a preset fills the editor and waits for Apply
    pop.locator(".preset", has_text="Last 10 weeks").click()
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelector('.date-preview .phrase')?.textContent === 'last_10_weeks'")
    assert pop.locator(".date-preview").inner_text().split("\n") == ["Last 10 weeks 12 Oct – 18 Dec · 68 days", "last_10_weeks"]
    assert pop.locator(".date-row.on .stepper-value").input_value() == "10"
    assert pop.locator(".date-row.on .check-row").inner_text() == "Include current week"
    assert trigger.text_content() == "Last 90 days · 20 Sep – 18 Dec" and query(page) == ""
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == "?dates=last_10_weeks"
    assert trigger.text_content() == "Last 10 weeks · 12 Oct – 18 Dec"
    assert page.locator(".b-stat .stat-note").first.inner_text() == "12 Oct – 18 Dec"
    # Back and Forward step through views
    page.go_back()
    shows(page, "Last 90 days · 20 Sep – 18 Dec")
    settle(page)
    assert query(page) == "" and page.locator(".b-stat .stat-note").first.inner_text() == "20 Sep – 18 Dec"
    assert page.locator(".date-trigger").text_content() == "Last 90 days · 20 Sep – 18 Dec"
    page.go_forward()
    shows(page, "Last 10 weeks · 12 Oct – 18 Dec")
    settle(page)
    assert query(page) == "?dates=last_10_weeks" and page.locator(".b-stat .stat-note").first.inner_text() == "12 Oct – 18 Dec"
    assert o.errors == []


def test_the_custom_editor_spells_the_phrase_and_escape_cancels(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    page.locator(".date-trigger").click()
    pop = page.get_by_role("dialog", name="Dates")
    phrase = "() => document.getElementById('ml').shadowRoot.querySelector('.date-preview .phrase')?.textContent === %r"
    # the units come from /project: the editor lists what the server lists
    units = page.evaluate("fetch('/api/project').then((r) => r.json()).then((p) => p.units.map((u) => u.label))")
    assert pop.get_by_label("Unit", exact=True).locator("option").all_inner_texts() == units
    pop.get_by_label("Last or next").select_option("next")
    pop.get_by_label("Unit", exact=True).select_option("days")
    pop.get_by_label("How many").fill("14")
    pop.get_by_text("Include today").click()  # unticked: the days after today
    page.wait_for_function(phrase % "next_14_days")
    assert pop.locator(".date-preview").inner_text().split("\n")[0] == "Next 14 days 19 Dec 2026 – 1 Jan 2027 · 14 days"
    pop.get_by_role("button", name="One more").click()
    page.wait_for_function(phrase % "next_15_days")
    pop.locator(".date-row", has_text="Period").locator("input.radio").check()
    pop.get_by_label("Which period").select_option("previous")
    page.wait_for_function(phrase % "previous_month")
    pop.get_by_label("How the dates limit the range").select_option("between")
    pop.get_by_label("First day").fill("2026-10-01")
    pop.get_by_label("Last day").fill("2026-10-31")
    page.wait_for_function(phrase % "between_2026-10-01_2026-10-31")
    assert pop.locator(".date-preview").inner_text().split("\n")[0] == "1 – 31 Oct 2026 31 days"
    # As of: relative ranges resolve as if that day were today
    pop.locator(".preset", has_text="This month").click()
    pop.get_by_label("As of").fill("2026-06-30")
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelector('.date-preview')?.innerText.includes('1 – 30 Jun')")
    page.keyboard.press("Escape")  # nothing changed
    assert page.get_by_role("dialog", name="Dates").count() == 0 and query(page) == ""
    assert page.evaluate("document.getElementById('ml').shadowRoot.activeElement.className") == "trigger date-trigger"
    # applied, it is in the link, and the stats run as of that day
    page.locator(".date-trigger").click()
    page.get_by_role("dialog", name="Dates").locator(".preset", has_text="This month").click()
    page.get_by_role("dialog", name="Dates").get_by_label("As of").fill("2026-11-30")
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelector('.date-preview')?.innerText.includes('1 – 30 Nov')")
    page.keyboard.press("Enter")
    settle(page)
    assert query(page) == "?dates=this_month&as_of=2026-11-30"
    assert page.locator(".b-stat .stat-note").first.inner_text() == "1 – 30 Nov"
    assert "as of 30 Nov 2026" in page.locator(".date-trigger").inner_text()
    assert o.errors == []


def test_empty_date_fields_say_what_goes_in_them_and_dates_picked_slowly_resolve(site, opened):
    """An empty date field shows its own words where a browser would show today's date in grey,
    and two dates picked one after the other, as a person picks them, end in a range to apply."""
    o = opened()
    page = o.dashboard(site, "growth")
    page.locator(".date-trigger").click()
    pop = page.get_by_role("dialog", name="Dates")
    # Include today belongs to Relative: it shows while that row is the chosen one
    assert pop.get_by_text("Include today").is_visible()
    dates = pop.locator(".date-row[data-mode=dates]")
    dates.locator("input.radio").check()
    assert pop.get_by_text("Include today").is_hidden()
    covers = dates.locator(".date-day-empty")
    assert covers.all_inner_texts() == ["First day", "Last day"] and covers.first.is_visible() and covers.last.is_visible()
    assert pop.locator(".date-asof .date-day-empty").inner_text() == "Today"
    # nothing is wrong yet: it is said plainly, not as an error, and there is nothing to apply
    pop.locator(".date-preview-wait").wait_for()
    assert pop.locator(".date-preview").inner_text() == "Pick both dates." and pop.locator(".date-preview-error").count() == 0
    assert pop.get_by_role("button", name="Apply").is_disabled()
    pop.get_by_label("First day").fill("2026-10-01")
    page.wait_for_timeout(300)  # longer than the fields wait before asking: "Pick both dates." has been said again
    assert covers.first.is_hidden() and covers.last.is_visible()
    pop.get_by_label("Last day").fill("2026-10-31")
    _phrase_is(page, "between_2026-10-01_2026-10-31")
    assert covers.first.is_hidden() and covers.last.is_hidden()
    assert pop.locator(".date-preview").inner_text().split("\n")[0] == "1 – 31 Oct 2026 31 days"
    assert pop.get_by_role("button", name="Apply").is_enabled()
    assert o.errors == []


def test_the_grain_switch_redraws_and_says_why_a_grain_is_off(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    switch = page.get_by_role("group", name="Grain")
    assert switch.locator("button").all_inner_texts() == ["Day", "Week", "Month"]  # the file's options
    assert switch.locator("[aria-pressed=true]").inner_text() == "Day"
    before = pixels(page, page.locator(".b-line"))
    switch.get_by_role("button", name="Week").click()
    settle(page)
    assert query(page) == "?grain=week"
    assert page.get_by_role("group", name="Grain").locator("[aria-pressed=true]").inner_text() == "Week"
    assert pixels(page, page.locator(".b-line")) != before
    assert page.locator(".b-line .card-aside").inner_text() == "Open marker: week of 14 Dec so far (5 of 7 days) · Week of 14 Sep (only 1 of 7 days) left out"
    # a range shorter than a month turns Month off, with the reason one hover or focus away
    page.goto(f"{site}/dashboards/growth?dates=last_7_days")
    settle(page)
    month = page.get_by_role("group", name="Grain").locator("button", has_text="Month")
    assert month.get_attribute("aria-disabled") == "true"
    month.hover()
    assert page.locator(".tip.dark").inner_text() == "Last 7 days is shorter than one month."
    month.click(force=True)  # it stays off
    assert query(page) == "?dates=last_7_days"
    assert o.errors == []


def test_compare_changes_what_the_stats_are_compared_with(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    assert "vs previous 90 days" in page.locator(".b-stat").first.inner_text()
    page.get_by_role("button", name="Compare: Previous period").click()
    assert page.get_by_role("option").all_inner_texts() == ["Off", "Previous period", "Previous year"]
    page.get_by_role("option", name="Previous year").click()
    settle(page)
    assert query(page) == "?compare=previous_year"
    assert "last year" in page.locator(".b-stat").first.inner_text()
    page.get_by_role("button", name="Compare: Previous year").click()
    page.get_by_role("option", name="Off").click()
    settle(page)
    assert query(page) == "?compare=none" and page.locator(".b-stat").first.locator(".change").count() == 0
    # an open range can't be compared: the menu stays, with the reason under it
    page.goto(f"{site}/dashboards/growth?dates=all")
    settle(page)
    assert page.locator(".control-compare .control-note").inner_text() == "Comparing needs a range with a start and an end."
    assert o.errors == []


def test_a_multi_select_changes_the_table(site, opened):
    o = opened()
    page = o.dashboard(site, "channels")
    groups = lambda: set(page.locator(".b-table tbody tr th").all_inner_texts())  # noqa: E731
    assert len(groups()) > 2
    page.get_by_role("button", name="Channel group: All").click()
    pop = page.get_by_role("dialog", name="Channel group")
    pop.locator(".pick[data-value]").first.wait_for()
    assert pop.locator(".pick").all_inner_texts() == ["Affiliate", "Display", "Owned", "Paid Search", "Social"]  # no (blank): the data has none
    assert pop.get_by_role("button", name="Include").count() == 1  # PD2's filters module lists not_in: Include / Exclude
    # the search runs on the server
    pop.get_by_label("Search channel groups").fill("so")
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelectorAll('.pick').length === 1")
    assert any("/api/values/channel__group_name?limit=200&search=so" in url for url in o.requests)
    pop.get_by_text("Social").click()
    pop.get_by_label("Search channel groups").fill("")
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelectorAll('.pick').length === 5")
    pop.get_by_text("Paid Search").click()
    assert pop.locator(".pick-count").inner_text() == "2 of 5 ticked"
    assert query(page) == ""  # nothing applies until Apply
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == "?f.channel__group_name=Social&f.channel__group_name=Paid+Search"
    assert groups() == {"Social", "Paid Search"}
    assert page.get_by_role("button", name="Channel group: Social, Paid Search").count() == 1
    # Escape cancels; Select all and Clear; a press outside applies
    page.get_by_role("button", name="Channel group: Social, Paid Search").click()
    pop = page.get_by_role("dialog", name="Channel group")
    pop.get_by_role("button", name="Clear").click()
    page.keyboard.press("Escape")
    assert query(page) == "?f.channel__group_name=Social&f.channel__group_name=Paid+Search"
    page.get_by_role("button", name="Channel group: Social, Paid Search").click()
    pop = page.get_by_role("dialog", name="Channel group")
    pop.locator(".pick[data-value=Owned]").wait_for()
    pop.get_by_role("button", name="Select all").click()
    assert pop.locator(".pick-count").inner_text() == "5 of 5 ticked"
    pop.get_by_role("button", name="Clear").click()
    pop.get_by_text("Owned").click()
    page.locator("h1").click()
    settle(page)
    assert query(page) == "?f.channel__group_name=Owned" and groups() == {"Owned"}
    # an entity filter lists the entity's keys
    page.get_by_role("button", name="Brand: All").click()
    pop = page.get_by_role("dialog", name="Brand")
    assert pop.locator(".pick-kind").inner_text().split() == ["dimension:", "brand", "entity"]
    pop.get_by_text("Aurora").click()
    posted = []
    page.on("request", lambda r: posted.append(r.post_data_json) if "/blocks/" in r.url else None)
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == "?f.brand=Aurora&f.channel__group_name=Owned"
    assert page.get_by_role("button", name="Brand: Aurora").count() == 1
    # (Whether the blocks then draw is the server's: entity filters land with F0-seams-11's Workspace.where.)
    assert posted and all(body == {"filters": {"brand": ["Aurora"], "channel__group_name": ["Owned"]}} for body in posted)
    o.errors[:] = [e for e in o.errors if "422" not in e]
    assert o.errors == []


def test_click_to_filter_from_a_table_row_and_a_bar(site, opened):
    o = opened()
    page = o.dashboard(site, "channels")
    row = page.locator(".b-table tbody tr", has_text="Owned").first
    assert "clickable" in row.get_attribute("class")
    row.locator("td").nth(2).click()
    settle(page)
    assert query(page) == "?f.channel__group_name=Owned"
    assert set(page.locator(".b-table tbody tr th").all_inner_texts()) == {"Owned"}
    assert page.get_by_role("button", name="Channel group: Owned").count() == 1
    # the same value again clears it; the button in the cell works from the keyboard
    page.locator(".b-table tbody tr").first.get_by_role("button", name="Owned: filter the page to it").press("Enter")
    settle(page)
    assert query(page) == "" and len(set(page.locator(".b-table tbody tr th").all_inner_texts())) > 2
    # a bar whose `by` is a page filter
    page = o.dashboard(site, "growth")
    page.locator(".bar-row[data-value=Social]").click()
    settle(page)
    assert query(page) == "?f.channel__group_name=Social"
    assert page.locator(".bar-row").count() == 1 and "picked" in page.locator(".bar-row").get_attribute("class")
    assert page.locator(".b-stat .stat-value").first.inner_text() != _grouped(_served_value(page))
    assert o.errors == []


def _with_exclusions(page, posted: list) -> None:
    """A server one step ahead: the Channel group filter lists not_in, its data has blank rows and
    a value that can't be a filter. Blocks answer as if nothing were picked, and what the page
    posted is kept."""
    def describe(body):
        body["filters"][1]["ops"] = ["in", "not_in"]
    _edit(page, "**/api/dashboards/channels", describe)

    def values(body):
        body["blank"] = True
        body["values"] = [*body["values"], "{{ promo }}"]
        body["usable"] = {"{{ promo }}": False}
    _edit(page, "**/api/values/channel__group_name*", values)

    def block(route):
        sent = route.request.post_data_json or {}
        posted.append(sent)
        route.continue_(post_data=json.dumps({k: v for k, v in sent.items() if k != "filters"}))
    page.route("**/api/dashboards/channels/blocks/*", block)


def test_include_exclude_and_blank(site, opened):
    """Part 12, 12.2.5: the button's words, what the request carries and the link's op. forms."""
    o = opened()
    page = o.page
    posted: list = []
    _with_exclusions(page, posted)
    o.dashboard(site, "channels")
    label = lambda: page.locator(".control-filter[data-dimension=channel__group_name] .trigger").get_attribute("aria-label")  # noqa: E731

    def pick(ticks, mode=None, clear=True):
        page.locator(".control-filter[data-dimension=channel__group_name] .trigger").click()
        pop = page.get_by_role("dialog", name="Channel group")
        pop.locator(".pick.blank").wait_for()
        if clear:
            pop.get_by_role("button", name="Clear").click()
        if mode:
            pop.get_by_role("button", name=mode).click()
        for tick in ticks:
            pop.locator(".pick", has_text=tick).first.click()
        return pop

    pop = pick([])
    first = pop.locator(".pick").first
    assert first.inner_text() == "(blank)" and first.locator(".pick-text").evaluate("(n) => getComputedStyle(n).fontStyle") == "italic"
    greyed = pop.locator(".pick.off")
    assert greyed.inner_text().split("\n") == ["{{ promo }}", "Values with {{ or {% can't be used as filters."]
    assert greyed.locator("input").is_disabled()
    pop.get_by_role("button", name="Select all").click()
    assert pop.locator(".pick.on").count() == 5  # the values shown that can be used; not (blank), not the greyed one
    page.keyboard.press("Escape")

    cases = [
        (["Social"], "Include", "Channel group: Social", "?f.channel__group_name=Social", ["Social"]),
        (["Social", "(blank)"], "Include", "Channel group: Social or blank",
         "?f.channel__group_name=Social&op.channel__group_name=in_blank", {"op": "in", "values": ["Social"], "blank": True}),
        (["(blank)"], "Include", "Channel group: blank only", "?op.channel__group_name=is_null", {"op": "is_null"}),
        (["Owned"], "Exclude", "Channel group: not Owned",
         "?f.channel__group_name=Owned&op.channel__group_name=not_in", {"op": "not_in", "values": ["Owned"]}),
        (["Owned", "Social"], "Exclude", "Channel group: all but 2",
         "?f.channel__group_name=Owned&f.channel__group_name=Social&op.channel__group_name=not_in", {"op": "not_in", "values": ["Owned", "Social"]}),
        (["Social", "(blank)"], "Exclude", "Channel group: not Social, no blanks",
         "?f.channel__group_name=Social&op.channel__group_name=not_in_blank", {"op": "not_in", "values": ["Social"], "blank": True}),
        (["(blank)"], "Exclude", "Channel group: no blanks", "?op.channel__group_name=is_not_null", {"op": "is_not_null"}),
    ]
    for ticks, mode, words, link, sent in cases:
        pop = pick(ticks, mode)
        if mode == "Exclude" and "(blank)" not in ticks:
            assert pop.locator(".pick-count").inner_text().endswith("blank rows kept")
        del posted[:]
        pop.get_by_role("button", name="Apply").click()
        settle(page)
        assert label() == words
        assert query(page).replace("%2C", ",") == link, words
        assert posted and all(body.get("filters") == {"channel__group_name": sent} for body in posted if "filters" in body), words
        assert any("filters" in body for body in posted)

    # a link's in_blank and not_in_blank restore the popover; parameters of other controls survive the round trip
    plus = "eyJhbGwiOlt7ImRpbWVuc2lvbiI6ImJyYW5kX19uYW1lIiwib3AiOiJpbiIsInZhbHVlcyI6WyJBdXJvcmEiXX1dfQ"  # + Filter's tree: brand is Aurora
    page.goto(f"{site}/dashboards/channels?f.channel__group_name=Owned&op.channel__group_name=not_in_blank&m.spend=gt5&op.brand__name=gt&s.top=10&w={plus}")
    settle(page)
    assert label() == "Channel group: not Owned, no blanks"
    pop = pick([], clear=False)
    assert pop.get_by_role("button", name="Exclude").get_attribute("aria-pressed") == "true"
    assert sorted(pop.locator(".pick.on").all_inner_texts()) == ["(blank)", "Owned"]
    pop.get_by_text("Social").click()
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == ("?f.channel__group_name=Owned&f.channel__group_name=Social&op.channel__group_name=not_in_blank"
                           f"&m.spend=gt5&op.brand__name=gt&s.top=10&w={plus}")
    page.goto(f"{site}/dashboards/channels?f.channel__group_name=Social&op.channel__group_name=in_blank")
    settle(page)
    assert label() == "Channel group: Social or blank"
    assert [e for e in o.errors if "Failed to load resource" not in e] == []


def test_a_bad_parameter_is_dropped_with_a_toast_and_the_link_is_tidied(site, opened):
    o = opened()
    page = o.page
    page.goto(f"{site}/dashboards/growth?dates=last%2030%20dayz&grain=hour&compare=previous_period&f.nope=1&f.brand__name=Bolt")
    settle(page)
    toasts = page.locator(".toast").all_inner_texts()
    assert '"last 30 dayz" isn\'t a date range; showing the file\'s default' in toasts
    assert '"hour" isn\'t one of this dashboard\'s grains; showing the file\'s default' in toasts
    assert "Growth overview has no filter nope; it was left out" in toasts
    assert query(page) == "?f.brand__name=Bolt"  # what equals the file's default is left out too
    assert page.locator(".card[data-state=error]").count() == 0
    # a phrase in another spelling becomes the canonical one, in place
    page.goto(f"{site}/dashboards/growth?dates=Last%2010%20weeks")
    settle(page)
    assert query(page) == "?dates=last_10_weeks"
    assert page.evaluate("history.length") <= 3  # tidying replaces; it adds no entries
    assert [e for e in o.errors if "400" not in e] == []


def test_the_status_line_and_its_tooltip(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    status = page.locator(".b-table .status-button")
    assert status.evaluate("(n) => n.tagName") == "BUTTON" and status.get_attribute("title") is None
    text = status.inner_text()
    assert text.startswith("5 rows · ") and text.endswith(" ms")
    status.hover()
    tip = page.locator(".queries-tip")
    lines = tip.inner_text().split("\n")
    assert lines[0] == "Queries" and "rows" in lines and "totals" in lines and "sparkline" in lines and lines[-2] == "Whole block"
    assert all(line.endswith(" ms") for line in lines[2::2])
    page.mouse.move(0, 0)
    assert page.locator(".queries-tip").count() == 0
    # from the keyboard, on a stat too
    page.locator(".b-stat .status-button").first.focus()
    assert page.locator(".queries-tip").inner_text().split("\n")[:2] == ["Queries", "rows"]
    page.keyboard.press("Escape")
    assert page.locator(".queries-tip").count() == 0
    assert o.errors == []


def test_download_logs_saves_a_file(site, opened):
    o = opened()
    page = o.page
    page.route("**/api/dashboards/growth/blocks/5", lambda route: route.fulfill(
        status=500, json={"error": "Something went wrong in ml. The terminal running ml dev has the details.", "code": "internal", "requestId": "r-81c0d4"}))
    o.dashboard(site, "growth")
    bar = page.locator(".diagnostics")
    assert bar.inner_text().split("\n")[0] == "1 block couldn't load"
    card = page.locator(".card[data-state=error]")
    assert card.get_by_role("button", name="Download logs").count() == 1
    with page.expect_download() as download:
        bar.get_by_role("button", name="Download logs").click()
    saved = download.value
    assert re.fullmatch(r"ml-dev-logs-\d{4}-\d{2}-\d{2}-\d{4}\.json", saved.suggested_filename)
    logs = json.loads(Path(saved.path()).read_text())
    assert logs["project"] and isinstance(logs["lines"], list) and "failedRequests" in logs
    assert [e for e in o.errors if "500" not in e] == []


def test_the_sidebar_the_theme_and_the_build_line(site, opened):
    """The frame of ml dev's own page; tests/test_page_sidebar.py has the rest of the sidebar."""
    o = opened()
    page = o.dashboard(site, "growth")
    project = page.evaluate("fetch('/api/project').then((r) => r.json())")
    side = page.locator(".side")
    features = project.get("features", {})
    listed = page.evaluate("fetch('/api/dashboards').then((r) => r.json()).then((b) => b.dashboards.map((d) => d.title))")
    assert 1 < len(listed) <= 8  # up to 8 dashboards are listed under Dashboards; past that, the first six
    # Jobs is Runs and MCP is Connect AI, as in the cloud's sidebar; Models, Relationships and Exports are Developers.
    expected = (["Dashboards", *listed, "Metrics"] + (["Explore"] if features.get("explore") else [])
                + ["Developers"] + (["Runs"] if features.get("jobs") else []))
    main = page.get_by_role("navigation", name="Main")
    assert [text for text in main.inner_text().split("\n") if text.strip()] == expected
    assert side.locator(".side-foot").get_by_role("link").all_inner_texts() == (["Connect AI"] if features.get("mcp") else [])
    built = side.locator(".here-line").inner_text()
    assert re.fullmatch(re.escape(project["source"]["verb"]) + r" (today|\d{1,2} [A-Z][a-z]{2}), \d\d:\d\d", built), built
    # where the data lives, and how long ago it was built, are in This computer's menu
    side.get_by_role("button", name="This computer").click()
    facts = page.get_by_role("dialog", name="This computer").locator(".side-facts")
    said = facts.locator(".built").inner_text()
    assert said.startswith(built) and (said.endswith("ago") or said.endswith("just now"))
    assert facts.locator(".data-source").inner_text() == "Data: a DuckDB file on this computer."
    assert facts.locator(".data-source").get_attribute("title") == project["source"]["label"]
    page.keyboard.press("Escape")
    assert main.locator("[aria-current=page]").inner_text() == "Growth overview"
    assert main.get_by_role("link", name="Channels and brands").get_attribute("href") == "/dashboards/channels"
    main.get_by_role("link", name="Channels and brands").click()
    settle(page)
    assert main.locator("[aria-current=page]").inner_text() == "Channels and brands"
    assert page.url.endswith("/dashboards/channels") and page.locator("h1").inner_text() == "Channels and brands"
    # the theme: the system's until picked; the pick is saved and kept on a reload
    root = "document.getElementById('ml').shadowRoot.querySelector('.ml')"
    assert page.evaluate(f"{root}.dataset.theme") == "system"
    before = pixels(page, page.locator(".b-area"))
    side.get_by_role("button", name="This computer").click()
    page.get_by_role("group", name="Theme").get_by_role("button", name="Dark").click()
    page.keyboard.press("Escape")
    assert page.evaluate(f"{root}.dataset.theme") == "dark"
    assert page.evaluate("localStorage.getItem('ml:/api:theme')") == "dark"
    assert page.evaluate("getComputedStyle(document.documentElement).backgroundColor") == "rgb(15, 17, 21)"
    page.wait_for_timeout(200)
    assert pixels(page, page.locator(".b-area")) != before  # the charts are drawn again in the new colours
    page.reload()
    settle(page)
    assert page.evaluate(f"{root}.dataset.theme") == "dark"
    side.get_by_role("button", name="This computer").click()
    assert page.get_by_role("group", name="Theme").get_by_role("button", name="Dark").get_attribute("aria-pressed") == "true"
    # Refresh the numbers runs every block again, skipping kept results, and keeps the view
    del o.requests[:]
    posted = []
    page.on("request", lambda r: posted.append(r.post_data_json) if "/blocks/" in r.url else None)
    page.get_by_role("button", name="Refresh the numbers").click()
    until(page, lambda: len(posted) >= 5)  # until then the old cards are still on screen, and look settled
    settle(page)
    assert len(posted) == 5 and all(body == {"refresh": True} for body in posted)
    assert o.errors == []


def _own_list(page) -> None:
    """The page's own Metrics list: plugins.js imports nothing, so no module (PD5+'s
    catalog) registers a list in its place (pd5-seams)."""
    page.route("**/assets/plugins.js", lambda route: route.fulfill(body="export {};\n", status=200,
                                                                   content_type="text/javascript"))


def test_the_metrics_page_recent_explores_and_show_sql(site, opened):
    o = opened()
    page = o.page
    _own_list(page)
    page.goto(f"{site}/metrics")
    page.locator(".metric-link").first.wait_for()
    names = page.locator(".metrics-table .name-chip").all_inner_texts()
    assert {"gross_adds", "spend", "cpa", "predicted_gross_adds"} <= set(names)
    assert page.locator(".head .description").inner_text() == f"{len(names)} metrics, 1 predicted."
    assert "predicts gross_adds · held-out error" in page.locator(".predicted-row .predicted-badge").inner_text()
    # the search asks the server
    found = page.evaluate("fetch('/api/metrics?search=spend').then((r) => r.json())")
    matching = found.get("total", len(found["metrics"]))
    assert matching >= 1
    page.get_by_label("Search metrics").fill("spend")
    page.wait_for_function(f"() => document.getElementById('ml').shadowRoot.querySelectorAll('.metrics-table tbody tr').length === {matching}")
    assert any(url.endswith("/api/metrics?search=spend") for url in o.requests)
    verb = "matches" if matching == 1 else "match"
    assert page.locator(".head .description").inner_text() == f"{matching} of {len(names)} metrics {verb} “spend”."
    assert query(page) == "?search=spend"
    page.get_by_label("Search metrics").fill("zzz")
    page.locator(".metrics-body .empty").wait_for()
    assert page.locator(".metrics-body .empty").inner_text() == "No metrics match “zzz”."
    page.get_by_label("Search metrics").fill("")
    page.wait_for_function(f"() => document.getElementById('ml').shadowRoot.querySelectorAll('.metrics-table tbody tr').length === {len(names)}")

    # one metric: its definition, model and dimensions, and the explorer
    page.get_by_role("link", name="CPA", exact=True).click()
    page.locator(".explore-result canvas").wait_for()
    assert page.url.endswith("/metrics/cpa")
    assert page.locator("h1").inner_text().split() == ["CPA"]  # the code name is in Ask for it
    # the calculation says the numerator and denominator (test_page_calculation.py); the raw fields are folded away
    assert re.sub(r"\s+", " ", page.locator(".calc-formula").first.text_content()).strip() == "CPA = Spend ÷ Gross adds"
    facts = _developers(page).inner_text()
    assert "Counted from\nfct_marketing" in facts and "Defined in\npipeline/models/metrics.yml" in facts and "Down is good" in facts
    assert "Ratio" not in facts and "Numerator" not in facts  # said once, by the calculation above
    explore = page.locator(".explore-card")
    assert explore.locator(".date-trigger").text_content() == "Last 90 days · 20 Sep – 18 Dec"
    assert explore.locator(".status").count() == 0  # rows and milliseconds are said with the SQL
    explore.get_by_role("button", name="Group by: Nothing").click()
    page.get_by_role("dialog", name="Pick a dimension").locator(".dim-option[data-name=brand__name]").click()
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelectorAll('.explore-result .legend button').length >= 5")
    assert query(page) == "?by=brand__name"
    _more(page, "Show as a table")
    assert explore.locator("thead th").all_inner_texts() == ["Week of", "Aurora", "Bolt", "Comet", "Delta", "Ember"]
    assert explore.locator("tbody tr").count() == 14 and explore.locator("tbody th").first.inner_text() == "14 Sep"
    assert query(page) == "?by=brand__name&show=table"
    # a filter
    explore.get_by_role("button", name="Filters: Add a filter").click()
    page.get_by_role("dialog", name="Pick a dimension").locator(".dim-option[data-name=channel__group_name]").click()
    pop = page.get_by_role("dialog", name="Channel group")
    pop.get_by_text("Social").click()
    pop.get_by_role("button", name="Apply").click()
    page.wait_for_function("() => location.search.includes('f.channel__group_name=Social')")
    page.wait_for_function("() => !document.getElementById('ml').shadowRoot.querySelector('.explore-result.stale')")
    assert explore.get_by_role("button", name="Channel group: Social").count() == 1

    # Show SQL: the SQL and the request, each to copy
    _more(page, "Show the SQL")
    panel = explore.locator(".sql-panel")
    panel.locator(".sql-code").wait_for()
    assert re.match(r"\d+ rows · \d+ ms$", explore.locator(".doing-sql .status").inner_text())
    assert panel.get_by_role("tab").all_inner_texts() == ["SQL", "Request"]
    assert "SELECT" in panel.locator(".sql-code").inner_text().upper() and "brand__name" in panel.locator(".sql-code").inner_text()
    panel.get_by_role("tab", name="Request").click()
    request = json.loads(panel.locator(".sql-code").inner_text())
    assert request["metrics"] == ["cpa"] and "brand__name" in request["groupBy"]
    assert panel.get_by_role("button", name="Copy").count() == 1

    # Recent explores: the last ones, newest first, kept in this browser
    _more(page, "Recent explores")  # opens the row of that name
    recent = page.locator(".dev-recent .recent")
    assert recent.first.inner_text().split("\n")[:2] == ["CPA by Brand", "Last 90 days · week · Channel group Social"]
    assert recent.count() == 3 and "on" in recent.first.get_attribute("class")
    stored = json.loads(page.evaluate("localStorage.getItem('ml:/api:explores')"))
    assert len(stored) == 3 and stored[0]["url"].startswith("/metrics/cpa?")
    recent.nth(2).click()  # the first explore: no split, a line
    page.locator(".explore-result canvas").wait_for()
    assert query(page) == "" and page.locator(".explore-card table").count() == 0
    for n in range(12):  # never more than 10 are kept
        page.goto(f"{site}/metrics/spend?dates=last_{n + 2}_days&grain=day")
        page.locator(".explore-result canvas").wait_for()
    page.locator(".more-card .fold[data-fold=recent] .fold-head").click()
    assert page.locator(".dev-recent .recent").count() == 10

    # on a dashboard, each block's menu has Show SQL too, with one entry for each query
    o.dashboard(site, "growth")
    table = page.locator(".b-table")
    table.get_by_role("button", name="Block menu: By brand").click()
    table.get_by_role("menuitem", name="Show SQL").click()
    table.locator(".sql-code").wait_for()
    queries = table.locator(".sql-queries button").all_inner_texts()
    assert queries[0] == "Rows" and "Totals" in queries
    table.get_by_role("button", name="Block menu: By brand").click()
    table.get_by_role("menuitem", name="Hide SQL").click()
    assert table.locator(".sql-panel").count() == 0
    # a stat has it too
    stat = page.locator(".b-stat").first
    stat.get_by_role("button", name="Block menu: Gross adds").click()
    stat.get_by_role("menuitem", name="Show SQL").click()
    stat.locator(".sql-code").wait_for()
    assert o.errors == []


def test_facets_are_drawn_as_chips_when_the_server_sends_them(site, opened):
    o = opened()
    page = o.page
    _own_list(page)

    def facets(body):
        body["facets"] = {"tags": [["finance", 2], ["growth", 1]], "groups": [], "kinds": [["ratio", 1]]}
    _edit(page, "**/api/metrics*", facets)
    page.goto(f"{site}/metrics")
    page.locator(".facets .chip-button").first.wait_for()
    assert page.locator(".facet-group").all_inner_texts() == ["Tags\nfinance\n2\ngrowth\n1", "Kinds\nratio\n1"]
    page.get_by_role("button", name="ratio").click()
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelectorAll('.metrics-table tbody tr').length === 1")
    assert query(page) == "?kind=ratio" and any(url.endswith("/api/metrics?kind=ratio") for url in o.requests)
    assert page.get_by_role("button", name="ratio").get_attribute("aria-pressed") == "true"
    assert o.errors == []


@pytest.mark.parametrize("timezone", ["Pacific/Kiritimati", "America/Los_Angeles"])
def test_the_controls_show_the_same_days_in_every_time_zone(site, opened, timezone):
    o = opened(timezone=timezone)
    page = o.dashboard(site, "growth")
    assert page.evaluate("Intl.DateTimeFormat().resolvedOptions().timeZone") == timezone
    assert page.locator(".date-trigger").text_content() == "Last 90 days · 20 Sep – 18 Dec"
    page.locator(".date-trigger").click()
    pop = page.get_by_role("dialog", name="Dates")
    days = dict(row.split("\n") for row in pop.locator(".preset").all_inner_texts())
    assert days["Last 7 days"] == "12 – 18 Dec" and days["Last 30 days"] == "19 Nov – 18 Dec" and days["This month"] == "1 – 18 Dec"
    assert "18 Dec 2026" in pop.locator(".date-asof .hint").inner_text()
    pop.get_by_label("How the dates limit the range").select_option("on")
    pop.get_by_label("Day", exact=True).fill("2026-12-18")
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelector('.date-preview .phrase')?.textContent === 'on_2026-12-18'")
    assert pop.locator(".date-preview").inner_text().split("\n")[0].startswith("On 18 Dec 2026")
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == "?dates=on_2026-12-18"
    assert page.locator(".b-stat .stat-note").first.inner_text() == "18 Dec"
    # the build line is on the project's clock, whoever looks
    project = page.evaluate("fetch('/api/project').then((r) => r.json())")
    shown = page.evaluate("""([at, zone]) => {
      const parts = new Intl.DateTimeFormat("en-GB", { timeZone: zone, day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).formatToParts(new Date(at));
      const get = (type) => parts.find((part) => part.type === type).value;
      return `${get("day")} ${get("month")}, ${get("hour")}:${get("minute")}`;
    }""", [project["source"]["at"], project["timezone"]])
    built = page.locator(".side .here-line").inner_text()  # "Built today, 11:40" on the day itself
    assert built in (f"{project['source']['verb']} {shown}", f"{project['source']['verb']} today, {shown.split(', ')[1]}")
    assert o.errors == []


def _more(page, item: str) -> None:
    """Picks an item of the menu on a metric's "How it's doing" card."""
    page.locator(".explore-card .card-head .block-menu-button").click()
    page.get_by_role("menuitem", name=item, exact=True).click()


def _developers(page):
    """Opens Where it's defined on a metric's page (its key is still "developers"; it stays open in this browser) and returns its body."""
    head = page.locator(".more-card .fold[data-fold=developers] .fold-head")
    if head.get_attribute("aria-expanded") != "true":
        head.click()
    return page.locator(".more-card .fold[data-fold=developers] .fold-body")


SHORT = """() => {
  const root = document.getElementById("ml").shadowRoot;
  const short = [];
  for (const node of root.querySelectorAll("button, a[href], input, select")) {
    const box = node.getBoundingClientRect();
    if (!box.width || !box.height || getComputedStyle(node).visibility === "hidden") continue;
    let height = box.height;
    // a button drawn as text is as tall as its hit area, which reaches past the text
    const after = getComputedStyle(node, "::after");
    if (after.content !== "none" && after.position === "absolute") height -= parseFloat(after.top) + parseFloat(after.bottom);
    // a tick box or radio is as tall as the row that takes the tap
    if (node.matches("input[type=checkbox], input[type=radio]")) height = node.closest("label").getBoundingClientRect().height;
    if (height < 43.5) short.push(`${node.tagName}.${node.className} "${(node.getAttribute("aria-label") || node.textContent).trim().slice(0, 30)}" ${Math.round(height)}`);
  }
  return short;
}"""


def test_controls_are_at_least_44_px_tall_on_a_phone(site, opened):
    o = opened(width=390, height=844)
    page = o.dashboard(site, "growth")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390  # nothing pushes the page sideways
    assert page.evaluate(SHORT) == []
    # the controls: Dates and Grain take the full width; Compare and a filter share a row
    box = lambda selector: page.locator(selector).first.bounding_box()  # noqa: E731
    assert box(".control-dates")["width"] > 340 and box(".control-grain")["width"] > 340
    assert abs(box(".control-compare")["y"] - box(".control-filter")["y"]) < 1
    # the date popover is a sheet over the whole screen, with two tabs and its buttons at the bottom
    page.locator(".date-trigger").click()
    sheet = page.get_by_role("dialog", name="Dates")
    size = sheet.bounding_box()
    assert (size["x"], size["y"], size["width"], size["height"]) == (0, 0, 390, 844)
    assert sheet.get_by_role("tab").all_inner_texts() == ["Presets", "Custom"]
    assert sheet.locator(".preset").first.is_visible() and not sheet.locator(".date-rows").is_visible()
    assert page.evaluate(SHORT) == []
    sheet.get_by_role("tab", name="Custom").click()
    assert sheet.locator(".date-rows").is_visible() and not sheet.locator(".preset").first.is_visible()
    assert sheet.get_by_label("Which period").is_hidden()  # only the chosen row is open
    sheet.locator(".date-row", has_text="Period").locator("input.radio").check()
    assert sheet.get_by_label("Which period").is_visible() and sheet.get_by_label("How many").is_hidden()
    assert page.evaluate(SHORT) == []
    apply = sheet.get_by_role("button", name="Apply").bounding_box()
    assert apply["y"] + apply["height"] > 800
    sheet.get_by_role("button", name="Close").click()
    # a filter's popover is a sheet too
    page.get_by_role("button", name="Brand: All").click()
    sheet = page.get_by_role("dialog", name="Brand")
    sheet.locator(".pick[data-value]").first.wait_for()
    assert sheet.bounding_box()["height"] == 844 and page.evaluate(SHORT) == []
    sheet.get_by_role("button", name="Cancel").click()
    # the sheet: the sidebar, with the dashboards, Metrics and This computer's build line
    page.get_by_role("button", name="Open menu").click()
    drawer = page.get_by_role("dialog", name="Menu")
    assert "Growth overview" in drawer.inner_text() and drawer.locator(".here-line").inner_text().startswith("Built ")
    assert "on" in drawer.get_by_role("link", name="Growth overview").get_attribute("class")
    assert page.evaluate(SHORT) == []
    drawer.get_by_role("link", name="Metrics").click()
    page.locator(".metric-link").first.wait_for()
    assert page.get_by_role("dialog", name="Menu").count() == 0
    assert page.evaluate("document.documentElement.scrollWidth") <= 390 and page.evaluate(SHORT) == []
    page.goto(f"{site}/metrics/cpa?by=brand__name")
    page.locator(".explore-result canvas").wait_for()
    assert page.evaluate("document.documentElement.scrollWidth") <= 390 and page.evaluate(SHORT) == []
    assert o.errors == []


def test_a_filter_the_file_dropped_is_let_go(own_site, opened):
    """The F0-web review's page-stale-filter-400: pick a value, edit the file to drop that filter,
    change the dates. Without the event stream, as in the cloud, the 400 makes the page read the
    dashboard again and draw without the filter."""
    base, root = own_site
    o = opened()
    page = o.page
    page.route("**/api/events", lambda route: route.abort())
    o.dashboard(base, "zeta")
    page.get_by_role("button", name="Channel group: All").click()
    pop = page.get_by_role("dialog", name="Channel group")
    pop.get_by_text("Social").click()
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == "?f.channel__group_name=Social"
    (root / "dashboards" / "zeta.yml").write_text(ZETA.format(filter="brand__name"))
    page.locator(".date-trigger").click()
    pop = page.get_by_role("dialog", name="Dates")
    pop.locator(".preset", has_text="Last 90 days").click()
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelector('.date-preview .phrase')?.textContent === 'last_90_days'")
    pop.get_by_role("button", name="Apply").click()
    page.wait_for_function("() => location.search === '?dates=last_90_days'")
    settle(page)
    assert page.locator(".card[data-state=error]").count() == 0
    assert page.locator(".control-filter .control-label").all_inner_texts() == ["Brand"]
    assert "Zeta has no filter channel__group_name; it was left out" in page.locator(".toast").all_inner_texts()
    assert page.locator(".b-stat .stat-note").inner_text() == "20 Sep – 18 Dec"
    assert page.locator(".b-table tbody tr").count() == 5


def test_a_changed_file_redraws_and_keeps_the_view(own_site, opened):
    """2.5.6: the page listens to ml dev's events."""
    base, root = own_site
    o = opened()
    page = o.dashboard(base, "zeta")
    page.get_by_role("group", name="Grain").count()
    page.goto(f"{base}/dashboards/zeta?dates=last_90_days&f.channel__group_name=Social")
    settle(page)
    page.evaluate("window.kept = true")
    file = root / "dashboards" / "zeta.yml"
    file.write_text(file.read_text().replace("title: Zeta", "title: Zeta, edited"))
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelector('h1')?.textContent === 'Zeta, edited'", timeout=15_000)
    settle(page)
    assert page.evaluate("window.kept") is True  # no reload: the page drew it again
    assert query(page) == "?dates=last_90_days&f.channel__group_name=Social"
    assert page.get_by_role("button", name="Channel group: Social").count() == 1
    # a change that needs a build says so, in the server's words
    model = root / "pipeline" / "models" / "metrics.yml"
    model.write_text(model.read_text() + "\n")
    banner = page.locator(".banner", has_text="pipeline/ changed")
    banner.wait_for(timeout=15_000)
    assert banner.inner_text() == "pipeline/ changed. Run ml build to apply."
    assert o.errors == []


EMBED = """async ([base]) => {
  const { mount } = await import("/assets/ml.js");
  document.body.replaceChildren();
  const host = document.createElement("div");
  host.id = "host";
  document.body.append(host);
  window.went = [];
  window.saved = [];
  history.replaceState(null, "", "/acme/production/dashboards/growth?grain=week");
  window.handle = mount(host, {
    apiBase: "/api", basePath: "/acme/production", chrome: "embedded", theme: "dark", refresh: "6h", valuesRefresh: "build",
    features: { openFile: false, events: false, logs: false, mcp: false },
    host: { savePreference: (preference) => { window.saved.push(preference); } },
    onNavigate: (fullPath, how) => { window.went.push([fullPath, how.replace]); },
    actions: () => [{ label: "History", onClick: () => {} }],
  });
  return Object.keys(window.handle).sort();
}"""

# What a test can see of a page's leftovers: the listeners the page's own modules (anything under
# /assets/) have on the document and the window now (window.live()), and every EventSource the
# page opened (window.sources). The browser driver's own listeners aren't counted.
TRACK = """(() => {
  const held = new Map();
  for (const target of [document, window]) {
    const add = target.addEventListener.bind(target), remove = target.removeEventListener.bind(target);
    const keyOf = (type, options) => `${target === document ? "document" : "window"} ${type} ${Boolean(typeof options === "object" && options ? options.capture : options)}`;
    target.addEventListener = (type, fn, options) => {
      const key = keyOf(type, options);
      if (String(new Error().stack).includes("/assets/") && !(options && options.once)) {
        if (!held.has(key)) held.set(key, new Set());
        held.get(key).add(fn);
      }
      return add(type, fn, options);
    };
    target.removeEventListener = (type, fn, options) => {
      held.get(keyOf(type, options))?.delete(fn);
      return remove(type, fn, options);
    };
  }
  window.live = () => [...held.values()].reduce((count, set) => count + set.size, 0);
  window.liveKeys = () => [...held].filter(([, set]) => set.size).map(([key, set]) => `${key} x${set.size}`);
  window.sources = [];
  const Real = window.EventSource;
  window.EventSource = class extends Real {
    constructor(...args) {
      super(...args);
      window.sources.push(this);
    }
  };
})()"""


def _host_page(page, site) -> None:
    """A host's own page: empty, with nothing of ml on it until a test mounts the module."""
    page.add_init_script(TRACK)
    page.route("**/host.html", lambda route: route.fulfill(status=200, content_type="text/html", body="<!doctype html><title>A host</title><body></body>"))
    page.goto(f"{site}/host.html")


HOSTED = """() => {
  const root = document.getElementById("host")?.shadowRoot;
  const cards = root ? [...root.querySelectorAll(".card")] : [];
  return cards.length > 0 && cards.every((card) => card.dataset.state && !card.hasAttribute("aria-busy"));
}"""


def test_the_page_mounts_in_a_host(site, opened):
    """2.5.8: the cloud mounts the same module in its own shadow root, owns the address and saves the theme."""
    o = opened()
    page = o.page
    _host_page(page, site)
    before = page.evaluate("window.live()")
    page.evaluate("localStorage.setItem('ml:/api:theme', 'light')")  # ml dev's own pick: a host's page doesn't read it
    keys = page.evaluate(EMBED, [site])
    assert {"navigate", "refresh", "unmount"} <= set(keys)
    page.wait_for_function(HOSTED, timeout=30_000)
    root = "document.getElementById('host').shadowRoot"
    assert page.evaluate(f"{root}.querySelector('.ml').dataset.theme") == "dark"
    assert page.evaluate(f"{root}.querySelector('.ml').dataset.chrome") == "embedded"
    assert page.evaluate(f"{root}.querySelector('.brand')") is None and page.evaluate(f"{root}.querySelector('header')") is None
    assert page.locator("#host .actions").inner_text() == "History"  # the host's button; no Open the file
    assert page.locator("#host").get_by_role("group", name="Grain").locator("[aria-pressed=true]").inner_text() == "Week"
    # links live under basePath
    assert page.locator("#host .top nav a", has_text="Metrics").get_attribute("href") == "/acme/production/metrics"
    # a pick goes to the host's router, with the whole path; the host answers with navigate()
    page.locator("#host").get_by_role("button", name="Month").click()
    page.wait_for_function(HOSTED)
    assert page.evaluate("window.went") == [["/acme/production/dashboards/growth?grain=month", False]]
    assert page.evaluate("location.search") == "?grain=week"  # the page left the address to the host
    page.evaluate("window.handle.navigate('/acme/production/dashboards/growth?grain=month')")  # already on screen: nothing to do
    page.evaluate("window.handle.navigate('/acme/production/dashboards/growth?dates=last_10_weeks')")
    page.wait_for_function("() => document.getElementById('host').shadowRoot.querySelector('.date-trigger')?.textContent.includes('Last 10 weeks')")
    page.wait_for_function(HOSTED)
    assert page.locator("#host").get_by_role("group", name="Grain").locator("[aria-pressed=true]").inner_text() == "Day"
    assert page.evaluate("window.went.length") == 1
    # refresh() runs every block again, skipping kept results like the Refresh button, and keeps the view
    posted: list = []
    page.on("request", lambda r: posted.append(r.post_data_json) if "/blocks/" in r.url else None)
    blocks = page.locator("#host .card").count()
    page.evaluate("window.handle.refresh()")
    until(page, lambda: len(posted) >= blocks)  # the refresh has started: every block was asked again
    page.wait_for_function(HOSTED)
    assert len(posted) == blocks and all(body == {"dates": "last_10_weeks", "refresh": True} for body in posted), posted
    assert "Last 10 weeks" in page.locator("#host .date-trigger").inner_text()
    assert page.evaluate("window.went.length") == 1 and page.evaluate("window.handle.ready()")["blocks"] == blocks
    # the theme is saved through the host, not in this browser
    page.locator("#host").get_by_role("button", name="Theme: Dark").click()
    page.locator("#host").get_by_role("option", name="Light").click()
    assert page.evaluate("window.saved") == [{"theme": "light"}]
    assert page.evaluate("localStorage.getItem('ml:/api:theme')") == "light"
    assert page.evaluate(f"{root}.querySelector('.ml').dataset.theme") == "light"
    # a failed block offers Copy error details, since this host keeps its logs
    page.route("**/api/dashboards/growth/blocks/5", lambda route: route.fulfill(status=500, json={"error": "Broken.", "code": "internal", "requestId": "r-1"}))
    page.evaluate("window.handle.refresh()")
    page.locator("#host .card[data-state=error]").wait_for()
    assert page.locator("#host .card[data-state=error]").get_by_role("button", name="Copy error details").count() == 1
    assert page.locator("#host").get_by_role("button", name="Download logs").count() == 0
    page.wait_for_function(HOSTED)
    # unmount leaves nothing behind: no element, no listener on the document or the window (an open
    # popover has one), no chart, and nobody left waiting on ready()
    page.locator("#host .date-trigger").click()
    assert page.evaluate("window.live()") > before
    charts = page.evaluate("""async () => {
        const echarts = await import("/assets/vendor/echarts.esm.min.js");
        window.charted = [...document.getElementById("host").shadowRoot.querySelectorAll("*")].filter((node) => echarts.getInstanceByDom(node));
        return window.charted.length;
    }""")
    assert charts >= 1
    # (a refresh is under way and someone waits on ready() when the page is unmounted)
    page.evaluate("window.handle.refresh(); window.waited = null; window.handle.ready().then((found) => { window.waited = found; }); window.handle.unmount()")
    assert page.evaluate(f"{root}.childElementCount") == 0
    assert page.evaluate("window.live()") == before, page.evaluate("window.liveKeys()")
    assert page.evaluate("""async () => {
        const echarts = await import("/assets/vendor/echarts.esm.min.js");
        return window.charted.filter((node) => echarts.getInstanceByDom(node)).length;
    }""") == 0
    gone = {"blocks": 0, "errors": 0, "unmounted": True}
    assert page.evaluate("window.waited") == gone and page.evaluate("window.handle.ready()") == gone
    assert page.evaluate("document.documentElement.hasAttribute('data-ml-theme')") is False  # an embedded page never set it
    assert [e for e in o.errors if "500" not in e] == []


def test_unmount_closes_the_event_stream_and_gives_the_document_back(site, opened):
    """ml dev's own chrome: the page listens to /events and themes the document around it. unmount() ends both."""
    o = opened()
    page = o.page
    _host_page(page, site)
    before = page.evaluate("window.live()")
    page.evaluate("""async () => {
        const { mount } = await import("/assets/ml.js");
        const host = document.createElement("div");
        host.id = "host";
        document.body.append(host);
        history.replaceState(null, "", "/dashboards/channels");
        window.handle = mount(host, { apiBase: "/api", basePath: "", chrome: "full" });
        await window.handle.ready();
    }""")
    page.wait_for_function("() => window.sources.length === 1 && window.sources[0].readyState === 1")
    assert page.evaluate("window.sources[0].url").endswith("/api/events")
    assert page.evaluate("document.documentElement.getAttribute('data-ml-theme')") == "system"
    assert page.evaluate("window.live()") > before
    page.evaluate("window.handle.unmount()")
    assert page.evaluate("window.sources[0].readyState") == 2  # closed
    assert page.evaluate("document.documentElement.hasAttribute('data-ml-theme')") is False
    assert page.evaluate("document.getElementById('host').shadowRoot.childElementCount") == 0
    assert page.evaluate("window.live()") == before, page.evaluate("window.liveKeys()")
    assert o.errors == []


def test_before_the_first_build_the_page_says_what_the_server_says(site, opened):
    o = opened()
    page = o.page

    def unbuilt(body):
        body.update(built=False, builtAt=None, source={**body["source"], "at": None})
    _edit(page, "**/api/project", unbuilt)
    said = {"error": "Not built yet. Run ml build --target prod.", "code": "not_built", "requestId": "r-1"}
    page.route("**/api/dashboards", lambda route: route.fulfill(status=409, json=said))
    page.goto(f"{site}/dashboards/growth")
    page.locator(".not-built").wait_for()
    assert page.locator(".not-built").inner_text() == "Not built yet. Run ml build --target prod. This page updates when it finishes."
    assert page.locator(".side .here-line").inner_text() == "Not built yet"
    assert [e for e in o.errors if "409" not in e] == []


def test_a_prediction_past_its_forecast_says_so_calmly(site, opened):
    o = opened()
    page = o.page

    def ended(body):
        body.update(range={"phrase": None, "label": "No days ahead"}, value=None, compare=None,
                    notes=["Predicted gross adds ends on 1 Jan 2027. Run ml build for more days."])
    _edit(page, "**/api/dashboards/growth/blocks/3", ended)
    o.dashboard(site, "growth")
    card = page.locator(".b-stat").nth(3)
    assert card.get_attribute("data-state") == "drawn" and page.locator(".card[data-state=error]").count() == 0
    assert card.locator(".stat-value").inner_text() == "–"
    assert "No days ahead" in card.locator(".stat-foot").inner_text() and "All dates" not in card.inner_text()
    assert card.locator(".block-note").inner_text() == "Predicted gross adds ends on 1 Jan 2027. Run ml build for more days."
    assert o.errors == []


def test_the_metrics_list_pages_with_the_servers_cursor(site, opened):
    """GET /metrics answers `total` and `nextCursor` for long catalogs: the list says N of total and loads more."""
    o = opened()
    page = o.page
    _own_list(page)

    def paged(route):
        second = "cursor=two" in route.request.url
        response = route.fetch(url=route.request.url.split("?")[0])  # the test's cursor isn't one of the server's
        body = response.json()
        every = body["metrics"]
        body.update(metrics=every[2:4] if second else every[:2], total=len(every), nextCursor=None if second else "two")
        route.fulfill(response=response, json=body)
    page.route("**/api/metrics*", paged)
    page.goto(f"{site}/metrics")
    page.locator(".metric-link").first.wait_for()
    total = page.evaluate("fetch('/api/metrics').then((r) => r.json()).then((b) => b.total)")
    assert page.locator(".metrics-table tbody tr").count() == 2
    assert page.locator(".head .description").inner_text() == f"Showing 2 of {total} metrics."
    page.get_by_role("button", name="Show more").click()
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelectorAll('.metrics-table tbody tr').length === 4")
    assert any(url.endswith("/api/metrics?cursor=two") for url in o.requests)
    assert page.locator(".head .description").inner_text() == f"Showing 4 of {total} metrics."
    assert page.get_by_role("button", name="Show more").count() == 0
    assert o.errors == []


# ---- the seams other modules use (Part 11, 11.6.5; Part 12, 12.5.2) ---------------------------------

# A plug-in as a track writes one: a module plugins.js imports, which imports the register
# functions from ml.js and calls them when it is loaded. Everything it is handed goes to window.seen.
PLUGIN = """
import {
  registerBlock, registerCell, registerDashboardBody, registerExplorerControl, registerFilterControl, registerMetricAction,
  registerMetricSection, registerOverlay, registerPage, registerSqlTab, registerUrlParam,
} from "./ml.js";

const seen = (window.seen = { overlay: [], cell: [], filter: [], read: [], write: [], request: [], pages: [], section: [], action: [], body: [], explorer: [], tab: [], block: [] });
const text = (tag, className, words) => {
  const node = document.createElement(tag);
  node.className = className;
  node.textContent = words;
  return node;
};
const kind = (value) => (value === null ? "null" : typeof value); // typeof null is "object"
const hostOf = (ctx) => ({ propose: kind(ctx.propose), writes: ctx.writes, apply: kind(ctx.host.applyOverride), remove: kind(ctx.host.removeOverride), saved: kind(ctx.host.onSaved) });

registerOverlay("first", (option, payload, ctx) => {
  seen.overlay.push({ name: "first", block: ctx.block.type, rows: payload.rows.length, series: option.series.length, width: ctx.width, theme: ctx.theme.name, categories: ctx.categories.length });
  option.series.push({ id: "overlay-first", name: "overlay-first", type: "line", data: payload.rows.map(() => 1), silent: true, symbol: "none" });
});
registerOverlay("second", (option) => {
  seen.overlay.push({ name: "second", sawFirst: option.series.some((s) => s.id === "overlay-first") });
});
registerCell("change", (value, ctx) => {
  seen.cell.push({ value, key: ctx.column.key, total: ctx.total, row: ctx.row.brand__name ?? null, block: ctx.block.type });
  return text("b", "test-cell", `moved ${value}`);
});
registerFilterControl("number", (ctx, { filter, page, change }) => {
  seen.filter.push({ dimension: filter.dimension, api: typeof ctx.api.get, extra: JSON.stringify(page.state.extra) });
  const button = text("button", "test-number", `${filter.label}: ${(page.state.extra["m."] || {})[filter.dimension] || "any"}`);
  button.type = "button";
  button.addEventListener("click", () => change({ extra: { "m.": { [filter.dimension]: "gt5" } } }));
  return button;
});
registerUrlParam("m.", (entries, info) => {
  seen.read.push({ entries, title: info.title });
  return Object.fromEntries(entries.map(([key, value]) => [key.slice(2), value]));
}, (value, info) => {
  seen.write.push({ value, title: info.title });
  return Object.entries(value).map(([key, each]) => [`m.${key}`, each]);
}, { request: (value, body) => { seen.request.push({ value, keys: Object.keys(body) }); } });
registerPage({ path: "/jobs", title: "Jobs", nav: true, action: "view", feature: "jobs", render: (main, ctx) => {
  seen.pages.push({ path: "/jobs", rest: ctx.rest, features: Boolean(ctx.features.jobs), api: typeof ctx.api.get, ...hostOf(ctx) });
  main.replaceChildren(text("h1", "test-page", "Jobs page"));
} });
registerPage({ path: "/glossary", title: "Glossary", nav: { parent: "/metrics", label: "Glossary" }, action: "explore", render: (main, ctx) => {
  seen.pages.push({ path: "/glossary", rest: ctx.rest });
  main.replaceChildren(text("h1", "test-page", "Glossary page"));
} });
registerPage({ path: "/later", title: "Later", nav: true, feature: "later", render: (main) => main.replaceChildren(text("h1", "test-page", "Later page")) });
registerPage({ path: "/editor", title: "Editor", nav: true, action: "save_dashboard", render: (main) => main.replaceChildren(text("h1", "test-page", "Editor page")) });
registerMetricSection("backtest", (metric, ctx) => {
  seen.section.push({ metric: metric.name, ...hostOf(ctx) });
  return text("section", "card test-section", `Backtest of ${metric.label}`);
});
registerMetricAction({ label: "Display…", action: "explore", onClick: (metric, ctx) => { seen.action.push({ metric: metric.name, api: typeof ctx.api.get }); } });
registerDashboardBody("react", (body, page) => {
  seen.body.push({ kind: page.info.kind, name: page.info.name, tag: body.className });
  body.append(text("p", "test-body", "A React dashboard"));
});
registerExplorerControl("advanced", (ctx, { metric, state, request, setRequest }) => {
  seen.explorer.push({ metric: metric.name, grain: state.grain, request: request() });
  const button = text("button", "test-advanced", "Advanced");
  button.type = "button";
  button.addEventListener("click", () => setRequest({ limit: 7 }));
  return button;
});
registerSqlTab("Plan", (query, view) => {
  seen.tab.push({ purpose: query.purpose, sql: typeof query.sql, features: typeof view.features });
  return text("p", "test-plan", `Plan for ${query.purpose}`);
});
registerBlock("gauge", (card, block, data, page, slots) => {
  seen.block.push({ type: block.type, rows: data.rows.length, label: page.metricLabel(block.metrics[0]), slots: Object.keys(slots).sort() });
  card.append(text("div", "test-gauge", `Gauge of ${data.rows.length} rows`));
}, { exportRows: (block, data) => ({ headers: ["Group", "Value"], rows: data.rows.map((row) => [row[data.by], row[block.metrics[0]]]) }) });
"""


def _with_plugin(page) -> None:
    """Serves the plug-in the way F0-seams-11's plugins.js does: ml.js imports plugins.js first,
    which imports the plug-in, which imports ml.js back for the register functions."""
    def entry(route):
        response = route.fetch()
        route.fulfill(response=response, body='import "./plugins.js";\n' + response.text())
    script = {"status": 200, "content_type": "text/javascript"}
    page.route("**/assets/ml.js", entry)
    page.route("**/assets/plugins.js", lambda route: route.fulfill(body='import "./test-plugin.js";\n', **script))
    page.route("**/assets/test-plugin.js", lambda route: route.fulfill(body=PLUGIN, **script))
    # ml dev answers its own pages' paths with index.html; a track's server module adds its page's
    # path the same way (its routes(ctx)). Here the test does, for the plug-in's pages.
    home = lambda route: route.fulfill(response=route.fetch(url=route.request.url.split("/", 3)[0] + "//" + route.request.url.split("/", 3)[2] + "/"))  # noqa: E731
    for path in ("jobs", "jobs/*", "models", "later", "editor"):
        page.route(f"**/{path}", home)


def test_a_plug_in_registers_each_seam_and_sees_it_called(site, opened):
    o = opened()
    page = o.page
    _with_plugin(page)
    posted: list[dict] = []
    page.on("request", lambda r: posted.append(r.post_data_json) if r.url.endswith("/api/explore") else None)

    def project(body):
        body["features"].update(jobs=True)

    def growth(body):
        body["filters"].append({"dimension": "spend", "label": "Spend", "kind": "number"})
        body["blocks"][6]["type"] = "gauge"  # the bar, drawn by the plug-in's block type

    def table(body):
        body["columns"].append({"key": "delta", "kind": "change", "label": "Change"})
        for row in body["rows"]:
            row["delta"] = 3
        body["totals"]["delta"] = 9

    _edit(page, "**/api/project", project)
    _edit(page, "**/api/dashboards/growth", growth)
    _edit(page, "**/api/dashboards/growth/blocks/5", table)
    _edit(page, "**/api/dashboards/channels", lambda body: body.update(kind="react"))
    o.dashboard(site, "growth?m.spend=gt9&w=abc")
    seen = lambda: page.evaluate("window.seen")  # noqa: E731

    # overlays: each chart, in registration order, with the option, the payload and the context
    found = seen()["overlay"]
    assert found[0]["name"] == "first" and found[0]["block"] == "line" and found[0]["rows"] == 90 == found[0]["categories"]
    assert found[0]["series"] >= 1 and found[0]["width"] > 600 and found[0]["theme"] == "light"
    assert found[1] == {"name": "second", "sawFirst": True}
    # cells: a column kind the page doesn't know, in every row and in the Total row
    cells = seen()["cell"]
    assert {"value": 3, "key": "delta", "total": False, "row": "Ember", "block": "table"} in cells
    assert {"value": 9, "key": "delta", "total": True, "row": None, "block": "table"} in cells
    assert page.locator(".b-table tbody .test-cell").count() == 5
    assert page.locator(".b-table tfoot .test-cell").inner_text() == "moved 9"
    # a filter control and its part of the link: read from the link, written back, added to each request
    assert seen()["read"] == [{"entries": [["m.spend", "gt9"]], "title": "Growth overview"}]
    assert seen()["filter"][0] == {"dimension": "spend", "api": "function", "extra": '{"m.":{"spend":"gt9"}}'}
    assert query(page) == "?m.spend=gt9&w=abc"  # w belongs to nobody: it stays as it came
    assert seen()["request"][0] == {"value": {"spend": "gt9"}, "keys": []}
    assert page.locator(".test-number").inner_text() == "Spend: gt9"
    page.locator(".test-number").click()
    settle(page)
    assert query(page) == "?m.spend=gt5&w=abc" and page.locator(".test-number").inner_text() == "Spend: gt5"
    assert seen()["write"][-1] == {"value": {"spend": "gt5"}, "title": "Growth overview"}
    page.go_back()
    settle(page)
    assert page.locator(".test-number").inner_text() == "Spend: gt9"
    # a block type, with its rows for Download CSV
    assert seen()["block"][0]["type"] == "gauge" and seen()["block"][0]["rows"] == 5 and seen()["block"][0]["label"] == "Gross adds"
    assert {"chips", "aside", "onDispose", "theme", "chart", "filterBy"} <= set(seen()["block"][0]["slots"])
    gauge = page.locator(".b-gauge")
    assert gauge.locator(".test-gauge").inner_text() == "Gauge of 5 rows"
    gauge.locator(".block-menu-button").click()
    assert gauge.get_by_role("menuitem").all_inner_texts() == ["Full screen", "Download CSV", "Show SQL", "About this block", "Refresh this block"]
    with page.expect_download() as got:
        gauge.get_by_role("menuitem", name="Download CSV").click()
    rows = list(csv.reader(io.StringIO(Path(got.value.path()).read_text(encoding="utf-8-sig"), newline="")))
    assert rows[0] == ["Group", "Value"] and rows[1][0] == "Social" and len(rows) == 6
    # a tab in Show SQL, after SQL and Request
    table_card = page.locator(".b-table")
    table_card.locator(".block-menu-button").click()
    table_card.get_by_role("menuitem", name="Show SQL").click()
    table_card.locator(".sql-code").wait_for()
    assert table_card.get_by_role("tab").all_inner_texts() == ["SQL", "Request", "Plan"]
    table_card.get_by_role("tab", name="Plan").click()
    assert table_card.locator(".test-plan").inner_text() == "Plan for rows"
    assert seen()["tab"][0] == {"purpose": "rows", "sql": "string", "features": "object"}

    # pages: the page at /jobs is the sidebar's Runs (its feature is on); Editor gets an item of its own;
    # Later (its feature is off) isn't there. (Its page was /exports, feature exports, until the template's
    # build had an export and turned that feature on.)
    nav = page.locator(".side")
    links = nav.locator(".side-nav > ul > li > a, .side-nav .nav-row > a, .side-foot a").all_inner_texts()  # not the dashboards under Dashboards
    assert links[:2] == ["Dashboards", "Metrics"] and links[-3:] == ["Runs", "Editor", "Connect AI"] and "Later" not in links
    nav.get_by_role("link", name="Runs").click()
    page.locator(".test-page").wait_for()
    assert page.locator(".test-page").inner_text() == "Jobs page" and page.url.endswith("/jobs")
    assert nav.get_by_role("link", name="Runs").get_attribute("aria-current") == "page"
    # ml dev has no proposals: a page may write files, because features.openFile is on
    assert seen()["pages"][-1] == {"path": "/jobs", "rest": "", "features": True, "api": "function",
                                   "propose": "null", "writes": "file", "apply": "null", "remove": "null", "saved": "null"}
    page.goto(f"{site}/jobs/run-7")  # a path under the page's own
    page.locator(".test-page").wait_for()
    assert page.evaluate("window.seen.pages.at(-1).rest") == "/run-7"
    page.goto(f"{site}/later")
    page.get_by_text("Nothing here. Pick a page from the menu.").wait_for()
    # a page with a parent is a tab of it
    page.goto(f"{site}/metrics")
    page.locator(".metric-link").first.wait_for()
    tabs = page.get_by_role("navigation", name="Sections")
    assert tabs.get_by_role("link").all_inner_texts() == ["Metrics", "Glossary"]
    assert tabs.get_by_role("link", name="Metrics").get_attribute("aria-current") == "page"
    tabs.get_by_role("link", name="Glossary").click()
    page.locator(".test-page", has_text="Glossary page").wait_for()
    assert page.url.endswith("/glossary")
    assert tabs.get_by_role("link", name="Glossary").get_attribute("aria-current") == "page"
    assert nav.get_by_role("link", name="Metrics").get_attribute("aria-current") == "page"  # its parent stays lit
    page.goto(f"{site}/jobs")
    page.locator(".test-page").wait_for()
    assert page.get_by_role("navigation", name="Sections").is_hidden()

    # the Metrics page: an action in a row's menu and on the metric's page, a section, an explorer control
    page.goto(f"{site}/metrics")
    page.locator(".metric-link").first.wait_for()
    page.get_by_role("button", name="Actions: CPA").click()
    page.get_by_role("menuitem", name="Display…").click()
    assert page.evaluate("window.seen.action") == [{"metric": "cpa", "api": "function"}]
    page.goto(f"{site}/metrics/cpa")
    page.locator(".explore-result canvas").wait_for()
    assert _developers(page).locator(".test-section").inner_text() == "Backtest of CPA"  # other modules' sections are in Where it's defined
    assert page.evaluate("window.seen.section[0]") == {"metric": "cpa", "propose": "null", "writes": "file", "apply": "null", "remove": "null", "saved": "null"}
    page.locator(".head .actions").get_by_role("button", name="Display…").click()
    assert page.evaluate("window.seen.action") == [{"metric": "cpa", "api": "function"}]
    # a control another module adds to the explorer waits behind the card's menu, which opens it
    assert page.evaluate("window.seen.explorer") == [] and page.locator(".test-advanced").count() == 0
    _more(page, "Add conditions")
    assert page.evaluate("window.seen.explorer[0]") == {"metric": "cpa", "grain": None, "request": {}}
    assert page.locator(".test-advanced").count() == 1
    page.wait_for_function("() => !document.getElementById('ml').shadowRoot.querySelector('.explore-result.stale')")
    assert posted[-1]["limit"] == 7 and posted[0]["limit"] == 500

    # a dashboard whose kind isn't blocks: its title, then the body another module draws
    page.goto(f"{site}/dashboards/channels")
    page.locator(".test-body").wait_for()
    assert page.locator("h1").inner_text() == "Channels and brands" and page.locator(".dashboard-body").get_attribute("data-kind") == "react"
    assert page.locator(".card").count() == 0 and page.locator(".controls").count() == 0
    assert page.evaluate("window.seen.body") == [{"kind": "react", "name": "channels", "tag": "dashboard-body"}]
    assert o.errors == [] and o.dialogs == []


HOSTED_PAGE = """async ([path, can]) => {
  const { mount } = await import("/assets/ml.js");
  document.body.replaceChildren();
  const host = document.createElement("div");
  host.id = "host";
  document.body.append(host);
  window.proposed = [];
  history.replaceState(null, "", path);
  window.handle = mount(host, {
    apiBase: "/api", basePath: "/acme/production", chrome: "embedded",
    features: { openFile: false, events: false, logs: false, mcp: false, jobs: true, explore: true },
    can,
    propose: async (change) => { window.proposed.push(change); return { url: "https://example.test/pr/1", number: 1 }; },
    applyOverride: async () => ({}), removeOverride: async () => ({}), onSaved: () => {},
  });
  await window.handle.ready();
  return window.seen;
}"""


def test_a_host_hands_propose_and_overrides_to_registered_pages(site, opened):
    """2.5.8 and 12.3.2: with a host's propose, a page proposes instead of writing files; applyOverride
    and removeOverride reach pages and sections through ctx.host; a role's `can` hides what it may not use."""
    o = opened()
    page = o.page
    _with_plugin(page)
    page.goto(f"{site}/assets/index.html")
    seen = page.evaluate(HOSTED_PAGE, ["/acme/production/jobs", {"save_dashboard": False}])
    assert seen["pages"][-1] == {"path": "/jobs", "rest": "", "features": True, "api": "function",
                                 "propose": "function", "writes": "propose", "apply": "function", "remove": "function", "saved": "function"}
    # Explore is in the nav when features.explore is on; Editor needs save_dashboard, which this role lacks
    assert [link for link in page.locator("#host .top nav a").all_inner_texts() if link != "Dashboards"] == [
        "Metrics", "Explore", "Jobs"]  # Dashboards: a link up to 6 dashboards, a menu past 6
    assert page.locator("#host .top nav a", has_text="Explore").get_attribute("href") == "/acme/production/explore"
    page.evaluate("window.handle.navigate('/acme/production/editor')")
    page.locator("#host").get_by_text("Nothing here. Pick a dashboard above.").wait_for()
    page.evaluate("window.handle.navigate('/acme/production/explore')")
    page.locator("#host").get_by_text("Explore isn't built yet in this version of ml.").wait_for()
    page.evaluate("window.handle.navigate('/acme/production/metrics/cpa')")
    page.locator("#host .fold[data-fold=developers] .fold-head").click()  # where other modules' sections are
    page.locator("#host .test-section").wait_for()
    assert page.evaluate("window.seen.section.at(-1)") == {"metric": "cpa", "propose": "function", "writes": "propose", "apply": "function", "remove": "function", "saved": "function"}
    # a viewer (no explore) has no Models tab and no Display… action
    page.evaluate("window.handle.unmount()")
    page.evaluate(HOSTED_PAGE, ["/acme/production/metrics", {"explore": False}])
    page.locator("#host .metric-link").first.wait_for()
    assert page.locator("#host").get_by_role("navigation", name="Sections").is_hidden()
    assert page.locator("#host").get_by_role("button", name="Actions: CPA").count() == 0
    assert o.errors == [] and o.dialogs == []


# Part 11's D25 and Part 12's NEW-5 (pd5-seams): another module may draw the Metrics list and add
# badges beside a metric's title. A broken badge is left out and says so in the console.
LIST_PLUGIN = """
import { registerMetricBadge, registerMetricsList } from "./ml.js";

registerMetricsList((main, view) => {
  const list = document.createElement("p");
  list.className = "test-list";
  list.textContent = `A module's list, from ${view.settings.apiBase}`;
  main.replaceChildren(list);
});
registerMetricBadge("certified", (metric) => {
  const badge = document.createElement("span");
  badge.className = "test-badge";
  badge.textContent = `Certified ${metric.name}`;
  return badge;
});
registerMetricBadge("broken", () => { throw new Error("a broken badge"); });
"""


def test_the_metrics_list_and_a_metrics_title_are_the_pages_own_until_a_module_registers(site, opened):
    script = {"status": 200, "content_type": "text/javascript"}
    o = opened()
    page = o.page
    page.route("**/assets/plugins.js", lambda route: route.fulfill(body="export {};\n", **script))  # nothing registered
    page.goto(f"{site}/metrics")
    page.locator(".metric-link").first.wait_for()
    total = page.evaluate("fetch('/api/metrics').then((r) => r.json()).then((b) => b.metrics.length)")
    assert page.locator(".metrics-table tbody tr").count() == total and page.locator(".test-list").count() == 0
    page.goto(f"{site}/metrics/gross_adds")
    page.locator(".explore-area").wait_for()
    assert page.locator("h1").first.evaluate("(h1) => [...h1.children].map((child) => child.className)") == ["metric-title"]
    assert o.errors == []

    o = opened()
    page = o.page
    page.route("**/assets/plugins.js", lambda route: route.fulfill(body='import "./test-list.js";\n', **script))
    page.route("**/assets/test-list.js", lambda route: route.fulfill(body=LIST_PLUGIN, **script))
    page.goto(f"{site}/metrics")
    page.locator(".test-list").wait_for()
    assert page.locator(".test-list").inner_text() == "A module's list, from /api"
    assert page.locator(".metrics-table").count() == 0  # the page's own list isn't drawn
    page.goto(f"{site}/metrics/gross_adds")
    page.locator(".explore-area").wait_for()
    title = page.locator("h1").first
    assert title.evaluate("(h1) => [...h1.children].map((child) => child.className)") == ["metric-title", "test-badge"]
    assert title.locator(".test-badge").inner_text() == "Certified gross_adds"
    assert any("a broken badge" in error for error in o.errors)  # left out, and said in the console
    assert [error for error in o.errors if "a broken badge" not in error] == []


# ---- the block menu, downloads, full screen, About (Part 12, 12.2.9 and 12.2.10) -----------------------


def _focused(page) -> str:
    return page.evaluate("""() => {
        const node = document.getElementById("ml").shadowRoot.activeElement;
        return node ? (node.getAttribute("aria-label") || node.textContent.trim()) : "";
    }""")


def test_the_block_menu_opens_with_the_keyboard_and_the_mouse(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    chart = page.locator(".b-line")
    button = chart.get_by_role("button", name="Block menu: Gross adds, actual and predicted")
    assert button.get_attribute("aria-haspopup") == "menu" and button.get_attribute("aria-expanded") == "false"
    size = button.bounding_box()
    assert size["width"] >= 44 and size["height"] >= 44
    # the mouse: a click opens it, a press outside closes it
    button.click()
    menu = chart.get_by_role("menu")
    assert menu.get_by_role("menuitem").all_inner_texts() == ["Full screen", "Download CSV", "Download PNG", "Show SQL", "About this block", "Refresh this block"]
    assert menu.get_by_role("separator").count() == 2 and button.get_attribute("aria-expanded") == "true"
    assert all(item["height"] >= 44 for item in [menu.get_by_role("menuitem").nth(i).bounding_box() for i in range(6)])
    page.mouse.click(5, 300)
    assert chart.get_by_role("menu").count() == 0
    # the keyboard: Enter opens on the first item; the arrows, Home and End move; Escape gives the focus back
    button.focus()
    page.keyboard.press("Enter")
    assert _focused(page) == "Full screen"
    page.keyboard.press("ArrowDown")
    assert _focused(page) == "Download CSV"
    page.keyboard.press("End")
    assert _focused(page) == "Refresh this block"
    page.keyboard.press("ArrowDown")
    assert _focused(page) == "Full screen"  # round again
    page.keyboard.press("ArrowUp")
    page.keyboard.press("Home")
    assert _focused(page) == "Full screen"
    page.keyboard.press("Escape")
    assert chart.get_by_role("menu").count() == 0 and _focused(page) == "Block menu: Gross adds, actual and predicted"
    page.keyboard.press("ArrowDown")  # the down arrow opens it too
    assert chart.get_by_role("menu").count() == 1 and _focused(page) == "Full screen"
    page.keyboard.press("Escape")
    # each kind of block has what fits it: a table and a stat have no picture; a footnote has no menu
    def items(card):
        card.locator(".block-menu-button").click()
        found = card.get_by_role("menuitem").all_inner_texts()
        page.keyboard.press("Escape")
        return found
    assert items(page.locator(".b-table")) == ["Full screen", "Download CSV", "Show SQL", "About this block", "Refresh this block"]
    assert items(page.locator(".b-stat").first) == ["Full screen", "Download CSV", "Show SQL", "About this block", "Refresh this block"]
    assert items(page.locator(".b-bar")) == ["Full screen", "Download CSV", "Download PNG", "Show SQL", "About this block", "Refresh this block"]
    assert page.locator(".b-footnote .block-menu-button").count() == 0
    assert page.locator(".block-menu-button").count() == 7
    # Refresh this block runs that block again, and only that one, skipping any kept result
    posted: list[tuple[str, dict]] = []
    page.on("request", lambda r: posted.append((r.url.rsplit("/", 1)[-1], r.post_data_json)) if "/blocks/" in r.url and r.method == "POST" else None)
    chart.locator(".block-menu-button").click()
    chart.get_by_role("menuitem", name="Refresh this block").click()
    settle(page)
    assert posted == [("4", {"refresh": True})]
    # with features.sql off (a viewer in the cloud) there is no Show SQL, and the downloads stay
    o2 = opened()
    _edit(o2.page, "**/api/project", lambda body: body["features"].update(sql=False))
    page2 = o2.dashboard(site, "growth")
    page2.locator(".b-line .block-menu-button").click()
    assert page2.locator(".b-line").get_by_role("menuitem").all_inner_texts() == ["Full screen", "Download CSV", "Download PNG", "About this block", "Refresh this block"]
    # a phone: the menu fits the screen
    o3 = opened(width=390, height=844)
    page3 = o3.dashboard(site, "growth")
    page3.locator(".b-line .block-menu-button").click()
    box = page3.locator(".b-line").get_by_role("menu").bounding_box()
    assert box["x"] >= 0 and box["x"] + box["width"] <= 390
    assert page3.evaluate("document.documentElement.scrollWidth") <= 390 and page3.evaluate(SHORT) == []
    assert o.errors == [] and o2.errors == [] and o3.errors == []


def _download_csv(page, card) -> tuple[str, bytes]:
    card.locator(".block-menu-button").click()
    with page.expect_download() as got:
        card.get_by_role("menuitem", name="Download CSV").click()
    return got.value.suggested_filename, Path(got.value.path()).read_bytes()


def _rows(data: bytes) -> list[list[str]]:
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig"), newline="")))


def test_download_csv_saves_the_rows_the_block_shows(site, opened):
    o = opened()
    page = o.page
    comma = 'Au"ro,ra'
    formula = '=HYPERLINK("http://x")'

    def table(body):
        body["rows"][0]["brand__name"] = comma  # a comma and a quote: still one cell
        body["rows"][1]["brand__name"] = formula  # a spreadsheet would run it
        body["rows"][2]["gross_adds"] = -5  # a number: never touched
        body["rows"][3]["brand__name"] = "-Bolt"
    _edit(page, "**/api/dashboards/growth/blocks/5", table)
    o.dashboard(site, AHEAD)
    api = page.evaluate("fetch('/api/dashboards/growth/blocks/5', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({dates: 'last_90_days_and_next_14_days'})}).then((r) => r.json())")

    name, data = _download_csv(page, page.locator(".b-table"))
    assert name == "growth-by-brand-2026-09-20_2026-12-18.csv"
    assert data.startswith(b"\xef\xbb\xbf") and data.endswith(b"\r\n") and b"\n" not in data.replace(b"\r\n", b"")  # the mark, and CRLF only
    rows = _rows(data)
    assert rows[0] == ["Brand", "Gross adds", "Spend", "CPA", "Next 14 days"]  # the labels on screen, without the sparkline
    assert len(rows) == 1 + 5 + 1 and all(len(row) == 5 for row in rows)
    assert rows[1][0] == comma  # one cell
    assert rows[2][0] == "'" + formula and rows[4][0] == "'-Bolt"  # text that looks like a formula is defused
    assert rows[3][1] == "-5"  # and a number isn't
    for shown, sent in zip(rows[1:6], api["rows"]):  # numbers as the API sent them: unformatted, at full precision
        assert shown[2:] == [str(sent["spend"]), repr(sent["cpa"]), repr(sent["predicted_gross_adds"])]
    totals = api["totals"]
    assert rows[6] == ["Total", str(totals["gross_adds"]), str(totals["spend"]), repr(totals["cpa"]), repr(totals["predicted_gross_adds"])]

    # a chart over time: Period, then one column per series; a predicted series says so
    name, data = _download_csv(page, page.locator(".b-line"))
    assert name == "growth-gross-adds-actual-and-predicted-2026-09-20_2026-12-18.csv"  # the title's slug, at most 40 characters
    rows = _rows(data)
    assert rows[0] == ["Period", "Gross adds", "Predicted gross adds (predicted)"]
    assert rows[1][0] == "2026-09-20" and rows[1][2] == "" and rows[-1][0] == "2027-01-01" and rows[-1][1] == "" and len(rows) == 105
    # a stat: the value, its dates and what it is compared with
    name, data = _download_csv(page, page.locator(".b-stat").first)
    rows = _rows(data)
    assert name == "growth-gross-adds-2026-09-20_2026-12-18.csv"
    assert rows[0] == ["Metric", "Value", "From", "To", "Compared value", "Change"]
    assert rows[1][:4] == ["Gross adds", str(round(_served_value(page))), "2026-09-20", "2026-12-18"] and 0 < abs(float(rows[1][5])) < 0.05
    # a bar: the by label, the metric, the sublabel's metric. Headers are labels: the description's
    # `metrics` doesn't list the sublabel's metric yet, so the page asks the metric's own page for it
    label = page.evaluate("fetch('/api/metrics/channel_count').then((r) => r.json()).then((m) => m.label)")
    assert label and label != "channel_count"
    shown = page.locator(".b-bar .bar-row").first.locator(".bar-value").inner_text().replace(",", "")
    rows = _rows(_download_csv(page, page.locator(".b-bar"))[1])
    assert rows[0] == ["Channel group", "Gross adds", label] and rows[1] == ["Social", shown, "3"]
    # a table's file follows the header a person clicked: the rows the block shows, in its order
    table_card = page.locator(".b-table")
    table_card.get_by_role("button", name="Spend").click()  # largest first
    table_card.get_by_role("button", name="Spend").click()  # then smallest first
    shown = table_card.locator("tbody tr th").all_inner_texts()
    assert shown != [row["brand__name"] for row in api["rows"]]  # the clicks changed the order
    rows = _rows(_download_csv(page, table_card)[1])
    assert [row[0].lstrip("'") for row in rows[1:6]] == shown and rows[6][0] == "Total"
    assert [float(row[2]) for row in rows[1:6]] == sorted(float(row["spend"]) for row in api["rows"])

    # a week grain: partial weeks say how many days they hold; a split names the metric and the value
    o.dashboard(site, "page_options")
    rows = _rows(_download_csv(page, page.locator(".card", has=page.locator("h2", has_text="Columns side by side")))[1])
    assert rows[0][:2] == ["Period", "Partial"]  # then the series, in the chart's order
    assert sorted(rows[0][2:]) == ["Gross adds · Aurora", "Gross adds · Bolt", "Gross adds · Comet", "Gross adds · Delta", "Gross adds · Ember"]
    assert rows[-1][:2] == ["2026-12-14", "5 of 7 days"] and rows[1][1] == ""
    assert o.errors == []


def test_a_cut_block_says_so_in_its_csv(site, opened):
    o = opened()
    _edit(o.page, "**/api/dashboards/growth/blocks/5", lambda body: body.update(truncated=True, rowCount=5))
    page = o.dashboard(site, "growth")
    name, data = _download_csv(page, page.locator(".b-table"))
    assert name == "growth-by-brand-2026-09-20_2026-12-18-first-5-rows.csv"
    page.locator(".toast", has_text="Only the first 5 rows are in the file.").wait_for()
    assert o.errors == []


def _png_size(data: bytes) -> tuple[int, int]:
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR"
    return int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big")


@pytest.mark.parametrize("scheme", ["light", "dark"])
def test_download_png_saves_a_picture(site, opened, scheme):
    o = opened(scheme=scheme)
    page = o.dashboard(site, "growth")
    chart = page.locator(".b-line")
    box = chart.locator(".chart").bounding_box()
    chart.locator(".block-menu-button").click()
    with page.expect_download() as got:
        chart.get_by_role("menuitem", name="Download PNG").click()
    assert got.value.suggested_filename == "growth-gross-adds-actual-and-predicted-2026-09-20_2026-12-18.png"
    data = Path(got.value.path()).read_bytes()
    width, height = _png_size(data)
    # twice the screen's resolution: the chart, a margin, and room for the title, summary, legend and footer
    assert width == 2 * (round(box["width"]) + 48) and height > 2 * (box["height"] + 120)
    # on the theme's card colour, with ink on it (the title is drawn as canvas text)
    found = page.evaluate("""async (bytes) => {
        const image = await createImageBitmap(new Blob([new Uint8Array(bytes)], { type: "image/png" }));
        const canvas = new OffscreenCanvas(image.width, image.height);
        const ctx = canvas.getContext("2d");
        ctx.drawImage(image, 0, 0);
        const corner = [...ctx.getImageData(2, 2, 1, 1).data];
        const title = ctx.getImageData(48, 48, 400, 44).data;  // where the title is
        let inked = 0;
        for (let i = 0; i < title.length; i += 4) if (Math.abs(title[i] - corner[0]) + Math.abs(title[i + 1] - corner[1]) + Math.abs(title[i + 2] - corner[2]) > 200) inked += 1;
        return { corner, inked };
    }""", list(data))
    card = page.evaluate("getComputedStyle(document.getElementById('ml').shadowRoot.querySelector('.ml')).getPropertyValue('--card').trim()")
    assert "#%02x%02x%02x" % tuple(found["corner"][:3]) == card.lower() and found["corner"][3] == 255
    assert found["inked"] > 300
    # a bar block, which the page draws itself, has a picture too
    bars = page.locator(".b-bar")
    bars.locator(".block-menu-button").click()
    with page.expect_download() as got:
        bars.get_by_role("menuitem", name="Download PNG").click()
    assert got.value.suggested_filename == "growth-gross-adds-by-channel-group-2026-09-20_2026-12-18.png"
    width, height = _png_size(Path(got.value.path()).read_bytes())
    assert width > 600 and height > 500
    # the pictures are drawn on a canvas and saved from a blob: nothing is ever loaded from a data: URL
    assert o.requests and not any(url.startswith("data:") for url in o.requests)
    assert o.errors == []


def test_full_screen_opens_and_closes(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    chart = page.locator(".grid .b-line")
    small = chart.locator(".chart").bounding_box()
    blocks = lambda: sum(1 for url in o.requests if "/blocks/" in url)  # noqa: E731
    before = blocks()
    chart.locator(".block-menu-button").click()
    chart.get_by_role("menuitem", name="Full screen").click()
    full = page.get_by_role("dialog", name="Gross adds, actual and predicted, full screen")
    full.locator(".chart canvas").wait_for()
    assert query(page) == "?full=4"  # the link opens it
    size = full.bounding_box()
    assert (size["x"], size["y"], size["width"], size["height"]) == (0, 0, 1280, 900)  # over the whole window, inside the page
    assert page.evaluate("document.fullscreenElement") is None  # not the browser's own full screen
    assert full.get_attribute("aria-modal") == "true" and full.locator("h2").inner_text() == "Gross adds, actual and predicted"
    big = full.locator(".chart").bounding_box()
    assert big["width"] > small["width"] and big["height"] > 2 * small["height"]
    assert "90 rows" in full.locator(".status").inner_text()
    assert full.locator(".chart").get_attribute("aria-label") == chart.locator(".chart").get_attribute("aria-label")
    assert _focused(page) == "Close"  # focus moves in, and stays in
    for _ in range(6):
        page.keyboard.press("Tab")
        assert page.evaluate("document.getElementById('ml').shadowRoot.activeElement.closest('.fullscreen') !== null")
    hover(page, full.locator(".chart"), 0.4)  # tooltips work as on the card
    assert full.locator(".chart .tip").count() == 1
    # Escape closes it: the link loses full=, focus returns to the menu button, and nothing is fetched again
    page.keyboard.press("Escape")
    page.wait_for_function("() => !location.search.includes('full')")
    assert page.get_by_role("dialog").count() == 0 and query(page) == ""
    assert _focused(page) == "Block menu: Gross adds, actual and predicted"
    assert blocks() == before
    # Forward opens it again, Back closes it, and Close does too
    page.go_forward()
    full.locator(".chart canvas").wait_for()
    assert query(page) == "?full=4"
    page.go_back()
    page.wait_for_function("() => !document.getElementById('ml').shadowRoot.querySelector('.fullscreen')")
    chart.locator(".block-menu-button").click()
    chart.get_by_role("menuitem", name="Full screen").click()
    full.get_by_role("button", name="Close").click()
    page.wait_for_function("() => !document.getElementById('ml').shadowRoot.querySelector('.fullscreen')")
    assert query(page) == "" and blocks() == before

    # a link with full= opens the block, with the rest of the view; a key that names no block is dropped
    page.goto(f"{site}/dashboards/growth?grain=week&full=5")
    full = page.get_by_role("dialog", name="By brand, full screen")
    full.locator("table").wait_for()
    assert full.locator("tbody tr").count() == 5 and full.locator("tfoot").count() == 1
    full.get_by_role("button", name="Close").click()
    page.wait_for_function("() => !document.getElementById('ml').shadowRoot.querySelector('.fullscreen')")
    assert query(page) == "?grain=week"
    page.goto(f"{site}/dashboards/growth?full=nope")
    page.wait_for_function(DRAWN)
    page.wait_for_function("() => location.search === ''")
    # a stat and a bar open too
    for card, name in ((page.locator(".grid .b-stat").first, "Gross adds, full screen"), (page.locator(".grid .b-bar"), "Gross adds by channel group, full screen")):
        card.locator(".block-menu-button").click()
        card.get_by_role("menuitem", name="Full screen").click()
        page.get_by_role("dialog", name=name).wait_for()
        page.keyboard.press("Escape")
        page.wait_for_function("() => !document.getElementById('ml').shadowRoot.querySelector('.fullscreen')")
    # a phone
    o2 = opened(width=390, height=844)
    page2 = o2.dashboard(site, "growth?full=4")
    full = page2.get_by_role("dialog", name="Gross adds, actual and predicted, full screen")
    full.locator(".chart canvas").wait_for()
    assert full.bounding_box()["width"] == 390 and page2.evaluate("document.documentElement.scrollWidth") <= 390
    assert page2.evaluate(SHORT) == []
    assert o.errors == [] and o2.errors == []


def test_about_this_block_says_what_it_shows(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    chart = page.locator(".b-line")
    sentence = "Gross adds and predicted gross adds, daily, last 90 days (20 Sep – 18 Dec)."
    assert chart.locator(".chart").get_attribute("aria-label") == sentence  # the chart's accessible name
    assert chart.locator(".chart").get_attribute("role") == "img"
    chart.locator(".block-menu-button").click()
    chart.get_by_role("menuitem", name="About this block").click()
    about = chart.locator(".about-panel")
    assert [line for line in about.inner_text().split("\n") if line] == ["About this block", sentence]
    # it stays through a pick, with the new view's sentence
    page.get_by_role("group", name="Grain").get_by_role("button", name="Week").click()
    settle(page)
    assert chart.locator(".about-sentence").inner_text() == "Gross adds and predicted gross adds, weekly, last 90 days (20 Sep – 18 Dec)."
    about.get_by_role("button", name="Close About this block").click()
    assert chart.locator(".about-panel").count() == 0 and _focused(page) == "Block menu: Gross adds, actual and predicted"
    # a stat and a table have theirs
    stat = page.locator(".b-stat").first
    stat.locator(".block-menu-button").click()
    stat.get_by_role("menuitem", name="About this block").click()
    assert stat.locator(".about-sentence").inner_text() == "Gross adds, last 90 days (20 Sep – 18 Dec), compared with the previous 90 days (22 Jun – 19 Sep)."
    assert o.errors == []


def test_a_summary_that_holds_html_stays_text(html_site, opened):
    o = opened()
    page = o.dashboard(html_site, "growth")
    chart = page.locator(".b-line")
    label = chart.locator(".chart").get_attribute("aria-label")
    assert label.startswith(HTML_LABEL)  # the label is the server's sentence, as text
    chart.locator(".block-menu-button").click()
    chart.get_by_role("menuitem", name="About this block").click()
    assert chart.locator(".about-sentence").inner_text() == label
    assert chart.locator(".about-panel img, .about-panel b").count() == 0
    # in the picture and the file too: the title and the brand are drawn and written as text
    chart.locator(".block-menu-button").click()
    with page.expect_download():
        chart.get_by_role("menuitem", name="Download PNG").click()
    table = page.locator(".b-table")
    rows = _rows(_download_csv(page, table)[1])
    assert HTML_BRAND in [row[0] for row in rows] and rows[0][1] == HTML_LABEL
    assert page.locator(".card img").count() == 0
    assert o.errors == [] and o.dialogs == []
    assert not any("onerror" in url or url.endswith("/x") for url in o.requests)


# ---- the dimension picker (Part 12, 12.2.7) ------------------------------------------------------------------


def test_the_dimension_picker_groups_by_join_path(site, opened):
    o = opened()
    page = o.page
    page.goto(f"{site}/metrics/gross_adds")
    # the picker groups the metric's dimensions by join path
    # the metric's dimensions, counted by the same groups
    explore = page.locator(".explore-card")
    explore.get_by_role("button", name="Group by: Nothing").click()
    pick = page.get_by_role("dialog", name="Pick a dimension")
    pick.locator(".dim-option[data-name]").first.wait_for()
    assert any(url.endswith("/api/dimensions?metrics=gross_adds") for url in o.requests)
    # groups by join path with their counts; a split takes categories and keys, so Time isn't offered
    assert [g.replace("\n", " ") for g in pick.locator(".dim-group").all_inner_texts()] == ["Brand 2", "Channel 3"]
    # a list of buttons with a button over each group, not a listbox: a listbox may hold only options
    assert pick.get_by_role("listbox").count() == 0 and pick.get_by_role("option").count() == 0
    assert pick.get_by_role("group", name="Dimensions").get_by_role("button").all_inner_texts()[0] == "Nothing"
    assert pick.locator(".dim-option[aria-current=true]").inner_text() == "Nothing"
    brand = pick.locator(".dim-group", has_text="Brand")
    assert pick.locator(f"#{brand.get_attribute('aria-controls')}").get_attribute("role") == "group"
    assert pick.get_by_role("group", name="Brand").get_by_role("button").count() == 2
    assert pick.locator(".dim-option[data-name=brand__name]").inner_text().split("\n") == ["Brand", "brand__name"]
    assert pick.locator(".dim-option[data-name]").evaluate_all("(nodes) => nodes.map((n) => n.dataset.name)") == [
        "brand__name", "brand", "channel__group_name", "channel__name", "channel"]  # dimensions, then the entity's key
    # a group folds away
    pick.locator(".dim-group", has_text="Brand").click()
    assert pick.locator(".dim-group", has_text="Brand").get_attribute("aria-expanded") == "false"
    assert pick.locator(".dim-option[data-name]").count() == 3
    pick.locator(".dim-group", has_text="Brand").click()
    # search narrows by label or name, and the counts follow
    pick.get_by_label("Search dimensions").fill("group")
    assert pick.locator(".dim-option[data-name]").evaluate_all("(nodes) => nodes.map((n) => n.dataset.name)") == ["channel__group_name"]
    assert [g.replace("\n", " ") for g in pick.locator(".dim-group").all_inner_texts()] == ["Channel 1"]
    pick.get_by_label("Search dimensions").fill("zzz")
    assert pick.locator(".pick-note").inner_text() == "No dimensions match “zzz”."
    # the keyboard: down from the search box into the list, Enter picks
    pick.get_by_label("Search dimensions").fill("brand")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    assert _focused(page).startswith("Brand")
    page.keyboard.press("Enter")
    page.wait_for_function("() => location.search === '?by=brand__name'")
    assert explore.get_by_role("button", name="Group by: Brand").count() == 1
    assert _focused(page) == "Group by: Brand"
    # Escape closes it and changes nothing
    explore.get_by_role("button", name="Group by: Brand").click()
    assert page.get_by_role("dialog", name="Pick a dimension").locator(".dim-option.on").get_attribute("data-name") == "brand__name"
    page.keyboard.press("Escape")
    assert page.get_by_role("dialog", name="Pick a dimension").count() == 0 and query(page) == "?by=brand__name"
    # a filter already added isn't offered again
    explore.get_by_role("button", name="Filters: Add a filter").click()
    page.get_by_role("dialog", name="Pick a dimension").locator(".dim-option[data-name=brand__name]").click()
    page.get_by_role("dialog", name="Brand").get_by_role("button", name="Cancel").click()
    explore.get_by_role("button", name="Filters: Add a filter").click()
    assert page.get_by_role("dialog", name="Pick a dimension").locator(".dim-option[data-name=brand__name]").count() == 0
    page.keyboard.press("Escape")
    # a phone: the picker is a sheet, and nothing is shorter than 44 px
    o2 = opened(width=390, height=844)
    o2.page.goto(f"{site}/metrics/gross_adds")
    o2.page.locator(".explore-result canvas").wait_for()
    o2.page.locator(".explore-card").get_by_role("button", name="Group by: Nothing").click()
    sheet = o2.page.get_by_role("dialog", name="Pick a dimension")
    sheet.locator(".dim-option[data-name]").first.wait_for()
    assert sheet.bounding_box()["height"] == 844 and o2.page.evaluate(SHORT) == []
    assert o.errors == [] and o2.errors == []


# ---- print mode (Part 11, D31.4) -------------------------------------------------------------------------------

PRINT = """async ([name]) => {
  const { mount } = await import("/assets/ml.js");
  document.body.replaceChildren();
  const host = document.createElement("div");
  host.id = "host";
  document.body.append(host);
  history.replaceState(null, "", `/render/page/dashboards/${name}`);
  window.handle = mount(host, {
    apiBase: "/api", basePath: "/render/page", chrome: "embedded", theme: "light", print: true,
    features: { openFile: false, events: false, logs: false, mcp: false, metrics: false, sql: false },
  });
  const ready = await window.handle.ready();
  const root = host.shadowRoot;
  const cards = [...root.querySelectorAll(".card")];
  return {
    ready,
    states: cards.map((card) => card.dataset.state),
    busy: cards.filter((card) => card.hasAttribute("aria-busy") || card.querySelector(".skeleton")).length,
    svg: root.querySelectorAll(".chart svg").length,
    paths: [...root.querySelectorAll(".chart svg")].map((svg) => svg.querySelectorAll("path").length),
    canvas: root.querySelectorAll(".chart canvas").length,
    menus: root.querySelectorAll(".block-menu-button").length,
    width: root.querySelector(".ml").getBoundingClientRect().width,
    top: getComputedStyle(root.querySelector(".top")).display,
    view: root.querySelector(".print-view")?.textContent,
    controls: root.querySelectorAll(".controls, .actions").length,
    moving: [...root.querySelectorAll("*")].filter((node) => {
      const style = getComputedStyle(node);
      return style.animationName !== "none" || parseFloat(style.transitionDuration) > 0;
    }).length,
  };
}"""


@pytest.mark.parametrize("name", ["growth", "page_options"])
def test_print_mode_is_ready_when_every_block_has_drawn(site, opened, name):
    """D31.4: a report's renderer mounts the page with print: true and waits for ready()."""
    o = opened(width=1300, height=900)
    page = o.page
    animated: list = []
    page.goto(f"{site}/assets/index.html")
    found = page.evaluate(PRINT, [name])
    count = 8 if name == "growth" else 6
    assert found["ready"] == {"blocks": count, "errors": 0}
    assert found["states"] == ["drawn"] * count and found["busy"] == 0  # every block, when ready() resolves
    charts = 1 if name == "growth" else 4
    assert found["svg"] == charts and found["canvas"] == 0  # ECharts' SVG renderer: sharp in a PDF
    assert all(paths > 5 for paths in found["paths"])  # and the charts have painted
    assert found["menus"] == 0 and found["controls"] == 0 and found["top"] == "none"  # no tools
    assert found["width"] == 1200  # a fixed layout
    assert found["moving"] == 0  # nothing animates
    assert found["view"].startswith("Last 90 days · 20 Sep – 18 Dec · By day" if name == "growth" else "Last 10 weeks · 12 Oct – 18 Dec · By week")
    # no animation in the charts either
    animated = page.evaluate("""async () => {
        const echarts = await import("/assets/vendor/echarts.esm.min.js");
        return [...document.getElementById("host").shadowRoot.querySelectorAll(".chart")].map((node) => echarts.getInstanceByDom(node).getOption().animation);
    }""")
    assert animated == [False] * charts
    # hovering shows no tooltip
    hover(page, page.locator("#host .chart").first, 0.5)
    assert page.locator("#host .tip").count() == 0
    assert o.errors == [] and o.dialogs == []


def test_ready_counts_the_blocks_that_failed(site, opened):
    o = opened(width=1300, height=900)
    page = o.page
    page.route("**/api/dashboards/growth/blocks/5", lambda route: route.fulfill(status=500, json={"error": "Broken.", "code": "internal"}))
    page.goto(f"{site}/assets/index.html")
    found = page.evaluate(PRINT, ["growth"])
    assert found["ready"] == {"blocks": 8, "errors": 1}
    assert sorted(set(found["states"])) == ["drawn", "error"] and found["busy"] == 0
    # ml dev's own page has ready() too
    o2 = opened()
    page2 = o2.dashboard(site, "growth")
    assert o2.errors == []
    assert page2.evaluate("import('/assets/ml.js').then((m) => typeof m.mount)") == "function"


# ---- the adversarial review's findings (pass 4) -----------------------------------------------------------------

# Overlays on a bar block (11.6.5 item 1): a comparison, a target and a line, as PD1 and PD4 will add them.
BAR_PLUGIN = """
import { registerOverlay } from "./ml.js";

window.barSeen = [];
registerOverlay("compare", (option, payload, ctx) => {
  if (!ctx.bars) return;
  window.barSeen.push({ block: ctx.block.type, rows: payload.rows.length, categories: ctx.categories, yAxis: option.yAxis, xAxis: option.xAxis,
    series: option.series.map((s) => [s.type, s.name, s.data]), theme: ctx.theme.name, panel: ctx.panel });
  option.series.push({ type: "bar", name: "Previous period", data: option.series[0].data.map((value) => value / 2) });
});
registerOverlay("broken", () => { throw new Error("an overlay that fails"); });
registerOverlay("target", (option, payload, ctx) => {
  if (!ctx.bars) return;
  window.barSeen.push({ sawCompare: option.series.some((s) => s.name === "Previous period") });
  option.series[0].markPoint = { data: [{ name: "Target", coord: [300000, "Social"] }, { name: "Target", xAxis: 50000, yAxis: 1 }] };
  option.series[0].markLine = { data: [{ name: "Floor", xAxis: 20000, lineStyle: { type: "dashed", color: "#b45309" } }] };
  option.series.push({ type: "scatter", name: "Plan", data: [[100000, "Owned"]], itemStyle: { color: "url(/api/project?stolen)" } });
  option.series.push({ type: "line", name: "Not drawn", data: [1, 2, 3] });
});
"""


def test_overlays_draw_on_a_bar_block(site, opened):
    """Blocking finding 1: a bar block's overlays get an option that stands for the bars, and what
    they add is drawn: a lighter bar under each bar, a tick at a target, a line across the rows."""
    o = opened()
    page = o.page
    script = {"status": 200, "content_type": "text/javascript"}
    page.route("**/assets/plugins.js", lambda route: route.fulfill(body='import "./bar-plugin.js";\n', **script))
    page.route("**/assets/bar-plugin.js", lambda route: route.fulfill(body=BAR_PLUGIN, **script))
    o.dashboard(site, "growth")
    api = page.evaluate("fetch('/api/dashboards/growth/blocks/6', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: '{}'}).then((r) => r.json())")
    names = [row[api["by"]] for row in api["rows"]]
    values = [row["gross_adds"] for row in api["rows"]]
    assert names[0] == "Social" and "Owned" in names and max(values) < 300000

    # what an overlay is handed: the rows as categories, the values as the first series, in registration order
    first, second = page.evaluate("window.barSeen.slice(0, 2)")
    assert first["block"] == "bar" and first["rows"] == 5 and first["categories"] == names and first["panel"] is None
    assert first["yAxis"]["type"] == "category" and first["yAxis"]["data"] == names
    assert first["xAxis"]["type"] == "value" and first["xAxis"]["min"] == 0 and first["xAxis"]["max"] == max(values)
    assert first["series"] == [["bar", "Gross adds", values]]
    assert second == {"sawCompare": True}  # the overlay that threw in between left the others alone

    bars = page.locator(".grid .b-bar")
    row = lambda name: bars.locator(f".bar-row[data-value='{name}']")  # noqa: E731
    width = lambda node: node.evaluate("(n) => n.getBoundingClientRect().width")  # noqa: E731
    track = width(row("Social").locator(".bar-track"))
    # the scale grew to hold the target past the longest bar
    assert abs(width(row("Social").locator(".bar-fill")) / track - max(values) / 300000) < 0.01
    # a comparison: a thin bar under each bar, half as long here, in the bar's own colour, lighter
    assert bars.locator(".bar-ghost").count() == 5
    ghost = row("Social").locator(".bar-ghost")
    assert abs(width(ghost) / width(row("Social").locator(".bar-fill")) - 0.5) < 0.01
    assert ghost.evaluate("(n) => n.getBoundingClientRect().height") == 4 and float(ghost.evaluate("(n) => getComputedStyle(n).opacity")) < 1
    assert ghost.evaluate("(n) => n.getBoundingClientRect().top") >= row("Social").locator(".bar-fill").evaluate("(n) => n.getBoundingClientRect().bottom")
    # ticks: the target on the rows that have one, the plan on Owned, and the floor on every row
    counts = {name: row(name).locator(".bar-tick").count() for name in names}
    assert counts == {name: 2 if name in ("Social", names[1], "Owned") else 1 for name in names}
    style = lambda node: node.evaluate("(n) => [getComputedStyle(n).borderLeftStyle, getComputedStyle(n).borderLeftColor]")  # noqa: E731
    target, floor = row("Social").locator(".bar-tick").first, row("Social").locator(".bar-tick").last
    assert style(target) == ["dotted", _token(page, "ink-2")]  # a target is dotted dark grey
    assert style(floor) == ["dashed", "rgb(180, 83, 9)"]
    left = lambda node: node.evaluate("(n) => (n.getBoundingClientRect().left + 1 - n.parentElement.getBoundingClientRect().left) / n.parentElement.getBoundingClientRect().width")  # noqa: E731
    assert abs(left(target) - 1) < 0.01 and abs(left(floor) - 20000 / 300000) < 0.01
    assert abs(left(row(names[1]).locator(".bar-tick").first) - 50000 / 300000) < 0.01  # a row named by its index
    # a colour that isn't a plain colour is never put in a style: the plan's tick is the default grey
    assert style(row("Owned").locator(".bar-tick").first) == ["dotted", _token(page, "ink-2")]
    assert not any("stolen" in url for url in o.requests)
    # the marks are named: in the row's tooltip, for screen readers, and in a key under the bars
    said = row("Social").locator(".sr").inner_text()
    assert said.startswith(", Previous period ") and ", Target 300,000" in said and said.endswith(", Floor 20,000")
    hover(page, row("Social"), 0.5)
    tip = page.locator(".tip.float").inner_text().split("\n")
    assert tip[0] == "Social" and tip[1:3] == ["Gross adds", f"{max(values):,}"]
    assert [tip[i] for i in range(5, len(tip), 2)] == ["Previous period", "Target", "Floor"]
    page.mouse.move(0, 0)
    assert bars.locator(".bar-keys").inner_text().split("\n") == ["Previous period", "Target", "Plan", "Floor 20,000"]
    assert "Not drawn" not in bars.inner_text()
    # full screen and the picture draw them too
    bars.locator(".block-menu-button").click()
    with page.expect_download() as got:
        bars.get_by_role("menuitem", name="Download PNG").click()
    assert _png_size(Path(got.value.path()).read_bytes())[1] > 500
    bars.locator(".block-menu-button").click()
    bars.get_by_role("menuitem", name="Full screen").click()
    full = page.get_by_role("dialog", name="Gross adds by channel group, full screen")
    assert full.locator(".bar-ghost").count() == 5 and full.locator(".bar-keys").count() == 1
    page.keyboard.press("Escape")
    # time charts were handed their own option, as before
    assert page.locator(".grid .b-line .chart canvas").count() == 1 and page.locator(".card[data-state=error]").count() == 0
    assert [e for e in o.errors if "an overlay that fails" not in e] == [] and o.dialogs == []


def test_a_bar_block_without_overlays_is_as_it_was(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    bars = page.locator(".grid .b-bar")
    assert bars.locator(".bar-row").count() == 5
    assert bars.locator(".bar-ghost, .bar-tick, .bar-keys, .sr").count() == 0
    fill = bars.locator(".bar-row[data-value=Social] .bar-fill")
    assert fill.evaluate("(n) => n.getBoundingClientRect().width / n.parentElement.getBoundingClientRect().width") > 0.99
    assert o.errors == []


def _toasts(page) -> list[str]:
    return page.locator(".toast").all_inner_texts()


def test_an_as_of_day_that_is_no_day_is_dropped_with_a_toast(site, opened):
    """Blocking finding 2: 2026-02-30 has the right shape and is no day. It never reaches the server."""
    o = opened()
    page = o.page
    for bad in ("2026-02-30", "2026-13-01", "1899-12-31", "2027-02-29", "2026-00-10", "2200-01-01"):
        page.goto(f"{site}/dashboards/growth?as_of={bad}&grain=week")
        settle(page)
        assert f"\"{bad}\" isn't a date; showing today's view" in _toasts(page), bad
        assert query(page) == "?grain=week" and page.locator(".card[data-state=error]").count() == 0
        assert page.locator(".date-trigger").text_content() == "Last 90 days · 20 Sep – 18 Dec"
    assert not any("as_of" in url for url in o.requests if "/api/ranges" in url)
    # a real leap day is a day
    page.goto(f"{site}/dashboards/growth?as_of=2024-02-29")
    settle(page)
    assert query(page) == "?as_of=2024-02-29" and "as of 29 Feb 2024" in page.locator(".date-trigger").inner_text()
    # the Metrics page's explorer reads the link the same way, and says what it dropped
    page.goto(f"{site}/metrics/gross_adds?as_of=2026-02-30&f.nope=1&grain=day")
    page.locator(".explore-result canvas").wait_for()
    page.wait_for_function("() => location.search === '?grain=day'")
    assert "\"2026-02-30\" isn't a date; showing today's view" in _toasts(page)
    assert "Gross adds has no filter nope; it was left out" in _toasts(page)
    assert o.errors == []


def test_an_as_of_day_the_server_refuses_is_dropped_and_the_page_draws(site, opened):
    """The server may refuse a day the page can't judge. The dashboard still draws, from today."""
    o = opened()
    page = o.page

    def ranges(route):
        if "as_of=2026-11-30" in route.request.url:
            route.fulfill(status=400, json={"error": "as_of can't be 2026-11-30.", "code": "bad_request", "requestId": "r-1"})
        else:
            route.continue_()
    page.route("**/api/ranges*", ranges)
    refused = "\"2026-11-30\" can't be used as the day to look from; showing today's view"
    # with no dates in the link: before, the whole page was the server's error
    page.goto(f"{site}/dashboards/growth?as_of=2026-11-30")
    settle(page)
    assert _toasts(page) == [refused] and query(page) == ""
    assert page.locator("h1").inner_text() == "Growth overview" and page.locator(".card[data-state=error]").count() == 0
    # with dates: the day is dropped, not the dates
    page.goto(f"{site}/dashboards/growth?dates=last_10_weeks&as_of=2026-11-30")
    settle(page)
    assert _toasts(page) == [refused] and query(page) == "?dates=last_10_weeks"
    assert page.locator(".date-trigger").text_content() == "Last 10 weeks · 12 Oct – 18 Dec"
    # a good day with a bad phrase keeps the day
    page.goto(f"{site}/dashboards/growth?dates=nope&as_of=2026-06-30")
    settle(page)
    assert _toasts(page) == ["\"nope\" isn't a date range; showing the file's default"] and query(page) == "?as_of=2026-06-30"
    # both bad: both said, and the file's default from today
    page.goto(f"{site}/dashboards/growth?dates=nope&as_of=2026-11-30")
    settle(page)
    assert sorted(_toasts(page)) == sorted(["\"nope\" isn't a date range; showing the file's default", refused]) and query(page) == ""
    assert page.locator(".card[data-state=error]").count() == 0
    # the explorer
    page.goto(f"{site}/metrics/gross_adds?as_of=2026-11-30")
    page.locator(".explore-result canvas").wait_for()
    assert _toasts(page) == [refused] and query(page) == ""
    assert [e for e in o.errors if "400" not in e] == []


def test_a_one_value_filter_applies_on_a_click_enter_or_space_not_on_the_arrows(site, opened):
    """Finding 3: the arrow keys move through the radios; they don't run the dashboard."""
    o = opened()
    page = o.dashboard(site, "every_option")
    posted: list = []
    page.on("request", lambda r: posted.append(r.url) if "/blocks/" in r.url else None)
    trigger = page.locator(".control-filter[data-dimension=channel__name] .trigger")
    assert trigger.get_attribute("aria-label") == "Channel name: Facebook" or trigger.get_attribute("aria-label").endswith(": Facebook")
    with page.expect_response("**/api/values/channel__name*"):  # the list as the warehouse has it
        trigger.click()
    pop = page.locator(".filter-pop")
    pop.locator(".pick[data-value=Facebook]").wait_for()
    page.wait_for_timeout(150)
    shown = pop.locator(".pick[data-value]").evaluate_all("(nodes) => nodes.map((n) => n.dataset.value)")
    at = shown.index("Facebook")
    assert len(shown) > 2 and at + 2 < len(shown) or at >= 2
    step = "ArrowDown" if at + 2 < len(shown) else "ArrowUp"
    moved = [shown[at + (1 if step == "ArrowDown" else -1)], shown[at + (2 if step == "ArrowDown" else -2)]]
    pop.locator(".pick[data-value=Facebook] input").focus()
    page.keyboard.press(step)
    page.wait_for_timeout(150)
    assert pop.is_visible() and query(page) == "" and posted == []  # still open, nothing ran
    assert pop.locator(".pick.on").get_attribute("data-value") == moved[0]
    page.keyboard.press(step)
    page.wait_for_timeout(150)
    assert pop.is_visible() and query(page) == "" and posted == []
    assert pop.locator("input:checked").evaluate("(n) => n.closest('.pick').dataset.value") == moved[1]
    # Escape leaves the filter as it was
    page.keyboard.press("Escape")
    assert page.locator(".filter-pop").count() == 0 and query(page) == "" and posted == []
    assert trigger.get_attribute("aria-label").endswith(": Facebook")
    # Enter applies the radio the arrows reached
    trigger.click()
    pop.locator(".pick[data-value=Facebook]").wait_for()
    page.wait_for_timeout(150)  # the list is read again each time it opens
    pop.locator(".pick[data-value=Facebook] input").focus()
    page.keyboard.press(step)
    page.keyboard.press("Enter")
    settle(page)
    assert query(page) == "?f.channel__name=" + moved[0].replace(" ", "+") and len(posted) > 0
    # Space on a radio applies it too, and so does a click
    trigger = page.locator(".control-filter[data-dimension=channel__name] .trigger")
    trigger.click()
    pop.locator(".pick[data-value=Facebook]").wait_for()
    page.wait_for_timeout(150)
    pop.locator(f".pick[data-value='{moved[1]}'] input").focus()
    page.keyboard.press("Space")
    settle(page)
    assert query(page) == "?f.channel__name=" + moved[1].replace(" ", "+")
    page.locator(".control-filter[data-dimension=channel__name] .trigger").click()
    pop.locator(".pick[data-value=Facebook]").click()
    settle(page)
    assert query(page) == ""  # the file's default again
    assert o.errors == []


def test_a_multi_select_applies_when_it_closes_and_a_close_with_no_change_runs_nothing(site, opened):
    """Finding 4 (2.4.4): the popover applies when it closes; Escape and Cancel cancel. A close that
    changes nothing runs no block and takes neither the focus nor the click that closed it."""
    o = opened()
    page = o.dashboard(site, "channels")
    posted: list = []
    page.on("request", lambda r: posted.append(r.url) if "/blocks/" in r.url else None)
    button = lambda: page.locator(".control-filter[data-dimension=channel__group_name] .trigger")  # noqa: E731
    open_ = lambda: (button().click(), page.locator(".filter-pop .pick[data-value=Owned]").wait_for())  # noqa: E731
    pop = page.locator(".filter-pop")
    # a press outside with nothing changed: no block runs, the card is the same card, the link is the same
    page.evaluate("document.getElementById('ml').shadowRoot.querySelector('.controls').dataset.kept = 'yes'")
    open_()
    page.locator("h1").click()
    page.wait_for_timeout(400)
    assert page.locator(".filter-pop").count() == 0 and posted == [] and query(page) == ""
    assert page.locator(".controls").get_attribute("data-kept") == "yes"  # the controls weren't drawn again
    # the press that closes it still does its own work: it opens the control it landed on
    open_()
    page.locator(".date-trigger").click()
    assert page.get_by_role("dialog", name="Dates").count() == 1 and page.locator(".filter-pop").count() == 0
    assert posted == [] and _focused(page).startswith("Last 90 days") is False  # focus went into the date popover
    page.keyboard.press("Escape")
    # the same values ticked again, then Apply: nothing to run either
    open_()
    pop.get_by_text("Owned").click()
    pop.get_by_text("Owned").click()
    pop.get_by_role("button", name="Apply").click()
    page.wait_for_timeout(300)
    assert posted == [] and query(page) == ""
    # the filter's own button again applies what is ticked
    open_()
    pop.get_by_text("Owned").click()
    button().click()
    settle(page)
    assert query(page) == "?f.channel__group_name=Owned" and len(posted) > 0
    open_()
    pop.get_by_text("Social").click()
    button().click()
    settle(page)
    assert query(page) == "?f.channel__group_name=Owned&f.channel__group_name=Social"
    # on a phone the sheet has a × button: it applies too
    o2 = opened(width=390, height=844)
    page2 = o2.dashboard(site, "channels")
    page2.locator(".control-filter[data-dimension=channel__group_name] .trigger").click()
    sheet = page2.locator(".filter-pop")
    sheet.locator(".pick[data-value=Owned]").click()
    sheet.get_by_role("button", name="Close").click()
    settle(page2)
    assert query(page2) == "?f.channel__group_name=Owned" and o2.errors == []
    # Cancel and Escape drop the ticks
    del posted[:]
    for leave in (lambda: pop.get_by_role("button", name="Cancel").click(), lambda: page.keyboard.press("Escape")):
        open_()
        pop.get_by_text("Display").click()
        leave()
        page.wait_for_timeout(200)
        assert page.locator(".filter-pop").count() == 0 and posted == []
        assert query(page) == "?f.channel__group_name=Owned&f.channel__group_name=Social"
    # the explorer: a filter added and left at All goes away without asking the server again
    page.goto(f"{site}/metrics/gross_adds")
    page.locator(".explore-result canvas").wait_for()
    explores: list = []
    page.on("request", lambda r: explores.append(r.url) if r.url.endswith("/api/explore") else None)
    page.locator(".explore-card").get_by_role("button", name="Filters: Add a filter").click()
    page.get_by_role("dialog", name="Pick a dimension").locator(".dim-option[data-name=brand__name]").click()
    page.get_by_role("dialog", name="Brand").locator(".pick[data-value]").first.wait_for()
    page.locator("h1").click()
    page.wait_for_timeout(300)
    assert page.locator(".control-filter").count() == 0 and explores == [] and query(page) == ""
    assert o.errors == []


def test_apply_in_the_date_popover_applies_what_is_typed(site, opened):
    """Finding 5: the fields wait a moment before they ask the server. Apply pressed in that moment
    applied the range before the one that was typed."""
    o = opened()
    page = o.dashboard(site, "growth")
    page.locator(".date-trigger").click()
    pop = page.get_by_role("dialog", name="Dates")
    assert pop.locator(".date-preview .phrase").inner_text() == "last_90_days"
    # typed, and Apply pressed in the same instant: no time for the preview to catch up
    page.evaluate("""() => {
        const root = document.getElementById("ml").shadowRoot;
        const field = root.querySelector(".date-pop .stepper-value");
        field.value = "45";
        field.dispatchEvent(new Event("input", { bubbles: true }));
        [...root.querySelectorAll(".date-pop .pop-buttons button")].find((b) => b.textContent === "Apply").click();
    }""")
    page.wait_for_function("() => location.search === '?dates=last_45_days'")
    settle(page)
    assert page.locator(".date-trigger").text_content() == "Last 45 days · 4 Nov – 18 Dec"
    assert page.locator(".b-stat .stat-note").first.inner_text() == "4 Nov – 18 Dec"
    # the as-of day waits the same way
    page.locator(".date-trigger").click()
    page.evaluate("""() => {
        const root = document.getElementById("ml").shadowRoot;
        const field = root.querySelector(".date-pop .date-asof input");
        field.value = "2026-11-30";
        field.dispatchEvent(new Event("input", { bubbles: true }));
        field.dispatchEvent(new Event("change", { bubbles: true }));
        [...root.querySelectorAll(".date-pop .pop-buttons button")].find((b) => b.textContent === "Apply").click();
    }""")
    page.wait_for_function("() => location.search === '?dates=last_45_days&as_of=2026-11-30'")
    settle(page)
    assert page.locator(".b-stat .stat-note").first.inner_text() == "17 Oct – 30 Nov"
    # a phrase the server refuses isn't applied: the popover stays, with the server's sentence
    page.locator(".date-trigger").click()
    page.route("**/api/ranges?phrase=last_46_days*", lambda route: route.fulfill(status=400, json={"error": "No.", "code": "bad_request", "requestId": "r-1"}))
    page.evaluate("""() => {
        const root = document.getElementById("ml").shadowRoot;
        const field = root.querySelector(".date-pop .stepper-value");
        field.value = "46";
        field.dispatchEvent(new Event("input", { bubbles: true }));
        [...root.querySelectorAll(".date-pop .pop-buttons button")].find((b) => b.textContent === "Apply").click();
    }""")
    page.locator(".date-preview-error").wait_for()
    assert page.locator(".date-preview-error").inner_text() == "No." and query(page) == "?dates=last_45_days&as_of=2026-11-30"
    assert [e for e in o.errors if "400" not in e] == []


def test_a_filter_the_link_spells_wrong_is_left_out_and_said(site, opened):
    """Finding 6: operators the filter doesn't have, unknown operators, more than 200 values, values
    with {{ or {%, and several values for a one-value filter."""
    o = opened()
    page = o.page
    posted: list = []
    page.on("request", lambda r: posted.append(r.post_data_json or {}) if "/blocks/" in r.url and r.method == "POST" else None)

    def opens(link: str) -> list[str]:
        del posted[:]
        page.goto(f"{site}/dashboards/{link}")
        settle(page)
        assert page.locator(".card[data-state=error]").count() == 0, link
        return _toasts(page)

    # PD2's filters module lists not_in, so an excluding link applies (12.2.5)
    for op, sent in (("not_in", {"op": "not_in", "values": ["Owned"]}),
                     ("not_in_blank", {"op": "not_in", "values": ["Owned"], "blank": True})):
        assert opens(f"channels?f.channel__group_name=Owned&op.channel__group_name={op}") == []
        assert posted and all(body["filters"] == {"channel__group_name": sent} for body in posted)
    # an operator nobody knows isn't read as an include
    assert opens("channels?f.channel__group_name=Owned&op.channel__group_name=notin") == ["\"notin\" isn't a way to filter Channel group; the filter was left out"]
    assert query(page) == "" and all("filters" not in body for body in posted)
    # a value that can't be a filter is left out; the rest of the pick stays
    assert opens("channels?f.channel__group_name=Owned&f.channel__group_name=%7B%7B+x+%7D%7D&f.channel__group_name=%7B%25+y") == [
        "Values with {{ or {% can't be used as filters. 2 were left out of Channel group"]
    assert query(page) == "?f.channel__group_name=Owned" and all(body["filters"] == {"channel__group_name": ["Owned"]} for body in posted)
    assert opens("channels?f.channel__group_name=%7B%7B+x+%7D%7D") == ["Values with {{ or {% can't be used as filters. 1 was left out of Channel group"]
    assert query(page) == ""
    # more than 200 values
    many = "&".join(f"f.channel__group_name=v{i}" for i in range(201))
    assert opens(f"channels?{many}") == ["The link picks more than 200 values for Channel group; the filter was left out"]
    assert query(page) == "" and all("filters" not in body for body in posted)
    # a one-value filter: empty and excluding links are left out, and of several values the first is kept
    label = page.evaluate("fetch('/api/dashboards/every_option').then((r) => r.json()).then((d) => d.filters.find((f) => f.dimension === 'channel__name').label)")
    assert opens("every_option?f.channel__name=") == [f"{label} takes one value; the link's was left out"]
    assert query(page) == ""
    assert opens("every_option?f.channel__name=Instagram&op.channel__name=not_in") == [f"{label} can't exclude values; the filter was left out"]
    assert opens("every_option?op.channel__name=is_null&f.channel__name=Instagram&op.channel__name=in_blank") == [f"{label} takes one value; Instagram was kept"]
    names = page.evaluate("fetch('/api/values/channel__name?limit=200').then((r) => r.json()).then((b) => b.values)")
    one, two = [name for name in names if name != "Facebook"][:2]
    assert opens(f"every_option?f.channel__name={one}&f.channel__name={two}".replace(" ", "+")) == [f"{label} takes one value; {one} was kept"]
    assert query(page) == f"?f.channel__name={one}".replace(" ", "+")
    assert all(body["filters"]["channel__name"] == [one] for body in posted)
    # with the operators the filter does have, nothing is dropped
    _with_exclusions(page, [])
    page.goto(f"{site}/dashboards/channels?f.channel__group_name=Owned&op.channel__group_name=not_in")
    settle(page)
    assert _toasts(page) == [] and query(page) == "?f.channel__group_name=Owned&op.channel__group_name=not_in"
    assert o.errors == []


def test_the_servers_period_labels_are_used_everywhere_a_period_is_named(site, opened):
    """Finding 7 (11.6.5 item 8): payload.labels[period] names a period on the axis, in the tooltip,
    in the partial-period note and in the footer; the explorer finds a fiscal time column."""
    o = opened()
    page = o.page

    def labelled(body):
        periods = [row["period"] for row in body["rows"]]
        body["labels"] = {period: f"P{index + 1} FY27" for index, period in enumerate(periods)}
    _edit(page, "**/api/dashboards/page_options/blocks/*", lambda body: labelled(body) if body.get("rows") and "period" in body["rows"][0] else None)
    o.dashboard(site, "page_options")
    card = page.locator(".card", has=page.locator("h2", has_text="Columns side by side"))
    chart = card.locator(".chart")
    hover(page, chart, 0.97)  # the last week, which is partial
    tip = card.locator(".chart .tip").inner_text().split("\n")
    assert re.fullmatch(r"P\d+ FY27", tip[0]), tip
    assert any(re.fullmatch(rf"{re.escape(tip[0])}: 5 of 7 days \(14 – 18 Dec\)", line) for line in tip), tip
    assert re.search(r": P\d+ FY27 so far \(5 of 7 days\)", card.locator(".card-aside").inner_text())
    page.mouse.move(0, 0)

    # the explorer: a fiscal grain's time column is metric_time__fiscal_quarter
    def fiscal(route):
        response = route.fetch()
        body = response.json()
        at = next(i for i, name in enumerate(body["columns"]) if name.startswith("metric_time"))
        body["columns"][at] = "metric_time__fiscal_quarter"
        body["labels"] = {row[at]: f"W{index + 1} FY27" for index, row in enumerate(body["rows"])}
        route.fulfill(response=response, json=body)
    page.route("**/api/explore", fiscal)
    page.goto(f"{site}/metrics/gross_adds?show=table")
    page.locator(".explore-result table").wait_for()
    heads = page.locator(".explore-result tbody th").all_inner_texts()
    assert len(heads) >= 10 and heads[:2] == ["W1 FY27", "W2 FY27"] and heads[-1] == f"W{len(heads)} FY27"
    assert page.locator(".explore-result tbody td").first.inner_text() not in ("", "–")
    assert o.errors == []


FAKE_EVENTS = """(() => {
  window.streams = [];
  window.EventSource = class extends EventTarget {
    constructor(url) {
      super();
      this.url = url;
      this.readyState = 1;
      window.streams.push(this);
      setTimeout(() => this.dispatchEvent(new Event("open")));
    }
    say(type, data) { this.dispatchEvent(new MessageEvent(type, { data: JSON.stringify(data) })); }
    close() { this.readyState = 2; }
  };
})()"""


def test_a_page_opened_before_the_first_build_draws_when_ml_dev_comes_back_built(site, opened):
    """Finding 8: ml dev restarted with a build says hello with its build time; the page had none."""
    o = opened()
    page = o.page
    page.add_init_script(FAKE_EVENTS)
    state = {"built": False}

    def project(route):
        response = route.fetch()
        body = response.json()
        if not state["built"]:
            body.update(built=False, builtAt=None, source={**body["source"], "at": None})
        route.fulfill(response=response, json=body)
    page.route("**/api/project", project)
    page.goto(f"{site}/dashboards/growth")
    page.locator(".not-built").wait_for()
    page.wait_for_function("() => window.streams.length === 1")
    built_at = page.evaluate("fetch('/api/project').then((r) => r.json())")["builtAt"]
    assert built_at is None
    # hello with no build changes nothing
    page.evaluate("window.streams[0].say('hello', { builtAt: null })")
    page.wait_for_timeout(300)
    assert page.locator(".not-built").count() == 1
    state["built"] = True
    real = page.evaluate("fetch('/api/project').then((r) => r.json())")["builtAt"]
    page.evaluate("(at) => window.streams[0].say('hello', { builtAt: at })", real)
    page.wait_for_function(DRAWN, timeout=30_000)
    assert page.locator("h1").inner_text() == "Growth overview" and page.locator(".not-built").count() == 0
    # the same build said again draws nothing again
    blocks = sum(1 for url in o.requests if "/blocks/" in url)
    page.evaluate("(at) => window.streams[0].say('hello', { builtAt: at })", real)
    page.wait_for_timeout(400)
    assert sum(1 for url in o.requests if "/blocks/" in url) == blocks
    assert o.errors == []


def test_recent_explores_lists_only_this_pages_own_addresses(site, opened):
    """Finding 9: what is kept in the browser is read back as data. An address that leads anywhere
    but a metric's page is never made a link."""
    o = opened()
    page = o.page
    page.goto(f"{site}/metrics")
    page.locator("h1").first.wait_for()  # any page of the site: the list of explores is kept for its address
    kept = [
        {"url": "https://example.test/metrics/gross_adds", "label": "Elsewhere", "detail": "x", "at": "2026-12-18T10:00:00Z"},
        {"url": "//example.test/metrics/gross_adds", "label": "No scheme", "detail": "x", "at": "2026-12-18T10:00:00Z"},
        {"url": "javascript:alert(1)", "label": "A script", "detail": "x", "at": "2026-12-18T10:00:00Z"},
        {"url": "/dashboards/growth", "label": "Another page", "detail": "x", "at": "2026-12-18T10:00:00Z"},
        {"url": "/metrics/spend?grain=day", "label": "Spend", "detail": "Last 10 weeks · day", "at": "2026-12-18T10:00:00Z"},
    ]
    page.evaluate("(kept) => localStorage.setItem('ml:/api:explores', JSON.stringify(kept))", kept)
    page.goto(f"{site}/metrics/gross_adds")
    page.locator(".explore-result canvas").wait_for()
    page.locator(".more-card .fold[data-fold=recent] .fold-head").click()
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelectorAll('.recent').length === 2")
    links = page.locator(".recent").evaluate_all("(nodes) => nodes.map((n) => n.getAttribute('href'))")
    assert links == ["/metrics/gross_adds", "/metrics/spend?grain=day"]
    assert page.evaluate("JSON.parse(localStorage.getItem('ml:/api:explores')).map((e) => e.url)") == links  # and they aren't kept
    assert o.errors == [] and o.dialogs == []


HISTORY_HOST = """async () => {
  const { mount } = await import("/assets/ml.js");
  const host = document.createElement("div");
  host.id = "host";
  document.body.append(host);
  history.replaceState(null, "", "/acme/production/metrics");  // the page before
  history.pushState(null, "", "/acme/production/dashboards/growth");
  // A host whose router owns the address, as the cloud's does: it writes the history and tells the page.
  window.handle = mount(host, {
    apiBase: "/api", basePath: "/acme/production", chrome: "embedded", features: { events: false, logs: false, mcp: false, openFile: false },
    onNavigate: (fullPath, how) => history[how.replace ? "replaceState" : "pushState"](null, "", fullPath),
  });
  window.addEventListener("popstate", () => window.handle.navigate(location.pathname + location.search));
  await window.handle.ready();
}"""


def test_full_screen_in_a_host_and_escape_on_a_tooltip(site, opened):
    """Finding 10: with a host's router, Close is one step Back, so history never holds the view
    twice; Escape on a tooltip inside full screen hides the tooltip and leaves full screen open."""
    o = opened()
    page = o.page
    _host_page(page, site)
    page.evaluate(HISTORY_HOST)
    page.wait_for_function(HOSTED, timeout=30_000)
    entries = page.evaluate("history.length")
    chart = page.locator("#host .grid .b-line")
    gone = "() => !document.getElementById('host').shadowRoot.querySelector('.fullscreen')"
    for close in (lambda: page.locator("#host .fullscreen-close").click(), lambda: page.keyboard.press("Escape")):
        chart.locator(".block-menu-button").click()
        chart.get_by_role("menuitem", name="Full screen").click()
        page.locator("#host .fullscreen .chart canvas").wait_for()
        assert query(page) == "?full=4" and page.evaluate("history.length") == entries + 1
        close()
        page.wait_for_function(gone)
        page.wait_for_function("() => location.search === ''")
        assert page.evaluate("location.pathname") == "/acme/production/dashboards/growth"
    # Back now leaves the dashboard: the view isn't in history twice
    page.evaluate("history.back()")
    page.wait_for_function("() => location.pathname === '/acme/production/metrics'")
    page.locator("#host .metric-link").first.wait_for()
    # Back closes it too, and a host that only records the address still gets a link without full=
    page.evaluate("history.forward()")
    page.wait_for_function(HOSTED, timeout=30_000)
    chart.locator(".block-menu-button").click()
    chart.get_by_role("menuitem", name="Full screen").click()
    page.locator("#host .fullscreen .chart canvas").wait_for()
    # Escape with a tooltip showing hides the tooltip only
    status = page.locator("#host .fullscreen .status-button")
    status.focus()
    assert page.locator("#host .queries-tip").count() == 1
    page.keyboard.press("Escape")
    assert page.locator("#host .queries-tip").count() == 0 and page.locator("#host .fullscreen").count() == 1
    assert query(page) == "?full=4"
    page.keyboard.press("Escape")
    page.wait_for_function(gone)
    page.wait_for_function("() => location.search === ''")
    assert o.errors == []


def test_a_refused_block_reads_the_file_again_on_every_run(site, opened):
    """Finding 12: the recheck after a 400 was remembered for the page's life, so only the first
    run ever read the dashboard again."""
    o = opened()
    page = o.page
    page.route("**/api/events", lambda route: route.abort())
    page.route("**/api/dashboards/channels/blocks/0", lambda route: route.fulfill(
        status=400, json={"error": "No filter named nope.", "code": "bad_request", "requestId": "r-1"}))
    reads = lambda: sum(1 for url in o.requests if url.endswith("/api/dashboards/channels"))  # noqa: E731
    o.dashboard(site, "channels")
    settle(page)
    assert page.locator(".card[data-state=error]").count() == 1 and reads() == 2  # the page's own read, and one recheck
    page.get_by_role("group", name="Grain").get_by_role("button", name="Month").click()
    settle(page)
    assert reads() == 3  # a new run rechecks once more
    page.get_by_role("group", name="Grain").get_by_role("button", name="Day").click()
    settle(page)
    assert reads() == 4 and page.locator(".card[data-state=error]").count() == 1
    assert [e for e in o.errors if "400" not in e and "ERR_FAILED" not in e] == []  # the 400s, and the event stream this test cut


def test_the_sheets_keep_the_focus_and_a_hosts_dashboards_become_a_menu_past_six(site, opened):
    """Finding 13: on a phone the sidebar's sheet and a popover's sheet cover the page, so Tab stays in
    them. In a host's top bar the Dashboards item is a list up to 6 dashboards and a menu past that, with
    one name; ml dev's own sidebar lists them (tests/test_page_sidebar.py)."""
    o = opened(width=390, height=844)
    page = o.dashboard(site, "growth")
    inside = lambda selector: page.evaluate(  # noqa: E731
        "(selector) => document.getElementById('ml').shadowRoot.activeElement?.closest(selector) !== null", selector)
    page.get_by_role("button", name="Open menu").click()
    drawer = page.get_by_role("dialog", name="Menu")
    assert _focused(page) == "Close menu"
    seen = set()
    for _ in range(30):
        page.keyboard.press("Tab")
        assert inside(".side"), _focused(page)
        seen.add(_focused(page).split("\n")[0])
    assert {"Close menu", "Metrics", "Developers"} <= seen and any(name.startswith("This computer") for name in seen)  # it went round
    page.keyboard.press("Shift+Tab")
    assert inside(".side")
    page.keyboard.press("Escape")
    assert drawer.count() == 0 and _focused(page) == "Open menu"
    # a filter's sheet
    page.get_by_role("button", name="Brand: All").click()
    page.get_by_role("dialog", name="Brand").locator(".pick[data-value]").first.wait_for()
    settle(page)  # on a busy computer the sheet takes the focus a moment after its values show
    seen = set()
    for _ in range(30):
        page.keyboard.press("Tab")
        assert inside(".filter-pop"), _focused(page)
        seen.add(_focused(page))
    assert {"Close", "Apply", "Cancel", "Select all"} <= seen
    page.keyboard.press("Shift+Tab")
    assert inside(".filter-pop")
    page.keyboard.press("Escape")

    # a host's page on a wide screen, with more than 6 dashboards: a menu, named once, which says what is open
    hosted = """async () => {
      const { mount } = await import("/assets/ml.js");
      window.handle = mount(document.getElementById("ml"), { apiBase: "/api", basePath: "", chrome: "embedded",
        onNavigate: (path) => { history.pushState(null, "", path); window.handle.navigate(path); } });
      window.handle.navigate("/dashboards/growth");
      await window.handle.ready();
    }"""
    o2 = opened()
    page2 = o2.page

    total = []

    def more(body):
        first = body["dashboards"][0]
        body["dashboards"] += [{**first, "name": f"extra_{i}", "title": f"Extra {i}", "file": f"dashboards/extra_{i}.yml"} for i in range(7 - len(body["dashboards"]))]
        body["dashboards"][-1]["error"] = {"message": "dashboards/extra.yml, line 3:\nNo metric named nope."}
        total.append(len(body["dashboards"]))
    _edit(page2, "**/api/dashboards", more)
    o2.dashboard(site, "growth")
    page2.evaluate(hosted)
    assert page2.get_by_role("navigation", name="Dashboards").is_hidden()
    menu = page2.locator(".top").get_by_role("button", name="Dashboards: Growth overview", exact=True)
    assert menu.count() == 1 and page2.locator(".top").get_by_role("button", name="Dashboards: Dashboards").count() == 0
    menu.click()
    options = page2.get_by_role("option")
    assert options.count() == total[-1] and "dashboards/channels.yml" in page2.get_by_role("option", name="Channels and brands").inner_text()
    assert "No metric named nope." in options.last.inner_text()  # a broken one says why
    page2.get_by_role("option", name="Channels and brands").click()
    settle(page2)
    assert page2.url.endswith("/dashboards/channels")
    assert page2.locator(".top").get_by_role("button", name="Dashboards: Channels and brands", exact=True).count() == 1
    page2.locator(".top nav a", has_text="Metrics").click()
    page2.wait_for_function("() => location.pathname === '/metrics'")
    page2.locator(".top").get_by_role("button", name="Dashboards", exact=True).wait_for()  # nothing open: just its name
    # in a host's list, a broken dashboard is marked and says why
    o3 = opened()
    page3 = o3.page

    def broken(body):
        body["dashboards"] = body["dashboards"][:6]  # a list: the template's Today (D11.9) makes 7 here
        body["dashboards"][1]["error"] = {"message": "dashboards/x.yml, line 3:\nNo metric named nope."}
    _edit(page3, "**/api/dashboards", broken)
    o3.dashboard(site, "growth")
    page3.evaluate(hosted)
    item = page3.get_by_role("navigation", name="Dashboards").locator(".page-tab.broken")
    assert item.count() == 1 and item.locator("svg").count() == 1
    assert item.locator(".sr").inner_text().strip() == "(dashboards/x.yml, line 3: · No metric named nope.)"
    item.hover()
    assert page3.locator(".tip.dark").inner_text() == "dashboards/x.yml, line 3: · No metric named nope."
    # ml dev's own sidebar marks it the same way
    o4 = opened()
    _edit(o4.page, "**/api/dashboards", broken)
    o4.dashboard(site, "growth")
    item = o4.page.locator(".side-nav .nav-item.broken")
    assert item.count() == 1 and item.locator(".sr").inner_text().strip() == "(dashboards/x.yml, line 3: · No metric named nope.)"
    item.hover()
    assert o4.page.locator(".tip.dark").inner_text() == "dashboards/x.yml, line 3: · No metric named nope."
    assert o.errors == [] and o2.errors == [] and o3.errors == [] and o4.errors == []


def test_a_picked_currency_names_the_amounts(site, opened):
    """A metric whose amounts are in the picked currency (`currency: {dimension, default}`, 2.4.6):
    with EUR picked, the converted amounts show €, and dollars stay dollars."""
    o = opened()
    page = o.page
    page.goto(f"{site}/metrics")
    info = page.evaluate("fetch('/api/dashboards/currencies').then((r) => r.ok ? r.json() : null)")
    if not info:
        pytest.skip("the template has no currencies dashboard on this base")
    page.goto(f"{site}/dashboards/currencies?f.currency__code=EUR")
    page.wait_for_function(DRAWN, timeout=30_000)
    settle(page)
    converted = [name for name, metric in info["metrics"].items() if isinstance(metric.get("currency"), dict)]
    assert converted, "the dashboard has a metric in the picked currency"
    first = page.locator(".b-stat .stat-value").first.inner_text()
    assert first.startswith("€"), first
    table = page.locator(".b-table").first.inner_text()
    assert "€" in table and "$" in table  # converted in euros, spend in dollars
    assert o.errors == []


def test_the_explorer_names_a_picked_currency(site, opened):
    """The metric page's explorer follows the same rule as a dashboard (2.4.6): with EUR picked,
    a metric whose amounts are in the picked currency shows €."""
    o = opened()
    page = o.page
    page.goto(f"{site}/metrics")
    info = page.evaluate("fetch('/api/metrics/spend_converted').then((r) => r.ok ? r.json() : null)")
    if not info:
        pytest.skip("the template has no spend_converted on this base")
    page.goto(f"{site}/metrics/spend_converted?f.currency__code=EUR&show=table")
    page.locator(".explore-result table td").first.wait_for(timeout=30_000)
    cells = [cell for cell in page.locator(".explore-result table td").all_inner_texts() if cell.strip() not in ("", "–")]
    assert cells and all(cell.startswith("€") for cell in cells), cells[:5]
    assert o.errors == []


def test_the_persons_freshness_window_is_sent(site, opened):
    """The link's refresh= window goes with every block request (12.4.8); a window the server
    can't take is not sent; the Refresh button still sends true."""
    o = opened()
    page = o.page
    bodies = []
    page.on("request", lambda request: bodies.append(request.post_data_json)
            if request.method == "POST" and "/blocks/" in request.url else None)
    page.goto(f"{site}/dashboards/growth?refresh=6h")
    page.wait_for_function(DRAWN, timeout=30_000)
    settle(page)
    assert bodies and all(body.get("refresh") == "6h" for body in bodies), bodies[:3]
    bodies.clear()
    page.goto(f"{site}/dashboards/growth?refresh=%3Cb%3E")
    page.wait_for_function(DRAWN, timeout=30_000)
    settle(page)
    assert bodies and all("refresh" not in body for body in bodies), bodies[:3]
    assert o.errors == []


# ---- the mount hook and registered events (contract Part 11, D24: registerMount, registerEvent) ----

_SCRIPT = {"status": 200, "content_type": "text/javascript"}
MOUNT_PLUGIN = """
import { registerMount } from "./ml.js";
window.mounts = [];
registerMount((ctx) => {
  window.mounts.push({ keys: Object.keys(ctx).sort().join(","), root: ctx.root.className, apiBase: ctx.settings.apiBase,
    events: ctx.features.events, api: typeof ctx.client(ctx.signal).get, aborted: ctx.signal.aborted });
});
registerMount(() => { throw new Error("a mount hook that throws"); });
"""
EVENT_PLUGIN = """
import { registerEvent } from "./ml.js";
window.events = [];
registerEvent("dashboard-changed", (data, ctx) => window.events.push({ name: data.name, root: ctx.root.className, apiBase: ctx.settings.apiBase }));
registerEvent("hello", () => window.events.push({ name: "hello" }));
"""
_REGISTERED = "() => import('/assets/registry.js').then((m) => [m.mounts().length, m.events().map((e) => e.name)])"


def test_with_nothing_registered_the_mount_hook_and_events_change_nothing(site, opened):
    """No plug-in registers a mount hook or an event: the page draws as before, with its one stream.
    The MCP page's live log (mcp.js, which ml.js imports itself) is on that stream too."""
    o = opened()
    o.page.route("**/assets/plugins.js", lambda route: route.fulfill(body="export {};\n", **_SCRIPT))
    page = o.dashboard(site, "growth")
    assert page.evaluate(_REGISTERED) == [0, ["mcp-call", "hello"]]  # ml.js imports mcp.js, which registers its two events
    assert page.locator(".card").count() > 0
    assert page.locator(".side-nav").inner_text().split("\n")[0] == "Dashboards"
    assert page.locator(".side-nav > ul > li").count() == 2  # Dashboards and Metrics: nothing added to the sidebar
    assert page.locator(".status-slot > *").count() == 0  # and no line about a job
    assert len([url for url in o.requests if url.endswith("/api/events")]) == 1
    assert o.errors == []


def test_a_mount_hook_runs_once_with_the_pages_ctx(site, opened):
    o = opened()
    o.page.route("**/assets/plugins.js", lambda route: route.fulfill(body='import "./mount-plugin.js";\n', **_SCRIPT))
    o.page.route("**/assets/mount-plugin.js", lambda route: route.fulfill(body=MOUNT_PLUGIN, **_SCRIPT))
    page = o.dashboard(site, "growth")
    expected = [{"keys": "client,features,root,settings,signal", "root": "ml", "apiBase": "/api", "events": True, "api": "function", "aborted": False}]
    assert page.evaluate("window.mounts") == expected
    # another page, Refresh and Back are the same mount: the hook isn't called again
    page.locator(".side-nav").get_by_role("link", name="Metrics").click()
    page.wait_for_function("() => location.pathname === '/metrics'")
    page.locator(".side-nav [aria-current=page]", has_text="Metrics").wait_for()  # its page has come, which closes an open menu
    page.locator(".side").get_by_role("button", name="This computer").click()
    page.get_by_role("button", name="Refresh the numbers").click()
    page.go_back()
    page.wait_for_function(DRAWN, timeout=30_000)
    assert page.evaluate("window.mounts") == expected
    # a hook that throws is logged and stops nothing
    assert o.errors and all("a mount hook that throws" in error for error in o.errors), o.errors


def test_registered_events_come_on_the_pages_one_stream(own_site, opened):
    base, root = own_site
    o = opened()
    o.page.route("**/assets/plugins.js", lambda route: route.fulfill(body='import "./event-plugin.js";\n', **_SCRIPT))
    o.page.route("**/assets/event-plugin.js", lambda route: route.fulfill(body=EVENT_PLUGIN, **_SCRIPT))
    page = o.dashboard(base, "growth")
    page.wait_for_function("() => window.events.some((event) => event.name === 'hello')", timeout=15_000)
    file = root / "dashboards" / "growth.yml"
    file.write_text(file.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    page.wait_for_function("() => window.events.some((event) => event.name === 'growth')", timeout=15_000)
    assert {"name": "growth", "root": "ml", "apiBase": "/api"} in page.evaluate("window.events")
    page.wait_for_function(DRAWN, timeout=30_000)  # the page's own handler for the same event still redraws
    assert len([url for url in o.requests if url.endswith("/api/events")]) == 1
    assert o.errors == []


def _phrase_is(page, phrase: str) -> None:
    page.wait_for_function("(phrase) => { const root = document.getElementById('ml').shadowRoot; const node = root.querySelector('.date-preview:not(.loading) .phrase');"
                           " return node && node.textContent === phrase; }", arg=phrase)


def test_look_ahead_adds_days_after_today_to_the_range(site, opened):
    """The date popover looks both ways: "Look ahead" adds to whichever range is picked, a preset
    keeps it, and a range that looks ahead opens with both parts filled."""
    o = opened()
    page = o.dashboard(site, "growth")  # it shows a forecast, so there is something ahead to see
    trigger = page.locator(".date-trigger")
    trigger.click()
    pop = page.get_by_role("dialog", name="Dates")
    ahead = pop.get_by_role("group", name="Look ahead")
    names = ahead.locator(".seg").all_inner_texts()
    assert names == ["Off", "2 weeks", "1 month", "2 months", "3 months", "Other"]
    assert [ahead.locator(".seg").nth(i).get_attribute("aria-pressed") for i in range(6)] == ["true", "false", "false", "false", "false", "false"]
    assert ahead.locator(".date-ahead-note").is_hidden() and ahead.locator(".date-ahead-fields").is_hidden()
    # turned on: the preview asks the server, and Apply applies it
    ahead.get_by_role("button", name="2 months").click()
    _phrase_is(page, "last_90_days_and_next_2_months")
    assert pop.locator(".date-preview strong").inner_text() == "Last 90 days and next 2 months"
    assert pop.locator(".preset.on").inner_text().split("\n")[0] == "Last 90 days"  # the range up to today is still the preset's
    assert query(page) == ""
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == "?dates=last_90_days_and_next_2_months"
    trigger = page.locator(".date-trigger")
    assert trigger.text_content().startswith("Last 90 days + next 2 months")  # shorter on the button
    assert trigger.get_attribute("aria-label").startswith("Dates: Last 90 days and next 2 months")  # in full for a screen reader
    # opened again on a two-way range, both parts are filled; a preset keeps the look-ahead
    trigger.click()
    pop = page.get_by_role("dialog", name="Dates")
    ahead = pop.get_by_role("group", name="Look ahead")
    assert ahead.get_by_role("button", name="2 months").get_attribute("aria-pressed") == "true"
    assert pop.locator(".date-row.on .stepper-value").input_value() == "90" and pop.locator(".preset.on").inner_text().split("\n")[0] == "Last 90 days"
    pop.locator(".preset", has_text="Last 10 weeks").click()
    _phrase_is(page, "last_10_weeks_and_next_2_months")
    assert ahead.get_by_role("button", name="2 months").get_attribute("aria-pressed") == "true"
    assert pop.locator(".preset.on").inner_text().split("\n")[0] == "Last 10 weeks"
    # any count and unit: Other, typed
    ahead.get_by_role("button", name="Other").click()
    count = ahead.get_by_label("Ahead by")
    count.fill("5")
    ahead.get_by_label("Ahead in").select_option("weeks")
    _phrase_is(page, "last_10_weeks_and_next_5_weeks")
    count.press("ArrowUp")
    _phrase_is(page, "last_10_weeks_and_next_6_weeks")
    assert page.evaluate("document.getElementById('ml').shadowRoot.activeElement.getAttribute('aria-label')") == "Ahead by"
    ahead.get_by_role("button", name="Off").click()
    _phrase_is(page, "last_10_weeks")
    assert ahead.locator(".date-ahead-fields").is_hidden()
    assert o.errors == []


def test_look_ahead_opens_filled_and_is_off_for_dates_that_end_before_today(site, opened):
    o = opened()
    page = o.dashboard(site, "growth?dates=last_90_days_and_next_5_weeks")
    assert page.locator(".date-trigger").get_attribute("aria-label").startswith("Dates: Last 90 days and next 5 weeks")
    page.locator(".date-trigger").click()
    pop = page.get_by_role("dialog", name="Dates")
    ahead = pop.get_by_role("group", name="Look ahead")
    assert ahead.get_by_role("button", name="Other").get_attribute("aria-pressed") == "true"
    assert ahead.get_by_label("Ahead by").input_value() == "5" and ahead.get_by_label("Ahead in").input_value() == "weeks"
    assert pop.locator(".date-row.on .stepper-value").input_value() == "90"
    assert pop.locator(".date-preview .phrase").inner_text() == "last_90_days_and_next_5_weeks"
    # the previous month ends before today: nothing to add to, and the part says why
    pop.get_by_label("Which period").select_option("previous")
    _phrase_is(page, "previous_month")
    assert ahead.locator(".seg:disabled").count() == 6 and ahead.locator(".seg.on").inner_text() == "Off"
    assert ahead.locator(".date-ahead-note").inner_text() == "Pick dates that run to today to look ahead."
    assert ahead.locator(".date-ahead-fields").is_hidden()
    # back on a range that runs to today, what was picked is there again
    pop.get_by_label("Which period").select_option("this")
    _phrase_is(page, "this_month_and_next_5_weeks")
    assert ahead.locator(".seg:disabled").count() == 0 and ahead.get_by_role("button", name="Other").get_attribute("aria-pressed") == "true"
    assert o.errors == []


def test_look_ahead_is_left_out_where_nothing_is_forecast(site, opened):
    o = opened()
    page = o.dashboard(site, "channels")
    page.locator(".date-trigger").click()
    pop = page.get_by_role("dialog", name="Dates")
    pop.locator(".date-row").first.wait_for()
    assert pop.locator(".date-ahead").count() == 0
    assert "null" not in pop.inner_text()  # nothing is written where the part would be
    assert o.errors == []


def test_look_ahead_on_a_phone_gives_its_reason_in_place_of_choices_that_are_off(site, opened):
    o = opened(width=390, height=844)
    page = o.dashboard(site, "growth?dates=previous_month")
    page.locator(".date-trigger").click()
    sheet = page.get_by_role("dialog", name="Dates")
    ahead = sheet.get_by_role("group", name="Look ahead")
    # the previous month ends before today: the reason is there, and the six choices take no room
    assert ahead.locator(".date-ahead-note").inner_text() == "Pick dates that run to today to look ahead."
    assert ahead.locator(".seg:disabled").count() == 6 and ahead.locator(".seg").first.is_hidden()
    # a range that runs to today brings them back
    sheet.locator(".preset", has_text="This month").click()
    ahead.locator(".seg").first.wait_for()
    assert ahead.locator(".seg:disabled").count() == 0 and ahead.locator(".date-ahead-note").is_hidden()
    assert page.evaluate(SHORT) == []
    assert o.errors == []
