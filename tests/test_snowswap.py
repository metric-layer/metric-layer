"""Offline tests of all-or-nothing Snowflake builds and ingests (contract Part 11, D23.7, D22.7).

No account and no network: the `blocked` guard of test_snowflake_offline.py runs for
every test (the connector's connect() and Connection raise, sockets reach only this
machine), and dbt runs only `parse`, in a guarded process, or `compile` on DuckDB.
The swap's SQL runs on `Account`, a fake Snowflake that keeps schemas in memory: it
answers the SHOW commands the swap reads and applies the DDL it writes, so each test
checks both the statements and what every schema holds afterwards. It sits behind
the real SnowflakeWarehouse pool (`statements()`), as a build uses it. Run them with
the snowflake extra: uv run pytest -m snowflake.
"""

from __future__ import annotations

import json
import re
import subprocess
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pandas as pd
import pytest

pytestmark = pytest.mark.snowflake
snowflake_connector = pytest.importorskip("snowflake.connector")

from test_snowflake_offline import (  # noqa: E402
    BASE,
    GUARD,
    CompileOnly,
    blocked,  # noqa: F401 - the guard, for every test here too
    key,  # noqa: F401 - the module's throwaway key fixture
    method_env,
    prepare_like_ml_build,
)

from metric_layer import build as build_module  # noqa: E402
from metric_layer import dbt, snowswap  # noqa: E402
from metric_layer.files import ProjectError  # noqa: E402
from metric_layer.project import load_project  # noqa: E402
from metric_layer.targets import SnowflakeSettings, describe, schema_names, target_entry  # noqa: E402
from metric_layer.warehouse import SnowflakeBuild, SnowflakeWarehouse  # noqa: E402

TODAY = date(2026, 12, 18)
PAT = {"SNOWFLAKE_AUTHENTICATOR": "pat", "SNOWFLAKE_TOKEN": "builder-token-value"}
YML = """\
name: demo
timezone: Europe/London
targets:
  prod:
    type: snowflake
    account: placeholder-0000
    user: ML_BUILD_SVC
    role: ML_BUILDER
    warehouse: ML_WH
    database: ANALYTICS
    schema: ML_PROD
"""
SERVED_AT = "2026-12-18T11:40:07+00:00"  # the build that serves, 11:40 in London


# ---- the fake account ---------------------------------------------------------------------------


# What any Windows process needs from its environment, in the children these tests start with an
# environment of their own: Winsock won't start without SYSTEMROOT (WinError 10106 on import asyncio).
WINDOWS_BASICS = {name: os.environ[name] for name in ("SYSTEMROOT", "WINDIR", "TEMP", "TMP")
                  if sys.platform == "win32" and name in os.environ}

def lost(message: str = "Connection reset by peer"):
    """What the connector raises when the session drops mid-statement."""
    from snowflake.connector import errors

    return errors.OperationalError(msg=message, errno=250003)


def refused(message: str = "Object does not exist, or operation cannot be performed"):
    from snowflake.connector import errors

    return errors.ProgrammingError(msg=message, errno=2043)


def forbidden(message: str = "SQL access control error: Insufficient privileges to operate on database"):
    """Snowflake's own refusal of a privilege (errno 3001)."""
    from snowflake.connector import errors

    return errors.ProgrammingError(msg=message, errno=3001)


class Account:
    """A Snowflake account's schemas in one database, in memory. `log` holds every
    statement; `fail(pattern, error, times, after)` raises at matching statements
    (after=True: the statement took effect, then the reply was lost)."""

    def __init__(self, role: str = "ML_BUILDER", database: str = "ANALYTICS"):
        self.role, self.database = role, database
        self.schemas: dict[str, dict] = {}
        self.log: list[str] = []
        self.writes: list[str] = []  # statements the account doesn't model (table writes)
        self.clock = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
        self.inherits: dict[str, list[str]] = {}  # role -> roles granted to it
        self.database_grants = [("USAGE", role), ("CREATE SCHEMA", role)]
        self.unreadable: set[str] = set()  # objects the builder can't read: a clone skips them
        self.failures: list[list] = []
        self.sessions = 0

    def add(self, name: str, *, owner: str | None = None, objects=(), grants=(), future=(), kinds=None,
            age: timedelta = timedelta(days=30)) -> dict:
        schema = {"owner": owner or self.role, "objects": set(objects), "grants": list(grants),
                  "future": list(future), "kinds": dict(kinds or {}), "created_on": self.clock - age}
        self.schemas[name] = schema
        return schema

    def fail(self, pattern: str, error=None, *, times: int = 1, after: bool = False) -> None:
        self.failures.append([re.compile(pattern, re.I), error or refused(), times, after])

    def connect(self, **kwargs):
        self.sessions += 1
        return Session(self)

    # the statements ---------------------------------------------------------------------

    def run(self, sql: str) -> list[dict]:
        self.log.append(sql)
        failure = next((f for f in self.failures if f[2] > 0 and f[0].search(sql)), None)
        if failure is not None:
            failure[2] -= 1
            if not failure[3]:
                raise failure[1]
            self._apply(sql)
            raise failure[1]
        return self._apply(sql)

    def _tick(self) -> datetime:
        self.clock += timedelta(seconds=1)
        return self.clock

    def _apply(self, sql: str) -> list[dict]:
        db = self.database
        if m := re.fullmatch(rf"show schemas in database {db} starts with '([A-Z0-9_$]*)'", sql):
            return [{"created_on": s["created_on"], "name": n, "owner": s["owner"], "database_name": db}
                    for n, s in sorted(self.schemas.items()) if n.startswith(m.group(1))]
        if m := re.fullmatch(r'show grants to role "?([A-Za-z0-9_$]+)"?', sql):
            return [{"privilege": "USAGE", "granted_on": "ROLE", "name": r, "granted_to": "ROLE", "grantee_name": m.group(1)}
                    for r in self.inherits.get(m.group(1), [])]
        if sql == f"show grants on database {db}":
            return [{"privilege": p, "granted_on": "DATABASE", "name": db, "granted_to": "ROLE", "grantee_name": r}
                    for p, r in self.database_grants]
        if m := re.fullmatch(rf"show grants on schema {db}\.([A-Z0-9_$]+)", sql):
            schema = self.schemas[m.group(1)]
            rows = [{"privilege": "OWNERSHIP", "granted_on": "SCHEMA", "granted_to": "ROLE",
                     "grantee_name": schema["owner"], "grant_option": "true"}]
            return rows + [{"privilege": p, "granted_on": "SCHEMA", "granted_to": kind, "grantee_name": who,
                            "grant_option": "true" if option else "false"} for p, kind, who, option in schema["grants"]]
        if m := re.fullmatch(rf"show future grants in schema {db}\.([A-Z0-9_$]+)", sql):
            return [{"privilege": p, "grant_on": on, "grant_to": "ROLE", "grantee_name": who, "grant_option": "false"}
                    for p, on, who in self.schemas[m.group(1)]["future"]]
        if m := re.fullmatch(rf"show objects in schema {db}\.([A-Z0-9_$]+)", sql):
            return [{"name": o, "kind": "TABLE"} for o in sorted(self.schemas[m.group(1)]["objects"])]
        if m := re.fullmatch(rf"show (tasks|pipes|streams|external tables|hybrid tables|stages) in schema {db}\.([A-Z0-9_$]+)", sql):
            return [dict(row) for row in self.schemas[m.group(2)]["kinds"].get(m.group(1), [])]
        if m := re.fullmatch(rf"create schema {db}\.([A-Z0-9_$]+) clone {db}\.([A-Z0-9_$]+)", sql):
            assert m.group(1) not in self.schemas, sql
            source = self.schemas[m.group(2)]
            self.schemas[m.group(1)] = {"owner": self.role, "objects": source["objects"] - self.unreadable,
                                        "grants": [], "future": list(source["future"]), "kinds": {},
                                        "created_on": self._tick()}
            return [{"status": f"Schema {m.group(1)} successfully created."}]
        if m := re.fullmatch(rf"create schema {db}\.([A-Z0-9_$]+)", sql):
            assert m.group(1) not in self.schemas, sql
            self.add(m.group(1), age=timedelta(0))["created_on"] = self._tick()
            return [{"status": "ok"}]
        if m := re.fullmatch(rf'grant ([A-Z ]+) on schema {db}\.([A-Z0-9_$]+) to role "([A-Za-z0-9_$]+)"( with grant option)?', sql):
            self.schemas[m.group(2)]["grants"].append((m.group(1), "ROLE", m.group(3), bool(m.group(4))))
            return [{"status": "ok"}]
        if m := re.fullmatch(rf'grant ([A-Z ]+) on schema {db}\.([A-Z0-9_$]+) to database role "(\w+)"\."(\w+)"', sql):
            self.schemas[m.group(2)]["grants"].append((m.group(1), "DATABASE_ROLE", f"{m.group(3)}.{m.group(4)}", False))
            return [{"status": "ok"}]
        if m := re.fullmatch(rf'grant ([A-Z ]+) on future ([A-Z ]+)S in schema {db}\.([A-Z0-9_$]+) to role "(\w+)"', sql):
            self.schemas[m.group(3)]["future"].append((m.group(1), m.group(2), m.group(4)))
            return [{"status": "ok"}]
        if m := re.fullmatch(rf"alter schema {db}\.([A-Z0-9_$]+) swap with {db}\.([A-Z0-9_$]+)", sql):
            a, b = m.group(1), m.group(2)
            self.schemas[a], self.schemas[b] = self.schemas[b], self.schemas[a]
            return [{"status": "ok"}]
        if m := re.fullmatch(rf"alter schema {db}\.([A-Z0-9_$]+) rename to {db}\.([A-Z0-9_$]+)", sql):
            assert m.group(2) not in self.schemas, sql
            self.schemas[m.group(2)] = self.schemas.pop(m.group(1))
            return [{"status": "ok"}]
        if m := re.fullmatch(rf'drop schema if exists {db}\.("?)([A-Za-z0-9_$]+)\1 cascade', sql):
            self.schemas.pop(m.group(2) if m.group(1) else m.group(2).upper(), None)
            return [{"status": "ok"}]
        self.writes.append(sql)  # a table write (predictions): put the table in its schema
        if m := re.search(r'create or replace table "?ANALYTICS"?\."?([A-Z0-9_$]+)"?\."?([A-Z0-9_$]+)"?', sql, re.I):
            if m.group(1).upper() in self.schemas:
                self.schemas[m.group(1).upper()]["objects"].add(m.group(2).upper())
        return []

    # what tests look at -------------------------------------------------------------------

    def copies(self) -> list[str]:
        return sorted(n for n in self.schemas if "__ML_B" in n)

    def ddl(self) -> list[str]:
        """The statements that change something: everything but SHOW."""
        return [s for s in self.log if not s.startswith("show ")]


class Session:
    """One signed-in session on the account, as the connector's Connection."""

    def __init__(self, account: Account):
        self.account, self.closed = account, False

    def cursor(self, cls=None):
        return Cursor(self)

    def is_closed(self):
        return self.closed

    def close(self):
        self.closed = True


class Cursor:
    def __init__(self, session: Session):
        self.session, self.rows, self.description = session, [], None
        self.sfqid = "fake"

    def execute(self, sql=None, params=None, **kwargs):
        rows = self.session.account.run(sql if sql is not None else kwargs.get("command"))
        columns = list(rows[0]) if rows else []
        self.description = [(c,) for c in columns]
        self.rows = [tuple(r.get(c) for c in columns) for r in rows]
        return self

    def fetchall(self):
        rows, self.rows = self.rows, []
        return rows

    def close(self):
        pass


def settings(**more: str) -> SnowflakeSettings:
    return SnowflakeSettings.from_env({**BASE, **PAT, "SNOWFLAKE_SCHEMA": "ML_PROD", **more})


def statements(account: Account, **more: str):
    """snowswap's connection: the real pool and adapter over the fake account."""
    return SnowflakeWarehouse(settings(**more), read_only=False, connect=account.connect).statements()


def reader_grants() -> list:
    return [("USAGE", "ROLE", "ML_READER", False), ("MONITOR", "ROLE", "ML_ADMIN", True)]


