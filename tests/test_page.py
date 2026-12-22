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
- calendar days stay the same days in Pacific/Kiritimati and America/Los_Angeles.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
from pathlib import Path

import pytest

from metric_layer import colors as py_colors
from metric_layer.build import build
from metric_layer.project import load_project
from test_web import free_port, start_ml_dev, wait_for

pytestmark = pytest.mark.browser

FIXTURES = Path(__file__).parent / "fixtures" / "dashboards"
TEMPLATE = Path(__file__).parents[1] / "src" / "metric_layer" / "template" / "dashboards"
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


def _launch(playwright):
    named = os.environ.get("ML_BROWSER_EXECUTABLE")
    if named:
        return playwright.chromium.launch(executable_path=named)
    try:
        return playwright.chromium.launch()
    except Exception:  # the cached Chromium is older than this Playwright asks for
        cache = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or Path.home() / "Library/Caches/ms-playwright")
        if not cache.is_dir():
            cache = Path.home() / ".cache/ms-playwright"
        found = sorted(cache.glob("chromium_headless_shell-*/*/*headless-shell*")) + sorted(cache.glob("chromium-*/*/chrome"))
        found = [p for p in found if p.is_file() and os.access(p, os.X_OK)]
        if not found:
            raise
        return playwright.chromium.launch(executable_path=str(found[-1] if "headless" in found[-1].name else found[0]))


@pytest.fixture(scope="session")
def browser():
    sync_api = pytest.importorskip("playwright.sync_api", reason="run with: uv run --with playwright pytest -m browser")
    with sync_api.sync_playwright() as playwright:
        chromium = _launch(playwright)
        yield chromium
        chromium.close()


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
    for fixture in FIXTURES.glob("*.yml"):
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
    """every_option.yml sets each block type and option of the first pass at least once."""
    text = (FIXTURES / "every_option.yml").read_text()
    for needle in ("stat:", "line:", "area:", "column:", "bar:", "table:", "footnote:", "sparkline: true",
                   "sparkline: {grain", "compare: previous_year", "compare: none", "note:", "label:", "by: brand__name",
                   "y_zero: false", "forecast_style: area", "limit:", "stack: true", "stack: percent", "stack: false",
                   "sort: desc", "sort: asc", "sort: label", "sublabel:", "totals: true", "totals: false",
                   "by: [channel__group_name, channel__name]", "{sparkline: gross_adds", "subtitle:", "dates:",
                   "grain:", "filters: []", "legend: false", "grid:", "axes:", "labels: true", "labels: percent",
                   "decimals:", "ticks:", "opacity:", "colors:", "colors: each", "x: brand__name", "right: [cpa]",
                   "right_type: line", "right_type: area", "right_by:", "right_stack:", "forecast_note: false"):
        assert needle in text, needle


@pytest.mark.parametrize("scheme", ["light", "dark"])
@pytest.mark.parametrize("name", [*TEMPLATE_DASHBOARDS, "every_option"])
def test_every_block_renders(site, opened, name, scheme):
    o = opened(scheme=scheme)
    page = o.dashboard(site, name)
    cards = page.locator(".card")
    assert cards.count() >= 5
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


