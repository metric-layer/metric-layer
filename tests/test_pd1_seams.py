"""The seams Part 11's PD1 (D11: hour and fiscal grains) fills in. With no hour,
minute, second or fiscal grain involved, every surface behaves as before: these
tests hold before PD1's ranges, planner and engine land, and after."""

from __future__ import annotations

import json
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from metric_layer import dashboard_api, ranges
from metric_layer.calendar import CALENDAR
from metric_layer.workspace import Workspace

TODAY = date(2026, 12, 18)
NOW = datetime(2026, 12, 18, 14, 30, tzinfo=ZoneInfo("America/Los_Angeles"))
DAY_TO_YEAR = ("day", "week", "month", "quarter", "year")
PHRASES = ["last_7_days", "this_month", "previous_quarter", "last_12_months", "next_7_days_incl",
           "between_2026-11-03_2026-12-02", "this_year", "all"]


def _days(found: ranges.DateRange | None) -> tuple | None:
    return None if found is None else (found.phrase, found.label, found.start, found.end, found.describe())


def _buckets(found: ranges.DateRange, grain: str, **when) -> list[tuple]:
    return [(b.start, b.days, b.of, b.partial, b.to_date, b.key, b.payload())
            for b in ranges.buckets(found, grain, TODAY, **when)]


@pytest.mark.parametrize("phrase", PHRASES)
def test_ranges_of_days_ignore_now_and_the_calendar_year(phrase):
    plain = ranges.resolve(phrase, TODAY)
    timed = ranges.resolve(phrase, TODAY, now=NOW, calendar=CALENDAR)
    assert _days(timed) == _days(plain)
    assert ranges.extras(timed) == {}
    for how in ranges.COMPARE:
        assert _days(ranges.compare(timed, how, TODAY, now=NOW, calendar=CALENDAR)) == \
            _days(ranges.compare(plain, how, TODAY))
    if plain.start is None or plain.end is None:
        return
    for grain in DAY_TO_YEAR:
        if ranges.grain_allowed(plain, grain):
            found = _buckets(timed, grain, now=NOW, calendar=CALENDAR)
            assert found == _buckets(plain, grain)
            assert all(key == start.isoformat() and payload == {"days": days, "of": of, "toDate": to_date}
                       for start, days, of, _, to_date, key, payload in found)


def test_grains_of_days_to_years_keep_their_order_spans_and_keys():
    assert sorted(DAY_TO_YEAR, key=ranges.RANK.__getitem__) == list(DAY_TO_YEAR)
    for index, grain in enumerate(DAY_TO_YEAR):
        assert ranges.grains_from(grain, CALENDAR) == list(DAY_TO_YEAR[index:])
        span = ranges.periods_ending(TODAY, grain, 12, TODAY, now=NOW, calendar=CALENDAR)
        last = ranges.period_start(TODAY, grain)
        assert (span.start, span.end) == (ranges.shift(last, grain, -11), TODAY)
        assert ranges.instants(span) == {}
        assert ranges.period_key(pd.Timestamp(last), grain, "America/Los_Angeles") is None
        assert ranges.labels([last.isoformat(), None, "x"], grain, CALENDAR, "America/Los_Angeles") == {}


@pytest.fixture
def ws(project, monkeypatch) -> Workspace:
    monkeypatch.setenv("ML_TODAY", "2026-12-18")
    monkeypatch.delenv("ML_NOW", raising=False)
    return Workspace.for_project(project)


def test_now_is_ml_now_else_noon_of_ml_today_and_fixes_today(ws, project, monkeypatch):
    now = ws.now()
    assert now.tzinfo is not None and now.replace(tzinfo=None) == datetime(2026, 12, 18, 12, 0)
    monkeypatch.delenv("ML_TODAY")
    monkeypatch.setenv("ML_NOW", "2026-12-17T23:30:15")
    assert ws.now().replace(tzinfo=None) == datetime(2026, 12, 17, 23, 30, 15)
    assert ws.today() == date(2026, 12, 17)
    assert ws.calendar is project.calendar
    assert ws.with_store(ws.store).calendar is ws.calendar


def test_project_payload_adds_now_and_calendar_and_keeps_the_units(ws):
    info = dashboard_api.project_info(ws)
    assert info["today"] == "2026-12-18"
    assert datetime.fromisoformat(info["now"]) == ws.now()
    assert info["calendar"] == {"kind": "calendar"}
    units = {u["unit"]: u for u in info["units"]}
    assert all(units[g + "s"] == {"unit": g + "s", "label": g + "s", "available": True} for g in DAY_TO_YEAR)


