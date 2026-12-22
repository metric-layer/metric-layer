"""Lake sources (contract Part 12, 12.3.7 NEW-24a; track CC4).

Everything here runs offline. A lake is a folder in the project (tests/fixtures/lake/, plus
Parquet files written by the tests), or fsspec's memory filesystem standing in for a store.
`ml ingest` runs its child process with the network blocked (test_ingest's http fixture).

Not run here: Iceberg and Delta tables (marker lake_ext: DuckDB's extensions, downloaded only
after the user's yes, A-CC2) and a real bucket (ML_TEST_LAKE_URL: the user's test bucket, A-CC1).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import duckdb
import pytest

from metric_layer import ingest, ingest_settings, lake
from metric_layer.files import FileError, ProjectError, load_yaml

from test_ingest import http, raw_rows  # noqa: F401 - http is a fixture

FIXTURE = Path(__file__).parent / "fixtures" / "lake" / "events"
FILE = "ingestion/events.yml"
needs_extra = pytest.mark.skipif(importlib.util.find_spec("pyarrow") is None,
                                 reason="the lake extra isn't installed (uv sync --extra lake)")
needs_s3 = pytest.mark.skipif(any(importlib.util.find_spec(name) is None for name in ("pyarrow", "s3fs")),
                              reason="the lake extra isn't installed (uv sync --extra lake): an s3:// store needs s3fs")
T0 = datetime(2026, 12, 17, 8, 0, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def no_extension_downloads(monkeypatch):
    """Nothing here downloads a DuckDB extension (A-CC2): lake's switch is off in this process, and
    ML_DUCKDB_EXTENSION_DOWNLOADS=0 reaches ml ingest's child too."""
    monkeypatch.setattr(lake, "EXTENSION_DOWNLOADS", False)
    monkeypatch.setenv("ML_DUCKDB_EXTENSION_DOWNLOADS", "0")

EVENTS = """\
version: 1
lake:
  url: ./lake/events
tables:
  page_views:
    path: page_views/*.parquet
    primary_key: [view_id]
  orders:
    path: orders/*.parquet
    load: cursor
    cursor: updated_at
    primary_key: [order_id]
  customers:
    path: customers/customers.csv
    load: replace
    columns: [customer_id, country, segment, created_at]
    csv: {delimiter: ";"}
  clicks:
    path: clicks
    format: jsonl
    primary_key: [click_id]
lookback: 2d
checks:
  - table: orders
    not_null: [order_id, updated_at]
"""


def parse(text: str) -> lake.LakeSource:
    return lake.parse(load_yaml(text, FILE), FILE)


def mistake(text: str) -> tuple[int, str]:
    with pytest.raises(FileError) as failure:
        parse(text)
    return failure.value.line, failure.value.message


def write_parquet(path: Path, rows: list[dict], modified: datetime) -> None:
    import pyarrow as pa
    import pyarrow.parquet as pq

    path.parent.mkdir(parents=True, exist_ok=True)
    pq.write_table(pa.Table.from_pylist(rows), path)
    os.utime(path, (modified.timestamp(), modified.timestamp()))


def view(n: int, page: str = "/") -> dict:
    return {"view_id": n, "page": page, "viewed_at": T0 + timedelta(minutes=n)}


def order(n: int, hours: float, amount: float = 10.0) -> dict:
    return {"order_id": n, "amount": amount, "updated_at": T0 + timedelta(hours=hours)}


@pytest.fixture
def lake_project(project_copy):
    """The demo project with ingestion/events.yml and a lake folder: page views, orders, customers, clicks."""
    folder = project_copy.root / "lake" / "events"
    shutil.copytree(FIXTURE, folder)
    (project_copy.ingestion / "events.yml").write_text(EVENTS, encoding="utf-8")
    write_parquet(folder / "page_views" / "a.parquet", [view(1), view(2)], T0)
    write_parquet(folder / "orders" / "a.parquet", [order(1, 0), order(2, 1), order(3, 2)], T0)
    return project_copy


def run(project, *sources, **options) -> tuple[ingest.SourceResult, list[str]]:
    lines: list[str] = []
    results = ingest.ingest(project, project.target(), list(sources) or ["events"], say=lines.append, **options)
    return results[0], lines


def table_words(lines: list[str]) -> str:
    return next(line for line in lines if line.startswith("  ✓ events"))


# ---- what a lake file says ----------------------------------------------------------------------


def test_the_contracts_example():
    source = parse("""\
version: 1
lake:
  url: s3://acme-lake/events/
  region: us-east-1
tables:
  page_views:
    path: page_views/*.parquet
    format: parquet
    load: new_files
    primary_key: [view_id]
  orders:
    path: warehouse/orders
    format: iceberg
    load: cursor
    cursor: updated_at
    primary_key: [order_id]
  customers:
    path: exports/customers.csv
    format: csv
    load: replace
    columns: [customer_id, country, segment, created_at]
lookback: 2d
""")
    assert source.name == "events" and source.location == lake.Location("s3://acme-lake/events/", "s3", "us-east-1")
    views, orders, customers = source.tables
    assert (views.glob, views.load, views.primary_key) == ("page_views/*.parquet", "new_files", ("view_id",))
    assert (orders.format, orders.load, orders.cursor) == ("iceberg", "cursor", "updated_at")
    assert customers.columns == ("customer_id", "country", "segment", "created_at") and customers.csv == lake.CsvOptions()


def test_defaults_come_from_the_path():
    source = parse("lake:\n  url: ./lake\ntables:\n  a:\n    path: a/*.csv\n  b:\n    path: b\n    format: parquet\n"
                   "  c:\n    path: c.jsonl\n    cursor: at\n  d:\n    path: w/d\n    format: delta\n")
    a, b, c, d = source.tables
    assert (a.format, a.load, a.csv) == ("csv", "new_files", lake.CsvOptions())
    assert (b.glob, b.load) == ("b/**/*.parquet", "new_files")  # a folder: every file of its format in it
    assert (c.format, c.load, c.glob) == ("jsonl", "cursor", "c.jsonl")
    assert (d.load, d.glob) == ("replace", "w/d")
    assert parse("lake:\n  url: s3://b/p\n  endpoint: http://localhost:9000\ntables:\n  t: {path: t.csv}\n") \
        .location.endpoint == "http://localhost:9000"  # a store on this computer (MinIO, tests)


