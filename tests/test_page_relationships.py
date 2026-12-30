"""The Relationships page, in a real browser (track PD6: contract Part 11's D15).

Run with:  uv run --with playwright pytest tests/test_page_relationships.py -m browser

The project is the template plus tests/fixtures/pd6's two models, built once: 8 semantic
models and 8 links (PD1's fct_site_visits links to dim_brands too); `dim_channel_groups`, which isn't in the semantic layer and is the one
suggestion (`fct_marketing.group_name` matches it, every value); and `odd_orders`, whose
columns are `"Brand Name"` and `"Order Date"`. `ml dev` serves a copy of it and Chromium
opens it. A test that saves gets a copy and a server of its own, so what one writes never
reaches another. Every test runs at 1280 and 390 px, in light and in dark, and ends with no
console error (a refusal the test asked for is the one exception, and is named).

What is here:
- the map: a box for each semantic model, arrows labelled `brand · many to one`, the legend;
  selecting a table shows its columns and roles and puts it in the link;
- the Links list, and Remove with its warning (which names the dashboards) and its diff;
- Suggestions and Link these, which opens the dialog filled in: the check line, what becomes
  possible, the entity's name, the YAML diff, and Save writing the file and saying what next;
- Not in the semantic layer yet, and Add a table; Expose dimensions;
- refusals: a target that isn't unique, a label with `{{`, a file that changed after the diff;
- the Generate tab, once a page is registered under /relationships;
- in ml dev's own frame, the pages laid out as shelves: Overview (a line of stops from raw data to
  dashboards, shelves of places to start, a box that finds anything), a table's page (where it
  sits, how it is made, what is built on it, its columns, its joins folded away), and what a
  metric's page gains (the way back to raw data, and the line of stops); a table nothing is built
  on saying what it groups; all of a long description in a sheet over the page; a Python model
  named for the table it writes;
- the place a page is left at (Back returns to it, with the same things open), and what the pages
  say honestly: one way back to raw data and the inputs it did not follow, a stop's list under the
  stop's own number, a place of raw data under its own row, names in the SQL as links, a column's
  row that opens where it is, lists that fold back, a name the project doesn't have;
- read only (no way to write), and proposing a pull request (a host that offers it).
"""

from __future__ import annotations

import json
import re
import shutil
import signal
import urllib.request
from pathlib import Path

import pytest
from test_web import free_port, start_ml_dev, wait_for

from metric_layer.build import build
from metric_layer.project import load_project
from metric_layer.scaffold import create_project

pytestmark = pytest.mark.browser

ROOT = "document.getElementById('ml').shadowRoot"
SHAPES = [(1280, "light"), (1280, "dark"), (390, "light"), (390, "dark")]
FIXTURES = Path(__file__).parent / "fixtures" / "pd6" / "models"
METRICS_YML = "pipeline/models/metrics.yml"

# test_page.py's check: everything a finger taps is at least 44 px tall.
SHORT = """() => {
  const root = document.getElementById("ml").shadowRoot;
  const short = [];
  for (const node of root.querySelectorAll("button, a[href], input, select")) {
    const box = node.getBoundingClientRect();
    if (!box.width || !box.height || getComputedStyle(node).visibility === "hidden") continue;
    if (node.matches(".sql-link")) continue; // a name inside the SQL is as tall as its line, like a link in a sentence: the same table is a 44 px link in "How it's made" above
    let height = box.height;
    const after = getComputedStyle(node, "::after");
    if (after.content !== "none" && after.position === "absolute") height -= parseFloat(after.top) + parseFloat(after.bottom);
    if (node.matches("input[type=checkbox], input[type=radio]")) height = node.closest("label").getBoundingClientRect().height;
    if (height < 43.5) short.push(`${node.tagName}.${node.className} "${(node.getAttribute("aria-label") || node.textContent).trim().slice(0, 30)}" ${Math.round(height)}`);
  }
  return short;
}"""


# ---- the project, the servers and the browser ----------------------------------------------


@pytest.fixture(scope="module")
def built(tmp_path_factory) -> Path:
    """The template with PD6's two models, built once for this file."""
    root = create_project(tmp_path_factory.mktemp("pd6") / "demo")
    for sql in sorted(FIXTURES.glob("*.sql")):
        shutil.copy(sql, root / "pipeline" / "models" / sql.name)
    build(load_project(root), say=lambda line: None)
    return root


def _serve(source: Path, folder: Path):
    root = folder / "demo"
    shutil.copytree(source, root, ignore=shutil.ignore_patterns(".lock", "building"))
    port = free_port()
    process = start_ml_dev(root, port)
    wait_for(port, process)
    return process, f"http://127.0.0.1:{port}", root


def _stop(process) -> None:
    process.send_signal(signal.SIGINT)
    try:
        process.wait(timeout=10)
    except Exception:  # noqa: BLE001 - it didn't stop in time: stop it for good
        process.kill()


@pytest.fixture(scope="module")
def site(built, tmp_path_factory):
    """ml dev on a copy of the project, for the tests that write nothing."""
    process, base, _ = _serve(built, tmp_path_factory.mktemp("relationships"))
    yield base
    _stop(process)


@pytest.fixture
def own(built, tmp_path):
    """ml dev on a copy only this test has: (its address, the project's folder)."""
    process, base, root = _serve(built, tmp_path)
    yield base, root
    _stop(process)


class Opened:
    """A page at one width and theme, with its console errors."""

    def __init__(self, browser, width: int, scheme: str):
        self.width = width
        self.scheme = scheme
        self.phone = width < 641
        self.context = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme)
        self.context.grant_permissions(["clipboard-read", "clipboard-write"])
        self.page = self.context.new_page()
        self.errors: list[str] = []
        self.page.on("console", lambda m: self.errors.append(m.text) if m.type == "error" else None)
        self.page.on("pageerror", lambda e: self.errors.append(str(e)))

    def relationships(self, base: str, query: str = ""):
        """The page that edits links (Overview's "Edit links"), once the map and the suggestions are in."""
        self.page.goto(f"{base}/relationships?edit=1{query.replace('?', '&')}")
        self.page.locator(".rel-box").first.wait_for()
        self.page.get_by_text("Looking for likely links").wait_for(state="detached")
        return self.page

    def fits(self) -> bool:
        return self.page.evaluate("document.documentElement.scrollWidth") <= self.width


@pytest.fixture(params=SHAPES, ids=[f"{width}-{scheme}" for width, scheme in SHAPES])
def opened(request, browser):
    width, scheme = request.param
    made = Opened(browser, width, scheme)
    yield made
    made.context.close()


