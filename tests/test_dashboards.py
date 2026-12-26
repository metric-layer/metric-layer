"""Dashboard files (contract 2.4.4 and 2.4.5): version 1 files read as before,
version 2's keys and their checks with their lines, the registries other modules
plug into, keys a later ml adds, and the template's dashboards against the built
metrics."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from metric_layer import dashboards
from metric_layer.dashboards import (
    LATER_KEYS, check_dashboard, columns_of, limit_of, min_version, parse_dashboard, sort_of, stack_of,
)
from metric_layer.files import FileError
from metric_layer.workspace import Workspace

FIXTURES = Path(__file__).parent / "fixtures" / "dashboards"
TEMPLATE = FIXTURES.parent / "marketing_project" / "dashboards"


def parse(text: str, name: str = "x"):
    return parse_dashboard(text, name, f"dashboards/{name}.yml")


def refused(text: str, line: int, words: str):
    with pytest.raises(FileError) as found:
        parse(text)
    assert found.value.line == line, str(found.value)
    assert words in found.value.message, found.value.message
    return found.value


@pytest.fixture(scope="module")
def workspace(project):
    ws = Workspace.for_project(project)
    yield ws
    ws.close()


# ---- version 1 --------------------------------------------------------------------------


def test_the_old_growth_yml_reads_the_same_forever():
    """2.0 rule 1: the first template's growth.yml stays a version 1 test fixture and
    describes the same blocks it always did."""
    old = parse((FIXTURES / "growth_v1.yml").read_text(encoding="utf-8"), "growth")
    assert (old.version, old.title, old.dates, old.filters) == (1, "Growth overview", "last_90_days",
                                                                ["brand__name", "channel__group_name"])
    assert min_version(old) == 1 and old.compare == "none" and old.kind == "blocks"
    shown = [(b.type, b.metrics, b.title, b.label, b.by, b.grain, b.dates) for b in old.blocks]
    assert shown == [
        ("stat", ["gross_adds"], None, None, None, None, None),
        ("stat", ["spend"], None, None, None, None, None),
        ("stat", ["cpa"], None, None, None, None, None),
        ("stat", ["predicted_gross_adds"], None, "Gross adds, next 14 days", None, None, "next_14_days"),
        ("line", ["gross_adds", "predicted_gross_adds"], "Gross adds per day, actual and predicted", None, None, "day", None),
        ("table", ["gross_adds", "spend", "cpa"], "By brand", None, "brand__name", None, None),
        ("bar", ["gross_adds"], "Gross adds by channel group", None, "channel__group_name", None, None),
    ]
    table = old.blocks[5]
    assert sort_of(table) == "-gross_adds" and limit_of(table) == 100 and table.columns is None
    assert [c["key"] for c in columns_of(table)] == ["gross_adds", "spend", "cpa"]
    assert sort_of(old.blocks[6]) == "desc" and limit_of(old.blocks[6]) == 20
    # only what the file sets, so tools.get_dashboard shows these blocks as before
    assert {k for k, v in vars(table).items() if v is not None} == {"type", "metrics", "line", "title", "by"}


def test_version_one_files_that_use_version_two_say_so():
    for text, line, what in [
        ("version: 1\ncompare: previous_period\nblocks:\n  - stat: spend\n", 2, "compare"),
        ("version: 1\ndates: last_10_weeks\nblocks:\n  - stat: spend\n", 2, "dates: last_10_weeks"),
        ("version: 1\nfilters:\n  - {dimension: brand__name, label: Brand}\nblocks:\n  - stat: spend\n", 3,
         "A filter with settings"),
        ("version: 1\nblocks:\n  - stat: spend\n    sparkline: true\n", 4, "sparkline"),
        ("version: 1\nblocks:\n  - area: spend\n", 3, "A area block"),
        ("version: 1\nblocks:\n  - line: spend\n    legend: false\n", 4, "legend"),
        ("version: 1\nblocks:\n  - footnote: hi\n    forecast_note: false\n", 4, "forecast_note"),
        ("version: 1\nblocks:\n  - table: [spend, {metric: cpa, label: CPA}]\n    by: brand__name\n", 3,
         "A table column with settings"),
    ]:
        error = refused(text, line, f"{what} needs version: 2. Change the first line to version: 2 (needs ml 0.2 or later).")
        assert parse(text.replace("version: 1", "version: 2")).version == 2, error
    assert min_version(parse("version: 2\nblocks:\n  - stat: spend\n")) == 1
    assert min_version(parse("version: 2\ngrain: week\nblocks:\n  - stat: spend\n")) == 2
    # version 1 took by, grain, dates, label and title on every block and ignored what didn't apply
    assert parse("version: 1\nblocks:\n  - stat: spend\n    by: brand__name\n    grain: week\n").blocks[0].by == "brand__name"
    line = parse("version: 1\nblocks:\n  - line: [spend, cpa]\n    by: brand__name\n")  # the review's F11
    assert line.version == 1 and line.blocks[0].by == "brand__name" and min_version(line) == 1
    assert parse("version: 2\nblocks:\n  - line: spend\n    by: brand__name\n").needs  # by on a line is version 2


def test_versions_ml_does_not_know():
    error = refused("version: 3\nblocks: []\n", 1, "dashboards/x.yml uses dashboard format version 3, which needs a newer ml")
    assert "Upgrade with: curl -LsSf https://metric-layer.github.io/install.sh | sh" in error.message
    refused("title: x\nblocks:\n  - stat: spend\n", 1, "Start the file with `version: 2`")
    refused("version: true\nblocks:\n  - stat: spend\n", 1, "Start the file with `version: 2`")


# ---- version 2 --------------------------------------------------------------------------


def test_the_new_template_dashboards_read():
    growth = parse((TEMPLATE / "growth.yml").read_text(encoding="utf-8"), "growth")
    assert growth.version == 2 and growth.compare == "previous_period" and growth.grains == ["day", "week", "month"]
    assert growth.dates == "last_90_days" and growth.presets[-2:] == ["this_year", "all"] and "last_10_weeks" in growth.presets
    assert growth.description.startswith("Gross adds, spend and cost per acquisition")
    stat, *_ = growth.blocks
    assert stat.sparkline == {"grain": "week", "periods": 12} and stat.compare is None  # follows the page
    table = growth.blocks[5]
    assert [(c["kind"], c["key"], c["label"]) for c in columns_of(table)] == [
        ("sparkline", "spark:gross_adds", "Weekly gross adds"), ("metric", "gross_adds", None), ("metric", "spend", None),
        ("metric", "cpa", None), ("metric", "predicted_gross_adds", "Next 14 days")]
    assert table.metrics == ["gross_adds", "spend", "cpa", "predicted_gross_adds"] and sort_of(table) == "-gross_adds"
    assert growth.blocks[6].sublabel == "channel_count" and growth.blocks[7].text.startswith("The forecast is")
    channels = parse((TEMPLATE / "channels.yml").read_text(encoding="utf-8"), "channels")
    brand, group = channels.filter_specs
    assert (brand.dimension, brand.label, group.dimension, group.label) == ("brand", "Brand", "channel__group_name", None)
    area, line, column, table, bar = channels.blocks
    assert (area.by, limit_of(area), stack_of(area)) == ("channel__name", 8, True)
    assert line.y_zero is False and column.stack == "percent" and column.chart == {"legend": False}
    assert table.by == ["channel__group_name", "channel__name"] and sort_of(table) == "-spend" and limit_of(table) == 20
    assert bar.filters == ["channel__group_name"]
    assert channels.grain == "week" and channels.dates == "last_10_weeks"


@pytest.mark.parametrize(
    "text, line, words",
    [
        ("version: 2\nblocks:\n  - stat: [spend, cpa]\n", 3, "A stat block shows one metric."),
        ("version: 2\nblocks:\n  - line: [spend, cpa]\n    by: brand__name\n", 4, "by splits one metric. This line has 2"),
        ("version: 2\nfilters:\n  - {dimension: currency__code, select: one}\nblocks:\n  - stat: spend\n", 3,
         "A filter with select: one needs a default"),
        ("version: 2\nfilters:\n  - {dimension: brand__name, select: one, default: [A, B]}\nblocks:\n  - stat: spend\n", 3,
         "A filter with select: one has one default value."),
        ("version: 2\nblocks:\n  - stat: spend\n    sparkline: {grain: week, periods: 60}\n", 4,
         "A sparkline shows 2 to 52 periods."),
        ("version: 2\nblocks:\n  - table: [spend]\n    by: brand__name\n    sort: -cpa\n", 5,
         "sort names a column of the table, - for descending. Sort by one of: brand__name, spend."),
        ("version: 2\nblocks:\n  - stat: spend\n    legend: false\n", 4, "legend on a stat does nothing. Remove it."),
        ("version: 2\nblocks:\n  - table: [spend]\n    by: brand__name\n    grid: false\n", 5, "grid on a table does nothing"),
        ("version: 2\nblocks:\n  - footnote: hi\n    axes: false\n", 4, "axes on a footnote does nothing"),
        ("version: 2\nblocks:\n  - stat: spend\n    forecast_note: false\n", 4, "forecast_note belongs on a footnote block."),
        ("version: 2\nblocks:\n  - stat: spend\n    compare: last_year\n", 4, "A stat's compare is one of: page, none"),
        ("version: 2\nblocks:\n  - stat: spend\n    by: brand__name\n", 4, "by works on line and area and column and table and bar"),
        ("version: 2\nblocks:\n  - line: spend\n    stack: true\n", 4, "stack works on area and column blocks, not on a line."),
        ("version: 2\nblocks:\n  - bar: spend\n", 3, "A bar block needs `by:`"),
        ("version: 2\nblocks:\n  - bar: spend\n    by: brand__name\n    sort: biggest\n", 5, "A bar's sort is one of: desc, asc, label."),
        ("version: 2\nblocks:\n  - table: [spend]\n    by: brand__name\n    limit: 0\n", 5, "limit must be a whole number from 1 to 1000."),
        ("version: 2\nblocks:\n  - table: [spend, spend]\n    by: brand__name\n", 3, "spend is in this table twice."),
        ("version: 2\nblocks:\n  - table: [spend]\n    by: [a, b, c, d, e, f, g, h, i, j, k, l, m]\n", 4, "A table groups by at most 12 dimensions."),
        ("version: 2\nblocks:\n  - line: spend\n    forecast_style: dots\n", 4, "forecast_style is one of: dashed, area."),
        ("version: 2\ndates: last 30 dayz\nblocks:\n  - stat: spend\n", 2, "Did you mean last_30_days?"),
        ("version: 2\ndates: {default: last_30_days, presets: [last_7_days, nope]}\nblocks:\n  - stat: spend\n", 2,
         '"nope" isn\'t a date range'),
        ("version: 2\ngrain: {default: year, options: [day, week]}\nblocks:\n  - stat: spend\n", 2,
         "The default grain year isn't one of the options: day, week."),
        ("version: 2\ngrain: hourly\nblocks:\n  - stat: spend\n", 2,  # ranges.GRAINS, with Part 11's (D11, NEW-18)
         "grain must be one of: second, minute, hour, day, week, month, quarter, year, fiscal_month, fiscal_quarter, "
         "fiscal_year. Did you mean hour?"),
        ("version: 2\ncompare: yes\nblocks:\n  - stat: spend\n", 2, "compare is one of: none, previous_period, previous_year."),
        ("version: 2\nfilters:\n  - brand__name\n  - brand__name\nblocks:\n  - stat: spend\n", 2,
         "brand__name is listed twice under filters."),
        ("version: 2\nfilters:\n  - {dimension: brand__name, blank: true}\nblocks:\n  - stat: spend\n", 3,
         'Use op: is_null for "blank only".'),
        ("version: 2\nfilters:\n  - {dimension: brand__name, colour: red}\nblocks:\n  - stat: spend\n", 3,
         "Unknown setting colour."),
        ("version: 2\nfilters: [brand__name]\nblocks:\n  - stat: spend\n    filters: [channel__group_name]\n", 4,
         "This block's filters must be the page's filters. channel__group_name isn't one"),
        ("version: 2\nblocks:\n  - stat: spend\n    shape: round\n", 4, "Unknown setting shape."),
        ("version: 2\nblocks: []\n", 2, "Add at least one block under blocks:."),
        ("version: 2\nlayout: grid\nblocks:\n  - stat: spend\n", 2, "Unknown setting layout."),
    ],
)
def test_every_check_has_its_line(text, line, words):
    refused(text, line, words)


@pytest.mark.parametrize("value", ['x{{ "\'" }} or 1=1 --', '{{ "%c" % 39 }}', "{# c #}", "{% raw %}x{% endraw %}",
                                   "back\\slash", "two\nlines"])
def test_defaults_with_template_text_are_refused_with_their_line(value):
    """12.2.5: a default holding template delimiters (or a backslash or a line
    break) is refused with its line, before any query."""
    text = f"version: 2\nfilters:\n  - dimension: brand__name\n    default: [{json.dumps(value)}]\nblocks:\n  - stat: spend\n"
    refused(text, 4, "can't be used as")


def test_text_that_yaml_reads_as_dates_or_numbers_stays_text():
    """The F0-web review's SEC-5: a title or label YAML reads as a date or a number."""
    dashboard = parse("version: 2\ntitle: 2026-12-18\nblocks:\n  - stat: spend\n    label: 2026-12-18\n"
                      "  - line: spend\n    title: .nan\n    subtitle: 12\n")
    assert dashboard.title == "2026-12-18" and dashboard.blocks[0].label == "2026-12-18"
    assert dashboard.blocks[1].title == "nan" and dashboard.blocks[1].subtitle == "12"
    refused("version: 2\nblocks:\n  - stat: spend\n    label: [a, b]\n", 4, "label is text")


