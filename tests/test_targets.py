"""Targets (contract 2.1) and `ml targets`: choosing a target, where each setting
comes from and the line that says so, the builder and reader identities, secrets
refused in ml.yml, bundles for another schema refused, and the per-environment
schemas. Every Snowflake connection is blocked; none is needed (7.2's P4 row).
Run with the snowflake extra: uv run pytest -m snowflake."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.snowflake
snowflake_connector = pytest.importorskip("snowflake.connector")

from metric_layer.bundle import BundleError  # noqa: E402
from metric_layer.files import FileError, ProjectError  # noqa: E402
from metric_layer.project import load_project  # noqa: E402
from metric_layer.targets import (  # noqa: E402
    SnowflakeSettings,
    builder_settings,
    describe,
    reader_settings,
    target_entry,
)
from metric_layer.warehouse import SnowflakeBuild, SnowflakeWarehouse, open_bundle_warehouse, open_warehouse  # noqa: E402

PLACEHOLDERS = {
    "SNOWFLAKE_ACCOUNT": "placeholder-0000",
    "SNOWFLAKE_USER": "ML_BUILD_SVC",
    "SNOWFLAKE_ROLE": "ML_BUILDER",
    "SNOWFLAKE_WAREHOUSE": "ML_WH",
    "SNOWFLAKE_DATABASE": "ANALYTICS",
    "SNOWFLAKE_SCHEMA": "ML_DEV",
    "SNOWFLAKE_AUTHENTICATOR": "pat",
    "SNOWFLAKE_TOKEN": "builder-token-value",
}
READER = {
    "SNOWFLAKE_READER_USER": "ML_READ_SVC",
    "SNOWFLAKE_READER_ROLE": "ML_READER",
    "SNOWFLAKE_READER_AUTHENTICATOR": "pat",
    "SNOWFLAKE_READER_TOKEN": "reader-token-value",
}
YML = """\
name: demo
targets:
  prod:
    type: snowflake
    account: acme-analytics
    user: ML_BUILD_SVC
    role: ML_BUILDER
    warehouse: ML_WH
    database: ANALYTICS
    schema: ML_PROD
  ci:
    type: duckdb
