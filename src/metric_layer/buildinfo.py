"""build.json: what a build made, written by every successful build and swapped in
after the warehouse and the metrics.

`ml dev` reads it for the build time, the held-out errors, the data range and
the sample banners; `ml bundle` copies it into bundle.json. The commit is
recorded at build time, so a bundle names the commit that was built, not whatever
is checked out later: from ML_GIT_REPO, ML_GIT_SHA and ML_GIT_BRANCH when the
cloud's runner sets them (a run has a tarball, not a checkout), otherwise from
git when the project is in a repository.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Mapping

from . import __version__, oscompat

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target

NO_GIT = {"repo": None, "sha": None, "branch": None, "dirty": None}


def now() -> str:
    """A timestamp as every file and payload writes it: 2026-12-18T19:40:12+00:00."""
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _git(root: Path, *args: str) -> str | None:
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    try:
        done = subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=10, env=oscompat.child_env(env))
    except (OSError, subprocess.SubprocessError):
        return None
    return done.stdout.strip() if done.returncode == 0 else None


def repo_name(url: str | None) -> str | None:
    """owner/name for a GitHub remote; any other remote without its credentials."""
    if not url:
        return None
    match = re.match(r"^(?:https?://(?:[^@/]+@)?github\.com/|git@github\.com:|ssh://git@github\.com/)([^/]+/[^/]+?)(?:\.git)?/?$", url)
    if match:
        return match.group(1)
    return re.sub(r"//[^@/]+@", "//", url)


def git_info(root: Path, env: Mapping[str, str] | None = None) -> dict:
    """{"repo", "sha", "branch", "dirty"}: from the runner's variables, else git,
    else nulls."""
    env = os.environ if env is None else env
    if any(env.get(key) for key in ("ML_GIT_REPO", "ML_GIT_SHA", "ML_GIT_BRANCH")):
        return {"repo": env.get("ML_GIT_REPO") or None, "sha": env.get("ML_GIT_SHA") or None,
                "branch": env.get("ML_GIT_BRANCH") or None, "dirty": False}
    if _git(root, "rev-parse", "--is-inside-work-tree") != "true":
        return dict(NO_GIT)
    branch = _git(root, "rev-parse", "--abbrev-ref", "HEAD")
    status = _git(root, "status", "--porcelain")
    return {
        "repo": repo_name(_git(root, "remote", "get-url", "origin")),
        "sha": _git(root, "rev-parse", "HEAD"),
        "branch": branch if branch and branch != "HEAD" else None,
        "dirty": bool(status) if status is not None else None,
    }


def relative(project: Project, path: Path) -> str:
    return Path(os.path.relpath(path, project.root)).as_posix()


def warehouse_info(target: Target) -> dict:
    if target.type == "duckdb":
        return {"type": "duckdb", "file": target.path.name}
    if target.type == "dbt_cloud":  # Part 12, NEW-1.6; the dialect is the sync's (sl_snapshot.json)
        settings = target.settings
        return {"type": "dbt_cloud", "host": settings.get("host"), "environment_id": settings.get("environment_id"),
                "dialect": None}
    settings = target.settings
    # target.schema: the schema the build wrote, with D22.7's user suffix when it applies
    # (settings["schema"] stays as ml.yml writes it), so a bundle names what its reader serves.
    return {"type": target.type, "account": settings.get("account"), "database": settings.get("database"),
            "schema": target.schema, "predictions_schema": target.predictions_schema}


def collect(
    project: Project,
    target: Target,
    *,
    today,
    timezone: str,
    metrics: list[dict],
    dashboards: list[dict],
    predictions: list[dict],
    data: dict | None,
    ingestion: list[dict],
    steps: list[dict],
    seconds: float,
    env: Mapping[str, str] | None = None,
    checked: dict[str, str] | None = None,
    parts: list[dict] | None = None,
    exports: list[dict] | None = None,
) -> dict:
    """build.json. `checked` holds formats.yml's and queries/*.sql's sha256 as the
    build saw them; ml bundle packs them only while they match. `parts` (D21.5) and
    `exports` (D30.3) are optional keys, written only when there are some."""
    env = os.environ if env is None else env
    info = {
        "ml_version": __version__,
        "built_at": now(),
        "project": project.name,
        "timezone": timezone,
        "today": today.isoformat(),
        "git": git_info(project.root, env),
        "environment": env.get("ML_ENVIRONMENT") or None,
        "paths": {"dashboards": None if "dashboards" in project.parts else relative(project, project.dashboards)},  # D21.5
        "target": {"name": target.name, "type": target.type, "label": target.label},
        "warehouse": warehouse_info(target),
        "metrics": metrics,
        "dashboards": dashboards,
        "predictions": predictions,
        "data": data,
        "ingestion": ingestion,
        "steps": steps,
        "seconds": round(seconds, 1),
        "checked": dict(checked or {}),
    }
    from . import calendar  # imported when called, like the modules tracks fill

    fiscal = calendar.recorded(project, today)
    if fiscal is not None:  # a fiscal calendar (Part 11, D11.10): bundles serve its periods
        info["calendar"] = fiscal
    if parts:
        info["parts"] = parts
        if any(part.get("local") for part in parts):  # ML_PART_<PART>: files git doesn't have (D21.4)
            info["git"]["dirty"] = True
    if exports:
        info["exports"] = exports
    return info


def write(path: Path, info: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(info, indent=2) + "\n", encoding="utf-8", newline="\n")


def read(path: Path) -> dict | None:
    try:
        info = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return info if isinstance(info, dict) else None