def squash(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def location(page) -> str:
    return page.evaluate("location.pathname + location.search")


def theme(page) -> str:
    return page.evaluate(f"getComputedStyle({ROOT}.querySelector('.ml')).getPropertyValue('--theme').trim()")


def diff(scope, sign: str) -> list[str]:
    """The added ("add") or removed ("del") lines of the diffs shown, without their indent."""
    return [text.strip() for text in scope.locator(f".rel-diff-line.{sign} .rel-diff-text").all_inner_texts()]


def api(base: str, path: str) -> dict:
    with urllib.request.urlopen(f"{base}/api{path}", timeout=30) as response:
        return json.load(response)


# ---- the map ----------------------------------------------------------------------------------


def test_the_map_draws_a_box_for_each_model_and_a_labelled_arrow_for_each_link(site, opened):
    page = opened.relationships(site)
    assert theme(page) == opened.scheme
    assert page.title() == "Overview · Developers"
    # ml dev's own frame: under the Overview tab of Developers, and Developers is lit in the sidebar
    assert page.get_by_role("navigation", name="Developers").locator("[aria-current=page]").inner_text() == "Overview"
    assert page.evaluate(f"{ROOT}.querySelector('.side-nav [aria-current=page]').textContent") == "Developers"
    assert page.get_by_role("heading", name="8 tables, 8 links").is_visible()
    boxes = page.locator(".rel-box")
    assert sorted(boxes.evaluate_all("(nodes) => nodes.map((node) => node.dataset.model)")) == [
        "dim_brands", "dim_channels", "dim_currencies", "fct_exchange_rates", "fct_marketing", "fct_predicted_gross_adds",
        "fct_site_visits", "fct_spend_fx"]
    marketing = squash(page.locator(".rel-box[data-model=fct_marketing]").inner_text())
    assert marketing == "fct_marketing Fact Key fact_id Link brand_name Link channel_name 5 metrics · 1 to group by"
    assert "dim_brands Dimension Key brand_name" in squash(page.locator(".rel-box[data-model=dim_brands]").inner_text())
    # the model a prediction made keeps predictions' dashed outline
    assert page.locator(".rel-box.predicted").evaluate_all("(nodes) => nodes.map((node) => node.dataset.model)") == ["fct_predicted_gross_adds"]
    assert page.locator(".rel-box.predicted").evaluate("(node) => getComputedStyle(node).borderTopStyle") == "dashed"

    # an arrow for each link, each with its entity and kind; a screen reader hears where it runs
    labels = page.locator(".rel-arrow-label")
    assert labels.count() == 8 and page.locator(".rel-line").count() == 8 and page.locator(".rel-head").count() == 8
    said = [squash(text) for text in labels.all_text_contents()]
    assert sorted(said).count("From fct_marketing to dim_brands: brand · many to one") == 1
    assert sum(text.endswith("brand · many to one") for text in said) == 4  # PD1's site visits link to brands too
    assert sum(text.endswith("currency · many to one") for text in said) == 2 and sum(text.endswith("channel · many to one") for text in said) == 2
    # every arrow ends at the left edge of the box it points to, inside that box's height
    ends = page.evaluate(f"""() => {{
      const root = {ROOT};
      const canvas = root.querySelector(".rel-canvas").getBoundingClientRect();
      const boxes = [...root.querySelectorAll(".rel-box")].map((node) => {{
        const box = node.getBoundingClientRect();
        return {{ left: box.left - canvas.left, top: box.top - canvas.top, bottom: box.bottom - canvas.top }};
      }});
      return [...root.querySelectorAll(".rel-head")].map((head) => {{
        const [, x, y] = /^M ([\\d.]+) ([\\d.]+)/.exec(head.getAttribute("d")).map(Number);
        return boxes.some((box) => Math.abs(box.left - x) <= 2 && y > box.top && y < box.bottom);
      }});
    }}""")
    assert ends == [True] * 8
    legend = squash(page.locator(".rel-legend").inner_text())
    assert legend == ("Key: the column that names one row. Link: a column that points to another table's key. "
                      "An arrow runs from each link to its key; the picked table's arrows are lit.")

    # nothing pushes the page sideways: on a phone the map swipes inside its card, and says so
    assert opened.fits()
    assert page.locator(".rel-swipe").first.is_visible() is opened.phone
    if opened.phone:
        assert page.evaluate(SHORT) == []
        assert page.locator(".rel-map").evaluate("(node) => node.scrollWidth > node.clientWidth")
    # only the map is here, so the page draws no row of its own tabs
    assert page.locator(".rel-tabs").count() == 0
    assert opened.errors == []


def test_selecting_a_table_shows_its_columns_and_roles_and_keeps_it_in_the_link(site, opened):
    page = opened.relationships(site)
    card = page.locator(".rel-selected")
    assert card.get_attribute("data-model") == "fct_exchange_rates"  # the first one, until one is picked
    page.locator(".rel-box[data-model=fct_marketing]").click()
    assert location(page) == "/relationships?edit=1&table=fct_marketing"
    assert page.locator(".rel-box[aria-pressed=true]").evaluate_all("(nodes) => nodes.map((node) => node.dataset.model)") == ["fct_marketing"]
    assert squash(card.locator(".rel-card-head").inner_text()) == squash(f"fct_marketing Fact {api(site, '/models/fct_marketing')['description'] or ''}")
    rows = {squash(row.locator("th").inner_text()): squash(row.locator("td").inner_text()) for row in card.locator("tbody tr").all()}
    assert rows["fact_id bigint"] == "Key"
    assert rows["brand_name varchar"] == "Links to dim_brands" and rows["channel_name varchar"] == "Links to dim_channels Used by Channels"
    assert rows["date date"] == "Time dimension Date"
    assert rows["group_name varchar"] == "Not used" and rows["ad_spend integer"] == "Used by Spend"
    assert card.get_by_role("button", name="Expose dimensions").is_visible()
    assert card.get_by_role("link", name="Open the table's page").get_attribute("href") == "/models/fct_marketing"
    # the link opens with that table selected; a key that is also a dimension says both
    page = opened.relationships(site, "?table=dim_brands")
    card = page.locator(".rel-selected")
    assert card.get_attribute("data-model") == "dim_brands"
    rows = {squash(row.locator("th").inner_text()): squash(row.locator("td").inner_text()) for row in card.locator("tbody tr").all()}
    assert rows == {"brand_id integer": "Not used", "brand_name varchar": "Key Dimension Brand"}
    card.get_by_role("link", name="Open the table's page").click()
    page.get_by_role("heading", name="dim_brands", level=1).wait_for()
    assert location(page) == "/models/dim_brands"
    assert opened.errors == []


# ---- Links, and Remove ------------------------------------------------------------------------


def test_the_links_list_says_each_join_and_remove_warns_and_shows_the_diff(site, opened):
    page = opened.relationships(site)
    rows = page.locator(".rel-links tbody tr")
    assert rows.count() == 8
    assert squash(page.locator(".rel-links tr[data-from='fct_marketing.brand_name']").inner_text()) == (
        "fct_marketing.brand_name → dim_brands.brand_name brand · many to one Remove" if opened.phone  # a card
        else "fct_marketing.brand_name dim_brands.brand_name brand · many to one Remove")
    assert opened.fits()

    page.get_by_role("button", name="Remove the link from fct_marketing.brand_name").click()
    dialog = page.get_by_role("dialog", name="Remove this link?")
    assert squash(dialog.locator(".rel-dialog-sub").inner_text()) == "fct_marketing.brand_name → dim_brands.brand_name · brand"
    dialog.locator(".rel-diff").first.wait_for()
    # the warning names the dashboards that use dimensions through the link
    warning = squash(dialog.locator(".rel-notice.warn").inner_text())
    assert warning.startswith("Used by 3 dashboards: channels, currencies, growth.")
    removed = diff(dialog, "del")
    assert "entity: {type: foreign, name: brand}" in removed and diff(dialog, "add") == []
    assert squash(dialog.locator(".rel-diff-head").inner_text()) == f"pipeline/models/metrics.yml {len(removed)} line{'s' if len(removed) > 1 else ''} removed"
    assert dialog.locator(".rel-diff-line.same").count() >= 3  # the lines around it, unchanged
    remove = dialog.get_by_role("button", name="Remove link")
    assert remove.is_enabled() and squash(dialog.locator(".rel-foot-note").inner_text()) == "Remove link writes this one file."
    if opened.phone:  # the dialog fills the screen
        box = dialog.bounding_box()
        assert (box["x"], box["y"], box["width"], box["height"]) == (0, 0, 390, 900)
        assert page.evaluate(SHORT) == []
    # focus is kept inside; Escape closes and gives it back to Remove
    assert page.evaluate(f"{ROOT}.activeElement.getAttribute('aria-label')") == "Close"
    page.keyboard.press("Shift+Tab")
    assert page.evaluate(f"{ROOT}.activeElement.textContent") == "Remove link"
    page.keyboard.press("Escape")
    assert page.get_by_role("dialog").count() == 0
    assert page.evaluate(f"{ROOT}.activeElement.getAttribute('aria-label')") == "Remove the link from fct_marketing.brand_name"
    assert opened.errors == []


# ---- Suggestions, and Link two tables -----------------------------------------------------------


def test_a_suggestion_opens_the_link_dialog_filled_in_and_save_writes_the_file(own, opened):
    base, root = own
    before = (root / METRICS_YML).read_text(encoding="utf-8")
    page = opened.relationships(base)
    suggestion = page.locator(".rel-suggestion")
    assert suggestion.count() == 1
    assert squash(suggestion.locator(".rel-suggestion-text").inner_text()) == "fct_marketing.group_name → could link to dim_channel_groups.group_name"
    assert squash(suggestion.locator(".rel-suggestion-why").inner_text()) == (
        "Same name; every value matches. Also sets up dim_channel_groups.")

    suggestion.get_by_role("button", name="Link these").click()
    dialog = page.get_by_role("dialog", name="Link two tables")
    values = dialog.locator("select").evaluate_all("(nodes) => nodes.map((node) => node.value)")
    assert values == ["fct_marketing", "group_name", "dim_channel_groups", "group_name"]
    # the check line, in the server's sentence
    check = dialog.locator(".rel-notice.ok")
    check.wait_for()
    said = squash(check.inner_text())
    assert said.startswith("dim_channel_groups.group_name is unique (5 values). Every fct_marketing row with a group_name has a match. Checked in ")
    assert check.locator(".rel-mono").all_inner_texts() == ["dim_channel_groups.group_name", "fct_marketing"]
    # the entity's name and the kind ml picked
    assert dialog.get_by_label("Entity name", exact=True).input_value() == "group"
    assert squash(dialog.locator(".rel-readonly").inner_text()) == "many to one"
    assert "Picked by ml: foreign on fct_marketing, primary on dim_channel_groups." in dialog.inner_text()
    # the table isn't in the semantic layer yet: its name there, and its columns as dimensions
    assert dialog.get_by_label("Semantic model name", exact=True).input_value() == "channel_groups"
    assert dialog.locator(".rel-dim-row").evaluate_all("(nodes) => nodes.map((node) => node.dataset.column)") == ["group_code", "owner"]
    assert dialog.get_by_label("Label for owner").input_value() == "Owner"
    # what becomes possible, and the diff
    dialog.locator(".rel-diff").first.wait_for()
    possible = dialog.locator(".rel-notice.info")
    assert squash(possible.inner_text()) == "After the next build, Gross adds, Spend and 3 more can be grouped by group__group_code and 1 more."
    dialog.get_by_role("checkbox", name="group_code").uncheck()
    page.wait_for_function(f"() => {ROOT}.querySelector('.rel-dialog .rel-notice.info').textContent.endsWith('can be grouped by group__owner.')")
    page.wait_for_function(f"() => !{ROOT}.querySelector('.rel-dialog .rel-diff').textContent.includes('group_code')")
    assert squash(dialog.locator(".rel-diff-head").inner_text()) == "pipeline/models/metrics.yml 10 lines added"
    added = diff(dialog, "add")
    assert added[:2] == ["- name: group_name", "entity: {type: foreign, name: group}"]
    assert "semantic_model: {enabled: true, name: channel_groups}" in added and "entity: {type: primary, name: group}" in added
    assert added[-1] == "dimension: {type: categorical, label: Owner}"
    assert dialog.locator(".rel-diff-line.gap").count() == 1  # two places in the file
    assert squash(dialog.locator(".rel-foot-note").inner_text()) == "Save writes this one file."
    if opened.phone:
        assert page.evaluate(SHORT) == []
    assert (root / METRICS_YML).read_text(encoding="utf-8") == before  # nothing is written before Save

    dialog.get_by_role("button", name="Save").click()
    done = dialog.locator(".rel-notice.ok", has_text="Wrote")
    done.wait_for()
    assert squash(done.inner_text()) == "Wrote pipeline/models/metrics.yml. Run ml build to use it."
    assert "Links fct_marketing.group_name to dim_channel_groups (group)." in dialog.inner_text()
    after = (root / METRICS_YML).read_text(encoding="utf-8")
    assert "      - name: group_name\n        entity: {type: foreign, name: group}\n" in after
    assert "  - name: dim_channel_groups\n    semantic_model: {enabled: true, name: channel_groups}\n" in after
    assert "dimension: {type: categorical, label: Owner}" in after and "group_code" not in after
    assert after.startswith(before[:200])  # the rest of the file is as it was
    # ml dev's own banner asks for a build; the page says what was saved since the last one
    page.get_by_text("pipeline/ changed. Run ml build to apply.").wait_for()
    dialog.get_by_role("button", name="Done").click()
    assert page.get_by_role("dialog").count() == 0
    saved = squash(page.locator(".rel-page > .rel-slot .rel-notice.info").inner_text())
    assert saved == "Saved since the last build: 1 change. Run ml build to see it on the map. Links fct_marketing.group_name to dim_channel_groups (group)."
    assert opened.errors == []


def test_link_two_tables_starts_empty_and_an_added_target_keeps_its_entity(site, opened):
    page = opened.relationships(site, "?table=fct_spend_fx")
    page.get_by_role("button", name="Link two tables").click()
    dialog = page.get_by_role("dialog", name="Link two tables")
    tables = dialog.locator("select")
    assert tables.nth(0).input_value() == "fct_spend_fx"  # the table selected on the map
    assert dialog.locator("select").nth(1).input_value() == ""
    assert dialog.get_by_role("button", name="Save").is_disabled() and dialog.locator(".rel-diff").count() == 0
    # a column that already links can't be picked again; an odd column name can't be written
    options = dialog.locator("select").nth(1).locator("option")
    texts = {option.inner_text(): option.is_disabled() for option in options.all()}
    assert texts["brand_name · already links (brand)"] is True and texts["spend_fx_id · already the primary entity"] is True
    assert texts["spend_converted · double"] is False
    tables.nth(0).select_option("fct_predicted_gross_adds")
    dialog.locator("select").nth(1).select_option("period")
    tables.nth(2).select_option("dim_channels")
    dialog.locator("select").nth(3).select_option("channel_name")
    # the types differ: refused, in the server's words, and nothing to save
    refused = dialog.locator(".rel-notice.bad")
    refused.wait_for()
    assert "fct_predicted_gross_adds.period is DATE and dim_channels.channel_name is VARCHAR, so their values can't match." in squash(refused.inner_text())
    assert dialog.get_by_role("button", name="Save").is_disabled() and dialog.get_by_label("Entity name", exact=True).is_hidden()
    # a target that is a key already: the link uses its entity, and the name can't be changed
    tables.nth(0).select_option("fct_exchange_rates")
    dialog.locator("select").nth(1).select_option("rate_date")
    tables.nth(2).select_option("dim_brands")
    dialog.locator("select").nth(3).select_option("brand_name")
    dialog.locator(".rel-notice.bad").wait_for()  # dates against names again
    tables.nth(0).select_option("fct_marketing")
    tables.nth(2).select_option("dim_currencies")
    dialog.locator("select").nth(3).select_option("code")
    dialog.locator("select").nth(1).select_option("group_name")  # last: with dim_brands still picked, the server would refuse it
    warned = dialog.locator(".rel-notice.warn")
    warned.wait_for()  # rows with no match: a warning, and Save stays on
    assert "rows have no match" in warned.inner_text()
    entity = dialog.get_by_label("Entity name", exact=True)
    assert entity.input_value() == "currency" and entity.get_attribute("readonly") is not None
    assert "It is already the primary entity on dim_currencies, so the link uses that name." in dialog.inner_text()
    dialog.locator(".rel-diff").first.wait_for()
    assert diff(dialog, "add") == ["- name: group_name", "entity: {type: foreign, name: currency}"]
    assert dialog.get_by_role("button", name="Save").is_enabled()
    dialog.get_by_role("button", name="Cancel").click()
    assert page.get_by_role("dialog").count() == 0
    assert opened.errors == []


# ---- Not in the semantic layer yet, Add a table, Expose dimensions ---------------------------------


def test_tables_not_in_the_semantic_layer_are_listed_and_add_a_table_writes_one(own, opened):
    base, root = own
    page = opened.relationships(base)
    waiting = page.locator(".rel-waiting-row")
    listed = [squash(text) for text in waiting.all_inner_texts()]
    # models only: dbt adds no seed or snapshot to the semantic layer, and the time spine is left out
    assert listed == ["dim_channel_groups 3 columns Add", "odd_orders 3 columns Add"]

    page.get_by_role("button", name="Add dim_channel_groups to the semantic layer").click()
    dialog = page.get_by_role("dialog", name="Add a table")
    assert squash(dialog.locator(".rel-dialog-sub").inner_text()) == "dim_channel_groups · about 5 rows · no semantic model yet"
    assert dialog.get_by_label("Table", exact=True).input_value() == "dim_channel_groups"
    key = dialog.get_by_label("Its key (the primary entity)")
    assert key.input_value() == "group_code"  # a guess from the name; the check says whether it can be
    unique = dialog.locator(".rel-notice.ok")
    unique.wait_for()
    assert squash(unique.inner_text()) == "dim_channel_groups.group_code is unique (5 values)."
    # owner repeats, so it can't be the key: nothing to save
    key.select_option("owner")
    refused = dialog.locator(".rel-notice.bad")
    refused.wait_for()
    assert squash(refused.inner_text()) == (
        "dim_channel_groups.owner has 3 repeated values, so it can't be the table's key. Pick a column with one row per value.")
    assert dialog.get_by_role("button", name="Save").is_disabled() and dialog.locator(".rel-diff").count() == 0
    key.select_option("group_name")
    dialog.locator(".rel-notice.ok").wait_for()
    assert dialog.get_by_label("Entity name", exact=True).input_value() == "group"
    assert dialog.get_by_label("Semantic model name", exact=True).input_value() == "channel_groups"
    assert dialog.locator(".rel-dim-row").evaluate_all("(nodes) => nodes.map((node) => node.dataset.column)") == ["group_code", "owner"]
    dialog.get_by_label("Label for owner").fill("Owning team")
    # a name another table's key uses: the check says so, with a free name one click away
    dialog.get_by_label("Entity name", exact=True).fill("brand")
    use = dialog.locator(".rel-text-button")
    use.wait_for()
    assert "brand is already the key of dim_brands. Pick another name." in dialog.inner_text()
    assert dialog.get_by_label("Entity name", exact=True).get_attribute("aria-invalid") == "true"
    assert dialog.get_by_role("button", name="Save").is_disabled() and dialog.locator(".rel-diff").count() == 0
    use.click()
    dialog.locator(".rel-diff").first.wait_for()
    assert dialog.get_by_label("Entity name", exact=True).get_attribute("aria-invalid") is None
    dialog.get_by_label("Entity name", exact=True).fill("channel_group")
    page.wait_for_function(f"() => {ROOT}.querySelector('.rel-dialog .rel-diff')?.textContent.includes('name: channel_group}}')")
    added = diff(dialog, "add")
    assert added[-7:] == ["- name: dim_channel_groups", "semantic_model: {enabled: true, name: channel_groups}", "columns:",
                          "- name: group_name", "entity: {type: primary, name: channel_group}", "- name: group_code",
                          "dimension: {type: categorical, label: Group code}"] or "dimension: {type: categorical, label: Owning team}" in added
    assert "entity: {type: primary, name: channel_group}" in added and "dimension: {type: categorical, label: Owning team}" in added
    # names are checked as they are typed, by dbt's rules
    dialog.get_by_label("Semantic model name", exact=True).fill("Channel-2")
    assert "Names use lowercase letters, digits and _, and no __." in dialog.inner_text()
    assert dialog.get_by_label("Semantic model name", exact=True).get_attribute("aria-invalid") == "true"
    assert dialog.get_by_role("button", name="Save").is_disabled()
    dialog.get_by_label("Semantic model name", exact=True).fill("channels")
    assert "channels is already a semantic model, on dim_channels." in dialog.inner_text()
    dialog.get_by_label("Semantic model name", exact=True).fill("channel_groups")
    dialog.locator(".rel-diff").first.wait_for()
    if opened.phone:
        assert page.evaluate(SHORT) == []
    path = dialog.locator(".rel-diff").get_attribute("data-path")
    dialog.get_by_role("button", name="Save").click()
    done = dialog.locator(".rel-notice.ok", has_text="Wrote")
    done.wait_for()
    assert squash(done.inner_text()) == f"Wrote {path}. Run ml build to use it."
    written = (root / path).read_text(encoding="utf-8")
    assert "  - name: dim_channel_groups\n    semantic_model: {enabled: true, name: channel_groups}\n" in written
    assert "entity: {type: primary, name: channel_group}" in written and "label: Owning team" in written
    dialog.get_by_role("button", name="Done").click()
    # the table just added waits for the build: it isn't offered again
    assert [squash(text) for text in waiting.all_inner_texts()] == ["odd_orders 3 columns Add"]

    # the page's own button asks which table; a table with odd column names offers only what ml can write
    page.get_by_role("button", name="Add a table").click()
    dialog = page.get_by_role("dialog", name="Add a table")
    assert dialog.get_by_label("Table", exact=True).locator("option").all_inner_texts() == ["odd_orders"]
    options = {option.inner_text(): option.is_disabled() for option in dialog.get_by_label("Its key (the primary entity)").locator("option").all()}
    assert options["Brand Name · not a plain column name"] is True and options["amount · integer"] is False
    page.wait_for_timeout(400)  # its first check and diff are asked for by now
    assert opened.errors == []


def test_expose_dimensions_ticks_a_column_and_shows_what_becomes_possible(site, opened):
    page = opened.relationships(site, "?table=dim_brands")
    page.locator(".rel-selected").get_by_role("button", name="Expose dimensions").click()
    dialog = page.get_by_role("dialog", name="Expose dimensions")
    assert squash(dialog.locator(".rel-dialog-sub").inner_text()) == "brands · dim_brands"
    rows = {row.get_attribute("data-column"): row for row in dialog.locator(".rel-dim-row").all()}
    assert list(rows) == ["brand_id", "brand_name"]
    # what is a dimension already is ticked, with its label (changed in the file, not here)
    assert rows["brand_name"].locator("input[type=checkbox]").is_checked()
    assert dialog.get_by_label("Label for brand_name").input_value() == "Brand" and dialog.get_by_label("Label for brand_name").is_disabled()
    assert "the key" in rows["brand_name"].inner_text()
    assert dialog.get_by_role("button", name="Save").is_disabled()
    dialog.get_by_role("checkbox", name="brand_id").check()
    assert "New" in rows["brand_id"].inner_text()
    dialog.get_by_label("Label for brand_id").fill("Brand number")
    dialog.locator(".rel-diff").first.wait_for()
    page.wait_for_function(f"() => {ROOT}.querySelector('.rel-dialog .rel-diff').textContent.includes('Brand number')")
    assert diff(dialog, "add") == ["- name: brand_id", "dimension: {type: categorical, label: Brand number}"]
    # the metrics of every table that links to brands
    possible = squash(dialog.locator(".rel-notice.info").inner_text())
    assert possible.startswith("After the next build, ") and possible.endswith(" can be grouped by brand__brand_id.")
    assert "Gross adds" in possible or "more" in possible
    # a label is plain text: template marks and long labels are refused as they are typed
    dialog.get_by_label("Label for brand_id").fill("Brand {{ env_var('X') }}")
    assert "Labels can't contain {{ or {%." in rows["brand_id"].inner_text()
    assert dialog.get_by_label("Label for brand_id").get_attribute("aria-invalid") == "true"
    page.wait_for_function(f"() => !{ROOT}.querySelector('.rel-dialog .rel-diff')")
    assert dialog.get_by_role("button", name="Save").is_disabled()
    dialog.get_by_label("Label for brand_id").fill("{% do run_query('select 1') %}")
    assert "Labels can't contain {{ or {%." in rows["brand_id"].inner_text()
    dialog.get_by_label("Label for brand_id").fill("x" * 81)
    assert "Labels are one line, at most 80 characters." in rows["brand_id"].inner_text()
    assert dialog.get_by_role("button", name="Save").is_disabled()
    dialog.get_by_label("Label for brand_id").fill("Brand number")
    dialog.locator(".rel-diff").first.wait_for()
    # unticking a dimension takes it away, with the server's warning about what uses it
    dialog.get_by_role("checkbox", name="brand_id").uncheck()
    dialog.get_by_role("checkbox", name="brand_name").uncheck()
    dialog.locator(".rel-notice.warn").wait_for()
    assert "dashboard" in dialog.locator(".rel-notice.warn").inner_text()
    assert len(diff(dialog, "del")) >= 1 and diff(dialog, "add") == []
    if opened.phone:
        assert page.evaluate(SHORT) == []
    dialog.get_by_role("button", name="Close").click()
    assert page.get_by_role("dialog").count() == 0
    assert opened.errors == []


# ---- refusals -----------------------------------------------------------------------------------


def test_a_target_that_is_not_unique_blocks_save(site, opened):
    page = opened.relationships(site, "?table=fct_marketing")
    page.get_by_role("button", name="Link two tables").click()
    dialog = page.get_by_role("dialog", name="Link two tables")
    dialog.locator("select").nth(1).select_option("group_name")
    dialog.locator("select").nth(2).select_option("dim_channels")
    dialog.locator("select").nth(3).select_option("group_name")
    refused = dialog.locator(".rel-notice.bad")
    refused.wait_for()
    said = squash(refused.inner_text())
    assert said.startswith("dim_channels.group_name isn't unique (5 values in 8 rows).")
    assert "dim_channels.group_name has 3 repeated values, so it can't be the column a link points to." in said
    assert "Pick a column with one row per value." in said
    assert refused.get_attribute("role") == "alert"
    # nothing to name, nothing to see, nothing to save
    assert dialog.get_by_label("Entity name", exact=True).is_hidden() and dialog.locator(".rel-diff").count() == 0
    assert dialog.locator(".rel-notice.info").count() == 0
    assert dialog.get_by_role("button", name="Save").is_disabled()
    # the key of the same table is unique: another column can link to it
    dialog.locator("select").nth(0).select_option("fct_exchange_rates")
    dialog.locator("select").nth(1).select_option("usd_rate")
    dialog.locator("select").nth(2).select_option("dim_brands")
    dialog.locator("select").nth(3).select_option("brand_id")
    dialog.locator(".rel-notice.warn, .rel-notice.ok").wait_for()
    assert dialog.locator(".rel-notice.bad").count() == 0 and dialog.get_by_label("Entity name", exact=True).input_value() != ""
    dialog.locator(".rel-diff").first.wait_for()
    assert dialog.get_by_role("button", name="Save").is_enabled()
    assert opened.errors == []


def test_a_name_another_table_uses_is_refused_with_the_servers_suggestion(site, opened):
    page = opened.relationships(site)
    page.get_by_role("button", name="Link these").click()
    dialog = page.get_by_role("dialog", name="Link two tables")
    dialog.locator(".rel-diff").first.wait_for()
    entity = dialog.get_by_label("Entity name", exact=True)
    entity.fill("Bad-Name")
    assert "Names use lowercase letters, digits and _, and no __." in dialog.inner_text() and entity.get_attribute("aria-invalid") == "true"
    entity.fill("brand")
    use = dialog.locator(".rel-text-button")
    use.wait_for()
    suggested = use.inner_text().removeprefix("Use ")  # the server's own suggestion, a free name
    assert "brand is already the key of dim_brands. Pick another name." in dialog.inner_text()
    assert entity.get_attribute("aria-invalid") == "true" and dialog.get_by_role("button", name="Save").is_disabled()
    if opened.phone:
        assert page.evaluate(SHORT) == []
    use.click()
    dialog.locator(".rel-diff").first.wait_for()
    assert suggested and entity.input_value() == suggested and entity.get_attribute("aria-invalid") is None
    assert f"entity: {{type: foreign, name: {suggested}}}" in diff(dialog, "add")
    assert dialog.get_by_role("button", name="Save").is_enabled()
    assert opened.errors == []  # the check says a name is taken; nothing is refused to find out


def test_a_file_that_changed_after_the_diff_is_not_saved(own, opened):
    base, root = own
    path = root / METRICS_YML
    page = opened.relationships(base)
    page.get_by_role("button", name="Remove the link from fct_marketing.channel_name").click()
    dialog = page.get_by_role("dialog", name="Remove this link?")
    dialog.locator(".rel-diff").first.wait_for()
    # someone edits the file between the diff and Save
    edited = path.read_text(encoding="utf-8") + "\n# a note added by hand\n"
    path.write_text(edited, encoding="utf-8")
    dialog.get_by_role("button", name="Remove link").click()
    refused = dialog.locator(".rel-status .rel-notice.bad")
    refused.wait_for()
    assert squash(refused.inner_text()) == "pipeline/models/metrics.yml changed since the preview, so ml didn't save. Look at the change again, then save."
    assert path.read_text(encoding="utf-8") == edited  # nothing was written
    assert dialog.get_by_role("button", name="Remove link").is_disabled()
    if opened.phone:
        assert page.evaluate(SHORT) == []
    # looking again makes the diff from the file as it is now; then it saves
    dialog.get_by_role("button", name="Look at the change again").click()
    page.wait_for_function(f"() => !{ROOT}.querySelector('.rel-dialog .rel-status .rel-notice') && {ROOT}.querySelector('.rel-dialog .rel-diff')")
    remove = dialog.get_by_role("button", name="Remove link")
    page.wait_for_function(f"() => ![...{ROOT}.querySelectorAll('.rel-dialog-foot button')].pop().disabled")
    remove.click()
    dialog.locator(".rel-notice.ok").wait_for()
    after = path.read_text(encoding="utf-8")
    assert "entity: {type: foreign, name: channel}" not in after.split("- name: dim_brands")[0]
    assert after.endswith("\n# a note added by hand\n")
    assert len(opened.errors) == 1 and "422" in opened.errors[0]  # the refusal this test asked for


def test_a_refused_name_is_said_at_its_own_field(site, opened):
    """What preview refuses with 400: a semantic model's name, then a dimension's, each where it was typed."""
    page = opened.relationships(site)
    answers = [
        {"error": "channel_groups is already a semantic model (fct_other). Pick another name.", "code": "bad_request", "suggestions": ["channel_groups_2"]},
        {"error": "owner is already an entity of brands. Give the dimension another name.", "code": "bad_request", "suggestions": []},
        {"error": "group is already a dimension of channels. Pick another name.", "code": "bad_request", "suggestions": ["group_2"]},
    ]
    seen = []

    def refuse(route):
        seen.append(route.request.post_data_json)
        if answers:
            route.fulfill(status=400, json=answers.pop(0))
        else:
            route.continue_()
    page.get_by_role("button", name="Link these").click()
    dialog = page.get_by_role("dialog", name="Link two tables")
    dialog.locator(".rel-diff").first.wait_for()
    page.route("**/api/relationships/preview", refuse)
    model = dialog.get_by_label("Semantic model name", exact=True)
    dialog.get_by_label("Label for group_code").fill("Code")
    use = dialog.get_by_role("button", name="Use channel_groups_2")
    use.wait_for()
    assert "channel_groups is already a semantic model (fct_other). Pick another name." in dialog.inner_text()
    assert model.get_attribute("aria-invalid") == "true" and dialog.get_by_role("button", name="Save").is_disabled()
    assert dialog.locator(".rel-diff").count() == 0
    if opened.phone:
        assert page.evaluate(SHORT) == []
    use.click()  # the next answer refuses a dimension: said at that column's row
    row = dialog.locator(".rel-dim-row[data-column=owner]")
    row.get_by_text("owner is already an entity of brands. Give the dimension another name.").wait_for()
    assert model.input_value() == "channel_groups_2" and model.get_attribute("aria-invalid") is None
    assert dialog.get_by_label("Label for owner").get_attribute("aria-invalid") == "true"
    assert dialog.get_by_role("button", name="Save").is_disabled()
    dialog.get_by_role("checkbox", name="owner").uncheck()  # then the entity's name
    dialog.get_by_role("button", name="Use group_2").wait_for()
    assert "group is already a dimension of channels. Pick another name." in dialog.inner_text()
    assert dialog.get_by_label("Entity name", exact=True).get_attribute("aria-invalid") == "true"
    dialog.get_by_role("button", name="Use group_2").click()
    dialog.locator(".rel-diff").first.wait_for()
    assert dialog.get_by_label("Entity name", exact=True).input_value() == "group_2"
    assert seen[-1]["entity"] == "group_2" and seen[-1]["addSemanticModel"]["name"] == "channel_groups_2"
    assert dialog.get_by_role("button", name="Save").is_enabled()
    assert len(opened.errors) == 3 and all("400" in text for text in opened.errors)  # the three refusals this test made


# ---- a warehouse that spells columns in capitals ---------------------------------------------------


def test_columns_spelt_in_capitals_keep_their_roles_ticks_and_links(site, opened):
    """Snowflake's catalog says CHANNEL_NAME where the YAML says channel_name; a one to one link has no Remove."""
    page = opened.page

    def capitals(route):
        response = route.fetch()
        body = response.json()
        for model in body["models"] + body["unmodelled"]:
            for column in model["columns"]:
                column["name"] = column["name"].upper()
        for link in body["links"]:
            if link["from"]["model"] == "fct_exchange_rates":
                link["kind"] = "one_to_one"
        route.fulfill(response=response, json=body)
    page.route("**/api/relationships", capitals)
    page = opened.relationships(site, "?table=dim_channels")
    card = page.locator(".rel-selected")
    rows = {squash(row.locator("th").inner_text()): squash(row.locator("td").inner_text()) for row in card.locator("tbody tr").all()}
    assert rows == {"CHANNEL_ID integer": "Not used", "CHANNEL_NAME varchar": "Key Dimension Channel", "GROUP_NAME varchar": "Dimension Channel group"}
    # the arrows still leave from each foreign entity's own line (two lines apart on marketing)
    assert page.locator(".rel-line").count() == 8
    # a one to one link joins two keys: no Remove; the others keep theirs
    assert page.locator(".rel-links tr[data-from='fct_exchange_rates.currency'] button").count() == 0
    assert "one to one" in page.locator(".rel-links tr[data-from='fct_exchange_rates.currency']").inner_text()
    assert page.locator(".rel-links .rel-remove").count() == 7  # 8 links, one of them one to one
    # Expose dimensions: what is a dimension is ticked, with its label; the key says so
    card.get_by_role("button", name="Expose dimensions").click()
    dialog = page.get_by_role("dialog", name="Expose dimensions")
    ticks = {row.get_attribute("data-column"): row.locator("input[type=checkbox]").is_checked() for row in dialog.locator(".rel-dim-row").all()}
    assert ticks == {"CHANNEL_ID": False, "CHANNEL_NAME": True, "GROUP_NAME": True}
    assert dialog.get_by_label("Label for GROUP_NAME").input_value() == "Channel group"
    assert "the key" in dialog.locator(".rel-dim-row[data-column=CHANNEL_NAME]").inner_text()
    dialog.get_by_role("button", name="Close").click()
    # Link two tables: a column that links already can't be picked; a suggestion's names are found
    page.locator(".rel-box[data-model=fct_marketing]").click()
    page.get_by_role("button", name="Link two tables").click()
    dialog = page.get_by_role("dialog", name="Link two tables")
    options = {option.inner_text(): option.is_disabled() for option in dialog.locator("select").nth(1).locator("option").all()}
    assert options["BRAND_NAME · already links (brand)"] is True and options["FACT_ID · already the primary entity"] is True
    assert options["GROUP_NAME · varchar"] is False
    dialog.get_by_role("button", name="Close").click()
    page.get_by_role("button", name="Link these").click()
    dialog = page.get_by_role("dialog", name="Link two tables")
    assert dialog.locator("select").evaluate_all("(nodes) => nodes.map((node) => node.value)") == ["fct_marketing", "GROUP_NAME", "dim_channel_groups", "GROUP_NAME"]
    dialog.get_by_role("button", name="Close").click()
    # a target that is a key already keeps its entity's name
    page.get_by_role("button", name="Link two tables").click()
    dialog = page.get_by_role("dialog", name="Link two tables")
    dialog.locator("select").nth(1).select_option("GROUP_NAME")
    dialog.locator("select").nth(2).select_option("dim_currencies")
    dialog.locator("select").nth(3).select_option("CODE")
    dialog.locator(".rel-notice.warn").wait_for()
    entity = dialog.get_by_label("Entity name", exact=True)
    assert entity.input_value() == "currency" and entity.get_attribute("readonly") is not None
    assert opened.fits()
    assert opened.errors == []


# ---- the Generate tab ---------------------------------------------------------------------------

# A page as Part 12's Generate registers itself: a tab of /relationships, which draws the
# Relationships page's own row of tabs above what it shows.
GENERATE_PAGE = """
import { registerPage } from "./ml.js";
import { relationshipTabs } from "./pages/relationships.js";

registerPage({ path: "/relationships/generate", title: "Generate", nav: { parent: "/relationships", label: "Generate" }, action: "explore",
  render(main, view) {
    const body = document.createElement("p");
    body.className = "generate-test";
    body.textContent = "Generate is drawn here.";
    main.replaceChildren(relationshipTabs(view, "/relationships/generate"), body);
  } });
registerPage({ path: "/relationships/later", title: "Later", nav: { parent: "/relationships", label: "Later" }, feature: "notInThisBuild",
  render() {} });
"""


def _with_generate_page(page) -> None:
    def plugins(route):
        response = route.fetch()
        route.fulfill(response=response, body=response.text() + '\nimport "./test-generate.js";\n')
    page.route("**/assets/plugins.js", plugins)
    page.route("**/assets/test-generate.js", lambda route: route.fulfill(status=200, content_type="text/javascript", body=GENERATE_PAGE))


def test_a_page_registered_under_relationships_is_a_tab_beside_the_map(site, opened):
    _with_generate_page(opened.page)
    page = opened.relationships(site)
    tabs = page.get_by_role("navigation", name="Relationships").get_by_role("link")
    assert tabs.all_inner_texts() == ["Map", "Generate"]  # a page whose feature is off has no tab
    assert tabs.nth(0).get_attribute("aria-current") == "page" and tabs.nth(1).get_attribute("aria-current") is None
    assert tabs.nth(1).get_attribute("href") == "/relationships/generate"
    assert "the models ml can write for you" in page.locator(".rel-page .data-bar .description").inner_text()
    if opened.phone:
        assert page.evaluate(SHORT) == []
    tabs.nth(1).click()
    page.locator(".generate-test").wait_for()
    assert location(page) == "/relationships/generate"
    tabs = page.get_by_role("navigation", name="Relationships").get_by_role("link")
    assert tabs.all_inner_texts() == ["Map", "Generate"] and tabs.nth(1).get_attribute("aria-current") == "page"
    tabs.nth(0).click()
    page.locator(".lin-page").wait_for()  # Map is the page itself: in ml dev's own frame, Overview, which keeps the row
    assert location(page) == "/relationships"
    assert page.get_by_role("navigation", name="Relationships").get_by_role("link").all_inner_texts() == ["Map", "Generate"]
    # opened on its own, the child page's row is styled: the row loads the stylesheet itself
    page.goto(f"{site}/relationships/generate")
    row = page.get_by_role("navigation", name="Relationships")
    # the row may not be drawn at the first look: wait for it before reading its style
    page.wait_for_function(f"() => {{ const row = {ROOT}.querySelector('.rel-tabs'); "
                           f"return !!row && getComputedStyle(row).visibility === 'visible'; }}")
    assert row.evaluate("(node) => getComputedStyle(node).display") == "flex"
    assert row.get_by_role("link").nth(1).evaluate("(node) => getComputedStyle(node).minHeight") == "44px"
    assert opened.errors == []


# ---- a metric's page, a table's page and Overview, as shelves --------------------------------------


AT_REST = f"""(node) => {ROOT}.querySelector(".skeleton, [aria-busy], .refreshing") ? null : node.getBoundingClientRect().top"""


def held(control) -> bool:
    """Presses a control that opens or closes something in the page: whether it stayed where it was on screen.

    It is pressed once the page is at rest: nothing is loading, and the control is where it was a moment ago,
    twice over. A page that is still drawing moves it too (a metric's chart arrives above its line of stops),
    and on a slow machine that came between the two readings and looked as if the press had moved it."""
    before, same = None, 0
    for _ in range(60):  # nine seconds at most, then it is pressed as it is
        control.scroll_into_view_if_needed()
        now = control.evaluate(AT_REST)
        same = same + 1 if now is not None and now == before else 0
        before = now
        if same == 2:
            break
        control.page.wait_for_timeout(150)
    if before is None:
        before = control.evaluate("(node) => node.getBoundingClientRect().top")
    control.click()
    return abs(control.evaluate("(node) => node.getBoundingClientRect().top") - before) <= 1


def hrefs(scope) -> list[str]:
    return scope.get_by_role("link").evaluate_all("(nodes) => nodes.map((node) => node.getAttribute('href'))")


def shelf_of(page, title: str):
    return page.locator(f".shelf[aria-label='{title}']")


def facts_of(page) -> list[list[str]]:
    """The strip of facts under a thing's description: its lines (what it is, where it is), each fact as "Caption: what it says"."""
    return page.evaluate(f"""() => [...{ROOT}.querySelectorAll(".thing-page .about .about-line")].map((line) => [...line.querySelectorAll(".about-cell")].map((cell) =>
      cell.querySelector("dt").textContent + ": " + cell.querySelector("dd").innerText.replace(/\\s+/g, " ").trim()))""")


def columns_of(page) -> dict[str, list[str]]:
    """Columns: each group's title, and its columns as they read."""
    return page.evaluate(f"""() => Object.fromEntries([...{ROOT}.querySelectorAll(".cols-card .cols-group")].map((group) => [
      group.querySelector(".cols-title").firstChild.textContent.trim(),
      [...group.querySelectorAll(".col-row")].map((row) => row.innerText.replace(/\\s+/g, " ").trim())]))""")


def test_a_metrics_page_says_the_way_back_to_raw_data_and_where_it_sits(site, opened):
    """In ml dev's own frame a metric's page gains two things: the way back to raw data under its calculation, and the line of stops under How it's doing."""
    page = opened.page
    page.goto(f"{site}/metrics/spend")
    back = page.locator(".calc-card .wayback")
    back.wait_for()
    # fct_marketing is made from two tables. The line follows the one with the shortest way to raw data (the first written, when
    # they tie), says it is one way of several, and the "+1" beside the table it followed opens the other as a link
    assert back.locator(".wayback-label").inner_text() == "One way back to raw data"
    assert hrefs(back) == ["/metrics/spend", "/models/fct_marketing", "/models/dim_brands", "/models/sample_brands"]
    fork = back.get_by_role("button", name="1 more upstream of fct_marketing: show it")
    assert fork.inner_text() == "+1" and back.locator(".wayback-fork").count() == 1
    assert held(fork) and fork.get_attribute("aria-expanded") == "true"
    others = page.get_by_role("dialog", name="1 more upstream of fct_marketing")
    assert hrefs(others) == ["/models/dim_channels"]
    page.keyboard.press("Escape")
    assert others.count() == 0 and fork.get_attribute("aria-expanded") == "false"
    # the line of stops: what is behind it and what is built on it, each a count that opens its list in place
    flow = page.get_by_role("region", name="Where it sits, from raw data to dashboards")
    assert [squash(text) for text in flow.locator(".stop").all_inner_texts()] == ["2 Raw data", "3 Tables", "$ Spend Metric", "1 Metric", "3 Dashboards"]
    assert flow.locator(".stop.is-here").get_attribute("aria-current") == "true"
    assert page.evaluate(f"""() => {{
      const at = (selector) => {ROOT}.querySelector(selector);
      const before = (a, b) => Boolean(a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING);
      return before(at(".doing-card"), at(".metric-flow")) && before(at(".metric-flow"), at(".more-card"));
    }}""")  # under How it's doing, above the folded rows
    stop = flow.get_by_role("button", name="1 metric downstream", exact=True)
    assert held(stop) and stop.get_attribute("aria-expanded") == "true"
    panel = page.get_by_role("region", name="1 metric downstream of Spend")
    assert hrefs(panel) == ["/metrics/cpa"] and squash(panel.locator(".thing-row").inner_text()).endswith("1 step on")
    assert held(stop) and stop.get_attribute("aria-expanded") == "false" and panel.count() == 0
    # the folded row says where it is defined: its table once, as a link; nothing leads to another picture of it
    fold = page.locator(".more-card .fold[data-fold=developers]")
    assert fold.locator(".fold-title").inner_text() == "Where it's defined"
    fold.locator(".fold-head").click()
    assert fold.locator(".fold-body").get_by_role("link", name="fct_marketing", exact=True).get_attribute("href") == "/models/fct_marketing"
    assert fold.locator(".fold-body").get_by_role("link", name=re.compile("built from")).count() == 0 and page.locator(".more-card .rel-joins").count() == 0
    if opened.phone:
        assert page.evaluate(SHORT) == []
    # a long way back folds its middle to a count, which opens the steps it stands for: the line itself stays as it is
    page.goto(f"{site}/metrics/predicted_gross_adds")
    back = page.locator(".calc-card .wayback")
    back.wait_for()
    shown = ["/metrics/predicted_gross_adds", "/models/fct_predicted_gross_adds", "/relationships?focus=forecast.predicted_gross_adds", "/models/dim_brands", "/models/sample_brands"]
    assert hrefs(back) == shown
    gap = back.get_by_role("button", name="2 more steps on the way: show them")
    assert gap.inner_text() == "2 more" and held(gap) and gap.get_attribute("aria-expanded") == "true"
    steps = page.get_by_role("dialog", name="2 more steps between predicted_gross_adds and dim_brands")
    assert hrefs(steps) == ["/metrics/gross_adds", "/models/fct_marketing"] and hrefs(back) == shown
    page.keyboard.press("Escape")
    assert steps.count() == 0 and gap.get_attribute("aria-expanded") == "false"
    # with one input at every step there is no fork, and the line is the way back
    graph = api(site, "/lineage")
    inputs: dict[str, list[str]] = {}
    for source, made in graph["edges"]:
        inputs.setdefault(made, []).append(source)

    def one_way(at: str) -> bool:
        while inputs.get(at):
            if len(inputs[at]) > 1:
                return False
            at = inputs[at][0]
        return True
    plain = next(node["name"] for node in graph["nodes"] if node["kind"] == "metric" and one_way(node["id"]))
    page.goto(f"{site}/metrics/{plain}")
    back.wait_for()
    assert back.locator(".wayback-label").inner_text() == "Back to raw data" and back.locator(".wayback-fork").count() == 0
    assert opened.fits() and opened.errors == []


def test_a_tables_page_says_where_it_sits_how_it_is_made_and_what_is_built_on_it(site, opened):
    page = opened.page
    page.goto(f"{site}/models/dim_brands")
    flow = page.get_by_role("region", name="Where it sits, from raw data to dashboards")
    flow.wait_for()
    assert page.title() == "dim_brands · Tables · Developers"
    crumbs = page.get_by_role("navigation", name="Breadcrumb")
    assert squash(crumbs.inner_text()) == "Developers Tables Dimensions" and hrefs(crumbs) == ["/relationships", "/models", "/models?role=dimension"]
    assert squash(page.locator("h1").inner_text()) == "dim_brands Dimension"
    # the project says nothing of it: the page says that, and then what a dimension is. It never makes a description up
    assert page.locator(".thing-what").inner_text() == "No description yet · What you group by: one row for each customer, product or day"
    assert facts_of(page) == [["Type: Table", "Rows: About 5"], ["In the warehouse: warehouse.main.dim_brands", "Described in: metrics.yml"]]
    assert page.locator(".thing-head .file").inner_text() == "pipeline/models/dim_brands.sql"  # its file, over its name
    # the line of stops, with this table on it; a stop opens its list where it is, nearest first
    assert [squash(text) for text in flow.locator(".stop").all_inner_texts()] == ["1 Raw data", "dim_brands Dimension", "5 Tables", "1 Model", "8 Metrics", "4 Dashboards"]
    # the first stop is raw tables and seeds alike, so it is "Raw data" and says which it holds: here a seed
    raw = flow.get_by_role("button", name="Raw data: 1 seed upstream", exact=True)
    assert held(raw) and hrefs(page.get_by_role("region", name="Raw data: 1 seed upstream of dim_brands")) == ["/models/sample_brands"]
    assert page.get_by_role("region", name="Raw data: 1 seed upstream of dim_brands").get_by_role("heading").inner_text() == "Raw data: 1 seed upstream of dim_brands"
    assert held(raw) and raw.get_attribute("aria-expanded") == "false"
    stop = flow.get_by_role("button", name="8 metrics downstream", exact=True)
    assert held(stop)
    panel = page.get_by_role("region", name="8 metrics downstream of dim_brands")
    assert panel.locator(".thing-row").count() == 8 and "CPA" in panel.inner_text()
    assert held(stop) and panel.count() == 0
    # how it is made, in a line, and the way back to the raw data under it
    made = page.get_by_role("region", name="How it's made")
    assert squash(made.locator(".made-line").inner_text()) == "dim_brands = Seed: sample_brands"
    assert hrefs(made.locator(".wayback")) == ["/models/dim_brands", "/models/sample_brands"]
    made.get_by_role("button", name="The SQL that makes dim_brands").click()
    made.locator(".calc-sql-code").wait_for()
    assert "select" in made.locator(".calc-sql-code").inner_text().lower()
    # the shelves: the tables whose numbers it groups (joins, never drawn as a picture), what is built from it, where it shows
    assert page.locator(".thing-page .shelf").evaluate_all("(nodes) => nodes.map((node) => node.getAttribute('aria-label'))") == ["Groups the numbers of", "Downstream models", "Shown on"]
    groups = shelf_of(page, "Groups the numbers of")
    assert groups.locator(".shelf-count").inner_text() == "4 tables that join it"
    assert hrefs(groups) == ["/models/fct_marketing", "/models/fct_predicted_gross_adds", "/models/fct_site_visits", "/models/fct_spend_fx"]
    assert groups.locator("a.scard[href='/models/fct_predicted_gross_adds'] .forecast-tag").inner_text() == "Predicted"  # the pill of everything predicted
    assert groups.locator(".forecast-tag").count() == 1
    assert hrefs(shelf_of(page, "Downstream models")) == ["/models/fct_marketing", "/models/fct_site_visits"]
    assert shelf_of(page, "Downstream models").locator(".shelf-count").inner_text() == "2 built straight from it"  # the line's stop counts all 5 that are built on it
    assert page.get_by_role("heading", name="Built from it").count() == 0
    assert sorted(hrefs(shelf_of(page, "Shown on"))) == ["/dashboards/channels", "/dashboards/currencies", "/dashboards/growth", "/dashboards/today"]  # a card opens the dashboard
    # its columns by what they are for
    # the card is "Columns", with how many beside its title; few enough that there is no box to find one in
    card = page.get_by_role("region", name="Columns")
    assert squash(card.locator(".card-head").inner_text()) == "Columns 2" and card.get_by_role("searchbox").count() == 0
    assert card.locator(".card-titles").evaluate("(node) => { const [title, count] = node.children; return count.getBoundingClientRect().left - title.getBoundingClientRect().right; }") == 10
    assert columns_of(page) == {"Key": ["brand_name varchar Group by Brand"], "Other columns": ["brand_id integer"]}  # a column's type, right after its name
    # the joins column to column are a folded row away, with the way to change them
    more = page.get_by_role("region", name="More about dim_brands")
    assert more.locator(".fold-title").all_inner_texts() == ["Joins", "Semantic model"]
    joins = more.get_by_role("button", name=re.compile("^Joins"))
    assert held(joins)
    body = page.get_by_role("region", name="Joins", exact=True)
    rows = [squash(text) for text in body.locator(".thing-row").all_inner_texts()]  # a phone keeps the two columns, on a line under the name
    assert len(rows) == 4 and rows[0] == "Fact: fct_marketing brand_name → brand_name here many to one" and any("brand → brand_name here" in row for row in rows)
    assert body.get_by_role("link", name="Edit links").get_attribute("href") == "/relationships?edit=1&table=dim_brands"
    assert page.get_by_role("button", name="Link two tables").count() == 0 and page.get_by_role("heading", name="For developers").count() == 0
    assert opened.fits()
    if opened.phone:
        assert page.evaluate(SHORT) == []

    # a fact: what is counted from it, and the tables it can be grouped by, each with the column that does it
    page.goto(f"{site}/models/fct_spend_fx")
    page.get_by_role("region", name="Where it sits, from raw data to dashboards").wait_for()
    assert squash(page.locator("h1").inner_text()) == "fct_spend_fx Fact"
    assert hrefs(shelf_of(page, "Metrics")) == ["/metrics/spend_converted"] and shelf_of(page, "Counted from it").count() == 0
    assert shelf_of(page, "Metrics").locator(".shelf-count").inner_text() == "1 defined on this table" and shelf_of(page, "Metrics").locator(".scard-kind").inner_text() == "Simple"
    by = shelf_of(page, "Group by")
    assert by.locator(".shelf-count").inner_text() == "3 tables it joins, so its numbers can be grouped by them"
    assert [squash(text) for text in by.locator(".scard-foot").all_inner_texts()] == ["by brand_name", "by channel_name", "by currency"]
    assert hrefs(by) == ["/models/dim_brands", "/models/dim_channels", "/models/dim_currencies"]
    columns = columns_of(page)
    assert list(columns) == ["Key", "Links to other tables", "Dates", "Other columns"]  # no group for what metrics count: a column's metrics are on its row
    assert columns["Links to other tables"] == ["brand_name varchar Links to Dimension: dim_brands", "channel_name varchar Links to Dimension: dim_channels", "currency varchar Links to Dimension: dim_currencies"]
    assert columns["Other columns"] == ["spend_converted double Counted by $ Metric: Spend in the chosen currency"]
    # a seed has nothing to set up, and says so nowhere; a raw table and a forecast have a page too
    page.goto(f"{site}/models/sample_brands")
    page.get_by_role("region", name="Where it sits, from raw data to dashboards").wait_for()
    assert squash(page.locator("h1").inner_text()) == "sample_brands Seed" and page.locator(".thing-what .kind-hint").inner_text() == "A CSV file kept in the project and loaded as a table"
    assert squash(page.get_by_role("region", name="How it's made").locator(".made-line").inner_text()) == "sample_brands is a CSV file kept in the project"
    assert page.get_by_role("link", name="Set it up").count() == 0 and page.get_by_role("link", name="Edit links").count() == 0
    assert opened.fits() and opened.errors == []


def test_lineage_opens_on_the_line_of_stops_and_its_shelves(site, opened):
    page = opened.page
    page.goto(f"{site}/relationships")
    flow = page.get_by_role("region", name="How the data flows")
    flow.wait_for()
    graph = api(site, "/lineage")
    assert page.title() == "Overview · Developers" and page.locator("h1").inner_text() == "Developers"
    # the whole project as one line of stops, each a count and the way to its list
    assert [squash(text) for text in flow.locator(".stop").all_inner_texts()] == [
        "4 Raw data 1 raw table · 3 seeds", "12 Tables 5 facts · 4 dimensions · 3 other", "1 Model Forecasts of metrics", "9 Metrics 4 bookmarked",
        "4 Dashboards Where the numbers are shown"]
    assert hrefs(flow) == ["/models?role=raw", "/models?role=tables", "/models?role=predicted", "/metrics?set=all"]
    # shelves of places to start, never a wall: a shelf holds twelve at most, and the rest is one press away
    shelves = page.locator(".lin-page .shelf")
    assert shelves.evaluate_all("(nodes) => nodes.map((node) => node.getAttribute('aria-label'))") == ["Dashboards", "Bookmarked metrics", "Core tables", "Raw data", "Areas"]
    assert all(count <= 13 for count in shelves.evaluate_all("(nodes) => nodes.map((node) => node.querySelectorAll('.scard').length)"))
    assert sorted(hrefs(shelf_of(page, "Dashboards"))) == ["/dashboards/channels", "/dashboards/currencies", "/dashboards/growth", "/dashboards/today"]
    bookmarked = sorted(f"/metrics/{node['name']}" for node in graph["nodes"] if node["kind"] == "metric" and node.get("featured"))
    assert sorted(hrefs(shelf_of(page, "Bookmarked metrics"))) == bookmarked and len(bookmarked) == 4
    assert shelf_of(page, "Bookmarked metrics").locator("a.scard[href='/metrics/predicted_gross_adds'] .forecast-tag").inner_text() == "Predicted"
    kinds = {card.get_attribute("href"): squash(card.locator(".scard-kind").inner_text()) for card in shelf_of(page, "Bookmarked metrics").locator("a.scard").all()}
    assert kinds["/metrics/cpa"] == "Ratio" and kinds["/metrics/gross_adds"] == "Simple" and "Metric" not in kinds.values()  # a metric's type, in dbt's words
    # an area is a category of metrics or a folder of tables; each card says what it holds
    assert [squash(text) for text in shelf_of(page, "Areas").locator(".scard").all_inner_texts()] == ["Marketing 4 metrics", "Growth 3 metrics"]
    assert hrefs(shelf_of(page, "Areas")) == ["/metrics?category=Marketing", "/metrics?category=Growth"]
    core = shelf_of(page, "Core tables")
    # a table is summed up by the same two numbers wherever it is: the metrics defined on it, and the tables built straight from it
    assert hrefs(core)[0] == "/models/fct_marketing" and squash(core.locator(".scard").first.inner_text()) == "Fact fct_marketing No description yet 5 metrics 2 tables"
    assert core.locator(".scard-numbers").first.get_attribute("title") == "5 metrics are defined on it, 2 tables are built straight from it"
    # See all opens the shelf where it is: its title stays put, and Show fewer folds it again
    see = core.locator(".shelf-see")
    assert see.get_attribute("aria-label") == "See all 12: Core tables"
    assert held(see) and see.get_attribute("aria-expanded") == "true" and see.get_attribute("aria-label") == "Show fewer: Core tables"
    assert "is-all" in core.get_attribute("class").split() and core.locator("a.scard").count() == 12
    assert held(see) and see.get_attribute("aria-expanded") == "false" and squash(see.inner_text()) == "See all 12"
    # raw data by where it comes in: a place opens its tables under the shelf
    raw = shelf_of(page, "Raw data")
    assert [squash(text) for text in raw.locator(".scard").all_inner_texts()] == ["CSV files Seeds currencies, sample_brands, sample_channels 3 tables", "Raw data exchange_rates rates 1 table"]
    seeds = raw.get_by_role("button", name=re.compile("Seeds"))
    assert held(seeds) and seeds.get_attribute("aria-expanded") == "true"
    assert sorted(hrefs(page.get_by_role("region", name="Seeds: 3 tables"))) == ["/models/currencies", "/models/sample_brands", "/models/sample_channels"]
    other = raw.get_by_role("button", name=re.compile("exchange_rates"))
    assert held(other) and seeds.get_attribute("aria-expanded") == "false"
    assert hrefs(page.get_by_role("region", name="exchange_rates: 1 table")) == ["/relationships?focus=source.exchange_rates.rates"]
    assert held(other) and raw.get_by_role("region").count() == 0
    # changing links is one quiet link away, never on this page
    assert page.get_by_role("button", name="Link two tables").count() == 0
    assert page.get_by_role("link", name="Edit links").get_attribute("href") == "/relationships?edit=1"
    assert opened.fits()
    if opened.phone:
        assert page.evaluate(SHORT) == []
    # a stop is the way to its list
    flow.get_by_role("link", name=re.compile("Model")).click()
    page.wait_for_function("() => location.pathname + location.search === '/models?role=predicted'")
    page.locator(".tlist-row").first.wait_for()
    # the list a stop opens is headed by the stop's own name and number: Tables are facts, dimensions and other tables
    # together, and Raw data is raw tables and seeds together
    for role, name, count, says, kinds in (("tables", "Tables", 12, "Facts, dimensions and other tables", ["Facts", "Dimensions", "Other tables"]),
                                           ("raw", "Raw data", 4, "Raw tables and seeds", ["Seeds", "Raw tables"])):
        page.goto(f"{site}/relationships")
        flow.wait_for()
        stop = flow.locator(f"a.stop[href='/models?role={role}']")
        assert squash(stop.inner_text()).startswith(f"{count} {name}")
        stop.click()
        page.wait_for_function(f"() => location.pathname + location.search === '/models?role={role}'")
        page.locator(".tlist-row").first.wait_for()
        assert squash(page.locator(".tlist-now-title").inner_text()) == f"{name} {count}" and page.locator(".tlist-now-says").inner_text() == says
        assert page.locator(".tlist-row[data-name]").count() == count
        assert page.locator(".tlist-rows").evaluate_all("(nodes) => nodes.map((node) => node.getAttribute('aria-label'))") == kinds
        assert page.title() == "Tables · Developers" and opened.fits()
    assert opened.errors == []


def test_a_thing_in_focus_on_lineage_is_that_things_own_page(site, opened):
    """Links from before the shelves (?focus=, ?table=) open the thing's page; what has no page elsewhere is drawn on Overview."""
    page = opened.page
    for old, own in (("focus=metric.cpa", "/metrics/cpa"), ("table=dim_brands", "/models/dim_brands"), ("focus=seed.sample_brands", "/models/sample_brands"),
                     ("focus=dashboard.growth", "/dashboards/growth")):
        page.goto(f"{site}/relationships?{old}")
        page.wait_for_function(f"() => location.pathname + location.search === '{own}'")
    # a forecast: Developers › Tables › Models, with the Predicted pill, the metric it reads and the table it writes
    page.goto(f"{site}/relationships?focus=forecast.predicted_gross_adds")
    flow = page.get_by_role("region", name="Where it sits, from raw data to dashboards")
    flow.wait_for()
    assert location(page) == "/relationships?focus=forecast.predicted_gross_adds" and page.title() == "predicted_gross_adds · Tables · Developers"
    assert squash(page.get_by_role("navigation", name="Breadcrumb").inner_text()) == "Developers Tables Models"
    assert squash(page.locator("h1").inner_text()) == "predicted_gross_adds Model Predicted"
    # its page knows which kind of model it is: a forecast here, a prediction written in Python on that one's page
    assert page.locator(".thing-what").inner_text() == "No description yet · A forecast" and page.locator("h1 .kind-pill").get_attribute("title") == "A forecast"
    assert squash(page.get_by_role("region", name="How it's made").locator(".made-line").inner_text()) == "predicted_gross_adds = # Metric: Gross adds"
    assert hrefs(shelf_of(page, "Downstream models")) == ["/models/fct_predicted_gross_adds"]
    # a raw table: where it comes from, and what is built on it
    page.goto(f"{site}/relationships?focus=source.exchange_rates.rates")
    page.get_by_role("region", name="Where it sits, from raw data to dashboards").wait_for()
    assert squash(page.locator("h1").inner_text()) == "exchange_rates.rates Raw data"
    assert squash(page.get_by_role("navigation", name="Breadcrumb").inner_text()) == "Developers Tables Raw tables"
    assert page.title() == "exchange_rates.rates · Tables · Developers"  # the tab says what the crumbs say
    assert hrefs(shelf_of(page, "Downstream models")) == ["/models/fct_exchange_rates"]
    assert squash(page.get_by_role("region", name="Columns").inner_text()) == "Columns Raw data comes in as it is: its columns aren't described in the project."
    assert opened.fits()
    if opened.phone:
        assert page.evaluate(SHORT) == []
    # a name that isn't in the project opens Overview itself, and says so over it
    page.goto(f"{site}/relationships?focus=model.no_such_table")
    page.get_by_role("region", name="How the data flows").wait_for()
    missing = page.locator(".lin-missing")
    assert squash(missing.inner_text()) == "Nothing in the project is named no_such_table. Show the overview"
    missing.get_by_role("link", name="Show the overview").click()
    page.wait_for_function("() => location.pathname + location.search === '/relationships'")
    page.locator(".lin-missing").wait_for(state="detached")
    page.goto(f"{site}/relationships?table=no_such_table")
    page.get_by_role("region", name="How the data flows").wait_for()
    assert "no_such_table" in page.locator(".lin-missing").inner_text()
    assert opened.errors == []


def test_lineage_finds_anything_by_keyboard_and_a_long_shelf_opens_in_place(site, opened):
    page = opened.page

    def many(route):  # a dimension thirty more tables join to; half of them are built from it too
        response = route.fetch()
        body = response.json()
        like = next(node for node in body["nodes"] if node["id"] == "model.fct_marketing")
        link = next(each for each in body["links"] if each["from"] == "model.fct_marketing" and each["to"] == "model.dim_brands")
        for n in range(30):
            body["nodes"].append({**like, "id": f"model.fct_more_{n:02d}", "name": f"fct_more_{n:02d}", "label": f"fct_more_{n:02d}"})
            body["links"].append({**link, "from": f"model.fct_more_{n:02d}"})
            if n < 15:
                body["edges"].append(["model.dim_brands", f"model.fct_more_{n:02d}"])
        route.fulfill(response=response, json=body)
    page.route("**/api/lineage", many)
    page.goto(f"{site}/relationships")
    page.get_by_role("region", name="How the data flows").wait_for()

    def matching(text: str) -> int:  # how many things of the project have the text in their name, as the page was given them
        return page.evaluate("""async (text) => (await (await fetch("/api/lineage")).json()).nodes
          .filter((node) => `${node.name} ${node.label || ""}`.toLowerCase().includes(text)).length""", text)
    # `/` focuses the box; typing lists matches with their kind; the arrows move, Enter opens the thing's page
    page.keyboard.press("/")
    box = page.get_by_role("combobox", name="Find a table, metric or dashboard")
    assert box.evaluate("(node) => node === node.getRootNode().activeElement")
    page.keyboard.type("dim brands")
    rows = page.get_by_role("listbox", name="Matches").get_by_role("option")
    assert squash(rows.first.inner_text()) == "dim_brands Dimension" and rows.first.get_attribute("aria-selected") == "true"
    assert box.get_attribute("aria-expanded") == "true" and box.get_attribute("aria-activedescendant") == rows.first.get_attribute("id")
    page.keyboard.press("Escape")
    assert box.get_attribute("aria-expanded") == "false" and box.input_value() == ""
    page.keyboard.type("cpa")
    page.keyboard.press("ArrowDown")
    page.keyboard.press("ArrowUp")
    assert squash(rows.first.inner_text()) == "$ CPA Metric · Marketing" and rows.first.get_attribute("aria-selected") == "true"
    # a match is a real link, so it opens in a new tab like any other
    assert rows.first.get_by_role("link").get_attribute("href") == "/metrics/cpa"
    page.keyboard.press("Enter")
    page.wait_for_function("() => location.pathname === '/metrics/cpa'")
    page.locator(".more-card").wait_for()  # Overview stays until the metric's page has drawn
    page.go_back()
    page.get_by_role("region", name="How the data flows").wait_for()
    assert box.input_value() == "cpa"  # Back returns to what was typed
    # with more matches than fit, the list says how many there are
    box.fill("a")
    assert page.get_by_role("listbox", name="Matches").locator(".lin-found-more").inner_text() == f"12 of {matching('a')}: keep typing" and rows.count() == 12
    # nothing by that name says so; `/` takes what is typed next in place of what was there
    box.fill("cpa")
    page.keyboard.press("Escape")
    box.evaluate("(node) => node.blur()")
    page.keyboard.press("/")
    page.keyboard.type("zzzz")
    assert page.get_by_role("listbox", name="Matches").inner_text().strip() == 'Nothing is called "zzzz".'
    page.keyboard.press("Escape")
    # 34 tables join to it: the shelf holds twelve, and See all opens every one where it is, with a box to narrow them
    page.goto(f"{site}/models/dim_brands")
    groups = shelf_of(page, "Groups the numbers of")
    groups.wait_for()
    assert groups.locator(".shelf-count").inner_text() == "34 tables that join it" and groups.locator("a.scard").count() == 12
    assert groups.get_by_role("button", name="See all 34", exact=True).count() == 1  # the card at the row's end
    see = groups.locator(".shelf-see")
    assert see.get_attribute("aria-label") == "See all 34: Groups the numbers of"
    assert held(see) and groups.locator("a.scard").count() == 34
    narrow = groups.get_by_role("searchbox", name="Find in these 34")
    narrow.fill("more 07")
    assert hrefs(groups) == ["/models/fct_more_07"]
    narrow.fill("zzzz")
    assert groups.locator(".shelf-none").inner_text() == 'Nothing here matches "zzzz".'
    assert held(see) and groups.locator("a.scard").count() == 12 and narrow.is_hidden()
    # a long list behind a stop starts with eight, and can be searched or shown whole
    stop = page.get_by_role("region", name="Where it sits, from raw data to dashboards").get_by_role("button", name="20 tables downstream", exact=True)
    assert held(stop)
    panel = page.get_by_role("region", name="20 tables downstream of dim_brands")
    assert panel.locator(".thing-row").count() == 8
    panel.get_by_role("searchbox", name="Find in these 20").fill("more 1")
    assert panel.locator(".thing-row").count() == 5  # fct_more_10 to 14
    panel.get_by_role("searchbox", name="Find in these 20").fill("")
    panel.get_by_role("button", name="Show all 20").click()
    assert panel.locator(".thing-row").count() == 20
    # what a change reaches has no fold of its own: the line of stops says what is built on it, and the shelf what joins it
    more = page.get_by_role("region", name="More about dim_brands")
    assert more.locator(".fold-title").all_inner_texts() == ["Joins", "Semantic model"] and more.get_by_role("button", name=re.compile("change reaches")).count() == 0
    assert opened.fits() and opened.errors == []


# ---- the place a page is left at, and what is said honestly -------------------------------------


def test_back_returns_to_the_place_that_was_left_with_the_same_things_open(site, opened):
    """Back returns to a page as it was left: as far down, and on Overview, a table's page and the Tables list with the same
    shelves, lists, rows and folds open. That is kept with the history entry: the address says nothing of it."""
    page = opened.page
    page.set_viewport_size({"width": opened.width, "height": 560})  # short enough that every page here scrolls
    top = lambda: page.evaluate("Math.round(document.scrollingElement.scrollTop)")  # noqa: E731

    def leave_by(link) -> int:
        """Follows a link that is on screen: how far down the page was when it was left."""
        link.scroll_into_view_if_needed()
        page.wait_for_timeout(300)  # a place is noted a moment after the scrolling stops
        was, to = top(), link.get_attribute("href")
        link.click()
        page.wait_for_function("(to) => location.pathname + location.search === to", arg=to)
        page.wait_for_timeout(300)
        return was

    def back(was: int, path: str) -> None:
        page.go_back()
        page.wait_for_function("(path) => location.pathname + location.search === path", arg=path)
        page.wait_for_function("(was) => Math.abs(document.scrollingElement.scrollTop - was) <= 2", arg=was)

    # Overview: a shelf shown whole, and a place of raw data with its tables listed
    page.goto(f"{site}/relationships")
    core = shelf_of(page, "Core tables")
    core.wait_for()
    core.locator(".shelf-see").click()
    seeds = shelf_of(page, "Raw data").get_by_role("button", name=re.compile("Seeds"))
    seeds.click()
    was = leave_by(page.get_by_role("region", name="Seeds: 3 tables").get_by_role("link").first)
    assert was > 0
    back(was, "/relationships")
    assert core.locator(".shelf-see").get_attribute("aria-expanded") == "true" and core.locator("a.scard").count() == 12
    assert seeds.get_attribute("aria-expanded") == "true" and page.get_by_role("region", name="Seeds: 3 tables").get_by_role("link").count() == 3
    assert page.evaluate("Object.keys(history.state.ml).sort()") == ["open", "top"]  # with the entry, not in the address

    # a table's page: a stop's list, the SQL, a column's row and a folded row, all as they were left
    page.goto(f"{site}/models/fct_marketing")
    flow = page.get_by_role("region", name="Where it sits, from raw data to dashboards")
    flow.wait_for()
    stop = flow.locator("button.stop").last
    stop.click()
    sql = page.get_by_role("button", name="The SQL that makes fct_marketing")
    sql.click()
    page.locator(".made-card .calc-sql-code").wait_for()
    column = page.locator(".cols-card button.col-name[title=channel_name]")
    column.click()
    joins = page.get_by_role("region", name="More about fct_marketing").get_by_role("button", name=re.compile("^Joins"))
    joins.click()
    was = leave_by(page.get_by_role("region", name="Joins", exact=True).get_by_role("link", name=re.compile("dim_channels")))
    assert was > 0
    back(was, "/models/fct_marketing")
    assert stop.get_attribute("aria-expanded") == "true" and flow.locator(".strip-panel").is_visible()
    page.locator(".made-card .calc-sql-code").wait_for()  # the SQL is read again: the page is in its place at once, the SQL a moment later
    assert sql.get_attribute("aria-expanded") == "true" and abs(top() - was) <= 2
    assert column.get_attribute("aria-expanded") == "true" and page.get_by_role("group", name="About the column channel_name").is_visible()
    assert joins.get_attribute("aria-expanded") == "true" and page.get_by_role("region", name="Joins", exact=True).is_visible()
    # a link starts a page at its top, with nothing open: only Back and Forward return to a place
    page.get_by_role("region", name="Joins", exact=True).get_by_role("link", name=re.compile("dim_channels")).click()
    page.wait_for_function("() => location.pathname === '/models/dim_channels'")
    page.locator("h1", has_text="dim_channels").wait_for()  # the page before it stays until this one has drawn
    page.get_by_role("link", name=re.compile("fct_marketing")).first.click()
    page.wait_for_function("() => location.pathname === '/models/fct_marketing'")
    page.locator("h1", has_text="fct_marketing").wait_for()
    assert top() == 0 and sql.get_attribute("aria-expanded") == "false" and column.get_attribute("aria-expanded") == "false"

    # the Tables list: as far down, and a folder the reader closed in the Folder menu stays closed
    page.goto(f"{site}/models")
    page.locator(".tlist-row").first.wait_for()
    twist = page.locator(".folder-pop button.folder-twist[data-value='twist pipeline']")
    if page.locator(".rail").is_visible():
        page.locator(".folder-pick").click()
        twist.click()
        assert twist.get_attribute("aria-expanded") == "false"
        page.keyboard.press("Escape")
    was = leave_by(page.locator(".tlist-row[data-name=sample_channels] a.tlist-link"))
    assert was > 0
    back(was, "/models")
    if page.locator(".rail").is_visible():
        page.locator(".folder-pick").click()
        assert twist.get_attribute("aria-expanded") == "false"
    # the Metrics list, and every other page of the app: as far down
    page.goto(f"{site}/metrics")
    page.locator(".mrow").first.wait_for()
    was = leave_by(page.locator(".mrow").last.get_by_role("link").first)
    assert was > 0
    back(was, "/metrics")
    assert opened.errors == []


def test_back_ends_where_it_was_left_however_late_an_answer_comes(site, opened):
    """Back to a table's page whose SQL was open reads the SQL again, and that answer may come late. Until it is in the
    page is not as tall as it was, so it is lent the room. Whatever moves the page meanwhile (the room given back, a
    browser keeping a row in view), it ends where the reader left it once the SQL is in; a reader who has moved it
    with their own hand keeps the place they went to."""
    page = opened.page
    top = lambda: page.evaluate("Math.round(document.scrollingElement.scrollTop)")  # noqa: E731
    tall = lambda: page.evaluate("document.documentElement.scrollHeight")  # noqa: E731
    waiting: list = []
    late = {"on": False}
    page.route("**/api/models/fct_marketing/sql", lambda route: waiting.append(route) if late["on"] else route.continue_())

    def leave_from_the_end() -> tuple[int, int]:
        """Opens the SQL, goes to the page's end, follows a link and presses Back with the SQL's answer held back:
        (how far down the page was, how tall)."""
        late["on"] = False
        page.goto("about:blank")  # a new visit: loading the address it is on would be a reload, which returns to its place too
        page.goto(f"{site}/models/fct_marketing")
        page.get_by_role("button", name="The SQL that makes fct_marketing").click()
        page.locator(".made-card .calc-sql-code").wait_for()
        page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
        page.wait_for_timeout(300)  # a place is noted a moment after the scrolling stops
        was, height = top(), tall()
        assert was > 700
        page.locator(".cols-card a[href='/models/dim_channels']").first.evaluate("(link) => link.click()")  # pressed where it is: the page does not move first
        page.wait_for_function("() => location.pathname === '/models/dim_channels'")
        page.get_by_role("region", name="Where it sits, from raw data to dashboards").wait_for()
        late["on"] = True
        page.go_back()
        page.wait_for_function("() => location.pathname === '/models/fct_marketing'")
        page.locator(".made-card .calc-sql-note").wait_for()  # "Reading the SQL…": the answer is held back
        page.wait_for_function("(was) => Math.abs(document.scrollingElement.scrollTop - was) <= 2", arg=was)  # there already, on lent room
        assert len(waiting) == 1 and page.locator(".made-card .calc-sql-code").count() == 0
        return was, height

    # the page is moved meanwhile, and not by the reader: the room it was lent is given back, so it cannot stay there
    was, height = leave_from_the_end()
    page.evaluate("window.scrollTo(0, 0)")
    page.wait_for_function("() => document.scrollingElement.scrollTop === 0")
    waiting.pop().continue_()
    page.locator(".made-card .calc-sql-code").wait_for()
    page.wait_for_function("(was) => Math.abs(document.scrollingElement.scrollTop - was) <= 2", arg=was)
    assert abs(tall() - height) <= 2  # as tall as it was left, with nothing lent
    page.wait_for_timeout(300)
    assert abs(top() - was) <= 2  # and it stays

    # the reader moves it meanwhile with their own hand: the place is theirs, and is the one noted from then on
    was, height = leave_from_the_end()
    page.mouse.move(opened.width / 2, 300)
    page.mouse.wheel(0, -600)
    page.wait_for_function("(was) => document.scrollingElement.scrollTop < was - 300", arg=was)
    waiting.pop().continue_()
    page.locator(".made-card .calc-sql-code").wait_for()
    page.wait_for_timeout(300)
    theirs = top()
    assert theirs < was - 300  # not put back where it was left
    page.locator(".cols-card a[href='/models/dim_channels']").first.evaluate("(link) => link.click()")
    page.wait_for_function("() => location.pathname === '/models/dim_channels'")
    late["on"] = False
    page.go_back()
    page.wait_for_function("() => location.pathname === '/models/fct_marketing'")
    page.locator(".made-card .calc-sql-code").wait_for()
    page.wait_for_function("(theirs) => Math.abs(document.scrollingElement.scrollTop - theirs) <= 2", arg=theirs)


def test_a_place_of_raw_data_lists_its_tables_under_the_row_its_card_is_in(site, opened):
    """With the shelf shown whole, a place's tables open right under the row its card is in, not under every card."""
    page = opened.page

    def systems(route):  # thirty more systems of raw data, two tables each
        response = route.fetch()
        body = response.json()
        like = next(node for node in body["nodes"] if node["kind"] == "source")
        for n in range(30):
            for table in ("orders", "refunds"):
                name = f"shop_{n:02d}.{table}"
                body["nodes"].append({**like, "id": f"source.{name}", "name": name, "label": name, "relation": None})
        route.fulfill(response=response, json=body)
    page.route("**/api/lineage", systems)
    page.goto(f"{site}/relationships")
    raw = shelf_of(page, "Raw data")
    raw.wait_for()
    see = raw.locator(".shelf-see")
    assert see.get_attribute("aria-label") == "See all 32: Raw data"
    see.click()
    cards = raw.locator("button[data-place]")
    assert cards.count() == 32
    for place in ("shop_02", "shop_17"):
        pick = raw.locator(f"button[data-place='{place}']")
        assert held(pick) and pick.get_attribute("aria-expanded") == "true"
        listed = page.get_by_role("region", name=f"{place}: 2 tables")
        assert hrefs(listed) == [f"/relationships?focus=source.{place}.orders", f"/relationships?focus=source.{place}.refunds"]
        card, box = pick.bounding_box(), listed.bounding_box()
        tops = cards.evaluate_all("(nodes) => nodes.map((node) => { const box = node.getBoundingClientRect(); return [Math.round(box.top), Math.round(box.bottom)]; })")
        # under its own row, and above the next one: no row of cards is between a card and its tables
        assert 0 <= box["y"] - (card["y"] + card["height"]) <= 32
        assert all(bottom <= box["y"] + 1 or above >= box["y"] + box["height"] - 1 for above, bottom in tops)
        assert all(bottom <= box["y"] + 1 for above, bottom in tops if abs(above - card["y"]) <= 2)  # its row is whole, over the list
        assert raw.get_by_role("region").count() == 1  # one place open at a time
    assert held(raw.locator("button[data-place='shop_17']")) and raw.get_by_role("region").count() == 0
    assert opened.fits() and opened.errors == []


def test_names_in_the_sql_are_links_and_folding_it_back_keeps_the_button_in_place(site, opened):
    page = opened.page
    page.goto(f"{site}/models/fct_marketing")
    made = page.get_by_role("region", name="How it's made")
    made.wait_for()
    made.get_by_role("button", name="The SQL that makes fct_marketing").click()
    code = made.locator(".calc-sql-code")
    code.wait_for()
    # the names inside ref() are links to those tables' pages; the rest of the SQL is as it was written
    links = code.locator("a.sql-link")
    assert links.evaluate_all("(nodes) => nodes.map((node) => [node.textContent, node.getAttribute('href')])") == [["dim_brands", "/models/dim_brands"], ["dim_channels", "/models/dim_channels"]]
    written = api(site, "/models/fct_marketing/sql")["sql"].rstrip().split("\n")
    more = made.locator(".calc-sql-more")
    assert more.inner_text() == f"Show all {len(written)} lines"
    more.click()
    assert code.evaluate("(node) => node.textContent") == "\n".join(written) and more.inner_text() == "Show fewer lines"
    # folding it back makes the page much shorter: the button stays under the pointer
    assert held(more) and more.inner_text() == f"Show all {len(written)} lines" and more.get_attribute("aria-expanded") == "false"
    # the file under the SQL is the link it is at the top of the page
    assert made.locator(".calc-sql-foot .thing-file").inner_text() == "pipeline/models/fct_marketing.sql"
    if opened.phone:
        assert page.evaluate(SHORT) == []
    # two names on lines one under the other: each takes its own press
    assert links.evaluate_all("""(nodes) => nodes.map((node) => {
      node.scrollIntoView({ block: "center" });
      const box = node.getBoundingClientRect();
      const hit = node.getRootNode().elementFromPoint(box.left + box.width / 2, box.top + box.height / 2);
      return hit === node;
    })""") == [True, True]
    links.first.click()
    page.wait_for_function("() => location.pathname === '/models/dim_brands'")
    # a name inside source() leads to the raw table's page
    page.goto(f"{site}/models/fct_exchange_rates")
    made.wait_for()
    made.get_by_role("button", name="The SQL that makes fct_exchange_rates").click()
    code.wait_for()
    assert ["rates", "/relationships?focus=source.exchange_rates.rates"] in code.locator("a.sql-link").evaluate_all("(nodes) => nodes.map((node) => [node.textContent, node.getAttribute('href')])")
    # and the first stop of its line is "Raw data", for a raw table as for a seed: it says how many of each
    raw = page.get_by_role("region", name="Where it sits, from raw data to dashboards").locator("button.stop").first
    assert squash(raw.inner_text()) == "2 Raw data" and raw.get_attribute("aria-label") == "Raw data: 1 raw table and 1 seed upstream"
    raw.click()
    assert page.get_by_role("region", name="Raw data: 1 raw table and 1 seed upstream of fct_exchange_rates").get_by_role("link").count() == 2
    assert opened.fits() and opened.errors == []


WORDY = ("How many people signed up on the day. Counted from `signups.created_at`, in the brand's own time zone, and never from "
         "the day the first payment cleared, which can be several days later. Refunded sign-ups are still counted here.")


def test_a_columns_row_opens_where_it_is_and_a_long_group_folds_back(site, opened):
    """A column's row opens in place: all of its description, with code drawn as code, every table it links to and every metric
    that counts it. A group of many columns shows six, then all of them, then six again."""
    page = opened.page

    def wordy(route):
        response = route.fetch()
        body = response.json()
        for column in body["columns"]:
            if column["name"] == "gross_adds":
                column["description"] = WORDY
            if column["name"] == "ad_spend":
                column["description"] = "What was paid, in the brand's own money. The rates are in `dim_currencies`; `fct_marketing` holds a row a day."
        body["columns"] += [{"name": f"note_{n:02d}_payments_authorised_and_successful", "type": "VARCHAR", "description": None} for n in range(12)]
        route.fulfill(response=response, json=body)
    page.route("**/api/models/fct_marketing", wordy)
    page.goto(f"{site}/models/fct_marketing")
    card = page.get_by_role("region", name="Columns")
    card.wait_for()
    # many columns: how many is beside the title, and the box finds one by its name or by what is said of it
    find = card.get_by_role("searchbox", name="Find a column")
    assert squash(card.locator(".card-titles").inner_text()) == "Columns 20" and find.get_attribute("placeholder") == "Find a column"
    find.fill("paid, in the brand")
    assert card.locator(".col-name").all_inner_texts() == ["ad_spend"]
    find.fill("")
    row = card.locator(".col-row", has=page.locator(".col-name[title=gross_adds]"))
    name = row.locator("button.col-name")
    # closed, the row says the start of it on one line, with the code as code and no backticks
    assert name.get_attribute("aria-expanded") == "false" and row.locator(".col-says code").inner_text() == "signups.created_at"
    assert "`" not in row.locator(".col-says").inner_text()
    name.scroll_into_view_if_needed()
    top = row.bounding_box()["y"]
    assert held(name) and name.get_attribute("aria-expanded") == "true" and abs(row.bounding_box()["y"] - top) <= 1  # the row's top stays put
    about = page.get_by_role("group", name="About the column gross_adds")
    assert squash(about.locator(".col-open-says").inner_text()) == WORDY.replace("`", "")  # all of it
    assert about.locator(".col-open-says code").inner_text() == "signups.created_at"
    counted = about.locator(".col-open-row", has_text="Counted by")
    assert "/metrics/gross_adds" in hrefs(counted) and len(hrefs(counted)) == len(set(hrefs(counted))) >= 1  # every metric that counts it, each a link
    # a press on a link inside it follows the link; a press on the row closes it, where it is
    assert held(name) and name.get_attribute("aria-expanded") == "false" and about.count() == 0
    # a table named in a description is a link to its page (the page's own table is not): a name that is no link is a bug
    spend = card.locator(".col-row", has=page.locator(".col-name[title=ad_spend]"))
    assert spend.locator(".col-says code").all_inner_texts() == ["dim_currencies", "fct_marketing"]
    assert spend.locator(".col-says a.code-link").evaluate_all("(nodes) => nodes.map((node) => node.getAttribute('href'))") == ["/models/dim_currencies"]
    spend.locator("button.col-name").click()
    assert page.get_by_role("group", name="About the column ad_spend").get_by_role("link", name="dim_currencies").get_attribute("href") == "/models/dim_currencies"
    spend.locator("button.col-name").click()
    # a column with nothing said of it says so when opened, in the words every page uses
    blank = card.locator("button.col-name[title=fact_id]")
    blank.click()
    assert page.get_by_role("group", name="About the column fact_id").locator(".no-desc").inner_text() == "No description yet"
    blank.click()
    # a long name breaks at its underscores, never mid-word
    long = card.locator("button.col-name[title=note_00_payments_authorised_and_successful]")
    assert long.locator("wbr").count() == 5 and long.evaluate("(node) => getComputedStyle(node.firstElementChild).overflowWrap") == "break-word"
    # a group of many: six, then all, then six again with the button where it was pressed
    group = card.locator(".cols-group", has=page.locator(".cols-title", has_text="Other columns"))
    assert squash(group.locator(".cols-title").inner_text()).lower() == "other columns 16" and group.locator(".col-row").count() == 6  # the twelve added, the one nothing uses, and the three a metric counts
    every = group.locator("button.lin-more")
    assert every.inner_text() == "Show all 16" and every.get_attribute("aria-label") == "Show all 16: Other columns"
    every.click()
    assert group.locator(".col-row").count() == 16 and every.inner_text() == "Show fewer"
    assert held(every) and group.locator(".col-row").count() == 6 and every.inner_text() == "Show all 16"
    if opened.phone:
        assert page.evaluate(SHORT) == []
    assert opened.fits() and opened.errors == []


def test_a_stops_list_folds_back_and_its_box_finds_by_what_the_rows_say(site, opened):
    page = opened.page

    def many(route):  # a dimension twenty more tables are built from, one of them described
        response = route.fetch()
        body = response.json()
        like = next(node for node in body["nodes"] if node["id"] == "model.fct_marketing")
        for n in range(20):
            said = "Orders that were sent back" if n == 7 else ""
            body["nodes"].append({**like, "id": f"model.fct_more_{n:02d}", "name": f"fct_more_{n:02d}", "label": f"fct_more_{n:02d}", "description": said, "metrics": 0})
            body["edges"].append(["model.dim_brands", f"model.fct_more_{n:02d}"])
        route.fulfill(response=response, json=body)
    page.route("**/api/lineage", many)
    page.goto(f"{site}/models/dim_brands")
    flow = page.get_by_role("region", name="Where it sits, from raw data to dashboards")
    flow.wait_for()
    stop = flow.get_by_role("button", name="25 tables downstream", exact=True)
    assert held(stop)
    panel = page.get_by_role("region", name="25 tables downstream of dim_brands")
    assert panel.locator(".thing-row").count() == 8
    every = panel.locator("button.lin-more")
    assert every.inner_text() == "Show all 25"
    every.click()
    assert panel.locator(".thing-row").count() == 25 and every.inner_text() == "Show fewer"
    assert held(every) and panel.locator(".thing-row").count() == 8 and every.inner_text() == "Show all 25"
    # the box finds a row by its name, and by the description on the row
    find = panel.get_by_role("searchbox", name="Find in these 25")
    find.fill("sent back")
    assert hrefs(panel) == ["/models/fct_more_07"]
    find.fill("more 07")
    assert hrefs(panel) == ["/models/fct_more_07"]
    # Escape, with the focus in the list, closes it and gives the focus back to its stop (in the box it first empties the box)
    page.keyboard.press("Escape")
    assert find.input_value() == "" and panel.locator(".thing-row").count() == 8
    page.keyboard.press("Escape")
    assert panel.count() == 0 and stop.get_attribute("aria-expanded") == "false"
    assert stop.evaluate("(node) => node === node.getRootNode().activeElement")
    # a shelf's box finds a card by anything it prints: its kind as well as its name
    built_from = shelf_of(page, "Downstream models")
    built_from.locator(".shelf-see").click()
    narrow = built_from.get_by_role("searchbox")
    narrow.fill("sent back")
    assert hrefs(built_from) == ["/models/fct_more_07"]
    narrow.fill("fact")
    assert built_from.locator("a.scard").count() == 22  # every fact built from it, by the kind on its card
    assert opened.fits() and opened.errors == []


def test_a_table_with_no_metrics_joins_to_and_one_with_nothing_around_it_says_so(site, opened):
    page = opened.page

    def no_metrics(route):  # fct_spend_fx with no metric on it: it still joins three tables
        response = route.fetch()
        body = response.json()
        gone = {node["id"] for node in body["nodes"] if node["kind"] == "metric" and ["model.fct_spend_fx", node["id"]] in body["edges"]}
        body["nodes"] = [node for node in body["nodes"] if node["id"] not in gone]
        body["edges"] = [edge for edge in body["edges"] if edge[0] not in gone and edge[1] not in gone]
        for node in body["nodes"]:
            if node["id"] == "model.fct_spend_fx":
                node["metrics"] = 0
        route.fulfill(response=response, json=body)

    def none_defined(route):
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "metricsDefined": []})
    page.route("**/api/lineage", no_metrics)
    page.route("**/api/models/fct_spend_fx", none_defined)
    page.goto(f"{site}/models/fct_spend_fx")
    page.get_by_role("region", name="Where it sits, from raw data to dashboards").wait_for()
    # no numbers to group, so the shelf says only what it is
    assert shelf_of(page, "Group by").count() == 0 and shelf_of(page, "Metrics").count() == 0
    joins = shelf_of(page, "Joins to")
    assert joins.locator(".shelf-count").inner_text() == "3 tables" and hrefs(joins) == ["/models/dim_brands", "/models/dim_channels", "/models/dim_currencies"]
    page.unroute("**/api/lineage")
    page.unroute("**/api/models/fct_spend_fx")
    # one table: "it", not "them"
    page.goto(f"{site}/models/fct_exchange_rates")
    page.get_by_role("region", name="Where it sits, from raw data to dashboards").wait_for()
    assert shelf_of(page, "Group by").locator(".shelf-count").inner_text() == "1 table it joins, so its numbers can be grouped by it"
    assert shelf_of(page, "Downstream models").locator(".shelf-count").inner_text() == "1 built straight from it"
    # a table with nothing around it: where the line of stops would be, a sentence. It has SQL and reads no other table
    # of the project, and the page says that and still offers its SQL
    page.goto(f"{site}/models/metricflow_time_spine")
    page.locator(".thing-page .made-card").wait_for()
    assert page.locator(".strip-none").inner_text() == "Nothing is built from it and nothing joins it." and page.locator(".flowline").count() == 0
    made = page.get_by_role("region", name="How it's made")
    assert squash(made.locator(".made-line").inner_text()) == "metricflow_time_spine is made by its SQL alone: it reads no other table of the project"
    made.get_by_role("button", name="The SQL that makes metricflow_time_spine").click()
    made.locator(".calc-sql-code").wait_for()
    assert opened.fits() and opened.errors == []