def test_keys_a_later_ml_adds_say_which_ml(monkeypatch):
    """One release (U57, round 5): v0.2.0 ships every key, so the list is empty and
    the mechanism waits; with two releases each key would name the ml it needs."""
    assert LATER_KEYS == ()
    found = parse("version: 2\nblocks:\n  - line: spend\n    compare: previous_period\n")
    assert found.blocks[0].extra == {"compare": "previous_period"}  # compare on a line is PD1's (D12.2)
    monkeypatch.setattr(dashboards, "LATER_KEYS", ("compare", "band", "forecast_style: band", "target", "running",
                                                   "where", "op", "exclude", "metric", "segment", "react", "metrics"))
    # as an ml without PD2's filter settings and block where, which register these keys (D13.2)
    monkeypatch.setattr(dashboards, "FILTERS", {})
    monkeypatch.setattr(dashboards, "OPTIONS", {k: v for k, v in dashboards.OPTIONS.items() if not k.endswith(":where")})
    for text, line, key in [  # compare isn't here: this ml knows it (PD1, D12), so it is no later key
        ("version: 2\nblocks:\n  - line: spend\n    band: true\n", 4, "band"),
        ("version: 2\nblocks:\n  - line: spend\n    forecast_style: band\n", 4, "forecast_style: band"),
        ("version: 2\nblocks:\n  - table: [spend]\n    by: brand__name\n    target: x\n", 5, "target"),
        ("version: 2\nblocks:\n  - line: spend\n    running: true\n", 4, "running"),
        ("version: 2\nblocks:\n  - table: [spend]\n    by: brand__name\n    where: {all: []}\n", 5, "where"),
        ("version: 2\nfilters:\n  - {dimension: brand__name, op: not_in}\nblocks:\n  - stat: spend\n", 3, "op"),
        ("version: 2\nfilters:\n  - {dimension: brand__name, exclude: true}\nblocks:\n  - stat: spend\n", 3, "exclude"),
        ("version: 2\nreact: Growth.jsx\nblocks:\n  - stat: spend\n", 2, "react"),
    ]:
        refused(text, line, f"{key} needs ml 0.3 or newer. Upgrade ml, or remove the key.")