def live(account: Account, **more) -> None:
    """A previous build: ML_PROD and ML_PROD_PREDICTIONS, readable by ML_READER."""
    account.add("ML_PROD", objects={"FCT_MARKETING", "DIM_BRANDS"}, grants=reader_grants(),
                future=[("SELECT", "TABLE", "ML_READER")], **more)
    account.add("ML_PROD_PREDICTIONS", objects={"PREDICTED_GROSS_ADDS"}, grants=reader_grants()[:1],
                future=[("SELECT", "TABLE", "ML_READER")])


def manifest(schema: str = "ML_PROD__ML_B1A2B3C4D", *, views=(), extra_nodes=None, sources=None) -> dict:
    """A dbt manifest as `dbt parse` writes it under a build's schema."""
    nodes = {
        "model.pipeline.fct_marketing": {"resource_type": "model", "name": "fct_marketing", "database": "ANALYTICS",
                                         "schema": schema, "original_file_path": "models/fct_marketing.sql",
                                         "config": {"materialized": "table"},
                                         "relation_name": f"ANALYTICS.{schema}.fct_marketing"},
        "seed.pipeline.brands": {"resource_type": "seed", "name": "brands", "database": "ANALYTICS", "schema": schema,
                                 "original_file_path": "seeds/brands.csv", "config": {"materialized": "seed"}},
    }
    for name, parent, kind in views:
        nodes[f"model.pipeline.{name}"] = {
            "resource_type": "model", "name": name, "database": "ANALYTICS", "schema": schema,
            "original_file_path": f"models/{name}.sql", "config": {"materialized": kind},
            "depends_on": {"nodes": [parent]}}
    nodes.update(extra_nodes or {})
    found = {"source.pipeline.predictions.predicted_gross_adds": {
        "resource_type": "source", "source_name": "predictions", "name": "predicted_gross_adds",
        "database": "ANALYTICS", "schema": f"{schema}_predictions", "original_file_path": "models/predictions/_p.yml"}}
    found.update(sources or {})
    macros = {"macro.pipeline.ref": {"name": "ref", "package_name": "pipeline",  # ml's override, as dbt loads it
                                    "original_file_path": "macros/ml/ml_ref.sql"}}
    return {"metadata": {"project_name": "pipeline"}, "nodes": nodes, "sources": found, "macros": macros}


def plan_for(**more) -> snowswap.SwapPlan:
    return snowswap.plan(settings(**more), "1A2B3C4D", manifest())


# ---- schema names (D22.7, D27.3) ------------------------------------------------------------


def test_every_schema_name_comes_from_one_function():
    names = schema_names(settings())
    assert (names.database, names.main, names.predictions, names.snapshots, names.exports) == (
        "ANALYTICS", "ML_PROD", "ML_PROD_PREDICTIONS", "ML_PROD_SNAPSHOTS", "ML_PROD_EXPORTS")
    assert names.raw("exchange_rates") == "ML_PROD_RAW_EXCHANGE_RATES"
    assert names.dev("exchange_rates") == "ML_PROD_RAW_EXCHANGE_RATES__ML_DEV"
    assert names.build("1a2b3c4d") == "ML_PROD__ML_B1A2B3C4D"
    assert names.build("1A2B3C4D", "ML_PROD_PREDICTIONS") == "ML_PROD__ML_B1A2B3C4D_PREDICTIONS"
    assert names.final("ML_PROD__ML_B1A2B3C4D_marts") == "ML_PROD_MARTS" and names.final("RAW") == "RAW"
    assert names.build_id_of("ML_PROD__ML_B1A2B3C4D_X") == "1A2B3C4D" and names.build_id_of("ML_PROD_X") is None
    assert names.ingest_copy("rates", "00ff00ff") == "ML_PROD_RAW_RATES__ML_I00FF00FF"
    assert names.previous("ML_PROD") == "ML_PROD__ML_PREV"
    every = names.every(custom=["marts"], sources=["rates"], build_ids=["1A2B3C4D"])
    for name in ("ML_PROD", "ML_PROD_MARTS", "ML_PROD_RAW_RATES", "ML_PROD_RAW_RATES_STAGING",
                 "ML_PROD_RAW_RATES__ML_DEV", "ML_PROD_SNAPSHOTS", "ML_PROD__ML_PREV", "ML_PROD_MARTS__ML_PREV",
                 "ML_PROD__ML_B1A2B3C4D", "ML_PROD__ML_B1A2B3C4D_MARTS", "ML_PROD_EXPORTS__ML_PREV"):
        assert name in every, name
    assert all(snowswap.IDENTIFIER.match(n) for n in every) and len(every) == len(set(every))
    with pytest.raises(ProjectError, match="isn't one of ML_PROD's schemas"):
        names.build("1A2B3C4D", "OTHER")
    for bad in ("1A2B", "XYZXYZXY"):
        with pytest.raises(ProjectError, match="isn't a build id"):
            names.build(bad)
    from metric_layer.targets import pull_request_schema

    assert pull_request_schema("ML_PROD", 12) == "ML_PROD_PR_12"
    assert schema_names(settings(SNOWFLAKE_SCHEMA="ML_PROD_PR_12")).every()[:2] == ["ML_PROD_PR_12", "ML_PROD_PR_12_PREDICTIONS"]


def test_the_user_suffix_names_the_schema_builds_and_serving_use(tmp_path):
    """D22.7: schema_suffix: user makes ML_DEV ML_DEV_<USER> while the schema comes from
    ml.yml: dbt (the builder's settings), serving (the reader's), the predictions, the
    raw schemas and the swap all use it; the settings keep ml.yml's schema and the
    switch, as ingest.raw_schema reads them; any SNOWFLAKE_SCHEMA turns it off."""
    from metric_layer.targets import builder_settings, reader_settings

    (tmp_path / "ml.yml").write_text(YML.replace("schema: ML_PROD", "schema: ML_DEV\n    schema_suffix: user\n"
                                                                     "    raw_from: ML_PROD"), encoding="utf-8")
    project = load_project(tmp_path)
    env = {"ML_USER": "frank.o'neil", **PAT}
    target = project.target("prod", env=env)
    assert (target.settings["schema"], target.settings["schema_suffix"]) == ("ML_DEV", "user")
    with __import__("unittest.mock").mock.patch.dict("os.environ", {"ML_USER": "frank.o'neil"}):
        assert target.schema == "ML_DEV_FRANK_O_NEIL"
        assert target.predictions_schema == "ML_DEV_FRANK_O_NEIL_PREDICTIONS"
        assert target.raw_location("rates") == ("ANALYTICS", "ML_DEV_FRANK_O_NEIL_RAW_RATES")
        assert schema_names(target).main == "ML_DEV_FRANK_O_NEIL"
    assert builder_settings(target, env).schema == "ML_DEV_FRANK_O_NEIL"
    reader_env = {**env, "SNOWFLAKE_READER_USER": "R", "SNOWFLAKE_READER_TOKEN": "reader-token-value"}
    assert reader_settings(target, reader_env).schema == "ML_DEV_FRANK_O_NEIL"
    assert "ANALYTICS.ML_DEV_FRANK_O_NEIL as ML_BUILD_SVC" in describe(target, env=env)
    assert schema_names({"database": "ANALYTICS", "schema": "ML_DEV", "schema_suffix": "user"}, env).main == \
        "ML_DEV_FRANK_O_NEIL"  # an ml.yml entry: the same rule
    assert schema_names({"database": "ANALYTICS", "schema": "ML_DEV", "schema_suffix": "user"},
                        {**env, "SNOWFLAKE_SCHEMA": "ML_CI"}).main == "ML_CI"
    entry = target_entry(project, "prod", env)
    assert entry["settings"]["schema"] == {"value": "ML_DEV_FRANK_O_NEIL", "from": "ml.yml ML_DEV + your user name"}
    assert entry["settings"]["raw_from"] == {"value": "ML_PROD", "from": "ml.yml"}
    off = {**env, "SNOWFLAKE_SCHEMA": "ML_CI"}
    target = project.target("prod", env=off)
    assert target.schema == "ML_CI" and builder_settings(target, off).schema == "ML_CI"
    entry = target_entry(project, "prod", off)
    assert entry["settings"]["schema_suffix"]["note"] == "off: SNOWFLAKE_SCHEMA is set"
    assert entry["settings"]["raw_from"]["note"] == "off: SNOWFLAKE_SCHEMA is set"
    assert "ML_DEV_FRANK" not in describe(target, env=off)


# ---- the plan, the copies and the swap ------------------------------------------------------


def test_the_plan_names_each_schema_and_its_copy_main_last():
    plan = snowswap.plan(settings(), "1a2b3c4d", manifest(extra_nodes={
        "model.pipeline.mart": {"resource_type": "model", "name": "mart", "database": "ANALYTICS",
                                "schema": "ML_PROD__ML_B1A2B3C4D_marts", "config": {"materialized": "table"}},
        "model.pipeline.eph": {"resource_type": "model", "name": "eph", "database": "ANALYTICS",
                               "schema": "ML_ELSEWHERE", "config": {"materialized": "ephemeral"}}}),
                         also=["ML_PROD_EXPORTS"])
    assert plan.schemas == (("ML_PROD_PREDICTIONS", "ML_PROD__ML_B1A2B3C4D_PREDICTIONS"),
                            ("ML_PROD_EXPORTS", "ML_PROD__ML_B1A2B3C4D_EXPORTS"),
                            ("ML_PROD_MARTS", "ML_PROD__ML_B1A2B3C4D_MARTS"),
                            ("ML_PROD", "ML_PROD__ML_B1A2B3C4D"))
    assert plan.database == "ANALYTICS" and plan.keep_previous and plan.main == "ML_PROD"
    no_predictions = manifest()
    no_predictions["sources"] = {}
    assert [f for f, _ in snowswap.plan(settings(), "1A2B3C4D", no_predictions).schemas] == ["ML_PROD"]
    assert not snowswap.plan(settings(SNOWFLAKE_KEEP_PREVIOUS="false"), "1A2B3C4D", manifest()).keep_previous


def test_a_first_build_starts_each_schema_empty_and_renames_it_in(key):
    account, lines = Account(), []
    plan, conn = plan_for(), statements(account)
    assert snowswap.preflight(conn, settings(), manifest(), schemas=[f for f, _ in plan.schemas]) == []
    snowswap.prepare(conn, plan, lines.append)
    assert account.ddl() == ["create schema ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS",
                             "create schema ANALYTICS.ML_PROD__ML_B1A2B3C4D"]
    assert re.fullmatch(r"  · started ML_PROD and ML_PROD_PREDICTIONS empty \(first build\) · \d+\.\d s", lines[0])
    account.schemas["ML_PROD__ML_B1A2B3C4D"]["objects"] = {"FCT_MARKETING"}
    account.log.clear()
    snowswap.swap(conn, plan, lines.append)
    assert account.ddl() == ["alter schema ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS rename to ANALYTICS.ML_PROD_PREDICTIONS",
                             "alter schema ANALYTICS.ML_PROD__ML_B1A2B3C4D rename to ANALYTICS.ML_PROD"]
    assert sorted(account.schemas) == ["ML_PROD", "ML_PROD_PREDICTIONS"]
    assert account.schemas["ML_PROD"]["objects"] == {"FCT_MARKETING"}
    assert re.fullmatch(r"  · put ML_PROD and ML_PROD_PREDICTIONS in place · \d+\.\d s", lines[1])


