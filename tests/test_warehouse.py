"""DuckDB connections (contract 2.7.6): the project's time zone on every
connection, one connection per workspace with a cursor per query, the lock, the
serving limits and the timeout, and a rebuild under a running workspace."""

from __future__ import annotations

import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import duckdb
import pytest

from metric_layer import tools
from metric_layer.build import build
from metric_layer.project import ProjectError
from metric_layer.warehouse import DuckDbWarehouse, ServingLimits
from metric_layer.workspace import Workspace

DAYS = "select cast(ts as date) as d from events order by id"


def days_under(tz: str, code: str) -> list[str]:
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60,
                          env={"TZ": tz, "PATH": "/usr/bin:/bin"}, encoding="utf-8")
    assert done.returncode == 0, done.stderr
    return done.stdout.split()


def test_a_timestamptz_falls_on_the_same_days_in_any_process_zone(timestamptz_warehouse):
    zoned = (f"from metric_layer.warehouse import DuckDbWarehouse\n"
             f"w = DuckDbWarehouse({str(timestamptz_warehouse)!r}, timezone='America/Los_Angeles', locked=True)\n"
             f"print(*w.sql({DAYS!r})['d'].astype(str))")
    expected = ["2026-12-17", "2026-12-18", "2026-12-18"]
    assert days_under("Asia/Tokyo", zoned) == expected
    assert days_under("UTC", zoned) == expected
    plain = (f"import duckdb\nc = duckdb.connect({str(timestamptz_warehouse)!r}, read_only=True)\n"
             f"print(*[str(r[0]) for r in c.execute({DAYS!r}).fetchall()])")
    assert days_under("Asia/Tokyo", plain) == ["2026-12-18", "2026-12-19", "2026-12-19"]  # what the zone fixes


def test_sixteen_queries_at_once_on_one_workspace(project):
    workspace = Workspace.for_project(project)
    engine = workspace.engine()
    expected = engine.query(["gross_adds"], ["brand__name"])["gross_adds"].sum()

    def ask(i: int) -> float:
        frame = engine.query(["gross_adds", "spend"], ["brand__name"] if i % 2 else ["channel__group_name"])
        return frame["gross_adds"].sum()

    with ThreadPoolExecutor(16) as pool:
        assert set(pool.map(ask, range(16))) == {expected}
    with ThreadPoolExecutor(16) as pool:
        assert all(n == 5 for n in pool.map(lambda _: len(workspace.values("brand__name")), range(16)))
    workspace.close()


def test_a_locked_warehouse_refuses_settings_files_and_writes(project):
    warehouse = DuckDbWarehouse(project.warehouse, timezone="UTC", limits=ServingLimits(), locked=True)
    for sql in ("select * from read_csv('/etc/hosts')", "select * from read_text('/etc/hosts')"):
        with pytest.raises(duckdb.Error):
            warehouse.sql(sql)  # one SELECT, refused by DuckDB's lock
    for sql in ("SET threads=4", "SET enable_external_access=true", "create table stolen as select 1", "INSTALL httpfs",
                "ATTACH '/tmp/other.duckdb' AS other", "COPY (select 1) TO '/tmp/out.csv'", "DETACH warehouse",
                "USE memory", "select 1; select 2", "select 1; DETACH warehouse"):
        with pytest.raises(ProjectError, match="Only one SELECT statement can run here"):
            warehouse.sql(sql)
    with warehouse.cursor() as cursor:  # below run() and sql(), DuckDB's lock still holds
        for sql in ("SET threads=4", "select * from read_text('/etc/hosts')", "INSTALL httpfs"):
            with pytest.raises(duckdb.Error):
                cursor.execute(sql)
    [[memory, threads, zone]] = warehouse.sql(
        "select current_setting('memory_limit'), current_setting('threads'), current_setting('TimeZone')").values.tolist()
    assert memory.startswith("488") and threads == 2 and zone == "UTC"  # 512MB, as DuckDB shows it
    assert len(warehouse.sql("select * from fct_marketing limit 3")) == 3
    warehouse.close()


