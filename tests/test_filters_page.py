"""PD2's controls in a real browser (contract Part 11, D13.1, D13.3 and D13.7; Part 12,
12.2.5; boards P11-Filters, P11-FilterBuilder and P11-GrainsFiltersPhone).

Run with:  uv run --with playwright pytest -m browser tests/test_filters_page.py

`ml dev` serves the template plus PD2's orders (tests/fixtures/pd2: a number dimension,
order__amount, and a yes-or-no one, order__is_paid) and the dashboard orders_filters.yml.
Each control is tried at 1280 and 390 px wide: what it draws, its part of the link (read,
written, and read back), and what a block's request carries.

What the server already does is checked end to end: a number filter and a yes-or-no
filter narrow the blocks, and the Metrics page's Advanced builder sends `where` to
POST /explore. Metric conditions, segments, + Filter's entry and a number filter's
default reach describe.filters[] only with PD2's dashboard wiring in P1-api's files
(dashboards.py, dashboard_api.py), so these tests add them to the describe payload
themselves. With that wiring, `ml dev` also serves tests/fixtures/pd2/orders_dashboard.yml
(every kind of D13.2), and the end-to-end checks read the blocks' requests and the
server's answers there; without it they are skipped.

With ML_PD2_SHOTS set to a folder, each test saves screenshots of its control there.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import signal
from pathlib import Path
from urllib.parse import parse_qsl, quote

import pytest

from metric_layer.build import build
from metric_layer.project import load_project
from metric_layer.scaffold import create_project
from test_web import free_port, start_ml_dev, wait_for

pytestmark = pytest.mark.browser

FIXTURES = Path(__file__).parent / "fixtures" / "pd2"
DASHBOARD = "orders_filters"
WIRING = "needs PD2's dashboard wiring in P1-api's files"
EVERY = "orders"  # orders_dashboard.yml: brand 0, channel group 1 (exclude Display), amount 2 (>= 100), metric 3, segment 4


def _wired() -> bool:
    from metric_layer import dashboard_api

    return hasattr(dashboard_api, "_builder")


wired = pytest.mark.skipif(not _wired(), reason=WIRING)
SHOTS = Path(os.environ["ML_PD2_SHOTS"]) if os.environ.get("ML_PD2_SHOTS") else None
WIDTHS = [1280, 390]
NOT_A_NUMBER = "Type a number with digits only, like 1000 or 99.5."

# Every card has drawn (or failed): none is still loading.
DRAWN = """() => {
  const root = document.getElementById("ml")?.shadowRoot || document.getElementById("host")?.shadowRoot;
  const cards = root ? [...root.querySelectorAll(".card")] : [];
  return cards.length > 0 && cards.every((card) => card.dataset.state && !card.hasAttribute("aria-busy"));
}"""

# The entries PD2's wiring adds to describe.filters[] (D13.6), after the file's three:
# brand__name (0), order__amount (1) and order__is_paid (2).
METRIC, TOP, SEGMENT, PAID_ONLY, BUILDER = 3, 4, 5, 6, 7
SOCIAL_OR_BIG = {"any": [
    {"dimension": "channel__group_name", "op": "in", "values": ["Social"]},
    {"dimension": "order__amount", "op": ">=", "values": [250]},
    {"all": [{"dimension": "brand__name", "op": "in", "values": ["Aurora"]},
             {"dimension": "channel__name", "op": "not_in", "values": ["TikTok"]}]},
]}
OPTIONS = [
    {"dimension": "brand__name", "label": "Brand", "kind": "category"},
    {"dimension": "channel__name", "label": "Channel", "kind": "category"},
    {"dimension": "channel__group_name", "label": "Channel group", "kind": "category"},
    {"dimension": "order__amount", "label": "Order amount", "kind": "category"},
    {"dimension": "order__is_paid", "label": "Paid", "kind": "category"},
    {"dimension": "brand", "label": "Brand key", "kind": "entity"},
    {"dimension": "channel", "label": "Channel key", "kind": "entity"},
]
EXTRA = [
    {"kind": "metric", "label": "Busy brands", "metric": "orders", "by": "brand", "op": ">=", "value": 20,
     "ops": [">=", "<=", ">", "<", "top", "bottom"]},
    {"kind": "metric", "label": "Biggest brands", "metric": "order_value", "by": "brand", "op": "top", "value": 3,
     "ops": [">=", "<=", ">", "<", "top", "bottom"]},
    {"kind": "segment", "segment": "Social or big orders", "label": "Social or big orders", "default": "off", "where": SOCIAL_OR_BIG},
    {"kind": "segment", "segment": "Paid only", "label": "Paid only", "default": "on",
     "where": {"all": [{"dimension": "order__is_paid", "op": "=", "values": [True]}]}},
    {"kind": "builder", "dimension": "+filter", "label": "+ Filter", "options": OPTIONS},
]


# ---- the browser and the server ----------------------------------------------------------------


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


@pytest.fixture(scope="session")
def site(tmp_path_factory):
    """ml dev on the template plus PD2's orders and its dashboard, built once."""
    root = create_project(tmp_path_factory.mktemp("pd2-page") / "orders")
    for name in ("fct_orders.sql", "orders.yml"):
        shutil.copy(FIXTURES / name, root / "pipeline" / "models" / name)
    shutil.copy(FIXTURES / f"{DASHBOARD}.yml", root / "dashboards" / f"{DASHBOARD}.yml")
    if _wired():  # every kind of D13.2 builds and reaches describe only with the wiring
        shutil.copy(FIXTURES / "orders_dashboard.yml", root / "dashboards" / f"{EVERY}.yml")
    lines: list[str] = []
    build(load_project(root), say=lines.append)
    assert any("dashboards valid" in line for line in lines), lines
    port = free_port()
    process = start_ml_dev(root, port)
    wait_for(port, process)
    yield f"http://127.0.0.1:{port}"
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=10)
    except Exception:
        process.kill()


