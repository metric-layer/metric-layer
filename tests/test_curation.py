"""Featured metrics and categories: catalog.yml (contract Part 12, NEW-5 and NEW-14's
categories; track PD5+).

NEW-5.6's list: curation.resolve for each precedence step (override, meta true and
false, exclude, include, glob, tag:, group:, kind:); a hidden metric is never
featured; every message of NEW-5.3 with its line; GET /metrics?featured=true and its
facets; list_metrics' and search_metrics' fields; catalog.yml edits show without a
build; a bundle carries catalog.yml and serves it. NEW-14.7's category precedence and
headings are here too. The page's own tests are tests/test_page_curation.py.
"""

from __future__ import annotations

import dataclasses
import json
import os
import textwrap
import time

import pytest

from metric_layer import catalog, curation, extensions, tools
from metric_layer.files import FileError, ProjectError
from metric_layer.workspace import MetricOverrides, Workspace

extensions.load()


def entry(name: str, **fields) -> dict:
    return {"name": name, "label": name, "kind": "simple", "tags": [], "group": None, "hidden": False,
            "metaFeatured": None, "metaCategory": None, **fields}


def resolved(entries: list[dict], text: str = "", overrides: dict | None = None) -> curation.Curation:
    settings = curation.parse(textwrap.dedent(text)) if text else curation.NONE
    return curation._resolve_all(catalog.Catalog(metrics=tuple(entries)), settings, overrides or {})


def placed(found: curation.Curation, name: str) -> tuple:
    place = found.metrics[name]
    return place.featured, place.featured_from, place.category, place.category_from


# ---- which value wins (NEW-5.2, NEW-14.2) ----------------------------------------------------------------


def test_featured_precedence():
    entries = [entry("gross_adds"), entry("spend", metaFeatured=False), entry("spend_eur", tags=["money"]),
               entry("cpa", kind="ratio"), entry("churn", group="growth_team"), entry("signups", metaFeatured=True),
               entry("old", hidden=True, metaFeatured=True)]
    found = resolved(entries, """\
        version: 1
        featured:
          include: [gross_adds, spend, spend*, kind:ratio, group:growth_team, signups]
          exclude: [spend_eur, tag:money]
    """)
    assert placed(found, "gross_adds")[:2] == (True, "catalog")  # an exact name in include
    assert placed(found, "spend")[:2] == (False, "meta")  # the metric's own meta wins over the file
    assert placed(found, "spend_eur")[:2] == (False, "catalog")  # exclude wins over include (spend*)
    assert placed(found, "cpa")[:2] == (True, "catalog") and placed(found, "churn")[:2] == (True, "catalog")
    assert placed(found, "signups")[:2] == (True, "meta")
    assert placed(found, "old")[:2] == (False, None)  # a hidden metric is never featured
    overridden = resolved(entries, "version: 1\nfeatured: all\n",
                          {"gross_adds": {"featured": False}, "spend": {"featured": True}, "old": {"featured": True}})
    assert placed(overridden, "gross_adds")[:2] == (False, "override") and placed(overridden, "spend")[:2] == (True, "override")
    assert placed(overridden, "cpa")[:2] == (True, "catalog")  # featured: all
    assert placed(overridden, "old")[:2] == (False, None)
    # An exact name in exclude beats an exact include; an exact include beats a pattern exclude.
    exact = resolved([entry("a_1"), entry("a_2")], "version: 1\nfeatured: {include: [a_1, a_2], exclude: [a_1, a_*]}\n")
    assert placed(exact, "a_1")[:2] == (False, "catalog") and placed(exact, "a_2")[:2] == (True, "catalog")
    assert placed(resolved([entry("x")], "version: 1\nfeatured: []\n"), "x")[:2] == (False, None)
    everything = resolved([entry("x"), entry("y")], "version: 1\nfeatured: {include: all, exclude: [y]}\n")
    assert placed(everything, "x")[:2] == (True, "catalog") and placed(everything, "y")[:2] == (False, "catalog")
    assert placed(resolved([entry("x")]), "x") == (False, None, "Other", None)  # no catalog.yml: nothing featured


