"""PP-parts (contract Part 11, D21): parts of a project in other git repositories,
pinned in ml.lock by ml sync. Git runs only against git_part_repo's bare
repository (an https address mapped to it), never the network."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from metric_layer import parts
from metric_layer.files import FileError, ProjectError
from metric_layer.project import find_project, load_project
from metric_layer.scaffold import create_project

FIXTURES = Path(__file__).parent / "fixtures" / "parts"
REPO = "git.example.test/acme/analytics-dbt"  # how ml names git_part_repo's address (not GitHub)


def git(*args: str, cwd: Path) -> str:
    done = subprocess.run(["git", "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args], cwd=cwd,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", check=True)
    return done.stdout.strip()


def set_part(root: Path, key: str, *lines: str) -> None:
    """ml.yml's `key` as the mapping `lines` (one line: a folder), in place of what it was."""
    config = root / "ml.yml"
    kept, inside = [], False
    for line in config.read_text(encoding="utf-8").splitlines(keepends=True):
        if line.startswith(f"{key}:"):
            inside = True
            continue
        if inside and line[:1] in (" ", "\t"):
            continue
        inside = False
        kept.append(line)
    added = [f"{key}: {lines[0]}"] if len(lines) == 1 and ":" not in lines[0] else [f"{key}:", *(f"  {line}" for line in lines)]
    config.write_text("".join(kept) + "\n".join(added) + "\n", encoding="utf-8")


def part_project(tmp_path: Path, repo, ref: str = "branch: main", path: str | None = "dbt", key: str = "pipeline",
                 url: str | None = None) -> Path:
    """The template with `key` in git_part_repo's repository instead of a folder."""
    root = create_project(tmp_path / "metrics")
    if key == "pipeline":
        shutil.rmtree(root / "pipeline")
    set_part(root, key, f"git: {url or repo.url}", ref, *([f"path: {path}"] if path else []))
    return root


GITHUB_PART = ("git: https://github.com/acme/analytics-dbt.git", "branch: main", "path: dbt")


@pytest.fixture
def repo(git_part_repo, monkeypatch):
    for key, value in git_part_repo.env.items():
        monkeypatch.setenv(key, value)
    return git_part_repo


@pytest.fixture
def ml(monkeypatch, capsys):
    """ml(root, *argv) -> (exit code, stdout, stderr)."""
    from metric_layer.cli import main

    def run(root: Path, *argv: str):
        monkeypatch.chdir(root)
        capsys.readouterr()
        code = main(list(argv))
        out, err = capsys.readouterr()
        return code, out, err

    return run


def commit_entry(repo, mode: str, name: str, target: str = "") -> str:
    """Commits a link (120000) or a submodule (160000) as git stores it, so no
    file system needs to make one, and pushes main."""
    if mode == "120000":
        sha = subprocess.run(["git", "hash-object", "-w", "--stdin"], input=target, cwd=repo.work, capture_output=True,
                             text=True, encoding="utf-8", check=True).stdout.strip()
    else:
        sha = git("rev-parse", "HEAD", cwd=repo.work)
    git("update-index", "--add", "--cacheinfo", f"{mode},{sha},{name}", cwd=repo.work)
    git("commit", "-q", "-m", f"Add {name}", cwd=repo.work)
    git("push", "-q", str(repo.bare), "main", cwd=repo.work)
    return git("rev-parse", "HEAD", cwd=repo.work)


# ---- ml.yml and ml.lock, pure (the cloud calls parse_parts) --------------------------------------


def test_parse_parts_reads_the_contracts_example():
    specs, locked = parts.parse_parts((FIXTURES / "ml.yml").read_text(encoding="utf-8"),
                                      (FIXTURES / "ml.lock").read_text(encoding="utf-8"))
    assert specs == {"pipeline": parts.PartSpec("pipeline", "https://github.com/acme/analytics-dbt.git", "branch",
                                                "main", "dbt", 5)}
    assert locked == {"pipeline": parts.LockedPart("pipeline", "https://github.com/acme/analytics-dbt.git", "branch",
                                                   "main", "dbt", "9f8e7d6c5b4a39281706f5e4d3c2b1a098f7e6d5",
                                                   "2026-12-19T10:02:11+00:00")}
    assert parts.stale(specs, locked) == []
    assert parts._lock_text(locked) == (FIXTURES / "ml.lock").read_text(encoding="utf-8")  # as ml sync writes it


