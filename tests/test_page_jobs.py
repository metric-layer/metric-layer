"""The Jobs view in a real browser (contract Part 11, D24.7; track PP-sched).

Run with:  uv run --with playwright pytest -m browser tests/test_page_jobs.py

`ml dev` serves a copy of the built template whose jobs.yml has one job with one step, started
without --schedule. Chromium opens the Jobs view, presses Run now and watches the run pass: the
job's card, the list of recent runs, the run's own page with its steps and its log, and the line at the top of the page.
"""

from __future__ import annotations

import json
import re
import shutil
import time
import urllib.request

import pytest

from test_page import Opened, _serve, _stop

pytestmark = pytest.mark.browser

HTML_TITLE = "Refresh <b>now</b><img src=x onerror=alert(1)>"
JOBS_YML = f"""\
version: 1
jobs:
  refresh:
    title: "{HTML_TITLE}"
    steps: [ml build]
"""
RUN_TIMEOUT = 180_000  # one ml build of the template, in a child process


@pytest.fixture(scope="module")
def jobs_site(project, tmp_path_factory):
    """ml dev (no --schedule) on a copy of the built template with a one-step job."""
    root = tmp_path_factory.mktemp("page-jobs") / "demo"
    shutil.copytree(project.root, root, ignore=shutil.ignore_patterns(".lock", "building"))
    (root / "jobs.yml").write_text(JOBS_YML, encoding="utf-8")
    process, base = _serve(root)
    yield base
    _stop(process)


@pytest.fixture
def opened(browser):
    made: list[Opened] = []

    def make(**options) -> Opened:
        made.append(Opened(browser, **options))
        return made[-1]

    yield make
    for each in made:
        each.close()


def test_run_now_on_a_one_step_job_passes(jobs_site, opened):
    o = opened()
    page = o.page
    page.goto(f"{jobs_site}/jobs")
    card = page.locator('.jobs-job[data-job="refresh"]')
    card.wait_for(timeout=30_000)

    # the sidebar: the page is Runs there, as in the cloud's, and lit; Connect AI, when it is served, is at the foot
    links = page.locator(".side-nav > ul > li > a, .side-nav .nav-row > a").all_inner_texts()
    assert links[0] == "Dashboards" and links[-1] == "Runs", links
    assert page.locator(".side-nav").get_by_role("link", name="Runs").get_attribute("aria-current") == "page"
    assert page.locator(".side-nav").get_by_role("link", name="Runs").get_attribute("href") == "/jobs"
    assert page.locator("h1").inner_text() == "Runs" and page.title() == "Runs"

    assert page.locator(".jobs-head .file").inner_text() == "jobs.yml"  # where the jobs are written

    # the title from jobs.yml is text, never markup
    assert card.locator(".jobs-title").inner_text() == HTML_TITLE
    assert page.locator(".jobs b, .jobs img").count() == 0
    # nothing starts this job by itself, so nothing is said of schedules; before its first run there is no list of runs
    assert card.locator(".jobs-starts").inner_text() == "By hand" and page.locator(".jobs-note").count() == 0
    assert card.locator(".jobs-flow-step").all_inner_texts() == ["build"]
    assert card.locator(".jobs-big").inner_text() == "Not run yet" and page.locator(".jobs-recent").is_hidden()

    card.get_by_role("button", name="Run now").click()
    # the card is about the run now, and offers Cancel; the line over the page says what is running
    card.get_by_role("button", name="Cancel").wait_for(timeout=30_000)
    page.wait_for_function(
        """() => /^Job refresh running( · step 1 of 1 \\(ml build\\))?$/.test(
            document.getElementById("ml").shadowRoot.querySelector(".jobs-status")?.textContent || "")""", timeout=60_000)

    # it passes
    card.locator(".jobs-big.ok").wait_for(timeout=RUN_TIMEOUT)
    assert card.locator(".jobs-big").inner_text() == "Succeeded" and card.locator(".jobs-bar.ok").count() == 1
    card.get_by_role("button", name="Run now").wait_for()
    first = page.locator(".jobs-recent .jobs-row").first
    assert first.locator(".jobs-name a").inner_text() == HTML_TITLE
    assert first.locator(".jobs-how").inner_text() == "Succeeded" and first.locator(".jobs-by").inner_text() == "By hand"
    page.wait_for_function('() => document.getElementById("ml").shadowRoot.querySelector(".jobs-status")?.hidden === true', timeout=30_000)

    # a run is a page of its own: its steps, and its log, read whole once it ended
    first.locator(".jobs-name a").click()
    page.wait_for_function("() => /^\\?run=\\d{8}-\\d{6}-refresh$/.test(location.search)")
    step = page.locator(".jobs-step-row")
    step.wait_for(timeout=30_000)
    assert step.count() == 1 and step.locator(".jobs-step-command").inner_text() == "ml build"
    assert page.locator(".jobs-lead").inner_text().startswith("Succeeded · ")
    assert page.locator(".jobs-side").is_hidden()  # the job's only run: no other to go to
    page.wait_for_function(
        """() => {
          const root = document.getElementById("ml").shadowRoot;
          const count = root.querySelector(".jobs-log-count")?.textContent || "";
          return root.querySelectorAll(".jobs-lg").length > 0 && /^[\\d,]+ lines?/.test(count);
        }""", timeout=30_000)
    log = page.locator(".jobs-log-lines").inner_text()
    assert "ml build" in log, log
    assert page.locator(".jobs-log-file").get_attribute("href").endswith("/log")
    # and back to all of them
    page.locator(".crumbs").get_by_role("link", name="Runs").click()
    card.wait_for()
    assert page.evaluate("location.pathname + location.search") == "/jobs"
    assert o.dialogs == [] and o.errors == [], (o.dialogs, o.errors)

    # a phone: the same page, and nothing scrolls sideways
    phone = opened(width=390, height=844)
    phone.page.goto(f"{jobs_site}/jobs")
    phone.page.locator('.jobs-job[data-job="refresh"] .jobs-big.ok').wait_for(timeout=30_000)
    assert phone.page.evaluate("document.documentElement.scrollWidth") <= 390
    phone.page.locator(".jobs-recent .jobs-row .jobs-name a").first.click()
    phone.page.locator(".jobs-lg").first.wait_for(timeout=30_000)
    assert phone.page.evaluate("document.documentElement.scrollWidth") <= 390
    assert phone.errors == [], phone.errors