def test_category_precedence_and_order():
    entries = [entry("gross_adds", metaCategory="Growth"), entry("spend", tags=["money"]), entry("spend_eur", tags=["money"]),
               entry("cpa", kind="ratio"), entry("churn", group="growth_team"), entry("misc"),
               entry("gone", hidden=True)]
    text = """\
        version: 1
        categories:
          Money: [tag:money]
          Ratios: [kind:ratio, spend_eur]
          Zeta: [spend*]
    """
    found = resolved(entries, text, {"misc": {"category": "Later"}})
    assert placed(found, "gross_adds")[2:] == ("Growth", "meta")
    assert placed(found, "spend")[2:] == ("Money", "catalog")  # the first category in file order among patterns
    assert placed(found, "spend_eur")[2:] == ("Ratios", "catalog")  # an exact name wins over patterns
    assert placed(found, "cpa")[2:] == ("Ratios", "catalog")
    assert placed(found, "churn")[2:] == ("Growth Team", "group")  # a dbt group, made readable
    assert placed(found, "misc")[2:] == ("Later", "override")
    # catalog.yml's order, then the others A to Z, then Other; a category nobody is in isn't shown.
    assert found.categories == ("Money", "Ratios", "Growth", "Growth Team", "Later")
    assert placed(resolved([entry("x")]), "x")[2:] == ("Other", None)
    assert resolved([entry("x")]).categories == ("Other",)
    # The list's order: categories in that order; inside one, catalog.yml's listing, then the project's.
    listed = resolved([entry("a"), entry("b"), entry("c"), entry("d")],
                      "version: 1\ncategories:\n  Second: [d]\n  First: [c, a]\n")
    assert sorted(listed.order, key=listed.order.get) == ["d", "c", "a", "b"]
    assert listed.categories == ("Second", "First", "Other")


def test_a_metrics_tag_is_its_category_with_no_file_at_all():
    entries = [entry("mrr", tags=["sales"]), entry("nps", tags=["customer_success"]), entry("tickets", tags=["customerSuccess"]),
               entry("churn", tags=["customer-success"]), entry("misc"), entry("owned", tags=["sales"], group="finance_team"),
               entry("own", tags=["sales"], metaCategory="Board")]
    found = resolved(entries)
    assert placed(found, "mrr")[2:] == ("Sales", "tag")
    assert {placed(found, name)[2] for name in ("nps", "tickets", "churn")} == {"Customer Success"}  # however it is written
    assert placed(found, "owned")[2:] == ("Finance Team", "group") and placed(found, "own")[2:] == ("Board", "meta")
    assert found.categories == ("Board", "Customer Success", "Finance Team", "Sales", "Other")  # by name, Other last


def test_which_of_several_tags():
    entries = [entry("mrr", tags=["nightly", "finance", "sales"]), entry("cpa", tags=["nightly", "marketing"]), entry("x", tags=["nightly"])]
    first = resolved(entries)
    assert placed(first, "mrr")[2] == "Finance" and placed(first, "cpa")[2] == "Marketing"  # not the tag all of them have
    assert placed(first, "x")[2] == "Nightly"  # the only one it has
    # a list puts them in order, and says which of a metric's tags counts
    listed = resolved(entries, "version: 1\ncategories: [Marketing, sales]\n")
    assert placed(listed, "mrr")[2:] == ("Sales", "tag") and listed.categories == ("Marketing", "Sales", "Nightly")
    # a mapping decides everything: a tag it doesn't name makes no category
    mapped = resolved(entries, "version: 1\ncategories:\n  Ads: [tag:marketing]\n")
    assert placed(mapped, "cpa")[2:] == ("Ads", "catalog") and placed(mapped, "mrr")[2:] == ("Other", None)


def test_a_forecast_sits_beside_the_metric_it_predicts():
    entries = [entry("sales", tags=["sales"], metaFeatured=True), entry("cpa", tags=["marketing"]), entry("predicted_sales", predicts="sales"),
               entry("predicted_cpa", predicts="cpa", metaCategory="Plans")]
    found = resolved(entries)
    assert placed(found, "predicted_sales") == (False, None, "Sales", "tag")  # its group, not its bookmark
    assert placed(found, "predicted_cpa")[2:] == ("Plans", "meta")  # unless it says otherwise
    by_name = resolved(entries, "version: 1\ncategories:\n  Money: [sales]\n  Later: [predicted_*]\n")
    assert placed(by_name, "predicted_sales")[2:] == ("Later", "catalog")
    assert placed(resolved(entries, "version: 1\ncategories:\n  Money: [sales]\n"), "predicted_sales")[2:] == ("Money", "catalog")


