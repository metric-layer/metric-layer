"""How it's calculated, the first card of a metric's page, in a real browser (web/metrics/calculation.js).

Run with:  uv run --with playwright pytest tests/test_page_calculation.py -m browser

`ml dev` serves a copy of the built marketing sample with a few more metrics: test_calculation.py's
(running totals, an offset, filters) and, here, a label that is markup and a formula of seven
terms with a 67-character label in it. Chromium opens it at 1280 and 390 px, in light and in dark,
and every test ends with no console error.

What is here:
- the formula reads as a sentence; the folded rows don't repeat it;
- a metric in the formula opens its own calculation in place, to any depth; one that is there
  twice opens one panel; nothing above the panel moves;
- a leaf names its table (a link that stays in the app) and offers the SQL, asked for only when
  opened, with Copy and "Show all N lines";
- a predicted metric, with its notes in dashed orange; a running total's note; conditions in words;
- the keyboard, aria-expanded and aria-controls, focus rings, 44 px targets on a phone;
- nothing is wider than the window, however long the formula;
- an answer with no `calculation` has no card, and the definition as written is under Where it's defined; a name the answer doesn't hold is plain text;
- a label that is markup stays text.
"""

from __future__ import annotations

import json
import re
import shutil
import signal
import urllib.request

import pytest
from test_calculation import INSIDE, OUTSIDE
from test_web import free_port, start_ml_dev, wait_for

from metric_layer.build import build
from metric_layer.project import load_project

pytestmark = pytest.mark.browser

ROOT = "document.getElementById('ml').shadowRoot"
SHAPES = [(1280, "light"), (1280, "dark"), (390, "light"), (390, "dark")]
EVIL = "<img src=x onerror=alert(1)>"
LONG = "Gross billings for every paid signup we could count in the month ok"  # 67 characters
assert len(LONG) == 67
MORE = f"""
  - name: evil
    label: "{EVIL}"
    description: "<b>bold</b> <script>alert(2)</script>"
    type: ratio
    numerator: spend
    denominator: gross_adds
  - name: long_one
    label: {LONG}
    type: ratio
    numerator: gross_billings
    denominator: gross_adds
  - name: everything
    label: Everything at once
    type: derived
    expr: (long_one + evil) * (gross_billings - spend) / cpa - adds_7d + adds_growth
    input_metrics:
      - name: long_one
      - name: evil
      - name: gross_billings
      - name: spend
      - name: cpa
      - name: adds_7d
      - name: adds_growth
"""


@pytest.fixture(scope="module")
def site(project, tmp_path_factory):
    """ml dev on a copy of the built sample, built again with more metrics."""
    root = tmp_path_factory.mktemp("page-calculation") / "demo"
    shutil.copytree(project.root, root, ignore=shutil.ignore_patterns(".lock", "building"))
    file = root / "pipeline" / "models" / "metrics.yml"
    text = file.read_text(encoding="utf-8")
    text = text.replace("\n  - name: dim_brands\n", "\n" + INSIDE + "\n  - name: dim_brands\n", 1) + OUTSIDE + MORE
    file.write_text(text, encoding="utf-8", newline="\n")
    build(load_project(root), say=lambda line: None)
    port = free_port()
    process = start_ml_dev(root, port)
    wait_for(port, process)
    yield f"http://127.0.0.1:{port}"
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=10)
    except Exception:  # noqa: BLE001 - it didn't stop in time: stop it for good
        process.kill()


class Opened:
    def __init__(self, browser, width: int, scheme: str):
        self.width = width
        self.scheme = scheme
        self.phone = width < 641
        self.context = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme, has_touch=self.phone)
        self.context.grant_permissions(["clipboard-read", "clipboard-write"])
        self.page = self.context.new_page()
        self.errors: list[str] = []
        self.requests: list[str] = []
        self.dialogs: list[str] = []
        self.page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))
        self.page.on("request", lambda r: self.requests.append(r.url))
        self.page.on("dialog", lambda d: (self.dialogs.append(d.message), d.dismiss()))


