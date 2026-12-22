"""dbt's tests, freshness, snapshots, other dbt commands and dbt deps (track PP-steps;
contract Part 11, D29.2 to D29.6 and D29.10). The fixture files are in
tests/fixtures/dbt_steps/: three singular tests (one passes, one warns, one fails), a
snapshot stored with the template's macros, and a local dbt package for dbt deps."""

from __future__ import annotations

import json
import re
import shutil
from types import SimpleNamespace
from datetime import datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pytest

from metric_layer import dbtsteps
from metric_layer.cli import main
from metric_layer.files import FileError, ProjectError, UsageError
from metric_layer.project import load_project

FIXTURES = Path(__file__).parent / "fixtures" / "dbt_steps"


def add_tests(project, *names: str) -> None:
    folder = project.pipeline / "tests"
    folder.mkdir(exist_ok=True)
    for name in names:
        shutil.copy(FIXTURES / "tests" / f"{name}.sql", folder / f"{name}.sql")


def add_snapshot(project, name: str = "brands.yml") -> None:
    folder = project.pipeline / "snapshots"
    folder.mkdir(exist_ok=True)
    shutil.copy(FIXTURES / "snapshots" / name, folder / name)


def run(project, monkeypatch, *argv: str) -> int:
    monkeypatch.chdir(project.root)
    return main(list(argv))


def fingerprint(path: Path) -> tuple[int, int]:
    facts = path.stat()
    return facts.st_size, facts.st_mtime_ns


# ---- ml test and ml build --test (D29.2) --------------------------------------------------------


def test_ml_test_runs_on_a_copy_and_reports_each_kind(project_copy, monkeypatch, capsys):
    add_tests(project_copy, "brands_have_names", "few_brands")
    before = fingerprint(project_copy.data / "warehouse.duckdb")
    assert run(project_copy, monkeypatch, "test") == 0
    out = capsys.readouterr().out
    assert f"\n  Testing {project_copy.name} (local · duckdb), the build from " in out
    assert "  ✓ 1 test passed\n  ! 1 warning   few_brands: 2 rows\n\n  Ready.\n" in out
    add_tests(project_copy, "no_brand_one")
    assert run(project_copy, monkeypatch, "test") == 1
    captured = capsys.readouterr()
    assert "  ✗ 1 failed    no_brand_one: 1 row\n" in captured.out
    assert captured.err == "\n  1 test failed. Nothing was changed.\n\n"
    assert run(project_copy, monkeypatch, "test", "--select", "few_brands") == 0  # selectors reach dbt
    assert "  ! 1 warning   few_brands: 2 rows\n" in capsys.readouterr().out
    assert fingerprint(project_copy.data / "warehouse.duckdb") == before  # ml dev's file is untouched
    assert not (project_copy.data / "building" / "test").exists()  # the copy is gone


def test_ml_test_needs_a_build(tmp_path, monkeypatch, capsys):
    from metric_layer.scaffold import create_project

    root = create_project(tmp_path / "fresh", zone="UTC")
    monkeypatch.chdir(root)
    assert main(["test"]) == 1
    assert "Nothing built yet for target local. Run ml build first; ml test checks the current build." in capsys.readouterr().err


def test_build_test_adds_a_step_and_stops_on_a_failure(project_copy, monkeypatch, capsys):
    add_tests(project_copy, "brands_have_names", "few_brands")
    assert run(project_copy, monkeypatch, "build", "--test") == 0
    out = capsys.readouterr().out
    assert "/5  tests        1 passed, 1 warning\n" in out  # then 5/5 exports, the template's (D30.1)
    # The hook itself: a failing test stops the build before its swap.
    add_tests(project_copy, "no_brand_one")
    target = project_copy.target()
    context = dbtsteps._context(project_copy, target, "test", copy_build=True)
    try:
        with pytest.raises(ProjectError) as caught:
            dbtsteps.test_build(project_copy, target, context, print)
    finally:
        dbtsteps._close(context)
    assert str(caught.value) == "1 test failed. The build wasn't swapped in.\nno_brand_one: 1 row"
    before = fingerprint(project_copy.data / "warehouse.duckdb")
    assert run(project_copy, monkeypatch, "build", "--test") == 1  # dbt build's own tests stop it first
    assert "Nothing was changed." in capsys.readouterr().err
    assert fingerprint(project_copy.data / "warehouse.duckdb") == before


