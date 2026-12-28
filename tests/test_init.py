"""`ml init`: ml beside a dbt project people already have (init.py, existing.py, dbtprofile.py).

Most tests share `shop`, one project with what real ones have, built once: raw tables in the
project's own DuckDB file, a table a model names outright, a snapshot, a Parquet file, a local
package, vars, a custom schema, target.name, several outputs, both of dbt's metric formats, an
export and a metric that doesn't work. Its files are compared byte by byte afterwards.
"""

from __future__ import annotations

import hashlib
import json
import os
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from metric_layer import cli, dbtprofile, existing, init
from metric_layer.files import FileError, ProjectError
from metric_layer.project import load_project


@pytest.fixture(autouse=True)
def no_profile_of_ours(tmp_path_factory, monkeypatch):
    """~/.dbt/profiles.yml on the computer running the tests is never read."""
    home = tmp_path_factory.mktemp("home")
    for name in ("Roaming", "Local"):  # as every Windows home has: Snowflake's connector looks for its settings there
        (home / "AppData" / name).mkdir(parents=True)
    for name in ("HOME", "USERPROFILE"):
        monkeypatch.setenv(name, str(home))
    for name in ("DBT_PROFILES_DIR", "DBT_PROFILE", "DBT_TARGET"):
        monkeypatch.delenv(name, raising=False)
    return home


def ml(folder: Path, *argv: str, capsys=None) -> tuple[int, str]:
    """Runs one ml command in a folder: (exit code, everything it printed)."""
    before = Path.cwd()
    os.chdir(folder)
    try:
        code = cli.main(list(argv))
    finally:
        os.chdir(before)
    if capsys is None:
        return code, ""
    said = capsys.readouterr()
    return code, said.out + said.err


def write(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    return root


def contents(root: Path) -> dict[str, str]:
    """Every file under a folder with its hash."""
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(root.rglob("*")) if path.is_file()}


SPINE = "select cast(range as date) as date_day from range(date '2026-01-01', date '2027-01-01', interval 1 day)\n"
SPINE_YML = ("models:\n  - name: metricflow_time_spine\n    time_spine: {standard_granularity_column: date_day}\n"
             "    columns: [{name: date_day, granularity: day}]\n")
PROFILE = "shop:\n  target: dev\n  outputs:\n    dev: {type: duckdb, path: shop.duckdb}\n"
PROJECT = "name: shop\nversion: '1.0.0'\nprofile: shop\n"

SHOP = {
    "dbt_project.yml": PROJECT + "vars:\n  shop: {smallest: 0}\nmodels:\n  shop:\n    marts: {+schema: marts, +materialized: table}\n",
    "profiles.yml": (
        "shop:\n  target: dev\n  outputs:\n"
        "    dev:\n      type: duckdb\n      path: \"{{ env_var('SHOP_DB', 'shop.duckdb') }}\"\n      threads: 2\n"
        "      settings: {memory_limit: 1GB, s3_secret_access_key: hunter2}\n"
        "    prod: {type: bigquery, project: acme, dataset: shop}\n"
    ),
    "packages.yml": "packages:\n  - local: ../shared\n",
    "models/staging/sources.yml": (
        "sources:\n"
        "  - name: app\n    schema: raw\n    tables: [{name: orders}]\n"
        "  - name: files\n    config: {meta: {external_location: \"read_parquet('exports/{name}.parquet')\"}}\n"
        "    tables: [{name: refunds}]\n"
    ),
    # a source, a var given with --vars, target.name and a macro of the package
    "models/staging/stg_orders.sql": (
        "select order_id, customer_id, cast(ordered_at as date) as ordered_on, {{ shared.dollars('cents') }} as amount,\n"
        "  '{{ target.name }}' as built_for\n"
        "from {{ source('app', 'orders') }} where cents >= {{ var('smallest') }}\n"
    ),
    # a table no source declares, and a snapshot
    "models/marts/customers.sql": (
        "select c.customer_id, c.country, s.plan from raw.customers c\n"
        "join {{ ref('plans_snapshot') }} s on s.customer_id = c.customer_id and s.dbt_valid_to is null\n"
    ),
    "models/staging/staging.yml": "models:\n  - name: stg_orders\n    columns: [{name: order_id, data_tests: [unique, not_null]}]\n",
    "models/marts/orders.sql": "select * from {{ ref('stg_orders') }}\n",
    # a view that reads a file whenever it's queried
    "models/refunds.sql": "{{ config(materialized='view') }}\nselect refund_id, cast(refunded_on as date) as refunded_on, amount "
                          "from {{ source('files', 'refunds') }}\n",
    "models/metricflow_time_spine.sql": SPINE,
    # dbt's format since 1.12
    "models/metrics.yml": SPINE_YML + (
        "  - name: orders\n    semantic_model: {enabled: true}\n    agg_time_dimension: ordered_on\n    columns:\n"
        "      - {name: order_id, entity: {type: primary, name: order}}\n"
        "      - {name: customer_id, entity: {type: foreign, name: customer}}\n"
        "      - {name: ordered_on, granularity: day, dimension: {type: time}}\n"
        "    metrics:\n"
        "      - {name: revenue, label: Revenue, type: simple, agg: sum, expr: amount}\n"
        "      - {name: orders, label: Orders, type: simple, agg: count, expr: order_id}\n"
        "      - {name: old_total, label: Old total, type: simple, agg: sum, expr: amount_that_went_away}\n"
        "  - name: customers\n    semantic_model: {enabled: true}\n    columns:\n"
        "      - {name: customer_id, entity: {type: primary, name: customer}}\n"
        "      - {name: country, dimension: {type: categorical}}\n"
        "      - {name: plan, dimension: {type: categorical}}\n"
    ),
    # and the older one, in the same project
    "models/refunds.yml": (
        "semantic_models:\n  - name: refunds\n    model: ref('refunds')\n    defaults: {agg_time_dimension: refunded_on}\n"
        "    entities: [{name: refund, type: primary, expr: refund_id}]\n"
        "    dimensions: [{name: refunded_on, type: time, type_params: {time_granularity: day}}]\n"
        "    measures: [{name: refunded, agg: sum, expr: amount}]\n"
        "metrics:\n"
        "  - {name: refunded_amount, label: Refunded, type: simple, type_params: {measure: refunded}}\n"
        "  - {name: refund_rate, label: Refund rate, type: ratio, type_params: {numerator: refunded_amount, denominator: revenue}}\n"
        "  - {name: old_share, label: Old share, type: ratio, type_params: {numerator: old_total, denominator: revenue}}\n"
        "saved_queries:\n  - name: weekly\n    query_params: {metrics: [revenue], group_by: [\"TimeDimension('metric_time', 'week')\"]}\n"
        "    exports: [{name: weekly_revenue, config: {export_as: table}}, {name: Bad-Name, config: {export_as: table}}]\n"
        "  - name: old\n    query_params: {metrics: [old_total], group_by: [\"TimeDimension('metric_time', 'week')\"]}\n"
        "    exports: [{name: weekly_old, config: {export_as: table}}]\n"
    ),
    "snapshots/plans.yml": (
        "snapshots:\n  - name: plans_snapshot\n    relation: source('app', 'orders')\n"
        "    config: {schema: snapshots, unique_key: customer_id, strategy: check, check_cols: all}\n"
    ),
}
SHARED = {
    "dbt_project.yml": "name: shared\nversion: '1.0.0'\n",
    "macros/dollars.sql": "{% macro dollars(column) %}({{ column }} / 100.0){% endmacro %}\n",
}