def test_a_rest_catalog_is_read_not_connected():
    source = parse("lake:\n  url: s3://lake-bucket/\n  catalog:\n    type: rest\n    uri: https://polaris.example.com/api/catalog\n"
                   "    warehouse: analytics\n    namespace: sales\ntables:\n  orders: {path: sales.orders, load: cursor, "
                   "cursor: updated_at}\n  refunds: {}\n")
    assert source.location.catalog == lake.Catalog("https://polaris.example.com/api/catalog", "analytics", "sales")
    orders, refunds = source.tables
    assert (orders.format, orders.path, refunds.format, refunds.path, refunds.load) == \
        ("iceberg", "sales.orders", "iceberg", "refunds", "replace")
    statements = lake._secrets(source, {"CATALOG__TOKEN": "t0ken", "AWS_ACCESS_KEY_ID": "AK", "AWS_SECRET_ACCESS_KEY": "s/k"})
    assert statements[-2:] == ["CREATE OR REPLACE SECRET ml_catalog (TYPE iceberg, TOKEN 't0ken')",
                               "ATTACH 'analytics' AS ml_catalog (TYPE iceberg, ENDPOINT "
                               "'https://polaris.example.com/api/catalog', SECRET ml_catalog)"]
    assert lake._scan_target(source, orders, None) == ('ml_catalog."sales"."orders"', [])
    with pytest.raises(ProjectError, match=r"^events needs CATALOG__TOKEN, or CATALOG__CLIENT_ID and CATALOG__CLIENT_SECRET\. Set SOURCES__EVENTS__CATALOG__TOKEN"):
        lake._secrets(source, {"AWS_ACCESS_KEY_ID": "AK", "AWS_SECRET_ACCESS_KEY": "s"})


LAKE = "lake:\n  url: ./lake\ntables:\n"


@pytest.mark.parametrize("text, line, message", [
    ("lake:\n  url: ./lake\n  regoin: us-east-1\ntables:\n  t: {path: t.csv}\n", 3,
     "Unknown setting regoin. Did you mean region?"),
    ("lake:\n  url: http://example.com/x\ntables:\n  t: {path: t.csv}\n", 2,
     "url: must be s3://, gs://, az:// or abfss://, or a folder in the project, not http://."),
    ("lake:\n  url: file:///data/lake\ntables:\n  t: {path: t.csv}\n", 2,
     "file:// urls aren't allowed: give a folder in the project, like ./lake/events."),
    ("lake:\n  url: /data/lake\ntables:\n  t: {path: t.csv}\n", 2,
     "url: must be a folder in the project, like ./lake/events, not /data/lake."),
    ("lake:\n  url: C:/data/lake\ntables:\n  t: {path: t.csv}\n", 2,
     "url: must be a folder in the project, like ./lake/events, not C:/data/lake."),
    ("lake:\n  url: ./lake/../../etc\ntables:\n  t: {path: t.csv}\n", 2,
     "url: must be a folder in the project: .. would leave it."),
    ("lake:\n  url: lake\\events\ntables:\n  t: {path: t.csv}\n", 2,
     "url: can't hold spaces, quotes or backslashes. Write folders with /, like ./lake/events."),
    ("lake:\n  url: s3:///events\ntables:\n  t: {path: t.csv}\n", 2, "url: needs a bucket, like s3://bucket/prefix/."),
    ("lake:\n  url: abfss://lake/events\ntables:\n  t: {path: t.csv}\n", 2,
     "abfss:// urls are abfss://container@account.dfs.core.windows.net/prefix/."),
    ("lake:\n  url: gs://b/p\n  region: us-east-1\ntables:\n  t: {path: t.csv}\n", 3, "region: is for S3 lakes (s3:// urls)."),
    ("lake:\n  url: s3://b/p\n  region: US East\ntables:\n  t: {path: t.csv}\n", 3,
     "region: must be an AWS region, like us-east-1, not US East."),
    ("lake:\n  url: s3://b/p\n  endpoint: http://minio.example.com\ntables:\n  t: {path: t.csv}\n", 3,
     "endpoint: must be an https:// address"),
    ("lake:\n  url: gs://b/p\n  endpoint: https://storage.googleapis.com\ntables:\n  t: {path: t.csv}\n", 3,
     "endpoint: is for S3-compatible stores"),
    (LAKE + "  PageViews: {path: x.csv}\n", 4, "PageViews can't be a table name"),
    (LAKE + "  page__views: {path: x.csv}\n", 4, "page__views can't be a table name"),
    (LAKE + "  t:\n    path: ../x.csv\n", 5, "t: path: can't leave the lake's url (..)."),
    (LAKE + "  t:\n    path: /x.csv\n", 5, "t: path: is under the lake's url: no leading /"),
    (LAKE + "  t:\n    path: s3://other/x.csv\n", 5, "t: path: is under the lake's url, so it has no scheme"),
    (LAKE + "  t:\n    path: x.csv\n    format: avro\n", 6,
     "t: format: must be parquet, csv, jsonl, iceberg or delta, not avro."),
    (LAKE + "  t:\n    path: data/t\n", 5, "t: give its format: (parquet, csv, jsonl, iceberg or delta)."),
    (LAKE + "  t: {}\n", 4, "t: give its format:"),
    (LAKE + "  t:\n    path: w/t\n    format: iceberg\n    load: new_files\n", 7,
     "t is an iceberg table, so load: new_files doesn't apply: it is for files. Use cursor or replace."),
    (LAKE + "  t:\n    path: t.csv\n    load: cursor\n", 6, "t: load: cursor needs cursor:"),
    (LAKE + "  t:\n    path: t.csv\n    load: replace\n    cursor: at\n", 7, "t: cursor: goes with load: cursor."),
    (LAKE + "  t:\n    path: t.csv\n    load: sometimes\n", 6,
     "t: load: must be new_files, cursor or replace, not sometimes."),
    (LAKE + "  t:\n    path: t.csv\n    primary_key: [id]\n    columns: [name]\n", 7, "t: columns: must keep its primary_key id."),
    (LAKE + "  t:\n    path: t.csv\n    cursor: at\n    columns: [id]\n", 7, "t: columns: must keep its cursor at."),
    (LAKE + "  t:\n    path: t.csv\n    columns: [id, id]\n", 6, "t: columns: names a column twice."),
    (LAKE + "  t:\n    path: t.csv\n    primary_key: [\"order id\"]\n", 6, "t: primary_key: must be a list of column names"),
    (LAKE + "  t:\n    path: t.parquet\n    csv: {delimiter: \";\"}\n", 6, "t: csv: is for CSV tables."),
    (LAKE + "  t:\n    path: t.csv\n    csv:\n      delimiter: ab\n", 7, "t: csv: delimiter: must be one character"),
    (LAKE + "  t:\n    path: t.csv\n    csv:\n      encoding: cp1252\n", 7, "t: csv: encoding: must be utf-8, utf-16 or latin-1."),
    (LAKE + "  t:\n    path: t.csv\n    csv:\n      header: maybe\n", 7, "t: csv: header: must be true or false."),
    ("lake:\n  url: s3://b\n  catalog:\n    type: glue\n    uri: https://c\n    warehouse: w\n    namespace: n\n"
     "tables:\n  t: {}\n", 4, "catalog: type: must be rest"),
    ("lake:\n  url: s3://b\n  catalog:\n    type: rest\n    uri: https://c\n    warehouse: w\n    namespace: n\n"
     "tables:\n  t:\n    format: delta\n", 10, "t: a catalog holds Iceberg tables, so format: must be iceberg."),
    ("lake:\n  url: ./lake\n", 1, "A lake source needs tables:"),
    ("lake: ./lake\ntables:\n  t: {path: t.csv}\n", 1, "lake: holds the lake's url:"),
    ("tables:\n  t: {path: t.csv}\n", 1, "tables: goes with lake:, in a lake source."),
])
def test_every_mistake_names_its_line(text, line, message):
    found_line, found = mistake(text)
    assert (found_line, found[:len(message)]) == (line, message), found


