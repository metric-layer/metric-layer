"""`ml dbt-cloud sync` (contract Part 12, NEW-1.4), against the fake server: its
lines, its files (swapped in only when every step passed), the lock, the diff,
the exit codes, --timeout and --no-lineage, lineage skipped on a 403, names that
aren't names skipped and listed, and dashboards checked as warnings."""

from __future__ import annotations

import itertools
import json
import re
import threading
from pathlib import Path

import pytest

from metric_layer import jobs
from metric_layer.cli import main
from metric_layer.dbtcloud import fake, snapshot as snapshots
from metric_layer.dbtcloud.client import Client, DbtCloudError
from metric_layer.dbtcloud.sync import sync
from metric_layer.files import ProjectError
from metric_layer.lock import project_lock


@pytest.fixture(scope="module")
def server(project):
    with fake.serve(project, port=fake.free_port()) as running:
        yield running


@pytest.fixture
def acme(tmp_path):
    return fake.new_project(tmp_path / "acme")


@pytest.fixture
def cli(server, monkeypatch):
    """`ml …` on a dbt Cloud project whose DBT_CLOUD_* point at the fake."""
    from metric_layer import targets

    monkeypatch.setattr(targets, "dbt_cloud_settings", lambda target, env=None: server.settings)
    return server


def _files(target) -> dict[str, bytes]:
    return {p.name: p.read_bytes() for p in sorted(target.folder.iterdir()) if p.is_file()}


def test_the_first_sync_says_each_step_and_writes_its_files(acme, server):
    result, lines = fake.synced(acme, server)
    host = server.settings.host
    assert lines[:12] == [
        "",
        f"  ml dbt-cloud sync · acme (dbt Cloud environment 123456 · {host})",
        "",
        "  ✓ 1/4  connect        DuckDB, service token set (DBT_CLOUD_TOKEN)",
        "    metrics: page 1 of 1",
        "  ✓ 2/4  metrics        8 metrics, 10 dimensions, 7 entities (1 page)",
        "    saved queries: page 1 of 1",
        "  ✓ 3/4  saved queries  1",  # the template's kpis_weekly (PP-export)
        "    lineage: semantic models page 1",
        "    lineage: models page 1",
        "  ✓ 4/4  lineage        8 semantic models, 8 measures, 10 models (Discovery API)",
        "  Wrote dashboards/overview.yml with channel_count, cpa and exchange_rate.",
    ]
    assert re.fullmatch(r"  Synced in \d+\.\d s\. 8 metrics\.", lines[13]) and lines[14:] == ["  Next: ml dev", ""]
    target = acme.target()
    assert sorted(_files(target)) == ["catalog.json", "lineage.json", "sl_snapshot.json", "sync.json"]
    assert not target.building.exists()
    info = json.loads((target.folder / "sync.json").read_text(encoding="utf-8"))
    assert info["source"] == "dbt_cloud" and info["synced_at"] == info["built_at"] and info["first"] is True
    assert info["warehouse"] == {"type": "dbt_cloud", "host": host, "environment_id": 123456, "dialect": "DUCKDB"}
    assert info["target"] == {"name": "dbtcloud", "type": "dbt_cloud", "label": "dbt Cloud · DuckDB"}
    assert info["counts"] == {"metrics": 8, "dimensions": 10, "entities": 7, "measures": 8, "semantic_models": 8,
                              "saved_queries": 1}
    assert info["diff"]["added"] == sorted(info["diff"]["added"]) and len(info["diff"]["added"]) == 8
    assert [s["name"] for s in info["steps"]] == ["connect", "metrics", "saved queries", "lineage"]
    assert set(info["checked"]) == {"formats.yml"} and info["data"] is None and info["predictions"] == []
    overview = (acme.root / "dashboards" / "overview.yml").read_text(encoding="utf-8")
    assert "  - stat: channel_count\n  - stat: cpa\n  - stat: exchange_rate\n" in overview
    assert '  - line: channel_count\n    title: "Channels by week"\n    grain: week\n' in overview
    [entry] = info["dashboards"]
    import hashlib

    assert entry["file"] == "dashboards/overview.yml" and entry["title"] == "Overview"
    assert entry["sha256"] == hashlib.sha256(overview.encode("utf-8")).hexdigest()
    snapshot = snapshots.load(target.snapshot)
    assert snapshot.dialect == "DUCKDB" and snapshot.environment_id == 123456 and snapshot.host == host
    assert snapshot.api["order"] == "orderBy"
    catalog = json.loads((target.folder / "catalog.json").read_text(encoding="utf-8"))
    assert {m["name"] for m in catalog["metrics"]} == set(snapshot.metrics)  # D25, from the snapshot
    second, lines = fake.synced(acme, server)  # the overview is the user's now: written once
    assert not any(line.startswith("  Wrote") for line in lines)
    assert re.fullmatch(r"  Synced in \d+\.\d s\. No metric changed\.", lines[-3])