def test_category_names_from_groups():
    assert curation.readable("growth_team") == "Growth Team"
    assert curation.readable("finance-ops") == "Finance Ops"
    assert curation.readable("x" * 60) == "X" + "x" * 39


# ---- catalog.yml's mistakes (NEW-5.3) ------------------------------------------------------------------


@pytest.mark.parametrize("text, message", [
    ("version: 1\nfeatured: some\n", "catalog.yml, line 2\nfeatured is all, a list of metrics, or include and exclude lists."),
    ("version: 1\nfeatured: true\n", "catalog.yml, line 2\nfeatured is all, a list of metrics, or include and exclude lists."),
    ("version: 1\nfeatured: {include: [a], only: [b]}\n", "catalog.yml, line 2\nfeatured is all, a list of metrics, or include"),
    ("version: 1\ncategories:\n  Growth!!: [gross_adds]\n",
     'catalog.yml, line 3\n"Growth!!" isn\'t a category name. Use letters, digits, spaces and & - / , (at most 40).'),
    ("version: 1\ncategories:\n  " + "A" * 41 + ": [x]\n", 'catalog.yml, line 3\n"' + "A" * 41 + '" isn\'t a category name.'),
    ("version: 1\ncategories: Growth\n", "catalog.yml, line 2\ncategories maps each category to its metrics"),
    ("version: 1\ncategories: [sales, 7]\n", "catalog.yml, line 2\ncategories lists tags in the order to show them, like [sales, marketing]."),
    ("version: 1\ncategories:\n  - customer_success\n  - Customer Success\n",
     "catalog.yml, line 4\nCustomer Success is in categories twice, on lines 3 and 4. Keep one."),
    ("version: 1\ncategories:\n  Growth: gross_adds\n", "catalog.yml, line 3\nGrowth is a list of metrics and patterns"),
    ("version: 1\nfeatured: [gross_adds, 3]\n", "catalog.yml, line 2\nfeatured lists metric names and patterns as text"),
    ("version: 1\nfeatured:\n  - gross_adds\n  - colour:red\n",
     "catalog.yml, line 4\ncolour:red isn't a pattern ml knows: use a name, a glob like spend*, tag:<tag>, group:<group> or kind:<kind>."),
    ('version: 1\nfeatured: ["tag:"]\n', "catalog.yml, line 2\ntag: needs a value after the colon, like tag:growth."),
    ("version: 1\nfeatured: [tag:]\n", "catalog.yml, line 2\nfeatured lists metric names and patterns as text"),  # YAML: a mapping
    ("version: 1\ncategories:\n  Growth: [a]\n  Marketing: [b]\n  2025: [cpa]\n",
     'catalog.yml, line 5\n2025 isn\'t a category name: YAML reads it as a number. Quote it, like "2025": [gross_adds].'),
    ("version: 1\ncategories:\n  On: [cpa]\n",
     'catalog.yml, line 3\nOn isn\'t a category name: YAML reads it as true or false. Quote it, like "On": [gross_adds].'),
    ("featured: all\n", "catalog.yml, line 1\nSet version: 1 at the top of catalog.yml."),
    ("version: 2\n", "catalog.yml, line 1\nThis ml reads catalog.yml version 1, not 2."),
    ("version: 1\nfeaturd: all\n", "catalog.yml, line 2\nUnknown setting featurd. Did you mean featured?"),
    ("version: 1\ncategories:\n  Growth: [a]\n  Growth: [b]\n", "catalog.yml, line 4\nGrowth is set twice, on lines 3 and 4. Keep one."),
    ("version: 1\nfeatured: &x [a]\n", "catalog.yml, line 2\n"),  # files.load_yaml's rule: no anchors
    ("- a\n", "catalog.yml, line 1\ncatalog.yml is a mapping"),
])
def test_catalog_yml_mistakes_name_their_line(text, message):
    with pytest.raises(FileError) as found:
        curation.parse(text)
    assert str(found.value).startswith(message)


def problems_for(project, tmp_path, text: str) -> list[str]:
    from metric_layer.engine import Engine

    file = tmp_path / "catalog.yml"
    file.write_text(textwrap.dedent(text), encoding="utf-8")
    moved = dataclasses.replace(project, catalog_file=file)
    return curation.problems(moved, Engine(project.manifest, project.warehouse))