def test_a_rebuild_clones_replays_grants_swaps_and_keeps_the_previous_build(key):
    account, lines = Account(), []
    live(account)
    account.add("ML_PROD__ML_PREV", objects={"OLDEST"})
    plan, conn = plan_for(), statements(account)
    snowswap.prepare(conn, plan, lines.append)
    assert account.ddl() == [
        "create schema ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS clone ANALYTICS.ML_PROD_PREDICTIONS",
        'grant USAGE on schema ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS to role "ML_READER"',
        "create schema ANALYTICS.ML_PROD__ML_B1A2B3C4D clone ANALYTICS.ML_PROD",
        'grant USAGE on schema ANALYTICS.ML_PROD__ML_B1A2B3C4D to role "ML_READER"',
        'grant MONITOR on schema ANALYTICS.ML_PROD__ML_B1A2B3C4D to role "ML_ADMIN" with grant option',
    ]  # no OWNERSHIP, and no future grant: the clones kept those
    assert re.fullmatch(r"  · copied ML_PROD and ML_PROD_PREDICTIONS \(zero-copy clones\) · \d+\.\d s", lines[0])
    copy = account.schemas["ML_PROD__ML_B1A2B3C4D"]
    assert copy["objects"] == {"FCT_MARKETING", "DIM_BRANDS"} and ("USAGE", "ROLE", "ML_READER", False) in copy["grants"]
    copy["objects"] = {"FCT_MARKETING", "DIM_BRANDS", "NEW_TABLE"}  # what the build wrote
    account.log.clear()
    snowswap.swap(conn, plan, lines.append)
    assert account.ddl() == [
        "alter schema ANALYTICS.ML_PROD_PREDICTIONS swap with ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS",
        "alter schema ANALYTICS.ML_PROD swap with ANALYTICS.ML_PROD__ML_B1A2B3C4D",
        "drop schema if exists ANALYTICS.ML_PROD_PREDICTIONS__ML_PREV cascade",
        "alter schema ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS rename to ANALYTICS.ML_PROD_PREDICTIONS__ML_PREV",
        "drop schema if exists ANALYTICS.ML_PROD__ML_PREV cascade",
        "alter schema ANALYTICS.ML_PROD__ML_B1A2B3C4D rename to ANALYTICS.ML_PROD__ML_PREV",
    ]
    assert account.schemas["ML_PROD"]["objects"] == {"FCT_MARKETING", "DIM_BRANDS", "NEW_TABLE"}
    assert ("USAGE", "ROLE", "ML_READER", False) in account.schemas["ML_PROD"]["grants"]  # the reader still reads
    assert account.schemas["ML_PROD__ML_PREV"]["objects"] == {"FCT_MARKETING", "DIM_BRANDS"}  # the previous build
    assert account.copies() == []
    assert re.fullmatch(r"  · swapped in ML_PROD and ML_PROD_PREDICTIONS · \d+\.\d s; the previous build is kept as "
                        r"ML_PROD__ML_PREV", lines[1])


def test_without_keep_previous_what_was_replaced_is_dropped(key):
    account, lines = Account(), []
    live(account)
    account.add("ML_PROD__ML_PREV", objects={"OLDEST"})  # kept when keep_previous was on
    plan = plan_for(SNOWFLAKE_KEEP_PREVIOUS="false")
    conn = statements(account)
    snowswap.prepare(conn, plan, lines.append)
    account.log.clear()
    snowswap.swap(conn, plan, lines.append)
    assert account.ddl()[2:] == [
        "drop schema if exists ANALYTICS.ML_PROD_PREDICTIONS__ML_PREV cascade",
        "drop schema if exists ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS cascade",
        "drop schema if exists ANALYTICS.ML_PROD__ML_PREV cascade",
        "drop schema if exists ANALYTICS.ML_PROD__ML_B1A2B3C4D cascade",
    ]
    assert sorted(account.schemas) == ["ML_PROD", "ML_PROD_PREDICTIONS"]
    assert lines[1].endswith("; the previous build was dropped")


def test_grants_are_replayed_and_missing_future_grants_too(key):
    """The swap moves every grant with its schema: the copy gets the schema's grants
    (to roles and database roles, with grant option) and any future grant the clone
    lacks; OWNERSHIP stays the builder's."""
    account = Account()
    account.add("ML_PROD", grants=[("USAGE", "ROLE", "ML_READER", False), ("USAGE", "DATABASE_ROLE", "ANALYTICS.DB_READ", False)],
                future=[("SELECT", "TABLE", "ML_READER"), ("SELECT", "VIEW", "ML_READER")])
    account.add("ML_PROD__ML_BFFFFFFFF", age=timedelta(0))
    run = snowswap.replay_grants(statements(account), "ANALYTICS", "ML_PROD", "ML_PROD__ML_BFFFFFFFF")
    assert run == ['grant USAGE on schema ANALYTICS.ML_PROD__ML_BFFFFFFFF to role "ML_READER"',
                   'grant USAGE on schema ANALYTICS.ML_PROD__ML_BFFFFFFFF to database role "ANALYTICS"."DB_READ"',
                   'grant SELECT on future TABLES in schema ANALYTICS.ML_PROD__ML_BFFFFFFFF to role "ML_READER"',
                   'grant SELECT on future VIEWS in schema ANALYTICS.ML_PROD__ML_BFFFFFFFF to role "ML_READER"']
    assert snowswap.replay_grants(statements(account), "ANALYTICS", "ML_PROD", "ML_PROD__ML_BFFFFFFFF")[2:] == []


def test_a_partial_build_copies_the_whole_schema_and_swaps_it_too(tmp_path, key, monkeypatch):
    """--select builds a few models into the copies; the clones carry every other
    table, so the swap brings the unselected ones along, unchanged (D23.3)."""
    account = Account()
    live(account)
    project, target, env = sf_project(tmp_path, monkeypatch)
    context = SnowflakeBuild(project, target, today=TODAY, timezone="UTC", partial=True, settings=settings(),
                             connect=account.connect, say=lambda line: None)
    context.build_id = "1A2B3C4D"
    fake_parse(monkeypatch, manifest())
    context.before_dbt(["build", "--select", "fct_marketing"])
    assert account.schemas["ML_PROD__ML_B1A2B3C4D"]["objects"] == {"FCT_MARKETING", "DIM_BRANDS"}
    staged(context)
    context.finish()
    assert account.schemas["ML_PROD"]["objects"] == {"FCT_MARKETING", "DIM_BRANDS"} and account.copies() == []
    assert account.ddl() == [  # D23.7: the same statements as a full build's
        "create schema ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS clone ANALYTICS.ML_PROD_PREDICTIONS",
        'grant USAGE on schema ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS to role "ML_READER"',
        "create schema ANALYTICS.ML_PROD__ML_B1A2B3C4D clone ANALYTICS.ML_PROD",
        'grant USAGE on schema ANALYTICS.ML_PROD__ML_B1A2B3C4D to role "ML_READER"',
        'grant MONITOR on schema ANALYTICS.ML_PROD__ML_B1A2B3C4D to role "ML_ADMIN" with grant option',
        "alter schema ANALYTICS.ML_PROD_PREDICTIONS swap with ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS",
        "alter schema ANALYTICS.ML_PROD swap with ANALYTICS.ML_PROD__ML_B1A2B3C4D",
        "drop schema if exists ANALYTICS.ML_PROD_PREDICTIONS__ML_PREV cascade",
        "alter schema ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS rename to ANALYTICS.ML_PROD_PREDICTIONS__ML_PREV",
        "drop schema if exists ANALYTICS.ML_PROD__ML_PREV cascade",
        "alter schema ANALYTICS.ML_PROD__ML_B1A2B3C4D rename to ANALYTICS.ML_PROD__ML_PREV"]


# ---- the build: what each step changes ------------------------------------------------------


def sf_project(tmp_path: Path, monkeypatch, served: bool = True):
    (tmp_path / "ml.yml").write_text(YML, encoding="utf-8")
    project = load_project(tmp_path)
    env = {**PAT, "ML_TODAY": TODAY.isoformat()}
    for name in list(__import__("os").environ):
        if name.startswith("SNOWFLAKE_") or name == "ML_KEEP_FAILED_BUILD":
            monkeypatch.delenv(name)
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    target = project.target("prod", env=env)
    if served:
        target.folder.mkdir(parents=True, exist_ok=True)
        target.build_info.write_text(json.dumps({"built_at": SERVED_AT}), encoding="utf-8")
    return project, target, env


def fake_parse(monkeypatch, parsed: dict, semantic: dict | None = None, seen: list | None = None):
    """dbt parse, as the build runs it before its copies: writes the manifests."""

    def run(context, args):
        if seen is not None:
            seen.append((list(args), dbt.dbt_env(context, base={})["SNOWFLAKE_SCHEMA"],
                         json.loads(dbt.dbt_args(context)[dbt.dbt_args(context).index("--vars") + 1])))
        folder = context.project.dbt_target
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "manifest.json").write_text(json.dumps(parsed), encoding="utf-8")
        (folder / "semantic_manifest.json").write_text(json.dumps(semantic or {}), encoding="utf-8")
        return {}

    monkeypatch.setattr(dbt, "run_dbt", run)


def staged(context: SnowflakeBuild, metrics: dict | None = None) -> None:
    """What the build's steps leave for finish(): the metrics, through final_manifest, and build.json."""
    final = context.final_manifest(metrics or {"semantic_models": []})
    context.manifest.write_text(json.dumps(final), encoding="utf-8")
    context.build_info.write_text(json.dumps({"built_at": "2026-12-19T09:00:00+00:00"}), encoding="utf-8")


def run_build(project, target, env, account, monkeypatch, steps, lines=None):
    """build.build with the fake account behind a real SnowflakeBuild, and `steps`
    standing for the build's steps (they get the context)."""
    contexts = []

    def begin(project, target, **kwargs):
        context = SnowflakeBuild(project, target, settings=settings(), connect=account.connect,
                                 say=(lines.append if lines is not None else lambda line: None), **kwargs)
        context.build_id = "1A2B3C4D"
        contexts.append(context)
        return context

    def fake_steps(project, target, context, *args, **kwargs):
        return steps(context)

    monkeypatch.setattr(build_module, "begin_build", begin)
    monkeypatch.setattr(build_module, "_steps", fake_steps)
    return contexts, lambda: build_module.build(project, say=lambda line: None, target=target, env=env)


def frame() -> pd.DataFrame:
    return pd.DataFrame({"row_id": ["a"], "period": [date(2026, 12, 18)], "predicted": [1.0]})


@pytest.fixture(autouse=True)
def table_writes(monkeypatch):
    """A prediction's table, written as one statement: write_pandas' own statements are
    test_snowflake_offline's (test_write_pandas_statements); here only where it lands matters."""
    from metric_layer import warehouse

    def store(connection, database, schema, table, data):
        connection.cursor().execute(f"create or replace table {database}.{schema}.{table} copy grants as select 1")
        return len(data)

    monkeypatch.setattr(warehouse, "store_with_write_pandas", store)


def test_an_atomic_build_writes_into_its_copies_and_swaps_them_in(tmp_path, key, monkeypatch):
    """The whole path through build.build: dbt parses with the copy's schema and
    ml_atomic, the copies are made before dbt runs, a prediction lands in the
    predictions copy, the served metrics name the final schemas, finish() swaps."""
    account, lines, seen = Account(), [], []
    live(account)
    project, target, env = sf_project(tmp_path, monkeypatch)
    semantic = {"semantic_models": [{"name": "m", "node_relation": {
        "alias": "fct_marketing", "schema_name": "ML_PROD__ML_B1A2B3C4D", "database": "ANALYTICS",
        "relation_name": "ANALYTICS.ML_PROD__ML_B1A2B3C4D.fct_marketing"}}]}
    fake_parse(monkeypatch, manifest(), semantic, seen)

    def steps(context):
        context.before_dbt(["deps"])  # dbt deps first (D29.6): no copies yet
        assert account.copies() == []
        context.before_dbt(["build", "--exclude", "source:predictions+"])
        assert account.copies() == ["ML_PROD__ML_B1A2B3C4D", "ML_PROD__ML_B1A2B3C4D_PREDICTIONS"]
        context.write_table(target.predictions_schema, "predicted_gross_adds", frame())
        assert context.warehouse().settings.schema == "ML_PROD__ML_B1A2B3C4D"  # unqualified names read the build
        staged(context, semantic)
        return {}

    contexts, go = run_build(project, target, env, account, monkeypatch, steps, lines)
    go()
    assert seen == [(["parse"], "ML_PROD__ML_B1A2B3C4D", {"ml_atomic": True, "ml_schema": "ML_PROD",
                                                          "ml_today": "2026-12-18"})]
    assert any("ML_PROD__ML_B1A2B3C4D_PREDICTIONS" in s for s in account.writes)
    assert not any(re.search(r'"?ML_PROD_PREDICTIONS"?\."?PREDICTED', s, re.I) for s in account.writes)
    assert "PREDICTED_GROSS_ADDS" in account.schemas["ML_PROD_PREDICTIONS"]["objects"]  # swapped in
    served = json.loads(target.manifest.read_text(encoding="utf-8"))
    assert served["semantic_models"][0]["node_relation"] == {
        "alias": "fct_marketing", "schema_name": "ML_PROD", "database": "ANALYTICS",
        "relation_name": "ANALYTICS.ML_PROD.fct_marketing"}
    assert [line.rsplit(" · ", 1)[0] for line in lines] == [
        "  · copied ML_PROD and ML_PROD_PREDICTIONS (zero-copy clones)", "  · swapped in ML_PROD and ML_PROD_PREDICTIONS"]
    assert lines[1].endswith("; the previous build is kept as ML_PROD__ML_PREV")
    assert (project.pipeline / "macros" / "ml" / "ml_ref.sql").read_text(encoding="utf-8").startswith(snowswap.REF_HEADER)
    assert account.copies() == [] and "ML_PROD__ML_PREV" in account.schemas


