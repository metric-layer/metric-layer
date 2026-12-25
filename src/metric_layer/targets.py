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
from typing import TYPE_CHECKING, Callable, Iterable, Literal, Mapping

from .files import ProjectError, items, plain, suggestion
from .project import AUTHENTICATORS, HOST_MESSAGE, HOST_NAME, MAX_ENVIRONMENT_ID, NAMED_TARGETS, SNOWFLAKE_NAME, TARGET_NAME

if TYPE_CHECKING:
    from .project import Project

SNOWFLAKE = "snowflake"
DUCKDB = "duckdb"
DUCKDB_SETTINGS = ("threads", "extensions", "settings", "sources_from", "profile")  # the last two: ml init's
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
# This computer, where the fake dbt Cloud server runs (dbtcloud/fake.py): over http, only from
# DBT_CLOUD_HOST or DBT_CLOUD_DISCOVERY_HOST, and only with DBT_CLOUD_ALLOW_LOCAL=true, which the
# cloud's runner never sets (NEW-1.8). ml.yml can never name it.
DBT_CLOUD_LOCAL_HOST = re.compile(r"^(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?\Z", re.IGNORECASE)
REQUIRED = ("account", "user", "role", "warehouse", "database", "schema")
DEFAULTS = {"authenticator": "key_pair", "threads": 8, "statement_timeout": 300, "pool": 4}
NUMBERS = ("threads", "statement_timeout", "pool")
SECRET_FIELDS = ("private_key", "private_key_passphrase", "token", "password")
WORKLOAD_IDENTITY_PROVIDERS = ("AWS", "AZURE", "GCP", "OIDC")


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

    def raw_location(self, source: str, reading: bool = False) -> tuple[str, str]:
        """(database, schema) of an ingestion source's raw tables (2.2). The schema is
        ingest.raw_schema's, the one rule for D22.7: schema_suffix: user, and with
        `reading`, the raw_from environment's schema a raw_from target reads."""
        if self.type == SNOWFLAKE:
            database = self.settings.get("database")
            if not database:
                raise ProjectError("Set SNOWFLAKE_DATABASE, or database: under the target in ml.yml.")
            from .ingest import raw_schema  # on use: commands that never touch raw data don't load ingest

            return str(database).upper(), raw_schema(self, source, reading=reading)
        return "raw", source

    @property
    def schema(self) -> str | None:
        """Snowflake: the schema builds write and serving reads: `schema` (SNOWFLAKE_SCHEMA
        or ml.yml's), plus _<USER> with D22.7's `schema_suffix: user` while the schema
        comes from ml.yml. `settings["schema"]` stays as written, as D22.7's other
        readers (ingest.raw_schema) expect."""
        return effective_schema(self)

    def _schema(self) -> str:
        schema = self.schema
        if not schema:
            raise ProjectError(f"Target {self.name} has no schema. Set SNOWFLAKE_SCHEMA, or schema: under the target in ml.yml.")
        return str(schema)


# ---- Snowflake schema names (D22.7, D23, D27.3, D29.4, D30.2; track PP-swap) -------------

BUILD_MARK = "__ML_B"  # <S>__ML_B<ID> and <S>__ML_B<ID>_<SUFFIX>: an all-or-nothing build's copies (D23)
PREVIOUS_MARK = "__ML_PREV"  # <X>__ML_PREV: what the last all-or-nothing build replaced (D23)
INGEST_MARK = "__ML_I"  # <S>_RAW_<SOURCE>__ML_I<ID>: an all-or-nothing ingest's copy (D22.7)
DEV_MARK = "__ML_DEV"  # <S>_RAW_<SOURCE>__ML_DEV: ml ingest --dev's schema (D22.6)
STAGING_MARK = "_STAGING"  # dlt's staging dataset next to each dataset it loads
SNOWFLAKE_IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,254}\Z")  # 3.5.3: a name that needs no quotes
_ID = re.compile(r"^[0-9A-F]{8}\Z")


def user_suffix(env: Mapping[str, str]) -> str:
    """D22.7's _<USER> for `schema_suffix: user`: ML_USER if set, else the computer's
    login, upper case, other characters as _, at most 32."""
    try:
        import getpass

        name = env.get("ML_USER") or getpass.getuser()
    except (OSError, KeyError, ImportError):
        name = "user"
    return re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9]", "_", str(name))).strip("_").upper()[:32].strip("_") or "USER"


