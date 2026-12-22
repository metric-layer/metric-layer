"""Parity (contract Part 12, NEW-1.10): every block of the template's dashboards
(growth.yml, currencies.yml and channels.yml) gives the same numbers through the
dbt Cloud engine, against the fake server, as through the local engine; and
2.4.2 rule 7's agreements hold on both.

A dbt Cloud project has no ml predictions (NEW-1.2), so the blocks are compared
with the predicted metric taken out: the stat that shows only it is left out, and
the line and table show their other metrics."""

from __future__ import annotations

import json
import math

import pytest
import yaml

from metric_layer import dashboard_api
from metric_layer.dbtcloud import fake
from metric_layer.workspace import FileStore, Workspace

IGNORED = {"ms", "sql", "provenance"}  # how long a request took, its SQL, the build's time


@pytest.fixture(scope="module")
def server(project):
    with fake.serve(project, port=fake.free_port()) as running:
        yield running


@pytest.fixture(scope="module")
def dashboards(project, tmp_path_factory):
    """The template's dashboards without ml's predicted metric."""
    folder = tmp_path_factory.mktemp("parity") / "dashboards"
    folder.mkdir()
    for path in sorted((project.root / "dashboards").glob("*.yml")):
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        blocks = []
        for block in data["blocks"]:
            if "predicted_" in json.dumps(block):
                if isinstance(block.get("line"), list):
                    block = {**block, "line": [m for m in block["line"] if not m.startswith("predicted_")]}
                elif isinstance(block.get("table"), list):
                    block = {**block, "table": [c for c in block["table"] if "predicted_" not in json.dumps(c)]}
                else:
                    continue
            blocks.append(block)
        data["blocks"] = blocks
        (folder / path.name).write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True), encoding="utf-8")
    return folder


@pytest.fixture(scope="module")
def both(project, server, dashboards, tmp_path_factory):
    # The same zone as the template: today's hours are the project zone's (PD1's hourly visits)
    acme = fake.new_project(tmp_path_factory.mktemp("parity_cloud") / "acme", zone=project.zone())
    fake.synced(acme, server)
    store = FileStore(dashboards, "dashboards")
    local = Workspace.for_project(project).with_store(store)
    cloud = fake.workspace(acme, server).with_store(store)
    yield local, cloud
    local.close()
    cloud.close()


def _leaves(value, path=""):
    if isinstance(value, dict):
        for key, item in value.items():
            if key not in IGNORED:
                yield from _leaves(item, f"{path}.{key}")
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _leaves(item, f"{path}[{index}]")
    else:
        yield path, value


def _differences(left: dict, right: dict) -> list:
    a, b = dict(_leaves(left)), dict(_leaves(right))
    found = []
    for key in sorted(set(a) | set(b)):
        x, y = a.get(key, "<missing>"), b.get(key, "<missing>")
        if isinstance(x, float) and isinstance(y, (int, float)) and not isinstance(y, bool) \
                and math.isclose(x, y, rel_tol=1e-9, abs_tol=1e-9):
            continue
        if x != y:
            found.append((key, x, y))
    return found


def test_the_template_dashboards_cover_what_parity_needs(both):
    local, _ = both
    assert local.store.names() == ["channels", "currencies", "growth", "today"]


# today offers the grains hour and day (PD1): ranges of hours across midnight, a whole day, a week by day
OTHER_REQUESTS = {"today": ({"dates": "last_24_hours"}, {"dates": "yesterday", "grain": "day"},
                            {"dates": "last_7_days", "grain": "day"})}


@pytest.mark.parametrize("name", ["growth", "currencies", "channels", "today"])
def test_every_block_gives_the_same_numbers_on_both_engines(both, name):
    local, cloud = both
    dashboard = local.dashboard(name)
    assert cloud.dashboard(name).blocks == dashboard.blocks
    for index in range(len(dashboard.blocks)):
        for request in ({}, *OTHER_REQUESTS.get(name, ({"dates": "last_30_days", "grain": "week"},))):
            mine = dashboard_api.block(cloud, name, index, dict(request))
            theirs = dashboard_api.block(local, name, index, dict(request))
            assert _differences(theirs, mine) == [], (name, index, request)


def test_filters_and_a_brand_key_filter_agree(both):
    local, cloud = both
    group = local.values("channel__group_name")[0]
    assert cloud.values("channel__group_name") == local.values("channel__group_name")
    for request in ({"filters": {"brand__name": ["Aurora", "Comet"]}},
                    {"filters": {"brand": ["Bolt"], "channel__group_name": [group]}}):
        name = "growth" if "brand__name" in request["filters"] else "channels"
        for index in range(len(local.dashboard(name).blocks)):
            mine = dashboard_api.block(cloud, name, index, dict(request))
            theirs = dashboard_api.block(local, name, index, dict(request))
            assert _differences(theirs, mine) == [], (name, index, request)


def test_stats_lines_and_tables_agree_on_both_engines(both):
    """2.4.2 rule 7: the stat equals the table's total; an additive stat equals its
    line's buckets at any grain; CPA is a ratio of totals. 5 Nov to 9 Dec cuts
    weeks and months."""
    body = {"dates": "between_2026-11-05_2026-12-09", "compare": "none"}
    for ws in both:
        blocks = ws.dashboard("growth").blocks
        index = {(b.type, tuple(b.metrics) if hasattr(b, "metrics") else ()): i for i, b in enumerate(blocks)}
        stat_of = {b.metrics[0]: i for i, b in enumerate(blocks) if b.type == "stat"}
        line = next(i for i, b in enumerate(blocks) if b.type == "line")
        table = next(i for i, b in enumerate(blocks) if b.type == "table")
        assert index  # the dashboard's shape is as the template writes it
        stat = dashboard_api.block(ws, "growth", stat_of["gross_adds"], dict(body))["value"]
        spend = dashboard_api.block(ws, "growth", stat_of["spend"], dict(body))["value"]
        cpa = dashboard_api.block(ws, "growth", stat_of["cpa"], dict(body))["value"]
        rows = dashboard_api.block(ws, "growth", table, dict(body))
        assert rows["totals"]["gross_adds"] == stat and rows["totals"]["spend"] == spend
        assert rows["totals"]["cpa"] == pytest.approx(cpa) and cpa == pytest.approx(spend / stat)
        assert sum(r["gross_adds"] for r in rows["rows"]) == stat
        for grain in ("day", "week", "month"):
            found = dashboard_api.block(ws, "growth", line, {**body, "grain": grain})
            assert sum(r["gross_adds"] or 0 for r in found["rows"]) == stat, grain