MISTAKES = [
    ("pipeline:\n  git: https://github.com/acme/x.git\n", 2,
     "A part in another repository needs one of branch, tag or rev. Add branch: main."),
    ("pipeline:\n  git: ext::sh -c touch% /tmp/x\n  branch: main\n", 3,
     "git must be an https or ssh address, like https://github.com/acme/analytics-dbt.git."),
    ("pipeline:\n  git: file:///srv/dbt.git\n  branch: main\n", 3,
     "git must be an https or ssh address, like https://github.com/acme/analytics-dbt.git."),
    ("pipeline:\n  git: -uhttps://github.com/acme/x.git\n  branch: main\n", 3,
     "git must be an https or ssh address, like https://github.com/acme/analytics-dbt.git."),
    ("pipeline:\n  git: https://ada:token@github.com/acme/x.git\n  branch: main\n", 3,
     "Don't put credentials in a git address. git uses your own sign-in (a credential helper or an SSH key)."),
    ("pipeline:\n  git: https://github.com/acme/x.git\n  rev: 1a2b3c4\n", 4,
     "rev must be a full 40-character commit, like 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b."),
    ("formats:\n  git: https://github.com/acme/x.git\n  branch: main\n", 2,
     "formats is a file in this repository. Parts in other repositories can be pipeline, predictions, dashboards, "
     "ingestion or queries."),
]


@pytest.mark.parametrize("text, line, message", MISTAKES)
def test_parse_parts_checks_each_mapping_with_its_line(text, line, message):
    with pytest.raises(FileError) as refused:
        parts.parse_parts("name: p\n" + text, None)
    assert (refused.value.file, refused.value.line, refused.value.message) == ("ml.yml", line, message)


LOCK = (FIXTURES / "ml.lock").read_text(encoding="utf-8")


@pytest.mark.parametrize("text, line", [
    ("<<<<<<< HEAD\n" + LOCK, 3),
    (LOCK.replace("    sha: 9f8e7d6c5b4a39281706f5e4d3c2b1a098f7e6d5\n", "    sha: 9f8e7d6\n"), 4),
    (LOCK.replace("    branch: main\n", "    branch: main\n    tag: v1\n"), 4),
    (LOCK.replace("  pipeline:", "  models:"), 4),
    (LOCK.replace("    path: dbt\n", "    path: dbt\n    paths: x\n"), 8),
    (LOCK + "extra: 1\n", 10),
])
def test_a_lock_ml_sync_didnt_write_is_refused_with_its_line(text, line):
    with pytest.raises(FileError) as refused:
        parts.parse_parts("name: p\n", text)
    assert (refused.value.file, refused.value.line, refused.value.message) == (
        "ml.lock", line, "ml.lock isn't as ml sync writes it. Run ml sync and commit ml.lock.")
    with pytest.raises(FileError, match="ml.lock has version 2; this ml reads version 1"):
        parts.parse_parts("name: p\n", LOCK.replace("version: 1", "version: 2"))


def test_repository_names():
    for url in ("https://github.com/acme/analytics-dbt.git", "https://github.com/acme/analytics-dbt",
                "ssh://git@github.com/acme/analytics-dbt.git", "git@github.com:acme/analytics-dbt.git",
                "https://GitHub.com/acme/analytics-dbt.git"):
        assert parts.github_repo(url) == "acme/analytics-dbt", url
    for url in ("https://gitlab.com/acme/dbt.git", "git@gitlab.com:acme/dbt.git", "https://github.com.evil/acme/x.git"):
        assert parts.github_repo(url) is None, url
    assert parts.repo_name("https://gitlab.com/acme/dbt.git") == "gitlab.com/acme/dbt"
    assert parts.repo_name("ssh://git@git.acme.test:2222/data/dbt.git") == "git.acme.test/data/dbt"
    assert parts.repo_name("git@gitlab.com:acme/dbt.git") == "gitlab.com/acme/dbt"


def test_stale_names_each_part_ml_sync_would_change():
    spec = parts.PartSpec("pipeline", "https://github.com/acme/x.git", "branch", "main", "dbt", 2)
    pinned = parts.LockedPart("pipeline", spec.git, "branch", "main", "dbt", "a" * 40, "")
    assert parts.stale({"pipeline": spec}, {"pipeline": pinned}) == []
    assert parts.stale({"pipeline": spec}, {}) == ["pipeline"]
    assert parts.stale({}, {"pipeline": pinned}) == ["pipeline"]
    for changed in ({"ref": "develop"}, {"ref_kind": "tag"}, {"path": ""}, {"git": "https://github.com/acme/y.git"}):
        assert parts.stale({"pipeline": spec}, {"pipeline": parts.LockedPart(**{**pinned.__dict__, **changed})}) == [
            "pipeline"], changed


def test_parse_parts_loads_no_engine():
    """The cloud parses ml.yml and ml.lock on its request paths (2.0 rule 12)."""
    code = ("import sys\nfrom pathlib import Path\nfrom metric_layer import parts\n"
            f"folder = Path({str(FIXTURES)!r})\n"
            "parts.parse_parts((folder / 'ml.yml').read_text(encoding='utf-8'), (folder / 'ml.lock').read_text(encoding='utf-8'))\n"
            "parts.github_repo('https://github.com/acme/x.git')\n"
            "print(sorted({m.split('.')[0] for m in sys.modules} & {'metricflow', 'duckdb', 'pandas', 'dbt'}))\n")
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", check=True)
    assert done.stdout.strip() == "[]"