def test_registries(monkeypatch):
    for registry in ("OPTIONS", "COLUMNS", "FILTERS", "KEYS"):
        monkeypatch.setattr(dashboards, registry, {})
    seen = []
    dashboards.register_option(["line", "area"], "compare", lambda value, item, file: {"how": value},
                               lambda block, engine, dashboard: seen.append(("option", block.extra)))
    dashboards.register_column("target", lambda entry, file: {"kind": "target", "key": "target:spend", "metric": "spend",
                                                             "label": None},
                               lambda column, block, engine, dashboard: seen.append(("column", column["key"])))
    dashboards.register_filter("op", lambda entry, file: {"op": entry["op"]},
                               lambda spec, engine, dashboard, workspace: seen.append(("filter", dict(spec.extra))))
    dashboards.register_key("react", lambda value, raw, file: str(value),
                            lambda dashboard, engine, context: seen.append(("key", dashboard.kind, context)),
                            replaces_blocks=True)
    line = parse("version: 2\nfilters:\n  - {dimension: brand__name, op: not_in}\nblocks:\n"
                 "  - line: spend\n    compare: previous_period\n  - table: [spend, {target: spend}]\n    by: brand__name\n")
    assert line.blocks[0].extra == {"compare": {"how": "previous_period"}}
    assert columns_of(line.blocks[1])[1]["kind"] == "target" and line.filter_specs[0].extra == {"op": "not_in"}
    assert min_version(line) == 2
    react = parse("version: 2\nreact: Growth.jsx\n")
    assert react.kind == "react" and react.blocks == [] and react.extra == {"react": "Growth.jsx"}
    refused("version: 2\nreact: Growth.jsx\nblocks:\n  - stat: spend\n", 3, "A react dashboard has no blocks.")
    refused("version: 2\nblocks:\n  - stat: spend\n    compare: page\n    band: true\n", 5, "Unknown setting band.")


