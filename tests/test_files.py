"""The foundation's file rules: line-numbered YAML that refuses anchors and
aliases, ml.yml's schema and errors, targets, the time zone, cheap imports, and
which modules may import a database driver."""

from __future__ import annotations

import ast
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest

from metric_layer import __version__
from metric_layer.dashboards import parse_dashboard
from metric_layer.files import FileError, UsageError, check_keys, load_yaml, suggestion
from metric_layer.project import Project, ProjectError, computer_zone, load_project
from metric_layer.targets import SnowflakeSettings, builder_settings, reader_settings

SRC = Path(__file__).parents[1] / "src" / "metric_layer"


# ---- files.py ------------------------------------------------------------------------


def test_load_yaml_keeps_lines():
    loaded = load_yaml("a: 1\nb:\n  c: 2\n  d: [3]\n", "x.yml")
    assert loaded["__lines__"] == {"a": 1, "b": 2}
    assert loaded["b"]["__line__"] == 3 and loaded["b"]["__lines__"] == {"c": 3, "d": 4}
    with pytest.raises(FileError, match=r"^x\.yml, line 2\nThis isn't valid YAML\.$"):
        load_yaml("a: 1\nb: c: d\n", "x.yml")


def test_anchors_and_aliases_are_refused_with_their_line(alias_bomb):
    with pytest.raises(FileError) as found:
        load_yaml(alias_bomb, "dashboards/bomb.yml")
    assert found.value.line == 3
    assert str(found.value) == (
        "dashboards/bomb.yml, line 3\nYAML anchors and aliases (& and *) aren't allowed. Write the value out."
    )
    with pytest.raises(FileError, match="line 2\nYAML anchors"):
        load_yaml("a: 1\nb: &x 2\n", "f.yml")  # an anchor alone
    with pytest.raises(FileError, match="line 1\nYAML anchors"):
        load_yaml("a: *x\n", "f.yml")  # an alias alone, even an unknown one
    with pytest.raises(FileError, match="line 3\nYAML anchors"):
        parse_dashboard("version: 1\nblocks:\n  - <<: *x\n", "x", "dashboards/x.yml")


def test_tags_deep_nesting_and_bookkeeping_keys_are_refused():
    with pytest.raises(FileError, match=r"line 2\nYAML tags like !!binary aren't allowed"):
        load_yaml("a: 1\nb: !!binary aGVsbG8=\n", "f.yml")
    with pytest.raises(FileError, match="YAML tags like !!set"):
        load_yaml("a: !!set {x}\n", "f.yml")
    with pytest.raises(FileError, match="nests more than 50 levels"):
        load_yaml("[" * 3000, "f.yml")
    with pytest.raises(FileError, match=r"line 2\nSettings can't start with __, like __line__\."):
        load_yaml("x:\n  __line__: 3\n", "f.yml")
    assert load_yaml("a: !!str 5\n", "f.yml")["a"] == "5"
    with pytest.raises(FileError, match=r"line 2\nYAML merge keys \(<<\) aren't allowed"):
        load_yaml("a:\n  <<: {__x: 1}\n", "f.yml")


def test_unknown_settings_suggest_and_mention_newer_versions():
    found = []
    check_keys({"shedule": 1, "__line__": 1, "__lines__": {}}, ["schedule", "steps"], lambda k, m: found.append(m))
    assert found == [f"Unknown setting shedule. Did you mean schedule?\n(If this is a new setting, it may need a newer ml; you have {__version__}.)"]
    assert suggestion("gross_add", ["gross_adds", "spend"]) == " Did you mean gross_adds?"
    assert suggestion("zzz", ["gross_adds"]) == ""
    assert UsageError("x").exit_code == 2 and ProjectError("x").exit_code == 1


# ---- ml.yml ---------------------------------------------------------------------------