# ---- how commands find a part ----------------------------------------------------------------


def test_each_lock_problem_says_what_to_do(tmp_path, monkeypatch):
    monkeypatch.delenv("ML_PART_PIPELINE", raising=False)
    root = create_project(tmp_path / "metrics")
    shutil.rmtree(root / "pipeline")
    set_part(root, "pipeline", *GITHUB_PART)
    with pytest.raises(ProjectError, match=r"^pipeline comes from another repository, but there's no ml\.lock\. "
                                           r"Run ml sync and commit ml\.lock\.$"):
        load_project(root)
    (root / "ml.lock").write_text(LOCK.replace("branch: main", "branch: develop"), encoding="utf-8")
    with pytest.raises(ProjectError, match=r"^ml\.lock is out of date for pipeline: ml\.yml says branch main, "
                                           r"ml\.lock was synced for branch develop\. Run ml sync and commit ml\.lock\.$"):
        load_project(root)
    (root / "ml.lock").write_text(LOCK, encoding="utf-8")
    not_fetched = r"^pipeline comes from acme/analytics-dbt at 9f8e7d6, which isn't fetched yet\. Run ml sync\.$"
    with pytest.raises(ProjectError, match=not_fetched):
        load_project(root)  # ml dev, ml query, ml mcp: never fetched
    monkeypatch.setenv("ML_PARTS_OFFLINE", "1")
    with pytest.raises(ProjectError, match=r"isn't fetched yet\. ML_PARTS_OFFLINE is set, so ml doesn't fetch it\.$"):
        load_project(root, fetch_parts=True)


def test_a_local_folder_for_a_part(tmp_path, monkeypatch, capsys):
    root = create_project(tmp_path / "metrics")
    local = tmp_path / "analytics-dbt" / "dbt"
    shutil.move(str(root / "pipeline"), str(local.parent.mkdir(parents=True) or local))
    set_part(root, "pipeline", *GITHUB_PART)
    monkeypatch.setenv("ML_PART_PIPELINE", "../analytics-dbt/dbt")
    capsys.readouterr()
    project = load_project(root)  # no ml.lock needed
    assert project.pipeline == local.resolve() and project.parts["pipeline"].local == local.resolve()
    assert capsys.readouterr().err.splitlines()[-2:] == [
        "  · pipeline from ../analytics-dbt/dbt (ML_PART_PIPELINE), not ml.lock",
        "  · Add models/predictions/, models/ingestion/, models/plans/ and macros/ml/ to its .gitignore."]
    load_project(root)
    assert capsys.readouterr().err == ""  # once per process
    parts._ANNOUNCED.clear()
    load_project(root)
    assert capsys.readouterr().err.strip() == "· pipeline from ../analytics-dbt/dbt (ML_PART_PIPELINE), not ml.lock"
    assert parts.info(project) == [{"part": "pipeline", "repo": "acme/analytics-dbt",
                                    "git": "https://github.com/acme/analytics-dbt.git", "ref": {"branch": "main"},
                                    "path": "dbt", "sha": None, "local": True}]
    assert parts.local_override("pipeline", root) == local.resolve()
    assert parts.local_override("dashboards", root) is None
    assert parts.display(local / "models" / "metrics.yml", project) == "../analytics-dbt/dbt/models/metrics.yml"
    monkeypatch.setenv("ML_PART_PIPELINE", "../nowhere")
    with pytest.raises(ProjectError, match=r"^ML_PART_PIPELINE is \.\./nowhere, which isn't a folder\.$"):
        load_project(root)
    monkeypatch.setenv("ML_PART_PIPELINE", "../analytics-dbt")
    with pytest.raises(ProjectError, match="which has no dbt_project.yml"):
        load_project(root)


def test_ml_check_finds_links_in_a_local_folder_and_leftover_lock_entries(tmp_path, monkeypatch):
    root = create_project(tmp_path / "metrics")
    local = tmp_path / "analytics-dbt" / "dbt"
    shutil.move(str(root / "pipeline"), str(local.parent.mkdir(parents=True) or local))
    set_part(root, "pipeline", *GITHUB_PART)
    (root / "ml.lock").write_text(LOCK + LOCK.split("parts:\n")[1].replace("  pipeline:", "  queries:"),
                                  encoding="utf-8")
    monkeypatch.setenv("ML_PART_PIPELINE", str(local))
    project = load_project(root)
    try:
        (local / "models" / "linked.sql").symlink_to(local / "models" / "fct_marketing.sql")
    except OSError:
        pytest.skip("this computer can't make links")
    problems = [(p.file, p.line, p.message) for p in parts.check(project)]
    assert problems == [
        ("ml.lock", 10, "ml.lock pins queries, but ml.yml doesn't name it as a part in another repository. "
                        "Run ml sync and commit ml.lock."),
        ("../analytics-dbt/dbt/models/linked.sql", 1,
         "acme/analytics-dbt has a symbolic link at dbt/models/linked.sql. The cloud can't build links; "
         "replace it with the file.")]


