# Lake sources: Parquet, CSV, JSON Lines, Iceberg and Delta with `ml ingest`

A lake source loads tables from S3, Google Cloud Storage, Azure, or a folder in your project into
the raw store, like any source in `ingestion/`. It needs no Python: it is one settings file,
`ingestion/<source>.yml`, with a `lake:` key, and no `ingestion/<source>.py` of the same name.

```yaml
# ingestion/events.yml: a data-lake source
version: 1
lake:
  url: s3://acme-lake/events/         # s3://, gs://, az:// or abfss://, or a folder in the project (./lake/events)
  region: us-east-1                   # S3 only; optional
tables:
  page_views:
    path: page_views/*.parquet        # a glob under url
    format: parquet
    load: new_files                   # only files that are new or changed since the last load
    primary_key: [view_id]            # rows with the same key replace older ones
  orders:
    path: warehouse/orders            # an Iceberg table's folder (the one holding metadata/)
    format: iceberg
    load: cursor
    cursor: updated_at                # rows newer than the last load
    primary_key: [order_id]
  customers:
    path: exports/customers.csv
    format: csv
    load: replace                     # read everything each time
    columns: [customer_id, country, segment, created_at]   # keep only these
lookback: 2d                          # re-read two days of cursor rows on each load
checks:                               # run before the new data replaces the old
  - table: orders
    not_null: [order_id, updated_at]
```

```
$ ml ingest

  Ingesting into data/raw.duckdb (local · duckdb)

  ✓ events   page_views: 2 new files, 1,204 rows · orders: 310 rows after 17 Dec 08:00 UTC · customers: 48,210 rows (replaced) · lookback 2 days · checks: 1 passed · 9.1 s

  Ready. Run ml build to use the new data.
```

Each table becomes `raw.<source>.<table>` (`raw.events.page_views`), and `ml build` reads it like
any ingested table. Builds never read the lake: `ml ingest` copies it into the raw store, so a
build stays offline and gives the same result each time, and a lake that is down never stops a
dashboard change.

Everything [ingestion.md](ingestion.md) says about sources holds for a lake source too: `start:`,
`lookback:`, `schema:`, `freshness:` and `checks:` in the same file, `ml ingest events --dev`,
backfills of cursor tables, samples, and the all-or-nothing load.

## Install

Lake sources need the `lake` extra (pyarrow, and the S3, Google Cloud Storage and Azure file
systems):

```
curl -LsSf https://metric-layer.github.io/install.sh | ML_EXTRAS=lake sh
pip install "metric-layer[lake]"          # or this, in your own environment
```

Without it, `ml ingest` says: `Lake sources need the lake extra. Re-run the installer with ML_EXTRAS=lake.`

## Settings

