"""All-or-nothing ingests on Snowflake (D22.7): `ml ingest`'s child loads a clone of the
source's raw schema through PP-swap's snowswap.swap_raw and swaps it in only when the
checks passed. PP-swap's in-memory account stands for Snowflake's statements, behind the
real connection pool; dlt loads a DuckDB file under the clone's name, since dlt's
Snowflake destination is the one part not run offline (V33 on Snowflake)."""

from __future__ import annotations

import importlib
import re
import sys
import textwrap
from argparse import Namespace

import duckdb
import pytest

pytestmark = pytest.mark.snowflake
pytest.importorskip("snowflake.connector")

from test_backfill import snowflake  # noqa: E402
from test_snowflake_offline import blocked  # noqa: E402,F401 - every way to reach Snowflake raises here too
from test_snowswap import Account, ChecksFail, lost  # noqa: E402

from metric_layer import ingest, snowswap  # noqa: E402
from metric_layer.warehouse import SnowflakeWarehouse  # noqa: E402

RAW = "ML_DEV_RAW_SHOP"
COPY = RAW + "__ML_I1A2B3C4D"
SHOP = '''
    import dlt

    @dlt.source
    def shop():
        @dlt.resource(name="orders", primary_key="id", write_disposition="merge")
        def orders():
            yield [{"id": 1, "amount": 5}, {"id": 2, "amount": 7}]

        return orders
'''
FAILING_CHECK = '''
    version: 1
    checks:
      - table: orders
        range: {column: amount, min: 6}
'''


@pytest.fixture
def shop(project_copy, monkeypatch, tmp_path):
    """The shop source, run in this process as ml ingest's child runs it."""
    monkeypatch.setenv("RUNTIME__DLTHUB_TELEMETRY", "false")
    monkeypatch.setattr(importlib.import_module("dlt.pipeline.track"), "dlthub_telemetry_track", lambda *a, **k: None)
    monkeypatch.setattr(snowswap, "new_id", lambda: "1A2B3C4D")
    monkeypatch.setattr(snowswap.time, "sleep", lambda seconds: None)  # the swap's retries
    (project_copy.ingestion / "shop.py").write_text(textwrap.dedent(SHOP), encoding="utf-8")
    yield Shop(project_copy, monkeypatch, tmp_path / "snowflake.duckdb")
    sys.modules.pop(f"{ingest.PACKAGE}.shop", None)


class Shop:
    def __init__(self, project, monkeypatch, store):
        self.project, self.monkeypatch, self.store = project, monkeypatch, store
        self.warehouses = 0

    def run(self, account: Account, settings: dict | None = None, yml: str | None = None, **flags) -> dict:
        import dlt

        if yml:
            (self.project.ingestion / "shop.yml").write_text(textwrap.dedent(yml), encoding="utf-8")
        target = snowflake(self.project, self.monkeypatch, settings or {})
        store = self.store.as_posix()

        def destination(project, target, name, into, dev=False, dataset=None):
            return (dlt.destinations.duckdb(store, enable_dataset_name_normalization=False),
                    dataset or ingest.raw_schema(target, name, dev=dev))

        def warehouse(settings):
            self.warehouses += 1
            return SnowflakeWarehouse(settings, read_only=False, connect=account.connect)

        self.monkeypatch.setattr(ingest, "_destination", destination)
        self.monkeypatch.setattr(ingest, "_raw_warehouse", warehouse)
        args = Namespace(**{"full_refresh": False, "start": None, "end": None, "lookback": None, "dev": False,
                            "keep": False, **flags})
        plan = ingest._plan(self.project, args, "shop")
        file = next(s for s in ingest.find_sources(self.project) if s.name == "shop")
        source = ingest._make_source(self.project, file, plan.settings)
        return ingest._run_source(self.project, target, "shop", source, None, plan)

    def schemas(self) -> dict[str, set[str]]:
        """What dlt left in the stand-in for Snowflake: {schema: tables}."""
        if not self.store.exists():
            return {}
        with duckdb.connect(str(self.store), read_only=True) as connection:
            rows = connection.execute("select table_schema, table_name from information_schema.tables").fetchall()
        found: dict[str, set[str]] = {}
        for schema, table in rows:
            found.setdefault(str(schema).upper(), set()).add(str(table))
        return found


def said(report: dict) -> list[str]:
    lines: list[str] = []
    ingest._say_result(ingest._result(report, set(), []), 7, lines.append)
    return lines


def test_a_snowflake_load_goes_into_a_clone_that_is_swapped_in(shop):
    account = Account()
    account.add(RAW, objects={"ORDERS", "_DLT_PIPELINE_STATE"})
    report = shop.run(account)
    assert report["ok"] and report["landed"] is False, report
    # dlt loaded the clone, and the last load's facts went in with the rows
    assert {"orders", ingest.SNOWFLAKE_FACTS} <= shop.schemas()[COPY] and RAW not in shop.schemas()
    statements = [s for s in account.log if s.startswith(("create schema", "alter schema"))]
    assert statements[0] == f"create schema ANALYTICS.{COPY} clone ANALYTICS.{RAW}"
    assert f"alter schema ANALYTICS.{RAW} swap with ANALYTICS.{COPY}" in statements
    assert sorted(account.schemas) == [RAW]  # the old raw schema and dlt's staging one went
    assert re.fullmatch(rf"· swapped in {RAW} · \d+\.\d s", report["swapped"][0])
    lines = said(report)
    assert lines[0].startswith("  ✓ shop   orders: 2 new rows, 2 in all") and lines[-1] == f"    {report['swapped'][0]}"