def shop_files(root: Path) -> Path:
    """The shop's dbt project in root/shop, with its database, its Parquet file and its package."""
    import duckdb

    write(root / "shared", SHARED)
    folder = write(root / "shop", SHOP)
    (folder / "exports").mkdir()
    with duckdb.connect(str(folder / "shop.duckdb")) as connection:
        for statement in (
            "create schema raw",
            "create schema main_snapshots",
            "create table raw.orders as select * from (values (1, 10, timestamp '2026-12-01 09:00', 2000),"
            " (2, 11, timestamp '2026-12-02 10:00', 3500), (3, 10, timestamp '2026-12-18 08:00', 1500),"
            " (4, 11, timestamp '2026-12-18 09:00', 5)) t(order_id, customer_id, ordered_at, cents)",
            "create table raw.customers as select * from (values (10, 'Italy'), (11, 'France')) t(customer_id, country)",
            "create table main_snapshots.plans_snapshot as select * from (values (10, 'free', timestamp '2026-12-05'),"
            " (10, 'pro', null), (11, 'free', null)) t(customer_id, plan, dbt_valid_to)",
            "create table main.weekly_revenue as select 1 as from_their_own_dbt",
            f"copy (select 1 as refund_id, date '2026-12-03' as refunded_on, 7.0 as amount) "
            f"to '{(folder / 'exports' / 'refunds.parquet').as_posix()}' (format parquet)",
        ):
            connection.execute(statement)
    return folder


@pytest.fixture(scope="module")
def shop(tmp_path_factory):
    """The shop after ml init --dashboards and ml build, with what each said."""
    import contextlib
    import io

    patch = pytest.MonkeyPatch()
    patch.setenv("HOME", str(tmp_path_factory.mktemp("home")))
    patch.setenv("USERPROFILE", os.environ["HOME"])
    patch.setenv("ML_TODAY", "2026-12-18")
    try:
        folder = shop_files(tmp_path_factory.mktemp("adopted"))
        before = contents(folder.parent)
        said = {}
        for name, argv in (("init", ["init", "--dashboards", "--vars", "{smallest: 100}"]), ("build", ["build"]),
                           ("test", ["test"]), ("again", ["build", "--test"])):
            heard = io.StringIO()
            with contextlib.redirect_stdout(heard), contextlib.redirect_stderr(heard):
                code, _ = ml(folder, *argv)
            said[name] = (code, heard.getvalue())
        yield Namespace(folder=folder, before=before, said=said)
    finally:
        patch.undo()


def test_init_and_build_work_on_a_real_shape_of_project(shop):
    assert shop.said["init"][0] == 0, shop.said["init"][1]
    assert shop.said["build"][0] == 0, shop.said["build"][1]
    assert shop.said["test"][0] == 0, shop.said["test"][1]
    assert shop.said["again"][0] == 0, shop.said["again"][1]  # over the first build, with dbt's tests


def test_nothing_of_theirs_changes(shop):
    after = contents(shop.folder.parent)
    assert {name: after.get(name) for name in shop.before} == shop.before
    ours = {"shop/ml.yml", "shop/dashboards/overview.yml"}
    new = {name for name in after if name not in shop.before and not name.startswith(("shop/data/", "shop/dbt_packages/"))}
    assert new == ours  # and no package-lock.yml, which dbt deps makes when there is none
    assert not (shop.folder / "target").exists() and not (shop.folder / "logs").exists()


def test_every_file_is_named_before_it_is_written(shop):
    said = shop.said["init"][1]
    listed = said.split("Writing, and changing nothing else:")[1].split("✓ written")[0]
    assert [line.split()[0] for line in listed.strip().splitlines()] == ["ml.yml", "data/.gitignore", "dashboards/overview.yml"]
    assert (shop.folder / "data" / ".gitignore").read_text(encoding="utf-8").endswith("*\n")


def test_ml_yml_says_what_the_profile_says_without_its_secret(shop):
    text = (shop.folder / "ml.yml").read_text(encoding="utf-8")
    config = yaml.safe_load(text)
    assert config["pipeline"] == "./" and config["profiles"] == "generate"
    assert config["dbt"] == {"target": "dev", "vars": {"smallest": 100}}
    assert config["warehouse"] == {"type": "duckdb", "path": "data/warehouse.duckdb", "threads": 2,
                                   "sources_from": "shop.duckdb", "settings": {"memory_limit": "1GB"}}
    assert "hunter2" not in text + shop.said["init"][1]
    assert "Left out of ml.yml, because it may be a secret: settings.s3_secret_access_key." in shop.said["init"][1]
    for path in (shop.folder / "data").rglob("*"):
        if path.is_file():
            assert b"hunter2" not in path.read_bytes(), path


def rows(folder: Path, sql: str) -> list[tuple]:
    import duckdb

    with duckdb.connect(str(folder / "data" / "warehouse.duckdb"), read_only=True) as connection:
        return connection.execute(sql).fetchall()


def test_the_build_reads_their_tables_and_keeps_their_names(shop):
    assert "reading 3 tables from shop.duckdb, which ml never writes to" in shop.said["build"][1]
    # the var, the macro of the package, target.name and the custom schema
    assert rows(shop.folder, "select order_id, amount, built_for from main_marts.orders order by 1") == [
        (1, 20.0, "dev"), (2, 35.0, "dev"), (3, 15.0, "dev")]
    # a table no source declares, and the snapshot
    assert rows(shop.folder, "select customer_id, country, plan from main_marts.customers order by 1") == [
        (10, "Italy", "pro"), (11, "France", "free")]


def test_a_view_over_a_file_is_kept_as_a_table(shop):
    assert "refunds reads data outside ml's file, so ml keeps it as a table" in shop.said["build"][1]
    assert rows(shop.folder, "select table_name from duckdb_tables() where table_name like 'refunds%'") == [("refunds",)]
    assert rows(shop.folder, "select amount from main.refunds") == [(7.0,)]


def test_metrics_that_do_not_work_are_left_out_by_name(shop):
    said = shop.said["build"][1]
    assert "! 2 metrics don't work, so ml leaves them out. The other 4 are served." in said
    assert "old_total (models/metrics.yml):" in said and "old_share (models/refunds.yml):" in said
    assert "4 metrics run, 1 dashboard valid" in said
    built = json.loads((shop.folder / "data" / "build.json").read_text(encoding="utf-8"))
    assert {m["name"]: m["format"] for m in built["metrics"]} == {
        "revenue": "currency", "orders": "count", "refunded_amount": "currency", "refund_rate": "percent"}


def test_an_export_ml_cannot_write_is_left_out_and_the_rest_are_written(shop):
    said = shop.said["build"][1]
    assert "the export Bad-Name is left out" in said
    assert "1 table: main.weekly_revenue (2 rows)" in said


def test_their_metrics_answer(shop, capsys):
    code, said = ml(shop.folder, "query", "revenue", "orders", "--by", "customer__country", "--order=-revenue",
                    "--format", "json", capsys=capsys)
    assert code == 0, said
    assert sorted((row["customer__country"], row["revenue"], row["orders"]) for row in json.loads(said)["rows"]) == [
        ("France", 35, 1), ("Italy", 35, 2)]


def test_the_first_dashboard_is_checked_by_the_build(shop):
    text = (shop.folder / "dashboards" / "overview.yml").read_text(encoding="utf-8")
    dashboard = yaml.safe_load(text)
    assert dashboard["version"] == 2 and dashboard["dates"] == {"default": "all"}
    assert [block["stat"] for block in dashboard["blocks"] if "stat" in block] == ["revenue", "orders", "refund_rate", "refunded_amount"]
    assert {"bar": "revenue", "by": "customer__country"} in dashboard["blocks"]


def test_a_dashboard_with_a_metric_ml_left_out_says_so(shop, capsys):
    extra = write(shop.folder, {"dashboards/old.yml": "version: 2\ntitle: Old\nblocks:\n  - stat: old_total\n"}) / "dashboards" / "old.yml"
    try:
        code, said = ml(shop.folder, "build", capsys=capsys)
    finally:
        extra.unlink()
    assert code == 1
    assert "dashboards/old.yml, line 4" in said and "old_total is one of the metrics ml left out, because it doesn't work." in said


