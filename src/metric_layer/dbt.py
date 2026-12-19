"""Runs dbt for a build, in a separate process.

A separate process gives up its DuckDB lock when it exits. It is also always the
dbt installed alongside ml, never another dbt that happens to be on PATH (such as
Fusion), because the metrics format and the adapter versions must match.

Everything dbt needs comes from the build (warehouse.BuildContext):

- ML_WAREHOUSE_PATH, the DuckDB file being built, and ML_RAW_PATH, the raw store
  the profile attaches read-only as `raw`;
- TZ, the project's zone, so dates in SQL fall on the same days everywhere;
- --vars {"ml_today": ...}, today in the project's zone, which the template's
  ml_today() macro reads, so sample data ends on the same day on every warehouse
  (and ML_TODAY fixes it in tests);
- --profiles-dir: the project's own pipeline/profiles.yml (`profiles: pipeline`,
  the template), or one ml writes to data/dbt/ for every run (`profiles: generate`,
  projects made by `ml init`; Snowflake targets always, track P4);
- --target-path, so dbt writes where ml reads (the built metrics, run results and
  the partial-parse file ml deletes), and --no-use-colors, so errors print plain.

dbt also reads its flags from DBT_* variables. The ones that would change what
ml builds or where dbt writes are removed from dbt's environment; every other
variable, DBT_ENV_SECRET_* and env_var() inputs included, passes through.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Mapping

import yaml

from .files import ProjectError

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target
    from .warehouse import BuildContext

PROFILE_NOTE = "# Written by ml build for every run, from ml.yml. Edit ml.yml, not this file.\n"
# dbt flags ml sets itself, or that would change what a build builds.
FLAG_VARIABLES = (
    "DBT_TARGET", "DBT_TARGET_PATH", "DBT_PROFILES_DIR", "DBT_PROJECT_DIR", "DBT_PROFILE", "DBT_PARTIAL_PARSE",
    "DBT_USE_COLORS", "DBT_USE_COLORS_FILE", "DBT_DEFER", "DBT_STATE", "DBT_DEFER_STATE", "DBT_FAVOR_STATE",
    "DBT_SELECT", "DBT_EXCLUDE", "DBT_SELECTOR", "DBT_RESOURCE_TYPE", "DBT_EXCLUDE_RESOURCE_TYPE",
    "DBT_FULL_REFRESH", "DBT_EMPTY", "DBT_VARS", "DBT_SAMPLE",
)


class DbtError(ProjectError):
    pass


def dbt_executable() -> Path:
    path = Path(sys.executable).parent / "dbt"
    if not path.exists():
        raise DbtError(f"dbt isn't installed next to ml (looked for {path}).")
    return path


def dbt_env(context: BuildContext, base: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in (os.environ if base is None else base).items() if k.upper() not in FLAG_VARIABLES}
    env.update({"TZ": context.timezone, "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "DO_NOT_TRACK": "1"})
    if context.warehouse_path is not None:
        env["ML_WAREHOUSE_PATH"] = str(context.warehouse_path)
    if context.raw_path is not None:
        env["ML_RAW_PATH"] = str(context.raw_path)
    return env


def dbt_args(context: BuildContext) -> list[str]:
    """--project-dir, --profiles-dir, --target and --vars for every dbt command."""
    project, target = context.project, context.target
    folder = str(project.pipeline)
    args = ["--project-dir", folder, "--target-path", str(project.dbt_target), "--no-use-colors"]
    if target.type == "duckdb" and project.profiles == "pipeline":
        args += ["--profiles-dir", folder]
    else:
        args += ["--profiles-dir", str(write_profile(project, target)), "--target", target.name]
    args += ["--vars", json.dumps({"ml_today": context.today.isoformat()})]
    return args


def profile_name(project: Project) -> str:
    """The profile dbt_project.yml names."""
    path = project.pipeline / "dbt_project.yml"
    try:
        config = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError):
        config = {}
    name = config.get("profile") if isinstance(config, dict) else None
    return str(name) if name else "ml"


def write_profile(project: Project, target: Target) -> Path:
    """Writes data/dbt/profiles.yml for this target and returns its folder."""
    if target.type != "duckdb":
        raise ProjectError(f"Building {target.type} targets isn't built yet in this branch.")
    output: dict[str, object] = {
        "type": "duckdb",
        "path": "{{ env_var('ML_WAREHOUSE_PATH') }}",
        "threads": target.settings.get("threads", 4),
    }
    for key in ("extensions", "settings"):
        if target.settings.get(key):
            output[key] = target.settings[key]
    output["attach"] = [{"path": "{{ env_var('ML_RAW_PATH') }}", "alias": "raw", "read_only": True}]
    document = {profile_name(project): {"target": target.name, "outputs": {target.name: output}}}
    folder = project.data / "dbt"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "profiles.yml").write_text(PROFILE_NOTE + yaml.safe_dump(document, sort_keys=False))
    return folder


def run_dbt(context: BuildContext, args: list[str]) -> Counter:
    """Runs one dbt command and returns how many models, seeds and tests ran."""
    project = context.project
    command = [str(dbt_executable()), *args, *dbt_args(context)]
    done = subprocess.run(command, cwd=str(project.pipeline), env=dbt_env(context), capture_output=True, text=True)
    if done.returncode != 0:
        output = (done.stdout + done.stderr).strip().splitlines()
        raise DbtError("dbt failed:\n" + "\n".join(output[-25:]))

    results = json.loads((project.dbt_target / "run_results.json").read_text())
    return Counter(r["unique_id"].split(".")[0] for r in results.get("results", []))