@pytest.mark.parametrize("where", ["preflight", "copy", "dbt", "prediction", "check", "swap-before-moving", "ctrl-c"])
def test_a_failure_before_the_swap_changes_nothing(where, tmp_path, key, monkeypatch):
    """D23.3 step 8: whatever step fails, the live schemas stay as they were, and for
    every failure ml reports (a ProjectError, Ctrl+C) the copies go and the build says
    what still serves. An unexpected error ("check" here: a DatabaseError the step
    didn't turn into a sentence) leaves the copies for a later build to drop."""
    from metric_layer.warehouse import DatabaseError

    account = Account()
    live(account)
    before = {name: (set(s["objects"]), list(s["grants"])) for name, s in account.schemas.items()}
    project, target, env = sf_project(tmp_path, monkeypatch)
    fake_parse(monkeypatch, manifest())
    if where == "preflight":
        account.schemas["ML_PROD"]["owner"] = "SYSADMIN"
    if where == "copy":
        account.fail(r"create schema ANALYTICS\.ML_PROD__ML_B1A2B3C4D clone")
    if where == "swap-before-moving":
        account.fail(r"alter schema ANALYTICS\.ML_PROD_PREDICTIONS swap", refused("Schema is locked"), times=9)

    def steps(context):
        context.before_dbt(["build"])
        if where == "dbt":
            raise build_module.ProjectError("dbt failed:\npipeline/models/fct_spend_fx.sql, line 12")
        if where == "ctrl-c":
            raise KeyboardInterrupt
        context.write_table(target.predictions_schema, "predicted_gross_adds", frame())
        if where == "prediction":
            raise build_module.ProjectError("predictions/predictions.yml: gross_adds fails when it runs.")
        if where == "check":
            raise DatabaseError("Numeric value 'abc' is not recognized")
        staged(context)
        return {}

    contexts, go = run_build(project, target, env, account, monkeypatch, steps)
    expected = Exception if where == "check" else KeyboardInterrupt if where == "ctrl-c" else ProjectError
    with pytest.raises(expected) as failed:
        go()
    after = {name: (set(s["objects"]), list(s["grants"])) for name, s in account.schemas.items() if "__ML_B" not in name}
    assert after == before  # nothing live changed
    if where == "check":  # an unexpected error: build.py says nothing, and the copies wait for a later build
        assert sorted(account.copies()) == ["ML_PROD__ML_B1A2B3C4D", "ML_PROD__ML_B1A2B3C4D_PREDICTIONS"]
    else:
        assert account.copies() == []
        ending = getattr(failed.value, "ending", None) if where == "ctrl-c" else str(failed.value)
        assert ending.endswith("Nothing was changed: ANALYTICS.ML_PROD still serves the build from 18 Dec, 11:40."), ending
    if where == "preflight":
        assert "ML_BUILDER doesn't own ANALYTICS.ML_PROD (SYSADMIN does)" in str(failed.value)
        assert not any(s.startswith("create schema") for s in account.log)
    if where == "swap-before-moving":
        assert "Schema is locked" in str(failed.value) and not isinstance(failed.value, snowswap.SwapStopped)
    assert not target.manifest.exists()  # the served metrics never moved


def test_a_failed_build_can_be_kept_for_a_look(tmp_path, key, monkeypatch):
    account = Account()
    live(account)
    project, target, env = sf_project(tmp_path, monkeypatch, served=False)
    monkeypatch.setenv("ML_KEEP_FAILED_BUILD", "1")
    fake_parse(monkeypatch, manifest())

    def steps(context):
        context.before_dbt(["build"])
        raise build_module.ProjectError("dbt failed")

    contexts, go = run_build(project, target, env, account, monkeypatch, steps)
    with pytest.raises(ProjectError) as failed:
        go()
    assert account.copies() == ["ML_PROD__ML_B1A2B3C4D", "ML_PROD__ML_B1A2B3C4D_PREDICTIONS"]
    assert str(failed.value).endswith(
        "Nothing was changed in ANALYTICS.ML_PROD. The failed build is kept in ML_PROD__ML_B1A2B3C4D and "
        "ML_PROD__ML_B1A2B3C4D_PREDICTIONS for a look (ML_KEEP_FAILED_BUILD); a later build drops it after a day.")


def test_a_build_that_fails_before_any_copy_never_signs_in(tmp_path, key, monkeypatch):
    account = Account()
    project, target, env = sf_project(tmp_path, monkeypatch)

    def steps(context):
        raise build_module.ProjectError("predictions/predictions.yml, line 3: No metric named gross_add.")

    contexts, go = run_build(project, target, env, account, monkeypatch, steps)
    with pytest.raises(ProjectError, match="still serves the build from 18 Dec, 11:40.$"):
        go()
    assert account.sessions == 0 and account.log == []


def test_a_swap_that_fails_half_way_says_how_to_undo_it(tmp_path, key, monkeypatch, capsys):
    """AR29: the predictions moved, then the main schema's swap kept failing (three
    retries): the build stops with exit 1, names what moved and prints the lines that
    undo it; the copies stay, the served metrics don't move."""
    account = Account()
    live(account)
    project, target, env = sf_project(tmp_path, monkeypatch)
    fake_parse(monkeypatch, manifest())
    account.fail(r"alter schema ANALYTICS\.ML_PROD swap", lost(), times=9)
    naps = []
    monkeypatch.setattr(snowswap.time, "sleep", naps.append)

    def steps(context):
        context.before_dbt(["build"])
        staged(context)
        return {}

    contexts, go = run_build(project, target, env, account, monkeypatch, steps)
    with pytest.raises(snowswap.SwapStopped) as failed:
        go()
    message = str(failed.value)
    assert message.startswith("The swap stopped half-way: Connection reset by peer (Snowflake error 250003).")
    assert ("ML_PROD_PREDICTIONS has the new build; ML_PROD still has the previous one, so readers may see the two "
            "mixed until you undo it or build again.") in message
    undo = "alter schema ANALYTICS.ML_PROD_PREDICTIONS swap with ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS;"
    assert f"To undo what moved, run:\n  {undo}" in message and failed.value.undo == [undo]
    assert failed.value.moved == ["ML_PROD_PREDICTIONS"] and failed.value.after_swap
    assert len([s for s in account.log if s.startswith("alter schema ANALYTICS.ML_PROD swap")]) == 4  # 1 + 3 retries
    assert naps == [1.0, 2.0, 4.0]
    assert account.schemas["ML_PROD_PREDICTIONS"]["created_on"] > account.schemas["ML_PROD"]["created_on"]
    assert "ML_PROD__ML_B1A2B3C4D" in account.copies()  # kept: what undo and the next build need
    assert not target.manifest.exists()
    # the command: exit 1, and the lines on stderr
    from metric_layer import cli

    monkeypatch.setattr("metric_layer.project.find_project", lambda *a, **k: project)
    account.failures.clear()
    live_again = Account()
    live(live_again)
    live_again.fail(r"alter schema ANALYTICS\.ML_PROD swap", lost(), times=9)
    contexts, _ = run_build(project, target, env, live_again, monkeypatch, steps)
    capsys.readouterr()
    assert cli.main(["build", "--target", "prod"]) == 1
    err = capsys.readouterr().err
    assert undo in err and "Nothing was changed" not in err


def test_a_lost_reply_never_swaps_twice(tmp_path, key, monkeypatch):
    """The main schema's swap ran, but its reply was lost: the swap checks (the schema
    named ML_PROD now has the copy's creation time) and goes on, never swapping back."""
    account, lines = Account(), []
    live(account)
    conn, plan = statements(account), plan_for()
    snowswap.prepare(conn, plan, lines.append)
    new = account.schemas["ML_PROD__ML_B1A2B3C4D"]
    account.fail(r"alter schema ANALYTICS\.ML_PROD swap", lost(), after=True)
    snowswap.swap(conn, plan, lines.append, sleep=lambda s: pytest.fail("no retry needed"))
    assert account.schemas["ML_PROD"] is new
    assert len([s for s in account.log if s.startswith("alter schema ANALYTICS.ML_PROD swap")]) == 1


class ChecksFail(Account):
    """The check after a lost reply can't reach Snowflake either, `times` times."""

    def __init__(self, *args, times: int = 1, **kwargs):
        super().__init__(*args, **kwargs)
        self.check_failures, self.armed = times, False

    def run(self, sql):
        if self.armed and sql.startswith("show schemas") and self.check_failures > 0:
            self.check_failures -= 1
            self.log.append(sql)
            raise lost("still no connection")
        try:
            return super().run(sql)
        except Exception:
            self.armed = sql.startswith("alter schema")
            raise


@pytest.mark.parametrize("keep", ["true", "false"])
def test_a_swap_whose_reply_and_check_were_lost_never_runs_twice(keep, key):
    """Review, finding 2: the main swap ran, its reply was lost, and the first check
    couldn't reach Snowflake. The check is tried again (never the swap): the swap is
    seen to have run, and the new build stays in place."""
    account, lines, naps = ChecksFail(times=1), [], []
    live(account)
    conn, plan = statements(account, SNOWFLAKE_KEEP_PREVIOUS=keep), plan_for(SNOWFLAKE_KEEP_PREVIOUS=keep)
    snowswap.prepare(conn, plan, lines.append)
    new = account.schemas["ML_PROD__ML_B1A2B3C4D"]
    account.fail(r"alter schema ANALYTICS\.ML_PROD swap", lost(), after=True)
    snowswap.swap(conn, plan, lines.append, sleep=naps.append)
    assert account.schemas["ML_PROD"] is new and naps == [1.0]
    assert len([s for s in account.log if s.startswith("alter schema ANALYTICS.ML_PROD swap")]) == 1


def test_a_swap_whose_outcome_stays_unknown_stops_and_says_so(tmp_path, key, monkeypatch):
    """When the check never gets an answer, the statement isn't run again: the build
    stops, says which schema may have moved and how to tell, and keeps the copies."""
    account = ChecksFail(times=99)
    live(account)
    project, target, env = sf_project(tmp_path, monkeypatch)
    fake_parse(monkeypatch, manifest())
    account.fail(r"alter schema ANALYTICS\.ML_PROD swap", lost(), after=True)
    monkeypatch.setattr(snowswap.time, "sleep", lambda seconds: None)
    contexts, go = run_build(project, target, env, account, monkeypatch, swapping_steps)
    with pytest.raises(snowswap.SwapStopped) as stopped:
        go()
    message = str(stopped.value)
    assert "Whether ML_PROD moved too couldn't be checked." in message
    assert ("then also run alter schema ANALYTICS.ML_PROD swap with ANALYTICS.ML_PROD__ML_B1A2B3C4D; to undo it."
            in message) and stopped.value.undo == [UNDO_PREDICTIONS]
    assert len([s for s in account.log if s.startswith("alter schema ANALYTICS.ML_PROD swap")]) == 1
    assert sorted(account.copies()) == ["ML_PROD__ML_B1A2B3C4D", "ML_PROD__ML_B1A2B3C4D_PREDICTIONS"]