def write_ml(tmp_path: Path, text: str) -> Path:
    root = tmp_path / "p"
    root.mkdir(parents=True, exist_ok=True)
    (root / "ml.yml").write_text(text, encoding="utf-8")
    return root


def test_ml_yml_defaults(tmp_path):
    project = load_project(write_ml(tmp_path, ""))
    root = project.root
    assert project.name == "p" and project.timezone is None
    assert (project.pipeline, project.predictions, project.dashboards, project.ingestion, project.queries) == (
        root / "pipeline", root / "predictions", root / "dashboards", root / "ingestion", root / "queries")
    assert project.formats_file == root / "formats.yml" and project.jobs_file == root / "jobs.yml"
    assert project.default_target == "local" and project.profiles == "pipeline"
    assert project.warehouse == root / "data" / "warehouse.duckdb"
    assert project.manifest == root / "data" / "semantic_manifest.json"
    assert project.dbt_manifest == root / "pipeline" / "target" / "semantic_manifest.json"


def test_ml_yml_every_key(tmp_path):
    root = write_ml(tmp_path, """\
version: 1
name: acme
timezone: Europe/London
warehouse:
  type: duckdb
  path: build/acme.duckdb
  threads: 8
  extensions: [httpfs]
  settings: {memory_limit: 4GB}
targets:
  ci:
    type: duckdb
  snowflake:
    type: snowflake
    account: acme-analytics
    database: ANALYTICS
    schema: ML_DEV
    warehouse: ML_WH
    role: ML_BUILDER
    user: ML_BUILD_SVC
    authenticator: key_pair
    threads: 4
    statement_timeout: 120
    pool: 2
target: ci
profiles: generate
pipeline: ./dbt
predictions: ./forecasts
dashboards: ./boards
ingestion: ./sources
queries: ./sql
formats: number_formats.yml
""")
    project = load_project(root)
    assert project.name == "acme" and project.timezone == "Europe/London" and project.profiles == "generate"
    assert project.pipeline == root / "dbt" and project.queries == root / "sql" and project.ingestion == root / "sources"
    assert project.formats_file == root / "number_formats.yml" and project.warehouse == root / "build" / "acme.duckdb"
    assert sorted(project.target_configs) == ["ci", "local", "snowflake"]

    ci = project.target(env={})  # target: ci in ml.yml
    assert (ci.name, ci.type, ci.label) == ("ci", "duckdb", "ci · duckdb")
    assert ci.folder == root / "data" / "targets" / "ci" and ci.path == root / "data" / "targets" / "ci" / "warehouse.duckdb"
    assert ci.raw_path == root / "data" / "raw.duckdb" and ci.manifest == ci.folder / "semantic_manifest.json"
    local = project.target("local", env={"ML_TARGET": "ci"})  # --target wins over ML_TARGET
    assert local.path == root / "build" / "acme.duckdb" and local.folder == root / "data"
    assert local.settings == {"threads": 8, "extensions": ["httpfs"], "settings": {"memory_limit": "4GB"}}
    assert local.build_info == root / "data" / "build.json" and local.predictions_schema == "predictions"
    assert local.raw_location("exchange_rates") == ("raw", "exchange_rates")
    assert project.target(env={"ML_TARGET": "local"}).name == "local"  # ML_TARGET wins over ml.yml

    sf = project.target("snowflake", env={"SNOWFLAKE_SCHEMA": "ML_PROD"})
    assert sf.type == "snowflake" and sf.path is None and sf.folder == root / "data" / "targets" / "snowflake"
    assert sf.settings["schema"] == "ML_PROD" and sf.origins["schema"] == "SNOWFLAKE_SCHEMA"
    assert sf.settings["account"] == "acme-analytics" and sf.origins["account"] == "ml.yml"
    assert sf.settings["pool"] == 2 and sf.origins["threads"] == "ml.yml"
    assert sf.predictions_schema == "ML_PROD_PREDICTIONS"
    assert sf.predictions_source_schema == "{{ target.schema }}_predictions"
    assert sf.raw_location("exchange_rates") == ("ANALYTICS", "ML_PROD_RAW_EXCHANGE_RATES")