def test_at_most_100_tables():
    text = LAKE + "".join(f"  t{i}: {{path: t{i}.csv}}\n" for i in range(101))
    assert mistake(text) == (3, "A lake source loads at most 100 tables; this one lists 101.")


# ---- ingestion/<source>.yml: the registered keys and D22's own -----------------------------------


def test_the_settings_keys_are_registered_with_d22s():
    settings = ingest_settings.parse("version: 1\nlake:\n  url: ./lake\ntables:\n  t: {path: t.csv}\nlookback: 2d\n"
                                     "freshness: {column: loaded_at, warn_after: 4d}\n".replace("lookback: 2d\n", ""),
                                     "events", FILE, date(2026, 12, 22))
    assert settings.extra["lake"] == {"url": "./lake"} and settings.freshness.column == "loaded_at"
    with pytest.raises(FileError) as failure:
        ingest_settings.parse("version: 1\nlake:\n  url: ./lake\ntables:\n  t: {path: t.csv}\nlookback: 2d\n", "events",
                              FILE, date(2026, 12, 22))
    assert (failure.value.line, failure.value.message) == (
        6, "lookback: re-reads rows of tables with load: cursor, and events has none.")


def test_exact_lines_when_find_saw_the_file_else_the_keys(project_copy):
    text = "version: 1\nlake:\n  url: ./lake\ntables:\n  t:\n    path: t.csv\n    load: soon\n"
    (project_copy.ingestion / "events.yml").write_text(text, encoding="utf-8")
    lake._seen.pop(FILE, None)
    with pytest.raises(FileError) as failure:
        ingest_settings.parse(text, "events", FILE, date(2026, 12, 22))
    assert failure.value.line == 4  # tables:, as the generic keys know lines
    lake.find(project_copy)
    with pytest.raises(FileError) as failure:
        ingest_settings.load(project_copy, "events")
    assert failure.value.line == 7 and failure.value.message.startswith("t: load: must be new_files")
    other = "version: 1\nlake:\n  url: ./lake\ntables:\n  t:\n    path: t.csv\n    load: later\n"  # not the file find saw
    with pytest.raises(FileError) as failure:
        ingest_settings.parse(other, "events", FILE, date(2026, 12, 22))
    assert failure.value.line == 4


# ---- finding lake sources -------------------------------------------------------------------------


def test_find_lists_lake_files_with_their_samples(project_copy):
    folder = project_copy.ingestion
    (folder / "events.yml").write_text("version: 1\nlake:\n  url: ./lake\ntables:\n  t: {path: t.csv}\n", encoding="utf-8")
    (folder / "_shared.yml").write_text("lake:\n  url: ./x\n", encoding="utf-8")
    (folder / "exchange_rates.yml").write_text("lookback: 3d\n", encoding="utf-8")  # a Python source's settings
    (folder / "samples" / "events").mkdir(parents=True)
    (folder / "samples" / "events" / "t.csv").write_text("id\n1\n", encoding="utf-8")
    found = lake.find(project_copy)
    assert [(f.name, f.kind, sorted(f.sample_tables)) for f in found] == [("events", "lake", ["t"])]
    assert {s.name: s.kind for s in ingest.find_sources(project_copy)} == {"events": "lake", "exchange_rates": "python"}
    assert ingest_settings.check(project_copy) == []  # events.yml has a source: its lake


def test_a_python_source_and_a_lake_key_is_refused(project_copy):
    (project_copy.ingestion / "events.yml").write_text("version: 1\nlake:\n  url: ./lake\n", encoding="utf-8")
    (project_copy.ingestion / "events.py").write_text("import dlt\n", encoding="utf-8")
    with pytest.raises(FileError) as failure:
        lake.find(project_copy)
    assert str(failure.value) == ("ingestion/events.yml, line 2\n"
                                  "events has a Python source (ingestion/events.py) and a lake: key. Keep one.")


def test_check_says_what_ml_check_will_say(project_copy, monkeypatch):
    """lake.check(project): ml check's lines (P5-rest calls it when it builds ml check)."""
    folder = project_copy.ingestion
    (folder / "events.yml").write_text("version: 1\nlake:\n  url: ./lake/events\ntables:\n  t: {path: t.csv}\n",
                                       encoding="utf-8")
    (folder / "orders.yml").write_text("version: 1\nlake:\n  url: ./lake/orders\ntables:\n  t:\n    path: t.csv\n"
                                       "    load: soon\n", encoding="utf-8")
    real = importlib.util.find_spec
    installed = {"pyarrow": True}  # the lake extra as this test says, whatever this environment has
    monkeypatch.setattr(lake.importlib.util, "find_spec",
                        lambda name, *a: (object() if installed[name] else None) if name in installed else real(name, *a))
    events, orders = lake.check(project_copy)
    assert events == "ingestion/events.yml: ./lake/events isn't a folder in the project (lake.url)."
    assert orders.startswith("ingestion/orders.yml, line 7\nt: load: must be new_files, cursor or replace, not soon.")
    (project_copy.root / "lake" / "events").mkdir(parents=True)
    installed["pyarrow"] = False
    assert lake.check(project_copy)[0] == ("ingestion/events.yml: Lake sources need the lake extra. Re-run the "
                                           "installer with ML_EXTRAS=lake.")


# ---- credentials, per store, with no network -------------------------------------------------------


def source_at(url: str, extra: str = "") -> lake.LakeSource:
    return parse(f"lake:\n  url: {url}\n{extra}tables:\n  t: {{path: t.parquet}}\n")