def test_an_unknown_first_build_rename_says_how_to_undo_a_rename(key):
    """Review, finding 7: a rename that may have run is undone with a rename, not a swap."""
    account = ChecksFail(times=99)
    conn, plan = statements(account), plan_for()
    snowswap.prepare(conn, plan, lambda line: None)
    account.fail(r"rename to ANALYTICS\.ML_PROD_PREDICTIONS$", lost(), after=True)
    with pytest.raises(snowswap.SwapStopped) as stopped:
        snowswap.swap(conn, plan, lambda line: None, sleep=lambda seconds: None)
    assert ("Whether ML_PROD__ML_B1A2B3C4D_PREDICTIONS was renamed to ML_PROD_PREDICTIONS couldn't be checked. It was "
            "if ML_PROD_PREDICTIONS exists and ML_PROD__ML_B1A2B3C4D_PREDICTIONS doesn't; then run alter schema "
            "ANALYTICS.ML_PROD_PREDICTIONS rename to ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS; to undo it."
            ) in str(stopped.value)
    assert not any(" swap with " in s for s in account.log)


def test_a_lost_reply_on_a_rename_is_checked_too(key):
    account, lines = Account(), []
    conn, plan = statements(account), plan_for()
    snowswap.prepare(conn, plan, lines.append)
    account.fail(r"rename to ANALYTICS\.ML_PROD$", lost(), after=True)
    snowswap.swap(conn, plan, lines.append, sleep=lambda s: pytest.fail("no retry needed"))
    assert sorted(account.schemas) == ["ML_PROD", "ML_PROD_PREDICTIONS"]


UNDO_PREDICTIONS = "alter schema ANALYTICS.ML_PROD_PREDICTIONS swap with ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS;"


def swapping_steps(context):
    context.before_dbt(["build"])
    staged(context)
    return {}


def test_ctrl_c_during_the_swap_says_what_moved(tmp_path, key, monkeypatch):
    """A stop during a swap statement: the lines that say what moved go through the
    build's own output (ml run shows them too), the ending points at them, and the
    copies stay: the undo needs them."""
    account, lines = Account(), []
    live(account)
    project, target, env = sf_project(tmp_path, monkeypatch)
    fake_parse(monkeypatch, manifest())
    account.fail(r"alter schema ANALYTICS\.ML_PROD swap", KeyboardInterrupt())
    contexts, go = run_build(project, target, env, account, monkeypatch, swapping_steps, lines)
    with pytest.raises(KeyboardInterrupt) as stopped:
        go()
    assert stopped.value.ending == "The swap was stopped half-way; the lines above say what moved and how to undo it."
    assert "  The swap was stopped half-way (Ctrl+C)." in lines and f"    {UNDO_PREDICTIONS}" in lines
    assert sorted(account.copies()) == ["ML_PROD__ML_B1A2B3C4D", "ML_PROD__ML_B1A2B3C4D_PREDICTIONS"]
    assert not target.manifest.exists()


def test_ctrl_c_while_waiting_to_retry_keeps_what_the_undo_needs(tmp_path, key, monkeypatch):
    """Review, finding 1: the main schema's swap lost its connection (it certainly
    didn't run), and Ctrl+C came during the wait before the retry: the predictions had
    moved, so the copies stay, and the ending never says "Nothing was changed"."""
    account, lines = Account(), []
    live(account)
    project, target, env = sf_project(tmp_path, monkeypatch)
    fake_parse(monkeypatch, manifest())
    account.fail(r"alter schema ANALYTICS\.ML_PROD swap", lost())

    def interrupted(seconds):
        raise KeyboardInterrupt

    monkeypatch.setattr(snowswap.time, "sleep", interrupted)
    contexts, go = run_build(project, target, env, account, monkeypatch, swapping_steps, lines)
    with pytest.raises(KeyboardInterrupt) as stopped:
        go()
    assert "Nothing was changed" not in stopped.value.ending and f"    {UNDO_PREDICTIONS}" in lines
    assert "ML_PROD__ML_B1A2B3C4D_PREDICTIONS" in account.copies()  # the previous predictions: the undo's source
    assert not any(s.startswith("drop schema") for s in account.log)


def test_ctrl_c_while_keeping_the_previous_build_still_serves_the_new_one(tmp_path, key, monkeypatch):
    """Review, finding 1: the swap was whole when Ctrl+C came during step 6. The new
    build stays in place and its metrics are moved in; only the tidying stops."""
    account, lines = Account(), []
    live(account)
    project, target, env = sf_project(tmp_path, monkeypatch)
    fake_parse(monkeypatch, manifest())
    account.fail(r"drop schema if exists ANALYTICS\.ML_PROD_PREDICTIONS__ML_PREV", KeyboardInterrupt())
    contexts, go = run_build(project, target, env, account, monkeypatch, swapping_steps, lines)
    with pytest.raises(KeyboardInterrupt) as stopped:
        go()
    assert stopped.value.ending.startswith("The new build is in place; it was stopped while keeping the previous one")
    assert target.manifest.exists()  # the new metrics serve the new data
    assert account.schemas["ML_PROD"]["created_on"] > account.schemas["ML_PROD__ML_B1A2B3C4D"]["created_on"]
    assert any(line.startswith("  ! Stopped while keeping the previous build") for line in lines)
    assert not any("ML_PROD__ML_B1A2B3C4D" in s and s.startswith("drop") for s in account.log)


def test_a_failure_after_the_swap_says_the_data_moved(tmp_path, key, monkeypatch):
    """The data swapped in but the files couldn't move: the files go back (the swap of
    files says so) and the build says the new data is already in."""
    account = Account()
    live(account)
    project, target, env = sf_project(tmp_path, monkeypatch)
    fake_parse(monkeypatch, manifest())

    def steps(context):
        context.before_dbt(["build"])
        staged(context)
        return {}

    def full_disk(moves):
        raise ProjectError("The new build couldn't be put in place (No space left on device: build.json). "
                           "Everything was put back as it was.")

    monkeypatch.setattr("metric_layer.warehouse.swap", full_disk)
    contexts, go = run_build(project, target, env, account, monkeypatch, steps)
    with pytest.raises(ProjectError) as failed:
        go()
    assert str(failed.value).endswith(
        "The new build's data is already in ANALYTICS.ML_PROD (its schemas were swapped in), but its metrics weren't "
        "put in place, so ml dev serves the last build's metrics on it. Build again.")


def test_old_leftovers_go_and_recent_ones_stay(key):
    """A copy older than a day is a crashed build's: dropped. A newer one may be
    another machine's build, still running: kept (two machines, last swap wins)."""
    account = Account()
    live(account)
    account.add("ML_PROD__ML_B0000AAAA", age=timedelta(hours=25))
    account.add("ML_PROD__ML_B0000AAAA_PREDICTIONS", age=timedelta(hours=25))
    account.add("ML_PROD__ML_B0000BBBB", age=timedelta(hours=2))
    account.add("ML_PROD_EU__ML_B0000CCCC", age=timedelta(days=9))  # another environment's
    snowswap.prepare(statements(account), plan_for(), lambda line: None, now=account.clock)
    assert 'drop schema if exists ANALYTICS."ML_PROD__ML_B0000AAAA" cascade' in account.log  # as SHOW names it
    assert "ML_PROD__ML_B0000BBBB" in account.schemas and "ML_PROD_EU__ML_B0000CCCC" in account.schemas
    assert "ML_PROD__ML_B0000AAAA_PREDICTIONS" not in account.schemas


# ---- the preflight (D23.3 step 0) ------------------------------------------------------------


def test_the_preflight_names_each_fix(key):
    account = Account()
    live(account, kinds={"tasks": [{"name": "NIGHTLY"}], "pipes": [{"name": "LOADER"}],
                         "streams": [{"name": "CHANGES"}], "external tables": [{"name": "LAKE"}],
                         "hybrid tables": [{"name": "ORDERS"}],
                         "stages": [{"name": "FILES", "type": "INTERNAL"}, {"name": "S3", "type": "EXTERNAL"}]})
    account.schemas["ML_PROD"]["owner"] = "SYSADMIN"
    account.schemas["ML_PROD"]["grants"].append(("USAGE", "SHARE", "PARTNER_SHARE", False))
    account.database_grants = [("USAGE", "ML_BUILDER")]
    problems = snowswap.preflight(statements(account), settings(), None)
    assert problems[0] == (
        "ML_BUILDER doesn't own ANALYTICS.ML_PROD (SYSADMIN does), and Snowflake swaps only schemas the role owns. "
        "Run: grant ownership on schema ANALYTICS.ML_PROD to role ML_BUILDER copy current grants; or set atomic: false.")
    assert problems[1] == ("ML_BUILDER can't create schemas in ANALYTICS, and an all-or-nothing build copies each "
                           "schema there. Run: grant create schema on database ANALYTICS to role ML_BUILDER; or set "
                           "atomic: false.")
    for label in ("tasks (NIGHTLY)", "pipes (LOADER)", "streams (CHANGES)", "external tables (LAKE)",
                  "hybrid tables (ORDERS)", "named internal stages (FILES)"):
        assert any(f"ANALYTICS.ML_PROD holds {label}" in p for p in problems), label
    assert not any("(S3)" in p for p in problems)
    assert any("is granted to share PARTNER_SHARE (USAGE), and a swap replays only grants to roles" in p for p in problems)
    assert all(s.startswith("show ") for s in account.log)  # read-only


def test_inherited_ownership_and_create_schema_are_enough(key):
    account = Account()
    live(account)
    account.schemas["ML_PROD"]["owner"] = "ML_OWNERS"
    account.inherits = {"ML_BUILDER": ["ML_OWNERS"], "ML_OWNERS": ["DB_ADMIN"]}
    account.database_grants = [("OWNERSHIP", "DB_ADMIN")]
    assert snowswap.preflight(statements(account), settings(), None) == []
    assert 'show grants to role "ML_OWNERS"' in account.log


def test_grants_the_builder_may_not_see_are_left_to_snowflake(key):
    """SHOW GRANTS on a role or a database may need more than the builder has: the
    preflight then checks what it can (direct ownership) and leaves the rest to the
    statements themselves, instead of refusing every build."""
    account = Account()
    live(account)
    account.fail(r"^show grants to role", forbidden("SQL access control error: Insufficient privileges to operate on "
                                                     "role"), times=9)
    account.fail(r"^show grants on database", forbidden(), times=9)
    account.fail(r"^show grants on schema", forbidden("SQL access control error: Insufficient privileges"), times=9)
    assert snowswap.preflight(statements(account), settings(), None) == []
    account.schemas["ML_PROD"]["owner"] = "SYSADMIN"
    assert snowswap.preflight(statements(account), settings(), None)[0].startswith(
        "ML_BUILDER doesn't own ANALYTICS.ML_PROD (SYSADMIN does)")