# ---- ml sync (git) -----------------------------------------------------------------------------


@pytest.mark.git
def test_ml_sync_pins_fetches_and_writes_ml_lock(repo, tmp_path, ml):
    root = part_project(tmp_path, repo)
    sha = repo.sha()
    code, out, err = ml(root, "sync")
    assert code == 0 and err == ""
    assert out == ("\n  Syncing 1 part\n\n"
                   f"  ✓ pipeline     {REPO}@main   {sha[:7]}\n\n"
                   "  ml.lock updated. Commit it so the cloud builds the same commits.\n\n")
    lock = (root / "ml.lock").read_text(encoding="utf-8")
    assert re.fullmatch(
        "# Written by ml sync. Commit it: builds use exactly these commits.\nversion: 1\nparts:\n  pipeline:\n"
        f"    git: {re.escape(repo.url)}\n    branch: main\n    path: dbt\n    sha: {sha}\n"
        r"    synced_at: \d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\+00:00\n", lock)
    checkout = root / "data" / "parts" / "pipeline" / sha
    assert (checkout / "dbt" / "dbt_project.yml").is_file() and not (checkout / ".git").exists()
    marker = json.loads((checkout / ".ml-part.json").read_text(encoding="utf-8"))
    assert (marker["git"], marker["sha"], marker["path"], marker["links"], marker["submodules"]) == (
        repo.url, sha, "dbt", [], [])
    project = find_project(root)
    assert project.pipeline == checkout / "dbt" and project.parts["pipeline"].sha == sha
    code, out, _ = ml(root, "sync")
    assert code == 0 and out == ("\n  Syncing 1 part\n\n"
                                 f"  ✓ pipeline     {REPO}@main   {sha[:7]} (unchanged)\n\n"
                                 "  ml.lock is up to date.\n\n")
    assert (root / "ml.lock").read_text(encoding="utf-8") == lock


@pytest.mark.git
def test_check_fails_when_the_branch_moves(repo, tmp_path, ml):
    root = part_project(tmp_path, repo)
    first = repo.sha()
    assert ml(root, "sync")[0] == 0
    assert ml(root, "sync", "--check")[1:] == ("\n  ✓ ml.lock is up to date (1 part).\n\n", "")
    moved = repo.commit({"dbt/README.md": "moved\n"})
    code, out, err = ml(root, "sync", "--check")
    assert code == 1
    assert out == f"\n  ✗ pipeline     {REPO}@main moved: ml.lock has {first[:7]}, the branch is at {moved[:7]}\n"
    assert err == "\n  ml.lock is out of date. Run ml sync and commit ml.lock.\n\n"
    assert not (root / "data" / "parts" / "pipeline" / moved).exists()  # --check fetches nothing
    code, out, _ = ml(root, "sync")
    assert code == 0 and f"  ✓ pipeline     {REPO}@main   {first[:7]} → {moved[:7]} (1 new commit)\n" in out
    assert ml(root, "sync", "--check")[0] == 0


@pytest.mark.git
def test_an_annotated_tag_is_peeled_and_a_rev_is_used_as_written(repo, tmp_path, ml):
    tagged = repo.sha()
    root = part_project(tmp_path, repo, ref="tag: v1.0.0")
    repo.commit({"dbt/README.md": "after the tag\n"})
    assert ml(root, "sync")[0] == 0
    assert f"    tag: v1.0.0\n    path: dbt\n    sha: {tagged}\n" in (root / "ml.lock").read_text(encoding="utf-8")
    assert ml(root, "sync", "--check")[0] == 0
    pinned = part_project(tmp_path / "rev", repo, ref=f"rev: {tagged}")
    code, out, _ = ml(pinned, "sync")
    assert code == 0 and f"{REPO}@{tagged[:7]}   {tagged[:7]}" in out


@pytest.mark.git
def test_links_and_submodules_in_the_part_are_refused(repo, tmp_path, ml):
    commit_entry(repo, "120000", "docs/latest", "v2")  # outside the part's folder: no matter
    root = part_project(tmp_path, repo)
    assert ml(root, "sync")[0] == 0
    linked = commit_entry(repo, "120000", "dbt/models/x.sql", "fct_marketing.sql")
    (root / "ml.lock").unlink()
    code, out, err = ml(root, "sync")
    assert code == 1 and err == "\n  ml.lock wasn't changed.\n\n" and not (root / "ml.lock").exists()
    assert f"  ✗ pipeline     {REPO} has a symbolic link at dbt/models/x.sql. The cloud can't build links; " \
           "replace it with the file.\n" in out
    assert not (root / "data" / "parts" / "pipeline" / linked).exists()
    git("rm", "-q", "--cached", "dbt/models/x.sql", cwd=repo.work)
    commit_entry(repo, "160000", "dbt/vendor")
    code, out, _ = ml(root, "sync")
    assert code == 1 and f"{REPO} has a submodule at dbt/vendor. The cloud can't build submodules; " \
                         "put its files in the repository." in out


