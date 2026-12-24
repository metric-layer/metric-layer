"""Relationships: the map, links, dimensions and suggestions, written into dbt's YAML
(contract Part 11, D15; track PD6). The page's own tests are tests/test_page_relationships.py.

D15.6's list, and where each is:
- apply_to_text on both styles keeps every other byte, and the template's files round-trip
  byte for byte before any change (V25): the first section;
- link, add a table, dimensions, unlink: the first section, in both styles;
- refusals: a non-unique target, an unknown column, a bad name, a stale baseSha;
- the checks' SQL quoting with odd but valid names ("Order Date", "Brand Name");
- suggestions on a fixture (tests/fixtures/pd6: dim_channel_groups, odd_orders);
- the next build exposes the new dimensions (a link saved the way ml dev saves it);
- labels holding {{ env_var('X') }} or {% do run_query('select 1') %} refused with the
  sentence, in apply_to_text and (once PD4 fills it) plans.apply_rows;
- the alias-bomb fixture and a 101 KB file refused before ruamel reads them;
- a file with CRLF line endings round-trips with CRLF kept.
Also: every output passes yamlformat.assert_formatted (Part 12, NEW-21.7), and the checks and
suggestions reach DuckDB only through Warehouse.query (rule 21, V51).
"""

from __future__ import annotations

import difflib
import json
import re
import shutil
from pathlib import Path

import pytest
import yaml

from metric_layer import extensions, relationships, yamlio
from metric_layer.build import build
from metric_layer.dashboard_api import BadRequest, NotFound
from metric_layer.files import FileError, ProjectError
from metric_layer.project import Project, load_project
from metric_layer.scaffold import TEMPLATE, create_project
from metric_layer.workspace import FileStore, Workspace
from metric_layer.yamlformat import assert_formatted

extensions.load()

FIXTURES = Path(__file__).parent / "fixtures" / "pd6"
MODELS = TEMPLATE / "pipeline" / "models"
METRICS_YML = (MODELS / "metrics.yml").read_bytes().decode("utf-8")
LEGACY = (FIXTURES / "legacy.yml").read_bytes().decode("utf-8")
BASE = "http://127.0.0.1:4000"

GROUP_LINK = {"kind": "link", "from": {"model": "fct_marketing", "column": "group_name"},
              "to": {"model": "dim_channel_groups", "column": "group_name"}, "entity": "channel_group",
              "addSemanticModel": {"name": "channel_groups", "dimensions": [{"column": "owner", "label": "Owner"}]}}


def lines_changed(before: str, after: str) -> tuple[list[str], list[str]]:
    """(removed lines, added lines) between two texts."""
    removed, added = [], []
    for line in difflib.ndiff(before.splitlines(), after.splitlines()):
        if line.startswith("- "):
            removed.append(line[2:])
        elif line.startswith("+ "):
            added.append(line[2:])
    return removed, added


# ---- what ml writes: both styles, every other byte kept (D15.2) ------------------------------------------------


def test_v25_ruamel_gives_the_template_and_older_files_back_byte_for_byte():
    """V25: yamlio (ruamel) round-trips the template's metrics.yml and fx.yml, the older
    semantic_models: fixture and metric-flow's legacy tutorial, byte for byte."""
    for path in (MODELS / "metrics.yml", MODELS / "fx.yml", FIXTURES / "legacy.yml",
                 Path(__file__).parent / "fixtures" / "format" / "legacy_tutorial.yml"):
        text = path.read_bytes().decode("utf-8")
        assert yamlio.dump(yamlio.load(text, path.name)) == text, path.name


def test_a_link_to_a_new_table_writes_its_lines_and_nothing_else():
    after = relationships.apply_to_text(METRICS_YML, GROUP_LINK, "models", create=["dim_channel_groups"],
                                        name="pipeline/models/metrics.yml")
    removed, added = lines_changed(METRICS_YML, after)
    assert removed == []
    assert added == ["      - name: group_name", "        entity: {type: foreign, name: channel_group}", "",
                     "  - name: dim_channel_groups", "    semantic_model: {enabled: true, name: channel_groups}",
                     "    columns:", "      - name: group_name", "        entity: {type: primary, name: channel_group}",
                     "      - name: owner", "        dimension: {type: categorical, label: Owner}"]
    # the source's lines sit after its last column, before its metrics
    assert "dimension: {type: time}\n      - name: group_name\n        entity: {type: foreign, name: channel_group}\n" \
           "    metrics:\n" in after
    assert_formatted(after, "dbt")
    # the CC1 sample: both models in one file, each side's entity
    sample = ("version: 2\nmodels:\n  - name: fct_orders\n    semantic_model: {enabled: true}\n    columns:\n"
              "      - name: order_id\n        entity: {type: primary, name: order}\n      - name: customer_id\n\n"
              "  - name: dim_customers\n    semantic_model: {enabled: true}\n    columns:\n      - name: customer_id\n")
    change = {"kind": "link", "from": {"model": "fct_orders", "column": "customer_id"},
              "to": {"model": "dim_customers", "column": "customer_id"}, "entity": "customer"}
    written = relationships.apply_to_text(sample, change, "models")
    assert lines_changed(sample, written) == ([], ["        entity: {type: foreign, name: customer}",
                                                   "        entity: {type: primary, name: customer}"])
    assert_formatted(written, "dbt")


def test_a_target_with_a_key_already_gets_a_unique_entity():
    change = {"kind": "link", "from": {"model": "fct_marketing", "column": "group_name"},
              "to": {"model": "dim_channels", "column": "group_name"}, "entity": "channel_group"}
    after = relationships.apply_to_text(METRICS_YML, change, "models")
    assert lines_changed(METRICS_YML, after) == ([], [
        "      - name: group_name", "        entity: {type: foreign, name: channel_group}",
        "      - name: group_name", "        entity: {type: unique, name: channel_group}"])
    assert_formatted(after, "dbt")


def test_unlink_takes_away_the_entity_line_only():
    """The board's Remove a link: "1 line removed". A column entry stays: ml never removes
    or rewrites other entries (D15.2), even one it wrote for the link."""
    brand = {"kind": "unlink", "from": {"model": "fct_marketing", "column": "brand_name"}}
    assert lines_changed(METRICS_YML, relationships.apply_to_text(METRICS_YML, brand)) == (
        ["        entity: {type: foreign, name: brand}"], [])
    one_side = relationships.apply_to_text(METRICS_YML, GROUP_LINK, "models", only=["fct_marketing"])
    unlink = {"kind": "unlink", "from": {"model": "fct_marketing", "column": "group_name"}}
    assert lines_changed(METRICS_YML, relationships.apply_to_text(one_side, unlink, "models")) == (
        [], ["      - name: group_name"])
    linked = relationships.apply_to_text(LEGACY, {"kind": "link", "from": {"model": "fct_orders", "column": "customer_id"},
                                                  "to": {"model": "dim_customers", "column": "customer_id"},
                                                  "entity": "customer"}, "semantic_models")
    assert relationships.apply_to_text(linked, {"kind": "unlink", "from": {"model": "fct_orders",
                                                                           "column": "customer_id"}}) == LEGACY
    # a column with more to say keeps its entry: only the entity line goes
    described = METRICS_YML.replace("      - name: date\n        granularity: day\n        dimension: {type: time}\n    metrics:",
                                    "      - name: date\n        granularity: day\n        dimension: {type: time}\n"
                                    "      - name: group_name\n        description: The channel's group.\n"
                                    "        entity: {type: foreign, name: channel_group}\n    metrics:", 1)
    assert described != METRICS_YML
    removed, added = lines_changed(described, relationships.apply_to_text(described, unlink, "models"))
    assert (removed, added) == (["        entity: {type: foreign, name: channel_group}"], [])


