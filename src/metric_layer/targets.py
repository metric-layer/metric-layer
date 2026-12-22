"""Targets: where a project builds, and the identity that reads it.

The target `local` is ml.yml's `warehouse:`, a DuckDB file. Other targets come
from `targets:`; `--target snowflake` also works with no entry at all, configured
only by SNOWFLAKE_* variables. One is chosen by --target, else ML_TARGET, else
ml.yml's `target:`, else local.

For a Snowflake target each setting comes from SNOWFLAKE_<SETTING> first, then
ml.yml, then the default: the environment wins, which is how a cloud environment
points the same repo at its own schema and credentials without touching the repo.
Secrets only ever come from the environment.

Each target builds into a folder of its own: data/ for local, data/targets/<name>/
otherwise. The folder holds the built metrics (semantic_manifest.json) and
build.json, which everything that serves reads.

The Snowflake half (signing in, the profile dbt reads, the dialect) is track P4's;
`SnowflakeSettings` is complete here so that the cloud can build one for its
reader identity.

A `dbt_cloud` target (Part 12, NEW-1.3) reads metrics from dbt Cloud's Semantic
Layer: `host` and `environment_id` come from DBT_CLOUD_* first, then ml.yml, and
the token only from DBT_CLOUD_TOKEN. `--target dbt_cloud` works with no entry, as
`--target snowflake` does. Its folder is data/targets/<name>/; CS1 fills it.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Literal, Mapping

from .files import ProjectError, items, plain, suggestion
from .project import AUTHENTICATORS, HOST_MESSAGE, HOST_NAME, MAX_ENVIRONMENT_ID, NAMED_TARGETS, SNOWFLAKE_NAME, TARGET_NAME

if TYPE_CHECKING:
    from .project import Project

SNOWFLAKE = "snowflake"
DUCKDB = "duckdb"
DBT_CLOUD = "dbt_cloud"
SNOWFLAKE_SETTINGS = (
    "account", "user", "role", "warehouse", "database", "schema", "authenticator",
    "threads", "statement_timeout", "pool",
)
# D23.2 and D22.7: settings only ml.yml gives, except the two a variable can override.
SNOWFLAKE_SWITCHES = {"atomic": "SNOWFLAKE_ATOMIC", "keep_previous": "SNOWFLAKE_KEEP_PREVIOUS"}
SNOWFLAKE_SWITCH_DEFAULTS = {"atomic": True, "keep_previous": True}
SNOWFLAKE_YML_ONLY = ("schema_suffix", "raw_from")
DBT_CLOUD_VARIABLES = {"host": "DBT_CLOUD_HOST", "environment_id": "DBT_CLOUD_ENVIRONMENT_ID",
                       "discovery_host": "DBT_CLOUD_DISCOVERY_HOST"}
REQUIRED = ("account", "user", "role", "warehouse", "database", "schema")
DEFAULTS = {"authenticator": "key_pair", "threads": 8, "statement_timeout": 300, "pool": 4}
NUMBERS = ("threads", "statement_timeout", "pool")
SECRET_FIELDS = ("private_key", "private_key_passphrase", "token", "password")


@dataclass(frozen=True)
class Target:
    name: str  # "local", "snowflake", "prod"
    type: str  # "duckdb", "snowflake" or "dbt_cloud"
    label: str  # "local · duckdb", "prod · snowflake"
    folder: Path  # build output: data/ for local, data/targets/<name>/ otherwise
    path: Path | None  # DuckDB: the warehouse file
    raw_path: Path | None  # DuckDB: always <project>/data/raw.duckdb, whatever warehouse.path says
    settings: Mapping[str, object] = field(default_factory=dict)  # Snowflake: resolved, non-secret
    origins: Mapping[str, str] = field(default_factory=dict)  # setting -> "ml.yml" | "SNOWFLAKE_SCHEMA" | "default"

    @property
    def manifest(self) -> Path:
        """The built metrics: what ml dev, ml query, ml mcp and bundles read."""
        return self.folder / "semantic_manifest.json"

    @property
    def build_info(self) -> Path:
        return self.folder / "build.json"

    @property
    def dbt_manifest(self) -> Path:
        """dbt's own manifest.json of the last build (D27.6): data/dbt_manifest.json for local."""
        return self.folder / "dbt_manifest.json"

    @property
    def snapshot(self) -> Path:
        """dbt Cloud: the metadata `ml dbt-cloud sync` fetched (sl_snapshot.json, NEW-1.4)."""
        return self.folder / "sl_snapshot.json"

    @property
    def building(self) -> Path:
        """Where a build puts the metrics, build.json and lineage.json it makes,
        until every step has passed: next to where they go, so moving them in
        never crosses a disk."""
        return self.folder / "building"

    @property
    def building_warehouse(self) -> Path | None:
        """DuckDB: the file a build makes, next to the warehouse it replaces. It
        keeps the warehouse's file name: DuckDB names the database after the file,
        and compiled SQL refers to that name."""
        return self.path.parent / "building" / self.path.name if self.path is not None else None

    @property
    def predictions_schema(self) -> str:
        """Where predictions and @model output are stored."""
        if self.type == SNOWFLAKE:
            return f"{self._schema()}_PREDICTIONS".upper()
        return "predictions"

    @property
    def predictions_source_schema(self) -> str:
        """The schema the generated dbt source names, as dbt should read it."""
        if self.type == SNOWFLAKE:
            return "{{ target.schema }}_predictions"
        return "predictions"

    def raw_location(self, source: str) -> tuple[str, str]:
        """(database, schema) of an ingestion source's raw tables (2.2)."""
        if self.type == SNOWFLAKE:
            database = self.settings.get("database")
            if not database:
                raise ProjectError("Set SNOWFLAKE_DATABASE, or database: under the target in ml.yml.")
            return str(database).upper(), f"{self._schema()}_RAW_{source}".upper()
        return "raw", source

    def _schema(self) -> str:
        schema = self.settings.get("schema")
        if not schema:
            raise ProjectError(f"Target {self.name} has no schema. Set SNOWFLAKE_SCHEMA, or schema: under the target in ml.yml.")
        return str(schema)