def test_the_preflight_reads_dbts_manifest(key):
    """Everything builds under ML_PROD; views read no other schema of the build (and
    no source in one); dynamic tables read none; snapshots and sources aren't named
    after the build's own schema; the project has no ref macro of its own."""
    account = Account()
    schema = "ML_PROD__ML_B1A2B3C4D"
    parsed = manifest(views=[("v_orders", "model.pipeline.fct_x", "view"),
                             ("v_same", "model.pipeline.fct_marketing", "view"),
                             ("v_pred", "source.pipeline.predictions.predicted_gross_adds", "view"),
                             ("dt_live", "model.pipeline.fct_marketing", "dynamic_table")],
                      extra_nodes={
                          "model.pipeline.fct_x": {"resource_type": "model", "name": "fct_x", "database": "ANALYTICS",
                                                   "schema": f"{schema}_PREDICTIONS", "config": {"materialized": "table"}},
                          "model.pipeline.elsewhere": {"resource_type": "model", "name": "elsewhere", "database": "OTHER_DB",
                                                       "schema": schema, "original_file_path": "models/elsewhere.sql",
                                                       "config": {"materialized": "table"}},
                          "model.pipeline.raw_writer": {"resource_type": "model", "name": "raw_writer", "database": "ANALYTICS",
                                                        "schema": f"{schema}_RAW_RATES", "original_file_path": "models/rw.sql",
                                                        "config": {"materialized": "table"}},
                          "snapshot.pipeline.brands_snapshot": {"resource_type": "snapshot", "name": "brands_snapshot",
                                                                "database": "ANALYTICS", "schema": f"{schema}_snapshots",
                                                                "original_file_path": "snapshots/brands.yml"}},
                      sources={"source.pipeline.exchange_rates.rates": {
                          "resource_type": "source", "source_name": "exchange_rates", "name": "rates",
                          "database": "ANALYTICS", "schema": f"{schema}_raw_exchange_rates",
                          "original_file_path": "models/ingestion/_sources.yml"}})
    parsed["macros"] = {"macro.pipeline.ref": {"name": "ref", "package_name": "pipeline",
                                              "original_file_path": "macros/my_ref.sql"},
                        "macro.pipeline.ref_ml": {"name": "ref", "package_name": "pipeline",
                                                 "original_file_path": "macros/ml/ml_ref.sql"}}
    problems = snowswap.preflight(statements(account), settings(), parsed)
    assert ("pipeline/models/v_orders.sql is a view that reads ML_PROD_PREDICTIONS, another schema of this build. "
            "After the swap it would read the old data. Make it a table: {{ config(materialized='table') }}.") in problems
    assert not any("v_same" in p for p in problems)  # the same schema: ml's ref override handles it
    assert any(p.startswith("pipeline/models/v_pred.sql is a view that reads the source predictions.predicted_gross_adds "
                            "in ML_PROD_PREDICTIONS, a schema of this build.") for p in problems)
    assert any(p.startswith("pipeline/models/dt_live.sql is a dynamic table that reads ML_PROD, a schema of this build.")
               for p in problems)
    assert any(p.startswith("pipeline/models/elsewhere.sql builds elsewhere into OTHER_DB.ML_PROD, outside the schemas")
               for p in problems)
    assert any(p.startswith("pipeline/models/rw.sql builds raw_writer into ANALYTICS.ML_PROD_RAW_RATES") for p in problems)
    assert any(p.startswith("pipeline/snapshots/brands.yml stores brands_snapshot in ML_PROD__ML_B1A2B3C4D_SNAPSHOTS")
               for p in problems)
    assert any(p.startswith("pipeline/models/ingestion/_sources.yml: source exchange_rates reads "
                            "ML_PROD_RAW_EXCHANGE_RATES through ML_PROD__ML_B1A2B3C4D_RAW_EXCHANGE_RATES") for p in problems)
    assert ("pipeline/macros/my_ref.sql defines a ref macro, and all-or-nothing builds need that name for theirs "
            "(D23). Rename yours, or set atomic: false.") in problems
    assert not any("ml_ref.sql" in p for p in problems)


def test_a_view_over_an_ephemeral_model_is_checked_through_it(key):
    """dbt inlines an ephemeral model's SQL, full names and all, so a view that reads
    the build's schemas through one would read the old data after the swap."""
    parsed = manifest(views=[("v_eph", "model.pipeline.eph", "view")], extra_nodes={
        "model.pipeline.eph": {"resource_type": "model", "name": "eph", "database": "ANALYTICS",
                               "schema": "ML_PROD__ML_B1A2B3C4D", "config": {"materialized": "ephemeral"},
                               "depends_on": {"nodes": ["model.pipeline.fct_marketing"]}}})
    problems = snowswap.manifest_problems(schema_names(settings()), parsed, ["ML_PROD_PREDICTIONS", "ML_PROD"])
    assert problems == ["pipeline/models/v_eph.sql is a view that reads ML_PROD (through the ephemeral model eph), a "
                        "schema of this build. After the swap it would read the old data. Make it a table: "
                        "{{ config(materialized='table') }}."]


@pytest.mark.parametrize("schema", ["ML_PROD_STAGING", "ML_PROD"])
def test_a_model_that_keeps_its_own_schema_name_is_refused(schema, key):
    """Review, finding 3: a model whose schema doesn't come from the copy's name
    (a generate_schema_name that names it in full) would be written in place, and the
    swap would put the old copy back over it."""
    parsed = manifest(extra_nodes={"model.pipeline.stg": {
        "resource_type": "model", "name": "stg", "database": "ANALYTICS", "schema": schema,
        "original_file_path": "models/stg.sql", "config": {"materialized": "table"}}})
    names = schema_names(settings())
    problems = snowswap.manifest_problems(names, parsed, ["ML_PROD_PREDICTIONS", "ML_PROD"], build_id="1A2B3C4D")
    assert problems == [f"pipeline/models/stg.sql builds stg into {schema} by that schema's own name, so dbt would "
                        "write it in place, before the swap. Let dbt name its schema after target.schema (dbt's "
                        "default generate_schema_name does), or set atomic: false."]
    assert [f for f, _ in snowswap.plan(settings(), "1A2B3C4D", parsed).schemas] == ["ML_PROD_PREDICTIONS", "ML_PROD"]
    other_build = manifest("ML_PROD__ML_BFFFFFFFF")  # parsed for another build's copy
    assert "by that schema's own name" in snowswap.manifest_problems(names, other_build, ["ML_PROD"],
                                                                      build_id="1A2B3C4D")[0]


def test_a_project_that_quotes_schema_names_is_refused(key):
    parsed = manifest(extra_nodes={"model.pipeline.q": {
        "resource_type": "model", "name": "q", "database": "ANALYTICS", "schema": "ML_PROD__ML_B1A2B3C4D_marts",
        "original_file_path": "models/q.sql", "config": {"materialized": "table"},
        "relation_name": '"ANALYTICS"."ML_PROD__ML_B1A2B3C4D_marts"."q"'}})
    problems = snowswap.manifest_problems(schema_names(settings()), parsed,
                                          ["ML_PROD_PREDICTIONS", "ML_PROD_MARTS", "ML_PROD"])
    assert problems == ['pipeline/models/q.sql quotes its schema ("ML_PROD__ML_B1A2B3C4D_marts"), and an all-or-nothing '
                        "build names schemas in upper case without quotes. Remove quoting: schema: true from "
                        "dbt_project.yml, or set atomic: false."]


def test_views_ml_writes_are_fixed_in_dbt_project(key):
    parsed = manifest(views=[("fct_predicted_gross_adds", "source.pipeline.predictions.predicted_gross_adds", "view")])
    parsed["nodes"]["model.pipeline.fct_predicted_gross_adds"]["original_file_path"] = \
        "models/predictions/fct_predicted_gross_adds.sql"
    problems = snowswap.manifest_problems(schema_names(settings()), parsed, ["ML_PROD_PREDICTIONS", "ML_PROD"])
    assert problems == ["pipeline/models/predictions/fct_predicted_gross_adds.sql is a view that reads the source "
                        "predictions.predicted_gross_adds in ML_PROD_PREDICTIONS, a schema of this build. After the swap "
                        "it would read the old data. Make ml's prediction models tables: under models: pipeline: in "
                        "dbt_project.yml, add predictions: {+materialized: table}."]


def test_a_project_ref_macro_stops_the_build_before_dbt(tmp_path, key, monkeypatch):
    account = Account()
    project, target, env = sf_project(tmp_path, monkeypatch)
    (project.pipeline / "macros").mkdir(parents=True)
    (project.pipeline / "macros" / "renames.sql").write_text("{% macro ref(name) %}{{ return(builtins.ref(name)) }}"
                                                             "{% endmacro %}\n", encoding="utf-8")
    fake_parse(monkeypatch, manifest())

    def steps(context):
        context.before_dbt(["build"])
        return {}

    contexts, go = run_build(project, target, env, account, monkeypatch, steps)
    with pytest.raises(ProjectError) as failed:
        go()
    assert str(failed.value).startswith(
        "An all-or-nothing build of ANALYTICS.ML_PROD can't start: pipeline/macros/renames.sql defines a ref macro")
    assert account.log == [] and not (project.pipeline / "macros" / "ml" / "ml_ref.sql").exists()


def test_a_clone_that_skipped_an_object_stops_the_build(key):
    account = Account()
    live(account)
    account.schemas["ML_PROD"]["objects"].add("LEGACY_COSTS")
    account.unreadable = {"LEGACY_COSTS"}
    with pytest.raises(ProjectError) as failed:
        snowswap.prepare(statements(account), plan_for(), lambda line: None, role="ML_BUILDER")
    assert str(failed.value) == ("The clone of ML_PROD skipped LEGACY_COSTS, which ML_BUILDER can't read; swapping would "
                                 "hide it. Grant ML_BUILDER select on it, or move it to another schema.")
    assert account.copies() == []  # the copies made so far went


class LosesShowSchemas(Account):
    """The n-th SHOW SCHEMAS loses its connection (the preflight's is the first, the
    copies' the second)."""

    def __init__(self, *args, nth: int, **kwargs):
        super().__init__(*args, **kwargs)
        self.nth, self.seen = nth, 0

    def run(self, sql):
        if sql.startswith("show schemas"):
            self.seen += 1
            if self.seen == self.nth:
                self.log.append(sql)
                raise lost()
        return super().run(sql)


def test_a_lost_connection_while_copying_is_said_plainly(tmp_path, key, monkeypatch):
    """Review, finding 6: the copies' first statement losing its connection ends the
    build with a sentence, and nothing changed, not a traceback."""
    account = LosesShowSchemas(nth=2)
    live(account)
    project, target, env = sf_project(tmp_path, monkeypatch)
    fake_parse(monkeypatch, manifest())

    def steps(context):
        context.before_dbt(["build"])
        return {}

    contexts, go = run_build(project, target, env, account, monkeypatch, steps)
    with pytest.raises(ProjectError) as failed:
        go()
    assert str(failed.value).startswith("The connection to Snowflake was lost while copying the build's schemas")
    assert str(failed.value).endswith("Nothing was changed: ANALYTICS.ML_PROD still serves the build from 18 Dec, 11:40.")
    assert not any(s.startswith("create") for s in account.log)


def test_privileges_with_dots_are_replayed(key):
    """Review, finding 8: schema privileges like CREATE SNOWFLAKE.ML.FORECAST."""
    account = Account()
    account.add("ML_PROD", grants=[("CREATE SNOWFLAKE.ML.FORECAST", "ROLE", "ML_ANALYST", False)])
    account.add("ML_PROD__ML_BFFFFFFFF")
    assert snowswap.replay_grants(statements(account), "ANALYTICS", "ML_PROD", "ML_PROD__ML_BFFFFFFFF") == [
        'grant CREATE SNOWFLAKE.ML.FORECAST on schema ANALYTICS.ML_PROD__ML_BFFFFFFFF to role "ML_ANALYST"']


def test_a_hand_made_plan_is_checked_before_any_sql(key):
    """Review, finding 9: SwapPlan is public; its names are checked like plan()'s."""
    account = Account()
    for bad in (snowswap.SwapPlan("ANALYTICS", (("ML_PROD x", "ML_PROD__ML_B1A2B3C4D"),), True),
                snowswap.SwapPlan("ANALYTICS", (("ML_PROD", "ML_PROD__ML_B1A2B3C4D'; drop"),), True),
                snowswap.SwapPlan("ANALYTICS", (("ml_prod", "ML_PROD__ML_B1A2B3C4D"),), True)):
        for call in (lambda: snowswap.prepare(statements(account), bad, print),
                     lambda: snowswap.swap(statements(account), bad, print), lambda: snowswap.discard(statements(account), bad)):
            with pytest.raises(ProjectError):
                call()
    assert account.log == []


def test_schemas_dbt_made_with_quotes_are_dropped_as_named(key):
    """Review, finding 9: names from SHOW keep their case: dbt's test-failure schema made
    with quotes under the copy's name is dropped by that exact name."""
    account = Account()
    account.add("ML_PROD__ML_B1A2B3C4D", age=timedelta(0))
    account.add("ML_PROD__ML_B1A2B3C4D_dbt_test__audit", age=timedelta(0))
    assert snowswap.discard_build(statements(account), "ANALYTICS", "ML_PROD", "1A2B3C4D") == [
        "ML_PROD__ML_B1A2B3C4D", "ML_PROD__ML_B1A2B3C4D_dbt_test__audit"]
    assert account.schemas == {}
    assert 'drop schema if exists ANALYTICS."ML_PROD__ML_B1A2B3C4D_dbt_test__audit" cascade' in account.log