def test_a_run_that_ends_while_the_page_asks_shows_as_ended(project, tmp_path, opened):
    """A finished build draws the page again, just before its job ends: the answer that says running can
    come after the event that says it ended. The run then showed as running for good."""
    root = tmp_path / "demo"
    shutil.copytree(project.root, root, ignore=shutil.ignore_patterns(".lock", "building"))
    (root / "jobs.yml").write_text("version: 1\njobs:\n  refresh:\n    steps: [ml build, ml test]\n", encoding="utf-8")
    process, base = _serve(root)
    try:
        page = opened().page
        page.goto(f"{base}/jobs")
        card = page.locator('.jobs-job[data-job="refresh"]')
        card.get_by_role("button", name="Run now").click()
        card.get_by_role("button", name="Cancel").wait_for(timeout=30_000)
        late = []

        def status():
            with urllib.request.urlopen(f"{base}/api/jobs/runs?limit=20", timeout=30) as answer:
                return json.load(answer)["items"][0]["status"]

        def answer_late(route):  # what the server said when it was asked, once the run has ended
            answer = route.fetch()
            late.append(answer.json()["items"][0]["status"])
            deadline = time.monotonic() + RUN_TIMEOUT / 1000
            while status() == "running" and time.monotonic() < deadline:
                time.sleep(0.1)
            time.sleep(1)  # the event that it ended has come by now
            late.append(status())
            route.fulfill(response=answer)

        page.route("**/api/jobs/runs?limit=50", answer_late, times=1)
        deadline = time.monotonic() + RUN_TIMEOUT / 1000
        while len(late) < 2 and time.monotonic() < deadline:
            page.wait_for_timeout(100)
        assert late == ["running", "succeeded"], late
        card.locator(".jobs-big.ok").wait_for(timeout=15_000)
        assert card.get_by_role("button", name="Run now").is_enabled()
    finally:
        _stop(process)


def test_three_tabs_on_jobs_leave_ml_dev_answering(jobs_site, browser):
    """Each tab keeps one event stream, the page's own. A browser allows six connections to a
    host, so three tabs that have drawn the Jobs page must leave room for every other request."""
    context = browser.new_context()
    try:
        streams: list[str] = []
        tabs = []
        for _ in range(3):
            page = context.new_page()
            page.on("request", lambda request: streams.append(request.url) if request.url.endswith("/api/events") else None)
            page.goto(f"{jobs_site}/jobs")
            page.locator('.jobs-job[data-job="refresh"]').wait_for(timeout=30_000)
            tabs.append(page)
        tabs[0].wait_for_timeout(500)
        assert len(streams) == 3, streams  # one stream a tab
        said = tabs[0].evaluate("""() => Promise.race([
            fetch('/api/project').then((response) => `answered ${response.status}`),
            new Promise((done) => setTimeout(() => done('no answer in 5 s'), 5000))])""")
        assert said == "answered 200"
        fourth = context.new_page()
        fourth.goto(f"{jobs_site}/jobs", timeout=15_000)
        fourth.locator('.jobs-job[data-job="refresh"]').wait_for(timeout=15_000)
    finally:
        context.close()
