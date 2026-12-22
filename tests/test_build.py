"""ml build and ml bundle: the project lock, build.json, both partial-parse
regressions, partial builds from a copy, and bundle format 1."""

from __future__ import annotations

import hashlib
import json
import os
import re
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
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, encoding="utf-8")


def test_the_project_lock_is_reentrant_and_a_second_process_fails_fast(project_copy):
    with project_lock(project_copy, "ml build"):
        with project_lock(project_copy, "ml ingest"):  # the same process: ml run calls both
            holder = json.loads((project_copy.data / ".lock").read_text(encoding="utf-8"))
            assert holder["command"] == "ml build" and holder["pid"] == os.getpid()
        other = hold_in_another_process(project_copy)
        assert other.returncode != 0
        assert f"ml build is running in this project (since " in other.stderr
        assert f", pid {os.getpid()}). Try again when it finishes." in other.stderr
    assert (project_copy.data / ".lock").read_text(encoding="utf-8") == ""
    assert hold_in_another_process(project_copy).stdout.strip() == "held"


def test_a_build_waits_for_nobody(project_copy):
    code = ("import time\nfrom metric_layer.lock import project_lock\nfrom metric_layer.project import load_project\n"
            f"with project_lock(load_project({str(project_copy.root)!r}), 'ml ingest'):\n"
            "    print('held', flush=True)\n    time.sleep(30)\n")
    holder = subprocess.Popen([sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, encoding="utf-8")
    try:
        assert holder.stdout.readline().strip() == "held"
        with pytest.raises(ProjectError, match=r"ml ingest is running in this project .*\nNothing was changed\.$"):
            build(project_copy, **QUIET)
    finally:
        holder.kill()
        holder.wait()


# ---- build.json ----------------------------------------------------------------------------


def test_build_json_records_the_build(project):
    info = json.loads((project.data / "build.json").read_text(encoding="utf-8"))
    assert info["ml_version"] == __version__ and info["project"] == "demo"
    assert info["today"] == "2026-12-18" and info["timezone"] == project.zone()
    # through today; from the marketing data's first day, or earlier where other data starts earlier
    assert info["data"]["last"] == "2026-12-18" and info["data"]["first"] <= "2026-08-21"
    assert info["target"] == {"name": "local", "type": "duckdb", "label": "local · duckdb"}
    assert info["warehouse"] == {"type": "duckdb", "file": "warehouse.duckdb"}
    assert info["paths"] == {"dashboards": "dashboards"} and info["environment"] is None
    assert info["git"] == {"repo": None, "sha": None, "branch": None, "dirty": None}
    names = [m["name"] for m in info["metrics"]]
    assert {"gross_adds", "spend", "cpa", "predicted_gross_adds"} <= set(names) and len(names) == len(set(names))
    dashboard = next(d for d in info["dashboards"] if d["name"] == "growth")
    assert {k: dashboard[k] for k in ("name", "title", "file")} == {"name": "growth", "title": "Growth overview",
                                                                     "file": "dashboards/growth.yml"}
    assert dashboard["sha256"] == sha256(project.dashboards / "growth.yml")  # what the build checked
    [prediction] = info["predictions"]
    assert prediction["name"] == "predicted_gross_adds" and prediction["grain"] == "day" and prediction["rows"] == 140
    assert (prediction["held_out_first"], prediction["ahead_first"], prediction["last"]) == ("2026-12-05", "2026-12-19", "2027-01-01")
    assert prediction["held_out_trained_through"] == "2026-12-04" and 0 < prediction["held_out_error"] < 1
    assert prediction["held_out_total_error"] is not None
    assert [s["name"] for s in info["steps"]] == ["pipeline", "predictions", "check", "exports"] and info["seconds"] > 0
    # every source of ingestion/, and whether it is still on its offline sample
    assert [(i["source"], i["sample"]) for i in info["ingestion"]] == [("exchange_rates", True)]
    assert all({"source", "sample", "loaded_at", "tables", "backfill", "lookback_days", "checks", "freshness"}
               <= set(i) for i in info["ingestion"])  # 2.2, and D22.8's fields
    # the built metrics are a copy dbt can't touch, swapped in with the warehouse
    assert project.manifest.read_text(encoding="utf-8") == project.dbt_manifest.read_text(encoding="utf-8")
    assert not (project.data / "building" / "warehouse.duckdb").exists()


def git(root: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(root), "-c", "user.name=ml tests", "-c", "user.email=tests@example.com",
                           "-c", "commit.gpgsign=false", *args], capture_output=True, text=True, check=True, encoding="utf-8")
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
    (root / "README.md").write_text("changed\n", encoding="utf-8")
    git(root, "commit", "-q", "-am", "Later")
    bundle = write_bundle(project_copy, tmp_path / "bundle")
    assert bundle["git"]["sha"] == built != git(root, "rev-parse", "HEAD")  # the commit that was built
    assert bundle["environment"] == "production"
    (root / "README.md").write_text("changed again\n", encoding="utf-8")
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
    count = len(json.loads((project_copy.data / "build.json").read_text(encoding="utf-8"))["metrics"])
    for edit in ("-- first edit\n", "-- second edit\n"):
        model.write_text(model.read_text(encoding="utf-8") + edit, encoding="utf-8")
        lines: list[str] = []
        build(project_copy, say=lines.append)
        assert len(lines) == 4 and f"{count} metrics run" in lines[2]  # no metric counted twice