def test_describe_keeps_each_dashboards_grains_of_days_to_years(ws):
    assert [g for g in ranges.available_grains(ws) if g in DAY_TO_YEAR] == list(DAY_TO_YEAR)
    for name in ws.store.names():
        dashboard = ws.dashboard(name)
        found = dashboard_api.describe(ws, name)
        expected = [g for g in dashboard.grains if g in DAY_TO_YEAR]
        assert [g for g in found["grain"]["options"] if g in DAY_TO_YEAR] == expected, name
        for preset in found["dates"]["presets"]:
            found = ranges.resolve(preset["phrase"], TODAY, now=ws.now(), calendar=ws.calendar)
            allowed = [g for g in expected if ranges.grain_allowed(found, g)]
            assert [g for g in preset["grains"] if g in DAY_TO_YEAR] == allowed, (name, preset["phrase"])


def test_blocks_by_day_key_their_periods_by_first_day(ws):
    dashboard = ws.dashboard("growth")
    for index, block in enumerate(dashboard.blocks):
        found = dashboard_api.block(ws, "growth", index, {"dates": "last_30_days", "grain": "week"})
        rows = found.get("rows")
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and "period" in row:
                assert date.fromisoformat(row["period"]).weekday() == 0, (block.type, row)
        for key, flags in (found.get("partial") or {}).items():
            assert date.fromisoformat(key) and set(flags) == {"days", "of", "toDate"}, (block.type, key)
        assert "labels" not in found
    assert any(isinstance(dashboard_api.block(ws, "growth", i, {"grain": "week"}).get("partial"), dict)
               for i in range(len(dashboard.blocks)))


def test_a_build_that_cant_be_read_is_not_built(project, tmp_path, monkeypatch):
    """A metrics file cut short (dbt writing it), not UTF-8, not JSON, not dbt's
    metrics, or metrics MetricFlow refuses (one named twice): the engine refuses it
    with a ProjectError whose first line says why, so the grain switch offers every
    grain, GET /project answers and a dashboard is a 409 that quotes why, never a
    500 (the MCP page's status: test_mcp)."""
    from metric_layer.engine import Engine
    from metric_layer.files import ProjectError
    from metric_layer.workspace import FileStore

    monkeypatch.setenv("ML_TODAY", "2026-12-18")
    text = project.manifest.read_text(encoding="utf-8")
    twice = json.loads(text)
    twice["metrics"].append(dict(twice["metrics"][0]))
    # Cut inside a name: a cut at a fixed place falls on another part of the file wherever the disk
    # lists the models in another order, and JSON's reader then says something else.
    cut = text[:text.index('"node_relation"') + 5].encode("utf-8")
    duplicate = json.dumps(twice).encode("utf-8")
    manifest = tmp_path / "semantic_manifest.json"
    for body, why in ((cut, "is cut short or isn't JSON (Unterminated string starting at: "),
                      (b"\xff\xfe{}", "isn't UTF-8 text ('utf-8' codec can't decode byte 0xff in position 0"),
                      (b"[1, 2]", "isn't dbt's metrics ("), (b'{"metrics": "x"}', "isn't dbt's metrics ("),
                      (duplicate, "can't be served by MetricFlow (A duplicate metric was found in the manifest)")):
        manifest.write_bytes(body)
        with pytest.raises(ProjectError) as refused:
            Engine(manifest, project.warehouse)
        first, then = str(refused.value).split("\n")
        assert first.startswith(f"semantic_manifest.json {why}") and first.endswith(")"), first
        assert then == "Run ml build again."
    for body, why in ((cut, r"is cut short or isn't JSON \(Unterminated string starting at: line \d+ column \d+ \(char \d+\)\)"),
                      (duplicate, r"can't be served by MetricFlow \(A duplicate metric was found in the manifest\)")):
        manifest.write_bytes(body)
        ws = Workspace(manifest, project.warehouse, FileStore(project.dashboards, "dashboards"), project.name)
        try:
            assert ranges.available_grains(ws) == [g for g in ranges.GRAINS if g not in ranges.FISCAL]  # as before a build
            assert dashboard_api.project_info(ws)["today"] == "2026-12-18"
            with pytest.raises(dashboard_api.NotBuilt) as refused:
                dashboard_api.describe(ws, "growth")
            assert re.fullmatch(rf"The last build can't be read \(semantic_manifest\.json {why}\)\. Run ml build\.",
                                str(refused.value)), str(refused.value)
        finally:
            ws.close()
