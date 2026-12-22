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
    assert area.locator(".card-foot .card-aside").inner_text() == "Open marker: week of 14 Dec, to date (5 of 7 days)"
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
    assert column.locator(".card-foot .card-aside").inner_text() == "Lighter column: week of 14 Dec, to date (5 of 7 days)"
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


def settle(page) -> None:
    """Every card has drawn its newest answer: none is loading, none is waiting on a pick."""
    page.wait_for_function("""() => {
      const cards = [...document.getElementById("ml").shadowRoot.querySelectorAll(".card")];
      return cards.length > 0 && cards.every((card) => card.dataset.state && !card.hasAttribute("aria-busy"));
    }""", timeout=30_000)
    page.wait_for_timeout(150)


def query(page) -> str:
    return page.evaluate("location.search")


def test_the_date_popover_sets_the_range_and_back_restores_it(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    trigger = page.locator(".date-trigger")
    assert trigger.inner_text().replace("\n", "") == "Last 90 days · 20 Sep – 18 Dec"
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
    assert trigger.inner_text().replace("\n", "") == "Last 90 days · 20 Sep – 18 Dec" and query(page) == ""
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == "?dates=last_10_weeks"
    assert trigger.inner_text().replace("\n", "") == "Last 10 weeks · 12 Oct – 18 Dec"
    assert page.locator(".b-stat .stat-note").first.inner_text() == "12 Oct – 18 Dec"
    # Back and Forward step through views
    page.go_back()
    settle(page)
    assert query(page) == "" and page.locator(".b-stat .stat-note").first.inner_text() == "20 Sep – 18 Dec"
    assert page.locator(".date-trigger").inner_text().replace("\n", "") == "Last 90 days · 20 Sep – 18 Dec"
    page.go_forward()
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
    assert "partial weeks" in page.locator(".b-line .card-foot").inner_text()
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
    assert pop.get_by_role("button", name="Include").count() == 0  # the server lists no not_in for this filter yet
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
    assert page.locator(".b-stat .stat-value").first.inner_text() != "725,212"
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
    page.goto(f"{site}/dashboards/channels?f.channel__group_name=Owned&op.channel__group_name=not_in_blank&m.spend=gt:5&op.brand__name=gt&s.top=10&w=abc")
    settle(page)
    assert label() == "Channel group: not Owned, no blanks"
    pop = pick([], clear=False)
    assert pop.get_by_role("button", name="Exclude").get_attribute("aria-pressed") == "true"
    assert sorted(pop.locator(".pick.on").all_inner_texts()) == ["(blank)", "Owned"]
    pop.get_by_text("Social").click()
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == ("?f.channel__group_name=Owned&f.channel__group_name=Social&op.channel__group_name=not_in_blank"
                           "&m.spend=gt%3A5&op.brand__name=gt&s.top=10&w=abc")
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
    import re
    assert re.fullmatch(r"ml-dev-logs-\d{4}-\d{2}-\d{2}-\d{4}\.json", saved.suggested_filename)
    logs = json.loads(Path(saved.path()).read_text())
    assert logs["project"] and isinstance(logs["lines"], list) and "failedRequests" in logs
    assert [e for e in o.errors if "500" not in e] == []


def test_the_top_bar_the_theme_and_the_build_line(site, opened):
    o = opened()
    page = o.dashboard(site, "growth")
    project = page.evaluate("fetch('/api/project').then((r) => r.json())")
    top = page.locator(".top")
    assert top.locator("nav").inner_text().split("\n") == ["Dashboards", "Metrics"]
    assert top.locator(".pill").inner_text() == project["source"]["label"]
    built = top.locator(".built").inner_text()
    assert built.startswith(project["source"]["verb"] + " ") and built[-6] == "," or built[-7] == ","
    top.locator(".built").hover()
    assert page.locator(".tip.dark").inner_text().endswith("ago") or page.locator(".tip.dark").inner_text() == "Just now"
    # the dashboards menu lists each with its file
    top.get_by_role("button", name="Dashboards: Dashboards").click()
    assert "dashboards/channels.yml" in page.get_by_role("option", name="Channels and brands").inner_text()
    page.get_by_role("option", name="Channels and brands").click()
    settle(page)
    assert page.url.endswith("/dashboards/channels") and page.locator("h1").inner_text() == "Channels and brands"
    # the theme: the system's until picked; the pick is saved and kept on a reload
    root = "document.getElementById('ml').shadowRoot.querySelector('.ml')"
    assert page.evaluate(f"{root}.dataset.theme") == "system"
    before = pixels(page, page.locator(".b-area"))
    page.get_by_role("button", name="Theme: System").click()
    page.get_by_role("option", name="Dark").click()
    assert page.evaluate(f"{root}.dataset.theme") == "dark"
    assert page.evaluate("localStorage.getItem('ml:/api:theme')") == "dark"
    assert page.evaluate("getComputedStyle(document.documentElement).backgroundColor") == "rgb(15, 17, 21)"
    page.wait_for_timeout(200)
    assert pixels(page, page.locator(".b-area")) != before  # the charts are drawn again in the new colours
    page.reload()
    settle(page)
    assert page.evaluate(f"{root}.dataset.theme") == "dark"
    assert page.get_by_role("button", name="Theme: Dark").count() == 1
    # Refresh runs every block again, skipping kept results, and keeps the view
    del o.requests[:]
    posted = []
    page.on("request", lambda r: posted.append(r.post_data_json) if "/blocks/" in r.url else None)
    page.get_by_role("button", name="Refresh").click()
    page.wait_for_timeout(300)
    settle(page)
    assert len(posted) == 5 and all(body == {"refresh": True} for body in posted)
    assert o.errors == []


def test_the_metrics_page_recent_explores_and_show_sql(site, opened):
    o = opened()
    page = o.page
    page.goto(f"{site}/metrics")
    page.locator(".metrics-table").wait_for()
    names = page.locator(".metrics-table .name-chip").all_inner_texts()
    assert {"gross_adds", "spend", "cpa", "predicted_gross_adds"} <= set(names)
    assert page.locator(".head .description").inner_text() == f"{len(names)} metrics, 1 predicted."
    assert "predicts gross_adds · held-out error" in page.locator(".predicted-row .predicted-badge").inner_text()
    # the search asks the server
    page.get_by_label("Search metrics").fill("spend")
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelectorAll('.metrics-table tbody tr').length === 1")
    assert any(url.endswith("/api/metrics?search=spend") for url in o.requests)
    assert page.locator(".head .description").inner_text() == f"1 of {len(names)} metrics matches “spend”."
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
    assert page.locator("h1").inner_text().split() == ["CPA", "cpa"]
    facts = page.locator(".facts-card").all_inner_texts()
    assert "Numerator" in facts[0] and "spend" in facts[0] and "Down is good" in facts[0]
    assert "marketing" in facts[1] and "brand__name" in facts[2]
    explore = page.locator(".explore-card")
    assert explore.locator(".date-trigger").inner_text().replace("\n", "") == "Last 10 weeks · 12 Oct – 18 Dec"
    assert explore.locator(".status").inner_text().startswith("10 rows · ")
    explore.get_by_role("button", name="Split by: Nothing").click()
    page.get_by_role("option", name="Brand", exact=True).click()
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelectorAll('.explore-result .legend button').length >= 5")
    assert query(page) == "?by=brand__name"
    explore.get_by_role("button", name="Table").click()
    assert explore.locator("thead th").all_inner_texts() == ["Week of", "Aurora", "Bolt", "Comet", "Delta", "Ember"]
    assert explore.locator("tbody tr").count() == 10 and explore.locator("tbody th").first.inner_text() == "12 Oct"
    assert query(page) == "?by=brand__name&show=table"
    # a filter
    explore.get_by_role("button", name="Filters: Add a filter").click()
    page.get_by_role("option", name="Channel group").click()
    pop = page.get_by_role("dialog", name="Channel group")
    pop.get_by_text("Social").click()
    pop.get_by_role("button", name="Apply").click()
    page.wait_for_function("() => location.search.includes('f.channel__group_name=Social')")
    page.wait_for_function("() => !document.getElementById('ml').shadowRoot.querySelector('.explore-result.stale')")
    assert explore.get_by_role("button", name="Channel group: Social").count() == 1

    # Show SQL: the SQL and the request, each to copy
    explore.get_by_role("button", name="Show SQL").click()
    panel = explore.locator(".sql-panel")
    panel.locator(".sql-code").wait_for()
    assert panel.get_by_role("tab").all_inner_texts() == ["SQL", "Request"]
    assert "SELECT" in panel.locator(".sql-code").inner_text().upper() and "brand__name" in panel.locator(".sql-code").inner_text()
    panel.get_by_role("tab", name="Request").click()
    request = json.loads(panel.locator(".sql-code").inner_text())
    assert request["metrics"] == ["cpa"] and "brand__name" in request["groupBy"]
    assert panel.get_by_role("button", name="Copy").count() == 1

    # Recent explores: the last ones, newest first, kept in this browser
    recent = page.locator(".recent-card .recent")
    assert recent.first.inner_text().split("\n")[:2] == ["CPA by Brand", "Last 10 weeks · week · Channel group Social"]
    assert recent.count() == 3 and "on" in recent.first.get_attribute("class")
    stored = json.loads(page.evaluate("localStorage.getItem('ml:/api:explores')"))
    assert len(stored) == 3 and stored[0]["url"].startswith("/metrics/cpa?")
    recent.nth(2).click()  # the first explore: no split, a line
    page.locator(".explore-result canvas").wait_for()
    assert query(page) == "" and page.locator(".explore-card .seg.on", has_text="Line").count() == 1
    for n in range(12):  # never more than 10 are kept
        page.goto(f"{site}/metrics/spend?dates=last_{n + 2}_days&grain=day")
        page.locator(".explore-result canvas").wait_for()
    assert page.locator(".recent-card .recent").count() == 10

    # on a dashboard, each block's footer has Show SQL too, with one entry for each query
    o.dashboard(site, "growth")
    table = page.locator(".b-table")
    table.get_by_role("button", name="Show SQL").click()
    table.locator(".sql-code").wait_for()
    queries = table.locator(".sql-queries button").all_inner_texts()
    assert queries[0] == "Rows" and "Totals" in queries
    table.get_by_role("button", name="Hide SQL").click()
    assert table.locator(".sql-panel").count() == 0
    assert o.errors == []


def test_facets_are_drawn_as_chips_when_the_server_sends_them(site, opened):
    o = opened()
    page = o.page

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
    assert page.locator(".date-trigger").inner_text().replace("\n", "") == "Last 90 days · 20 Sep – 18 Dec"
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
    assert page.locator(".top .built").inner_text() == f"{project['source']['verb']} {shown}"
    assert o.errors == []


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
    # the drawer: the dashboards with their files, Metrics, the theme, the source chip and the build line
    page.get_by_role("button", name="Menu").click()
    drawer = page.get_by_role("dialog", name="Menu")
    assert "Growth overview\ndashboards/growth.yml" in drawer.inner_text() and drawer.locator(".pill").count() == 1
    assert "on" in drawer.locator(".drawer-dashboard", has_text="Growth overview").get_attribute("class")
    assert page.evaluate(SHORT) == []
    drawer.get_by_role("link", name="Metrics").click()
    page.locator(".metrics-table").wait_for()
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
    page.locator(".banner").wait_for(timeout=15_000)
    assert page.locator(".banner").inner_text() == "pipeline/ changed. Run ml build to apply."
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

HOSTED = """() => {
  const root = document.getElementById("host")?.shadowRoot;
  const cards = root ? [...root.querySelectorAll(".card")] : [];
  return cards.length > 0 && cards.every((card) => card.dataset.state && !card.hasAttribute("aria-busy"));
}"""


def test_the_page_mounts_in_a_host(site, opened):
    """2.5.8: the cloud mounts the same module in its own shadow root, owns the address and saves the theme."""
    o = opened()
    page = o.dashboard(site, "growth")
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
    # refresh() keeps the view
    page.evaluate("window.handle.refresh()")
    page.wait_for_timeout(200)
    page.wait_for_function(HOSTED)
    assert "Last 10 weeks" in page.locator("#host .date-trigger").inner_text()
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
    # unmount leaves nothing behind
    page.locator("#host .date-trigger").click()
    page.evaluate("window.handle.unmount()")
    assert page.evaluate(f"{root}.childElementCount") == 0
    assert [e for e in o.errors if "500" not in e] == []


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
    assert page.locator(".top .built").count() == 0 and page.locator(".top .pill").count() == 1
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

    def paged(route):
        response = route.fetch()
        body = response.json()
        every = body["metrics"]
        second = "cursor=two" in route.request.url
        body.update(metrics=every[2:4] if second else every[:2], total=len(every), nextCursor=None if second else "two")
        route.fulfill(response=response, json=body)
    page.route("**/api/metrics*", paged)
    page.goto(f"{site}/metrics")
    page.locator(".metrics-table").wait_for()
    total = page.evaluate("fetch('/api/metrics').then((r) => r.json()).then((b) => b.total)")
    assert page.locator(".metrics-table tbody tr").count() == 2
    assert page.locator(".head .description").inner_text() == f"Showing 2 of {total} metrics."
    page.get_by_role("button", name="Show more").click()
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelectorAll('.metrics-table tbody tr').length === 4")
    assert any(url.endswith("/api/metrics?cursor=two") for url in o.requests)
    assert page.locator(".head .description").inner_text() == f"Showing 4 of {total} metrics."
    assert page.get_by_role("button", name="Show more").count() == 0
    assert o.errors == []
