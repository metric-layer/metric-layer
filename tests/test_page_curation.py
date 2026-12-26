"""The catalog on the page, in a real browser (track PD5+: Part 11's D25, Part 12's NEW-5 and NEW-14).

Run with:  uv run --with playwright pytest tests/test_page_curation.py -m browser

`ml dev` serves a copy of the built template (9 metrics, 4 featured, 3 categories, 13 models
and seeds) and a copy of the 500-metric big_catalog project, and Chromium opens them.
ML_TODAY is 2026-12-18 (conftest). Every test runs at 1280 and 390 px, in light and in dark,
and ends with no console error. As in test_page.py, when Playwright's package is newer than
the Chromium in its cache, the newest cached headless Chromium is used, or the one
ML_BROWSER_EXECUTABLE names.

What is here:
- the Metrics list of a small project is just the list: four columns under category headings,
  a bookmark on the featured ones, nothing yellow; a filter in its link can be cleared;
- long names wrap, descriptions take two lines, markup stays text;
- a big project opens on Featured, with the side list (one Showing menu in narrow space);
- search ranks, marks, and says why ("synonym: signups booked"); `/`, the arrows and Enter;
- one Filter button in plain words; `+60` opens every dimension, with a search; pages of 50;
- a metric's page: the folded rows (Used in, Related metrics, Ask for it's example with Copy), the badges;
- the shared picker (mounted from a test-only page, the way test_page.py serves its plug-in):
  it opens on Featured, All metrics is one click away, the keyboard, the format lock;
- the Tables tab of Developers: the list under a heading for each kind, its side list and its search; a
  table's page: where it sits, the metrics counted from it, its columns by what they are for,
  the file's Copy path, and the sections other tracks register.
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


def facts_of(page) -> list[list[str]]:
    """The strip of facts under a thing's description: its lines (what it is, where it is), each fact as "Caption: what it says"."""
    return page.evaluate(f"""() => [...{ROOT}.querySelectorAll(".thing-page .about .about-line")].map((line) => [...line.querySelectorAll(".about-cell")].map((cell) =>
      cell.querySelector("dt").textContent + ": " + cell.querySelector("dd").innerText.replace(/\\s+/g, " ").trim()))""")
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
    return page.evaluate(f"[...{ROOT}.querySelectorAll('.mlist .mrow')].map((row) => row.dataset.name)")


def listed(page, count: int) -> None:
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.mlist .mrow').length === {count}")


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


# ---- the Metrics list: a small project is just the list -------------------------------------


COLUMNS = ["Metric", "Description", "How it's calculated", "Group by"]
EVIL = "<img src=x onerror=alert(1)>"
# Every colour drawn inside the page (not the frame around it) whose hue is a yellow or a gold.
YELLOWS = f"""(() => {{
  const main = {ROOT}.querySelector('.catalog-box').parentElement, bad = [];
  for (const node of main.querySelectorAll('*')) {{
    const style = getComputedStyle(node);
    for (const property of ['color', 'backgroundColor', 'borderTopColor', 'fill', 'stroke']) {{
      const found = /^rgba?\\((\\d+), (\\d+), (\\d+)(?:, ([\\d.]+))?\\)/.exec(style[property]);
      if (!found || found[4] === '0') continue;
      const [r, g, b] = [Number(found[1]), Number(found[2]), Number(found[3])];
      const max = Math.max(r, g, b), min = Math.min(r, g, b);
      if (max === min || (max - min) / max < 0.25) continue;
      const hue = ((max === r ? ((g - b) / (max - min)) % 6 : max === g ? (b - r) / (max - min) + 2 : (r - g) / (max - min) + 4) * 60 + 360) % 360;
      if (hue >= 33 && hue <= 70) bad.push(`${{node.className}} ${{property}} ${{style[property]}}`);
    }}
  }}
  return bad;
}})()"""


def split_names(metric: dict) -> list[str]:
    """What the list says a metric can be split by: no keys, no time, each name once."""
    found: list[str] = []
    for dimension in metric["dimensions"]:
        name = dimension.get("label") or dimension["name"]
        if dimension["kind"] not in ("entity", "time") and name not in found:
            found.append(name)
    return found


def wide(page) -> bool:
    """Is there room for the columns? In narrow space each metric is a short stack, without Group by."""
    return page.locator(".mlist .m-split").first.is_visible()


def show(page, value: str) -> None:
    """Picks Featured ("featured"), All metrics ("all") or a category: beside the list, or in the Showing menu."""
    if page.locator(".rail").is_visible():
        page.locator(f".rail .rail-item[data-value='{value}']").click()
        return
    page.locator(".showing-pick").click()
    label = {"featured": "Featured", "all": "All metrics"}.get(value, value)
    page.get_by_role("listbox", name="Which metrics to list").get_by_role("option", name=re.compile(f"^{re.escape(label)}")).click()


def showing(page) -> str:
    """What the side list (or the Showing menu) says is listed."""
    if page.locator(".rail").is_visible():  # a kind and a folder can both be picked: "Facts in core"
        return " in ".join(page.locator(".rail .rail-item[aria-current=true] .rail-text").all_inner_texts())
    return page.locator(".showing-pick").get_attribute("aria-label").removeprefix("Showing: ")


def test_a_small_project_is_just_the_list(site, opened):
    o, page = opened, opened.page
    page.goto(f"{site}/metrics")
    listed(page, 9)
    found = api(site, "/metrics")
    assert names(page) == [metric["name"] for metric in found["metrics"]]  # the server's order: categories, the featured first
    assert names(page)[:3] == ["gross_adds", "predicted_gross_adds", "gross_billings"]
    assert page.evaluate(f"{ROOT}.querySelector('link[data-ml-catalog]') !== null")
    assert location(page) == "/metrics" and theme(page) == o.scheme
    assert page.locator(".category-name").all_text_contents() == ["Growth", "Marketing", "Currencies"]
    # nothing but the list: no search box, counts, tiles, switch, side list, filters or hints
    for gone in (".finder", ".rail", ".showing-pick", ".add-filter", ".tiles", ".set-switch", ".key-hints", ".catalog-note", ".chosen", ".count-chip", ".pager"):
        assert page.locator(gone).filter(visible=True).count() == 0, gone
    assert page.get_by_label("Search metrics").is_hidden()
    assert squash(page.locator(".head").inner_text()) == "Metrics"

    # a table for screen readers: four columns, a row for each heading and each metric
    table = page.get_by_role("table", name="All metrics")
    assert table.get_by_role("columnheader").all_inner_texts() == COLUMNS
    assert table.get_by_role("row").count() == 1 + 3 + 9 and table.get_by_role("rowheader").count() == 9
    by_name = {metric["name"]: metric for metric in found["metrics"]}
    for name in ("cpa", "gross_adds", "spend_converted"):
        row, metric = page.locator(f".mrow[data-name='{name}']"), by_name[name]
        assert row.get_by_role("link", name=metric["label"]).get_attribute("href") == f"/metrics/{name}"
        assert squash(row.locator(".m-desc").text_content()) == metric["description"]
        assert squash(row.locator(".m-calc").text_content()) == metric["expression"]
        can = split_names(metric)
        more = f" +{len(can) - 2}" if len(can) > 2 else ""
        assert squash(row.locator(".m-split").text_content()) == ", ".join(can[:2]) + more
    assert page.locator(".mlist .m-split").first.is_visible() == (not o.phone)
    # the columns that left are on a metric's page: no kind, format, dashboards, name in the files, tags
    assert page.locator(".mlist .name-chip, .mlist .format-chip, .mlist .mono-link, .mlist .tag-chip, .mlist .category-chip").count() == 0

    # a bookmark on the featured ones, in the second colour, saying where the setting comes from; nothing on the others
    marks = page.locator(".mlist .bookmark.on")
    assert set(marks.evaluate_all("(all) => all.map((each) => each.closest('.mrow').dataset.name)")) == FEATURED
    assert set(marks.evaluate_all("(all) => all.map((each) => each.getAttribute('aria-label'))")) == {"Featured"}
    mark = page.locator(".mrow[data-name='gross_adds'] .bookmark")
    assert mark.get_attribute("role") == "img" and mark.get_attribute("title") == "Bookmarked in catalog.yml"
    assert mark.evaluate("(node) => node.tagName") == "SPAN"  # an indicator, not a button
    assert page.locator(".mrow[data-name='gross_billings']").get_by_role("img").count() == 0
    assert page.locator(".mlist .star").count() == 0 and page.locator(".mlist svg path").count() == 4
    second = page.evaluate(f"""(() => {{
      const probe = document.createElement('span');
      probe.style.color = 'var(--second)';
      {ROOT}.querySelector('.catalog-box').append(probe);
      const colour = getComputedStyle(probe).color;
      probe.remove();
      return colour;
    }})()""")
    assert mark.locator("path").evaluate("(path) => getComputedStyle(path).fill") == second
    assert page.evaluate(YELLOWS) == []

    # a forecast wears the small dashed tag, and with no description says what its method does
    forecast = page.locator(".mrow[data-name='predicted_gross_adds']")
    assert forecast.locator(".forecast-tag").inner_text() == "Predicted"
    assert forecast.locator(".forecast-tag").evaluate("(node) => getComputedStyle(node).borderTopStyle") == "dashed"
    assert page.locator(".mlist .forecast-tag").count() == 1
    predicted = by_name["predicted_gross_adds"]
    assert predicted["methodNote"] and predicted["methodNote"].startswith("Each ")
    assert squash(forecast.locator(".m-desc").text_content()) == (predicted["description"] or predicted["methodNote"])
    assert all(metric["methodNote"] is None for metric in found["metrics"] if not metric["predicted"])
    assert fits(o)

    # the keyboard, without hints on screen: the arrows move the outline, Enter opens; `/` has no box to go to
    page.keyboard.press("/")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    assert page.evaluate(f"{ROOT}.querySelector('.mrow.active')?.dataset.name") == names(page)[1]
    page.keyboard.press("Enter")
    page.wait_for_function("() => location.pathname === '/metrics/predicted_gross_adds'")
    page.go_back()
    listed(page, 9)
    # a press anywhere on a row opens its metric
    if not o.phone:
        page.locator(".mrow[data-name='cpa'] .m-desc").click()
        page.wait_for_function("() => location.pathname === '/metrics/cpa'")
        page.go_back()
        listed(page, 9)
    assert location(page) == "/metrics"
    assert o.errors == []