def test_editing_the_metrics_once_after_a_build(project_copy, monkeypatch):
    """The package-fit review's repro: one edit to metrics.yml after one build.
    (A copied project parses in full once, because its path changed.) dbt's own
    flag variables can't move what ml reads or turn partial parsing back on."""
    for name, value in (("DBT_TARGET_PATH", str(project_copy.root / "elsewhere")), ("DBT_TARGET", "dev"),
                        ("DBT_PARTIAL_PARSE", "true"), ("DBT_USE_COLORS", "true"), ("DBT_EXCLUDE_RESOURCE_TYPES", "model"),
                        ("DBT_ENGINE_PARTIAL_PARSE_FILE_PATH", str(project_copy.root / "old.msgpack"))):
        monkeypatch.setenv(name, value)
    before = build(project_copy, **QUIET)
    metrics = project_copy.pipeline / "models" / "metrics.yml"
    text = metrics.read_text(encoding="utf-8").replace(
        "        config: {meta: {format: currency}}\n\n  - name: dim_brands",
        "        config: {meta: {format: currency}}\n"
        "      - {name: billings_again, label: Billings again, type: simple, agg: sum, expr: gross_billings}\n"
        "\n  - name: dim_brands",
    )
    metrics.write_text(text, encoding="utf-8")
    lines: list[str] = []
    build(project_copy, say=lines.append)
    models = before["steps"][0]["detail"].split(",")[0]  # "7 models"
    assert f"{len(before['metrics']) + 1} metrics run" in lines[2]
    assert lines[0].startswith(f"  ✓ 1/4  pipeline     {models}")


def test_every_dbt_flag_variable_is_kept_from_dbt():
    """A dbt upgrade that reads a new DBT_* flag variable fails here first."""
    from dbt.cli.main import cli

    from metric_layer.dbt import FLAG_VARIABLES, is_flag_variable

    names = set()

    def walk(command):
        for param in getattr(command, "params", []):
            if getattr(param, "envvar", None):
                names.update([param.envvar] if isinstance(param.envvar, str) else param.envvar)
        for sub in getattr(command, "commands", {}).values():
            walk(sub)

    walk(cli)
    assert names and all(is_flag_variable(name) for name in names), sorted(n for n in names if not is_flag_variable(n))
    assert not is_flag_variable("DBT_ENV_SECRET_PASSWORD") and not is_flag_variable("DBT_SCHEMA")
    assert is_flag_variable("DBT_RECORDER_MODE") and is_flag_variable("dbt_pp_test")  # read by dbt directly
    assert "DBT_TARGET_PATH" in FLAG_VARIABLES


# ---- partial builds -------------------------------------------------------------------------