def test_a_name_the_project_does_not_have_says_so_with_the_way_back(site, opened):
    page = opened.page
    page.goto(f"{site}/metrics/no_such_metric")
    lost = page.locator(".lost-card")
    lost.wait_for()
    assert lost.get_by_role("heading").inner_text() == "No metric named no_such_metric" and page.title() == "No metric named no_such_metric · Metrics"
    assert squash(lost.locator(".lost-says").inner_text()) == "The project has no metric of that name. It may have been renamed or removed."
    assert hrefs(lost) == ["/metrics"] and lost.get_by_role("link").inner_text() == "See all metrics"
    page.goto(f"{site}/metrics/spen")  # a slip of the hand: the closest name, as a link
    lost.wait_for()
    assert squash(lost.locator(".lost-says").inner_text()) == "Did you mean spend?" and hrefs(lost) == ["/metrics/spend", "/metrics"]
    lost.get_by_role("link", name="spend").click()
    page.wait_for_function("() => location.pathname === '/metrics/spend'")
    page.locator(".calc-card").wait_for()
    assert [error for error in opened.errors if "404" not in error] == [] and opened.fits()  # the browser logs the 404s itself


def test_a_new_copy_message_takes_the_place_of_the_last(site, opened):
    page = opened.page
    page.goto(f"{site}/models/fct_marketing")
    about = page.locator(".thing-page .about")
    about.wait_for()
    copy = about.get_by_role("button", name=re.compile("^Copy"))
    for _ in range(3):
        copy.first.click()
    page.locator(".toast", has_text="Name copied.").wait_for()
    assert page.locator(".toast").count() == 1  # pressed three times, said once
    assert opened.errors == []


