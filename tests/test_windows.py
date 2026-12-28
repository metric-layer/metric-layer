"""ml on Windows (contract Part 11, D19.7). Marker windows: these run only on
Windows (tests/conftest.py skips them elsewhere); portability.yml runs them on
windows-latest and windows-11-arm.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from metric_layer import oscompat

pytestmark = pytest.mark.windows

DOC = Path(__file__).parents[1] / "docs" / "windows.md"


def ml(*args: str, cwd: Path, timeout: float = 600) -> subprocess.CompletedProcess:
    """`ml ...` as a person runs it, in its own process."""
    return subprocess.run([sys.executable, "-m", "metric_layer", *args], cwd=cwd, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout,
                          env=oscompat.child_env(os.environ))


def test_ml_demo_git_makes_a_repository_with_git_for_windows(tmp_path, monkeypatch):
    for name in ("AUTHOR", "COMMITTER"):  # the first commit is the person's own, and GitHub's Windows has nobody
        monkeypatch.setenv(f"GIT_{name}_NAME", "A")
        monkeypatch.setenv(f"GIT_{name}_EMAIL", "a@example.com")
    done = ml("demo", "--git", cwd=tmp_path)
    assert done.returncode == 0, done.stderr
    log = subprocess.run(["git", "-C", str(tmp_path / "demo"), "log", "--format=%s"], capture_output=True, text=True,
                         encoding="utf-8")
    assert log.returncode == 0 and len(log.stdout.splitlines()) == 1, log.stderr
    status = subprocess.run(["git", "-C", str(tmp_path / "demo"), "status", "--porcelain"], capture_output=True,
                            text=True, encoding="utf-8")
    assert status.stdout == ""  # everything ml demo wrote is in the first commit, data/ ignored


@pytest.mark.timed
def test_ctrl_break_stops_ml_dev_within_2_seconds(tmp_path, free_port):
    assert ml("demo", cwd=tmp_path).returncode == 0
    process = subprocess.Popen([sys.executable, "-m", "metric_layer", "dev", "--port", str(free_port)],
                               cwd=tmp_path / "demo", stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                               encoding="utf-8", errors="replace", env=oscompat.child_env(os.environ),
                               **oscompat.popen_kwargs())
    try:
        deadline = time.monotonic() + 120
        while True:
            assert process.poll() is None, process.communicate()
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{free_port}/api/health", timeout=1) as response:
                    assert json.load(response)["ok"] is True
                    break
            except OSError:
                assert time.monotonic() < deadline, "ml dev didn't start"
                time.sleep(0.1)
        began = time.monotonic()
        process.send_signal(signal.CTRL_BREAK_EVENT)
        process.wait(timeout=2)
        assert time.monotonic() - began < 2
        out, err = process.communicate(timeout=10)
        assert "Traceback" not in err, err
    finally:
        if process.poll() is None:
            oscompat.terminate_tree(process, grace=0)


def test_a_long_project_path_works_or_gives_the_docs_message(tmp_path):
    """Over 260 characters with ml's own files: with long paths on (GitHub's
    runners) everything works; with them off, ml says what docs/windows.md says."""
    # The project folder stays under 248 characters (a working folder Windows takes either way); the
    # files dbt writes inside it go past 260, as deep dbt packages do.
    pad = 240 - len(str(tmp_path)) - len("\\demo") - 2
    project = tmp_path / ("d" * 120) / ("e" * max(1, pad - 120)) / "demo"
    assert len(str(project)) < 248 and len(str(project / "pipeline" / "target" / "manifest.json")) > 260
    done = ml("demo", str(project), cwd=tmp_path)
    if oscompat.long_paths_enabled():
        assert done.returncode == 0, done.stderr
        built = ml("build", cwd=project)
        assert built.returncode == 0, built.stdout + built.stderr
        assert (project / "data" / "warehouse.duckdb").is_file()
    else:
        message = oscompat.path_too_long(OSError(0, "too long", str(project), 206))
        assert done.returncode != 0 and message.split(":")[0] in done.stderr
    sentence = oscompat.path_too_long(OSError(0, "too long", str(project), 206))
    assert sentence is not None and sentence.split(": ")[0] in DOC.read_text(encoding="utf-8")


def test_replace_says_which_file_another_program_holds(tmp_path, monkeypatch):
    """A file open without delete sharing (as Notepad or Excel open one) can't be
    replaced: after about 3 s ml names it, with the sentence of D19.4."""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "data").mkdir()
    new, live = tmp_path / "data" / ".new", tmp_path / "data" / "warehouse.duckdb"
    new.write_text("new", encoding="utf-8")
    live.write_text("old", encoding="utf-8")
    with open(live, encoding="utf-8"):  # Python's open() shares reading and writing, not deleting
        began = time.monotonic()
        with pytest.raises(oscompat.FileInUseError) as raised:
            oscompat.replace(new, live)
        assert 2.5 < time.monotonic() - began < 10
    assert str(raised.value).startswith("Windows wouldn't replace data/warehouse.duckdb: another program has it open")
    assert str(raised.value).split(". Close it")[0].replace("Windows wouldn't replace data/warehouse.duckdb: ", "") \
        in DOC.read_text(encoding="utf-8")
    oscompat.replace(new, live)  # closed now: it works
    assert live.read_text(encoding="utf-8") == "new"


def test_a_read_only_file_is_replaced_as_on_posix(tmp_path):
    """FILE_RENAME_FLAG_IGNORE_READONLY_ATTRIBUTE: a read-only dashboard (as some checkouts leave
    them) is replaced at once, not refused for 3 s and blamed on another program."""
    new, live = tmp_path / "new", tmp_path / "growth.yml"
    new.write_text("new", encoding="utf-8")
    live.write_text("old", encoding="utf-8")
    os.chmod(live, 0o444)  # FILE_ATTRIBUTE_READONLY
    began = time.monotonic()
    oscompat.replace(new, live)
    assert time.monotonic() - began < 1 and live.read_text(encoding="utf-8") == "new"


def test_the_posix_rename_replaces_files_and_moves_folders(tmp_path):
    (tmp_path / "a").write_text("a", encoding="utf-8")
    (tmp_path / "b").write_text("b", encoding="utf-8")
    assert oscompat._rename_posix_semantics(str(tmp_path / "a"), str(tmp_path / "b")) == 0
    assert (tmp_path / "b").read_text(encoding="utf-8") == "a" and not (tmp_path / "a").exists()
    (tmp_path / "react").mkdir()
    (tmp_path / "react" / "x.js").write_text("x", encoding="utf-8")
    assert oscompat._rename_posix_semantics(str(tmp_path / "react"), str(tmp_path / "react.previous")) == 0
    assert (tmp_path / "react.previous" / "x.js").is_file()
    assert oscompat._rename_posix_semantics(str(tmp_path / "missing"), str(tmp_path / "b")) == 2  # FILE_NOT_FOUND
    deep = tmp_path / ("x" * 100) / ("y" * 100)
    deep.mkdir(parents=True)
    (deep / "new").write_text("long", encoding="utf-8")
    assert oscompat._rename_posix_semantics(str(deep / "new"), str(deep / ("z" * 60))) == 0


def test_this_computers_zone_comes_from_the_registry(monkeypatch):
    import tzlocal

    monkeypatch.delenv("TZ", raising=False)
    assert oscompat.local_zone() == tzlocal.get_localzone_name()  # Etc/UTC on GitHub's runners


def test_messages_and_bundles_use_forward_slashes(project_copy, tmp_path):
    """Rule 17: a bundle made on Windows names its files with /, and messages
    name files with /, as on macOS and Linux."""
    folder = tmp_path / "bundle"
    done = ml("bundle", str(folder), cwd=project_copy.root)
    assert done.returncode == 0, done.stderr
    info = json.loads((folder / "bundle.json").read_text(encoding="utf-8"))
    names = list(info["files"])
    assert names and all("\\" not in name for name in names)
    assert any("/" in name for name in names)
    growth = project_copy.root / "dashboards" / "growth.yml"
    growth.write_text(growth.read_text(encoding="utf-8") + "\n  broken: [\n", encoding="utf-8")
    built = ml("build", cwd=project_copy.root)  # its check step names the file and the line
    assert built.returncode == 1 and "dashboards/growth.yml, line" in built.stderr, built.stdout + built.stderr
    assert "dashboards\\growth.yml" not in built.stdout + built.stderr