def choose(project: Project, name: str | None, env: Mapping[str, str]) -> tuple[str, str]:
    """The target's name and where the choice came from."""
    if name:
        return name, "--target"
    if env.get("ML_TARGET"):
        return env["ML_TARGET"], "ML_TARGET"
    return project.default_target or "local", "ml.yml"


def resolve_target(project: Project, name: str | None = None, env: Mapping[str, str] | None = None) -> Target:
    env = os.environ if env is None else env
    chosen, source = choose(project, name, env)
    configs = project.target_configs
    if chosen in configs:
        config = configs[chosen]
    elif chosen in NAMED_TARGETS:
        config = {"type": chosen}  # configured by SNOWFLAKE_* or DBT_CLOUD_* variables alone
    else:
        names = sorted({*configs, *NAMED_TARGETS})  # these always work, configured by their variables alone
        chose = f" ML_TARGET chose {chosen}." if source == "ML_TARGET" else ""
        raise ProjectError(f"No target named {chosen} in ml.yml. Targets: {', '.join(names)}.{suggestion(chosen, names)}{chose}")
    if not TARGET_NAME.match(chosen):
        raise ProjectError(f"{chosen} can't be a target name. Use lowercase letters, digits, _ and -.")

    kind = config.get("type", DUCKDB)
    label = f"{chosen} · {kind}"
    if kind == SNOWFLAKE:
        settings, origins = _snowflake_settings(config, env)
        return Target(chosen, SNOWFLAKE, label, project.data / "targets" / chosen, None, None, settings, origins)
    if kind == DBT_CLOUD:
        settings, origins = _dbt_cloud_settings(config, env)
        return Target(chosen, DBT_CLOUD, label, project.data / "targets" / chosen, None, None, settings, origins)

    if chosen == "local":
        folder, path = project.data, project.warehouse
    else:
        folder = project.data / "targets" / chosen
        path = project.root / config.get("path", f"data/targets/{chosen}/warehouse.duckdb")
    settings = {key: plain(value) for key, value in items(config) if key in ("threads", "extensions", "settings")}
    origins = {key: "ml.yml" for key in settings}
    return Target(chosen, DUCKDB, label, folder, path, project.data / "raw.duckdb", settings, origins)