"""


@pytest.fixture(autouse=True)
def blocked(monkeypatch):
    """Every way to reach Snowflake raises; a test that tried fails."""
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


@pytest.fixture
def clean_env(monkeypatch):
    """No SNOWFLAKE_* or ML_TARGET from the machine running the tests."""
    import os

    for name in list(os.environ):
        if name.startswith("SNOWFLAKE_") or name == "ML_TARGET":
            monkeypatch.delenv(name)
    return monkeypatch


def project_with(tmp_path: Path, text: str = YML):
    (tmp_path / "ml.yml").write_text(text, encoding="utf-8")
    return load_project(tmp_path)


# ---- choosing a target, and where each setting comes from -----------------------------------------


def test_choosing_a_target(tmp_path):
    project = project_with(tmp_path, YML + "target: ci\n")
    assert project.target(env={}).name == "ci"  # ml.yml's target:
    assert project.target(env={"ML_TARGET": "prod"}).name == "prod"  # ML_TARGET over ml.yml
    assert project.target("local", env={"ML_TARGET": "prod"}).name == "local"  # --target over both
    assert project.target("snowflake", env={}).type == "snowflake"  # configured by variables alone
    with pytest.raises(ProjectError, match=r"^No target named stage in ml.yml. Targets: ci, dbt_cloud, local, prod, snowflake.$"):
        project.target("stage", env={})


def test_each_setting_comes_from_the_environment_first(tmp_path):
    project = project_with(tmp_path)
    target = project.target("prod", env={"SNOWFLAKE_SCHEMA": "ML_PR_12", "SNOWFLAKE_POOL": "2"})
    assert target.settings["schema"] == "ML_PR_12" and target.origins["schema"] == "SNOWFLAKE_SCHEMA"
    assert target.settings["account"] == "acme-analytics" and target.origins["account"] == "ml.yml"
    assert (target.settings["pool"], target.origins["pool"]) == (2, "SNOWFLAKE_POOL")
    assert (target.settings["statement_timeout"], target.origins["statement_timeout"]) == (300, "default")
    assert target.folder == project.data / "targets" / "prod"
    assert target.manifest == project.data / "targets" / "prod" / "semantic_manifest.json"
    with pytest.raises(ProjectError, match="SNOWFLAKE_SCHEMA: schema must be a Snowflake name without quotes"):
        project.target("prod", env={"SNOWFLAKE_SCHEMA": "ml-dev"})


def test_the_line_says_where_each_setting_came_from(tmp_path):
    """2.1: every command that uses a Snowflake target says where it builds or reads,
    as whom, and where the settings came from; the fewer are named."""
    project = project_with(tmp_path)
    env = {"SNOWFLAKE_SCHEMA": "ML_PROD"}
    target = project.target("prod", env=env)
    assert describe(target, env=env) == (
        "Target prod · ANALYTICS.ML_PROD as ML_BUILD_SVC, all or nothing (schema from SNOWFLAKE_SCHEMA, the rest "
        "from ml.yml)")
    plain = project.target("prod", env={})
    assert describe(plain, env={}) == "Target prod · ANALYTICS.ML_PROD as ML_BUILD_SVC, all or nothing (all from ml.yml)"
    variables = project.target("snowflake", env=PLACEHOLDERS)
    assert describe(variables, env=PLACEHOLDERS) == (
        "Target snowflake · ANALYTICS.ML_DEV as ML_BUILD_SVC, all or nothing (all from SNOWFLAKE_* variables)")
    env = {**{k: v for k, v in PLACEHOLDERS.items() if k != "SNOWFLAKE_ACCOUNT"}, **READER}
    mixed = project.target("prod", env=env)
    assert describe(mixed, reader=True, env=env) == (
        "Target prod · ANALYTICS.ML_DEV as ML_READ_SVC (account from ml.yml, the rest from variables)")
    assert describe(mixed, env=env).endswith("as ML_BUILD_SVC, all or nothing (account from ml.yml, the rest from "
                                             "variables)")
    off = {**env, "SNOWFLAKE_ATOMIC": "false"}
    assert ", in place (atomic: false) (" in describe(project.target("prod", env=off), env=off)
    assert describe(project.target("ci", env={}), env={}) == "Target ci · duckdb"


# ---- the two identities -------------------------------------------------------------------------------


def test_builds_use_the_builder_and_serving_uses_the_reader(tmp_path, clean_env):
    project = project_with(tmp_path)
    for name, value in {**PLACEHOLDERS, **READER}.items():
        clean_env.setenv(name, value)
    target = project.target("prod")
    assert builder_settings(target).user == "ML_BUILD_SVC" and builder_settings(target).token == "builder-token-value"
    reader = reader_settings(target)
    assert (reader.user, reader.role, reader.token) == ("ML_READ_SVC", "ML_READER", "reader-token-value")
    assert (reader.account, reader.database, reader.schema) == ("placeholder-0000", "ANALYTICS", "ML_DEV")
    served = open_warehouse(target, timezone="Europe/London", locked=True)
    assert isinstance(served, SnowflakeWarehouse) and served.locked and served.read_only
    assert served.settings.user == "ML_READ_SVC" and served.timezone == "Europe/London"
    assert served.stamp_path == target.build_info
    build = SnowflakeBuild(project, target, today=__import__("datetime").date(2026, 12, 18), timezone="UTC")
    assert build.settings.user == "ML_BUILD_SVC" and build.settings.token == "builder-token-value"
    assert open_warehouse(target, credentials=reader).settings is reader  # the cloud passes its own


def test_the_reader_needs_its_own_secret(tmp_path):
    """Reader variables take nothing secret from the builder's."""
    project = project_with(tmp_path)
    env = {**PLACEHOLDERS, "SNOWFLAKE_READER_USER": "ML_READ_SVC", "SNOWFLAKE_READER_AUTHENTICATOR": "pat"}
    with pytest.raises(ProjectError, match="SNOWFLAKE_READER_TOKEN"):
        reader_settings(project.target("prod", env=env), env)


