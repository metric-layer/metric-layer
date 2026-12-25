"""Chart options and colours in dashboard files (contract Part 12, 12.2.2): every
check with its line, the colour rules and contrast, and the checks against the
metrics. What the options do to a block's rows is tested with the page API."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from metric_layer import chartopts, colors
from metric_layer.dashboards import check_block, parse_dashboard
from metric_layer.files import FileError


def parse(blocks: str):
    return parse_dashboard("version: 2\nblocks:\n" + blocks, "x", "dashboards/x.yml")


def refused(blocks: str, line: int, words: str):
    with pytest.raises(FileError) as found:
        parse(blocks)
    assert found.value.line == line, str(found.value)
    assert words in found.value.message, found.value.message


@pytest.mark.parametrize(
    "blocks, line, words",
    [
        ("  - stat: spend\n    labels: true\n", 4, "labels on a stat does nothing. Remove it."),
        ("  - table: [spend]\n    by: brand__name\n    labels: true\n", 5, "labels on a table does nothing. Remove it."),
        ("  - footnote: hi\n    legend: false\n", 4, "legend on a footnote does nothing"),
        ("  - stat: spend\n    grid: false\n", 4, "grid on a stat does nothing"),
        ("  - line: spend\n    tooltip: false\n", 4, "tooltip isn't an option: tooltips are always on."),
        ("  - line: spend\n    decimals: 7\n", 4, "decimals must be a whole number from 0 to 6."),
        ("  - line: spend\n    decimals: {left: 1, middle: 2}\n", 4, "decimals takes one value, or left: and right:"),
        ("  - line: spend\n    decimals: {right: 2}\n", 4, "decimals sets right:, but the block has no right: metrics."),
        ("  - line: spend\n    ticks: 1\n", 4, "ticks must be a whole number from 2 to 20."),
        ("  - line: spend\n    opacity: 0.25\n", 4, "opacity must be from 0.1 to 1, in steps of 0.1."),
        ("  - line: spend\n    opacity: 0\n", 4, "opacity must be from 0.1 to 1"),
        ("  - line: spend\n    grid: {x: false, z: true}\n", 4, "grid is true, false, or {x: true, y: false}."),
        ("  - line: spend\n    labels: 1\n", 4, "labels is true, false or percent."),
        ("  - line: spend\n    right_type: area\n", 4, "right_type needs right:, the metrics on the right axis."),
        ("  - line: spend\n    right: [cpa, gross_adds, spend]\n", 4, "At most 2 metrics go on the right axis."),
        ("  - line: spend\n    right: [cpa, gross_adds]\n    right_by: brand__name\n", 5, "right_by splits one right-axis metric"),
        ("  - line: spend\n    right: cpa\n    right_stack: true\n", 5, "right_stack works when right_type is area or column."),
        ("  - column: spend\n    x: brand__name\n    grain: week\n", 4, "grain doesn't apply when x is a dimension. Remove one."),
        ("  - column: spend\n    x: brand__name\n    by: channel__name\n", 4, "can't also group by"),
        ("  - line: spend\n    sort: -spend\n", 4, "sort works on a chart whose x is a dimension"),
        ("  - column: spend\n    x: brand__name\n    sort: -cpa\n", 5, "sort names a metric of the chart or its x dimension"),
        ("  - column: spend\n    colors: {Aurora: pink}\n", 4, "pink isn't a colour. Use a token like series-3"),
        ("  - column: spend\n    colors: {Aurora: '#A58BF0'}\n", 4,
         "#A58BF0 is too light for the light theme (2.8:1; lines need 3:1). Use a darker colour, a token like series-3, "
         "or {light: …, dark: …}."),
        ("  - column: spend\n    colors: {Aurora: '#0F1115'}\n", 4, "#0F1115 is too dark for the dark theme"),
        ("  - column: spend\n    colors: {Aurora: {light: '#2D5BE3'}}\n", 4, "A colour pair has exactly light and dark"),
        ("  - line: spend\n    colors: each\n", 4, "colors: each works on a bar or column with one metric and no by."),
        ("  - line: spend\n    x: 3\n", 4, "x is time, or a dimension like brand__name."),
    ],
)
def test_every_check_has_its_line(blocks, line, words):
    refused(blocks, line, words)


def test_options_parse_to_plain_values():
    combo, line, bar = parse("""\
  - column: spend
    by: brand__name
    right: [cpa]
    decimals: {left: 0, right: 2}
    ticks: {left: 5, right: 5}
    opacity: {left: 0.8}
    grid: {x: false, y: true}
    colors: {Aurora: series-1, cpa: "#737B87"}
  - line: [gross_adds, cpa]
    right: cpa
    right_by: brand__name
    labels: percent
    axes: {x: false}
  - bar: spend
    by: brand__name
    colors: each
    legend: false
