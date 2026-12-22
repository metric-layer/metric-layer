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
        "  ✓ 2/4  metrics        7 metrics, 9 dimensions, 6 entities (1 page)",
        "    saved queries: page 1 of 1",
        "  ✓ 3/4  saved queries  0",
        "    lineage: semantic models page 1",
        "    lineage: models page 1",
        "  ✓ 4/4  lineage        7 semantic models, 7 measures, 8 models (Discovery API)",
        "  Wrote dashboards/overview.yml with exchange_rate, spend_converted and gross_adds.",
    ]
    assert re.fullmatch(r"  Synced in \d+\.\d s\. 7 metrics\.", lines[13]) and lines[14:] == ["  Next: ml dev", ""]
    target = acme.target()
    assert sorted(_files(target)) == ["catalog.json", "lineage.json", "sl_snapshot.json", "sync.json"]
    assert not target.building.exists()
    info = json.loads((target.folder / "sync.json").read_text(encoding="utf-8"))
    assert info["source"] == "dbt_cloud" and info["synced_at"] == info["built_at"] and info["first"] is True
    assert info["warehouse"] == {"type": "dbt_cloud", "host": host, "environment_id": 123456, "dialect": "DUCKDB"}
    assert info["target"] == {"name": "dbtcloud", "type": "dbt_cloud", "label": "dbt Cloud · DuckDB"}
    assert info["counts"] == {"metrics": 7, "dimensions": 9, "entities": 6, "measures": 7, "semantic_models": 7,
                              "saved_queries": 0}
    assert info["diff"]["added"] == sorted(info["diff"]["added"]) and len(info["diff"]["added"]) == 7
    assert [s["name"] for s in info["steps"]] == ["connect", "metrics", "saved queries", "lineage"]
    assert set(info["checked"]) == {"formats.yml"} and info["data"] is None and info["predictions"] == []
    overview = (acme.root / "dashboards" / "overview.yml").read_text(encoding="utf-8")
    assert "  - stat: exchange_rate\n  - stat: spend_converted\n  - stat: gross_adds\n" in overview
    assert "  - line: exchange_rate\n    title: Exchange rate by week\n    grain: week\n" in overview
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
    assert {"event": "step_progress", "step": 1, "message": "metrics: page 1 of 1", "done": 7} in [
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
