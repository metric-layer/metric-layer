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
- the Joins cards on a metric's and a model's page;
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
        """The page that edits links (Lineage's "Edit links"), once the map and the suggestions are in."""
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
    assert page.title() == "Lineage · Data"
    # ml dev's own frame: the Links tab of Data, and Data is lit in the sidebar
    assert page.get_by_role("navigation", name="Data").locator("[aria-current=page]").inner_text() == "Lineage"
    assert page.evaluate(f"{ROOT}.querySelector('.side-nav [aria-current=page]').textContent") == "Data"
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
    page.get_by_role("heading", name="dim_brands").wait_for()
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
    dialog.locator("select").nth(1).select_option("group_name")
    tables.nth(2).select_option("dim_currencies")
    dialog.locator("select").nth(3).select_option("code")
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

    # the page's own button asks which table; a table with odd column names offers only what ml can write
    page.get_by_role("button", name="Add a table").click()
    dialog = page.get_by_role("dialog", name="Add a table")
    dialog.get_by_label("Table", exact=True).select_option("odd_orders")
    options = {option.inner_text(): option.is_disabled() for option in dialog.get_by_label("Its key (the primary entity)").locator("option").all()}
    assert options["Brand Name · not a plain column name"] is True and options["amount · integer"] is False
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
    page.locator(".lg-page").wait_for()  # Map is the page itself: in ml dev's own frame, Lineage, which keeps the row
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


# ---- the Joins cards ----------------------------------------------------------------------------


def test_a_metrics_page_links_to_its_table_and_to_its_lineage(site, opened):
    """In ml dev's own frame a metric's page names its table once, as a link, and leads into the explorer."""
    page = opened.page
    page.goto(f"{site}/metrics/spend")
    page.locator(".more-card .fold[data-fold=developers] .fold-head").click()
    body = page.locator(".more-card .fold[data-fold=developers] .fold-body")
    assert body.get_by_role("link", name="fct_marketing", exact=True).get_attribute("href") == "/models/fct_marketing"
    assert page.locator(".more-card .rel-joins").count() == 0
    body.get_by_role("link", name="See what it is built from, and where it is used").click()
    page.locator(".lg-path-here", has_text="Spend").wait_for()
    assert location(page) == "/relationships?focus=metric.spend"
    assert opened.errors == []


def test_a_tables_page_draws_its_place_in_the_lineage(site, opened):
    page = opened.page
    page.goto(f"{site}/models/dim_brands")
    card = page.locator(".table-lineage")
    card.locator(".lg-node").first.wait_for()
    # joins are drawn apart from the data flow: the tables that join to it, the key said once, on the line in
    joins = card.locator(".lg-join")
    assert joins.get_by_role("list", name="Joined by (4)").get_by_role("link").evaluate_all("(nodes) => nodes.map((node) => node.dataset.id)") == [
        "model.fct_marketing", "model.fct_predicted_gross_adds", "model.fct_site_visits", "model.fct_spend_fx"]
    assert joins.locator(".lg-arrow .lg-label").all_text_contents() == ["brand_name"]
    # a table says its own column only when it is spelt differently; a predicted table keeps the dashed outline
    assert squash(joins.locator("a.lg-node[data-id='model.fct_predicted_gross_adds']").inner_text()) == "fct_predicted_gross_adds from brand"
    assert "predicted" in joins.locator("a.lg-node[data-id='model.fct_predicted_gross_adds']").get_attribute("class").split()
    # each thing opens its own page, and the explorer is one press away, with this table in focus
    assert joins.locator("a.lg-node[data-id='model.fct_marketing']").get_attribute("href") == "/models/fct_marketing"
    assert card.get_by_role("link", name="Explore from here").get_attribute("href") == "/relationships?focus=model.dim_brands"
    assert opened.fits()
    if opened.phone:
        assert page.evaluate(f"""() => [...{ROOT}.querySelectorAll(".table-lineage a")].every((node) => node.getBoundingClientRect().height >= 43.5)""")
    # a fact: what it is built from and feeds, and the tables it joins to, each with the column that does it
    page.goto(f"{site}/models/fct_spend_fx")
    card = page.locator(".table-lineage")
    card.locator(".lg-node").first.wait_for()
    assert card.locator(".lg-join .lg-out a.lg-node").count() == 3 and len(card.locator(".lg-join .lg-stub .lg-label").all_text_contents()) == 3
    assert card.locator(".lg-band:not(.lg-join) .lg-out a.lg-node").count() >= 1  # its metrics
    # a seed has nothing to set up, and says so nowhere
    page.goto(f"{site}/models/sample_brands")
    page.locator(".table-meta").wait_for()
    assert page.locator("h1 .type-chip").inner_text() == "Seed" and page.locator(".table-setup").count() == 0
    assert opened.errors == []