def test_steps_record_their_warnings_for_ml_run(project_copy, monkeypatch):
    """step_finished carries each step's warnings (D29.8): ml freshness, ml test and
    ml build --test."""
    add_tests(project_copy, "few_brands")
    no_template_freshness(project_copy)
    write_raw(project_copy, datetime.now(timezone.utc))
    fresh = project_copy.pipeline / "models" / "fresh_sources.yml"
    fresh.write_text(fresh.read_text(encoding="utf-8").replace("{error_after: {count: 2, period: day}}",
                                                               "{warn_after: {count: 2, period: day}}"), encoding="utf-8")
    (project_copy.root / "jobs.yml").write_text(
        "version: 1\njobs:\n  t:\n    steps: [ml freshness, ml test, ml build --test]\n", encoding="utf-8")
    assert run(project_copy, monkeypatch, "run", "t", "--events", "e.jsonl") == 0
    events = [json.loads(line) for line in (project_copy.root / "e.jsonl").read_text(encoding="utf-8").splitlines()]
    finished = [event for event in events if event["event"] == "step_finished"]
    assert len(finished[0]["warnings"]) == 2
    assert "loads_src.items: loaded 30 hours ago · warn after 24 hours" in finished[0]["warnings"]
    assert finished[1]["warnings"] == finished[2]["warnings"] == ["few_brands: 2 rows"]


# Dummy values: nothing in these tests reaches Snowflake.
DUMMY_SNOWFLAKE = {"SNOWFLAKE_ACCOUNT": "a", "SNOWFLAKE_USER": "u", "SNOWFLAKE_ROLE": "r", "SNOWFLAKE_WAREHOUSE": "w",
                   "SNOWFLAKE_DATABASE": "d", "SNOWFLAKE_SCHEMA": "s", "SNOWFLAKE_AUTHENTICATOR": "pat",
                   "SNOWFLAKE_TOKEN": "t"}


def test_on_snowflake_only_commands_that_connect_list_the_raw_schemas(project_copy, monkeypatch, capsys):
    """The context and dbt are stand-ins, so nothing connects. ml dbt ls and parse need
    no connection (D29.5), so they leave the raw schemas unlisted; ml test tests what
    the warehouse holds, with no build on this computer (D29.7: the runner restores none)."""
    for name, value in DUMMY_SNOWFLAKE.items():
        monkeypatch.setenv(name, value)
    listed, ran = [], []
    monkeypatch.setattr(dbtsteps, "write_sources", lambda project, target: listed.append(target.type))
    monkeypatch.setattr(dbtsteps, "_context",
                        lambda project, target, purpose, **kwargs: SimpleNamespace(project=project, target=target))
    monkeypatch.setattr(dbtsteps, "_dbt", lambda context, args, **kwargs: ran.append(args[0]) or dbtsteps._Run(0, []))
    for command in ("ls", "parse"):
        assert run(project_copy, monkeypatch, "dbt", command, "--target", "snowflake") == 0
    assert listed == [] and ran == ["ls", "parse"]
    assert run(project_copy, monkeypatch, "dbt", "compile", "--target", "snowflake") == 0
    assert listed == ["snowflake"]
    assert not project_copy.target("snowflake").build_info.exists()
    assert run(project_copy, monkeypatch, "test", "--target", "snowflake") == 0
    assert ran[-1] == "test" and "No tests here." in capsys.readouterr().out


def test_on_snowflake_the_commands_run_in_place(project_copy, monkeypatch):
    """D23: ml test, freshness, snapshot and dbt run dbt in place, never copied and swapped;
    a snapshot belongs in <SCHEMA>_SNAPSHOTS as D23's names give it. Nothing connects."""
    from metric_layer import warehouse

    for name, value in DUMMY_SNOWFLAKE.items():
        monkeypatch.setenv(name, value)
    asked = []
    monkeypatch.setattr(warehouse, "begin_build", lambda project, target, **kwargs: asked.append(kwargs) or
                        SimpleNamespace(vars={}))
    target = project_copy.target("snowflake")
    dbtsteps._context(project_copy, target, "test", copy_build=False)
    assert asked[0]["atomic"] is False and asked[0]["partial"] is True
    node = {"name": "s", "database": "d", "schema": "S_SNAPSHOTS", "original_file_path": "snapshots/s.yml"}
    manifest = {"nodes": {"snapshot.pipeline.s": node}}
    assert dbtsteps.snapshot_problems(project_copy, target, manifest) == []
    node["schema"] = "S__ML_B1_SNAPSHOTS"  # named from an all-or-nothing build's own schema
    assert "s is stored in d.S__ML_B1_SNAPSHOTS" in dbtsteps.snapshot_problems(project_copy, target, manifest)[0].message


# ---- ml freshness (D29.3, V37) --------------------------------------------------------------------