def test_checks_against_the_build(big_catalog, tmp_path):
    """The mistakes that need the metrics: a name that matches none fails the
    build, as a dashboard naming a missing metric does; a pattern that matches
    none is printed and the build goes on; a hidden metric can't be featured by
    name; one name in two categories."""
    with pytest.raises(FileError) as missing:
        problems_for(big_catalog, tmp_path, """\
            version: 1
            featured:
              - spend
              - gros_adds
        """)
    assert str(missing.value) == "catalog.yml, line 4\nNo metric named gros_adds. Did you mean gross_adds?"
    printed = problems_for(big_catalog, tmp_path, "version: 1\nfeatured: [spend, tag:no_such_tag]\ncategories:\n  X: [nothing_*]\n")
    assert printed == ["  ! catalog.yml, line 2: tag:no_such_tag matches no metric.",
                       "  ! catalog.yml, line 4: nothing_* matches no metric."]
    with pytest.raises(FileError) as hidden:
        problems_for(big_catalog, tmp_path, "version: 1\n\nfeatured: [visit_metric_003]\n")
    assert str(hidden.value) == ("catalog.yml, line 3\nvisit_metric_003 is hidden (pipeline/models/catalog_metrics.yml), so "
                                 "it can't be featured. Remove it here, or unhide it.")
    assert problems_for(big_catalog, tmp_path, "version: 1\nfeatured: {exclude: [visit_metric_003]}\n") == []
    with pytest.raises(FileError) as twice:
        problems_for(big_catalog, tmp_path, """\
            version: 1
            categories:
              Growth:
                - spend
                - gross_adds
              Marketing:
                - cpa
                - gross_adds
        """)
    assert str(twice.value) == "catalog.yml, line 8\ngross_adds is in Growth (line 5) and Marketing (line 8). Keep one."
    assert problems_for(big_catalog, tmp_path, "version: 1\ncategories:\n  A: [spend, spend]\n") == []  # one list may repeat


def test_meta_settings_are_checked():
    def dbt(meta: dict) -> dict:
        return {"metrics": {"metric.p.gross_adds": {"name": "gross_adds", "original_file_path": "models/metrics.yml",
                                                     "config": {"meta": meta}}}}

    entries = {"gross_adds": {"file": "pipeline/models/metrics.yml"}}
    curation._check_meta(dbt({"featured": True, "category": "Growth & retention"}), entries)
    with pytest.raises(ProjectError, match=r"^pipeline/models/metrics.yml: featured on gross_adds must be true or false.$"):
        curation._check_meta(dbt({"featured": "yes"}), entries)  # quoted: YAML 1.1 reads a bare yes as true
    with pytest.raises(ProjectError, match=r"category on gross_adds must be a category name. Use letters"):
        curation._check_meta(dbt({"category": "Growth!!"}), entries)


def test_ml_build_checks_catalog_yml(project_copy):
    from metric_layer.build import build

    (project_copy.root / "catalog.yml").write_text("version: 1\nfeatured: [gros_adds]\n", encoding="utf-8")
    lines: list[str] = []
    with pytest.raises(FileError, match="No metric named gros_adds. Did you mean gross_adds?"):
        build(project_copy, say=lines.append)
    assert any("✗" in line and "check" in line for line in lines)


def test_a_pattern_that_matches_nothing_is_printed_and_the_build_goes_on(project_copy, capsys):
    from metric_layer.build import build

    (project_copy.root / "catalog.yml").write_text("version: 1\nfeatured: [gross_adds, tag:finance]\n", encoding="utf-8")
    build(project_copy, say=print)
    assert "  ! catalog.yml, line 2: tag:finance matches no metric." in capsys.readouterr().out


# ---- payloads (NEW-5.4) ---------------------------------------------------------------------------------


@pytest.fixture
def ws(project):
    workspace = Workspace.for_project(project, locked=True)
    yield workspace
    workspace.close()


