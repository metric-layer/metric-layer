"""`ml format` and yamlio.KEY_ORDERS (contract Part 12, NEW-21; track CC1).

The outputs are the CLI board's (P12-CliFormat); the fixtures in
tests/fixtures/format/ are a scrambled file and the file ml format makes of it,
for each kind."""

from __future__ import annotations

import time
from pathlib import Path

import pytest

from metric_layer import yamlio
from metric_layer.files import FileError
from metric_layer.yamlformat import FileResult, assert_formatted, detect_kind, format_paths, format_text

FIXTURES = Path(__file__).parent / "fixtures" / "format"
PAIRS = [("dbt", "dbt"), ("legacy", "dbt"), ("ml", "ml.yml"), ("jobs", "jobs"), ("dashboard", "dashboard"),
         ("formats", "formats"), ("catalog", "catalog"), ("ingestion", "ingestion")]
ORDERS_BEFORE = """\
version: 2

models:
  - metrics:
      - type: SIMPLE
        # 1 per row: the sum is a count
        expr: "1"
        agg: SUM
        name: orders
        label: Orders
    name: orders
    columns:
      - entity: {type: primary, name: order}
        name: order_id
    description: One row per order.
"""
ORDERS_AFTER = """\
version: 2

models:
  - name: orders
    description: One row per order.
    columns:
      - name: order_id
        entity: {type: primary, name: order}
    metrics:
      - name: orders
        label: Orders
        type: simple
        agg: sum
        # 1 per row: the sum is a count
        expr: "1"
"""
SPEND = """\
version: 1
dates: last_90_days
title: Spend
description: Spend by brand and channel group.
grain: week
blocks:
  - stat: spend
"""


def fixture(name: str) -> str:
    return (FIXTURES / f"{name}.yml").read_text(encoding="utf-8")


# ---- the rules ------------------------------------------------------------------------


@pytest.mark.parametrize("name, kind", PAIRS, ids=[p[0] for p in PAIRS])
def test_scrambled_fixtures_come_back_exactly(name, kind):
    before, after = fixture(f"{name}_scrambled"), fixture(f"{name}_formatted")
    formatted, changes = format_text(before, kind)
    assert formatted == after and "key order" in changes
    assert format_text(after, kind) == (after, ())  # a second run changes nothing
    assert_formatted(after, kind)
    with pytest.raises(AssertionError, match=f"This {kind} text isn't formatted"):
        assert_formatted(before, kind)


def test_the_boards_example():
    """P12-CliFormat's orders.yml: keys in order, SIMPLE and SUM lowercased, the
    comment moves with expr, and the flow mapping keeps its own order."""
    assert format_text(ORDERS_BEFORE, "dbt") == (ORDERS_AFTER, ("key order", "2 values lowercased"))


def test_every_kinds_key_order_is_the_contracts():
    assert yamlio.KEY_ORDERS["dbt_model"] == ("name", "description", "config", "semantic_model", "agg_time_dimension",
                                              "time_spine", "derived_semantics", "columns", "metrics")
    assert yamlio.KEY_ORDERS["dashboard"][-1] == "blocks" and yamlio.KEY_ORDERS["lake_table"][0] == "path"
    assert set(yamlio.KEY_ORDERS) == {"dbt_model", "dbt_column", "dbt_metric", "semantic_model", "entity", "measure",
                                      "dimension", "saved_query", "ml.yml", "job", "dashboard", "format_rule",
                                      "catalog.yml", "ingestion", "lake_table"}


def test_comments_move_with_their_keys():
    text = "version: 1\nblocks:\n  - stat: a\ntitle: T  # the page's name\n# the range\ndates: all\n"
    formatted, _ = format_text(text, "dashboard")
    assert formatted == "version: 1\ntitle: T  # the page's name\n# the range\ndates: all\nblocks:\n  - stat: a\n"
    header = "# A file's own comment stays at the top.\ntitle: T\nversion: 1\n"
    assert format_text(header, "dashboard")[0] == "# A file's own comment stays at the top.\nversion: 1\ntitle: T\n"


