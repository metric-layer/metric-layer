"""Finds an ml project and reads its ml.yml.

A project is the folder that holds ml.yml. Every command except `ml setup` works
from anywhere inside it, the way git does.

ml.yml says where the project builds (the DuckDB warehouse, called the target
`local`, and any other `targets:`), its time zone, and the folder of each part.
Every key is optional, and every mistake is reported with its line.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Mapping

from .files import (
    WAREHOUSE_FILE,
    FileError,
    ProjectError,
    check_keys,
    items,
    line_of,
    load_yaml,
    suggestion,
)

if TYPE_CHECKING:
    from .targets import Target

__all__ = ["CONFIG_FILE", "Project", "ProjectError", "find_project", "load_project", "computer_zone"]

CONFIG_FILE = "ml.yml"
FOLDERS = ("pipeline", "predictions", "dashboards", "ingestion", "queries")
TOP_LEVEL = ("version", "name", "timezone", "warehouse", "targets", "target", "profiles", *FOLDERS, "formats")
DUCKDB_KEYS = ("type", "path", "threads", "extensions", "settings")
SNOWFLAKE_KEYS = (
    "type", "account", "user", "role", "warehouse", "database", "schema", "authenticator",
    "threads", "statement_timeout", "pool",
)
AUTHENTICATORS = ("key_pair", "pat", "workload_identity", "oauth", "password")
# Secrets never go in ml.yml: each has the variable that holds it instead.
SECRETS = {
    "password": "SNOWFLAKE_PASSWORD",
    "private_key": "SNOWFLAKE_PRIVATE_KEY_PATH",
    "private_key_path": "SNOWFLAKE_PRIVATE_KEY_PATH",
    "private_key_passphrase": "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE",
    "token": "SNOWFLAKE_TOKEN",
}
TARGET_NAME = re.compile(r"^[a-z0-9_-]+\Z")
# A Snowflake name that needs no quotes; the predictions schema adds _PREDICTIONS to it.
SNOWFLAKE_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,200}\Z")
DEFAULT_WAREHOUSE = "data/warehouse.duckdb"


@dataclass(frozen=True)
class Project:
    root: Path
    name: str
    timezone: str | None  # from ml.yml; None means this computer's zone
    pipeline: Path
    predictions: Path
    dashboards: Path
    ingestion: Path
    queries: Path  # named SQL queries (2.4.10)
    formats_file: Path  # formats.yml (2.4.10)
    jobs_file: Path  # root / "jobs.yml"
    target_configs: dict = field(compare=False)  # "local" and every targets: entry, as written (with lines)
    default_target: str = "local"  # ml.yml target:
    profiles: str = "pipeline"  # "pipeline" or "generate"
    warehouse: Path = Path()  # kept: the local target's DuckDB file

    @property
    def data(self) -> Path:
        """data/: what builds make. Never committed."""
        return self.root / "data"

    @property
    def manifest(self) -> Path:
        """The metrics of the last successful build of the local target, which
        everything that serves reads. dbt's own copy, which changes as soon as a
        build starts, is `dbt_manifest`."""
        return self.data / "semantic_manifest.json"

    @property
    def dbt_target(self) -> Path:
        """dbt's target folder: what dbt writes while a build runs."""
        return self.pipeline / dbt_target_path(self.pipeline)

    @property
    def dbt_manifest(self) -> Path:
        """The metrics dbt wrote last. Builds, predictions and @model code read
        this one while they run."""
        return self.dbt_target / "semantic_manifest.json"

    @property
    def building_warehouse(self) -> Path:
        # Same file name in another folder: DuckDB names the database after the
        # file, and compiled SQL refers to that name, so it must not change.
        return self.warehouse.parent / "building" / self.warehouse.name

    def target(self, name: str | None = None, env: Mapping[str, str] | None = None) -> Target:
        """The target to use: --target (name), else ML_TARGET, else ml.yml's
        target:, else local."""
        from .targets import resolve_target

        return resolve_target(self, name, os.environ if env is None else env)

    def zone(self, env: Mapping[str, str] | None = None) -> str:
        """The project's time zone: ML_TIMEZONE, else ml.yml's timezone:, else this
        computer's zone. "Today" for every relative date range comes from it."""
        env = os.environ if env is None else env
        zone = env.get("ML_TIMEZONE") or self.timezone
        if zone:
            if not is_zone(zone):
                where = "ML_TIMEZONE" if env.get("ML_TIMEZONE") else CONFIG_FILE
                raise ProjectError(f"{where}: unknown time zone {zone}.{zone_suggestion(zone)}")
            return zone
        return computer_zone(env)

    def today(self, env: Mapping[str, str] | None = None) -> date:
        """Today in the project's zone, or ML_TODAY when it is set (tests)."""
        env = os.environ if env is None else env
        fixed = today_override(env)
        if fixed is not None:
            return fixed
        from zoneinfo import ZoneInfo

        return datetime.now(ZoneInfo(self.zone(env))).date()