def effective_schema(target: Target, env: Mapping[str, str] | None = None) -> str | None:
    """A Snowflake target's schema with D22.7's user suffix when it applies: `schema_suffix:
    user` in ml.yml and the schema from ml.yml (any SNOWFLAKE_SCHEMA turns it off)."""
    schema = target.settings.get("schema")
    if not schema or target.type != SNOWFLAKE:
        return str(schema) if schema else None
    if target.settings.get("schema_suffix") == "user" and target.origins.get("schema") == "ml.yml":
        return f"{schema}_{user_suffix(os.environ if env is None else env)}"
    return str(schema)


@dataclass(frozen=True)
class SchemaNames:
    """Every Snowflake schema one target's builds, ingests and previews create, named
    in one place (D23, with D22.7's raw and dev schemas, D29.4's snapshots and D30.2's
    exports). Each name is upper case and needs no quotes: the names reach SQL as they
    are, after IDENTIFIER's check."""

    database: str
    main: str  # <S>: what dbt builds into, with D22.7's user suffix when it applies

    def custom(self, name: str) -> str:
        """<S>_<NAME>: one of dbt's custom schemas (dbt's default generate_schema_name),
        or the schema of an export with `schema: name` (D30.2)."""
        return _checked_name(f"{self.main}_{name}")

    @property
    def predictions(self) -> str:
        return self.custom("PREDICTIONS")

    @property
    def snapshots(self) -> str:
        return self.custom("SNAPSHOTS")

    @property
    def exports(self) -> str:
        """The schema of exports that say `schema: exports` (D30.3's example)."""
        return self.custom("EXPORTS")

    def raw(self, source: str) -> str:
        """<S>_RAW_<SOURCE>: where ml ingest keeps a source's tables (2.2)."""
        return self.custom(f"RAW_{source}")

    def dev(self, source: str) -> str:
        return _checked_name(self.raw(source) + DEV_MARK)

    def previous(self, schema: str) -> str:
        return _checked_name(f"{schema}{PREVIOUS_MARK}")

    def build(self, build_id: str, schema: str | None = None) -> str:
        """An all-or-nothing build's copy of `schema` (default: the main one):
        <S>__ML_B<ID>, and <S>__ML_B<ID>_<SUFFIX> for <S>_<SUFFIX>, so dbt's custom
        schemas, which it names after target.schema, land in the copies too."""
        build_id = _checked_id(build_id)
        schema = _checked_name(schema or self.main)
        if schema == self.main:
            return f"{self.main}{BUILD_MARK}{build_id}"
        if not schema.startswith(self.main + "_"):
            raise ProjectError(f"{schema} isn't one of {self.main}'s schemas, so an all-or-nothing build can't copy it.")
        return _checked_name(f"{self.main}{BUILD_MARK}{build_id}{schema[len(self.main):]}")

    def final(self, name: str) -> str:
        """The schema a build's copy stands for (the name itself when it isn't one)."""
        found = self._build_name().match(str(name).upper())
        return self.main + (found.group(2) or "") if found else str(name).upper()

    def build_id_of(self, name: str) -> str | None:
        """The build a copy belongs to, or None when `name` isn't one of this target's copies."""
        found = self._build_name().match(str(name).upper())
        return found.group(1) if found else None

    def ingest_copy(self, source: str, copy_id: str) -> str:
        return _checked_name(f"{self.raw(source)}{INGEST_MARK}{_checked_id(copy_id)}")

    def ingest_id_of(self, source: str, name: str) -> str | None:
        """The ingest a copy of the source's raw schema (or its dlt staging) belongs to."""
        raw = re.escape(self.raw(source))
        found = re.match(rf"^{raw}{INGEST_MARK}([0-9A-F]{{8}})(?:{STAGING_MARK})?\Z", str(name).upper())
        return found.group(1) if found else None

    def every(self, *, custom: Iterable[str] = (), sources: Iterable[str] = (),
              build_ids: Iterable[str] = ()) -> list[str]:
        """Every name a build, an ingest or a preview of this target may create (D27.3:
        what a pull-request preview reports, so the cloud drops exactly these): the main
        schema, predictions, exports and snapshots, the custom schemas given, each raw
        schema with its --dev schema and dlt's staging ones, each swapped schema's
        __ML_PREV, and the copies of the builds given."""
        swapped = [self.main, self.predictions, self.exports, *(self.custom(c) for c in custom)]
        raws = [self.raw(s) for s in sources]
        names = [*swapped, self.snapshots, *raws, *(self.raw(s) + STAGING_MARK for s in sources),
                 *(self.dev(s) for s in sources), *(self.dev(s) + STAGING_MARK for s in sources),
                 *(self.previous(s) for s in swapped)]
        for build_id in build_ids:
            names += [self.build(build_id, s) for s in swapped]
        return list(dict.fromkeys(_checked_name(n) for n in names))

    def _build_name(self) -> re.Pattern:
        return re.compile(rf"^{re.escape(self.main)}{BUILD_MARK}([0-9A-F]{{8}})(_[A-Z0-9_$]+)?\Z")