def test_a_first_snowflake_load_puts_its_schema_in_place(shop):
    account = Account()
    report = shop.run(account)
    assert report["ok"] and "put in place" in report["swapped"][0]
    assert f"create schema ANALYTICS.{COPY}" in account.log and sorted(account.schemas) == [RAW]


def test_a_failed_check_drops_the_clone_and_changes_nothing(shop, project_copy, monkeypatch):
    account = Account()
    account.add(RAW, objects={"ORDERS"})
    report = shop.run(account, yml=FAILING_CHECK)
    assert not report["ok"] and report["kind"] == "check" and report["landed"] is False
    assert report["error"].startswith("check failed: orders.amount has 1 row below 6 (range, ingestion/shop.yml, line 5)")
    assert not any(s.startswith("alter schema") for s in account.log)  # never swapped
    assert sorted(account.schemas) == [RAW] and account.schemas[RAW]["objects"] == {"ORDERS"}
    assert f"drop schema if exists ANALYTICS.{COPY} cascade" in account.log
    target = snowflake(project_copy, monkeypatch, {})
    result = ingest._result(report, set(), [])
    assert ingest._nothing_changed(project_copy, target, [result]) == ingest.NOTHING_CHANGED


def test_a_failed_load_drops_the_clone_and_reports_the_sources_error(shop):
    account = Account()
    account.add(RAW, objects={"ORDERS"})
    failing = SHOP.replace('yield [{"id": 1, "amount": 5}, {"id": 2, "amount": 7}]',
                           'raise ValueError("the shop API is down")')
    (shop.project.ingestion / "shop.py").write_text(textwrap.dedent(failing), encoding="utf-8")
    report = shop.run(account)
    assert not report["ok"] and report["kind"] == "source"
    assert report["error"] == "ingestion/shop.py failed: ValueError: the shop API is down"
    assert sorted(account.schemas) == [RAW] and f"drop schema if exists ANALYTICS.{COPY} cascade" in account.log


def test_a_raw_schema_the_builder_doesnt_own_stops_before_loading(shop):
    account = Account()
    account.add(RAW, objects={"ORDERS"}, owner="LOADER")
    report = shop.run(account)
    assert not report["ok"] and report["kind"] == "swap"
    assert report["error"].startswith(f"ML_BUILDER doesn't own ANALYTICS.{RAW} (LOADER does), and Snowflake swaps "
                                      "only schemas the role owns.")
    assert report["error"].endswith("or set atomic: false.")
    assert shop.schemas() == {} and sorted(account.schemas) == [RAW]  # dlt never ran


def test_an_unconfirmed_swap_says_the_rows_may_or_may_not_be_in(shop, project_copy, monkeypatch):
    account = ChecksFail(times=99)
    account.add(RAW, objects={"ORDERS"})
    account.fail(r"alter schema", lost(), after=True)
    report = shop.run(account)
    assert not report["ok"] and report["kind"] == "swap" and report["landed"] == "maybe"
    assert report["error"].startswith(f"ANALYTICS.{RAW} may or may not have the new rows: the swap couldn't be "
                                      "confirmed")
    target = snowflake(project_copy, monkeypatch, {})
    failed = ingest._result(report, set(), [])
    assert ingest._nothing_changed(project_copy, target, [failed]) == "Nothing else was changed."
    passed = ingest.SourceResult("plain", True, {}, False, 1.0, None, report={"ok": True})
    assert ingest._nothing_changed(project_copy, target, [passed, failed]) == (
        "plain kept its new rows. Nothing else was changed.")


@pytest.mark.parametrize("how", ["atomic: false", "SNOWFLAKE_ATOMIC=false", "--dev"])
def test_in_place_loads_make_no_clone(shop, how):
    account = Account()
    account.add(RAW, objects={"ORDERS"})
    if how == "SNOWFLAKE_ATOMIC=false":
        shop.monkeypatch.setenv("SNOWFLAKE_ATOMIC", "false")
    report = shop.run(account, {"atomic": False} if how == "atomic: false" else {}, dev=how == "--dev")
    assert report["ok"] and "swapped" not in report and shop.warehouses == 0 and account.log == []
    if how == "--dev":
        assert shop.schemas() == {}  # the trial schema was dropped at the end
    else:
        assert "orders" in shop.schemas()[RAW] and report["landed"] is True


def test_snowflake_says_what_a_failed_ingest_changed(project_copy, monkeypatch):
    def result(source="exchange_rates", ok=False, **report):
        return ingest.SourceResult(source, ok, {}, False, 1.0, None if ok else "x", report=report)

    passed = result("plain", True)
    target = snowflake(project_copy, monkeypatch, {})  # atomic: each source is swapped in on its own
    assert ingest._nothing_changed(project_copy, target, [result(kind="check")]) == ingest.NOTHING_CHANGED
    assert ingest._nothing_changed(project_copy, target, [passed, result(kind="source")]) == (
        "plain kept its new rows: on Snowflake each source is swapped in when its own checks pass. Nothing else "
        "was changed; fix the failing source and run ml ingest again.")
    target = snowflake(project_copy, monkeypatch, {"atomic": False})
    schema = ingest.raw_schema(target, "exchange_rates")
    assert ingest._nothing_changed(project_copy, target, [result(kind="check", landed=True)]) == (
        f"The new rows are already in {schema} because atomic is off; fix the source and ingest again.")
    assert ingest._nothing_changed(project_copy, target, [passed, result(kind="source")]) == (
        "Snowflake loads in place, so plain kept its new rows. Fix the failing source and run ml ingest again.")
    monkeypatch.setenv("SNOWFLAKE_ATOMIC", "true")  # the variable wins over ml.yml, as for builds
    assert "swapped in when its own checks pass" in ingest._nothing_changed(project_copy, target,
                                                                           [passed, result(kind="source")])