@pytest.mark.git
def test_a_part_over_the_limit_is_refused(repo, tmp_path, ml, monkeypatch):
    root = part_project(tmp_path, repo)
    monkeypatch.setattr(parts, "MAX_BYTES", 1000)
    code, out, _ = ml(root, "sync")
    assert code == 1 and re.search(rf"  ✗ pipeline     {REPO} is [\d.]+ MB at {repo.sha()[:7]}\. A part can be at "
                                   r"most 0\.0 MB, the cloud's limit for a repository's files\.\n", out)


@pytest.mark.git
def test_the_part_must_be_in_the_commit(repo, tmp_path, ml):
    root = part_project(tmp_path, repo, path="nope")
    code, out, _ = ml(root, "sync")
    assert code == 1 and f"{REPO} has no folder nope at {repo.sha()[:7]}. Check path in ml.yml; names are " \
                         "case-sensitive." in out
    root = part_project(tmp_path / "root", repo, path=None)
    code, out, _ = ml(root, "sync")
    assert code == 1 and f"{REPO} has no dbt_project.yml in its root at {repo.sha()[:7]}. pipeline's path is the " \
                         "folder that holds dbt_project.yml." in out
    root = part_project(tmp_path / "branch", repo, ref="branch: nope")
    code, out, _ = ml(root, "sync")
    assert code == 1 and f"  ✗ pipeline     {REPO} has no branch nope.\n" in out


@pytest.mark.git
def test_git_failures_name_the_address(repo, tmp_path, ml, monkeypatch):
    missing = "https://git.example.test/acme/missing.git"
    monkeypatch.setenv("GIT_CONFIG_COUNT", "3")
    monkeypatch.setenv("GIT_CONFIG_KEY_2", f"url.{(tmp_path / 'missing.git').as_uri()}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_2", missing)
    root = part_project(tmp_path, repo, url=missing)
    code, out, err = ml(root, "sync")
    assert code == 1 and err == "\n  ml.lock wasn't changed.\n\n"
    assert out.endswith(f"  ✗ pipeline     git couldn't read {missing}: git.example.test/acme/missing isn't there, "
                        "or your sign-in can't see it.\n")


@pytest.mark.git
def test_a_folder_ml_cant_write_is_named(repo, tmp_path, ml):
    root = part_project(tmp_path, repo)
    folder = root / "data" / "parts" / "pipeline"
    folder.mkdir(parents=True)
    folder.chmod(0o555)
    try:
        if os.access(folder, os.W_OK):
            pytest.skip("this user can write to read-only folders")
        code, out, err = ml(root, "sync")
        assert code == 1 and err == "\n  ml.lock wasn't changed.\n\n"
        assert "  ✗ pipeline     data/parts/pipeline couldn't be written (Permission denied).\n" in out
    finally:
        folder.chmod(0o755)


@pytest.mark.git
def test_ml_sync_needs_git(repo, tmp_path, ml, monkeypatch):
    root = part_project(tmp_path, repo)
    monkeypatch.setenv("PATH", str(tmp_path / "no-git"))
    code, _, err = ml(root, "sync")
    assert code == 1 and err == "\n  ml sync needs git. Install it from https://git-scm.com and run this again.\n\n"


@pytest.mark.git
def test_three_commits_are_kept_for_each_part(repo, tmp_path, ml):
    root = part_project(tmp_path, repo)
    seen = [repo.sha()]
    assert ml(root, "sync")[0] == 0
    for turn in range(3):
        seen.append(repo.commit({"dbt/README.md": f"turn {turn}\n"}))
        assert ml(root, "sync")[0] == 0
    kept = {p.name for p in (root / "data" / "parts" / "pipeline").iterdir() if parts.SHA.fullmatch(p.name)}
    assert kept == set(seen[1:]) and seen[-1] in (root / "ml.lock").read_text(encoding="utf-8")


@pytest.mark.git
def test_named_parts_offline_and_a_lock_with_a_conflict(repo, tmp_path, ml, monkeypatch):
    root = part_project(tmp_path, repo)
    code, _, err = ml(root, "sync", "dashboards")
    assert code == 2 and "dashboards isn't in another repository in ml.yml" in err
    code, _, err = ml(root, "sync", "models")
    assert code == 2 and "models isn't a part." in err
    assert ml(root, "sync", "pipeline")[0] == 0
    lock = (root / "ml.lock").read_text(encoding="utf-8")
    (root / "ml.lock").write_text("<<<<<<< HEAD\n" + lock + "=======\n>>>>>>> main\n", encoding="utf-8")
    code, _, err = ml(root, "sync", "--check")
    assert code == 1 and "ml.lock, line 3" in err
    code, out, _ = ml(root, "sync")
    assert code == 0 and "  · ml.lock couldn't be read (line 3), so ml sync writes it again.\n" in out
    assert parts.parse_parts((root / "ml.yml").read_text(encoding="utf-8"),
                             (root / "ml.lock").read_text(encoding="utf-8"))[1]["pipeline"].sha == repo.sha()
    monkeypatch.setenv("ML_PARTS_OFFLINE", "1")
    code, _, err = ml(root, "sync")
    assert code == 1 and "ML_PARTS_OFFLINE is set, so ml sync fetches nothing." in err
    assert ml(root, "sync", "--check")[0] == 0