def test_flow_mappings_and_lists_keep_their_order_and_style():
    text = "models:\n  - name: m\n    semantic_model: {name: s, enabled: true}\n    columns:\n" \
           "      - {entity: {type: primary, name: k}, name: k_id}\n"
    assert format_text(text, "dbt")[0] == text


def test_enum_values_are_lowercased_in_dbt_files_only():
    dbt = "metrics:\n  - name: m\n    type: SIMPLE\n    agg: Count_Distinct\n    type_params:\n      time_granularity: WEEK\n"
    formatted, changes = format_text(dbt, "dbt")
    assert "type: simple" in formatted and "agg: count_distinct" in formatted and "time_granularity: week" in formatted
    assert changes == ("3 values lowercased",)
    assert format_text("metrics:\n  - name: m\n    type: Custom\n", "dbt")[1] == ()  # not one of dbt's values
    ml = "version: 1\nwarehouse:\n  type: DuckDB\n"
    assert format_text(ml, "ml.yml") == (ml, ())  # ml's own files keep their values
    quoted = 'metrics:\n  - name: m\n    type: "SIMPLE"\n'
    assert format_text(quoted, "dbt")[0] == 'metrics:\n  - name: m\n    type: "simple"\n'  # its quotes stay


def test_spacing():
    dbt = "\n\nversion: 2\n\n\nmodels:\n  - name: a\n    semantic_model: {enabled: true}\n  - name: b\n" \
          "    semantic_model: {enabled: true}\n\n\n\n  # b's twin\n  - name: c\n    semantic_model: {enabled: true}\n\n"
    formatted, changes = format_text(dbt, "dbt")
    assert formatted == ("version: 2\n\nmodels:\n  - name: a\n    semantic_model: {enabled: true}\n\n  - name: b\n"
                         "    semantic_model: {enabled: true}\n\n  # b's twin\n  - name: c\n"
                         "    semantic_model: {enabled: true}\n")
    assert changes == ("spacing",)
    dashboard = "version: 1\ntitle: T\n\n\n\nblocks:\n  - stat: a\n\n  - stat: b\n"
    assert format_text(dashboard, "dashboard")[0] == "version: 1\ntitle: T\n\nblocks:\n  - stat: a\n\n  - stat: b\n"
    text_block = "version: 1\ntitle: T\ndescription: |\n  one\n\n\n  two\n"
    assert format_text(text_block, "dashboard") == (text_block, ())  # a | text's blank lines are its own
    crlf = "version: 1\r\ntitle: T\r\n"
    assert format_text(crlf, "dashboard") == ("version: 1\ntitle: T\n", ("line endings",))
    assert format_text("version: 1\ntitle: T", "dashboard")[0] == "version: 1\ntitle: T\n"


def test_indentation_becomes_the_templates():
    text = "version: 1\nwarehouse:\n    type: duckdb\nprofiles:\n- a\n- b\n"
    assert format_text(text, "ml.yml") == ("version: 1\nwarehouse:\n  type: duckdb\nprofiles:\n  - a\n  - b\n",
                                           ("spacing",))


def test_the_legacy_tutorial_file_is_unchanged():
    """A MetricFlow tutorial-style file in the older style, written as ml writes it."""
    text = fixture("legacy_tutorial")
    assert format_text(text, "dbt") == (text, ())


def test_aliases_are_refused_in_mls_files_and_kept_in_dbt_files():
    with pytest.raises(FileError, match=r"anchors and aliases \(& and \*\)") as refused:
        format_text("version: 1\ntitle: &t Spend\ndescription: *t\n", "dashboard", "dashboards/spend.yml")
    assert refused.value.line == 2
    dbt = "metrics:\n  - name: a\n    config: &shared\n      meta: {format: count}\n  - name: b\n    config: *shared\n"
    formatted, _ = format_text(dbt, "dbt")
    assert "&shared" in formatted and "*shared" in formatted
    below = "metrics:\n  - config: *c\n    name: b\n  - name: a\n    config: &c {meta: 1}\n"
    with pytest.raises(FileError):  # an alias before its anchor isn't YAML at all
        format_text(below, "dbt")


