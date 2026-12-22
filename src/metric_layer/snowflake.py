"""Snowflake (track P4, contract 2.1 and 2.9): signing in with SnowflakeSettings,
and the profile and environment dbt gets. docs/snowflake.md has the grants the
builder and reader identities need.

Database drivers are imported only by warehouse.py and rawstore.py (rule 5 of
2.0), so the code that opens connections is warehouse.py's Snowflake half. This
module builds what those connections and dbt are given, and imports nothing
heavy (rule 12): cryptography only when a key is decrypted.

Two identities (2.9):

- the **builder** writes: `ml build` and `ml ingest`, always from SNOWFLAKE_*;
- the **reader** only selects: `ml dev`, `ml query`, `ml mcp`, `ml check` and the
  cloud's API, from SNOWFLAKE_READER_* when any is set (2.1). Its role replaces
  DuckDB's locked mode: customer SQL runs with whatever the reader can read, one
  statement at a time, with the statement timeout.

Sign-in methods, by the name ml.yml and SNOWFLAKE_AUTHENTICATOR use:

| method | connector | dbt profile | secret |
|---|---|---|---|
| key_pair (default) | SNOWFLAKE_JWT, the key as DER | snowflake_jwt | SNOWFLAKE_PRIVATE_KEY_PATH, or the PEM text in SNOWFLAKE_PRIVATE_KEY, plus SNOWFLAKE_PRIVATE_KEY_PASSPHRASE |
| pat | PROGRAMMATIC_ACCESS_TOKEN | programmatic_access_token | SNOWFLAKE_TOKEN |
| oauth | OAUTH | oauth | SNOWFLAKE_TOKEN |
| workload_identity | WORKLOAD_IDENTITY | workload_identity | none, or SNOWFLAKE_TOKEN for OIDC; SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER names AWS, AZURE, GCP or OIDC |
| password (warned) | the default | the default | SNOWFLAKE_PASSWORD |
"""

from __future__ import annotations

import sys
from typing import TYPE_CHECKING, Any, Mapping

from .files import ProjectError
from .planner import unsafe

if TYPE_CHECKING:
    from .targets import SnowflakeSettings

METHODS = ("key_pair", "pat", "workload_identity", "oauth", "password")
PROVIDERS = ("AWS", "AZURE", "GCP", "OIDC")
# What the connector calls each method (connector 5.x; the values are case-insensitive).
CONNECTOR_AUTHENTICATORS = {
    "key_pair": "SNOWFLAKE_JWT",
    "pat": "PROGRAMMATIC_ACCESS_TOKEN",
    "oauth": "OAUTH",
    "workload_identity": "WORKLOAD_IDENTITY",
}
# What dbt-snowflake 1.12 calls each method in a profile.
DBT_AUTHENTICATORS = {
    "key_pair": "snowflake_jwt",
    "pat": "programmatic_access_token",
    "oauth": "oauth",
    "workload_identity": "workload_identity",
}
# The settings a generated profile reads from variables that ml sets for dbt.
PROFILE_SETTINGS = ("account", "user", "role", "warehouse", "database", "schema")
# The secrets dbt may need. ml moves them to DBT_ENV_SECRET_<name> (2.9): dbt refuses those
# names anywhere but profiles.yml and scrubs their values from its errors, while a model
# could read a plain SNOWFLAKE_TOKEN with env_var() and dbt would write it into
# target/compiled, target/manifest.json, run_results.json and logs/dbt.log.
SECRETS = ("SNOWFLAKE_PRIVATE_KEY", "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE", "SNOWFLAKE_TOKEN", "SNOWFLAKE_PASSWORD")
PROFILE_HEADER = (
    "# Written by ml build for every run of dbt on this Snowflake target. Every value is an\n"
    "# environment variable ml sets from ml.yml and SNOWFLAKE_*; secrets come only from\n"
    "# DBT_ENV_SECRET_* names. Edit ml.yml or your variables, not this file.\n"
)
# Connector 5.x doesn't retry a result-chunk download whose connection drops; the fetch
# then fails with this text, and the result can be loaded again without re-running the
# query (what dbt-snowflake 1.12.6 does).
CHUNK_ERROR = "Failed to communicate with Snowflake to get chunk data"
PASSWORD_WARNING = (
    "  Signing in to Snowflake with a password. Snowflake is turning passwords off for service\n"
    "  users during 2026: use a key pair or a token instead (docs/snowflake.md)."
)