FAKE_GIT = """\
import json, os, sys
with open({calls!r}, "a", encoding="utf-8") as out:
    out.write(json.dumps({{"args": sys.argv[1:], "lfs": os.environ.get("GIT_LFS_SKIP_SMUDGE")}}) + "\\n")
sys.exit(1)
"""


@pytest.mark.git
@pytest.mark.skipif(sys.platform == "win32", reason="Windows' CreateProcess looks for git.exe, so a git.cmd stand-in "
                    "first on PATH is never run: the real git answers")
def test_commands_that_serve_never_run_git(repo, tmp_path, ml, monkeypatch):
    """ml mcp, ml dev and ml query read a fetched part, or say to run ml sync."""
    from metric_layer.mcp_server import find_for_mcp

    root = part_project(tmp_path, repo)
    assert ml(root, "sync")[0] == 0
    sha = repo.sha()  # before the fake git is first on PATH
    calls = tmp_path / "git-calls.jsonl"
    folder = tmp_path / "fake-git"
    folder.mkdir()
    script = folder / "git.py"
    script.write_text(FAKE_GIT.format(calls=str(calls)), encoding="utf-8", newline="\n")
    if sys.platform == "win32":
        (folder / "git.cmd").write_text(f'@"{sys.executable}" "{script}" %*\r\n', encoding="utf-8", newline="")
    else:
        (folder / "git").write_text(f"#!{sys.executable}\n" + script.read_text(encoding="utf-8"), encoding="utf-8",
                                    newline="\n")
        (folder / "git").chmod(0o755)
    monkeypatch.setenv("PATH", str(folder) + os.pathsep + os.environ.get("PATH", ""))
    monkeypatch.chdir(root)
    assert find_for_mcp().parts["pipeline"].sha == sha
    shutil.rmtree(root / "data" / "parts")
    with pytest.raises(ProjectError, match="which isn't fetched yet. Run ml sync."):
        find_for_mcp()
    assert not calls.exists()
    with pytest.raises(ProjectError, match="pipeline couldn't be fetched: git couldn't read"):
        find_project(root, fetch_parts=True)  # ml build fetches, with the git on PATH, safely (D21.6)
    first = json.loads(calls.read_text(encoding="utf-8").splitlines()[0])
    args = first["args"]
    settings = [args[i + 1] for i, arg in enumerate(args) if arg == "-c"]
    assert "init" in args and {"protocol.allow=never", "protocol.https.allow=always", "protocol.ssh.allow=always",
                               "core.symlinks=false", "submodule.recurse=false"} <= set(settings)
    assert any(setting.startswith("core.hooksPath=") for setting in settings)
    assert first["lfs"] == "1"  # git-lfs never fetches for a part


@pytest.mark.git
def test_a_file_in_a_part_is_named_by_its_repository(repo, tmp_path, ml):
    root = part_project(tmp_path, repo)
    assert ml(root, "sync")[0] == 0
    project = find_project(root)
    sha = repo.sha()
    file = project.pipeline / "models" / "metrics.yml"
    assert parts.display(file, project) == f"{REPO}:dbt/models/metrics.yml"
    assert parts.display(root / "dashboards" / "growth.yml", project) == "dashboards/growth.yml"
    assert parts.display_name(f"data/parts/pipeline/{sha}/dbt/models/x.sql") == f"{REPO}:dbt/models/x.sql"
    assert parts.display_name(str(root / "data" / "parts" / "pipeline" / sha / "dbt" / "x.sql")) == f"{REPO}:dbt/x.sql"
    assert parts.display_name(f"data/parts/pipeline/{'0' * 40}/dbt/x.sql") == f"data/parts/pipeline/{'0' * 40}/dbt/x.sql"
    assert parts.display_name("pipeline/models/x.sql") == "pipeline/models/x.sql"
    assert parts.check(project) == []


@pytest.mark.git
def test_a_dashboards_part(repo, tmp_path, ml):
    growth = (Path(__file__).parent / "fixtures" / "marketing_project" / "dashboards" / "growth.yml").read_text(encoding="utf-8")
    repo.commit({"boards/growth.yml": growth})
    root = part_project(tmp_path, repo, path="boards", key="dashboards")
    shutil.rmtree(root / "dashboards")
    assert ml(root, "sync")[0] == 0
    project = find_project(root)
    assert project.dashboards == root / "data" / "parts" / "dashboards" / repo.sha() / "boards"
    assert parts.repo_file(project, "dashboards", project.dashboards / "growth.yml") == "boards/growth.yml"
    assert [entry["part"] for entry in parts.info(project)] == ["dashboards"]