def today_override(env: Mapping[str, str]) -> date | None:
    """ML_TODAY=YYYY-MM-DD: a fixed today, for tests."""
    value = env.get("ML_TODAY")
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ProjectError(f"ML_TODAY must be a date like 2026-12-18, not {value!r}.") from None


def dbt_target_path(pipeline: Path) -> str:
    """dbt_project.yml's target-path, or dbt's default. dbt_project.yml is dbt's
    file, not ml's, so it is read as dbt reads it."""
    import yaml

    path = pipeline / "dbt_project.yml"
    try:
        config = yaml.safe_load(path.read_text()) if path.is_file() else None
    except (OSError, yaml.YAMLError):
        config = None
    value = config.get("target-path") if isinstance(config, dict) else None
    return value if isinstance(value, str) and value else "target"


# ---- time zones ---------------------------------------------------------------------


def is_zone(name: object) -> bool:
    if not isinstance(name, str) or not name or name.startswith(("/", ".")) or ".." in name:
        return False
    from zoneinfo import ZoneInfo

    try:
        ZoneInfo(name)
    except Exception:
        return False
    return True


def zone_suggestion(name: str) -> str:
    from zoneinfo import available_timezones

    return suggestion(name, sorted(available_timezones()))


def computer_zone(
    env: Mapping[str, str] | None = None,
    localtime: Path = Path("/etc/localtime"),
    timezone_file: Path = Path("/etc/timezone"),
) -> str:
    """This computer's IANA zone: TZ when it names one, else /etc/localtime's
    link, else /etc/timezone, else UTC (what a server or container has)."""
    env = os.environ if env is None else env
    zone = (env.get("TZ") or "").lstrip(":")
    if is_zone(zone):
        return zone
    try:
        link = os.readlink(localtime)
    except OSError:
        link = ""
    if "zoneinfo/" in link:
        zone = link.split("zoneinfo/", 1)[1]
        if is_zone(zone):
            return zone
    try:
        zone = Path(timezone_file).read_text().strip()
    except OSError:
        zone = ""
    return zone if is_zone(zone) else "UTC"


# ---- finding and reading ml.yml ------------------------------------------------------


