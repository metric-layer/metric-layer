"""Offline tests of Snowflake support (contract 2.9, 6.9 and 7.2's P4 row).

No account and no network: every test runs with every way to reach Snowflake
blocked (the spike's guard, the `blocked` fixture: the connector's connect() and
Connection raise, and sockets reach only this machine), and fails if anything
tried. The warehouse runs SQL on fake connections; dbt runs `parse` only, in a
guarded process. Run them with the snowflake extra: uv run pytest -m snowflake.

The first 22 are the spike's (spike-snowflake.md section 6), moved onto the real
code; the rest are 7.2's P4 row and Part 11's rows for P4 (11.6.5).
"""

from __future__ import annotations

import datetime as dt
import decimal
import json
import os
import re
import subprocess
import sys
import threading
import time
import warnings
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest
import yaml

pytestmark = pytest.mark.snowflake
snowflake_connector = pytest.importorskip("snowflake.connector")

from metric_layer import dbt, snowflake  # noqa: E402
from metric_layer.files import ProjectError  # noqa: E402
from metric_layer.planner import filter_clause  # noqa: E402
from metric_layer.project import load_project  # noqa: E402
from metric_layer.targets import SnowflakeSettings  # noqa: E402
from metric_layer.warehouse import (  # noqa: E402
    DatabaseError,
    ServingLimits,
    SnowflakeBuild,
    SnowflakeQueryError,
    SnowflakeWarehouse,
    Warehouse,
    normalize,
    store_with_insert,
    store_with_write_pandas,
)

PASSPHRASE = "test-passphrase-not-a-secret"
TODAY = date(2026, 12, 18)
# What any Windows process needs from its environment, in the children these tests start with an
# environment of their own: Winsock won't start without SYSTEMROOT (WinError 10106 on import asyncio),
# and Python wants a temp folder. Nothing elsewhere.
WINDOWS_BASICS = {name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")
                  if sys.platform == "win32" and name in os.environ}

BASE = {
    "SNOWFLAKE_ACCOUNT": "placeholder-0000",
    "SNOWFLAKE_USER": "ML_BUILD_SVC",
    "SNOWFLAKE_ROLE": "ML_BUILDER",
    "SNOWFLAKE_WAREHOUSE": "ML_WH",
    "SNOWFLAKE_DATABASE": "ANALYTICS",
    "SNOWFLAKE_SCHEMA": "ML_DEV",
}
METHOD_NAMES = ("key_pair", "key_pair_pem", "pat", "oauth", "workload_identity", "password")
SECRETS = ("pat-secret-value", "oauth-token-value", "password-secret-value", "oidc-token-value", PASSPHRASE)

# Runs one dbt command in this process with every way to reach Snowflake blocked,
# then says whether dbt tried (the spike's dbt_guarded.py).
GUARD = '''
import socket
import sys

import snowflake.connector

ATTEMPTS = []


class Blocked(RuntimeError):
    pass


def blocked(*args, **kwargs):
    ATTEMPTS.append(sorted(kwargs))
    raise Blocked("BLOCKED: snowflake.connector.connect was called")


snowflake.connector.connect = blocked
snowflake.connector.Connection.__init__ = blocked
_connect = socket.socket.connect


def local_only(self, address):
    host = address[0] if isinstance(address, tuple) else address
    if isinstance(host, str) and (host.startswith("/") or host in ("127.0.0.1", "::1", "localhost")):
        return _connect(self, address)
    ATTEMPTS.append(["socket", str(address)])
    raise Blocked(f"BLOCKED: socket connect to {address}")


socket.socket.connect = local_only

from dbt.cli.main import dbtRunner  # noqa: E402

result = dbtRunner().invoke(sys.argv[1:])
print(f"== success={result.success} connect_attempts={len(ATTEMPTS)}")
if result.exception is not None:
    print("exception:", type(result.exception).__name__, str(result.exception)[:800])
'''

# Two metrics with date arithmetic, as the spike added to its copy of the template.
EXTRA_METRICS = """\
      - name: gross_adds_trailing_7d
        label: Gross adds, 7 days
        type: cumulative
        input_metric: gross_adds
        window: 7 days
      - name: gross_adds_week_ago
        label: Gross adds a week earlier
        type: derived
        expr: prev
        input_metrics:
          - name: gross_adds
            alias: prev
            offset_window: 7 days
"""


# ---- the guard and the fixtures -------------------------------------------------------------

# What the raw schemas hold, as `ml ingest --list` would say for the template's source once
# it has been ingested: listing them is dlt's job, and dlt would connect.
RAW_LISTING = {"exchange_rates": {"tables": {"rates": 1500}, "loaded_at": 1766016000}}


class _Prepared(Exception):
    """ml build reached its first dbt command: everything before it has run."""


def prepare_like_ml_build(project, target, settings, env, atomic: bool = False) -> None:
    """Runs ml build itself up to its first dbt command, so dbt sees what a Snowflake
    build gives it: ingestion's sources (ingest.prepare_for_build), the prediction and
    plan models, and dbtsteps' preparation. Only the raw schemas' listing is answered
    here (RAW_LISTING); dbt isn't run."""
    from metric_layer import build as build_module
    from metric_layer import ingest

    def first_dbt_command(context, args):
        raise _Prepared

    def snowflake_build(project, target, **kwargs):
        return SnowflakeBuild(project, target, settings=settings, connect=refuse_connect, atomic=atomic, **kwargs)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(ingest, "_child_list", lambda project, target, names: {
            name: RAW_LISTING[name] for name in names if name in RAW_LISTING})
        patch.setattr(build_module, "run_dbt", first_dbt_command)
        patch.setattr(build_module, "begin_build", snowflake_build)
        with pytest.raises(_Prepared):
            build_module.build(project, say=lambda line: None, target=target, env=env)


@pytest.fixture(autouse=True)
def blocked(monkeypatch):
    """Every way to reach Snowflake raises, and is counted: a test that tried fails."""
    import socket

    attempts: list = []

    def refuse(*args, **kwargs):
        attempts.append(sorted(kwargs))
        raise RuntimeError("BLOCKED: a Snowflake connection was attempted")

    monkeypatch.setattr(snowflake_connector, "connect", refuse)
    monkeypatch.setattr(snowflake_connector.Connection, "__init__", refuse)
    real = socket.socket.connect

    def local_only(self, address):
        host = address[0] if isinstance(address, tuple) else address
        if isinstance(host, str) and (host.startswith("/") or host in ("127.0.0.1", "::1", "localhost")):
            return real(self, address)
        attempts.append(["socket", str(address)])
        raise RuntimeError(f"BLOCKED: socket connect to {address}")

    monkeypatch.setattr(socket.socket, "connect", local_only)
    yield attempts
    assert not attempts, f"a test reached for Snowflake: {attempts}"


@pytest.fixture(scope="module")
def key(tmp_path_factory) -> Path:
    """A throwaway encrypted PKCS#8 key, made for these tests."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import rsa

    private = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = private.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                serialization.BestAvailableEncryption(PASSPHRASE.encode()))
    path = tmp_path_factory.mktemp("keys") / "rsa_key.p8"
    path.write_bytes(pem)
    return path


def method_env(name: str, key: Path) -> dict[str, str]:
    return {
        "key_pair": {"SNOWFLAKE_PRIVATE_KEY_PATH": str(key), "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE": PASSPHRASE},
        "key_pair_pem": {"SNOWFLAKE_PRIVATE_KEY": key.read_text(encoding="utf-8"), "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE": PASSPHRASE},
        "pat": {"SNOWFLAKE_AUTHENTICATOR": "pat", "SNOWFLAKE_TOKEN": "pat-secret-value"},
        "oauth": {"SNOWFLAKE_AUTHENTICATOR": "oauth", "SNOWFLAKE_TOKEN": "oauth-token-value"},
        "workload_identity": {"SNOWFLAKE_AUTHENTICATOR": "workload_identity",
                              "SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER": "gcp"},
        "password": {"SNOWFLAKE_AUTHENTICATOR": "password", "SNOWFLAKE_PASSWORD": "password-secret-value"},
    }[name]


def settings_for(name: str, key: Path, **more: str) -> SnowflakeSettings:
    return SnowflakeSettings.from_env({**BASE, **method_env(name, key), **more})


@pytest.fixture(scope="module")
def sf_project(tmp_path_factory, key):
    """The template with two date-arithmetic metrics and its prediction's dbt files,
    parsed by dbt against a Snowflake target through ml's own profile, environment
    and arguments, in a guarded process: what a Snowflake build's first step reads."""
    from metric_layer.scaffold import create_project

    root = create_project(tmp_path_factory.mktemp("sf") / "demo", zone="America/Los_Angeles")
    metrics = root / "pipeline" / "models" / "metrics.yml"
    text = metrics.read_text(encoding="utf-8")
    anchor = "        config: {meta: {format: currency}}\n\n  - name: dim_brands"
    assert anchor in text
    metrics.write_text(text.replace(anchor, "        config: {meta: {format: currency}}\n" + EXTRA_METRICS
                                    + "\n  - name: dim_brands"), encoding="utf-8")
    project = load_project(root)
    env = {**BASE, **method_env("key_pair", key)}
    target = project.target("snowflake", env=env)
    settings = SnowflakeSettings.from_env(env, base=target.settings)
    prepare_like_ml_build(project, target, settings, env)
    context = SnowflakeBuild(project, target, today=TODAY, timezone="America/Los_Angeles", settings=settings,
                             atomic=False)
    guard = tmp_path_factory.mktemp("guard") / "dbt_guarded.py"
    guard.write_text(GUARD, encoding="utf-8")
    child = dbt.dbt_env(context, base={**env, **WINDOWS_BASICS, "PATH": "/usr/bin:/bin", "HOME": str(root),
                                        "HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"})
    started = time.monotonic()
    done = subprocess.run([sys.executable, "-I", str(guard), "parse", "--no-partial-parse", *dbt.dbt_args(context)],
                          env=child, capture_output=True, text=True, encoding="utf-8", cwd=root / "pipeline")
    return SimpleNamespace(project=project, target=target, settings=settings, context=context, env=env,
                           child_env=child, output=done.stdout + done.stderr, seconds=time.monotonic() - started,
                           manifest=project.dbt_target / "semantic_manifest.json",
                           dbt_manifest=project.dbt_target / "manifest.json")


class CompileOnly(Warehouse):
    """A warehouse that only names a dialect: compiling never runs SQL."""

    def __init__(self, dialect: str):
        self.dialect = dialect

    def run(self, sql, metrics=()):
        raise AssertionError("compile only")

    def sql(self, text, params=()):
        raise AssertionError("compile only")

    def query(self, sql, params=(), limits=None, *, metrics=()):
        raise AssertionError("compile only")