def test_the_template_features_four_metrics_in_three_categories(ws):
    found = catalog.metrics_route(ws)
    assert (found["all"], found["featured"], found["categories"]) == (9, 4, ["Growth", "Marketing", "Currencies"])
    assert [(m["name"], m["category"], m["featured"]) for m in found["metrics"]] == [
        ("gross_adds", "Growth", True), ("predicted_gross_adds", "Growth", True), ("gross_billings", "Growth", False),
        ("spend", "Marketing", True), ("cpa", "Marketing", True), ("channel_count", "Marketing", False),
        ("visits", "Marketing", False),
        ("spend_converted", "Currencies", False), ("exchange_rate", "Currencies", False)]
    assert {m["featuredFrom"] for m in found["metrics"] if m["featured"]} == {"catalog"}
    assert found["facets"]["featured"] == [["true", 4], ["false", 5]]
    assert found["facets"]["categories"] == [["Growth", 3], ["Marketing", 4], ["Currencies", 2]]
    assert found["projectKinds"] == ["simple", "ratio"]  # the tiles' kinds, whatever a search leaves
    assert catalog.metrics_route(ws, search="exchange rate")["facets"]["featured"] == [["true", 0], ["false", 1]]
    featured = catalog.metrics_route(ws, featured="true")
    assert [m["name"] for m in featured["metrics"]] == ["gross_adds", "predicted_gross_adds", "spend", "cpa"]
    assert featured["facets"]["featured"] == [["true", 4], ["false", 5]]  # counts ignore their own filter
    assert featured["facets"]["kinds"] == [["simple", 3], ["ratio", 1]]  # tiles follow the switch
    assert featured["facets"]["categories"] == [["Growth", 2], ["Marketing", 2]]
    growth = catalog.metrics_route(ws, category="growth")
    assert growth["total"] == 3 and {m["category"] for m in growth["metrics"]} == {"Growth"}


def test_the_tools_carry_featured_and_category(ws):
    listed = {m["name"]: m for m in tools.list_metrics(ws)["metrics"]}
    assert (listed["gross_adds"]["featured"], listed["gross_adds"]["category"]) == (True, "Growth")
    assert (listed["exchange_rate"]["featured"], listed["exchange_rate"]["category"]) == (False, "Currencies")
    search = tools.TOOLS["search_metrics"]
    assert [m["name"] for m in search(ws, "", featured=True)["metrics"]] == ["gross_adds", "predicted_gross_adds", "spend", "cpa"]
    assert [m["name"] for m in search(ws, "", featured=False, category="Growth")["metrics"]] == ["gross_billings"]
    described = tools.TOOLS["describe_metric"](ws, "spend")
    assert (described["featured"], described["featuredFrom"], described["category"], described["categoryFrom"]) == (
        True, "catalog", "Marketing", "catalog")
    assert "When a request doesn't name metrics, start with the featured ones (featured: true)." in tools.GUIDE


def test_an_override_wins_while_it_exists(ws):
    overrides = MetricOverrides({"spend": {"featured": False, "category": "Money"}})
    shown = {m["name"]: m for m in catalog.metrics_route(ws.with_overrides(overrides))["metrics"]}
    assert (shown["spend"]["featured"], shown["spend"]["featuredFrom"], shown["spend"]["category"]) == (False, "override", "Money")
    assert {m["name"]: m["featured"] for m in catalog.metrics_route(ws)["metrics"]}["spend"] is True  # the build's own


def test_catalog_yml_edits_show_without_a_build(project_copy):
    workspace = Workspace.for_project(project_copy, locked=True)
    try:
        assert catalog.metrics_route(workspace)["featured"] == 4
        file = project_copy.root / "catalog.yml"
        file.write_text("version: 1\nfeatured: [exchange_rate]\ncategories:\n  FX: [exchange_rate, spend_converted]\n",
                        encoding="utf-8")
        later = time.time() + 2
        os.utime(file, (later, later))  # a new stamp, even on a coarse clock
        found = catalog.metrics_route(workspace)
        assert found["featured"] == 1 and found["categories"] == ["FX", "Other"]
        assert [m["name"] for m in found["metrics"]][:2] == ["exchange_rate", "spend_converted"]
        file.write_text("version: 1\nfeatured: some\n", encoding="utf-8")  # a broken file features nothing
        os.utime(file, (later + 2, later + 2))
        assert catalog.metrics_route(workspace)["featured"] == 0
        file.unlink()
        assert catalog.metrics_route(workspace)["categories"] == ["Other"]
    finally:
        workspace.close()