def test_credentials_per_store():
    s3 = source_at("s3://acme-lake/events/", "  region: eu-west-1\n  endpoint: https://r2.example.com\n")
    assert lake.store_options(s3, {"AWS_ACCESS_KEY_ID": "AK", "AWS_SECRET_ACCESS_KEY": "SK", "AWS_SESSION_TOKEN": "TK"}) == {
        "key": "AK", "secret": "SK", "token": "TK",
        "client_kwargs": {"region_name": "eu-west-1", "endpoint_url": "https://r2.example.com"}}
    assert lake.store_options(source_at("s3://acme-lake/events/"), {}) == {}  # the machine's AWS profile
    with pytest.raises(ProjectError) as failure:
        lake.store_options(s3, {"AWS_ACCESS_KEY_ID": "AK"})
    assert str(failure.value) == ("events needs AWS_SECRET_ACCESS_KEY. Set SOURCES__EVENTS__CREDENTIALS__AWS_SECRET_ACCESS_KEY, "
                                  "or add it to .dlt/secrets.toml. In the cloud, add it as a secret variable on the "
                                  "environment.")
    gs = lake.store_options(source_at("gs://acme-lake/events/"), {"PROJECT_ID": "p", "CLIENT_EMAIL": "e@p.iam",
                                                                  "PRIVATE_KEY": "-----X-----\\nk"})
    assert gs["project"] == "p" and gs["token"]["client_email"] == "e@p.iam" and gs["token"]["private_key"] == "-----X-----\nk"
    with pytest.raises(ProjectError, match=r"^events needs PROJECT_ID\."):
        lake.store_options(source_at("gs://acme-lake/events/"), {"CLIENT_EMAIL": "e@p.iam", "PRIVATE_KEY": "k"})
    az = source_at("az://container/events/")
    assert lake.store_options(az, {"AZURE_STORAGE_ACCOUNT_NAME": "acct", "AZURE_STORAGE_ACCOUNT_KEY": "key"}) == \
        {"account_name": "acct", "account_key": "key"}
    assert lake.store_options(az, {"AZURE_STORAGE_ACCOUNT_NAME": "acct", "AZURE_STORAGE_SAS_TOKEN": "sv=1"}) == \
        {"account_name": "acct", "sas_token": "sv=1"}
    with pytest.raises(ProjectError, match=r"^events needs AZURE_STORAGE_ACCOUNT_NAME\."):
        lake.store_options(az, {"AZURE_STORAGE_ACCOUNT_KEY": "key"})
    abfss = source_at("abfss://container@acct.dfs.core.windows.net/events/")
    assert lake.store_options(abfss, {"AZURE_STORAGE_ACCOUNT_KEY": "key"})["account_name"] == "acct"


def test_credentials_from_variables_over_secrets_toml(project_copy, monkeypatch):
    (project_copy.root / ".dlt").mkdir(exist_ok=True)
    (project_copy.root / ".dlt" / "secrets.toml").write_text(
        '[sources.events.credentials]\naws_access_key_id = "from-toml"\naws_secret_access_key = "toml-secret"\n'
        '[sources.events.catalog]\ntoken = "toml-token"\n', encoding="utf-8")
    monkeypatch.setenv("SOURCES__EVENTS__CATALOG__TOKEN", "env-token")
    found = lake.credentials_for(project_copy, "events", {"AWS_ACCESS_KEY_ID": "from-env"})
    assert found == {"AWS_ACCESS_KEY_ID": "from-env", "AWS_SECRET_ACCESS_KEY": "toml-secret", "CATALOG__TOKEN": "env-token"}


def test_duckdb_secrets_write_values_as_literals():
    s3 = source_at("s3://acme-lake/events/", "  region: us-east-1\n  endpoint: http://localhost:9000\n")
    assert lake._secrets(s3, {"AWS_ACCESS_KEY_ID": "AK", "AWS_SECRET_ACCESS_KEY": "it's/k+"}) == [
        "CREATE OR REPLACE SECRET ml_lake (TYPE s3, KEY_ID 'AK', SECRET 'it''s/k+', REGION 'us-east-1', "
        "ENDPOINT 'localhost:9000', URL_STYLE 'path', USE_SSL 'false')"]
    assert lake._extensions(s3, lake.LakeTable("t", "w/t", "delta", "replace"), {}) == ["aws", "httpfs", "delta"]
    with pytest.raises(ProjectError, match="backslash"):
        lake._secrets(s3, {"AWS_ACCESS_KEY_ID": "AK", "AWS_SECRET_ACCESS_KEY": "a\\b"})


class NoCredentialsError(Exception):
    """botocore's, by name: what s3fs raises with no keys and no profile."""


class RefusingStore:
    def __init__(self, error: BaseException):
        self.error = error

    def glob(self, pattern, detail=False):
        raise self.error

    def isdir(self, path):
        raise self.error


@pytest.mark.parametrize("error, message", [
    (PermissionError("AccessDenied"), "s3://acme-lake/events/ answered 403 Access Denied. The key needs s3:ListBucket and "
                                      "s3:GetObject on it."),
    (NoCredentialsError("Unable to locate credentials"), "events needs AWS_ACCESS_KEY_ID. Set "
                                                         "SOURCES__EVENTS__CREDENTIALS__AWS_ACCESS_KEY_ID, or add it to "
                                                         ".dlt/secrets.toml. In the cloud, add it as a secret variable on "
                                                         "the environment."),
    (FileNotFoundError("acme-lake"), "s3://acme-lake/events/ doesn't exist, or the key can't see it."),
])
def test_a_store_that_refuses_says_so_before_anything_loads(error, message):
    source = source_at("s3://acme-lake/events/")
    with pytest.raises(ProjectError) as failure:
        lake._files(source, source.tables[0], RefusingStore(error), "acme-lake/events")
    assert str(failure.value) == message


def test_rawstores_memory_connection_downloads_nothing():
    """rawstore.memory_connection() (rule 5): in memory, and DuckDB's own installs and loads are off,
    so a query naming an extension fails at once instead of downloading it (A-CC2)."""
    from metric_layer import rawstore

    connection = rawstore.memory_connection()
    try:
        assert connection.execute("select database_name, path from duckdb_databases() where not internal").fetchall() \
            == [("memory", None)]
        assert connection.execute("select current_setting('autoinstall_known_extensions'), "
                                  "current_setting('autoload_known_extensions')").fetchone() == (False, False)
        with pytest.raises(duckdb.CatalogException, match="exists in the delta extension"):
            connection.execute("select * from delta_scan('lake/orders')")
    finally:
        connection.close()