def test_lineage_opens_on_the_project_by_stage_and_never_draws_everything(site, opened):
    page = opened.page
    page.goto(f"{site}/relationships")
    page.locator(".lg-stage").first.wait_for()
    graph = api(site, "/lineage")
    assert page.title() == "Lineage · Data"
    titles = page.locator(".lg-stage h2").all_inner_texts()
    assert titles[0] == "Raw data" and titles[-2:] == ["Metrics", "Dashboards"]
    metrics = [node for node in graph["nodes"] if node["kind"] == "metric"]
    assert page.locator(".lg-stage", has=page.get_by_role("heading", name="Metrics")).locator(".lg-stage-count").inner_text() == str(len(metrics))
    # a few places to start in each stage, never a wall: the rest is a list to search
    assert all(count <= 5 for count in page.locator(".lg-stage").evaluate_all("(nodes) => nodes.map((node) => node.querySelectorAll('.lg-starts a').length)"))
    assert page.locator(".lg-node").count() < len(graph["nodes"])
    assert page.get_by_role("button", name="Link two tables").count() == 0 and page.get_by_role("link", name="Edit links").is_visible()
    stage = page.locator(".lg-stage", has=page.get_by_role("heading", name="Metrics"))
    stage.get_by_role("button", name=re.compile("^All ")).click()
    pop = page.get_by_role("dialog", name="Metrics")
    assert pop.locator(".lg-pop-list li").count() == len(metrics)
    pop.get_by_role("searchbox").fill("cpa")
    assert pop.locator(".lg-pop-list li:visible b").all_inner_texts() == ["CPA"]
    page.keyboard.press("Enter")
    page.locator(".lg-path-here", has_text="CPA").wait_for()
    assert location(page) == "/relationships?focus=metric.cpa"
    assert opened.fits() and opened.errors == []


def test_lineage_puts_one_thing_in_focus_and_walks_from_it(site, opened):
    page = opened.page
    page.goto(f"{site}/relationships?focus=metric.cpa")
    page.locator(".lg-path-here", has_text="CPA").wait_for()
    assert page.title() == "CPA · Lineage · Data"
    # the whole path by stage: what it comes from, the thing, what it goes into
    path = squash(page.locator(".lg-path-body").inner_text())
    assert path.index("fct_marketing") < path.index("CPA") < path.index("Dashboard")
    assert "Growth overview" in path
    if opened.width == 1280:  # one row, whatever the number of stages
        tops = page.locator(".lg-path-stage").evaluate_all("(nodes) => nodes.map((node) => node.offsetTop)")
        assert max(tops) - min(tops) < 20
    # one step each way: built from two metrics, feeds dashboards; every thing says its kind
    flow = page.locator(".lg-band:not(.lg-join)")
    assert flow.get_by_role("list", name=re.compile("^Built from")).get_by_role("link").evaluate_all("(nodes) => nodes.map((node) => node.dataset.id)") == ["metric.gross_adds", "metric.spend"]
    assert squash(flow.locator(".lg-here").inner_text()) == "CPA Metric"
    assert page.locator(".lg-join").count() == 0  # a metric joins nothing
    # the quiet panel: what it is, its formula, the way to its page
    panel = page.locator(".lg-panel")
    panel.locator(".lg-formula").wait_for()
    assert squash(panel.locator(".lg-formula").inner_text()).endswith("Spend ÷ Gross adds")
    assert panel.get_by_role("link", name="Open the metric's page").get_attribute("href") == "/metrics/cpa"
    # a click puts that thing in focus: the address changes, nothing else is fetched, Back returns
    asked = []
    page.on("request", lambda request: asked.append(request.url) if "/api/lineage" in request.url else None)
    flow.locator("a.lg-node[data-id='metric.spend']").click()
    page.locator(".lg-path-here", has_text="Spend").wait_for()
    assert location(page) == "/relationships?focus=metric.spend" and asked == []
    page.locator(".lg-band:not(.lg-join) a.lg-node[data-id='model.fct_marketing']").click()
    page.locator(".lg-path-here", has_text="fct_marketing").wait_for()
    # a table has joins too, drawn apart and dashed, with the column on the line
    joins = page.locator(".lg-join")
    assert joins.get_by_role("list", name="Joins to (2)").get_by_role("link").evaluate_all("(nodes) => nodes.map((node) => node.dataset.id)") == ["model.dim_brands", "model.dim_channels"]
    assert joins.locator(".lg-stub .lg-label").all_text_contents() == ["brand_name", "channel_name"]
    if not opened.phone:  # stacked, a phone says the column above each table in place of a line
        assert joins.locator(".lg-stub").first.evaluate("(node) => getComputedStyle(node).borderTopStyle") == "dashed"
    panel = page.locator(".lg-panel")
    panel.locator(".lg-columns li").first.wait_for()
    assert panel.locator(".lg-columns li b").first.inner_text() == "fact_id" and "Key" in panel.locator(".lg-columns li").first.inner_text()
    page.go_back()
    page.locator(".lg-path-here", has_text="Spend").wait_for()
    assert location(page) == "/relationships?focus=metric.spend"
    # a link from before the explorer opens that table in focus
    page.goto(f"{site}/relationships?table=dim_brands")
    page.locator(".lg-path-here", has_text="dim_brands").wait_for()
    assert opened.fits()
    if opened.phone:
        assert page.evaluate(f"""() => [...{ROOT}.querySelectorAll(".lg-picture a, .lg-more")].every((node) => node.getBoundingClientRect().height >= 43.5)""")
    assert opened.errors == []