def test_a_small_project_with_a_filter_in_its_link_says_how_to_see_everything(site, opened):
    o, page = opened, opened.page
    # an old link that says All metrics is the whole list, with nothing to clear
    page.goto(f"{site}/metrics?set=all")
    listed(page, 9)
    assert page.locator(".chosen").is_hidden()
    # a filter: what is left out, a chip that takes it away, and a way back to everything
    page.goto(f"{site}/metrics?kind=ratio")
    listed(page, 1)
    assert names(page) == ["cpa"]
    chosen = page.locator(".chosen")
    assert squash(chosen.locator(".chosen-count").inner_text()) == "Showing 1 of 9 metrics"
    assert chosen.locator(".filter-chip").all_inner_texts() == ["How it's made: One metric divided by another"]
    assert page.get_by_label("Search metrics").is_hidden() and page.locator(".add-filter").count() == 0
    chosen.get_by_role("button", name="Remove How it's made: One metric divided by another").click()
    listed(page, 9)
    assert location(page) == "/metrics" and page.locator(".chosen").is_hidden()
    page.go_back()
    listed(page, 1)
    # the featured ones only, a category and a tagless search: each link still draws what it drew
    page.goto(f"{site}/metrics?set=featured")
    listed(page, 4)
    assert set(names(page)) == FEATURED
    assert page.locator(".chosen .filter-chip").all_inner_texts() == ["Featured only"]
    assert page.locator(".category-name").all_text_contents() == ["Growth", "Marketing"]  # Currencies has nothing featured
    page.get_by_role("button", name="Show all 9 metrics").click()
    listed(page, 9)
    assert location(page) == "/metrics"
    page.goto(f"{site}/metrics?category=Marketing&format=currency")
    inside = api(site, "/metrics?category=Marketing&format=currency")
    listed(page, inside["total"])
    assert names(page) == [metric["name"] for metric in inside["metrics"]]
    assert page.locator(".chosen .filter-chip").all_inner_texts() == ["Category: Marketing", "Shown as: Money"]
    assert page.locator(".category-name").count() == 0  # one category: no headings
    box = page.locator(".chosen .filter-chip").first.evaluate("(chip) => { const box = chip.getBoundingClientRect(), more = getComputedStyle(chip, '::after'); return box.height - parseFloat(more.top) - parseFloat(more.bottom); }")
    assert box >= 44  # a finger's target
    page.goto(f"{site}/metrics?search=spend")
    found = api(site, "/metrics?search=spend")
    listed(page, found["total"])
    assert names(page) == [metric["name"] for metric in found["metrics"]] and names(page)[0] == "spend"  # ranked, as the server ranks
    assert page.locator(".chosen .filter-chip").all_inner_texts() == ["Search: spend"]
    assert page.locator(".category-name").count() == 0 and page.locator(".mrow[data-name='spend'] mark").count() >= 1
    assert page.evaluate(YELLOWS) == []
    page.get_by_role("button", name="Show all 9 metrics").click()
    listed(page, 9)
    assert location(page) == "/metrics"
    assert fits(o) and o.errors == []


def _nothing_featured(route):
    response = route.fetch()
    body = response.json()
    if "featured=true" in route.request.url:
        body.update(metrics=[], total=0)
    body["featured"] = 0
    body["facets"]["featured"] = [["true", 0], ["false", sum(n for _, n in body["facets"]["featured"])]]
    for metric in body["metrics"]:
        metric.update(featured=False, featuredFrom=None)
    route.fulfill(response=response, json=body)


def test_nothing_featured_lists_every_metric_without_bookmarks(site, big_site, opened):
    o, page = opened, opened.page
    page.route("**/api/metrics?*", _nothing_featured)
    page.goto(f"{site}/metrics")
    listed(page, 9)
    assert page.locator(".mlist .bookmark.on").count() == 0 and page.locator(".mlist").get_by_role("img").count() == 0
    # a big project opens on every metric, and has no Featured beside the list
    page.goto(f"{big_site}/metrics")
    listed(page, 50)
    assert location(page) == "/metrics" and showing(page) == "All metrics"
    assert page.locator(".rail .rail-item[data-value='featured']").count() == 0
    assert page.get_by_role("table", name="All metrics").count() == 1
    # an old link to Featured lists every metric too, as it did
    page.goto(f"{big_site}/metrics?set=featured")
    listed(page, 50)
    assert o.errors == []


def test_long_names_wrap_descriptions_take_two_lines_and_markup_stays_text(site, opened):
    o, page = opened, opened.page
    name = "Net revenue retained per returning customer, after refunds, in USD"
    long = " ".join(["All sales, counted on the day the order was placed, with cancelled and test orders left out."] * 4)
    assert len(name) >= 66 and len(long) > 300
    alerts: list[str] = []
    page.on("dialog", lambda dialog: (alerts.append(dialog.message), dialog.dismiss()))

    def edit(route):
        response = route.fetch()
        body = response.json()
        by_name = {metric["name"]: metric for metric in body["metrics"]}
        by_name["gross_adds"].update(label=name, description=long, expression=long)
        by_name["spend"].update(label=EVIL, description=EVIL, expression=EVIL)
        by_name["spend"]["dimensions"] = [{"name": "x", "label": EVIL, "kind": "category"}, *by_name["spend"]["dimensions"]]
        by_name["cpa"].update(description="")
        route.fulfill(response=response, json=body)
    page.route("**/api/metrics?*", edit)
    page.goto(f"{site}/metrics")
    listed(page, 9)
    # a long name wraps and is never cut
    row = page.locator(".mrow[data-name='gross_adds']")
    link = row.locator(".metric-link")
    assert link.inner_text() == name
    lines = link.evaluate("(node) => node.getClientRects().length")
    assert lines >= 2
    assert link.evaluate("(node) => { const style = getComputedStyle(node); return [style.textOverflow, style.webkitLineClamp]; }") == ["clip", "none"]
    assert row.evaluate("(node) => node.scrollWidth <= node.clientWidth")
    # a description takes two lines and a calculation three; the whole text is in the title
    for cell, most in ((".m-desc .clamp", 2), (".m-calc .clamp", 3)):
        clamp = row.locator(cell)
        assert clamp.get_attribute("title") == long and clamp.text_content() == long
        height, line = clamp.evaluate("(node) => [node.getBoundingClientRect().height, parseFloat(getComputedStyle(node).lineHeight)]")
        assert height <= most * line + 1 and clamp.evaluate("(node) => node.scrollHeight > node.clientHeight")
    # no description: no filler text
    assert page.locator(".mrow[data-name='cpa'] .m-desc").text_content() == ""
    # markup in a name, a description, a calculation or a dimension is text
    evil = page.locator(".mrow[data-name='spend']")
    assert evil.locator(".metric-link").inner_text() == EVIL
    assert evil.locator(".m-desc").text_content() == EVIL and evil.locator(".m-calc").text_content() == EVIL
    assert EVIL in evil.locator(".m-split").text_content()
    assert page.locator(".mlist img").count() == 0 and alerts == []
    assert evil.evaluate("(node) => node.dataset.label") == EVIL
    assert fits(o) and o.errors == []


# ---- a big project: search, the side list, Filter, pages (the 500-metric project) --------------


def test_a_big_project_opens_on_featured_and_the_side_list_narrows(big_site, opened):
    o, page = opened, opened.page
    page.goto(f"{big_site}/metrics")
    whole = api(big_site, "/metrics?limit=1")
    featured = api(big_site, "/metrics?featured=true")
    assert whole["all"] > 400 and 0 < featured["total"] < 20
    listed(page, featured["total"])
    # the counts beside the list are asked for once it is drawn
    page.wait_for_function(f"(n) => {ROOT}.querySelector('.rail-item')?.textContent.trim().endsWith(n)", arg=str(featured["total"]))
    assert names(page) == [metric["name"] for metric in featured["metrics"]]
    assert location(page) == "/metrics" and showing(page) == "Featured"
    assert page.locator(".mlist .bookmark.on").count() == featured["total"]
    assert page.locator(".category-name").count() == 0  # a short list: no headings
    assert page.get_by_role("table", name="Featured metrics").count() == 1
    # search leads, and says how many metrics it searches; one Filter button
    search = page.get_by_label("Search metrics")
    assert search.is_visible() and search.get_attribute("placeholder") == ("Find a metric" if o.phone else f"Find any of {whole['all']:,} metrics")
    assert page.get_by_role("button", name="Filter").count() == 1
    for gone in (".tiles", ".set-switch", ".key-hints", ".catalog-note", ".facet-chip", ".facet-switch"):
        assert page.locator(gone).count() == 0, gone
    categories = [[name, n] for name, n in whole["facets"]["categories"]]
    assert [name for name, _ in categories] == whole["categories"] and len(categories) >= 4
    rail = page.locator(".rail")
    if rail.is_visible():
        # beside the list: Featured, All metrics, then every category with its count
        assert page.locator(".showing-pick").is_hidden()
        assert [squash(text) for text in rail.locator(".rail-item").all_inner_texts()] == [
            f"Featured {featured['total']}", f"All metrics {whole['total']}", *[f"{name} {n}" for name, n in categories]]
        assert rail.locator(".rail-label").text_content() == "Categories"
        assert rail.locator(".rail-item[aria-current=true]").count() == 1
        assert rail.locator(".rail-item .bookmark.on").count() == 1
        assert rail.evaluate("(node) => getComputedStyle(node).position") == "sticky"
    else:
        # in narrow space the same choices are one menu
        pick = page.locator(".showing-pick")
        assert squash(pick.inner_text()) == f"Showing Featured {featured['total']}"
        assert pick.evaluate("(node) => node.getBoundingClientRect().height") >= 44
        pick.click()
        options = page.get_by_role("listbox", name="Which metrics to list").get_by_role("option")
        assert [squash(text) for text in options.all_inner_texts()] == [
            f"Featured {featured['total']}", f"All metrics {whole['total']}", *[f"{name} {n}" for name, n in categories]]
        assert options.first.get_attribute("aria-selected") == "true"
        page.keyboard.press("Escape")
    assert o.phone == (not rail.is_visible()) or not o.phone  # a phone never has room for the side list
    assert fits(o)

    # one click: every metric, under category headings
    show(page, "all")
    listed(page, 50)
    assert location(page) == "/metrics?set=all" and showing(page) == "All metrics"
    assert page.locator(".category-name").first.text_content() == whole["categories"][0]
    assert names(page) == [metric["name"] for metric in api(big_site, "/metrics?limit=50")["metrics"]]
    # one click: a category
    name, n = categories[1]
    show(page, name)
    listed(page, min(50, n))
    assert location(page) == f"/metrics?category={name}" and showing(page) == name
    assert page.locator(".category-name").count() == 0
    assert page.get_by_role("table", name=name).count() == 1
    assert names(page) == [metric["name"] for metric in api(big_site, f"/metrics?category={name}")["metrics"]]
    # the choice is in the link: a reload draws it again, and Back undoes one step at a time
    page.reload()
    listed(page, min(50, n))
    assert showing(page) == name
    page.go_back()
    listed(page, 50)
    assert location(page) == "/metrics?set=all"
    show(page, "featured")
    listed(page, featured["total"])
    assert location(page) == "/metrics?set=featured" and showing(page) == "Featured"
    # an old link with Featured and a category: both hold, and Featured can be taken away
    page.goto(f"{big_site}/metrics?set=featured&category={categories[0][0]}")
    both = api(big_site, f"/metrics?featured=true&category={categories[0][0]}")
    listed(page, both["total"])
    assert showing(page) == categories[0][0]
    page.get_by_role("button", name="Remove Featured only").click()
    listed(page, min(50, categories[0][1]))
    assert location(page) == f"/metrics?set=all&category={categories[0][0]}"
    assert fits(o) and o.errors == []