def find_project(start: Path | None = None) -> Project:
    here = (start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        if (folder / CONFIG_FILE).is_file():
            return load_project(folder)
    raise ProjectError(
        "No ml.yml here or in any folder above.\n"
        "Run `ml setup <name>` to create a project, or cd into one."
    )


def load_project(root: Path) -> Project:
    root = Path(root).resolve()
    config = load_yaml((root / CONFIG_FILE).read_text(), CONFIG_FILE)
    if config is None:
        config = {"__line__": 1, "__lines__": {}}
    if not isinstance(config, dict):
        raise FileError(CONFIG_FILE, 1, "ml.yml holds settings, one per line, like name: my-project.")

    def fail(key: str, message: str) -> None:
        raise FileError(CONFIG_FILE, line_of(config, key), message)

    check_keys(config, TOP_LEVEL, fail)
    if "version" in config and config["version"] != 1:
        fail("version", "Start ml.yml with version: 1, or leave version out.")
    name = config.get("name", root.name)
    if isinstance(name, bool) or name is None:
        fail("name", 'Put the name in quotes, like name: "on". YAML reads on, off, yes, no and null as other values.')
    if not isinstance(name, (str, int, float, date)) or not str(name).strip():
        fail("name", "name is the project's name, like my-project.")
    timezone = config.get("timezone")
    if timezone is not None and not is_zone(timezone):
        fail("timezone", f"Unknown time zone {timezone}.{zone_suggestion(str(timezone))}")

    folders = {}
    for key in FOLDERS:
        value = config.get(key, f"./{key}")
        if not isinstance(value, str) or not value.strip():
            fail(key, f"{key} is a folder, like ./{key}.")
        folders[key] = root / value
    formats = config.get("formats", "formats.yml")
    if not isinstance(formats, str) or not formats.strip():
        fail("formats", "formats is a file, like formats.yml.")
    profiles = config.get("profiles", "pipeline")
    if profiles not in ("pipeline", "generate"):
        fail("profiles", "profiles must be pipeline (dbt reads pipeline/profiles.yml) or generate (ml writes one).")

    warehouse = config.get("warehouse")
    if warehouse is None:
        warehouse = {"__line__": line_of(config, "warehouse"), "__lines__": {}}
    if not isinstance(warehouse, dict):
        fail("warehouse", "warehouse is a mapping, like:\n  warehouse:\n    type: duckdb\n    path: data/warehouse.duckdb")
    warehouse_type = warehouse.get("type", "duckdb")
    if warehouse_type != "duckdb":
        raise FileError(
            CONFIG_FILE,
            line_of(warehouse, "type"),
            "warehouse: is the local DuckDB target. Put other warehouses under targets:, like\n"
            "  targets:\n    snowflake:\n      type: snowflake",
        )
    _check_duckdb(warehouse, "warehouse")
    configs: dict[str, dict] = {"local": warehouse}

    targets = config.get("targets")
    if targets is not None:
        if not isinstance(targets, dict):
            fail("targets", "targets is a mapping from each target's name to its settings.")
        for key, settings in items(targets):
            line = line_of(targets, key)
            if not isinstance(key, str) or not TARGET_NAME.match(key):
                raise FileError(CONFIG_FILE, line, f"{key} can't be a target name. Use lowercase letters, digits, _ and -.")
            if key == "local":
                raise FileError(CONFIG_FILE, line, "local is the warehouse: above. Give this target another name.")
            if not isinstance(settings, dict):
                raise FileError(CONFIG_FILE, line, f"Give {key} its settings, starting with type: duckdb or type: snowflake.")
            kind = settings.get("type")
            if kind == "duckdb":
                _check_duckdb(settings, key)
            elif kind == "snowflake":
                _check_snowflake(settings, key)
            else:
                at = line_of(settings, "type", line)
                raise FileError(CONFIG_FILE, at, f"{key} needs type: duckdb or type: snowflake.")
            configs[key] = settings

    default_target = config.get("target", "local")
    if not isinstance(default_target, str) or (default_target not in configs and default_target != "snowflake"):
        names = sorted({*configs, "snowflake"})  # as 2.1 lists them: snowflake always works
        fail("target", f"No target named {default_target} in ml.yml. Targets: {', '.join(names)}.{suggestion(str(default_target), names)}")

    warehouse_path = warehouse.get("path", DEFAULT_WAREHOUSE)
    return Project(
        root=root,
        name=str(name).strip(),
        timezone=timezone,
        pipeline=folders["pipeline"],
        predictions=folders["predictions"],
        dashboards=folders["dashboards"],
        ingestion=folders["ingestion"],
        queries=folders["queries"],
        formats_file=root / formats,
        jobs_file=root / "jobs.yml",
        target_configs=configs,
        default_target=default_target,
        profiles=profiles,
        warehouse=root / warehouse_path,
    )


def _check_duckdb(settings: dict, name: str) -> None:
    def fail(key: str, message: str) -> None:
        raise FileError(CONFIG_FILE, line_of(settings, key), message)

    check_keys(settings, DUCKDB_KEYS, fail)
    path = settings.get("path", DEFAULT_WAREHOUSE)
    if not isinstance(path, str) or not path.endswith(".duckdb"):
        fail("path", f"path is the DuckDB file {name} builds, like data/warehouse.duckdb.")
    if not WAREHOUSE_FILE.match(Path(path).name):  # bundles carry it under this name, and SQL names the database after it
        fail("path", "The warehouse's file name can use only letters, digits, _, . and -, like data/warehouse.duckdb.")
    if Path(path).name == "raw.duckdb":
        fail("path", "data/raw.duckdb holds ingested data. Build into another file, like data/warehouse.duckdb.")
    _check_number(settings, "threads", 1, 64, fail)
    extensions = settings.get("extensions")
    if extensions is not None and (not isinstance(extensions, list) or not all(isinstance(e, str) and e for e in extensions)):
        fail("extensions", "extensions is a list of DuckDB extension names, like [httpfs, spatial].")
    duck_settings = settings.get("settings")
    if duck_settings is not None:
        if not isinstance(duck_settings, dict):
            fail("settings", "settings is a mapping of DuckDB settings, like memory_limit: 4GB.")
        for key, value in items(duck_settings):
            if not isinstance(key, str) or isinstance(value, (dict, list)):
                raise FileError(CONFIG_FILE, line_of(duck_settings, key), f"{key} needs one value, like memory_limit: 4GB.")


def _check_snowflake(settings: dict, name: str) -> None:
    def fail(key: str, message: str) -> None:
        raise FileError(CONFIG_FILE, line_of(settings, key), message)

    for key, _ in items(settings):
        if key in SECRETS:
            fail(key, f"Don't write secrets in ml.yml. Set {SECRETS[key]} in your environment instead.")
    check_keys(settings, SNOWFLAKE_KEYS, fail)
    for key in ("account", "user", "role", "warehouse", "database", "schema"):
        value = settings.get(key)
        if value is not None and (not isinstance(value, str) or not value.strip()):
            fail(key, f"{key} is a name, like {'ANALYTICS' if key == 'database' else 'ML_DEV' if key == 'schema' else 'ML_' + key.upper()}.")
    schema = settings.get("schema")
    if isinstance(schema, str) and not SNOWFLAKE_NAME.match(schema):
        fail("schema", f"schema must be a Snowflake name without quotes (letters, digits, _ and $), like ML_DEV, not {schema}.")
    authenticator = settings.get("authenticator")
    if authenticator is not None and authenticator not in AUTHENTICATORS:
        fail("authenticator", f"authenticator must be one of: {', '.join(AUTHENTICATORS)}.{suggestion(str(authenticator), AUTHENTICATORS)}")
    _check_number(settings, "threads", 1, 64, fail)
    _check_number(settings, "statement_timeout", 1, 86_400, fail)
    _check_number(settings, "pool", 1, 64, fail)


def _check_number(settings: dict, key: str, low: int, high: int, fail) -> None:
    value = settings.get(key)
    if value is not None and (not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high):
        fail(key, f"{key} must be a whole number from {low} to {high}.")
