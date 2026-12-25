"""Part of a dashboard inside a web page (ml.js's `embed` and `fetch`), and how a chart draws a
period that isn't over. The hosted site's landing page is made of the first.

Run with: uv run --with playwright pytest -m browser
"""

from __future__ import annotations

import json

import pytest

from test_page import DRAWN, opened, site  # noqa: F401 (fixtures)

pytestmark = pytest.mark.browser

EMBED = """async (options) => {
  const { mount } = await import("/assets/ml.js");
  document.body.replaceChildren();
  const host = document.createElement("div");
  host.id = "ml";
  document.body.append(host);
  localStorage.setItem("ml:/nowhere:theme", "dark"); // another page's pick: an embed keeps its own theme
  window.asked = [];
  window.went = [];
  window.handle = mount(host, {
    apiBase: "/nowhere", chrome: "embedded", theme: "light", ...options,
    // The host answers the page's calls: here from ml dev, on a page of files from saved answers.
    fetch: (url, init) => { window.asked.push([init.method, url, init.body || null]); return fetch(url.replace("/nowhere", "/api"), init); },
    onNavigate: (path) => { window.went.push(path); window.handle.navigate(path); },
  });
  window.handle.navigate("/dashboards/growth");
}"""


def embed(o, site, **options):
    o.page.goto(site)
    o.page.wait_for_function(DRAWN, timeout=30_000)
    o.requests.clear()
    o.page.evaluate(EMBED, options)
    o.page.wait_for_function(DRAWN, timeout=30_000)
    o.page.evaluate("window.handle.ready()")
    return o.page


def test_an_embed_shows_the_blocks_and_controls_it_names(site, opened):  # noqa: F811
    o = opened()
    page = embed(o, site, embed={"blocks": [6, 2], "controls": ["dates", "brand__name"], "dates": "presets"})
    # only the blocks asked for, in that order, asked for by their place in the file
    assert page.locator(".card").count() == 2
    assert page.locator(".card").nth(0).get_attribute("class").split()[1] == "b-bar"
    assert page.locator(".card").nth(1).locator(".stat-head").inner_text().startswith("CPA")
    posted = [url for method, url, _ in page.evaluate("window.asked") if method == "POST"]
    assert posted == ["/nowhere/dashboards/growth/blocks/6", "/nowhere/dashboards/growth/blocks/2"]
    # nothing of the app around them, and nothing for the people who run it
    assert page.locator(".top, .page-tabs, .head, h1").count() == 0
    assert page.locator(".controls .control-label").all_inner_texts() == ["Dates", "Brand"]
    assert page.locator(".status").first.is_hidden()
    assert page.locator(".ml").get_attribute("data-theme") == "light"
    # a filter the page doesn't offer can't be clicked into: channel groups stay plain bars
    page.locator(".b-bar .bar-row, .b-bar [data-value], .b-bar .bar").first.click()
    page.wait_for_timeout(200)
    assert page.evaluate("window.went").count("/dashboards/growth") == len(page.evaluate("window.went"))
    assert o.errors == []


def test_an_embeds_dates_are_a_plain_menu_of_the_files_ranges(site, opened):  # noqa: F811
    o = opened()
    page = embed(o, site, embed={"blocks": [0], "controls": ["dates"], "dates": "presets"})
    assert page.locator(".control-dates .trigger").inner_text() == "Last 90 days · 20 Sep – 18 Dec"
    before = page.locator(".stat-value").inner_text()
    page.locator(".control-dates .trigger").click()
    items = page.locator(".menu-item")
    assert items.count() == 9 and items.nth(1).inner_text().split("\n")[0] == "Last 30 days"
    assert page.locator("input[type=date]").count() == 0  # no range of the visitor's own
    items.nth(1).click()
    page.wait_for_function("(before) => document.getElementById('ml').shadowRoot.querySelector('.stat-value').textContent !== before", arg=before)
    assert page.locator(".control-dates .trigger").inner_text() == "Last 30 days · 19 Nov – 18 Dec"
    assert page.evaluate("window.went") == ["/dashboards/growth?dates=last_30_days"]
    assert json.loads(page.evaluate("window.asked").pop()[2])["dates"] == "last_30_days"
    assert o.errors == []


def test_an_embeds_dates_that_look_ahead_fit_their_button(site, opened):  # noqa: F811
    o = opened()
    page = embed(o, site, embed={"blocks": [0], "controls": ["dates"], "dates": "presets"})
    page.evaluate("window.handle.navigate('/dashboards/growth?dates=last_90_days_and_next_month')")
    trigger = page.locator(".control-dates .trigger", has_text="next month")
    trigger.wait_for()
    assert trigger.inner_text() == "Last 90 days + next month"  # its days are in the menu, and here:
    assert trigger.get_attribute("title").startswith("Last 90 days and next month · 20 Sep")
    assert trigger.get_attribute("aria-label").startswith("Dates: Last 90 days and next month, 20 Sep")
    assert trigger.locator(".trigger-text").evaluate("(text) => text.scrollWidth - text.clientWidth") <= 0
    assert o.errors == []


def test_an_embed_with_no_controls_is_only_its_blocks(site, opened):  # noqa: F811
    o = opened()
    page = embed(o, site, embed={"blocks": [1], "controls": False})
    assert page.locator(".controls").is_hidden() and page.locator(".card").count() == 1
    assert page.locator("button:visible").all_inner_texts() == [""]  # the block's own menu
    assert o.errors == []


SERIES = """async () => {
  const echarts = await import("/assets/vendor/echarts.esm.min.js");
  const root = document.getElementById("ml").shadowRoot;
  return [...root.querySelectorAll(".chart")].map((host) => {
    const chart = echarts.getInstanceByDom(host) || echarts.getInstanceByDom(host.firstElementChild);
    return chart.getOption().series.map((s) => ({ id: s.id, type: s.type, data: (s.data || []).map((d) => (d && typeof d === "object" ? { open: d.symbol !== "none" } : d === null ? null : "joined")) }));
  });
}"""


def test_a_week_that_isnt_over_is_joined_the_same_way_whatever_the_metric(site, opened):  # noqa: F811
    """An open marker says "so far", for a total and for a rate alike, with a lighter line to it from
    the last whole week. No whole week is drawn in the lighter line."""
    o = opened()
    page = o.dashboard(site, "channels")  # an area of gross adds and lines of CPA, by week
    page.wait_for_timeout(200)
    area, line, _ = page.evaluate(SERIES)
    for drawn, count in ((area, 8), (line, 5)):
        ghosts = [s for s in drawn if s["id"].endswith("partial")]
        assert len(ghosts) == count and all([d for d in s["data"] if d] == [{"open": False}, {"open": True}] for s in ghosts)
    assert o.errors == []