def test_the_older_style_gets_list_items_like_its_neighbours():
    change = {"kind": "link", "from": {"model": "fct_orders", "column": "customer_id"},
              "to": {"model": "dim_customers", "column": "customer_id"}, "entity": "customer"}
    after = relationships.apply_to_text(LEGACY, change, "semantic_models", name="models/legacy.yml")
    assert lines_changed(LEGACY, after) == ([], ["      - name: customer", "        type: foreign",
                                                 "        expr: customer_id"])
    assert "      # the store each order came from\n      - name: store\n        type: foreign\n        expr: store_id\n" \
           "      - name: customer\n" in after
    assert_formatted(after, "dbt")
    # expose a dimension, then take it away: the file comes back
    add = {"kind": "dimensions", "model": "dim_customers", "add": [{"column": "city", "label": "City"}]}
    exposed = relationships.apply_to_text(LEGACY, add)
    assert lines_changed(LEGACY, exposed) == ([], ["      - name: city", "        label: City",
                                                   "        type: categorical"])
    assert_formatted(exposed, "dbt")
    removed = {"kind": "dimensions", "model": "dim_customers", "remove": ["city"]}
    assert relationships.apply_to_text(exposed, removed) == LEGACY
    # a date column is a time dimension, by day
    timed = relationships.apply_to_text(LEGACY, {"kind": "dimensions", "model": "dim_customers",
                                                 "add": [{"column": "signed_up_on", "type": "time"}]})
    assert lines_changed(LEGACY, timed)[1] == ["      - name: signed_up_on", "        type: time", "        type_params:",
                                               "          time_granularity: day"]
    # add a table: a new semantic_models: item, after a blank line as between the others
    table = {"kind": "dimensions", "model": "dim_stores", "add": [{"column": "region", "label": "Region"}],
             "addSemanticModel": {"name": "stores", "entity": "store", "key": "store_id"}}
    added = relationships.apply_to_text(LEGACY, table, "semantic_models", create=["dim_stores"])
    assert lines_changed(LEGACY, added) == ([], ["", "  - name: stores", "    model: ref('dim_stores')", "    entities:",
                                                 "      - name: store", "        type: primary", "        expr: store_id",
                                                 "    dimensions:", "      - name: region", "        label: Region",
                                                 "        type: categorical"])
    assert_formatted(added, "dbt")


def test_add_a_table_and_expose_and_remove_dimensions_in_the_new_style():
    table = {"kind": "dimensions", "model": "dim_channel_groups", "addSemanticModel": {
        "name": "channel_groups", "entity": "channel_group", "key": "group_name"},
        "add": [{"column": "owner", "label": "Owner"}, {"column": "group_code"}]}
    added = relationships.apply_to_text(METRICS_YML, table, "models", create=["dim_channel_groups"])
    assert lines_changed(METRICS_YML, added)[1] == [
        "", "  - name: dim_channel_groups", "    semantic_model: {enabled: true, name: channel_groups}", "    columns:",
        "      - name: group_name", "        entity: {type: primary, name: channel_group}", "      - name: owner",
        "        dimension: {type: categorical, label: Owner}", "      - name: group_code",
        "        dimension: {type: categorical}"]
    assert_formatted(added, "dbt")
    expose = {"kind": "dimensions", "model": "dim_channels", "add": [{"column": "channel_id", "label": "Channel id"}]}
    exposed = relationships.apply_to_text(METRICS_YML, expose)
    assert lines_changed(METRICS_YML, exposed) == ([], ["      - name: channel_id",
                                                        "        dimension: {type: categorical, label: Channel id}"])
    assert_formatted(exposed, "dbt")
    hidden = relationships.apply_to_text(exposed, {"kind": "dimensions", "model": "dim_channels",
                                                   "remove": ["channel_id"]})
    assert lines_changed(METRICS_YML, hidden) == ([], ["      - name: channel_id"])
    # a dimension written under derived_semantics goes from there; the last one takes the block with it
    group = relationships.apply_to_text(METRICS_YML, {"kind": "dimensions", "model": "dim_channels",
                                                      "remove": ["group_name"]})
    assert lines_changed(METRICS_YML, group) == (
        ["        - {name: group_name, type: categorical, expr: group_name, label: Channel group}"], [])
    brands = relationships.apply_to_text(METRICS_YML, {"kind": "dimensions", "model": "dim_brands",
                                                       "remove": ["brand_name"]})
    assert lines_changed(METRICS_YML, brands) == (
        ["    derived_semantics:", "      dimensions:",
         "        - {name: name, type: categorical, expr: brand_name, label: Brand}"], [])
    assert_formatted(group, "dbt") is None and assert_formatted(brands, "dbt") is None


def test_a_first_list_item_goes_with_its_comment_and_the_next_keeps_its_own():
    first = relationships.apply_to_text(METRICS_YML, {"kind": "dimensions", "model": "dim_channels",
                                                      "remove": ["channel_name"]})
    assert lines_changed(METRICS_YML, first) == (
        ["        - {name: name, type: categorical, expr: channel_name, label: Channel}"], [])
    older = ("version: 2\nsemantic_models:\n  - name: orders\n    model: ref('fct_orders')\n    entities:\n"
             "      # the customer who ordered\n      - name: customer\n        type: foreign\n        expr: customer_id\n\n"
             "      # each order\n      - name: order\n        type: primary\n        expr: order_id\n")
    after = relationships.apply_to_text(older, {"kind": "unlink", "from": {"model": "fct_orders", "column": "customer_id"}})
    assert after == ("version: 2\nsemantic_models:\n  - name: orders\n    model: ref('fct_orders')\n    entities:\n"
                     "      # each order\n      - name: order\n        type: primary\n        expr: order_id\n")
    assert_formatted(first, "dbt") is None and assert_formatted(after, "dbt") is None


def test_a_crlf_file_keeps_its_line_endings(crlf_metrics_yml):
    text = crlf_metrics_yml.read_bytes().decode("utf-8")
    assert text.count("\r\n") == METRICS_YML.count("\n")
    after = relationships.apply_to_text(text, GROUP_LINK, "models", only=["fct_marketing"])
    assert after.count("\n") == after.count("\r\n") == METRICS_YML.count("\n") + 2
    assert after.replace("\r\n", "\n") == relationships.apply_to_text(METRICS_YML, GROUP_LINK, "models",
                                                                      only=["fct_marketing"])


# ---- refusals: rule 22's labels, dbt's names, unsafe files --------------------------------------------------------


@pytest.mark.parametrize("label", ["Country {{ env_var('FAKE_SECRET','none') }}", "{% do run_query('select 1') %}",
                                   "a {# comment #}"])
def test_labels_holding_template_tags_are_refused(label):
    change = {"kind": "dimensions", "model": "dim_channels", "add": [{"column": "channel_id", "label": label}]}
    with pytest.raises(BadRequest) as refused:
        relationships.apply_to_text(METRICS_YML, change)
    assert str(refused.value) == "Labels can't contain {{ or {%."
    link = {**GROUP_LINK, "addSemanticModel": {"name": "channel_groups", "dimensions": [{"column": "owner",
                                                                                         "label": label}]}}
    with pytest.raises(BadRequest, match=re.escape("Labels can't contain {{ or {%.")):
        relationships.apply_to_text(METRICS_YML, link, create=["dim_channel_groups"])


