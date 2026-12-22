"""`ml bundle --restore DIR` (track PP-steps; contract Part 11, D29.7 and D27.6): a bundle
becomes the project's current build, or nothing changes."""

from __future__ import annotations

import json
import shutil
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

from metric_layer import restore
from metric_layer.bundle import BundleError
from metric_layer.cli import main
from metric_layer.files import ProjectError


def bundle(project, folder: Path, monkeypatch) -> Path:
    monkeypatch.chdir(project.root)
    assert main(["bundle", str(folder)]) == 0
    return folder


def test_a_bundle_round_trips_into_the_current_build(project_copy, tmp_path, monkeypatch, capsys):
    folder = bundle(project_copy, tmp_path / "b", monkeypatch)
    data = project_copy.data
    original = (data / "warehouse.duckdb").read_bytes()
    # The project builds something else meanwhile.
    seed = project_copy.pipeline / "seeds" / "sample_brands.csv"
    seed.write_text(seed.read_text(encoding="utf-8").replace("Aurora", "Aurora Two"), encoding="utf-8")
    assert main(["build"]) == 0
    assert (data / "warehouse.duckdb").read_bytes() != original
    capsys.readouterr()
    assert main(["bundle", "--restore", str(folder)]) == 0
    assert capsys.readouterr().out.startswith("\n  ✓ Restored the build of ")
    assert (data / "warehouse.duckdb").read_bytes() == original
    assert (data / "semantic_manifest.json").read_bytes() == (folder / "semantic_manifest.json").read_bytes()
    assert (data / "state" / "manifest.json").read_bytes() == (folder / "dbt" / "manifest.json").read_bytes()
    assert (data / "dbt_manifest.json").read_bytes() == (folder / "dbt" / "manifest.json").read_bytes()
    built = json.loads((data / "build.json").read_text(encoding="utf-8"))
    info = json.loads((folder / "bundle.json").read_text(encoding="utf-8"))
    assert built["restored_from"] == {"bundled_at": info["bundled_at"], "git": info["git"]}
    assert built["built_at"] == info["built_at"] and built["target"]["name"] == "local"
    assert all(entry.get("sha256") for entry in built["dashboards"])
    assert not (project_copy.target().building / "restore").exists()
    # The restored build bundles again as it was.
    seed.write_text(seed.read_text(encoding="utf-8").replace("Aurora Two", "Aurora"), encoding="utf-8")
    again = bundle(project_copy, tmp_path / "again", monkeypatch)
    assert (again / "warehouse.duckdb").read_bytes() == original


def test_restore_refuses_another_projects_bundle(project_copy, tmp_path, monkeypatch, capsys):
    folder = bundle(project_copy, tmp_path / "b", monkeypatch)
    info_file = folder / "bundle.json"  # bundle.json lists the other files; its own facts aren't hashed
    info = json.loads(info_file.read_text(encoding="utf-8"))
    info_file.write_text(json.dumps({**info, "project": "other"}), encoding="utf-8")
    before = (project_copy.data / "warehouse.duckdb").stat().st_mtime_ns
    assert main(["bundle", "--restore", str(folder)]) == 1
    assert f"This bundle is a build of other; this project is {project_copy.name}." in capsys.readouterr().err
    assert (project_copy.data / "warehouse.duckdb").stat().st_mtime_ns == before


def test_restore_refuses_a_changed_file(project_copy, tmp_path, monkeypatch):
    folder = bundle(project_copy, tmp_path / "b", monkeypatch)
    manifest = folder / "semantic_manifest.json"
    manifest.write_text(manifest.read_text(encoding="utf-8").replace('"name"', '"name" ', 1), encoding="utf-8")
    with pytest.raises(BundleError, match="semantic_manifest.json doesn't match its"):
        restore.restore(project_copy, folder)


def test_restore_refuses_another_warehouse_file(project_copy, tmp_path, monkeypatch):
    folder = bundle(project_copy, tmp_path / "b", monkeypatch)
    info = json.loads((folder / "bundle.json").read_text(encoding="utf-8"))
    target = project_copy.target()
    monkeypatch.setattr(type(target), "path", property(lambda self: self.folder / "elsewhere.duckdb"), raising=False)
    with pytest.raises(BundleError, match=f"This bundle's warehouse is {info['warehouse']['file']}; target local builds"):
        restore.restore(project_copy, folder, target)


