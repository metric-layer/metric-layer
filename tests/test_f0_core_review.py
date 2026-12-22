"""The independent review of f0-core (19 Dec): one test or more per finding, each
failing on 35bc83f. Finding ids are in the test names."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

import pytest

from metric_layer.build import build
from metric_layer.engine import Engine
from metric_layer.files import ProjectError
from metric_layer.project import load_project
from metric_layer.scaffold import create_project

LOS_ANGELES = "America/Los_Angeles"


def _write(root: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")


def _insert_metric(root: Path, text: str) -> None:
    """Adds metrics to fct_marketing's list in the template's metrics.yml."""
    metrics = root / "pipeline" / "models" / "metrics.yml"
    content = metrics.read_text(encoding="utf-8")
    anchor = "        denominator: gross_adds\n        config: {meta: {format: currency}}\n"
    assert content.count(anchor) == 1
    metrics.write_text(content.replace(anchor, anchor + text), encoding="utf-8", newline="\n")


def _built(root: Path):
    project = load_project(root)
    build(project, say=lambda line: None)
    return project


# ---- query-1: MetricFlow's own time constraint cut ranges short --------------------------

TIME_EDGES = {
    "pipeline/models/fct_events.sql": """\
-- One event per brand and hour, 17 and 18 Dec 2026 in Los Angeles (UTC instants).
select row_number() over (order by h.range, b.brand_id) as event_id,
       to_timestamp(1797494400 + 3600 * h.range) as event_at,
       b.brand_name
from range(0, 48) h cross join {{ ref('dim_brands') }} b
""",
    "pipeline/models/fct_history.sql": """\
select * from (values (1, date '1999-06-01', 1), (2, date '1999-12-31', 10), (3, date '2000-01-01', 100),
                      (4, date '2001-01-01', 1000)) as t(row_id, booked_on, amount)
""",
    "pipeline/models/fct_weekly.sql": """\
-- One row per brand and week (weeks start on Monday), 2 Nov 2026 to 4 Jan 2027.
select row_number() over (order by w.range, b.brand_id) as row_id,
       cast(date '2026-11-02' + cast(7 * w.range as integer) as date) as week_start,
       b.brand_name, 7 as amount
from range(0, 10) w cross join (select 1 as brand_id, 'Aurora' as brand_name) b
""",
    "pipeline/models/edges.yml": """\
version: 2
models:
  - name: fct_weekly
    semantic_model: {enabled: true, name: weekly}
    agg_time_dimension: week_start
    columns:
      - name: row_id
        entity: {type: primary, name: weekly_row}
      - name: week_start
        granularity: week
        dimension: {type: time}
    metrics:
      - name: weekly_amount
        type: simple
        agg: sum
        expr: amount
      - name: weekly_amount_4w
        type: cumulative
        input_metric: weekly_amount
        window: 4 weeks

  - name: fct_events
    semantic_model: {enabled: true, name: events}
    agg_time_dimension: event_at
    columns:
      - name: event_id
        entity: {type: primary, name: event}
      - name: brand_name
        entity: {type: foreign, name: brand}
      - name: event_at
        granularity: hour
        dimension: {type: time}
    metrics:
      - name: events
        type: simple
        agg: sum
        expr: "1"

  - name: fct_history
    semantic_model: {enabled: true, name: history}
    agg_time_dimension: booked_on
    columns:
      - name: row_id
        entity: {type: primary, name: history_row}
      - name: booked_on
        granularity: day
        dimension: {type: time}
    metrics:
      - name: history_amount
        type: simple
        agg: sum
        expr: amount
""",
}


@pytest.fixture(scope="session")
def edges_project(tmp_path_factory):
    root = create_project(tmp_path_factory.mktemp("review") / "edges", zone=LOS_ANGELES)
    _write(root, TIME_EDGES)
    return _built(root)


@pytest.fixture
def edges(edges_project):
    engine = Engine(edges_project.manifest, edges_project.warehouse, timezone=LOS_ANGELES)
    yield engine
    engine.close()


def _value(frame, column):
    value = frame[column].iloc[0] if len(frame) else None
    return None if value is None or value != value else float(value)


def test_query_1_hour_metrics_keep_the_whole_last_day(edges):
    assert _value(edges.query(["events"], start=date(2026, 12, 18), end=date(2026, 12, 18)), "events") == 120
    by_day = edges.query(["events"], ["metric_time__day"], start=date(2026, 12, 17), end=date(2026, 12, 18))
    assert by_day["events"].tolist() == [120, 120]


def test_query_1_dates_outside_2000_to_2040(edges):
    assert _value(edges.query(["history_amount"]), "history_amount") == 1111
    assert _value(edges.query(["history_amount"], end=date(2025, 12, 31)), "history_amount") == 1111
    assert _value(edges.query(["history_amount"], start=date(1999, 1, 1), end=date(2000, 12, 31)), "history_amount") == 111
    assert _value(edges.query(["history_amount"], start=date(1999, 6, 1), end=date(1999, 6, 1)), "history_amount") == 1
    assert _value(edges.query(["history_amount"], start=date(2041, 1, 1), end=date(2041, 1, 31)), "history_amount") is None


# ---- query-2: count, median and the older measures format ----------------------------------

COUNT_MEDIAN = """\
      - name: fact_rows
        type: simple
        agg: count
        expr: fact_id
      - name: median_adds
        type: simple
        agg: median
        expr: gross_adds