def test_ml_yml_can_move_catalog_yml(project_copy):
    (project_copy.root / "meta").mkdir()
    (project_copy.root / "catalog.yml").rename(project_copy.root / "meta" / "list.yml")
    with open(project_copy.root / "ml.yml", "a", encoding="utf-8") as config:
        config.write("catalog: meta/list.yml\n")
    workspace = Workspace.for_project(project_copy, locked=True)
    try:
        assert curation.file_for(workspace) == (project_copy.root / "meta" / "list.yml", "meta/list.yml")
        assert catalog.metrics_route(workspace)["featured"] == 4
    finally:
        workspace.close()


def test_ml_dev_watches_a_moved_catalog_yml_like_the_default_one(project_copy, monkeypatch, capsys):
    """PD5's review, finding 11: where ml.yml's catalog: (or formats:) key puts the
    file, ml dev watches it in place of the default one: catalog-changed and a
    "reloaded" line, never pipeline/'s needs-build."""
    from types import SimpleNamespace

    from metric_layer.devserver import events
    from metric_layer.devserver.app import Context
    from metric_layer.project import load_project

    root = project_copy.root
    assert events.moved(SimpleNamespace(project=project_copy)) == {}  # the template keeps the default names
    (root / "catalog.yml").rename(root / "pipeline" / "catalog.yml")
    (root / "config").mkdir()
    (root / "config" / "formats.yml").write_text("# number formats\n", encoding="utf-8")
    with open(root / "ml.yml", "a", encoding="utf-8") as config:
        config.write("catalog: pipeline/catalog.yml\nformats: config/formats.yml\n")
    project = load_project(root)
    workspace = Workspace.for_project(project, locked=True)
    try:
        ctx = Context(workspace, project, project.name, 4000, "/api", "", True, False, True)
        assert events.moved(ctx) == {"config/formats.yml": "formats.yml", "pipeline/catalog.yml": "catalog.yml"}
        hub = events.Hub(ctx)
        sent = []
        hub.send = lambda event, data: sent.append((event, data))
        events.handle(ctx, hub, ["config/formats.yml", "pipeline/catalog.yml"])
        assert [(event, data["paths"]) for event, data in sent] == [
            ("catalog-changed", ["config/formats.yml"]), ("catalog-changed", ["pipeline/catalog.yml"])]
        assert hub.pending is None  # no "pipeline/ changed. Run ml build to apply."
        out = capsys.readouterr().out
        assert "pipeline/catalog.yml changed   reloaded" in out and "pipeline/ changed" not in out
        sent.clear()
        events.handle(ctx, hub, ["catalog.yml", "formats.yml"])  # left at the old place: not the project's files
        assert sent == [] and capsys.readouterr().out == ""

        monkeypatch.setattr(events, "INTERVAL", 0.05)
        watcher = events.Watcher(ctx, hub)
        assert {"config/formats.yml", "pipeline/catalog.yml"} <= set(events.snapshot(root, watcher.also))
        watcher.start()
        try:
            time.sleep(0.2)  # the first snapshot
            with open(root / "pipeline" / "catalog.yml", "a", encoding="utf-8") as moved_file:
                moved_file.write("# edited\n")
            deadline = time.monotonic() + 5
            while not sent and time.monotonic() < deadline:
                time.sleep(0.05)
        finally:
            watcher.stopped.set()
            watcher.join(5)
        assert [(event, data["paths"]) for event, data in sent] == [("catalog-changed", ["pipeline/catalog.yml"])]
    finally:
        workspace.close()


def test_a_bundle_carries_catalog_yml_as_the_build_saw_it(project_copy, tmp_path):
    from metric_layer.bundle import write_bundle

    folder = tmp_path / "bundle"
    write_bundle(project_copy, folder)
    assert (folder / "catalog.yml").read_text(encoding="utf-8") == (project_copy.root / "catalog.yml").read_text(encoding="utf-8")
    (project_copy.root / "catalog.yml").write_text("version: 1\nfeatured: []\n", encoding="utf-8")  # after the bundle
    workspace = Workspace.for_bundle(folder)
    try:
        assert curation.file_for(workspace)[0] == folder / "catalog.yml"
        assert catalog.metrics_route(workspace)["featured"] == 4
    finally:
        workspace.close()


