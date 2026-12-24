"""Reading a dbt project's own dbt_project.yml and profiles.yml, for `ml init`.

dbt keeps where a project builds in profiles.yml, which `ml init` reads the way dbt does:
the folder from --profiles-dir, else DBT_PROFILES_DIR, else the dbt project's own folder,
else ~/.dbt; the profile dbt_project.yml names (or --profile, DBT_PROFILE); the output
--target names (or DBT_TARGET), else the profile's `target:`.

Values may hold env_var(). Each is kept twice: as written and as rendered, because a value
that comes from a variable is never written to a file by ml: ml.yml either keeps the
env_var() expression or leaves the setting out and says so. The same goes for anything that
looks like a secret (looks_secret).

Nothing here writes, connects or runs dbt.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping

from .files import ProjectError, suggestion

SUPPORTED = ("duckdb", "snowflake")
# The adapters dbt people meet most, by the name people know them by.
ADAPTER_NAMES = {
    "bigquery": "BigQuery", "databricks": "Databricks", "postgres": "Postgres", "redshift": "Redshift",
    "spark": "Spark", "athena": "Athena", "trino": "Trino", "clickhouse": "ClickHouse", "sqlserver": "SQL Server",
    "fabric": "Microsoft Fabric", "synapse": "Azure Synapse", "sqlite": "SQLite", "mysql": "MySQL",
    "snowflake": "Snowflake", "duckdb": "DuckDB",
}
# A setting that names a secret. private_key_path names a file, but where a key is kept isn't
# for ml.yml either (project.SECRETS refuses it).
SECRET_KEY = re.compile(r"((^|_)(password|passphrase|passwd|passcode|pwd|secret|token|credentials?|pat|authorization|sas)$"
                        r"|private_key|secret_key|access_key|account_key|encryption_key|api_?key|connection_string"
                        r"|(^|_)key_id$|client_secret)", re.I)
# A secret inside a longer value: postgres://user:pass@host, password=... in a DSN, a signed address.
SECRET_TEXT = re.compile(r"(://[^/\s:@]+:[^/\s@]+@|(password|passwd|pwd|secret|token|access_?key|account_?key|api_?key|[?&;]sig)\s*="
                         r"|\bbearer\s)", re.I)
# What ml copies out of the free-form parts of a DuckDB profile when it's written out. Anything else
# there is left out and named: ml can't know which words a plugin or an extension calls its secrets.
SAFE_KEYS = frozenset("""
    path type alias read_only name module fs provider chain region scope endpoint url_style use_ssl url_compatibility_mode
    repo repository schema account_name persistent secret_provider anon region_name is_ducklake retry_attempts query_attempts
    connect_attempts retryable_exceptions use_credential_provider external_root module_paths disable_transactions table format
""".split())
SAFE_SETTINGS = frozenset("""
    memory_limit max_memory threads worker_threads external_threads temp_directory max_temp_directory_size timezone calendar
    s3_region s3_endpoint s3_url_style s3_use_ssl s3_url_compatibility_mode azure_account_name azure_endpoint
    preserve_insertion_order enable_progress_bar default_null_order null_order default_order default_collation
    extension_directory home_directory search_path schema access_mode checkpoint_threshold wal_autocheckpoint
    allow_unsigned_extensions autoinstall_known_extensions autoload_known_extensions custom_extension_repository
    http_timeout http_retries http_keep_alive enable_http_metadata_cache enable_object_cache enable_external_access
    python_scan_all_frames binary_as_string force_compression errors_as_json ieee_floating_point_ops integer_division