def test_duplicate_keys_and_parse_errors_name_their_line():
    duplicate = "version: 1\ntitle: a\nblocks:\n  - stat: a\ntitle: b\n"
    with pytest.raises(FileError, match=r"^dashboards/x.yml, line 5\nDuplicate key title on lines 2 and 5\.$"):
        format_text(duplicate, "dashboard", "dashboards/x.yml")
    with pytest.raises(FileError) as broken:
        format_text("version: 2\nmodels:\n  - name: a\n    b: c: d\n", "dbt", "x.yml")
    assert broken.value.line == 4 and broken.value.message == "Mapping values are not allowed here."


def test_detect_kind():
    assert detect_kind("ml.yml", {}) == "ml.yml" and detect_kind("jobs.yml", {}) == "jobs"
    assert detect_kind("dashboards/growth.yml", {}) == "dashboard"
    assert detect_kind("ingestion/events.yml", {}) == "ingestion"
    assert detect_kind("predictions/predictions.yml", {}) == "predictions"
    assert detect_kind("pipeline/models/x.yml", {"models": [{"name": "a", "columns": [{"name": "k", "entity": {}}]}]}) == "dbt"
    assert detect_kind("pipeline/models/x.yml", {"semantic_models": [{"name": "s"}]}) == "dbt"
    assert detect_kind("pipeline/models/sources.yml", {"sources": [{"name": "raw"}], "models": [{"name": "a"}]}) is None


# ---- files and the command --------------------------------------------------------------


def test_the_template_is_formatted_and_a_fresh_project_passes_check(tmp_path, monkeypatch, capsys):
    from metric_layer.cli import main
    from metric_layer.scaffold import create_project

    root = create_project(tmp_path / "fresh")
    monkeypatch.chdir(root)
    assert main(["format", "--check"]) == 0
    out = capsys.readouterr().out
    count = len([r for r in format_paths(root, None, check=True, diff=False) if not r.skipped])
    assert out == f"\n  ✓ {count} files are formatted.\n\n" and count >= 7