def no_template_freshness(project) -> None:
    """The template's exchange_rates sets freshness (ingestion/exchange_rates.yml); tests
    of other sources leave it out."""
    path = project.root / "ingestion" / "exchange_rates.yml"
    text = path.read_text(encoding="utf-8")
    cut = re.sub(r"^freshness:.*\n(?:[ \t]+.*\n)*", "", text, flags=re.MULTILINE)
    assert cut != text
    path.write_text(cut, encoding="utf-8")


def write_raw(project, now: datetime) -> None:
    """A raw store with three sources: fresh rows, a dlt load 30 hours ago, a stale one."""
    path = project.data / "raw.duckdb"
    with duckdb.connect(str(path)) as connection:
        for schema in ("fresh_src", "loads_src", "stale_src"):
            connection.execute(f"create schema if not exists {schema}")
        connection.execute("create or replace table fresh_src.events as select ?::timestamp as happened_at",
                           [(now - timedelta(hours=2)).replace(tzinfo=None)])
        connection.execute("create or replace table loads_src.items as select 1 as id")
        connection.execute("create or replace table loads_src._dlt_loads (load_id varchar, schema_name varchar, "
                           "status bigint, inserted_at timestamptz, schema_version_hash varchar)")
        connection.execute("insert into loads_src._dlt_loads values ('1', 'loads_src', 0, ?, 'h'), "
                           "('2', 'loads_src', 1, ?, 'h')", [now - timedelta(hours=30), now])
        connection.execute("create or replace table stale_src.deals as select ?::timestamp as updated_at",
                           [(now - timedelta(days=3)).replace(tzinfo=None)])
    (project.pipeline / "models" / "fresh_sources.yml").write_text("""\
version: 2
sources:
  - name: fresh_src
    database: raw
    tables:
      - name: events
        config:
          freshness: {warn_after: {count: 4, period: day}}
          loaded_at_field: happened_at
  - name: loads_src
    database: raw
    tables:
      - name: items
        config:
          freshness: {warn_after: {count: 24, period: hour}, error_after: {count: 48, period: hour}}
          loaded_at_query: "select max(inserted_at) from raw.loads_src._dlt_loads where status = 0"
  - name: stale_src
    database: raw
    tables:
      - name: deals
        config:
          freshness: {error_after: {count: 2, period: day}}
          loaded_at_field: updated_at
""", encoding="utf-8")


def test_ml_freshness_checks_each_source_and_records_it(project_copy, monkeypatch, capsys):
    no_template_freshness(project_copy)
    write_raw(project_copy, datetime.now(timezone.utc))
    assert run(project_copy, monkeypatch, "freshness") == 1
    captured = capsys.readouterr()
    assert "  Freshness of 3 sources (local · duckdb)\n" in captured.out
    assert "  ✓ fresh_src.events     newest row " in captured.out and "(less than a day old) · warn after 4 days\n" in captured.out
    assert "  ! loads_src.items      loaded 30 hours ago · warn after 24 hours\n" in captured.out
    assert "  ✗ stale_src.deals      newest row " in captured.out and "(3 days old) · error after 2 days\n" in captured.out
    assert captured.err == "\n  1 source is stale. Nothing was changed.\n\n"
    record = json.loads((project_copy.data / "freshness.json").read_text(encoding="utf-8"))
    assert set(record) == {"checked_at", "sources"}
    assert {s["source"]: s["status"] for s in record["sources"]} == {
        "fresh_src.events": "pass", "loads_src.items": "warn", "stale_src.deals": "error"}
    loads = next(s for s in record["sources"] if s["source"] == "loads_src.items")
    assert loads["warn_after"] == {"count": 24, "period": "hour"} and 29 * 3600 < loads["age_seconds"] < 31 * 3600
    assert run(project_copy, monkeypatch, "freshness", "fresh_src", "loads_src") == 0  # warnings exit 0
    assert "1 source is getting stale; none is past its error limit." in capsys.readouterr().out


def test_ml_freshness_without_freshness_settings(project_copy, monkeypatch, capsys):
    no_template_freshness(project_copy)
    assert run(project_copy, monkeypatch, "freshness") == 0
    assert "No source sets freshness, so there is nothing to check." in capsys.readouterr().out