def provider(settings: SnowflakeSettings, variables: str | None = "SNOWFLAKE_") -> str:
    """The workload identity provider, upper case, checked."""
    name = str(getattr(settings, "workload_identity_provider", None) or "").strip().upper()
    if name not in PROVIDERS:
        where = f"{variables}WORKLOAD_IDENTITY_PROVIDER set to" if variables else "a provider:"
        raise ProjectError(f"Workload identity needs {where} AWS, AZURE, GCP or OIDC.")
    return name


def who(settings: SnowflakeSettings) -> str:
    """The identity in sentences: the user, or the workload identity's provider."""
    if settings.user:
        return str(settings.user)
    if settings.authenticator == "workload_identity":
        return f"the {getattr(settings, 'workload_identity_provider', None) or 'workload'} identity"
    return "an unnamed user"


def check_query_tag(tag: str) -> str:
    """The query tag, checked: one line, at most 2,000 characters, and no template text
    (rule 22): dbt renders profiles.yml, so {{ … }} in a tag could print a secret into
    every query's tag."""
    if len(tag) > 2000 or any(ord(c) < 32 for c in tag) or unsafe(tag):
        raise ProjectError("The Snowflake query tag must be one line of at most 2,000 characters, "
                           "without template text ({{, {% or {#) or a backslash.")
    return tag


# ---- connecting --------------------------------------------------------------------------


def account_args(account: str, connector_major: int = 5) -> dict[str, str]:
    """The connector's account arguments. Connector 5.x signs in with the whole account
    value, which fails for the dotted locator forms (xy12345.us-east-1), so the name and
    host are passed as connector 4.x built them, the way dbt-snowflake 1.12.6 does.
    `orgname-accountname` is the preferred form."""
    account = str(account).strip().replace("_", "-")
    if connector_major < 5 or "." not in account:
        return {"account": account}
    labels = account.split(".")
    name = labels[0]
    if len(labels) > 1 and labels[1] == "global":
        name = name.rsplit("-", 1)[0]
    tld = "cn" if len(labels) > 1 and labels[1].lower().startswith("cn-") else "com"
    return {"account": name, "host": f"{account}.snowflakecomputing.{tld}"}


def pem_text(text: str) -> str:
    """The PEM block alone. dbt-snowflake reads a private_key that doesn't start with
    "-" as base64 DER, so blank lines or openssl's "Bag Attributes" lines before the
    block would make dbt fail on a key ml itself accepts."""
    start, end = text.find("-----BEGIN"), text.rfind("-----END")
    if start < 0 or end < 0:
        return text
    close = text.find("-----", end + len("-----END"))
    return text[start:close + 5] + "\n" if close >= 0 else text[start:]


def private_key_der(settings: SnowflakeSettings, variables: str | None = "SNOWFLAKE_") -> bytes:
    """The key as unencrypted PKCS#8 DER, which the connector takes as `private_key`.
    ml decrypts it itself, so a wrong passphrase is a clear message before any network
    call, and connector 5.x's deprecated private_key_file_pwd is never needed. No error
    here repeats the key or the passphrase; each names the variable to fix."""
    key_variables = f"{variables}PRIVATE_KEY_PATH or {variables}PRIVATE_KEY" if variables else "a private key"
    passphrase_variable = f"{variables}PRIVATE_KEY_PASSPHRASE" if variables else "its passphrase"
    if not settings.private_key:
        raise ProjectError(f"Key-pair sign-in for {who(settings)} needs {key_variables}.")
    from cryptography.hazmat.primitives import serialization

    data = settings.private_key.encode("utf-8") if isinstance(settings.private_key, str) else bytes(settings.private_key)
    passphrase = settings.private_key_passphrase.encode("utf-8") if settings.private_key_passphrase else None
    start = f"Can't read the Snowflake private key of {who(settings)}"
    try:
        key = serialization.load_pem_private_key(data, password=passphrase)
    except TypeError:  # encrypted without a passphrase, or a passphrase for a plain key
        if passphrase is None:
            raise ProjectError(f"{start}: it is encrypted. Set {passphrase_variable}.") from None
        raise ProjectError(f"{start}: it isn't encrypted, so leave {passphrase_variable} unset.") from None
    except ValueError:
        if b"-----BEGIN" not in data:
            raise ProjectError(f"{start}: it isn't PEM text (-----BEGIN PRIVATE KEY-----). "
                               "Make one with openssl pkcs8 (docs/snowflake.md).") from None
        if passphrase is not None and b"ENCRYPTED" in data:
            raise ProjectError(f"{start}: {passphrase_variable} doesn't decrypt it.") from None
        raise ProjectError(f"{start}: it isn't a private key cryptography can load (a PKCS#8 RSA key, "
                           "encrypted with AES-256, is what Snowflake takes).") from None
    return key.private_bytes(serialization.Encoding.DER, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())


