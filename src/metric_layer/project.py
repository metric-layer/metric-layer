"""Finds an ml project and reads its ml.yml.

A project is the folder that holds ml.yml. Every command except `ml demo` and `ml init` works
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
from typing import TYPE_CHECKING, Any, Mapping

from .files import (
    WAREHOUSE_FILE,
    FileError,
    ProjectError,
    check_keys,
    items,
    line_of,
    load_yaml,
    plain,
    suggestion,
)

if TYPE_CHECKING:
    from .targets import Target

__all__ = ["CONFIG_FILE", "Project", "ProjectError", "find_project", "friendly_title", "load_project", "computer_zone"]

CONFIG_FILE = "ml.yml"
LOCK_FILE = "ml.lock"
OWN_MODELS = "ml_generated"  # the models ml writes in a dbt project people already had
# The parts of a project; each is a folder here, or a mapping naming another git repository (D21).
FOLDERS = ("pipeline", "predictions", "dashboards", "ingestion", "queries")
TOP_LEVEL = (
    "version", "name", "title", "timezone", "warehouse", "targets", "target", "profiles", *FOLDERS,
    "formats", "catalog", "plans", "calendar", "dbt",
)
DUCKDB_KEYS = ("type", "path", "threads", "extensions", "settings", "sources_from", "profile")
# dbt: how ml runs a dbt project people already had (`ml init`, docs/dbt.md).
DBT_KEYS = ("target", "vars", "version_check")
# What the rest of a dbt profile can't set under warehouse: profile:, because ml.yml has its own key for it.
PROFILE_KEYS_ELSEWHERE = ("type", "path", "threads", "extensions", "settings")
SNOWFLAKE_KEYS = (
    "type", "account", "user", "role", "warehouse", "database", "schema", "authenticator",
    "threads", "statement_timeout", "pool",
    "atomic", "keep_previous", "schema_suffix", "raw_from",  # D23.2 and D22.7
)
DBT_CLOUD_KEYS = ("type", "host", "environment_id", "discovery_host")  # NEW-1.3
# Targets that work with no entry in ml.yml, configured by their variables alone.
NAMED_TARGETS = ("snowflake", "dbt_cloud")
TARGET_TYPES = "type: duckdb, type: snowflake or type: dbt_cloud"
PART_KEYS = ("git", "branch", "tag", "rev", "path")
# A host name: no scheme, no path, no port.
HOST_NAME = re.compile(r"^(?=.{1,253}\Z)[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)+\Z")
HOST_MESSAGE = "host must be a host name like semantic-layer.cloud.getdbt.com, without https:// or a path."
MAX_ENVIRONMENT_ID = 2**63 - 1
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
DBT_TARGET = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}\Z")  # an output's name in a dbt profile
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
    catalog_file: Path | None = None  # catalog.yml: featured metrics and categories (Part 12, 12.3.1)
    plans: Path | None = None  # plans/: targets and budgets as metrics (D26)
    calendar: Any = None  # calendar.Calendar (D11): the calendar year unless ml.yml sets fiscal years
    parts: Mapping[str, Any] = field(default_factory=dict, compare=False)  # part -> parts.ResolvedPart (D21)
    dbt: Mapping[str, Any] = field(default_factory=dict, compare=False)  # dbt: target, vars, version_check (ml init)
    title: str = ""  # what people see on the page: ml.yml's title:, else the name made readable

    def __post_init__(self) -> None:
        if not self.title:
            object.__setattr__(self, "title", friendly_title(self.name))
        if self.catalog_file is None:
            object.__setattr__(self, "catalog_file", self.root / "catalog.yml")
        if self.plans is None:
            object.__setattr__(self, "plans", self.root / "plans")
        if self.calendar is None:
            from .calendar import CALENDAR

            object.__setattr__(self, "calendar", CALENDAR)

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
    def adopted(self) -> bool:
        """A dbt project people already had, which ml works beside (`ml init` writes
        profiles: generate): ml writes nothing of its own among their files."""
        return self.profiles == "generate"

    def generated(self, kind: str) -> Path:
        """Where a build writes the dbt models it makes (`kind`: predictions, ingestion):
        pipeline/models/<kind>/, which is ml's in a project ml made. In a dbt project people
        already had, such a folder may be theirs, so ml's are under one it can't be:
        <their models folder>/ml_generated/<kind>/."""
        if not self.adopted:
            return self.pipeline / "models" / kind
        from .dbtprofile import first_path

        return self.pipeline / first_path(self.pipeline, "model-paths", "models") / OWN_MODELS / kind

    @property
    def dbt_target(self) -> Path:
        """dbt's target folder: what dbt writes while a build runs. A project ml works
        beside keeps its own target/ for its own dbt: ml's is data/dbt/target."""
        if self.adopted:
            return self.data / "dbt" / "target"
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


