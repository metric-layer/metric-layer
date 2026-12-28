"""`ml init [NAME|PATH]`: a project of your own. In an empty folder, or with a new name, it starts
one from nothing (scaffold.new). Otherwise it puts ml beside a dbt project people already have
(docs/dbt.md), which is the rest of this file.

It reads the project the way dbt does, says every file it will write, and writes only new
ones: ml.yml, data/.gitignore and, with --dashboards, dashboards/overview.yml. Nothing in
the dbt project is changed or moved. Two gaps stop metrics from working, and for each it
offers a new file in the project's models folder, written only on a yes (or --yes):

- metrics without a time spine, which dbt itself refuses;
- models without metrics: a first semantic model from one of them.

How it works: the ml.yml it is about to write goes into a temporary folder first, where ml's
own reader checks it and `dbt parse` runs with the profile a build would use, so what it
reports is what ml build will meet, and nothing is written until the project has been read.

What ml.yml says, and how a build uses it, is in existing.py and project.py.
"""

from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Mapping

from . import dbtprofile, existing
from .files import ProjectError, UsageError
from .project import friendly_title
from .scaffold import is_empty, new

DOCS = "https://github.com/metric-layer/metric-layer/blob/main/docs/dbt.md"
CONFIG = "ml.yml"
# The folders and files of an ml project, besides ml.yml. If the folder already uses one of
# these names for something else, ml's files go in a folder of their own.
OWN_FOLDERS = ("data", "dashboards", "predictions", "ingestion", "queries", "plans")
OWN_FILES = ("jobs.yml", "formats.yml", "catalog.yml")
HOMES = ("ml", "metric-layer")
SKIPPED = {"dbt_packages", "dbt_modules", "node_modules", "target", "logs", "venv", "env", "site-packages"}
NO_SPINE = "requires a time spine model"
WRONG_VERSION = "This version of dbt is not supported"
MISSING_VARIABLE = re.compile(r"Env var required but not provided: '([^']+)'")
SPINE_SQL = """\
-- One row per day, which dbt's metrics need to count days with no data. Written by ml init.
{{ config(materialized='table') }}

with days as (
    {{ dbt.date_spine('day', "cast('2015-01-01' as date)", "cast('2036-01-01' as date)") }}
)

select cast(date_day as date) as date_day from days
"""
SPINE_YML = """\
# Tells dbt that metricflow_time_spine has one row per day. Written by ml init.
models:
  - name: metricflow_time_spine
    description: One row per day, for metrics over time.
    time_spine:
      standard_granularity_column: date_day
    columns:
      - name: date_day
        granularity: day
"""


@dataclass
class Plan:
    """What ml init found and will write."""

    home: Path  # where ml.yml goes
    folder: Path  # the dbt project
    config: dict  # dbt_project.yml
    profile: dbtprofile.Profile
    vars: dict = field(default_factory=dict)
    version_check: bool = True
    sources_from: str | None = None  # their own DuckDB file, as ml.yml names it
    own_path: Path | None = None  # the same file, resolved
    left_out: list[str] = field(default_factory=list)  # settings not copied: secrets written out
    exports: list[tuple[str, str]] = field(default_factory=list)  # (variable to set, what it holds)
    notes: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return str(self.config.get("name") or self.folder.name)

    @property
    def models_folder(self) -> Path:
        paths = self.config.get("model-paths") or ["models"]
        return self.folder / str(paths[0] if isinstance(paths, list) else paths)


# ---- where --------------------------------------------------------------------------------


def find_dbt_project(root: Path, given: str | None) -> Path:
    """The dbt project's folder: PATH, else here, else the only one just below."""
    if given is not None:
        folder = Path(os.path.abspath(root / Path(given).expanduser()))
        if folder.name == "dbt_project.yml":
            folder = folder.parent
        if (folder / CONFIG).is_file():
            raise ProjectError(f"{given} is an ml project already. Go there (cd {given}) and run ml build.")
        if not (folder / "dbt_project.yml").is_file():
            raise ProjectError(f"There's no dbt_project.yml in {given}, and it isn't an empty folder. Give your dbt project's "
                               "folder, or a new name to start a project from nothing.")
        return folder
    if (root / "dbt_project.yml").is_file():
        return root
    below = sorted(path.parent for path in root.glob("*/dbt_project.yml")
                   if path.parent.name not in SKIPPED and not path.parent.name.startswith("."))
    if len(below) == 1:
        return below[0]
    if below:
        names = [path.name for path in below]
        raise ProjectError(f"There are {len(below)} dbt projects here: {existing.listed(names)}. "
                           f"Name one: ml init {names[0]}")
    for parent in root.parents:
        if (parent / "dbt_project.yml").is_file():
            raise ProjectError(f"The dbt project is in {parent}. Go there first (cd {parent}), then run ml init.")
    raise ProjectError("This folder isn't empty, and there's no dbt project in it (no dbt_project.yml).\n"
                       "To start a new project, name a folder for it: ml init NAME.\n"
                       "To use ml with your dbt project, go to its folder, or name it: ml init PATH.")


def new_folder(root: Path, given: str | None) -> Path | None:
    """Where a new project goes: PATH when it isn't there yet or is empty, else here when this
    folder is empty. None when there's a dbt project to use, or something in the way."""
    if given is None:
        around = any((folder / "dbt_project.yml").is_file() for folder in (root, *root.parents))
        return root if not around and is_empty(root) else None
    folder = Path(os.path.abspath(root / Path(given).expanduser()))
    if folder.is_dir():
        return folder if is_empty(folder) else None
    if folder.exists():
        return None
    if not folder.parent.is_dir():
        raise ProjectError(f"There's no folder {shown(folder.parent, root)}, so {given} can't go in it.")
    return folder


# ml init's flags that say how to read a dbt project.
THEIR_FLAGS = {"dashboards": "--dashboards", "duckdb": "--duckdb", "profiles_dir": "--profiles-dir", "profile": "--profile",
               "dbt_target": "--target", "vars": "--vars"}


def _start(folder: Path, args: Any) -> None:
    used = [flag for name, flag in THEIR_FLAGS.items() if getattr(args, name)]
    if used:
        where = args.path or "this folder"
        raise UsageError(f"{used[0]} is for a dbt project you already have, and there's none in {where}. "
                         "Go to its folder, or name it: ml init PATH.")
    new(folder, git=args.git, dbt_cloud=args.dbt_cloud)