def test_the_list_opens_on_featured_again_when_the_project_starts_featuring(big_site, opened):
    """Review, finding 2: the page learnt the project featured nothing; once it
    features metrics again (catalog.yml changed, an override) the list asks for the
    featured ones, never labels every metric Featured. No reload in between, so the
    page keeps what it learnt."""
    o, page = opened, opened.page
    page.route("**/api/metrics?*", _nothing_featured)
    page.goto(f"{big_site}/metrics")
    listed(page, 50)
    assert showing(page) == "All metrics"
    page.evaluate("window.stillHere = true")
    page.unroute("**/api/metrics?*", _nothing_featured)
    first = names(page)[0]
    page.locator(f".mrow[data-name='{first}'] .metric-link").click()
    page.wait_for_function(f"() => location.pathname === '/metrics/{first}'")
    page.go_back()
    featured = api(big_site, "/metrics?featured=true")["total"]
    listed(page, featured)
    assert page.evaluate("window.stillHere") is True  # the same page: its module state is what was tested
    assert showing(page) == "Featured" and page.get_by_role("table", name="Featured metrics").count() == 1
    assert page.locator(".mlist .bookmark.on").count() == featured
    assert o.errors == []


def test_search_ranks_marks_says_why_and_the_keyboard_opens_a_metric(big_site, opened):
    o, page = opened, opened.page
    page.goto(f"{big_site}/metrics")
    listed(page, api(big_site, "/metrics?featured=true")["total"])
    # `/` focuses the search, from anywhere that isn't a field; it searches every metric, not Featured
    assert focused(page) != "Search metrics"
    page.keyboard.press("/")
    assert focused(page) == "Search metrics"
    page.keyboard.type("signups booked")
    found = api(big_site, "/metrics?search=signups+booked")
    assert found["total"] > 4
    listed(page, min(50, found["total"]))
    page.wait_for_function("() => location.search === '?search=signups+booked'")
    assert names(page) == [metric["name"] for metric in found["metrics"]]  # ranked, as the server ranks
    assert page.get_by_label("Search metrics").input_value() == "signups booked"
    assert showing(page) == "All metrics" and page.locator(".category-name").count() == 0
    assert page.get_by_role("table", name="Matching metrics").count() == 1
    assert squash(page.locator(".sr[role=status]").first.text_content()) == f'{found["total"]} metrics match "signups booked"'
    # the matched words are marked with the blue tint; why it matched is said when the name doesn't show it
    first = page.locator(".mlist .mrow").first
    assert first.locator(".metric-link mark").all_inner_texts() == ["Signup"]
    tint = page.evaluate(f"getComputedStyle({ROOT}.querySelector('.ml')).getPropertyValue('--accent-bg').trim()")
    marks = page.locator(".mlist .mrow:not(.active) mark")
    probe = marks.first.evaluate("(mark, tint) => { const probe = document.createElement('i'); probe.style.background = tint; mark.after(probe); const colour = getComputedStyle(probe).backgroundColor; probe.remove(); return [getComputedStyle(mark).backgroundColor, colour]; }", tint)
    assert probe[0] == probe[1]
    assert page.evaluate(YELLOWS) == []
    assert first.locator(".m-why").count() == 0  # "Signup" is in the name
    # clearing the box goes back to where the search was typed: Featured
    page.get_by_label("Search metrics").fill("")
    page.wait_for_function("() => location.search === ''")
    listed(page, api(big_site, "/metrics?featured=true")["total"])
    assert showing(page) == "Featured"
    page.get_by_label("Search metrics").fill("booked")
    page.locator(".m-why").first.wait_for()
    assert page.locator(".mlist .mrow").first.locator(".m-why").inner_text().startswith("Matches synonym: ")
    assert "booked" in page.locator(".mlist .mrow").first.locator(".m-why").inner_text()
    assert page.locator(".mlist .match-note").count() == 0
    page.get_by_label("Search metrics").fill("finance")
    page.locator(".m-why", has_text="Matches tag: finance").first.wait_for()
    # the side list counts what the search found: one click narrows the search to a category
    tagged = api(big_site, "/metrics?search=finance")
    listed(page, min(50, tagged["total"]))
    if page.locator(".rail").is_visible():
        assert [squash(text) for text in page.locator(".rail .rail-item").all_inner_texts()][1:] == [
            f"All metrics {tagged['total']}", *[f"{name} {n}" for name, n in tagged["facets"]["categories"] if n]]

    # an exact name comes first; its badge shows
    page.get_by_label("Search metrics").fill("churn_metric_056")
    page.wait_for_function(f"() => location.search.includes('churn_metric_056') && {ROOT}.querySelector('.mlist .mrow mark') && {ROOT}.querySelector('.mlist .mrow')?.dataset.name === 'churn_metric_056'")
    assert page.locator(".mrow[data-name='churn_metric_056'] .badge.certified").count() == 1  # 56 is certified
    assert page.locator(".mrow[data-name='churn_metric_056'] mark").count() >= 1

    # the arrows move a visible outline; Enter opens that metric
    page.get_by_label("Search metrics").fill("churn")
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.mlist .mrow').length === 50 && {ROOT}.querySelector('.mrow.active')")
    order = names(page)
    active = f"{ROOT}.querySelector('.mrow.active')?.dataset.name"
    assert page.evaluate(active) == order[0]  # the best match, so Enter alone opens it
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowDown")
    assert page.evaluate(active) == order[2]
    page.keyboard.press("ArrowUp")
    assert page.evaluate(active) == order[1]
    assert page.locator(".mrow.active").count() == 1
    if wide(page):
        assert page.locator(".mrow.active").evaluate("(row) => getComputedStyle(row).outlineStyle") == "solid"
    assert focused(page) == "Search metrics"  # the focus stays in the field: typing goes on
    page.keyboard.press("Enter")
    page.wait_for_function(f"() => location.pathname === '/metrics/{order[1]}'")
    page.locator("h1", has_text="Churn metric").wait_for()
    # Back returns to the search as it was
    page.go_back()
    listed(page, 50)
    assert page.get_by_label("Search metrics").input_value() == "churn"
    assert location(page) == "/metrics?search=churn"
    # a search that came with the link was of every metric: clearing it stays there
    page.get_by_label("Search metrics").fill("")
    page.wait_for_function("() => location.search === '?set=all'")
    listed(page, 50)
    assert showing(page) == "All metrics"
    assert fits(o) and o.errors == []


def test_a_search_inside_featured_or_a_category_says_what_all_metrics_holds(big_site, opened):
    o, page = opened, opened.page
    # an old link: a search of the featured metrics only
    page.goto(f"{big_site}/metrics?search=churn&set=featured")
    found = api(big_site, "/metrics?search=churn&featured=true")
    counts = dict(found["facets"]["featured"])
    assert counts["false"] > 0
    more = page.get_by_role("button", name=f'{counts["false"]} more in All metrics')
    if found["total"] == 0:
        more = page.get_by_role("button", name=re.compile(r"match(es)? in All metrics"))
    more.wait_for()
    more.click()
    listed(page, min(50, counts.get("true", 0) + counts["false"]))
    assert location(page) == "/metrics?search=churn&set=all"
    # a category the search finds nothing in
    churn = api(big_site, "/metrics?search=churn")
    empty = next(name for name in churn["categories"] if not dict(churn["facets"]["categories"]).get(name))
    page.goto(f"{big_site}/metrics?search=churn&category={empty}")
    page.get_by_text(f'No metric in {empty} matches "churn".').wait_for()
    page.get_by_role("button", name=re.compile(r"match(es)? in All metrics")).click()
    listed(page, 50)
    assert location(page) == "/metrics?search=churn&set=all"
    # nothing anywhere
    page.get_by_label("Search metrics").fill("zzzz-no-such-metric")
    page.get_by_text('No metric matches "zzzz-no-such-metric".').wait_for()
    page.get_by_role("button", name="Clear search").click()
    listed(page, 50)
    assert o.errors == []


def test_one_filter_button_narrows_the_list_in_plain_words(big_site, opened):
    o, page = opened, opened.page
    page.goto(f"{big_site}/metrics?set=all")
    listed(page, 50)
    whole = api(big_site, "/metrics?limit=1")
    finance = api(big_site, "/metrics?tag=finance&limit=1")
    both = api(big_site, "/metrics?tag=finance&certified=true&limit=1")
    assert 0 < both["total"] < finance["total"] < whole["total"]
    button = page.get_by_role("button", name="Filter")
    assert button.evaluate("(node) => node.getBoundingClientRect().height") >= 44
    button.click()
    panel = page.get_by_role("dialog", name="Filter")
    if o.phone:
        assert panel.evaluate("(node) => getComputedStyle(node).position") == "fixed"  # a sheet over the page
    # only what this project has, in plain words: no groups here, and the category is beside the list
    assert panel.locator(".filters-heading").all_inner_texts() == ["Shown as", "How it's made", "Table", "Tags", "Only show"]
    words = [squash(text) for text in panel.locator(".facet-option").all_inner_texts()]
    assert {f"Money {dict(whole['facets']['formats'])['currency']}", f"Counts {dict(whole['facets']['formats'])['count']}",
            f"Counted from a table {dict(whole['facets']['kinds'])['simple']}", f"One metric divided by another {dict(whole['facets']['kinds'])['ratio']}",
            f"Predicted {whole['facets']['predicted']}", f"Certified {whole['facets']['certified']}"} <= set(words)
    assert all(f"{tag} {n}" in words for tag, n in whole["facets"]["tags"])
    assert not {"currency", "simple", "ratio"} & {word.split(" ")[0] for word in words}
    panel.get_by_role("button", name=re.compile(r"^finance")).click()
    show_them = panel.get_by_role("button", name=f'Show {finance["total"]} metrics')
    show_them.wait_for()
    assert "tag=finance" not in location(page)  # nothing changes until the button is pressed
    show_them.click()
    page.wait_for_function("() => location.search.includes('tag=finance')")
    page.locator(".chosen .filter-chip").first.wait_for()
    listed(page, min(50, finance["total"]))
    assert location(page) == "/metrics?set=all&tag=finance"
    assert page.locator(".chosen .filter-chip").all_inner_texts() == ["Tag: finance"]
    assert page.get_by_role("button", name="Filter, 1 chosen").count() == 1
    assert all("finance" in metric["tags"] for metric in api(big_site, "/metrics?tag=finance")["metrics"])
    # a second filter narrows further; Certified shows as a badge on every row left
    page.get_by_role("button", name="Filter, 1 chosen").click()
    panel = page.get_by_role("dialog", name="Filter")
    assert panel.get_by_role("button", name=re.compile(r"^finance")).get_attribute("aria-pressed") == "true"
    certified = panel.get_by_role("button", name=re.compile(r"^Certified"))
    assert squash(certified.inner_text()) == f'Certified {finance["facets"]["certified"]}'
    certified.click()
    panel.get_by_role("button", name=f'Show {both["total"]} metrics').click()
    page.locator(".chosen .filter-chip").nth(1).wait_for()
    listed(page, min(50, both["total"]))
    assert location(page) == "/metrics?set=all&tag=finance&certified=true"
    assert page.locator(".chosen .filter-chip").all_inner_texts() == ["Tag: finance", "Certified only"]
    assert page.locator(".mlist .mrow .badge.certified").count() == min(50, both["total"])
    # a reload keeps the filters; a chip takes one away, Clear all takes the rest
    page.reload()
    listed(page, min(50, both["total"]))
    page.get_by_role("button", name="Remove Certified only").click()
    page.wait_for_function("() => !location.search.includes('certified')")
    listed(page, min(50, finance["total"]))
    assert location(page) == "/metrics?set=all&tag=finance"
    page.goto(f"{big_site}/metrics?set=all&tag=finance&certified=true")
    listed(page, min(50, both["total"]))
    page.locator(".chosen").get_by_role("button", name="Clear all").click()
    page.wait_for_function("() => location.search === '?set=all'")
    listed(page, 50)
    # a filter picked on Featured stays on Featured
    page.goto(f"{big_site}/metrics")
    featured = api(big_site, "/metrics?featured=true&format=currency")
    listed(page, api(big_site, "/metrics?featured=true&limit=1")["total"])
    page.get_by_role("button", name="Filter").click()
    panel = page.get_by_role("dialog", name="Filter")
    panel.get_by_role("button", name=re.compile(r"^Money")).click()
    panel.get_by_role("button", name=f'Show {featured["total"]} metric{"" if featured["total"] == 1 else "s"}').click()
    page.wait_for_function("() => location.search === '?format=currency&set=featured'")
    listed(page, featured["total"])
    assert showing(page) == "Featured"
    assert fits(o) and o.errors == []