def friendly_title(name: str) -> str:
    """A name from code as a person would write it: "my-store" is "My Store", and so are my_store
    and myStore. A word that already has a capital stays as it is ("acme-BI" is "Acme BI",
    "YouTube" is "YouTube")."""
    words = [part for word in re.split(r"[\s_-]+", name) if word
             for part in (re.findall(r"[A-Z]?[a-z0-9]+", word) if re.fullmatch(r"[a-z][a-z0-9]+(?:[A-Z][a-z0-9]+)+", word) else [word])]
    return " ".join(word if word != word.lower() else word[:1].upper() + word[1:] for word in words) or name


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
        config = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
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
    import warnings
    from zoneinfo import available_timezones

    with warnings.catch_warnings():  # Python 3.12's zoneinfo reads tzdata's list without an encoding
        warnings.simplefilter("ignore", EncodingWarning)
        names = sorted(available_timezones())
    return suggestion(name, names)


def computer_zone(env: Mapping[str, str] | None = None) -> str:
    """This computer's IANA zone (oscompat.local_zone): TZ when it names one, else
    the system's zone, else UTC (what a server or container has)."""
    from . import oscompat

    return oscompat.local_zone(env)


# ---- finding and reading ml.yml ------------------------------------------------------


def find_project(start: Path | None = None, fetch_parts: bool = False) -> Project:
    """The project around `start` (the current folder). Commands that build or run
    the project's code pass fetch_parts=True, so parts in other repositories may be
    fetched (D21.4)."""
    here = (start or Path.cwd()).resolve()
    for folder in (here, *here.parents):
        if (folder / CONFIG_FILE).is_file():
            return load_project(folder, fetch_parts=fetch_parts)
    if (here / "dbt_project.yml").is_file():
        raise ProjectError("This is a dbt project without an ml.yml. Run ml init to use ml with it.")
    raise ProjectError(
        "No ml.yml here or in any folder above.\n"
        "Go into a project first. To start one: ml init NAME. To try ml with sample data: ml demo."
    )


def load_project(root: Path, fetch_parts: bool = False) -> Project:
    root = Path(root).resolve()
    try:
        text = (root / CONFIG_FILE).read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        raise FileError(CONFIG_FILE, 1, f"ml.yml isn't UTF-8 text (byte {error.start}). Save it as UTF-8.") from None
    config = load_yaml(text, CONFIG_FILE)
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
    title = config.get("title")
    if title is not None and (isinstance(title, bool) or not isinstance(title, (str, int, float, date)) or not str(title).strip()):
        fail("title", "title is the project's name as people read it, like My Store.")
    timezone = config.get("timezone")
    if timezone is not None and not is_zone(timezone):
        fail("timezone", f"Unknown time zone {timezone}.{zone_suggestion(str(timezone))}")

    folders: dict[str, Path] = {}
    specs = []  # parts in other repositories (D21)
    for key in FOLDERS:
        value = config.get(key, f"./{key}")
        if isinstance(value, dict):
            specs.append(_part_spec(key, value, line_of(config, key)))
            continue
        if not isinstance(value, str) or not value.strip():
            fail(key, f"{key} is a folder, like ./{key}.")
        folders[key] = root / value
    for key, kind, default in (("formats", "file", "formats.yml"), ("catalog", "file", "catalog.yml"), ("plans", "folder", "./plans")):
        if isinstance(config.get(key), dict):
            fail(key, f"{key} is a {kind} in this repository. Parts in other repositories can be "
                      "pipeline, predictions, dashboards, ingestion or queries.")
        value = config.get(key, default)
        if not isinstance(value, str) or not value.strip():
            fail(key, f"{key} is a {kind}, like {default}.")
    formats = config.get("formats", "formats.yml")
    raw_calendar = config.get("calendar")
    if raw_calendar is not None and not isinstance(raw_calendar, dict):
        fail("calendar", "calendar is a mapping, like:\n  calendar:\n    fiscal_year_starts: february")
    profiles = config.get("profiles", "pipeline")
    if profiles not in ("pipeline", "generate"):
        fail("profiles", "profiles must be pipeline (dbt reads pipeline/profiles.yml) or generate (ml writes one).")

    dbt = _dbt_settings(config.get("dbt"), line_of(config, "dbt"), profiles)
    configs, default_target = _targets(config, fail)
    warehouse = configs["local"]

    from . import calendar

    lines = raw_calendar.get("__lines__", {}) if isinstance(raw_calendar, dict) else {}
    fiscal = calendar.parse(dict(items(raw_calendar)) if raw_calendar else None, CONFIG_FILE, lines)

    resolved: dict[str, Any] = {}
    if specs:  # resolved last, once everything else in ml.yml is known to be right
        from . import parts

        lock = root / LOCK_FILE
        lock_text = lock.read_text(encoding="utf-8") if lock.is_file() else None
        _, locked = parts.parse_parts(text, lock_text)
        for spec in specs:
            part = parts.resolve(root, spec, locked.get(spec.part), os.environ, fetch_parts)
            resolved[spec.part] = part
            folders[spec.part] = part.folder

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
        catalog_file=root / config.get("catalog", "catalog.yml"),
        plans=root / config.get("plans", "./plans"),
        calendar=fiscal,
        parts=resolved,
        dbt=dbt,
        title="" if title is None else str(title).strip(),
    )