def session_parameters(settings: SnowflakeSettings, timezone: str | None = None) -> dict[str, Any]:
    """Every ml session's settings (2.9). TIMEZONE is the project's zone unless the
    settings name one, so "today" is the same on a laptop, in a build and in the
    cloud. Nothing here changes how names resolve: SQL ml writes around MetricFlow's
    names quotes them with dialects.quote_alias, as Snowflake stores them."""
    from .project import is_zone
    from .warehouse import ZONE

    zone = settings.timezone or timezone or "UTC"
    if not ZONE.match(str(zone)) or not is_zone(zone):
        raise ProjectError(f"{zone!r} isn't a time zone. Time zones look like Europe/London or UTC.")
    tag = check_query_tag(str(settings.query_tag or "ml"))
    return {
        "QUERY_TAG": tag,
        "STATEMENT_TIMEOUT_IN_SECONDS": int(settings.statement_timeout),
        "MULTI_STATEMENT_COUNT": 1,  # one statement per execute: SQL can't chain another
        "WEEK_START": 1,  # DATE_TRUNC('week') on Monday, as on DuckDB
        "TIMEZONE": str(zone),
    }


def connect_kwargs(settings: SnowflakeSettings, *, timezone: str | None = None, connector_major: int = 5,
                   variables: str | None = "SNOWFLAKE_") -> dict[str, Any]:
    """What warehouse.py passes to snowflake.connector.connect(). The authenticator
    is always explicit: the connector refuses a key together with the default one.
    `variables` names where the settings came from, for messages."""
    method = settings.authenticator
    if method not in METHODS:
        raise ProjectError(f"{variables or 'SNOWFLAKE_'}AUTHENTICATOR must be one of: {', '.join(METHODS)}.")
    token = f"{variables}TOKEN" if variables else "a token"
    kwargs: dict[str, Any] = {
        **account_args(settings.account, connector_major),
        "warehouse": settings.warehouse,
        "database": settings.database,
        "schema": settings.schema,
        "application": "ml",
        "login_timeout": 30,
        "client_session_keep_alive": False,
        # No OS keychain on a server; only browser, MFA and OAuth-code flows would use it.
        "client_store_temporary_credential": False,
        # ? marks, bound by the server: the same marks the DuckDB warehouse takes.
        "paramstyle": "qmark",
        "session_parameters": session_parameters(settings, timezone),
    }
    if settings.user:
        kwargs["user"] = settings.user
    if settings.role:
        kwargs["role"] = settings.role
    if method == "key_pair":
        kwargs["authenticator"] = CONNECTOR_AUTHENTICATORS[method]
        kwargs["private_key"] = private_key_der(settings, variables)
    elif method in ("pat", "oauth"):
        if not settings.token:
            raise ProjectError(f"Signing in to Snowflake as {who(settings)} with {method} needs {token}.")
        kwargs["authenticator"] = CONNECTOR_AUTHENTICATORS[method]
        kwargs["token"] = settings.token
    elif method == "workload_identity":
        name = provider(settings, variables)
        kwargs["authenticator"] = CONNECTOR_AUTHENTICATORS[method]
        kwargs["workload_identity_provider"] = name
        if name == "OIDC":
            if not settings.token:
                raise ProjectError(f"Workload identity with OIDC needs the identity token in {token}.")
            kwargs["token"] = settings.token
    else:  # password: the connector's default authenticator
        if not settings.password:
            password = f"{variables}PASSWORD" if variables else "a password"
            raise ProjectError(f"Signing in to Snowflake as {who(settings)} with a password needs {password}.")
        kwargs["password"] = settings.password
    return kwargs