def _taken(root: Path, theirs: list[Path]) -> list[str]:
    """Names an ml project needs that this folder already uses, or will once the databases of
    the project's profile (`theirs`) are there: ml builds data/warehouse.duckdb, and theirs may
    be called just that."""
    found = []
    for name in OWN_FOLDERS:
        path = root / name
        if any(each.is_relative_to(path) for each in theirs):
            found.append(f"{name}/")
            continue
        if path.is_dir() and any(not each.name.startswith(".") for each in path.iterdir()) or path.is_file():
            found.append(f"{name}/")
    return found + [name for name in OWN_FILES if (root / name).exists()]


def check_new(root: Path) -> None:
    """Refuses a project that has an ml.yml."""
    for path in (root, *(root / name for name in HOMES)):
        if (path / CONFIG).exists():
            shown = CONFIG if path == root else f"{path.name}/{CONFIG}"
            raise ProjectError(f"{shown} already exists, so this project is set up. Edit it, or delete it and run ml init again.")


def find_home(root: Path, theirs: list[Path]) -> tuple[Path, list[str]]:
    """Where ml.yml goes: here, or a new folder beside the project's own when this one
    already uses names ml needs."""
    taken = _taken(root, theirs)
    if not taken:
        return root, []
    for name in HOMES:
        path = root / name
        if not path.exists():
            return path, taken
    raise ProjectError(f"This folder already uses {existing.listed(taken)}, names ml needs, and {' and '.join(HOMES)} too. "
                       "Make an empty folder for ml, go there, and run ml init with the path to the dbt project.")


def shown(path: Path, root: Path) -> str:
    """A path as people here would type it."""
    try:
        text = Path(os.path.relpath(path, root)).as_posix()
    except ValueError:  # another drive (Windows)
        return path.as_posix()
    return path.as_posix() if text.startswith("../../..") else text


def _folder(path: Path, home: Path) -> str:
    text = shown(path, home)
    return "./" if text == "." else text if text.startswith(("../", "/")) or ":" in text else f"./{text}"


# ---- ml.yml ---------------------------------------------------------------------------------


def _scalar(value: object) -> str:
    """One YAML value on one line; text with template marks in double quotes, as dbt writes it."""
    import yaml

    if isinstance(value, str) and dbtprofile.has_jinja(value):
        return json.dumps(value, ensure_ascii=False)
    return yaml.safe_dump(value, default_flow_style=True, width=10_000, allow_unicode=True).strip().removesuffix("...").strip()


def _block(value: Mapping, indent: int) -> str:
    """A mapping as indented YAML."""
    import yaml

    class Dumper(yaml.SafeDumper):
        pass

    Dumper.add_representer(str, lambda dumper, text: dumper.represent_scalar(
        "tag:yaml.org,2002:str", text, style='"' if "{{" in text else None))
    text = yaml.dump(dict(value), Dumper=Dumper, sort_keys=False, width=10_000, allow_unicode=True)
    return "".join(f"{' ' * indent}{line}\n" for line in text.splitlines())


def config_text(plan: Plan, zone: str, *, pipeline: str | None = None, sources: str | None = None) -> str:
    """ml.yml. `pipeline` and `sources` replace the two paths, for the trial copy."""
    lines = [
        "# Written by ml init. ml works beside your dbt project and never changes its files.",
        f"# What each setting does: {DOCS}",
        "version: 1",
        f"name: {_scalar(plan.name)}",
        f"title: {_scalar(friendly_title(plan.name))}   # what people see at the top of the page",
        f"timezone: {zone}   # \"today\" for date ranges",
        "",
        f"pipeline: {_scalar(pipeline or _folder(plan.folder, plan.home))}   # your dbt project",
        "profiles: generate   # ml writes a dbt profile of its own for each build, in data/dbt/",
    ]
    dbt = []
    if plan.profile.path is not None:
        dbt.append(f"  target: {_scalar(plan.profile.output)}   # what your models see as target.name")
    if plan.vars:
        dbt += ["  vars:", _block(plan.vars, 4).rstrip("\n")]
    if not plan.version_check:
        wanted = _version_wanted(plan.config)
        dbt.append(f"  version_check: false   # your project asks for dbt {wanted}; ml runs {_dbt_version()}")
    if dbt:
        lines += ["dbt:", *dbt]
    lines.append("")
    lines += _duckdb_lines(plan, sources) if plan.profile.type == "duckdb" else _snowflake_lines(plan)
    return "\n".join(lines) + "\n"


def _duckdb_lines(plan: Plan, sources: str | None) -> list[str]:
    values, raw = plan.profile.values, plan.profile.raw
    lines = ["warehouse:   # ml builds into a file of its own", "  type: duckdb", "  path: data/warehouse.duckdb"]
    threads = values.get("threads")
    if isinstance(threads, int) and not isinstance(threads, bool) and 1 <= threads <= 64:
        lines.append(f"  threads: {threads}")
    own = sources or plan.sources_from
    if own:
        lines.append(f"  sources_from: {_scalar(own)}   # your own database: ml reads your raw tables there and never writes to it")
    extensions, plan.left_out = dbtprofile.without_secrets(raw.get("extensions") or [], "extensions",
                                                           dbtprofile.SAFE_KEYS | {"extensions"})
    if extensions:
        lines.append(f"  extensions: {_scalar(extensions)}")
    settings, left_out = dbtprofile.without_secrets(raw.get("settings") or {}, "settings", dbtprofile.SAFE_SETTINGS)
    plan.left_out += left_out
    if settings:
        lines += ["  settings:", _block(settings, 4).rstrip("\n")]
    rest, left_out = dbtprofile.without_secrets(_rest(plan.profile), "", dbtprofile.SAFE_KEYS)
    plan.left_out += left_out
    if rest:
        lines += ["  profile:   # the rest of your dbt profile, for dbt", _block(rest, 4).rstrip("\n")]
    return lines


# Settings of a DuckDB profile that ml.yml has its own keys for, or that say which file dbt
# writes: ml's builds always write ml's file.
NOT_COPIED = ("type", "path", "threads", "extensions", "settings", "database", "keep_open", "is_ducklake", "motherduck_token")


def _rest(profile: dbtprofile.Profile) -> dict:
    rest = {key: value for key, value in profile.raw.items() if key not in NOT_COPIED}
    if rest.get("schema") == "main":
        rest.pop("schema")
    own = _attached_database(profile)
    if own is not None and rest.get("attach"):
        rest["attach"] = [entry for entry in rest["attach"] if entry != own]
        if not rest["attach"]:
            rest.pop("attach")
    return rest


def _attached_database(profile: dbtprofile.Profile) -> dict | None:
    """The attachment dbt builds into, when the profile's `database` names one (`path: ":memory:"`
    with the real file attached): that file is the project's own, not one more to read."""
    name = profile.values.get("database")
    for raw, value in zip(profile.raw.get("attach") or [], profile.values.get("attach") or []):
        if name and isinstance(value, Mapping) and str(value.get("alias") or "") == str(name):
            return raw
    return None