@pytest.mark.parametrize(
    "text, line, message",
    [
        ("version: 2\n", 1, "Start ml.yml with version: 1, or leave version out."),
        ("name: x\nshedule: 1\n", 2, "Unknown setting shedule."),
        ("timezone: Europe/Londn\n", 1, "Unknown time zone Europe/Londn. Did you mean Europe/London?"),
        ("name: [a]\n", 1, "name is the project's name"),
        ("warehouse:\n  type: snowflake\n", 2, "warehouse: is the local DuckDB target"),
        ("warehouse:\n  path: data/warehouse.db\n", 2, "path is the DuckDB file"),
        ("warehouse:\n  threads: 0\n", 2, "threads must be a whole number from 1 to 64."),
        ("warehouse:\n  extensions: httpfs\n", 2, "extensions is a list"),
        ("warehouse:\n  pth: x.duckdb\n", 2, "Unknown setting pth. Did you mean path?"),
        ("targets:\n  local:\n    type: duckdb\n", 2, "local is the warehouse: above"),
        ("targets:\n  Prod:\n    type: duckdb\n", 2, "Prod can't be a target name"),
        ("targets:\n  prod:\n    type: bigquery\n", 3, "prod needs type: duckdb, type: snowflake or type: dbt_cloud."),
        ("targets:\n  sf:\n    type: snowflake\n    password: hunter2\n", 4,
         "Don't write secrets in ml.yml. Set SNOWFLAKE_PASSWORD in your environment instead."),
        ("targets:\n  sf:\n    type: snowflake\n    private_key: x\n", 4,
         "Don't write secrets in ml.yml. Set SNOWFLAKE_PRIVATE_KEY_PATH in your environment instead."),
        ("targets:\n  sf:\n    type: snowflake\n    schema: ML-DEV\n", 4, "schema must be a Snowflake name without quotes"),
        ("targets:\n  sf:\n    type: snowflake\n    authenticator: sso\n", 4, "authenticator must be one of"),
        ("targets:\n  sf:\n    type: snowflake\n    pool: many\n", 4, "pool must be a whole number"),
        ("target: prod\n", 1, "No target named prod in ml.yml. Targets: dbt_cloud, local, snowflake."),
        ("name: on\n", 1, "Put the name in quotes"),
        ("profiles: dbt\n", 1, "profiles must be pipeline"),
        ("pipeline: 3\n", 1, "pipeline is a folder"),
        ("a: &x 1\n", 1, "YAML anchors and aliases"),
        ("- name\n", 1, "ml.yml holds settings, one per line"),
    ],
)
def test_ml_yml_errors_name_the_line(tmp_path, text, line, message):
    with pytest.raises(FileError) as found:
        load_project(write_ml(tmp_path, text))
    assert found.value.file == "ml.yml" and found.value.line == line
    assert message in found.value.message


def test_target_choice_and_unknown_names(tmp_path):
    project = load_project(write_ml(tmp_path, "targets:\n  ci:\n    type: duckdb\n"))
    assert project.target(env={}).name == "local"
    assert project.target(env={"ML_TARGET": "ci"}).name == "ci"
    assert project.target("snowflake", env={}).type == "snowflake"  # configured only by variables
    with pytest.raises(ProjectError, match=r"No target named prod in ml.yml. Targets: ci, dbt_cloud, local, snowflake."):
        project.target("prod", env={})
    with pytest.raises(ProjectError, match=r"^No target named cii in ml.yml. Targets: ci, dbt_cloud, local, snowflake. Did you mean ci\? ML_TARGET chose cii.$"):
        project.target(env={"ML_TARGET": "cii"})