def test_split_by_shows_two_then_every_dimension_in_a_list_to_search(big_site, opened):
    o, page = opened, opened.page
    page.goto(f"{big_site}/metrics?search=signup_metric_000")
    page.wait_for_function(f"() => {ROOT}.querySelector('.mlist .mrow')?.dataset.name === 'signup_metric_000'")
    metric = api(big_site, "/metrics?search=signup_metric_000")["metrics"][0]
    can = split_names(metric)
    assert len(can) > 60 and len(metric["dimensions"]) > len(can)  # keys and time aren't counted
    cell = page.locator(".mrow[data-name='signup_metric_000'] .m-split")
    if not wide(page):
        assert cell.is_hidden()  # in narrow space the dimensions are on the metric's page
        return
    assert squash(cell.inner_text()) == f"{can[0]}, {can[1]} +{len(can) - 2}"
    assert page.locator(".mrow[data-name='signup_metric_000']").evaluate("(row) => row.getBoundingClientRect().height") < 120  # 60 dimensions don't fill the row
    more = cell.get_by_role("button", name=f"{len(can) - 2} more ways to group {metric['label']}")
    assert more.evaluate("(node) => { const box = node.getBoundingClientRect(), more = getComputedStyle(node, '::after'); return box.height - parseFloat(more.top) - parseFloat(more.bottom); }") >= 44
    more.click()
    pop = page.get_by_role("dialog", name=f"Group {metric['label']} by")
    assert pop.locator("li").all_inner_texts() == can  # names only, all of them
    assert more.get_attribute("aria-expanded") == "true"
    find = pop.get_by_label(f"Search the {len(can)} ways to group {metric['label']}")
    assert find.get_attribute("placeholder") == f"Search {len(can)}" and focused(page) == find.get_attribute("aria-label")
    box = pop.evaluate("(node) => node.getBoundingClientRect().toJSON()")
    assert box["left"] >= 0 and box["right"] <= o.width and box["top"] >= 0
    page.keyboard.type("trait 0")
    expected = [name for name in can if "trait 0" in name.lower()]
    assert 0 < len(expected) < len(can)
    assert pop.locator("li").filter(visible=True).all_inner_texts() == expected
    find.fill("no such thing")
    assert pop.locator("li").filter(visible=True).count() == 0
    assert pop.get_by_role("status").inner_text() == 'Nothing matches "no such thing".'
    assert location(page) == "/metrics?search=signup_metric_000"  # opening the list isn't opening the metric
    page.keyboard.press("Escape")
    assert page.get_by_role("dialog").count() == 0 and focused(page) == f"{len(can) - 2} more ways to group {metric['label']}"
    # a press outside closes it too
    more.click()
    page.get_by_role("dialog", name=f"Group {metric['label']} by").wait_for()
    page.locator("h1").click()
    assert page.get_by_role("dialog").count() == 0

    # near the window's bottom edge the list opens upwards, inside the window
    page.goto(f"{big_site}/metrics?search=signup")
    listed(page, 50)
    last = page.locator(".mlist .mrow").nth(8)
    last.evaluate("(row) => { row.scrollIntoView({ block: 'end' }); }")
    last.locator(".split-count").click()
    pop = page.get_by_role("dialog", name=re.compile("^Group .* by$"))
    box = pop.evaluate("(node) => node.getBoundingClientRect().toJSON()")
    assert "up" in pop.get_attribute("class").split()
    assert box["top"] >= 0 and box["bottom"] <= 900 and box["right"] <= o.width
    # a short list has no box to search
    short = next((metric for cursor in range(0, 500, 50) for metric in api(big_site, f"/metrics?limit=50&cursor={cursor}")["metrics"]
                  if 2 < len(split_names(metric)) <= 12), None)
    assert short is not None
    page.goto(f"{big_site}/metrics?search={short['name']}")
    page.wait_for_function(f"() => {ROOT}.querySelector('.mlist .mrow')?.dataset.name === '{short['name']}'")
    few = split_names(short)
    page.locator(f".mrow[data-name='{short['name']}'] .split-count").click()
    pop = page.get_by_role("dialog", name=re.compile("^Group .* by$"))
    assert pop.locator("li").all_inner_texts() == few and pop.locator("input").count() == 0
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
    page.wait_for_function(f"() => {ROOT}.querySelector('.mlist .mrow')?.dataset.name !== '{first[0]}'")
    assert location(page) == "/metrics?set=all&page=2"
    assert any(url.endswith("/api/metrics?limit=50&cursor=50") for url in o.requests)
    second = names(page)
    assert len(second) == 50 and not set(first) & set(second)
    assert second == [metric["name"] for metric in api(big_site, "/metrics?limit=50&cursor=50")["metrics"]]
    assert squash(page.get_by_role("navigation", name="Pages").locator("span").first.inner_text()) == f"51 – 100 of {total} metrics · 50 a page"
    # the page is in the link; an old link without `set` is every metric too
    page.reload()
    page.wait_for_function(f"() => {ROOT}.querySelector('.mlist .mrow')?.dataset.name === '{second[0]}'")
    page.goto(f"{big_site}/metrics?page=2")
    page.wait_for_function(f"() => {ROOT}.querySelector('.mlist .mrow')?.dataset.name === '{second[0]}'")
    page.get_by_role("navigation", name="Pages").get_by_role("button", name="Previous").click()
    page.wait_for_function(f"() => {ROOT}.querySelector('.mlist .mrow')?.dataset.name === '{first[0]}'")
    assert location(page) == "/metrics?set=all"  # still every metric: a bare link would be Featured
    # hidden metrics are in no list
    assert all(metric["name"] != "visit_metric_003" for metric in api(big_site, "/metrics?search=visit_metric_003")["metrics"])
    assert "visit_metric_003" not in first + second
    assert fits(o) and o.errors == []


# ---- a metric's page ------------------------------------------------------------------------


def test_a_metrics_page_shows_related_used_in_and_an_example(site, big_site, opened):
    """The catalog's part of a metric's page: the folded rows (web/metrics/more.js) and the badges.
    The rest of that page is in test_page_metric.py."""
    o, page = opened, opened.page
    page.goto(f"{site}/metrics/cpa")
    rows = page.locator(".more-card .fold")
    rows.first.wait_for()
    assert rows.locator(".fold-title").all_inner_texts() == ["Group by", "Used in", "Related metrics", "Ask for it", "Where it's defined", "Recent explores"]
    assert page.locator(".crumbs a").all_inner_texts() == ["Metrics", "Marketing"]  # the category, above the title

    def opened_row(key):
        row = page.locator(f".more-card .fold[data-fold={key}]")
        if row.locator(".fold-head").get_attribute("aria-expanded") != "true":
            row.locator(".fold-head").click()
        return row.locator(".fold-body")

    related = opened_row("related")
    assert squash(related.locator("li").first.inner_text()) == "Gross adds part of its calculation"
    used = opened_row("used")
    assert used.get_by_role("link").all_inner_texts() == ["Channels and brands", "Growth overview"]
    # the example, each with Copy
    detail = api(site, "/metrics/cpa")
    example = opened_row("ask").locator(".dev-example")
    assert example.locator("pre").all_inner_texts() == [
        detail["example"]["command"],
        json.dumps({key: detail["example"][key] for key in ("metrics", "group_by", "grain", "dates")}, separators=(",", ":")),
    ]
    example.get_by_role("button", name="Copy: In a terminal").click()
    page.locator(".toast", has_text="Command copied.").wait_for()
    assert page.evaluate("navigator.clipboard.readText()") == detail["example"]["command"] == "ml query cpa --by brand__name --grain month --dates last_12_months"
    example.get_by_role("button", name="Copy: For an AI tool (MCP arguments)").click()
    page.locator(".toast", has_text="Arguments copied.").wait_for()
    assert json.loads(page.evaluate("navigator.clipboard.readText()"))["metrics"] == ["cpa"]
    # the bookmark beside the title; no Certified badge on a metric that isn't
    assert page.locator("h1 .bookmark.on").get_attribute("aria-label") == "Featured"
    assert page.locator("h1 .badge.certified").count() == 0
    # a related metric is a link; the metric links to its table's page, which links back
    related.get_by_role("link", name="Gross adds").click()
    page.wait_for_function("() => location.pathname === '/metrics/gross_adds'")
    page.locator(".more-card .fold").first.wait_for()
    assert "predicted_gross_adds" in opened_row("used").inner_text()  # what predicts it
    opened_row("developers").locator(".dev-fact").filter(has_text="Counted from").get_by_role("link", name="fct_marketing").click()
    page.wait_for_function("() => location.pathname === '/models/fct_marketing'")
    stop = page.get_by_role("region", name="Where it sits, from raw data to dashboards").get_by_role("button", name=re.compile("metrics downstream$"))
    stop.click()  # every metric built on the table, however far: CPA is made from two that are counted from it
    page.locator(".strip-panel").get_by_role("link", name=re.compile("CPA")).click()
    page.wait_for_function("() => location.pathname === '/metrics/cpa'")
    assert fits(o)

    # synonyms and the owner under the description (and nowhere twice), tags with where it comes from, and the Certified badge
    page.goto(f"{big_site}/metrics/signup_metric_000")
    page.locator(".more-card .fold").first.wait_for()
    assert squash(page.locator(".metric-facts").inner_text()) == "Also called signups booked and new signups Owner growth-team"
    found = {squash(row.split("\n")[0]): squash(" ".join(row.split("\n")[1:])) for row in opened_row("developers").locator(".dev-fact").all_inner_texts()}
    assert "Synonyms" not in found and "Owner" not in found and found["Tags"] == "growth"
    assert found["Counted from"].startswith("fct_catalog_sales")
    assert squash(page.locator("h1 .badge.certified").inner_text()) == "Certified"
    assert page.locator("h1 .bookmark").count() == 0  # not featured: no bookmark at all
    assert page.locator(".more-card .fold[data-fold=used]").count() == 0  # no dashboard uses it: no Used in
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
    assert [squash(text) for text in switch.get_by_role("button").all_inner_texts()] == ["All metrics 9", "Featured 4"]
    assert switch.get_by_role("button", name="Featured").get_attribute("aria-pressed") == "true"
    # the bookmark of the featured ones, as on the Metrics list
    assert dialog.locator("[role=option] .bookmark.on").count() == 4 and dialog.locator(".star").count() == 0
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