def _snowflake_settings(config: Mapping, env: Mapping[str, str]) -> tuple[dict, dict]:
    settings: dict[str, object] = {}
    origins: dict[str, str] = {}
    for key in SNOWFLAKE_SETTINGS:
        variable = f"SNOWFLAKE_{key.upper()}"
        if env.get(variable):
            settings[key], origins[key] = env[variable], variable
        elif config.get(key) not in (None, ""):
            settings[key], origins[key] = config[key], "ml.yml"
        elif key in DEFAULTS:
            settings[key], origins[key] = DEFAULTS[key], "default"
    for key in NUMBERS:
        if key in settings:
            settings[key] = _number(settings[key], origins[key], key)
    schema = settings.get("schema")
    if isinstance(schema, str) and not SNOWFLAKE_NAME.match(schema):
        raise ProjectError(f"{origins['schema']}: schema must be a Snowflake name without quotes (letters, digits, _ and $), not {schema}.")
    for key, variable in SNOWFLAKE_SWITCHES.items():
        if env.get(variable):
            settings[key], origins[key] = _switch(env[variable], variable), variable
        elif isinstance(config.get(key), bool):
            settings[key], origins[key] = config[key], "ml.yml"
        else:
            settings[key], origins[key] = SNOWFLAKE_SWITCH_DEFAULTS[key], "default"
    for key in SNOWFLAKE_YML_ONLY:
        if config.get(key) not in (None, ""):
            settings[key], origins[key] = config[key], "ml.yml"
    return settings, origins


def _switch(value: str, variable: str) -> bool:
    """A true or false variable: true, false, 1, 0, yes or no."""
    text = str(value).strip().lower()
    if text in ("true", "1", "yes", "on"):
        return True
    if text in ("false", "0", "no", "off"):
        return False
    raise ProjectError(f"{variable} must be true or false, not {value!r}.")


def _dbt_cloud_settings(config: Mapping, env: Mapping[str, str]) -> tuple[dict, dict]:
    """The non-secret settings of a dbt Cloud target: each from its variable first,
    then ml.yml. Checked here too, because a variable can be wrong."""
    settings: dict[str, object] = {}
    origins: dict[str, str] = {}
    for key, variable in DBT_CLOUD_VARIABLES.items():
        if env.get(variable):
            settings[key], origins[key] = env[variable], variable
        elif config.get(key) not in (None, ""):
            settings[key], origins[key] = config[key], "ml.yml"
    _check_dbt_cloud_values(settings, origins)
    return settings, origins


def _check_dbt_cloud_values(settings: dict, origins: Mapping[str, str]) -> None:
    for key in ("host", "discovery_host"):
        value = settings.get(key)
        if value is not None and (not isinstance(value, str) or not HOST_NAME.match(value)):
            message = HOST_MESSAGE.replace("host must", f"{key} must")
            if key == "discovery_host":  # its own kind of host in the example
                message = message.replace("semantic-layer.cloud.getdbt.com", "metadata.cloud.getdbt.com")
            raise ProjectError(f"{origins.get(key, key)}: {message}")
    if "environment_id" in settings:
        value = settings["environment_id"]
        try:
            number = int(value) if not isinstance(value, bool) else 0
        except (TypeError, ValueError):
            number = 0
        if not 1 <= number <= MAX_ENVIRONMENT_ID or (isinstance(value, str) and not value.strip().isdigit()):
            raise ProjectError(f"{origins.get('environment_id', 'environment_id')}: environment_id is the number of "
                               f"the dbt Cloud environment to read, like 123456, not {value!r}.")
        settings["environment_id"] = number


def _number(value: object, origin: str, key: str) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        number = 0
    if isinstance(value, bool) or number < 1:
        raise ProjectError(f"{origin}: {key} must be a whole number above 0, not {value!r}.")
    return number


# ---- Snowflake credentials ---------------------------------------------------------


