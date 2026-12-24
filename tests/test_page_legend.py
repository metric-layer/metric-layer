"""A chart's legend picks what the chart shows: one series, or any set of them.

With everything on, a click shows that series alone; from there each click adds one or takes one
away (web/legend.js). The picks last while the page is open: other dates, another grain and the
chart full screen show the same series.
"""

from __future__ import annotations

import pytest

from test_page import hover, opened, settle, site  # noqa: F401 (fixtures)

pytestmark = pytest.mark.browser

SELECTED = """async (selector) => {
  const echarts = await import("/assets/vendor/echarts.esm.min.js");
  const host = document.getElementById("ml").shadowRoot.querySelector(selector);
  const chart = echarts.getInstanceByDom(host) || echarts.getInstanceByDom(host.firstElementChild);
  return Object.entries(chart.getOption().legend[0].selected).filter(([, on]) => on).map(([name]) => name.split("|").pop()).sort();
}"""
BRANDS = ["Aurora", "Bolt", "Comet", "Delta", "Ember"]


def shown(page, block: str = ".grid .b-line") -> list[str]:
    """What the chart shows; its legend must say the same."""
    pressed = page.locator(f"{block} .legend button[aria-pressed=true]").all_inner_texts()
    found = page.evaluate(SELECTED, f"{block} .chart")
    assert sorted(text.strip() for text in pressed) == found
    return found


def item(page, name: str, block: str = ".grid .b-line"):
    return page.locator(f"{block} .legend").get_by_role("button", name=name, exact=True)


def test_clicks_pick_exactly_what_the_chart_shows(site, opened):  # noqa: F811
    o = opened()
    page = o.dashboard(site, "channels")  # CPA by brand: five lines
    reset = page.locator(".b-line .legend .reset")
    assert shown(page) == BRANDS and reset.is_hidden()
    item(page, "Bolt").click()
    assert shown(page) == ["Bolt"] and reset.is_visible()  # the first click: this one alone
    item(page, "Ember").click()
    item(page, "Aurora").click()
    assert shown(page) == ["Aurora", "Bolt", "Ember"]  # then each click adds one
    item(page, "Bolt").click()
    assert shown(page) == ["Aurora", "Ember"]  # or takes one away
    # the tooltip reads only what is shown
    hover(page, page.locator(".b-line .chart"), 0.5)
    assert sorted(page.locator(".b-line .chart .tip .tip-name").all_inner_texts()) == ["Aurora", "Ember"]
    reset.click()
    assert shown(page) == BRANDS and reset.is_hidden()
    assert o.errors == []


def test_all_of_them_or_none_is_everything(site, opened):  # noqa: F811
    page = opened().dashboard(site, "channels")
    item(page, "Comet").click()
    item(page, "Comet").click()  # the last one taken away: an empty chart helps nobody
    assert shown(page) == BRANDS
    for name in BRANDS:
        item(page, name).click()
    assert shown(page) == BRANDS and page.locator(".b-line .legend .reset").is_hidden()
    item(page, "Delta").click()
    assert shown(page) == ["Delta"]  # and a click shows one alone again


def test_the_keyboard_picks_too_and_each_button_says_what_it_does(site, opened):  # noqa: F811
    page = opened().dashboard(site, "channels")
    bolt, ember = item(page, "Bolt"), item(page, "Ember")
    assert bolt.get_attribute("title") == "Click to show only this. Then click others to add them."
    bolt.focus()
    page.keyboard.press("Enter")
    ember.focus()
    assert ember.get_attribute("title") == "Click to add this." and bolt.get_attribute("title") == "Click to show all."
    page.keyboard.press("Space")
    assert shown(page) == ["Bolt", "Ember"] and bolt.get_attribute("title") == "Click to take this away."


def test_the_picks_last_through_a_new_grain_and_full_screen(site, opened):  # noqa: F811
    o = opened()
    page = o.dashboard(site, "channels")
    item(page, "Bolt").click()
    item(page, "Ember").click()
    page.locator(".control-grain").get_by_role("button", name="Month").click()
    page.wait_for_function("() => location.search.includes('grain=month')")
    settle(page)
    assert shown(page) == ["Bolt", "Ember"]
    area = page.locator(".grid .b-area .legend button[aria-pressed=false]")
    assert area.count() == 0  # another chart keeps its own
    page.locator(".grid .b-line .block-menu-button").click()
    page.locator(".grid .b-line").get_by_role("menuitem", name="Full screen").click()
    full = page.locator(".full-card")
    full.locator(".chart canvas").wait_for()
    assert shown(page, ".full-card") == ["Bolt", "Ember"]
    item(page, "Aurora", ".full-card").click()
    page.keyboard.press("Escape")
    page.wait_for_function("() => !location.search.includes('full')")
    assert shown(page) == ["Aurora", "Bolt", "Ember"]  # picked there, shown here
    assert o.errors == []


def test_a_split_on_a_metrics_page(site, opened):  # noqa: F811
    o = opened()
    page = o.page
    page.goto(f"{site}/metrics/cpa?by=brand__name")
    page.locator(".explore-result .legend button").nth(4).wait_for()
    item(page, "Bolt", ".explore-result").click()
    item(page, "Comet", ".explore-result").click()
    assert shown(page, ".explore-result") == ["Bolt", "Comet"]
    assert o.errors == []