class Opened:
    """A page, what went wrong on it, and the bodies of the block and explore requests."""

    def __init__(self, browser, width: int):
        self.width = width
        self.context = browser.new_context(viewport={"width": width, "height": 900 if width > 500 else 844})
        self.page = self.context.new_page()
        self.errors: list[str] = []
        self.blocks: list[dict] = []
        self.explores: list[dict] = []
        self.page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("request", self._seen)

    def _seen(self, request):
        if request.method == "POST" and request.url.endswith("/api/explore"):
            self.explores.append(request.post_data_json or {})

    def wired(self, *, extra=True, boolean=True, describe=None):
        """Adds what PD2's wiring will put in the describe payload, and records each block's
        request. Metric conditions and segments are taken out of what reaches today's server,
        which can't apply them yet; `where` it reads and leaves alone."""
        def answer(route):
            response = route.fetch()
            body = response.json()
            # The test's own entries stand in for PD2's kinds, the same with or without the wiring
            # (whose server sends a + Filter entry, and real metric and segment entries for a file's).
            body["filters"] = [f for f in body["filters"] if f.get("kind") not in ("metric", "segment", "builder")]
            for each in body["filters"]:
                if boolean and each["dimension"] == "order__is_paid":
                    each["kind"] = "boolean"
            if extra:
                body["filters"].extend(json.loads(json.dumps(EXTRA)))
            if describe:
                describe(body)
            route.fulfill(response=response, json=body)

        def block(route):
            sent = route.request.post_data_json or {}
            self.blocks.append(sent)
            route.continue_(post_data=json.dumps({k: v for k, v in sent.items() if k not in ("conditions", "segments")}))

        self.page.route(f"**/api/dashboards/{DASHBOARD}", answer)
        self.page.route(f"**/api/dashboards/{DASHBOARD}/blocks/*", block)
        return self

    def dashboard(self, base: str, query: str = ""):
        del self.blocks[:]
        self.page.goto(f"{base}/dashboards/{DASHBOARD}{query}")
        self.page.wait_for_function(DRAWN, timeout=30_000)
        self.page.wait_for_timeout(150)
        return self.page

    def answered(self, base: str, query: str = "", index: int = 0) -> tuple[dict, dict]:
        """orders_dashboard.yml opened with a link: block `index`'s request, as the page
        sent it, and the server's answer."""
        def wanted(response) -> bool:
            return response.request.method == "POST" and response.url.endswith(f"/api/dashboards/{EVERY}/blocks/{index}")

        with self.page.expect_response(wanted, timeout=30_000) as info:
            self.page.goto(f"{base}/dashboards/{EVERY}{query}")
        self.page.wait_for_function(DRAWN, timeout=30_000)
        self.page.wait_for_timeout(150)
        return info.value.request.post_data_json or {}, info.value.json()

    def served(self, body: dict, index: int = 0) -> dict:
        """The server's answer to a block request this test writes itself."""
        return self.page.evaluate("""async ([path, body]) => {
          const response = await fetch(path, {method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)});
          return response.json();
        }""", [f"/api/dashboards/{EVERY}/blocks/{index}", body])

    def close(self):
        self.context.close()


@pytest.fixture
def opened(browser):
    made: list[Opened] = []

    def make(width: int = 1280) -> Opened:
        made.append(Opened(browser, width))
        return made[-1]

    yield make
    for each in made:
        each.close()


def settle(page) -> None:
    page.wait_for_timeout(120)
    page.wait_for_function(DRAWN, timeout=30_000)
    page.wait_for_timeout(150)


def query(page) -> list[tuple[str, str]]:
    return parse_qsl(page.evaluate("location.search.slice(1)"), keep_blank_values=True)


def shot(page, name: str, width: int) -> None:
    if SHOTS:
        SHOTS.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=str(SHOTS / f"{name}-{width}.png"))


def toasts(page) -> list[str]:
    return page.locator(".toast").all_inner_texts()


def stat(page, index: int = 0) -> str:
    return page.locator(".b-stat .stat-value").nth(index).inner_text()


BLOCKS = 5  # orders_filters.yml's blocks: each pick runs all of them


def latest(o: Opened) -> list[dict]:
    """The block requests of the last pick (or of the page's first drawing)."""
    assert len(o.blocks) >= BLOCKS, o.blocks
    return o.blocks[-BLOCKS:]


def sent(o: Opened, key: str = "filters") -> list:
    """What every block request of the last pick carried under `key`."""
    return [body.get(key) for body in latest(o)]


def tree_of(page) -> dict | None:
    found = dict(query(page)).get("w")
    if found is None:
        return None
    return json.loads(base64.urlsafe_b64decode(found + "=" * (-len(found) % 4)).decode("utf-8"))


def w(tree: dict) -> str:
    return base64.urlsafe_b64encode(json.dumps(tree, separators=(",", ":")).encode()).decode().rstrip("=")


# ---- number filters (D13.1's range control) ----------------------------------------------------