def test_settings_print_secrets_only_as_set_or_missing():
    settings = SnowflakeSettings("acme", "U", "R", "W", "D", "S", authenticator="pat", token="t0p-secret")
    shown = settings.redacted()
    assert shown["token"] == "set" and shown["password"] == "missing" and "t0p-secret" not in repr(settings)


# ---- ml.yml ------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("key,variable", [
    ("password", "SNOWFLAKE_PASSWORD"),
    ("private_key", "SNOWFLAKE_PRIVATE_KEY_PATH"),
    ("private_key_path", "SNOWFLAKE_PRIVATE_KEY_PATH"),
    ("private_key_passphrase", "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE"),
    ("token", "SNOWFLAKE_TOKEN"),
])
def test_secrets_in_ml_yml_are_refused(tmp_path, key, variable):
    with pytest.raises(FileError) as refused:
        project_with(tmp_path, YML.replace("    schema: ML_PROD\n", f"    schema: ML_PROD\n    {key}: abc\n"))
    assert refused.value.file == "ml.yml" and refused.value.line == 11
    assert refused.value.message == f"Don't write secrets in ml.yml. Set {variable} in your environment instead."


@pytest.mark.parametrize("line,message", [
    ("    shema: X\n", "Did you mean schema?"),
    ("    schema: ml-dev\n", "schema must be a Snowflake name without quotes"),
    ("    authenticator: sso\n", "authenticator must be one of: key_pair, pat, workload_identity, oauth, password."),
    ("    pool: 0\n", "pool must be a whole number from 1 to 64."),
    ("    statement_timeout: true\n", "statement_timeout must be a whole number from 1 to 86400."),
])
def test_snowflake_targets_in_ml_yml_are_checked(tmp_path, line, message):
    with pytest.raises(FileError) as refused:
        project_with(tmp_path, YML.replace("    schema: ML_PROD\n", line))
    assert message in refused.value.message and (refused.value.file, refused.value.line) == ("ml.yml", 10)


# ---- bundles -------------------------------------------------------------------------------------------------


def bundle_info(schema: str = "ML_DEV") -> dict:
    return {"format": 1, "timezone": "America/Los_Angeles",
            "warehouse": {"type": "snowflake", "account": "placeholder-0000", "database": "ANALYTICS", "schema": schema,
                          "predictions_schema": f"{schema}_PREDICTIONS"}}


def test_a_bundle_for_another_schema_is_refused(tmp_path):
    reader = SnowflakeSettings("placeholder-0000", "ML_READ_SVC", "ML_READER", "ML_WH", "ANALYTICS", "ML_PROD",
                               authenticator="pat", token="r")
    with pytest.raises(BundleError, match=r"^This build was made for ANALYTICS.ML_DEV; this environment serves ANALYTICS.ML_PROD.$"):
        open_bundle_warehouse(bundle_info("ML_DEV"), tmp_path, credentials=reader)
    with pytest.raises(BundleError, match="needs the reader's credentials"):
        open_bundle_warehouse(bundle_info("ML_PROD"), tmp_path)
    served = open_bundle_warehouse(bundle_info("ML_PROD"), tmp_path, credentials=reader)
    assert isinstance(served, SnowflakeWarehouse) and served.locked
    assert served.timezone == "America/Los_Angeles"  # the bundle's zone, when the caller names none
    assert served.stamp_path == tmp_path / "bundle.json"
    other_account = SnowflakeSettings("other-acct", "U", "R", "W", "ANALYTICS", "ML_PROD", authenticator="pat", token="r")
    with pytest.raises(BundleError, match="made for the account placeholder-0000"):
        open_bundle_warehouse(bundle_info("ML_PROD"), tmp_path, credentials=other_account)