@pytest.fixture(params=SHAPES, ids=[f"{width}-{scheme}" for width, scheme in SHAPES])
def opened(request, browser):
    width, scheme = request.param
    made = Opened(browser, width, scheme)
    yield made
    made.context.close()
    assert made.errors == []
    assert made.dialogs == []


def api(base: str, path: str) -> dict:
    with urllib.request.urlopen(f"{base}/api{path}", timeout=30) as response:
        return json.load(response)


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def location(page) -> str:
    return page.evaluate("location.pathname + location.search")


def fits(o: Opened) -> bool:
    """Nothing is wider than the window."""
    return o.page.evaluate("document.documentElement.scrollWidth") <= o.width


def go(page, base: str, name: str):
    """Opens a metric's page and returns its calculation card, drawn and styled."""
    page.goto(f"{base}/metrics/{name}")
    card = page.locator(".calc-card")
    card.wait_for(state="visible")
    return card


def sentence(node) -> str:
    """A formula as a screen reader's text: its textContent, spaces squashed."""
    return squash(node.evaluate("(node) => node.textContent"))


def facts(page) -> dict[str, str]:
    """What the row Where it's defined says (its key is still "developers"), opened."""
    fold = page.locator(".more-card .fold[data-fold=developers]")
    if fold.locator(".fold-head").get_attribute("aria-expanded") != "true":
        fold.locator(".fold-head").click()
    return {row.locator("dt").inner_text(): squash(row.locator("dd").inner_text()) for row in fold.locator(".dev-facts").first.locator(".dev-fact").all()}


def without(page, name: str, change) -> None:
    """Answers GET /api/metrics/{name} with the server's own answer, changed."""
    def answer(route):
        found = route.fetch().json()
        change(found)
        route.fulfill(status=200, content_type="application/json", body=json.dumps(found))

    page.route(f"**/api/metrics/{name}", answer)


# ---- the formula ----------------------------------------------------------------------------


def test_a_ratio_reads_as_a_sentence_and_the_definition_card_doesnt_repeat_it(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "cpa")
    assert card.get_by_role("heading", name="How it's calculated").is_visible()
    formula = card.locator(".calc-formula").first
    assert sentence(formula) == "CPA = Spend ÷ Gross adds"
    assert formula.evaluate("(node) => node.tagName") == "P"  # one paragraph: it is read as one sentence
    assert [squash(text) for text in formula.get_by_role("button").all_inner_texts()] == ["Spend", "Gross adds"]
    # right under the title and description, above every other card, and as wide as the page
    assert page.evaluate(f"""() => {{
        const main = {ROOT}.querySelector('.calc-card').parentElement;
        const kids = [...main.children].filter((each) => !each.hidden);
        const at = kids.indexOf({ROOT}.querySelector('.calc-card'));
        return kids[at - 1].classList.contains('head') && kids[at + 1].classList.contains('explore-area')
          && Math.abs(kids[at].getBoundingClientRect().width - kids[at + 1].getBoundingClientRect().width) < 1;
    }}""")
    # the card says the definition, so the folded rows don't say it again
    assert page.get_by_role("heading", name="Definition").count() == 0
    assert list(facts(page)) == ["Counted from", "Defined in", "Change"]
    assert fits(o)