_warned: set[tuple[str, str]] = set()


def warn_password(settings: SnowflakeSettings) -> None:
    """Once per identity and process, on stderr (stdout may be data, rule 14)."""
    key = (str(settings.account), str(settings.user))
    if settings.authenticator == "password" and key not in _warned:
        _warned.add(key)
        print(PASSWORD_WARNING, file=sys.stderr)


# ---- dbt -----------------------------------------------------------------------------------


def _variable(name: str) -> str:
    return "{{ env_var('%s') }}" % name


def _secret(name: str) -> str:
    return "{{ env_var('DBT_ENV_SECRET_%s') }}" % name


def profile_output(settings: SnowflakeSettings) -> dict[str, Any]:
    """The dbt target ml writes for a Snowflake build (2.9): only env_var() values, so
    the file holds no secret, and secrets only from DBT_ENV_SECRET_* names. Its fields
    depend on the sign-in method, so it is generated, never committed."""
    method = settings.authenticator
    output: dict[str, Any] = {"type": "snowflake"}
    for key in ("account", "warehouse", "database", "schema"):
        output[key] = _variable(f"SNOWFLAKE_{key.upper()}")
    check_query_tag(str(settings.query_tag or "ml"))
    output.update({
        "threads": int(settings.threads),
        "query_tag": _variable("SNOWFLAKE_QUERY_TAG"),
        "client_session_keep_alive": False,
        "connect_retries": 2,
        "connect_timeout": 30,
    })
    if settings.user:
        output["user"] = _variable("SNOWFLAKE_USER")
    if settings.role:
        output["role"] = _variable("SNOWFLAKE_ROLE")
    if method == "key_pair":
        output["authenticator"] = DBT_AUTHENTICATORS[method]
        output["private_key"] = _secret("SNOWFLAKE_PRIVATE_KEY")
        if settings.private_key_passphrase:
            output["private_key_passphrase"] = _secret("SNOWFLAKE_PRIVATE_KEY_PASSPHRASE")
    elif method in ("pat", "oauth"):
        output["authenticator"] = DBT_AUTHENTICATORS[method]
        output["token"] = _secret("SNOWFLAKE_TOKEN")
    elif method == "workload_identity":
        output["authenticator"] = DBT_AUTHENTICATORS[method]
        output["workload_identity_provider"] = provider(settings)
        if provider(settings) == "OIDC":
            output["token"] = _secret("SNOWFLAKE_TOKEN")
    else:
        output["password"] = _secret("SNOWFLAKE_PASSWORD")
    return output


def dbt_env(settings: SnowflakeSettings, env: Mapping[str, str]) -> dict[str, str]:
    """dbt's environment for a Snowflake build: the builder's resolved settings as
    SNOWFLAKE_* (a setting from ml.yml too, since the profile reads only variables),
    its secrets moved to DBT_ENV_SECRET_* names, and every other Snowflake secret,
    the reader's included, left out, so no model can read one with env_var()."""
    out = {k: v for k, v in env.items()
           if not (k.startswith("SNOWFLAKE_READER_") or k in SECRETS or k == "SNOWFLAKE_PRIVATE_KEY_PATH"
                   or k.startswith("DBT_ENV_SECRET_SNOWFLAKE_"))}
    for key in PROFILE_SETTINGS:
        value = getattr(settings, key, None)
        if value:
            out[f"SNOWFLAKE_{key.upper()}"] = str(value)
        else:
            out.pop(f"SNOWFLAKE_{key.upper()}", None)
    out["SNOWFLAKE_QUERY_TAG"] = check_query_tag(str(settings.query_tag or "ml"))
    key = pem_text(settings.private_key) if settings.private_key and settings.authenticator == "key_pair" else None
    secrets = {
        "SNOWFLAKE_PRIVATE_KEY": key,
        "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE": settings.private_key_passphrase if settings.authenticator == "key_pair" else None,
        "SNOWFLAKE_TOKEN": settings.token if settings.authenticator in ("pat", "oauth", "workload_identity") else None,
        "SNOWFLAKE_PASSWORD": settings.password if settings.authenticator == "password" else None,
    }
    for name, value in secrets.items():
        if value:
            out[f"DBT_ENV_SECRET_{name}"] = value
    return out