def schema_names(settings: Mapping[str, object] | SnowflakeSettings | Target,
                 environment: Mapping[str, str] | None = None) -> SchemaNames:
    """The one function that names a Snowflake target's schemas (D23, used by D22.7,
    D29.4, D30.2 and the cloud's preview clean-up, D27.3).

    `settings` is a Target (its schema with D22.7's user suffix: Target.schema),
    SnowflakeSettings (as resolved: builder_settings and reader_settings apply the
    suffix), or a target's ml.yml entry, whose `schema_suffix: user` applies unless
    SNOWFLAKE_SCHEMA is set in `environment` (the variables; default os.environ)."""
    if isinstance(settings, Target):
        database, schema = settings.settings.get("database"), effective_schema(settings, environment)
        if not database or not schema:
            raise ProjectError("Snowflake needs a database and a schema: set SNOWFLAKE_DATABASE and SNOWFLAKE_SCHEMA, "
                               "or database: and schema: under the target in ml.yml.")
        return SchemaNames(_checked_name(str(database)), _checked_name(str(schema)))
    if isinstance(settings, SnowflakeSettings):
        database, schema = settings.database, settings.schema
    else:
        env = os.environ if environment is None else environment
        database = env.get("SNOWFLAKE_DATABASE") or settings.get("database")
        schema = env.get("SNOWFLAKE_SCHEMA") or settings.get("schema")
        if schema and not env.get("SNOWFLAKE_SCHEMA") and settings.get("schema_suffix") == "user":
            schema = f"{schema}_{user_suffix(env)}"
    if not database or not schema:
        raise ProjectError("Snowflake needs a database and a schema: set SNOWFLAKE_DATABASE and SNOWFLAKE_SCHEMA, "
                           "or database: and schema: under the target in ml.yml.")
    return SchemaNames(_checked_name(str(database)), _checked_name(str(schema)))


def pull_request_schema(schema: str, number: int) -> str:
    """A pull request's preview schema in its base's database (D27.3): <SCHEMA>_PR_<n>."""
    if isinstance(number, bool) or not isinstance(number, int) or number < 1:
        raise ProjectError(f"A pull request's number is a whole number above 0, not {number!r}.")
    return _checked_name(f"{schema}_PR_{number}")


def _checked_name(name: str) -> str:
    """A schema or database name, upper case, that needs no quotes (3.5.3)."""
    if not isinstance(name, str) or not SNOWFLAKE_IDENTIFIER.match(name):
        raise ProjectError(f"{str(name)[:80]!r} isn't a Snowflake name ml can use: letters, digits, _ and $, "
                           "starting with a letter or _, at most 255 characters.")
    return name.upper()


def _checked_id(build_id: str) -> str:
    text = str(build_id).upper()
    if not _ID.match(text):
        raise ProjectError(f"{str(build_id)[:20]!r} isn't a build id: 8 hexadecimal characters.")
    return text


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
    settings = {key: plain(value) for key, value in items(config) if key in DUCKDB_SETTINGS}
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
    _check_dbt_cloud_values(settings, origins, env)
    return settings, origins


def _allow_local(env: Mapping[str, str] | None) -> bool:
    return env is not None and str(env.get("DBT_CLOUD_ALLOW_LOCAL", "")).strip().lower() == "true"


def _local_dbt_cloud(value: object, origin: str | None, env: Mapping[str, str] | None, key: str) -> bool:
    """Whether a host is this computer's fake dbt Cloud server, allowed here: from
    a variable, with DBT_CLOUD_ALLOW_LOCAL=true. Refused with a sentence when it is
    this computer otherwise; False for any other host."""
    if not isinstance(value, str) or DBT_CLOUD_LOCAL_HOST.match(value) is None:
        return False
    if origin not in DBT_CLOUD_VARIABLES.values():
        raise ProjectError(f"{origin or 'ml.yml'}: {key} {value} is this computer. Only DBT_CLOUD_HOST can point "
                           "at the fake dbt Cloud server, with DBT_CLOUD_ALLOW_LOCAL=true.")
    if not _allow_local(env):
        raise ProjectError(f"{origin}: {value} is this computer. Set DBT_CLOUD_ALLOW_LOCAL=true to use the fake "
                           "dbt Cloud server (for development; the cloud never does).")
    return True


