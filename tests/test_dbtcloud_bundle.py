"""dbt Cloud bundles (contract Part 12, NEW-1.6): `ml bundle` of a synced
dbt_cloud target carries the snapshot instead of a warehouse, the cloud serves it
with the environment's settings through dbt Cloud, check_target refuses another
environment, and no secret is ever in one."""

from __future__ import annotations

import dataclasses
import json

import pytest

from metric_layer import dashboard_api
from metric_layer.bundle import BundleError, check_target, read_bundle, write_bundle
from metric_layer.cli import main
from metric_layer.dbtcloud import fake
from metric_layer.dbtcloud.engine import DbtCloudEngine
from metric_layer.files import ProjectError
from metric_layer.workspace import Workspace

TOKEN = "tok-SECRET-9f3a71"


@pytest.fixture(scope="module")
def server(project):
    with fake.serve(project, port=fake.free_port(), token=TOKEN) as running:
        yield running


@pytest.fixture(scope="module")
def synced(server, tmp_path_factory):
    project = fake.new_project(tmp_path_factory.mktemp("bundles") / "acme")
    result, _ = fake.synced(project, server)
    return project, result


@pytest.fixture(scope="module")
def bundled(synced, tmp_path_factory):
    project, result = synced
    folder = tmp_path_factory.mktemp("bundle") / "out"
    info = write_bundle(project, folder, project.target())
    return folder, info, result


def test_a_synced_target_bundles_its_snapshot(bundled, server):
    folder, info, result = bundled
    assert set(info["files"]) == {"sl_snapshot.json", "lineage.json", "catalog.json", "formats.yml",
                                  "dashboards/overview.yml"}
    assert info["warehouse"] == {"type": "dbt_cloud", "host": server.settings.host, "environment_id": 123456,
                                 "dialect": "DUCKDB"}
    assert info["target"] == {"name": "dbtcloud", "type": "dbt_cloud", "label": "dbt Cloud · DuckDB"}
    assert info["built_at"] == result.info["synced_at"]  # the cloud's "Synced" time needs nothing new
    assert info["format"] == 1 and info["data"] is None and info["predictions"] == [] and info["ingestion"] == []
    assert [m["name"] for m in info["metrics"]] == sorted(m["name"] for m in info["metrics"])
    assert all(m["predicted"] is False for m in info["metrics"])
    assert read_bundle(folder, verify=True)["warehouse"]["type"] == "dbt_cloud"


def test_the_cloud_serves_a_bundle_through_dbt_cloud(bundled, server, synced):
    folder, info, _ = bundled
    ws = Workspace.for_bundle(folder, credentials=server.settings, verify=True)
    assert ws.kind == "dbt_cloud" and ws.warehouse is None
    engine = ws.engine()
    assert isinstance(engine, DbtCloudEngine) and engine.capabilities.lineage
    project, _ = synced
    here = fake.workspace(project, server)
    served = ws.engine().query(["cpa"], ["brand__name"], order_by=["brand__name"])  # rows in one order
    assert served.equals(here.engine().query(["cpa"], ["brand__name"], order_by=["brand__name"]))
    source = dashboard_api.project_info(ws)["source"]
    assert source == {"kind": "dbt_cloud", "label": "dbt Cloud · DuckDB", "verb": "Synced", "at": info["built_at"]}
    assert "metric.cpa" in {n["id"] for n in engine.lineage()["nodes"]}
    refused = Workspace.for_bundle(folder, credentials=dataclasses.replace(server.settings, token="old-token"))
    with pytest.raises(ProjectError, match=r"^dbt Cloud refused the token\. An admin can replace it in the "
                                           r"environment's settings\.$"):
        refused.engine().query(["cpa"], ["brand__name"])  # the cloud's own wording
    for each in (ws, here, refused):
        each.close()


def test_a_bundle_for_another_environment_or_host_is_refused(bundled, server):
    folder, info, _ = bundled
    other = dataclasses.replace(server.settings, environment_id=654321)
    with pytest.raises(BundleError, match=r"^This sync was made for dbt Cloud environment 123456; this environment "
                                          r"reads 654321\.$"):
        Workspace.for_bundle(folder, credentials=other)
    elsewhere = dataclasses.replace(server.settings, host="semantic-layer.cloud.getdbt.com")
    with pytest.raises(BundleError, match="this environment reads semantic-layer.cloud.getdbt.com"):
        check_target(info, elsewhere)
    with pytest.raises(BundleError, match="serving it needs the environment's dbt Cloud settings"):
        check_target(info, None)


def test_no_secret_is_ever_in_a_bundle_or_a_sync(bundled, synced):
    folder, _, _ = bundled
    project, _ = synced
    for path in [*folder.rglob("*"), *project.target().folder.rglob("*")]:
        if path.is_file():
            assert TOKEN.encode() not in path.read_bytes(), path


def test_ml_bundle_on_a_dbt_cloud_target(synced, server, monkeypatch, tmp_path, capsys):
    from metric_layer import targets

    project, _ = synced
    monkeypatch.setattr(targets, "dbt_cloud_settings", lambda target, env=None: server.settings)
    monkeypatch.chdir(project.root)
    out = tmp_path / "bundle"
    assert main(["bundle", str(out)]) == 0
    assert f"Bundle in {out}: 8 metrics, 1 dashboard." in capsys.readouterr().out
    assert json.loads((out / "bundle.json").read_text(encoding="utf-8"))["warehouse"]["type"] == "dbt_cloud"


def test_a_bundle_out_of_step_with_the_sync_says_to_sync(server, tmp_path):
    project = fake.new_project(tmp_path / "steps")
    fake.synced(project, server)
    out = tmp_path / "bundle"
    extra = project.root / "dashboards" / "extra.yml"
    extra.write_text("version: 2\ntitle: Extra\nblocks:\n  - stat: gross_adds\n", encoding="utf-8")
    with pytest.raises(ProjectError, match=r"^dashboards/extra\.yml isn't in the last sync\. Run ml dbt-cloud sync, "
                                           r"then ml bundle\.$"):
        write_bundle(project, out, project.target())
    extra.unlink()
    formats = project.root / "formats.yml"
    formats.write_text(formats.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    with pytest.raises(ProjectError, match=r"^formats\.yml changed since the last sync\. Run ml dbt-cloud sync, then "
                                           r"ml bundle\.$"):
        write_bundle(project, out, project.target())
    fake.synced(project, server)
    assert write_bundle(project, out, project.target())["warehouse"]["type"] == "dbt_cloud"