def refuse_connect(**kwargs):
    raise AssertionError("compiling must not sign in")


@pytest.fixture(scope="module")
def engines(sf_project):
    from metric_layer.engine import Engine

    assert "success=True connect_attempts=0" in sf_project.output, sf_project.output[-3000:]
    snowflake_warehouse = SnowflakeWarehouse(sf_project.settings, connect=refuse_connect)
    return {"snowflake": Engine(sf_project.manifest, snowflake_warehouse),
            "duckdb": Engine(sf_project.manifest, CompileOnly("duckdb"))}


# ---- profile generation (the spike's tests 1 to 5) ------------------------------------------------


def profile_text(tmp_path: Path, settings: SnowflakeSettings, name: str = "snowflake") -> str:
    (tmp_path / "ml.yml").write_text(f"name: demo\ntargets:\n  {name}:\n    type: snowflake\n", encoding="utf-8")
    (tmp_path / "pipeline").mkdir(exist_ok=True)
    (tmp_path / "pipeline" / "dbt_project.yml").write_text("name: pipeline\nprofile: ml\n", encoding="utf-8")
    project = load_project(tmp_path)
    folder = dbt.write_profile(project, project.target(name, env=BASE), settings)
    return (folder / "profiles.yml").read_text(encoding="utf-8")


@pytest.mark.parametrize("method", METHOD_NAMES)
def test_profile_has_only_env_var_references(method, key, tmp_path):
    text = profile_text(tmp_path, settings_for(method, key))
    for secret in (*SECRETS, "PRIVATE KEY-----", str(key)):
        assert secret not in text
    assert text.startswith(snowflake.PROFILE_HEADER)
    target = yaml.safe_load(text)["ml"]["outputs"]["snowflake"]
    assert target["type"] == "snowflake"
    assert target["account"] == "{{ env_var('SNOWFLAKE_ACCOUNT') }}"
    for value in target.values():
        assert not isinstance(value, str) or "{{" not in value or value.startswith("{{ env_var('")


def test_profile_picks_the_dbt_authenticator(key):
    assert snowflake.profile_output(settings_for("key_pair", key))["authenticator"] == "snowflake_jwt"
    assert snowflake.profile_output(settings_for("pat", key))["authenticator"] == "programmatic_access_token"
    wif = snowflake.profile_output(settings_for("workload_identity", key))
    assert wif["authenticator"] == "workload_identity" and wif["workload_identity_provider"] == "GCP"
    assert "authenticator" not in snowflake.profile_output(settings_for("password", key))
    oauth = snowflake.profile_output(settings_for("pat", key, SNOWFLAKE_AUTHENTICATOR="oauth"))
    assert oauth["authenticator"] == "oauth" and oauth["token"] == "{{ env_var('DBT_ENV_SECRET_SNOWFLAKE_TOKEN') }}"


def test_profile_names_missing_variables():
    with pytest.raises(ProjectError) as missing:
        SnowflakeSettings.from_env({"SNOWFLAKE_ACCOUNT": "x", "SNOWFLAKE_AUTHENTICATOR": "pat", "SNOWFLAKE_TOKEN": "t"})
    for name in ("SNOWFLAKE_USER", "SNOWFLAKE_ROLE", "SNOWFLAKE_WAREHOUSE", "SNOWFLAKE_DATABASE", "SNOWFLAKE_SCHEMA"):
        assert name in str(missing.value)  # all in one message
    with pytest.raises(ProjectError, match="SNOWFLAKE_PRIVATE_KEY_PATH"):  # no credentials: the default is a key pair
        SnowflakeSettings.from_env(BASE)
    with pytest.raises(ProjectError, match="SNOWFLAKE_AUTHENTICATOR must be one of"):
        SnowflakeSettings.from_env({**BASE, "SNOWFLAKE_AUTHENTICATOR": "externalbrowser"})


def test_dbt_env_moves_secrets_to_dbt_secret_names(key):
    env = {**BASE, **method_env("pat", key), "SNOWFLAKE_READER_TOKEN": "reader-token", "SNOWFLAKE_PASSWORD": "stray"}
    moved = snowflake.dbt_env(SnowflakeSettings.from_env(env), env)
    assert moved["DBT_ENV_SECRET_SNOWFLAKE_TOKEN"] == "pat-secret-value"
    for gone in ("SNOWFLAKE_TOKEN", "SNOWFLAKE_READER_TOKEN", "SNOWFLAKE_PASSWORD"):
        assert gone not in moved  # a model can't read them with env_var()
    assert "reader-token" not in moved.values() and "stray" not in moved.values()


def test_dbt_parse_works_offline(sf_project):
    """dbt parse with ml's generated profile, environment and arguments: every
    Snowflake connection blocked, none attempted, and no secret written by dbt."""
    assert "success=True connect_attempts=0" in sf_project.output, sf_project.output[-3000:]
    written = [p for folder in (sf_project.project.dbt_target, sf_project.project.pipeline / "logs")
               if folder.exists() for p in folder.rglob("*") if p.is_file()]
    assert written
    for path in written:
        data = path.read_bytes()
        assert b"PRIVATE KEY" not in data and PASSPHRASE.encode() not in data, path


# ---- SQL rendering (the spike's tests 6 and 7) ----------------------------------------------------


def test_snowflake_sql_uses_dateadd_and_the_manifest_relations(engines):
    args = (["gross_adds_trailing_7d"], ["metric_time__day"])
    options = {"start": date(2026, 11, 2), "end": date(2026, 12, 13)}
    snowflake_sql = "\n".join(engines["snowflake"].sql(*args, **options))
    duckdb_sql = "\n".join(engines["duckdb"].sql(*args, **options))
    assert "DATEADD(day, -7, " in snowflake_sql and "INTERVAL 7 day" not in snowflake_sql
    assert "INTERVAL 7 day" in duckdb_sql
    assert "ANALYTICS.ML_DEV.fct_marketing marketing_src" in snowflake_sql  # names from the Snowflake manifest
    assert "FROM ANALYTICS.ML_DEV.metricflow_time_spine" in snowflake_sql


def test_filters_render_the_same_in_both_dialects(engines):
    where = [filter_clause("brand__name", ["Aurora", "Bolt"])]
    args = (["predicted_gross_adds"], ["metric_time__week", "brand__name"])
    options = {"start": date(2026, 11, 2), "end": date(2026, 12, 13), "where": where}
    snowflake_sql = engines["snowflake"].sql(*args, **options)
    joined = "\n".join(snowflake_sql)
    assert "brand__name in ('Aurora', 'Bolt')" in joined
    assert "'2026-11-02'" in joined and "'2026-12-13'" in joined
    assert "ANALYTICS.ML_DEV.fct_predicted_gross_adds" in joined
    assert snowflake_sql == engines["duckdb"].sql(*args, **options)


# ---- connecting (the spike's tests 8 to 11) -------------------------------------------------------


@pytest.mark.parametrize("method", METHOD_NAMES)
def test_connect_kwargs_are_accepted_by_the_connector(method, key):
    """Connector 5.x's own parser takes them with no unknown or deprecated names; it
    runs before any network call."""
    from snowflake.connector import ConnectionConfig

    kwargs = snowflake.connect_kwargs(settings_for(method, key), timezone="America/Los_Angeles")
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        config = ConnectionConfig.from_kwargs(**kwargs)
    assert config._extra == {}
    config.to_proto_options()  # every value is a type the core accepts
    assert config.session_parameters["MULTI_STATEMENT_COUNT"] == 1
    assert config.session_parameters["TIMEZONE"] == "America/Los_Angeles"
    assert config.session_parameters["WEEK_START"] == 1 and config.paramstyle == "qmark"


def test_private_key_is_decrypted_to_der(key):
    der = snowflake.private_key_der(settings_for("key_pair", key))
    assert der[:1] == b"\x30"  # an ASN.1 sequence: unencrypted PKCS#8
    wrong = settings_for("key_pair", key, SNOWFLAKE_PRIVATE_KEY_PASSPHRASE="nope")
    with pytest.raises(ProjectError, match="Can't read the Snowflake private key") as failed:
        snowflake.private_key_der(wrong)
    assert "nope" not in str(failed.value) and "PRIVATE KEY-----" not in str(failed.value)


def test_account_forms():
    assert snowflake.account_args("myorg-myaccount", 5) == {"account": "myorg-myaccount"}
    assert snowflake.account_args("xy12345.us-east-1", 5) == {"account": "xy12345",
                                                              "host": "xy12345.us-east-1.snowflakecomputing.com"}
    assert snowflake.account_args("xy12345.us-east-1", 4) == {"account": "xy12345.us-east-1"}
    assert snowflake.account_args("my_org-acct", 5) == {"account": "my-org-acct"}
    assert snowflake.account_args("xy12345.cn-north-1", 5)["host"].endswith(".snowflakecomputing.cn")


class FakeCursor:
    def __init__(self, connection, result=None):
        self.connection, self.result, self.closed = connection, result, False
        self.sfqid = "01b2-fake"
        self.description = [(c,) for c in (result.columns if result is not None else [])]

    def execute(self, operation=None, parameters=None, **kwargs):
        self.connection.statements.append((operation, parameters))
        self.connection.execute_kwargs.append(kwargs)
        if self.connection.fail is not None:
            error, self.connection.fail = self.connection.fail, None
            raise error
        if self.connection.delay:
            time.sleep(self.connection.delay)
        return self

    def executemany(self, operation, rows):
        self.connection.statements.append((operation, list(rows)))
        return self

    def fetch_pandas_all(self, **kwargs):
        self.connection.fetch_kwargs.append(kwargs)
        if self.connection.fetch_fails:
            self.connection.fetch_fails -= 1
            raise RuntimeError("Failed to communicate with Snowflake to get chunk data")
        return self.result.copy()

    def fetch_pandas_batches(self, **kwargs):
        self.connection.fetch_kwargs.append(kwargs)
        frame = self.result
        for start in range(0, len(frame), 2):
            yield frame.iloc[start:start + 2].copy()

    def query_result(self, qid):
        self.connection.statements.append((f"query_result {qid}", None))
        return self

    def fetchall(self):
        operation = self.connection.statements[-1][0]
        if "INFER_SCHEMA" in operation:
            return [("ROW_ID", "TEXT"), ("PERIOD", "DATE"), ("BRAND", "TEXT"), ("PREDICTED", "REAL")]
        if operation.startswith("COPY INTO"):
            return [("file0.txt", "LOADED", 2, 2, 1, 0, None, None, None, None)]
        return []

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, result=None):
        self.statements, self.fetch_kwargs, self.execute_kwargs, self.cursors = [], [], [], []
        self.result = result
        self.fail = None
        self.fetch_fails = 0
        self.delay = 0.0
        self._closed = False

    def cursor(self, cls=None):
        cursor = FakeCursor(self, self.result)
        self.cursors.append(cursor)
        return cursor

    def is_closed(self):
        return self._closed

    def close(self):
        self._closed = True


