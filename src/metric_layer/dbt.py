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
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Mapping

import yaml

from . import oscompat
from .files import ProjectError

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target
    from .warehouse import BuildContext

PROFILE_NOTE = "# Written by ml build for every run, from ml.yml. Edit ml.yml, not this file.\n"
# Every variable dbt 1.12 reads as a command-line flag (DBT_ENGINE_<NAME> too),
# from dbt's own click commands; a test keeps the list complete. ml sets the flags
# that matter itself, and the rest would change what a build builds or where it
# writes (DBT_EXCLUDE_RESOURCE_TYPES=model built nothing and still said "Ready").
FLAG_VARIABLES = frozenset(f"DBT_{name}" for name in (
    "ARTIFACT_STATE_PATH CACHE_SELECTED_ONLY CLEAN_PROJECT_FILES_ONLY DEBUG DEFER DEFER_STATE DEFER_TO_STATE EMPTY "
    "EVENT_TIME_END EVENT_TIME_START EXCLUDE_RESOURCE_TYPES EXPORT_SAVED_QUERIES FAIL_FAST FAVOR_STATE "
    "FAVOR_STATE_MODE FULL_REFRESH HINTS_ENABLED HOST INCLUDE_SAVED_QUERY INDIRECT_SELECTION INTROSPECT "
    "LOG_CACHE_EVENTS LOG_FILE_MAX_BYTES LOG_FORMAT LOG_FORMAT_FILE LOG_LEVEL LOG_LEVEL_FILE LOG_PATH "
    "MACRO_DEBUGGING MAXIMUM_SEED_SIZE_MIB NO_PRINT PARTIAL_PARSE PARTIAL_PARSE_FILE_DIFF PARTIAL_PARSE_FILE_PATH "
    "POPULATE_CACHE PRINT PRINTER_WIDTH PROFILE PROFILES_DIR PROJECT_DIR QUIET RESOURCE_TYPES SAMPLE "
    "SEND_ANONYMOUS_USAGE_STATS SHOW_RESOURCE_REPORT SINGLE_THREADED SNOWFLAKE_PROJECTS_OTEL SQLPARSE STATE "
    "STATIC_PARSER STORE_FAILURES TARGET TARGET_PATH UPLOAD_TO_ARTIFACTS_INGEST_API USE_COLORS USE_COLORS_FILE "
    "USE_EXPERIMENTAL_PARSER USE_FAST_TEST_EDGES USE_V2_PARSER V2_PARSER VERSION_CHECK WARN_ERROR "
    "WARN_ERROR_OPTIONS WRITE_JSON"
).split())


def is_flag_variable(name: str) -> bool:
    """dbt's flags, plus the variables it reads directly: DBT_RECORDER_* (record and
    replay database results) and DBT_PP_* (partial-parse test switches)."""
    name = name.upper()
    return name in FLAG_VARIABLES or name.startswith(("DBT_ENGINE_", "DBT_RECORDER_", "DBT_PP_"))


class DbtError(ProjectError):
    pass


def dbt_executable() -> Path:
    path = oscompat.executable("dbt")  # dbt, or dbt.exe on Windows
    if not path.exists():
        raise DbtError(f"dbt isn't installed next to ml (looked for {path}).")
    return path


def dbt_env(context: BuildContext, base: Mapping[str, str] | None = None) -> dict[str, str]:
    env = {k: v for k, v in (os.environ if base is None else base).items() if not is_flag_variable(k)}
    env.update({"TZ": context.timezone, "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "DO_NOT_TRACK": "1"})
    if context.warehouse_path is not None:
        env["ML_WAREHOUSE_PATH"] = Path(context.warehouse_path).as_posix()
    if context.raw_path is not None:
        env["ML_RAW_PATH"] = Path(context.raw_path).as_posix()
    return oscompat.child_env(env)  # UTF-8 everywhere; no IANA TZ on Windows (rules 16 and 19)


def dbt_args(context: BuildContext) -> list[str]:
    """--project-dir, --profiles-dir, --target and --vars for every dbt command."""
    project, target = context.project, context.target
    folder = project.pipeline.as_posix()  # paths handed to dbt use / everywhere (rule 17)
    args = ["--project-dir", folder, "--target-path", project.dbt_target.as_posix(), "--no-use-colors"]
    if target.type == "duckdb" and project.profiles == "pipeline":
        args += ["--profiles-dir", folder]
    else:
        args += ["--profiles-dir", write_profile(project, target).as_posix(), "--target", target.name]
    # ml_today, plus what the build's hooks add (calendar.dbt_vars, D11), which never replaces it.
    args += ["--vars", json.dumps({**getattr(context, "vars", {}), "ml_today": context.today.isoformat()})]
    return args


def profile_name(project: Project) -> str:
    """The profile dbt_project.yml names."""
    path = project.pipeline / "dbt_project.yml"
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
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
    (folder / "profiles.yml").write_text(PROFILE_NOTE + yaml.safe_dump(document, sort_keys=False), encoding="utf-8", newline="\n")
    return folder


def run_dbt(context: BuildContext, args: list[str]) -> Counter:
    """Runs one dbt command and returns how many models, seeds and tests ran."""
    project = context.project
    command = [str(dbt_executable()), *args, *dbt_args(context)]
    done = subprocess.run(command, cwd=str(project.pipeline), env=dbt_env(context), capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    if done.returncode != 0:
        output = (done.stdout + done.stderr).strip().splitlines()
        raise DbtError("dbt failed:\n" + "\n".join(output[-25:]))

    results = json.loads((project.dbt_target / "run_results.json").read_text(encoding="utf-8"))
    return Counter(r["unique_id"].split(".")[0] for r in results.get("results", []))