def test_labels_are_one_short_line():
    for label, message in (("x" * 81, "Labels are at most 80 characters."), ("Two\nlines", "A label is one line."),
                           (7, "A label is text.")):
        with pytest.raises(BadRequest) as refused:
            relationships.parse_change({"kind": "dimensions", "model": "m", "add": [{"column": "c", "label": label}]})
        assert str(refused.value) == message
    assert relationships.label("x" * 80) == "x" * 80 and relationships.label("  ") is None


def test_plans_apply_rows_refuses_the_same_labels():
    """D15.4: plans.apply_rows checks rule 22 too (PD4's module; skipped while it is the stub)."""
    from metric_layer import plans

    if getattr(plans, "STUB", None):
        pytest.skip("plans.apply_rows is PD4's and isn't filled in yet")
    with pytest.raises(ProjectError, match=re.escape("{{")):
        plans.apply_rows("date,value\n2026-12-01,1\n", [{"date": "2026-12-01", "label": "{{ env_var('X') }}"}])


@pytest.mark.parametrize("name", ["Customer", "customer__id", "1st", "has space", "ends_", "", "x" * 251, None])
def test_names_follow_dbts_rules(name):
    change = {**GROUP_LINK, "entity": name}
    if name is None:
        return  # no name: ml picks one (test_a_check_counts_with_two_queries)
    with pytest.raises(BadRequest, match="can't be an entity's name: use lowercase letters, digits and _"):
        relationships.parse_change(change)
    with pytest.raises(BadRequest, match="can't be a semantic model's name"):
        relationships.parse_change({**GROUP_LINK, "addSemanticModel": {"name": name or "Bad Name"}})


def test_words_yaml_would_read_as_something_else_are_quoted():
    change = {"kind": "dimensions", "model": "dim_channels", "add": [
        {"column": "channel_id", "label": "yes"}, {"column": "group_code", "label": "1e3"}, {"column": "on_air",
                                                                                            "label": "null"}]}
    after = relationships.apply_to_text(METRICS_YML, change)
    assert "label: 'yes'" in after and "label: '1e3'" in after and "label: 'null'" in after
    data = yaml.safe_load(after)  # dbt reads YAML 1.1 with PyYAML
    channels = next(m for m in data["models"] if m["name"] == "dim_channels")
    assert [c["dimension"]["label"] for c in channels["columns"][1:]] == ["yes", "1e3", "null"]
    assert_formatted(after, "dbt")
    linked = relationships.apply_to_text(METRICS_YML, {**GROUP_LINK, "entity": "on"}, only=["fct_marketing"])
    assert "entity: {type: foreign, name: 'on'}" in linked