def test_an_input_opens_in_place_and_its_links_stay_in_the_app(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "cpa")
    formula = card.locator(".calc-formula").first
    spend, adds = formula.get_by_role("button", name="Spend"), formula.get_by_role("button", name="Gross adds")
    assert spend.get_attribute("aria-expanded") == adds.get_attribute("aria-expanded") == "false"
    panel = card.locator(f"#{spend.get_attribute('aria-controls')}")
    assert panel.count() == 1 and not panel.is_visible()
    before = formula.bounding_box()
    below = page.locator(".explore-area").bounding_box()["y"]

    spend.click()
    assert spend.get_attribute("aria-expanded") == "true" and adds.get_attribute("aria-expanded") == "false"
    assert panel.is_visible() and panel.get_attribute("aria-label") == "How Spend is calculated"
    assert sentence(panel.locator(".calc-formula")) == "Spend = Sum of ad_spend"
    assert squash(panel.locator(".calc-from").inner_text()) == "From the table fct_marketing · dated by date"
    assert formula.bounding_box() == before  # nothing above the panel moved
    grown = page.locator(".explore-area").bounding_box()["y"] - below
    assert abs(grown - panel.bounding_box()["height"]) <= 14  # the page grew by the panel, and its gap

    adds.click()  # opening another leaves the first open
    assert spend.get_attribute("aria-expanded") == adds.get_attribute("aria-expanded") == "true"
    assert [sentence(each) for each in card.locator(".calc-sub:visible > .calc-node > .calc-top .calc-formula").all()] == [
        "Spend = Sum of ad_spend", "Gross adds = Sum of gross_adds"]
    adds.click()
    assert adds.get_attribute("aria-expanded") == "false" and card.locator(".calc-sub:visible").count() == 1

    # the table's link and "Open Spend" are real links that stay in the page
    page.evaluate("window.sameDocument = true")
    table = panel.get_by_role("link", name="fct_marketing")
    assert table.get_attribute("href") == "/models/fct_marketing"
    table.click()
    page.wait_for_function("location.pathname === '/models/fct_marketing'")
    page.locator("h1", has_text="fct_marketing").wait_for()  # the page before it stays until this one has drawn
    page.go_back()
    page.locator("h1", has_text="CPA").wait_for()
    card = page.locator(".calc-card")
    card.get_by_role("button", name="Spend").click()
    link = card.get_by_role("link", name="Open Spend")
    assert link.get_attribute("href") == "/metrics/spend"
    link.click()
    page.wait_for_function("location.pathname === '/metrics/spend'")
    page.locator("h1", has_text="Spend").wait_for()
    assert sentence(page.locator(".calc-formula").first) == "Spend = Sum of ad_spend"
    assert page.evaluate("window.sameDocument") is True
    assert fits(o)


def test_inputs_nest_and_a_metric_there_twice_opens_one_panel(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "margin_per_cpa")
    formula = card.locator(".calc-formula").first
    assert sentence(formula) == "Margin per CPA = (Gross billings − Spend) ÷ CPA"
    assert card.get_by_role("button", name="As written").count() == 0  # it would say the same again
    formula.get_by_role("button", name="CPA").click()
    first = card.locator(".calc-children > .calc-sub:visible")
    assert sentence(first.locator(".calc-formula").first) == "CPA = Spend ÷ Gross adds"
    first.get_by_role("button", name="Spend").click()
    second = first.locator(".calc-sub:visible")
    assert sentence(second.locator(".calc-formula")) == "Spend = Sum of ad_spend"
    assert second.get_by_role("link", name="Open Spend").is_visible()
    assert formula.get_by_role("button", name="Spend").get_attribute("aria-expanded") == "false"  # the top one is its own
    assert fits(o)

    card = go(page, site, "adds_growth")
    formula = card.locator(".calc-formula").first
    assert sentence(formula) == "Adds growth = (Gross adds − Gross adds 7 days earlier) ÷ Gross adds 7 days earlier"
    buttons = formula.get_by_role("button", name="Gross adds")
    assert buttons.count() == 3
    assert len({button.get_attribute("aria-controls") for button in buttons.all()}) == 1
    buttons.nth(1).click()
    assert [button.get_attribute("aria-expanded") for button in buttons.all()] == ["true"] * 3
    assert card.locator(".calc-sub:visible").count() == 1
    buttons.nth(2).click()
    assert [button.get_attribute("aria-expanded") for button in buttons.all()] == ["false"] * 3
    assert card.locator(".calc-sub:visible").count() == 0
    # its own expression says more than the formula (nullif): it is there on request
    written = card.get_by_role("button", name="As written")
    assert written.get_attribute("aria-expanded") == "false"
    written.click()
    assert written.get_attribute("aria-expanded") == "true"
    assert card.locator(f"#{written.get_attribute('aria-controls')}").inner_text().strip() == "(now - before) / nullif(before, 0)"
    assert fits(o)


# ---- a leaf: the table and its SQL ---------------------------------------------------------------