def test_a_metric_is_tried_on_their_data_before_it_goes_on_the_dashboard(no_metrics, capsys):
    ml(no_metrics, "init", "--yes", capsys=capsys)
    (no_metrics / "ml.yml").unlink()
    metrics = no_metrics / "models" / "ml_metrics.yml"
    metrics.write_text(metrics.read_text(encoding="utf-8").replace("expr: amount", "expr: amount_gone"), encoding="utf-8")
    code, said = ml(no_metrics, "init", "--dashboards", capsys=capsys)
    assert code == 0 and "your first dashboard: orders\n" in said, said


def test_snapshots_stay_with_their_own_dbt(shop, capsys):
    code, said = ml(shop.folder, "snapshot", capsys=capsys)
    assert code == 1
    assert "The snapshots of a dbt project you already had stay with your own dbt" in said


def test_init_again_refuses(shop, capsys):
    code, said = ml(shop.folder, "init", capsys=capsys)
    assert code == 1
    assert "ml.yml already exists, so this project is set up." in said


def test_ml_dev_watches_what_dbt_reads(shop):
    from metric_layer.devserver import events

    project = load_project(shop.folder)
    places = events.moved_pipeline(project)
    found = events.snapshot(project.root, (), places)
    assert {"pipeline/models/marts/orders.sql", "pipeline/dbt_project.yml", "dashboards/overview.yml", "ml.yml"} <= set(found)
    assert not [name for name in found if "shop.duckdb" in name or "exports" in name or "dbt_packages" in name]


def test_the_page_opens_the_files_of_a_metric_and_a_model(shop, monkeypatch):
    from metric_layer import catalog
    from metric_layer.devserver import app
    from metric_layer.workspace import Workspace

    project = load_project(shop.folder)
    workspace = Workspace.for_project(project, project.target(env={}), locked=True)
    try:
        found = app._file_for(SimpleNamespace(project=project, workspace=workspace), {"metric": "refunded_amount"})
        opened = []
        monkeypatch.setattr(app, "_editor", opened.append)
        catalog.open_model(workspace, "orders")
        assert opened == [shop.folder.resolve() / "models" / "marts" / "orders.sql"]
    finally:
        workspace.close()
    assert found == shop.folder.resolve() / "models" / "refunds.yml" and found.is_file()


# ---- the small fixture: its own seeds, nothing to read elsewhere ----------------------------------


def test_the_fixture_project(existing_dbt, capsys):
    before = contents(existing_dbt)
    code, said = ml(existing_dbt, "init", capsys=capsys)
    assert code == 0, said
    assert "✓ dbt project   2 models, 1 semantic model, 2 metrics" in said
    assert "DuckDB, shop.duckdb (profile shop, output dev)" in said
    assert "sources_from" not in (existing_dbt / "ml.yml").read_text(encoding="utf-8")  # nothing there to read
    code, said = ml(existing_dbt, "build", capsys=capsys)
    assert code == 0, said
    assert "2 metrics run" in said
    code, said = ml(existing_dbt, "query", "revenue", capsys=capsys)
    assert code == 0 and "$70" in said
    after = contents(existing_dbt)
    assert {name: after[name] for name in before} == before


def test_from_the_folder_above_and_with_names_taken(existing_dbt, capsys):
    root = existing_dbt.parent / "repo"
    root.mkdir()
    existing_dbt.rename(root / "transform")
    write(root, {"data/orders.csv": "a\n1\n", "ingestion/load.py": "print('theirs')\n"})
    code, said = ml(root, "init", capsys=capsys)
    assert code == 0, said
    assert "Your project already uses data/ and ingestion/ here, so ml's files go in ml/." in said
    assert "Next: cd ml, then ml build" in said
    assert yaml.safe_load((root / "ml" / "ml.yml").read_text(encoding="utf-8"))["pipeline"] == "../transform"
    code, said = ml(root / "ml", "build", capsys=capsys)
    assert code == 0, said
    assert contents(root / "data").keys() == {"orders.csv"}
    code, said = ml(root, "init", capsys=capsys)
    assert code == 1 and "ml/ml.yml already exists" in said


def test_a_table_that_is_not_there_is_named_before_and_during_the_build(tmp_path, capsys):
    folder = shop_files(tmp_path)
    (folder / "shop.duckdb").unlink()
    code, said = ml(folder, "init", capsys=capsys)
    assert code == 0, said
    assert "Before ml build:" in said and "Your models read 2 tables that aren't in shop.duckdb" in said
    code, said = ml(folder, "build", capsys=capsys)
    assert code == 1
    assert "Your models read 2 tables that aren't in shop.duckdb: main_snapshots.plans_snapshot and raw.orders." in said
    assert "Nothing was changed." in said


def test_models_written_to_files_go_to_mls_folder(existing_dbt, capsys):
    write(existing_dbt, {
        "models/exported.sql": "{{ config(materialized='external') }}\nselect * from {{ ref('fct_orders') }}\n",
        "models/named.sql": "{{ config(materialized='external', location='named.csv', format='csv') }}\nselect 1 as one\n",
        "exported.parquet": "theirs, from their own dbt\n"})
    assert ml(existing_dbt, "init", capsys=capsys)[0] == 0
    code, said = ml(existing_dbt, "build", capsys=capsys)
    assert code == 0, said
    assert (existing_dbt / "exported.parquet").read_text(encoding="utf-8") == "theirs, from their own dbt\n"
    assert (existing_dbt / "data" / "dbt" / "external" / "exported.parquet").is_file()
    assert "! named writes the file named.csv, as it does with your own dbt" in said


# ---- what the review found: their data, their secrets, their files, and shapes that didn't build --------


ONE_METRIC = {
    "dbt_project.yml": PROJECT + "models: {shop: {+materialized: table}}\n",
    "models/metricflow_time_spine.sql": SPINE,
    "models/sales.sql": "select * from {{ source('app', 'orders') }}\n",
    "models/metrics.yml": SPINE_YML + (
        "  - name: sales\n    semantic_model: {enabled: true}\n    agg_time_dimension: ordered_on\n    columns:\n"
        "      - {name: order_id, entity: {type: primary, name: order}}\n"
        "      - {name: ordered_on, granularity: day, dimension: {type: time}}\n"
        "    metrics: [{name: revenue, type: simple, agg: sum, expr: amount}]\n"
        "sources:\n  - {name: app, schema: raw, tables: [{name: orders}]}\n"),
}


def one_metric(root: Path, database: str, output: str = "", **more: str) -> Path:
    """A project with one metric, on raw.orders in its own DuckDB file."""
    import duckdb

    folder = write(root / "one", {**ONE_METRIC, "profiles.yml": (
        f"shop:\n  target: dev\n  outputs:\n    dev:\n      type: duckdb\n      path: {database}\n{output}"), **more})
    (folder / database).parent.mkdir(parents=True, exist_ok=True)
    with duckdb.connect(str(folder / database)) as connection:
        connection.execute("create schema raw")
        connection.execute("create table raw.orders as select range as order_id, date '2026-12-01' + cast(range as integer) as ordered_on,"
                           " 2.5 as amount from range(10)")
    return folder


def built(folder: Path, capsys, *options: str) -> str:
    """What ml init and ml build say, both having worked, with the metric's total checked."""
    code, first = ml(folder, "init", *options, capsys=capsys)
    assert code == 0, first
    home = folder / "ml" if (folder / "ml").is_dir() else folder
    code, second = ml(home, "build", capsys=capsys)
    assert code == 0, first + second
    code, asked = ml(home, "query", "revenue", "--format", "json", capsys=capsys)
    assert code == 0 and json.loads(asked)["rows"][0]["revenue"] == 25, asked
    return first + second


def test_their_database_where_ml_would_build_its_own(tmp_path, capsys):
    folder = one_metric(tmp_path, "data/warehouse.duckdb")
    theirs = (folder / "data" / "warehouse.duckdb").read_bytes()
    said = built(folder, capsys)
    assert "Your project already uses data/ here, so ml's files go in ml/." in said
    assert (folder / "data" / "warehouse.duckdb").read_bytes() == theirs