def snowflake_result() -> pd.DataFrame:
    """What fetch_pandas_all(date_as_object=False) gives for a Snowflake result."""
    return pd.DataFrame({
        "METRIC_TIME__WEEK": pd.to_datetime(["2026-11-30", "2026-12-07"]).astype("datetime64[ms]"),
        "BRAND__NAME": pd.Series(["Aurora", "Bolt"], dtype="str"),
        "GROSS_ADDS": pd.Series([6750, 9748], dtype="int32"),
        "BIG": pd.Series([decimal.Decimal("123456789012345678901234"), decimal.Decimal(7)], dtype=object),
    })


def test_warehouse_runs_sql_and_returns_duckdb_shaped_frames(key):
    calls, connections = [], []

    def connect(**kwargs):
        calls.append(kwargs)
        connections.append(FakeConnection(snowflake_result()))
        return connections[-1]

    warehouse = SnowflakeWarehouse(settings_for("pat", key), connect=connect)
    frame = warehouse.run("SELECT 1", metrics=["gross_adds", "big"])
    warehouse.run("SELECT 2", metrics=["gross_adds"])
    assert len(calls) == 1  # one connection, reused
    assert calls[0]["authenticator"] == "PROGRAMMATIC_ACCESS_TOKEN" and calls[0]["token"] == "pat-secret-value"
    connection = connections[0]
    assert [s for s, _ in connection.statements] == ["SELECT 1", "SELECT 2"]
    assert connection.fetch_kwargs[0] == {"date_as_object": False}
    assert all(c.closed for c in connection.cursors)
    assert list(frame.columns) == ["metric_time__week", "brand__name", "gross_adds", "big"]
    assert str(frame["gross_adds"].dtype) == "float64" and str(frame["big"].dtype) == "float64"
    assert pd.api.types.is_datetime64_any_dtype(frame["metric_time__week"])


# ---- writing predictions (the spike's tests 12 to 14) -----------------------------------------------


def prediction_frame() -> pd.DataFrame:
    return pd.DataFrame({
        "row_id": ["Aurora|2026-12-14", "Bolt|2026-12-14"],
        "period": [dt.date(2026, 12, 14)] * 2,
        "brand": ["Aurora", "Bolt"],
        "predicted": [812.5, 1022.0],
    })


def test_predictions_schema_is_per_environment(tmp_path):
    (tmp_path / "ml.yml").write_text("name: demo\n", encoding="utf-8")
    project = load_project(tmp_path)
    dev = project.target("snowflake", env={**BASE, "SNOWFLAKE_SCHEMA": "ml_dev"})
    prod = project.target("snowflake", env={**BASE, "SNOWFLAKE_SCHEMA": "ML_PROD"})
    assert dev.predictions_schema == "ML_DEV_PREDICTIONS" and prod.predictions_schema == "ML_PROD_PREDICTIONS"
    assert dev.predictions_source_schema == "{{ target.schema }}_predictions"


def test_store_with_insert_statements():
    connection = FakeConnection()
    rows = store_with_insert(connection, "analytics", "ml_dev_predictions", "predicted_gross_adds", prediction_frame())
    sql = [s for s, _ in connection.statements]
    assert rows == 2
    assert sql[0] == "create schema if not exists ANALYTICS.ML_DEV_PREDICTIONS"
    assert sql[1] == ("create or replace transient table ANALYTICS.ML_DEV_PREDICTIONS.PREDICTED_GROSS_ADDS__ML_NEW "
                      "(ROW_ID VARCHAR, PERIOD DATE, BRAND VARCHAR, PREDICTED FLOAT)")
    assert sql[2] == ("insert into ANALYTICS.ML_DEV_PREDICTIONS.PREDICTED_GROSS_ADDS__ML_NEW "
                      "(ROW_ID, PERIOD, BRAND, PREDICTED) values (?, ?, ?, ?)")
    assert connection.statements[2][1][0] == ("Aurora|2026-12-14", dt.date(2026, 12, 14), "Aurora", 812.5)
    assert sql[3] == ("create or replace table ANALYTICS.ML_DEV_PREDICTIONS.PREDICTED_GROSS_ADDS copy grants "
                      "as select * from ANALYTICS.ML_DEV_PREDICTIONS.PREDICTED_GROSS_ADDS__ML_NEW")
    assert sql[4] == "drop table if exists ANALYTICS.ML_DEV_PREDICTIONS.PREDICTED_GROSS_ADDS__ML_NEW"


def test_write_pandas_statements():
    """The real write_pandas, with a fake connection: the SQL it would send."""
    connection = FakeConnection()
    rows = store_with_write_pandas(connection, "analytics", "ml_dev_predictions", "predicted_gross_adds",
                                   prediction_frame())
    assert rows == 2
    sql = [s for s, _ in connection.statements]
    kinds = [s.split(" (")[0].split(" '")[0].split(" IDENTIFIER")[0] for s in sql]
    assert kinds == [
        "create schema if not exists ANALYTICS.ML_DEV_PREDICTIONS",
        "CREATE TEMPORARY STAGE", "PUT", "CREATE TEMPORARY FILE FORMAT",
        "SELECT * FROM TABLE(INFER_SCHEMA(LOCATION => ?, FILE_FORMAT => ?))",
        "CREATE TRANSIENT TABLE IF NOT EXISTS", "COPY INTO", "DROP TABLE IF EXISTS", "ALTER TABLE",
        "create or replace table ANALYTICS.ML_DEV_PREDICTIONS.PREDICTED_GROSS_ADDS copy grants "
        "as select * from ANALYTICS.ML_DEV_PREDICTIONS.PREDICTED_GROSS_ADDS__ML_NEW",
        "drop table if exists ANALYTICS.ML_DEV_PREDICTIONS.PREDICTED_GROSS_ADDS__ML_NEW",
    ]
    # Unquoted upper-case names, so dbt's source() and MetricFlow find them.
    assert connection.statements[7][1] == ("ANALYTICS.ML_DEV_PREDICTIONS.PREDICTED_GROSS_ADDS__ML_NEW",)
    assert "ROW_ID TEXT, PERIOD DATE, BRAND TEXT, PREDICTED REAL" in sql[5]


# ---- 7.2's P4 row: compiling ----------------------------------------------------------------------


def test_every_template_metric_compiles_for_snowflake(engines, sf_project):
    """Every metric of the template, its prediction included, by each grain and each
    dimension it has, with a filter: Snowflake SQL that reads the manifest's tables."""
    engine = engines["snowflake"]
    # the template's own, its prediction, and P3's exchange rates (2.2's portable SQL)
    assert {"gross_adds", "spend", "cpa", "predicted_gross_adds", "exchange_rate", "spend_converted"} <= set(engine.metrics)
    compiled = 0
    for name in engine.metrics:
        dimensions = [d for d in engine.dimensions(name) if d not in engine.time_dimensions]
        for group_by in (["metric_time__day"], ["metric_time__week"], ["metric_time__month"],
                         *[[d] for d in dimensions], ["metric_time__week", *dimensions[:1]]):
            statements = engine.sql([name], group_by, start=date(2026, 11, 5), end=date(2026, 12, 9))
            joined = "\n".join(statements)
            assert "ANALYTICS.ML_DEV." in joined and '"warehouse"' not in joined, (name, group_by)
            compiled += 1
        if "brand__name" in dimensions:
            where = [filter_clause("brand__name", ["Aurora", "O'Brien"])]
            joined = "\n".join(engine.sql([name], ["brand__name"], where=where))
            assert "('Aurora', 'O''Brien')" in joined
    assert compiled >= 4 * 5
    # Several metrics at once: one request per base grain, as on DuckDB.
    assert engine.sql(["gross_adds", "spend", "cpa"], ["metric_time__day"], start=date(2026, 12, 1), end=date(2026, 12, 7))


def test_the_prediction_reads_its_environments_own_schema(sf_project):
    """2.1's per-environment predictions schema, as dbt resolves the generated source."""
    graph = json.loads(sf_project.dbt_manifest.read_text(encoding="utf-8"))
    source = next(s for s in graph["sources"].values() if s["name"] == "predicted_gross_adds")
    assert source["schema"].upper() == "ML_DEV_PREDICTIONS" and source["database"] == "ANALYTICS"
    assert source["relation_name"] == "ANALYTICS.ML_DEV_predictions.predicted_gross_adds"
    model = graph["nodes"]["model.pipeline.fct_marketing"]
    assert (model["database"], model["schema"]) == ("ANALYTICS", "ML_DEV")


def test_the_portable_template_sql_compiles_for_snowflake(sf_project):
    """fct_marketing and the time spine use dbt's cross-database macros: dbt
    compiles them against the Snowflake profile with no connection, and no
    DuckDB-only syntax is left. Plain dbt given ml_today as a YAML date works too."""
    guard = sf_project.project.root.parent / "compile_guard.py"
    guard.write_text(GUARD, encoding="utf-8")
    args = dbt.dbt_args(sf_project.context)
    for today in (None, "{ml_today: 2026-12-18}"):  # ml's JSON string, then a date
        if today is not None:
            args[args.index("--vars") + 1] = today
        done = subprocess.run(
            [sys.executable, "-I", str(guard), "compile", "--no-populate-cache", "--no-introspect",
             "--select", "fct_marketing", "metricflow_time_spine", "dim_currencies", "fct_exchange_rates",
             "fct_spend_fx", *args],
            env=sf_project.child_env, capture_output=True, text=True, encoding="utf-8", cwd=sf_project.project.pipeline)
        assert "success=True connect_attempts=0" in done.stdout, (done.stdout + done.stderr)[-3000:]
        compiled = sf_project.project.dbt_target / "compiled" / "pipeline" / "models"
        fact = (compiled / "fct_marketing.sql").read_text(encoding="utf-8").lower()
        spine = (compiled / "metricflow_time_spine.sql").read_text(encoding="utf-8").lower()
        for duckdb_only in ("generate_series(", "interval ", "hash(", "::", " % ", "row_number() over ()"):
            assert duckdb_only not in fact and duckdb_only not in spine, duckdb_only
        assert "dateadd(" in fact and "datediff(" in fact and "cast('2026-12-18' as date)" in fact
        assert "dateadd(" in spine
        days = (date(2026, 12, 18) - date(2020, 1, 1)).days + 366
        assert f"<= {days}" in spine
        # P3's exchange-rate models (2.2): portable too, reading this environment's raw schema
        for model in ("fct_exchange_rates", "fct_spend_fx", "dim_currencies"):
            text = (compiled / f"{model}.sql").read_text(encoding="utf-8").lower()
            for duckdb_only in ("generate_series(", "interval ", "::", "strftime(", "list_"):
                assert duckdb_only not in text, (model, duckdb_only)
        fx = (compiled / "fct_exchange_rates.sql").read_text(encoding="utf-8")
        # P3 names the raw schema from target.schema, PP-ingest in full (D22.7): either way this environment's
        assert "analytics.ml_dev_raw_exchange_rates.rates" in fx.lower() and "dateadd(" in fx.lower()


