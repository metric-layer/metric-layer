"""Parts of a project that live in other git repositories (contract Part 11, D21).

A part (pipeline, predictions, dashboards, ingestion or queries) is a folder, or a
mapping in ml.yml: {git, branch | tag | rev, path}. `ml sync` pins each such part
to a commit in ml.lock and fetches that commit into data/parts/<part>/<sha>/;
every command then reads the part from there (resolve, which project.py calls for
each mapping). ML_PART_<PART> uses a local folder instead, to work on both
repositories at once.

Imports no engine code and reads no file at import (2.0 rule 12): the cloud imports
parse_parts and github_repo in its sync path.
"""

from __future__ import annotations

import argparse
import contextvars
import json
import os
import posixpath
import re
import shutil
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Literal, Mapping

from .files import FileError, ProjectError, UsageError

if TYPE_CHECKING:
    from .project import Project

PARTS = ("pipeline", "predictions", "dashboards", "ingestion", "queries")
LOCK_FILE = "ml.lock"
LOCK_HEADER = "# Written by ml sync. Commit it: builds use exactly these commits."
LOCK_KEYS = ("git", "branch", "tag", "rev", "path", "sha", "synced_at")
MARKER = ".ml-part.json"  # in each fetched commit's folder (N30)
MAX_BYTES = 200 * 1024 * 1024  # a part's files at one commit: the cloud's source limit (3.6.9)
KEEP = 3  # commits kept for each part under data/parts/<part>/
COUNTED = 50  # commits of history fetched to say "3 new commits"
# What builds write into a pipeline: a local checkout's .gitignore should list them.
GENERATED = ("models/predictions/", "models/ingestion/", "models/plans/", "macros/ml/")
NEEDS_GIT = "{command} needs git. Install it from https://git-scm.com and run this again."
SIGN_IN = "git uses your own sign-in (a credential helper or an SSH key)."
REDO_LOCK = "ml.lock isn't as ml sync writes it. Run ml sync and commit ml.lock."
LINK = "{repo} has a symbolic link at {path}. The cloud can't build links; replace it with the file."
SUBMODULE = "{repo} has a submodule at {path}. The cloud can't build submodules; put its files in the repository."
SHA = re.compile(r"[0-9a-f]{40}")
# git's settings for repositories that aren't the project's (D21.6): https and ssh
# only, no hook, no link, no submodule, nothing in the background.
SAFE_GIT = (
    "protocol.allow=never", "protocol.https.allow=always", "protocol.ssh.allow=always",
    "core.symlinks=false", "submodule.recurse=false", "fetch.recurseSubmodules=false",
    "core.fsmonitor=false", "core.autocrlf=false", "advice.detachedHead=false",
    "gc.auto=0", "maintenance.auto=false", "init.templateDir=", "core.longpaths=true",
)
# What makes git act on another repository than the one ml names: a git hook (pre-commit,
# post-checkout, …) running ml has these pointing at the user's own repository. Never passed on;
# GIT_CONFIG_* are settings, not a repository, and stay.
REPO_VARIABLES = frozenset({
    "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_OBJECT_DIRECTORY", "GIT_DIR", "GIT_WORK_TREE", "GIT_IMPLICIT_WORK_TREE",
    "GIT_GRAFT_FILE", "GIT_INDEX_FILE", "GIT_NO_REPLACE_OBJECTS", "GIT_REPLACE_REF_BASE", "GIT_PREFIX",
    "GIT_SHALLOW_FILE", "GIT_COMMON_DIR", "GIT_NAMESPACE", "GIT_QUARANTINE_PATH", "GIT_CEILING_DIRECTORIES",
    "GIT_DISCOVERY_ACROSS_FILESYSTEM",
})
# A part's .gitattributes can name filter drivers from the user's git settings (git-lfs and others), which
# would run programs in the fetched folder: info/attributes outranks it, and files come out as committed.
NO_FILTERS = "* -filter -ident -text -working-tree-encoding\n"
TIMESTAMP = re.compile(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d:\d\d(?:\.\d+)?(?:[+-]\d\d:\d\d|Z)?")
SKIPPED = frozenset({".git", "target", "dbt_packages", "dbt_modules", "logs", "node_modules"})


@dataclass(frozen=True)
class PartSpec:
    """A part's mapping in ml.yml."""

    part: str
    git: str
    ref_kind: Literal["branch", "tag", "rev"]
    ref: str
    path: str  # POSIX; "" = the repository's root
    line: int


@dataclass(frozen=True)
class LockedPart:
    """A part's entry in ml.lock."""

    part: str
    git: str
    ref_kind: str
    ref: str
    path: str
    sha: str
    synced_at: str


@dataclass(frozen=True)
class ResolvedPart:
    part: str
    folder: Path  # what Project.pipeline (and so on) points at
    repo: str  # "acme/analytics-dbt", or host/path off GitHub
    sha: str | None  # None for a local ML_PART_<PART> folder
    local: Path | None


@dataclass(frozen=True)
class SyncResult:
    part: str
    sha: str | None
    changed: bool
    message: str


# While `ml sync` reads the project, parts resolve to nothing and a broken ml.lock
# is no error: ml sync is what makes them right.
_SYNCING: contextvars.ContextVar[bool] = contextvars.ContextVar("ml_parts_syncing", default=False)
_REPOS: dict[str, str] = {}  # a fetched commit -> its repository, for display_name()
_ANNOUNCED: set[tuple[str, str, str]] = set()


class _Refused(Exception):
    """A part ml won't use: its sentence."""


class _GitFailed(Exception):
    def __init__(self, stderr: str):
        super().__init__(stderr)
        self.stderr = stderr


# ---- ml.yml and ml.lock (pure: the cloud calls these) ---------------------------------------


def parse_parts(ml_yml_text: str, lock_text: str | None) -> tuple[dict[str, PartSpec], dict[str, LockedPart]]:
    """The parts ml.yml keeps in other repositories, checked with their lines (D21.2),
    and the commits ml.lock pins (D21.3). Reads only those mappings and runs nothing:
    the cloud parses a commit's ml.yml and ml.lock with it. Raises FileError."""
    from .files import line_of, load_yaml
    from .project import CONFIG_FILE, _part_spec

    config = load_yaml(ml_yml_text, CONFIG_FILE)
    specs: dict[str, PartSpec] = {}
    if isinstance(config, dict):
        for key in PARTS:
            if isinstance(config.get(key), dict):
                specs[key] = _part_spec(key, config[key], line_of(config, key))
        for key, kind in (("formats", "file"), ("catalog", "file"), ("plans", "folder")):
            if isinstance(config.get(key), dict):
                raise FileError(CONFIG_FILE, line_of(config, key),
                                f"{key} is a {kind} in this repository. Parts in other repositories can be "
                                "pipeline, predictions, dashboards, ingestion or queries.")
    locked: dict[str, LockedPart] = {}
    if lock_text is not None:
        try:
            locked = _read_lock(lock_text)[0]
        except FileError:
            if not _SYNCING.get():
                raise
    return specs, locked


def _read_lock(text: str) -> tuple[dict[str, LockedPart], dict[str, int]]:
    """ml.lock's entries and the line of each."""
    from .files import check_keys, items, line_of, load_yaml

    try:
        data = load_yaml(text, LOCK_FILE)
    except FileError as error:  # a merge's conflict markers, most often: ml sync writes it again
        raise FileError(LOCK_FILE, error.line, REDO_LOCK) from None
    if data is None:
        return {}, {}
    if not isinstance(data, dict):
        raise FileError(LOCK_FILE, 1, REDO_LOCK)

    def refuse(mapping: dict, key: str | None = None) -> None:
        raise FileError(LOCK_FILE, line_of(mapping, key), REDO_LOCK)

    check_keys(data, ("version", "parts"), lambda key, _: refuse(data, key))
    if data.get("version", 1) != 1:
        raise FileError(LOCK_FILE, line_of(data, "version"),
                        f"ml.lock has version {data.get('version')}; this ml reads version 1. "
                        "Update ml, or run ml sync to write it again.")
    entries = data.get("parts")
    if entries is None:
        return {}, {}
    if not isinstance(entries, dict):
        refuse(data, "parts")
    locked: dict[str, LockedPart] = {}
    lines: dict[str, int] = {}
    for name, entry in items(entries):
        line = line_of(entries, name)
        if name not in PARTS or not isinstance(entry, dict):
            raise FileError(LOCK_FILE, line, REDO_LOCK)
        check_keys(entry, LOCK_KEYS, lambda key, _: refuse(entry, key))
        refs = [key for key in ("branch", "tag", "rev") if entry.get(key) is not None]
        git, sha, path = entry.get("git"), entry.get("sha"), entry.get("path") or ""
        if len(refs) != 1 or not isinstance(git, str) or not isinstance(sha, str) or not SHA.fullmatch(sha) \
                or not isinstance(path, str) or isinstance(entry[refs[0]], (dict, list, bool)):
            raise FileError(LOCK_FILE, line, REDO_LOCK)
        synced = entry.get("synced_at")
        if synced is not None and not isinstance(synced, datetime):
            refuse(entry, "synced_at")
        synced_at = synced.isoformat() if isinstance(synced, datetime) else ""
        locked[name] = LockedPart(part=name, git=git, ref_kind=refs[0], ref=str(entry[refs[0]]),
                                  path=path.strip("/"), sha=sha, synced_at=synced_at)
        lines[name] = line
    return locked, lines


def github_repo(url: str) -> str | None:
    """"acme/analytics-dbt" for a GitHub address (https, ssh or git@), else None."""
    match = re.fullmatch(r"(?:https://(?:[^@/]+@)?(?i:github\.com)/|ssh://(?:[^@/]+@)?(?i:github\.com)(?::\d+)?/"
                         r"|[A-Za-z0-9_][A-Za-z0-9._~-]*@(?i:github\.com):)"
                         r"([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+?)(?:\.git)?/?", url or "")
    return match.group(1) if match else None


def repo_name(url: str) -> str:
    """How ml names a part's repository: owner/name on GitHub, else host/path."""
    found = github_repo(url)
    if found:
        return found
    match = re.fullmatch(r"(?:https|ssh)://(?:[^@/]+@)?([^/:@]+)(?::\d+)?/(.+?)(?:\.git)?/?", url) \
        or re.fullmatch(r"[^@/]+@([^:/]+):(.+?)(?:\.git)?/?", url)
    return f"{match.group(1)}/{match.group(2)}" if match else url


def stale(specs: dict[str, PartSpec], locked: dict[str, LockedPart]) -> list[str]:
    """The parts ml sync would change in ml.lock: named in ml.yml but not pinned,
    pinned for another address, ref or path, or pinned but no longer a part."""
    return [part for part in PARTS
            if (part in specs) != (part in locked) or (part in specs and _mismatch(specs[part], locked[part]))]


def _mismatch(spec: PartSpec, locked: LockedPart) -> str | None:
    """How ml.yml and ml.lock disagree about a part, or None."""
    if spec.git != locked.git:
        return f"ml.yml says git {spec.git}, ml.lock was synced for git {locked.git}"
    if (spec.ref_kind, spec.ref) != (locked.ref_kind, locked.ref):
        return f"ml.yml says {spec.ref_kind} {spec.ref}, ml.lock was synced for {locked.ref_kind} {locked.ref}"
    if spec.ref_kind == "rev" and locked.sha != spec.ref:
        return f"ml.yml says rev {spec.ref[:7]}, ml.lock pins {locked.sha[:7]}"
    if spec.path != locked.path:
        return f"ml.yml says {_path_words(spec.path)}, ml.lock was synced for {_path_words(locked.path)}"
    return None


def _path_words(path: str) -> str:
    return f"path {path}" if path else "the repository's root"


def _ref_label(spec: PartSpec | LockedPart) -> str:
    return f"{repo_name(spec.git)}@{spec.ref[:7] if spec.ref_kind == 'rev' else spec.ref}"


# ---- where a part is on this computer -----------------------------------------------------


def resolve(root: Path, spec: PartSpec, locked: LockedPart | None, env: Mapping[str, str], fetch: bool) -> ResolvedPart:
    """Where a part's files are on this computer (project.py calls it for each
    mapping): ML_PART_<PART>'s folder, else the locked commit under data/parts/,
    fetched first when `fetch` (the commands that build or run the project's code)
    and ML_PARTS_OFFLINE isn't set. Raises ProjectError with what to do."""
    root = Path(root)
    repo = repo_name(spec.git)
    if _SYNCING.get():  # ml sync reads ml.yml: it needs no part to be in place
        return ResolvedPart(part=spec.part, folder=root / "data" / "parts" / spec.part, repo=repo,
                            sha=locked.sha if locked else None, local=None)
    value = (env.get(f"ML_PART_{spec.part.upper()}") or "").strip()
    if value:
        folder = local_override(spec.part, root, env)
        _check_local(spec, folder, value)
        _announce(root, spec, folder, value)
        return ResolvedPart(part=spec.part, folder=folder, repo=repo, sha=None, local=folder)
    if locked is None:
        if not (root / LOCK_FILE).is_file():
            raise ProjectError(f"{spec.part} comes from another repository, but there's no ml.lock. "
                               "Run ml sync and commit ml.lock.")
        raise ProjectError(f"ml.lock is out of date for {spec.part}: ml.yml names it, but ml.lock doesn't pin it yet. "
                           "Run ml sync and commit ml.lock.")
    why = _mismatch(spec, locked)
    if why:
        raise ProjectError(f"ml.lock is out of date for {spec.part}: {why}. Run ml sync and commit ml.lock.")
    checkout = _checkout(root, spec.part, locked.sha)
    if not (checkout / MARKER).is_file():
        offline = _offline(env)
        if not fetch or offline:
            then = "ML_PARTS_OFFLINE is set, so ml doesn't fetch it." if offline else "Run ml sync."
            raise ProjectError(f"{spec.part} comes from {repo} at {locked.sha[:7]}, which isn't fetched yet. {then}")
        _note(f"  · Fetching {spec.part} from {repo} at {locked.sha[:7]}")
        try:
            with _Git("ml") as git:
                _fetch(root, spec, locked.sha, None, git)
        except _Refused as refused:
            raise ProjectError(str(refused)) from None
        except _GitFailed as failed:
            raise ProjectError(f"{spec.part} couldn't be fetched: git couldn't read {spec.git}: "
                               f"{_reason(failed.stderr, repo)}") from None
        except OSError as error:
            raise ProjectError(f"{spec.part} couldn't be fetched: {_unwritable(spec.part, error)}") from None
    try:
        _check_folder(checkout, spec, repo, locked.sha)
    except _Refused as refused:
        raise ProjectError(str(refused)) from None
    _REPOS[locked.sha] = repo
    return ResolvedPart(part=spec.part, folder=_part_folder(checkout, spec.path), repo=repo, sha=locked.sha, local=None)


def local_override(part: str, root: Path | None = None, env: Mapping[str, str] | None = None) -> Path | None:
    """The ML_PART_<PART> folder (D21.4), or None: where a writer writes a part's
    files, never into data/parts/ (12.5.3). A relative folder is from the project's
    root when `root` is given, else from the current folder."""
    env = os.environ if env is None else env
    value = (env.get(f"ML_PART_{part.upper()}") or "").strip()
    if not value:
        return None
    folder = Path(value).expanduser()
    if not folder.is_absolute():
        folder = Path(root if root is not None else Path.cwd()) / folder
    return folder.resolve()


def _check_local(spec: PartSpec, folder: Path, value: str) -> None:
    variable = f"ML_PART_{spec.part.upper()}"
    if not folder.is_dir():
        raise ProjectError(f"{variable} is {value}, which isn't a folder.")
    if spec.part == "pipeline" and not (folder / "dbt_project.yml").is_file():
        raise ProjectError(f"{variable} is {value}, which has no dbt_project.yml. Point it at the folder that holds it.")


def _note(text: str) -> None:
    """A line for people on stderr (stdout may carry ml mcp's protocol or JSON); none without a console."""
    try:
        print(text, file=sys.stderr)
    except (AttributeError, OSError, ValueError):
        pass


def _announce(root: Path, spec: PartSpec, folder: Path, value: str) -> None:
    """Every command says a part comes from a local folder (on stderr: ml mcp and
    --format json keep stdout to themselves); the first time, which generated
    folders to keep out of that repository."""
    key = (str(root), spec.part, str(folder))
    if key in _ANNOUNCED:
        return
    first = not _ANNOUNCED
    _ANNOUNCED.add(key)
    _note(f"{chr(10) if first else ''}  · {spec.part} from {value} (ML_PART_{spec.part.upper()}), not ml.lock")
    if spec.part == "pipeline" and _first_time(root, spec.part, folder):
        _note(f"  · Add {', '.join(GENERATED[:-1])} and {GENERATED[-1]} to its .gitignore.")


def _first_time(root: Path, part: str, folder: Path) -> bool:
    """Whether this project hasn't used this local folder for `part` before (a note in data/)."""
    note = root / "data" / "parts" / part / "local.json"
    try:
        if note.is_file() and json.loads(note.read_text(encoding="utf-8")).get("folder") == str(folder):
            return False
        note.parent.mkdir(parents=True, exist_ok=True)
        note.write_text(json.dumps({"folder": str(folder)}) + "\n", encoding="utf-8")
    except (OSError, ValueError, AttributeError):
        pass
    return True


def _offline(env: Mapping[str, str]) -> bool:
    return (env.get("ML_PARTS_OFFLINE") or "").strip().lower() in ("1", "true", "yes", "on")


def _checkout(root: Path, part: str, sha: str) -> Path:
    return Path(root) / "data" / "parts" / part / sha


def _clean(path: str) -> str:
    """A part's path as a folder of its repository: ./dbt, dbt/. and dbt// are dbt; "." is the root, ""."""
    cleaned = posixpath.normpath(path) if path else "."
    return "" if cleaned == "." else cleaned


def _part_folder(checkout: Path, path: str) -> Path:
    path = _clean(path)
    return checkout / path if path else checkout


def _check_folder(checkout: Path, spec: PartSpec | LockedPart, repo: str, sha: str) -> None:
    """A fetched commit holds the part: its folder, named exactly (with dbt_project.yml
    for a pipeline), and no link or submodule in it or at it."""
    marker = _marker(checkout)
    path = _clean(spec.path)
    for kind, sentence in (("links", LINK), ("submodules", SUBMODULE)):
        for name in marker.get(kind) or []:
            if isinstance(name, str) and (not path or name == path or name.startswith(f"{path}/")):
                raise _Refused(sentence.format(repo=repo, path=name))
    folder = _part_folder(checkout, path)
    if not folder.is_dir() or not _exact(checkout, path):
        raise _Refused(f"{repo} has no folder {path} at {sha[:7]}. Check path in ml.yml; names are case-sensitive.")
    if spec.part == "pipeline" and not (folder / "dbt_project.yml").is_file():
        raise _Refused(f"{repo} has no dbt_project.yml in {path or 'its root'} at {sha[:7]}. "
                       "pipeline's path is the folder that holds dbt_project.yml.")


def _exact(root: Path, path: str) -> bool:
    """Whether each folder of `path` is in `root` with exactly that name: a disk that
    ignores case finds DBT for dbt, which the cloud's won't."""
    current = root
    for segment in path.split("/") if path else []:
        try:
            if segment not in os.listdir(current):
                return False
        except OSError:
            return False
        current = current / segment
    return True


def _marker(checkout: Path) -> dict:
    try:
        found = json.loads((checkout / MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


# ---- git, run safely (D21.6) --------------------------------------------------------------


class _Git:
    """git for repositories that aren't the project's: by its full path (never one in
    the current folder), with SAFE_GIT, hooks pointed at an empty folder, and the
    child's working folder there too, never inside a fetched commit."""

    def __init__(self, command: str = "ml sync"):
        program = _which("git")
        if program is None:
            raise ProjectError(NEEDS_GIT.format(command=command))
        self.program = program
        self.empty = Path(tempfile.mkdtemp(prefix="ml-git-"))

    def __enter__(self) -> "_Git":
        return self

    def __exit__(self, *exc: object) -> None:
        _remove(self.empty)

    def run(self, *args: str, timeout: float = 1800) -> str:
        from . import oscompat

        command = [str(self.program)]
        for setting in (*SAFE_GIT, f"core.hooksPath={self.empty}"):
            command += ["-c", setting]
        command += list(args)
        # GIT_LFS_SKIP_SMUDGE: git-lfs never fetches for a part (its .lfsconfig could name any server), and
        # the cloud's copy of a commit has LFS's pointer files too.
        env = {key: value for key, value in os.environ.items() if key.upper() not in REPO_VARIABLES}
        env = oscompat.child_env({**env, "GIT_OPTIONAL_LOCKS": "0", "GIT_LFS_SKIP_SMUDGE": "1"})
        try:
            done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                                  env=env, timeout=timeout, cwd=self.empty)
        except subprocess.TimeoutExpired:
            raise _GitFailed("timed out") from None
        except OSError as error:
            raise _GitFailed(str(error)) from None
        if done.returncode != 0:
            raise _GitFailed(done.stderr)
        return done.stdout


def _which(name: str) -> Path | None:
    """`name` on PATH, by absolute folders only: never the current folder, which
    Windows would search first."""
    from .oscompat import WINDOWS

    names = [f"{name}.exe"] if WINDOWS else [name]  # never a .cmd or .bat: cmd.exe would read ^ and & in arguments
    for entry in (os.environ.get("PATH") or "").split(os.pathsep):
        folder = entry.strip().strip('"')
        if not folder or not os.path.isabs(folder):
            continue
        for candidate in names:
            path = os.path.join(folder, candidate)
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return Path(path)
    return None


def _reason(stderr: str, repo: str) -> str:
    """git's failure, in a few words."""
    text = stderr or ""
    lowered = text.lower()
    if any(sign in lowered for sign in ("authentication failed", "could not read username", "could not read password",
                                         "permission denied (publickey", "terminal prompts disabled",
                                         "returned error: 403", "invalid username or password")):
        return f"sign-in failed. {SIGN_IN}"
    if any(sign in lowered for sign in ("repository not found", "does not appear to be a git repository",
                                         "returned error: 404", "not found")):
        return f"{repo} isn't there, or your sign-in can't see it."
    if any(sign in lowered for sign in ("could not resolve host", "connection refused", "timed out",
                                         "network is unreachable", "failed to connect")):
        return "the server can't be reached. Check your connection and run this again."
    if any(sign in lowered for sign in ("not our ref", "unadvertised object", "couldn't find remote ref",
                                         "no such remote ref")):
        return "that commit isn't in it."
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    last = lines[-1] if lines else "git failed."
    for prefix in ("fatal: ", "error: "):
        if last.startswith(prefix):
            last = last[len(prefix):]
    return last[:200]


def _remote_sha(git: _Git, spec: PartSpec) -> str:
    """The commit a part's ref names now: a branch's head, a tag's peeled commit, the rev as written."""
    if spec.ref_kind == "rev":
        return spec.ref
    repo = repo_name(spec.git)
    if spec.ref_kind == "branch":
        wanted = [f"refs/heads/{spec.ref}"]
    else:
        wanted = [f"refs/tags/{spec.ref}^{{}}", f"refs/tags/{spec.ref}"]  # an annotated tag, peeled, first
    out = git.run("ls-remote", "--", spec.git, *wanted, timeout=300)
    found = {}
    for line in out.splitlines():
        sha, _, ref = line.partition("\t")
        found[ref.strip()] = sha.strip().lower()
    for ref in wanted:
        if SHA.fullmatch(found.get(ref, "")):
            return found[ref]
    raise _Refused(f"{repo} has no {spec.ref_kind} {spec.ref}.")


def _fetch(root: Path, spec: PartSpec, sha: str, old: str | None, git: _Git) -> int | None:
    """Fetches exactly one commit into data/parts/<part>/<sha>/ (D21.4): into a new
    folder, refusing links, submodules and parts over 200 MB, then .git dropped,
    .ml-part.json written, and the folder renamed into place. Keeps the three newest
    commits. Returns how many commits are new since `old`, when it can tell."""
    from . import oscompat

    repo = repo_name(spec.git)
    parent = Path(root) / "data" / "parts" / spec.part
    parent.mkdir(parents=True, exist_ok=True)
    temp = Path(tempfile.mkdtemp(prefix=".fetch-", dir=parent))
    try:
        git.run("init", "-q", str(temp))
        here = f"--git-dir={temp / '.git'}"  # never GIT_DIR or a folder git finds on its own
        git.run(here, "fetch", "-q", "--no-tags", "--depth=1", "--", spec.git, sha)
        listing = git.run(here, "ls-tree", "-r", "-l", "-z", "--full-tree", "FETCH_HEAD", timeout=600)
        links, submodules, size = _tree(listing)
        if size > MAX_BYTES:
            raise _Refused(f"{repo} is {_megabytes(size)} at {sha[:7]}. A part can be at most "
                           f"{_megabytes(MAX_BYTES)}, the cloud's limit for a repository's files.")
        (temp / ".git" / "info").mkdir(parents=True, exist_ok=True)
        (temp / ".git" / "info" / "attributes").write_text(NO_FILTERS, encoding="utf-8")
        git.run(here, f"--work-tree={temp}", "checkout", "-q", "--detach", "FETCH_HEAD")
        _remove(temp / ".git")
        marker = {"git": spec.git, "sha": sha, "path": spec.path, "fetched_at": _now(), "links": links,
                  "submodules": submodules}
        (temp / MARKER).write_text(json.dumps(marker, indent=2) + "\n", encoding="utf-8")
        _check_folder(temp, spec, repo, sha)
        target = parent / sha
        try:
            oscompat.replace(temp, target)
        except OSError:
            if not (target / MARKER).is_file():
                raise
            _remove(temp)  # another ml fetched it meanwhile
        _prune(parent, sha)
    except BaseException:
        _remove(temp)
        raise
    return _count(git, spec.git, old, sha, parent) if old and old != sha else None


def _unwritable(part: str, error: OSError) -> str:
    return f"data/parts/{part} couldn't be written ({error.strerror or error})."


def _tree(listing: str) -> tuple[list[str], list[str], int]:
    """git ls-tree -r -l -z: the links, the submodules and the files' total size."""
    links: list[str] = []
    submodules: list[str] = []
    size = 0
    for entry in listing.split("\0"):
        meta, _, name = entry.partition("\t")
        fields = meta.split()
        if len(fields) != 4 or not name:
            continue
        mode, _, _, length = fields
        if mode == "120000":
            links.append(name)
        elif mode == "160000":
            submodules.append(name)
        if length.isdigit():
            size += int(length)
    return links, submodules, size


def _count(git: _Git, url: str, old: str, new: str, parent: Path) -> int | None:
    """How many commits `new` has that `old` hasn't, for "(3 new commits)", when `old`
    is among `new`'s last COUNTED commits: commits only (no files), fetched after the
    part's own checks, into a folder of their own. None when it can't tell."""
    temp = Path(tempfile.mkdtemp(prefix=".count-", dir=parent))
    try:
        git.run("init", "-q", "--bare", str(temp))
        here = f"--git-dir={temp}"
        for key, value in (("core.repositoryformatversion", "1"), ("extensions.partialClone", "origin"),
                           ("remote.origin.url", url), ("remote.origin.promisor", "true"),
                           ("remote.origin.partialclonefilter", "tree:0")):
            git.run(here, "config", key, value, timeout=60)
        git.run(here, "fetch", "-q", "--no-tags", f"--depth={COUNTED + 1}", "--filter=tree:0", "origin", new, timeout=300)
        if old not in git.run(here, "rev-list", f"--max-count={COUNTED + 1}", new, timeout=60).split():
            return None
        return int(git.run(here, "rev-list", "--count", f"{old}..{new}", timeout=60).strip())
    except (_GitFailed, ValueError, OSError):
        return None
    finally:
        _remove(temp)


def _megabytes(size: int) -> str:
    megabytes = size / (1024 * 1024)
    return f"{megabytes:,.1f} MB" if megabytes < 10 else f"{megabytes:,.0f} MB"


def _prune(parent: Path, current: str) -> None:
    """Keeps the KEEP newest commits of a part (`current` always), and clears what a
    stopped fetch left."""
    found = []
    for folder in parent.iterdir():
        if folder.is_dir() and SHA.fullmatch(folder.name):
            found.append((str(_marker(folder).get("fetched_at") or ""), _modified(folder / MARKER), folder.name, folder))
        elif folder.name.startswith((".fetch-", ".count-")) and time.time() - _modified(folder) > 24 * 3600:
            _remove(folder)
    others = [folder for *_, folder in sorted(found, reverse=True) if folder.name != current]
    for folder in others[KEEP - 1:]:
        _remove(folder)


def _modified(path: Path) -> float:
    try:
        return path.stat().st_mtime
    except OSError:
        return 0.0


def _remove(path: Path) -> None:
    """Deletes a file or folder, read-only files too (git's objects on Windows)."""
    path = Path(path)

    def again(function: Callable, name: str, *_: object) -> None:
        try:
            os.chmod(name, 0o700)
            function(name)
        except OSError:
            pass

    if path.is_dir() and not path.is_symlink():
        if sys.version_info >= (3, 12):
            shutil.rmtree(path, onexc=again)
        else:
            shutil.rmtree(path, onerror=again)
    elif path.exists() or path.is_symlink():
        try:
            path.unlink()
        except OSError:
            pass


def _now() -> str:
    """As build.json writes times: 2026-12-18T19:40:12+00:00."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


# ---- ml sync -------------------------------------------------------------------------------


def sync(project: Project, parts: list[str] | None = None, check: bool = False, say=print) -> list[SyncResult]:
    """`ml sync [PART ...] [--check]`: pins each part (or each named one) to the commit
    its ref names now, fetches it, and writes ml.lock by copy and swap. With
    `check`, fetches nothing and raises ProjectError when ml.lock is behind."""
    root = Path(project.root)
    specs = parse_parts(_read_text(root / "ml.yml"), None)[0]
    lock_text = _read_text(root / LOCK_FILE) if (root / LOCK_FILE).is_file() else None
    try:
        locked, _ = _read_lock(lock_text) if lock_text is not None else ({}, {})
        unreadable = None
    except FileError as error:
        if check:
            raise
        locked, unreadable = {}, error
    names = _named(specs, parts)
    if not specs and not locked:
        say("\n  ml.yml has no parts in other repositories, so there's nothing to sync.\n")
        return []
    if check:
        return _check_lock(specs, locked, names, parts is None, lock_text is not None, say)
    if unreadable is not None and parts:
        raise ProjectError(f"ml.lock couldn't be read (line {unreadable.line}). Run ml sync without naming parts, "
                           "to write it again.")
    if not specs:  # every part is back in this repository: ml.lock pins nothing
        _write_lock(root, _lock_text({}))
        say("\n  ml.yml has no parts in other repositories now.\n\n"
            "  ml.lock updated. Commit it so the cloud builds the same commits.\n")
        return []
    if _offline(os.environ):
        raise ProjectError("ML_PARTS_OFFLINE is set, so ml sync fetches nothing. Unset it to sync.")
    with _Git("ml sync") as git:
        count = len(names)
        say(f"\n  Syncing {count} part{'s' * (count != 1)}\n")
        if unreadable is not None:
            say(f"  · ml.lock couldn't be read (line {unreadable.line}), so ml sync writes it again.")
        width = max((len(_ref_label(specs[name])) for name in names), default=0) + 3
        entries = {name: entry for name, entry in locked.items() if parts is not None or name in specs}
        results, failed = [], False
        for name in names:
            result = _sync_part(root, specs[name], locked.get(name), git, width)
            results.append(result)
            if result.sha is None:
                failed = True
                say(f"  ✗ {name:<13}{result.message}")
                continue
            say(f"  ✓ {name:<13}{result.message}")
            entries[name] = _entry(specs[name], result.sha, locked.get(name))
    if failed:
        raise ProjectError("ml.lock wasn't changed.")
    text = _lock_text(entries)
    if text != lock_text:
        _write_lock(root, text)
        say("\n  ml.lock updated. Commit it so the cloud builds the same commits.\n")
    else:
        say("\n  ml.lock is up to date.\n")
    return results


def _sync_part(root: Path, spec: PartSpec, old: LockedPart | None, git: _Git, width: int) -> SyncResult:
    """One part's line: fetched and checked, or why not (sha None)."""
    repo = repo_name(spec.git)
    label = _ref_label(spec).ljust(width)
    try:
        sha = _remote_sha(git, spec)
        checkout = _checkout(root, spec.part, sha)
        count = None
        if not (checkout / MARKER).is_file():
            count = _fetch(root, spec, sha, old.sha if old else None, git)
        else:
            _check_folder(checkout, spec, repo, sha)
            _prune(checkout.parent, sha)
    except _Refused as refused:
        return SyncResult(spec.part, None, False, str(refused))
    except _GitFailed as failed:
        return SyncResult(spec.part, None, False, f"git couldn't read {spec.git}: {_reason(failed.stderr, repo)}")
    except OSError as error:
        return SyncResult(spec.part, None, False, _unwritable(spec.part, error))
    _REPOS[sha] = repo
    moved = old is not None and old.sha != sha
    changed = old is None or moved or _mismatch(spec, old) is not None
    if moved:
        news = f" ({count} new commit{'s' * (count != 1)})" if count is not None else ""
        words = f"{old.sha[:7]} → {sha[:7]}{news}"
    elif old is not None and not changed:
        words = f"{sha[:7]} (unchanged)"
    else:
        words = sha[:7]
    return SyncResult(spec.part, sha, changed, f"{label}{words}")


def _entry(spec: PartSpec, sha: str, old: LockedPart | None) -> LockedPart:
    same = old is not None and old.sha == sha and _mismatch(spec, old) is None and old.synced_at
    return LockedPart(part=spec.part, git=spec.git, ref_kind=spec.ref_kind, ref=spec.ref, path=spec.path, sha=sha,
                      synced_at=old.synced_at if same else _now())


def _check_lock(specs: dict[str, PartSpec], locked: dict[str, LockedPart], names: list[str], every: bool,
                has_lock: bool, say) -> list[SyncResult]:
    """`ml sync --check` (D21.4): fetches nothing; names each part whose lock is stale
    or whose branch or tag moved."""
    lines: list[str] = []
    behind = unreachable = False
    results: list[SyncResult] = []
    git: _Git | None = None
    try:
        for name in names:
            spec, old = specs[name], locked.get(name)
            if old is None:
                why = "ml.yml names it, but ml.lock doesn't pin it yet" if has_lock else \
                    "ml.yml names it, but there's no ml.lock"
            else:
                why = _mismatch(spec, old)
            if why is None and spec.ref_kind != "rev":
                try:
                    git = git or _Git("ml sync")
                    sha = _remote_sha(git, spec)
                    if sha != old.sha:
                        kind = "branch" if spec.ref_kind == "branch" else "tag"
                        why = f"{_ref_label(spec)} moved: ml.lock has {old.sha[:7]}, the {kind} is at {sha[:7]}"
                except _Refused as refused:
                    why = str(refused)
                except _GitFailed as failed:
                    unreachable = True
                    lines.append(f"  ✗ {name:<13}git couldn't read {spec.git}: {_reason(failed.stderr, repo_name(spec.git))}")
                    results.append(SyncResult(name, None, False, lines[-1].strip()))
                    continue
            if why is not None:
                behind = True
                lines.append(f"  ✗ {name:<13}{why}")
            results.append(SyncResult(name, old.sha if old else None, why is not None, why or "up to date"))
        if every:
            for name in PARTS:
                if name in locked and name not in specs:
                    behind = True
                    lines.append(f"  ✗ {name:<13}ml.lock pins it, but ml.yml doesn't name it as a part")
                    results.append(SyncResult(name, locked[name].sha, True, "not a part"))
    finally:
        if git is not None:
            git.__exit__()
    if lines:
        say("\n" + "\n".join(lines))
    if behind:
        raise ProjectError("ml.lock is out of date. Run ml sync and commit ml.lock.")
    if unreachable:
        raise ProjectError("ml.lock couldn't be checked against every part's repository.")
    count = len(names)
    say(f"\n  ✓ ml.lock is up to date ({count} part{'s' * (count != 1)}).\n")
    return results


def _named(specs: dict[str, PartSpec], parts: list[str] | None) -> list[str]:
    if not parts:
        return [part for part in PARTS if part in specs]
    for name in parts:
        if name not in PARTS:
            raise UsageError(f"{name} isn't a part. Parts are pipeline, predictions, dashboards, ingestion and queries.")
        if name not in specs:
            raise UsageError(f"{name} isn't in another repository in ml.yml, so there's nothing to sync for it.")
    return [part for part in PARTS if part in parts]


def _lock_text(entries: Mapping[str, LockedPart]) -> str:
    lines = [LOCK_HEADER, "version: 1", "parts:" if entries else "parts: {}"]
    for name in PARTS:
        entry = entries.get(name)
        if entry is None:
            continue
        lines += [f"  {name}:", f"    git: {_scalar(entry.git)}", f"    {entry.ref_kind}: {_scalar(entry.ref)}"]
        if entry.path:
            lines.append(f"    path: {_scalar(entry.path)}")
        synced_at = entry.synced_at if TIMESTAMP.fullmatch(entry.synced_at or "") else _now()
        lines += [f"    sha: {_scalar(entry.sha)}", f"    synced_at: {synced_at}"]
    return "\n".join(lines) + "\n"


def _scalar(value: str) -> str:
    """A value as YAML reads it back: plain when it is plain text, else quoted."""
    import yaml

    if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_./@:+~-]*", value) and ": " not in value:
        try:
            if yaml.safe_load(value) == value:
                return value
        except yaml.YAMLError:
            pass
    return yaml.safe_dump(value, default_style='"', width=10**9, allow_unicode=True).rstrip("\n")


def _write_lock(root: Path, text: str) -> None:
    """Copy and swap: a new file next to ml.lock, then a rename."""
    from . import oscompat

    handle, temp = tempfile.mkstemp(prefix=".ml.lock.", suffix=".tmp", dir=root)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as out:
            out.write(text)
        os.chmod(temp, oscompat.new_file_mode())
        oscompat.replace(temp, root / LOCK_FILE)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise FileError(path.name, 1, f"{path.name} isn't UTF-8 text (byte {error.start}). Save it as UTF-8.") from None


def run(args: argparse.Namespace) -> None:
    """`ml sync [PART ...] [--check]`"""
    from .project import find_project

    token = _SYNCING.set(True)
    try:
        project = find_project()
    finally:
        _SYNCING.reset(token)
    sync(project, list(args.parts or []) or None, check=bool(args.check))


# ---- builds, messages and ml check ------------------------------------------------------------


def info(project: Project) -> list[dict]:
    """build.json's and bundle.json's "parts" (D21.5)."""
    if not project.parts:
        return []
    specs = _specs(project.root)
    found = []
    for name in PARTS:
        part, spec = project.parts.get(name), specs.get(name)
        if part is None or spec is None:
            continue
        found.append({"part": name, "repo": part.repo, "git": spec.git, "ref": {spec.ref_kind: spec.ref},
                      "path": _clean(spec.path), "sha": part.sha, "local": part.local is not None})
    return found


def repo_file(project: Project, part: str, path: Path) -> str:
    """A file of a part as its repository names it, with "/" (D21.5): build.json's
    and bundle.json's dashboards[].file when dashboards is a part."""
    resolved = project.parts[part]
    inside = Path(path).relative_to(resolved.folder).as_posix()
    prefix = _path_in_repo(project, part)
    return f"{prefix}/{inside}" if prefix else inside


def _path_in_repo(project: Project, part: str) -> str:
    """Where a part's folder is in its repository: from the commit's folder under
    data/parts/, else ml.yml's path."""
    resolved = project.parts[part]
    if resolved.sha is not None:
        try:
            prefix = resolved.folder.relative_to(_checkout(project.root, part, resolved.sha)).as_posix()
            return "" if prefix == "." else prefix
        except ValueError:
            pass
    spec = _specs(project.root).get(part)
    return _clean(spec.path) if spec else ""


def display(path: Path, project: Project) -> str:
    """A path for messages, with "/" (rule 17). A file in a fetched part is named by
    its repository, acme/analytics-dbt:dbt/models/fct_orders.sql, never by its folder
    under data/parts/ (D21.5)."""
    path = Path(path)
    for name, part in (project.parts or {}).items():
        if part.sha is None:
            continue
        checkout = _checkout(project.root, name, part.sha)
        try:
            inside = path.absolute().relative_to(checkout.absolute())
        except ValueError:
            continue
        return f"{part.repo}:{inside.as_posix()}"
    try:
        return path.absolute().relative_to(Path(project.root).absolute()).as_posix()
    except ValueError:
        return Path(os.path.relpath(path.absolute(), Path(project.root).absolute())).as_posix()


_IN_PARTS = re.compile(r"(?:^|.*/)data/parts/(?:pipeline|predictions|dashboards|ingestion|queries)/([0-9a-f]{40})/(.+)$")


def display_name(file: str) -> str:
    """A file name as FileError shows it: one in a fetched part's folder under
    data/parts/ named by its repository (D21.5); any other as it is."""
    match = _IN_PARTS.match(str(file).replace("\\", "/"))
    if match and match.group(1) in _REPOS:
        return f"{_REPOS[match.group(1)]}:{match.group(2)}"
    return file


def check(project: Project) -> list[FileError]:
    """Problems with the project's parts, for ml check: ml.lock pins a part ml.yml no
    longer has; a fetched commit isn't what ml.lock says; a link in a local folder,
    which the cloud can't build."""
    root = Path(project.root)
    try:
        specs = parse_parts(_read_text(root / "ml.yml"), None)[0]
        lock = root / LOCK_FILE
        locked, lines = _read_lock(_read_text(lock)) if lock.is_file() else ({}, {})
    except FileError as error:
        return [error]
    problems = []
    for name in PARTS:
        if name in locked and name not in specs:
            problems.append(FileError(LOCK_FILE, lines[name], f"ml.lock pins {name}, but ml.yml doesn't name it as a "
                                                                f"part in another repository. Run ml sync and commit ml.lock."))
    for name, part in (project.parts or {}).items():
        spec = specs.get(name)
        if spec is None:
            continue
        if part.local is not None:
            for link in _links_in(part.local):
                inside = link.relative_to(part.local).as_posix()
                where = f"{_clean(spec.path)}/{inside}" if _clean(spec.path) else inside
                problems.append(FileError(display(link, project), 1, LINK.format(repo=part.repo, path=where)))
        elif part.sha is not None:
            checkout = _checkout(root, name, part.sha)
            marker = _marker(checkout)
            if marker.get("sha") != part.sha:
                problems.append(FileError(LOCK_FILE, lines.get(name, 1),
                                          f"data/parts/{name}/{part.sha[:7]} isn't the commit ml.lock pins. "
                                          "Delete it and run ml sync."))
                continue
            try:
                _check_folder(checkout, spec, part.repo, part.sha)
            except _Refused as refused:
                problems.append(FileError(LOCK_FILE, lines.get(name, 1), str(refused)))
    return problems


def _links_in(folder: Path) -> list[Path]:
    """The symbolic links in a local part's folder, outside what dbt and ml make."""
    found = []
    for current, dirs, files in os.walk(folder):
        here = Path(current)
        kept = []
        for name in sorted(dirs):
            if (here / name).is_symlink():
                found.append(here / name)
            elif name not in SKIPPED and not _generated(here / name, folder):
                kept.append(name)
        dirs[:] = kept
        found += [here / name for name in sorted(files) if (here / name).is_symlink()]
    return found


def _generated(path: Path, folder: Path) -> bool:
    inside = path.relative_to(folder).as_posix() + "/"
    return inside in GENERATED


def _specs(root: Path) -> dict[str, PartSpec]:
    try:
        return parse_parts(_read_text(Path(root) / "ml.yml"), None)[0]
    except (OSError, FileError):
        return {}