def test_growth_draws_what_the_boards_show(site, opened):
    page = opened().dashboard(site, "growth")
    stats = page.locator(".b-stat")
    assert stats.count() == 4
    first = stats.nth(0)
    assert first.locator(".stat-head").inner_text().split("\n") == ["Gross adds", "20 Sep – 18 Dec"]
    assert first.locator(".stat-value").inner_text() == "725,212"
    assert first.locator("svg.spark path").count() == 1
    assert first.locator("svg.spark circle:not(.whole)").count() == 1  # the week to date: an open marker
    assert "vs previous 90 days" in first.locator(".change").inner_text()
    assert "22 Jun – 19 Sep" in first.inner_text()
    assert stats.nth(1).locator(".stat-value").inner_text() == "$18.8M"  # stats are compact
    assert stats.nth(2).locator(".stat-note").inner_text() == "Spend ÷ gross adds"
    # a predicted metric: dashed outline, the Predicted key, the forecast window and both held-out errors
    predicted = stats.nth(3)
    assert "predicted" in predicted.get_attribute("class")
    assert predicted.evaluate("(card) => getComputedStyle(card).borderTopStyle") == "dashed"
    assert predicted.locator(".predicted-key").inner_text() == "Predicted"
    text = predicted.inner_text()
    assert "Held-out error" in text and "a day" in text and "over 14 days" in text
    assert "19 Dec 2026 – 1 Jan 2027" in text

    line = page.locator(".b-line")
    assert line.locator("h2").inner_text() == "Gross adds, actual and predicted"
    assert [b.strip() for b in line.locator(".legend button:not(.reset)").all_inner_texts()] == ["Gross adds", "Predicted · weekday average"]
    assert line.locator(".legend .key.dash").count() == 1  # the prediction's key is dashed
    assert line.locator(".regions").inner_text().split("\n") == ["Actual", "Predicted to 1 Jan 2027"]
    assert "Held-out error" in line.locator(".chips").inner_text()

    table = page.locator(".b-table")
    assert table.locator("thead th").all_inner_texts()[0] == "Brand"
    assert table.locator("tbody tr").count() == 5
    assert table.locator("tbody tr").first.locator("th").inner_text() == "Ember"  # sort: -gross_adds
    assert table.locator("tbody svg.spark").count() == 5
    assert table.locator("tbody td.predicted").count() == 5 and table.locator("thead .key.dash").count() == 1
    assert table.locator("tfoot th").inner_text() == "Total"
    assert table.locator("tfoot td").nth(1).inner_text() == "725,212"  # the stat and the total agree
    assert table.locator("tbody td").nth(2).inner_text() == "$5,346,762"  # tables are full, not compact
    # a header sorts the rows on the page
    table.get_by_role("button", name="CPA").click()
    assert table.locator("thead th[aria-sort=descending]").inner_text().startswith("CPA")
    assert table.locator("tbody tr").first.locator("th").inner_text() == "Aurora"
    table.get_by_role("button", name="Brand").click()
    assert [r.split("\t")[0].strip() for r in table.locator("tbody tr").all_inner_texts()] == ["Aurora", "Bolt", "Comet", "Delta", "Ember"]

    bars = page.locator(".b-bar .bar-row")
    assert bars.count() == 5
    assert bars.first.locator(".bar-label").inner_text() == "Social · 3 channels"
    assert bars.first.locator(".bar-value").inner_text() == "267,647"
    assert bars.first.locator(".bar-fill").evaluate("(n) => n.style.width") == "100%"

    # the footnote: the file's text, the forecast's line and where the numbers come from
    note = page.locator(".b-footnote")
    assert "The forecast is a weekday average of each brand's history." in note.inner_text()
    forecast = note.locator(".forecast-note").inner_text()
    assert forecast.startswith("Predicted gross adds is a weekday average, trained on data up to 18 Dec. Over the 14 held-out days")
    assert note.locator(".provenance").inner_text().startswith("dashboards/growth.yml · local · duckdb · built ")


# ---- tooltips, legends, partial periods -----------------------------------------------------------


def test_tooltips_and_the_legend_on_a_time_chart(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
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
    assert chart.locator(".tip").inner_text().split("\n")[1] == "Predicted · weekday average"
    page.mouse.move(5, 5)
    page.wait_for_timeout(150)

    # the legend: hovering highlights, clicking isolates, Reset brings everything back
    actual = card.get_by_role("button", name="Gross adds", exact=True)
    predicted = card.get_by_role("button", name="Predicted · weekday average")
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
    assert area.locator(".card-foot").inner_text().split("\n")[-1] == "Open marker: week of 14 Dec, to date (5 of 7 days)"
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
    assert column.locator(".card-foot").inner_text().split("\n")[-1] == "Lighter column: week of 14 Dec, to date (5 of 7 days)"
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
    page = o.dashboard(site, "every_option")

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
        body["metrics"]["gross_adds"].update(good="up")  # set by an admin
        body["metrics"]["spend"].update(good="down", goodGuessed=True)  # ml's guess from the name
        body["metrics"]["cpa"].update(good="down")
        body["metrics"]["cpa"].pop("goodGuessed", None)

    def block(index, compare):
        def change(body):
            body["compare"].update(compare)
        _edit(o.page, f"**/api/dashboards/growth/blocks/{index}", change)

    _edit(o.page, "**/api/dashboards/growth", describe)
    block(0, {"change": 0.011, "direction": "better"})
    block(1, {"change": 0.042, "direction": "worse", "guessed": True})
    block(2, {"change": -0.004, "direction": "better"})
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
    _edit(o.page, "**/api/dashboards/growth", lambda body: body["metrics"]["cpa"].update(good="down"))
    _edit(o.page, "**/api/dashboards/growth/blocks/2", lambda body: body["compare"].update(change=0.03, direction="worse"))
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
    page = o.dashboard(html_site, name)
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
    page = o.dashboard(site, "growth")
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
    assert "Sun 20 Sep" in titles([0.02, 0.025, 0.03, 0.035])  # the range's first day, at the left edge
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
    assert page.locator(".b-stat .stat-value").first.inner_text() == "725,212"
    # the browser logs the 422 itself; the page adds nothing of its own
    assert [e for e in o.errors if "422" not in e] == []