@pytest.mark.parametrize("width", WIDTHS)
def test_a_number_filter_is_a_range_with_an_operator_and_the_data_s_ends(site, opened, width):
    o = opened(width).wired(extra=False)
    page = o.dashboard(site)
    control = page.locator(".control-number[data-dimension=order__amount]")
    button = control.locator(".trigger")
    assert control.locator(".control-label").inner_text() == "Order amount" and button.inner_text() == "All"
    everything = stat(page)

    button.click()
    pop = page.locator(".number-pop")
    assert pop.locator(".number-heading").inner_text() == "Order amount is"
    assert pop.locator(".op-trigger").inner_text() == "between"
    pop.locator(".number-hints").get_by_text("Highest: 299").wait_for()
    assert pop.locator(".number-hints").inner_text().split("\n") == ["Lowest in the data: 1", "Highest: 299"]
    inputs = pop.locator(".number-input")
    assert inputs.count() == 2 and inputs.first.get_attribute("inputmode") == "decimal"
    if width < 500:  # a sheet from the bottom, 16 px inputs
        assert inputs.first.evaluate("(n) => getComputedStyle(n).fontSize") == "16px"
        assert pop.evaluate("(n) => getComputedStyle(n).position") == "fixed"
    inputs.first.fill("100")
    inputs.nth(1).fill("200")
    shot(page, "number-between", width)
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == [("op.order__amount", "between"), ("f.order__amount", "100"), ("f.order__amount", "200")]
    assert button.inner_text() == "100 – 200"
    assert sent(o) and all(each == {"order__amount": {"op": "between", "values": [100, 200]}} for each in sent(o))
    narrowed = stat(page)
    assert narrowed != everything  # the blocks are narrowed by the server, today

    # the operator menu: seven operators with their symbols, then is blank and isn't blank
    button.click()
    assert [inputs.first.input_value(), inputs.nth(1).input_value()] == ["100", "200"]
    pop.locator(".op-trigger").click()
    menu = page.locator(".op-pop")
    assert [item.split("\n")[0] for item in menu.locator(".op-item").all_inner_texts()] == [
        "between", "at least", "at most", "more than", "less than", "equals", "not equals", "is blank", "isn't blank"]
    assert menu.locator(".op-item[data-op='>='] .op-symbol").inner_text() == ">="
    shot(page, "number-operators", width)
    menu.locator(".op-item[data-op='>=']").click()
    assert inputs.count() == 1 and inputs.first.input_value() == "100"  # at least keeps the bottom of the range
    inputs.first.fill("1,000")
    inputs.first.press("Enter")
    error = pop.locator(".number-error")
    assert error.inner_text() == NOT_A_NUMBER and inputs.first.get_attribute("aria-invalid") == "true"
    shot(page, "number-refused", width)
    for refused in ("1e9", "0x10", "NaN", "1 000", "--5"):
        inputs.first.fill(refused)
        pop.get_by_role("button", name="Apply").click()
        assert error.inner_text() == NOT_A_NUMBER and pop.is_visible(), refused
    inputs.first.fill("1234567890123456")
    pop.get_by_role("button", name="Apply").click()
    assert error.inner_text() == "A number has at most 15 digits before the point and 6 after."
    inputs.first.fill("250")
    inputs.first.press("Enter")
    settle(page)
    assert query(page) == [("op.order__amount", ">="), ("f.order__amount", "250")] and button.inner_text() == "at least 250"
    assert all(each == {"order__amount": {"op": ">=", "values": [250]}} for each in sent(o))

    # is blank: no inputs; the link has op.<dim> alone
    button.click()
    pop.locator(".op-trigger").click()
    page.locator(".op-pop .op-item[data-op=is_null]").click()
    assert inputs.count() == 0
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == [("op.order__amount", "is_null")] and button.inner_text() == "blank only"
    assert all(each == {"order__amount": {"op": "is_null"}} for each in sent(o))

    # Back steps through the picks; a copied link reopens the same view
    page.go_back()
    settle(page)
    assert button.inner_text() == "at least 250"
    o.dashboard(site, "?op.order__amount=between&f.order__amount=100&f.order__amount=200")
    assert button.inner_text() == "100 – 200" and stat(page) == narrowed

    # Escape and Cancel change nothing; both ends empty is All again
    button.click()
    inputs.first.fill("5")
    page.keyboard.press("Escape")
    assert page.locator(".number-pop").count() == 0 and button.inner_text() == "100 – 200"
    button.click()
    inputs.first.fill("")
    inputs.nth(1).fill("")
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == [] and button.inner_text() == "All" and stat(page) == everything
    assert o.errors == []


NUMBER_LINKS = [
    # the board's table: the link, the button, what a request carries
    ("op.order__amount=between&f.order__amount=100&f.order__amount=500", "100 – 500", {"op": "between", "values": [100, 500]}),
    ("op.order__amount=between&f.order__amount=100&f.order__amount=", "at least 100", {"op": "between", "values": [100, None]}),
    ("op.order__amount=between&f.order__amount=&f.order__amount=500", "at most 500", {"op": "between", "values": [None, 500]}),
    ("op.order__amount=%3E%3D&f.order__amount=250", "at least 250", {"op": ">=", "values": [250]}),
    ("op.order__amount=%3C%3D&f.order__amount=250", "at most 250", {"op": "<=", "values": [250]}),
    ("op.order__amount=%3E&f.order__amount=250", "more than 250", {"op": ">", "values": [250]}),
    ("op.order__amount=%3C&f.order__amount=250", "less than 250", {"op": "<", "values": [250]}),
    ("op.order__amount=%3D&f.order__amount=250", "250", {"op": "=", "values": [250]}),
    ("op.order__amount=!%3D&f.order__amount=250", "not 250", {"op": "!=", "values": [250]}),
    ("op.order__amount=is_null", "blank only", {"op": "is_null"}),
    ("op.order__amount=is_not_null", "no blanks", {"op": "is_not_null"}),
    ("f.order__amount=99.5&f.order__amount=1250", "99.5 – 1,250", {"op": "between", "values": [99.5, 1250]}),  # the file's op
]