def _targets(config: dict, fail: Callable[[str, str], None]) -> tuple[dict[str, dict], str]:
    """ml.yml's warehouse:, targets: and target:, checked: every target's settings as written
    ("local" is warehouse:), and the default one's name."""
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
            elif kind == "dbt_cloud":
                _check_dbt_cloud(settings, key)
            else:
                at = line_of(settings, "type", line)
                raise FileError(CONFIG_FILE, at, f"{key} needs {TARGET_TYPES}.")
            configs[key] = settings

    default_target = config.get("target", "local")
    if not isinstance(default_target, str) or (default_target not in configs and default_target not in NAMED_TARGETS):
        names = sorted({*configs, *NAMED_TARGETS})  # as 2.1 lists them: these always work, set by variables alone
        fail("target", f"No target named {default_target} in ml.yml. Targets: {', '.join(names)}.{suggestion(str(default_target), names)}")
    return configs, default_target


def declared_target(text: str) -> dict:
    """Where ml.yml says the project builds, from the file's text alone: the default target's
    {"name", "type", "settings", "line"}. For a host, which reads ml.yml from the repository without
    the rest of the project. No variable is read, and a Snowflake target set by variables alone has
    no settings. Raises FileError at the line, as loading the project does."""
    config = load_yaml(text, CONFIG_FILE)
    if config is None:
        config = {}
    if not isinstance(config, dict):
        raise FileError(CONFIG_FILE, 1, "ml.yml holds settings, one per line, like name: my-project.")

    def fail(key: str, message: str) -> None:
        raise FileError(CONFIG_FILE, line_of(config, key), message)

    configs, name = _targets(config, fail)
    settings = configs.get(name, {"type": name})  # snowflake and dbt_cloud also work with no entry
    return {"name": name, "type": settings.get("type", "duckdb"), "line": line_of(settings),
            "settings": {key: plain(value) for key, value in items(settings) if key != "type"}}


def _dbt_settings(settings: object, line: int, profiles: str) -> dict:
    """ml.yml's dbt: for a dbt project people already had: the name models see as
    target.name, the --vars of every build, and whether dbt checks its own version."""
    if settings is None:
        return {}
    if not isinstance(settings, dict):
        raise FileError(CONFIG_FILE, line, "dbt is a mapping, like:\n  dbt:\n    vars:\n      start_date: 2024-01-01")

    def fail(key: str, message: str) -> None:
        raise FileError(CONFIG_FILE, line_of(settings, key, line), message)

    check_keys(settings, DBT_KEYS, fail)
    if profiles != "generate":
        raise FileError(CONFIG_FILE, line, "dbt: needs profiles: generate, which ml init writes for a dbt project you already have.")
    target = settings.get("target")
    if target is not None and (not isinstance(target, str) or not DBT_TARGET.match(target)):
        fail("target", "target is the output's name in your dbt profile, like dev.")
    variables = settings.get("vars")
    if variables is not None and not isinstance(variables, dict):
        fail("vars", "vars is a mapping, like vars: {start_date: 2024-01-01}.")
    for key, value in items(variables or {}):
        if key == "ml_today":
            raise FileError(CONFIG_FILE, line_of(variables, key), "ml sets ml_today itself: today, in the project's time zone.")
        _no_secret(variables, key, value, "vars")
    if "version_check" in settings and not isinstance(settings["version_check"], bool):
        fail("version_check", "version_check must be true or false.")
    return {key: plain(value) for key, value in items(settings)}