def _check_dbt_cloud_values(settings: dict, origins: Mapping[str, str], env: Mapping[str, str] | None = None) -> None:
    for key in ("host", "discovery_host"):
        value = settings.get(key)
        if _local_dbt_cloud(value, origins.get(key), env, key):
            continue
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
    workload_identity_provider: str | None = None  # workload_identity (D43): AWS, AZURE, GCP or OIDC; OIDC needs token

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
        authenticator = str(values.get("authenticator") or "key_pair")
        if authenticator not in AUTHENTICATORS:
            raise ProjectError(
                f"{prefix}AUTHENTICATOR must be one of: {', '.join(AUTHENTICATORS)}.{suggestion(authenticator, AUTHENTICATORS)}"
            )
        values["authenticator"] = authenticator
        # A workload identity names its Snowflake user itself (D43.3): no <prefix>USER needed.
        required = tuple(n for n in REQUIRED if not (n == "user" and authenticator == "workload_identity"))
        missing = [prefix + name.upper() for name in required if not values.get(name)]
        secrets: dict[str, str | None] = {
            "private_key": env.get(prefix + "PRIVATE_KEY") or None,
            "private_key_passphrase": env.get(prefix + "PRIVATE_KEY_PASSPHRASE") or None,
            "token": env.get(prefix + "TOKEN") or None,
            "password": env.get(prefix + "PASSWORD") or None,
        }
        key_path = env.get(prefix + "PRIVATE_KEY_PATH")
        if key_path and not secrets["private_key"]:
            # Never echo the value in an error: it may be the key itself, pasted into the wrong variable.
            try:
                secrets["private_key"] = Path(key_path).expanduser().read_text(encoding="utf-8")
            except OSError as error:
                raise ProjectError(
                    f"{prefix}PRIVATE_KEY_PATH can't be read ({error.strerror}). It holds a file's path; "
                    f"put the key's text in {prefix}PRIVATE_KEY instead.") from None
            except UnicodeDecodeError:  # a DER or other binary key
                raise ProjectError(f"{prefix}PRIVATE_KEY_PATH isn't a PEM text file (a DER key?). Convert it with "
                                   "openssl pkcs8 -topk8 -inform DER (docs/snowflake.md).") from None
            except (RuntimeError, ValueError):  # a ~user/ that can't be resolved, a NUL in the path
                raise ProjectError(f"{prefix}PRIVATE_KEY_PATH can't be read. It holds a file's path; "
                                   f"put the key's text in {prefix}PRIVATE_KEY instead.") from None
        needs = {
            "key_pair": ("private_key", f"{prefix}PRIVATE_KEY_PATH (or {prefix}PRIVATE_KEY)"),
            "pat": ("token", f"{prefix}TOKEN"),
            "oauth": ("token", f"{prefix}TOKEN"),
            "password": ("password", f"{prefix}PASSWORD"),
        }.get(authenticator)
        if needs and not secrets[needs[0]]:
            missing.append(needs[1])
        if authenticator == "workload_identity":
            provider = str(env.get(prefix + "WORKLOAD_IDENTITY_PROVIDER") or base.get("workload_identity_provider") or "")
            provider = provider.strip().upper()
            if not provider:
                missing.append(prefix + "WORKLOAD_IDENTITY_PROVIDER")
            elif provider not in WORKLOAD_IDENTITY_PROVIDERS:
                raise ProjectError(f"{prefix}WORKLOAD_IDENTITY_PROVIDER must be AWS, AZURE, GCP or OIDC, not {provider[:40]!r}.")
            else:
                values["workload_identity_provider"] = provider
                if provider == "OIDC" and not secrets["token"]:
                    missing.append(prefix + "TOKEN")
            values.setdefault("user", "")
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
        _check_dbt_cloud_values(settings, origins, env)
        host = str(settings["host"])
        local = DBT_CLOUD_LOCAL_HOST.match(host) is not None  # allowed only as the check above says
        discovery = settings.get("discovery_host") or discovery_host_for(host) or (host if local else None)
        return cls(host=host, environment_id=int(settings["environment_id"]), token=token,
                   discovery_host=str(discovery) if discovery else None, scheme="http" if local else "https")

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
    return SnowflakeSettings.from_env(env, "SNOWFLAKE_", base=_base(target, env))