def test_every_number_link_shape_round_trips(site, opened):
    """D13.3 and the board's "button's words": each link draws its words, sends its request,
    and stays as it came; a link that can't be used is dropped, and said."""
    o = opened().wired(extra=False)
    page = o.page
    button = page.locator(".control-number[data-dimension=order__amount] .trigger")
    for link, words, request in NUMBER_LINKS:
        o.dashboard(site, f"?{link}")
        assert button.inner_text() == words, link
        assert sent(o) and all(each == {"order__amount": request} for each in sent(o)), link
        assert query(page) == parse_qsl(link, keep_blank_values=True), link
        assert toasts(page) == [], link
    # an operator that isn't one is left out, and the values keep the file's operator
    o.dashboard(site, "?op.order__amount=gt&f.order__amount=5")
    assert '"gt" isn\'t a way to filter Order amount; it was left out' in toasts(page)
    assert query(page) == [("f.order__amount", "5")] and button.inner_text() == "at least 5"
    assert all(each == {"order__amount": {"op": "between", "values": [5, None]}} for each in sent(o))
    # values that aren't numbers leave the filter out
    for link, said in [
        ("f.order__amount=1e9", '"1e9" isn\'t a number for Order amount; the filter was left out'),
        ("op.order__amount=between&f.order__amount=1%2C000", '"1,000" isn\'t a number for Order amount; the filter was left out'),
    ]:
        o.dashboard(site, f"?{link}")
        assert said in toasts(page), link
        assert not [key for key, _ in query(page) if key == "f.order__amount"] and button.inner_text() in ("All", "between"), link
        assert all("order__amount" not in (each or {}) or each["order__amount"].get("op") == "between" for each in sent(o)), link
    # the parameters of controls this page doesn't have stay as they came, and are never sent
    o.dashboard(site, "?m.spend=gt5&op.brand__region=gt&s.top=10&w=abc")
    assert query(page) == [("m.spend", "gt5"), ("op.brand__region", "gt"), ("s.top", "10"), ("w", "abc")]
    assert all(not {"filters", "where", "conditions", "segments"} & set(body) for body in latest(o))
    assert o.errors == []


def test_a_number_default_from_the_file_is_the_starting_range(site, opened):
    """`default: [100, null]` (D13.2) opens as "at least 100"; All is then said in the link
    (an empty f.) and in the request (both ends open)."""
    o = opened().wired(extra=False, describe=lambda body: body["filters"][1].update(default=[100, None]))
    page = o.dashboard(site)
    button = page.locator(".control-number[data-dimension=order__amount] .trigger")
    assert button.inner_text() == "at least 100" and query(page) == []
    assert all("order__amount" not in (each or {}) for each in sent(o))  # the file's own default: nothing to send
    button.click()
    pop = page.locator(".number-pop")
    assert [x.input_value() for x in pop.locator(".number-input").all()] == ["100", ""]
    pop.locator(".number-input").first.fill("")
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == [("f.order__amount", "")] and button.inner_text() == "All"
    assert all(each == {"order__amount": {"op": "between", "values": [None, None]}} for each in sent(o))
    o.dashboard(site, "?f.order__amount=")
    assert button.inner_text() == "All"
    assert o.errors == []


@wired
def test_a_number_default_narrows_the_blocks_end_to_end(site, opened):
    """With the wiring, a file's default range applies when the link has none, and All clears it."""
    o = opened()
    body, answer = o.answered(site)
    button = o.page.locator(".control-number[data-dimension=order__amount] .trigger")
    assert button.inner_text() == "at least 100"
    every = o.served({"filters": {"order__amount": []}})["value"]
    assert answer["value"] == o.served({})["value"] < every
    body, answer = o.answered(site, "?f.order__amount=")
    assert button.inner_text() == "All" and answer["value"] == every
    assert o.errors == []


# ---- yes-or-no filters --------------------------------------------------------------------------


@pytest.mark.parametrize("width", WIDTHS)
def test_a_yes_or_no_filter_is_true_false_or_all(site, opened, width):
    o = opened(width).wired(extra=False)
    page = o.dashboard(site)
    control = page.locator(".control-boolean[data-dimension=order__is_paid]")
    button = control.locator(".trigger")
    assert control.locator(".control-label").inner_text() == "Paid" and button.inner_text() == "All"
    everything = stat(page)
    button.click()
    assert page.get_by_role("option").all_inner_texts() == ["All", "Yes", "No"]
    shot(page, "boolean", width)
    page.get_by_role("option", name="Yes").click()
    settle(page)
    assert query(page) == [("f.order__is_paid", "true")] and button.inner_text() == "Yes"
    assert all(each == {"order__is_paid": {"op": "=", "values": [True]}} for each in sent(o))
    paid = stat(page)
    assert paid != everything  # applied by the server, today
    button.click()
    page.get_by_role("option", name="No").click()
    settle(page)
    assert query(page) == [("f.order__is_paid", "false")] and button.inner_text() == "No"
    assert int(paid) + int(stat(page)) == int(everything)  # no order without the flag
    o.dashboard(site, "?f.order__is_paid=true")
    assert button.inner_text() == "Yes" and stat(page) == paid
    o.dashboard(site, "?f.order__is_paid=maybe")
    assert '"maybe" isn\'t true or false for Paid; the filter was left out' in toasts(page)
    assert query(page) == [] and button.inner_text() == "All"
    assert o.errors == []


# ---- metric conditions ----------------------------------------------------------------------------