# ---- read only, and proposing -------------------------------------------------------------------


def test_a_table_nothing_is_built_on_says_what_it_groups(site, opened):
    """A dimension other tables only join isn't the end of the line: its side of the line says what it groups, tied to it by a dashed line."""
    page = opened.page

    def only_joined(route):  # nothing is built from dim_channels any more; fct_marketing and fct_spend_fx still join it
        response = route.fetch()
        body = response.json()
        body["edges"] = [edge for edge in body["edges"] if edge[0] != "model.dim_channels"]
        route.fulfill(response=response, json=body)
    page.route("**/api/lineage", only_joined)
    page.goto(f"{site}/models/dim_channels")
    flow = page.get_by_role("region", name="Where it sits, from raw data to dashboards")
    flow.wait_for()
    assert [squash(text) for text in flow.locator(".stop").all_inner_texts()] == ["1 Raw data", "dim_channels Dimension", "2 Tables", "7 Metrics", "3 Dashboards"]
    # each side has its caption: above a wide line, over the side's first stop on a phone's upright one
    assert flow.locator(".flowline-row > li").evaluate_all("(nodes) => nodes.map((node) => node.dataset.cap || '')") == ["Upstream", "", "Groups the numbers of", "", ""]
    on_stops = flow.locator(".flowline-row > li[data-cap]").evaluate_all("(nodes) => nodes.map((node) => getComputedStyle(node, '::before').content)")
    above = flow.locator(".flowline-caps span")
    if opened.phone:
        assert on_stops == ['"Upstream"', '"Groups the numbers of"'] and not above.first.is_visible()
    else:
        assert on_stops == ["none", "none"] and above.all_inner_texts() == ["UPSTREAM", "GROUPS THE NUMBERS OF"] and above.first.is_visible()
    # the stretch from the table to what it groups is dashed, because it is a join and not a build; the others are whole
    masks = flow.locator(".stop").evaluate_all("""(nodes) => nodes.map((node) => {
      const style = getComputedStyle(node, "::before");
      return (style.maskImage || style.webkitMaskImage || "none").startsWith("repeating-linear-gradient");
    })""")
    assert masks == [False, True, False, False, False] and "joins-on" in flow.locator(".stop.is-here").get_attribute("class")
    # each number opens its list where it is
    tables = flow.get_by_role("button", name="2 tables join it")
    assert held(tables) and tables.get_attribute("aria-expanded") == "true"
    panel = page.get_by_role("region", name="2 tables that join dim_channels")
    assert hrefs(panel) == ["/models/fct_marketing", "/models/fct_spend_fx"]
    assert [squash(text).split(" ")[-2:] for text in panel.locator(".thing-row").all_inner_texts()] == [["by", "channel_name"], ["by", "channel_name"]]
    metrics = flow.get_by_role("button", name="7 metrics can be grouped by it")
    assert held(metrics) and tables.get_attribute("aria-expanded") == "false"
    panel = page.get_by_role("region", name="7 metrics that can be grouped by dim_channels")
    assert panel.locator(".thing-row").count() == 7 and "/metrics/cpa" in hrefs(panel) and "/metrics/spend_converted" in hrefs(panel)
    # the table a metric is from is a link to it: a name that is no link is a bug
    froms = panel.locator(".thing-row .thing-right a").evaluate_all("(nodes) => nodes.map((node) => [node.textContent, node.getAttribute('href')])")
    assert ["fct_marketing", "/models/fct_marketing"] in froms and all(href == f"/models/{name}" for name, href in froms)
    boards = flow.get_by_role("button", name="3 dashboards show them")
    assert held(boards)
    assert sorted(hrefs(page.get_by_role("region", name="3 dashboards that show them"))) == ["/dashboards/channels", "/dashboards/currencies", "/dashboards/growth"]
    assert held(boards) and flow.locator(".strip-panel").is_hidden()
    # the folds left are its joins and its semantic model
    more = page.get_by_role("region", name="More about dim_channels")
    assert more.locator(".fold-title").all_inner_texts() == ["Joins", "Semantic model"]
    if opened.phone:
        # the counts have a column of their own, wide enough for four digits, so the words start on one line down the card
        boxes = flow.locator("button.stop").evaluate_all("""(nodes) => nodes.map((node) => [node.querySelector(".stop-count").getBoundingClientRect(), node.querySelector(".stop-label").getBoundingClientRect()]
          .map((box) => [Math.round(box.left), Math.round(box.right)]))""")
        assert len({label[0] for _, label in boxes}) == 1 and all(count[1] + 8 <= label[0] and label[0] - count[0] >= 72 for count, label in boxes)
        assert page.evaluate(SHORT) == []
    assert opened.fits()

    # in the Tables list it says how many it groups, on the bar the others have
    page.goto(f"{site}/models")
    row = page.locator(".tlist-row[data-name=dim_channels]")
    row.wait_for()
    leans = row.locator(".tlist-leans")
    assert squash(leans.inner_text()) == "groups 2 tables" and leans.locator(".tlist-track > i").evaluate("(node) => node.getBoundingClientRect().width") > 0
    assert leans.get_attribute("title") == "Nothing is built from it. 2 tables join it, so their numbers can be grouped by it"
    assert squash(page.locator(".tlist-row[data-name=dim_brands] .tlist-leans").inner_text()) == "2 tables"  # what is built on a table comes first
    names = page.locator(".tlist-rows[aria-label=Dimensions] .tlist-row").evaluate_all("(nodes) => nodes.map((node) => node.dataset.name)")
    assert names == ["dim_brands", "dim_channels", "dim_currencies", "dim_channel_groups"]  # by what leans on each, then by name

    # a table something is built on keeps its line as it was
    page.unroute("**/api/lineage")
    page.goto(f"{site}/models/dim_brands")
    flow = page.get_by_role("region", name="Where it sits, from raw data to dashboards")
    flow.wait_for()
    assert flow.locator(".flowline-row > li").evaluate_all("(nodes) => nodes.map((node) => node.dataset.cap || '')") == ["Upstream", "", "Downstream", "", "", ""]
    assert flow.locator(".stop.joins-on").count() == 0 and flow.get_by_role("button", name="5 tables downstream", exact=True).count() == 1
    assert opened.errors == []


