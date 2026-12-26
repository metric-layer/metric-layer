"""A pick never moves the page under the reader (web/dom.js's steadily), in a real browser.

Run with:  uv run --with playwright pytest tests/test_page_place.py -m browser

A chart or a list that is drawn again is emptied first, which makes the page shorter for a moment: a
browser that is scrolled down moves up then, and stays there. Here a control is put near the window's
top, used, and has to be where it was, in a window as high as the rest of the page.
"""

from __future__ import annotations

import shutil
import signal

import pytest
from test_web import free_port, start_ml_dev, wait_for

pytestmark = pytest.mark.browser


@pytest.fixture(scope="module")
def site(project, tmp_path_factory):
    root = tmp_path_factory.mktemp("page-place") / "demo"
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


@pytest.fixture(params=[(1280, 560), (390, 640)], ids=["wide", "phone"])
def page(request, browser):
    width, height = request.param
    context = browser.new_context(viewport={"width": width, "height": height}, color_scheme="light")
    page = context.new_page()
    # Safari moves up as soon as the page is measured while it is short; Chromium waits for the next
    # frame. Measuring after every change makes Chromium behave like Safari.
    page.add_init_script("""
      const fill = Element.prototype.replaceChildren;
      Element.prototype.replaceChildren = function (...nodes) {
        fill.apply(this, nodes);
        const most = document.documentElement.scrollHeight - innerHeight;
        if (scrollY > most) scrollTo(0, most);
      };""")
    yield page
    context.close()


def top_of(control) -> float:
    return control.evaluate("(node) => node.getBoundingClientRect().top")


def put_near_the_top(page, control) -> float:
    """Scrolled to its end with the control 40 px from the window's top: a page that gets any shorter has to move."""
    height = control.evaluate("(node) => document.documentElement.scrollHeight - (node.getBoundingClientRect().top + scrollY - 40)")
    page.set_viewport_size({"width": page.viewport_size["width"], "height": max(400, round(height))})
    page.wait_for_timeout(150)
    control.evaluate("(node) => scrollBy(0, node.getBoundingClientRect().top - 40)")
    page.wait_for_timeout(100)
    assert page.evaluate("scrollY") > 0  # the page is scrolled, so it has somewhere to jump to
    return top_of(control)


def quiet(page) -> None:
    """The pick has been sent (a search waits 180 ms for the next key) and what it changed is drawn."""
    page.wait_for_timeout(300)
    page.wait_for_function("""() => !document.getElementById('ml').shadowRoot.querySelector('.stale, .skeleton, [aria-busy="true"]')""")
    page.wait_for_timeout(100)


def test_a_dashboards_grain(site, page):
    page.goto(f"{site}/dashboards/growth")
    quiet(page)
    for grain in ("Month", "Week"):
        button = page.locator(".control-grain").get_by_role("button", name=grain, exact=True)
        before = put_near_the_top(page, button)
        button.click()
        quiet(page)
        assert abs(top_of(button) - before) < 3, grain


def test_a_metrics_group_by_grain_and_zero(site, page):
    page.goto(f"{site}/metrics/gross_adds")
    quiet(page)
    card = page.locator(".doing-card")
    trigger = card.locator(".control-split .trigger")
    for name in ("brand__name", None):
        before = put_near_the_top(page, trigger)
        trigger.click()
        pop = page.locator(".pop")
        (pop.locator(f'.dim-option[data-name="{name}"]') if name else pop.get_by_role("button", name="Nothing")).click()
        quiet(page)
        assert abs(top_of(trigger) - before) < 3, name
    for control in (card.locator(".control-grain").get_by_role("button", name="Month", exact=True), card.get_by_role("switch")):
        before = put_near_the_top(page, control)
        control.click()
        quiet(page)
        assert abs(top_of(control) - before) < 3


def test_the_group_by_row_under_the_chart(site, page):
    """It groups the chart above it without moving: the chart gets taller by its legend, the row stays."""
    if page.viewport_size["width"] < 500:  # as wide as many phones, where the sentence under the options loses a line
        page.set_viewport_size({"width": 360, "height": 740})
    page.goto(f"{site}/metrics/gross_adds")
    quiet(page)
    head = page.locator(".more-card .fold-head", has_text="Group by")
    if head.get_attribute("aria-expanded") != "true":
        head.click()
    option = page.locator('.split-option[data-dimension="brand__name"]')
    for grouped in (True, False):
        before = put_near_the_top(page, option)
        option.evaluate("(node) => node.click()")  # Playwright's click would scroll to it first
        quiet(page)
        assert option.get_attribute("aria-pressed") == str(grouped).lower() and abs(top_of(option) - before) < 3, grouped
        assert page.locator(".split-note").inner_text() == (
            "The chart is grouped by Brand. Show the chart" if grouped else "Pick one to group the chart by it. Show the chart")
    page.get_by_role("button", name="Show the chart").evaluate("(node) => node.click()")
    page.wait_for_timeout(900)
    assert -5 < top_of(page.locator(".doing-card")) < 60


def test_room_lent_below_is_given_back(site, page):
    """A search that leaves few rows keeps the box where it is; scrolled up, the page is its own length again."""
    page.goto(f"{site}/models")
    quiet(page)
    box = page.get_by_role("searchbox").first
    before = put_near_the_top(page, box)
    box.fill("dim_brands")
    page.wait_for_function("() => document.getElementById('ml').shadowRoot.querySelectorAll('.tlist-row[data-name]').length === 1")
    quiet(page)
    assert abs(top_of(box) - before) < 3
    page.evaluate("scrollTo(0, 0)")
    page.wait_for_timeout(200)
    assert page.evaluate("[...document.getElementById('ml').shadowRoot.querySelectorAll('*')].every((node) => !node.style.minHeight)")