def test_build_json_records_the_schema_a_suffixed_build_used(tmp_path, clean_env):
    """D22.7 and build.json: a schema_suffix: user build records the schema it built
    (ML_DEV_FRANK, not ml.yml's ML_DEV), so its bundle passes check_target with the
    reader that serves that schema; with no suffix the record is what it always was."""
    from datetime import date

    from metric_layer import buildinfo
    from metric_layer.bundle import check_target

    for name, value in {**PLACEHOLDERS, **READER}.items():
        clean_env.setenv(name, value)
    clean_env.delenv("SNOWFLAKE_SCHEMA")
    clean_env.setenv("ML_USER", "frank")
    (tmp_path / "dev").mkdir()
    project = project_with(tmp_path / "dev", YML.replace("    schema: ML_PROD\n", "    schema: ML_DEV\n    schema_suffix: user\n"))
    target = project.target("prod")
    assert target.settings["schema"] == "ML_DEV"  # as ml.yml writes it
    info = buildinfo.collect(project, target, today=date(2026, 12, 18), timezone="UTC", metrics=[], dashboards=[],
                             predictions=[], data=None, ingestion=[], steps=[], seconds=1.0)
    assert info["warehouse"] == {"type": "snowflake", "account": "placeholder-0000", "database": "ANALYTICS",
                                 "schema": "ML_DEV_FRANK", "predictions_schema": "ML_DEV_FRANK_PREDICTIONS"}
    reader = reader_settings(target)
    assert reader.schema == "ML_DEV_FRANK"
    check_target(info, reader)  # the bundle names the schema its reader serves: no error
    with pytest.raises(BundleError, match=r"^This build was made for ANALYTICS.ML_DEV_FRANK; this environment serves "
                                          r"ANALYTICS.ML_DEV.$"):
        check_target(info, SnowflakeSettings("placeholder-0000", "R", "ML_READER", "ML_WH", "ANALYTICS", "ML_DEV",
                                             authenticator="pat", token="r"))
    # No suffix: the same value as before this change (settings["schema"]), from ml.yml or SNOWFLAKE_SCHEMA.
    (tmp_path / "plain").mkdir()
    plain = project_with(tmp_path / "plain")
    for env, schema in (({}, "ML_PROD"), ({"SNOWFLAKE_SCHEMA": "ML_PR_12"}, "ML_PR_12")):
        target = plain.target("prod", env=env)
        assert buildinfo.warehouse_info(target)["schema"] == target.settings["schema"] == schema
    clean_env.setenv("SNOWFLAKE_SCHEMA", "ML_CI")  # any SNOWFLAKE_SCHEMA turns the suffix off: recorded as set
    assert buildinfo.warehouse_info(project.target("prod"))["schema"] == "ML_CI"


# ---- per-environment schemas -------------------------------------------------------------------------


def test_predictions_and_raw_data_have_a_schema_per_environment(tmp_path):
    project = project_with(tmp_path)
    dev = project.target("prod", env={"SNOWFLAKE_SCHEMA": "ML_DEV"})
    prod = project.target("prod", env={})
    assert (dev.predictions_schema, prod.predictions_schema) == ("ML_DEV_PREDICTIONS", "ML_PROD_PREDICTIONS")
    assert dev.predictions_source_schema == "{{ target.schema }}_predictions"
    assert dev.raw_location("rates") == ("ANALYTICS", "ML_DEV_RAW_RATES")
    assert prod.raw_location("rates") == ("ANALYTICS", "ML_PROD_RAW_RATES")
    local = project.target("local", env={})
    assert (local.predictions_schema, local.raw_location("rates")) == ("predictions", ("raw", "rates"))


def test_backslashes_are_refused_in_filters(project, monkeypatch):
    """Snowflake reads \\ in a string literal as an escape, so a filter value with a
    backslash could end its quotes early: Workspace.where refuses it (2.9)."""
    from metric_layer.workspace import Workspace

    workspace = Workspace.for_project(project)
    try:
        monkeypatch.setattr(workspace, "known", lambda name, picks: set(picks))  # as if the value were in the data
        with pytest.raises(ProjectError, match="backslash can't be used"):
            workspace.where("gross_adds", {"brand__name": ["Aurora\\"]})
        assert "'O''Brien'" in " ".join(workspace.where("gross_adds", {"brand__name": ["O'Brien"]}))  # quotes doubled
    finally:
        workspace.close()