@pytest.mark.git
def test_a_project_whose_pipeline_lives_in_another_repository(repo, tmp_path, ml, ml_today):
    """D21.13: it builds (fetching the locked commit), serves, and ml sync --check
    fails once the part moves."""
    root = part_project(tmp_path, repo)
    assert ml(root, "sync")[0] == 0
    shutil.rmtree(root / "data" / "parts")  # a fresh clone: ml build fetches what ml.lock pins
    code, out, err = ml(root, "build")
    assert code == 0, out + err
    assert f"· Fetching pipeline from {REPO} at {repo.sha()[:7]}" in err
    built = json.loads((root / "data" / "build.json").read_text(encoding="utf-8"))
    assert built["parts"] == [{"part": "pipeline", "repo": REPO, "git": repo.url, "ref": {"branch": "main"},
                               "path": "dbt", "sha": repo.sha(), "local": False}]
    code, out, _ = ml(root, "query", "gross_adds", "--last", "7")
    assert code == 0 and "gross_adds" in out.lower().replace(" ", "_")
    from starlette.testclient import TestClient

    from metric_layer.devserver.app import create_app
    from metric_layer.workspace import Workspace

    project = find_project(root)
    with TestClient(create_app(Workspace.for_project(project), project=project, port=4000),
                    base_url="http://127.0.0.1:4000") as client:  # ml dev serves it
        served = [d["name"] for d in client.get("/api/dashboards").json()["dashboards"]]
        assert served == sorted(path.stem for path in project.dashboards.glob("*.yml")) and "growth" in served
        assert client.get("/api/dashboards/growth").status_code == 200
    assert parts.check(project) == []
    repo.commit({"dbt/README.md": "moved\n"})
    assert ml(root, "sync", "--check")[0] == 1


# ---- the review's findings -------------------------------------------------------------------


@pytest.mark.git
def test_a_git_hooks_variables_never_reach_another_repository(repo, tmp_path, ml, monkeypatch):
    """A pre-commit or post-checkout hook that runs ml has GIT_DIR and GIT_INDEX_FILE
    pointing at the user's own repository: fetching a part never touches it."""
    own = tmp_path / "own"
    git("init", "-q", "-b", "main", str(own), cwd=tmp_path)
    git("-c", "user.name=A", "-c", "user.email=a@b.c", "commit", "-q", "--allow-empty", "-m", "mine", cwd=own)
    before = git("rev-parse", "HEAD", cwd=own), git("symbolic-ref", "HEAD", cwd=own)
    root = part_project(tmp_path, repo)
    monkeypatch.setenv("GIT_DIR", str(own / ".git"))
    monkeypatch.setenv("GIT_INDEX_FILE", str(own / ".git" / "index"))
    monkeypatch.setenv("GIT_WORK_TREE", str(own))
    assert ml(root, "sync")[0] == 0
    for name in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE"):
        monkeypatch.delenv(name)
    assert (git("rev-parse", "HEAD", cwd=own), git("symbolic-ref", "HEAD", cwd=own)) == before
    assert git("status", "--porcelain", cwd=own) == ""
    assert (root / "data" / "parts" / "pipeline" / repo.sha() / "dbt" / "dbt_project.yml").is_file()


@pytest.mark.git
@pytest.mark.skipif(sys.platform == "win32", reason="a filter command is written for a POSIX shell")
def test_a_parts_gitattributes_runs_no_filter(repo, tmp_path, ml, monkeypatch):
    ran = tmp_path / "filter-ran"
    script = tmp_path / "smudge.py"
    script.write_text(f"import sys\nopen({str(ran)!r}, 'a').write('ran\\n')\nsys.stdout.write(sys.stdin.read())\n",
                      encoding="utf-8")
    monkeypatch.setenv("GIT_CONFIG_COUNT", "4")  # the user's own settings name a filter driver
    monkeypatch.setenv("GIT_CONFIG_KEY_2", "filter.record.smudge")
    monkeypatch.setenv("GIT_CONFIG_VALUE_2", f"'{sys.executable}' '{script}'")
    monkeypatch.setenv("GIT_CONFIG_KEY_3", "filter.record.required")
    monkeypatch.setenv("GIT_CONFIG_VALUE_3", "true")
    repo.commit({".gitattributes": "*.sql filter=record\n"})
    root = part_project(tmp_path, repo)
    assert ml(root, "sync")[0] == 0
    assert not ran.exists()


@pytest.mark.git
@pytest.mark.parametrize("path", ["./dbt", "dbt/.", "dbt//"])
def test_a_path_written_another_way_is_the_same_folder(repo, tmp_path, ml, path):
    commit_entry(repo, "120000", "dbt/models/x.sql", "fct_marketing.sql")
    root = part_project(tmp_path, repo, path=path)
    code, out, _ = ml(root, "sync")
    assert code == 1 and f"{REPO} has a symbolic link at dbt/models/x.sql." in out