def test_their_database_there_only_later(tmp_path):
    folder = write(tmp_path / "one", {**ONE_METRIC, "profiles.yml": PROFILE.replace("shop.duckdb", "data/warehouse.duckdb")})
    found = init.their_databases(folder, profile_of(folder))
    assert init.find_home(folder, found) == (folder / "ml", ["data/"])


def test_a_build_never_writes_the_file_it_reads(tmp_path, capsys):
    folder = one_metric(tmp_path, "data/warehouse.duckdb")
    theirs = (folder / "data" / "warehouse.duckdb").read_bytes()
    write(folder, {"ml.yml": "pipeline: ./\nprofiles: generate\nwarehouse: {sources_from: data/warehouse.duckdb}\n"})
    code, said = ml(folder, "build", capsys=capsys)
    assert code == 1 and "sources_from names the file ml builds, data/warehouse.duckdb, so a build would replace your data." in said
    assert (folder / "data" / "warehouse.duckdb").read_bytes() == theirs


@pytest.mark.parametrize("database", ["jaffle-shop.duckdb", "shop.dev.duckdb", "order.duckdb", "warehouse.duckdb"])
def test_any_file_name(tmp_path, database, capsys):
    built(one_metric(tmp_path, database), capsys)


def test_attached_databases_and_extensions_as_people_write_them(tmp_path, capsys):
    import duckdb

    folder = one_metric(tmp_path, "shop.duckdb", (
        "      extensions: [json, {name: parquet, repo: core}]\n"
        "      attach:\n        - {path: raw.duckdb, alias: raw_store, options: {read_only: false}}\n"))
    duckdb.connect(str(folder / "raw.duckdb")).close()
    ml(folder, "init", capsys=capsys)
    project = load_project(folder)
    target = project.target(env={})
    assert target.settings["extensions"] == ["json", {"name": "parquet", "repo": "core"}]
    assert existing.attachments(project, target)[0] == {"path": "raw.duckdb", "alias": "raw_store", "options": {}, "read_only": True}


def test_a_project_that_names_no_profile(tmp_path, capsys):
    folder = one_metric(tmp_path, "shop.duckdb", **{"dbt_project.yml": "name: shop\nversion: '1.0.0'\n"})
    code, said = ml(folder, "init", capsys=capsys)
    assert code == 1 and "dbt_project.yml has no profile:" in said
    built(folder, capsys, "--profile", "shop")


def test_hooks_that_set_up_the_connection_are_there_for_views_too(tmp_path, capsys):
    folder = one_metric(tmp_path, "shop.duckdb", **{
        "dbt_project.yml": PROJECT + "on-run-start: \"attach if not exists 'crm.duckdb' as crm (read_only)\"\n",
        "models/sales.sql": "select o.* from {{ source('app', 'orders') }} o where exists (select 1 from crm.people)\n"})
    import duckdb

    with duckdb.connect(str(folder / "crm.duckdb")) as connection:
        connection.execute("create table people as select 1 as person_id")
    assert "sales reads data outside ml's file, so ml keeps it as a table" in built(folder, capsys)


def test_a_time_spine_that_is_a_view_of_their_calendar(tmp_path, capsys):
    folder = one_metric(tmp_path, "shop.duckdb", **{
        "models/metricflow_time_spine.sql": "{{ config(materialized='view') }}\nselect date_day from raw.calendar\n",
        "models/more.yml": "metrics:\n  - {name: running, type: cumulative, input_metric: revenue}\n"})
    import duckdb

    with duckdb.connect(str(folder / "shop.duckdb")) as connection:
        connection.execute(f"create table raw.calendar as {SPINE}")
    said = built(folder, capsys)
    assert "2 metrics run" in said and "metricflow_time_spine reads data outside ml's file" in said


def test_a_seed_with_the_name_of_a_folder_of_models_and_its_tests(tmp_path, capsys):
    folder = write(tmp_path / "seeds", {
        **{name: text for name, text in ONE_METRIC.items() if name != "models/sales.sql"},
        "models/orders/sales.sql": ONE_METRIC["models/sales.sql"],
        "seeds/orders.csv": "order_id,ordered_on,amount\n1,2026-12-01,20\n2,2026-12-02,5\n",
        "seeds/seeds.yml": "seeds:\n  - name: orders\n    config: {schema: raw}\n    columns: [{name: order_id, data_tests: [unique]}]\n",
        "macros/schema.sql": "{% macro generate_schema_name(name, node) %}{{ name or target.schema }}{% endmacro %}\n"})
    assert "2 models, 1 sample table, 1 test" in built(folder, capsys, "--duckdb")
    write(folder, {"seeds/orders.csv": "order_id,ordered_on,amount\n1,2026-12-01,20\n1,2026-12-02,5\n"})
    code, said = ml(folder, "build", capsys=capsys)
    assert code == 1 and "unique_orders_order_id" in said


def test_an_ephemeral_model_with_the_name_of_a_table_of_theirs(tmp_path, capsys):
    built(one_metric(tmp_path, "shop.duckdb", **{
        "models/orders.sql": "{{ config(materialized='ephemeral', schema='raw') }}\nselect 1 as one\n",
        "macros/schema.sql": "{% macro generate_schema_name(name, node) %}{{ name or target.schema }}{% endmacro %}\n"}), capsys)


def test_generated_models_go_where_dbt_reads_and_never_in_a_folder_of_theirs(tmp_path, capsys):
    files = {name.replace("models/", "transform/"): text for name, text in ONE_METRIC.items()}
    files["dbt_project.yml"] = PROJECT + "model-paths: [transform]\nmodels: {shop: {+materialized: table}}\n"
    folder = one_metric(tmp_path, "shop.duckdb", **files, **{"transform/predictions/.gitkeep": "", "transform/ingestion/mine.sql": "select 1 as one\n"})
    import shutil

    shutil.rmtree(folder / "models")
    built(folder, capsys)
    assert (folder / "transform" / "predictions" / ".gitkeep").is_file() and (folder / "transform" / "ingestion" / "mine.sql").is_file()
    write(folder, {"predictions/predictions.yml": (
        "version: 1\npredictions:\n  predicted_revenue: {metric: revenue, grain: day, horizon: 2, holdout: 2, method: recent_average}\n")})
    code, said = ml(folder, "build", capsys=capsys)
    assert code == 0 and "2 metrics run" in said, said
    assert (folder / "transform" / "ml_generated" / "predictions" / "fct_predicted_revenue.sql").is_file()
    (folder / "predictions" / "predictions.yml").unlink()
    assert ml(folder, "build", capsys=capsys)[0] == 0
    assert not (folder / "transform" / "ml_generated").exists()


def test_packages_they_installed_stay_when_the_list_is_newer(tmp_path, capsys):
    folder = shop_files(tmp_path)
    write(folder, {"dbt_packages/shared/dbt_project.yml": SHARED["dbt_project.yml"],
                   "dbt_packages/shared/macros/dollars.sql": SHARED["macros/dollars.sql"], "dbt_packages/shared/mine.txt": "kept\n"})
    os.utime(folder / "dbt_packages", (1, 1))
    code, said = ml(folder, "init", capsys=capsys)
    assert code == 0 and "dbt deps" not in said, said
    assert (folder / "dbt_packages" / "shared" / "mine.txt").is_file()


def test_ml_snapshot_never_touches_their_snapshots(tmp_path, capsys):
    folder = one_metric(tmp_path, "shop.duckdb", "      attach: [{path: raw.duckdb, alias: raw}]\n", **{"snapshots/s.yml": (
        "snapshots:\n  - name: orders_snapshot\n    relation: ref('sales')\n"
        "    config: {database: raw, schema: snaps, unique_key: order_id, strategy: check, check_cols: all}\n")})
    import duckdb

    duckdb.connect(str(folder / "raw.duckdb")).close()
    theirs = (folder / "raw.duckdb").read_bytes()
    write(folder, {"ml.yml": "pipeline: ./\nprofiles: generate\nwarehouse:\n  sources_from: shop.duckdb\n"
                             "  profile: {attach: [{path: raw.duckdb, alias: raw}]}\n"})
    code, said = ml(folder, "snapshot", capsys=capsys)
    assert code == 1 and "take them with your own dbt snapshot" in said
    assert (folder / "raw.duckdb").read_bytes() == theirs