# ---- ml targets ------------------------------------------------------------------------------------------


def run_targets(project_root: Path, monkeypatch, capsys, *argv: str) -> tuple[int, str, str]:
    from metric_layer.cli import main

    monkeypatch.chdir(project_root)
    code = main(["targets", *argv])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_ml_targets_with_placeholder_variables(tmp_path, clean_env, capsys):
    """6.9's proof: every target, each setting with where it came from, secrets only
    as set or missing, and nothing signs in."""
    project_with(tmp_path)
    for name, value in {**PLACEHOLDERS, **READER}.items():
        clean_env.setenv(name, value)
    code, out, err = run_targets(tmp_path, clean_env, capsys)
    assert code == 0, err
    lines = out.splitlines()
    assert "  Targets of demo · default local (ml.yml)" in lines
    assert "  ✓ local · duckdb  (default)" in lines and "  ✓ prod · snowflake" in lines and "  ✓ ci · duckdb" in lines
    assert "  ✓ snowflake · snowflake" in lines  # SNOWFLAKE_* alone configure it
    prod = out.split("  ✓ prod · snowflake")[1].split("\n\n")[0]
    for setting, value, origin in (("account", "placeholder-0000", "SNOWFLAKE_ACCOUNT"),
                                   ("schema", "ML_DEV", "SNOWFLAKE_SCHEMA"),
                                   ("statement_timeout", "300", "default"),
                                   ("token", "set", "SNOWFLAKE_TOKEN")):
        assert any(line.split() == [setting, value, origin] for line in prod.splitlines()), (setting, prod)
    words = [line.split() for line in prod.splitlines()]
    assert ["predictions", "ANALYTICS.ML_DEV_PREDICTIONS"] in words
    assert "reader ML_READ_SVC as ML_READER · pat · token set SNOWFLAKE_READER_*" in [" ".join(w) for w in words]
    assert "Target prod · ANALYTICS.ML_DEV as ML_BUILD_SVC, all or nothing (all from SNOWFLAKE_* variables)" in prod
    for secret in ("builder-token-value", "reader-token-value"):
        assert secret not in out and secret not in err
    assert out.rstrip().splitlines()[-1] == "  Build one with ml build --target NAME. Secrets show only as set or missing."


def test_ml_targets_marks_a_target_that_cant_be_used_yet(tmp_path, clean_env, capsys):
    project_with(tmp_path)
    code, out, _ = run_targets(tmp_path, clean_env, capsys)
    assert code == 0
    prod = out.split("  ✗ prod · snowflake")[1].split("\n\n")[0]
    assert "Snowflake needs SNOWFLAKE_PRIVATE_KEY_PATH (or SNOWFLAKE_PRIVATE_KEY)." in prod
    assert any(line.split()[:2] == ["private_key", "missing"] for line in prod.splitlines()), prod
    assert "snowflake · snowflake" not in out  # no SNOWFLAKE_* set: not listed


def test_ml_targets_json(tmp_path, clean_env, capsys):
    project_with(tmp_path)
    for name, value in PLACEHOLDERS.items():
        clean_env.setenv(name, value)
    code, out, _ = run_targets(tmp_path, clean_env, capsys, "--json")
    assert code == 0
    data = json.loads(out)  # stdout holds only the data (rule 14)
    assert data["project"] == "demo" and data["default"] == {"name": "local", "from": "ml.yml"}
    prod = next(t for t in data["targets"] if t["name"] == "prod")
    assert prod["ok"] and prod["settings"]["schema"] == {"value": "ML_DEV", "from": "SNOWFLAKE_SCHEMA"}
    assert prod["secrets"]["token"] == {"value": "set", "from": "SNOWFLAKE_TOKEN"}
    assert prod["reader"]["from"] == "SNOWFLAKE_*" and prod["reader"]["user"] == "ML_BUILD_SVC"
    assert prod["predictions_schema"] == "ANALYTICS.ML_DEV_PREDICTIONS"
    local = next(t for t in data["targets"] if t["name"] == "local")
    assert local["settings"]["path"] == {"value": "data/warehouse.duckdb", "from": "default"} and local["default"]
    assert "builder-token-value" not in out