def _base(target: Target, env: Mapping[str, str]) -> dict:
    """The target's settings under its variables: ml.yml's schema with D22.7's suffix."""
    base = dict(target.settings)
    if base.get("schema"):
        base["schema"] = effective_schema(target, env)
    return base


def reader_settings(target: Target, env: Mapping[str, str] | None = None) -> SnowflakeSettings:
    """The identity that serves locally (ml dev, ml query, ml mcp, ml check):
    SNOWFLAKE_READER_* over the SNOWFLAKE_* settings when any such variable is
    set, else the SNOWFLAKE_* identity. Over the SNOWFLAKE_* settings means the
    sessions' SNOWFLAKE_TIMEZONE and SNOWFLAKE_QUERY_TAG too, so a build and the
    reader see the same "today"; SNOWFLAKE_READER_TIMEZONE wins for the reader."""
    env = os.environ if env is None else env
    if not has_reader_variables(env):
        return SnowflakeSettings.from_env(env, "SNOWFLAKE_", base=_base(target, env))
    base = _base(target, env)
    for name in ("timezone", "query_tag", "workload_identity_provider"):
        if env.get(f"SNOWFLAKE_{name.upper()}"):
            base[name] = env[f"SNOWFLAKE_{name.upper()}"]
    return SnowflakeSettings.from_env(env, "SNOWFLAKE_READER_", base=base)


# ---- what a command says about its target, and `ml targets` (track P4) ------------------

IDENTITY = ("account", "user", "role", "warehouse", "database", "schema")
SECRET_VARIABLES = {
    "private_key": ("SNOWFLAKE_PRIVATE_KEY", "SNOWFLAKE_PRIVATE_KEY_PATH"),
    "private_key_passphrase": ("SNOWFLAKE_PRIVATE_KEY_PASSPHRASE",),
    "token": ("SNOWFLAKE_TOKEN",),
    "password": ("SNOWFLAKE_PASSWORD",),
}
# The secrets each sign-in method uses: the only ones ml targets lists.
METHOD_SECRETS = {
    "key_pair": ("private_key", "private_key_passphrase"),
    "pat": ("token",),
    "oauth": ("token",),
    "workload_identity": ("token",),
    "password": ("password",),
}


def has_reader_variables(env: Mapping[str, str]) -> bool:
    """Whether the reader identity has variables of its own (2.1)."""
    return any(key.startswith("SNOWFLAKE_READER_") and value for key, value in env.items())


def describe(target: Target, reader: bool = False, env: Mapping[str, str] | None = None) -> str:
    """2.1's line for a command that uses a target: where it builds (or, for the
    commands that serve, `reader=True`, where it reads), as whom, and where each
    setting came from, for example

        Target snowflake · ANALYTICS.ML_PROD as ML_BUILD_SVC (schema from SNOWFLAKE_SCHEMA, the rest from ml.yml)

    It reads variables only: it never signs in and never needs a secret."""
    env = os.environ if env is None else env
    if target.type != SNOWFLAKE:
        return f"Target {target.label}"
    settings, origins = dict(target.settings), dict(target.origins)
    if settings.get("schema"):
        settings["schema"] = effective_schema(target, env)
    if reader and has_reader_variables(env):
        for key in (*IDENTITY, "authenticator"):
            variable = f"SNOWFLAKE_READER_{key.upper()}"
            if env.get(variable):
                settings[key], origins[key] = env[variable], variable
    database = str(settings["database"]).upper() if settings.get("database") else "<database>"
    schema = str(settings["schema"]).upper() if settings.get("schema") else "<schema>"
    who = settings.get("user")
    if not who:
        provider = (env.get("SNOWFLAKE_READER_WORKLOAD_IDENTITY_PROVIDER") if reader else None) \
            or env.get("SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER")
        who = f"the {provider.upper()} workload identity" if settings.get("authenticator") == "workload_identity" and provider \
            else "<user>"
    wif = settings.get("authenticator") == "workload_identity"
    # Builds and ingests: whether they copy and swap (D23) or write in place.
    mode = "" if reader else (", all or nothing" if settings.get("atomic", True) else ", in place (atomic: false)")
    return f"Target {target.name} · {database}.{schema} as {who}{mode} ({_origins_text(origins, wif)})"


