"""The raw store: the data `ml ingest` loads (contract 2.2, track P3).

DuckDB targets share one file, data/raw.duckdb, which dbt attaches read-only as
`raw`: one schema per source (raw.exchange_rates.rates), dlt's own tables beside
the data (`_dlt_*`, never declared to dbt), and `_ml`, ml's own records
(`_ml.samples`: which sources hold their offline sample). Snowflake targets keep
each source in a schema of the target's database, `<SCHEMA>_RAW_<SOURCE>`
(Target.raw_location), with dlt's state in the same schema; nothing is copied.

Every change to the DuckDB file goes through a copy (`transaction`):
data/raw.duckdb is copied to data/building/raw.duckdb, the copy is changed (dlt
loads, samples, `ml snapshot`), and it replaces the file only when the whole
block passed. A failed or stopped run changes nothing, and a failed first run
can't leave an empty file behind (the spike's traps).

Only this module and warehouse.py import a database driver (2.0 rule 5). `ml
build` loads samples here with DuckDB's CSV reader, never with dlt, so builds
stay offline (2.2's safeguard 7).
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Iterator, Mapping

import duckdb

from . import oscompat
from .files import ProjectError

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target

ML_SCHEMA = "_ml"  # ml's records in the raw store; starts with _, so no source can take it
SAMPLES = "samples"  # _ml.samples (source, table_name, loaded_at)
DLT_PREFIX = "_dlt_"  # dlt's own tables: state, loads, versions
STAGING_SUFFIX = "_staging"  # dlt's <dataset>_staging schemas (merge loads)
# A table name a sample file may give: one dlt's snake_case naming keeps as it is (no
# leading, trailing or doubled _), so live data lands in the same table.
TABLE_NAME = re.compile(r"^[a-z](?:_?[a-z0-9]){0,62}\Z")
SNOWFLAKE_EXTRA = "Snowflake targets need the snowflake extra. Re-run the installer with ML_EXTRAS=snowflake."
SAMPLE_VIEW = "ml_sample_csv"  # the name a sample file is read under while it is copied into a table


@dataclass(frozen=True)
class SourceData:
    """What the raw store holds for one source."""

    tables: dict[str, int] = field(default_factory=dict)  # data table -> rows (dlt's _dlt_* tables left out)
    sample: bool = False  # holds its offline sample (_ml.samples), not live data
    loaded_at: datetime | None = None  # the last load (UTC): dlt's _dlt_loads, or the sample's

    @property
    def has_data(self) -> bool:
        return bool(self.tables)


def quote(name: str) -> str:
    """A DuckDB identifier, quoted."""
    return '"' + name.replace('"', '""') + '"'


COPY_PREFIX = "raw-"  # data/building/raw-<pid>/raw.duckdb: each run's own copy


def building_folder(target: Target) -> Path:
    """Where copies are changed: next to the raw store, so the swap never crosses a disk."""
    return target.raw_path.parent / "building"


def _wal(path: Path) -> Path:
    return path.with_name(path.name + ".wal")


def checkpoint(path: Path) -> None:
    """Opens the file read-write and closes it, which folds any write-ahead log
    into it (DuckDB checkpoints on close). Also proves the file is a DuckDB file."""
    try:
        connection = duckdb.connect(str(path))
    except duckdb.Error as error:
        raise ProjectError(f"{path.name} can't be opened as a DuckDB file: {error}") from None
    try:
        connection.execute("checkpoint")
    finally:
        connection.close()


@contextmanager
def transaction(project: Project, target: Target) -> Iterator[Path | None]:
    """Copy and swap (2.2's safeguard 2), for `ml ingest`, the sample load and
    `ml snapshot` (D29). DuckDB: yields this run's copy of data/raw.duckdb
    (data/building/raw-<pid>/raw.duckdb, empty when there is no store yet) and moves
    it over data/raw.duckdb only if the block ends without an exception; the copy's
    folder is always removed. Each run has its own copy, so nothing a killed run
    left behind can write into the next one's. Snowflake: yields None and does
    nothing (dlt loads in place). The caller holds the project lock."""
    if target.type != "duckdb" or target.raw_path is None:
        yield None
        return
    live = target.raw_path
    building = building_folder(target)
    for leftover in building.glob(f"{COPY_PREFIX}*"):  # copies of runs that were killed
        shutil.rmtree(leftover, ignore_errors=True)
    copy = building / f"{COPY_PREFIX}{os.getpid()}" / live.name
    try:
        try:
            copy.parent.mkdir(parents=True, exist_ok=True)
            if live.exists():
                if _wal(live).exists():
                    checkpoint(live)  # what the log holds belongs in the copy, and must not outlive the swap
                shutil.copy2(live, copy)
        except OSError as error:
            raise ProjectError(
                f"data/{live.name} couldn't be copied ({error.strerror or error}). Nothing was changed."
            ) from None
        yield copy
        if not copy.exists():  # nothing was written: an empty store, so the swap leaves a real file
            duckdb.connect(str(copy)).close()
        checkpoint(copy)
        if _wal(copy).exists():
            raise ProjectError(f"{copy.name} still has a write-ahead log after a checkpoint; the copy wasn't swapped in.")
        try:
            oscompat.replace(copy, live)
        except oscompat.FileInUseError as error:  # Windows: D19.4's sentence names the file and the fix
            raise ProjectError(f"{error} Nothing was changed.") from None
        except OSError as error:
            raise ProjectError(
                f"The new raw store couldn't be put in place ({error.strerror or error}: {live.name}). "
                "Nothing was changed."
            ) from None
    finally:
        shutil.rmtree(copy.parent, ignore_errors=True)


def _connect(path: Path, read_only: bool) -> duckdb.DuckDBPyConnection:
    return duckdb.connect(str(path), read_only=read_only)


def memory_connection() -> duckdb.DuckDBPyConnection:
    """A DuckDB connection in memory, never the raw store or the warehouse: what ml ingest's child
    reads a lake's Iceberg and Delta tables with (Part 12, 12.3.7; rule 5 keeps the driver here).
    It installs and loads no extension by itself, where DuckDB would download one the first time
    a query names it (iceberg_scan, delta_scan, an s3:// path): lake.py loads what it needs."""
    return duckdb.connect(":memory:", config={"autoinstall_known_extensions": False,
                                              "autoload_known_extensions": False})


def _tables(connection: duckdb.DuckDBPyConnection) -> dict[str, list[str]]:
    """schema -> tables in the file's own catalog, dlt's tables and ml's left out."""
    rows = connection.execute(
        "select table_schema, table_name from information_schema.tables "
        "where table_catalog = current_database() and table_type = 'BASE TABLE' order by 1, 2"
    ).fetchall()
    found: dict[str, list[str]] = {}
    for schema, table in rows:
        if schema == ML_SCHEMA or table.startswith(DLT_PREFIX):
            continue
        found.setdefault(schema, []).append(table)
    return found


def _samples(connection: duckdb.DuckDBPyConnection) -> dict[str, float]:
    """source -> when its sample was loaded (epoch seconds)."""
    exists = connection.execute(
        "select count(*) from information_schema.tables where table_catalog = current_database() "
        "and table_schema = ? and table_name = ?",
        [ML_SCHEMA, SAMPLES],
    ).fetchone()[0]
    if not exists:
        return {}
    rows = connection.execute(
        f"select source, max(epoch(loaded_at)) from {quote(ML_SCHEMA)}.{quote(SAMPLES)} group by source"
    ).fetchall()
    return {source: when for source, when in rows}


def _last_load(connection: duckdb.DuckDBPyConnection, schema: str) -> float | None:
    """When dlt last finished a load into this schema (epoch seconds)."""
    try:
        row = connection.execute(
            f"select max(epoch(inserted_at)) from {quote(schema)}.{quote(DLT_PREFIX + 'loads')} where status = 0"
        ).fetchone()
    except duckdb.Error:
        return None
    return row[0] if row else None


def _utc(epoch: float | None) -> datetime | None:
    return datetime.fromtimestamp(epoch, timezone.utc).replace(microsecond=0) if epoch is not None else None


def inventory(path: Path, sources: list[str]) -> dict[str, SourceData]:
    """What a DuckDB raw store holds for each source, read-only. A missing file
    holds nothing."""
    if not path.exists():
        return {name: SourceData() for name in sources}
    try:
        connection = _connect(path, read_only=True)
    except duckdb.Error as error:
        raise ProjectError(f"data/{path.name} can't be read: {error}") from None
    try:
        tables, samples = _tables(connection), _samples(connection)
        found = {}
        for name in sources:
            counts = {
                table: connection.execute(f"select count(*) from {quote(name)}.{quote(table)}").fetchone()[0]
                for table in tables.get(name, [])
            }
            sample = name in samples and bool(counts)
            loaded = samples.get(name) if sample else _last_load(connection, name)
            found[name] = SourceData(counts, sample, _utc(loaded))
        return found
    finally:
        connection.close()


def load_samples(path: Path, samples: Mapping[str, Mapping[str, Path]], when: datetime | None = None) -> None:
    """Loads each source's CSV files into schema <source> of the copy at `path`, one
    table per file, with DuckDB's CSV reader (a header row; ISO dates are read as
    dates), and records them in _ml.samples. Each schema is made afresh: ml owns it."""
    when = when or datetime.now(timezone.utc)
    connection = _connect(path, read_only=False)
    try:
        _ensure_samples_table(connection)
        for source, tables in samples.items():
            _drop_source(connection, source)
            connection.execute(f"create schema {quote(source)}")
            for table, csv in tables.items():
                try:  # an open file, not a path: DuckDB would expand *, ? and [ in a path as a glob
                    with open(csv, "rb") as handle:
                        connection.register(SAMPLE_VIEW, connection.read_csv(handle, header=True))
                        try:
                            connection.execute(f"create table {quote(source)}.{quote(table)} as "
                                               f"select * from {SAMPLE_VIEW}")
                        finally:
                            connection.unregister(SAMPLE_VIEW)
                except (duckdb.Error, OSError) as error:
                    raise ProjectError(f"{Path(csv).name} can't be read as a sample of {source}: {error}") from None
                connection.execute(
                    f"insert into {quote(ML_SCHEMA)}.{quote(SAMPLES)} values (?, ?, ?)", [source, table, when]
                )
    finally:
        connection.close()


def _ensure_samples_table(connection: duckdb.DuckDBPyConnection) -> None:
    connection.execute(f"create schema if not exists {quote(ML_SCHEMA)}")
    connection.execute(
        f"create table if not exists {quote(ML_SCHEMA)}.{quote(SAMPLES)} "
        "(source varchar, table_name varchar, loaded_at timestamptz)"
    )


def _drop_source(connection: duckdb.DuckDBPyConnection, source: str) -> None:
    """Drops a source's schema and dlt's staging schema beside it, and forgets its sample."""
    for schema in (source, source + STAGING_SUFFIX):
        connection.execute(f"drop schema if exists {quote(schema)} cascade")
    if _samples_table_exists(connection):
        connection.execute(f"delete from {quote(ML_SCHEMA)}.{quote(SAMPLES)} where source = ?", [source])


def _samples_table_exists(connection: duckdb.DuckDBPyConnection) -> bool:
    return bool(connection.execute(
        "select count(*) from information_schema.tables where table_catalog = current_database() "
        "and table_schema = ? and table_name = ?",
        [ML_SCHEMA, SAMPLES],
    ).fetchone()[0])


def drop_samples(path: Path, sources: list[str]) -> list[str]:
    """Before the first live load of a source that holds its sample: drops its
    schema in the copy at `path` and its rows in _ml.samples, so sample and live
    data never mix. Returns the sources that held a sample."""
    if not path.exists():
        return []
    connection = _connect(path, read_only=False)
    try:
        held = [name for name in sources if name in _samples(connection)]
        for name in held:
            _drop_source(connection, name)
        return held
    finally:
        connection.close()


def views_reading_raw(path: Path | None) -> list[tuple[str, str]]:
    """(schema, view) for each view of a built DuckDB warehouse that works only with
    the raw store attached: each view is bound (select ... limit 0) on a connection
    that has no `raw`, the way dashboards read the warehouse. Catches the views whose
    SQL names raw.<source>.<table> itself, which dbt's manifest doesn't show."""
    if path is None or not path.exists():
        return []
    connection = _connect(path, read_only=True)
    try:
        views = connection.execute(
            "select schema_name, view_name from duckdb_views() "
            "where not internal and database_name = current_database() order by 1, 2"
        ).fetchall()
        found = []
        for schema, view in views:
            try:
                connection.execute(f"select * from {quote(schema)}.{quote(view)} limit 0")
            except duckdb.Error as error:
                text = str(error).lower()
                if '"raw.' in text or 'catalog "raw"' in text or "catalog with name raw" in text:
                    found.append((schema, view))
        return found
    finally:
        connection.close()


def table_counts(path: Path, source: str) -> dict[str, int]:
    """Rows in each data table of one source, in the file at `path`."""
    return inventory(path, [source])[source].tables


def snowflake_extra_installed() -> bool:
    """Whether the snowflake extra is installed (its connector), without importing it."""
    try:
        return importlib.util.find_spec("snowflake.connector") is not None
    except (ImportError, ValueError):
        return False


def require_snowflake_extra() -> None:
    if not snowflake_extra_installed():
        raise ProjectError(SNOWFLAKE_EXTRA)


# ---- what each load recorded (D22.8) ---------------------------------------------------

LOADS = "loads"  # _ml.loads: one row per source, its last load's facts, for build.json


def record_loads(path: Path, rows: list[dict]) -> None:
    """Writes each source's last-load facts into the copy at `path` (replacing the
    source's earlier row): whether it can be backfilled, its lookback, its checks and
    freshness, and the start: setting its first load used."""
    if not rows:
        return
    connection = _connect(path, read_only=False)
    try:
        connection.execute(f"create schema if not exists {quote(ML_SCHEMA)}")
        connection.execute(
            f"create table if not exists {quote(ML_SCHEMA)}.{quote(LOADS)} (source varchar primary key, "
            "loaded_at timestamptz, facts varchar)"
        )
        when = datetime.now(timezone.utc)
        for row in rows:
            connection.execute(f"delete from {quote(ML_SCHEMA)}.{quote(LOADS)} where source = ?", [row["source"]])
            connection.execute(f"insert into {quote(ML_SCHEMA)}.{quote(LOADS)} values (?, ?, ?)",
                               [row["source"], when, json.dumps(row, default=str)])
    finally:
        connection.close()


def load_records(path: Path) -> dict[str, dict]:
    """source -> the facts its last load recorded (empty for a store without any)."""
    if not path.exists():
        return {}
    try:
        connection = _connect(path, read_only=True)
    except duckdb.Error:
        return {}
    try:
        exists = connection.execute(
            "select count(*) from information_schema.tables where table_catalog = current_database() "
            "and table_schema = ? and table_name = ?", [ML_SCHEMA, LOADS]).fetchone()[0]
        if not exists:
            return {}
        found = {}
        for source, facts in connection.execute(f"select source, facts from {quote(ML_SCHEMA)}.{quote(LOADS)}").fetchall():
            try:
                found[source] = json.loads(facts)
            except ValueError:
                continue
        return found
    finally:
        connection.close()


# ---- describing the raw tables (Part 12, 12.5.3: Generate's input) --------------------

@dataclass(frozen=True)
class RawColumn:
    name: str
    type: str  # DuckDB's type name: BIGINT, DECIMAL(10,2), VARCHAR
    distinct: int | None = None  # approximate; None without statistics
    nulls: int | None = None


@dataclass(frozen=True)
class RawTable:
    source: str
    table: str
    relation: str  # raw.events.orders: what a model reads (through {{ source() }})
    rows: int
    primary_key: tuple[str, ...]  # dlt's, when dlt loaded the table
    stats: str  # "complete", "rows_only" or "skipped"
    reason: str | None  # why statistics are rows_only or skipped
    columns: tuple[RawColumn, ...]


DESCRIBE_LIMITS = {"max_rows": 10_000_000, "max_columns": 200, "seconds": 30.0}
SKIPPED_SCHEMAS = ("main", "information_schema", "pg_catalog", "snapshots", ML_SCHEMA)


def _primary_keys(connection, schema: str) -> dict[str, tuple[str, ...]]:
    """table -> its primary key, from the newest schema dlt stored in <schema>._dlt_version."""
    try:
        row = connection.execute(
            f"select schema from {quote(schema)}.{quote(DLT_PREFIX + 'version')} order by inserted_at desc limit 1"
        ).fetchone()
        stored = json.loads(row[0]) if row else {}
    except (duckdb.Error, ValueError, TypeError):
        return {}
    keys = {}
    for table, definition in (stored.get("tables") or {}).items():
        columns = definition.get("columns") or {}
        keys[table] = tuple(name for name, column in columns.items() if column.get("primary_key"))
    return keys


def describe_tables(project: Project, target: Target, stats: bool = True,
                    limits: Mapping[str, float] | None = None) -> list[RawTable]:
    """Every raw table, read-only, at build: its columns and types, dlt's primary key,
    its row count and, with `stats`, approximate distinct and null counts per column
    (one query per table, only for tables of at most `max_rows` rows and `max_columns`
    columns, within `seconds` for the whole call). Every schema counts, a source whose
    file is gone included; dlt's own tables, its staging schemas, ml's records and
    snapshots are left out. Snowflake targets get [] until the package can query
    Snowflake at build (track P4)."""
    if target.type != "duckdb" or target.raw_path is None or not target.raw_path.exists():
        return []
    limits = {**DESCRIBE_LIMITS, **dict(limits or {})}
    deadline = time.monotonic() + float(limits["seconds"])
    connection = _connect(target.raw_path, read_only=True)
    try:
        columns_of: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for schema, table, column, kind in connection.execute(
            "select table_schema, table_name, column_name, data_type from information_schema.columns "
            "where table_catalog = current_database() order by table_schema, table_name, ordinal_position"
        ).fetchall():
            if (schema in SKIPPED_SCHEMAS or schema.endswith(STAGING_SUFFIX) or table.startswith(DLT_PREFIX)
                    or column.startswith(DLT_PREFIX)):
                continue
            columns_of.setdefault((schema, table), []).append((column, kind))
        found = []
        keys_of: dict[str, dict] = {}
        for (schema, table), columns in sorted(columns_of.items()):
            relation = f"{quote(schema)}.{quote(table)}"
            rows = connection.execute(f"select count(*) from {relation}").fetchone()[0]
            keys = keys_of.setdefault(schema, _primary_keys(connection, schema)).get(table, ())
            state, reason, described = "complete", None, [RawColumn(name, kind) for name, kind in columns]
            if not stats:
                state, reason = "rows_only", "statistics weren't asked for"
            elif rows > limits["max_rows"]:
                state, reason = "rows_only", f"more than {int(limits['max_rows']):,} rows"
            elif len(columns) > limits["max_columns"]:
                state, reason = "rows_only", f"more than {int(limits['max_columns'])} columns"
            elif time.monotonic() > deadline:
                state, reason = "skipped", f"the {limits['seconds']:g} s for statistics ran out"
            else:
                parts = ", ".join(f"approx_count_distinct({quote(name)}), count(*) - count({quote(name)})"
                                  for name, _ in columns)
                values = connection.execute(f"select {parts} from {relation}").fetchone()
                described = [RawColumn(name, kind, int(values[2 * i] or 0), int(values[2 * i + 1] or 0))
                             for i, (name, kind) in enumerate(columns)]
            found.append(RawTable(schema, table, f"raw.{schema}.{table}", int(rows), keys, state, reason,
                                  tuple(described)))
        return found
    finally:
        connection.close()