def _no_secret(mapping: dict, key: object, value: object, where: str) -> None:
    """Refuses a secret written out in ml.yml, at its line, however deep it is."""
    from .dbtprofile import without_secrets

    _, found = without_secrets({str(key): plain(value)})
    if found:
        raise FileError(CONFIG_FILE, line_of(mapping, key), f"Don't write secrets in ml.yml: {where}.{found[0]} looks like one. "
                        "Read it from a variable, like \"{{ env_var('MY_SECRET') }}\".")


def _part_spec(key: str, mapping: dict, line: int):
    """A part in another repository (D21.2), checked with its lines."""
    from .parts import PartSpec

    def fail(name: str, message: str) -> None:
        raise FileError(CONFIG_FILE, line_of(mapping, name, line), message)

    check_keys(mapping, PART_KEYS, fail)
    git = mapping.get("git")
    if git is None:
        raise FileError(CONFIG_FILE, line, f"{key} needs git:, the repository it lives in, like git: https://github.com/acme/analytics-dbt.git.")
    if not isinstance(git, str) or not _git_address(git):
        fail("git", "git must be an https or ssh address, like https://github.com/acme/analytics-dbt.git.")
    if _has_credentials(git):
        fail("git", "Don't put credentials in a git address. git uses your own sign-in (a credential helper or an SSH key).")
    refs = [name for name in ("branch", "tag", "rev") if mapping.get(name) is not None]
    if not refs:
        raise FileError(CONFIG_FILE, line, "A part in another repository needs one of branch, tag or rev. Add branch: main.")
    if len(refs) > 1:
        fail(refs[1], f"Use one of branch, tag or rev, not {refs[0]} and {refs[1]}.")
    ref_kind = refs[0]
    ref = mapping[ref_kind]
    if ref_kind == "rev":
        if not isinstance(ref, str) or not re.fullmatch(r"[0-9a-f]{40}", ref):
            fail("rev", "rev must be a full 40-character commit, like 1a2b3c4d5e6f7a8b9c0d1e2f3a4b5c6d7e8f9a0b.")
    elif not isinstance(ref, str) or not re.fullmatch(r"[A-Za-z0-9._/+@{}-]{1,200}", ref) or ref.startswith(("-", "/")) or ".." in ref:
        fail(ref_kind, f"{ref_kind} must be a {ref_kind} name, like {'main' if ref_kind == 'branch' else 'v1.4.0'}.")
    path = mapping.get("path", "")
    if path is None:
        path = ""
    if not isinstance(path, str) or "\\" in path or path.startswith("/") or ".." in path.split("/") or ":" in path:
        fail("path", "path is a folder inside that repository, written with /, like dbt/models. It can't use .. or start with /.")
    return PartSpec(part=key, git=git, ref_kind=ref_kind, ref=ref, path=path.strip("/"), line=line)


def _git_address(url: str) -> bool:
    """https://<host>/<path>, ssh://[user@]<host>[:port]/<path> or git@<host>:<path>.
    An ssh user is a plain name: one starting with - (ssh reads it as an option,
    -oProxyCommand=...) or holding $, %, braces or spaces is refused, and so is a
    path starting with -. (A user in an https address is a credential, which
    _has_credentials refuses with its own sentence.)"""
    if url.startswith("-") or any(ch.isspace() or ord(ch) < 32 for ch in url):
        return False
    host = r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?"
    path = r"[A-Za-z0-9._~+][A-Za-z0-9._~/+-]*"
    user = r"[A-Za-z0-9_][A-Za-z0-9._~-]{0,63}"
    return bool(
        re.fullmatch(rf"https://(?:[^/@]+@)?{host}(?::\d{{1,5}})?/{path}", url)
        or re.fullmatch(rf"ssh://(?:{user}(?::[^/@]*)?@)?{host}(?::\d{{1,5}})?/{path}", url)
        or re.fullmatch(rf"{user}@{host}:{path}", url)
    )