def test_lineage_finds_anything_by_keyboard_and_folds_a_long_side(site, opened):
    page = opened.page

    def many(route):  # a dimension thirty more tables join to
        response = route.fetch()
        body = response.json()
        like = next(node for node in body["nodes"] if node["id"] == "model.fct_marketing")
        link = next(each for each in body["links"] if each["from"] == "model.fct_marketing" and each["to"] == "model.dim_brands")
        for n in range(30):
            body["nodes"].append({**like, "id": f"model.fct_more_{n:02d}", "name": f"fct_more_{n:02d}", "label": f"fct_more_{n:02d}"})
            body["links"].append({**link, "from": f"model.fct_more_{n:02d}"})
        route.fulfill(response=response, json=body)
    page.route("**/api/lineage", many)
    page.goto(f"{site}/relationships")
    page.locator(".lg-stage").first.wait_for()
    # `/` focuses the box; typing lists matches with their kind; the arrows move, Enter picks
    page.keyboard.press("/")
    box = page.get_by_role("combobox", name="Find a table, metric or dashboard")
    assert box.evaluate("(node) => node === node.getRootNode().activeElement")
    page.keyboard.type("dim brands")
    rows = page.get_by_role("listbox", name="Matches").get_by_role("option")
    assert squash(rows.first.inner_text()) == "dim_brands Dimension" and rows.first.get_attribute("aria-selected") == "true"
    page.keyboard.press("Enter")
    page.locator(".lg-path-here", has_text="dim_brands").wait_for()
    assert location(page) == "/relationships?focus=model.dim_brands"
    # 34 tables join to it: six are drawn, the rest are one button that opens a list to search
    joins = page.locator(".lg-join")
    assert joins.locator(".lg-in a.lg-node").count() == 6
    more = joins.get_by_role("button", name="28 more: Joined by")
    more.click()
    pop = page.get_by_role("dialog", name="Joined by (34)")
    assert pop.locator(".lg-pop-list li").count() == 34
    pop.get_by_role("searchbox").fill("more 07")
    assert pop.locator(".lg-pop-list li:visible b").all_inner_texts() == ["fct_more_07"]
    page.keyboard.press("Escape")
    assert page.get_by_role("dialog").count() == 0
    # nothing by that name says so
    page.keyboard.press("/")
    page.keyboard.type("zzzz")
    assert "Nothing is called" in page.get_by_role("listbox", name="Matches").inner_text()
    page.keyboard.press("Escape")
    assert opened.fits() and opened.errors == []


# ---- read only, and proposing -------------------------------------------------------------------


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