@pytest.mark.git
def test_a_folder_named_in_another_case_or_a_submodule_at_the_path(repo, tmp_path, ml):
    root = part_project(tmp_path, repo, path="DBT")
    code, out, _ = ml(root, "sync")
    assert code == 1 and f"{REPO} has no folder DBT at {repo.sha()[:7]}." in out
    commit_entry(repo, "160000", "boards")
    root = part_project(tmp_path / "boards", repo, path="boards", key="dashboards")
    code, out, _ = ml(root, "sync")
    assert code == 1 and f"{REPO} has a submodule at boards." in out


@pytest.mark.git
def test_a_rev_pins_its_own_commit(repo, tmp_path, ml):
    first = repo.sha()
    moved = repo.commit({"dbt/models/evil.sql": "select 1\n"})
    root = part_project(tmp_path, repo, ref=f"rev: {first}")
    assert ml(root, "sync")[0] == 0
    lock = root / "ml.lock"
    lock.write_text(lock.read_text(encoding="utf-8").replace(f"sha: {first}", f"sha: {moved}"), encoding="utf-8")
    with pytest.raises(ProjectError, match=rf"ml\.lock is out of date for pipeline: ml\.yml says rev {first[:7]}, "
                                           rf"ml\.lock pins {moved[:7]}\."):
        load_project(root)
    code, out, _ = ml(root, "sync", "--check")
    assert code == 1 and f"ml.yml says rev {first[:7]}, ml.lock pins {moved[:7]}" in out
    assert parts.stale(*parts.parse_parts((root / "ml.yml").read_text(encoding="utf-8"),
                                          lock.read_text(encoding="utf-8"))) == ["pipeline"]


def test_synced_at_is_a_time():
    edited = LOCK.replace("synced_at: 2026-12-19T10:02:11+00:00", 'synced_at: "Dec 19: after review"')
    with pytest.raises(FileError) as refused:
        parts.parse_parts("name: p\n", edited)
    assert (refused.value.line, refused.value.message) == (9, parts.REDO_LOCK)


def test_odd_values_come_back_from_ml_lock_as_written():
    for value in ("boards 📊", "é", "x: y", "1.0", "on", "a\x85b", "main", "feature/x", "-x", "#x"):
        entry = parts.LockedPart("dashboards", "https://github.com/acme/x.git", "branch", value, value, "a" * 40,
                                 "2026-12-19T10:02:11+00:00")
        assert parts._read_lock(parts._lock_text({"dashboards": entry}))[0]["dashboards"] == entry, value


@pytest.mark.git
def test_a_named_sync_never_drops_the_other_pins(repo, tmp_path, ml):
    root = part_project(tmp_path, repo)
    assert ml(root, "sync")[0] == 0
    conflicted = "<<<<<<< HEAD\n" + (root / "ml.lock").read_text(encoding="utf-8") + "=======\n>>>>>>> main\n"
    (root / "ml.lock").write_text(conflicted, encoding="utf-8")
    code, _, err = ml(root, "sync", "pipeline")
    assert code == 1 and "ml.lock couldn't be read (line 3). Run ml sync without naming parts, to write it again." in err
    assert (root / "ml.lock").read_text(encoding="utf-8") == conflicted


@pytest.mark.git
def test_another_address_for_the_same_commit(repo, tmp_path, ml, monkeypatch):
    root = part_project(tmp_path, repo)
    assert ml(root, "sync")[0] == 0
    other = "https://git.example.test/acme/analytics-dbt"  # no .git: the same repository
    monkeypatch.setenv("GIT_CONFIG_COUNT", "3")
    monkeypatch.setenv("GIT_CONFIG_KEY_2", f"url.{repo.bare.as_uri()}.insteadOf")
    monkeypatch.setenv("GIT_CONFIG_VALUE_2", other)
    set_part(root, "pipeline", f"git: {other}", "branch: main", "path: dbt")
    code, out, err = ml(root, "sync")
    assert code == 0, out + err
    assert parts.check(find_project(root)) == []


@pytest.mark.git
def test_ml_lock_gets_a_new_files_mode_and_no_parts_need_no_git(repo, tmp_path, ml, monkeypatch):
    from metric_layer import oscompat

    root = part_project(tmp_path, repo)
    assert ml(root, "sync")[0] == 0
    if sys.platform != "win32":
        assert (root / "ml.lock").stat().st_mode & 0o777 == oscompat.new_file_mode()
    set_part(root, "pipeline", "./pipeline")  # back in this repository
    config = root / "ml.yml"
    shutil.copytree(repo.work / "dbt", root / "pipeline")
    monkeypatch.setenv("PATH", str(tmp_path / "no-git"))
    code, out, err = ml(root, "sync")
    assert code == 0 and "ml.yml has no parts in other repositories now." in out, out + err
    assert parts.parse_parts(config.read_text(encoding="utf-8"), (root / "ml.lock").read_text(encoding="utf-8")) == ({}, {})