@pytest.mark.parametrize("width", WIDTHS)
def test_a_metric_condition_reads_as_a_sentence_and_changes_its_number(site, opened, width):
    o = opened(width).wired()
    page = o.dashboard(site)
    control = page.locator(f".control-metric[data-filter='{METRIC}']")
    button = control.locator(".trigger")
    assert control.locator(".control-label").inner_text() == "Busy brands"
    assert button.inner_text() == "Brands with Orders ≥ 20"
    assert page.locator(f".control-metric[data-filter='{TOP}'] .trigger").inner_text() == "Top 3 brands by Order value"
    assert all("conditions" not in body for body in latest(o))  # the file's own numbers: nothing to send

    button.click()
    pop = page.locator(".metric-pop")
    assert pop.locator(".metric-head").inner_text() == "Brands with Orders"
    test = pop.locator(".op-trigger")
    assert test.inner_text() == "at least" and test.get_attribute("aria-disabled") == "true"  # the file sets the test
    assert pop.locator(".metric-note").inner_text() == "Counted in the page's dates (19 Nov – 18 Dec) and its other filters."
    value = pop.locator(".metric-input")
    assert value.input_value() == "20"
    shot(page, "metric", width)
    value.fill("1e3")
    pop.get_by_role("button", name="Apply").click()
    assert pop.locator(".number-error").inner_text() == NOT_A_NUMBER
    value.fill("30")
    value.press("Enter")
    settle(page)
    assert query(page) == [(f"m.{METRIC}", "30")] and button.inner_text() == "Brands with Orders ≥ 30"
    assert all(body.get("conditions") == [{"filter": METRIC, "values": [30]}] for body in latest(o))

    # top and bottom take a count
    top = page.locator(f".control-metric[data-filter='{TOP}'] .trigger")
    top.click()
    pop = page.locator(".metric-pop")
    assert pop.locator(".metric-head").inner_text() == "Brands ranked by Order value"
    pop.locator(".metric-input").fill("0")
    pop.get_by_role("button", name="Apply").click()
    assert pop.locator(".number-error").inner_text() == "top takes a count from 1 to 1,000, like 10."
    pop.locator(".metric-input").fill("2")
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == [(f"m.{METRIC}", "30"), (f"m.{TOP}", "2")] and top.inner_text() == "Top 2 brands by Order value"
    assert all(body.get("conditions") == [{"filter": METRIC, "values": [30]}, {"filter": TOP, "values": [2]}] for body in latest(o))

    # the link reopens it; the file's number again leaves the link
    o.dashboard(site, f"?m.{METRIC}=45000")
    assert button.inner_text() == "Brands with Orders ≥ 45,000"
    button.click()
    page.locator(".metric-pop .metric-input").fill("20")
    page.locator(".metric-pop").get_by_role("button", name="Apply").click()
    settle(page)
    assert query(page) == []
    o.dashboard(site, f"?m.{METRIC}=lots")
    assert '"lots" can\'t be used for Busy brands; the file\'s number was kept' in toasts(page) and query(page) == []
    assert o.errors == []


@wired
def test_a_metric_condition_keeps_the_brands_that_pass_end_to_end(site, opened):
    """With the wiring, m.<index> narrows the blocks to the brands that pass in the page's dates (D13.5)."""
    o = opened()
    body, answer = o.answered(site, "?m.3=1000000")
    assert body["conditions"] == [{"filter": 3, "values": [1000000]}]
    assert not answer["value"] and "No brand has Orders ≥ 1,000,000 in this range." in answer["notes"]
    assert "condition" in [q.get("purpose") for q in answer["queries"]]
    body, answer = o.answered(site, "?m.3=0")  # every brand passes
    assert answer["value"] == o.served({})["value"]
    assert o.errors == []


# ---- segments ----------------------------------------------------------------------------------


@pytest.mark.parametrize("width", WIDTHS)
def test_a_segment_is_a_switch_with_what_is_inside(site, opened, width):
    o = opened(width).wired()
    page = o.dashboard(site)
    control = page.locator(f".control-segment[data-filter='{SEGMENT}']")
    switch = control.get_by_role("switch")
    assert control.locator(".control-label").inner_text() == "Segment"
    assert switch.inner_text() == "Social or big orders" and switch.get_attribute("aria-checked") == "false"
    assert page.locator(f".control-segment[data-filter='{PAID_ONLY}'] [role=switch]").get_attribute("aria-checked") == "true"
    assert all("segments" not in body for body in latest(o))  # the file's defaults

    switch.click()
    settle(page)
    assert query(page) == [(f"s.{SEGMENT}", "1")] and switch.get_attribute("aria-checked") == "true"
    assert all(body.get("segments") == [SEGMENT, PAID_ONLY] for body in latest(o))  # every segment switched on
    shot(page, "segment-on", width)
    page.locator(f".control-segment[data-filter='{PAID_ONLY}'] [role=switch]").click()
    settle(page)
    assert query(page) == [(f"s.{SEGMENT}", "1"), (f"s.{PAID_ONLY}", "0")]
    assert all(body.get("segments") == [SEGMENT] for body in latest(o))
    switch.click()
    settle(page)
    assert query(page) == [(f"s.{PAID_ONLY}", "0")] and all(body.get("segments") == [] for body in latest(o))

    # what is inside, in the builder's words, and where to change it
    control.get_by_role("button", name="What is in Social or big orders").click()
    pop = page.locator(".segment-pop")
    pop.locator(".segment-list li").first.wait_for()
    assert pop.locator(".segment-lead").inner_text() == "Rows where any of these is true"
    assert pop.locator(".segment-list li").all_inner_texts() == [
        "Channel group is Social", "Order amount is at least 250", "Brand is Aurora and Channel is not TikTok"]
    assert pop.locator(".segment-file").inner_text() == f"Written in dashboards/{DASHBOARD}.yml. Change it there."
    shot(page, "segment-inside", width)
    page.keyboard.press("Escape")
    o.dashboard(site, f"?s.{SEGMENT}=1&s.{PAID_ONLY}=0")
    assert switch.get_attribute("aria-checked") == "true" and all(body.get("segments") == [SEGMENT] for body in latest(o))
    o.dashboard(site, f"?s.{SEGMENT}=yes")
    assert '"yes" can\'t switch Social or big orders on or off; it was left as the file sets it' in toasts(page)
    assert query(page) == []
    assert o.errors == []