def test_select_builds_part_of_the_pipeline_from_a_copy(project_copy, tmp_path):
    lines: list[str] = []
    info = build(project_copy, say=lines.append, select=["dim_brands"])
    selected = re.fullmatch(r"  ✓ 1/4  pipeline     1 of (\d+) models \(--select dim_brands\)", lines[0])
    assert selected, lines[0]
    total = int(selected.group(1))
    assert "predicted_gross_adds" in lines[1] and f"{len(info['metrics'])} metrics run" in lines[2]
    # fct_marketing came from the copy
    assert info["data"]["last"] == "2026-12-18" and info["data"]["first"] <= "2026-08-21"
    lines.clear()
    build(project_copy, say=lines.append, exclude=["fct_marketing"])
    assert lines[0] == f"  ✓ 1/4  pipeline     {total - 1} of {total} models (--exclude fct_marketing)"

    fresh = load_project(create_project(tmp_path / "fresh"))
    with pytest.raises(ProjectError, match=r"Nothing built yet for target local\. Run a full ml build first; --select builds part of an existing build\.\nNothing was changed\."):
        build(fresh, select=["dim_brands"], **QUIET)
    for bad in (["fct;rm"], ["a b"], ["--empty"], ["-x"], [f"m{i}" for i in range(21)]):
        with pytest.raises(UsageError):
            build(fresh, select=bad, **QUIET)
    with pytest.raises(UsageError, match="isn't a dbt selector"):
        build(fresh, exclude=["--full-refresh"], **QUIET)


def test_a_failed_build_changes_nothing(project_copy):
    before = project_copy.warehouse.stat().st_ino, project_copy.manifest.read_text(encoding="utf-8")
    model = project_copy.pipeline / "models" / "dim_brands.sql"
    model.write_text("select nope from nowhere\n", encoding="utf-8")
    with pytest.raises(ProjectError, match=r"dbt failed:(.|\n)*\nNothing was changed\.$") as failed:
        build(project_copy, **QUIET)
    assert "\x1b[" not in str(failed.value)  # no colour codes
    assert (project_copy.warehouse.stat().st_ino, project_copy.manifest.read_text(encoding="utf-8")) == before


def test_a_failed_swap_puts_back_what_it_moved(tmp_path, monkeypatch):
    from metric_layer import warehouse

    staged, live = tmp_path / "building", tmp_path / "data"
    staged.mkdir()
    live.mkdir()
    for name in ("warehouse.duckdb", "semantic_manifest.json", "build.json"):
        (staged / name).write_text(f"new {name}", encoding="utf-8")
        (live / name).write_text(f"old {name}", encoding="utf-8")
    real = warehouse.oscompat.replace
    calls = []

    def flaky(source, destination):
        calls.append(destination)
        if len(calls) == 3:  # build.json, after the warehouse and the metrics moved
            raise OSError(18, "Invalid cross-device link", str(destination))
        real(source, destination)

    names = ("warehouse.duckdb", "semantic_manifest.json", "build.json")
    monkeypatch.setattr(warehouse.oscompat, "replace", flaky)
    with pytest.raises(ProjectError, match=r"The new build couldn't be put in place .*Everything was put back as it was\."):
        warehouse.swap([(staged / n, live / n) for n in names])
    assert {p.name: p.read_text(encoding="utf-8") for p in live.iterdir()} == {n: f"old {n}" for n in names}
    assert {p.name: p.read_text(encoding="utf-8") for p in staged.iterdir()} == {n: f"new {n}" for n in names}  # nothing left over

    calls.clear()

    def stopped(source, destination):  # Ctrl+C between two moves
        calls.append(destination)
        if len(calls) == 2:
            raise KeyboardInterrupt
        real(source, destination)

    monkeypatch.setattr(warehouse.oscompat, "replace", stopped)
    with pytest.raises(KeyboardInterrupt):
        warehouse.swap([(staged / n, live / n) for n in names])
    assert {p.name: p.read_text(encoding="utf-8") for p in live.iterdir()} == {n: f"old {n}" for n in names}

    calls.clear()

    def late(source, destination):  # Ctrl+C right after the 2nd move, before it was noted
        real(source, destination)
        calls.append(destination)
        if len(calls) == 2:
            raise KeyboardInterrupt

    monkeypatch.setattr(warehouse.oscompat, "replace", late)
    with pytest.raises(KeyboardInterrupt):
        warehouse.swap([(staged / n, live / n) for n in names])
    monkeypatch.setattr(warehouse.oscompat, "replace", real)
    assert {p.name: p.read_text(encoding="utf-8") for p in live.iterdir()} == {n: f"old {n}" for n in names}
    assert {p.name: p.read_text(encoding="utf-8") for p in staged.iterdir()} == {n: f"new {n}" for n in names}

    first = tmp_path / "first"  # a first build: nothing to keep, so the new files go back
    first.mkdir()
    calls.clear()
    monkeypatch.setattr(warehouse.oscompat, "replace", flaky)
    with pytest.raises(ProjectError, match="Everything was put back as it was"):
        warehouse.swap([(staged / n, first / n) for n in names])
    assert list(first.iterdir()) == [] and len(list(staged.iterdir())) == 3