HIDDEN = ("lit3ral", "44444444", "acc0unt", "encrypt3d", "Bear3r", "m0therduck", "s1gned", "plug1n")


def test_no_secret_of_a_profile_reaches_a_file_or_the_screen(tmp_path, capsys):
    folder = one_metric(tmp_path, "shop.duckdb", (
        "      settings: {s3_secret_access_key: \"{{ env_var('S3K', 'lit3ral') }}\", http_proxy_password: 44444444,"
        " azure_storage_connection_string: AccountKey=acc0unt, s3_region: eu-west-1}\n"
        "      attach:\n        - {path: 'https://x/a.duckdb?sig=s1gned', alias: signed}\n"
        "        - {path: b.duckdb, alias: b, options: {encryption_key: encrypt3d}}\n"
        "        - {path: 'md:crm?motherduck_token=m0therduck', alias: crm}\n"
        "      filesystems: [{fs: abfs, account_key: acc0unt, client_kwargs: {extra_http_headers: {Authorization: Bearer Bear3r}}}]\n"
        "      plugins: [{module: custom, config: {how_to_get_in: plug1n}}]\n"))
    plan = init.Plan(home=folder, folder=folder, config={}, profile=profile_of(folder))
    text = init.config_text(plan, "UTC")
    assert not [word for word in HIDDEN if word in text], text
    assert "s3_region: eu-west-1" in text
    assert {"settings.s3_secret_access_key", "settings.http_proxy_password", "settings.azure_storage_connection_string", "attach.path",
            "attach.options.encryption_key", "filesystems.account_key", "plugins.config.how_to_get_in"} <= set(plan.left_out)


def test_what_a_variable_holds_is_not_printed_in_dbt_s_errors(tmp_path, monkeypatch, capsys):
    folder = one_metric(tmp_path, "shop.duckdb", "      attach: [{path: \"{{ env_var('CRM_DSN') }}\", alias: crm}]\n")
    monkeypatch.setenv("CRM_DSN", "/nowhere/crm.duckdb?token=ENVSECRET9")
    monkeypatch.delenv("PYTHONWARNDEFAULTENCODING", raising=False)  # CI's own: dbt's warnings would push its error out of sight
    code, said = ml(folder, "init", capsys=capsys)
    assert code == 0 and "ENVSECRET9" not in said, said
    code, said = ml(folder, "build", capsys=capsys)
    assert code == 1 and "$CRM_DSN" in said and "ENVSECRET9" not in said


@pytest.mark.parametrize("shown", [
    "/nowhere/crm.duckdb?token=ENVSECRET9", "C:\\nowhere\\crm.duckdb?token=ENVSECRET9", "'C:\\\\nowhere\\\\crm.duckdb?token=ENVSECRET9'"])
def test_a_variables_value_is_hidden_however_windows_writes_it(monkeypatch, shown):
    monkeypatch.setenv("CRM_DSN", "/nowhere/crm.duckdb?token=ENVSECRET9")
    target = SimpleNamespace(settings={"profile": {"attach": [{"path": "{{ env_var('CRM_DSN') }}"}]}})
    said = existing.masked(SimpleNamespace(project=SimpleNamespace(adopted=True), target=target), f"IO Error: Cannot open {shown}")
    assert "ENVSECRET9" not in said and "nowhere" not in said and "$CRM_DSN" in said, said


def test_first_metrics_have_names_dbt_takes(tmp_path, monkeypatch, capsys):
    import duckdb

    query = ("select range as \"Order ID\", date '2026-12-01' + cast(range % 9 as integer) as \"OrderDate\", 2.5 as \"Amount\","
             " case when range % 2 = 0 then 'a' else 'b' end as quarter, case when range % 2 = 0 then 'c' else 'd' end as \"order\" from range(40)")
    folder = write(tmp_path / "odd", {"dbt_project.yml": PROJECT, "profiles.yml": PROFILE, "models/fct_orders.sql": query})
    with duckdb.connect(str(folder / "shop.duckdb")) as connection:
        connection.execute(f"create table fct_orders as {query}")
    code, said = ml(folder, "init", "--yes", capsys=capsys)
    assert code == 0, said
    code, said = ml(folder, "build", capsys=capsys)
    assert code == 0 and "2 metrics run" in said, said
    code, said = ml(folder, "query", "total_amount", "--by", "order__order_quarter", "order__order_2", capsys=capsys)
    assert code == 0 and "$50" in said, said


def test_a_suggestion_dbt_refuses_is_taken_back(no_metrics, monkeypatch, capsys):
    monkeypatch.setattr(init, "semantic_text", lambda table: ("semantic_models: [{name: Not Allowed}]\n", ["x"]))
    before = contents(no_metrics)
    code, said = ml(no_metrics, "init", "--yes", capsys=capsys)
    assert code == 1 and "dbt can't read this project" in said
    assert contents(no_metrics) == before


# ---- the two gaps ----------------------------------------------------------------------------------


@pytest.fixture
def no_spine(existing_dbt) -> Path:
    (existing_dbt / "models" / "metricflow_time_spine.sql").unlink()
    metrics = existing_dbt / "models" / "metrics.yml"
    text = metrics.read_text(encoding="utf-8")
    start, end = text.index("  - name: metricflow_time_spine"), text.index("  - name: fct_orders")
    metrics.write_text(text[:start] + text[end:], encoding="utf-8")
    return existing_dbt


def answer(monkeypatch, *answers: str) -> list[str]:
    """Answers ml's questions as someone at a terminal would, and keeps them."""
    asked, left = [], list(answers)
    monkeypatch.setattr("sys.stdin", type("Terminal", (), {"isatty": lambda self: True})())
    monkeypatch.setattr("builtins.input", lambda question: (asked.append(question), left.pop(0))[1])
    return asked


@pytest.mark.parametrize("answers", [None, "", "n", "no"])
def test_without_a_yes_no_time_spine_is_written(no_spine, answers, monkeypatch, capsys):
    if answers is not None:
        answer(monkeypatch, answers)
    before = contents(no_spine)
    code, said = ml(no_spine, "init", capsys=capsys)
    assert code == 1
    assert "Your project has metrics but no time spine" in said and "models/metricflow_time_spine.sql" in said
    assert "Nothing was written." in said
    assert contents(no_spine) == before


def test_a_time_spine_on_a_yes(no_spine, monkeypatch, capsys):
    asked = answer(monkeypatch, "y")
    before = contents(no_spine)
    code, said = ml(no_spine, "init", capsys=capsys)
    assert code == 0, said
    assert len(asked) == 1
    assert {name for name in contents(no_spine) if name not in before} == {
        "ml.yml", "data/.gitignore", "models/metricflow_time_spine.sql", "models/metricflow_time_spine.yml"}
    code, said = ml(no_spine, "build", capsys=capsys)
    assert code == 0, said


def test_a_time_spine_never_overwrites(no_spine, capsys):
    write(no_spine, {"models/metricflow_time_spine.yml": "# mine\n"})
    code, said = ml(no_spine, "init", "--yes", capsys=capsys)
    assert code == 1
    assert "models/metricflow_time_spine.yml already exists, and ml init never overwrites a file." in said
    assert not (no_spine / "models" / "metricflow_time_spine.sql").exists() and not (no_spine / "ml.yml").exists()