@dataclass(frozen=True)
class SnowflakeSettings:
    """The one shape for Snowflake credentials. Locally `from_env` builds it; the
    cloud builds it for its reader identity and passes it to
    `Workspace.for_bundle`, never setting process-wide variables for a tenant."""

    account: str
    user: str
    role: str
    warehouse: str
    database: str
    schema: str
    authenticator: Literal["key_pair", "pat", "oauth", "password", "workload_identity"] = "key_pair"
    private_key: str | None = field(default=None, repr=False)  # PEM text; ml decrypts it to DER
    private_key_passphrase: str | None = field(default=None, repr=False)
    token: str | None = field(default=None, repr=False)  # pat or oauth
    password: str | None = field(default=None, repr=False)  # works, with a warning
    statement_timeout: int = 300  # seconds; the cloud passes its queryTimeoutSeconds
    timezone: str | None = None  # the session TIMEZONE; None = the project zone
    pool: int = 4  # query connections per workspace
    threads: int = 8  # dbt threads (builds only)
    query_tag: str = "ml"
    atomic: bool = True  # D23: build into copies of the schemas and swap them in when every step passed
    keep_previous: bool = True  # D23: keep the replaced schemas as <name>__ML_PREV until the next build

    @classmethod
    def from_env(
        cls, env: Mapping[str, str], prefix: str = "SNOWFLAKE_", base: Mapping[str, object] | None = None
    ) -> SnowflakeSettings:
        """Settings from <prefix><SETTING> variables over `base` (the target's ml.yml
        settings, or the builder's for a reader). Reads <prefix>PRIVATE_KEY_PATH too.
        Everything missing is named in one ProjectError."""
        base = dict(base or {})
        values: dict[str, object] = {}
        for name in ("account", "user", "role", "warehouse", "database", "schema", "authenticator",
                     "statement_timeout", "timezone", "pool", "threads", "query_tag"):
            value = env.get(prefix + name.upper())
            if value not in (None, ""):
                values[name] = value
            elif base.get(name) not in (None, ""):
                values[name] = base[name]
        missing = [prefix + name.upper() for name in REQUIRED if not values.get(name)]

        authenticator = str(values.get("authenticator") or "key_pair")
        if authenticator not in AUTHENTICATORS:
            raise ProjectError(
                f"{prefix}AUTHENTICATOR must be one of: {', '.join(AUTHENTICATORS)}.{suggestion(authenticator, AUTHENTICATORS)}"
            )
        values["authenticator"] = authenticator
        secrets: dict[str, str | None] = {
            "private_key": env.get(prefix + "PRIVATE_KEY") or None,
            "private_key_passphrase": env.get(prefix + "PRIVATE_KEY_PASSPHRASE") or None,
            "token": env.get(prefix + "TOKEN") or None,
            "password": env.get(prefix + "PASSWORD") or None,
        }
        key_path = env.get(prefix + "PRIVATE_KEY_PATH")
        if key_path and not secrets["private_key"]:
            try:
                secrets["private_key"] = Path(key_path).expanduser().read_text(encoding="utf-8")
            except OSError as error:
                raise ProjectError(  # never echo the value: it may be the key itself, pasted into the wrong variable
                    f"{prefix}PRIVATE_KEY_PATH can't be read ({error.strerror}). It holds a file's path; "
                    f"put the key's text in {prefix}PRIVATE_KEY instead.") from None
        needs = {
            "key_pair": ("private_key", f"{prefix}PRIVATE_KEY_PATH (or {prefix}PRIVATE_KEY)"),
            "pat": ("token", f"{prefix}TOKEN"),
            "oauth": ("token", f"{prefix}TOKEN"),
            "password": ("password", f"{prefix}PASSWORD"),
        }.get(authenticator)
        if needs and not secrets[needs[0]]:
            missing.append(needs[1])
        if missing:
            listed = missing[0] if len(missing) == 1 else ", ".join(missing[:-1]) + " and " + missing[-1]
            raise ProjectError(f"Snowflake needs {listed}. Set them in your environment (settings may also go in ml.yml; secrets never do).")
        for name in ("statement_timeout", "pool", "threads"):
            if name in values:
                values[name] = _number(values[name], prefix + name.upper(), name)
        switches: dict[str, bool] = {}
        for name, variable in SNOWFLAKE_SWITCHES.items():
            variable = prefix + variable.removeprefix("SNOWFLAKE_")
            if env.get(variable):
                switches[name] = _switch(env[variable], variable)
            elif isinstance(base.get(name), bool):
                switches[name] = base[name]
        return cls(**{k: str(v) if k not in NUMBERS else v for k, v in values.items()}, **secrets, **switches)

    def redacted(self) -> dict:
        """Every setting, with secrets shown only as "set" or "missing"."""
        shown = {}
        for item in fields(self):
            value = getattr(self, item.name)
            shown[item.name] = ("set" if value else "missing") if item.name in SECRET_FIELDS else value
        return shown


# ---- dbt Cloud credentials (Part 12, NEW-1.3) ------------------------------------------

DBT_CLOUD_NEEDS = ("DBT_CLOUD_HOST", "DBT_CLOUD_ENVIRONMENT_ID", "DBT_CLOUD_TOKEN")