def test_snowflake_settings_from_variables(tmp_path):
    key = tmp_path / "key.p8"
    key.write_text("-----BEGIN PRIVATE KEY-----\nabc\n-----END PRIVATE KEY-----\n", encoding="utf-8")
    env = {"SNOWFLAKE_ACCOUNT": "acme", "SNOWFLAKE_USER": "BUILD", "SNOWFLAKE_ROLE": "BUILDER", "SNOWFLAKE_WAREHOUSE": "WH",
           "SNOWFLAKE_DATABASE": "ANALYTICS", "SNOWFLAKE_SCHEMA": "ML_DEV", "SNOWFLAKE_PRIVATE_KEY_PATH": str(key),
           "SNOWFLAKE_POOL": "3"}
    settings = SnowflakeSettings.from_env(env, base={"schema": "FROM_YML", "statement_timeout": 99})
    assert settings.schema == "ML_DEV" and settings.statement_timeout == 99 and settings.pool == 3
    assert settings.private_key.startswith("-----BEGIN") and settings.authenticator == "key_pair"
    shown = settings.redacted()
    assert shown["private_key"] == "set" and shown["token"] == "missing" and shown["account"] == "acme"
    assert "abc" not in repr(settings)

    with pytest.raises(ProjectError) as missing:
        SnowflakeSettings.from_env({"SNOWFLAKE_ACCOUNT": "acme"})
    text = str(missing.value)
    for name in ("SNOWFLAKE_USER", "SNOWFLAKE_ROLE", "SNOWFLAKE_SCHEMA", "SNOWFLAKE_PRIVATE_KEY_PATH"):
        assert name in text
    pat = SnowflakeSettings.from_env({**env, "SNOWFLAKE_AUTHENTICATOR": "pat", "SNOWFLAKE_TOKEN": "t"})
    assert pat.token == "t"
    with pytest.raises(ProjectError, match="SNOWFLAKE_TOKEN"):
        SnowflakeSettings.from_env({**env, "SNOWFLAKE_AUTHENTICATOR": "oauth"})


def test_the_reader_identity_serves(tmp_path):
    project = load_project(write_ml(tmp_path, "targets:\n  snowflake:\n    type: snowflake\n    account: acme\n"
                                              "    database: ANALYTICS\n    schema: ML_DEV\n    warehouse: WH\n"))
    builder = {"SNOWFLAKE_USER": "BUILD", "SNOWFLAKE_ROLE": "BUILDER", "SNOWFLAKE_TOKEN": "b",
               "SNOWFLAKE_AUTHENTICATOR": "pat"}
    target = project.target("snowflake", env=builder)
    assert reader_settings(target, builder).user == "BUILD"  # no reader variables: the builder serves
    env = {**builder, "SNOWFLAKE_READER_USER": "READ", "SNOWFLAKE_READER_ROLE": "READER",
           "SNOWFLAKE_READER_AUTHENTICATOR": "pat", "SNOWFLAKE_READER_TOKEN": "r"}
    reader = reader_settings(project.target("snowflake", env=env), env)
    assert (reader.user, reader.role, reader.token, reader.database, reader.schema) == ("READ", "READER", "r", "ANALYTICS", "ML_DEV")
    assert builder_settings(project.target("snowflake", env=env), env).user == "BUILD"


def test_today_and_the_time_zone(tmp_path):
    project = load_project(write_ml(tmp_path, "timezone: Pacific/Kiritimati\n"))
    assert project.today({"ML_TODAY": "2026-12-18"}) == date(2026, 12, 18)
    assert project.zone({}) == "Pacific/Kiritimati"
    assert project.zone({"ML_TIMEZONE": "UTC"}) == "UTC"
    with pytest.raises(ProjectError, match="ML_TODAY must be a date"):
        project.today({"ML_TODAY": "yesterday"})
    with pytest.raises(ProjectError, match="ML_TIMEZONE: unknown time zone Mars/Base"):
        project.zone({"ML_TIMEZONE": "Mars/Base"})
    from datetime import datetime
    from zoneinfo import ZoneInfo

    assert project.today({}) == datetime.now(ZoneInfo("Pacific/Kiritimati")).date()
    plain = load_project(write_ml(tmp_path / "other", ""))
    assert plain.zone({"TZ": "Asia/Tokyo"}) == "Asia/Tokyo"  # this computer's zone