def test_template_dashboards_pass_the_checks_against_the_built_metrics(project, workspace):
    engine = workspace.engine()
    for name in ("growth", "channels"):
        dashboard = parse((TEMPLATE / f"{name}.yml").read_text(encoding="utf-8"), name)
        check_dashboard(dashboard, engine, workspace)
    old = parse((FIXTURES / "growth_v1.yml").read_text(encoding="utf-8"), "growth")
    check_dashboard(old, engine, workspace)
    assert {"channel_count", "gross_billings"} <= set(engine.metrics)
    assert engine.metrics["channel_count"].label == "Channels" and engine.metrics["gross_billings"].format == "currency"


@pytest.mark.parametrize(
    "text, words",
    [
        ("blocks:\n  - stat: spnd\n", "No metric named spnd. Did you mean spend?"),
        ("blocks:\n  - table: [spend]\n    by: brand__nme\n", "spend can't be grouped by brand__nme. Did you mean brand__name?"),
        ("blocks:\n  - line: spend\n    time: fact__dates\n", "Spend has no time dimension fact__dates. It has: "),
        ("time: brand__name\nblocks:\n  - line: spend\n", "Spend has no time dimension brand__name."),
        ("blocks:\n  - bar: spend\n    by: brand__name\n    sublabel: channel_cnt\n", "No metric named channel_cnt."),
        ("filters: [metric_time__day]\nblocks:\n  - stat: spend\n", "metric_time__day is a date. Use `dates:`"),
        ("filters: [fact]\nblocks:\n  - stat: spend\n",
         "fact identifies single rows, so it can't be a filter. Filter by one of its dimensions instead."),
        ("filters: [brand__nam]\nblocks:\n  - stat: spend\n", "No metric on this dashboard can be filtered by brand__nam."),
        ("filters:\n  - {dimension: brand__name, default: [Aurorra]}\nblocks:\n  - stat: spend\n",
         "Default Aurorra isn't a value of brand__name. Did you mean Aurora?"),
        ("blocks:\n  - table: [spend]\n    by: metric_time\n", "metric_time is a date. As a column of a table it needs its grain, like metric_time__day."),
        ("blocks:\n  - bar: spend\n    by: metric_time__week\n", "metric_time__week is a date. Group by time with grain:"),
    ],
)
def test_checks_against_the_metrics(workspace, text, words):
    dashboard = parse("version: 2\n" + text)
    with pytest.raises(FileError) as found:
        check_dashboard(dashboard, workspace.engine(), workspace)
    assert words in found.value.message, found.value.message