def test_ml_builds_preparation_writes_snowflake_sources(sf_project):
    """ingest.prepare_for_build, ml build's first step, writes ingestion's dbt sources
    for the target dbt runs: on Snowflake, each source's raw schema in this
    environment (2.2), which dbt resolves per target."""
    sources = (sf_project.project.pipeline / "models" / "ingestion" / "_sources.yml").read_text(encoding="utf-8")
    # P3 names the raw schema from target.schema; PP-ingest names it in full, which an
    # all-or-nothing build's parse (under the copy's schema) leaves alone (D22.7, D23).
    assert ("{{ target.schema }}_raw_exchange_rates" in sources and "{{ target.database }}" in sources) or (
        "ML_DEV_RAW_EXCHANGE_RATES" in sources.upper())
    graph = json.loads(sf_project.dbt_manifest.read_text(encoding="utf-8"))
    rates = next(v for v in graph["sources"].values() if v["source_name"] == "exchange_rates")
    assert (rates["database"], rates["schema"].upper()) == ("ANALYTICS", "ML_DEV_RAW_EXCHANGE_RATES")


def test_the_shipped_sample_compiles_for_snowflake(tmp_path, key):
    """`ml setup`'s own sample (the tests above run on the marketing one): every model compiles for
    Snowflake with nothing only DuckDB has, and a payment's instant carries the project zone's offset."""
    from conftest import SHIPPED_TEMPLATE
    from metric_layer import calendar
    from metric_layer.scaffold import create_project

    root = create_project(tmp_path / "store", zone="America/New_York", template=SHIPPED_TEMPLATE)
    project = load_project(root)
    env = {**BASE, **method_env("key_pair", key)}
    target = project.target("snowflake", env=env)
    settings = SnowflakeSettings.from_env(env, base=target.settings)
    prepare_like_ml_build(project, target, settings, env)
    context = SnowflakeBuild(project, target, today=TODAY, timezone="America/New_York", settings=settings, atomic=False)
    context.vars = calendar.dbt_vars(project)  # as ml build does
    child = dbt.dbt_env(context, base={**env, **WINDOWS_BASICS, "PATH": "/usr/bin:/bin", "HOME": str(root),
                                       "HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"})
    guard = tmp_path / "dbt_guarded.py"
    guard.write_text(GUARD, encoding="utf-8")
    done = subprocess.run([sys.executable, "-I", str(guard), "compile", "--no-partial-parse", "--no-populate-cache",
                           "--no-introspect", *dbt.dbt_args(context)],
                          env=child, capture_output=True, text=True, encoding="utf-8", cwd=root / "pipeline")
    models = {path.stem: path.read_text(encoding="utf-8").lower()
              for path in (project.dbt_target / "compiled" / "pipeline" / "models").rglob("*.sql")}
    assert {"sample_traffic", "sample_customers", "sample_payments", "fct_transactions", "fct_traffic", "fct_cancellations",
            "fct_revenue_by_currency", "dim_customers", "dim_channels"} <= set(models), done.stdout + done.stderr
    assert "convert_timezone('america/new_york'" in models["sample_payments"] and "timestamp_tz" in models["sample_payments"]
    for name, text in models.items():
        assert not re.search(r"\btimestamptz\b|\brange\(|\binterval\b|::", text), name


# ---- 7.2's P4 row: the portable SQL on DuckDB --------------------------------------------------------


def test_the_portable_sql_builds_on_duckdb(project):
    """The template as `ml setup` makes it (built once per session): 800 days to
    ML_TODAY for every brand and channel, a spine to a year after it, and the
    values the arithmetic gives (the demo's numbers for 2026-12-18)."""
    import duckdb

    connection = duckdb.connect(str(project.warehouse), read_only=True)
    try:
        rows, first, last, brands, channels, low, high, adds = connection.execute(
            "select count(*), min(date), max(date), count(distinct brand_name), count(distinct channel_name), "
            "min(gross_adds), max(gross_adds), sum(gross_adds) from fct_marketing").fetchone()
        spine = connection.execute("select count(*), min(date_day), max(date_day) from metricflow_time_spine").fetchone()
        ids = connection.execute("select count(distinct fact_id), min(fact_id), max(fact_id) from fct_marketing").fetchone()
        weekdays = connection.execute(
            "select max(adds) / min(adds) from (select dayofweek(date) as weekday, avg(gross_adds) as adds from fct_marketing "
            "group by year(date), 1) group by weekday").fetchall()
        last_30 = connection.execute(
            "select sum(gross_adds), sum(ad_spend) from fct_marketing where date between date '2026-11-19' and date '2026-12-18'"
        ).fetchone()
    finally:
        connection.close()
    assert (rows, first, last, brands, channels) == (32000, date(2024, 10, 10), date(2026, 12, 18), 5, 8)
    assert spine == (2909, date(2020, 1, 1), date(2027, 12, 18))
    assert ids == (32000, 1, 32000)
    assert 1 <= low and high < 1000 and adds == 6432889
    assert last_30 == (246179, 6506830)
    assert all(ratio < 1.1 for ratio, in weekdays)  # a weekday keeps its height past New Year, so a weekday forecast holds


# ---- 7.2's P4 row: the warehouse ---------------------------------------------------------------------