"""
AVERAGES = """\
      - name: avg_adds
        label: Average adds
        type: simple
        agg: average
        expr: gross_adds
      - name: avg_adds_7d
        label: Average adds, 7 days
        type: cumulative
        input_metric: avg_adds
        window: 7 days
"""
LEGACY = {
    "pipeline/models/legacy.yml": """\
version: 2
semantic_models:
  - name: legacy_marketing
    model: ref('fct_marketing')
    defaults: {agg_time_dimension: date}
    entities:
      - {name: legacy_fact, type: primary, expr: fact_id}
    dimensions:
      - {name: date, type: time, type_params: {time_granularity: day}}
    measures:
      - {name: legacy_adds, agg: sum, expr: gross_adds}
      - {name: legacy_rows, agg: count, expr: fact_id, create_metric: true}
metrics:
  - name: legacy_gross_adds
    label: Legacy gross adds
    type: simple
    type_params: {measure: legacy_adds}
""",
}


@pytest.fixture(scope="session")
def aggregations_project(tmp_path_factory):
    root = create_project(tmp_path_factory.mktemp("review") / "aggregations")
    _insert_metric(root, COUNT_MEDIAN)
    _write(root, LEGACY)
    return _built(root)


def test_query_2_count_median_and_measures_metrics(aggregations_project, raw):
    project = aggregations_project
    engine = Engine(project.manifest, project.warehouse)
    try:
        frame = engine.query(["fact_rows", "median_adds", "legacy_gross_adds", "gross_adds"])
        count, median = raw(project.warehouse, "select count(fact_id), median(gross_adds) from fct_marketing")[0]
        assert _value(frame, "fact_rows") == count and _value(frame, "median_adds") == float(median)
        assert _value(frame, "legacy_gross_adds") == _value(frame, "gross_adds")
        assert engine.metrics["fact_rows"].agg == "sum"  # MetricFlow's transform counts with a sum
    finally:
        engine.close()


def test_query_2_other_compile_errors_name_the_metric(project, monkeypatch):
    engine = Engine(project.manifest, project.warehouse)
    try:
        def broken(request):
            raise RuntimeError("Unhandled aggregation type AggregationType.COUNT")

        monkeypatch.setattr(engine._mf, "explain", broken)
        with pytest.raises(ProjectError, match="^gross_adds: Unhandled aggregation type AggregationType.COUNT"):
            engine.query(["gross_adds"])
    finally:
        engine.close()


# ---- sec-redos-dimension-name ----------------------------------------------------------------


def test_sec_redos_names_are_checked_in_linear_time(project):
    from metric_layer.planner import DIMENSION_NAME, filter_clause
    from metric_layer.workspace import Workspace

    evil = "a" + "___" * 16 + "!"  # about 4 s per check with the old pattern, 10x more per 2 more triples
    workspace = Workspace.for_project(project)
    try:
        started = time.monotonic()
        assert DIMENSION_NAME.match(evil) is None
        with pytest.raises(ProjectError, match="isn't a dimension name"):
            filter_clause(evil, ["USD"])
        with pytest.raises(ProjectError, match="isn't a dimension name"):
            workspace.values(evil)
        assert time.monotonic() - started < 2
    finally:
        workspace.close()
    assert DIMENSION_NAME.match("brand__name\n") is None and DIMENSION_NAME.match("brand__name")


# ---- swap-1: a leftover .wal next to the served warehouse ------------------------------------


def _leave_wal(path: Path) -> Path:
    """A writer that dies before a checkpoint, as a killed dbt run does."""
    code = ("import duckdb, os, sys\nc = duckdb.connect(sys.argv[1])\nc.execute(\"SET checkpoint_threshold='10GB'\")\n"
            "c.execute('create table note as select 1')\nos._exit(0)\n")
    subprocess.run([sys.executable, "-c", code, str(path)], check=True)
    wal = path.with_name(path.name + ".wal")
    assert wal.exists()
    return wal


def test_swap_1_a_leftover_wal_goes_with_the_old_warehouse(project_copy, tmp_path):
    from metric_layer.bundle import write_bundle
    from metric_layer.workspace import Workspace

    wal = _leave_wal(project_copy.warehouse)
    with pytest.raises(ProjectError, match=r"data/warehouse\.duckdb\.wal is next to the warehouse.*--select builds from a copy"):
        build(project_copy, say=lambda line: None, select=["dim_brands"])
    with pytest.raises(ProjectError, match="A bundle would miss what that file holds"):
        write_bundle(project_copy, tmp_path / "bundle")
    build(project_copy, say=lambda line: None)
    assert not wal.exists()
    workspace = Workspace.for_project(project_copy)
    try:
        assert workspace.engine().query(["gross_adds"])["gross_adds"].iloc[0] > 0
    finally:
        workspace.close()


# ---- bundle-1 and seam-1: one file-name rule for ml bundle and its readers ----------------------


def test_bundle_1_names_with_spaces_and_accents_round_trip(project_copy, tmp_path):
    from metric_layer.bundle import read_bundle, write_bundle
    from metric_layer.workspace import Workspace

    growth = (project_copy.dashboards / "growth.yml").read_text(encoding="utf-8")
    for name in ("Q4 Report.yml", "Café.yml"):
        (project_copy.dashboards / name).write_text(growth, encoding="utf-8")
    (project_copy.root / "queries").mkdir()
    (project_copy.root / "queries" / "top brands.sql").write_text("select 1\n", encoding="utf-8")
    build(project_copy, say=lambda line: None)
    folder = tmp_path / "bundle"
    info = write_bundle(project_copy, folder)
    assert "queries/top brands.sql" in info["files"] and "dashboards/Q4 Report.yml" in info["files"]
    read_bundle(folder, verify=True)
    workspace = Workspace.for_bundle(folder, verify=True)
    try:
        names = workspace.store.names()
        assert {"Café", "Q4 Report", "growth"} <= set(names) and names == sorted(names)
    finally:
        workspace.close()


def test_bundle_1_a_warehouse_name_no_bundle_can_carry(tmp_path):
    from metric_layer.files import FileError

    root = create_project(tmp_path / "p")
    text = (root / "ml.yml").read_text(encoding="utf-8").replace("path: data/warehouse.duckdb", 'path: "data/my warehouse.duckdb"')
    (root / "ml.yml").write_text(text, encoding="utf-8")
    with pytest.raises(FileError, match="The warehouse's file name can use only letters, digits, _, . and -"):
        load_project(root)


# ---- build-check-1: a metric that fails when it runs --------------------------------------------


def test_build_check_1_a_metric_that_fails_names_itself(project_copy):
    _insert_metric(project_copy.root, "      - name: brand_number\n        type: simple\n        agg: sum\n        expr: brand_numbr\n")
    with pytest.raises(ProjectError) as failed:
        build(project_copy, say=lambda line: None)
    message = str(failed.value)
    assert message.startswith("pipeline/models/metrics.yml: brand_number fails when it runs. Binder Error")
    assert message.endswith("Nothing was changed.")


# ---- query-3: the one_of dimension's own entity --------------------------------------------------


def test_query_3_the_currency_entity_splits_and_picks(weekly_project):
    from metric_layer.planner import filter_clause

    engine = Engine(weekly_project.manifest, weekly_project.warehouse)
    try:
        split = engine.query(["spend_in_currency"], ["fixture_currency"])
        assert sorted(split["fixture_currency"]) == ["EUR", "GBP", "USD"] and split.attrs["notes"] == []
        by_code = engine.query(["spend_in_currency"], ["fixture_currency__code"])
        eur = float(by_code[by_code["fixture_currency__code"] == "EUR"]["spend_in_currency"].iloc[0])
        picked = engine.query(["spend_in_currency"], where=[filter_clause("fixture_currency", ["EUR"], entity=True)])
        assert _value(picked, "spend_in_currency") == pytest.approx(eur) and picked.attrs["notes"] == []
    finally:
        engine.close()


# ---- query-4 and query-5: joined plans sort by the named column; no negative limit ----------------


def test_query_4_joined_plans_sort_by_the_named_column(weekly_project):
    engine = Engine(weekly_project.manifest, weekly_project.warehouse)
    try:
        frame = engine.query(["gross_adds_7d"], ["metric_time"], order_by=["-metric_time"], limit=3)
        assert [str(d)[:10] for d in frame["metric_time__day"]] == ["2026-12-18", "2026-12-17", "2026-12-16"]
        with pytest.raises(ProjectError, match="Can't order by nope: it isn't in this query."):  # 12.2.6
            engine.query(["gross_adds_7d"], ["metric_time"], order_by=["-nope"])
    finally:
        engine.close()


def test_query_5_negative_limits_are_refused(weekly_project, monkeypatch, capsys):
    from metric_layer.cli import main

    engine = Engine(weekly_project.manifest, weekly_project.warehouse)
    try:
        with pytest.raises(ProjectError, match="limit must be a whole number from 0, not -1."):
            engine.query(["gross_adds_7d"], ["brand__name"], limit=-1)
    finally:
        engine.close()
    monkeypatch.chdir(weekly_project.root)
    with pytest.raises(SystemExit) as stopped:
        main(["query", "gross_adds", "--limit", "-1"])
    assert stopped.value.code == 2 and "--limit can't be negative" in capsys.readouterr().err


# ---- sec-bundle-size -------------------------------------------------------------------------------


def _relist(folder: Path, name: str) -> None:
    import hashlib

    info = json.loads((folder / "bundle.json").read_text(encoding="utf-8"))
    data = (folder / name).read_bytes()
    info["files"][name] = {"bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    (folder / "bundle.json").write_text(json.dumps(info), encoding="utf-8")


def test_sec_bundle_size_files_are_capped_before_parsing(project_copy, tmp_path):
    from metric_layer.bundle import BundleError, read_bundle, write_bundle

    folder = tmp_path / "bundle"
    write_bundle(project_copy, folder)
    big = "version: 1\ntitle: Big\nblocks:\n" + "  - stat: gross_adds\n" * 25_000
    (folder / "dashboards" / "big.yml").write_text(big, encoding="utf-8")
    _relist(folder, "dashboards/big.yml")
    with pytest.raises(BundleError, match=r"dashboards/big.yml is [\d,]+ bytes; a bundle carries at most 400,000 there"):
        read_bundle(folder)
    (folder / "dashboards" / "big.yml").unlink()
    info = json.loads((folder / "bundle.json").read_text(encoding="utf-8"))
    del info["files"]["dashboards/big.yml"]
    (folder / "bundle.json").write_text(json.dumps(info) + " " * (9 * 1024 * 1024), encoding="utf-8")
    with pytest.raises(BundleError, match="bundle.json is .* bytes; it can be at most 8,388,608"):
        read_bundle(folder)
    (project_copy.dashboards / "big.yml").write_text(big, encoding="utf-8")
    with pytest.raises(ProjectError, match=r"^dashboards/big.yml, line 1\nThis file is [\d,]+ bytes; a dashboard can be at most 400,000\..*\nNothing was changed\.$"):
        build(project_copy, say=lambda line: None)


# ---- sec-filter-line-breaks -------------------------------------------------------------------------


@pytest.mark.parametrize("ch", list("\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029"), ids=lambda ch: f"U+{ord(ch):04X}")
def test_sec_filter_line_breaks_are_refused(ch, project, monkeypatch):
    from metric_layer.planner import filter_clause
    from metric_layer.workspace import Workspace

    with pytest.raises(ProjectError, match="^Values with a line break can't be used as filters.$"):
        filter_clause("brand__name", [f"Aurora{ch}North"])
    workspace = Workspace.for_project(project)
    try:
        monkeypatch.setattr(workspace, "known", lambda name, picks: set(picks))  # as if the warehouse held it
        with pytest.raises(ProjectError, match="^Values with a line break can't be used as filters.$"):
            workspace.where("gross_adds", {"brand__name": [f"Aurora{ch}North"]})
    finally:
        workspace.close()


# ---- build-dash-1 and build-dash-2 ---------------------------------------------------------------------


def test_build_dash_1_hidden_files_and_dangling_links_are_not_dashboards(project_copy, tmp_path):
    from metric_layer.bundle import write_bundle

    os.symlink("me@laptop.4242:1765000000", project_copy.dashboards / ".#growth.yml")  # an Emacs lock
    (project_copy.dashboards / "._growth.yml").write_bytes(b"\x00\x05\x16\x07 AppleDouble")
    info = build(project_copy, say=lambda line: None)
    names = [d["name"] for d in info["dashboards"]]
    assert "growth" in names and not any(name.startswith(".") for name in names)
    files = sorted(write_bundle(project_copy, tmp_path / "bundle")["files"])
    assert "dashboards/growth.yml" in files and not any("/." in f for f in files)
    assert [f for f in files if not f.startswith("dashboards/")] == [
        "dbt/manifest.json", "semantic_manifest.json", "warehouse.duckdb"]


def test_build_dash_2_a_dashboard_that_isnt_utf8(project_copy):
    from metric_layer.files import FileError

    path = project_copy.dashboards / "growth.yml"
    path.write_bytes(path.read_text(encoding="utf-8").replace("Growth overview", "Crecimiento año").encode("latin-1"))
    with pytest.raises(FileError) as refused:
        build(project_copy, say=lambda line: None)
    assert refused.value.file == "dashboards/growth.yml" and refused.value.line == 1  # as the dashboard API says it
    assert refused.value.message == "This file isn't UTF-8 text. Save it as UTF-8."


# ---- build-oserr-1, swap-2 ------------------------------------------------------------------------------


def test_build_oserr_1_a_full_disk_before_the_swap(project_copy, tmp_path, monkeypatch):
    from metric_layer import buildinfo, bundle

    def full(path, info):
        raise OSError(28, "No space left on device", str(path))

    monkeypatch.setattr(buildinfo, "write", full)
    with pytest.raises(ProjectError, match=r"^The build couldn't write its files \(No space left on device: .*build\.json\)\.\nNothing was changed\.$"):
        build(project_copy, say=lambda line: None)
    assert not project_copy.building_warehouse.exists()
    monkeypatch.undo()
    real = bundle.shutil.copyfile

    def copyfile(source, destination):
        if str(destination).endswith(".duckdb"):
            raise OSError(28, "No space left on device", str(destination))
        return real(source, destination)

    monkeypatch.setattr(bundle.shutil, "copyfile", copyfile)
    with pytest.raises(ProjectError, match=r"The bundle couldn't be written \(No space left on device"):
        bundle.write_bundle(project_copy, tmp_path / "bundle")
    assert not (tmp_path / ".bundle.partial").exists() and not (tmp_path / "bundle").exists()


def test_swap_2_a_failed_undo_says_so_and_keeps_the_only_copy(project_copy, tmp_path, monkeypatch):
    import errno

    from metric_layer import warehouse

    staged, live = tmp_path / "building", tmp_path / "data"
    staged.mkdir()
    live.mkdir()
    names = ("warehouse.duckdb", "semantic_manifest.json", "build.json")
    for name in names:
        (staged / name).write_text(f"new {name}", encoding="utf-8")
        (live / name).write_text(f"old {name}", encoding="utf-8")
    real, calls = warehouse.oscompat.replace, []

    def flaky(source, destination):
        calls.append(destination)
        if len(calls) == 3:
            raise OSError(errno.EACCES, "Permission denied", str(destination))
        if len(calls) == 4:  # the first undo
            raise OSError(errno.EBUSY, "Resource busy", str(destination))
        real(source, destination)

    monkeypatch.setattr(warehouse.oscompat, "replace", flaky)
    with pytest.raises(ProjectError) as failed:
        warehouse.swap([(staged / n, live / n) for n in names])
    message = str(failed.value)
    assert "couldn't be put back" in message and "semantic_manifest.json.previous" in message
    assert "Everything was put back" not in message
    assert (staged / "semantic_manifest.json.previous").read_text(encoding="utf-8") == "old semantic_manifest.json"
    monkeypatch.undo()
    kept = project_copy.data / "building" / "semantic_manifest.json.previous"
    kept.parent.mkdir(parents=True, exist_ok=True)
    kept.write_text("the only copy", encoding="utf-8")
    with pytest.raises(ProjectError, match="is the only copy of a file an earlier build couldn't put back"):
        build(project_copy, say=lambda line: None)
    assert kept.read_text(encoding="utf-8") == "the only copy"


# ---- bundle-2 and sec-parse-errors-escape -------------------------------------------------------------------


def test_bundle_2_malformed_bundle_json_is_refused_as_a_bundle_error(project, tmp_path):
    from metric_layer.bundle import BundleError, read_bundle, write_bundle

    folder = tmp_path / "bundle"
    write_bundle(project, folder)
    for data in ((b"[" * 200_000) + (b"]" * 200_000), b'{"format": 1, "x": "\xff\xfe"}', b'{"format": ' + b"1" * 5000 + b"}"):
        (folder / "bundle.json").write_bytes(data)
        with pytest.raises(BundleError, match="isn't valid JSON"):
            read_bundle(folder)


def test_sec_parse_errors_escape_as_ml_errors():
    from metric_layer import ranges
    from metric_layer.files import FileError, load_yaml

    with pytest.raises(FileError) as refused:
        load_yaml("version: 1\ntitle: " + "1" * 5000 + "\n", "dashboards/x.yml")
    assert (refused.value.line, refused.value.message) == (2, "This number is too long.")
    with pytest.raises(ranges.RangeError):
        ranges.parse("last_" + "9" * 5000 + "_days")


# ---- bundle-3: queries and formats.yml go out only as the build saw them -------------------------------------


def test_bundle_3_queries_and_formats_go_out_only_as_built(project_copy, tmp_path):
    from metric_layer.bundle import write_bundle

    (project_copy.root / "formats.yml").write_text("version: 1\nrules: []\n", encoding="utf-8")
    build(project_copy, say=lambda line: None)
    (project_copy.root / "queries").mkdir()
    added = project_copy.root / "queries" / "added_after_build.sql"
    added.write_text("select 1\n", encoding="utf-8")
    with pytest.raises(ProjectError, match="queries/added_after_build.sql isn't in the last build. Run ml build, then ml bundle."):
        write_bundle(project_copy, tmp_path / "a")
    added.unlink()
    (project_copy.root / "formats.yml").write_text("not: [valid yaml\n", encoding="utf-8")
    with pytest.raises(ProjectError, match="formats.yml changed since the last build. Run ml build, then ml bundle."):
        write_bundle(project_copy, tmp_path / "b")


# ---- msg-1 (build), seam-5 --------------------------------------------------------------------------------------


def test_msg_1_a_busy_build_and_ctrl_c_say_nothing_changed(project_copy, monkeypatch, capsys):
    import threading

    from metric_layer import build as build_module
    from metric_layer.cli import main
    from metric_layer.lock import project_lock

    monkeypatch.chdir(project_copy.root)
    held, release = threading.Event(), threading.Event()

    def hold():
        with project_lock(project_copy, "ml build"):
            held.set()
            release.wait(10)

    thread = threading.Thread(target=hold)
    thread.start()
    held.wait(10)
    try:
        assert main(["build"]) == 1
        err = capsys.readouterr().err
        assert "is running in this project" in err and err.strip().endswith("Nothing was changed.")
    finally:
        release.set()
        thread.join(10)

    def stopped(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(build_module, "build", stopped)
    assert main(["build"]) == 130
    assert "Stopped. Nothing was changed." in capsys.readouterr().err


def test_seam_5_a_failed_step_prints_its_cross(project_copy):
    path = project_copy.predictions / "predictions.yml"
    path.write_text(path.read_text(encoding="utf-8").replace("metric: gross_adds", "metric: gross_add"), encoding="utf-8")
    lines: list[str] = []
    with pytest.raises(ProjectError, match="No metric named gross_add"):
        build(project_copy, say=lines.append)
    assert lines[-1] == "  ✗ 2/3  predictions" and lines[0].startswith("  ✓ 1/3  pipeline")


# ---- msg-1 (contract), ver-1 --------------------------------------------------------------------------------------


def test_msg_1_unknown_targets_use_2_1s_sentence(project_copy):
    from metric_layer.files import FileError

    with pytest.raises(ProjectError, match=r"^No target named prod in ml.yml. Targets: dbt_cloud, local, snowflake.$"):
        project_copy.target("prod", env={})
    with (project_copy.root / "ml.yml").open("a", encoding="utf-8") as config:
        config.write("target: prod\n")
    with pytest.raises(FileError) as refused:
        load_project(project_copy.root)
    assert refused.value.message == "No target named prod in ml.yml. Targets: dbt_cloud, local, snowflake."


def test_ver_1_the_version_is_written_once():
    import importlib.metadata
    import tomllib

    import metric_layer

    root = Path(metric_layer.__file__).resolve().parents[2]  # the project of the package under test
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    assert "version" not in pyproject["project"] and "version" in pyproject["project"]["dynamic"]
    assert pyproject["tool"]["hatch"]["version"]["path"] == "src/metric_layer/__init__.py"
    assert importlib.metadata.version("metric-layer") == metric_layer.__version__


# ---- query-6, query-7, query-8 --------------------------------------------------------------------------------------


def test_query_6_and_7_range_labels():
    from metric_layer import ranges

    today = date(2026, 12, 18)
    data = (date(2026, 8, 21), date(2026, 12, 18))
    assert ranges.resolve("before_2026-07-01", today).describe(data) == "Before 1 Jul 2026"
    assert ranges.resolve("after_2027-01-01", today).describe(data) == "After 1 Jan 2027"
    assert ranges.span(date(2026, 12, 1), date(2026, 12, 18), today) == "1 – 18 Dec"
    assert ranges.resolve("last_7_days", today).describe() == "Last 7 days · 12 – 18 Dec"
    assert ranges.span(date(2025, 12, 1), date(2025, 12, 18), today) == "1 – 18 Dec 2025"


@pytest.fixture(scope="session")
def averages_project(tmp_path_factory):
    root = create_project(tmp_path_factory.mktemp("review") / "averages")
    _insert_metric(root, AVERAGES)
    return _built(root)


def test_query_8_notes_say_what_a_window_adds_up(averages_project):
    project = averages_project
    engine = Engine(project.manifest, project.warehouse)
    try:
        assert engine.metrics["avg_adds_7d"].time_note == "a 7-day average"
        frame = engine.query(["avg_adds_7d"], start=date(2026, 12, 1), end=date(2026, 12, 18))
        assert frame.attrs["notes"] == ["Average adds, 7 days: value on 18 Dec (a 7-day average)."]
    finally:
        engine.close()


# ---- sec-filestore-symlink, sec-key-path-echo ------------------------------------------------------------------------


def test_sec_filestore_symlink_a_planted_link_is_never_followed(tmp_path):
    from metric_layer.workspace import FileStore

    folder, victim = tmp_path / "dashboards", tmp_path / "victim.txt"
    folder.mkdir()
    victim.write_text("keep me", encoding="utf-8")
    os.symlink(victim, folder / ".spend.yml.saving")
    FileStore(folder).write("spend", "version: 1\ntitle: Spend\n")
    assert victim.read_text(encoding="utf-8") == "keep me"
    saved = folder / "spend.yml"
    assert not saved.is_symlink() and saved.read_text(encoding="utf-8") == "version: 1\ntitle: Spend\n"


def test_sec_key_path_echo_never_prints_the_key():
    from metric_layer.targets import SnowflakeSettings

    pem = "-----BEGIN PRIVATE KEY-----\nMIIEvQIBADANBgkqhkiG9w0BAQEFAASCSECRET\n-----END PRIVATE KEY-----"
    env = {"SNOWFLAKE_ACCOUNT": "a", "SNOWFLAKE_USER": "u", "SNOWFLAKE_ROLE": "r", "SNOWFLAKE_WAREHOUSE": "w",
           "SNOWFLAKE_DATABASE": "d", "SNOWFLAKE_SCHEMA": "s", "SNOWFLAKE_PRIVATE_KEY_PATH": pem}
    with pytest.raises(ProjectError) as refused:
        SnowflakeSettings.from_env(env)
    assert "BEGIN" not in str(refused.value) and "SECRET" not in str(refused.value)
    assert "put the key's text in SNOWFLAKE_PRIVATE_KEY instead" in str(refused.value)


# ---- the review of these fixes (fixes-review-N) ---------------------------------------------------------


def test_fixes_review_1_a_swap_that_left_files_out_never_says_nothing_changed(project_copy, monkeypatch, capsys):
    from metric_layer import warehouse
    from metric_layer.cli import main

    def stranded(self):
        raise ProjectError("The new build couldn't be put in place (stopped), and these files couldn't be put back: "
                           "data/semantic_manifest.json (its old file is kept at data/building/semantic_manifest.json.previous).")

    monkeypatch.setattr(warehouse.DuckDbBuild, "finish", stranded)
    monkeypatch.chdir(project_copy.root)
    assert main(["build"]) == 1
    err = capsys.readouterr().err
    assert "couldn't be put back" in err and "Nothing was changed." not in err


def test_fixes_review_2_a_time_name_without_its_grain_sorts_by_the_grain_shown(weekly_project):
    engine = Engine(weekly_project.manifest, weekly_project.warehouse)
    try:
        weeks = sorted(engine.query(["gross_adds"], ["metric_time__week"])["metric_time__week"])
        for metric in ("gross_adds", "gross_adds_7d"):  # MetricFlow sorts the first; ml the running total's rows
            frame = engine.query([metric], ["metric_time__week"], order_by=["-metric_time"], limit=2)
            assert list(frame["metric_time__week"]) == weeks[::-1][:2], metric
        names = engine.query(["gross_adds"], ["brand__name"], order_by=["-Brand__Name"])["brand__name"]
        assert list(names) == sorted(names, reverse=True)
        with pytest.raises(ProjectError, match="Can't order by nope: it isn't in this query"):  # before MetricFlow (12.2.6)
            engine.query(["gross_adds"], ["metric_time__week"], order_by=["nope"])
        with pytest.raises(ProjectError, match="Can't order by nope: it isn't in this query"):  # ml sorts: ml refuses it
            engine.query(["gross_adds_7d"], ["metric_time__week"], order_by=["nope"])
    finally:
        engine.close()


def test_fixes_review_3_no_bucket_starts_after_the_range(edges):
    by_month = edges.query(["weekly_amount_4w"], ["metric_time__month"], start=date(2026, 12, 17), end=date(2026, 12, 31))
    assert [str(d)[:7] for d in by_month["metric_time__month"]] == ["2026-12"]
    stat = _value(edges.query(["weekly_amount"], start=date(2026, 12, 1), end=date(2026, 12, 31)), "weekly_amount")
    buckets = edges.query(["weekly_amount"], ["metric_time__month"], start=date(2026, 12, 1), end=date(2026, 12, 31))
    assert float(buckets["weekly_amount"].sum()) == stat  # rule 7: the buckets add up to the stat


def test_fixes_review_4_a_metric_that_fails_in_the_predictions_step(project_copy):
    metrics = project_copy.pipeline / "models" / "metrics.yml"
    metrics.write_text(metrics.read_text(encoding="utf-8").replace("expr: gross_adds\n", "expr: gross_addz\n", 1),
                       encoding="utf-8")
    lines: list[str] = []
    with pytest.raises(ProjectError) as failed:
        build(project_copy, say=lines.append)
    assert str(failed.value).startswith("pipeline/models/metrics.yml: gross_adds fails when it runs, so ")
    assert "can't be predicted. Binder Error" in str(failed.value)
    assert str(failed.value).endswith("Nothing was changed.") and lines[-1] == "  ✗ 2/3  predictions"


def test_fixes_review_5_a_huge_manifest_is_refused_before_metricflow_reads_it(tmp_path, project):
    manifest = tmp_path / "semantic_manifest.json"
    manifest.write_text(json.dumps({"semantic_models": [], "metrics": [{"name": f"m{i}"} for i in range(10_001)]}),
                        encoding="utf-8")
    with pytest.raises(ProjectError, match="has 10,001 metrics; ml serves at most 10,000."):
        Engine(manifest, project.warehouse)


def test_fixes_review_6_a_linked_dashboard_is_never_read(project_copy, tmp_path):
    from metric_layer.workspace import Workspace

    secret = tmp_path / "secret.txt"
    secret.write_text("title: not yours\n", encoding="utf-8")
    os.symlink(secret, project_copy.dashboards / "notes.yml")
    from metric_layer import tools
    from metric_layer.files import FileError

    link = "dashboards/notes.yml, line 1\nThis is a link. ml reads only regular files here, so copy the file in instead."
    workspace = Workspace.for_project(project_copy)
    try:
        assert {"growth", "notes"} <= set(workspace.store.names())  # listed, so its problem shows
        with pytest.raises(FileError) as refused:
            workspace.store.read("notes")
        assert str(refused.value) == link
        listed = {d["name"]: d for d in tools.list_dashboards(workspace)["dashboards"]}
        assert listed["notes"]["error"] == link
        assert tools.get_dashboard(workspace, "notes") == {"name": "notes", "yaml": None, "error": link, "line": 1}
    finally:
        workspace.close()
    with pytest.raises(FileError, match="This is a link"):
        build(project_copy, say=lambda line: None)


def test_fixes_review_7_a_failed_restore_still_names_the_kept_copy(tmp_path, monkeypatch):
    import errno

    from metric_layer import warehouse

    staged, live = tmp_path / "building", tmp_path / "data"
    staged.mkdir()
    live.mkdir()
    names = ("warehouse.duckdb", "semantic_manifest.json", "build.json")
    for name in names:
        (staged / name).write_text(f"new {name}", encoding="utf-8")
        (live / name).write_text(f"old {name}", encoding="utf-8")
    real, calls = warehouse.oscompat.replace, []

    def flaky(source, destination):
        calls.append(destination)
        if len(calls) == 3:
            raise OSError(errno.EACCES, "Permission denied", str(destination))
        if len(calls) == 5:  # putting the old manifest back
            raise OSError(errno.EBUSY, "Resource busy", str(destination))
        real(source, destination)

    monkeypatch.setattr(warehouse.oscompat, "replace", flaky)
    with pytest.raises(ProjectError) as failed:
        warehouse.swap([(staged / n, live / n) for n in names])
    kept = staged / "semantic_manifest.json.previous"
    assert f"its old file is kept at {kept.as_posix()}" in str(failed.value)
    assert kept.read_text(encoding="utf-8") == "old semantic_manifest.json"


def test_fixes_review_8_a_value_python_cant_build_names_its_line():
    from metric_layer.files import FileError, load_yaml

    with pytest.raises(FileError) as refused:
        load_yaml("version: 1\ntitle: x\ndate: 2026-02-30\n", "dashboards/x.yml")
    assert refused.value.line == 3  # the date's own line, in the dashboard API's words
    # Python's words for the date vary by version (3.12: "day is out of range for month";
    # 3.14: "day 30 must be in range 1..28 for month 2 in year 2026"), so only ml's are pinned.
    message = refused.value.message
    assert message.startswith("A value in this file can't be read (") and message.endswith(").") and "day" in message


@pytest.mark.skipif(sys.platform == "win32", reason="Windows files have no POSIX modes, only read-only")
def test_fixes_review_9_saved_dashboards_keep_the_files_mode(tmp_path):
    from metric_layer.workspace import FileStore

    folder = tmp_path / "dashboards"
    folder.mkdir()
    previous = os.umask(0o077)
    try:
        FileStore(folder).write("fresh", "version: 1\n")
        assert (folder / "fresh.yml").stat().st_mode & 0o777 == 0o600
        (folder / "shared.yml").write_text("version: 1\n", encoding="utf-8")
        os.chmod(folder / "shared.yml", 0o664)
        FileStore(folder).write("shared", "version: 1\ntitle: x\n")
        assert (folder / "shared.yml").stat().st_mode & 0o777 == 0o664
    finally:
        os.umask(previous)


def test_fixes_review_10_numpy_limits_and_limit_zero(project):
    import numpy as np

    engine = Engine(project.manifest, project.warehouse)
    try:
        assert len(engine.query(["gross_adds"], ["brand__name"], limit=np.int64(2))) == 2
        assert len(engine.query(["gross_adds"], ["brand__name"], limit=0)) == 0
    finally:
        engine.close()


def test_fixes_review_11_one_bad_dashboard_doesnt_break_the_listing(project_copy):
    from metric_layer import tools
    from metric_layer.workspace import Workspace

    (project_copy.dashboards / "bad.yml").write_bytes("title: Crecimiento año\n".encode("latin-1"))
    workspace = Workspace.for_project(project_copy)
    try:
        listed = {d["name"]: d for d in tools.list_dashboards(workspace)["dashboards"]}
        assert "error" not in listed["growth"]
        assert listed["bad"]["error"] == "dashboards/bad.yml, line 1\nThis file isn't UTF-8 text. Save it as UTF-8."
        assert tools.get_dashboard(workspace, "bad")["error"] == listed["bad"]["error"]
    finally:
        workspace.close()


def test_fixes_review_12_a_query_deleted_since_the_build(project_copy, tmp_path):
    from metric_layer.bundle import write_bundle

    (project_copy.root / "queries").mkdir()
    (project_copy.root / "queries" / "top.sql").write_text("select 1\n", encoding="utf-8")
    build(project_copy, say=lambda line: None)
    (project_copy.root / "queries" / "top.sql").unlink()
    with pytest.raises(ProjectError, match="queries/top.sql was deleted since the last build"):
        write_bundle(project_copy, tmp_path / "bundle")


def test_fixes_review_13_14_disk_errors_after_the_build_never_say_nothing_changed(project_copy, tmp_path, monkeypatch):
    import errno

    from metric_layer import bundle, warehouse

    real = bundle.shutil.copyfile

    def copyfile(source, destination):
        if str(destination).endswith(".duckdb"):
            raise OSError(errno.ENOSPC, "No space left on device", str(destination))
        return real(source, destination)

    monkeypatch.setattr(bundle.shutil, "copyfile", copyfile)
    with pytest.raises(ProjectError) as failed:
        bundle.write_bundle(project_copy, tmp_path / "out")
    assert "The bundle couldn't be written" in str(failed.value) and "Nothing was changed" not in str(failed.value)
    monkeypatch.undo()
    _leave_wal(project_copy.warehouse)
    real_replace = warehouse.oscompat.replace

    def stuck(source, destination):
        if str(source).endswith(".wal"):
            raise OSError(errno.EACCES, "Permission denied", str(source))
        real_replace(source, destination)

    monkeypatch.setattr(warehouse.oscompat, "replace", stuck)
    with pytest.raises(ProjectError, match=r"warehouse\.duckdb\.wal couldn't be moved aside \(Permission denied\)\. Nothing was changed\."):
        build(project_copy, say=lambda line: None)


def test_fixes_review_15_the_name_rule_says_why(project_copy):
    from metric_layer.files import safe_segment

    assert not safe_segment("a\\b.yml") and not safe_segment("x\x9by.yml") and not safe_segment("evil\u202ely.yml")
    assert not safe_segment("x" * 201) and safe_segment("Q4 Report.yml")
    if sys.platform != "win32":  # on Windows a backslash separates folders, so no file can hold one
        (project_copy.dashboards / "a\\b.yml").write_text("version: 1\n", encoding="utf-8")
        with pytest.raises(ProjectError, match="can't be a dashboard's file name: a file name can't hold a slash, a backslash"):
            build(project_copy, say=lambda line: None)
        (project_copy.dashboards / "a\\b.yml").unlink()
    (project_copy.root / "queries").mkdir()
    (project_copy.root / "queries" / ("q" * 201 + ".sql")).write_text("select 1\n", encoding="utf-8")
    lines: list[str] = []
    with pytest.raises(ProjectError, match="can't go in a bundle: a file name can't hold"):
        build(project_copy, say=lines.append)
    assert lines[-1] == "  ✗ 3/3  check"


def test_fixes_review_16_legacy_measures_print_no_warnings(aggregations_project, caplog):
    import logging

    caplog.set_level(logging.WARNING)
    engine = Engine(aggregations_project.manifest, aggregations_project.warehouse)
    engine.close()
    assert "legacy_rows" in engine.metrics
    assert not [r for r in caplog.records if r.name.startswith("metricflow_semantic_interfaces") and r.levelno >= logging.WARNING]


def test_fixes_review_17_the_installed_version_follows_init():
    import tomllib

    import metric_layer

    root = Path(metric_layer.__file__).resolve().parents[2]
    pyproject = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))
    keys = pyproject["tool"]["uv"]["cache-keys"]
    assert {"file": "src/metric_layer/__init__.py"} in keys and {"file": "pyproject.toml"} in keys