@wired
def test_a_segment_narrows_the_blocks_end_to_end(site, opened):
    """With the wiring, s.<index>=1 keeps the rows where any of the segment's conditions holds."""
    o = opened()
    body, answer = o.answered(site, "?s.4=1")
    assert body["segments"] == [4]
    assert answer["value"] == o.served({"segments": [4]})["value"] < o.served({})["value"]
    switch = o.page.locator(".control-segment").get_by_role("switch")
    assert switch.get_attribute("aria-checked") == "true"
    assert o.errors == []


# ---- + Filter ----------------------------------------------------------------------------------


@pytest.mark.parametrize("width", WIDTHS)
def test_plus_filter_adds_conditions_on_any_dimension(site, opened, width):
    o = opened(width).wired()
    page = o.dashboard(site, f"?op.order__amount=between&f.order__amount=100&f.order__amount=500&s.{SEGMENT}=1")
    shot(page, "row", width)  # every kind of filter in one row
    o.dashboard(site)
    add = page.locator(".control-plus .trigger")
    assert add.inner_text() == "Filter" and add.locator("svg").count() == 1  # "+ Filter"

    # pick a dimension in the grouped picker, then its values in the category control
    add.click()
    picker = page.locator(".dim-pop")
    picker.locator(".dim-option[data-name=channel__name]").wait_for()
    assert "Order" in picker.locator(".dim-group").all_inner_texts()[-1]
    shot(page, "plus-filter-pick", width)
    picker.locator(".dim-option[data-name=channel__name]").click()
    values = page.locator(".filter-pop")
    values.locator(".pick[data-value=TikTok]").wait_for()
    values.get_by_role("button", name="Exclude").click()
    values.locator(".pick[data-value=TikTok]").click()
    shot(page, "plus-filter-values", width)
    values.get_by_role("button", name="Apply").click()
    settle(page)
    chips = page.locator(".plus-filter > .added-control")
    assert chips.count() == 1 and chips.first.locator(".trigger").inner_text() == "Channel: not TikTok"
    first = {"dimension": "channel__name", "op": "not_in", "values": ["TikTok"]}
    assert tree_of(page) == {"all": [first]} and dict(query(page))["w"].startswith("eyJhbGwiOlt7ImRpbWVuc2lvbiI6")
    assert all(body.get("where") == {"all": [first]} for body in latest(o))

    # a number dimension gets the range control
    add.click()
    page.locator(".dim-pop .dim-option[data-name=order__amount]").click()
    pop = page.locator(".number-pop")
    pop.locator(".op-trigger").click()
    page.locator(".op-pop .op-item[data-op='>=']").click()
    pop.locator(".number-input").fill("250")
    pop.get_by_role("button", name="Apply").click()
    settle(page)
    second = {"dimension": "order__amount", "op": ">=", "values": [250]}
    assert chips.count() == 2 and chips.nth(1).locator(".trigger").inner_text() == "Order amount: at least 250"
    assert tree_of(page) == {"all": [first, second]} and all(body.get("where") == {"all": [first, second]} for body in latest(o))
    shot(page, "plus-filter-chips", width)

    # a chip opens its control again; × removes it
    chips.first.locator(".trigger").click()
    values.locator(".pick[data-value='Bing Ads']").click()
    values.get_by_role("button", name="Apply").click()
    settle(page)
    assert chips.first.locator(".trigger").inner_text() == "Channel: all but 2"
    assert tree_of(page)["all"][0] == {"dimension": "channel__name", "op": "not_in", "values": ["TikTok", "Bing Ads"]}
    chips.first.get_by_role("button", name="Remove Channel: all but 2").click()
    settle(page)
    assert tree_of(page) == {"all": [second]} and chips.count() == 1

    # a dimension picked and then left: nothing is added
    add.click()
    page.locator(".dim-pop .dim-option[data-name=brand__name]").click()
    page.locator(".filter-pop .pick[data-value=Aurora]").wait_for()
    page.keyboard.press("Escape")
    page.wait_for_timeout(200)
    assert chips.count() == 1 and tree_of(page) == {"all": [second]}

    # a yes-or-no dimension: Yes or No
    add.click()
    page.locator(".dim-pop .dim-option[data-name=order__is_paid]").click()
    page.get_by_role("option", name="No").click()
    settle(page)
    assert chips.nth(1).locator(".trigger").inner_text() == "Paid: No"
    assert tree_of(page) == {"all": [second, {"dimension": "order__is_paid", "op": "=", "values": [False]}]}

    # Back and Forward step through the conditions; the link reopens them
    page.go_back()
    settle(page)
    assert tree_of(page) == {"all": [second]} and chips.all_inner_texts() == ["Order amount: at least 250"]
    page.go_forward()
    settle(page)
    link = page.evaluate("location.search")
    o.dashboard(site, link)
    assert chips.all_inner_texts() == ["Order amount: at least 250", "Paid: No"]
    assert o.errors == []