def test_one_thread_holds_the_lock(project_copy):
    import threading

    errors = []
    with project_lock(project_copy, "ml build"):
        other = threading.Thread(target=lambda: _try_lock(project_copy, errors))
        other.start()
        other.join()
    assert len(errors) == 1 and "ml build is running in this project" in errors[0]


def _try_lock(project, errors):
    try:
        with project_lock(project, "ml ingest"):
            pass
    except ProjectError as error:
        errors.append(str(error))


# ---- bundles ---------------------------------------------------------------------------------


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_bundle_format_1(project_copy, tmp_path):
    (project_copy.root / "queries").mkdir()
    (project_copy.root / "queries" / "top_brands.sql").write_text("select 1\n", encoding="utf-8")
    (project_copy.root / "formats.yml").write_text("version: 1\nrules: []\n", encoding="utf-8")
    build(project_copy, say=lambda line: None)  # a bundle carries queries and formats as the build saw them
    (project_copy.data / "lineage.json").write_text("{}\n", encoding="utf-8")
    folder = tmp_path / "bundle"
    info = write_bundle(project_copy, folder)
    assert list(info) == [key for key in ORDER if key in info]
    assert info["format"] == 1 and info["ml_version"] == __version__ and info["bundled_at"].endswith("+00:00")
    assert info["paths"] == {"dashboards": "dashboards"} and info["environment"] is None
    assert {"dbt/manifest.json", "formats.yml", "lineage.json", "queries/top_brands.sql", "semantic_manifest.json",
            "warehouse.duckdb"} <= set(info["files"])  # and other tracks' files, like the catalog's
    assert {f for f in info["files"] if f.startswith("dashboards/")} == {
        f"dashboards/{p.name}" for p in project_copy.dashboards.glob("*.yml")}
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
    (folder / "formats.yml").write_text("longer than before\n", encoding="utf-8")
    with pytest.raises(BundleError, match="formats.yml doesn't match its size"):
        read_bundle(folder)