def test_this_computers_zone(tmp_path, monkeypatch):
    from metric_layer import oscompat

    link = tmp_path / "localtime"
    link.symlink_to("/var/db/timezone/zoneinfo/Asia/Tokyo")  # macOS's form; the target needn't exist
    missing = tmp_path / "missing"
    monkeypatch.setattr(oscompat, "LOCALTIME", link)
    monkeypatch.setattr(oscompat, "TIMEZONE_FILE", missing)
    assert computer_zone({}) == "Asia/Tokyo"
    assert computer_zone({"TZ": ":Europe/Paris"}) == "Europe/Paris"
    (tmp_path / "timezone").write_text("America/Chicago\n", encoding="utf-8")  # Debian's form
    monkeypatch.setattr(oscompat, "LOCALTIME", missing)
    monkeypatch.setattr(oscompat, "TIMEZONE_FILE", tmp_path / "timezone")
    assert computer_zone({}) == "America/Chicago"
    monkeypatch.setattr(oscompat, "TIMEZONE_FILE", missing)
    assert computer_zone({"TZ": "Nowhere/Land"}) == "UTC"


def test_setup_writes_the_name_and_the_time_zone(tmp_path):
    from metric_layer.scaffold import create_project

    root = create_project(tmp_path / "zoned", zone="America/New_York")
    text = (root / "ml.yml").read_text(encoding="utf-8")
    assert 'name: "zoned"' in text and "timezone: America/New_York" in text and "version: 1" in text
    project = load_project(root)
    assert isinstance(project, Project) and project.timezone == "America/New_York"
    assert (root / ".gitignore").read_text(encoding="utf-8").count("pipeline/models/ingestion/") == 1
    assert (root / "pipeline" / "macros" / "ml_today.sql").exists()
    for name in ("on", "null", "2026-12-18"):  # names YAML would read as something else
        assert load_project(create_project(tmp_path / name)).name == name


def test_names_yaml_reads_otherwise_need_quotes(tmp_path):
    with pytest.raises(FileError, match='Put the name in quotes, like name: "on"'):
        load_project(write_ml(tmp_path, "name: on\n"))
    assert load_project(write_ml(tmp_path / "x", "name: 2026\n")).name == "2026"


# ---- imports ------------------------------------------------------------------------------


def run_python(code: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, encoding="utf-8")


def test_importing_is_cheap():
    done = run_python(
        "import sys, metric_layer, metric_layer.jobs, metric_layer.ranges, metric_layer.files, metric_layer.bundle\n"
        "heavy = [m for m in ('metricflow', 'duckdb', 'pandas', 'dbt') if m in sys.modules]\n"
        "assert not heavy, heavy\n"
        "from metric_layer import model, query\n"
        "assert callable(model) and callable(query)\n"
        "import metric_layer.query_command\n"
        "from metric_layer import query\n"
        "assert callable(query), 'the ml query command shadowed query()'\n"
    )
    assert done.returncode == 0, done.stderr


DRIVERS = ("duckdb", "snowflake")


