"""ml build and ml bundle: the project lock, build.json, both partial-parse
regressions, partial builds from a copy, and bundle format 1."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from metric_layer import __version__, buildinfo
from metric_layer.build import build
from metric_layer.bundle import (
    ORDER,
    BundleError,
    check_compatible,
    check_target,
    read_bundle,
    write_bundle,
)
from metric_layer.cli import main
from metric_layer.files import UsageError
from metric_layer.lock import project_lock
from metric_layer.project import ProjectError, load_project
from metric_layer.scaffold import create_project
from metric_layer.targets import SnowflakeSettings
from metric_layer.workspace import Workspace

QUIET = dict(say=lambda line: None)


# ---- the lock -------------------------------------------------------------------------


def hold_in_another_process(project) -> subprocess.CompletedProcess:
    code = ("from metric_layer.lock import project_lock\nfrom metric_layer.project import load_project\n"
            f"with project_lock(load_project({str(project.root)!r}), 'ml ingest'):\n    print('held')\n")
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)


def test_the_project_lock_is_reentrant_and_a_second_process_fails_fast(project_copy):
    with project_lock(project_copy, "ml build"):
        with project_lock(project_copy, "ml ingest"):  # the same process: ml run calls both
            holder = json.loads((project_copy.data / ".lock").read_text())
            assert holder["command"] == "ml build" and holder["pid"] == os.getpid()
        other = hold_in_another_process(project_copy)
        assert other.returncode != 0
        assert f"ml build is running in this project (since " in other.stderr
        assert f", pid {os.getpid()}). Try again when it finishes." in other.stderr
    assert (project_copy.data / ".lock").read_text() == ""
    assert hold_in_another_process(project_copy).stdout.strip() == "held"


def test_a_build_waits_for_nobody(project_copy):
    code = ("import time\nfrom metric_layer.lock import project_lock\nfrom metric_layer.project import load_project\n"
            f"with project_lock(load_project({str(project_copy.root)!r}), 'ml ingest'):\n"
            "    print('held', flush=True)\n    time.sleep(30)\n")
    holder = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True)
    try:
        assert holder.stdout.readline().strip() == "held"
        with pytest.raises(ProjectError, match=r"ml ingest is running in this project .*\nNothing was changed\.$"):
            build(project_copy, **QUIET)
    finally:
        holder.kill()
        holder.wait()


# ---- build.json ----------------------------------------------------------------------------


def test_build_json_records_the_build(project):
    info = json.loads((project.data / "build.json").read_text())
    assert info["ml_version"] == __version__ and info["project"] == "demo"
    assert info["today"] == "2026-12-18" and info["timezone"] == project.zone()
    assert info["data"] == {"first": "2026-08-21", "last": "2026-12-18"}
    assert info["target"] == {"name": "local", "type": "duckdb", "label": "local · duckdb"}
    assert info["warehouse"] == {"type": "duckdb", "file": "warehouse.duckdb"}
    assert info["paths"] == {"dashboards": "dashboards"} and info["environment"] is None
    assert info["git"] == {"repo": None, "sha": None, "branch": None, "dirty": None}
    assert [m["name"] for m in info["metrics"]] == ["gross_adds", "spend", "cpa", "predicted_gross_adds"]
    assert info["dashboards"] == [{"name": "growth", "title": "Growth overview", "file": "dashboards/growth.yml"}]
    [prediction] = info["predictions"]
    assert prediction["name"] == "predicted_gross_adds" and prediction["grain"] == "day" and prediction["rows"] == 140
    assert (prediction["held_out_first"], prediction["ahead_first"], prediction["last"]) == ("2026-12-05", "2026-12-19", "2027-01-01")
    assert prediction["held_out_trained_through"] == "2026-12-04" and 0 < prediction["held_out_error"] < 1
    assert prediction["held_out_total_error"] is not None
    assert [s["name"] for s in info["steps"]] == ["pipeline", "predictions", "check"] and info["seconds"] > 0
    assert info["ingestion"] == []
    # the built metrics are a copy dbt can't touch, swapped in with the warehouse
    assert project.manifest.read_text() == project.dbt_manifest.read_text()
    assert not (project.data / "building" / "warehouse.duckdb").exists()


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), "-c", "user.name=ml tests", "-c", "user.email=tests@example.com",
                           "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


def test_build_json_records_the_commit_built(project_copy, tmp_path, monkeypatch):
    root = project_copy.root
    git(root, "init", "-q", "-b", "main")
    git(root, "remote", "add", "origin", "https://github.com/acme/growth.git")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "Start")
    built = git(root, "rev-parse", "HEAD")
    monkeypatch.setenv("ML_ENVIRONMENT", "production")
    info = build(project_copy, **QUIET)
    assert info["git"] == {"repo": "acme/growth", "sha": built, "branch": "main", "dirty": False}
    assert info["environment"] == "production"
    (root / "README.md").write_text("changed\n")
    git(root, "commit", "-q", "-am", "Later")
    bundle = write_bundle(project_copy, tmp_path / "bundle")
    assert bundle["git"]["sha"] == built != git(root, "rev-parse", "HEAD")  # the commit that was built
    assert bundle["environment"] == "production"
    (root / "README.md").write_text("changed again\n")
    assert buildinfo.git_info(root, {})["dirty"] is True


def test_the_runner_names_the_commit():
    env = {"ML_GIT_REPO": "acme/growth", "ML_GIT_SHA": "47b7927", "ML_GIT_BRANCH": "main"}
    assert buildinfo.git_info(Path("/nowhere"), env) == {"repo": "acme/growth", "sha": "47b7927", "branch": "main", "dirty": False}
    assert buildinfo.repo_name("git@github.com:acme/growth.git") == "acme/growth"
    assert buildinfo.repo_name("https://user:secret@gitlab.example.com/acme/growth.git") == "https://gitlab.example.com/acme/growth.git"


# ---- the duplicate-metric bug (dbt's partial parsing) ----------------------------------------


def test_editing_a_model_twice_between_builds(project_copy):
    """The Snowflake spike's repro: without the fix, the second build fails with
    "dbt found two metrics with the name cpa"."""
    model = project_copy.pipeline / "models" / "fct_marketing.sql"
    for edit in ("-- first edit\n", "-- second edit\n"):
        model.write_text(model.read_text() + edit)
        lines: list[str] = []
        build(project_copy, say=lines.append)
        assert len(lines) == 3 and "4 metrics run" in lines[2]


def test_editing_the_metrics_once_after_a_build(project_copy):
    """The package-fit review's repro: one edit to metrics.yml after one build.
    (A copied project parses in full once, because its path changed.)"""
    build(project_copy, **QUIET)
    metrics = project_copy.pipeline / "models" / "metrics.yml"
    text = metrics.read_text().replace(
        "        config: {meta: {format: currency}}\n\n  - name: dim_brands",
        "        config: {meta: {format: currency}}\n"
        "      - {name: gross_billings, label: Gross billings, type: simple, agg: sum, expr: gross_billings}\n"
        "\n  - name: dim_brands",
    )
    metrics.write_text(text)
    lines: list[str] = []
    build(project_copy, say=lines.append)
    assert "5 metrics run" in lines[2]


# ---- partial builds -------------------------------------------------------------------------


def test_select_builds_part_of_the_pipeline_from_a_copy(project_copy, tmp_path):
    lines: list[str] = []
    info = build(project_copy, say=lines.append, select=["dim_brands"])
    assert lines[0] == "  ✓ 1/3  pipeline     1 of 4 models (--select dim_brands)"
    assert "predicted_gross_adds" in lines[1] and "4 metrics run" in lines[2]
    assert info["data"] == {"first": "2026-08-21", "last": "2026-12-18"}  # fct_marketing came from the copy
    lines.clear()
    build(project_copy, say=lines.append, exclude=["fct_marketing"])
    assert lines[0] == "  ✓ 1/3  pipeline     3 of 4 models (--exclude fct_marketing)"

    fresh = load_project(create_project(tmp_path / "fresh"))
    with pytest.raises(ProjectError, match=r"Nothing built yet for target local\. Run a full ml build first; --select builds part of an existing build\.\nNothing was changed\."):
        build(fresh, select=["dim_brands"], **QUIET)
    for bad in (["fct;rm"], ["a b"], [f"m{i}" for i in range(21)]):
        with pytest.raises(UsageError):
            build(fresh, select=bad, **QUIET)


def test_a_failed_build_changes_nothing(project_copy):
    before = project_copy.warehouse.stat().st_ino, project_copy.manifest.read_text()
    model = project_copy.pipeline / "models" / "dim_brands.sql"
    model.write_text("select nope from nowhere\n")
    with pytest.raises(ProjectError, match=r"dbt failed:(.|\n)*\nNothing was changed\.$"):
        build(project_copy, **QUIET)
    assert (project_copy.warehouse.stat().st_ino, project_copy.manifest.read_text()) == before


# ---- bundles ---------------------------------------------------------------------------------


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_bundle_format_1(project_copy, tmp_path):
    (project_copy.root / "queries").mkdir()
    (project_copy.root / "queries" / "top_brands.sql").write_text("select 1\n")
    (project_copy.root / "formats.yml").write_text("version: 1\nrules: []\n")
    (project_copy.data / "lineage.json").write_text("{}\n")
    folder = tmp_path / "bundle"
    info = write_bundle(project_copy, folder)
    assert list(info) == [key for key in ORDER if key in info]
    assert info["format"] == 1 and info["ml_version"] == __version__ and info["bundled_at"].endswith("+00:00")
    assert info["paths"] == {"dashboards": "dashboards"} and info["environment"] is None
    assert sorted(info["files"]) == ["dashboards/growth.yml", "formats.yml", "lineage.json", "queries/top_brands.sql",
                                     "semantic_manifest.json", "warehouse.duckdb"]
    for name, facts in info["files"].items():
        assert facts == {"bytes": (folder / name).stat().st_size, "sha256": sha256(folder / name)}
    assert "steps" not in info and "seconds" not in info
    assert read_bundle(folder, verify=True) == info

    warehouse = folder / "warehouse.duckdb"
    data = bytearray(warehouse.read_bytes())
    data[-1] ^= 0xFF  # same size, other bytes
    warehouse.write_bytes(bytes(data))
    read_bundle(folder)  # sizes match
    with pytest.raises(BundleError, match=r"^bundle\.json: warehouse\.duckdb doesn't match its sha256\. Upload it again\.$"):
        read_bundle(folder, verify=True)
    (folder / "formats.yml").write_text("longer than before\n")
    with pytest.raises(BundleError, match="formats.yml doesn't match its size"):
        read_bundle(folder)


def test_bundles_refuse_what_they_should(project, tmp_path):
    folder = tmp_path / "bundle"
    info = write_bundle(project, folder)

    def rewrite(change) -> None:
        changed = json.loads(json.dumps(info))
        change(changed)
        (folder / "bundle.json").write_text(json.dumps(changed))

    rewrite(lambda i: i.pop("format"))
    with pytest.raises(BundleError, match=r"^This bundle is format 0; this ml reads format 1\. Build it again with ml 0\.2\.0 or later\.$"):
        read_bundle(folder)
    rewrite(lambda i: i["files"].__setitem__("dashboards/../x.yml", {"bytes": 1, "sha256": "x"}))
    with pytest.raises(BundleError, match=r"^bundle\.json: dashboards/\.\./x\.yml isn't a plain file name\. Make the bundle again\.$"):
        read_bundle(folder)
    (folder / "dashboards" / "link.yml").symlink_to(folder / "dashboards" / "growth.yml")
    rewrite(lambda i: i["files"].__setitem__("dashboards/link.yml", {"bytes": 1, "sha256": "x"}))
    with pytest.raises(BundleError, match="dashboards/link.yml is missing"):
        read_bundle(folder)
    rewrite(lambda i: i["files"].pop("semantic_manifest.json"))
    with pytest.raises(BundleError, match="doesn't list semantic_manifest.json"):
        read_bundle(folder)

    with pytest.raises(BundleError, match=rf"^This bundle was made by ml 9\.1\.0; this is ml {__version__}\. Upgrade ml to serve it\.$"):
        check_compatible({**info, "ml_version": "9.1.0"})
    check_compatible({**info, "ml_version": "0.2.0"})
    check_compatible({**info, "ml_version": "0.1.9"})  # older bundles of the same format are fine

    snowflake = {**info, "warehouse": {"type": "snowflake", "account": "acme", "database": "ANALYTICS", "schema": "ML_DEV"}}
    reader = SnowflakeSettings("acme", "READ", "READER", "WH", "ANALYTICS", "ML_PROD", authenticator="pat", token="t")
    with pytest.raises(BundleError, match=r"^This build was made for ANALYTICS\.ML_DEV; this environment serves ANALYTICS\.ML_PROD\.$"):
        check_target(snowflake, reader)
    check_target(snowflake, SnowflakeSettings("ACME", "READ", "READER", "WH", "analytics", "ml_dev", authenticator="pat", token="t"))
    with pytest.raises(BundleError, match="needs the reader's credentials"):
        check_target(snowflake, None)
    check_target(info, None)  # DuckDB needs no credentials


def test_ml_bundle_command(project_copy, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(project_copy.root)
    assert main(["bundle", str(tmp_path / "out")]) == 0
    assert "Bundle in" in capsys.readouterr().out and read_bundle(tmp_path / "out")["project"] == "demo"
    assert Workspace.for_bundle(tmp_path / "out").name == "demo"

    fresh = create_project(tmp_path / "fresh")
    monkeypatch.chdir(fresh)
    assert main(["bundle", str(tmp_path / "out2")]) == 1
    assert "Nothing built yet for target local. Run ml build first." in capsys.readouterr().err
    assert not (tmp_path / "out2").exists()

    shutil.rmtree(project_copy.root / "data" / "semantic_manifest.json", ignore_errors=True)
    (project_copy.root / "data" / "semantic_manifest.json").unlink(missing_ok=True)
    monkeypatch.chdir(project_copy.root)
    assert main(["bundle", str(tmp_path / "out3")]) == 1  # a build by an older ml has no built metrics
    with pytest.raises(ProjectError, match=r"Built with an older ml\. Run ml build once\."):
        Workspace.for_project(project_copy).engine()


def test_another_duckdb_target_with_a_generated_profile(tmp_path):
    root = create_project(tmp_path / "gen")
    with (root / "ml.yml").open("a") as config:
        config.write("profiles: generate\ntargets:\n  ci:\n    type: duckdb\n    threads: 2\n")
    project = load_project(root)
    target = project.target("ci")
    info = build(project, target=target, **QUIET)
    assert info["target"] == {"name": "ci", "type": "duckdb", "label": "ci · duckdb"}
    folder = root / "data" / "targets" / "ci"
    assert (folder / "warehouse.duckdb").exists() and (folder / "build.json").exists()
    assert (folder / "semantic_manifest.json").exists() and not project.warehouse.exists()
    profile = (root / "data" / "dbt" / "profiles.yml").read_text()
    assert "target: ci" in profile and "threads: 2" in profile and "alias: raw" in profile
    workspace = Workspace.for_project(project, target)
    assert workspace.engine().query(["gross_adds"])["gross_adds"].iloc[0] > 0
    workspace.close()
    with pytest.raises(ProjectError, match=r"No metrics yet\. Run `ml build` first\."):
        Workspace.for_project(project).engine()  # local was never built
    assert write_bundle(project, tmp_path / "bundle", target)["target"]["name"] == "ci"