LONG = """Every row is one day of one channel.
**What It Does:**
It adds up what was spent
and what came of it.
Grain: one row for each day and channel
1. **Joined to brands** - each row says which brand it is for, which gives us:
  - the brand's name
  - the brand's `currency`

2. **Cleaned** - rows from before the first sale
  are left out.

**Kinds of row:**
- **Paid** - bought, by the click - **Organic** - came by itself - **Other** - not known
""" + "\n".join(f"Line {n} of what there is to say about it, long enough to need more than one line to read on a phone." for n in range(1, 31))


def test_all_of_a_long_description_opens_in_a_sheet_and_the_page_stays_where_it_is(site, opened):
    page = opened.page

    def long(route):
        response = route.fetch()
        route.fulfill(response=response, json={**response.json(), "description": LONG})
    page.route("**/api/models/fct_marketing", long)
    page.goto(f"{site}/models/fct_marketing")
    lede = page.locator(".thing-what")
    more = page.get_by_role("button", name="Show all of it")
    more.wait_for()
    two_lines = lede.evaluate("(node) => node.getBoundingClientRect().height <= 2 * parseFloat(getComputedStyle(node).lineHeight) + 1")
    # the summary is the first paragraph, and stops before the heading under it; the rest is one press away
    assert two_lines and lede.inner_text() == "Every row is one day of one channel." and more.get_attribute("aria-haspopup") == "dialog"
    page.mouse.wheel(0, 60)
    page.wait_for_function("() => document.scrollingElement.scrollTop > 0")
    place = lambda: page.evaluate(f"() => [document.scrollingElement.scrollTop, Math.round({ROOT}.querySelector('.thing-what-more').getBoundingClientRect().top), {ROOT}.querySelector('.thing-page').offsetHeight]")  # noqa: E731
    before = place()
    more.click()
    sheet = page.get_by_role("dialog", name="What the project says of fct_marketing")
    sheet.wait_for()
    # the table's tile and name head it; the words are laid out as they were written
    assert squash(sheet.locator(".sheet-title").inner_text()) == "fct_marketing Fact" and sheet.locator(".sheet-title .kind-tile.k-fact.filled").count() == 1
    body = sheet.locator(".sheet-body")
    assert body.locator("h3").all_inner_texts() == ["What It Does", "Kinds of row"]
    assert body.locator("p").nth(0).inner_text() == "Every row is one day of one channel."
    assert body.locator("p").nth(1).inner_text() == "It adds up what was spent and what came of it.\nGrain: one row for each day and channel"  # a sentence that goes on is joined; a new line is kept
    steps = body.locator("ol > li")
    assert steps.count() == 2 and steps.nth(0).locator("strong").inner_text() == "Joined to brands"
    assert steps.nth(0).locator("ul > li").all_inner_texts() == ["the brand's name", "the brand's currency"] and steps.nth(0).locator("code").inner_text() == "currency"
    assert squash(steps.nth(1).inner_text()) == "Cleaned - rows from before the first sale are left out."
    # A YAML block that folds its lines hands this list over on one line: its three items are told apart again.
    assert body.locator(":scope > ul > li").all_inner_texts() == ["Paid - bought, by the click", "Organic - came by itself", "Other - not known"]
    assert body.locator(":scope > ul > li > strong").all_inner_texts() == ["Paid", "Organic", "Other"] and "**" not in body.inner_text()
    # the page under it has not moved, and its two lines and the link are as they were
    assert place() == before and two_lines and more.inner_text() == "Show all of it"
    view = page.viewport_size
    sheet.evaluate("(node) => Promise.all(node.getAnimations().map((each) => each.finished))")  # it has come up
    box = sheet.bounding_box()
    if opened.phone:  # up from the bottom, as wide as the screen
        assert round(box["x"]) == 0 and round(box["width"]) == view["width"] and round(box["y"] + box["height"]) == view["height"]
    else:  # a card in the middle
        assert abs(box["x"] + box["width"] / 2 - view["width"] / 2) <= 1 and box["width"] <= 680 and box["y"] > 0 and box["y"] + box["height"] < view["height"]
    # focus is in it and stays in it; no wheel, and no key that scrolls, moves the page under it
    focused = lambda: page.evaluate(f"() => {{ const at = {ROOT}.activeElement; return at ? at.getAttribute('aria-label') || at.className : null; }}")  # noqa: E731
    assert focused() == "Close"
    page.keyboard.press("Tab")
    assert focused() == "sheet-body"
    page.keyboard.press("Tab")
    assert focused() == "Close"
    page.mouse.move(8, 8)
    page.mouse.wheel(0, 400)  # over the scrim
    page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
    page.mouse.wheel(0, 99999)  # over the words, to their end and past it
    page.keyboard.press("End")
    page.keyboard.press("PageDown")
    page.wait_for_function(f"() => {{ const node = {ROOT}.querySelector('.sheet-body'); return node.scrollTop > 0 && node.scrollTop + node.clientHeight >= node.scrollHeight - 1; }}")
    page.keyboard.press("Home")
    page.wait_for_function(f"() => {ROOT}.querySelector('.sheet-body').scrollTop === 0")
    assert place() == before
    # Escape closes it and gives the focus back to the link
    page.keyboard.press("Escape")
    assert sheet.count() == 0 and focused() == "thing-what-more" and place() == before
    # so does a press outside it, and its button
    more.click()
    sheet.wait_for()
    body.locator("p").first.click()  # a press inside leaves it open
    assert sheet.count() == 1
    page.mouse.click(view["width"] / 2, 6) if opened.phone else page.mouse.click(8, view["height"] / 2)
    assert sheet.count() == 0 and focused() == "thing-what-more"
    more.click()
    sheet.get_by_role("button", name="Close").click()
    assert sheet.count() == 0 and place() == before
    if opened.phone:
        more.click()
        assert page.evaluate(SHORT) == []
        page.keyboard.press("Escape")
    # a description that fits its two lines has no link, and no sheet
    page.goto(f"{site}/models/dim_brands")
    page.get_by_role("region", name="Where it sits, from raw data to dashboards").wait_for()
    assert page.get_by_role("button", name="Show all of it").count() == 0
    assert opened.fits() and opened.errors == []