# ---- the Tables tab of Developers: the list and a table's page ----------------------------------------------


def tables(page) -> list[str]:
    """The tables listed, in order."""
    return page.evaluate(f"[...{ROOT}.querySelectorAll('.tlist-row[data-name]')].map((row) => row.dataset.name)")


def kinds(page) -> list[str]:
    """What the side list offers (beside the list, or in the Showing menu), each with its count."""
    if page.locator(".rail").is_visible():
        return [squash(text) for text in page.locator(".rail .rail-item").all_inner_texts()]
    page.locator(".showing-pick").click()
    found = [squash(text) for text in page.get_by_role("listbox", name="Which tables to list").get_by_role("option").all_inner_texts()]
    page.keyboard.press("Escape")
    return found


def show_tables(page, value: str, label: str) -> None:
    """Picks All tables ("all") or a kind: beside the list, or in the Showing menu."""
    if page.locator(".rail").is_visible():
        page.locator(f".rail .rail-item[data-value='{value}']").click()
        return
    page.locator(".showing-pick").click()
    page.get_by_role("listbox", name="Which tables to list").get_by_role("option", name=re.compile(f"^{re.escape(label)}")).click()


def yellows(page, inside: str) -> list[str]:
    """YELLOWS, for another part of the page."""
    asked = "querySelector('.catalog-box').parentElement"
    assert asked in YELLOWS
    return page.evaluate(YELLOWS.replace(asked, f"querySelector('{inside}')"))


def test_the_tables_list_is_laid_out_like_the_metrics_list_and_its_side_list_filters(site, opened):
    o, page = opened, opened.page
    page.goto(f"{site}/metrics")
    listed(page, 9)
    # ml dev's own frame: the list is the Tables tab of Developers, in everyday words (a host's page keeps Models,
    # a tab of Metrics, with FACT and DIM in the list: tests/test_page_sidebar.py)
    assert page.get_by_role("navigation", name="Sections").is_hidden()
    page.goto(f"{site}/models")
    page.locator(".tlist-row").first.wait_for()
    assert location(page) == "/models"
    assert page.get_by_role("navigation", name="Developers").locator("[aria-current=page]").inner_text().split("\n")[0] == "Tables"
    found = api(site, "/models")
    assert found["total"] == 13 and dict(found["facets"]["roles"]) == {"fact": 5, "dimension": 3, "seed": 3, "other": 2}  # no steps in this project, so no Steps
    # every kind the project has, with its count: a forecast is a model, and raw data is a kind of its own, outside All tables
    assert kinds(page)[:7] == ["All tables 14", "Facts 5", "Dimensions 3", "Models 1", "Other tables 2", "Seeds 3", "Raw tables 1"]
    assert showing(page) == "All tables"
    assert page.get_by_label("Search tables").get_attribute("placeholder") == ("Find a table" if o.phone else "Find any of 14 tables")  # the number All tables says; a search finds the raw table too
    # what the kinds are is said once, quietly, under the list
    assert page.locator(".tlist-said").inner_text() == ("Facts hold what you count. Dimensions hold what you group by. "
                                                        "Steps are tables only other tables are built from. Seeds are CSV files kept in the project.")
    # under a heading for each kind, in the side list's order
    assert page.locator(".tlist-rows").evaluate_all("(nodes) => nodes.map((node) => node.getAttribute('aria-label'))") == ["Facts", "Dimensions", "Models", "Other tables", "Seeds"]
    assert page.locator(".tlist-head [role=columnheader]").all_text_contents() == ["Table", "Description", "Upstream", "Downstream", "Rows"]
    roles = dict(page.evaluate(f"[...{ROOT}.querySelectorAll('.tlist-row[data-name]')].map((row) => [row.dataset.name, row.dataset.role])"))
    assert len(roles) == 14
    facts = [name for name in roles if name.startswith("fct_")]
    dims = [name for name in roles if name.startswith("dim_")]
    assert len(facts) == 5 and len(dims) == 3
    assert all(roles[name] == "fact" for name in facts) and all(roles[name] == "dimension" for name in dims)
    assert roles["metricflow_time_spine"] == "other" and roles["sample_brands"] == "seed" and roles["predicted_gross_adds"] == "predicted"
    # a row: the table, what the project says of it, what it is made from, what is built straight from it, and about how many rows it holds
    row = page.locator(".tlist-row[data-name=fct_marketing]")
    assert [squash(text) for text in row.locator("[role=cell]").all_text_contents()] == [
        "fct_marketing", api(site, "/models/fct_marketing")["description"] or "No description yet", "2 tables", "5 metrics · 1 table", "32K"]
    assert [cell.get_attribute("title") for cell in row.locator("[role=cell]").all()[2:4]] == ["It is made from 2 tables", "5 metrics are defined on it, 1 table is built straight from it"]
    # a seed is made from nothing; both columns are there on every row, also in narrow space, where each says its name
    seed = page.locator(".tlist-row[data-name=sample_brands]")
    assert seed.locator(".tlist-up").get_attribute("title") == "It is made from nothing else in the project"
    assert row.locator(".tlist-up").is_visible() and row.locator(".tlist-leans").is_visible()
    labels = row.locator("[data-label]").evaluate_all("(nodes) => nodes.map((node) => [node.dataset.label, getComputedStyle(node, '::before').content])")
    assert [label for label, _ in labels] == ["Upstream", "Downstream"]
    stacked = page.locator(".tlist-head").evaluate("(node) => node.getBoundingClientRect().height < 2")  # a phone: no header row to look at
    assert [content for _, content in labels] == (['"Upstream"', '"Downstream"'] if stacked else ["none", "none"]) and stacked == o.phone
    # the columns' own words, on hover; Rows is the narrow last one
    assert page.locator(".tlist-head [role=columnheader]").evaluate_all("(nodes) => nodes.map((node) => node.title)") == [
        "", "", "The tables it is made from, one step back", "The metrics defined on it and the tables built straight from it", "The rows the warehouse counted"]
    assert row.get_by_role("link").get_attribute("href") == "/models/fct_marketing"
    # a table a forecast makes wears the pill of everything predicted
    assert page.locator(".tlist-row[data-name=fct_predicted_gross_adds] .forecast-tag").inner_text() == "Predicted"
    assert page.locator(".tlist .forecast-tag").count() == 1
    assert page.evaluate(YELLOWS) == [] and fits(o)

    # a kind filters, where the page is; All tables clears
    if page.locator(".rail").is_visible():
        item = page.locator(".rail .rail-item[data-value=fact]")
        before = item.bounding_box()["y"]
    show_tables(page, "fact", "Facts")
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.tlist-row[data-name]').length === 5")
    assert location(page) == "/models?role=fact" and showing(page) == "Facts"
    assert sorted(tables(page)) == sorted(facts) and page.locator(".tlist-group").count() == 0  # one kind needs no heading
    assert page.locator(".tlist-page [role=status]").text_content() == "5 tables listed"
    if page.locator(".rail").is_visible():
        assert abs(page.locator(".rail .rail-item[data-value=fact]").bounding_box()["y"] - before) <= 1
    assert kinds(page)[:7] == ["All tables 14", "Facts 5", "Dimensions 3", "Models 1", "Other tables 2", "Seeds 3", "Raw tables 1"]
    show_tables(page, "source", "Raw tables")
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.tlist-row[data-name]').length === 1")
    assert location(page) == "/models?role=source"
    assert page.locator(".tlist-row").get_by_role("link").get_attribute("href") == "/relationships?focus=source.exchange_rates.rates"
    show_tables(page, "all", "All tables")
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.tlist-row[data-name]').length === 14")
    assert location(page) == "/models"
    # the search, by name or by what the project says of the table; a space reads as an underscore
    page.get_by_label("Search tables").fill("dim brand")
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.tlist-row[data-name]').length === 1")
    assert location(page) == "/models?search=dim+brand" and tables(page) == ["dim_brands"]
    page.get_by_label("Search tables").fill("zzzz")
    page.locator(".tlist-page .empty").wait_for()
    assert squash(page.locator(".tlist-page .empty").inner_text()) == 'No table matches "zzzz". Clear search'
    page.get_by_role("button", name="Clear search").click()
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.tlist-row[data-name]').length === 14")
    assert location(page) == "/models" and page.get_by_label("Search tables").input_value() == ""
    # a link from before (?type=) still lists that kind
    page.goto(f"{site}/models?type=fact")
    page.wait_for_function(f"() => {ROOT}.querySelectorAll('.tlist-row[data-name]').length === 5")
    assert showing(page) == "Facts"
    # the whole row opens the table, as a row of the Metrics list opens its metric
    page.locator(".tlist-row[data-name=fct_marketing] .tlist-leans").click()
    page.wait_for_function("() => location.pathname === '/models/fct_marketing'")
    assert fits(o) and o.errors == []