def test_the_pool_signs_in_lazily_and_queries_take_turns(key):
    """At most `pool` connections, each running one query at a time; idle ones are
    reused; a closed one is replaced; close() signs every one out."""
    opened, busy, most = [], [0], [0]
    lock = threading.Lock()

    def connect(**kwargs):
        connection = FakeConnection(snowflake_result())
        connection.delay = 0.05
        opened.append(connection)
        return connection

    warehouse = SnowflakeWarehouse(settings_for("pat", key, SNOWFLAKE_POOL="2"), connect=connect)
    assert opened == []  # signed in lazily
    original = FakeCursor.execute

    def counting(self, operation=None, parameters=None, **kwargs):
        with lock:
            busy[0] += 1
            most[0] = max(most[0], busy[0])
        try:
            return original(self, operation, parameters, **kwargs)
        finally:
            with lock:
                busy[0] -= 1

    FakeCursor.execute = counting
    try:
        threads = [threading.Thread(target=warehouse.sql, args=("select 1",)) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
    finally:
        FakeCursor.execute = original
    assert len(opened) == 2 and most[0] == 2
    assert sum(len(c.statements) for c in opened) == 8
    for connection in opened:  # sessions that went away are replaced, not reused
        connection.close()
    warehouse.sql("select 2")
    warehouse.sql("select 3")
    assert len(opened) == 3 and not opened[2].is_closed()
    warehouse.close()
    assert all(c.is_closed() for c in opened)
    warehouse.sql("select 4")  # and it signs in again when used after close()
    assert len(opened) == 4


def test_serving_runs_one_select(key):
    warehouse = SnowflakeWarehouse(settings_for("pat", key), locked=True, connect=lambda **k: FakeConnection(snowflake_result()))
    assert warehouse.locked and warehouse.read_only
    for refused in ("delete from t", "select 1; drop table t", "create table x as select 1", "call p()",
                    "WITH p AS /* the procedure */ PROCEDURE(x int) returns int language sql as $$ select 1 $$ call p(1)",
                    "select 1; -- a comment\nselect 2", "use role accountadmin",
                    "select 1 // '\n; drop table t -- '",  # // is a comment on Snowflake
                    "with p as procedure () returns int language sql as $$ begin return 1; end $$ call p()",
                    "select 'a\\\\'; drop table t"):  # \\ is one backslash: the string ends at the quote
        with pytest.raises(ProjectError, match="Only one SELECT"):
            warehouse.sql(refused)
    for allowed in ("select 1", "  -- why\n/* note */ (select 1)", "with a as (select 1) select * from a",
                    "select ';' as x;", "select 'it''s; fine' as x", "select $$ ; $$ as x", "select 1; -- done\n",
                    "select 1 // trailing; note\n", "select 1;  ; /* end */ ;", 'select "a;b" from t',
                    "select 'a\\'; drop table t; --' as x",  # \' doesn't end a Snowflake string: one statement
                    "select p.procedure, 1 as procedure from claims p",  # procedure isn't reserved: a name
                    "with procedure as (select 1) select * from procedure",
                    "select 1 as café, 'x' as straße -- names in any script\n"):
        warehouse.sql(allowed)
    started = time.monotonic()  # a linear scan: a long run of blanks costs nothing
    with pytest.raises(ProjectError, match="Only one SELECT"):
        warehouse.sql("select 1;" + " " * 200_000 + "x")
    assert time.monotonic() - started < 1
    with pytest.raises(ValueError):
        SnowflakeWarehouse(settings_for("pat", key), locked=True, read_only=False)


def test_snowflake_errors_are_database_errors_and_timeouts_say_so(key):
    from snowflake.connector import errors

    connection = FakeConnection(snowflake_result())
    warehouse = SnowflakeWarehouse(settings_for("pat", key), connect=lambda **k: connection)
    connection.fail = errors.ProgrammingError(msg="SQL compilation error:\nObject 'X' does not exist or not authorized.",
                                              errno=2003, sqlstate="42S02")
    with pytest.raises(DatabaseError) as refused:  # what servers and the build's check catch
        warehouse.sql("select * from x")
    assert isinstance(refused.value, SnowflakeQueryError)
    assert str(refused.value) == ("SQL compilation error: Object 'X' does not exist or not authorized "
                                  "(Snowflake error 002003)")
    connection.fail = errors.ProgrammingError(msg="Statement reached its statement or warehouse timeout of 3 second(s) "
                                              "and was canceled.", errno=630, sqlstate="57014")
    with pytest.raises(ProjectError, match=r"took longer than 3 s, so it was stopped"):
        warehouse.query("select 1", limits=ServingLimits(timeout_seconds=3))
    assert connection.execute_kwargs[-1] == {"timeout": 3.0}  # the call's limit, sent with the query
    warehouse.query("select 1", limits=ServingLimits(timeout_seconds=3600))
    assert connection.execute_kwargs[-1] == {"timeout": 300.0}  # never longer than statement_timeout
    assert not connection.is_closed()  # an SQL error keeps the session
    connection.fail = errors.ProgrammingError(msg="SQL execution canceled", errno=604, sqlstate="57014")
    with pytest.raises(ProjectError, match="^Snowflake cancelled this query: SQL execution canceled") as cancelled:
        warehouse.sql("select 1")  # not a timeout, and not the metric's fault
    assert not isinstance(cancelled.value, DatabaseError)
    connection.fail = errors.ProgrammingError(msg="Warehouse 'ML_WH' is suspended.", errno=606, sqlstate="57P03")
    with pytest.raises(ProjectError, match="Snowflake has no warehouse to run this query") as no_warehouse:
        warehouse.sql("select 1")
    assert not isinstance(no_warehouse.value, DatabaseError)


def test_a_lost_session_is_never_blamed_on_the_sql(key):
    """A network or session error is a ProjectError, not a DatabaseError (the build
    would blame the metric); the connection is closed; a builder's write isn't retried."""
    from snowflake.connector import errors

    opened = []

    def connect(**kwargs):
        opened.append(FakeConnection(snowflake_result()))
        return opened[-1]

    builder = SnowflakeWarehouse(settings_for("pat", key), read_only=False, connect=connect)
    builder.sql("select 1")
    opened[0].fail = errors.OperationalError(msg="Connection reset by peer", errno=250003)
    with pytest.raises(ProjectError, match="The connection to Snowflake as ML_BUILD_SVC was lost") as lost:
        builder.sql("select 1")
    assert not isinstance(lost.value, DatabaseError)
    assert opened[0].is_closed() and len(opened) == 1  # closed, and not run again


def test_an_expired_session_signs_in_again_once(key):
    """Connector 5.x says a session can't be renewed with ReauthenticationRequest (or
    a session code); serving drops it and its idle siblings and runs the SELECT once
    more on a new session."""
    from snowflake.connector import errors

    opened = []

    def connect(**kwargs):
        opened.append(FakeConnection(snowflake_result()))
        return opened[-1]

    warehouse = SnowflakeWarehouse(settings_for("pat", key, SNOWFLAKE_POOL="2"), connect=connect)
    warehouse.sql("select 1")
    expired = getattr(errors, "ReauthenticationRequest", errors.ProgrammingError)
    with warnings.catch_warnings():  # the connector warns that the class's base will change
        warnings.simplefilter("ignore", FutureWarning)
        opened[0].fail = expired(msg="Session expired - reauthentication required", errno=250001)
    assert len(warehouse.sql("select 2")) == 2  # answered, on a new session
    assert opened[0].is_closed() and len(opened) == 2 and warehouse._open == 1
    opened[1].fail = errors.ProgrammingError(msg="Authentication token has expired.", errno=390114)
    warehouse.sql("select 3")
    assert len(opened) == 3
    # a second failure in a row is the error
    def failing(**kwargs):
        connection = FakeConnection(snowflake_result())
        connection.fail = errors.OperationalError(msg="Connection reset by peer", errno=250003)
        opened.append(connection)
        return connection

    warehouse.close()
    warehouse._connect = failing
    with pytest.raises(ProjectError, match="was lost"):
        warehouse.sql("select 4")
    assert warehouse._open == 0


def test_a_dropped_result_download_is_fetched_again_once(key):
    connection = FakeConnection(snowflake_result())
    connection.fetch_fails = 1
    warehouse = SnowflakeWarehouse(settings_for("pat", key), connect=lambda **k: connection)
    frame = warehouse.run("select 1", metrics=["gross_adds"])
    assert len(frame) == 2
    assert [s for s, _ in connection.statements] == ["select 1", "query_result 01b2-fake"]  # not run again
    connection.fetch_fails = 2
    with pytest.raises(RuntimeError, match="chunk data"):
        warehouse.run("select 2")


def test_rows_and_streams_are_capped(key):
    result = pd.DataFrame({"V": [f"v{i}" for i in range(7)]})
    opened = []

    def connect(**kwargs):
        opened.append(FakeConnection(result))
        return opened[-1]

    warehouse = SnowflakeWarehouse(settings_for("pat", key), connect=connect)
    assert list(warehouse.query("select v", limits=ServingLimits(max_rows=3))["v"]) == ["v0", "v1", "v2"]
    frames = list(warehouse.stream("select v", batch_rows=3))
    assert [len(f) for f in frames] == [3, 3, 1] and "truncated" not in frames[-1].attrs
    assert opened[-1].is_closed() and not opened[0].is_closed()  # a download's session is its own, closed after
    capped = list(warehouse.stream("select v", batch_rows=3, limits=ServingLimits(max_rows=5)))
    assert [len(f) for f in capped] == [3, 2] and capped[-1].attrs["truncated"] == "rows"
    exact = list(warehouse.stream("select v", batch_rows=7, limits=ServingLimits(max_rows=7)))
    assert len(exact[-1]) == 7 and "truncated" not in exact[-1].attrs
    result = result.iloc[0:0]
    empty = list(warehouse.stream("select v"))
    assert len(empty) == 1 and list(empty[0].columns) == ["v"] and len(empty[0]) == 0


def test_a_paused_download_never_blocks_queries(key):
    """With pool 1, a query made while a download is half read still runs."""
    opened = []

    def connect(**kwargs):
        opened.append(FakeConnection(pd.DataFrame({"V": list(range(6))})))
        return opened[-1]

    warehouse = SnowflakeWarehouse(settings_for("pat", key, SNOWFLAKE_POOL="1"), connect=connect)
    download = warehouse.stream("select v", batch_rows=2)
    assert len(next(download)) == 2
    done = []
    thread = threading.Thread(target=lambda: done.append(len(warehouse.sql("select v"))))
    thread.start()
    thread.join(5)
    assert done == [6]
    download.close()  # stopped early: its session closes; the pool's stays for the next query
    assert opened[0].is_closed() and not opened[1].is_closed() and len(opened) == 2


def test_a_dropped_download_is_fetched_again_once(key):
    """A download whose chunks dropped loads the stored result again and skips the
    rows already read; a second drop is the error."""
    connection = FakeConnection(pd.DataFrame({"V": list(range(6))}))
    real = FakeCursor.fetch_pandas_batches
    drops = [1]

    def flaky(self, **kwargs):
        for i, batch in enumerate(real(self, **kwargs)):
            if i == 1 and drops[0]:
                drops[0] -= 1
                raise RuntimeError("Failed to communicate with Snowflake to get chunk data: reset")
            yield batch

    FakeCursor.fetch_pandas_batches = flaky
    try:
        warehouse = SnowflakeWarehouse(settings_for("pat", key), connect=lambda **k: connection)
        frames = list(warehouse.stream("select v", batch_rows=4))
        assert [list(f["v"]) for f in frames] == [[0, 1, 2, 3], [4, 5]]
        assert "query_result 01b2-fake" in [s for s, _ in connection.statements]
    finally:
        FakeCursor.fetch_pandas_batches = real


def test_sign_in_problems_are_readable(key, blocked):
    """A refused sign-in names who and where, never a secret; the real connector is
    only reached through snowflake.connector.connect, which the guard blocks."""
    warehouse = SnowflakeWarehouse(settings_for("pat", key))
    with pytest.raises(ProjectError) as failed:
        warehouse.sql("select 1")
    assert blocked and "pat-secret-value" not in str(failed.value)
    assert str(failed.value).startswith("Snowflake refused the sign-in as ML_BUILD_SVC to placeholder-0000: BLOCKED")
    blocked.clear()  # the guard worked: the attempt was refused before any network
    no_token = SnowflakeSettings(**{**settings_for("pat", key).__dict__, "token": None})
    with pytest.raises(ProjectError, match="needs SNOWFLAKE_TOKEN"):
        SnowflakeWarehouse(no_token, connect=lambda **k: FakeConnection()).sql("select 1")
    reader = SnowflakeWarehouse(settings_for("key_pair", key, SNOWFLAKE_PRIVATE_KEY_PASSPHRASE="nope"),
                                variables="SNOWFLAKE_READER_", connect=lambda **k: FakeConnection())
    with pytest.raises(ProjectError, match="SNOWFLAKE_READER_PRIVATE_KEY_PASSPHRASE doesn't decrypt it"):
        reader.sql("select 1")
    cloud = SnowflakeWarehouse(no_token, variables=None, connect=lambda **k: FakeConnection())
    with pytest.raises(ProjectError, match="with pat needs a token") as plain:
        cloud.sql("select 1")
    assert "SNOWFLAKE_" not in str(plain.value)  # the cloud made these settings: no variable to name


def test_session_settings(key):
    settings = settings_for("pat", key, SNOWFLAKE_STATEMENT_TIMEOUT="120")
    session = snowflake.session_parameters(settings, "Europe/London")
    assert session == {"QUERY_TAG": "ml", "STATEMENT_TIMEOUT_IN_SECONDS": 120, "MULTI_STATEMENT_COUNT": 1,
                       "WEEK_START": 1, "TIMEZONE": "Europe/London"}  # 2.9's list: nothing changes how names resolve
    assert snowflake.session_parameters(settings_for("pat", key, SNOWFLAKE_TIMEZONE="UTC"), "Europe/London")["TIMEZONE"] == "UTC"
    with pytest.raises(ProjectError, match="isn't a time zone"):
        snowflake.session_parameters(settings, "Mars/Olympus'; drop")
    kwargs = snowflake.connect_kwargs(settings, timezone="Europe/London")
    assert (kwargs["application"], kwargs["login_timeout"], kwargs["client_store_temporary_credential"]) == ("ml", 30, False)


def test_a_password_works_with_a_warning(key, capsys):
    connection = FakeConnection(snowflake_result())
    calls = []
    warehouse = SnowflakeWarehouse(settings_for("password", key), connect=lambda **k: calls.append(k) or connection)
    warehouse.sql("select 1")
    assert "authenticator" not in calls[0] and calls[0]["password"] == "password-secret-value"
    err = capsys.readouterr().err
    assert "Signing in to Snowflake with a password" in err and "password-secret-value" not in err


def test_normalize_lower_cases_and_casts_metrics():
    frame = normalize(snowflake_result(), ["gross_adds"])
    assert list(frame.columns) == ["metric_time__week", "brand__name", "gross_adds", "big"]
    assert str(frame["gross_adds"].dtype) == "float64" and frame["big"].dtype == object


def test_prediction_tables_fall_back_to_inserts_when_stages_are_blocked(key, monkeypatch):
    """write_pandas needs a stage and PUT; where they're refused, the same staging
    table is filled with INSERTs, then swapped in the same way."""
    import snowflake.connector.pandas_tools as tools

    def no_stage(*args, **kwargs):
        raise snowflake_connector.errors.ProgrammingError(msg="Insufficient privileges to operate on schema", errno=3001)

    monkeypatch.setattr(tools, "write_pandas", no_stage)
    connection = FakeConnection()
    warehouse = SnowflakeWarehouse(settings_for("pat", key), read_only=False, connect=lambda **k: connection)
    warehouse.write_table("ML_DEV_PREDICTIONS", "predicted_gross_adds", prediction_frame())
    sql = [s for s, _ in connection.statements]
    assert sql[:2] == ["create schema if not exists ANALYTICS.ML_DEV_PREDICTIONS"] * 2  # each path makes sure of it
    assert sql[2].startswith("create or replace transient table ANALYTICS.ML_DEV_PREDICTIONS.PREDICTED_GROSS_ADDS__ML_NEW")
    assert sql[3].startswith("insert into ANALYTICS.ML_DEV_PREDICTIONS.PREDICTED_GROSS_ADDS__ML_NEW")
    assert sql[-2].startswith("create or replace table ANALYTICS.ML_DEV_PREDICTIONS.PREDICTED_GROSS_ADDS copy grants")
    with pytest.raises(ProjectError, match="read-only"):
        SnowflakeWarehouse(settings_for("pat", key), connect=lambda **k: connection).write_table("S", "t", prediction_frame())
    connection.fail = snowflake_connector.errors.ProgrammingError(msg="Insufficient privileges to operate on database", errno=3001)
    with pytest.raises(ProjectError) as refused:
        warehouse.write_table("ML_DEV_PREDICTIONS", "predicted_gross_adds", prediction_frame())
    assert "refused to write ANALYTICS.ML_DEV_PREDICTIONS.PREDICTED_GROSS_ADDS" in str(refused.value)
    assert not isinstance(refused.value, DatabaseError)  # never mistaken for a metric that fails when it runs


def test_names_written_to_snowflake_are_checked():
    connection = FakeConnection()
    for bad in ("predicted gross", "x;drop", "1st"):
        with pytest.raises(ProjectError, match="can't be a table name"):
            store_with_insert(connection, "ANALYTICS", "S", bad, prediction_frame())
    with pytest.raises(ProjectError, match="can't be a schema name"):
        store_with_insert(connection, "ANALYTICS", "S.T", "t", prediction_frame())
    with pytest.raises(ProjectError, match="Two columns would both be BRAND"):
        store_with_insert(connection, "ANALYTICS", "S", "t", pd.DataFrame({"brand": [1], "BRAND": [2]}))
    with pytest.raises(ProjectError, match="group can't be a column name on Snowflake, which reserves the word"):
        store_with_insert(connection, "ANALYTICS", "S", "t", pd.DataFrame({"group": [1]}))
    with pytest.raises(ProjectError, match="ml uses names ending in __ml_new"):
        store_with_insert(connection, "ANALYTICS", "S", "forecast__ml_new", prediction_frame())
    assert connection.statements == []  # checked before any SQL


def test_missing_values_bind_as_null():
    """pandas' nullable types (after convert_dtypes() in @model code) bind as NULL."""
    connection = FakeConnection()
    frame = pd.DataFrame({"n": [1, None], "ok": [True, None], "x": [0.5, float("nan")]}).convert_dtypes()
    store_with_insert(connection, "ANALYTICS", "S", "t", frame)
    rows = connection.statements[2][1]
    assert rows == [(1, True, 0.5), (None, None, None)]


# ---- the build's seams (2.9; 11.6.5) -------------------------------------------------------------------


def test_the_snowflake_build_writes_in_place_and_moves_its_files(sf_project, tmp_path, key):
    project, target = sf_project.project, sf_project.target
    context = SnowflakeBuild(project, target, today=TODAY, timezone="UTC", settings=sf_project.settings,
                             connect=lambda **k: FakeConnection(), atomic=False)
    assert context.final_manifest({"a": 1}) == {"a": 1}  # in place: served as built
    assert context.warehouse_path is None and context.raw_path is None
    assert not context.warehouse().read_only and context.serving_connection().locked
    context.manifest.write_text("{}", encoding="utf-8")
    context.lineage.write_text("{}", encoding="utf-8")
    context.build_info.write_text("{}", encoding="utf-8")
    context.finish()
    assert target.manifest.exists() and target.build_info.exists() and (target.folder / "lineage.json").exists()
    assert not context.manifest.exists()
    target.manifest.unlink()  # a cloud run starts from a fresh checkout: --select builds in place all the same (2.3)
    partial = SnowflakeBuild(project, target, today=TODAY, timezone="UTC", partial=True, settings=sf_project.settings,
                             atomic=False)
    assert partial.partial


def test_dbt_gets_the_builders_settings_and_its_secrets_only(sf_project):
    env = sf_project.child_env
    assert env["SNOWFLAKE_SCHEMA"] == "ML_DEV" and env["SNOWFLAKE_USER"] == "ML_BUILD_SVC"
    assert env["DBT_ENV_SECRET_SNOWFLAKE_PRIVATE_KEY"].startswith("-----BEGIN")
    assert env["DBT_ENV_SECRET_SNOWFLAKE_PRIVATE_KEY_PASSPHRASE"] == PASSPHRASE
    for gone in ("SNOWFLAKE_PRIVATE_KEY", "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE", "SNOWFLAKE_PRIVATE_KEY_PATH"):
        assert gone not in env
    args = dbt.dbt_args(sf_project.context)
    profiles = Path(args[args.index("--profiles-dir") + 1])
    assert profiles == sf_project.project.data / "dbt" and args[args.index("--target") + 1] == "snowflake"
    assert json.loads(args[args.index("--vars") + 1]) == {"ml_today": "2026-12-18"}


def test_settings_from_ml_yml_reach_dbt_as_variables(tmp_path, key):
    """The profile reads only variables, so a setting written in ml.yml is set for dbt."""
    (tmp_path / "ml.yml").write_text("name: demo\ntargets:\n  prod:\n    type: snowflake\n    account: acme-analytics\n"
                                     "    database: ANALYTICS\n    schema: ML_PROD\n    warehouse: ML_WH\n"
                                     "    role: ML_BUILDER\n    user: ML_BUILD_SVC\n    authenticator: pat\n", encoding="utf-8")
    project = load_project(tmp_path)
    env = {"SNOWFLAKE_TOKEN": "t0ken", "SNOWFLAKE_SCHEMA": "ML_PR_12"}
    target = project.target("prod", env=env)
    settings = SnowflakeSettings.from_env(env, base=target.settings)
    moved = snowflake.dbt_env(settings, env)
    assert (moved["SNOWFLAKE_ACCOUNT"], moved["SNOWFLAKE_SCHEMA"], moved["SNOWFLAKE_ROLE"]) == (
        "acme-analytics", "ML_PR_12", "ML_BUILDER")
    assert moved["DBT_ENV_SECRET_SNOWFLAKE_TOKEN"] == "t0ken" and "SNOWFLAKE_TOKEN" not in moved


def test_build_vars_and_state_selectors(sf_project, tmp_path):
    """Part 11 (11.6.5): the build's own --vars join ml_today; a state: selector
    passes --state data/state, and --defer on Snowflake, or says what's missing."""
    context = sf_project.context
    context.vars = {"ml_fiscal_start": "02-01", "ml_today": "1999-01-01"}
    try:
        args = dbt.dbt_args(context)
    finally:
        context.vars = {}
    assert json.loads(args[args.index("--vars") + 1]) == {"ml_fiscal_start": "02-01", "ml_today": "2026-12-18"}
    assert dbt.state_args(context, ["build", "--select", "tag:x"]) == []
    with pytest.raises(ProjectError, match=r"^state: selectors compare with the last production build"):
        dbt.state_args(context, ["build", "--select", "state:modified+"])
    state = sf_project.project.data / "state"
    state.mkdir(parents=True, exist_ok=True)
    (state / "manifest.json").write_text("{}", encoding="utf-8")
    try:
        assert dbt.state_args(context, ["build", "--select", "state:modified+,tag:x"]) == ["--state", state.as_posix(), "--defer"]  # paths ml hands dbt use / (rule 17)
    finally:
        (state / "manifest.json").unlink()


def test_the_extra_is_named_when_it_is_missing(sf_project, monkeypatch):
    import importlib.util

    from metric_layer import warehouse

    real = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec",
                        lambda name, *a: None if name == "dbt.adapters.snowflake" else real(name, *a))
    with pytest.raises(ProjectError, match=r"ML_EXTRAS=snowflake"):
        warehouse.begin_build(sf_project.project, sf_project.target, today=TODAY, timezone="UTC")