def test_settings_are_checked_before_they_reach_sql(project, tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("TOP SECRET", encoding="utf-8")
    injected = f"UTC'; CREATE TABLE memory.main.leak AS SELECT content FROM read_text('{secret}'); SET GLOBAL TimeZone='UTC"
    warehouse = DuckDbWarehouse(project.warehouse, timezone=injected, limits=ServingLimits(), locked=True)
    with pytest.raises(ProjectError, match="isn't a time zone"):
        warehouse.sql("select 1")
    for limits in (ServingLimits(memory_limit="1GB'; SELECT 1; --"), ServingLimits(threads="2; SELECT 1")):
        with pytest.raises(ProjectError):
            DuckDbWarehouse(project.warehouse, limits=limits, locked=True).sql("select 1")
    for size in ("2G", "512M", "4GiB", "80%"):  # sizes DuckDB takes
        DuckDbWarehouse(project.warehouse, limits=ServingLimits(memory_limit=size), locked=True).sql("select 1")
    for size in ("512", "0", "0%", "150%", "999999999T"):  # sizes it doesn't: refused by ml, in ml's words
        with pytest.raises(ProjectError, match="isn't a memory size"):
            DuckDbWarehouse(project.warehouse, limits=ServingLimits(memory_limit=size), locked=True).sql("select 1")


def test_only_duckdb_files_are_attached(tmp_path):
    import sqlite3

    fake = tmp_path / "warehouse.duckdb"
    with sqlite3.connect(fake) as connection:  # another kind of file would load an extension
        connection.execute("create table t (x)")
    with pytest.raises(duckdb.Error):
        DuckDbWarehouse(fake, locked=True).sql("select 1")


def test_locked_means_a_locked_warehouse(project):
    from metric_layer.engine import Engine
    from metric_layer.workspace import FileStore

    unlocked = DuckDbWarehouse(project.warehouse)
    with pytest.raises(ValueError, match="needs a locked warehouse"):
        Workspace(project.manifest, unlocked, FileStore(project.dashboards), locked=True)
    with pytest.raises(ValueError, match="needs a locked warehouse"):
        Engine(project.manifest, unlocked, locked=True)
    locked = DuckDbWarehouse(project.warehouse, locked=True)
    assert Workspace(project.manifest, locked, FileStore(project.dashboards), locked=True).engine().locked
    locked.close()


def test_a_slow_query_is_stopped_and_the_connection_lives_on(project):
    warehouse = DuckDbWarehouse(project.warehouse, limits=ServingLimits(timeout_seconds=1), locked=True)
    with pytest.raises(ProjectError, match=r"^This query took longer than 1 s, so it was stopped\. Narrow the dates or the split\.$"):
        warehouse.sql("select count(*) from range(30000000) a, range(30000000) b where a.range + b.range = 7")
    assert warehouse.sql("select 42 as x")["x"].tolist() == [42]
    warehouse.close()


def test_bundles_serve_with_the_limits_they_are_given(project, tmp_path):
    from metric_layer.bundle import write_bundle

    write_bundle(project, tmp_path / "bundle")
    workspace = Workspace.for_bundle(tmp_path / "bundle", verify=True, limits=ServingLimits(memory_limit="256MB", threads=1))
    assert workspace.locked and workspace.timezone == project.zone()
    [[memory, threads]] = workspace.warehouse.sql("select current_setting('memory_limit'), current_setting('threads')").values.tolist()
    assert memory.startswith("244") and threads == 1
    assert len(tools.query_metrics(workspace, "gross_adds", ["brand__name"])["rows"]) == 5
    with pytest.raises(ProjectError, match="read-only here"):
        workspace.store.write("growth", "version: 1\n")
    workspace.close()


def test_a_rebuild_under_a_running_workspace_serves_the_new_data(project_copy):
    workspace = Workspace.for_project(project_copy)
    before = {row[0] for row in tools.query_metrics(workspace, "gross_adds", ["brand__name"])["rows"]}
    assert "Aurora" in before and "Aurora2" not in before
    assert "Aurora" in workspace.values("brand__name")
    seed = project_copy.pipeline / "seeds" / "sample_brands.csv"
    seed.write_text(seed.read_text(encoding="utf-8").replace("Aurora", "Aurora2"), encoding="utf-8")
    build(project_copy, say=lambda line: None)  # swaps a new file in under the open connection
    after = {row[0] for row in tools.query_metrics(workspace, "gross_adds", ["brand__name"])["rows"]}
    assert "Aurora2" in after and "Aurora" not in after
    assert "Aurora2" in workspace.values("brand__name") and "Aurora" not in workspace.values("brand__name")
    workspace.close()