def test_ml_freshness_reads_a_date_column(project_copy, monkeypatch, capsys):
    """The template's freshness column is a DATE, which dbt's freshness takes only as a
    timestamp: the generated sources give it one (to_timestamp(epoch(date)) on DuckDB)."""
    with duckdb.connect(str(project_copy.data / "raw.duckdb")) as connection:  # as if ml ingest had loaded it
        connection.execute("delete from _ml.samples where source = 'exchange_rates'")
        newest = connection.execute("select max(date) from exchange_rates.rates").fetchall()[0][0]
    code = run(project_copy, monkeypatch, "freshness")
    captured = capsys.readouterr()
    assert f" exchange_rates.rates newest row {newest.day} {newest:%b} (" in captured.out  # dbt read the dates
    assert code in (0, 1) and "couldn't" not in captured.out + captured.err


def test_ml_freshness_says_a_source_was_never_loaded(project_copy, monkeypatch, capsys):
    """The built template holds exchange_rates' offline sample: its dates say nothing about
    how fresh the source is, so dbt isn't asked about it."""
    assert run(project_copy, monkeypatch, "freshness") == 1
    captured = capsys.readouterr()
    assert "  ✗ exchange_rates       hasn't been loaded yet\n" in captured.out
    assert captured.err == "\n  exchange_rates hasn't been loaded yet. Run ml ingest.\n\n"
    record = json.loads((project_copy.data / "freshness.json").read_text(encoding="utf-8"))
    assert record["sources"] == [{"source": "exchange_rates", "status": "error", "newest": None, "age_seconds": None,
                                  "warn_after": None, "error_after": None}]


def test_commands_that_parse_the_project_work_before_the_first_build(project_copy, monkeypatch, capfd):
    """After ml ingest and before any build, dbt can parse a model that reads an ingested
    source only once the generated _sources.yml names it: these commands write it from
    the raw store, as ml build does."""
    generated = project_copy.pipeline / "models" / "ingestion"
    shutil.rmtree(generated)
    for name in ("warehouse.duckdb", "semantic_manifest.json", "build.json"):
        (project_copy.data / name).unlink()
    assert run(project_copy, monkeypatch, "freshness") == 1  # the sample: not loaded yet
    assert "exchange_rates hasn't been loaded yet. Run ml ingest." in capfd.readouterr().err
    assert (generated / "_sources.yml").is_file()
    shutil.rmtree(generated)
    assert run(project_copy, monkeypatch, "dbt", "ls", "--resource-type", "source") == 0
    assert "source:pipeline.exchange_rates.rates" in capfd.readouterr().out
    assert (generated / "_sources.yml").is_file()


def test_a_source_without_data_gets_a_note(tmp_path, monkeypatch, capfd):
    from metric_layer.scaffold import create_project

    monkeypatch.chdir(create_project(tmp_path / "fresh", zone="UTC"))
    assert main(["dbt", "ls"]) == 1  # dbt can't parse a model that reads it
    assert ("  · exchange_rates has no data yet, so dbt can't read it. Run ml ingest exchange_rates first, "
            "or ml build to use its offline sample.\n") in capfd.readouterr().err
    assert main(["freshness"]) == 1  # ml freshness says it in its own words, without asking dbt
    err = capfd.readouterr().err
    assert err.endswith("\n  exchange_rates hasn't been loaded yet. Run ml ingest.\n\n") and "dbt" not in err


# ---- ml snapshot (D29.4, V36) ----------------------------------------------------------------------


UNTAKEN_NOTE = "  · brands_snapshot hasn't been taken yet, so its tests didn't run. Run ml snapshot.\n"


def snapshot_rows(project) -> list[tuple]:
    with duckdb.connect(str(project.data / "raw.duckdb"), read_only=True) as connection:
        return connection.execute("select brand_id, brand_name, dbt_valid_to is null "
                                  "from main_snapshots.brands_snapshot order by brand_id, dbt_valid_from").fetchall()


def test_snapshots_live_in_the_raw_store_and_survive_builds(project_copy, monkeypatch, capsys):
    add_snapshot(project_copy)
    assert run(project_copy, monkeypatch, "snapshot") == 0
    out = capsys.readouterr().out
    assert "  Taking snapshots into data/raw.duckdb (local · duckdb)\n" in out
    assert "  ✓ brands_snapshot    5 new versions, 0 closed · " in out
    first = snapshot_rows(project_copy)
    assert len(first) == 5 and all(current for *_, current in first)
    # A brand changes; the next snapshot closes its old version and adds the new one.
    seed = project_copy.pipeline / "seeds" / "sample_brands.csv"
    seed.write_text(seed.read_text(encoding="utf-8").replace("Aurora", "Aurora Two"), encoding="utf-8")
    assert run(project_copy, monkeypatch, "build") == 0  # a build in between keeps the snapshots
    assert snapshot_rows(project_copy) == first
    assert run(project_copy, monkeypatch, "snapshot") == 0
    assert "  ✓ brands_snapshot    1 new version, 1 closed · " in capsys.readouterr().out
    rows = snapshot_rows(project_copy)
    assert len(rows) == 6 and ("Aurora Two" in {name for _, name, _ in rows})
    # Builds never take snapshots, and a model can read one.
    (project_copy.pipeline / "models" / "brand_history.sql").write_text(
        "select * from {{ ref('brands_snapshot') }}", encoding="utf-8")
    assert run(project_copy, monkeypatch, "build") == 0
    assert snapshot_rows(project_copy) == rows