def test_the_query_tag_never_reaches_dbt_as_template_text(key, tmp_path):
    """The profile reads the tag from a variable, and template text in it is refused
    (rule 22): dbt renders profiles.yml, so {{ … }} could print a secret into every
    query's tag."""
    settings = settings_for("pat", key, SNOWFLAKE_QUERY_TAG="ml-nightly")
    assert snowflake.profile_output(settings)["query_tag"] == "{{ env_var('SNOWFLAKE_QUERY_TAG') }}"
    assert snowflake.dbt_env(settings, {})["SNOWFLAKE_QUERY_TAG"] == "ml-nightly"
    assert snowflake.session_parameters(settings, "UTC")["QUERY_TAG"] == "ml-nightly"
    sneaky = settings_for("pat", key, SNOWFLAKE_QUERY_TAG="ml {{ env_var('DBT_ENV_SECRET_SNOWFLAKE_TOKEN') }}")
    for make in (snowflake.profile_output, lambda s: snowflake.dbt_env(s, {}), lambda s: snowflake.session_parameters(s)):
        with pytest.raises(ProjectError, match="query tag must be one line"):
            make(sneaky)


def test_dbt_gets_the_pem_block_alone(key):
    """dbt-snowflake reads a private_key that doesn't start with "-" as base64 DER: the
    blank lines and openssl "Bag Attributes" ml accepts are cut for dbt."""
    pem = key.read_text(encoding="utf-8")
    noisy = "\nBag Attributes\n    localKeyID: 01 02\nKey Attributes: <No Attributes>\n" + pem + "\n\n"
    settings = settings_for("key_pair_pem", key, SNOWFLAKE_PRIVATE_KEY=noisy)
    assert snowflake.private_key_der(settings)[:1] == b"\x30"  # ml reads it
    given = snowflake.dbt_env(settings, {})["DBT_ENV_SECRET_SNOWFLAKE_PRIVATE_KEY"]
    assert given.startswith("-----BEGIN ENCRYPTED PRIVATE KEY-----") and given.strip() == pem.strip()