def test_a_tables_page_shows_what_it_is_its_columns_its_files_and_other_sections(site, opened):
    o, page = opened, opened.page
    _with_picker_page(page)  # it registers two model sections, one of which throws
    page.route("**/api/models/fct_marketing/open", lambda route: route.fulfill(
        status=422, json={"error": "No editor opened pipeline/models/fct_marketing.sql.", "code": "open_failed", "path": "/tmp/demo/pipeline/models/fct_marketing.sql"}))
    page.goto(f"{site}/models")
    page.locator(".tlist-row").first.wait_for()
    page.get_by_role("link", name="fct_marketing", exact=True).click()
    page.locator(".thing-page .flowline").wait_for()
    assert location(page) == "/models/fct_marketing"
    assert squash(page.locator("h1").inner_text()) == "fct_marketing Fact"
    assert squash(page.get_by_role("navigation", name="Breadcrumb").inner_text()) == "Developers Tables Facts"  # ml dev's own frame
    assert page.locator("h1 .kind-pill").get_attribute("title").startswith("What you count")
    # one look, top to bottom: where it sits, how it is made, what is built on it, what is in it, and the rest folded
    assert page.locator(".thing-page > section, .thing-page .shelf").evaluate_all("(nodes) => nodes.map((node) => node.getAttribute('aria-label'))") == [
        "Where it sits, from raw data to dashboards", "How it's made", "Metrics", "Group by", "Downstream models", "Shown on", "Columns", "More about fct_marketing"]
    assert page.get_by_role("heading", name="For developers").count() == 0 and page.get_by_role("heading", name="Relationships").count() == 0
    # a strip of facts under its name, a caption over each: what it is (its type, about how many rows), then where it is
    # (its name in the warehouse, its file under its folders, and the file beside it that describes it)
    about = page.locator(".thing-page .about")
    assert facts_of(page) == [["Type: Table", "Rows: About 32K"],
                              ["In the warehouse: warehouse.main.fct_marketing", "In the project: pipeline models fct_marketing.sql", "Described in: metrics.yml"]]
    assert about.locator(".about-type").get_attribute("title") == "Each run builds the whole table again"
    file = about.locator(".thing-file").first
    assert file.get_attribute("title") == "The file that makes it: pipeline/models/fct_marketing.sql"
    assert about.locator(".thing-file").nth(1).get_attribute("title").startswith("The file that describes it: pipeline/models/metrics.yml")
    # the metrics defined on it, each after its $, # or % and with its type in dbt's words; simple ones first
    counted = page.locator(".shelf[aria-label='Metrics'] .scard")
    assert page.locator(".shelf[aria-label='Metrics'] .shelf-count").inner_text() == "5 defined on this table"
    assert [squash(text).rsplit(" ", 2)[0] for text in counted.all_inner_texts()][:2] == ["# Simple Gross adds Sum of gross_adds", "$ Simple Spend Sum of ad_spend"]
    assert counted.locator(".scard-kind").all_inner_texts() == ["Simple", "Simple", "Simple", "Simple", "Ratio"]
    assert page.locator(".shelf[aria-label='Group by'] a.scard").evaluate_all("(nodes) => nodes.map((node) => node.getAttribute('href'))") == ["/models/dim_brands", "/models/dim_channels"]
    # each column once, under what it is for: the key, a link and to where, a date, the rest; the metrics that count a column are on its row
    detail = api(site, "/models/fct_marketing")
    columns = page.evaluate(f"""() => Object.fromEntries([...{ROOT}.querySelectorAll(".cols-card .cols-group")].map((group) => [
      group.querySelector(".cols-title").firstChild.textContent.trim(),
      [...group.querySelectorAll(".col-row")].map((row) => row.innerText.replace(/\\s+/g, " ").replace(" ,", ",").trim())]))""")
    assert sum(len(rows) for rows in columns.values()) == len(detail["columns"])
    assert columns["Key"] == ["fact_id bigint"]
    # every column says its type after its name; the right side is for what it is used for
    assert columns["Links to other tables"] == ["brand_name varchar Links to Dimension: dim_brands", "channel_name varchar Links to Dimension: dim_channels, counted by # Metric: Channels"]
    assert columns["Dates"] == ["date date"]
    # the columns a metric counts have no group of their own (the Metrics shelf lists those metrics): they are with the other columns
    assert list(columns) == ["Key", "Links to other tables", "Dates", "Other columns"]
    assert "gross_adds integer Counted by # Metric: Gross adds" in columns["Other columns"] and "ad_spend integer Counted by $ Metric: Spend" in columns["Other columns"]
    assert "group_name varchar" in columns["Other columns"] and len(columns["Other columns"]) == 4
    # each group says how many columns it has ("Dates 1 column"); the last one's name says they are columns, so it has the number alone
    assert page.locator(".cols-card .cols-title small").all_inner_texts() == ["1 column", "2 columns", "1 column", "4"]
    # the card is "Columns", with how many beside its title as a shelf has its number
    assert squash(page.get_by_role("region", name="Columns").locator(".card-head").inner_text()) == f"Columns {len(detail['columns'])}"
    assert page.locator(".cols-card").get_by_role("link", name=re.compile("dim_brands")).get_attribute("href") == "/models/dim_brands"
    # the SQL that makes it, folded
    page.get_by_role("button", name="The SQL that makes fct_marketing").click()
    page.locator(".made-card .calc-sql-code").wait_for()
    assert "select" in page.locator(".made-card .calc-sql-code").inner_text().lower()
    # other tracks' sections, under the page's own; the one that throws is left out
    assert page.locator(".model-sections .test-section").inner_text() == "Preview rows of fct_marketing: function"
    assert [error for error in o.errors if "a section that fails" not in error] == [] and len(o.errors) == 1
    o.errors.clear()
    # the file's name opens it; when no editor opens, its path is copied
    file.click()
    page.locator(".toast", has_text="Path copied.").wait_for()
    assert page.evaluate("navigator.clipboard.readText()") == "/tmp/demo/pipeline/models/fct_marketing.sql"
    assert [error for error in o.errors if "422" not in error] == []  # the browser logs the 422 itself
    o.errors.clear()
    # its semantic model, folded: its name, its key and entities, and why it is a fact. Where it lives is said once, at the top
    fold = page.get_by_role("button", name=re.compile("^Semantic model"))
    assert squash(fold.inner_text()) == "Semantic model marketing · key fact" and page.get_by_role("button", name=re.compile("^Where it lives")).count() == 0
    fold.click()
    lives = {squash(row.locator("dt").inner_text()): squash(row.locator("dd").inner_text()) for row in page.get_by_role("region", name="Semantic model").locator("dl > div").all()}
    assert lives == {"Name": "marketing", "Key": "fact the column fact_id", "Entities": "brand · foreign channel · foreign",
                     "Kind": "Fact: because its semantic model holds metrics"}  # the rule that labelled it
    assert fits(o) and yellows(page, ".thing-page") == []

    # a card on a shelf goes to the other table, whose page lists the tables that join it
    page.locator(".shelf[aria-label='Group by'] a.scard[href='/models/dim_brands']").click()
    page.wait_for_function("() => location.pathname === '/models/dim_brands'")
    page.locator("h1", has_text="dim_brands").wait_for()
    assert squash(page.locator("h1").inner_text()) == "dim_brands Dimension"
    joined = page.locator(".shelf[aria-label='Groups the numbers of'] a.scard")
    assert joined.count() == len(api(site, "/models/dim_brands")["links"]["in"])
    assert page.locator(".shelf[aria-label='Metrics']").count() == 0 and page.locator(".shelf[aria-label='Group by']").count() == 0  # no metrics, and it joins nothing: no shelf
    page.locator(".shelf[aria-label='Groups the numbers of'] a.scard[href='/models/fct_marketing']").click()
    page.wait_for_function("() => location.pathname === '/models/fct_marketing'")
    # a seed, and a model that isn't there
    page.goto(f"{site}/models/sample_brands")
    page.locator("h1", has_text="sample_brands").wait_for()
    # the project says nothing of it: the page says so, quietly, and then what a seed is. No line is made up
    assert page.locator(".thing-what").inner_text() == "No description yet · A CSV file kept in the project and loaded as a table"
    assert page.locator(".thing-what .no-desc").inner_text() == "No description yet" and page.locator(".thing-what-more").is_hidden()
    assert facts_of(page) == [["Type: Seed", "Rows: About 5"], ["In the warehouse: warehouse.main.sample_brands", "In the project: pipeline seeds sample_brands.csv"]]
    assert page.locator(".about .about-type").get_attribute("title") == "A CSV file kept in the project and loaded as a table"
    assert [error for error in o.errors if "a section that fails" not in error] == []
    o.errors.clear()
    # a table that isn't there: the page says so in the app's words, with its title and the way back to the list
    missing = urllib.parse.quote("no such model")
    page.goto(f"{site}/models/{missing}")
    lost = page.locator(".lost-card")
    lost.wait_for()
    assert lost.get_by_role("heading").inner_text() == "No table named no such model" and page.title() == "No table named no such model · Tables · Developers"
    assert lost.get_by_role("link", name="All tables").get_attribute("href") == "/models"
    assert squash(page.get_by_role("navigation", name="Breadcrumb").inner_text()) == "Developers Tables"
    page.goto(f"{site}/models/fct_marketin")  # a slip of the hand: the closest names are offered, as links
    lost.wait_for()
    assert "/models/fct_marketing" in lost.get_by_role("link").evaluate_all("(nodes) => nodes.map((node) => node.getAttribute('href'))")
    lost.get_by_role("link", name="All tables").click()
    page.locator(".tlist-row").first.wait_for()
    assert location(page) == "/models" and fits(o)