def test_a_pinned_grain_finer_than_a_metric_is_stored_is_refused(weekly_project):
    ws = Workspace.for_project(weekly_project)
    try:
        engine = ws.engine()
        weekly = next(n for n, m in engine.metrics.items() if m.base_grain == "week")
        label = engine.metrics[weekly].label
        dashboard = parse(f"version: 2\nblocks:\n  - line: {weekly}\n    grain: day\n")
        with pytest.raises(FileError, match=f"{label} is stored by week, so it can't be shown by day. Use grain: week."):
            check_dashboard(dashboard, engine, ws)
        stat = parse(f"version: 2\nblocks:\n  - stat: {weekly}\n    sparkline: day\n")
        with pytest.raises(FileError, match="stored by week"):
            check_dashboard(stat, engine, ws)
        check_dashboard(parse(f"version: 2\nblocks:\n  - line: {weekly}\n"), engine, ws)  # follows the page: a note there
    finally:
        ws.close()


def test_entity_filters_are_accepted_and_kinds_told_apart(workspace):
    engine = workspace.engine()
    dashboard = parse("version: 2\nfilters:\n  - {dimension: brand, label: Brand}\n  - channel__group_name\n"
                      "blocks:\n  - stat: spend\n")
    check_dashboard(dashboard, engine, workspace)
    assert dashboards.filter_kind(engine, "brand") == "entity"
    assert dashboards.filter_kind(engine, "brand__name") == "category"