@needs_extra
def test_iceberg_and_delta_need_an_extension_ml_doesnt_download_yet(tmp_path, monkeypatch):
    """With downloads off (A-CC2), a missing extension stops the table in a sentence, and ml never
    runs INSTALL; ML_DUCKDB_EXTENSION_DOWNLOADS=0 keeps them off even where ml would download."""
    monkeypatch.setenv("ML_CACHE_DIR", str(tmp_path / "cache"))  # an empty cache: no extension there
    ran = []
    from metric_layer import rawstore

    real = rawstore.memory_connection

    class Watched:
        def __init__(self):
            self.connection = real()

        def execute(self, sql, *args):
            ran.append(sql)
            return self.connection.execute(sql, *args)

        def close(self):
            self.connection.close()

    monkeypatch.setattr(rawstore, "memory_connection", Watched)
    (tmp_path / "lake" / "warehouse" / "orders" / "metadata").mkdir(parents=True)
    source = lake.LakeSource("events", FILE, lake.Location("./lake", "file"),
                             (lake.LakeTable("orders", "warehouse/orders", "iceberg", "replace"),), root=tmp_path)
    with pytest.raises(ProjectError) as failure:
        lake.make(source, {}, {"run": {}})
    assert str(failure.value) == ("events.orders needs DuckDB's iceberg extension, which this version of ml doesn't "
                                  "download, so it can't read Iceberg or Delta tables yet. Parquet, CSV and JSON Lines "
                                  "tables load as they are.")
    assert "LOAD iceberg" in ran and not any(sql.startswith("INSTALL") for sql in ran)
    monkeypatch.setattr(lake, "EXTENSION_DOWNLOADS", True)
    assert lake.downloads_allowed() is False  # the variable still says no
    monkeypatch.delenv("ML_DUCKDB_EXTENSION_DOWNLOADS")
    assert lake.downloads_allowed() is True


# ---- what make() refuses, before any load --------------------------------------------------------


def test_make_refuses_what_doesnt_apply(tmp_path, monkeypatch):
    source = lake.LakeSource("events", FILE, lake.Location("./lake", "file"),
                             (lake.LakeTable("page_views", "page_views/*.parquet", "parquet", "new_files"),), root=tmp_path)
    with pytest.raises(ProjectError) as failure:
        lake.make(source, {}, {"run": {"start": date(2026, 12, 1)}})
    assert str(failure.value) == ("events.page_views loads new files, so --start doesn't apply. Use ml ingest events "
                                  "--full-refresh to reload every file.")
    with pytest.raises(ProjectError, match=r"^events has no table with load: cursor, so a lookback doesn't apply"):
        lake.make(source, {}, {"run": {"lookback": timedelta(days=2)}})
    real = importlib.util.find_spec
    monkeypatch.setattr(lake.importlib.util, "find_spec", lambda name, *a: None if name == "pyarrow" else real(name, *a))
    with pytest.raises(ProjectError) as failure:
        lake.make(source, {}, {"run": {}})
    assert str(failure.value) == "Lake sources need the lake extra. Re-run the installer with ML_EXTRAS=lake."


@needs_extra
def test_a_lake_folder_must_be_in_the_project(tmp_path):
    source = lake.LakeSource("events", FILE, lake.Location("./lake", "file"),
                             (lake.LakeTable("t", "t.csv", "csv", "new_files", csv=lake.CsvOptions()),), root=tmp_path)
    with pytest.raises(ProjectError) as failure:
        lake.make(source, {}, None)
    assert str(failure.value) == "events: ./lake isn't a folder in the project (lake.url in ingestion/events.yml)."
    if sys.platform != "win32":  # a link out of the project
        (tmp_path / "lake").symlink_to(tmp_path.parent)
        with pytest.raises(ProjectError, match=r"^events: \./lake leaves the project through a link"):
            lake.make(source, {}, None)


@needs_extra
def test_a_folder_with_no_iceberg_metadata_is_refused(tmp_path):
    (tmp_path / "lake" / "warehouse" / "orders").mkdir(parents=True)
    source = lake.LakeSource("events", FILE, lake.Location("./lake", "file"),
                             (lake.LakeTable("orders", "warehouse/orders", "iceberg", "replace"),), root=tmp_path)
    with pytest.raises(ProjectError) as failure:
        lake.make(source, {}, None)
    assert str(failure.value) == ("events.orders: warehouse/orders has no Iceberg metadata/ folder. Point path at the "
                                  "table's folder.")


# ---- a store, standing in: fsspec's memory filesystem ----------------------------------------------


@needs_s3
def test_a_store_loads_through_its_filesystem(tmp_path, monkeypatch, http):
    import dlt
    import fsspec
    import pyarrow as pa
    import pyarrow.parquet as pq

    monkeypatch.setenv("RUNTIME__DLTHUB_TELEMETRY", "false")
    memory = fsspec.filesystem("memory")
    for name, rows in (("a", [view(1), view(2)]), ("b", [view(3)])):
        with memory.open(f"/acme-lake/events/page_views/{name}.parquet", "wb") as handle:
            pq.write_table(pa.Table.from_pylist(rows), handle)
    memory.pipe("/acme-lake/events/page_views/_SUCCESS", b"")
    source = lake.LakeSource(
        "events", FILE, lake.Location("s3://acme-lake/events/", "s3", "us-east-1"),
        (lake.LakeTable("page_views", "page_views/*.parquet", "parquet", "new_files", primary_key=("view_id",)),
         lake.LakeTable("refunds", "refunds/*.parquet", "parquet", "new_files")))
    seen = []

    def store(given, credentials):
        seen.append(lake.store_options(given, credentials))
        return memory, "/acme-lake/events"

    monkeypatch.setattr(lake, "_store", store)
    made = lake.make(source, {"AWS_ACCESS_KEY_ID": "AK", "AWS_SECRET_ACCESS_KEY": "SK"}, {"run": {}})
    assert seen == [{"key": "AK", "secret": "SK", "client_kwargs": {"region_name": "us-east-1"}}]
    pipeline = dlt.pipeline("events", destination=dlt.destinations.duckdb(str(tmp_path / "raw.duckdb")),
                            dataset_name="events", pipelines_dir=str(tmp_path / "dlt"))
    pipeline.run(made)
    assert sorted(r["view_id"] for r in pipeline.dataset()["page_views"].df().to_dict("records")) == [1, 2, 3]
    memory.store.clear()
    memory.pseudo_dirs.clear()
    assert made.ml_notes() == {"tables": {"page_views": "2 new files, 3 rows", "refunds": "no files, nothing changed"},
                               "warnings": ["events.refunds: no files match refunds/*.parquet."]}