def test_restore_removes_what_an_earlier_build_left(project_copy, tmp_path, monkeypatch):
    folder = bundle(project_copy, tmp_path / "b", monkeypatch)
    stale = [project_copy.data / "lineage.json", project_copy.data / "catalog.json"]
    for path in stale:
        if not (folder / path.name).exists():
            path.write_text("{}", encoding="utf-8")
    (project_copy.data / "react").mkdir(exist_ok=True)
    restore.restore(project_copy, folder)
    for path in stale:
        assert path.exists() == (folder / path.name).exists()
    assert not (project_copy.data / "react").exists()


def test_restore_refuses_while_a_wal_holds_changes(project_copy, tmp_path, monkeypatch):
    folder = bundle(project_copy, tmp_path / "b", monkeypatch)
    wal = project_copy.data / "warehouse.duckdb.wal"
    wal.write_bytes(b"x")
    before = (project_copy.data / "warehouse.duckdb").read_bytes()
    with pytest.raises(ProjectError, match="warehouse.duckdb.wal"):
        restore.restore(project_copy, folder)
    assert (project_copy.data / "warehouse.duckdb").read_bytes() == before


def test_restore_needs_a_bundle(project_copy, tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(project_copy.root)
    (tmp_path / "empty").mkdir()
    assert main(["bundle", "--restore", str(tmp_path / "empty")]) == 1
    assert "isn't a bundle: it has no bundle.json" in capsys.readouterr().err


@pytest.mark.parametrize(("kind", "message"), [
    ("snowflake", "This bundle was built for a duckdb target; wh is a snowflake target."),
    ("dbt_cloud", "ml bundle --restore restores warehouse builds; a dbt Cloud environment syncs again instead."),
])
def test_restore_refuses_another_kind_of_target(project_copy, tmp_path, monkeypatch, kind, message):
    folder = bundle(project_copy, tmp_path / "b", monkeypatch)
    before = (project_copy.data / "warehouse.duckdb").stat().st_mtime_ns
    with pytest.raises(BundleError, match=re.escape(message)):
        restore.restore(project_copy, folder, SimpleNamespace(name="wh", type=kind))
    assert (project_copy.data / "warehouse.duckdb").stat().st_mtime_ns == before


def test_a_restore_that_cant_undo_keeps_the_only_copy(project_copy, tmp_path, monkeypatch):
    """The swap's undo fails too: the old warehouse's only copy stays where the error says,
    and the next restore refuses until someone puts it back."""
    from metric_layer import oscompat

    folder = bundle(project_copy, tmp_path / "b", monkeypatch)
    (project_copy.data / "warehouse.duckdb").write_bytes(b"the only copy")
    real, calls = oscompat.replace, []

    def flaky(source, destination):
        calls.append(destination)
        if len(calls) in (2, 3):  # the second move fails, then putting the warehouse back fails
            raise OSError(5, "Input/output error", str(destination))
        return real(source, destination)

    monkeypatch.setattr(oscompat, "replace", flaky)
    with pytest.raises(ProjectError, match="couldn't be put back"):
        restore.restore(project_copy, folder)
    monkeypatch.setattr(oscompat, "replace", real)
    kept = project_copy.data / "building" / "restore" / "warehouse.duckdb.previous"
    assert kept.read_bytes() == b"the only copy"
    with pytest.raises(ProjectError, match="is the only copy of a file an earlier restore couldn't put back"):
        restore.restore(project_copy, folder)
    assert kept.read_bytes() == b"the only copy"


def test_a_stale_file_that_stays_is_named(project_copy, tmp_path, monkeypatch):
    folder = bundle(project_copy, tmp_path / "b", monkeypatch)
    assert not (folder / "react").exists()
    (project_copy.data / "react").mkdir()
    real = shutil.rmtree

    def stuck(path, *args, **kwargs):
        if Path(path).name == "react":
            raise PermissionError(13, "Permission denied", str(path))
        return real(path, *args, **kwargs)

    monkeypatch.setattr(shutil, "rmtree", stuck)
    with pytest.raises(ProjectError, match=r"The bundle was restored, but data/react from an earlier build couldn't be removed"):
        restore.restore(project_copy, folder)
    monkeypatch.setattr(shutil, "rmtree", real)
    assert (project_copy.data / "warehouse.duckdb").read_bytes() == (folder / "warehouse.duckdb").read_bytes()