""".split())
JINJA = re.compile(r"\{\{|\{%|\{#")
WHOLE_VARIABLE = re.compile(
    r"""^\s*\{\{\s*env_var\(\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]\s*(?:,\s*(['"]?)([^{}]*?)\2\s*)?\)\s*(?:\|\s*\w+\s*)*\}\}\s*$""")


class MissingVariable(ProjectError):
    """The profile reads a variable that isn't set and has no default."""

    def __init__(self, name: str, where: str):
        super().__init__(f"{where} reads the variable {name}, which isn't set here. "
                         "Set it the way you do for dbt, then run ml init again.")
        self.name = name


@dataclass(frozen=True)
class Profile:
    """One output of the project's profile."""

    name: str  # the profile: shop
    output: str  # the output: dev
    type: str  # duckdb, snowflake, postgres...
    raw: Mapping[str, Any]  # the output as written, env_var() and all
    values: Mapping[str, Any]  # the output rendered
    path: Path | None  # the profiles.yml it came from; None for --duckdb
    others: Mapping[str, str] = field(default_factory=dict)  # the profile's other outputs -> their type

    def variable(self, key: str) -> str | None:
        """The variable a setting is read from, or None when it's written out."""
        value = self.raw.get(key)
        found = WHOLE_VARIABLE.match(value) if isinstance(value, str) else None
        return found.group(1) if found else None


# ---- env_var() --------------------------------------------------------------------------


def has_jinja(value: object) -> bool:
    return isinstance(value, str) and JINJA.search(value) is not None


def render(value: object, env: Mapping[str, str], where: str = "profiles.yml") -> object:
    """A profile value with its env_var() calls answered, as dbt renders profiles: numbers
    and true/false come out as such only through dbt's filters (as_number, as_bool)."""
    if isinstance(value, Mapping):
        return {key: render(item, env, where) for key, item in value.items()}
    if isinstance(value, list):
        return [render(item, env, where) for item in value]
    if not has_jinja(value):
        return value
    import jinja2
    import jinja2.sandbox

    kinds: list[str] = []

    def env_var(name: str, default: object = None) -> str:
        if name in env:
            return env[name]
        if default is None:
            raise MissingVariable(str(name), where)
        return str(default)

    def keep(kind: str):
        def remember(text: object) -> object:
            kinds.append(kind)
            return text
        return remember

    environment = jinja2.sandbox.SandboxedEnvironment(undefined=jinja2.StrictUndefined)
    environment.globals["env_var"] = env_var
    for name in ("as_number", "as_bool", "as_native", "as_text"):
        environment.filters[name] = keep(name)
    try:
        text = environment.from_string(value).render()
    except MissingVariable:
        raise
    except Exception as error:  # noqa: BLE001 (any template mistake: dbt would stop on it too)
        raise ProjectError(f"{where}: {value} can't be read ({str(error).splitlines()[0] if str(error) else error}).") from None
    if kinds and kinds[-1] in ("as_number", "as_bool", "as_native"):
        import yaml

        try:
            return yaml.safe_load(text)
        except yaml.YAMLError:
            return text
    return text


def looks_secret(key: str, value: object) -> bool:
    """A setting ml must not copy or keep in a file: a secret written out, by its name or by what
    it holds. One read with env_var() isn't, unless its default is the secret."""
    if value is None or isinstance(value, (bool, Mapping, list)) or not str(value).strip():
        return False
    if isinstance(value, str):
        variable = WHOLE_VARIABLE.match(value)
        if variable:
            return bool(variable.group(3)) and looks_secret(key, variable.group(3))
    return SECRET_KEY.search(str(key)) is not None or (isinstance(value, str) and SECRET_TEXT.search(value) is not None)


def without_secrets(value: object, path: str = "", safe: frozenset[str] | None = None) -> tuple[object, list[str]]:
    """The value less every secret written out in it, and where each was: "settings.s3_secret_access_key".
    With `safe`, text under any other key is left out too, unless it's an env_var()."""
    left_out: list[str] = []

    def refused(key: str, item: object) -> bool:
        if looks_secret(key, item):
            return True
        return (safe is not None and isinstance(item, str) and bool(item.strip()) and key.lower() not in safe
                and not WHOLE_VARIABLE.match(item))

    if isinstance(value, Mapping):
        kept = {}
        for key, item in value.items():
            here = f"{path}.{key}" if path else str(key)
            if refused(str(key), item):
                left_out.append(here)
                continue
            kept[key], more = without_secrets(item, here, safe)
            left_out += more
        return kept, left_out
    if isinstance(value, list):
        items = []
        for item in value:
            if refused(path.rsplit(".", 1)[-1], item):
                left_out.append(path)
                continue
            cleaned, more = without_secrets(item, path, safe)
            items.append(cleaned)
            left_out += more
        return items, left_out
    return value, left_out


# ---- dbt_project.yml ----------------------------------------------------------------------


def read_yaml(path: Path, shown: str) -> dict:
    import yaml

    try:
        found = yaml.safe_load(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        raise ProjectError(f"{shown} isn't UTF-8 text.") from None
    except OSError as error:
        raise ProjectError(f"{shown} can't be read ({error.strerror or error}).") from None
    except (yaml.YAMLError, ValueError) as error:
        mark = getattr(error, "problem_mark", None)
        raise ProjectError(f"{shown}{f', line {mark.line + 1}' if mark else ''}\nThis isn't valid YAML.") from None
    return found if isinstance(found, dict) else {}


def dbt_project(folder: Path) -> dict:
    return read_yaml(folder / "dbt_project.yml", "dbt_project.yml")


def first_path(folder: Path, key: str, default: str) -> str:
    """The first of dbt_project.yml's folders of a kind: model-paths, "models" by default."""
    try:
        value = dbt_project(folder).get(key)
    except ProjectError:  # dbt says what's wrong with it
        return default
    value = value[0] if isinstance(value, list) and value else value
    return value if isinstance(value, str) and value else default


# ---- profiles.yml -------------------------------------------------------------------------


def profiles_file(folder: Path, given: str | None, env: Mapping[str, str], home: Path | None = None) -> Path | None:
    """The profiles.yml dbt would read for the project in `folder`, or None."""
    chosen = given or env.get("DBT_PROFILES_DIR") or env.get("DBT_ENGINE_PROFILES_DIR")
    if chosen:
        path = Path(chosen).expanduser() / "profiles.yml"
        if not path.is_file():
            source = "--profiles-dir" if given else "DBT_PROFILES_DIR"
            raise ProjectError(f"There's no profiles.yml in {chosen} ({source}).")
        return path
    for place in (folder, (home or Path.home()) / ".dbt"):
        if (place / "profiles.yml").is_file():
            return place / "profiles.yml"
    return None


def adapter(kind: str) -> str:
    return ADAPTER_NAMES.get(kind, kind)


def load(folder: Path, config: Mapping[str, Any], env: Mapping[str, str] | None = None, *, profiles_dir: str | None = None,
         profile: str | None = None, target: str | None = None, home: Path | None = None) -> Profile:
    """The output dbt would build the project in `folder` with. Raises with a plain
    sentence when there is none, or when a variable it reads isn't set."""
    env = os.environ if env is None else env
    named = profile or env.get("DBT_PROFILE") or config.get("profile")
    path = profiles_file(folder, profiles_dir, env, home)
    if path is None:
        what = f"the profile {named}" if named else "where it builds"
        raise ProjectError(f"dbt keeps {what} in profiles.yml, and there's none in the dbt project or in ~/.dbt.\n"
                           "If the project can run on DuckDB, a file on this computer, run ml init --duckdb.\n"
                           "If you use dbt Cloud and want its metrics as they are, run ml setup NAME --dbt-cloud instead.")
    shown = _shown(path)
    if not named:
        raise ProjectError(f"dbt_project.yml has no profile:. Name one from {shown} with ml init --profile NAME.")
    document = read_yaml(path, shown)
    named = str(render(named, env, "dbt_project.yml"))
    names = [str(name) for name in document if name != "config"]
    found = document.get(named)
    if not isinstance(found, dict):
        listed = f" It has {_listed(names)}." if names else ""
        raise ProjectError(f"{shown} has no profile named {named}, which this dbt project uses.{listed}{suggestion(named, names)}\n"
                           "Name another with ml init --profile NAME, or build on DuckDB, a file on this computer, "
                           "with ml init --duckdb.")
    outputs = {str(name): output for name, output in (found.get("outputs") or {}).items() if isinstance(output, dict)}
    if not outputs:
        raise ProjectError(f"The profile {named} in {shown} has no outputs.")
    chosen = target or env.get("DBT_TARGET") or render(found.get("target"), env, shown)
    if not chosen:
        chosen = "default" if "default" in outputs or len(outputs) > 1 else next(iter(outputs))
    chosen = str(chosen)
    if chosen not in outputs:
        raise ProjectError(f"The profile {named} in {shown} has no output named {chosen}. "
                           f"It has {_listed(list(outputs))}.{suggestion(chosen, list(outputs))}")
    raw = outputs[chosen]
    kind = str(render(raw.get("type"), env, shown) or "")
    others = {name: str(output.get("type") or "") for name, output in outputs.items() if name != chosen}
    if kind not in SUPPORTED:  # before its variables are read: they don't matter then
        raise ProjectError(unsupported(named, chosen, kind, others))
    return Profile(name=named, output=chosen, type=kind, raw=raw, values=_rendered(raw, env, shown, kind), path=path,
                   others=others)


def _rendered(raw: Mapping[str, Any], env: Mapping[str, str], shown: str, kind: str) -> dict:
    """The output rendered. A Snowflake setting whose variable isn't set is left out:
    ml init says which variables to set, and secrets are never needed to read a project."""
    if kind != "snowflake":
        return render(raw, env, shown)
    values = {}
    for key, value in raw.items():
        try:
            values[key] = render(value, env, shown)
        except MissingVariable:
            continue
    return values


def unsupported(name: str, output: str, kind: str, others: Mapping[str, str]) -> str:
    """The sentence for a warehouse ml doesn't work with, naming an output it does."""
    if not kind:
        return f"The output {output} of the profile {name} has no type:."
    text = (f"This dbt project builds in {adapter(kind)} (profile {name}, output {output}). "
            f"ml works with DuckDB and Snowflake; {adapter(kind)} isn't supported yet.")
    usable = [other for other, its in others.items() if its in SUPPORTED]
    if usable:
        text += (f"\nThe same profile has {_listed([f'{other} ({adapter(others[other])})' for other in usable])}: "
                 f"to use it, run ml init --target {usable[0]}.")
    else:
        text += "\nIf the project can also run on DuckDB, a file on this computer, run ml init --duckdb."
    return text


def duckdb_only(config: Mapping[str, Any]) -> Profile:
    """`ml init --duckdb`: a plain DuckDB file, whatever the project's profile says."""
    return Profile(name=str(config.get("profile") or "ml"), output="local", type="duckdb", raw={"type": "duckdb"},
                   values={"type": "duckdb"}, path=None)


def _listed(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _shown(path: Path) -> str:
    try:
        return "~/" + path.relative_to(Path.home()).as_posix()
    except ValueError:
        return path.name
