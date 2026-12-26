"""Runs dbt for a build, in a separate process.

A separate process gives up its DuckDB lock when it exits. It is also always the
dbt installed alongside ml, never another dbt that happens to be on PATH (such as
Fusion), because the metrics format and the adapter versions must match.

Everything dbt needs comes from the build (warehouse.BuildContext):

- ML_WAREHOUSE_PATH, the DuckDB file being built, and ML_RAW_PATH, the raw store
  the profile attaches read-only as `raw`;
- TZ, the project's zone, so dates in SQL fall on the same days everywhere;
- --vars {"ml_today": ...}, today in the project's zone, which ml's
  ml_today() macro (dbtmacros) reads, so sample data ends on the same day on every warehouse
  (and ML_TODAY fixes it in tests);
- --profiles-dir: the project's own pipeline/profiles.yml (`profiles: pipeline`,
  the template), or one ml writes to data/dbt/ for every run (`profiles: generate`,
  projects made by `ml init`; Snowflake targets always). A Snowflake profile holds
  only env_var() values: the build's `dbt_env()` sets SNOWFLAKE_* from the builder's
  resolved settings (ml.yml's too) and moves its secrets to DBT_ENV_SECRET_* names,
  which dbt allows only in profiles.yml and scrubs from its errors (2.9);
- --state data/state when a selector compares with the last production build
  (state:modified+), and --defer on Snowflake, so unchanged parents are read from
  production's schema (D27.6);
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
    from .targets import SnowflakeSettings, Target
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
    """dbt's environment: no flag variables, and no Snowflake secret under its plain
    name, the reader's included, nor dbt Cloud's token, on any target: a model could
    read one with env_var() and dbt would write it into target/ and its logs. A Snowflake build gives dbt its
    builder's secrets itself, as DBT_ENV_SECRET_* (the context's dbt_env())."""
    from .snowflake import SECRETS

    env = {k: v for k, v in (os.environ if base is None else base).items()
           if not is_flag_variable(k) and k not in SECRETS and not k.startswith("SNOWFLAKE_READER_")
           and k != "DBT_CLOUD_TOKEN"}
    env.update({"TZ": context.timezone, "DBT_SEND_ANONYMOUS_USAGE_STATS": "false", "DO_NOT_TRACK": "1"})
    project = getattr(context, "project", None)
    if getattr(project, "adopted", False):  # people's own dbt project: ml's logs stay out of it (ml init)
        env["DBT_LOG_PATH"] = (project.data / "dbt" / "logs").as_posix()
        if project.dbt.get("version_check") is False:
            env["DBT_VERSION_CHECK"] = "false"
    if context.warehouse_path is not None:
        env["ML_WAREHOUSE_PATH"] = Path(context.warehouse_path).as_posix()
    if context.raw_path is not None:
        env["ML_RAW_PATH"] = Path(context.raw_path).as_posix()
    hook = getattr(context, "dbt_env", None)  # the target's own variables (Snowflake: the builder's)
    if callable(hook):
        env = hook(env)
    return oscompat.child_env(env)  # UTF-8 everywhere; no IANA TZ on Windows (rules 16 and 19)


def dbt_args(context: BuildContext) -> list[str]:
    """--project-dir, --profiles-dir, --target and --vars for every dbt command. The macros ml
    brings are written first, so dbt finds the ones the project uses (dbtmacros)."""
    from . import dbtmacros

    project, target = context.project, context.target
    dbtmacros.write(project)
    folder = project.pipeline.as_posix()  # paths handed to dbt use / everywhere (rule 17)
    args = ["--project-dir", folder, "--target-path", project.dbt_target.as_posix(), "--no-use-colors"]
    if project.adopted:  # the profile ml writes, also when dbt_project.yml names none
        args += ["--profile", profile_name(project)]
    if target.type == "duckdb" and project.profiles == "pipeline":
        args += ["--profiles-dir", folder]
    else:
        settings = getattr(context, "settings", None)
        args += ["--profiles-dir", write_profile(project, target, settings).as_posix(), "--target", output_name(project, target)]
    # ml_today, plus the project's own (ml.yml's dbt: vars) and what the build's hooks add
    # (calendar.dbt_vars, D11), which never replace it.
    variables = {**project.dbt.get("vars", {}), **(getattr(context, "vars", None) or {}), "ml_today": context.today.isoformat()}
    args += ["--vars", json.dumps(variables, default=str)]  # str: a date YAML read as one
    return args


def output_name(project: Project, target: Target) -> str:
    """What the project's models see as target.name: ml's target, or the name their own
    profile uses (ml.yml's dbt: target), so {% if target.name == 'dev' %} still holds."""
    return str(project.dbt.get("target") or target.name)


def _noted(context: BuildContext, flag: str) -> None:
    """Tells a build that writes in place (Snowflake) what dbt may have changed."""
    if hasattr(context, flag):
        setattr(context, flag, True)


STATE_NEEDED = (
    "state: selectors compare with the last production build, which this build doesn't have. "
    "Use ml build without --select state:…, or ask an admin to let pull-request builds use Production's data."
)


def state_args(context: BuildContext, args: list[str]) -> list[str]:
    """--state data/state (and --defer on Snowflake) when a selector in `args` uses
    state: (D27.6): dbt compares with the manifest of the last production build, which
    `ml bundle --restore` put there, and reads unchanged parents from production."""
    if not any(isinstance(arg, str) and "state:" in arg for arg in args):
        return []
    folder = context.project.data / "state"
    if not (folder / "manifest.json").is_file():
        raise ProjectError(STATE_NEEDED)
    extra = ["--state", folder.as_posix()]
    if context.target.type == "snowflake":
        extra.append("--defer")
    return extra


def profile_name(project: Project) -> str:
    """The profile dbt_project.yml names."""
    path = project.pipeline / "dbt_project.yml"
    try:
        config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        config = {}
    name = config.get("profile") if isinstance(config, dict) else None
    if isinstance(name, str) and "{{" in name:  # profile: "{{ env_var('DBT_PROFILE_NAME', 'shop') }}"
        from .dbtprofile import render

        name = render(name, os.environ, "dbt_project.yml")
    return str(name) if name else "ml"


def write_profile(project: Project, target: Target, settings: SnowflakeSettings | None = None) -> Path:
    """Writes data/dbt/profiles.yml for this target and returns its folder. For a
    Snowflake target the profile's fields depend on the sign-in method of `settings`
    (the builder's; read from SNOWFLAKE_* when not given)."""
    if target.type == "snowflake":
        return _write_snowflake_profile(project, target, settings)
    if target.type != "duckdb":
        raise ProjectError(f"Building {target.type} targets isn't built yet in this branch.")
    from . import existing

    output: dict[str, object] = {
        **dict(target.settings.get("profile") or {}),  # the rest of the project's own profile (ml init)
        "type": "duckdb",
        "path": "{{ env_var('ML_WAREHOUSE_PATH') }}",
        "threads": target.settings.get("threads", 4),
    }
    for key in ("extensions", "settings"):
        if target.settings.get(key):
            output[key] = target.settings[key]
    output["attach"] = existing.attachments(project, target)
    if project.adopted:  # models dbt-duckdb writes to files land in ml's folder, not over the project's own
        external = project.data / "dbt" / "external"
        external.mkdir(parents=True, exist_ok=True)
        output["external_root"] = external.as_posix()
    name = output_name(project, target)
    document = {profile_name(project): {"target": name, "outputs": {name: output}}}
    folder = project.data / "dbt"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "profiles.yml").write_text(PROFILE_NOTE + yaml.safe_dump(document, sort_keys=False), encoding="utf-8", newline="\n")
    return folder