def _has_credentials(url: str) -> bool:
    """A password or token in the address: https://user:token@…, https://token@…, ssh://user:pass@…"""
    if url.startswith("https://"):
        return "@" in url.split("/", 3)[2]
    if url.startswith("ssh://"):
        return ":" in url.split("/", 3)[2].split("@")[0] if "@" in url.split("/", 3)[2] else False
    return False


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
    if extensions is not None and (not isinstance(extensions, list) or not all(
            isinstance(e, str) and e or isinstance(e, dict) and isinstance(e.get("name"), str) for e in extensions)):
        fail("extensions", "extensions is a list of DuckDB extension names, like [httpfs, spatial], or of names with where "
                           "each comes from, like {name: h3, repo: community}.")
    duck_settings = settings.get("settings")
    if duck_settings is not None:
        if not isinstance(duck_settings, dict):
            fail("settings", "settings is a mapping of DuckDB settings, like memory_limit: 4GB.")
        for key, value in items(duck_settings):
            if not isinstance(key, str) or isinstance(value, (dict, list)):
                raise FileError(CONFIG_FILE, line_of(duck_settings, key), f"{key} needs one value, like memory_limit: 4GB.")
            _no_secret(duck_settings, key, value, "settings")
    sources = settings.get("sources_from")
    if sources is not None and (not isinstance(sources, str) or not sources.strip()):
        fail("sources_from", "sources_from is your own DuckDB file, which ml only reads, like jaffle_shop.duckdb.")
    profile = settings.get("profile")
    if profile is not None:
        if not isinstance(profile, dict):
            fail("profile", "profile holds other settings of your dbt profile, like profile: {schema: analytics}.")
        for key, value in items(profile):
            if key in PROFILE_KEYS_ELSEWHERE:
                raise FileError(CONFIG_FILE, line_of(profile, key), f"{key} goes under {name}: itself, not under profile:.")
            _no_secret(profile, key, value, "profile")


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
    for key in ("atomic", "keep_previous"):  # D23.2
        if key in settings and not isinstance(settings[key], bool):
            fail(key, f"{key} must be true or false.")
    if "schema_suffix" in settings and settings["schema_suffix"] not in ("none", "user"):  # D22.7
        fail("schema_suffix", "schema_suffix must be none or user (adds _<YOUR NAME> to the schema).")
    raw_from = settings.get("raw_from")
    if raw_from is not None and (not isinstance(raw_from, str) or not SNOWFLAKE_NAME.match(raw_from)):
        fail("raw_from", "raw_from is the schema whose ingested data this target reads, like ML_PROD, without quotes.")


def _check_dbt_cloud(settings: dict, name: str) -> None:
    """A dbt Cloud Semantic Layer target (Part 12, NEW-1.3)."""

    def fail(key: str, message: str) -> None:
        raise FileError(CONFIG_FILE, line_of(settings, key), message)

    for key, _ in items(settings):
        if key == "token" or key in SECRETS:
            fail(key, "Don't write secrets in ml.yml. Set DBT_CLOUD_TOKEN in your environment instead.")
    check_keys(settings, DBT_CLOUD_KEYS, fail)
    for key in ("host", "discovery_host"):
        value = settings.get(key)
        if value is not None and (not isinstance(value, str) or not HOST_NAME.match(value)):
            fail(key, HOST_MESSAGE if key == "host" else HOST_MESSAGE.replace("host must", "discovery_host must").replace(
                "semantic-layer.cloud.getdbt.com", "metadata.cloud.getdbt.com"))
    environment = settings.get("environment_id")
    if environment is not None and (not isinstance(environment, int) or isinstance(environment, bool)
                                    or not 1 <= environment <= MAX_ENVIRONMENT_ID):
        fail("environment_id", "environment_id is the number of the dbt Cloud environment to read, like 123456.")


def _check_number(settings: dict, key: str, low: int, high: int, fail) -> None:
    value = settings.get(key)
    if value is not None and (not isinstance(value, int) or isinstance(value, bool) or not low <= value <= high):
        fail(key, f"{key} must be a whole number from {low} to {high}.")