@pytest.fixture
def no_metrics(tmp_path) -> Path:
    """Models built once by the project's own dbt, and no metrics."""
    import duckdb

    folder = write(tmp_path / "plain", {
        "dbt_project.yml": PROJECT, "profiles.yml": PROFILE,
        "models/stg_orders.sql": "select 1 as order_id, date '2026-12-01' as ordered_on\n",
        "models/fct_orders.sql": (
            "select range as order_id, date '2026-12-01' + cast(range % 9 as integer) as ordered_on, 2.5 as amount,\n"
            "  case when range % 2 = 0 then 'web' else 'shop' end as channel from range(40)\n"),
        "models/visits.sql": "select range as visit_id, timestamp '2026-12-01' as seen_at from range(5)\n",
        "models/schema.yml": "models:\n  - name: fct_orders\n    description: Mine.\n",
    })
    with duckdb.connect(str(folder / "shop.duckdb")) as connection:
        for name in ("stg_orders", "fct_orders", "visits"):
            connection.execute(f"create table {name} as {(folder / 'models' / f'{name}.sql').read_text(encoding='utf-8')}")
    return folder


def test_first_metrics_on_a_yes(no_metrics, monkeypatch, capsys):
    asked = answer(monkeypatch, "visits", "fct_orders", "yes")  # looks at another model, then comes back
    code, said = ml(no_metrics, "init", "--dashboards", capsys=capsys)
    assert code == 0, said
    assert len(asked) == 3 and "or another model: visits" in asked[0]
    assert "orders and total_amount, from fct_orders by ordered_on" in said
    text = (no_metrics / "models" / "ml_metrics.yml").read_text(encoding="utf-8")
    model = yaml.safe_load(text)["semantic_models"][0]
    assert model["entities"] == [{"name": "order", "type": "primary", "expr": "order_id"}]
    assert [d["name"] for d in model["dimensions"]] == ["ordered_on", "channel"]
    code, said = ml(no_metrics, "build", capsys=capsys)
    assert code == 0, said
    code, said = ml(no_metrics, "query", "orders", "total_amount", capsys=capsys)
    assert "40" in said and "$100" in said


def test_first_metrics_need_a_yes(no_metrics, capsys):
    before = contents(no_metrics)
    code, said = ml(no_metrics, "init", capsys=capsys)
    assert code == 1
    assert "Your project has 3 models but no metrics yet" in said and "Nothing was written." in said
    assert contents(no_metrics) == before


def test_no_metrics_and_no_columns_to_see(no_metrics, capsys):
    (no_metrics / "shop.duckdb").unlink()
    code, said = ml(no_metrics, "init", "--yes", capsys=capsys)
    assert code == 1
    assert "it can't see the columns of your models. Run dbt build once" in said and "Nothing was written." in said


# ---- packages, versions, variables ------------------------------------------------------------------


def test_their_lock_file_comes_back_as_it_was(tmp_path, capsys):
    folder = shop_files(tmp_path)
    write(folder, {"package-lock.yml": "# written by another dbt\npackages:\n  - local: ../shared\n    name: shared\nsha1_hash: abc\n"})
    before = contents(folder)
    code, said = ml(folder, "init", capsys=capsys)
    assert code == 0, said
    assert "Running dbt deps, which fills dbt_packages/" in said
    after = contents(folder)
    assert {name: after[name] for name in before} == before


def test_a_project_that_asks_for_another_dbt(existing_dbt, capsys):
    path = existing_dbt / "dbt_project.yml"
    path.write_text(path.read_text(encoding="utf-8") + "require-dbt-version: '>=2.0.0'\n", encoding="utf-8")
    code, said = ml(existing_dbt, "init", capsys=capsys)
    assert code == 0, said
    assert "! your project asks for dbt >=2.0.0; ml runs dbt 1." in said
    assert load_project(existing_dbt).dbt["version_check"] is False
    code, said = ml(existing_dbt, "build", capsys=capsys)
    assert code == 0, said


def test_a_variable_the_project_needs(existing_dbt, monkeypatch, capsys):
    model = existing_dbt / "models" / "fct_orders.sql"
    model.write_text(model.read_text(encoding="utf-8") + "where amount > {{ env_var('SMALLEST_ORDER') }} and amount < {{ var('largest') }}\n",
                     encoding="utf-8")
    code, said = ml(existing_dbt, "init", capsys=capsys)
    assert code == 1 and "Your dbt project reads the variable SMALLEST_ORDER, which isn't set here." in said
    monkeypatch.setenv("SMALLEST_ORDER", "1")
    code, said = ml(existing_dbt, "init", capsys=capsys)
    assert code == 0 and "Your models read the var largest, which has no value. Give it one in ml.yml" in said
    code, said = ml(existing_dbt, "build", capsys=capsys)
    assert code == 1 and "Give the var largest a value in ml.yml, like:" in said
    (existing_dbt / "ml.yml").unlink()
    code, said = ml(existing_dbt, "init", "--vars", "{largest: 30}", capsys=capsys)
    assert code == 0 and "no value" not in said, said


def test_yaml_only_a_newer_dbt_takes_gets_a_plain_sentence(existing_dbt, capsys):
    metrics = existing_dbt / "models" / "metrics.yml"
    text = metrics.read_text(encoding="utf-8")
    metrics.write_text(text + ("metrics:\n  - name: both\n    type: derived\n    expr: r\n"
                               "    input_metrics: [{name: revenue, alias: r, fill_nulls_with: 0}]\n"), encoding="utf-8")
    code, said = ml(existing_dbt, "init", capsys=capsys)
    assert code == 1
    assert "models/metrics.yml" in said and "The metric both: input_metrics isn't written the way dbt 1." in said
    assert "it may use a setting that dbt 1 doesn't have" in said
    metrics.write_text(text.replace("expr: amount}", "expr: \"{{ cents('amount') }}\"}"), encoding="utf-8")
    write(existing_dbt, {"macros/cents.sql": "{% macro cents(c) %}{{ c }}{% endmacro %}\n"})
    code, said = ml(existing_dbt, "init", capsys=capsys)
    assert code == 1
    assert "models/metrics.yml, line 13" in said and "This YAML calls the macro cents. dbt 1." in said


def test_mistakes_in_the_metrics_are_listed_without_dbt_s_warnings(existing_dbt, capsys):
    metrics = existing_dbt / "models" / "metrics.yml"
    metrics.write_text(metrics.read_text(encoding="utf-8").replace("agg_time_dimension: ordered_on", "agg_time_dimension: gone"),
                       encoding="utf-8")
    code, said = ml(existing_dbt, "init", capsys=capsys)
    assert code == 1
    assert "in the semantic models and metrics:" in said and "gone" in said
    assert "Encountered an error" not in said and "WARNING" not in said


def test_a_project_dbt_cannot_read(existing_dbt, capsys):
    (existing_dbt / "models" / "fct_orders.sql").write_text("select * from {{ ref('nothing') }}\n", encoding="utf-8")
    code, said = ml(existing_dbt, "init", capsys=capsys)
    assert code == 1
    assert "dbt can't read this project, so ml can't either. dbt says:" in said and "'nothing' which was not found" in said
    assert not (existing_dbt / "ml.yml").exists()


def test_seeds_that_stand_in_for_sources_load_first(tmp_path, capsys):
    """Jaffle Shop's shape: the sources are seeds, behind a variable."""
    folder = write(tmp_path / "jaffle", {
        "dbt_project.yml": PROJECT + "seeds:\n  shop:\n    +schema: raw\n    +enabled: \"{{ var('load', false) }}\"\n",
        "seeds/raw_orders.csv": "order_id,ordered_on,amount\n1,2026-12-01,20\n2,2026-12-02,35\n",
        "models/sources.yml": "sources:\n  - {name: shop, schema: main_raw, tables: [{name: raw_orders}]}\n",
        "models/orders.sql": "{{ config(materialized='table') }}\nselect * from {{ source('shop', 'raw_orders') }}\n",
        "models/metricflow_time_spine.sql": SPINE,
        "models/metrics.yml": SPINE_YML + (
            "  - name: orders\n    semantic_model: {enabled: true}\n    agg_time_dimension: ordered_on\n    columns:\n"
            "      - {name: order_id, entity: {type: primary, name: order}}\n"
            "      - {name: ordered_on, granularity: day, dimension: {type: time}}\n"
            "    metrics: [{name: revenue, type: simple, agg: sum, expr: amount}]\n"),
    })
    code, said = ml(folder, "init", capsys=capsys)  # and no profiles.yml anywhere
    assert code == 1 and "If the project can run on DuckDB, a file on this computer, run ml init --duckdb." in said
    code, said = ml(folder, "init", "--duckdb", capsys=capsys)
    assert code == 0, said
    assert "This project has seeds with that name, turned off." in said
    (folder / "ml.yml").unlink()
    code, said = ml(folder, "init", "--duckdb", "--vars", "{load: true}", capsys=capsys)
    assert code == 0 and "Before ml build" not in said, said
    code, said = ml(folder, "build", capsys=capsys)
    assert code == 0, said
    assert "2 models, 1 sample table" in said