def test_a_bundle_replaces_only_a_folder_it_made(project, tmp_path):
    victim = tmp_path / "victim"
    (victim / "src").mkdir(parents=True)
    (victim / "bundle.json").write_text('{"name": "my-js-app"}', encoding="utf-8")
    (victim / "src" / "notes.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(ProjectError, match="isn't part of a bundle"):
        write_bundle(project, victim)
    assert (victim / "src" / "notes.txt").read_text(encoding="utf-8") == "mine"
    folder = tmp_path / "bundle"
    write_bundle(project, folder)
    write_bundle(project, folder)  # an earlier bundle is fine
    (folder / "extra.txt").write_text("mine", encoding="utf-8")
    with pytest.raises(ProjectError, match="holds extra.txt, which isn't part of a bundle"):
        write_bundle(project, folder)


def test_a_bundle_packs_the_dashboards_the_build_checked(project_copy, tmp_path):
    new = project_copy.dashboards / "unchecked.yml"
    new.write_text("version: 1\nblocks:\n  - stat: no_such_metric\n", encoding="utf-8")
    with pytest.raises(ProjectError, match=r"dashboards/unchecked\.yml isn't in the last build\. Run ml build, then ml bundle\."):
        write_bundle(project_copy, tmp_path / "a")
    new.unlink()
    growth = project_copy.dashboards / "growth.yml"
    text = growth.read_text(encoding="utf-8")
    growth.write_text(text + "\n", encoding="utf-8")
    with pytest.raises(ProjectError, match=r"dashboards/growth\.yml changed since the last build"):
        write_bundle(project_copy, tmp_path / "b")
    growth.write_text(text, encoding="utf-8")
    built = json.loads(project_copy.build_info_path.read_text(encoding="utf-8")) if hasattr(project_copy, "build_info_path") else None
    info_file = project_copy.data / "build.json"
    info = json.loads(info_file.read_text(encoding="utf-8"))
    del next(d for d in info["dashboards"] if d["name"] == "growth")["sha256"]  # from before dashboards had hashes
    info_file.write_text(json.dumps(info), encoding="utf-8")
    with pytest.raises(ProjectError, match=r"dashboards/growth\.yml changed since the last build"):
        write_bundle(project_copy, tmp_path / "c")


def test_a_dashboard_saved_while_bundling_is_caught(project, tmp_path, monkeypatch):
    from metric_layer import bundle

    growth = project.dashboards / "growth.yml"
    text, original = growth.read_text(encoding="utf-8"), growth.read_bytes()
    real = shutil.copyfile

    def save_meanwhile(source, destination):  # someone saves growth.yml while the bundle copies files
        if Path(source) == growth:
            growth.write_text(text + "# edited\n", encoding="utf-8")
        return real(source, destination)

    monkeypatch.setattr(bundle.shutil, "copyfile", save_meanwhile)
    try:
        with pytest.raises(ProjectError, match=r"dashboards/growth\.yml changed while it was bundled"):
            write_bundle(project, tmp_path / "bundle")
    finally:
        growth.write_bytes(original)  # the very bytes: on Windows write_text would put \r\n in the shared project
    assert not (tmp_path / "bundle").exists() and not (tmp_path / ".bundle.partial").exists()


def test_dashboards_with_windows_line_endings_bundle(project_copy, tmp_path):
    growth = project_copy.dashboards / "growth.yml"
    growth.write_bytes(growth.read_bytes().replace(b"\n", b"\r\n"))
    info = build(project_copy, **QUIET)
    assert next(d for d in info["dashboards"] if d["name"] == "growth")["sha256"] == sha256(growth)
    assert "growth" in [d["name"] for d in write_bundle(project_copy, tmp_path / "bundle")["dashboards"]]


def test_a_bundle_serves_nothing_it_does_not_list(project, tmp_path):
    folder = tmp_path / "bundle"
    info = write_bundle(project, folder)
    outside = tmp_path / "outside.yml"
    outside.write_text("version: 1\n", encoding="utf-8")
    cases = [
        ("dashboards/stolen.yml", lambda path: path.symlink_to(outside), "dashboards/stolen.yml is a link"),
        ("dashboards/unlisted.yml", lambda path: path.write_text("version: 1\n", encoding="utf-8"), "dashboards/unlisted.yml is not listed"),
        ("warehouse.duckdb.wal", lambda path: path.write_bytes(b"x"), "warehouse.duckdb.wal is not listed"),
    ]
    for name, make, message in cases:
        make(folder / name)
        with pytest.raises(BundleError, match=re.escape(message)):
            read_bundle(folder)
        (folder / name).unlink()
    os.link(folder / "semantic_manifest.json", tmp_path / "elsewhere.json")
    with pytest.raises(BundleError, match="semantic_manifest.json is a hard link"):
        read_bundle(folder)
    (tmp_path / "elsewhere.json").unlink()
    read_bundle(folder, verify=True)

    (folder / ".DS_Store").write_bytes(b"finder")  # what Finder leaves behind is ignored
    (folder / "dashboards" / ".DS_Store").write_bytes(b"finder")
    read_bundle(folder)
    for name in [n for n in info["files"] if n.startswith("dashboards/")]:  # no dashboards at all is fine
        (folder / name).unlink()
        del info["files"][name]
    (folder / "bundle.json").write_text(json.dumps(info), encoding="utf-8")
    kept = read_bundle(folder, verify=True)["files"].keys()
    assert {"semantic_manifest.json", "warehouse.duckdb", "dbt/manifest.json"} <= kept
    assert not any(name.startswith("dashboards/") for name in kept)


def test_bundles_refuse_what_they_should(project, tmp_path):
    folder = tmp_path / "bundle"
    info = write_bundle(project, folder)

    def rewrite(change) -> None:
        changed = json.loads(json.dumps(info))
        change(changed)
        (folder / "bundle.json").write_text(json.dumps(changed), encoding="utf-8")

    rewrite(lambda i: i.pop("format"))
    with pytest.raises(BundleError, match=r"^This bundle is format 0; this ml reads format 1\. Build it again with ml 0\.2\.0 or later\.$"):
        read_bundle(folder)
    for odd in (True, 1.0, "1"):
        rewrite(lambda i: i.__setitem__("format", odd))
        with pytest.raises(BundleError, match="this ml reads format 1"):
            read_bundle(folder)
    rewrite(lambda i: i.__setitem__("timezone", "UTC'; SELECT 1; --"))
    with pytest.raises(BundleError, match="isn't a time zone"):
        read_bundle(folder)
    rewrite(lambda i: i["files"].__setitem__("dashboards/../x.yml", {"bytes": 1, "sha256": "x"}))
    with pytest.raises(BundleError, match=r"^bundle\.json: dashboards/\.\./x\.yml isn't a plain file name\. Make the bundle again\.$"):
        read_bundle(folder)
    (folder / "dashboards" / "link.yml").symlink_to(folder / "dashboards" / "growth.yml")
    rewrite(lambda i: i["files"].__setitem__("dashboards/link.yml", {"bytes": 1, "sha256": "x"}))
    with pytest.raises(BundleError, match="dashboards/link.yml is a link"):
        read_bundle(folder)
    rewrite(lambda i: i["files"].pop("semantic_manifest.json"))
    with pytest.raises(BundleError, match="doesn't list semantic_manifest.json"):
        read_bundle(folder)
    (folder / "warehouse.duckdb.wal").write_bytes(b"x")  # listed, with its size: still never served
    rewrite(lambda i: i["files"].__setitem__("warehouse.duckdb.wal", {"bytes": 1, "sha256": sha256(folder / "warehouse.duckdb.wal")}))
    with pytest.raises(BundleError, match=r"warehouse\.duckdb\.wal isn't a file a bundle holds"):
        read_bundle(folder)
    (folder / "warehouse.duckdb.wal").unlink()

    with pytest.raises(BundleError, match=rf"^This bundle was made by ml 9\.1\.0; this is ml {__version__}\. Upgrade ml to serve it\.$"):
        check_compatible({**info, "ml_version": "9.1.0"})
    check_compatible({**info, "ml_version": "0.2.0"})
    check_compatible({**info, "ml_version": "0.1.9"})  # older bundles of the same format are fine
    for odd in ("9" * 5000 + ".1", None, "latest"):
        with pytest.raises(BundleError):
            check_compatible({**info, "ml_version": odd})

    snowflake = {**info, "warehouse": {"type": "snowflake", "account": "acme", "database": "ANALYTICS", "schema": "ML_DEV"}}
    reader = SnowflakeSettings("acme", "READ", "READER", "WH", "ANALYTICS", "ML_PROD", authenticator="pat", token="t")
    with pytest.raises(BundleError, match=r"^This build was made for ANALYTICS\.ML_DEV; this environment serves ANALYTICS\.ML_PROD\.$"):
        check_target(snowflake, reader)
    check_target(snowflake, SnowflakeSettings("ACME", "READ", "READER", "WH", "analytics", "ml_dev", authenticator="pat", token="t"))
    other = SnowflakeSettings("other", "READ", "READER", "WH", "ANALYTICS", "ML_DEV", authenticator="pat", token="t")
    with pytest.raises(BundleError, match=r"^This build was made for the account acme; this environment serves other\.$"):
        check_target(snowflake, other)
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
    with (root / "ml.yml").open("a", encoding="utf-8") as config:
        config.write("profiles: generate\ntargets:\n  ci:\n    type: duckdb\n    threads: 2\n")
    project = load_project(root)
    target = project.target("ci")
    info = build(project, target=target, **QUIET)
    assert info["target"] == {"name": "ci", "type": "duckdb", "label": "ci · duckdb"}
    folder = root / "data" / "targets" / "ci"
    assert (folder / "warehouse.duckdb").exists() and (folder / "build.json").exists()
    assert (folder / "semantic_manifest.json").exists() and not project.warehouse.exists()
    profile = (root / "data" / "dbt" / "profiles.yml").read_text(encoding="utf-8")
    assert "target: ci" in profile and "threads: 2" in profile and "alias: raw" in profile
    workspace = Workspace.for_project(project, target)
    assert workspace.engine().query(["gross_adds"])["gross_adds"].iloc[0] > 0
    workspace.close()
    with pytest.raises(ProjectError, match=r"No metrics yet\. Run `ml build` first\."):
        Workspace.for_project(project).engine()  # local was never built
    assert write_bundle(project, tmp_path / "bundle", target)["target"]["name"] == "ci"