def test_no_build_gives_dbt_a_snowflake_secret_under_its_plain_name(tmp_path):
    """DuckDB builds too: a model could read one with env_var() and dbt would write it
    into target/ and its logs."""
    context = SimpleNamespace(timezone="UTC", warehouse_path=tmp_path / "w.duckdb", raw_path=tmp_path / "raw.duckdb")
    env = dbt.dbt_env(context, base={"PATH": "/usr/bin", "SNOWFLAKE_TOKEN": "builder-secret",
                                     "SNOWFLAKE_READER_TOKEN": "reader-secret", "SNOWFLAKE_PASSWORD": "pw",
                                     "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE": "pass", "SNOWFLAKE_ACCOUNT": "acme",
                                     "DBT_ENV_SECRET_OTHER": "kept"})
    assert not {"SNOWFLAKE_TOKEN", "SNOWFLAKE_READER_TOKEN", "SNOWFLAKE_PASSWORD",
                "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE"} & set(env)
    assert env["SNOWFLAKE_ACCOUNT"] == "acme" and env["DBT_ENV_SECRET_OTHER"] == "kept"


def test_a_timeout_or_cancel_is_never_run_again(key):
    """Whichever class the connector raises them as (its core maps TIMEOUT and
    CANCELLED to OperationalError), a stopped query isn't retried on a new session."""
    from snowflake.connector import errors

    opened = []

    def connect(**kwargs):
        opened.append(FakeConnection(snowflake_result()))
        return opened[-1]

    warehouse = SnowflakeWarehouse(settings_for("pat", key), connect=connect)
    warehouse.sql("select 1")
    for errno, match in ((630, "took longer than"), (604, "Snowflake cancelled this query")):
        opened[0].fail = errors.OperationalError(msg="stopped", errno=errno, sqlstate="57014")
        runs = len(opened[0].statements)
        with pytest.raises(ProjectError, match=match):
            warehouse.sql("select 2")
        assert len(opened[0].statements) == runs + 1 and len(opened) == 1  # ran once, on the same session


def test_grants_and_lost_connections_are_said_as_such(key):
    from snowflake.connector import errors

    connection = FakeConnection(snowflake_result())
    warehouse = SnowflakeWarehouse(settings_for("pat", key), read_only=False, connect=lambda **k: connection)
    connection.fail = errors.ProgrammingError(msg="SQL access control error:\nInsufficient privileges to operate on "
                                              "table 'FCT_MARKETING'", errno=3001, sqlstate="42501")
    with pytest.raises(ProjectError, match=r"^Snowflake didn't let ML_BUILD_SVC \(role ML_BUILDER\) do this") as denied:
        warehouse.sql("select * from fct_marketing")
    assert not isinstance(denied.value, DatabaseError)  # a grant, not the metric
    connection.fail = errors.OperationalError(msg="Connection reset by peer", errno=250003)
    with pytest.raises(ProjectError, match="^The connection to Snowflake as ML_BUILD_SVC was lost") as lost:
        warehouse.write_table("ML_DEV_PREDICTIONS", "predicted_gross_adds", prediction_frame())
    assert "needs CREATE TABLE" not in str(lost.value)  # not a grants problem


def test_downloads_at_once_are_capped_at_the_pool(key):
    """Each download has a session of its own, and at most `pool` run at once."""
    opened = []

    def connect(**kwargs):
        opened.append(FakeConnection(pd.DataFrame({"V": list(range(4))})))
        return opened[-1]

    warehouse = SnowflakeWarehouse(settings_for("pat", key, SNOWFLAKE_POOL="1"), connect=connect)
    first = warehouse.stream("select v", batch_rows=2)
    next(first)
    got = []
    second = threading.Thread(target=lambda: got.extend(len(f) for f in warehouse.stream("select v", batch_rows=2)))
    second.start()
    second.join(0.5)
    assert second.is_alive() and got == []  # waits for the first download's session
    first.close()
    second.join(5)
    assert got == [2, 2] and all(c.is_closed() for c in opened)


def test_the_spine_takes_a_yaml_timestamp_too(sf_project):
    """Plain dbt given ml_today as a YAML timestamp uses its date."""
    guard = sf_project.project.root.parent / "compile_guard_ts.py"
    guard.write_text(GUARD, encoding="utf-8")
    args = dbt.dbt_args(sf_project.context)
    args[args.index("--vars") + 1] = "{ml_today: 2026-12-18 10:00:00}"
    done = subprocess.run(
        [sys.executable, "-I", str(guard), "compile", "--no-populate-cache", "--no-introspect",
         "--select", "metricflow_time_spine", *args],
        env=sf_project.child_env, capture_output=True, text=True, encoding="utf-8", cwd=sf_project.project.pipeline)
    assert "success=True connect_attempts=0" in done.stdout, (done.stdout + done.stderr)[-3000:]
    spine = (sf_project.project.dbt_target / "compiled" / "pipeline" / "models" / "metricflow_time_spine.sql").read_text(encoding="utf-8")
    assert f"<= {(date(2026, 12, 18) - date(2020, 1, 1)).days + 366}" in spine


def test_aliases_ml_writes_are_quoted_as_each_warehouse_stores_them():
    """2.9: no session setting for quoting; SQL ml writes around MetricFlow's columns
    names them as the warehouse stores MetricFlow's unquoted aliases."""
    from metric_layer.dialects import quote_alias

    assert quote_alias("gross_adds", "duckdb") == '"gross_adds"'
    assert quote_alias("metric_time__day", "snowflake") == '"METRIC_TIME__DAY"'
    for bad in ('a"b', "a b", "1st", "", "x" * 251):
        with pytest.raises(ProjectError, match="isn't a column name ml writes"):
            quote_alias(bad, "snowflake")
    with pytest.raises(ProjectError, match="doesn't know the SQL dialect"):
        quote_alias("x", "bigquery")


def test_the_wrappers_name_metricflows_columns_on_snowflake(engines):
    """The build's check wraps MetricFlow's SQL; with quote_alias the wrapper names
    the upper-case columns Snowflake stores (the engine's own wrapper adopts it, 2.9)."""
    from metric_layer.dialects import quote_alias

    sql = engines["snowflake"].sql(["gross_adds"], ["metric_time__day"])[0]
    column, metric = quote_alias("metric_time__day", "snowflake"), quote_alias("gross_adds", "snowflake")
    wrapped = f"select min({column}), max({column}) from ({sql}) q where {metric} is not null"
    assert "AS gross_adds" in sql  # unquoted: Snowflake stores it as GROSS_ADDS, which the wrapper names
    SnowflakeWarehouse(SnowflakeSettings("a", "u", "r", "w", "D", "S", authenticator="pat", token="t"),
                       connect=lambda **k: FakeConnection(snowflake_result())).sql(wrapped)  # one SELECT


# ---- N22 (Part 11, D43): workload identity with OIDC and no SNOWFLAKE_USER ---------------------------

OIDC = {
    "SNOWFLAKE_ACCOUNT": "placeholder-0000",
    "SNOWFLAKE_ROLE": "ML_READER",
    "SNOWFLAKE_WAREHOUSE": "ML_WH",
    "SNOWFLAKE_DATABASE": "ANALYTICS",
    "SNOWFLAKE_SCHEMA": "ML_PROD",
    "SNOWFLAKE_AUTHENTICATOR": "workload_identity",
    "SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER": "OIDC",
    "SNOWFLAKE_TOKEN": "oidc-token-value",
}


def test_workload_identity_with_oidc_needs_no_user(tmp_path):
    """N22: these variables, with no SNOWFLAKE_USER, give the dbt profile and the
    reader's SnowflakeSettings for OIDC, as the cloud's keyless runs set them."""
    from snowflake.connector import ConnectionConfig

    from metric_layer.targets import builder_settings, describe, reader_settings

    (tmp_path / "ml.yml").write_text("name: demo\n", encoding="utf-8")
    project = load_project(tmp_path)
    target = project.target("snowflake", env=OIDC)
    reader = reader_settings(target, OIDC)
    assert (reader.user, reader.authenticator, reader.workload_identity_provider, reader.token) == (
        "", "workload_identity", "OIDC", "oidc-token-value")
    builder = builder_settings(target, OIDC)
    output = snowflake.profile_output(builder)
    assert output["authenticator"] == "workload_identity" and output["workload_identity_provider"] == "OIDC"
    assert output["token"] == "{{ env_var('DBT_ENV_SECRET_SNOWFLAKE_TOKEN') }}" and "user" not in output
    moved = snowflake.dbt_env(builder, OIDC)
    assert moved["DBT_ENV_SECRET_SNOWFLAKE_TOKEN"] == "oidc-token-value" and "SNOWFLAKE_TOKEN" not in moved
    assert "SNOWFLAKE_USER" not in moved
    kwargs = snowflake.connect_kwargs(reader, timezone="UTC")
    assert (kwargs["authenticator"], kwargs["workload_identity_provider"], kwargs["token"]) == (
        "WORKLOAD_IDENTITY", "OIDC", "oidc-token-value")
    assert "user" not in kwargs
    with warnings.catch_warnings():
        warnings.simplefilter("error")
        assert ConnectionConfig.from_kwargs(**kwargs)._extra == {}
    # The cloud builds the same settings itself (D43.3), with no variables at all.
    cloud = SnowflakeSettings(account="placeholder-0000", user="", role="ML_READER", warehouse="ML_WH",
                              database="ANALYTICS", schema="ML_PROD", authenticator="workload_identity",
                              workload_identity_provider="OIDC", token="oidc-token-value", statement_timeout=60)
    assert snowflake.connect_kwargs(cloud)["workload_identity_provider"] == "OIDC"
    assert describe(target, reader=True, env=OIDC).startswith(
        "Target snowflake · ANALYTICS.ML_PROD as the OIDC workload identity (")
    with pytest.raises(ProjectError, match="SNOWFLAKE_TOKEN"):
        SnowflakeSettings.from_env({k: v for k, v in OIDC.items() if k != "SNOWFLAKE_TOKEN"})
    with pytest.raises(ProjectError, match="SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER"):
        SnowflakeSettings.from_env({k: v for k, v in OIDC.items() if k != "SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER"})
    with pytest.raises(ProjectError, match="must be AWS, AZURE, GCP or OIDC"):
        SnowflakeSettings.from_env({**OIDC, "SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER": "okta"})
    gcp = SnowflakeSettings.from_env({**OIDC, "SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER": "gcp", "SNOWFLAKE_TOKEN": ""})
    assert gcp.workload_identity_provider == "GCP" and gcp.token is None  # GCP takes the workload's own token