def _origins_text(origins: Mapping[str, str], workload_identity: bool = False) -> str:
    """Where the identity's settings came from, naming the fewer: "schema from
    SNOWFLAKE_SCHEMA, the rest from ml.yml"."""
    named = [(key, origins[key]) for key in IDENTITY if origins.get(key) and origins[key] != "default"]
    variables = [(key, origin) for key, origin in named if origin != "ml.yml"]
    from_yml = [key for key, origin in named if origin == "ml.yml"]
    unset = [key for key in IDENTITY if not origins.get(key)
             and not (key == "user" and workload_identity)]  # a workload identity names its own user (D43.3)
    if not named:
        return "nothing set yet"
    if not variables:
        text = "all from ml.yml"
    elif not from_yml:
        readers = any(origin.startswith("SNOWFLAKE_READER_") for _, origin in variables)
        text = "all from SNOWFLAKE_READER_* and SNOWFLAKE_* variables" if readers else "all from SNOWFLAKE_* variables"
    elif len(variables) <= len(from_yml):
        text = ", ".join(f"{key} from {origin}" for key, origin in variables) + ", the rest from ml.yml"
    else:
        text = ", ".join(f"{key} from ml.yml" for key in from_yml) + ", the rest from variables"
    if unset:
        listed = unset[0] if len(unset) == 1 else ", ".join(unset[:-1]) + " and " + unset[-1]
        text = text.replace("all from", "from", 1) + f"; {listed} not set yet"
    return text


def _relative(project: Project, path: Path) -> str:
    try:
        return path.relative_to(project.root).as_posix()
    except ValueError:
        return path.as_posix()


def _secret_rows(settings_or_none: SnowflakeSettings | None, env: Mapping[str, str], prefix: str,
                 method: str) -> dict[str, dict]:
    rows = {}
    names = METHOD_SECRETS.get(method, ())
    if method == "workload_identity":  # only OIDC hands Snowflake a token
        provider = getattr(settings_or_none, "workload_identity_provider", None) \
            or env.get(prefix + "WORKLOAD_IDENTITY_PROVIDER") or env.get("SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER") or ""
        names = names if str(provider).strip().upper() == "OIDC" else ()
    for name in names:
        variables = [prefix + v.removeprefix("SNOWFLAKE_") for v in SECRET_VARIABLES[name]]
        given = next((v for v in variables if env.get(v)), None)
        if settings_or_none is not None:
            shown = "set" if getattr(settings_or_none, name, None) else "missing"
        else:  # the settings couldn't be made: the problem line says why (a key file that can't be read)
            shown = "set" if given else "missing"
        rows[name] = {"value": shown, "from": given}
    return rows


def _identity(target: Target, env: Mapping[str, str], reader: bool) -> dict:
    """One identity's summary: who, how it signs in, its secrets, and its problem."""
    prefix = "SNOWFLAKE_READER_" if reader and has_reader_variables(env) else "SNOWFLAKE_"
    problem, settings = None, None
    try:
        settings = (reader_settings if reader else builder_settings)(target, env)
        from .snowflake import session_parameters

        session_parameters(settings, "UTC")  # the zone and the query tag every session would refuse
    except ProjectError as error:
        problem = str(error)
    user = settings.user if settings is not None else (env.get(prefix + "USER") or target.settings.get("user"))
    role = settings.role if settings is not None else (env.get(prefix + "ROLE") or target.settings.get("role"))
    method = settings.authenticator if settings is not None else str(
        env.get(prefix + "AUTHENTICATOR") or target.settings.get("authenticator") or "key_pair")
    identity = {"from": f"{prefix}*", "user": user, "role": role, "authenticator": method,
                "secrets": _secret_rows(settings, env, prefix, method), "problem": problem}
    if reader and prefix == "SNOWFLAKE_READER_":
        for name in ("timezone", "query_tag"):  # the reader's own, shown when it has one
            if env.get(f"SNOWFLAKE_READER_{name.upper()}"):
                identity[name] = env[f"SNOWFLAKE_READER_{name.upper()}"]
    return identity