def test_ml_targets_for_one_target(tmp_path, clean_env, capsys):
    project_with(tmp_path)
    code, out, _ = run_targets(tmp_path, clean_env, capsys, "--target", "ci")
    assert code == 0 and "  ✓ ci · duckdb" in out and "prod" not in out
    code, _, err = run_targets(tmp_path, clean_env, capsys, "--target", "stage")
    assert code == 1 and "No target named stage in ml.yml. Targets: ci, dbt_cloud, local, prod, snowflake." in err


def test_target_entries_say_what_is_wrong_without_failing(tmp_path, clean_env):
    project = project_with(tmp_path)
    entry = target_entry(project, "prod", {"SNOWFLAKE_SCHEMA": "bad-name"})
    assert not entry["ok"] and "schema must be a Snowflake name" in entry["problems"][0]


def test_ml_targets_lists_the_default_even_when_it_cant_be_used(tmp_path, clean_env, capsys):
    project_with(tmp_path)
    clean_env.setenv("ML_TARGET", "stage")
    code, out, _ = run_targets(tmp_path, clean_env, capsys)
    assert code == 0 and "  ✗ stage  (default)" in out
    assert "No target named stage in ml.yml. Targets: ci, dbt_cloud, local, prod, snowflake." in out
    clean_env.setenv("ML_TARGET", "snowflake")  # no SNOWFLAKE_* yet: the listing says what's missing
    code, out, _ = run_targets(tmp_path, clean_env, capsys)
    snowflake_entry = out.split("  ✗ snowflake · snowflake  (default)")[1].split("\n\n")[0]
    assert "Snowflake needs SNOWFLAKE_ACCOUNT, SNOWFLAKE_USER" in snowflake_entry
    assert "Target snowflake · <database>.<schema> as <user>, all or nothing (nothing set yet)" in snowflake_entry


def test_ml_targets_shows_session_overrides_and_never_a_key(tmp_path, clean_env, capsys):
    """SNOWFLAKE_TIMEZONE and SNOWFLAKE_QUERY_TAG change every session: shown with where
    they came from (2.1: overrides are never silent). A key that can't be read shows
    as set, and the line below says why."""
    project_with(tmp_path, YML + "timezone: Europe/London\n")
    for name, value in {**PLACEHOLDERS, "SNOWFLAKE_AUTHENTICATOR": "key_pair",
                        "SNOWFLAKE_PRIVATE_KEY_PATH": str(tmp_path / "missing.p8")}.items():
        clean_env.setenv(name, value)
    clean_env.delenv("SNOWFLAKE_TOKEN")
    code, out, _ = run_targets(tmp_path, clean_env, capsys, "--target", "prod")
    rows = [line.split() for line in out.splitlines()]
    assert ["timezone", "Europe/London", "the", "project's", "zone"] in rows
    assert ["query_tag", "ml", "default"] in rows
    assert ["private_key", "set", "SNOWFLAKE_PRIVATE_KEY_PATH"] in rows
    assert "SNOWFLAKE_PRIVATE_KEY_PATH can't be read (No such file or directory)" in out
    clean_env.setenv("SNOWFLAKE_TIMEZONE", "Asia/Tokyo")
    clean_env.setenv("SNOWFLAKE_QUERY_TAG", "ml-nightly")
    code, out, _ = run_targets(tmp_path, clean_env, capsys, "--target", "prod")
    rows = [line.split() for line in out.splitlines()]
    assert ["timezone", "Asia/Tokyo", "SNOWFLAKE_TIMEZONE"] in rows
    assert ["query_tag", "ml-nightly", "SNOWFLAKE_QUERY_TAG"] in rows