def test_plus_filter_links_are_checked_like_any_request(site, opened):
    """w= is base64url JSON of at most 2 KB, within D13's limits; one that isn't is dropped, and said.
    A dashboard without + Filter leaves a w= as it came and never sends it."""
    o = opened().wired()
    page = o.page
    leaf = {"dimension": "brand__name", "op": "in", "values": ["Aurora"]}
    deep = {"all": [{"any": [{"all": [{"any": [leaf]}]}]}]}
    for tree, said in [
        (deep, "Groups can be three levels deep. The link's added filters were left out"),
        ({"all": [leaf] * 21}, "A filter can hold 20 conditions. The link's added filters were left out"),
        ({"all": [{"dimension": "brand__name", "op": "in", "values": ["{{ x }}"]}]},
         "Values with {{ or {% can't be used as filters. The link's added filters were left out"),
        ({"all": [{"dimension": "order__amount", "op": ">=", "values": ["1e9"]}]}, f"{NOT_A_NUMBER} The link's added filters were left out"),
        ({"all": [{"dimension": "fact", "op": "in", "values": ["1"]}]}, "fact can't be filtered here. The link's added filters were left out"),
        ({"all": [{"metric": "orders", "by": "brand", "op": ">=", "values": [5]}]},  # a dashboard's come from its file
         "+ Filter adds conditions on dimensions. A metric condition comes from the dashboard's file. "
         "The link's added filters were left out"),
    ]:
        o.dashboard(site, f"?w={w(tree)}")
        assert said in toasts(page), said
        assert tree_of(page) is None and all("where" not in body for body in latest(o))
    o.dashboard(site, "?w=not-json")
    assert "The link's added filters couldn't be read; they were left out" in toasts(page)
    o.dashboard(site, f"?w={w({'all': [{'dimension': 'brand__name', 'op': 'in', 'values': [f'brand {n}' for n in range(200)]}]})}")
    assert "The link's added filters are longer than 2 KB; they were left out" in toasts(page)
    # a good one: drawn, sent, and written back the same
    good = {"any": [leaf, {"dimension": "order__amount", "op": "between", "values": [None, 50]}]}
    o.dashboard(site, f"?w={w(good)}")
    assert tree_of(page) == good and all(body.get("where") == good for body in latest(o))
    assert page.locator(".plus-filter > .added-control").inner_text() == "Either brand is Aurora or order amount is at most 50"
    # a condition beside a link's three-level group would make four levels: said, and not added
    three = {"any": [{"all": [{"any": [leaf, {"dimension": "order__amount", "op": ">=", "values": [5]}]}]}, leaf]}
    o.dashboard(site, f"?w={w(three)}")
    assert tree_of(page) == three
    page.locator(".control-plus .trigger").click()
    page.locator(".dim-pop .dim-option[data-name=order__is_paid]").click()
    page.get_by_role("option", name="Yes").click()
    settle(page)
    assert "Groups can be three levels deep." in toasts(page) and tree_of(page) == three
    # no + Filter on the page (today's describe): w stays as it came, and isn't sent
    bare = opened().wired(extra=False)
    bare.dashboard(site, f"?w={w(good)}")
    assert dict(query(bare.page))["w"] == w(good) and all("where" not in body for body in latest(bare))
    assert o.errors == [] and bare.errors == []


def test_plus_filter_is_there_for_a_viewer(site, opened):
    """U107 (round 5): + Filter needs only `view`. A host's role that can't explore still has it."""
    o = opened().wired()
    page = o.page
    page.goto(f"{site}/assets/index.html")
    page.evaluate("""async (path) => {
      const { mount } = await import("/assets/ml.js");
      document.body.replaceChildren();
      const host = document.createElement("div");
      host.id = "host";
      document.body.append(host);
      history.replaceState(null, "", path);
      window.handle = mount(host, { apiBase: "/api", basePath: "", chrome: "embedded", can: { explore: false, save_dashboard: false } });
      await window.handle.ready();
    }""", f"/dashboards/{DASHBOARD}")
    page.locator(".control-plus .trigger").click()
    page.locator(".dim-pop .dim-option[data-name=channel__group_name]").click()
    page.locator(".filter-pop .pick[data-value=Social]").click()
    page.locator(".filter-pop").get_by_role("button", name="Apply").click()
    page.wait_for_function(DRAWN)
    assert page.locator(".plus-filter > .added-control .trigger").inner_text() == "Channel group: Social"
    assert tree_of(page) == {"all": [{"dimension": "channel__group_name", "op": "in", "values": ["Social"]}]}
    page.evaluate("window.handle.unmount()")
    assert o.errors == []


@wired
def test_plus_filter_narrows_the_blocks_end_to_end(site, opened):
    """With the wiring, a block applies the request's where (+ Filter's conditions, joined by "and")."""
    o = opened()
    paid = {"all": [{"dimension": "order__is_paid", "op": "=", "values": [True]}]}
    body, answer = o.answered(site, f"?w={w(paid)}")
    assert body["where"] == paid
    assert answer["value"] == o.served({"where": paid})["value"] < o.served({})["value"]
    assert o.page.locator(".plus-filter > .added-control").count() == 1
    assert o.errors == []


# ---- the Metrics page's Advanced builder (end to end) -------------------------------------------