# ---- ml ingest, offline -------------------------------------------------------------------------


@needs_extra
def test_new_files_over_three_loads(lake_project, http):
    result, lines = run(lake_project)
    assert result.ok, result.error
    words = table_words(lines)
    assert "page_views: 1 new file, 2 rows" in words and "customers: 3 rows (replaced)" in words
    assert "clicks: 1 new file, 3 rows" in words and re.search(r"orders: 3 rows(?! after)", words)
    assert " · lookback 2 days · checks: 1 passed · " in words
    write_parquet(lake_project.root / "lake" / "events" / "page_views" / "b.parquet", [view(2, "/pricing"), view(3)],
                  T0 + timedelta(seconds=10))
    result, lines = run(lake_project)
    assert "page_views: 1 new file, 2 rows" in table_words(lines)
    assert raw_rows(lake_project, "select view_id, page from events.page_views order by 1") == \
        [(1, "/"), (2, "/pricing"), (3, "/")]  # the restated row merged on its key
    result, lines = run(lake_project)
    assert "page_views: 0 new files, 0 rows" in table_words(lines)
    result, lines = run(lake_project, full_refresh=True)  # both files in one load: the newer file's row 2 wins
    assert result.ok and raw_rows(lake_project, "select view_id, page from events.page_views order by 1") == \
        [(1, "/"), (2, "/pricing"), (3, "/")]


@needs_extra
def test_a_cursor_reads_rows_after_its_last_value_with_the_lookback(lake_project, http):
    assert run(lake_project)[0].ok
    write_parquet(lake_project.root / "lake" / "events" / "orders" / "b.parquet", [order(4, 5), order(2, 6, 99.0)],
                  T0 + timedelta(seconds=10))  # order 2 restated, newer
    result, lines = run(lake_project)
    assert result.ok, result.error
    # lookback 2d: from 10:00 on 17 Dec, two days back: every row, and order 2 restated
    assert re.search(r"orders: 5 rows after 15 Dec( 2026)? 10:00 UTC", table_words(lines)), table_words(lines)
    assert raw_rows(lake_project, "select order_id, amount from events.orders order by 1") == \
        [(1, 10.0), (2, 99.0), (3, 10.0), (4, 10.0)]
    result, lines = run(lake_project, lookback="1h")  # from 14:00 (order 2's), an hour back: orders 4 and 2
    assert re.search(r"orders: 2 rows after 17 Dec( 2026)? 13:00 UTC", table_words(lines)), table_words(lines)


ORDERS_ONLY = ("version: 1\nlake:\n  url: ./lake/events\ntables:\n  orders:\n    path: orders/*.parquet\n"
               "    cursor: updated_at\n    primary_key: [order_id]\n")


@needs_extra
def test_a_cursor_table_backfills_a_range_and_keeps_its_place(lake_project, http):
    """ml ingest events --start/--end on a cursor table (D22.3): ml's backfill sets the table's
    incremental like any source's, and the next load still starts where the last one ended."""
    (lake_project.ingestion / "events.yml").write_text(ORDERS_ONLY, encoding="utf-8")
    assert run(lake_project)[0].ok  # orders 1 to 3, on 17 Dec
    write_parquet(lake_project.root / "lake" / "events" / "orders" / "b.parquet",
                  [order(4, 52), order(5, 76)], T0 + timedelta(seconds=10))  # 19 and 20 Dec, at noon UTC
    result, lines = run(lake_project, start=date(2026, 12, 19), end=date(2026, 12, 19))
    assert result.ok, result.error
    assert raw_rows(lake_project, "select order_id from events.orders order by 1") == [(1,), (2,), (3,), (4,)]
    assert any("The incremental state didn't move" in line for line in lines), lines
    result, lines = run(lake_project)  # from the last load's 10:00 on 17 Dec: orders 4 and 5
    assert re.search(r"orders: 2 rows after 17 Dec( 2026)? 10:00 UTC", table_words(lines)), table_words(lines)
    assert raw_rows(lake_project, "select count(*) from events.orders") == [(5,)]


@needs_extra
def test_the_history_floor_bounds_a_cursor_tables_first_load(lake_project, http):
    """start: (D22.2) is the first value of a cursor table's first load."""
    (lake_project.ingestion / "events.yml").write_text(ORDERS_ONLY + "start: 2026-12-17\n", encoding="utf-8")
    write_parquet(lake_project.root / "lake" / "events" / "orders" / "old.parquet", [order(9, -24)], T0)  # 16 Dec
    result, _ = run(lake_project)
    assert result.ok, result.error
    assert raw_rows(lake_project, "select order_id from events.orders order by 1") == [(1,), (2,), (3,)]


@needs_extra
def test_replace_keeps_only_the_named_columns_and_reads_csv_options(lake_project, http):
    path = lake_project.root / "lake" / "events" / "customers" / "customers.csv"
    path.write_bytes(path.read_text(encoding="utf-8").replace("ES;smb", "ES;pymé").encode("latin-1"))
    events = lake_project.ingestion / "events.yml"
    events.write_text(EVENTS.replace('csv: {delimiter: ";"}', 'csv: {delimiter: ";", encoding: latin-1}'), encoding="utf-8")
    result, lines = run(lake_project)
    assert result.ok, result.error
    assert raw_rows(lake_project, "select column_name from information_schema.columns where table_schema = 'events' and "
                                  "table_name = 'customers' and column_name not like '\\_dlt%' escape '\\' order by 1") == \
        [("country",), ("created_at",), ("customer_id",), ("segment",)]  # no email: it stays in the lake
    assert raw_rows(lake_project, "select segment from events.customers where country = 'ES'") == [("pymé",)]


@needs_extra
def test_a_check_on_a_lake_table_stops_the_load(lake_project, http):
    assert run(lake_project)[0].ok
    write_parquet(lake_project.root / "lake" / "events" / "orders" / "b.parquet",
                  [{"order_id": 9, "amount": 1.0, "updated_at": None}], T0 + timedelta(seconds=10))
    before = raw_rows(lake_project, "select count(*) from events.orders")
    result, lines = run(lake_project)
    assert not result.ok and result.error == ("check failed: orders has 1 row with a null in order_id, updated_at "
                                              "(not_null, ingestion/events.yml, line 25)"), result.error
    assert raw_rows(lake_project, "select count(*) from events.orders") == before  # the copy wasn't swapped in