def test_a_python_model_is_named_for_the_table_it_writes(site, opened):
    page = opened.page

    def with_python(route):
        response = route.fetch()
        body = response.json()
        for file, writes in (("predictions/customer_ltv/model.py", ["ltv_scores"]), ("predictions/churn.py", None), ("predictions/risk/model.py", ["risk_a", "risk_b"])):
            body["nodes"].append({"id": f"python.{file}", "kind": "python", "name": file, "label": file, "description": "", "file": file, **({"writes": writes} if writes else {})})
            body["edges"].append(["metric.spend", f"python.{file}"])
        route.fulfill(response=response, json=body)
    page.route("**/api/lineage", with_python)
    page.goto(f"{site}/models?role=predicted")
    page.locator(".tlist-row").first.wait_for()
    # the table it writes; a file that writes several, or a build that didn't say, goes by its folder or its own name
    rows = {squash(row.locator(".tlist-title").inner_text()): row for row in page.locator(".tlist-row").all()}
    assert sorted(rows) == ["churn", "ltv_scores", "predicted_gross_adds", "risk"]
    if not opened.phone:
        assert rows["ltv_scores"].locator(".tlist-desc").inner_text() == "No description yet"  # never a line made up for it
    rows["ltv_scores"].get_by_role("link").click()
    page.wait_for_function("() => location.search === '?focus=python.predictions%2Fcustomer_ltv%2Fmodel.py'")
    page.get_by_role("region", name="Where it sits, from raw data to dashboards").wait_for()
    assert squash(page.locator("h1").inner_text()) == "ltv_scores Model Predicted" and page.locator(".thing-what").inner_text() == "No description yet · A prediction written in Python"
    assert page.locator(".stop.is-here .stop-name").inner_text() == "ltv_scores"
    assert facts_of(page) == [["Type: Python model"]]
    assert page.locator(".thing-head .file").inner_text() == "predictions/customer_ltv/model.py"
    assert page.locator(".thing-head .file-name").inner_text() == "model.py"  # the file is what is pressed, at the end of its folders
    assert page.title() == "ltv_scores · Tables · Developers"
    # it is found by its table's name and by its file's
    box = page.get_by_role("combobox", name="Find a table, metric or dashboard")
    assert box.count() == 0  # a thing's page has no box: the search is on Overview
    page.goto(f"{site}/relationships")
    box.wait_for()
    for typed in ("ltv scores", "customer_ltv/model.py"):
        box.fill(typed)
        assert squash(page.get_by_role("listbox", name="Matches").get_by_role("option").first.inner_text()).startswith("ltv_scores Model")
    assert opened.fits() and opened.errors == []