SNOWFLAKE_FIELDS = ("account", "user", "role", "warehouse", "database", "schema")
METHODS = {"snowflake_jwt": "key_pair", "oauth": "oauth", "programmatic_access_token": "pat", "workload_identity": "workload_identity"}


def _snowflake_lines(plan: Plan) -> list[str]:
    from .project import SNOWFLAKE_NAME

    profile = plan.profile
    lines = ["targets:", "  snowflake:", "    type: snowflake"]
    plan.exports, plan.notes = [], []
    for key in SNOWFLAKE_FIELDS:
        variable, wanted = profile.variable(key), f"SNOWFLAKE_{key.upper()}"
        value = profile.values.get(key)
        if key == "schema":
            if isinstance(value, str) and SNOWFLAKE_NAME.match(value):
                lines.append(f"    schema: {value}_ML   # beside your own {value}, which ml never builds into")
                if variable:
                    lines[-1] = f"    schema: {value}_ML   # a schema of ml's own; your dbt profile reads its schema from {variable}"
            else:
                lines.append("    schema: DBT_ML   # a schema of ml's own")
            continue
        if variable or dbtprofile.has_jinja(profile.raw.get(key)):
            lines.append(f"    # {key}: from {wanted} in your environment")
            if variable != wanted:
                plan.exports.append((wanted, f'"${variable}"' if variable else f"your {key}"))
            elif value is None:
                plan.exports.append((wanted, f"your {key}"))
        elif value is not None:
            lines.append(f"    {key}: {_scalar(str(value))}")
    method = _method(plan)
    if method:
        lines.append(f"    authenticator: {method}")
    threads = profile.values.get("threads")
    if isinstance(threads, int) and not isinstance(threads, bool) and 1 <= threads <= 64:
        lines.append(f"    threads: {threads}")
    lines += ["    # Secrets are never written here: ml reads them from SNOWFLAKE_* variables.", "target: snowflake"]
    return lines


def _method(plan: Plan) -> str:
    """The sign-in method of a Snowflake profile, in ml's words, and the variables it needs."""
    raw, values = plan.profile.raw, plan.profile.values
    named = str(values.get("authenticator") or "").lower()

    def secret(key: str, wanted: str, what: str) -> None:
        variable = plan.profile.variable(key)
        if variable != wanted or not os.environ.get(wanted):
            plan.exports.append((wanted, f'"${variable}"' if variable and variable != wanted else what))

    if named in ("externalbrowser", "username_password_mfa"):
        how = "through the browser" if named == "externalbrowser" else "with a password and a second step"
        plan.notes.append(f"Your profile signs in {how}, which ml can't do yet. Use a key pair or a token for ml "
                          "(docs/snowflake.md).")
        plan.exports.append(("SNOWFLAKE_PRIVATE_KEY_PATH", "/path/to/your_key.p8"))
        return "key_pair"
    if "private_key" in raw or "private_key_path" in raw or named == "snowflake_jwt":
        if "private_key_path" in raw or "private_key" not in raw:
            secret("private_key_path", "SNOWFLAKE_PRIVATE_KEY_PATH", "/path/to/your_key.p8")
        else:
            secret("private_key", "SNOWFLAKE_PRIVATE_KEY", "your private key")
        if raw.get("private_key_passphrase"):
            secret("private_key_passphrase", "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE", "its passphrase")
        return "key_pair"
    if named in METHODS:
        if named != "workload_identity":
            secret("token", "SNOWFLAKE_TOKEN", "your token")
        else:
            plan.exports.append(("SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER", "AWS, AZURE, GCP or OIDC"))
        return METHODS[named]
    secret("password", "SNOWFLAKE_PASSWORD", "your password")
    return "password"


def _version_wanted(config: Mapping) -> str:
    wanted = config.get("require-dbt-version")
    return ", ".join(str(each) for each in wanted) if isinstance(wanted, list) else str(wanted or "another version")


def _dbt_version() -> str:
    from importlib.metadata import version

    return version("dbt-core")


# ---- their own DuckDB file --------------------------------------------------------------------


def their_databases(folder: Path, profile: dbtprofile.Profile) -> list[Path]:
    """Every DuckDB file a DuckDB profile names: the one dbt builds, and the attached ones."""
    if profile.type != "duckdb":
        return []
    entries = [entry for entry in profile.values.get("attach") or [] if isinstance(entry, Mapping)]
    paths = [str(value) for value in (profile.values.get("path"), *(entry.get("path") for entry in entries)) if value]
    return [Path(os.path.abspath(folder / Path(path).expanduser())) for path in paths if ":" not in path[2:] and path[0] != ":"]


def _own_database(plan: Plan, root: Path) -> None:
    """Fills sources_from and own_path from a DuckDB profile's path."""
    raw, values = plan.profile.raw.get("path"), plan.profile.values.get("path")
    attached = _attached_database(plan.profile)
    if attached is not None:
        index = (plan.profile.raw.get("attach") or []).index(attached)
        raw, values = attached.get("path"), plan.profile.values["attach"][index].get("path")
    path = str(values or ":memory:")
    if path.startswith(("md:", "motherduck:")) or plan.profile.values.get("motherduck_token"):
        raise ProjectError("This dbt project builds in MotherDuck, which ml can't read yet. ml works with DuckDB files and Snowflake.")
    if path.startswith("ducklake:") or plan.profile.values.get("is_ducklake"):
        raise ProjectError("This dbt project builds in DuckLake, which ml can't read yet. ml works with DuckDB files and Snowflake.")
    if path == ":memory:" or path.startswith(":memory:"):
        return
    resolved = Path(os.path.abspath(plan.folder / Path(path).expanduser()))
    if dbtprofile.looks_secret("path", raw):
        plan.notes.append("The path of your DuckDB file looks like it holds a secret, so it isn't in ml.yml. Add it as "
                          "sources_from under warehouse:, read from a variable.")
        return
    plan.own_path = resolved
    if dbtprofile.has_jinja(raw) and Path(path).is_absolute():
        plan.sources_from = str(raw)  # a place that differs by machine stays a variable
    elif resolved.is_relative_to(root) or plan.folder.parent in resolved.parents:
        plan.sources_from = Path(os.path.relpath(resolved, plan.home)).as_posix()
    else:
        plan.sources_from = resolved.as_posix()


# ---- reading the project ------------------------------------------------------------------------