def imports_a_driver(source: str) -> bool:
    """import duckdb, import os, duckdb, from snowflake import connector,
    importlib.import_module("duckdb"), __import__("snowflake.connector")..."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import) and any(a.name.split(".")[0] in DRIVERS for a in node.names):
            return True
        if isinstance(node, ast.ImportFrom) and node.level == 0 and (node.module or "").split(".")[0] in DRIVERS:
            return True
        if isinstance(node, ast.Call) and any(
            isinstance(arg, ast.Constant) and isinstance(arg.value, str) and arg.value.split(".")[0] in DRIVERS
            for arg in node.args[:1]
        ) and getattr(node.func, "attr", getattr(node.func, "id", "")) in ("import_module", "__import__"):
            return True
    return False


def test_ml_query_leaves_query_for_model_code(project, monkeypatch, capsys):
    """`ml query` runs in this process, and model code still gets the query()
    function, not the command's module (2.0 rule 12). No module may share a name
    with a lazy export."""
    import metric_layer
    from metric_layer import models
    from metric_layer.cli import main

    monkeypatch.chdir(project.root)
    assert main(["query", "gross_adds", "--last", "30"]) == 0
    assert "gross_adds" in capsys.readouterr().out
    assert "metric_layer.query_command" in sys.modules
    from metric_layer import model, query

    assert query is models.query and model is models.model
    package = Path(metric_layer.__file__).parent
    lazy = [name for name in metric_layer.__all__ if not name.startswith("__")]
    assert lazy == ["model", "query"]
    assert [name for name in lazy if (package / f"{name}.py").exists() or (package / name).is_dir()] == []


def test_only_the_warehouse_modules_import_a_database_driver():
    assert imports_a_driver("import os, duckdb") and imports_a_driver("from snowflake import connector")
    assert imports_a_driver("importlib.import_module('duckdb')") and imports_a_driver("__import__('snowflake.connector')")
    assert not imports_a_driver("from .snowflake import x\nfrom metricflow.sql.render.duckdb_renderer import R")
    found = sorted(path.relative_to(SRC).as_posix() for path in SRC.rglob("*.py") if imports_a_driver(path.read_text(encoding="utf-8")))
    assert set(found) <= {"warehouse.py", "rawstore.py"}, found


def test_python_dash_m_runs_the_cli():
    done = subprocess.run([sys.executable, "-m", "metric_layer", "--version"], capture_output=True, text=True, timeout=60, encoding="utf-8")
    assert done.returncode == 0 and done.stdout.strip() == f"ml {__version__}"
    bad = subprocess.run([sys.executable, "-m", "metric_layer", "query"], capture_output=True, text=True, timeout=60, encoding="utf-8")
    assert bad.returncode == 2  # a bad command line


def test_stub_commands_say_they_are_not_built(tmp_path, monkeypatch, capsys):
    from metric_layer.cli import main

    monkeypatch.chdir(tmp_path)
    for argv, words in (
        (["ingest"], "ml ingest isn't built yet"),
        (["run", "daily"], "ml run isn't built yet"),
        (["jobs"], "ml jobs isn't built yet"),
        (["targets"], "ml targets isn't built yet"),
        (["metrics"], "ml metrics isn't built yet"),
        (["dashboards"], "ml dashboards isn't built yet"),
        (["check"], "ml check isn't built yet"),
        (["init"], "ml init isn't built yet"),
        (["setup", "x", "--empty"], "ml setup --empty isn't built yet"),
    ):
        assert main(argv) == 1, argv
        assert words in capsys.readouterr().err
    with pytest.raises(SystemExit) as stopped:
        main(["query", "gross_adds", "--last", "1000"])
    assert stopped.value.code == 2
    with pytest.raises(SystemExit):
        main(["query", "gross_adds", "--last", "3", "--dates", "last_30_days"])


def test_repeated_flags_add_up():
    from metric_layer.cli import parser

    args = parser().parse_args(["build", "--select", "fct_marketing", "--select", "dim_brands", "--exclude", "a", "b"])
    assert args.select == ["fct_marketing", "dim_brands"] and args.exclude == ["a", "b"]
    assert parser().parse_args(["query", "gross_adds", "--by", "a", "--by", "b"]).by == ["a", "b"]
    assert parser().parse_args(["query", "gross_adds"]).by == []