@needs_extra
def test_dev_and_start_and_files_that_dont_match(lake_project, http):
    result, lines = run(lake_project, dev=True)
    assert result.ok, result.error
    assert any(line.strip().startswith("view_id (bigint)") or "view_id (bigint)" in line for line in lines), lines
    assert (lake_project.data / "dev" / "raw.duckdb").exists()
    with pytest.raises(ProjectError) as failure:
        run(lake_project, start=date(2026, 12, 1))
    assert "events.page_views loads new files, so --start doesn't apply. Use ml ingest events --full-refresh to reload " \
           "every file." in str(failure.value)
    events = lake_project.ingestion / "events.yml"
    events.write_text(EVENTS.replace("tables:\n", "tables:\n  refunds:\n    path: refunds/*.parquet\n"), encoding="utf-8")
    result, lines = run(lake_project)
    assert result.ok and "    ! events.refunds: no files match refunds/*.parquet." in lines
    assert "events.refunds: no files match refunds/*.parquet." in result.warnings


@needs_extra
def test_files_read_once_even_when_times_change_or_the_project_moves(lake_project, http, tmp_path):
    """A folder in the project: a file whose time changed but not its bytes (a fresh checkout, the
    cloud's runner) isn't read again, and state names files under the lake's url, so a moved
    project still knows them."""
    assert run(lake_project)[0].ok
    later = (T0 + timedelta(days=3)).timestamp()
    for path in (lake_project.root / "lake" / "events").rglob("*.*"):
        os.utime(path, (later, later))
    result, lines = run(lake_project)
    assert "page_views: 0 new files, 0 rows" in table_words(lines) and "clicks: 0 new files, 0 rows" in table_words(lines)
    moved = tmp_path / "moved"
    shutil.copytree(lake_project.root, moved, ignore=shutil.ignore_patterns(".lock"))
    from metric_layer.project import load_project

    result, lines = run(load_project(moved))
    assert result.ok and "page_views: 0 new files, 0 rows" in table_words(lines)


@needs_extra
def test_hidden_and_underscore_folders_spark_folders_and_links(lake_project, http, tmp_path):
    folder = lake_project.root / "lake" / "events" / "page_views"
    write_parquet(folder / "_temporary" / "0" / "part-0.parquet", [view(7)], T0)  # Spark's half-written output
    write_parquet(folder / ".hive-staging_1" / "part-0.parquet", [view(8)], T0)
    write_parquet(lake_project.root / "lake" / "events" / "spark.parquet" / "part-0.parquet", [view(9)], T0)
    events = lake_project.ingestion / "events.yml"
    events.write_text(EVENTS.replace("tables:\n", "tables:\n  spark:\n    path: spark.parquet\n    primary_key: [view_id]\n"),
                      encoding="utf-8")
    events.write_text(events.read_text(encoding="utf-8").replace("path: page_views/*.parquet",
                                                                 "path: page_views\n    format: parquet"), encoding="utf-8")
    result, lines = run(lake_project)
    assert result.ok, result.error
    assert raw_rows(lake_project, "select view_id from events.page_views order by 1") == [(1,), (2,)]
    assert raw_rows(lake_project, "select view_id from events.spark") == [(9,)]  # a folder named like a file
    if sys.platform != "win32":
        outside = tmp_path / "outside"
        write_parquet(outside / "secret.parquet", [view(99)], T0)
        (folder / "latest.parquet").symlink_to(folder / "a.parquet")  # a link inside the lake: followed
        assert run(lake_project)[0].ok
        (folder / "elsewhere.parquet").symlink_to(outside / "secret.parquet")  # a file that is a link out
        with pytest.raises(ProjectError, match=r"events\.page_views: page_views/elsewhere\.parquet leads out of "
                                               r"\./lake/events through a link\."):
            run(lake_project)
        (folder / "elsewhere.parquet").unlink()
        (lake_project.root / "lake" / "events" / "linked").symlink_to(outside)  # a table's folder that is a link out
        events.write_text(events.read_text(encoding="utf-8").replace(
            "tables:\n", "tables:\n  linked:\n    path: linked/*.parquet\n"), encoding="utf-8")
        with pytest.raises(ProjectError, match=r"events\.linked: linked/secret\.parquet leads out of \./lake/events "
                                               r"through a link\."):
            run(lake_project)


@needs_extra
@pytest.mark.parametrize("cursor, values", [
    ("int32", [1, 2, 3]),
    ("float64", [1.5, 2.5, 3.5]),
    ("decimal", ["1.10", "2.20", "3.30"]),
])
def test_a_numeric_cursor_of_any_width_loads(lake_project, http, cursor, values):
    import pyarrow as pa
    import pyarrow.parquet as pq
    from decimal import Decimal

    kind = {"int32": pa.int32(), "float64": pa.float64(), "decimal": pa.decimal128(10, 2)}[cursor]
    numbers = [Decimal(v) for v in values] if cursor == "decimal" else values
    folder = lake_project.root / "lake" / "events" / "seq"
    folder.mkdir(parents=True)
    pq.write_table(pa.table({"id": pa.array([1, 2, 3], pa.int64()), "seq": pa.array(numbers, kind)}), folder / "a.parquet")
    (lake_project.ingestion / "events.yml").write_text(
        "version: 1\nlake:\n  url: ./lake/events\ntables:\n  seq:\n    path: seq/*.parquet\n    cursor: seq\n"
        "    primary_key: [id]\n", encoding="utf-8")
    result, lines = run(lake_project)
    assert result.ok, result.error
    assert "seq: 3 rows · " in table_words(lines)


@needs_extra
def test_tables_with_no_files_dont_stop_the_source_or_lose_rows(lake_project, http):
    """A cursor table with no file yet doesn't refuse the source's lookback; a replace table whose
    files are gone keeps its rows (a listing gap mustn't empty it)."""
    shutil.rmtree(lake_project.root / "lake" / "events" / "orders")
    result, lines = run(lake_project)  # lookback: 2d, and orders has no file
    assert result.ok, result.error
    assert "    ! events.orders: no files match orders/*.parquet." in lines
    (lake_project.root / "lake" / "events" / "customers" / "customers.csv").unlink()
    result, lines = run(lake_project)
    assert result.ok and "customers: no files, nothing changed" in table_words(lines)
    assert raw_rows(lake_project, "select count(*) from events.customers") == [(3,)]