@pytest.mark.parametrize("width", WIDTHS)
def test_the_advanced_builder_sends_its_tree_to_the_explorer(site, opened, width):
    o = opened(width)
    page = o.page
    page.goto(f"{site}/metrics/orders")
    page.locator(".explore-result canvas").wait_for()
    advanced = page.locator(".control-advanced .trigger")
    assert page.locator(".control-advanced .control-label").inner_text() == "Advanced" and advanced.inner_text() == "Add conditions"
    before = len(o.explores)
    advanced.click()
    builder = page.locator(".builder-pop")
    assert builder.locator(".builder-head h2").inner_text() == "Filters"
    assert builder.locator(".builder-match .seg").all_inner_texts() == ["Match all", "Match any"]
    counts = builder.locator(".builder-counts")
    assert counts.inner_text() == "0 of 20 conditions · 1 of 3 levels"

    # a value condition: P1-page's category control, opened as the dimension is picked
    builder.locator(".builder-adds .plus-button", has_text="Condition").first.click()
    page.locator(".dim-pop .dim-option[data-name=channel__group_name]").click()
    values = page.locator(".filter-pop")
    values.locator(".pick[data-value=Social]").wait_for()
    row = builder.locator(".builder-condition").first
    assert row.locator(".builder-problem").inner_text() == "Pick at least one value, or remove this condition."
    assert builder.get_by_role("button", name="Done").is_disabled()
    values.locator(".pick[data-value=Social]").click()
    values.locator(".pick[data-value=Paid\\ Search]").click()
    values.get_by_role("button", name="Apply").click()
    assert row.locator(".builder-value .trigger").inner_text() == "Social, Paid Search"
    reads = builder.locator(".builder-reads")
    assert reads.inner_text() == "Reads as: where channel group is Social or Paid Search"

    # a group inside, Match any, with a number and a yes-or-no condition
    builder.locator(".builder-adds .plus-button", has_text="Group").last.click()
    page.locator(".dim-pop .dim-option[data-name=order__amount]").click()
    nested = builder.locator(".builder-group.nested")
    nested.locator(".number-input").first.wait_for()
    nested.locator(".builder-op .trigger").click()
    page.locator(".op-pop .op-item[data-op='>=']").click()
    nested.locator(".number-input").fill("1e9")
    nested.locator(".builder-match .seg", has_text="Match any").click()  # leaves the input: it is judged
    assert nested.locator(".builder-problem").first.inner_text() == NOT_A_NUMBER
    assert builder.get_by_role("button", name="Done").is_disabled()
    nested.locator(".number-input").fill("250")
    nested.locator(".builder-adds .plus-button", has_text="Condition").click()
    page.locator(".dim-pop .dim-option[data-name=order__is_paid]").click()
    nested.locator(".builder-condition").nth(1).locator(".builder-op .trigger").get_by_text("is yes").wait_for()
    assert counts.inner_text() == "3 of 20 conditions · 2 of 3 levels"
    words = reads.inner_text()
    assert words.endswith(", and either order amount is at least 250 or paid is yes"), words
    shot(page, "builder", width)

    # three levels: + Group is switched off at the third, with its reason
    nested.locator(".builder-adds .plus-button", has_text="Group").click()
    page.locator(".dim-pop .dim-option[data-name=brand__name]").click()
    page.locator(".filter-pop .pick[data-value=Aurora]").click()
    page.locator(".filter-pop").get_by_role("button", name="Apply").click()
    third = builder.locator(".builder-group.nested .builder-group.nested")
    off = third.locator(".builder-adds .plus-button", has_text="Group")
    assert off.get_attribute("aria-disabled") == "true"
    off.focus()
    assert page.locator(".tip.float").inner_text() == "Groups can be three levels deep."
    shot(page, "builder-three-levels", width)
    third.get_by_role("button", name="Remove this group").click()
    assert counts.inner_text() == "3 of 20 conditions · 2 of 3 levels"

    # Done: POST /explore carries the tree, and the server's answer says it
    builder.get_by_role("button", name="Done").click()
    page.wait_for_function("() => !document.getElementById('ml').shadowRoot.querySelector('.explore-result.stale')")
    sent_tree = o.explores[-1]["where"]
    assert len(o.explores) > before and sent_tree["all"][0]["dimension"] == "channel__group_name"
    assert sent_tree["all"][1] == {"any": [{"dimension": "order__amount", "op": ">=", "values": [250]},
                                           {"dimension": "order__is_paid", "op": "=", "values": [True]}]}
    assert advanced.inner_text() == "3 conditions, all of"
    summary = page.locator(".explore-summary").inner_text()
    assert "where" in summary and "Social" in summary, summary
    shot(page, "builder-applied", width)

    # Escape changes nothing
    advanced.click()
    builder.locator(".builder-match .seg", has_text="Match any").first.click()
    page.keyboard.press("Escape")
    assert page.locator(".builder-pop").count() == 0 and advanced.inner_text() == "3 conditions, all of"
    assert o.errors == []


def test_the_explorer_reads_its_tree_from_the_link(site, opened):
    """The explorer's link carries the tree as w=, like + Filter's; opening it sends the tree."""
    o = opened()
    page = o.page
    tree = {"any": [{"dimension": "channel__group_name", "op": "in", "values": ["Social"]},
                    {"dimension": "order__amount", "op": "between", "values": [100, 200]}]}
    page.goto(f"{site}/metrics/orders?w={w(tree)}")
    page.locator(".explore-result canvas").wait_for()
    page.wait_for_function("() => !document.getElementById('ml').shadowRoot.querySelector('.explore-result.stale')")
    assert o.explores[-1]["where"] == tree
    assert page.locator(".control-advanced .trigger").inner_text() == "2 conditions, any of"
    page.locator(".control-advanced .trigger").click()
    assert page.locator(".builder-pop .builder-reads").inner_text() == "Reads as: where channel group is Social, or order amount is between 100 and 200"
    page.keyboard.press("Escape")
    # 20 conditions: + Condition and + Group are switched off
    brands = ["Aurora", "Bolt", "Comet", "Delta", "Ember"]
    full = {"any": [{"dimension": "brand__name", "op": "in", "values": [brands[n % 5]]} for n in range(20)]}
    page.goto(f"{site}/metrics/orders?w={w(full)}")
    page.locator(".explore-result canvas").wait_for()
    page.locator(".control-advanced .trigger").click()
    adds = page.locator(".builder-pop .builder-adds").first.locator(".plus-button")
    assert [x.get_attribute("aria-disabled") for x in adds.all()] == ["true", "true"]
    adds.first.focus()
    assert page.locator(".tip.float").inner_text() == "A filter can hold 20 conditions."
    assert page.locator(".builder-pop .builder-counts").inner_text() == "20 of 20 conditions · 1 of 3 levels"
    assert o.explores[-1]["where"] == full and o.errors == []