| Key | Values | Default | Rule |
|---|---|---|---|
| `lake.url` | `s3://bucket/prefix/`, `gs://bucket/prefix/`, `az://container/prefix/`, `abfss://container@account.dfs.core.windows.net/prefix/`, or a folder | required | A folder is relative to the project and stays inside it: no `..`, no absolute path, no `file://`, folders written with `/`. |
| `lake.region` | an AWS region | the credentials' | S3 only. |
| `lake.endpoint` | `https://…` | none | S3-compatible stores (MinIO, Cloudflare R2, Google Cloud Storage's S3 endpoint with HMAC keys), with an `s3://` url. `http://` only for this computer (`http://localhost:9000`). |
| `lake.catalog` | `{type: rest, uri, warehouse, namespace}` | none | An Iceberg REST catalog (Polaris, Glue's REST endpoint, Unity, Nessie). Every table is then an Iceberg table, and its `path` is its name in the catalog, `table` or `namespace.table`. |
| `tables.<name>` | lowercase letters and digits, words joined by single `_`, at most 63 characters | 1 to 100 tables | Becomes `raw.<source>.<name>`. |
| `path` | a glob, a folder or a file under `url` | the table's name | No `..`, no leading `/`. A folder means every file of the table's format in it, at any depth (`page_views` reads `page_views/**/*.parquet`). |
| `format` | `parquet`, `csv`, `jsonl`, `iceberg`, `delta` | from the path's extension (`.parquet`, `.csv`, `.jsonl`, `.ndjson`) | Needed for a folder. |
| `load` | `new_files`, `cursor`, `replace` | `cursor` when `cursor` is set, else `new_files` for files, `replace` for Iceberg and Delta | `new_files` is for Parquet, CSV and JSON Lines. |
| `cursor` | a date, timestamp or number column | none | Only with `load: cursor`. The source's `lookback:` re-reads that window. |
| `primary_key` | a list of columns | none | Rows merge on it. Without one, `new_files` and `cursor` append, and `replace` replaces. |
| `columns` | a list of columns | all | Keeps wide or personal columns out of the raw store. Must keep the `primary_key` and the `cursor`. |
| `csv` | `{delimiter, header, quote, encoding}` | `,`, `true`, `"`, `utf-8` | CSV only. `encoding` is `utf-8`, `utf-16` or `latin-1`. Without a header, columns are `f0`, `f1`, … |

Every mistake names the file and its line:

```
ingestion/events.yml, line 7
page_views: load: must be new_files, cursor or replace, not soon.
```

## How each table loads

- **`new_files`**: on each load, the files that are new or changed since the last load. In a store,
  that is a file whose modification time is newer than the newest one read before. In a folder of
  the project, a file whose bytes changed: a fresh checkout, which gives every file a new time (as
  the cloud's runs do), reads nothing again. A changed file is read again, so give the table a
  `primary_key` for its rows to replace the old ones; the table then also gets a column
  `_ml_file_modified`, the time of the file each row came from, and when one load reads a key twice
  (the first load, or a full refresh) the row from the newest file wins.
  `ml ingest events --full-refresh` reads every file again.
- **`cursor`**: every file is read, and only rows whose cursor is newer than the last load's
  newest are kept; `lookback:` (or `--lookback 7d`) reaches further back, for rows that arrive
  late. When one load reads a key twice (a restated row, or the lookback's window), the row with
  the newest cursor wins. Rows with no cursor value load each time, so give such a table a
  `primary_key`. `ml ingest events --start 2026-01-01 --end 2026-01-31` backfills a range. A lookback
  or a backfill reads rows again, so the table needs a `primary_key`. A backfill merges its range's
  rows on the key, newest or not: when the cursor is the time a row last changed (`updated_at`), a
  backfill of an older range can bring back an older version of a row; `--full-refresh` reads
  everything instead.
- **`replace`**: everything, each time.

Files and folders whose names start with `.` or `_` are left out (Spark's `_SUCCESS` and
`_temporary/`, `.crc` files), and a `path` that names a folder with an extension (Spark's
`page_views.parquet/`) means the files in it. In a folder of the project, a link that stays inside
the lake's folder is followed, and one that leads out of it stops the load. A table no file matches
is left alone on that load, with a warning: a `replace` table keeps its rows. Times in the ingest
line are in UTC when the cursor's values have a zone. JSON Lines files hold one JSON object per line; nested lists become tables of their own,
as dlt names them (`raw.events.clicks__items`). A CSV column's type is read from the file's first
16 MB; a later value that doesn't fit it (text in a column of numbers) stops the load, naming the file.

## Credentials

Secrets never go in the file. `ml ingest` reads them from dlt's variables, or from
`.dlt/secrets.toml` on your computer (`[sources.events.credentials]`); in the cloud, from the
environment's secret variables, which reach only runs.

| Store | Variables (for source `events`) |
|---|---|
| S3 and S3-compatible | `SOURCES__EVENTS__CREDENTIALS__AWS_ACCESS_KEY_ID`, `…__AWS_SECRET_ACCESS_KEY`, and `…__AWS_SESSION_TOKEN` for temporary keys. On your computer, without them, the machine's AWS profile (`AWS_PROFILE`). |
| Google Cloud Storage | `…__CREDENTIALS__PROJECT_ID`, `…__CLIENT_EMAIL`, `…__PRIVATE_KEY` (a service account's key). On your computer, without them, the machine's Google credentials. Or HMAC keys as S3 keys, with `lake.endpoint: https://storage.googleapis.com` and an `s3://` url. |
| Azure | `…__CREDENTIALS__AZURE_STORAGE_ACCOUNT_NAME` (an `abfss://` url names it too), and `…__AZURE_STORAGE_ACCOUNT_KEY` or `…__AZURE_STORAGE_SAS_TOKEN`. |
| Iceberg REST catalog | `SOURCES__EVENTS__CATALOG__TOKEN`, or `…__CATALOG__CLIENT_ID` and `…__CATALOG__CLIENT_SECRET`. |

The key needs to list and read: on S3, `s3:ListBucket` and `s3:GetObject` on the url.

## Iceberg and Delta

Iceberg and Delta tables are read with DuckDB, in a connection of their own (never the one that
serves dashboards), in batches of at most 100,000 rows. DuckDB reads them with its `iceberg` and
`delta` extensions (and `httpfs` for S3 and Google Cloud Storage, `azure` for Azure, `aws` for the
machine's AWS profile), from `ML_CACHE_DIR/duckdb/<DuckDB's version>/`; `ML_CACHE_DIR` is
`~/.cache/metric-layer` on Linux, `~/Library/Caches/metric-layer` on a Mac and
`%LOCALAPPDATA%\metric-layer\cache` on Windows. Parquet, CSV and JSON Lines need no extension.

**This version of ml doesn't download DuckDB's extensions**, so it reads Iceberg and Delta tables
only where the extensions are already in that folder; otherwise the table stops the load and says
so. A later version downloads each one once, from extensions.duckdb.org (about 145 MB for
`httpfs`, `iceberg` and `delta`), and `ML_DUCKDB_EXTENSION_DOWNLOADS=0` keeps it from doing that.

A table's `path` is its folder: the one that holds `metadata/` (Iceberg) or `_delta_log/` (Delta).
With `lake.catalog`, ml attaches the REST catalog and reads `namespace.table` from it. DuckDB reads
Google Cloud Storage through its S3 endpoint: for Iceberg and Delta tables there, write the url as
`s3://<bucket>/…` with `endpoint: https://storage.googleapis.com` and HMAC keys as the S3 keys.

## Errors

| Problem | What ml says |
|---|---|
| Both `events.py` and `events.yml` with `lake:` | `ingestion/events.yml, line 2`<br>`events has a Python source (ingestion/events.py) and a lake: key. Keep one.` |
| A missing credential | `events needs AWS_ACCESS_KEY_ID. Set SOURCES__EVENTS__CREDENTIALS__AWS_ACCESS_KEY_ID, or add it to .dlt/secrets.toml. In the cloud, add it as a secret variable on the environment.` |
| Access denied | `s3://acme-lake/events/ answered 403 Access Denied. The key needs s3:ListBucket and s3:GetObject on it.` |
| No files match | printed, and the source goes on: `! events.page_views: no files match page_views/*.parquet.` (a `min_rows` check makes it an error) |
| Not an Iceberg table | `events.orders: warehouse/orders has no Iceberg metadata/ folder. Point path at the table's folder.` |
| `--start` on a `new_files` table | `events.page_views loads new files, so --start doesn't apply. Use ml ingest events --full-refresh to reload every file.` |
| A lookback, and no `cursor` table | `events has no table with load: cursor, so a lookback doesn't apply: new files load once, and replace reads everything.` |
| A lookback or a backfill, and a cursor table with no key | `ingestion/events.yml, line 12`<br>`orders: lookback: re-reads rows, so it needs a primary_key, the columns that make a row the same row, for the rows read again to replace the old ones.` |
| A link out of the lake's folder | `events.page_views: page_views/latest.parquet leads out of ./lake/events through a link.` |
| A DuckDB extension that isn't there | `events.orders needs DuckDB's iceberg extension, which this version of ml doesn't download, so it can't read Iceberg or Delta tables yet. Parquet, CSV and JSON Lines tables load as they are.` (Once ml downloads them, without the internet: `… which ml downloads once (about 46 MB) from extensions.duckdb.org. Connect to the internet and run ml ingest again.`) |
| The extra isn't installed | `Lake sources need the lake extra. Re-run the installer with ML_EXTRAS=lake.` |
| A folder that isn't there | `events: ./lake/events isn't a folder in the project (lake.url in ingestion/events.yml).` |

## Size

Managed DuckDB environments in the cloud keep at most 1 GB of raw data and a 300 MB warehouse.
Bigger lakes belong on a Snowflake environment, where `ml ingest` writes the environment's raw
schemas; `columns:` and `checks:` keep what is copied small and right.