def test_a_reload_needs_a_key_said_in_lakes_words(project_copy, tmp_path):
    keyless = "version: 1\nlake:\n  url: ./lake\ntables:\n  orders:\n    path: o/*.csv\n    cursor: at\nlookback: 2d\n"
    (project_copy.ingestion / "events.yml").write_text(keyless, encoding="utf-8")
    lake.find(project_copy)  # so the table's own line is known
    with pytest.raises(FileError) as failure:
        ingest_settings.load(project_copy, "events")
    assert (failure.value.line, failure.value.message) == (5, (
        "orders: lookback: re-reads rows, so it needs a primary_key, the columns that make a row the same row, for "
        "the rows read again to replace the old ones."))
    source = lake.LakeSource("events", FILE, lake.Location("./lake", "file"),
                             (lake.LakeTable("orders", "o/*.csv", "csv", "cursor", cursor="at"),), root=tmp_path)
    with pytest.raises(ProjectError) as failure:
        lake.make(source, {}, {"run": {"start": date(2026, 12, 1)}})
    assert str(failure.value) == ("events.orders: --start loads its range again, so it needs a primary_key, the columns "
                                  "that make a row the same row, for the rows read again to replace the old ones. Add "
                                  "it in ingestion/events.yml.")


def test_find_reads_past_a_byte_order_mark(project_copy):
    (project_copy.ingestion / "events.yml").write_bytes("\ufefflake:\n  url: ./lake\ntables:\n  t: {path: t.csv}\n"
                                                        .encode("utf-8"))
    assert [f.name for f in lake.find(project_copy)] == ["events"]


@needs_extra
def test_ml_ingest_never_opens_the_warehouse(lake_project, http):
    """The child reads the lake and writes the raw store only: the serving warehouse stays locked by
    another program the whole time."""
    holder = duckdb.connect(str(lake_project.warehouse))
    try:
        result, _ = run(lake_project)
        assert result.ok, result.error
    finally:
        holder.close()


def test_samples_make_the_first_build_offline(tmp_path):
    """2.2's samples on a lake source (12.3.7): ml setup, a lake file and its sample, ml build before
    any ingest: the build uses the sample and names the table among the sources."""
    from metric_layer.build import build
    from metric_layer.project import load_project
    from metric_layer.scaffold import create_project

    project = load_project(create_project(tmp_path / "fresh"))
    (project.ingestion / "events.yml").write_text(
        "version: 1\nlake:\n  url: s3://acme-lake.example/events/\ntables:\n  customers:\n    path: customers.csv\n",
        encoding="utf-8")
    (project.ingestion / "samples" / "events").mkdir(parents=True)
    (project.ingestion / "samples" / "events" / "customers.csv").write_text(
        "customer_id,country\n1,FR\n2,DE\n", encoding="utf-8")
    lines: list[str] = []
    build(project, say=lines.append)
    assert "  · events has no data yet, so this build uses its offline sample." in lines
    sources = (project.pipeline / "models" / "ingestion" / "_sources.yml").read_text(encoding="utf-8")
    assert "- name: events" in sources and "- name: customers" in sources


@needs_extra
def test_setup_a_lake_folder_ingest_and_build(tmp_path, http, monkeypatch):
    """The done-when list: ml setup, a lake folder as ingestion/events.yml, ml ingest, ml build: the
    tables are in the raw store's sources, and in catalog.json under the model that reads them."""
    from metric_layer.build import build
    from metric_layer.project import load_project
    from metric_layer.scaffold import create_project

    project = load_project(create_project(tmp_path / "fresh"))
    shutil.copytree(FIXTURE, project.root / "lake" / "events")
    (project.ingestion / "events.yml").write_text(
        "version: 1\nlake:\n  url: ./lake/events\ntables:\n  customers:\n    path: customers/customers.csv\n"
        "    load: replace\n    columns: [customer_id, country, segment, created_at]\n    csv: {delimiter: \";\"}\n",
        encoding="utf-8")
    (project.pipeline / "models" / "staging" / "stg_events__customers.sql").parent.mkdir(parents=True, exist_ok=True)
    (project.pipeline / "models" / "staging" / "stg_events__customers.sql").write_text(
        "select customer_id, country from {{ source('events', 'customers') }}\n", encoding="utf-8")
    result, _ = run(project)
    assert result.ok, result.error
    build(project, say=lambda line: None)
    sources = (project.pipeline / "models" / "ingestion" / "_sources.yml").read_text(encoding="utf-8")
    assert "- name: events" in sources and "- name: customers" in sources
    catalog = json.loads((project.data / "catalog.json").read_text(encoding="utf-8"))
    model = next(m for m in catalog["models"] if m["name"] == "stg_events__customers")
    assert model["sources"] == ["events.customers"]


# ---- not here: Iceberg and Delta (A-CC2), a real bucket (A-CC1) -----------------------------------


def _extension_cached(name: str) -> bool:
    folder = lake.cache_dir() / "duckdb" / duckdb.__version__
    return any(folder.rglob(f"{name}.duckdb_extension*")) if folder.is_dir() else False


@pytest.mark.lake_ext
@pytest.mark.parametrize("kind", ["iceberg", "delta"])
def test_iceberg_and_delta_tables_load(kind, tmp_path):
    fixture = Path(__file__).parent / "fixtures" / "lake" / kind
    if not _extension_cached(kind) or not fixture.is_dir():
        pytest.skip(f"needs DuckDB's {kind} extension in ML_CACHE_DIR (the user's yes, A-CC2) and "
                    f"tests/fixtures/lake/{kind}/, made once it may be downloaded")
    source = lake.LakeSource("events", FILE, lake.Location("./lake", "file"),
                             (lake.LakeTable("orders", "orders", kind, "cursor", cursor="updated_at",
                                             primary_key=("order_id",)),), root=tmp_path)
    shutil.copytree(fixture, tmp_path / "lake")
    import dlt

    pipeline = dlt.pipeline("events", destination=dlt.destinations.duckdb(str(tmp_path / "raw.duckdb")),
                            dataset_name="events", pipelines_dir=str(tmp_path / "dlt"))
    pipeline.run(lake.make(source, {}, {"run": {}}))
    assert pipeline.dataset()["orders"].df().shape[0] > 0


@pytest.mark.skipif(not os.environ.get("ML_TEST_LAKE_URL"), reason="needs the user's test bucket (A-CC1): "
                    "ML_TEST_LAKE_URL, ML_TEST_LAKE_PATH and SOURCES__EVENTS__CREDENTIALS__*")
def test_a_real_bucket(project_copy):
    (project_copy.ingestion / "events.yml").write_text(
        f"version: 1\nlake:\n  url: {os.environ['ML_TEST_LAKE_URL']}\ntables:\n  sample:\n"
        f"    path: {os.environ.get('ML_TEST_LAKE_PATH', 'sample/*.parquet')}\n", encoding="utf-8")
    result, lines = run(project_copy)
    assert result.ok, result.error
    assert raw_rows(project_copy, "select count(*) from events.sample")[0][0] > 0