def test_a_resync_says_what_changed(acme, server):
    fake.synced(acme, server)
    target = acme.target()
    data = json.loads(target.snapshot.read_text(encoding="utf-8"))
    data["metrics"] = [m for m in data["metrics"] if m["name"] != "cpa"]
    gone = dict(data["metrics"][0], name="old_cac")
    data["metrics"].append(gone)
    spend = next(m for m in data["metrics"] if m["name"] == "spend")
    spend["label"] = "Ad spend (old)"
    target.snapshot.write_text(json.dumps(data), encoding="utf-8")
    result, lines = fake.synced(acme, server)
    assert re.fullmatch(r"  Synced in \d+\.\d s\. \+1 metric \(cpa\), −1 \(old_cac\), 1 changed\.", lines[-3])
    assert result.info["diff"] == {"added": ["cpa"], "removed": ["old_cac"], "changed": ["spend"]}


def test_a_failed_sync_changes_nothing(acme, server, monkeypatch):
    fake.synced(acme, server)
    target = acme.target()
    before = _files(target)
    server.fake.fail("401", times=1)
    lines: list[str] = []
    with pytest.raises(ProjectError) as error:
        sync(acme, target, client=Client(server.settings, local=True), say=lines.append)
    assert str(error.value) == ("dbt Cloud refused the token (401). Use a service token with the Semantic Layer Only "
                                "and Metadata Only permissions.\nNothing was changed.")
    assert lines[-1] == "  ✗ 1/4  connect"
    assert _files(target) == before and not target.building.exists()

    def refused(self, page, size=200):
        raise DbtCloudError("dbt Cloud refused the token. Check DBT_CLOUD_TOKEN.", "token", 401)

    monkeypatch.setattr(Client, "metrics_page", refused)
    lines = []
    with pytest.raises(ProjectError, match=r"^dbt Cloud refused the token \(401\)\."):
        sync(acme, target, client=Client(server.settings, local=True), say=lines.append)
    assert lines[-1] == "  ✗ 2/4  metrics" and _files(target) == before


def test_the_project_lock_is_held(acme, server):
    holding, release = threading.Event(), threading.Event()

    def hold() -> None:
        with project_lock(acme, "ml build"):
            holding.set()
            release.wait(10)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        holding.wait(10)
        with pytest.raises(ProjectError, match=r"^ml build is running in this project \(since .+\)\. Try again when it "
                                               r"finishes\.\nNothing was changed\.$"):
            sync(acme, acme.target(), client=Client(server.settings, local=True), say=lambda line: None)
    finally:
        release.set()
        thread.join(10)
    assert not acme.target().snapshot.exists()


def test_lineage_is_skipped_when_the_token_cant_read_the_discovery_api(acme, server):
    fake.synced(acme, server)
    target = acme.target()
    assert (target.folder / "lineage.json").exists()
    server.fake.fail("discovery_403", times=1)
    result, lines = fake.synced(acme, server)
    assert "  – 4/4  lineage        skipped: the token can't read the Discovery API (Metadata Only permission)." in lines
    assert not (target.folder / "lineage.json").exists()  # the last one described other metrics
    snapshot = snapshots.load(target.snapshot)
    assert snapshot.semantic_models == [] and not any(e["dimension_like"] for e in snapshot.entities.values())
    assert result.info["lineage"] is False and snapshot.counts["semantic_models"] is None


