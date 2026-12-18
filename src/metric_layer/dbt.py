"""Runs dbt for a project, in a separate process.

A separate process gives up its DuckDB lock when it exits. It is also always the
dbt installed alongside ml, never another dbt that happens to be on PATH (such as
Fusion), because the metrics format and the adapter versions must match.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path

from .project import Project, ProjectError


class DbtError(ProjectError):
    pass


def dbt_executable() -> Path:
    path = Path(sys.executable).parent / "dbt"
    if not path.exists():
        raise DbtError(f"dbt isn't installed next to ml (looked for {path}).")
    return path


def run_dbt(project: Project, args: list[str], warehouse: Path) -> Counter:
    """Runs one dbt command and returns how many models, seeds and tests ran."""
    env = {
        **os.environ,
        "ML_WAREHOUSE_PATH": str(warehouse),
        "DBT_SEND_ANONYMOUS_USAGE_STATS": "false",
        "DO_NOT_TRACK": "1",
    }
    folder = str(project.pipeline)
    command = [str(dbt_executable()), *args, "--project-dir", folder, "--profiles-dir", folder]
    done = subprocess.run(command, cwd=folder, env=env, capture_output=True, text=True)
    if done.returncode != 0:
        output = (done.stdout + done.stderr).strip().splitlines()
        raise DbtError("dbt failed:\n" + "\n".join(output[-25:]))

    results = json.loads((project.pipeline / "target" / "run_results.json").read_text())
    return Counter(r["unique_id"].split(".")[0] for r in results.get("results", []))