def test_dbt_parses_the_oidc_profile_offline(sf_project, tmp_path):
    """N22's profile, as dbt reads it: parse passes with no user and no connection."""
    from metric_layer.targets import builder_settings

    env = {**OIDC, **WINDOWS_BASICS, "PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "HTTPS_PROXY": "http://127.0.0.1:9"}
    target = sf_project.project.target("snowflake", env=OIDC)
    settings = builder_settings(target, OIDC)
    context = SnowflakeBuild(sf_project.project, target, today=TODAY, timezone="UTC", settings=settings, atomic=False)
    guard = tmp_path / "dbt_guarded.py"
    guard.write_text(GUARD, encoding="utf-8")
    args = dbt.dbt_args(context)
    args[args.index("--target-path") + 1] = str(tmp_path / "target")
    done = subprocess.run([sys.executable, "-I", str(guard), "parse", "--no-partial-parse", *args],
                          env=dbt.dbt_env(context, base=env), capture_output=True, text=True, encoding="utf-8",
                          cwd=sf_project.project.pipeline)
    assert "success=True connect_attempts=0" in done.stdout, (done.stdout + done.stderr)[-3000:]
    profile = (sf_project.project.data / "dbt" / "profiles.yml").read_text(encoding="utf-8")
    assert "workload_identity_provider: OIDC" in profile and "user:" not in profile
    assert "oidc-token-value" not in profile


# ---- what a build says (2.1's origin line; 2.9 and rule 10's ending) ------------------------------------


def test_ml_build_names_its_snowflake_target(sf_project, monkeypatch, capsys):
    from argparse import Namespace

    from metric_layer import build as build_module

    monkeypatch.setattr(build_module, "build", lambda *a, **k: {})
    monkeypatch.setattr("metric_layer.project.find_project", lambda *a, **k: sf_project.project)
    for name, value in sf_project.env.items():
        monkeypatch.setenv(name, value)
    build_module.run(Namespace(select=None, exclude=None, target="snowflake", bundle=None, test=False))
    out = capsys.readouterr().out
    assert "  Building demo (snowflake · snowflake)\n\n  Target snowflake · ANALYTICS.ML_DEV as ML_BUILD_SVC" in out
    assert "(all from SNOWFLAKE_* variables)" in out


def test_a_failed_snowflake_build_says_what_it_already_changed(sf_project, monkeypatch):
    """Rule 10: "Nothing was changed." only when that is true. After dbt or a
    prediction replaced a table in place, the build says so instead (2.9)."""
    from metric_layer import build as build_module

    contexts = []

    def begin(project, target, **kwargs):
        contexts.append(SnowflakeBuild(project, target, settings=sf_project.settings,
                                       connect=lambda **k: FakeConnection(), **kwargs, atomic=False))
        return contexts[-1]

    def steps(project, target, context, *args, **kwargs):
        context.wrote = writes
        raise build_module.ProjectError("pipeline/models/fct_x.sql failed")

    monkeypatch.setattr(build_module, "begin_build", begin)
    monkeypatch.setattr(build_module, "_steps", steps)
    for writes, ending in ((False, "Nothing was changed."),
                           (True, "Some tables in ANALYTICS.ML_DEV were already rebuilt; ml dev still serves the "
                                  "last build's metrics. Fix the problem and build again.")):
        with pytest.raises(ProjectError) as failed:
            build_module.build(sf_project.project, say=lambda line: None, target=sf_project.target, env=sf_project.env)
        assert str(failed.value).endswith(ending)
        assert ("Nothing was changed." in str(failed.value)) == (not writes)
        assert getattr(failed.value, "changed", False) == writes  # so ml build's run() adds nothing either


def test_dbt_says_whether_it_replaced_a_table(sf_project, monkeypatch):
    """Even a failed dbt command tells the build what it may have changed: a model or
    seed built is a change; one that ran and failed may be one (dbt-snowflake replaces
    a table before its grants and hooks run); one skipped, or dbt failing before it ran
    anything, isn't; dbt killed while it ran may have changed some."""
    statuses, returncode = [], [1]

    def fake_run(command, **kwargs):
        if statuses is not None:
            results = {"results": [{"unique_id": unique_id, "status": status} for unique_id, status in statuses]}
            (sf_project.project.dbt_target / "run_results.json").write_text(json.dumps(results), encoding="utf-8")
        return subprocess.CompletedProcess(command, returncode[0], stdout="", stderr="boom")

    monkeypatch.setattr(dbt.subprocess, "run", fake_run)
    monkeypatch.setattr(dbt, "dbt_executable", lambda: Path("/bin/false"))

    def outcome(results, code=1):
        nonlocal statuses
        statuses, returncode[0] = results, code
        context = SnowflakeBuild(sf_project.project, sf_project.target, today=TODAY, timezone="UTC",
                                 settings=sf_project.settings, atomic=False)
        with pytest.raises(dbt.DbtError):
            dbt.run_dbt(context, ["build"])
        return context.changes() or "nothing"

    assert outcome([("model.pipeline.fct_marketing", "skipped"), ("test.pipeline.t", "fail")]) == "nothing"
    assert outcome(None) == "nothing"  # dbt stopped before running anything (a parse error)
    assert "may already have been rebuilt" in outcome([("model.pipeline.fct_marketing", "error")])
    assert "may already have been rebuilt" in outcome(None, -9)  # killed while it ran
    assert "were already rebuilt" in outcome([("seed.pipeline.sample_brands", "success"),
                                              ("model.pipeline.fct_marketing", "error")])

    def cannot_start(command, **kwargs):
        raise PermissionError(13, "Permission denied", "dbt")

    monkeypatch.setattr(dbt.subprocess, "run", cannot_start)
    context = SnowflakeBuild(sf_project.project, sf_project.target, today=TODAY, timezone="UTC",
                             settings=sf_project.settings, atomic=False)
    with pytest.raises(PermissionError):
        dbt.run_dbt(context, ["build"])
    assert context.changes() is None  # dbt never started: nothing changed


def test_a_failed_finish_still_says_the_tables_changed(sf_project, monkeypatch):
    """Files go back when finish() fails; tables rebuilt in place don't, so the build
    says so after the swap's own message, Ctrl+C included."""
    from metric_layer import build as build_module

    def begin(project, target, **kwargs):
        context = SnowflakeBuild(project, target, settings=sf_project.settings, connect=lambda **k: FakeConnection(),
                                 **kwargs, atomic=False)
        context.finish = failing_finish
        return context

    def steps(project, target, context, *args, **kwargs):
        context.wrote = True
        return {}

    stop_with = ["move"]

    def failing_finish():
        if stop_with[0] == "ctrl-c":
            raise KeyboardInterrupt
        raise ProjectError("The new build couldn't be put in place (No space left on device: build.json). "
                           "Everything was put back as it was.")

    monkeypatch.setattr(build_module, "begin_build", begin)
    monkeypatch.setattr(build_module, "_steps", steps)
    with pytest.raises(ProjectError) as failed:
        build_module.build(sf_project.project, say=lambda line: None, target=sf_project.target, env=sf_project.env)
    assert str(failed.value).endswith("were already rebuilt; ml dev still serves the last build's metrics. "
                                      "Fix the problem and build again.")
    assert "Everything was put back as it was." in str(failed.value) and failed.value.after_swap

    stop_with[0] = "ctrl-c"
    with pytest.raises(KeyboardInterrupt) as stopped:
        build_module.build(sf_project.project, say=lambda line: None, target=sf_project.target, env=sf_project.env)
    assert "were already rebuilt" in stopped.value.ending


def test_no_dbt_run_sees_the_dbt_cloud_token(tmp_path):
    context = SimpleNamespace(timezone="UTC", warehouse_path=None, raw_path=None)
    env = dbt.dbt_env(context, base={"PATH": "/usr/bin", "DBT_CLOUD_TOKEN": "dbtc-secret", "DBT_CLOUD_HOST": "h"})
    assert "DBT_CLOUD_TOKEN" not in env and env["DBT_CLOUD_HOST"] == "h"


# ---- a dbt project that quotes its table names (2.9, G152) ------------------------------------------


@pytest.fixture(scope="module")
def quoted_project(tmp_path_factory, key):
    """The template with dbt's `quoting: {identifier: true}`, parsed against a Snowflake
    target the way ml does it, every connection blocked."""
    from metric_layer.scaffold import create_project

    root = create_project(tmp_path_factory.mktemp("quoted") / "demo", zone="UTC")
    dbt_project = root / "pipeline" / "dbt_project.yml"
    dbt_project.write_text(dbt_project.read_text(encoding="utf-8") + "\nquoting:\n  identifier: true\n",
                           encoding="utf-8")
    project = load_project(root)
    env = {**BASE, **method_env("key_pair", key)}
    target = project.target("snowflake", env=env)
    settings = SnowflakeSettings.from_env(env, base=target.settings)
    prepare_like_ml_build(project, target, settings, env)
    context = SnowflakeBuild(project, target, today=TODAY, timezone="UTC", settings=settings, atomic=False)
    guard = tmp_path_factory.mktemp("quoted_guard") / "dbt_guarded.py"
    guard.write_text(GUARD, encoding="utf-8")
    child = dbt.dbt_env(context, base={**env, **WINDOWS_BASICS, "PATH": "/usr/bin:/bin", "HOME": str(root),
                                        "HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"})
    done = subprocess.run([sys.executable, "-I", str(guard), "parse", "--no-partial-parse", *dbt.dbt_args(context)],
                          env=child, capture_output=True, text=True, encoding="utf-8", cwd=root / "pipeline")
    assert "success=True connect_attempts=0" in done.stdout, (done.stdout + done.stderr)[-3000:]
    return SimpleNamespace(project=project, settings=settings, manifest=project.dbt_target / "semantic_manifest.json")


def test_a_project_that_quotes_its_table_names_keeps_working(quoted_project):
    """No session setting changes how names resolve (2.9): MetricFlow reads the quoted,
    lower-case tables dbt made, and the SQL ml wraps around it names MetricFlow's
    columns as Snowflake stores them, through dialects.quote_alias."""
    from metric_layer.engine import Engine
    from metric_layer.warehouse import _one_select
    from metric_layer.workspace import FileStore, Workspace

    settings = quoted_project.settings
    assert "QUOTED_IDENTIFIERS_IGNORE_CASE" not in snowflake.connect_kwargs(settings)["session_parameters"]
    warehouse = SnowflakeWarehouse(settings, connect=refuse_connect)
    engine = Engine(quoted_project.manifest, warehouse)
    sql = "\n".join(engine.sql(["gross_adds"], ["brand__name"], start=date(2026, 12, 1), end=date(2026, 12, 7)))
    assert 'ANALYTICS.ML_DEV."fct_marketing"' in sql and 'ANALYTICS.ML_DEV."dim_brands"' in sql
    workspace = Workspace(quoted_project.manifest, warehouse, FileStore(quoted_project.project.dashboards), "demo")
    values = workspace._values_sql("brand__name")
    assert values.startswith('select distinct cast("BRAND__NAME" as varchar) as v from (')
    assert 'ANALYTICS.ML_DEV."dim_brands"' in values and values.endswith('where "BRAND__NAME" is not null')
    _one_select(values)  # serving accepts it as one SELECT