def test_key_files_that_cant_be_read_are_said_plainly(tmp_path):
    """A DER key, a ~user/ path that can't be resolved: a sentence that names the
    variable, never the value, wherever settings are made (builds, serving, ml targets)."""
    project = project_with(tmp_path)
    der = tmp_path / "key.der"
    der.write_bytes(bytes(range(256)))
    for path, words in ((str(der), "isn't a PEM text file"), ("~nosuchuser_zz/key.p8", "can't be read")):
        env = {"SNOWFLAKE_PRIVATE_KEY_PATH": path}
        with pytest.raises(ProjectError, match=f"^SNOWFLAKE_PRIVATE_KEY_PATH {words}") as failed:
            builder_settings(project.target("prod", env=env), env)
        assert path not in str(failed.value)
        reader = {**env, "SNOWFLAKE_READER_PRIVATE_KEY_PATH": path, "SNOWFLAKE_READER_USER": "R"}
        with pytest.raises(ProjectError, match=f"^SNOWFLAKE_READER_PRIVATE_KEY_PATH {words}"):
            reader_settings(project.target("prod", env=reader), reader)


def test_the_reader_keeps_the_sessions_time_zone_and_tag(tmp_path):
    """A build and the reader see the same "today": the reader takes SNOWFLAKE_TIMEZONE
    and SNOWFLAKE_QUERY_TAG unless it has its own."""
    project = project_with(tmp_path)
    env = {**PLACEHOLDERS, **READER, "SNOWFLAKE_TIMEZONE": "Asia/Tokyo", "SNOWFLAKE_QUERY_TAG": "nightly"}
    reader = reader_settings(project.target("prod", env=env), env)
    assert (reader.timezone, reader.query_tag) == ("Asia/Tokyo", "nightly")
    env["SNOWFLAKE_READER_TIMEZONE"] = "Europe/Paris"
    assert reader_settings(project.target("prod", env=env), env).timezone == "Europe/Paris"
    entry = target_entry(project, "prod", env)
    assert entry["reader"]["timezone"] == "Europe/Paris" and entry["settings"]["timezone"]["value"] == "Asia/Tokyo"


def test_ml_targets_checks_what_every_session_would_refuse(tmp_path, clean_env, capsys):
    project_with(tmp_path)
    for name, value in PLACEHOLDERS.items():
        clean_env.setenv(name, value)
    clean_env.setenv("SNOWFLAKE_TIMEZONE", "Mars/Base")
    code, out, _ = run_targets(tmp_path, clean_env, capsys, "--target", "prod")
    assert code == 0 and "  ✗ prod · snowflake" in out and "'Mars/Base' isn't a time zone" in out
    clean_env.delenv("SNOWFLAKE_TIMEZONE")
    clean_env.setenv("SNOWFLAKE_QUERY_TAG", "{{ x }}")
    code, out, _ = run_targets(tmp_path, clean_env, capsys, "--target", "prod")
    assert "  ✗ prod · snowflake" in out and "query tag must be one line" in out
    clean_env.delenv("SNOWFLAKE_QUERY_TAG")
    clean_env.setenv("ML_TIMEZONE", "Mars/Base")  # the listing goes on, with the reason
    code, out, _ = run_targets(tmp_path, clean_env, capsys)
    assert code == 0 and "  ✓ local · duckdb" in out and "ML_TIMEZONE: unknown time zone Mars/Base." in out


def test_the_line_names_what_isnt_set_yet(tmp_path):
    project = project_with(tmp_path, "name: demo\n")
    env = {"SNOWFLAKE_ACCOUNT": "acme", "SNOWFLAKE_SCHEMA": "ML_DEV"}
    assert describe(project.target("snowflake", env=env), env=env) == (
        "Target snowflake · <database>.ML_DEV as <user>, all or nothing "
        "(from SNOWFLAKE_* variables; user, role, warehouse and database not set yet)")