def test_a_snapshot_stored_in_the_warehouse_is_refused(project_copy, monkeypatch, capsys):
    add_snapshot(project_copy)
    path = project_copy.pipeline / "snapshots" / "brands.yml"
    path.write_text(path.read_text(encoding="utf-8").replace("    config:\n", "    config:\n      database: main\n"),
                    encoding="utf-8")
    before = fingerprint(project_copy.data / "raw.duckdb")
    for argv in (["snapshot"], ["build"]):
        assert run(project_copy, monkeypatch, *argv) == 1
        err = capsys.readouterr().err
        assert ("pipeline/snapshots/brands.yml, line 2\n  brands_snapshot is stored in main.main_snapshots, which the "
                "next ml build replaces. Store it with the raw data: leave out its database and schema; "
                "pipeline/dbt_project.yml sets them for every snapshot.") in err
    assert fingerprint(project_copy.data / "raw.duckdb") == before
    # A project whose dbt_project.yml doesn't (ml init's) gets the values to write out.
    config = project_copy.pipeline / "dbt_project.yml"
    config.write_text(config.read_text(encoding="utf-8").split("\n# Snapshots live")[0], encoding="utf-8")
    assert run(project_copy, monkeypatch, "snapshot") == 1
    assert ("Store it with the raw data: database \"{{ 'raw' if target.type == 'duckdb' else target.database }}\", "
            "target_schema \"{{ var('ml_schema', target.schema) }}_snapshots\" (in a SQL snapshot's config: "
            "database=ml_snapshot_database(), target_schema=ml_snapshot_schema()).") in (
        capsys.readouterr().err.replace("\n  ", " "))


def test_a_snapshots_file_is_named_with_slashes_when_dbt_wrote_backslashes(tmp_path):
    """dbt's manifest holds Windows paths as Windows writes them (snapshots\\brands.yml): messages
    name files with / everywhere (Portability run 51066629782)."""
    pipeline = tmp_path / "pipeline"
    (pipeline / "snapshots").mkdir(parents=True)
    (pipeline / "snapshots" / "brands.yml").write_text("snapshots:\n  - name: brands_snapshot\n", encoding="utf-8")
    node = {"name": "brands_snapshot", "original_file_path": "snapshots\\brands.yml"}
    assert dbtsteps._where(SimpleNamespace(pipeline=pipeline), node) == ("pipeline/snapshots/brands.yml", 2)


def test_a_sql_snapshot_uses_the_templates_macros(project_copy, monkeypatch, capsys):
    add_snapshot(project_copy, "channels.sql")
    assert run(project_copy, monkeypatch, "snapshot") == 0
    assert "  ✓ channels_snapshot " in capsys.readouterr().out
    with duckdb.connect(str(project_copy.data / "raw.duckdb"), read_only=True) as connection:
        assert connection.execute("select count(*) from main_snapshots.channels_snapshot").fetchone()[0] > 0


def test_a_build_that_reads_an_untaken_snapshot_stops_before_dbt(project_copy, monkeypatch, capsys):
    add_snapshot(project_copy)
    (project_copy.pipeline / "models" / "brand_history.sql").write_text(
        "select * from {{ ref('brands_snapshot') }}", encoding="utf-8")
    assert run(project_copy, monkeypatch, "build") == 1
    assert "brands_snapshot hasn't been taken yet. Run ml snapshot first.\n  Nothing was changed." in capsys.readouterr().err
    assert run(project_copy, monkeypatch, "snapshot") == 0
    assert run(project_copy, monkeypatch, "build") == 0


def test_ml_test_waits_for_a_snapshot_to_be_taken(project_copy, monkeypatch, capsys):
    """A snapshot's tests read a table only ml snapshot makes: until then ml test leaves
    them out, and says so."""
    add_snapshot(project_copy, "brands_tested.yml")
    assert run(project_copy, monkeypatch, "test") == 0
    assert UNTAKEN_NOTE in capsys.readouterr().out
    assert run(project_copy, monkeypatch, "snapshot") == 0
    capsys.readouterr()
    assert run(project_copy, monkeypatch, "test") == 0
    out = capsys.readouterr().out
    assert "  ✓ 1 test passed\n" in out and "hasn't been taken" not in out