@dataclass
class Read:
    """The project as dbt and ml's engine read it."""

    manifest: dict
    semantic: dict
    compiles: list[str] = field(default_factory=list)
    broken: dict[str, str] = field(default_factory=dict)  # metric -> why it doesn't compile
    info: dict[str, Any] = field(default_factory=dict)  # metric -> engine.MetricInfo
    sql: dict[str, str] = field(default_factory=dict)  # metric -> its SQL, by its finest grain

    def count(self, kind: str, package: str | None = None) -> int:
        return sum(1 for node in (self.manifest.get("nodes") or {}).values() if node.get("resource_type") == kind
                   and (package is None or node.get("package_name") == package))


class NoTimeSpine(ProjectError):
    """dbt read the metrics and found no time spine."""


class Trial:
    """The ml project about to be written, in a temporary folder, to read the dbt project with."""

    def __init__(self, plan: Plan, zone: str, folder: Path):
        self.plan, self.zone, self.folder = plan, zone, folder

    def _context(self):
        from .project import load_project

        plan = self.plan
        own = plan.own_path.as_posix() if plan.sources_from and plan.own_path else None
        (self.folder / CONFIG).write_text(config_text(plan, self.zone, pipeline=plan.folder.as_posix(), sources=own),
                                          encoding="utf-8", newline="\n")
        project = load_project(self.folder)
        target = project.target(plan.profile.type if plan.profile.type == "snowflake" else "local", env={})
        context = SimpleNamespace(project=project, target=target, today=project.today(), timezone=project.zone(), vars={},
                                  warehouse_path=None, raw_path=None)
        if target.type == "duckdb":
            context.warehouse_path, context.raw_path = target.building_warehouse, target.raw_path
            context.warehouse_path.parent.mkdir(parents=True, exist_ok=True)
        else:  # dbt parse signs in nowhere: placeholders stand in for what isn't set
            from .snowflake import dbt_env
            from .targets import SnowflakeSettings

            known = {key: str(target.settings.get(key) or plan.profile.values.get(key) or "placeholder") for key in SNOWFLAKE_FIELDS}
            context.settings = SnowflakeSettings(**known, authenticator="password", password="placeholder")
            context.dbt_env = lambda env: dbt_env(context.settings, env)
        return context

    def install_packages(self) -> bool:
        from . import dbtsteps

        context = self._context()
        if not dbtsteps.deps_needed(context.project):
            return False
        print("  Your dbt packages aren't installed here yet. Running dbt deps, which fills "
              f"{shown(dbtsteps._install_path(context.project), Path.cwd())}/ …", flush=True)
        self._try(lambda context: dbtsteps.ensure_deps(context, lambda line: print(line, flush=True)))
        return True

    def _try(self, action):
        """Runs dbt, once more without its version check when that is what stopped it."""
        try:
            return action(self._context())
        except ProjectError as error:
            if WRONG_VERSION not in str(error) or not self.plan.version_check:
                raise
            self.plan.version_check = False
            return action(self._context())

    def read(self) -> Read:
        return self._try(self._read)

    def _read(self, context) -> Read:
        from . import dbtsteps
        from .dbt import DbtError

        run = dbtsteps._dbt(context, ["parse", "--log-format", "json"], results=None)  # so errors and warnings differ
        said = _events(run.lines)
        text = "\n".join(message for _, message in said)
        if run.code != 0:
            if NO_SPINE in text:
                raise NoTimeSpine("no time spine")
            variable = MISSING_VARIABLE.search(text)
            if variable:
                raise ProjectError(f"Your dbt project reads the variable {variable.group(1)}, which isn't set here. "
                                   "Set it the way you do for dbt, then run ml init again.")
            raise DbtError("dbt can't read this project, so ml can't either. dbt says:\n" + _plain_dbt(said, self.plan.folder))
        folder = context.project.dbt_target
        return Read(manifest=_json(folder / "manifest.json"), semantic=_json(folder / "semantic_manifest.json"))

    def compile(self, read: Read) -> None:
        """Compiles every metric to SQL, without a warehouse, and notes the ones that don't."""
        from .engine import Engine
        from .warehouse import empty_warehouse

        count = len(read.semantic.get("metrics") or [])
        if count > 200:
            print(f"  Turning your {count:,} metrics into SQL, to see that each one works …", flush=True)
        engine = Engine(self.folder / "data" / "dbt" / "target" / "semantic_manifest.json", empty_warehouse())
        read.info = dict(engine.metrics)
        for name in engine.metrics:
            try:
                [read.sql[name]] = engine.sql([name], [f"metric_time__{engine.min_grain(name)}"])
                read.compiles.append(name)
            except ProjectError as error:
                read.broken[name] = str(error).strip().splitlines()[0]


def _json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


# dbt prints the whole entry it refused, as Python: only the file, the name and the setting help.
REFUSED = re.compile(r"Invalid (\w+?)s? config given in FilePath\(searched_path='([^']*)', relative_path='([^']*)'.*?"
                     r"'name': '([^']*)'.* - at path \[([^\]]*)\]: (.*)", re.S)


def _refused(text: str) -> str | None:
    """The sentence for YAML this dbt doesn't take, often because the project runs a newer one."""
    found = REFUSED.search(text)
    if found is None:
        return None
    kind, searched, file, name, path, _ = found.groups()
    settings = [part for part in re.findall(r"'([^']+)'", path) if not part.isdigit()]
    where = f": {'.'.join(settings)}" if settings else ""
    return (f"{searched}/{file}\nThe {kind} {name}{where} isn't written the way dbt {_dbt_version()}, which ml runs, expects.\n"
            "If your project builds with a newer dbt (dbt 2, or Fusion), it may use a setting that dbt 1 doesn't have.")


MACRO_IN_YAML = re.compile(r"Could not render (.+): '(\w+)' is undefined", re.S)


def _macro_in_yaml(text: str, folder: Path) -> str | None:
    """The sentence for a project's own macro called in its YAML, which dbt 1 can't do. dbt
    doesn't say where, so ml looks for it."""
    found = MACRO_IN_YAML.search(text)
    if found is None:
        return None
    macro, places = found.group(2), []
    for path in sorted([*folder.rglob("*.yml"), *folder.rglob("*.yaml")]):
        if SKIPPED & set(path.relative_to(folder).parts):
            continue
        try:
            lines = path.read_text(encoding="utf-8").splitlines()
        except (OSError, UnicodeDecodeError):
            continue
        places += [f"{path.relative_to(folder).as_posix()}, line {number}" for number, line in enumerate(lines, 1)
                   if re.search(rf"\{{\{{.*\b{macro}\(", line)]
    where = f"{places[0]}\n" if places else ""
    more = f" ({len(places)} places in all)" if len(places) > 1 else ""
    return (f"{where}This YAML calls the macro {macro}{more}. dbt {_dbt_version()}, which ml runs, takes macros only in SQL files.\n"
            "If your project builds with a newer dbt (dbt 2, or Fusion), that one may allow it.")