""").blocks
    assert combo.chart == {
        "grid": {"x": False, "y": True}, "decimals": {"left": 0, "right": 2}, "ticks": {"left": 5, "right": 5},
        "opacity": {"left": 0.8}, "colors": {"Aurora": "series-1", "cpa": {"light": "#737B87", "dark": "#737B87"}},
        "right": ["cpa"], "right_type": "line"}
    assert combo.metrics == ["spend", "cpa"]  # right-axis metrics join the block's
    assert line.chart["right_type"] == "line" and line.chart["right_stack"] is False and line.metrics == ["gross_adds", "cpa"]
    assert line.chart["axes"] == {"x": False, "y": True}
    assert bar.chart == {"legend": False, "colors": "each"}


def test_colours():
    for token, (light, dark) in colors.TOKENS.items():
        assert colors.contrast(light, colors.CARD["light"]) >= 3, token
        assert colors.contrast(dark, colors.CARD["dark"]) >= 3, token
    assert round(colors.contrast("#A58BF0", "#FFFFFF"), 2) == 2.78
    assert colors.parse_color("#888888", pytest.fail) == {"light": "#888888", "dark": "#888888"}  # passes both
    assert colors.parse_color({"light": "series-3", "dark": "#9BD469"}, pytest.fail) == {"light": "#0A3A58", "dark": "#9BD469"}
    assert colors.parse_color("accent", pytest.fail) == "accent"
    with pytest.raises(ValueError, match="isn't a colour"):
        colors.parse_color("red; background: url(x)", lambda m: (_ for _ in ()).throw(ValueError(m)))
    assigned = colors.assign(["Aurora", "Bolt", "Comet", "Delta", "Ember"])
    assert sorted(assigned.values()) == sorted(set(assigned.values()))  # no repeat while a colour is free
    assert assigned == colors.assign(["Ember", "Delta", "Comet", "Bolt", "Aurora", "Aurora"])  # order doesn't matter
    nine = colors.assign([f"v{i}" for i in range(9)])
    assert len(set(nine.values())) == 8 and nine["v8"] == 1  # past eight, colours repeat in order
    assert colors.fnv1a32("") == 0x811C9DC5 and colors.fnv1a32("a") == 0xE40C292C


def fake_engine():
    metrics = {
        "gross_adds": SimpleNamespace(label="Gross adds", format="count", kind="simple", agg="sum"),
        "spend": SimpleNamespace(label="Spend", format="currency", kind="simple", agg="sum"),
        "cpa": SimpleNamespace(label="CPA", format="currency", kind="ratio", agg=None),
        "rate": SimpleNamespace(label="Conversion rate", format="percent", kind="ratio", agg=None),
        "predicted": SimpleNamespace(label="Predicted gross adds", format="count", kind="simple", agg="sum"),
    }
    dimensions = {name: ["brand__name", "channel__group_name", "metric_time__day"] for name in metrics}
    dimensions["predicted"] = ["brand__name", "metric_time__day"]
    return SimpleNamespace(
        metrics=metrics,
        time_dimensions={"metric_time__day"},
        dimensions=lambda metric: dimensions[metric],
        entities=lambda metric: ["brand", "fact"],
        row_entities=lambda metric: {"fact"},
        time_dimensions_of=lambda metric: {"metric_time": "day"},
        check_metric=lambda name: None,
        check_dimension=lambda name, metrics: None,
    )


@pytest.mark.parametrize(
    "blocks, words",
    [
        ("  - column: [gross_adds, predicted]\n    x: channel__group_name\n",
         "Predicted gross adds can't be grouped by channel__group_name. It has: brand__name, brand."),
        ("  - area: rate\n    by: brand__name\n", "Conversion rate is a percent; stacked percents don't add up. Use stack: false."),
        ("  - column: spend\n    right: rate\n    right_type: column\n    right_by: brand__name\n",
         "Conversion rate is a percent; stacked percents don't add up."),
        ("  - line: [cpa]\n    labels: percent\n", "CPA's labels can't be percents: its parts don't add up. Use labels: true."),
        ("  - line: spend\n    right: [spnd]\n", "No metric named spnd. Did you mean spend?"),
        ("  - line: spend\n    right: cpa\n    right_by: channel__name\n", "CPA can't be grouped by channel__name."),
    ],
)
def test_checks_against_the_metrics(blocks, words):
    dashboard = parse(blocks)
    with pytest.raises(FileError) as found:
        check_block(dashboard.blocks[0], fake_engine(), dashboard)
    assert found.value.line == 3 and words in found.value.message, found.value.message


def test_allowed_options_pass_the_checks_and_other_modules_can_allow_options():
    dashboard = parse("  - area: rate\n    by: brand__name\n    stack: false\n  - column: [gross_adds, spend]\n"
                      "    x: brand\n    labels: percent\n")
    for block in dashboard.blocks:
        check_block(block, fake_engine(), dashboard)
    assert not chartopts.applies("ticks", "pie")
    chartopts.allow("ticks", "pie")
    try:
        assert chartopts.applies("ticks", "pie")
    finally:
        chartopts.APPLIES["ticks"].discard("pie")