def test_the_override_must_be_loaded_and_views_must_not_name_the_copies(tmp_path, key, monkeypatch):
    """Review, finding 10: dbt must have loaded ml_ref.sql (a macro path dbt doesn't
    read would leave views naming the copies), and before the swap no view's
    compiled SQL may name a copy ({{ target.schema }} in raw SQL)."""
    account = Account()
    live(account)
    project, target, env = sf_project(tmp_path, monkeypatch)
    unloaded = manifest()
    unloaded["macros"] = {}
    fake_parse(monkeypatch, unloaded)
    contexts, go = run_build(project, target, env, account, monkeypatch, swapping_steps)
    with pytest.raises(ProjectError) as failed:
        go()
    assert "dbt didn't load ml's ref override (ml/ml_ref.sql in the first of macro-paths in" in str(failed.value)
    assert not any(s.startswith("create") for s in account.log)

    fake_parse(monkeypatch, manifest())

    def steps(context):
        context.before_dbt(["build"])
        staged(context)
        built = manifest(views=[("v_raw", "model.pipeline.fct_marketing", "view")])
        built["nodes"]["model.pipeline.v_raw"]["compiled_code"] = "select * from ANALYTICS.ml_prod__ml_b1a2b3c4d.FCT"
        context.dbt_manifest.write_text(json.dumps(built), encoding="utf-8")
        return {}

    contexts, go = run_build(project, target, env, account, monkeypatch, steps)
    with pytest.raises(ProjectError) as failed:
        go()
    assert str(failed.value).startswith(
        "An all-or-nothing build of ANALYTICS.ML_PROD can't be swapped in: pipeline/models/v_raw.sql is a view whose "
        "SQL names ML_PROD__ML_B1A2B3C4D, this build's copy, so it would break after the swap.")
    assert account.copies() == [] and str(failed.value).endswith("still serves the build from 18 Dec, 11:40.")
    assert not any(s.startswith("alter schema") for s in account.log)


def test_commands_that_run_dbt_in_place_ask_for_no_copies(tmp_path, key, monkeypatch):
    """Review, finding 12: ml test and ml dbt (D29) get their context from begin_build
    with atomic=False: no copies, no swap, dbt writes the schema itself."""
    from metric_layer import warehouse

    project, target, env = sf_project(tmp_path, monkeypatch)
    monkeypatch.setattr(warehouse, "require_snowflake", lambda build=False: None)
    context = warehouse.begin_build(project, target, today=TODAY, timezone="UTC", atomic=False)
    assert isinstance(context, SnowflakeBuild) and not context.atomic and context.vars == {}
    assert dbt.dbt_env(context, base={})["SNOWFLAKE_SCHEMA"] == "ML_PROD"
    assert warehouse.begin_build(project, target, today=TODAY, timezone="UTC").atomic  # the target's setting


def test_names_are_checked_before_any_sql(key):
    account = Account()
    for bad in ({"SNOWFLAKE_ROLE": "ml-builder"}, {"SNOWFLAKE_DATABASE": 'ANALYTICS"; drop'}):
        with pytest.raises(ProjectError, match="ml can use"):
            snowswap.preflight(statements(account), settings(**bad), None)
    with pytest.raises(ProjectError, match="isn't a build id"):
        snowswap.plan(settings(), "1A2B';--", manifest())
    with pytest.raises(ProjectError, match="ml can use"):
        snowswap.swap_raw(statements(account), settings(), "rates; drop", lambda c: None, lambda c: [], print)
    assert account.log == []
    account.add("ML_PROD", grants=[("USAGE", "ROLE", 'evil" to role X', False)])
    account.add("ML_PROD__ML_BFFFFFFFF")
    with pytest.raises(ProjectError, match="isn't a role name ml can use"):
        snowswap.replay_grants(statements(account), "ANALYTICS", "ML_PROD", "ML_PROD__ML_BFFFFFFFF")
    assert not any(s.startswith("grant") for s in account.log)


# ---- the served metrics (step 7) -----------------------------------------------------------------


def test_the_served_manifests_name_the_final_schemas():
    plan = plan_for()
    semantic = {
        "semantic_models": [
            {"node_relation": {"alias": "fct", "schema_name": "ML_PROD__ML_B1A2B3C4D", "database": "ANALYTICS",
                               "relation_name": "ANALYTICS.ML_PROD__ML_B1A2B3C4D.fct"}},
            {"node_relation": {"alias": "p", "schema_name": "ml_prod__ml_b1a2b3c4d_predictions", "database": "ANALYTICS",
                               "relation_name": '"ANALYTICS"."ml_prod__ml_b1a2b3c4d_predictions"."p"'}},
            {"node_relation": {"alias": "raw", "schema_name": "ML_PROD_RAW_X", "database": "ANALYTICS",
                               "relation_name": "ANALYTICS.ML_PROD_RAW_X.raw"}}],
        "project_configuration": {"time_spine_table_configurations": [
            {"location": "ANALYTICS.ML_PROD__ML_B1A2B3C4D.metricflow_time_spine", "grain": "day"}]},
        "saved_queries": [{"exports": [{"config": {"schema_name": "ML_PROD__ML_B1A2B3C4D", "alias": "k"}}]}],
    }
    before = json.dumps(semantic)
    served = snowswap.rewrite_manifest(semantic, plan)
    assert json.dumps(semantic) == before  # a copy: the input is left alone
    relations = [m["node_relation"] for m in served["semantic_models"]]
    assert relations[0] == {"alias": "fct", "schema_name": "ML_PROD", "database": "ANALYTICS",
                            "relation_name": "ANALYTICS.ML_PROD.fct"}
    assert relations[1]["schema_name"] == "ML_PROD_PREDICTIONS"
    assert relations[1]["relation_name"] == '"ANALYTICS"."ML_PROD_PREDICTIONS"."p"'
    assert relations[2] == semantic["semantic_models"][2]["node_relation"]  # outside the build: untouched
    assert served["project_configuration"]["time_spine_table_configurations"][0]["location"] == \
        "ANALYTICS.ML_PROD.metricflow_time_spine"
    assert served["saved_queries"][0]["exports"][0]["config"]["schema_name"] == "ML_PROD"
    dbt_manifest = manifest()
    rewritten = snowswap.rewrite_manifest(dbt_manifest, plan)  # dbt's own, for --state and --defer (D27.6)
    node = rewritten["nodes"]["model.pipeline.fct_marketing"]
    assert (node["schema"], node["relation_name"]) == ("ML_PROD", "ANALYTICS.ML_PROD.fct_marketing")
    assert rewritten["sources"]["source.pipeline.predictions.predicted_gross_adds"]["schema"] == "ML_PROD_PREDICTIONS"


# ---- the ref override (step 3, V34) ----------------------------------------------------------------


def test_the_ref_override_compiles_with_duckdb(tmp_path):
    """V34, offline with the DuckDB adapter: in an atomic build a view's reference to
    a model in its own schema has no database and schema, a table's keeps them, and a
    view over another schema of the build is refused; without ml_atomic nothing changes."""
    root = tmp_path / "pipeline"
    (root / "models" / "marts").mkdir(parents=True)
    (root / "dbt_project.yml").write_text("name: p\nversion: '1.0.0'\nprofile: p\nmodels:\n  p:\n    +materialized: table\n",
                                          encoding="utf-8")
    (root / "profiles.yml").write_text(f"p:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n"
                                       f"      path: '{(tmp_path / 'dev.duckdb').as_posix()}'\n      threads: 1\n",
                                       encoding="utf-8")
    (root / "models" / "base.sql").write_text("select 1 as id\n", encoding="utf-8")
    (root / "models" / "v_same.sql").write_text("{{ config(materialized='view') }}\nselect * from {{ ref('base') }}\n",
                                               encoding="utf-8")
    (root / "models" / "t_ref.sql").write_text("select * from {{ ref('base') }}\n", encoding="utf-8")
    (root / "models" / "marts" / "v_other.sql").write_text(
        "{{ config(materialized='view', schema='x') }}\nselect * from {{ ref('base') }}\n", encoding="utf-8")
    project = SimpleNamespace(root=tmp_path, pipeline=root)
    path = snowswap.write_ref_macro(project)
    assert path == root / "macros" / "ml" / "ml_ref.sql"
    executable = str(dbt.dbt_executable())

    def compile_(*args):
        return subprocess.run([executable, "compile", "--profiles-dir", str(root), "--no-use-colors", *args],
                              cwd=root, capture_output=True, text=True, encoding="utf-8")

    atomic = ["--vars", '{"ml_atomic": true, "ml_schema": "MAIN"}']
    done = compile_(*atomic, "--exclude", "v_other")
    assert done.returncode == 0, done.stdout + done.stderr
    compiled = root / "target" / "compiled" / "p" / "models"
    assert (compiled / "v_same.sql").read_text(encoding="utf-8").strip().endswith('from "base"')
    assert '"main"."base"' in (compiled / "t_ref.sql").read_text(encoding="utf-8")
    done = compile_(*atomic, "--select", "v_other")
    assert done.returncode != 0
    assert ("pipeline/models/marts/v_other.sql is a view that reads MAIN, another schema of this build. After the swap "
            "it would read the old data. Make it a table: {{ config(materialized='table') }}.") in done.stdout + done.stderr
    done = compile_("--select", "v_same", "v_other")  # no ml_atomic: dbt's ref, unchanged
    assert done.returncode == 0, done.stdout + done.stderr
    assert '"main"."base"' in (compiled / "v_same.sql").read_text(encoding="utf-8")
    snowswap.remove_ref_macro(project)
    assert not path.exists()


def test_the_ref_override_compiles_with_dbt_snowflake(tmp_path_factory, key):
    """V34 on the Snowflake adapter too (the review's check), offline: dbt compile in
    the guarded process with no cache and no introspection, every connection blocked.
    A view over a model or a seed in its own schema names it alone; a table keeps the
    copy's full name; a view in a custom schema over the main one is refused."""
    from metric_layer.scaffold import create_project

    root = create_project(tmp_path_factory.mktemp("v34") / "demo", zone="UTC")
    models = root / "pipeline" / "models"
    (models / "v_same.sql").write_text("{{ config(materialized='view') }}\nselect * from {{ ref('fct_marketing') }}\n",
                                       encoding="utf-8")
    (models / "t_ref.sql").write_text("select * from {{ ref('fct_marketing') }}\n", encoding="utf-8")
    (models / "v_seed.sql").write_text("{{ config(materialized='view') }}\nselect * from {{ ref('sample_brands') }}\n",
                                       encoding="utf-8")
    (models / "marts").mkdir()
    (models / "marts" / "v_other.sql").write_text(
        "{{ config(materialized='view', schema='marts') }}\nselect * from {{ ref('fct_marketing') }}\n", encoding="utf-8")
    project = load_project(root)
    env = {**BASE, **method_env("key_pair", key)}
    target = project.target("snowflake", env=env)
    sf = SnowflakeSettings.from_env(env, base=target.settings)
    prepare_like_ml_build(project, target, sf, env, atomic=True)
    context = SnowflakeBuild(project, target, today=TODAY, timezone="UTC", settings=sf)
    context.build_id = "1A2B3C4D"
    snowswap.write_ref_macro(project)
    guard = tmp_path_factory.mktemp("guard") / "dbt_guarded.py"
    guard.write_text(GUARD, encoding="utf-8")
    child = dbt.dbt_env(context, base={**env, **WINDOWS_BASICS, "PATH": "/usr/bin:/bin", "HOME": str(root),
                                       "HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"})
    args = dbt.dbt_args(context)

    def compile_(*select):
        return subprocess.run([sys.executable, "-I", str(guard), "compile", "--no-populate-cache", "--no-introspect",
                               "--select", *select, *args], env=child, capture_output=True, text=True,
                              encoding="utf-8", cwd=root / "pipeline")

    done = compile_("v_same", "t_ref", "v_seed")
    assert "== success=True connect_attempts=0" in done.stdout, done.stdout + done.stderr
    compiled = project.dbt_target / "compiled" / "pipeline" / "models"
    assert (compiled / "v_same.sql").read_text(encoding="utf-8").strip().endswith("from fct_marketing")
    assert (compiled / "v_seed.sql").read_text(encoding="utf-8").strip().endswith("from sample_brands")
    assert "ANALYTICS.ML_DEV__ML_B1A2B3C4D.fct_marketing" in (compiled / "t_ref.sql").read_text(encoding="utf-8")
    done = compile_("v_other")
    assert "connect_attempts=0" in done.stdout
    assert ("pipeline/models/marts/v_other.sql is a view that reads ML_DEV, another schema of this build. After the swap "
            "it would read the old data.") in done.stdout + done.stderr