def _events(lines: list[str]) -> list[tuple[str, str]]:
    """dbt's JSON log as (level, message); a line that isn't JSON (Python's own) as it is."""
    found = []
    for line in lines:
        try:
            info = json.loads(line)["info"]
            found.append((str(info.get("level")), str(info.get("msg"))))
        except (ValueError, KeyError, TypeError, AttributeError):
            found.append(("", line))
    return found


def _plain_dbt(said: list[tuple[str, str]], folder: Path) -> str:
    """dbt's error without its warnings and headings."""
    text = "\n".join(message for _, message in said)
    refused = _refused(text) or _macro_in_yaml(text, folder)
    if refused:
        return refused
    errors = [message for level, message in said if level == "error"] or [message for _, message in said][-15:]
    lines = []
    for message in errors:
        message = re.sub(r"^(?:\x1b\[\d+m|\[(?:\x1b\[\d+m)?(?:WARNING|ERROR)(?:\x1b\[0m)?\]:|Encountered an error:|\s)+", "", message)
        lines += [line for line in message.splitlines() if line.strip()]
    if "Semantic Manifest validation failed." in text:  # dbt says this last, after what is wrong
        lines = [line for line in lines if line.strip() not in ("Parsing Error", "Semantic Manifest validation failed.")]
        lines.insert(0, f"dbt {_dbt_version()}, which ml runs, finds {_count(len(lines), 'mistake')} in the semantic models and metrics:")
    return "\n".join(lines[:20])[:3000]


# ---- the gaps: no time spine, no metrics ----------------------------------------------------------


def _ask(question: str, args: Any) -> str:
    """The answer to a question, "yes" with --yes, and "" when nobody can answer."""
    if getattr(args, "yes", False):
        return "yes"
    if not (sys.stdin is not None and sys.stdin.isatty()):
        return ""
    try:
        return input(f"  {question} ").strip()
    except EOFError:
        return ""


def _said_yes(answer: str) -> bool:
    return answer.lower() in ("y", "yes")


def _write_new(files: Mapping[Path, str], root: Path) -> None:
    """Writes files that don't exist yet, all or none."""
    for path in files:
        if path.exists() or path.is_symlink():
            raise ProjectError(f"{shown(path, root)} already exists, and ml init never overwrites a file.")
    for path, text in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "x", encoding="utf-8", newline="\n") as handle:
            handle.write(text)


def _spine_files(plan: Plan) -> dict[Path, str]:
    folder = plan.models_folder
    return {folder / "metricflow_time_spine.sql": SPINE_SQL, folder / "metricflow_time_spine.yml": SPINE_YML}


def offer_spine(plan: Plan, args: Any, root: Path) -> dict[Path, str]:
    """The files of a time spine, once someone said yes."""
    files = _spine_files(plan)
    print("\n  Your project has metrics but no time spine: a table with one row per day, which dbt needs before it reads")
    print("  any metric. ml can add one as two new files. None of your files changes.")
    for path in files:
        print(f"    {shown(path, root)}")
    if not _said_yes(_ask("Write them? [y/N]", args)):
        raise ProjectError("Without a time spine, dbt can't read the metrics, so there's nothing for ml to show yet. Nothing was written.\n"
                           "Run ml init again and answer y (or ml init --yes), or add your own: "
                           "https://docs.getdbt.com/docs/build/metricflow-time-spine")
    return files


# ---- a first semantic model, for a project without metrics ------------------------------------------

STAGING = re.compile(r"^(stg|staging|int|intermediate|base|src|raw)_")
TIME_TYPES = re.compile(r"^(date|timestamp|datetime)", re.I)
NUMBER_TYPES = re.compile(r"^(decimal|numeric|double|float|real|number|(u|big|small|tiny|huge)?int)", re.I)
TEXT_TYPES = re.compile(r"^(varchar|text|string|char|bool|enum)", re.I)
KEY_NAME = re.compile(r"(^|_)(id|key|sk|pk|fk|uuid|hash|zip|phone|year|month|day|number|no|num|index|rank|row)$", re.I)