# ---- where, and which profile -------------------------------------------------------------------------


def test_other_commands_point_to_ml_init(existing_dbt, capsys):
    code, said = ml(existing_dbt, "build", capsys=capsys)
    assert code == 1 and "This is a dbt project without an ml.yml. Run ml init to use ml with it." in said


def test_no_project_several_and_inside_one(tmp_path, existing_dbt, capsys):
    empty = tmp_path / "empty"  # of dbt projects: a really empty folder gets a new one (test_new_project.py)
    write(empty, {"notes.txt": "ours"})
    code, said = ml(empty, "init", capsys=capsys)
    assert code == 1 and "there's no dbt project in it (no dbt_project.yml)." in said and "ml init NAME" in said
    write(empty, {"a/dbt_project.yml": PROJECT, "b/dbt_project.yml": PROJECT})
    code, said = ml(empty, "init", capsys=capsys)
    assert code == 1 and "There are 2 dbt projects here: a and b. Name one: ml init a" in said
    write(empty, {"notes/a.txt": "ours"})
    code, said = ml(empty, "init", "notes", capsys=capsys)
    assert code == 1 and "There's no dbt_project.yml in notes, and it isn't an empty folder." in said
    code, said = ml(existing_dbt / "models", "init", capsys=capsys)
    assert code == 1 and "The dbt project is in" in said


def profile_of(folder: Path, **options):
    return dbtprofile.load(folder, dbtprofile.dbt_project(folder), options.pop("env", {}), **options)


def test_profiles_are_found_as_dbt_finds_them(tmp_path, no_profile_of_ours):
    folder = write(tmp_path / "p", {"dbt_project.yml": PROJECT})
    write(no_profile_of_ours, {".dbt/profiles.yml": PROFILE.replace("shop.duckdb", "home.duckdb")})
    assert profile_of(folder).values["path"] == "home.duckdb"
    write(folder, {"profiles.yml": PROFILE})
    assert profile_of(folder).values["path"] == "shop.duckdb"
    other = write(tmp_path / "other", {"profiles.yml": PROFILE.replace("shop.duckdb", "other.duckdb")})
    assert profile_of(folder, env={"DBT_PROFILES_DIR": str(other)}).values["path"] == "other.duckdb"
    with pytest.raises(ProjectError, match="There's no profiles.yml in"):
        profile_of(folder, profiles_dir=str(tmp_path / "nowhere"))


SEVERAL = """\
shop:
  target: "{{ env_var('SHOP_TARGET', 'warehouse') }}"
  outputs:
    warehouse: {type: bigquery, project: acme, dataset: shop, keyfile: "{{ env_var('KEYFILE') }}"}
    laptop: {type: duckdb, path: shop.duckdb}
    lake: {type: duckdb, path: "md:shop"}
reports:
  outputs:
    only: {type: postgres, host: localhost, password: hunter2}
"""


def test_an_adapter_ml_does_not_support_gets_a_plain_sentence(tmp_path, capsys):
    folder = write(tmp_path / "p", {"dbt_project.yml": PROJECT, "profiles.yml": SEVERAL})
    code, said = ml(folder, "init", capsys=capsys)  # KEYFILE isn't set, and doesn't matter
    assert code == 1
    assert ("This dbt project builds in BigQuery (profile shop, output warehouse). ml works with DuckDB and Snowflake; "
            "BigQuery isn't supported yet.") in said
    assert "to use it, run ml init --target laptop." in said
    code, said = ml(folder, "init", "--profile", "reports", capsys=capsys)
    assert code == 1 and "builds in Postgres (profile reports, output only)" in said and "ml init --duckdb" in said
    assert "hunter2" not in said
    code, said = ml(folder, "init", "--target", "lake", capsys=capsys)
    assert code == 1 and "MotherDuck, which ml can't read yet" in said
    code, said = ml(folder, "init", "--target", "laptob", capsys=capsys)
    assert code == 1 and "no output named laptob. It has warehouse, laptop and lake. Did you mean laptop?" in said
    code, said = ml(folder, "init", "--profile", "shops", capsys=capsys)
    assert code == 1 and "has no profile named shops" in said and "Did you mean shop?" in said
    assert not (folder / "ml.yml").exists()
    assert profile_of(folder, env={"SHOP_TARGET": "laptop"}).output == "laptop"


def test_a_missing_variable_is_named_without_anything_else(tmp_path):
    folder = write(tmp_path / "p", {"dbt_project.yml": PROJECT, "profiles.yml": PROFILE.replace(
        "shop.duckdb", "\"{{ env_var('SHOP_DB') }}\"")})
    with pytest.raises(dbtprofile.MissingVariable, match="reads the variable SHOP_DB, which isn't set here"):
        profile_of(folder)
    assert profile_of(folder, env={"SHOP_DB": "x.duckdb"}).values["path"] == "x.duckdb"


@pytest.mark.parametrize("key, value, secret", [
    ("password", "hunter2", True), ("s3_secret_access_key", "abc", True), ("token", "abc", True), ("private_key", "abc", True),
    ("password", "{{ env_var('PW') }}", False), ("max_tokens", 100, False), ("threads", 4, False), ("path", "a.duckdb", False),
    ("path", "postgresql://me:pw@host/db", True), ("path", "dbname=x password=y host=z", True), ("s3_region", "us-east-1", False),
    ("start_date", "2024-01-01", False), ("password", "{{ env_var('PW', 'hunter2') }}", True), ("password", "{{ env_var('PW', '') }}", False),
    ("path", "{{ env_var('DB', '../shop.duckdb') }}", False), ("password", 44444444, True), ("threads", "{{ env_var('N', 4) | int }}", False),
    ("azure_storage_connection_string", "x", True), ("account_key", "x", True), ("encryption_key", "x", True), ("Authorization", "Bearer x", True),
    ("path", "md:crm?motherduck_token=x", True), ("path", "https://x.blob.core.windows.net/a.duckdb?sv=1&sig=abc", True), ("token", "", False), ("password", "pre{{ env_var('PW') }}", True),
])
def test_what_looks_like_a_secret(key, value, secret):
    assert dbtprofile.looks_secret(key, value) is secret


# ---- ml.yml -----------------------------------------------------------------------------------------------


@pytest.mark.parametrize("text, line, message", [
    ("profiles: generate\ndbt: dev\n", 2, "dbt is a mapping"),
    ("dbt:\n  vars: {a: 1}\n", 1, "dbt: needs profiles: generate"),
    ("profiles: generate\ndbt:\n  vars:\n    ml_today: 2026-01-01\n", 4, "ml sets ml_today itself"),
    ("profiles: generate\ndbt:\n  vars:\n    api_token: abc\n", 4, "Don't write secrets in ml.yml: vars.api_token"),
    ("profiles: generate\ndbt:\n  version_check: maybe\n", 3, "version_check must be true or false"),
    ("profiles: generate\ndbt:\n  targets: dev\n", 3, "Did you mean target?"),
    ("warehouse:\n  settings:\n    s3_secret_access_key: abc\n", 3, "Don't write secrets in ml.yml"),
    ("warehouse:\n  profile:\n    path: x.duckdb\n", 3, "path goes under warehouse: itself"),
    ("warehouse:\n  profile:\n    secrets: [{type: s3, secret: abc}]\n", 3, "Read it from a variable"),
    ("warehouse:\n  sources_from: 3\n", 2, "sources_from is your own DuckDB file"),
])
def test_mistakes_in_the_new_settings_name_their_line(tmp_path, text, line, message):
    write(tmp_path, {"ml.yml": text})
    with pytest.raises(FileError, match=message.replace("(", r"\(")) as error:
        load_project(tmp_path)
    assert error.value.line == line