def test_the_template_ships_catalog_yml():
    from metric_layer.scaffold import TEMPLATE

    settings = curation.parse((TEMPLATE / "catalog.yml").read_text(encoding="utf-8"))
    assert [p.text for p in settings.include] == ["gross_adds", "spend", "cpa", "predicted_gross_adds"]
    assert [name for name, _, _ in settings.categories] == ["Growth", "Marketing", "Currencies"]


def test_resolve_reads_the_catalog_once_per_change(ws, monkeypatch):
    first = curation.resolve(ws)
    assert curation.resolve(ws) is first  # cached for the catalog, the file and the overrides
    calls = []
    monkeypatch.setattr(curation, "_resolve_all", lambda *a: calls.append(a) or first)
    curation.resolve(ws.with_overrides(MetricOverrides({"cpa": {"featured": False}})))
    assert len(calls) == 1
    assert json.dumps(sorted(first.order.items()))  # plain values, for anything that serializes it



def test_globs_and_pattern_excludes_decide_on_their_own():
    """Review: a glob that never matched, or a pattern exclude that was dropped, must fail a test."""
    entries = [entry("spend_eur"), entry("spend_usd"), entry("cpa", kind="ratio"), entry("gross_adds")]
    found = resolved(entries, """\
        version: 1
        featured: {include: [spend*, kind:ratio], exclude: ["*_eur"]}
        categories:
          Money: [spend*]
    """)
    assert placed(found, "spend_usd") == (True, "catalog", "Money", "catalog")  # the glob alone features and places it
    assert placed(found, "spend_eur") == (False, "catalog", "Money", "catalog")  # the pattern exclude alone keeps it out
    assert placed(found, "cpa")[:2] == (True, "catalog") and placed(found, "gross_adds")[:2] == (False, None)
    tagged = resolved([entry("a", tags=["finance"]), entry("b", tags=["finance", "draft"])],
                      "version: 1\nfeatured: {include: [tag:finance], exclude: [tag:draft]}\n")
    assert placed(tagged, "a")[:2] == (True, "catalog") and placed(tagged, "b")[:2] == (False, "catalog")


def test_other_from_catalog_yml_keeps_its_place_once():
    """Review, finding 8: a category named Other in catalog.yml is listed once, where the file puts it."""
    found = resolved([entry("a"), entry("b"), entry("c")], "version: 1\ncategories:\n  Other: [a]\n  Growth: [b]\n")
    assert found.categories == ("Other", "Growth")
    assert sorted(found.order, key=found.order.get) == ["a", "c", "b"]  # unplaced c joins Other, first


def test_every_catalog_yml_edit_shows_at_once(project_copy):
    """Review, finding 1: many edits in a row, each read again and each shown, with
    no answer from an older version of the file (an old cache entry must never be
    taken for a new one)."""
    workspace = Workspace.for_project(project_copy, locked=True)
    file = project_copy.root / "catalog.yml"
    names = ["gross_adds", "spend", "cpa", "gross_billings", "channel_count", "exchange_rate", "spend_converted"]
    try:
        for edit in range(40):
            featured = names[edit % len(names)]
            file.write_text(f"version: 1\nfeatured: [{featured}]\ncategories:\n  Cat {edit}: [{featured}]\n",
                            encoding="utf-8")
            later = time.time() + 2 * (edit + 1)
            os.utime(file, (later, later))
            found = catalog.metrics_route(workspace, featured="true")
            assert [m["name"] for m in found["metrics"]] == [featured], edit
            assert found["categories"][0] == f"Cat {edit}", edit
            assert tools.list_metrics(workspace)["metrics"][0]["category"] in (f"Cat {edit}", "Other")
    finally:
        workspace.close()


def test_the_caches_live_as_long_as_the_catalog(ws):
    """Review, finding 12: the search index and the placements are kept on the
    catalog, so nothing outside load()'s cache keeps an old catalog alive."""
    import gc
    import weakref

    loaded = catalog.load(ws)
    catalog.search(ws, "spend")
    assert "_search_index" in loaded.__dict__ and "_curations" in loaded.__dict__
    copy = catalog.Catalog(metrics=loaded.metrics, models=loaded.models)
    curation.resolve(ws, catalog=copy)
    catalog._index(copy)
    gone = weakref.ref(copy)
    del copy
    gc.collect()
    assert gone() is None