def test_the_tables_list_has_the_projects_folders_as_a_tree(site, opened):
    """Under the kinds, the side list has the project's own folders, nested, each with how many tables it holds. A pick lists
    the folder and what is under it, and is kept in the address; in narrow space the folders are entries of the Showing menu."""
    o, page = opened, opened.page
    rows = lambda count: page.wait_for_function(f"() => {ROOT}.querySelectorAll('.tlist-row[data-name]').length === {count}")  # noqa: E731

    def nested(route):  # four tables kept further down, so the tree has a third and a fourth level
        response = route.fetch()
        body = response.json()
        for node in body["nodes"]:
            if node["id"] in ("model.dim_brands", "model.dim_channels", "model.dim_currencies", "model.fct_marketing"):
                node["file"] = f"pipeline/models/core/{'ads/' if node['name'] == 'fct_marketing' else ''}{node['name']}.sql"
        route.fulfill(response=response, json=body)
    page.route("**/api/lineage", nested)
    page.goto(f"{site}/models")
    page.locator(".tlist-row").first.wait_for()
    # two levels to begin with, and further down where one folder holds most of the project; `ads`, in core, waits to be opened
    assert kinds(page)[7:] == ["pipeline 13", "models 10", "core 4", "predictions 1", "seeds 3", "predictions 1"]
    if page.locator(".rail").is_visible():
        assert page.locator(".rail .rail-label").text_content() == "Folders"
        left = page.locator(".rail .rail-row .rail-item").evaluate_all("(nodes) => nodes.map((node) => Math.round(node.getBoundingClientRect().left))")
        assert left[0] < left[1] < left[2] == left[3] and left[4] == left[1] and left[5] == left[0]  # each under the folder it is in
        # a folder that holds folders opens where it is, and closes again, by pointer or by key
        twist = page.locator(".rail .rail-twist[data-value='twist pipeline/models/core']")
        assert twist.get_attribute("aria-label") == "Open the folder core: 1 folder in it" and twist.get_attribute("aria-expanded") == "false"
        before = twist.bounding_box()["y"]
        twist.click()
        assert kinds(page)[7:] == ["pipeline 13", "models 10", "core 4", "ads 1", "predictions 1", "seeds 3", "predictions 1"]
        assert abs(twist.bounding_box()["y"] - before) <= 1 and focused(page) == "Close the folder core: 1 folder in it"
        page.keyboard.press("Enter")
        assert "ads 1" not in kinds(page) and focused(page) == "Open the folder core: 1 folder in it"
        assert page.locator(".rail .rail-twist").evaluate_all("(nodes) => nodes.filter((node) => node.tagName === 'BUTTON').length") == 3  # a folder with none in it has no mark to press
        page.locator(".rail .rail-item[data-value='folder pipeline/models/core']").click()
    else:
        page.locator(".showing-pick").click()
        options = page.get_by_role("listbox", name="Which tables to list").get_by_role("option")
        indent = options.evaluate_all("(nodes) => nodes.slice(7).map((node) => parseFloat(getComputedStyle(node).paddingLeft))")
        assert indent[0] < indent[1] < indent[2] == indent[3] and indent[4] == indent[1] and indent[5] == indent[0]
        options.filter(has_text="core").click()
    rows(4)
    assert location(page) == "/models?folder=pipeline%2Fmodels%2Fcore" and showing(page) == "core"
    assert sorted(tables(page)) == ["dim_brands", "dim_channels", "dim_currencies", "fct_marketing"]  # the folder, and what is under it
    assert page.locator(".tlist-page [role=status]").text_content() == "4 tables listed"
    # a picked folder shows what is in it, unless the reader closed it themself (above, beside the list)
    assert ("ads 1" in kinds(page)) == (not page.locator(".rail").is_visible())
    # its path is over the list, and is the way back up
    crumbs = page.get_by_role("navigation", name="The folder that is listed")
    assert squash(crumbs.inner_text()) == "pipeline models core" and crumbs.locator("[aria-current]").inner_text() == "core"
    assert crumbs.get_by_role("link").evaluate_all("(nodes) => nodes.map((node) => node.getAttribute('href'))") == [
        "/models?folder=pipeline", "/models?folder=pipeline%2Fmodels", "/models?folder=pipeline%2Fmodels%2Fcore"]
    crumbs.get_by_role("link", name="models", exact=True).click()
    rows(10)
    assert location(page) == "/models?folder=pipeline%2Fmodels" and showing(page) == "models"
    # a kind and a folder filter together: the facts kept in that folder. Each list counts within the other's pick
    show_tables(page, "fact", "Facts")
    rows(5)
    assert location(page) == "/models?folder=pipeline%2Fmodels&role=fact" and showing(page) == "Facts in models"
    assert squash(page.locator(".tlist-now-title").inner_text()) == "Facts 5" and squash(crumbs.inner_text()) == "pipeline models"
    assert page.locator(".tlist-page [role=status]").text_content() == "5 tables listed"
    # (the raw table counts in the folder too: the file that names it is kept there)
    assert kinds(page)[:7] == ["All tables 14", "Facts 5", "Dimensions 3", "Models 0", "Other tables 2", "Seeds 0", "Raw tables 1"]
    assert "core 1" in kinds(page) and "seeds 0" not in kinds(page)  # the folders that hold facts, with how many
    # a kind the folder has none of can't be picked, so no pick ends on an empty list
    if page.locator(".rail").is_visible():
        assert page.locator(".rail .rail-item[data-value=seed]").is_disabled() and page.locator(".rail .rail-item[data-value=dimension]").is_enabled()
    else:
        page.locator(".showing-pick").click()
        options = page.get_by_role("listbox", name="Which tables to list").get_by_role("option")
        assert options.filter(has_text="Seeds").is_disabled() and options.filter(has_text="Dimensions").is_enabled()
        page.keyboard.press("Escape")
    # a folder's way up keeps the kind, and the address alone lists the same: both ways
    assert crumbs.get_by_role("link").evaluate_all("(nodes) => nodes.map((node) => node.getAttribute('href'))") == [
        "/models?role=fact&folder=pipeline", "/models?role=fact&folder=pipeline%2Fmodels"]
    page.goto(f"{site}/models?folder=pipeline%2Fmodels%2Fcore&role=dimension")
    rows(3)
    assert sorted(tables(page)) == ["dim_brands", "dim_channels", "dim_currencies"] and showing(page) == "Dimensions in core"
    assert squash(page.locator(".tlist-now-title").inner_text()) == "Dimensions 3" and page.locator(".tlist-group").count() == 0
    # pressing what is picked lets it go: the folder stays. "Show all tables" lets everything go
    show_tables(page, "dimension", "Dimensions")
    rows(4)
    assert location(page) == "/models?folder=pipeline%2Fmodels%2Fcore" and showing(page) == "core"
    page.get_by_role("button", name="Show all tables").click()
    rows(14)
    assert location(page) == "/models" and showing(page) == "All tables" and page.locator(".tlist-now").count() == 0
    # a link from before, by an area's name, opens that area's folder; a folder the project doesn't have lists everything
    page.goto(f"{site}/models?area=Core")
    rows(4)
    assert showing(page) == "core"
    page.goto(f"{site}/models?folder=no/such")
    rows(14)
    assert showing(page) == "All tables" and fits(o)
    assert squash(page.locator(".lin-missing").inner_text()) == "The project has no folder named no/such. Every table is listed."
    # on Overview, an area that is a folder opens the Tables list on that folder, and counts the tables listed there
    page.goto(f"{site}/relationships")
    card = page.locator(".shelf[aria-label='Areas'] a.scard", has_text="Core")
    card.wait_for()
    assert squash(card.inner_text()) == "Core 4 tables" and card.get_attribute("href") == "/models?folder=pipeline%2Fmodels%2Fcore"
    assert page.locator(".shelf[aria-label='Areas'] .scard-what").evaluate_all("(nodes) => nodes.every((node) => node.textContent.trim())")  # no card that says nothing
    card.click()
    rows(4)
    assert showing(page) == "core" and o.errors == []


def test_a_long_kind_shows_a_hundred_then_all_and_folds_back(site, opened):
    """A kind with more than a hundred tables shows a hundred, then all of them, then a hundred again, with the button where it
    was pressed; the link to all of a kind keeps the folder that is picked; and a folder's long name wraps instead of being cut."""
    o, page = opened, opened.page
    rows = lambda count: page.wait_for_function(f"() => {ROOT}.querySelectorAll('.tlist-row[data-name]').length === {count}")  # noqa: E731

    def many(route):  # 130 more facts, kept in a folder of their own with a long name
        response = route.fetch()
        body = response.json()
        like = next(node for node in body["nodes"] if node["id"] == "model.fct_marketing")
        for n in range(130):
            name = f"fct_extra_{n:03d}"
            body["nodes"].append({**like, "id": f"model.{name}", "name": name, "label": name, "metrics": 0, "file": f"pipeline/models/marketing_platforms_and_partners/{name}.sql"})
        route.fulfill(response=response, json=body)
    page.route("**/api/lineage", many)
    page.goto(f"{site}/models?folder=pipeline%2Fmodels")
    page.locator(".tlist-row").first.wait_for()
    # in a folder, a long kind shows its first eight and the way to all of it: the folder stays picked
    facts = page.locator(".tlist-rows[aria-label=Facts]")
    assert facts.locator(".tlist-row").count() == 8
    every = facts.get_by_role("link", name="All 135 facts")
    assert urllib.parse.parse_qs(urllib.parse.urlparse(every.get_attribute("href")).query) == {"folder": ["pipeline/models"], "role": ["fact"]}
    every.click()
    rows(100)
    assert urllib.parse.parse_qs(urllib.parse.urlparse(location(page)).query) == {"folder": ["pipeline/models"], "role": ["fact"]}
    assert squash(page.locator(".tlist-now-title").inner_text()) == "Facts 135" and showing(page) == "Facts in models"
    # a hundred, then all, then a hundred again
    button = page.locator("button.tlist-all")
    assert button.inner_text() == "Show all 135" and button.get_attribute("aria-label") == "Show all 135: Facts"
    button.click()
    rows(135)
    assert button.inner_text() == "Show fewer" and button.get_attribute("aria-expanded") == "true"
    button.scroll_into_view_if_needed()
    before = button.evaluate("(node) => node.getBoundingClientRect().top")
    button.click()
    rows(100)
    assert abs(button.evaluate("(node) => node.getBoundingClientRect().top") - before) <= 1 and button.inner_text() == "Show all 135"
    # the folder's long name is whole, on two lines, and its full path is its title
    if page.locator(".rail").is_visible():
        item = page.locator(".rail .rail-item[data-value='folder pipeline/models/marketing_platforms_and_partners']")
        text = item.locator(".rail-text")
        assert text.inner_text() == "marketing_platforms_and_partners" and item.get_attribute("title") == "pipeline/models/marketing_platforms_and_partners"
        assert text.evaluate("(node) => node.scrollWidth <= node.clientWidth + 1 && node.getBoundingClientRect().height > 20")  # wrapped, not cut
    assert fits(o) and o.errors == []


def test_one_search_bar_leads_overview_tables_and_the_metrics_list(big_site, opened):
    """One bar on every page that is searched: full width under the title and tabs, the magnifier, the "/" key at its
    right. "/" puts the cursor in it, unless the reader is typing somewhere else, and Escape empties it. What each
    bar searches is its own page's."""
    o, page = opened, opened.page
    look = f"""(label) => {{
      const input = [...{ROOT}.querySelectorAll('.find-bar input')].find((node) => node.getAttribute('aria-label') === label);
      const bar = input.closest('.find-bar'), style = getComputedStyle(input), box = bar.getBoundingClientRect(), key = bar.querySelector('.kbd');
      const row = bar.closest('.finder') || bar;  // on the Metrics list the Filter button shares the bar's line
      return {{ bars: {ROOT}.querySelectorAll('.find-bar').length, left: Math.round(box.left), right: Math.round(row.getBoundingClientRect().right),
        height: Math.round(input.getBoundingClientRect().height), radius: style.borderTopLeftRadius, size: style.fontSize,
        glyph: Boolean(bar.querySelector('svg')), key: key.textContent, keyShown: getComputedStyle(key).display !== 'none',
        under: Math.round(box.top - ({ROOT}.querySelector('.line-tabs') || {ROOT}.querySelector('h1')).getBoundingClientRect().bottom), says: input.placeholder }};
    }}"""
    things = api(big_site, "/lineage")["nodes"]
    held = [node for node in things if node["kind"] not in ("metric", "dashboard", "source")]
    whole = api(big_site, "/metrics")["all"]
    pages = [
        ("/relationships", "Find a table, metric or dashboard", f"Find any of {len(things):,} tables, metrics and dashboards", "Find a table or a metric", ".lin-page .shelf"),
        ("/models", "Search tables", f"Find any of {len(held):,} tables", "Find a table", ".tlist-row"),
        ("/metrics", "Search metrics", f"Find any of {whole:,} metrics", "Find a metric", ".mlist .mrow"),
    ]
    seen = []
    for path, label, long, short, drawn in pages:
        page.goto(f"{big_site}{path}")
        page.locator(drawn).first.wait_for()
        if path == "/metrics":
            page.wait_for_function(f"(text) => {ROOT}.querySelector('.find-bar input').placeholder === text", arg=short if o.phone else long)
        found = page.evaluate(look, label)
        assert found["says"] == (short if o.phone else long), path
        seen.append(found)
        # "/" from anywhere on the page that is not a field; a "/" typed in the bar is a letter like any other
        field = page.locator(".find-bar input")
        assert focused(page) != label
        page.keyboard.press("/")
        assert focused(page) == label, path
        page.keyboard.type("a/")
        assert field.input_value() == "a/"
        # Escape empties it, and keeps the cursor there
        page.keyboard.press("Escape")
        assert field.input_value() == "" and focused(page) == label, path
        field.evaluate("(node) => node.blur()")
    # the same bar: its place, its size, its corners, its type, its key
    for found in seen:
        assert found["bars"] == 1 and found["glyph"] and found["key"] == "/" and found["keyShown"] == (not o.phone)
        assert (found["height"], found["radius"], found["size"]) == ((50, "16px", "16px") if o.phone else (56, "16px", "17px"))  # 16px on a phone: Safari doesn't zoom
        assert (found["left"], found["right"]) == (seen[0]["left"], seen[0]["right"])  # full width, the same on each
    assert seen[0]["under"] == seen[1]["under"] and 0 < seen[0]["under"] <= 40 and 0 < seen[2]["under"] <= 40  # under the title and tabs
    # "/" typed in another field stays there
    if wide(page):
        metric = api(big_site, "/metrics/signup_metric_000")
        page.goto(f"{big_site}/metrics?search=signup_metric_000")
        page.locator(".mrow[data-name='signup_metric_000'] .m-split").get_by_role("button").click()
        find = page.get_by_role("dialog", name=f"Group {metric['label']} by").get_by_role("searchbox")
        find.wait_for()
        page.keyboard.press("/")
        assert find.input_value() == "/" and focused(page) == find.get_attribute("aria-label")
    assert fits(o) and o.errors == []