def test_anchors_and_files_over_100_kb_are_refused_before_ruamel_reads_them(alias_bomb, monkeypatch):
    def ruamel(*args, **kwargs):
        raise AssertionError("ruamel read the file")

    monkeypatch.setattr(yamlio, "load", ruamel)
    with pytest.raises(FileError) as refused:
        relationships.apply_to_text(alias_bomb, GROUP_LINK, name="pipeline/models/bomb.yml")
    assert str(refused.value) == ("pipeline/models/bomb.yml, line 3\nThis file uses YAML anchors or aliases (& and *), "
                                  "so ml can't edit it safely. Write the values out, or edit it by hand.")
    big = METRICS_YML + "# padding\n" * (101 * 1024 // 10)
    assert len(big.encode("utf-8")) > 101 * 1024
    with pytest.raises(ProjectError) as refused:
        relationships.apply_to_text(big, GROUP_LINK, name="pipeline/models/metrics.yml")
    assert str(refused.value) == ("pipeline/models/metrics.yml is over 100 KB, so ml won't edit it. Split it, or edit "
                                  "it by hand.")


def test_links_that_dont_fit_the_tables_are_refused():
    unmodelled = {"kind": "link", "from": {"model": "dim_channel_groups", "column": "group_name"},
                  "to": {"model": "dim_channels", "column": "group_name"}, "entity": "channel_group"}
    text = METRICS_YML + "\n  - name: dim_channel_groups\n    columns:\n      - name: group_name\n"
    with pytest.raises(ProjectError, match="dim_channel_groups isn't in the semantic layer yet. Add it as a table first."):
        relationships.apply_to_text(text, unmodelled, only=["dim_channel_groups"])
    again = {"kind": "link", "from": {"model": "fct_marketing", "column": "brand_name"},
             "to": {"model": "dim_channels", "column": "channel_name"}, "entity": "channel"}
    with pytest.raises(ProjectError, match=r"fct_marketing.brand_name is already the brand entity \(foreign\)"):
        relationships.apply_to_text(METRICS_YML, again, only=["fct_marketing"])
    twice = {"kind": "link", "from": {"model": "fct_marketing", "column": "group_name"},
             "to": {"model": "dim_channels", "column": "channel_name"}, "entity": "channel"}
    with pytest.raises(ProjectError, match="fct_marketing already has the channel entity"):
        relationships.apply_to_text(METRICS_YML, twice, only=["fct_marketing"])
    with pytest.raises(ProjectError, match="doesn't link to another table"):
        relationships.apply_to_text(METRICS_YML, {"kind": "unlink", "from": {"model": "fct_marketing",
                                                                             "column": "fact_id"}})
    with pytest.raises(ProjectError, match="no longer describes dim_channel_groups"):
        relationships.apply_to_text(METRICS_YML, GROUP_LINK)  # not told to make its entry
    with pytest.raises(ProjectError, match="isn't a plain column name"):
        relationships.apply_to_text(METRICS_YML, {"kind": "dimensions", "model": "dim_channels",
                                                  "add": [{"column": "Order Date"}]})
    with pytest.raises(BadRequest, match="dim_channels already has a dimension called name"):
        relationships.apply_to_text(METRICS_YML, {"kind": "dimensions", "model": "dim_channels",
                                                  "add": [{"column": "channel_id", "name": "name"}]})
    with pytest.raises(ProjectError, match="dim_channels.group_name is a dimension already."):
        relationships.apply_to_text(METRICS_YML, {"kind": "dimensions", "model": "dim_channels",
                                                  "add": [{"column": "group_name"}]})
    with pytest.raises(BadRequest, match="A column can't link to itself."):
        relationships.parse_change({"kind": "link", "from": {"model": "a", "column": "b"},
                                    "to": {"model": "a", "column": "b"}})
    with pytest.raises(BadRequest, match="A change's kind is link, dimensions or unlink."):
        relationships.parse_change({"kind": "merge"})


def test_model_names_are_dbts_before_anything_reaches_the_yaml():
    for model in ("x'); drop table y; --", "{{ env_var('X') }}", "two words", "", None, "a" * 201):
        with pytest.raises(BadRequest, match="is a model's name, like fct_orders."):
            relationships.parse_change({"kind": "unlink", "from": {"model": model, "column": "id"}})
        with pytest.raises(BadRequest, match="model is a model's name"):
            relationships.parse_change({"kind": "dimensions", "model": model, "add": ["id"]})
    assert relationships.parse_change({"kind": "unlink", "from": {"model": "orders.v2", "column": "id"}}).source.model \
        == "orders.v2"


def test_suggestions_stay_quick_with_hundreds_of_tables(monkeypatch):
    """500 tables of 30 columns that share ten _id columns: 2.5 million pairs, of which ml makes only the
    few it asks the warehouse about (20 queries at most). CPU time, which other work on the computer
    doesn't stretch as it does the clock: about 0.01 s, and 1.4 to 6 s when every pair was made and sorted."""
    import time

    import pandas as pd

    from metric_layer import catalog

    models = []
    for index in range(500):
        columns = [{"name": f"key_{k}_id", "type": "INTEGER"} for k in range(10)]
        columns += [{"name": f"value_{k}", "type": "DOUBLE"} for k in range(20)]
        models.append({"name": f"table_{index}", "relation": f'"main"."table_{index}"', "semanticModel": f"sm_{index}",
                       "entities": [], "columns": columns, "parents": []})
    monkeypatch.setattr(catalog, "load", lambda ws: catalog.Catalog(metrics=(), models=tuple(models)))

    class Warehouse:
        dialect = "duckdb"
        calls = 0

        def query(self, sql, params=(), limits=None, **kwargs):
            Warehouse.calls += 1
            return pd.DataFrame([[10, 10, 0, 100, 0]])

    class Ws:
        warehouse = Warehouse()
        limits = None

    started = time.process_time()
    found = relationships.suggestions(Ws())
    assert time.process_time() - started < 1
    assert Warehouse.calls == found["queries"] == relationships.SUGGESTION_QUERIES and found["stopped"] is True


# ---- which files: neighbours, new files, files ml writes itself ---------------------------------------------------


def test_a_new_entry_goes_beside_its_neighbours_or_into_a_new_file():
    columns = [{"name": "id", "type": "integer"}, {"name": "region", "type": "varchar"}]
    lonely = {"name": "lonely", "sqlFile": "pipeline/models/marts/lonely.sql", "columns": columns, "parents": []}
    near = {"name": "near", "sqlFile": "pipeline/models/near.sql", "columns": columns, "parents": ["dim_b"]}
    models = [{"name": n, "sqlFile": f"pipeline/models/{n}.sql", "yamlFile": f"pipeline/models/{y}.yml",
               "style": "models", "entities": [], "columns": columns, "parents": []}
              for n, y in (("fct_a", "a"), ("fct_c", "a"), ("dim_b", "b"))]
    found = {"models": models, "unmodelled": [lonely, near]}
    table = {"kind": "dimensions", "model": "lonely", "addSemanticModel": {"name": "lonely", "entity": "lonely",
                                                                          "key": "id"}}
    assert relationships.plan_files(found, table) == [
        relationships.FileEdit("pipeline/models/marts/_lonely.yml", ("lonely",), ("lonely",), "models")]
    # the file describing what it's made from wins over the busier one
    assert relationships.plan_files(found, {**table, "model": "near"})[0].path == "pipeline/models/b.yml"
    # a link puts the new table's entry beside the other table's
    link = {"kind": "link", "from": {"model": "fct_a", "column": "region"}, "to": {"model": "near", "column": "id"},
            "entity": "near"}
    assert [e.path for e in relationships.plan_files(found, link)] == ["pipeline/models/a.yml"]
    # in an older project, the new table is a semantic_models: item beside the table it links to
    older = {"models": [{**models[0], "style": "semantic_models"}, *models[1:]], "unmodelled": [lonely, near]}
    assert relationships.plan_files(older, link) == [
        relationships.FileEdit("pipeline/models/a.yml", ("fct_a", "near"), ("near",), "semantic_models")]
    written = relationships.apply_to_text("", table, "models", create=["lonely"])
    assert written == ("version: 2\nmodels:\n  - name: lonely\n    semantic_model: {enabled: true, name: lonely}\n"
                       "    columns:\n      - name: id\n        entity: {type: primary, name: lonely}\n")
    assert_formatted(written, "dbt")
    generated = {"models": [{**models[0], "yamlFile": "pipeline/models/predictions/_predictions.yml"}],
                 "unmodelled": []}
    with pytest.raises(ProjectError, match="ml writes pipeline/models/predictions/_predictions.yml at each build"):
        relationships.plan_files(generated, {"kind": "unlink", "from": {"model": "fct_a", "column": "id"}})
    with pytest.raises(ProjectError, match="in another repository"):
        relationships.plan_files({"models": [{**models[0], "yamlFile": "acme/dbt:models/a.yml"}], "unmodelled": []},
                                 {"kind": "unlink", "from": {"model": "fct_a", "column": "id"}})


# ---- against the data: the fixture project, built once ---------------------------------------------------------


@pytest.fixture(scope="module")
def pd6_project(tmp_path_factory) -> Project:
    """The template plus tests/fixtures/pd6/models: dim_channel_groups (not in the semantic
    layer; fct_marketing.group_name matches it) and odd_orders ("Brand Name", "Order Date")."""
    root = create_project(tmp_path_factory.mktemp("pd6") / "demo")
    for sql in sorted((FIXTURES / "models").glob("*.sql")):
        shutil.copy(sql, root / "pipeline" / "models" / sql.name)
    loaded = load_project(root)
    lines: list[str] = []
    build(loaded, say=lines.append)
    assert any("✓ 1/" in line and "pipeline" in line for line in lines), lines  # 1/3, or 1/4 with exports
    return loaded


@pytest.fixture
def pd6_copy(pd6_project, tmp_path) -> Project:
    root = tmp_path / "demo"
    shutil.copytree(pd6_project.root, root, ignore=shutil.ignore_patterns(".lock", "building"))
    return load_project(root)


@pytest.fixture
def ws(pd6_project):
    workspace = Workspace.for_project(pd6_project, locked=True)
    yield workspace
    workspace.close()


def test_the_map(ws):
    found = relationships.map(ws)
    assert {m["name"] for m in found["models"]} == {"fct_marketing", "fct_spend_fx", "fct_exchange_rates",
                                                    "fct_predicted_gross_adds", "fct_site_visits", "dim_brands",
                                                    "dim_channels", "dim_currencies"}  # PD1 added site visits
    marketing = next(m for m in found["models"] if m["name"] == "fct_marketing")
    assert (marketing["semanticModel"], marketing["yamlFile"], marketing["style"], marketing["tableType"]) == (
        "marketing", "pipeline/models/metrics.yml", "models", "fact")
    assert {"name": "brand", "type": "foreign", "column": "brand_name"} in marketing["entities"]
    assert {"name": "brand_name", "type": "VARCHAR", "entity": "brand"} in marketing["columns"]
    assert "gross_adds" in marketing["metrics"] and "dim_channels" in marketing["parents"]
    assert {"from": {"model": "fct_marketing", "column": "brand_name"}, "to": {"model": "dim_brands", "column": "brand_name"},
            "entity": "brand", "kind": "many_to_one"} in found["links"]
    assert len(found["links"]) == 8 and {link["kind"] for link in found["links"]} == {"many_to_one"}
    assert {"from": {"model": "fct_site_visits", "column": "brand_name"}, "to": {"model": "dim_brands",
            "column": "brand_name"}, "entity": "brand", "kind": "many_to_one"} in found["links"]
    unmodelled = {m["name"] for m in found["unmodelled"]}
    assert unmodelled == {"dim_channel_groups", "odd_orders"}  # models only: no time spine, no seeds
    assert {(m["name"], m["resourceType"]) for m in found["notAddable"]} >= {("sample_brands", "seed"),
                                                                            ("sample_channels", "seed")}
    assert found["dangling"] == []
    # catalog.json says where each semantic model is written (an older project's can be in another file)
    from metric_layer import catalog

    model = catalog.load(ws).model("fct_marketing")
    assert (model["semanticModelFile"], model["parents"]) == ("pipeline/models/metrics.yml",
                                                              ["dim_brands", "dim_channels"])
    assert relationships._yaml_file({"semanticModelFile": "pipeline/models/sm.yml",
                                     "yamlFile": "pipeline/models/models.yml"}) == "pipeline/models/sm.yml"


def test_catalog_tells_the_two_styles_apart():
    """catalog.json's style: an older semantic model has measures or lives in another file
    than its model's properties; dbt's current style is on the model's own entry."""
    from metric_layer.catalog import _style

    assert _style("orders", [{"name": "revenue"}], "models/orders.yml", "models/orders.yml") == "semantic_models"
    assert _style("customers", [], "models/semantic_models.yml", "models/customers.yml") == "semantic_models"
    assert _style("customers", [], "models/semantic_models.yml", None) == "semantic_models"
    assert _style("marketing", [], "models/metrics.yml", "models/metrics.yml") == "models"
    assert _style(None, [], None, "models/metrics.yml") is None


def test_a_check_counts_with_two_queries(ws):
    asked = {"from": {"model": "fct_marketing", "column": "group_name"},
             "to": {"model": "dim_channel_groups", "column": "group_name"}}
    found = relationships.check(ws, asked)
    assert (found["toUnique"], found["unmatched"], found["nulls"], found["typeMatch"]) == (True, 0, 0, True)
    assert found["fromRows"] == 32000 and found["toValues"] == found["toRows"] > 1
    assert (found["entity"], found["types"], found["warnings"], found["queries"]) == ("group", ["foreign", "primary"], [], 2)
    assert found["summary"] == (f"dim_channel_groups.group_name is unique ({found['toValues']} values). Every "
                                "fct_marketing row with a group_name has a match.")
    assert found["newDimensions"] == {"marketing": []}
    with_dimensions = relationships.check(ws, {**asked, "entity": "channel_group", "addSemanticModel": {
        "name": "channel_groups", "dimensions": [{"column": "owner"}]}})
    assert with_dimensions["entity"] == "channel_group"
    assert with_dimensions["newDimensions"] == {"marketing": ["channel_group__owner"]}
    known = relationships.check(ws, {"from": {"model": "odd_orders", "column": "Brand Name"},
                                     "to": {"model": "dim_brands", "column": "brand_name"}})
    assert (known["entity"], known["types"], known["newDimensions"]) == ("brand", ["foreign", "primary"],
                                                                         {"odd_orders": ["brand__name"]})


def test_checks_quote_odd_but_valid_names(ws, monkeypatch):
    seen = []
    real = ws.warehouse.query

    def recording(sql, params=(), limits=None, **kwargs):
        seen.append((sql, list(params), limits))
        return real(sql, params, limits, **kwargs)

    monkeypatch.setattr(ws.warehouse, "query", recording)
    found = relationships.check(ws, {"from": {"model": "odd_orders", "column": "Brand Name"},
                                     "to": {"model": "dim_brands", "column": "brand_name"}})
    assert (found["toUnique"], found["unmatched"], found["fromRows"]) == (True, 0, 32000)
    assert len(seen) == 2 and all(params == [] for _, params, _ in seen)
    assert 'f."Brand Name"' in seen[1][0] and 't."brand_name"' in seen[0][0]
    assert all(limits.timeout_seconds <= 30 for _, _, limits in seen)
    assert relationships.quote('a "quoted" name') == '"a ""quoted"" name"'
    with pytest.raises(ProjectError):
        relationships.quote("two\nlines")


def test_a_target_that_isnt_unique_is_refused(ws, pd6_copy):
    asked = {"from": {"model": "fct_marketing", "column": "group_name"},
             "to": {"model": "dim_channels", "column": "group_name"}, "entity": "channel_group"}
    found = relationships.check(ws, asked)
    assert found["toUnique"] is False and found["toRows"] > found["toValues"]
    sentence = (f"dim_channels.group_name has {found['toRows'] - found['toValues']} repeated values, so it can't be "
                "the column a link points to.")
    assert found["warnings"][0] == sentence
    before = (pd6_copy.root / "pipeline" / "models" / "metrics.yml").read_bytes()
    with pytest.raises(ProjectError) as refused:
        relationships.apply(pd6_copy, {"kind": "link", **asked})
    assert str(refused.value) == sentence
    assert (pd6_copy.root / "pipeline" / "models" / "metrics.yml").read_bytes() == before


def test_a_key_is_checked_alone_for_add_a_table(ws, pd6_copy):
    found = relationships.check(ws, {"to": {"model": "dim_channel_groups", "column": "group_name"}})
    assert (found["toUnique"], found["toNulls"], found["entity"], found["types"], found["queries"]) == (
        True, 0, "group", ["primary"], 1)
    assert found["summary"] == f"dim_channel_groups.group_name is unique ({found['toValues']} values)."
    repeated = relationships.check(ws, {"to": {"model": "dim_channels", "column": "group_name"}})
    sentence = (f"dim_channels.group_name has {repeated['toRows'] - repeated['toValues']} repeated values, so it can't "
                "be the table's key.")
    assert repeated["toUnique"] is False and repeated["warnings"] == [sentence]
    assert relationships.check(ws, {"to": {"model": "dim_channel_groups", "column": "group_name"},
                                    "entity": "brand"})["entityProblem"] == ("brand is already the key of dim_brands. "
                                                                             "Pick another name.")
    # apply refuses a key that repeats, as it refuses a link's target
    before = (pd6_copy.root / "pipeline" / "models" / "metrics.yml").read_bytes()
    table = {"kind": "dimensions", "model": "odd_orders", "add": [{"column": "amount"}],
             "addSemanticModel": {"name": "odd_orders", "entity": "odd_brand", "key": "Brand Name"}}
    with pytest.raises(ProjectError, match=r"odd_orders.Brand Name has 31,995 repeated values, so it can't be the table's key."):
        relationships.apply(pd6_copy, table)
    assert (pd6_copy.root / "pipeline" / "models" / "metrics.yml").read_bytes() == before


def test_a_file_the_change_leaves_alone_isnt_in_the_preview(ws):
    """A link to a table that has its key already changes only the linking table's file."""
    shown = relationships.preview(ws, {"kind": "link", "from": {"model": "fct_exchange_rates", "column": "date"},
                                       "to": {"model": "dim_brands", "column": "brand_name"}})
    assert [f["path"] for f in shown["files"]] == ["pipeline/models/fx.yml"]
    assert shown["summary"] == "Links fct_exchange_rates.date to dim_brands (brand)."


def test_names_the_build_would_refuse_are_refused_first(ws):
    """MetricFlow keeps each element name one kind (the review's clash.py: an entity named
    group_name, a dimension of channels, broke the next build)."""
    with pytest.raises(BadRequest) as refused:
        relationships.preview(ws, {**GROUP_LINK, "entity": "group_name"})
    assert str(refused.value) == "group_name is already a dimension of channels. Pick another name."
    assert refused.value.suggestions == ["group"]
    assert relationships.check(ws, {**GROUP_LINK, "entity": "group_name"})["entityProblem"] == str(refused.value)
    owner_as_brand = {**GROUP_LINK, "addSemanticModel": {"name": "channel_groups",
                                                         "dimensions": [{"column": "owner", "name": "brand"}]}}
    with pytest.raises(BadRequest, match=r"^brand is already an entity of brands\. Give the dimension another name\.$"):
        relationships.preview(ws, owner_as_brand)
    as_date = {"kind": "dimensions", "model": "dim_channels", "add": [{"column": "channel_id", "name": "date"}]}
    with pytest.raises(BadRequest, match=r"^date is already a time dimension of \w+\. Give this one another name\.$"):
        relationships.preview(ws, as_date)
    taken = {**GROUP_LINK, "addSemanticModel": {"name": "marketing", "dimensions": []}}
    with pytest.raises(BadRequest) as refused:
        relationships.preview(ws, taken)
    assert str(refused.value) == "marketing is already a semantic model (fct_marketing). Pick another name."
    assert refused.value.suggestions == ["marketing_2"]
    # a table new to the semantic layer gets a free name when the page gives none
    no_name = {key: value for key, value in GROUP_LINK.items() if key != "addSemanticModel"}
    assert relationships.resolved(relationships.map(ws), no_name).new_model.name == "channel_groups"


def test_seeds_and_snapshots_cant_be_added(ws):
    table = {"kind": "dimensions", "model": "sample_brands", "add": [{"column": "brand_id"}],
             "addSemanticModel": {"name": "sample_brands", "entity": "sample_brand", "key": "brand_name"}}
    with pytest.raises(ProjectError) as refused:
        relationships.preview(ws, table)
    assert str(refused.value) == ("sample_brands is a seed, and dbt adds only models to the semantic layer. Make a model "
                                  "that selects from it, then add that.")
    assert all(s["to"]["model"] != "sample_brands" for s in relationships.suggestions(ws)["suggestions"])


def test_a_link_to_a_key_in_a_file_ml_cant_edit_writes_only_the_linking_side():
    """The review's finding 6: the target's file (a part's, or one ml generates) isn't
    touched when its column has the key already, so the link is allowed."""
    columns = [{"name": "brand_name", "type": "VARCHAR"}, {"name": "region", "type": "VARCHAR"}]
    found = {"models": [
        {"name": "fct_a", "semanticModel": "a", "yamlFile": "pipeline/models/a.yml", "style": "models",
         "entities": [], "columns": columns, "dimensions": []},
        {"name": "dim_part", "semanticModel": "parts", "yamlFile": "acme/analytics-dbt:dbt/models/dims.yml",
         "style": "models", "entities": [{"name": "brand", "type": "primary", "column": "brand_name"}],
         "columns": columns, "dimensions": []},
        {"name": "dim_made", "semanticModel": "made", "yamlFile": "pipeline/models/predictions/_made.yml",
         "style": "models", "entities": [{"name": "region", "type": "primary", "column": "region"}],
         "columns": columns, "dimensions": []}], "unmodelled": []}
    for target, column in (("dim_part", "brand_name"), ("dim_made", "region")):
        link = {"kind": "link", "from": {"model": "fct_a", "column": column}, "to": {"model": target, "column": column}}
        assert relationships.plan_files(found, relationships.resolved(found, link)) == [
            relationships.FileEdit("pipeline/models/a.yml", ("fct_a",), (), "models")]


@pytest.mark.parametrize("label", ["Is paid?", ":x", "?x", "a, b", "[x]", "{y}", "50% off", "#tag", " padded ",
                                   "it's", 'say "hi"', "a: b", "x*", "&anchor", "!tag", "@home", "`tick`"])
def test_labels_inside_braces_read_back_as_written(label):
    """The review's finding 3: a label written inside {…} reads back as itself, with
    PyYAML's pure-Python loader, its C loader (what dbt uses) and files.load_yaml."""
    from metric_layer.files import load_yaml

    change = {"kind": "dimensions", "model": "dim_channels", "add": [{"column": "channel_id", "label": label}]}
    after = relationships.apply_to_text(METRICS_YML, change)
    stripped = label.strip()
    loaders = [yaml.SafeLoader] + ([yaml.CSafeLoader] if hasattr(yaml, "CSafeLoader") else [])
    for loader in loaders:
        data = yaml.load(after, Loader=loader)  # noqa: S506 - safe loaders only
        channels = next(m for m in data["models"] if m["name"] == "dim_channels")
        assert channels["columns"][-1]["dimension"]["label"] == stripped, (label, loader)
    load_yaml(after, "pipeline/models/metrics.yml")
    assert_formatted(after, "dbt")


def test_labels_hold_no_control_characters():
    for label in ("a\x00b", "bell\x07", "right\u202eto left", "tab\there"):
        with pytest.raises(BadRequest) as refused:
            relationships.label(label)
        assert str(refused.value) == "A label is plain text: it can't hold control characters."


def test_refs_with_a_package_and_a_disabled_semantic_model():
    older = ("version: 2\nsemantic_models:\n  - name: orders\n    model: ref('shop', 'fct_orders')\n    entities:\n"
             "      - name: order\n        type: primary\n        expr: order_id\n")
    after = relationships.apply_to_text(older, {"kind": "dimensions", "model": "fct_orders", "add": ["status"]})
    assert lines_changed(older, after) == ([], ["    dimensions:", "      - name: status", "        type: categorical"])
    disabled = ("version: 2\nmodels:\n  - name: dim_regions\n    semantic_model: {enabled: false, group: finance}\n"
                "    columns:\n      - name: region_id\n")
    table = {"kind": "dimensions", "model": "dim_regions", "add": [],
             "addSemanticModel": {"name": "regions", "entity": "region", "key": "region_id"}}
    added = relationships.apply_to_text(disabled, table)
    assert "semantic_model: {enabled: true, group: finance, name: regions}" in added
    assert "        entity: {type: primary, name: region}" in added


def test_unknown_columns_and_models_and_taken_names_are_refused(ws):
    with pytest.raises(BadRequest, match=r"fct_marketing has no column group_nam\. Did you mean group_name\?"):
        relationships.check(ws, {"from": {"model": "fct_marketing", "column": "group_nam"},
                                 "to": {"model": "dim_channel_groups", "column": "group_name"}})
    with pytest.raises(NotFound, match=r"No model named fct_marketng\. Did you mean fct_marketing\?"):
        relationships.check(ws, {"from": {"model": "fct_marketng", "column": "group_name"},
                                 "to": {"model": "dim_channel_groups", "column": "group_name"}})
    # the check answers (the dialog shows it under the name); preview and apply refuse
    answered = relationships.check(ws, {**GROUP_LINK, "entity": "brand"})
    assert answered["entityProblem"] == "brand is already the key of dim_brands. Pick another name."
    assert answered["suggestions"] == ["group"]  # a free name made from the column
    assert "entityProblem" not in relationships.check(ws, GROUP_LINK)
    with pytest.raises(BadRequest) as refused:
        relationships.preview(ws, {**GROUP_LINK, "entity": "brand"})
    assert str(refused.value) == "brand is already the key of dim_brands. Pick another name."
    assert refused.value.suggestions == ["group"]


def test_suggestions_find_the_fixtures_link(ws, monkeypatch):
    found = relationships.suggestions(ws)
    assert found["suggestions"] == [{"from": {"model": "fct_marketing", "column": "group_name"},
                                     "to": {"model": "dim_channel_groups", "column": "group_name"}, "entity": "group",
                                     "match": 1.0, "why": "same name; every value matches", "toInSemanticLayer": False}]
    # dim_channels.group_name repeats (no link), and a table isn't offered its own upstream (dim_brands, sample_brands)
    assert 1 <= found["queries"] <= relationships.SUGGESTION_QUERIES and found["stopped"] is False
    monkeypatch.setattr(relationships, "SUGGESTION_QUERIES", 0)
    assert relationships.suggestions(ws) | {"ms": 0} == {"suggestions": [], "queries": 0, "stopped": True, "ms": 0}


def test_v51_checks_and_suggestions_reach_duckdb_only_through_warehouse_query(project, recording_warehouse):
    """V51 (N21, rule 21): D15's checks and suggestions, served as the cloud serves them."""
    workspace = Workspace(project.manifest, recording_warehouse, FileStore(project.dashboards, "dashboards"),
                          project.name, locked=True, timezone=project.zone())
    with recording_warehouse.guard():
        checked = relationships.check(workspace, {"from": {"model": "fct_marketing", "column": "brand_name"},
                                                  "to": {"model": "dim_brands", "column": "brand_name"}})
        suggested = relationships.suggestions(workspace)
    assert checked["toUnique"] is True and checked["entity"] == "brand"
    calls = recording_warehouse.calls
    assert {call[0] for call in calls} == {"query"} and len(calls) == 2 + suggested["queries"]
    assert all(call[3] is not None and call[3].timeout_seconds <= 30 for call in calls)


def test_preview_then_apply_writes_and_refuses_a_file_that_changed(pd6_copy):
    metrics = pd6_copy.root / "pipeline" / "models" / "metrics.yml"
    before = metrics.read_bytes().decode("utf-8")
    metrics.chmod(0o640)
    mode = metrics.stat().st_mode & 0o777
    workspace = Workspace.for_project(pd6_copy, locked=True)
    try:
        shown = relationships.preview(workspace, GROUP_LINK)
        assert [(f["path"], f["baseSha"], f["new"]) for f in shown["files"]] == [
            ("pipeline/models/metrics.yml", yamlio.sha(before), False)]
        assert shown["summary"] == "Links fct_marketing.group_name to dim_channel_groups (channel_group)."
        assert shown["warnings"] == [] and shown["next"] == "Run ml build to use it."
        assert "+  - name: dim_channel_groups\n" in shown["files"][0]["diff"]
        base = {f["path"]: f["baseSha"] for f in shown["files"]}
        metrics.write_text(before + "# someone else's edit\n", encoding="utf-8", newline="")
        with pytest.raises(relationships.Stale) as stale:
            relationships.apply(pd6_copy, GROUP_LINK, ws=workspace, base=base)
        assert stale.value.path == "pipeline/models/metrics.yml"
        assert str(stale.value) == ("pipeline/models/metrics.yml changed since the preview, so ml didn't save. Look at "
                                    "the change again, then save.")
        assert metrics.read_text(encoding="utf-8").endswith("# someone else's edit\n")
        metrics.write_text(before, encoding="utf-8", newline="")
        assert relationships.apply(pd6_copy, GROUP_LINK, ws=workspace, base=base) == ["pipeline/models/metrics.yml"]
    finally:
        workspace.close()
    written = metrics.read_bytes().decode("utf-8")
    assert written == relationships.apply_to_text(before, GROUP_LINK, "models", create=["dim_channel_groups"])
    assert metrics.stat().st_mode & 0o777 == mode  # the file keeps its permissions
    assert_formatted(written, "dbt")
    assert not list(metrics.parent.glob(".metrics.yml.*.tmp"))


def test_preview_from_a_bundle_reads_the_files_through_a_reader(pd6_project, tmp_path, monkeypatch):
    """The review's finding 1: the cloud serves a bundle, with no project folder. A
    reader another module registers (PDC's: the branch head from GitHub) gives
    preview the files; without one, preview says why."""
    from metric_layer.bundle import write_bundle

    folder = tmp_path / "bundle"
    write_bundle(pd6_project, folder)
    served = Workspace.for_bundle(folder)
    try:
        monkeypatch.setattr(relationships, "READERS", [])
        with pytest.raises(ProjectError, match="ml can't read this project's YAML files here"):
            relationships.preview(served, GROUP_LINK)
        read = []

        def reader(ws, path):
            read.append(path)
            file = pd6_project.root / path
            return file.read_bytes().decode("utf-8") if file.exists() else None

        relationships.register_reader(reader)
        shown = relationships.preview(served, GROUP_LINK)
        assert read == ["pipeline/models/metrics.yml"]
        assert [f["path"] for f in shown["files"]] == ["pipeline/models/metrics.yml"]
        assert "+  - name: dim_channel_groups\n" in shown["files"][0]["diff"]
        with pytest.raises(ProjectError, match="saved from ml dev"):
            relationships.apply(None, GROUP_LINK, ws=served, base={})
        bomb = {"pipeline/models/metrics.yml": METRICS_YML + "x: &a 1\ny: *a\n"}
        monkeypatch.setattr(relationships, "READERS", [lambda ws, path: bomb.get(path)])
        with pytest.raises(FileError, match="anchors or aliases"):
            relationships.preview(served, GROUP_LINK)
    finally:
        served.close()


def test_apply_writes_every_file_or_none(pd6_copy, monkeypatch):
    """Two files (a link to a table in another file that needs a key): when the second
    can't be replaced, the first is put back."""
    from metric_layer import oscompat

    link = {"kind": "link", "from": {"model": "fct_marketing", "column": "group_name"},
            "to": {"model": "dim_currencies", "column": "name"}, "entity": "currency_name"}
    models = pd6_copy.root / "pipeline" / "models"
    before = {name: (models / name).read_bytes() for name in ("metrics.yml", "fx.yml")}
    real, calls = oscompat.replace, []

    def flaky(src, dst):
        calls.append(Path(dst).name)
        if len(calls) == 2:
            raise OSError("the disk is full")
        return real(src, dst)

    monkeypatch.setattr(oscompat, "replace", flaky)
    with pytest.raises(OSError, match="the disk is full"):
        relationships.apply(pd6_copy, link)
    assert calls[:2] == ["metrics.yml", "fx.yml"] and calls[2] == "metrics.yml"  # the first put back
    assert {name: (models / name).read_bytes() for name in before} == before
    assert not list(models.glob(".*.tmp"))
    monkeypatch.setattr(oscompat, "replace", real)
    assert relationships.apply(pd6_copy, link) == ["pipeline/models/metrics.yml", "pipeline/models/fx.yml"]


def test_apply_refuses_columns_whose_types_differ(pd6_copy):
    link = {"kind": "link", "from": {"model": "fct_exchange_rates", "column": "date"},
            "to": {"model": "dim_brands", "column": "brand_name"}}
    with pytest.raises(ProjectError, match=r"fct_exchange_rates.date is DATE and dim_brands.brand_name is VARCHAR, so "
                                           r"their values can't match\."):
        relationships.apply(pd6_copy, link)


def test_suggestions_skip_a_candidate_that_fails_and_are_kept_per_build(monkeypatch):
    import pandas as pd

    from metric_layer import catalog, dashboard_api

    columns = [{"name": "key_id", "type": "INTEGER"}]
    models = [{"name": f"t{i}", "relation": f'"main"."t{i}"', "semanticModel": f"s{i}", "entities": [],
               "columns": columns, "parents": [], "resourceType": "model"} for i in range(3)]
    found = catalog.Catalog(metrics=(), models=tuple(models))
    monkeypatch.setattr(catalog, "load", lambda ws: found)

    class Warehouse:
        dialect = "duckdb"
        calls = 0

        def cache_key(self):
            return "build 1"

        def query(self, sql, params=(), limits=None, **kwargs):
            Warehouse.calls += 1
            if Warehouse.calls == 1:
                raise RuntimeError("Conversion Error: a value the warehouse can't compare")
            return pd.DataFrame([[10, 10, 0, 10, 0]])

    class Ws:
        warehouse = Warehouse()
        limits = None

    first = relationships.suggestions(Ws())
    assert first["queries"] == 6 and len(first["suggestions"]) == 5  # one failed, the others went on
    assert relationships.suggestions(Ws()) is first and Warehouse.calls == 6  # the same build: no queries again

    class Leaving(Warehouse):
        def cache_key(self):
            return "build 2"

        def query(self, *args, **kwargs):
            raise dashboard_api.Gone()

    class Gone:
        warehouse = Leaving()
        limits = None

    with pytest.raises(dashboard_api.Gone):
        relationships.suggestions(Gone())


def test_saving_a_crlf_file_keeps_crlf_on_disk(pd6_copy):
    """D15.6 (and A26 on Windows CI): Save reads and writes bytes, so a file with Windows
    line endings keeps them, line for line."""
    metrics = pd6_copy.root / "pipeline" / "models" / "metrics.yml"
    metrics.write_bytes(metrics.read_bytes().replace(b"\r\n", b"\n").replace(b"\n", b"\r\n"))
    lines = metrics.read_bytes().count(b"\n")
    assert relationships.apply(pd6_copy, GROUP_LINK) == ["pipeline/models/metrics.yml"]
    data = metrics.read_bytes()
    assert data.count(b"\r\n") == data.count(b"\n") == lines + 10  # the link's 2 lines and the new entry's 8


def test_unlink_and_remove_warn_about_what_uses_them(ws):
    shown = relationships.preview(ws, {"kind": "unlink", "from": {"model": "fct_marketing", "column": "brand_name"}})
    assert shown["summary"] == "Removes the link from fct_marketing.brand_name."
    assert shown["warnings"] == ["Used by 3 dashboards: channels, currencies, growth. They'll show an error until you "
                                 "change them."]
    assert [d["name"] for d in shown["uses"]["dashboards"]] == ["channels", "currencies", "growth"]
    assert shown["uses"]["dashboards"][2]["title"] == "Growth overview"
    assert shown["uses"]["dimensions"] == ["brand__name"] and shown["uses"]["metrics"] == []
    assert lines_changed(METRICS_YML, METRICS_YML)[0] == []
    removed, added = [], []
    for line in shown["files"][0]["diff"].splitlines():
        if line.startswith("-") and not line.startswith("---"):
            removed.append(line[1:])
        elif line.startswith("+") and not line.startswith("+++"):
            added.append(line[1:])
    assert (removed, added) == (["        entity: {type: foreign, name: brand}"], [])
    currency = relationships.preview(ws, {"kind": "unlink", "from": {"model": "fct_spend_fx", "column": "currency"}})
    assert any(w.startswith("Used by") and "metric" in w and "spend_converted" in w for w in currency["warnings"])
    group = relationships.preview(ws, {"kind": "dimensions", "model": "dim_channels", "remove": ["group_name"]})
    assert group["summary"] == "Removes 1 dimension from dim_channels: group_name."
    assert group["warnings"][0].startswith("Used by 2 dashboards: channels, growth.")


def test_the_routes(pd6_copy):
    from starlette.testclient import TestClient

    from metric_layer.devserver.app import create_app

    metrics = pd6_copy.root / "pipeline" / "models" / "metrics.yml"
    before = metrics.read_bytes()
    with TestClient(create_app(Workspace.for_project(pd6_copy), project=pd6_copy, port=4000), base_url=BASE) as client:
        drawn = client.get("/api/relationships")
        assert drawn.status_code == 200 and len(drawn.json()["links"]) == 8
        checked = client.post("/api/relationships/check", json={"from": GROUP_LINK["from"], "to": GROUP_LINK["to"]})
        assert checked.status_code == 200 and checked.json()["toUnique"] is True
        assert client.get("/api/relationships/suggestions").json()["suggestions"][0]["entity"] == "group"
        bad = client.post("/api/relationships/preview", json={**GROUP_LINK, "addSemanticModel": {
            "name": "channel_groups", "dimensions": [{"column": "owner", "label": "{{ env_var('X') }}"}]}})
        assert (bad.status_code, bad.json()["code"], bad.json()["error"]) == (400, "bad_request",
                                                                              "Labels can't contain {{ or {%.")
        taken = client.post("/api/relationships/check", json={**GROUP_LINK, "entity": "brand"})
        assert (taken.status_code, taken.json()["suggestions"]) == (200, ["group"])
        refused = client.post("/api/relationships/preview", json={**GROUP_LINK, "entity": "brand"})
        assert (refused.status_code, refused.json()["code"], refused.json()["suggestions"]) == (400, "bad_request",
                                                                                              ["group"])
        key = client.post("/api/relationships/check", json={"to": GROUP_LINK["to"]})
        assert key.status_code == 200 and key.json()["queries"] == 1
        shown = client.post("/api/relationships/preview", json=GROUP_LINK).json()
        files = [{"path": f["path"], "baseSha": f["baseSha"]} for f in shown["files"]]
        bare = client.post("/api/relationships/apply", json=GROUP_LINK)  # without the preview's files
        assert bare.status_code == 400 and metrics.read_bytes() == before
        refused = client.post("/api/relationships/apply", json={"change": GROUP_LINK, "files": files},
                              headers={"Origin": "http://evil.example"})
        assert refused.status_code == 403 and metrics.read_bytes() == before
        stale = client.post("/api/relationships/apply", json={"change": GROUP_LINK, "files": [
            {"path": files[0]["path"], "baseSha": "0" * 64}]})
        assert (stale.status_code, stale.json()["path"]) == (422, "pipeline/models/metrics.yml")
        saved = client.post("/api/relationships/apply", json={"change": GROUP_LINK, "files": files},
                            headers={"Origin": "http://localhost:4000"})
        assert saved.status_code == 200, saved.json()
        assert saved.json() == {"written": ["pipeline/models/metrics.yml"], "next": "Run ml build to use it."}
        assert metrics.read_bytes() != before
        metrics.write_text(METRICS_YML + "# alias: &a 1\nbomb: *a\n", encoding="utf-8")
        broken = client.post("/api/relationships/preview", json=GROUP_LINK)
        assert broken.status_code == 422 and broken.json()["code"] == "file_error"
        assert broken.json()["line"] == METRICS_YML.count("\n") + 2
    cloud = create_app(Workspace.for_project(pd6_copy), project=pd6_copy, port=4000, local=False, mcp=False,
                       watch=False)
    with TestClient(cloud, base_url=BASE) as client:
        assert client.get("/api/relationships").status_code == 200
        assert client.post("/api/relationships/apply", json={"change": GROUP_LINK, "files": []}).status_code == 404


def test_a_link_saved_in_ml_dev_builds_and_exposes_the_new_dimensions(pd6_copy, monkeypatch, capsys):
    """D15.6 and PD6's done-when: the link Save writes builds, and the next build gives
    fct_marketing's metrics the new table's dimension."""
    from metric_layer import catalog
    from metric_layer.cli import main

    assert relationships.apply(pd6_copy, GROUP_LINK) == ["pipeline/models/metrics.yml"]
    lines: list[str] = []
    build(pd6_copy, say=lines.append)
    assert any("✓ 1/" in line and "pipeline" in line for line in lines) and not any("✗" in line for line in lines), lines
    workspace = Workspace.for_project(pd6_copy, locked=True)
    try:
        dimensions = {d["name"] for d in catalog.load(workspace).metric("gross_adds")["dimensions"]}
        assert "channel_group__owner" in dimensions
        found = relationships.map(workspace)
        assert {"from": {"model": "fct_marketing", "column": "group_name"},
                "to": {"model": "dim_channel_groups", "column": "group_name"}, "entity": "channel_group",
                "kind": "many_to_one"} in found["links"]
        assert "dim_channel_groups" not in {m["name"] for m in found["unmodelled"]}
    finally:
        workspace.close()
    monkeypatch.chdir(pd6_copy.root)
    capsys.readouterr()
    assert main(["query", "gross_adds", "--by", "channel_group__owner", "--dates", "last_30_days", "--format",
                 "json"]) == 0
    rows = json.loads(capsys.readouterr().out)["rows"]
    assert {row["channel_group__owner"] for row in rows} == {"Brand team", "Performance team"}