def target_entry(project: Project, name: str, env: Mapping[str, str] | None = None) -> dict:
    """What `ml targets` shows for one target, as data (`--json`)."""
    env = os.environ if env is None else env
    default, _ = choose(project, None, env)
    try:
        target = resolve_target(project, name, env)
    except ProjectError as error:
        config = project.target_configs.get(name)
        kind = str(config.get("type", DUCKDB)) if config is not None else (SNOWFLAKE if name == SNOWFLAKE else None)
        return {"name": name, "type": kind, "label": f"{name} · {kind}" if kind else name, "default": name == default,
                "ok": False, "settings": {}, "problems": [str(error)]}
    entry: dict = {"name": target.name, "type": target.type, "label": target.label, "default": target.name == default,
                   "folder": _relative(project, target.folder)}
    problems: list[str] = []
    if target.type == SNOWFLAKE:
        entry["settings"] = {key: {"value": value, "from": target.origins.get(key)}
                             for key, value in target.settings.items()}
        schema = entry["settings"].get("schema")
        if schema and target.settings.get("schema_suffix") == "user":  # D22.7
            if target.origins.get("schema") == "ml.yml":
                schema.update(value=effective_schema(target, env), **{"from": f"ml.yml {target.settings['schema']} + "
                                                                              "your user name"})
            else:
                entry["settings"]["schema_suffix"]["note"] = f"off: {target.origins.get('schema')} is set"
        raw_from = entry["settings"].get("raw_from")
        if raw_from and target.origins.get("schema") != "ml.yml":
            raw_from["note"] = f"off: {target.origins.get('schema') or 'SNOWFLAKE_SCHEMA'} is set"
        atomic = entry["settings"].get("atomic", {}).get("value", True)
        for key, note in (("atomic", ("builds copy, then swap in", "builds write in place")),
                          ("keep_previous", ("keeps <schema>__ML_PREV", "drops the replaced schemas"))):
            item = entry["settings"].get(key)
            if item is not None:
                item["note"] = note[0] if item.get("value") else note[1]
                if key == "keep_previous" and not atomic:
                    item["note"] = "only with atomic"
        # What the sessions use besides: shown, so an override is never silent (2.1).
        if env.get("SNOWFLAKE_TIMEZONE"):
            entry["settings"]["timezone"] = {"value": env["SNOWFLAKE_TIMEZONE"], "from": "SNOWFLAKE_TIMEZONE"}
        else:
            try:
                entry["settings"]["timezone"] = {"value": project.zone(env), "from": "the project's zone"}
            except ProjectError as error:
                problems.append(str(error))
        entry["settings"]["query_tag"] = ({"value": env["SNOWFLAKE_QUERY_TAG"], "from": "SNOWFLAKE_QUERY_TAG"}
                                          if env.get("SNOWFLAKE_QUERY_TAG") else {"value": "ml", "from": "default"})
        builder = _identity(target, env, reader=False)
        reader = _identity(target, env, reader=True)
        entry["secrets"] = builder["secrets"]
        entry["builder"] = {k: v for k, v in builder.items() if k != "secrets"}
        entry["reader"] = reader
        if target.settings.get("database") and target.settings.get("schema"):  # else the needs line says so
            entry["predictions_schema"] = f"{str(target.settings['database']).upper()}.{target.predictions_schema}"
        entry["line"] = describe(target, env=env)
        entry["reader_line"] = describe(target, reader=True, env=env)
        problems += [p for p in (builder["problem"], reader["problem"]) if p]
        if reader["problem"] and reader["problem"] == builder["problem"]:
            problems = problems[:-1]
    elif target.type == DBT_CLOUD:
        entry["settings"] = {key: {"value": value, "from": target.origins.get(key)}
                             for key, value in target.settings.items()}
        token = bool(env.get("DBT_CLOUD_TOKEN"))
        entry["secrets"] = {"token": {"value": "set" if token else "missing", "from": "DBT_CLOUD_TOKEN" if token else None}}
        try:
            dbt_cloud_settings(target, env)
        except ProjectError as error:
            problems.append(str(error))
        # Part 12's line: dbtcloud · dbt_cloud  semantic-layer.cloud.getdbt.com · environment 123456 · token set (DBT_CLOUD_TOKEN)
        entry["summary"] = (f"{target.settings.get('host') or '<host>'} · environment "
                            f"{target.settings.get('environment_id') or '<id>'} · token "
                            f"{'set' if token else 'missing'} (DBT_CLOUD_TOKEN)")
    elif target.type != DUCKDB:
        entry["settings"] = {key: {"value": value, "from": target.origins.get(key)}
                             for key, value in target.settings.items()}
    else:
        settings = {"path": {"value": _relative(project, target.path),
                             "from": "ml.yml" if "path" in (project.target_configs.get(target.name) or {}) else "default"}}
        settings.update({key: {"value": value, "from": target.origins.get(key, "ml.yml")}
                         for key, value in target.settings.items()})
        entry["settings"] = settings
        entry["predictions_schema"] = target.predictions_schema
    entry["problems"] = problems
    entry["ok"] = not problems
    return entry