def test_no_lineage_skips_the_discovery_api(acme, server):
    start = len(server.fake.log)
    result, lines = fake.synced(acme, server, lineage=False)
    assert "  – 4/4  lineage        skipped (--no-lineage)" in lines
    assert not any(entry["discovery"] for entry in server.fake.log[start:])


def test_names_that_arent_names_are_skipped_and_listed(acme, server):
    long_label = "L" * 300
    server.fake.extra_metrics[:] = [
        {"name": "Total Revenue", "type": "SIMPLE", "dimensions": [], "entities": []},
        {"name": "odd_metric", "label": long_label, "description": "d" * 3000, "type": "SIMPLE",
         "queryableGranularities": ["DAY"],
         "dimensions": [{"name": "x", "qualifiedName": "Bad Dim", "type": "CATEGORICAL"},
                        {"name": "metric_time", "qualifiedName": "metric_time", "type": "TIME",
                         "queryableGranularities": ["DAY"]}],
         "entities": [{"name": "fact__x", "type": "PRIMARY"}]},
    ]
    try:
        result, lines = fake.synced(acme, server)
    finally:
        server.fake.extra_metrics[:] = []
    reason = "names must be lowercase letters, digits and _"
    assert f"  ! Skipped the metric Total Revenue: {reason}." in lines
    assert f"  ! Skipped the dimension Bad Dim: {reason}." in lines
    assert f"  ! Skipped the entity fact__x: {reason}." in lines
    snapshot = snapshots.load(acme.target().snapshot)
    assert {"kind": "metric", "name": "Total Revenue", "reason": reason} in snapshot.data["skipped"]
    odd = snapshot.metrics["odd_metric"]
    assert len(odd["label"]) == 200 and len(odd["description"]) == 2000
    assert odd["dimensions"] == ["metric_time"] and odd["entities"] == []


def test_dashboards_with_metrics_gone_upstream_are_warnings_with_their_lines(acme, server):
    (acme.root / "dashboards" / "growth.yml").write_text(
        "version: 2\ntitle: Growth\nblocks:\n  - stat: gross_adds\n  - stat: old_cac\n"
        "  - line: [gross_adds, predicted_gross_adds]\n", encoding="utf-8")
    result, lines = fake.synced(acme, server)
    assert "  ! dashboards/growth.yml, line 5: No metric named old_cac." in lines
    assert lines[-2] == "  Next: ml dev"  # a warning, not a failure
    assert {d["file"] for d in result.info["dashboards"]} == {"dashboards/growth.yml", "dashboards/overview.yml"}
    (acme.root / "dashboards" / "growth.yml").write_text(
        "version: 2\ntitle: Growth\nblocks:\n  - line: [gross_adds, predicted_gross_adds]\n", encoding="utf-8")
    result, lines = fake.synced(acme, server)
    assert "  ! dashboards/growth.yml, line 4: No metric named predicted_gross_adds." in [
        re.sub(r" Did you mean .*", "", line) for line in lines]


def test_the_timeout_stops_the_sync_and_changes_nothing(acme, server):
    ticks = itertools.count(0, 10)
    clock = lambda: float(next(ticks))  # noqa: E731 - every look at the clock is 10 s later
    client = Client(server.settings, local=True, clock=clock)
    with pytest.raises(ProjectError, match=r"^dbt Cloud took longer than 5 s, so the sync was stopped\. Give it longer "
                                           r"with --timeout\.\nNothing was changed\.$"):
        sync(acme, acme.target(), timeout=5, client=client, clock=clock, say=lambda line: None)
    assert not acme.target().snapshot.exists()


def test_a_personal_access_token_works_with_a_warning(project, acme):
    with fake.serve(project, port=fake.free_port(), token="dbtu_personal") as running:
        result, lines = fake.synced(acme, running)
    assert "  ✓ 1/4  connect        DuckDB, personal access token set (DBT_CLOUD_TOKEN)" in lines
    assert ("  ! This is a personal access token. It stops working when its owner leaves dbt Cloud; use a service "
            "token.") in lines


# ---- the command line, ml run and jobs ---------------------------------------------------------------------------