def test_a_table_says_what_it_is_in_the_warehouse_and_where_it_is_in_the_project(site, opened):
    """Its file is over its name. Under a table's description, a strip of facts between two hairlines, a small caption over
    each. One line says what it is: its type, each setting the project set for it, its rows. The next says where it is:
    its full name in the warehouse, and the file that describes it."""
    page = opened.page
    predicate = "DBT_INTERNAL_DEST.date >= dateadd(day, -7, current_date)"

    def kept(route):  # an incremental table, described in a file of another folder and predicted by a Python file; the type of one of its columns isn't known
        response = route.fetch()
        body = response.json()
        body.update(materialized="incremental", tags=["daily", "finance", "exports"], group="growth", yamlFile="pipeline/described/marketing.yml", madeBy="predictions/customer_ltv/model.py",
                    config={"incremental_strategy": "merge", "unique_key": "fact_id", "on_schema_change": "append_new_columns", "incremental_predicates": [predicate],
                            "cluster_by": ["date", "brand_name", "channel_name", "group_name", "ad_spend"], "transient": True})
        body["columns"] = [{**column, "type": None} if column["name"] == "group_name" else column for column in body["columns"]]
        route.fulfill(response=response, json=body)
    page.route("**/api/models/fct_marketing", kept)
    page.goto(f"{site}/models/fct_marketing")
    about = page.locator(".thing-page .about")
    about.wait_for()
    cell = lambda caption: about.locator(".about-cell", has=page.locator("dt", has_text=re.compile(f"^{caption}$", re.I)))  # noqa: E731
    what, where = facts_of(page)
    assert about.locator(".about-line").evaluate_all("(lines) => lines.map((line) => line.getAttribute('aria-label'))") == ["What it is", "Where it is"]
    assert page.locator(".thing-facts, .about-row, .type-pill").count() == 0
    # what it is: its type, then only what the project set, each under its own caption in everyday names, then about how many rows.
    # A list (cluster by, tags) shows its first two, and "+N" for the rest
    assert what == ["Type: Incremental table", "Strategy: merge", "Unique key: fact_id", "On schema change: append_new_columns", f"Incremental predicates: {predicate}",
                    "Cluster by: date, brand_name +3", "Transient: Yes", "Group: growth", "Tags: daily, finance +1", "Rows: About 32K"]
    kind = about.locator(".about-type")
    assert kind.inner_text() == "Incremental table" and kind.get_attribute("title") == "Each run adds or changes rows instead of rebuilding the table"
    # the type is plain words in bold, not a pill; what the developer typed is in the font of code, a size smaller
    assert kind.evaluate("(node) => { const style = getComputedStyle(node); return [style.fontSize, style.fontWeight, style.backgroundColor]; }") == ["14px", "600", "rgba(0, 0, 0, 0)"]
    assert cell("Strategy").locator("code").evaluate("(node) => [getComputedStyle(node).fontSize, getComputedStyle(node).fontFamily === getComputedStyle(document.body).fontFamily]") == ["13px", False]
    # a caption is small, uppercase and letter-spaced, six pixels over its value; a hairline above the strip and one below, with room inside
    assert about.locator("dt").first.evaluate("(node) => { const style = getComputedStyle(node); return [style.fontSize, style.textTransform, style.marginBottom, style.letterSpacing !== 'normal']; }") == ["11px", "uppercase", "6px", True]
    assert about.evaluate("(node) => { const style = getComputedStyle(node); return [style.borderTopWidth, style.borderBottomWidth, style.paddingTop, style.paddingBottom, style.borderTopColor === style.borderBottomColor]; }") == ["1px", "1px", "14px", "14px", True]
    # where it is: its full name in the warehouse, with a button that copies it
    assert where == ["In the warehouse: warehouse.main.fct_marketing", "Described in: ../described/marketing.yml", "Predicted by: predictions customer_ltv model.py"]
    top = page.evaluate("Math.round(document.scrollingElement.scrollTop)")
    cell("In the warehouse").get_by_role("button", name="Copy the name warehouse.main.fct_marketing").click()
    page.locator(".toast", has_text="Name copied.").wait_for()
    assert page.evaluate("navigator.clipboard.readText()") == "warehouse.main.fct_marketing" and page.evaluate("Math.round(document.scrollingElement.scrollTop)") == top
    # over its name, its folders, each the way to the tables in it, then its file
    project = page.locator(".thing-head .file")
    assert hrefs(project) == ["/models?folder=pipeline", "/models?folder=pipeline%2Fmodels"]
    assert project.locator(".file-name").get_attribute("aria-label") == "The file that makes it: pipeline/models/fct_marketing.sql. Open the file"
    # the file that describes it is kept in another folder: it is written as the way there from the first file's folder, so the
    # long path is on the page once. Its tooltip has all of it
    described = cell("Described in").locator(".thing-file")
    assert described.inner_text() == "../described/marketing.yml" and described.get_attribute("title").startswith("The file that describes it: pipeline/described/marketing.yml")
    assert cell("Described in").get_by_role("link").count() == 0
    assert cell("Predicted by").locator(".thing-file").get_attribute("title").startswith("The Python file that predicts it: predictions/customer_ltv/model.py")
    # the folded row says what is left to say: the semantic model, not the warehouse and the files again
    more = page.get_by_role("region", name="More about fct_marketing")
    assert more.locator(".fold-title").all_inner_texts()[-1] == "Semantic model" and more.locator(".thing-file").count() == 0
    # a column whose type nobody knows has a plain mark and no word, never the drawing of a text column
    column = lambda name: page.locator(".cols-card .col-row", has=page.locator(".col-name", has_text=re.compile(f"^{name}$")))  # noqa: E731
    assert column("group_name").locator(".col-blank").count() == 1 and column("group_name").locator(".col-word, .col-type svg").count() == 0
    assert squash(column("gross_billings").locator(".col-id").inner_text()) == "gross_billings integer" and column("gross_billings").locator(".col-blank").count() == 0
    assert opened.fits()
    boxes = lambda line: about.locator(f".about-line.{line} .about-cell").evaluate_all("(cells) => cells.map((cell) => { const box = cell.getBoundingClientRect(); return [Math.round(box.left), Math.round(box.top), Math.round(box.right), Math.round(cell.querySelector('dd').getBoundingClientRect().height)]; })")  # noqa: E731
    if opened.phone:
        # what it is, two to a line; a value too long for half the screen has the line to itself
        cells = boxes("is-what")
        assert cells[0][1] == cells[1][1] and cells[0][0] < cells[1][0] and cells[2][1] > cells[0][1]
        assert cell("Incremental predicates").evaluate("(node) => node.getBoundingClientRect().width === node.parentElement.getBoundingClientRect().width")
        # where it is, one under another
        cells = boxes("is-where")
        assert len({left for left, *_ in cells}) == 1 and [top for _, top, *_ in cells] == sorted({top for _, top, *_ in cells})
        assert page.evaluate(SHORT) == []
    else:
        # cells sit 32px apart and go to the next line whole: no value is broken across lines
        cells = boxes("is-what") + boxes("is-where")
        assert all(height <= 26 for *_, height in cells)
        assert all(after[0] - before[2] == 32 for before, after in zip(cells, cells[1:]) if after[1] == before[1])
    # a folder opens the Tables list on that folder
    project.get_by_role("link", name="models/", exact=True).click()
    page.wait_for_function("() => location.pathname + location.search === '/models?folder=pipeline%2Fmodels'")
    page.locator(".tlist-row").first.wait_for()
    assert squash(page.get_by_role("navigation", name="The folder that is listed").inner_text()) == "pipeline models"
    if opened.phone:
        assert page.evaluate(SHORT) == []
    # a plain table says its type and its rows, and no setting; every kind of thing has the facts that apply to it, and
    # its file over its name. A raw table's is the file of the project that names it
    page.unroute("**/api/models/fct_marketing")
    for path, file, said in [
            ("/models/fct_marketing", "pipeline/models/fct_marketing.sql", [["Type: Table", "Rows: About 32K"], ["In the warehouse: warehouse.main.fct_marketing", "Described in: metrics.yml"]]),
            ("/models/sample_brands", "pipeline/seeds/sample_brands.csv", [["Type: Seed", "Rows: About 5"], ["In the warehouse: warehouse.main.sample_brands"]]),
            ("/relationships?focus=forecast.predicted_gross_adds", "predictions/predictions.yml", [["Type: Forecast"]]),
            ("/relationships?focus=source.exchange_rates.rates", "pipeline/models/ingestion/_sources.yml", [["Type: Raw table"], ["In the warehouse: raw.exchange_rates.rates"]])]:
        page.goto(f"{site}{path}")
        page.locator(".thing-page .about").wait_for()
        assert page.locator(".thing-head .file").inner_text() == file and facts_of(page) == said, path
        assert opened.fits(), path
    # where a raw table comes in from is the way to the raw data from there
    system = page.get_by_role("region", name="How it's made").get_by_role("link", name="exchange_rates", exact=True)
    assert system.get_attribute("href") == "/models?role=source&search=exchange_rates."
    system.click()
    page.locator(".tlist-row").first.wait_for()
    assert page.locator(".tlist-row[data-name]").evaluate_all("(nodes) => nodes.map((node) => node.dataset.name)") == ["exchange_rates.rates"]
    assert opened.errors == []