def test_a_pick_low_in_a_tall_side_list_leaves_the_row_where_it_is(site, browser):
    """A project with more folders than the window is high: its side list scrolls inside itself. Whatever is pressed
    in it (a folder in the middle or at the very end, the same folder again, the mark that opens a folder, a kind)
    stays under the pointer, to the pixel, also when the pick leaves one table listed and the list becomes far
    shorter than the side list, and at the page's very end. The short list is then in view beside the side list.
    In narrower space the Showing menu stands for the side list, and a pick there leaves the page where it is."""

    def tall(route):  # forty more folders: three tables in most, one in the last, and a folder inside the one before it
        response = route.fetch()
        body = response.json()
        like = next(node for node in body["nodes"] if node["id"] == "model.fct_marketing")
        for n in range(40):
            for m in range(1 if n == 39 else 3):
                name = f"fct_team_{n:02d}_{m}"
                folder = f"team_{n:02d}/inner" if n == 38 and m == 2 else f"team_{n:02d}"
                body["nodes"].append({**like, "id": f"model.{name}", "name": name, "label": name, "metrics": 0, "file": f"pipeline/models/{folder}/{name}.sql"})
        route.fulfill(response=response, json=body)

    place = f"""(value) => {{
      const rail = {ROOT}.querySelector('.rail');
      const item = [...rail.querySelectorAll('[data-value]')].find((node) => node.dataset.value === value);
      return item ? {{ y: item.getBoundingClientRect().top, page: scrollY, side: rail.scrollTop }} : null;
    }}"""
    settled = "() => new Promise((done) => requestAnimationFrame(() => requestAnimationFrame(done)))"
    count = f"() => {ROOT}.querySelectorAll('.tlist-row[data-name]').length"
    for width, height in ((1440, 900), (1280, 720)):
        context = browser.new_context(viewport={"width": width, "height": height}, color_scheme="dark")
        page = context.new_page()
        errors: list[str] = []
        page.on("pageerror", lambda error: errors.append(str(error)))  # noqa: B023
        page.route("**/api/lineage", tall)
        page.goto(f"{site}/models")
        page.locator(".tlist-row").first.wait_for()
        rail = page.locator(".rail")
        assert rail.is_visible()
        assert rail.evaluate("(node) => node.scrollHeight > node.clientHeight + 400 && node.scrollHeight > innerHeight")  # it scrolls inside itself

        def press(value: str, rows: int | None = None) -> None:
            """Presses one thing of the side list and checks it did not move, nor the page, nor the side list in itself."""
            item = page.locator(f".rail [data-value='{value}']")  # noqa: B023
            item.scroll_into_view_if_needed()
            page.evaluate(settled)  # noqa: B023
            before = page.evaluate(place, value)  # noqa: B023
            item.click()
            if rows is not None:
                page.wait_for_function(f"(n) => ({count})() === n", arg=rows)  # noqa: B023
            page.evaluate(settled)  # noqa: B023
            after = page.evaluate(place, value)  # noqa: B023
            assert after and abs(after["y"] - before["y"]) < 0.5, (width, value, before, after)  # noqa: B023
            assert (after["page"], after["side"]) == (before["page"], before["side"]), (width, value, before, after)  # noqa: B023

        every = page.evaluate(count)
        # down the page first, as a reader deep in a long list is: the side list is stuck under the window's top
        page.evaluate("scrollTo(0, 420)")
        # a folder in the middle, then the same folder again to unpick it
        press("folder pipeline/models/team_20", 3)
        press("folder pipeline/models/team_20", every)
        # the folder at the very end, which leaves one table listed; and again
        press("folder pipeline/models/team_39", 1)
        assert page.evaluate("scrollY") > 300  # still down the page: the short list did not pull it up
        # and its one table is in view, beside the side list: not left above the window, where the list began
        row = page.locator(".tlist-row[data-name]").bounding_box()
        assert row["y"] > 0 and row["y"] + row["height"] < height, (width, row)
        assert abs(page.locator(".catalog-main").bounding_box()["y"] - rail.bounding_box()["y"]) <= 1
        press("folder pipeline/models/team_39", every)
        # the mark that opens a folder low in the tree, and closes it
        press("twist pipeline/models/team_38")
        assert page.locator(".rail [data-value='folder pipeline/models/team_38/inner']").count() == 1
        press("twist pipeline/models/team_38")
        assert page.locator(".rail [data-value='folder pipeline/models/team_38/inner']").count() == 0
        # the side list at its own end, and a folder closed above: the tree gets shorter under the pointer
        press("twist pipeline/models/team_38")
        rail.evaluate("(node) => { node.scrollTop = node.scrollHeight; }")
        press("twist pipeline/models/team_38")
        # at the page's very end, where the box's end has carried the side list part of the way up: it stays
        # there when a pick leaves a short list, and when the next one makes the list longer again
        page.evaluate("scrollTo(0, document.documentElement.scrollHeight)")
        page.evaluate(settled)
        assert rail.bounding_box()["y"] < 0, width
        press("seed", 3)
        assert rail.bounding_box()["y"] < 0, width
        press("seed", every)
        assert rail.bounding_box()["y"] < 0, width
        page.evaluate("scrollTo(0, 420)")
        # a kind, from deep in the side list; then a folder at the end, inside that kind: one table again
        press("dimension", 3)
        press("dimension", every)
        press("fact")
        press("folder pipeline/models/team_39", 1)
        press("folder pipeline/models/team_39")
        assert errors == []
        context.close()

    # narrower: the Showing menu in place of the side list. A pick keeps the page, and the menu, where they are
    context = browser.new_context(viewport={"width": 1024, "height": 768}, color_scheme="dark")
    page = context.new_page()
    page.route("**/api/lineage", tall)
    page.goto(f"{site}/models")
    page.locator(".tlist-row").first.wait_for()
    assert not page.locator(".rail").is_visible()
    every = page.evaluate(count)
    page.evaluate("scrollTo(0, 150)")
    menu = page.locator(".showing-pick")
    for name, rows in (("team_39", 1), ("team_20", 3), ("All tables", every)):
        page.evaluate(settled)
        before = (menu.bounding_box()["y"], page.evaluate("scrollY"))
        menu.click()
        page.get_by_role("listbox", name="Which tables to list").get_by_role("option", name=re.compile(f"^{name}")).click()
        page.wait_for_function(f"(n) => ({count})() === n", arg=rows)
        page.evaluate(settled)
        assert (menu.bounding_box()["y"], page.evaluate("scrollY")) == before, name
    context.close()


def test_each_kind_of_thing_has_its_own_colour_and_none_is_yellow(site, opened):
    """One colour for each kind of thing (raw data, seeds, steps, facts, dimensions, other tables, metrics,
    dashboards), the same on every page; orange only for what is predicted, and no yellow or gold."""
    o, page = opened, opened.page
    page.goto(f"{site}/relationships")
    page.locator(".lin-page .shelf").first.wait_for()
    named = ["source", "seed", "step", "fact", "dimension", "other", "metric", "dashboard", "predicted"]
    colours = page.evaluate(f"""(kinds) => {{
      const style = getComputedStyle({ROOT}.querySelector('.ml'));
      return Object.fromEntries(kinds.map((kind) => [kind, style.getPropertyValue(`--k-${{kind}}`).trim()]));
    }}""", named)
    assert all(re.fullmatch(r"#[0-9a-f]{6}", colour) for colour in colours.values()) and len(set(colours.values())) == len(named)

    def hue(colour: str) -> float:
        r, g, b = (int(colour[at:at + 2], 16) for at in (1, 3, 5))
        most, least = max(r, g, b), min(r, g, b)
        turn = ((g - b) / (most - least)) % 6 if most == r else (b - r) / (most - least) + 2 if most == g else (r - g) / (most - least) + 4
        return (turn * 60 + 360) % 360

    hues = {kind: hue(colour) for kind, colour in colours.items()}
    assert not any(33 <= found <= 70 for found in hues.values())  # no yellow, no gold
    assert [kind for kind, found in hues.items() if found < 33 or found > 345] == ["predicted"]  # orange is for what is predicted
    # every tile on the pages wears its kind's colour
    for path, inside in (("/relationships", ".lin-page"), ("/models", ".tlist-page"), ("/models/fct_predicted_gross_adds", ".thing-page"), ("/metrics/predicted_gross_adds", ".metric-flow")):
        page.goto(f"{site}{path}")
        page.locator(f"{inside} .kind-tile").first.wait_for(state="attached")  # a phone folds the side list, and its tiles, into a menu
        worn = page.evaluate(f"""() => [...{ROOT}.querySelectorAll('{inside} .kind-tile')].map((tile) => [
          [...tile.classList].find((name) => name.startsWith('k-')).slice(2), getComputedStyle(tile).getPropertyValue('--k').trim()])""")
        assert worn and all(colour == colours[kind] for kind, colour in worn), path
        assert yellows(page, inside) == [], path
    assert o.errors == []


def test_nothing_that_is_pressed_zooms_the_page_on_a_second_tap(site, opened):
    """Safari on a phone zooms the whole page in when one place is tapped twice within a moment, and a
    control that changes in place ("See all", then "Show fewer") is tapped twice all the time. Everything
    that is pressed, on every page, takes taps and scrolls and never that zoom (ml.css)."""
    o, page = opened, opened.page
    for path, ready, press in [("/relationships", ".lin-page .shelf", None), ("/models", ".tlist-row", None),
                               ("/models/fct_marketing", ".thing-page .cols-card", "button.stop"), ("/metrics", ".mrow", None), ("/metrics/spend", ".metric-flow", None),
                               ("/dashboards/growth", ".dash-grid, .dashboard, main", None)]:
        page.goto(f"{site}{path}")
        page.locator(ready).first.wait_for()
        if press:
            page.locator(press).first.click()  # an opened list is made of things to press too
        loose = page.evaluate(f"""() => [...{ROOT}.querySelectorAll('a[href], button, summary, input, select, textarea, [role=row], [role=option], [tabindex]')]
          .filter((node) => node.getClientRects().length && getComputedStyle(node).touchAction === 'auto')
          .map((node) => `${{node.tagName}}.${{node.className}}`)""")
        assert loose == [], path
    assert o.errors == []