def test_the_boards_runs(project_copy, monkeypatch, capsys):
    """P12-CliFormat: a run that formats, a clean run, --check failing and passing."""
    from metric_layer.cli import main

    root = project_copy.root
    (root / "pipeline" / "models" / "orders.yml").write_text(ORDERS_BEFORE, encoding="utf-8")
    (root / "dashboards" / "spend.yml").write_text(SPEND, encoding="utf-8")
    monkeypatch.chdir(root)
    total = len([r for r in format_paths(root, None, check=True, diff=False) if not r.skipped])
    assert main(["format", "--check"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ("\n  ✗ pipeline/models/orders.yml would change (key order, 2 values lowercased)\n"
                            "  ✗ dashboards/spend.yml would change (key order)\n")
    assert captured.err == "\n  2 files aren't formatted. Run ml format to fix them.\n\n"
    assert main(["format"]) == 0
    assert capsys.readouterr().out == (
        f"\n  ml format · {total} files\n\n"
        "  ✓ formatted   pipeline/models/orders.yml     key order; 2 values lowercased\n"
        "  ✓ formatted   dashboards/spend.yml           key order\n"
        f"  · unchanged   {total - 2} files\n\n"
        "  Done. 2 files changed.\n\n")
    assert (root / "pipeline" / "models" / "orders.yml").read_text(encoding="utf-8") == ORDERS_AFTER
    assert main(["format"]) == 0
    assert capsys.readouterr().out == f"\n  ml format · {total} files\n\n  · unchanged   {total} files\n\n" \
                                      "  Done. Nothing to change.\n\n"
    assert main(["format", "--check"]) == 0
    assert capsys.readouterr().out == f"\n  ✓ {total} files are formatted.\n\n"


def test_check_with_diff_writes_nothing(project_copy, monkeypatch, capsys):
    from metric_layer.cli import main

    root = project_copy.root
    (root / "dashboards" / "spend.yml").write_text(SPEND, encoding="utf-8")
    monkeypatch.chdir(root)
    assert main(["format", "--check", "--diff", "dashboards/spend.yml"]) == 1
    captured = capsys.readouterr()
    assert captured.out == ("\n  --- dashboards/spend.yml\n  +++ dashboards/spend.yml (formatted)\n  @@ -1,7 +1,7 @@\n"
                            "   version: 1\n  -dates: last_90_days\n   title: Spend\n"
                            "   description: Spend by brand and channel group.\n  +dates: last_90_days\n   grain: week\n"
                            "   blocks:\n     - stat: spend\n\n  ✗ dashboards/spend.yml would change (key order)\n")
    assert captured.err == "\n  1 file isn't formatted. Run ml format to fix it.\n\n"
    assert (root / "dashboards" / "spend.yml").read_text(encoding="utf-8") == SPEND


def test_a_file_that_doesnt_parse_is_left_as_it_is(project_copy, monkeypatch, capsys):
    from metric_layer.cli import main

    root = project_copy.root
    broken = "version: 2\nmodels:\n  - name: a\n    b: c: d\n"
    (root / "pipeline" / "models" / "broken.yml").write_text(broken, encoding="utf-8")
    (root / "dashboards" / "spend.yml").write_text(SPEND, encoding="utf-8")
    monkeypatch.chdir(root)
    assert main(["format"]) == 1
    captured = capsys.readouterr()
    assert "  ✗ pipeline/models/broken.yml, line 4: a mapping value isn't allowed here. Nothing in this file was " \
           "changed.\n" in captured.out
    assert "  ✓ formatted   dashboards/spend.yml" in captured.out
    assert captured.err == "\n  Done. 1 file changed, 1 file couldn't be read.\n\n"
    assert (root / "pipeline" / "models" / "broken.yml").read_text(encoding="utf-8") == broken


def test_one_named_files_refusals(project_copy, monkeypatch, capsys):
    """The board: a duplicate key, an alias in one of ml's files, and a file with
    nothing to format, each named alone."""
    from metric_layer.cli import main

    root = project_copy.root
    models = root / "pipeline" / "models"
    (models / "twice.yml").write_text("version: 2\nmodels:\n  - name: a\n    name: b\n    semantic_model: {}\n",
                                      encoding="utf-8")
    (root / "dashboards" / "alias.yml").write_text("version: 1\ntitle: &t a\ndescription: *t\n", encoding="utf-8")
    (models / "sources.yml").write_text("version: 2\nsources:\n  - name: raw\n", encoding="utf-8")
    monkeypatch.chdir(root)
    assert main(["format", "pipeline/models/twice.yml"]) == 1
    assert capsys.readouterr().err == "\n  ✗ pipeline/models/twice.yml: Duplicate key name on lines 3 and 4.\n\n"
    assert main(["format", "dashboards/alias.yml"]) == 1
    assert capsys.readouterr().err == ("\n  ✗ dashboards/alias.yml, line 2: YAML anchors and aliases (& and *) aren't "
                                       "allowed. Write the value out. Nothing in this file was changed.\n\n")
    assert main(["format", "pipeline/models/sources.yml"]) == 0
    assert capsys.readouterr().out == ("\n  pipeline/models/sources.yml has no semantic models or metrics, so ml format "
                                       "leaves it alone.\n\n")
    assert main(["format", "--check"]) == 1  # sources.yml is left alone silently; the others fail
    assert "sources.yml" not in capsys.readouterr().out


def test_which_files(project_copy):
    root = project_copy.root
    for skipped in ("pipeline/target/x.yml", "pipeline/dbt_packages/p/x.yml", "pipeline/logs/x.yml",
                    "pipeline/models/predictions/x.yml", "data/parts/pipeline/abc/x.yml"):
        (root / skipped).parent.mkdir(parents=True, exist_ok=True)
        (root / skipped).write_text("metrics:\n  - type: SIMPLE\n    name: m\n", encoding="utf-8")
    shown = {r.path for r in format_paths(root, None, check=True, diff=False)}
    assert {"ml.yml", "jobs.yml", "dashboards/growth.yml", "pipeline/models/metrics.yml",
            "predictions/predictions.yml"} <= shown
    assert not {p for p in shown if p.startswith(("pipeline/target", "pipeline/dbt_packages", "pipeline/logs", "data/",
                                                  "pipeline/models/predictions"))}
    assert all(not r.path.endswith("dbt_project.yml") or r.skipped for r in format_paths(root, None, True, False))


def test_files_outside_a_project(tmp_path, monkeypatch, capsys):
    from metric_layer.cli import main

    folder = tmp_path / "dbt" / "models"
    folder.mkdir(parents=True)
    (folder / "orders.yml").write_text(ORDERS_BEFORE, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert main(["format", "dbt"]) == 0
    assert "✓ formatted   dbt/models/orders.yml" in capsys.readouterr().out
    assert (folder / "orders.yml").read_text(encoding="utf-8") == ORDERS_AFTER


def test_writes_are_atomic_utf8_and_keep_the_mode(tmp_path):
    path = tmp_path / "dashboards" / "spend.yml"
    path.parent.mkdir()
    path.write_bytes(SPEND.replace("Spend\n", "Dépenses\n", 1).replace("\n", "\r\n").encode("utf-8"))
    path.chmod(0o640)
    [result] = format_paths(tmp_path, [path], check=False, diff=False)
    assert isinstance(result, FileResult) and result.changed
    assert b"\r\n" not in path.read_bytes() and "Dépenses" in path.read_text(encoding="utf-8")
    assert path.stat().st_mode & 0o777 == 0o640
    assert not [p for p in path.parent.iterdir() if p.name != "spend.yml"]  # no partial file left


def test_500_files_in_under_5_seconds(tmp_path):
    folder = tmp_path / "pipeline" / "models"
    folder.mkdir(parents=True)
    scrambled = fixture("dbt_scrambled")
    for index in range(500):
        (folder / f"m{index:03}.yml").write_text(scrambled, encoding="utf-8")
    started = time.monotonic()
    results = format_paths(tmp_path, [tmp_path / "pipeline"], check=False, diff=False)
    assert time.monotonic() - started < 5
    assert len(results) == 500 and all(r.changed for r in results)


def test_set_in_puts_a_new_key_where_ml_format_does():
    """yamlio.set_in(..., order=KEY_ORDERS[kind]): writers' new keys are already formatted."""
    text = "version: 1\ntitle: T\n\n# who picks what\nfilters:\n  - brand__name\nblocks:\n  - stat: a\n"
    data = yamlio.load(text)
    yamlio.set_in(data, ["description"], "D.", order=yamlio.KEY_ORDERS["dashboard"])
    yamlio.set_in(data, ["grain"], "week", order=yamlio.KEY_ORDERS["dashboard"])
    yamlio.set_in(data, ["owner"], "ada", order=yamlio.KEY_ORDERS["dashboard"])  # unlisted: last
    written = yamlio.dump(data)
    assert written == ("version: 1\ntitle: T\ndescription: D.\n\n# who picks what\nfilters:\n  - brand__name\n"
                       "grain: week\nblocks:\n  - stat: a\nowner: ada\n")
    assert_formatted(written, "dashboard")
    first = yamlio.load("title: T\n")
    yamlio.set_in(first, ["version"], 1, order=yamlio.KEY_ORDERS["dashboard"])
    assert yamlio.dump(first) == "version: 1\ntitle: T\n"