def test_a_simple_metric_shows_its_table_and_the_sql_that_makes_it(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "gross_adds")
    assert sentence(card.locator(".calc-formula")) == "Gross adds = Sum of gross_adds"
    assert card.locator(".calc-tok").count() == 0 and card.get_by_role("link", name="Open Gross adds").count() == 0
    assert squash(card.locator(".calc-from").inner_text()) == "From the table fct_marketing · dated by date"
    assert list(facts(page)) == ["Counted from", "Defined in", "Change"]
    fold = card.get_by_role("button", name="The SQL that makes fct_marketing")
    assert fold.get_attribute("aria-expanded") == "false"
    assert not any(url.endswith("/sql") for url in o.requests)  # asked for only when someone opens it

    fold.click()
    assert fold.get_attribute("aria-expanded") == "true"
    box = card.locator(f"#{fold.get_attribute('aria-controls')}")
    code = box.locator("pre")
    code.wait_for()
    found = api(site, "/models/fct_marketing/sql")
    lines = found["sql"].rstrip().split("\n")
    # the file it is kept in is the same link as on the table's page: a press opens it in an editor, or copies its path
    file = box.locator(".calc-sql-foot .thing-file")
    assert file.inner_text() == found["file"] == "pipeline/models/fct_marketing.sql"
    assert file.get_attribute("aria-label").startswith("The file that makes it: pipeline/models/fct_marketing.sql.")
    shown = code.evaluate("(node) => node.textContent").split("\n")
    assert shown == lines[len(lines) - len(shown):] and shown[0].strip()  # the file's own lines, to its end
    more = box.get_by_role("button", name=f"Show all {len(lines)} lines")
    if more.count():
        more.click()
        assert code.evaluate("(node) => node.textContent") == "\n".join(lines)
        assert box.get_by_role("button", name="Show fewer lines").get_attribute("aria-expanded") == "true"
    else:
        assert shown == lines
    box.get_by_role("button", name="Copy the SQL of fct_marketing").click()
    page.wait_for_function("() => navigator.clipboard.readText().then((text) => text.length > 0)")
    assert page.evaluate("navigator.clipboard.readText()") == found["sql"]
    assert fits(o)
    fold.click()
    assert not box.is_visible() and fold.get_attribute("aria-expanded") == "false"


def test_conditions_and_running_totals_are_said_in_words(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "website_spend")
    assert sentence(card.locator(".calc-formula")) == (
        "Website spend = Sum of ad_spend where Channel is Paid search and Date is on or after 1 Jan 2026")
    assert "channel__name" in facts(page)["Filter, as written"]  # in its own words, under Where it's defined
    card = go(page, site, "big_days")
    assert sentence(card.locator(".calc-formula")) == "Big days = Count of rows where gross_adds is more than 10"
    assert card.locator(".calc-where code").all_inner_texts() == ["gross_adds"]  # a column's own name is set as code
    written = card.get_by_role("button", name="As written")
    written.click()
    assert card.locator(".calc-written").inner_text().strip() == "case when gross_adds > 10 then 1 else 0 end"
    card = go(page, site, "search_cpa")
    assert sentence(card.locator(".calc-formula").first) == "Search CPA = Spend (where Channel is Paid search) ÷ Gross adds"
    card = go(page, site, "adds_7d")
    assert sentence(card.locator(".calc-formula").first) == "Adds, last 7 days = Running total of Gross adds over the last 7 days"
    assert card.locator(".calc-notes li").all_inner_texts() == ["By week or longer, each point is the total on its first day."]
    assert fits(o)


def test_a_predicted_metric_is_a_forecast_of_another(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "predicted_gross_adds")
    assert sentence(card.locator(".calc-formula").first) == "Predicted gross adds = Forecast of Gross adds"
    notes = card.locator(".calc-notes.predicted")
    assert notes.locator("li").all_inner_texts() == api(site, "/metrics/predicted_gross_adds")["calculation"]["metrics"]["predicted_gross_adds"]["notes"]
    assert notes.locator("li").count() >= 1
    assert notes.evaluate("(node) => getComputedStyle(node).borderTopStyle") == "dashed"
    assert card.locator(".calc-from").inner_text().startswith("Kept in the table")
    card.get_by_role("button", name="Gross adds").click()
    panel = card.locator(".calc-sub:visible")
    assert sentence(panel.locator(".calc-formula")) == "Gross adds = Sum of gross_adds"
    assert panel.locator(".calc-notes.predicted").count() == 0  # orange only ever means predicted
    assert fits(o)