def test_the_command_line_and_its_exit_codes(acme, cli, monkeypatch, capsys):
    monkeypatch.chdir(acme.root)
    assert main(["dbt-cloud", "sync"]) == 0
    assert "  ✓ 4/4  lineage" in capsys.readouterr().out
    assert main(["dbt-cloud", "sync", "--timeout", "0"]) == 2
    assert capsys.readouterr().err.strip() == "--timeout is a number of seconds from 1 to 86,400."
    assert main(["dbt-cloud", "sync", "--no-lineage", "--timeout", "120"]) == 0
    assert "skipped (--no-lineage)" in capsys.readouterr().out
    from metric_layer.dbtcloud import sync as module

    def stopped(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(module, "sync", stopped)
    assert main(["dbt-cloud", "sync"]) == 130
    assert capsys.readouterr().err.strip() == "Stopped. Nothing was changed."


def test_on_a_warehouse_target_it_says_to_build(project_copy, monkeypatch, capsys):
    monkeypatch.chdir(project_copy.root)
    assert main(["dbt-cloud", "sync"]) == 1
    assert capsys.readouterr().err.strip() == ("The target local reads a warehouse. ml dbt-cloud sync reads metrics "
                                               "from dbt Cloud; run ml build here.")


def test_ml_run_syncs_with_progress_events(acme, cli, monkeypatch, tmp_path, capsys):
    monkeypatch.chdir(acme.root)
    events = tmp_path / "events.jsonl"
    assert main(["run", "sync_dbt_cloud", "--events", str(events)]) == 0
    found = [json.loads(line) for line in events.read_text(encoding="utf-8").splitlines()]
    progress = [e for e in found if e["event"] == "step_progress"]
    assert {"event": "step_progress", "step": 1, "message": "metrics: page 1 of 1", "done": 8} in [
        {k: v for k, v in e.items() if k != "at"} for e in progress]
    assert any(e["message"] == "lineage: models page 1" for e in progress)
    assert [e["event"] for e in found if e["event"].startswith("step_")].count("step_finished") == 1
    assert acme.target().snapshot.exists()


def test_jobs_take_ml_dbt_cloud_sync_as_a_step_and_never_ml_sync():
    steps = jobs._Steps()
    step, args = steps.check("ml dbt-cloud sync --no-lineage")
    assert step == "ml dbt-cloud sync --no-lineage" and jobs.step_command(step) == "dbt-cloud sync"
    assert args.no_lineage is True and args.run == "dbtcloud.sync:run"
    with pytest.raises(ValueError):
        steps.check("ml sync")
    effects = jobs.effects(["ml dbt-cloud sync"], "dbt_cloud")
    assert effects.build_steps == (1,)


# ---- what the review found ------------------------------------------------------------------------------------------


def test_dbt_clouds_labels_are_quoted_in_the_first_overview(acme, server):
    first = min(server.fake.metrics(), key=lambda metric: metric["name"])
    label = first["label"]
    first["label"] = "Rate: per $1 # net\n    subtitle: injected"
    try:
        fake.synced(acme, server)
    finally:
        first["label"] = label
    import yaml

    text = (acme.root / "dashboards" / "overview.yml").read_text(encoding="utf-8")
    data = yaml.safe_load(text)
    line = data["blocks"][-1]
    assert line == {"line": "channel_count", "title": "Rate: per $1 # net subtitle: injected by week", "grain": "week"}


def test_the_first_overview_is_the_same_whatever_order_dbt_cloud_lists_metrics_in(tmp_path, server, monkeypatch):
    """dbt reads a project's files in the order its disk lists them, so the same project's metrics come
    in another order from another computer: macOS and Linux wrote different first dashboards."""
    listed = server.fake.metrics()
    hourly_first = sorted(listed, key=lambda metric: metric["name"] != "visits")
    written = set()
    for index, order in enumerate((listed, listed[::-1], hourly_first)):
        monkeypatch.setattr(server.fake, "_metrics", order)
        project = fake.new_project(tmp_path / f"acme-{index}")
        fake.synced(project, server)
        written.add((project.root / "dashboards" / "overview.yml").read_text(encoding="utf-8"))
    assert len(written) == 1 and "  - line: channel_count\n" in written.pop()


def test_an_hourly_metric_gets_an_overview_ml_can_draw(acme, server, monkeypatch):
    """A first metric stored by the hour was drawn by the hour over 90 days, which ml itself refuses."""
    monkeypatch.setattr(server.fake, "_metrics", [m for m in server.fake.metrics() if m["name"] == "visits"])
    result, lines = fake.synced(acme, server)
    overview = (acme.root / "dashboards" / "overview.yml").read_text(encoding="utf-8")
    assert '  - line: visits\n    title: "Site visits by week"\n    grain: week\n' in overview
    assert "  Wrote dashboards/overview.yml with visits." in lines
    assert not [line for line in (*lines, *result.warnings) if "needs a range" in line]


def test_an_unreadable_dashboard_is_a_warning(acme, server):
    (acme.root / "dashboards" / "broken.yml").write_bytes(b"title: \xff\xfe\n")
    result, lines = fake.synced(acme, server)
    assert any(line.startswith("  ! dashboards/broken.yml: ") for line in lines)
    assert lines[-2] == "  Next: ml dev"
    assert "dashboards/broken.yml" not in {d["file"] for d in result.info["dashboards"]}


def test_a_failed_move_says_what_changed(acme, server, monkeypatch):
    from metric_layer import oscompat

    fake.synced(acme, server)
    target = acme.target()
    before = _files(target)
    real = oscompat.replace

    def refusing(name: str):
        def replace(source, destination):
            if str(source).endswith(name):
                raise PermissionError(13, "Permission denied")
            return real(source, destination)
        return replace

    monkeypatch.setattr(oscompat, "replace", refusing("sl_snapshot.json"))
    with pytest.raises(ProjectError) as error:
        fake.synced(acme, server)
    assert str(error.value) == ("The sync couldn't move its files into place (Permission denied).\n"
                                "Nothing was changed.")
    assert _files(target) == before
    monkeypatch.setattr(oscompat, "replace", refusing("catalog.json"))
    with pytest.raises(ProjectError) as error:
        fake.synced(acme, server)
    assert str(error.value) == ("The new metrics are in place, but the rest of the sync couldn't be (Permission "
                                "denied). Run ml dbt-cloud sync again.")
    assert not target.building.exists()


def test_react_dashboards_move_in_with_the_sync(acme, server, monkeypatch):
    from metric_layer import react

    def compile_all(project, context):
        (context.building / "react").mkdir(parents=True)
        (context.building / "react" / "board.js").write_text("export default 1;\n", encoding="utf-8")
        return "1 React dashboard"

    monkeypatch.setattr(react, "compile_all", compile_all)
    result, lines = fake.synced(acme, server)
    assert "  ✓ 5/5  react          1 React dashboard" in lines
    assert (acme.target().folder / "react" / "board.js").is_file()
    monkeypatch.setattr(react, "compile_all", lambda project, context: None)
    fake.synced(acme, server)
    assert not (acme.target().folder / "react").exists()  # what a sync didn't make doesn't stay


def test_a_broken_last_sync_never_blocks_the_next(acme, server):
    fake.synced(acme, server)
    target = acme.target()
    target.snapshot.write_text(json.dumps({"format": 1, "metrics": 5, "dimensions": [], "entities": "x"}),
                               encoding="utf-8")
    result, lines = fake.synced(acme, server)
    assert re.fullmatch(r"  Synced in \d+\.\d s\. 8 metrics\.", lines[-3])  # as a first sync
    assert snapshots.load(target.snapshot).counts["metrics"] == 8


ODD = [
    ("metric grains", lambda d: d["metrics"][0].update(grains=5)),
    ("inputs", lambda d: d["metrics"][0]["type_params"].update(inputs=5)),
    ("input metrics", lambda d: d["metrics"][0]["type_params"].update(metrics=5)),
    ("dimensions of a metric", lambda d: d["metrics"][0].update(dimensions=5)),
    ("meta", lambda d: d["metrics"][0].update(meta=5)),
    ("a dimension's grains", lambda d: next(iter(d["dimensions"].values())).update(grains=5)),
    ("saved queries", lambda d: d.update(saved_queries=5)),
    ("a saved query's lists", lambda d: d.update(saved_queries=[{"name": "q", "group_by": 5, "where": 5,
                                                                   "order_by": 5}])),
    ("semantic models", lambda d: d.update(semantic_models=[{"name": "m", "measures": 5, "entities": 5}])),
    ("a long agg", lambda d: d["metrics"][0].update(agg="x" * 10_000)),
]


@pytest.mark.parametrize("change", [c[1] for c in ODD], ids=[c[0] for c in ODD])
def test_an_odd_snapshot_is_read_without_crashing(acme, server, change, tmp_path):
    fake.synced(acme, server)
    data = json.loads(acme.target().snapshot.read_text(encoding="utf-8"))
    change(data)
    path = tmp_path / "sl_snapshot.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    from metric_layer.dbtcloud.engine import DbtCloudEngine

    engine = DbtCloudEngine(path, server.settings, local=True)
    assert engine.metrics and all(info.agg is None or len(info.agg) <= 40 for info in engine.metrics.values())
    engine.close()
    for broken in ({"format": 1, "metrics": 5, "dimensions": {}, "entities": {}}, [], {"format": 2}):
        path.write_text(json.dumps(broken), encoding="utf-8")
        with pytest.raises(ProjectError, match="Run ml dbt-cloud sync again"):
            snapshots.load(path)


def test_odd_answers_from_dbt_cloud_are_skipped_not_fatal():
    built = snapshots.from_api(
        host="semantic-layer.cloud.getdbt.com", environment_id=1, dialect="SNOWFLAKE",
        metrics=[{"name": "fine", "type": "SIMPLE", "dimensions": 5, "entities": 5, "measures": 5,
                  "queryableGranularities": 5, "typeParams": {"metrics": 5, "numerator": 5}, "config": 5},
                 5, None, {"name": None}],
        saved_queries=5, semantic_models=[{"name": "m", "entities": 5, "measures": [5, {"name": "x", "agg": "SUM"}]}],
        synced_at="2026-12-22T00:00:00+00:00", ml_version="0.2.0")
    assert [m["name"] for m in built.data["metrics"]] == ["fine"]
    assert built.data["semantic_models"][0]["measures"] == [{"name": "x", "agg": "sum", "expr": None}]


# ---- the fake server from the command line (targets.py: DBT_CLOUD_ALLOW_LOCAL) ------------------------------------


def _variables(server, monkeypatch, **more) -> None:
    for name in ("DBT_CLOUD_HOSTS", "DBT_CLOUD_DISCOVERY_HOST"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DBT_CLOUD_HOST", f"127.0.0.1:{server.port}")
    monkeypatch.setenv("DBT_CLOUD_ENVIRONMENT_ID", "123456")
    monkeypatch.setenv("DBT_CLOUD_TOKEN", "fake-token")
    for name, value in more.items():
        monkeypatch.setenv(name, value)


def test_the_command_line_reaches_the_fake_server_when_allowed(acme, server, monkeypatch, capsys):
    monkeypatch.chdir(acme.root)
    _variables(server, monkeypatch, DBT_CLOUD_ALLOW_LOCAL="true")
    assert main(["dbt-cloud", "sync"]) == 0
    out = capsys.readouterr().out
    assert f"(dbt Cloud environment 123456 · 127.0.0.1:{server.port})" in out and "  ✓ 4/4  lineage" in out
    assert main(["query", "cpa", "--by", "brand__name"]) == 0 and "Aurora" in capsys.readouterr().out


def test_without_the_flag_this_computer_is_refused(acme, server, monkeypatch, capsys):
    monkeypatch.chdir(acme.root)
    _variables(server, monkeypatch)
    monkeypatch.delenv("DBT_CLOUD_ALLOW_LOCAL", raising=False)
    assert main(["dbt-cloud", "sync"]) == 1
    assert capsys.readouterr().err.strip() == (f"DBT_CLOUD_HOST: 127.0.0.1:{server.port} is this computer. Set "
                                               "DBT_CLOUD_ALLOW_LOCAL=true to use the fake dbt Cloud server (for "
                                               "development; the cloud never does).")
    for host in ("localhost:8123", "[::1]:8123", "127.0.0.1"):
        monkeypatch.setenv("DBT_CLOUD_HOST", host)
        assert main(["dbt-cloud", "sync"]) == 1
        assert f"DBT_CLOUD_HOST: {host} is this computer." in capsys.readouterr().err


def test_with_the_flag_any_other_host_still_needs_https(acme, server, monkeypatch, capsys):
    monkeypatch.chdir(acme.root)
    _variables(server, monkeypatch, DBT_CLOUD_ALLOW_LOCAL="true")
    for host in ("evil.example.com:8080", "http://evil.example.com", "10.0.0.5:8123"):
        monkeypatch.setenv("DBT_CLOUD_HOST", host)
        assert main(["dbt-cloud", "sync"]) == 1, host
        assert "DBT_CLOUD_HOST: host must be a host name like semantic-layer.cloud.getdbt.com" in \
            capsys.readouterr().err
    from metric_layer.targets import DbtCloudSettings

    settings = DbtCloudSettings.from_env({"DBT_CLOUD_HOST": "semantic-layer.cloud.getdbt.com", "DBT_CLOUD_TOKEN": "t",
                                          "DBT_CLOUD_ENVIRONMENT_ID": "1", "DBT_CLOUD_ALLOW_LOCAL": "true"})
    assert settings.scheme == "https"


def test_ml_yml_can_never_name_this_computer(acme, server, monkeypatch, capsys):
    from metric_layer.files import FileError
    from metric_layer.project import load_project

    monkeypatch.chdir(acme.root)
    _variables(server, monkeypatch, DBT_CLOUD_ALLOW_LOCAL="true")
    monkeypatch.delenv("DBT_CLOUD_HOST")
    text = (acme.root / "ml.yml").read_text(encoding="utf-8")
    (acme.root / "ml.yml").write_text(text.replace("    type: dbt_cloud\n", "    type: dbt_cloud\n    host: 127.0.0.1\n"),
                                      encoding="utf-8")
    assert main(["dbt-cloud", "sync"]) == 1
    assert capsys.readouterr().err.strip() == ("ml.yml: host 127.0.0.1 is this computer. Only DBT_CLOUD_HOST can "
                                               "point at the fake dbt Cloud server, with DBT_CLOUD_ALLOW_LOCAL=true.")
    (acme.root / "ml.yml").write_text(text.replace("    type: dbt_cloud\n",
                                                   f"    type: dbt_cloud\n    host: 127.0.0.1:{server.port}\n"),
                                      encoding="utf-8")
    with pytest.raises(FileError, match="host must be a host name"):
        load_project(acme.root)


def test_ml_setup_dbt_cloud_makes_a_project_with_no_pipeline(tmp_path, monkeypatch, capsys):
    from metric_layer.project import load_project

    monkeypatch.chdir(tmp_path)
    assert main(["setup", "acme", "--dbt-cloud"]) == 0
    assert capsys.readouterr().out.splitlines()[1:7] == [
        "  New ml project in acme/, reading its metrics from dbt Cloud",
        "    ml.yml        the dbt Cloud target: set its host and environment ID",
        "    dashboards/   overview.yml, which the first sync fills in",
        "    jobs.yml      sync_dbt_cloud, every 6 hours",
        "",
        "  Next: cd acme, set DBT_CLOUD_TOKEN, then ml dbt-cloud sync",
    ]
    root = tmp_path / "acme"
    assert sorted(p.name for p in root.iterdir()) == [".gitignore", ".mcp.json", "README.md", "dashboards",
                                                      "formats.yml", "jobs.yml", "ml.yml"]
    project = load_project(root)
    assert project.name == "acme" and project.target().type == "dbt_cloud" and project.target().name == "dbtcloud"
    assert (root / "README.md").read_text(encoding="utf-8").startswith("# acme\n")


def test_a_dbt_cloud_projects_build_info_is_its_sync(acme, server, monkeypatch):
    from metric_layer import dashboard_api
    from metric_layer.workspace import Workspace

    result, _ = fake.synced(acme, server)
    _variables(server, monkeypatch, DBT_CLOUD_ALLOW_LOCAL="true")
    ws = Workspace.for_project(acme)
    assert ws.build_info()["synced_at"] == result.info["synced_at"]
    info = dashboard_api.project_info(ws)
    assert info["source"] == {"kind": "dbt_cloud", "label": "dbt Cloud · DuckDB", "verb": "Synced",
                              "at": result.info["synced_at"]}
    assert info["target"]["label"] == "dbt Cloud · DuckDB"
    ws.close()


def test_before_its_first_sync_ml_dev_says_to_sync(tmp_path, server, monkeypatch, capsys):
    from starlette.testclient import TestClient

    from metric_layer.devserver import _print_start
    from metric_layer.devserver.app import create_app
    from metric_layer.workspace import Workspace

    project = fake.new_project(tmp_path / "fresh")
    _variables(server, monkeypatch, DBT_CLOUD_ALLOW_LOCAL="true")
    monkeypatch.delenv("ML_TARGET", raising=False)
    target = project.target()
    app = create_app(Workspace.for_project(project, target), project=project, port=4000, target=target)
    with TestClient(app, base_url="http://localhost:4000") as client:
        info = client.get("/api/project").json()
        assert (info["built"], info["buildCommand"]) == (False, "ml dbt-cloud sync")
        assert info["source"]["verb"] == "Synced"
        answer = client.get("/api/dashboards/overview")
        assert answer.status_code == 409 and answer.json()["error"] == "Not synced yet. Run ml dbt-cloud sync."
    _print_start(app, 4000, None)
    assert ("  Not synced yet. Run ml dbt-cloud sync in another terminal; the page updates when it finishes."
            in capsys.readouterr().out)
    monkeypatch.setenv("ML_TARGET", "dbtcloud")  # chosen by a variable: name it
    app = create_app(Workspace.for_project(project, target), project=project, port=4000, target=target)
    with TestClient(app, base_url="http://localhost:4000") as client:
        assert client.get("/api/project").json()["buildCommand"] == "ml dbt-cloud sync --target dbtcloud"


def test_ml_dev_watches_what_a_dbt_cloud_project_has(acme, server, monkeypatch, capsys):
    from metric_layer.devserver import _print_start
    from metric_layer.devserver.app import create_app
    from metric_layer.workspace import Workspace

    fake.synced(acme, server)
    _variables(server, monkeypatch, DBT_CLOUD_ALLOW_LOCAL="true")
    target = acme.target()
    _print_start(create_app(Workspace.for_project(acme, target), project=acme, port=4000, target=target), 4000, None)
    out = capsys.readouterr().out
    assert "  Watching    dashboards/\n" in out


def test_ml_targets_on_a_dbt_cloud_project(tmp_path, server, monkeypatch, capsys):
    project = fake.new_project(tmp_path / "targets")
    monkeypatch.chdir(project.root)
    _variables(server, monkeypatch, DBT_CLOUD_ALLOW_LOCAL="true")
    monkeypatch.delenv("ML_TARGET", raising=False)
    assert main(["targets"]) == 0
    out = capsys.readouterr().out
    assert "local · duckdb" not in out  # only implied: it builds nothing here
    assert f"  ✓ dbtcloud · dbt_cloud  127.0.0.1:{server.port} · environment 123456 · token set (DBT_CLOUD_TOKEN)" \
        in out
    assert out.rstrip().endswith("Sync one with ml dbt-cloud sync --target NAME. Secrets show only as set or missing.")
    assert main(["targets", "--target", "local"]) == 0  # still there when asked for by name
    assert "local · duckdb" in capsys.readouterr().out
    (project.root / "ml.yml").write_text((project.root / "ml.yml").read_text(encoding="utf-8")
                                         + "warehouse:\n  type: duckdb\n", encoding="utf-8")
    assert main(["targets"]) == 0  # a local warehouse written in ml.yml is listed, and both commands are said
    out = capsys.readouterr().out
    assert "local · duckdb" in out and out.rstrip().endswith(
        "Build one with ml build --target NAME, or sync a dbt Cloud one with ml dbt-cloud sync --target NAME. "
        "Secrets show only as set or missing.")