def plan_for(tmp_path, output: str, config: str = PROJECT, env=None) -> init.Plan:
    folder = write(tmp_path / "p", {"dbt_project.yml": config, "profiles.yml": f"shop:\n  target: dev\n  outputs:\n    dev:\n{output}"})
    return init.Plan(home=folder, folder=folder, config=dbtprofile.dbt_project(folder), profile=profile_of(folder, env=env or {}))


def test_a_snowflake_profile(tmp_path, monkeypatch):
    monkeypatch.delenv("SNOWFLAKE_PRIVATE_KEY_PATH", raising=False)
    plan = plan_for(tmp_path, (
        "      type: snowflake\n      account: acme-analytics\n      user: \"{{ env_var('SF_USER') }}\"\n"
        "      role: \"{{ env_var('SNOWFLAKE_ROLE', 'ANALYST') }}\"\n      warehouse: WH\n      database: ANALYTICS\n"
        "      schema: DBT_FRANK\n      threads: 12\n      private_key_path: \"{{ env_var('SF_KEY') }}\"\n"
        "      private_key_passphrase: hunter2\n"))
    text = init.config_text(plan, "UTC")
    assert "hunter2" not in text and "ANALYST" not in text
    write(plan.home, {"ml.yml": text})
    project = load_project(plan.home)
    target = project.target(env={"SNOWFLAKE_USER": "frank"})
    assert target.type == "snowflake" and target.schema == "DBT_FRANK_ML"  # never the schema their own dbt builds
    assert {k: target.settings[k] for k in ("account", "user", "warehouse", "database", "threads", "authenticator")} == {
        "account": "acme-analytics", "user": "frank", "warehouse": "WH", "database": "ANALYTICS", "threads": 12, "authenticator": "key_pair"}
    assert dict(plan.exports) == {"SNOWFLAKE_USER": '"$SF_USER"', "SNOWFLAKE_PRIVATE_KEY_PATH": '"$SF_KEY"',
                                  "SNOWFLAKE_PRIVATE_KEY_PASSPHRASE": "its passphrase"}


@pytest.mark.snowflake
def test_a_snowflake_project_is_read_without_signing_in(existing_dbt, monkeypatch, capsys):
    pytest.importorskip("dbt.adapters.snowflake")
    for name in [name for name in os.environ if name.startswith("SNOWFLAKE_")]:
        monkeypatch.delenv(name)
    (existing_dbt / "models" / "metricflow_time_spine.sql").write_text("select current_date as date_day\n", encoding="utf-8")
    write(existing_dbt, {"profiles.yml": (
        "shop:\n  target: dev\n  outputs:\n    dev: {type: snowflake, account: acme, user: frank, role: R, warehouse: W,"
        " database: ANALYTICS, schema: DBT_FRANK, password: \"{{ env_var('DBT_PASSWORD') }}\"}\n")})
    code, said = ml(existing_dbt, "init", "--dashboards", capsys=capsys)  # DBT_PASSWORD isn't set, and isn't needed yet
    assert code == 0, said
    assert "Snowflake, ANALYTICS (profile shop, output dev)" in said
    assert 'export SNOWFLAKE_PASSWORD="$DBT_PASSWORD"' in said
    assert "into the schema DBT_FRANK_ML" in said
    config = yaml.safe_load((existing_dbt / "ml.yml").read_text(encoding="utf-8"))
    assert config["target"] == "snowflake" and config["targets"]["snowflake"]["authenticator"] == "password"


def test_a_snowflake_profile_that_signs_in_through_the_browser(tmp_path):
    plan = plan_for(tmp_path, "      {type: snowflake, account: a, user: u, database: D, schema: S, warehouse: W, authenticator: externalbrowser}\n")
    text = init.config_text(plan, "UTC")
    assert "authenticator: key_pair" in text
    assert "signs in through the browser, which ml can't do yet" in plan.notes[0]


def test_the_rest_of_a_duckdb_profile_goes_to_dbt(tmp_path):
    plan = plan_for(tmp_path, (
        "      type: duckdb\n      path: \":memory:\"\n      database: lake\n      schema: analytics\n      extensions: [httpfs]\n"
        "      attach:\n        - {path: \"{{ env_var('LAKE_DB') }}\", alias: lake}\n        - {path: ../crm.duckdb, alias: crm}\n"
        "      secrets:\n        - {type: s3, key_id: \"{{ env_var('S3_ID') }}\", secret: hunter2}\n"),
        env={"LAKE_DB": str(tmp_path / "lake.duckdb"), "S3_ID": "x"})
    init._own_database(plan, plan.home)
    text = init.config_text(plan, "UTC")
    assert "hunter2" not in text and plan.left_out == ["secrets.secret"]
    write(plan.home, {"ml.yml": text})
    settings = load_project(plan.home).target(env={}).settings
    assert settings["sources_from"] == "{{ env_var('LAKE_DB') }}"  # the file it builds into, wherever it is attached
    assert settings["extensions"] == ["httpfs"]
    assert settings["profile"] == {"schema": "analytics", "attach": [{"path": "../crm.duckdb", "alias": "crm"}],
                                   "secrets": [{"type": "s3", "key_id": "{{ env_var('S3_ID') }}"}]}


def test_dbt_gets_every_other_database_read_only(tmp_path):
    folder = write(tmp_path / "p", {"dbt_project.yml": PROJECT, "ml.yml": (
        "profiles: generate\nwarehouse:\n  sources_from: warehouse.duckdb\n  profile:\n    attach: [{path: crm.duckdb, alias: crm}]\n")})
    import duckdb

    duckdb.connect(str(folder / "warehouse.duckdb")).close()
    project = load_project(folder)
    found = existing.attachments(project, project.target(env={}))
    assert [entry["alias"] for entry in found] == ["crm", '"warehouse_dbt"']  # ml's own file is called warehouse
    assert all(entry["read_only"] is True for entry in found)


@pytest.mark.parametrize("name, kind, agg, expr, found", [
    ("revenue", "simple", "sum", "amount", "currency"), ("orders", "simple", "count", "order_id", None),
    ("refund_rate", "ratio", None, None, "percent"), ("food_revenue_pct", "ratio", None, None, "percent"),
    ("margin_pct", "derived", None, "(a - b) * 100 / a", "number"), ("revenue_growth_mom", "derived", None, "a / b", "number"),
    ("average_order_value", "derived", None, "revenue / orders", "currency"), ("orders_per_customer", "ratio", None, None, "number"),
    ("lifetime_orders", "simple", "sum", "n", None), ("median_revenue", "simple", "percentile", "amount", "currency"),
    ("paying_customers", "simple", "count_distinct", "id", None), ("sessions", "simple", "sum", "1", None),
])
def test_number_formats_from_names(name, kind, agg, expr, found):
    assert existing.guess_format(name, kind, agg, expr) == found


def test_their_own_format_wins():
    manifest = {"metrics": [{"name": "revenue", "type": "simple", "type_params": {}, "config": {"meta": {"format": "number"}}}]}
    assert existing.add_formats(manifest) is False


def test_labels_from_names():
    manifest = {"semantic_models": [{
        "name": "customers", "primary_entity": None, "entities": [{"name": "customer_id", "type": "primary"}],
        "dimensions": [{"name": "type", "label": None}, {"name": "first_ordered_at"}, {"name": "country", "label": "Land"}]}]}
    assert existing.add_labels(manifest) is True
    assert [d["label"] for d in manifest["semantic_models"][0]["dimensions"]] == ["Customer type", "First ordered at", "Land"]