class _ProfileDumper(yaml.SafeDumper):
    """Writes "{{ env_var('X') }}" in double quotes, as dbt's docs do."""


_ProfileDumper.add_representer(
    str,
    lambda dumper, value: dumper.represent_scalar("tag:yaml.org,2002:str", value, style='"' if "{{" in value else None),
)


def _write_snowflake_profile(project: Project, target: Target, settings: SnowflakeSettings | None) -> Path:
    from .snowflake import PROFILE_HEADER, profile_output
    from .targets import builder_settings

    settings = settings if settings is not None else builder_settings(target)
    name = output_name(project, target)
    document = {profile_name(project): {"target": name, "outputs": {name: profile_output(settings)}}}
    folder = project.data / "dbt"
    folder.mkdir(parents=True, exist_ok=True)
    text = PROFILE_HEADER + yaml.dump(document, Dumper=_ProfileDumper, sort_keys=False, width=200)
    (folder / "profiles.yml").write_text(text, encoding="utf-8", newline="\n")
    return folder


def run_dbt(context: BuildContext, args: list[str]) -> Counter:
    """Runs one dbt command and returns how many models, seeds and tests ran. A
    build that writes in place (Snowflake: `context.wrote`) learns whether dbt
    replaced any table, even when the command failed. The build's `before_dbt`
    runs first (an atomic Snowflake build makes its copies before the first
    command that reads data, D23)."""
    prepare = getattr(context, "before_dbt", None)
    if callable(prepare):
        prepare(args)
    project = context.project
    command = [str(dbt_executable()), *args, *state_args(context, args), *dbt_args(context)]
    results_file = project.dbt_target / "run_results.json"
    results_file.unlink(missing_ok=True)  # a stale file would speak for this run
    try:
        done = subprocess.run(command, cwd=str(project.pipeline), env=dbt_env(context), capture_output=True,
                              text=True, encoding="utf-8", errors="replace")
    except KeyboardInterrupt:  # stopped while dbt ran: it may have replaced tables
        _noted(context, "maybe_wrote")
        raise
    try:
        results = json.loads(results_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        results = None
    if results is None:
        if done.returncode < 0:  # killed while it ran (out of memory, a signal): it may have replaced tables
            _noted(context, "maybe_wrote")
        results = {}  # otherwise dbt stopped before running anything: a parse or profile error
    for result in results.get("results", []):
        kind = str(result.get("unique_id", "")).split(".")[0] if isinstance(result, dict) else ""
        if kind in ("model", "seed", "snapshot"):
            if result.get("status") == "success":
                _noted(context, "wrote")
            elif result.get("status") != "skipped":  # a table is replaced before its grants and hooks run
                _noted(context, "maybe_wrote")
    if done.returncode != 0:
        from .existing import build_hint, masked

        output = masked(context, done.stdout + done.stderr).strip().splitlines()
        hint = build_hint("\n".join(output)) if project.adopted else ""
        raise DbtError("dbt failed:\n" + "\n".join(output[-25:]) + hint)
    return Counter(r["unique_id"].split(".")[0] for r in results.get("results", []))