def test_a_count_that_stands_for_more_opens_what_it_stands_for(site, opened):
    """"+2" and "+ 2 more" are buttons: each opens what it stands for, as a small list beside it on a wide screen and a sheet
    from the bottom on a phone. Nothing of the page is drawn again, so it stays where it is."""
    page = opened.page
    inputs = ["dim_brands", "dim_channels", "dim_currencies", "sample_channels", "currencies", "odd_orders"]

    def more_inputs(route):  # six tables go into fct_marketing
        response = route.fetch()
        body = response.json()
        body["edges"] += [[each, "model.fct_marketing"] for each in ("model.dim_channels", "model.dim_currencies", "seed.sample_channels", "seed.currencies", "model.odd_orders")]
        route.fulfill(response=response, json=body)

    def more_metrics(route):  # four metrics count gross_adds, one of them not in the project's graph; five columns to cluster by
        response = route.fetch()
        body = response.json()
        body["metricsDefined"] += [{"name": "visits", "label": "Site visits", "agg": "sum", "expr": "gross_adds"}, {"name": "exchange_rate", "label": "Exchange rate", "agg": "max", "expr": "gross_adds"},
                                   {"name": "kept_elsewhere", "label": "Kept elsewhere", "agg": "sum", "expr": "gross_adds"}]
        body["config"] = {"cluster_by": ["date", "brand_name", "channel_name", "group_name", "ad_spend"]}
        route.fulfill(response=response, json=body)
    page.route("**/api/lineage", more_inputs)
    page.route("**/api/models/fct_marketing", more_metrics)
    page.goto(f"{site}/models/fct_marketing")
    page.locator(".thing-page .cols-card").wait_for()
    view = page.viewport_size
    place = lambda: page.evaluate("() => [document.scrollingElement.scrollTop, document.documentElement.scrollHeight]")  # noqa: E731
    focused = lambda: page.evaluate(f"() => {{ const at = {ROOT}.activeElement; return at ? at.getAttribute('aria-label') || at.textContent.trim() : null; }}")  # noqa: E731
    outside = lambda: page.mouse.click(view["width"] / 2, 6) if opened.phone else page.mouse.click(view["width"] - 3, 3)  # noqa: E731

    def opens(button, title: str):
        """Presses a count: the list it opens, once the page is seen not to have moved."""
        button.scroll_into_view_if_needed()
        before, top = place(), button.bounding_box()["y"]
        assert button.get_attribute("aria-haspopup") == "dialog" and button.get_attribute("aria-expanded") == "false"
        button.click()
        listed = page.get_by_role("dialog", name=title, exact=True)
        listed.wait_for()
        assert button.get_attribute("aria-expanded") == "true" and place() == before and abs(button.bounding_box()["y"] - top) <= 1
        listed.evaluate("(node) => Promise.all(node.getAnimations().map((each) => each.finished))")
        box = listed.bounding_box()
        if opened.phone:  # a sheet, up from the bottom, as wide as the screen
            assert round(box["x"]) == 0 and round(box["width"]) == view["width"] and round(box["y"] + box["height"]) == view["height"]
        else:  # a small list right under its button (over it, where there is no room under), inside the window
            at = button.bounding_box()
            assert box["width"] <= 400 and box["x"] >= 8 and box["x"] + box["width"] <= view["width"] - 7 and box["y"] >= 0 and box["y"] + box["height"] <= view["height"]
            assert abs(box["y"] - (at["y"] + at["height"] + 6)) <= 1 or abs(box["y"] + box["height"] - (at["y"] - 6)) <= 1
        return listed

    # beside a column: the metrics there was no room for, each a link to it; one the graph doesn't know is its name
    row = page.locator(".cols-card .col-row", has=page.locator(".col-name", has_text=re.compile("^gross_adds$")))
    assert hrefs(row) == ["/metrics/gross_adds", "/metrics/visits"]
    plus = row.get_by_role("button", name="2 more metrics counted from gross_adds: show them")
    assert plus.inner_text() == "+2"
    listed = opens(plus, "2 more metrics counted from gross_adds")
    assert hrefs(listed) == ["/metrics/exchange_rate"] and listed.locator(".more-word").all_inner_texts() == ["Kept elsewhere"] and listed.locator(".more-row").count() == 2
    assert listed.locator("a .kind-tile.k-metric").count() == 1  # with its kind's tile
    still = place()
    if opened.phone:
        assert focused() == "Close" and page.evaluate(SHORT) == []
    else:
        assert focused().endswith("Exchange rate")  # the keyboard is in the list, and stays in it
        page.keyboard.press("Tab")
        assert page.evaluate(f"() => {ROOT}.querySelector('.more-pop').contains({ROOT}.activeElement)")
        page.mouse.move(view["width"] / 2, 120)
        page.mouse.wheel(0, -30)  # the page scrolls under it, and it stays with its button
        page.wait_for_function(f"(was) => document.scrollingElement.scrollTop !== was", arg=still[0])
        at, box = plus.bounding_box(), listed.bounding_box()
        assert abs(box["y"] - (at["y"] + at["height"] + 6)) <= 1 or abs(box["y"] + box["height"] - (at["y"] - 6)) <= 1
        still = place()
    # Escape closes it and gives the focus back to the count; so does a press outside, and the count itself
    page.keyboard.press("Escape")
    assert listed.count() == 0 and plus.get_attribute("aria-expanded") == "false" and focused() == "2 more metrics counted from gross_adds: show them" and place() == still
    listed = opens(plus, "2 more metrics counted from gross_adds")
    outside()
    assert listed.count() == 0 and plus.get_attribute("aria-expanded") == "false" and place() == still
    if not opened.phone:
        opens(plus, "2 more metrics counted from gross_adds")
        plus.click()
        assert page.get_by_role("dialog").count() == 0
    # a setting's "+3": the rest of its values, where the page stays as it is
    extra = page.locator(".about").get_by_role("button", name="3 more of cluster by: show them")
    assert squash(extra.locator("xpath=..").inner_text()) == "date, brand_name +3"  # a list shows its first two
    listed = opens(extra, "cluster by: 3 more")
    assert listed.locator(".more-word").all_inner_texts() == ["channel_name", "group_name", "ad_spend"] and hrefs(listed) == []
    page.keyboard.press("Escape")
    assert listed.count() == 0 and focused() == "3 more of cluster by: show them"
    # pressed while it is off the screen (a screen reader does that), it opens all the same; beside its button, that button comes into view
    page.evaluate("window.scrollTo(0, 0)")
    plus.evaluate("(node) => node.click()")
    listed = page.get_by_role("dialog", name="2 more metrics counted from gross_adds", exact=True)
    listed.wait_for()
    assert plus.get_attribute("aria-expanded") == "true"
    assert opened.phone or plus.evaluate("(node) => { const box = node.getBoundingClientRect(); return box.top >= 0 && box.bottom <= innerHeight; }")
    page.keyboard.press("Escape")
    assert listed.count() == 0 and plus.get_attribute("aria-expanded") == "false"
    # How it's made: four inputs, and the rest behind "+ 2 more", each saying what kind of thing it is
    made = page.get_by_role("region", name="How it's made")
    rest = made.get_by_role("button", name="2 more upstream: show them")
    assert rest.inner_text() == "+ 2 more" and made.locator(".made-line a.thing").count() == 4
    listed = opens(rest, "2 more upstream of fct_marketing")
    assert len(hrefs(listed)) == 2 and listed.locator(".thing-right").count() == 2
    assert sorted(hrefs(made.locator(".made-line")) + hrefs(listed)) == sorted(f"/models/{name}" for name in inputs)
    # an entry is a link: it goes to the thing, and the list goes with the page
    first = hrefs(listed)[0]
    listed.get_by_role("link").first.click()
    page.wait_for_function("(path) => location.pathname === path", arg=first)
    page.locator(".thing-page .flowline").wait_for()
    assert page.get_by_role("dialog").count() == 0 and opened.errors == []


def test_where_nothing_can_be_written_the_page_only_reads(site, opened):
    page = opened.page

    def no_files(route):  # a server that can't open or write the project's files
        response = route.fetch()
        body = response.json()
        body["features"] = {**body.get("features", {}), "openFile": False}
        route.fulfill(response=response, json=body)
    page.route("**/api/project", no_files)
    page = opened.relationships(site)
    assert "Read only here" in page.locator(".rel-readonly-note").inner_text()
    for name in ("Link two tables", "Add a table", "Expose dimensions", "Link these", "Add", "Remove"):
        assert page.locator(".rel-page").get_by_role("button", name=name, exact=True).count() == 0, name
    assert page.locator(".rel-links .rel-remove").count() == 0 and page.locator(".rel-links thead th").count() == 3
    # everything to read is still there
    assert page.locator(".rel-box").count() == 8 and page.locator(".rel-links tbody tr").count() == 8
    assert page.locator(".rel-suggestion").count() == 1 and page.locator(".rel-waiting-row").count() == 2
    page.locator(".rel-box[data-model=dim_channels]").click()
    assert page.locator(".rel-selected").get_attribute("data-model") == "dim_channels"
    assert opened.fits() and opened.errors == []


def test_in_a_hosts_frame_links_are_changed_only_where_the_host_can_propose(site, opened):
    """A host that turned the pages of Developers on (test_page_sidebar.py's DATA_HOST, where the rest of
    that frame is checked): a table that is not set up for metrics says so, with the way to set it
    up only where the host can open a proposal. Nothing is ever written from there."""
    from test_page_sidebar import DATA_HOST

    page = opened.page
    page.goto(f"{site}/api/health")  # a page of the same site with nothing of ml dev's own frame on it
    local = []
    page.on("request", lambda request: local.append(request.url) if "/relationships/apply" in request.url or request.url.endswith("/open") else None)
    for propose in (False, True):
        page.evaluate(DATA_HOST, {"propose": propose, "at": "/models/odd_orders"})
        page.locator(".thing-page .about").wait_for()
        page.get_by_role("region", name="More about odd_orders").get_by_role("button", name=re.compile("^Semantic model")).click()
        said = page.get_by_role("region", name="Semantic model", exact=True)
        assert squash(said.locator(".lives").inner_text()) == "Kind Table: it holds no metrics and no model links to it Metrics Not set up for metrics." + (" Set it up" if propose else "")
        assert page.get_by_role("link", name="Edit links").count() == 0  # a table with no key has no links to edit
        if not propose:
            # the address of the editor, typed by hand: it reads, and says why it can't write
            page.evaluate("window.handle.navigate('/relationships?edit=1'); window.handle.ready()")
            page.locator(".rel-page .rel-box").first.wait_for()
            assert "Read only here" in page.locator(".rel-readonly-note").inner_text()
            assert page.locator(".rel-page").get_by_role("button", name=re.compile("^(Link two tables|Add a table|Add|Remove|Expose dimensions|Link these)$")).count() == 0
    link = said.get_by_role("link", name="Set it up")
    assert link.get_attribute("href") == "/relationships?edit=1"
    link.click()
    page.locator(".rel-page .rel-box").first.wait_for()
    # under the place's title and tabs, as in ml dev: the way back to Overview, then what the page is for
    assert page.locator("h1").all_inner_texts() == ["Developers"] and page.locator(".rel-readonly-note").count() == 0
    assert squash(page.locator(".rel-edit-head").inner_text()) == "Overview Edit links: how your tables join, and the columns that link them."
    # a change there is a proposal: the dialog offers the pull request, not a save
    page.get_by_role("button", name="Add odd_orders to the semantic layer").click()
    dialog = page.get_by_role("dialog", name="Add a table")
    dialog.wait_for()
    assert dialog.get_by_role("button", name="Save", exact=True).count() == 0
    assert local == [] and page.evaluate("window.proposed") == [] and page.title() == "The host's own title"
    assert opened.errors == []


# The page as a host that opens pull requests mounts it: propose({kind, change}) -> {url, number}.
PROPOSING_START = """
import { mount } from "./ml.js";
window.proposed = [];
mount(document.getElementById("ml"), { apiBase: "/api", basePath: "", chrome: "full",
  propose: async (asked) => {
    window.proposed.push(asked);
    if (window.refuse) throw new Error("Proposals need write access. An admin can grant it in GitHub.");
    return { url: "https://github.com/acme/analytics/pull/14", number: 14 };
  } });
"""


def test_a_host_that_proposes_gets_the_change_and_the_page_confirms_the_pull_request(own, opened):
    base, root = own
    before = (root / METRICS_YML).read_text(encoding="utf-8")
    page = opened.page
    page.route("**/assets/start.js", lambda route: route.fulfill(status=200, content_type="text/javascript", body=PROPOSING_START))
    applied = []
    page.on("request", lambda request: applied.append(request.url) if "/relationships/apply" in request.url else None)
    page = opened.relationships(base)
    page.get_by_role("button", name="Remove the link from fct_spend_fx.currency").click()
    dialog = page.get_by_role("dialog", name="Remove this link?")
    dialog.locator(".rel-diff").first.wait_for()
    assert squash(dialog.locator(".rel-foot-note").inner_text()) == "Nothing changes until the pull request is merged."
    propose = dialog.get_by_role("button", name="Propose as pull request")
    assert dialog.get_by_role("button", name="Remove link").count() == 0
    # refused: the host's sentence, and the YAML to copy
    page.evaluate("window.refuse = true")
    propose.click()
    refused = dialog.locator(".rel-status .rel-notice.bad")
    refused.wait_for()
    assert squash(refused.inner_text()) == "Proposals need write access. An admin can grant it in GitHub."
    dialog.get_by_role("button", name="Copy YAML").click()
    assert "-        entity: {type: foreign, name: currency}" in page.evaluate("navigator.clipboard.readText()")
    if opened.phone:
        assert page.evaluate(SHORT) == []
    # opened: the confirmation, with the number and the link
    page.evaluate("window.refuse = false")
    propose.click()
    opened_pill = dialog.locator(".rel-pill.ok")
    opened_pill.wait_for()
    assert opened_pill.inner_text() == "Pull request opened"
    text = squash(dialog.inner_text())
    assert "Removes the link from fct_spend_fx.currency." in text
    assert "Pull request #14. Nothing changes until it is merged; the run after the merge builds it." in text
    assert "It builds with samples only and no secrets until an admin presses Build with secrets." in text
    link = dialog.get_by_role("link", name="Open the pull request on GitHub")
    assert link.get_attribute("href") == "https://github.com/acme/analytics/pull/14" and link.get_attribute("rel") == "noopener"
    # the host was handed the change, names only; nothing was written here
    assert page.evaluate("window.proposed") == [{"kind": "unlink", "change": {"kind": "unlink", "from": {"model": "fct_spend_fx", "column": "currency"}}}] * 2
    assert applied == [] and (root / METRICS_YML).read_text(encoding="utf-8") == before
    dialog.get_by_role("button", name="Done").click()
    assert page.get_by_role("dialog").count() == 0
    assert opened.errors == []