@dataclass(frozen=True)
class DbtCloudSettings:
    """The one shape for a dbt Cloud environment's settings. Locally `from_env`
    builds it; the cloud builds it from the environment's encrypted token and
    passes it to `Workspace.for_bundle`. Fields frozen by F0-seams-11."""

    host: str
    environment_id: int
    token: str = field(repr=False)
    discovery_host: str | None = None
    timeout_seconds: int = 60  # per query, polling included; the cloud passes DBT_CLOUD_QUERY_SECONDS
    concurrency: int = 4  # requests in flight per workspace
    values_max: int = 10_000  # values fetched per dimension (NEW-1.5)
    scheme: str = "https"  # "http" only for the fake server on 127.0.0.1
    on_request: Callable[[str, int, bool], None] | None = field(default=None, repr=False, compare=False)  # (kind "query" | "compile", metrics, succeeded): the cloud counts queried metrics
    before_request: Callable[[str], None] | None = field(default=None, repr=False, compare=False)  # may raise ProjectError: the cloud's monthly cap

    @classmethod
    def from_env(cls, env: Mapping[str, str], base: Mapping[str, object] | None = None) -> DbtCloudSettings:
        """Settings from DBT_CLOUD_* over `base` (the target's ml.yml settings).
        Everything missing is named in one ProjectError. The settings are read and
        passed on, never acted on here (F-17): which hosts a runner may reach is
        the cloud's to check (CS1)."""
        base = dict(base or {})
        settings: dict[str, object] = {}
        origins: dict[str, str] = {}
        for key, variable in DBT_CLOUD_VARIABLES.items():
            if env.get(variable):
                settings[key], origins[key] = env[variable], variable
            elif base.get(key) not in (None, ""):
                settings[key], origins[key] = base[key], "ml.yml"
        token = env.get("DBT_CLOUD_TOKEN") or ""
        missing = [variable for key, variable in (("host", "DBT_CLOUD_HOST"), ("environment_id", "DBT_CLOUD_ENVIRONMENT_ID"))
                   if not settings.get(key)]
        if not token:
            missing.append("DBT_CLOUD_TOKEN")
        if missing:
            listed = missing[0] if len(missing) == 1 else ", ".join(missing[:-1]) + " and " + missing[-1]
            raise ProjectError(f"dbt Cloud needs {listed}. Set them in your environment "
                               "(host and environment_id may also go in ml.yml; the token never does).")
        _check_dbt_cloud_values(settings, origins)
        host = str(settings["host"])
        discovery = settings.get("discovery_host") or discovery_host_for(host)
        return cls(host=host, environment_id=int(settings["environment_id"]), token=token,
                   discovery_host=str(discovery) if discovery else None)

    def redacted(self) -> dict:
        """Every setting, with the token shown only as "set" or "missing"."""
        shown: dict[str, object] = {}
        for item in fields(self):
            value = getattr(self, item.name)
            if item.name == "token":
                shown[item.name] = "set" if value else "missing"
            elif callable(value):
                shown[item.name] = "set"
            else:
                shown[item.name] = value
        return shown


def discovery_host_for(host: str) -> str | None:
    """The Discovery API's host, where dbt documents it: from a cell host
    (ab123.semantic-layer.us1.dbt.com -> ab123.metadata.us1.dbt.com) and from North
    America's (semantic-layer.cloud.getdbt.com -> metadata.cloud.getdbt.com)."""
    if host == "semantic-layer.cloud.getdbt.com":
        return "metadata.cloud.getdbt.com"
    cell = re.fullmatch(r"([a-z0-9]{1,40})\.semantic-layer\.([a-z0-9-]{2,10})\.dbt\.com", host)
    if cell:
        return f"{cell.group(1)}.metadata.{cell.group(2)}.dbt.com"
    return None


def dbt_cloud_settings(target: Target, env: Mapping[str, str] | None = None) -> DbtCloudSettings:
    """A dbt Cloud target's settings: DBT_CLOUD_* over its ml.yml entry."""
    env = os.environ if env is None else env
    return DbtCloudSettings.from_env(env, base=target.settings)


def builder_settings(target: Target, env: Mapping[str, str] | None = None) -> SnowflakeSettings:
    """The identity builds use: always SNOWFLAKE_*."""
    env = os.environ if env is None else env
    return SnowflakeSettings.from_env(env, "SNOWFLAKE_", base=target.settings)


def reader_settings(target: Target, env: Mapping[str, str] | None = None) -> SnowflakeSettings:
    """The identity that serves locally (ml dev, ml query, ml mcp, ml check):
    SNOWFLAKE_READER_* over the SNOWFLAKE_* settings when any such variable is
    set, else the SNOWFLAKE_* identity."""
    env = os.environ if env is None else env
    if any(key.startswith("SNOWFLAKE_READER_") and value for key, value in env.items()):
        return SnowflakeSettings.from_env(env, "SNOWFLAKE_READER_", base=target.settings)
    return SnowflakeSettings.from_env(env, "SNOWFLAKE_", base=target.settings)


def run(args) -> None:
    """`ml targets`: track P4."""
    raise ProjectError("ml targets isn't built yet in this branch.")