def test_builds_leave_out_the_tests_on_snapshots(project_copy, monkeypatch, capsys):
    """--exclude-resource-type snapshot keeps a snapshot's tests, which read a table no build
    makes: on a fresh clone ml build failed, and ml snapshot of a model needs a build."""
    for name in ("warehouse.duckdb", "semantic_manifest.json", "build.json"):
        (project_copy.data / name).unlink()
    add_snapshot(project_copy, "brands_tested.yml")
    assert run(project_copy, monkeypatch, "build") == 0, capsys.readouterr().err
    capsys.readouterr()
    assert run(project_copy, monkeypatch, "build", "--test") == 0
    assert UNTAKEN_NOTE in capsys.readouterr().out
    assert run(project_copy, monkeypatch, "snapshot") == 0


def test_a_snapshot_of_a_model_needs_a_build(project_copy, monkeypatch, capsys):
    add_snapshot(project_copy)
    for name in ("warehouse.duckdb", "semantic_manifest.json", "build.json"):
        (project_copy.data / name).unlink()
    assert run(project_copy, monkeypatch, "snapshot") == 1
    assert ("brands_snapshot snapshots the model dim_brands, which needs a current build. Run ml build first"
            in capsys.readouterr().err)


def test_a_selected_snapshot_of_a_source_needs_no_build(project_copy, monkeypatch, capsys):
    add_snapshot(project_copy)  # brands_snapshot reads the model dim_brands
    add_snapshot(project_copy, "rates.yml")  # rates_snapshot reads a source
    for name in ("warehouse.duckdb", "semantic_manifest.json", "build.json"):
        (project_copy.data / name).unlink()
    assert run(project_copy, monkeypatch, "snapshot", "--select", "rates_snapshot") == 0
    assert "  ✓ rates_snapshot " in capsys.readouterr().out
    assert run(project_copy, monkeypatch, "snapshot") == 1  # all of them: brands_snapshot needs a build
    assert "brands_snapshot snapshots the model dim_brands, which needs a current build." in capsys.readouterr().err


def test_snapshots_in_yaml_outside_the_snapshots_folder_are_checked(project_copy, monkeypatch, capsys):
    """dbt reads snapshots: from YAML in the model, seed, analysis, macro and test paths too."""
    assert not dbtsteps._snapshot_files(project_copy)
    shutil.copy(FIXTURES / "snapshots" / "brands.yml", project_copy.pipeline / "models" / "brands_snapshot.yml")
    assert dbtsteps._snapshot_files(project_copy)
    (project_copy.pipeline / "models" / "brand_history.sql").write_text(
        "select * from {{ ref('brands_snapshot') }}", encoding="utf-8")
    assert run(project_copy, monkeypatch, "build") == 1
    assert "brands_snapshot hasn't been taken yet. Run ml snapshot first." in capsys.readouterr().err


def test_the_snapshot_output_is_read_from_the_projects_own_profile(project_copy):
    profiles = project_copy.pipeline / "profiles.yml"
    profiles.write_text("another:\n  target: dev\n  outputs:\n    dev: {type: duckdb, path: x.duckdb}\n"
                        + profiles.read_text(encoding="utf-8"), encoding="utf-8")
    dbtsteps._check_output(project_copy, "snapshot")  # the profile dbt_project.yml names has it
    with pytest.raises(ProjectError, match="pipeline/profiles.yml has no `snapshot` output"):
        dbtsteps._check_output(project_copy, "nope")


def test_ml_check_lists_a_misplaced_snapshot(project_copy):
    manifest = {"nodes": {"snapshot.pipeline.s": {"name": "s", "database": "main", "schema": "main_snapshots",
                                                   "original_file_path": "snapshots/s.yml"}}}
    project_copy.target().dbt_manifest.write_text(json.dumps(manifest), encoding="utf-8")
    problems = dbtsteps.check(project_copy)
    assert len(problems) == 1 and isinstance(problems[0], FileError)
    assert problems[0].file == "pipeline/snapshots/s.yml" and "s is stored in main.main_snapshots" in problems[0].message


# ---- ml dbt (D29.5) -------------------------------------------------------------------------------