def test_the_ref_override_never_replaces_a_file_ml_didnt_write(tmp_path):
    project = SimpleNamespace(root=tmp_path, pipeline=tmp_path / "pipeline")
    mine = tmp_path / "pipeline" / "macros" / "ml" / "ml_ref.sql"
    mine.parent.mkdir(parents=True)
    mine.write_text("-- my own\n", encoding="utf-8")
    with pytest.raises(ProjectError, match="pipeline/macros/ml/ml_ref.sql wasn't written by ml build"):
        snowswap.write_ref_macro(project)
    snowswap.remove_ref_macro(project)
    assert mine.read_text(encoding="utf-8") == "-- my own\n"


# ---- the template, parsed by dbt for an atomic build -----------------------------------------------


def test_an_atomic_parse_of_the_template_plans_its_schemas(tmp_path_factory, key):
    """dbt parses the template in a guarded process with the copy's schema and
    ml_atomic, as an atomic build's first step does; the plan comes from its
    manifest, and the rewritten metrics compile for the final schemas."""
    from metric_layer.dialects import renderer  # noqa: F401 - the Snowflake renderer is importable
    from metric_layer.engine import Engine
    from metric_layer.scaffold import create_project

    root = create_project(tmp_path_factory.mktemp("swap") / "demo", zone="America/Los_Angeles")
    project = load_project(root)
    env = {**BASE, **method_env("key_pair", key)}
    target = project.target("snowflake", env=env)
    sf = SnowflakeSettings.from_env(env, base=target.settings)
    prepare_like_ml_build(project, target, sf, env, atomic=True)
    context = SnowflakeBuild(project, target, today=TODAY, timezone="America/Los_Angeles", settings=sf)
    context.build_id = "1A2B3C4D"
    snowswap.write_ref_macro(project)
    guard = tmp_path_factory.mktemp("guard") / "dbt_guarded.py"
    guard.write_text(GUARD, encoding="utf-8")
    child = dbt.dbt_env(context, base={**env, **WINDOWS_BASICS, "PATH": "/usr/bin:/bin", "HOME": str(root),
                                       "HTTPS_PROXY": "http://127.0.0.1:9", "HTTP_PROXY": "http://127.0.0.1:9"})
    assert child["SNOWFLAKE_SCHEMA"] == "ML_DEV__ML_B1A2B3C4D"
    args = dbt.dbt_args(context)
    assert json.loads(args[args.index("--vars") + 1]) == {"ml_atomic": True, "ml_schema": "ML_DEV", "ml_today": "2026-12-18"}
    done = subprocess.run([sys.executable, "-I", str(guard), "parse", "--no-partial-parse", *args],
                          env=child, capture_output=True, text=True, encoding="utf-8", cwd=root / "pipeline")
    assert "== success=True connect_attempts=0" in done.stdout, done.stdout + done.stderr
    parsed = json.loads((project.dbt_target / "manifest.json").read_text(encoding="utf-8"))
    plan = snowswap.plan(sf, context.build_id, parsed)
    assert plan.schemas == (("ML_DEV_PREDICTIONS", "ML_DEV__ML_B1A2B3C4D_PREDICTIONS"),
                            ("ML_DEV", "ML_DEV__ML_B1A2B3C4D"))
    sources = (project.pipeline / "models" / "ingestion" / "_sources.yml").read_text(encoding="utf-8")
    problems = snowswap.manifest_problems(schema_names(sf), parsed, [f for f, _ in plan.schemas])
    if "{{ target.schema }}" in sources:  # P3's naming, until PP-ingest names raw schemas in full
        assert len(problems) == 1 and "source exchange_rates reads ML_DEV_RAW_EXCHANGE_RATES" in problems[0]
    else:
        assert problems == []
    semantic = json.loads((project.dbt_target / "semantic_manifest.json").read_text(encoding="utf-8"))
    served = tmp_path_factory.mktemp("served") / "semantic_manifest.json"
    served.write_text(json.dumps(snowswap.rewrite_manifest(semantic, plan)), encoding="utf-8")
    text = served.read_text(encoding="utf-8")
    assert "ML_DEV__ML_B1A2B3C4D" not in text.upper()
    engine = Engine(served, CompileOnly("snowflake"))
    sql = engine.compile(["gross_adds"], ["metric_time__day"], start=date(2026, 12, 1), end=date(2026, 12, 7))
    assert "ANALYTICS.ML_DEV.fct_marketing" in sql or 'ANALYTICS.ML_DEV."fct_marketing"' in sql, sql


# ---- an all-or-nothing ingest (D22.7) ----------------------------------------------------------------


def test_an_ingest_loads_and_checks_a_copy_then_swaps_it_in(key):
    account, lines, loaded = Account(), [], []
    account.add("ML_PROD_RAW_RATES", objects={"RATES", "_DLT_PIPELINE_STATE"}, grants=reader_grants()[:1])
    account.add("ML_PROD_RAW_RATES__ML_I0000AAAA", age=timedelta(days=3))  # a crashed ingest's

    def load(dataset):
        loaded.append(dataset)
        account.schemas[dataset]["objects"].add("NEW_ROWS")
        account.add(f"{dataset}_STAGING", age=timedelta(0))  # dlt's staging dataset

    snowswap.swap_raw(statements(account), settings(), "rates", load, lambda dataset: [], lines.append,
                      copy_id="1A2B3C4D")
    assert loaded == ["ML_PROD_RAW_RATES__ML_I1A2B3C4D"]  # dlt loads the copy; its state travels inside it
    assert account.schemas["ML_PROD_RAW_RATES"]["objects"] == {"RATES", "_DLT_PIPELINE_STATE", "NEW_ROWS"}
    assert sorted(account.schemas) == ["ML_PROD_RAW_RATES"]  # the old one, dlt's staging and the leftover went
    assert ('grant USAGE on schema ANALYTICS.ML_PROD_RAW_RATES__ML_I1A2B3C4D to role "ML_READER"') in account.log
    assert re.fullmatch(r"  · swapped in ML_PROD_RAW_RATES · \d+\.\d s", lines[0])
    first, lines = Account(), []  # a first load: an empty copy, renamed in
    snowswap.swap_raw(statements(first), settings(), "rates", lambda d: None, lambda d: [], lines.append,
                      copy_id="1A2B3C4D")
    assert sorted(first.schemas) == ["ML_PROD_RAW_RATES"] and "put in place" in lines[0]


@pytest.mark.parametrize("failure", ["load", "checks", "owner"])
def test_a_failed_ingest_changes_nothing(failure, key):
    account = Account()
    account.add("ML_PROD_RAW_RATES", objects={"RATES"})
    if failure == "owner":
        account.schemas["ML_PROD_RAW_RATES"]["owner"] = "LOADER"

    def load(dataset):
        account.add(f"{dataset}_STAGING", age=timedelta(0))
        if failure == "load":
            raise ProjectError("exchange_rates: the API answered 503")

    def checks(dataset):
        return ["rates.rate has 2 rows below 0 (range, ingestion/exchange_rates.yml, line 14)"] if failure == "checks" else []

    with pytest.raises(ProjectError) as failed:
        snowswap.swap_raw(statements(account), settings(), "rates", load, checks, lambda line: None, copy_id="1A2B3C4D")
    assert sorted(account.schemas) == ["ML_PROD_RAW_RATES"] and account.schemas["ML_PROD_RAW_RATES"]["objects"] == {"RATES"}
    if failure == "checks":
        assert isinstance(failed.value, snowswap.ChecksFailed) and failed.value.problems[0].startswith("rates.rate")
    if failure == "owner":
        assert str(failed.value).startswith("ML_BUILDER doesn't own ANALYTICS.ML_PROD_RAW_RATES (LOADER does)")
        assert not any(s.startswith("create") for s in account.log)


def test_an_ingest_swap_that_keeps_failing_changes_nothing(key):
    """Four tries, each checked first (the swap never ran), then the plain error."""
    account = Account()
    account.add("ML_PROD_RAW_RATES", objects={"RATES"})
    account.fail(r"alter schema", lost(), times=9)
    with pytest.raises(ProjectError) as failed:
        snowswap.swap_raw(statements(account), settings(), "rates", lambda d: None, lambda d: [], lambda line: None,
                          copy_id="1A2B3C4D", sleep=lambda s: None)
    assert str(failed.value).startswith("The connection to Snowflake was lost while swapping ML_PROD_RAW_RATES in")
    assert "Nothing was changed." in str(failed.value)
    assert len([s for s in account.log if s.startswith("alter schema")]) == 4
    assert sorted(account.schemas) == ["ML_PROD_RAW_RATES"] and account.schemas["ML_PROD_RAW_RATES"]["objects"] == {"RATES"}


def test_an_unconfirmed_ingest_swap_says_so(key):
    """Review, finding 11: the swap ran, its reply and every check were lost: the copy
    goes (it holds the old rows or the new ones, either way not needed) and the
    message says the rows may or may not be in."""
    account = ChecksFail(times=99)
    account.add("ML_PROD_RAW_RATES", objects={"RATES"})
    account.fail(r"alter schema", lost(), after=True)
    with pytest.raises(ProjectError) as failed:
        snowswap.swap_raw(statements(account), settings(), "rates", lambda d: None, lambda d: [], lambda line: None,
                          copy_id="1A2B3C4D", sleep=lambda s: None)
    assert str(failed.value).startswith("ANALYTICS.ML_PROD_RAW_RATES may or may not have the new rows: the swap couldn't "
                                        "be confirmed (The swap stopped before it could tell what moved")
    assert len([s for s in account.log if s.startswith("alter schema")]) == 1


# ---- the cloud's recording fake (conftest's FakeSnowflake) -------------------------------------------


def test_the_cloud_can_record_a_half_way_swap(fake_snowflake):
    """C2's banner (D23.5) needs SwapStopped's `undo` and `moved`: the conftest's
    recording connection, with scripted SHOW answers, gets the same."""
    then = datetime(2026, 12, 18, 12, 0, tzinfo=timezone.utc)
    columns = ["created_on", "name", "owner"]
    fake_snowflake.script(r"^show schemas", [(then - timedelta(days=1), "ML_PROD", "ML_BUILDER"),
                                             (then - timedelta(days=1), "ML_PROD_PREDICTIONS", "ML_BUILDER"),
                                             (then, "ML_PROD__ML_B1A2B3C4D", "ML_BUILDER"),
                                             (then, "ML_PROD__ML_B1A2B3C4D_PREDICTIONS", "ML_BUILDER")], columns)
    fake_snowflake.fail(pattern=r"^alter schema ANALYTICS\.ML_PROD swap", error=refused("Schema is locked"))
    conn = SnowflakeWarehouse(settings(), read_only=False, connect=lambda **k: fake_snowflake).statements()
    with pytest.raises(snowswap.SwapStopped) as failed:
        snowswap.swap(conn, plan_for(), lambda line: None, sleep=lambda s: None)
    assert failed.value.moved == ["ML_PROD_PREDICTIONS"]
    assert failed.value.undo == ["alter schema ANALYTICS.ML_PROD_PREDICTIONS swap with "
                                 "ANALYTICS.ML_PROD__ML_B1A2B3C4D_PREDICTIONS;"]