# ---- keyboard, focus, targets -------------------------------------------------------------------


def test_the_keyboard_opens_and_closes_and_targets_are_big_enough(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "cpa")
    spend = card.get_by_role("button", name="Spend")
    spend.focus()
    page.keyboard.press("Enter")
    assert spend.get_attribute("aria-expanded") == "true"
    assert spend.evaluate("(node) => node.getRootNode().activeElement === node")  # the focus stays on the button
    assert spend.evaluate("(node) => node.matches(':focus-visible') && getComputedStyle(node).outlineStyle") == "solid"
    page.keyboard.press("Tab")  # the formula's buttons come first, then the open panel's
    assert page.evaluate(f"{ROOT}.activeElement.textContent") == "Gross adds"
    page.keyboard.press("Tab")
    assert page.evaluate(f"{ROOT}.activeElement.textContent") == "Open Spend"
    page.keyboard.press("Tab")
    assert page.evaluate(f"{ROOT}.activeElement.textContent") == "fct_marketing"
    page.keyboard.press("Tab")
    assert page.evaluate(f"{ROOT}.activeElement.textContent") == "The SQL that makes fct_marketing"
    page.keyboard.press("Space")
    assert page.evaluate(f"{ROOT}.activeElement.getAttribute('aria-expanded')") == "true"
    card.locator(".calc-sql pre").wait_for()
    page.keyboard.press("Tab")
    assert page.evaluate(f"{ROOT}.activeElement.tagName") == "PRE"  # the SQL scrolls with the arrows
    spend.focus()
    page.keyboard.press("Space")
    assert spend.get_attribute("aria-expanded") == "false" and card.locator(".calc-sub:visible").count() == 0

    spend.click()  # its SQL is still open inside
    card.locator(".calc-sql pre").wait_for()
    # what a finger or a pointer hits: the element, and the room its ::after adds around it
    # (a name inside the SQL is as tall as its line, like a link in a sentence: the table is a 44 px link above it)
    heights = page.evaluate(f"""() => [...{ROOT}.querySelectorAll('.calc-card button, .calc-card a:not(.sql-link)')]
        .filter((each) => each.getClientRects().length).map((each) => {{
          const box = each.getBoundingClientRect();
          const after = getComputedStyle(each, '::after');
          const more = after.content !== 'none' && after.position === 'absolute' ? -2 * parseFloat(after.top) : 0;
          return [each.textContent, Math.round(box.height + more)];
        }})""")
    assert len(heights) >= 6
    assert [each for each in heights if each[1] < (44 if o.phone else 36)] == []
    assert [each for each in heights if each[0] in ("Spend", "Gross adds") and each[1] < 44] == []
    assert fits(o)


# ---- long formulas ------------------------------------------------------------------------------


def test_a_long_formula_wraps_inside_its_card_at_any_depth(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "everything")
    formula = card.locator(".calc-formula").first
    assert sentence(formula) == (f"Everything at once = ({LONG} + {EVIL}) × (Gross billings − Spend) ÷ CPA − Adds, last 7 days + Adds growth")
    assert fits(o)
    # open everything there is, level after level
    closed = card.locator(".calc-tok[aria-expanded='false']:visible")
    for _ in range(60):
        if not closed.count():
            break
        closed.first.click()
    assert card.locator(".calc-tok[aria-expanded='false']:visible").count() == 0
    assert card.locator(".calc-sub:visible").count() >= 9
    assert fits(o)
    inside = page.evaluate(f"""() => {{
        const card = {ROOT}.querySelector('.calc-card').getBoundingClientRect();
        return [...{ROOT}.querySelectorAll('.calc-card *')].filter((each) => each.getClientRects().length && !each.closest('pre'))
          .filter((each) => {{ const box = each.getBoundingClientRect(); return box.left < card.left - 1 || box.right > card.right + 1; }})
          .map((each) => each.className);
    }}""")
    assert inside == []
    # an operator is never the last thing on its line: it sits beside what it leads into
    alone = page.evaluate(f"""() => [...{ROOT}.querySelectorAll('.calc-group > .calc-op:first-child')].filter((op) => {{
        const next = op.nextElementSibling;
        return next && op.getClientRects().length && next.getBoundingClientRect().top > op.getBoundingClientRect().bottom;
    }}).length""")
    assert alone == 0