@pytest.mark.parametrize("command, arguments, expected", [
    ("compile", ["--select", "dim_brands"], ("compile", ["--select", "dim_brands"])),
    ("ls", ["--select", "tag:x", "--resource-type", "model", "--output", "json"],
     ("ls", ["--select", "tag:x", "--resource-type", "model", "--output", "json"])),
    ("list", [], ("ls", [])),
    ("docs", ["generate"], ("docs generate", [])),
    ("parse", [], ("parse", [])),
    ("debug", [], ("debug", [])),
    ("run-operation", ["grant", "--args", '{"role": "BI"}'], ("run-operation", ["grant", "--args", '{"role": "BI"}'])),
])
def test_ml_dbt_runs_the_allowed_commands(command, arguments, expected):
    assert dbtsteps.dbt_command(command, arguments) == expected


@pytest.mark.parametrize("command, arguments, message", [
    ("run", [], "Use ml build: it builds into a copy and swaps it in, so a failure changes nothing."),
    ("build", [], "Use ml build: it builds into a copy and swaps it in, so a failure changes nothing."),
    ("seed", [], "Use ml build: it builds into a copy and swaps it in, so a failure changes nothing."),
    ("snapshot", [], "Use ml snapshot."),
    ("test", [], "Use ml test."),
    ("source", ["freshness"], "Use ml freshness."),
    ("deps", [], "ml build runs dbt deps itself when packages change."),
    ("retry", [], "Use ml run --from-step, or Rerun from step in the cloud."),
    ("show", [], "Use ml query, or the Metrics page's SQL view."),
    ("clone", [], "ml dbt clone isn't available through ml."),
    ("init", [], "ml dbt init isn't available through ml."),
    ("clean", [], "ml dbt clean isn't available through ml."),
    ("docs", ["serve"], "ml dbt docs runs only as ml dbt docs generate."),
    ("compile", ["model_a"], "ml dbt compile takes no names; use --select to choose models."),
    ("compile", ["--output", "json"], "ml dbt compile takes --select and --exclude; --output isn't one of them."),
    ("ls", ["--output", "yaml"], "--output is name, path, json, selector."),
    ("ls", ["--select", "a;b"], '"a;b" isn\'t a dbt selector.'),
    ("run-operation", [], "ml dbt run-operation takes one macro"),
    ("run-operation", ["m", "--args", "[1]"], "--args takes a JSON object of at most 4 KB"),
    ("nope", [], '"nope" isn\'t a dbt command ml runs.'),
])
def test_ml_dbt_refuses_with_the_fix(command, arguments, message):
    with pytest.raises(UsageError) as caught:
        dbtsteps.dbt_command(command, arguments)
    assert str(caught.value).startswith(message)


def test_ml_dbt_runs_dbt_with_the_builds_profile(project_copy, monkeypatch, capsys):
    add_snapshot(project_copy)
    assert run(project_copy, monkeypatch, "dbt", "ls", "--resource-type", "snapshot") == 0
    assert run(project_copy, monkeypatch, "dbt", "compile", "--select", "dim_brands") == 0
    assert (project_copy.dbt_target / "compiled" / "pipeline" / "models" / "dim_brands.sql").is_file()
    assert run(project_copy, monkeypatch, "dbt", "parse") == 0
    assert run(project_copy, monkeypatch, "dbt", "debug") == 0  # dbt debug takes no --target-path
    assert run(project_copy, monkeypatch, "dbt", "run-operation", "anything") == 1
    assert ("run-operation changes the warehouse outside a build, and the next ml build replaces the file. "
            "Use an on-run-end hook in dbt_project.yml instead.") in capsys.readouterr().err
    assert run(project_copy, monkeypatch, "dbt", "run") == 2
    assert run(project_copy, monkeypatch, "dbt", "compile", "--target", "nope") == 1  # ml's --target, after dbt's arguments
    assert not (project_copy.data / "building" / "dbt").exists()


@pytest.mark.parametrize("argv", [["test"], ["freshness"], ["snapshot"], ["dbt", "parse"], ["run", "build"]])
def test_commands_that_run_the_projects_code_may_fetch_parts(project_copy, monkeypatch, argv):
    """D21.4: they load the project with fetch_parts=True, as ml build does."""
    from metric_layer import project as project_module

    asked = []

    def find_project(start=None, fetch_parts=False):
        asked.append(fetch_parts)
        raise ProjectError("Stopped after loading the project.")

    monkeypatch.setattr(project_module, "find_project", find_project)
    assert run(project_copy, monkeypatch, *argv) == 1
    assert asked == [True]


# ---- dbt deps (D29.6) ------------------------------------------------------------------------------