def _snake(column: str) -> str:
    """OrderDate and "Order Date" as order_date."""
    return re.sub(r"[^a-z0-9]+", "_", re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", column).lower()).strip("_")


@dataclass
class Table:
    """A model a first semantic model could come from, with its columns."""

    name: str
    columns: dict[str, str]  # name -> type
    distinct: dict[str, int] = field(default_factory=dict)  # text columns -> how many values
    unique: str | None = None  # a column with a different value on every row

    @property
    def time(self) -> str | None:
        times = [name for name, kind in self.columns.items() if TIME_TYPES.match(kind)]
        best = [name for name in times if re.search(r"(order|creat|occur|event|start|sold|paid)", name, re.I)]
        return (best or times or [None])[0]

    @property
    def numbers(self) -> list[str]:
        found = [name for name, kind in self.columns.items() if NUMBER_TYPES.match(kind) and not KEY_NAME.search(_snake(name))]
        words = existing.MONEY_WORDS | {"quantity", "qty", "units", "total", "value", "subtotal"}
        return sorted(found, key=lambda name: not (set(_snake(name).split("_")) & words))[:3]


def candidates(plan: Plan, read: Read) -> list[Table]:
    """Models with a date and something to count, the likeliest facts first."""
    nodes = [node for node in (read.manifest.get("nodes") or {}).values()
             if node.get("resource_type") == "model" and node.get("package_name") == plan.name
             and (node.get("config") or {}).get("materialized") != "ephemeral"]
    known: dict[tuple[str, str], Table] = {}
    if plan.own_path is not None and plan.own_path.is_file():
        from .warehouse import describe_tables

        found = describe_tables(plan.own_path, [(str(n.get("schema")), str(n.get("alias") or n.get("name"))) for n in nodes])
        known = {key: Table(key[1], *facts) for key, facts in found.items()}
    tables = []
    children = read.manifest.get("child_map") or {}
    for node in nodes:
        table = known.get((str(node.get("schema")).lower(), str(node.get("alias") or node.get("name")).lower()))
        if table is None:
            columns = {name: str(column.get("data_type") or "") for name, column in (node.get("columns") or {}).items()}
            table = Table(str(node["name"]), {name: kind for name, kind in columns.items() if kind})
        table.name = str(node["name"])
        if table.time is None:
            continue
        used = sum(1 for child in children.get(node.get("unique_id"), []) if child.startswith("model."))
        score = (bool(STAGING.match(table.name)), not re.match(r"^(fct|fact|f)_", table.name), not table.numbers, used, table.name)
        tables.append((score, table))
    return [table for _, table in sorted(tables, key=lambda pair: pair[0])]


def _things(name: str) -> tuple[str, str]:
    """("orders", "order") for fct_orders: what its rows are, many and one."""
    many = re.sub(r"^(fct|fact|dim|f|d|mart|rpt)_", "", name)
    one = re.sub(r"ies$", "y", many) if many.endswith("ies") else many[:-1] if many.endswith("s") and not many.endswith("ss") else many
    return many, one


# Words MetricFlow keeps for time.
RESERVED_NAMES = {"metric_time", "millisecond", "second", "minute", "hour", "day", "week", "month", "quarter", "year"}


def _names(table: Table, taken: set[str]):
    """Names MetricFlow takes for a table's columns, each once: lowercase letters, digits and
    single _, starting with a letter, and none of its own words. The column itself stays in expr."""
    _, one = _things(table.name)

    def name(column: str) -> str:
        found = _snake(column)
        if not found or found[0].isdigit() or found in RESERVED_NAMES:
            found = f"{one}_{found}".strip("_")
        base, number = found, 2
        while found in taken:
            found, number = f"{base}_{number}", number + 1
        taken.add(found)
        return found

    return name


def _expr(column: str) -> str:
    """A column as SQL: in quotes when it isn't a plain name, or is a word SQL uses."""
    from .warehouse import _RESERVED

    words = _RESERVED | {"END", "DESC", "ASC", "LIMIT", "OFFSET", "DEFAULT", "PRIMARY", "REFERENCES"}
    return column if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", column) and column.upper() not in words else '"' + column.replace('"', '""') + '"'


def semantic_text(table: Table) -> tuple[str, list[str]]:
    """A semantic model and simple metrics on a model, in the format that needs no change
    to the model's own YAML; and the metrics' names."""
    many, one = _things(table.name)
    label = many.replace("_", " ").capitalize()
    naming = _names(table, {many, one})
    time = naming(table.time)
    lines = [f"# A first semantic model and metrics on {table.name}, written by ml init. Change them as you like:",
             "# rename a metric, add one, or drop what you don't need.",
             "semantic_models:", f"  - name: {many}", f"    model: ref('{table.name}')",
             "    defaults:", f"      agg_time_dimension: {time}"]
    if table.unique:
        lines += ["    entities:", f"      - name: {one}", "        type: primary", f"        expr: {_scalar(_expr(table.unique))}"]
    else:
        lines.append(f"    primary_entity: {one}")
    lines += ["    dimensions:", f"      - name: {time}", "        type: time", *_column(time, table.time),
              "        type_params:", "          time_granularity: day"]
    for name, kind in table.columns.items():
        few = 2 <= table.distinct.get(name, 0) <= 50
        if TEXT_TYPES.match(kind) and few and not re.search(r"(^|_)(id|key|uuid|hash|zip|phone)$", _snake(name)) and name != table.unique:
            called = naming(name)
            lines += [f"      - name: {called}", "        type: categorical", *_column(called, name)]
    metrics = [(many, label, "count", "1")]
    for column in table.numbers:
        plain = _snake(column)
        name = naming(plain if "_" in plain else f"total_{plain}")
        metrics.append((name, name.replace("_", " ").capitalize(), "sum", _expr(column)))
    lines.append("    measures:")
    for name, _, how, expr in metrics:
        lines += [f"      - name: {name}_measure", f"        agg: {how}", f"        expr: {_scalar(expr)}"]
    lines += ["", "metrics:"]
    for name, text, _, _ in metrics:
        lines += [f"  - name: {name}", f"    label: {text}", "    type: simple", "    type_params:", f"      measure: {name}_measure"]
    return "\n".join(lines) + "\n", [name for name, *_ in metrics]


def _column(name: str, column: str) -> list[str]:
    return [] if name == column else [f"        expr: {_scalar(_expr(column))}"]


NO_COLUMNS = ("Your project has {models} but no metrics, and ml can't suggest any: it can't see the columns of your models{why}.\n"
              "To write your first metrics yourself, see https://docs.getdbt.com/docs/build/metrics-overview, then run ml init again.")


def offer_metrics(plan: Plan, read: Read, args: Any, root: Path) -> dict[Path, str]:
    """The files of a first semantic model, for a project with models and no metrics, once
    someone said yes."""
    models = read.count("model", plan.name)
    many = f"{models} model{'s' * (models != 1)}"
    if not models:
        raise ProjectError("This dbt project has no models yet, so there's nothing to measure. Nothing was written.")
    tables = candidates(plan, read)
    if not tables:
        why = ". Run dbt build once, so they exist in your database" if plan.profile.type == "duckdb" else ""
        raise ProjectError(NO_COLUMNS.format(models=many, why=why) + "\nNothing was written.")
    spine = {} if _has_spine(read) else _spine_files(plan)
    table, by_name = tables[0], {each.name: each for each in tables}
    path = plan.models_folder / "ml_metrics.yml"
    print(f"\n  Your project has {many} but no metrics yet, which is what ml shows. ml can write a first few as")
    print(f"  {'new files' if spine else 'a new file'}. None of your files changes.")
    while True:
        text, names = semantic_text(table)
        print(f"\n    {shown(path, root)}   {existing.listed(names)}, from {table.name} by {table.time}")
        for each in spine:
            print(f"    {shown(each, root)}   one row per day, which dbt needs for metrics" if each.suffix == ".sql"
                  else f"    {shown(each, root)}")
        others = [name for name in by_name if name != table.name]
        choice = f", or another model: {existing.listed(others, 4)}" if others else ""
        answer = _ask(f"Write {'them' if spine else 'it'}? [y/N{choice}]", args)
        if answer in by_name and answer != table.name:
            table = by_name[answer]
            continue
        break
    if not _said_yes(answer):
        raise ProjectError("Without metrics there's nothing for ml to show yet. Nothing was written.\n"
                           "Run ml init again and answer y (or ml init --yes), or write your own: "
                           "https://docs.getdbt.com/docs/build/metrics-overview")
    return {path: text, **spine}


def _has_spine(read: Read) -> bool:
    for node in (read.manifest.get("nodes") or {}).values():
        if node.get("resource_type") == "model" and (node.get("time_spine") or node.get("name") == "metricflow_time_spine"):
            return True
    return False


# ---- a first dashboard -----------------------------------------------------------------------------


def overview_text(read: Read, own: Path | None = None) -> tuple[str, list[str]]:
    """dashboards/overview.yml: up to four metrics as numbers, and the first as a line. `own` is
    the project's own DuckDB file, where a metric is tried before it is chosen."""
    chosen = first_metrics(read, own)
    main = chosen[0]
    lines = ["# Your first dashboard, written by ml init from the metrics it found. Change it as you like:",
             "# ml dev shows each change when you save. Reference: "
             "https://github.com/metric-layer/metric-layer/blob/main/docs/dashboards.md",
             "version: 2", "title: Overview", "", "dates:", "  default: all", "grain:",
             f"  default: {'month' if read.info[main].base_grain in ('day', 'week', 'month', 'hour', 'minute', 'second') else read.info[main].base_grain}",
             "", "blocks:"]
    lines += [f"  - stat: {name}" for name in chosen]
    lines.append(f"  - line: {main}")
    split = _dimension(read, main)
    if split:
        lines += [f"  - bar: {main}", f"    by: {split}"]
    return "\n".join(lines) + "\n", chosen


# Metrics that measure a plan, a comparison or a helper rather than what happened.
ASIDE = {"target", "targets", "budget", "goal", "plan", "planned", "forecast", "raw", "previous", "prior", "last", "test", "tmp",
         "old", "ctl", "control", "baseline", "expected"}


def first_metrics(read: Read, own: Path | None = None, limit: int = 4) -> list[str]:
    """Metrics for a first page: money first, then counts, then ratios; no running totals
    or comparisons, none that differ only by a filter while others are left, and none that
    fails on the data the project has built."""
    from .warehouse import fails_on

    def works(name: str) -> bool:
        return own is None or not own.is_file() or fails_on(own, read.sql[name], "warehouse") is None

    ranked = []
    metrics = {str(m.get("name")): m for m in read.semantic.get("metrics") or []}
    for index, name in enumerate(read.compiles):
        info, metric = read.info[name], metrics.get(name) or {}
        params = metric.get("type_params") or {}
        if info.needs_time or info.predicted or info.kind not in ("simple", "ratio", "derived") or params.get("is_private"):
            continue
        kind = info.format if (info.meta or {}).get("format") else existing.guess_format(name, info.kind, info.agg, params.get("expr"))
        money = kind == "currency" and info.agg == "sum"
        group = 0 if money else 1 if info.agg in ("sum", "count", "count_distinct") else 2
        known = name in ("revenue", "sales", "total_revenue", "gmv", "mrr", "arr", "orders", "customers", "users")
        aside = bool(ASIDE & set(name.lower().split("_")))
        ranked.append(((aside, bool(metric.get("filter")), not known, index), group, name))
    if any(not order[0] for order, _, _ in ranked):
        ranked = [entry for entry in ranked if not entry[0][0]]
    groups: dict[int, list[str]] = {}
    for _, group, name in sorted(ranked):
        groups.setdefault(group, []).append(name)
    chosen: list[str] = []
    while len(chosen) < limit and any(groups.values()):  # one of each kind in turn, then counts before more money
        for group in sorted(groups) if not chosen else (1, 0, 2):
            while groups.get(group) and len(chosen) < limit:
                name = groups[group].pop(0)
                if works(name):
                    chosen.append(name)
                    break
    return chosen or next(([name] for name in read.compiles if works(name)), read.compiles[:1])


def _dimension(read: Read, metric: str) -> str | None:
    """A dimension to split the first metric by: categorical, on its own semantic model or a
    joined one, by a name people group things by."""
    agg = next((m.get("type_params") or {} for m in read.semantic.get("metrics") or [] if m.get("name") == metric), {})
    own = (agg.get("metric_aggregation_params") or {}).get("semantic_model")
    measures = {str((each or {}).get("name")) for each in agg.get("input_measures") or []}
    models = read.semantic.get("semantic_models") or []
    base = next((m for m in models if m.get("name") == own or measures & {str(each.get("name")) for each in m.get("measures") or []}), None)
    if base is None:
        return None
    links = [(str(e.get("name")), base) for e in base.get("entities") or [] if e.get("type") == "primary"]
    if base.get("primary_entity"):
        links.append((str(base["primary_entity"]), base))
    foreign = {str(e.get("name")) for e in base.get("entities") or [] if e.get("type") == "foreign"}
    links += [(str(e.get("name")), m) for m in models if m is not base for e in m.get("entities") or []
              if e.get("type") in ("primary", "unique") and e.get("name") in foreign]
    good = re.compile(r"(^|_)(type|category|channel|region|country|status|segment|plan|brand|name|source|tier|city|state)$", re.I)
    found = [f"{entity}__{d.get('name')}" for entity, model in links for d in model.get("dimensions") or []
             if d.get("type") == "categorical" and good.search(str(d.get("name")))]
    return found[0] if found else None


# ---- what it says --------------------------------------------------------------------------------


def _parse_vars(text: str | None) -> dict:
    if text is None:
        return {}
    import yaml

    try:
        found = yaml.safe_load(text)
    except yaml.YAMLError:
        found = None
    if not isinstance(found, dict):
        raise UsageError("--vars takes a mapping, as dbt's does, like --vars '{start_date: 2024-01-01}'.")
    return found


def _count(number: int, word: str) -> str:
    return f"{number:,} {word}{'s' * (number != 1)}"


def _where(plan: Plan, root: Path) -> str:
    profile = plan.profile
    if profile.path is None:
        return "DuckDB, a file on this computer (--duckdb)"
    where = shown(plan.own_path, root) if plan.own_path else str(profile.values.get("database") or "in memory")
    others = f"; it also has {existing.listed(sorted(profile.others))} (ml init --target NAME)" if profile.others else ""
    return f"{dbtprofile.adapter(profile.type)}, {where} (profile {profile.name}, output {profile.output}{others})"


def _sources(plan: Plan, read: Read) -> list[str]:
    """What a DuckDB project's models read that dbt doesn't build: drops sources_from when
    there's nothing to read there, and names the tables that aren't anywhere."""
    if plan.profile.type != "duckdb":
        return []
    from .warehouse import tables_in

    own = plan.own_path
    theirs = tables_in(own) if own is not None and own.is_file() else set()
    alias = {own.stem} if own is not None else set()
    needed = existing.needed_tables(read.manifest, "warehouse", alias)
    built = existing.built_tables(read.manifest)
    if not needed and not theirs - built:
        plan.sources_from = None
        return []
    missing = {name: kind for name, kind in needed.items() if name not in theirs | built}
    if not missing:
        return []
    return existing.missing_tables(missing, shown(own, Path.cwd()) if own is not None else None,
                                   existing.disabled_seeds(read.manifest, missing)).splitlines()


def _vars(plan: Plan, read: Read) -> list[str]:
    names = existing.vars_without_values(read.manifest, plan.name, {**(plan.config.get("vars") or {}), **plan.vars})
    if not names:
        return []
    many = len(names) != 1
    return [f"Your models read the var{'s' if many else ''} {existing.listed(names)}, which {'have' if many else 'has'} no value. "
            f"Give {'them one' if many else 'it one'} in ml.yml, like:",
            "  dbt:", f"    vars: {{{names[0]}: …}}"]


def run(args: Any) -> None:
    """`ml init [NAME|PATH] [--git] [--dbt-cloud] [--dashboards] [--duckdb] [--profiles-dir DIR] [--profile NAME]
    [--target NAME] [--vars YAML] [--yes]`."""
    from .project import computer_zone

    root = Path.cwd()
    fresh = new_folder(root, args.path)
    if fresh is not None:
        _start(fresh, args)
        return
    folder = find_dbt_project(root, args.path)
    check_new(root)
    if args.git or args.dbt_cloud:
        raise UsageError(f"{'--git' if args.git else '--dbt-cloud'} is for a new project, and there's a dbt project in "
                         f"{shown(folder, root) if folder != root else 'this folder'}. To start a new one, name a folder: ml init NAME.")
    config = dbtprofile.dbt_project(folder)
    if args.duckdb and (args.profile or args.dbt_target or args.profiles_dir):
        raise UsageError("--duckdb doesn't read a profile, so leave out --profile, --target and --profiles-dir.")
    profile = dbtprofile.duckdb_only(config) if args.duckdb else dbtprofile.load(
        folder, config, profiles_dir=args.profiles_dir, profile=args.profile, target=args.dbt_target)
    home, taken = find_home(root, their_databases(folder, profile))
    plan = Plan(home=home, folder=folder, config=config, profile=profile, vars=_parse_vars(args.vars))
    if profile.type == "duckdb":
        _own_database(plan, root)
    else:
        from .warehouse import require_snowflake

        require_snowflake(build=True)
    zone = computer_zone()
    print(f"\n  ml init · {plan.name} (dbt project in {_folder(folder, root)})\n", flush=True)
    with tempfile.TemporaryDirectory(prefix="ml-init-") as scratch:
        trial = Trial(plan, zone, Path(scratch).resolve())
        trial.install_packages()
        read = _read_whole(trial, plan, args, root)
        trial.compile(read)
        if not read.compiles:
            name, why = next(iter(read.broken.items()))
            raise ProjectError(f"None of your {_count(len(read.broken), 'metric')} can be turned into SQL. The first: "
                               f"{name} ({_metric_place(read, name, plan, root)}). {why}")
        missing = _sources(plan, read) + _vars(plan, read)
        text = config_text(plan, zone)
    _report(plan, read, args, root, text, taken, missing)


def _read_whole(trial: Trial, plan: Plan, args: Any, root: Path) -> Read:
    """The project with its gaps filled, on a yes."""
    try:
        read = trial.read()
    except NoTimeSpine:
        read = _read_with(trial, offer_spine(plan, args, root), root)
    if not read.semantic.get("metrics"):
        read = _read_with(trial, offer_metrics(plan, read, args, root), root)
    return read


def _read_with(trial: Trial, files: Mapping[Path, str], root: Path) -> Read:
    """Writes new files into the project and reads it again. If dbt refuses it then, for them
    or for anything else, they go: the project is left as it was, for its own dbt too."""
    _write_new(files, root)
    try:
        read = trial.read()
    except BaseException:
        for path in files:
            path.unlink(missing_ok=True)
        raise
    print("  ✓ written\n")
    return read


def _metric_place(read: Read, name: str, plan: Plan, root: Path) -> str:
    for node in (read.manifest.get("metrics") or {}).values():
        if node.get("name") == name and node.get("original_file_path"):
            return shown(plan.folder / str(node["original_file_path"]).replace("\\", "/"), root)
    return "metrics"


def _report(plan: Plan, read: Read, args: Any, root: Path, text: str, taken: list[str], missing: list[str]) -> None:
    """Says what it found and every file it will write, writes them, and says what's next."""
    semantic = len(read.semantic.get("semantic_models") or [])
    print(f"  ✓ dbt project   {_count(read.count('model'), 'model')}, {_count(semantic, 'semantic model')}, "
          f"{_count(len(read.compiles) + len(read.broken), 'metric')}")
    print(f"  ✓ warehouse     {_where(plan, root)}")
    print(f"  ✓ metrics       {existing.listed(read.compiles)}")
    if read.broken:
        many = len(read.broken) != 1
        print(f"  ! {_count(len(read.broken), 'metric')} can't be turned into SQL, so ml will leave {'them' if many else 'it'} out")
        for name, why in list(read.broken.items())[:existing.SHOWN]:
            print(f"      {name} ({_metric_place(read, name, plan, root)}): {why}")
    if not plan.version_check:
        print(f"  ! your project asks for dbt {_version_wanted(plan.config)}; ml runs dbt {_dbt_version()}, which reads it, "
              "so ml.yml turns that check off")
    files = {plan.home / CONFIG: text}
    about = {CONFIG: "where your dbt project is, and where ml builds"}
    data = plan.home / "data" / ".gitignore"
    if not data.exists():
        files[data] = "# What ml builds: never committed. Written by ml init.\n*\n"
        about[".gitignore"] = "keeps what ml builds out of git"
    if args.dashboards:
        overview, chosen = overview_text(read, plan.own_path)
        files[plan.home / "dashboards" / "overview.yml"] = overview
        about["overview.yml"] = f"your first dashboard: {existing.listed(chosen)}"
    if taken:
        print(f"\n  Your project already uses {existing.listed(taken)} here, so ml's files go in {plan.home.name}/.")
    print("\n  Writing, and changing nothing else:")
    width = max(len(shown(path, root)) for path in files)
    for path in files:
        print(f"    {shown(path, root):<{width}}   {about[path.name]}")
    sys.stdout.flush()
    _write_new(files, root)
    print("  ✓ written")
    if plan.left_out:
        many = len(plan.left_out) != 1
        print(f"\n  Left out of ml.yml, because {'they' if many else 'it'} may be {'secrets' if many else 'a secret'}: "
              f"{existing.listed(plan.left_out, 20)}.")
        print("  If a build needs one, add it as a variable, like \"{{ env_var('MY_SECRET') }}\".")
    for note in plan.notes:
        print(f"\n  {note}")
    if plan.exports:
        print("\n  Before ml build, set these. ml never writes them to a file:")
        for variable, value in dict(plan.exports).items():
            print(f"    export {variable}={value}")
    if missing:
        print("\n  Before ml build:")
        for line in missing:
            print(f"    {line}")
    models = read.count("model")
    where = f"cd {plan.home.name}, then " if plan.home != root else ""
    print(f"\n  Next: {where}ml build (it builds your {_count(models, 'model')} into {_builds_into(plan)}), then ml dev\n")


def _builds_into(plan: Plan) -> str:
    if plan.profile.type == "duckdb":
        return "ml's own file"
    schema = plan.profile.values.get("schema")
    return f"the schema {schema}_ML" if schema else "a schema of ml's own"