# ---- what the server didn't send -----------------------------------------------------------------


def test_without_a_calculation_the_card_isnt_drawn_and_the_definition_is_still_there(site, opened):
    o, page = opened, opened.page
    without(page, "cpa", lambda found: found.pop("calculation"))
    page.goto(f"{site}/metrics/cpa")
    page.locator(".doing-card canvas").wait_for()
    assert page.locator(".calc-card").count() == 0
    assert page.locator(".card h2").first.inner_text() == "How it's doing"
    assert facts(page)["Numerator"] == "spend" and facts(page)["Denominator"] == "gross_adds" and facts(page)["Type"] == "Ratio"
    assert fits(o)


def test_a_name_the_answer_doesnt_hold_is_plain_text_and_a_build_without_sql_says_so(site, opened):
    o, page = opened, opened.page

    def change(found):
        metrics = found["calculation"]["metrics"]
        del metrics["spend"]  # hidden, or past the server's cap
        metrics["gross_adds"]["formula"] = [{"metric": "cpa", "label": "CPA"}, {"text": " × 1"}]  # a cycle
        metrics["gross_adds"]["source"] = None

    without(page, "cpa", change)
    page.route("**/api/models/*/sql", lambda route: route.fulfill(status=404, content_type="application/json", body='{"error": "none"}'))
    card = go(page, site, "cpa")
    formula = card.locator(".calc-formula").first
    assert sentence(formula) == "CPA = Spend ÷ Gross adds"
    assert [squash(text) for text in formula.get_by_role("button").all_inner_texts()] == ["Gross adds"]
    assert formula.locator(".calc-plain").inner_text() == "Spend"
    formula.get_by_role("button", name="Gross adds").click()
    panel = card.locator(".calc-sub:visible")
    assert sentence(panel.locator(".calc-formula")) == "Gross adds = CPA × 1"
    assert panel.locator(".calc-tok").count() == 0  # CPA is open above: text, not a button that opens itself
    assert panel.get_by_role("link").all_inner_texts() == ["Open Gross adds"]
    o.errors.clear()

    card = go(page, site, "spend")
    card.get_by_role("button", name="The SQL that makes fct_marketing").click()
    note = card.locator(".calc-sql-note")
    note.wait_for()
    page.wait_for_function(f"() => {ROOT}.querySelector('.calc-sql-note').textContent.startsWith('This build')")
    assert note.inner_text() == "This build kept no SQL for fct_marketing."
    o.errors[:] = [each for each in o.errors if "404" not in each]  # the browser's own line for the 404

    def cloud(found):
        found["calculation"]["metrics"]["spend"]["source"]["sqlFile"] = None  # a dbt Cloud project keeps none

    page.unroute("**/api/metrics/cpa")
    without(page, "spend", cloud)
    card = go(page, site, "spend")
    assert card.locator(".calc-from").is_visible() and card.locator(".calc-fold").count() == 0
    assert fits(o)


def test_a_label_that_is_markup_stays_text(site, opened):
    o, page = opened, opened.page
    card = go(page, site, "evil")
    assert sentence(card.locator(".calc-formula").first) == f"{EVIL} = Spend ÷ Gross adds"
    card = go(page, site, "everything")
    button = card.get_by_role("button", name=EVIL)
    assert squash(button.inner_text()) == EVIL
    button.click()
    panel = card.locator(".calc-sub:visible")
    assert panel.get_attribute("aria-label") == f"How {EVIL} is calculated"
    assert sentence(panel.locator(".calc-formula").first) == f"{EVIL} = Spend ÷ Gross adds"
    assert panel.locator(".calc-desc").inner_text() == "<b>bold</b> <script>alert(2)</script>"
    assert panel.get_by_role("link", name=f"Open {EVIL}").get_attribute("href") == "/metrics/evil"
    assert page.evaluate(f"{ROOT}.querySelectorAll('.calc-card img, .calc-card script, .calc-card b').length") == 0
    assert fits(o)