def _dbt_cloud_project(project: Project, env: Mapping[str, str]) -> bool:
    """A project that reads metrics from dbt Cloud (ml init NAME --dbt-cloud): its
    default target is a dbt_cloud one, and ml.yml writes no warehouse:, so local is
    only implied and builds nothing."""
    written = [key for key in project.target_configs.get("local") or {} if not str(key).startswith("__")]
    if written:
        return False
    default, _ = choose(project, None, env)
    config = project.target_configs.get(default)
    return (config or {}).get("type") == DBT_CLOUD if config is not None else default == DBT_CLOUD


def target_names(project: Project, env: Mapping[str, str]) -> list[str]:
    """local, then ml.yml's targets in order, then snowflake when only variables
    configure it, and the default target whatever it is: one that can't be used
    (ML_TARGET naming no target, snowflake without its variables) shows why. A dbt
    Cloud project leaves out the local target it only implies."""
    names = ["local", *[name for name in project.target_configs if name != "local"]]
    if _dbt_cloud_project(project, env):
        names.remove("local")
    if SNOWFLAKE not in names and any(env.get(f"SNOWFLAKE_{key.upper()}") for key in IDENTITY):
        names.append(SNOWFLAKE)
    if DBT_CLOUD not in names and any(env.get(variable) for variable in DBT_CLOUD_VARIABLES.values()):
        names.append(DBT_CLOUD)
    default, _ = choose(project, None, env)
    if default not in names:
        names.append(default)
    return names


def _secret_text(row: dict) -> tuple[str, str]:
    return row["value"], row["from"] or ""


def run(args) -> None:
    """`ml targets [--target NAME] [--json]`: every target with its resolved settings
    and where each came from. Secrets show only as set or missing; nothing connects."""
    import json

    from .project import find_project

    project = find_project()
    env = os.environ
    default, source = choose(project, None, env)
    names = [args.target] if getattr(args, "target", None) else target_names(project, env)
    if getattr(args, "target", None):
        resolve_target(project, args.target, env)  # an unknown name is an error, not a listing
    entries = [target_entry(project, name, env) for name in names]
    if getattr(args, "json", False):
        print(json.dumps({"project": project.name, "default": {"name": default, "from": source},
                          "targets": entries}, indent=2, default=str))
        return
    print(f"\n  Targets of {project.name} · default {default} ({source})\n")
    for entry in entries:
        mark = "✓" if entry["ok"] else "✗"
        summary = f"  {entry['summary']}" if entry.get("summary") else ""
        print(f"  {mark} {entry['label']}{summary}{'  (default)' if entry['default'] else ''}")
        rows: list[tuple[str, str, str]] = [
            (key, _shown(item["value"]) + (f" ({item['note']})" if item.get("note") else ""), item["from"] or "")
            for key, item in entry.get("settings", {}).items()]
        for key, row in (entry.get("secrets") or {}).items():
            rows.append((key, *_secret_text(row)))
        if entry.get("predictions_schema"):
            rows.append(("predictions", entry["predictions_schema"], ""))
        reader = entry.get("reader")
        if reader:
            secrets = ", ".join(f"{k} {r['value']}" for k, r in reader["secrets"].items())
            who = " as ".join(str(x) for x in (reader["user"] or "<user>", reader["role"]) if x)
            own = "".join(f" · {name} {reader[name]}" for name in ("timezone", "query_tag") if reader.get(name))
            rows.append(("reader", f"{who} · {reader['authenticator']}{' · ' + secrets if secrets else ''}{own}",
                         reader["from"]))
        width = max([len(r[0]) for r in rows] + [10])
        value_width = max([len(r[1]) for r in rows] + [10])
        for key, value, origin in rows:
            print(f"      {key:<{width}}  {value:<{value_width}}  {origin}".rstrip())
        if entry.get("line"):
            print(f"      {entry['line']}")
        for problem in entry["problems"]:
            print("      " + problem.replace("\n", "\n      "))
        print()
    kinds = {entry.get("type") for entry in entries}
    if kinds == {DBT_CLOUD}:
        how = "Sync one with ml dbt-cloud sync --target NAME."
    elif DBT_CLOUD in kinds:
        how = "Build one with ml build --target NAME, or sync a dbt Cloud one with ml dbt-cloud sync --target NAME."
    else:
        how = "Build one with ml build --target NAME."
    print(f"  {how} Secrets show only as set or missing.\n")


def _shown(value: object) -> str:
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (list, dict)):
        import json

        return json.dumps(value)
    return "" if value is None else str(value)