def test_ml_targets_says_how_builds_write(tmp_path, clean_env, capsys):
    """D23's atomic and keep_previous default to true: builds copy, then swap in, and
    keep what they replaced. SNOWFLAKE_ATOMIC turns it off, and ml targets says so."""
    project_with(tmp_path)
    for name, value in PLACEHOLDERS.items():
        clean_env.setenv(name, value)
    code, out, _ = run_targets(tmp_path, clean_env, capsys, "--target", "prod")
    rows = {line.split()[0]: line.split()[1:] for line in out.splitlines() if line.startswith("      ") and line.split()}
    assert rows["atomic"] == ["true", "(builds", "copy,", "then", "swap", "in)", "default"]
    assert rows["keep_previous"] == ["true", "(keeps", "<schema>__ML_PREV)", "default"]
    assert "not built yet" not in out
    clean_env.setenv("SNOWFLAKE_ATOMIC", "false")
    code, out, _ = run_targets(tmp_path, clean_env, capsys, "--target", "prod")
    rows = {line.split()[0]: line.split()[1:] for line in out.splitlines() if line.startswith("      ") and line.split()}
    assert rows["atomic"] == ["false", "(builds", "write", "in", "place)", "SNOWFLAKE_ATOMIC"]
    assert rows["keep_previous"] == ["true", "(only", "with", "atomic)", "default"]
    assert ", in place (atomic: false) (" in out


def test_ml_targets_shows_dbt_cloud_targets(tmp_path, clean_env, capsys):
    """Step 1's dbt Cloud targets list with Part 12's line, never crash."""
    import os

    for name in list(os.environ):
        if name.startswith("DBT_CLOUD_"):
            clean_env.delenv(name)
    project_with(tmp_path, "name: demo\ntargets:\n  semantic:\n    type: dbt_cloud\n"
                           "    host: semantic-layer.cloud.getdbt.com\n    environment_id: 123456\n")
    code, out, _ = run_targets(tmp_path, clean_env, capsys)
    assert code == 0
    assert ("  ✗ semantic · dbt_cloud  semantic-layer.cloud.getdbt.com · environment 123456 · token missing "
            "(DBT_CLOUD_TOKEN)") in out
    assert "dbt Cloud needs DBT_CLOUD_TOKEN" in out
    clean_env.setenv("DBT_CLOUD_TOKEN", "dbtc-secret")
    code, out, _ = run_targets(tmp_path, clean_env, capsys, "--json")
    semantic = next(t for t in json.loads(out)["targets"] if t["name"] == "semantic")
    assert semantic["ok"] and semantic["secrets"]["token"] == {"value": "set", "from": "DBT_CLOUD_TOKEN"}
    assert "dbtc-secret" not in out
    clean_env.setenv("DBT_CLOUD_HOST", "semantic-layer.cloud.getdbt.com")  # the named target, from variables alone
    code, out, _ = run_targets(tmp_path, clean_env, capsys)
    assert "dbt_cloud · dbt_cloud" in out


def test_workload_identity_in_the_line_and_the_listing(tmp_path, clean_env, capsys):
    """A workload identity needs no user and, unless it is OIDC, no token: the line and
    ml targets don't ask for them; the reader takes the builder's provider."""
    project = project_with(tmp_path, "name: demo\n")
    env = {"SNOWFLAKE_ACCOUNT": "acme", "SNOWFLAKE_ROLE": "ML_BUILDER", "SNOWFLAKE_WAREHOUSE": "WH",
           "SNOWFLAKE_DATABASE": "ANALYTICS", "SNOWFLAKE_SCHEMA": "ML_DEV",
           "SNOWFLAKE_AUTHENTICATOR": "workload_identity", "SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER": "GCP"}
    target = project.target("snowflake", env=env)
    assert describe(target, env=env) == ("Target snowflake · ANALYTICS.ML_DEV as the GCP workload identity, all or "
                                         "nothing (all from SNOWFLAKE_* variables)")
    reader_env = {**env, "SNOWFLAKE_READER_ROLE": "ML_READER"}
    reader = reader_settings(project.target("snowflake", env=reader_env), reader_env)
    assert (reader.workload_identity_provider, reader.role) == ("GCP", "ML_READER")
    for name, value in env.items():
        clean_env.setenv(name, value)
    code, out, _ = run_targets(tmp_path, clean_env, capsys, "--target", "snowflake")
    assert "  ✓ snowflake · snowflake" in out and "token" not in out.split("predictions")[0]