def test_dbt_deps_runs_when_the_packages_change(project_copy, monkeypatch, capsys):
    package = project_copy.root / "local_package"
    shutil.copytree(FIXTURES / "local_package", package)
    (project_copy.pipeline / "packages.yml").write_text(f"packages:\n  - local: {package.as_posix()}\n", encoding="utf-8")
    assert dbtsteps.deps_needed(project_copy)
    assert run(project_copy, monkeypatch, "build") == 0
    assert "  · dbt deps: 1 package (local_package) · " in capsys.readouterr().out
    assert (project_copy.pipeline / "dbt_packages" / "local_package").exists()
    assert not dbtsteps.deps_needed(project_copy)
    assert run(project_copy, monkeypatch, "build") == 0
    assert "dbt deps" not in capsys.readouterr().out  # installed and unchanged: no second run
    lock = project_copy.pipeline / "package-lock.yml"
    lock.write_text(lock.read_text(encoding="utf-8"), encoding="utf-8")  # the lock file changes
    assert dbtsteps.deps_needed(project_copy)
    assert run(project_copy, monkeypatch, "build") == 0
    assert "  · dbt deps: 1 package (local_package) · " in capsys.readouterr().out


def test_a_failed_dbt_deps_runs_again_next_time(project_copy, monkeypatch):
    (project_copy.pipeline / "packages.yml").write_text("packages:\n  - local: ../local_package\n", encoding="utf-8")
    installed = project_copy.pipeline / "dbt_packages"

    def failing(context, args, **kwargs):
        installed.mkdir(exist_ok=True)  # dbt deps empties and remakes the folder before it installs
        return dbtsteps._Run(1, ["Couldn't reach the package index"])

    monkeypatch.setattr(dbtsteps, "_dbt", failing)
    with pytest.raises(ProjectError, match="dbt deps failed"):
        dbtsteps.ensure_deps(SimpleNamespace(project=project_copy), print)
    assert not installed.exists() and dbtsteps.deps_needed(project_copy)


def test_no_dbt_command_reads_a_partial_parse_file(project_copy, monkeypatch, capsys):
    """dbt's partial parsing can count a changed metric twice. Builds delete its file
    before their first dbt command, but hook 2's parse runs before that, and ml test,
    freshness, snapshot and dbt run outside builds: each deletes it too."""
    add_snapshot(project_copy)  # so hook 2 parses
    assert run(project_copy, monkeypatch, "build") == 0
    metrics = project_copy.pipeline / "models" / "metrics.yml"
    text = metrics.read_text(encoding="utf-8")
    anchor = "        config: {meta: {format: currency}}\n\n  - name: dim_brands"
    assert anchor in text
    metrics.write_text(text.replace(anchor, "        config: {meta: {format: currency}}\n      - {name: billings_check, "
                                    "label: Billings check, type: simple, agg: sum, expr: gross_billings}\n"
                                    "\n  - name: dim_brands"), encoding="utf-8")
    assert run(project_copy, monkeypatch, "build") == 0, capsys.readouterr().err
    model = project_copy.pipeline / "models" / "fct_marketing.sql"
    assert run(project_copy, monkeypatch, "test") == 0
    model.write_text(model.read_text(encoding="utf-8") + "-- an edit\n", encoding="utf-8")
    assert run(project_copy, monkeypatch, "test") == 0, capsys.readouterr().err


def test_a_project_without_packages_never_runs_deps(project_copy):
    assert not dbtsteps.deps_needed(project_copy)
    (project_copy.pipeline / "packages.yml").write_text("packages: []\n", encoding="utf-8")
    assert not dbtsteps.deps_needed(project_copy)


# ---- jobs ---------------------------------------------------------------------------------------


def test_a_job_checks_freshness_then_builds_tested(project_copy, monkeypatch, capsys):
    """D29.11's job, less ml ingest (which needs the network): freshness, then a tested build."""
    no_template_freshness(project_copy)
    write_raw(project_copy, datetime.now(timezone.utc))
    (project_copy.pipeline / "models" / "fresh_sources.yml").write_text(
        (project_copy.pipeline / "models" / "fresh_sources.yml").read_text(encoding="utf-8")
        .replace("error_after: {count: 2, period: day}", "warn_after: {count: 2, period: day}"), encoding="utf-8")
    add_tests(project_copy, "brands_have_names", "few_brands")
    (project_copy.root / "jobs.yml").write_text("version: 1\njobs:\n  daily:\n    steps: [ml freshness, ml build --test]\n",
                                                encoding="utf-8")
    assert run(project_copy, monkeypatch, "run", "daily") == 0
    out = capsys.readouterr().out
    assert "  ── 1/2  ml freshness\n" in out and "  ! loads_src.items      loaded 30 hours ago" in out
    assert "  ── 2/2  ml build --test\n" in out and "/5  tests        1 passed, 1 warning\n" in out
