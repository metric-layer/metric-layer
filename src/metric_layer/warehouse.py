"""The warehouse: the only place that talks to a database.

Only this module and rawstore.py (the raw ingestion store) import a database
driver (a test checks it), which keeps "nothing outside the warehouse setting
names DuckDB" true. A `Warehouse` runs the SQL the engine compiles; a
`BuildContext` is what `ml build` builds into.

DuckDB, serving (ml dev, ml query, ml mcp, the cloud's API):

- One connection per workspace, and a cursor per query: one connection with a
  cursor per query served 16 threads at once.
- The connection is a private, in-memory DuckDB that attaches the warehouse file
  read-only, under the file's own name (compiled SQL names the catalog after the
  file). Private, because the DuckDB client keeps one database per file path in a
  process: a second plain connection to a swapped file would reach the old,
  cached database, and a second connection with other settings fails outright.
  Attaching gives every workspace its own settings and always the current file.
- Its time zone is the project's, so a timestamptz falls on the same day on a
  laptop and in the cloud; `memory_limit` and `threads` come from ServingLimits.
- Locked (bundles, the cloud): after the settings, extension loading, spilling and
  external access are turned off and the configuration is locked, so metric SQL
  and SQL blocks can't read files, load extensions or reach the network, and no
  SET works afterwards.
- A query that runs longer than the limit is interrupted (`cursor.interrupt()`
  from a timer): only that query stops, and the connection stays usable.
- Serving runs one SELECT statement per call, so nothing can detach the
  warehouse or change the connection for the queries that follow.
- When a build swaps a new file in, the next query waits for the queries in
  flight, closes the connection and attaches the new file.

DuckDB, building: the file in data/building/ is opened read-write in this process
only between dbt's runs (DuckDB allows one writer), and every step that passes
leaves it there until `finish()` swaps it, the built metrics and build.json into
place, in that order.

Snowflake (track P4, contract 2.9), at the end of this module: `SnowflakeWarehouse`
serves through a small pool of signed-in connections, and `SnowflakeBuild` builds
in place, with no new file and no swap of data. The connector is imported only
there, only when a Snowflake target is used, so DuckDB-only installs never need
the snowflake extra.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import threading
import time
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Iterator, Sequence

import duckdb
import pandas as pd

from . import oscompat
from .files import ProjectError

if TYPE_CHECKING:
    from .project import Project
    from .targets import SnowflakeSettings, Target

# What servers catch for a query the database refused (out of memory, a missing
# table), so they never import a driver themselves.
DatabaseError = duckdb.Error
# A size DuckDB takes for memory_limit (512MB, 2G, 4GiB, 80%, -1 or none), with no quote in it.
MEMORY = re.compile(
    r"^([1-9]\d{0,5}(\.\d{1,3})?\s*(B|K|M|G|T|KB|MB|GB|TB|KiB|MiB|GiB|TiB)|(100|[1-9]\d?)(\.\d{1,3})?%|-1|none)\Z",
    re.IGNORECASE,
)
ZONE = re.compile(r"^[A-Za-z0-9_+\-/]{1,64}\Z")

# The order matters: the time zone and limits first, then the lock. Putting the
# time zone in the same connect config as enable_external_access=false fails,
# because the ICU extension can't load once external access is off.
LOCK_STATEMENTS = (
    "SET autoinstall_known_extensions=false",
    "SET autoload_known_extensions=false",
    "SET allow_community_extensions=false",
    "SET max_temp_directory_size='0B'",  # no spilling: on Cloud Run /tmp is memory
    "SET enable_external_access=false",
    "SET lock_configuration=true",
)


@dataclass(frozen=True)
class ServingLimits:
    """Limits for queries that serve people. The cloud passes these; ml dev uses
    the defaults."""

    timeout_seconds: int = 30  # per query; enforced with interrupt() from a timer
    memory_limit: str = "512MB"  # DuckDB, per database instance
    threads: int = 2  # DuckDB
    max_rows: int = 1000  # rows a block or tool returns; more → truncated: true

    def __post_init__(self) -> None:
        for name in ("timeout_seconds", "max_rows"):
            value = getattr(self, name)
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0):
                raise ProjectError(f"ServingLimits.{name} must be a number from 0, not {value!r}.")


class QueryTimeout(ProjectError):
    """A serving query ran past its limit and was stopped."""


def timeout_error(seconds: float) -> ProjectError:
    shown = f"{seconds:g}"
    return QueryTimeout(f"This query took longer than {shown} s, so it was stopped. Narrow the dates or the split.")


class Warehouse(ABC):
    """Runs SQL for the engine and for the checks; knows nothing about metrics.

    Rule 21 (contract Part 11, N21): every query a served workspace runs goes
    through query(), or stream() for downloads, with bound parameters: metric SQL,
    values and picks, SQL blocks, pivots, explore and every later route. Nothing
    else opens the warehouse file or a database connection for serving, which is
    what lets the cloud's query worker (D45) take every DuckDB query out of its
    API: its RemoteDuckDbWarehouse is one more Warehouse."""

    dialect: str = "duckdb"

    @abstractmethod
    def query(
        self,
        sql: str,
        params: Sequence[object] = (),
        limits: ServingLimits | None = None,
        *,
        metrics: Sequence[str] = (),
    ) -> pd.DataFrame:
        """Runs one statement with bound parameters and returns its rows.

        `limits`, when given, bounds this query: its timeout_seconds replaces the
        warehouse's own, and at most limits.max_rows rows come back (ask for one
        more than you show to know a result was cut). Without it the warehouse's
        own limits apply and every row comes back. `metrics` names the metric
        columns, so a warehouse whose results need it (Snowflake) can cast them."""

    def stream(
        self,
        sql: str,
        params: Sequence[object] = (),
        batch_rows: int = 10_000,
        limits: ServingLimits | None = None,
    ) -> Iterator[pd.DataFrame]:
        """Runs one statement and yields its rows in frames of at most batch_rows
        (downloads, N31). It stops after limits.max_rows rows, or when the timeout
        passes; then the last frame's attrs["truncated"] says "rows" or "time".
        This fallback runs one query (one row more than the cap, to know it was
        cut); a warehouse with a cursor streams."""
        batch_rows = max(int(batch_rows), 1)
        cap = limits.max_rows if limits is not None and limits.max_rows else None
        truncated = None
        try:
            frame = self.query(sql, params, replace(limits, max_rows=cap + 1) if cap else limits)
        except QueryTimeout:
            frame, truncated = pd.DataFrame(), "time"
        if cap is not None and len(frame) > cap:
            frame, truncated = frame.iloc[:cap], "rows"
        for start in range(0, max(len(frame), 1), batch_rows):
            out = frame.iloc[start : start + batch_rows].reset_index(drop=True)
            if truncated and start + batch_rows >= len(frame):
                out.attrs["truncated"] = truncated
            yield out

    def run(self, sql: str, metrics: Sequence[str] = ()) -> pd.DataFrame:
        """Runs one compiled metric query: query() without parameters."""
        return self.query(sql, (), None, metrics=metrics)

    def sql(self, text: str, params: Sequence[object] = ()) -> pd.DataFrame:
        """Runs one statement with bound parameters: query() with the warehouse's limits."""
        return self.query(text, params)

    def cache_key(self) -> str:
        """Changes whenever the data served changes (a build swapped a file in, a
        new bundle): caches of values and results key on it. This default keys on
        this object and its stamp(): a warehouse whose data can change under the
        same object (a build into the same schema) overrides stamp() or this."""
        return f"{type(self).__name__}:{id(self)}:{self.stamp()!r}"

    @contextmanager
    def cursor(self) -> Iterator[object]:
        """A DB-API cursor for one query (DuckDB only)."""
        raise ProjectError(f"{self.dialect} has no cursor here.")
        yield  # pragma: no cover

    def close(self) -> None:
        pass

    def stamp(self) -> object:
        """Changes when the warehouse's data changes (a build swapped a file in)."""
        return None


class _ReadWriteLock:
    """Many queries at once, or one reopen: a reopen waits for the queries in flight."""

    def __init__(self) -> None:
        self._cond = threading.Condition(threading.Lock())
        self._readers = 0
        self._writing = False

    @contextmanager
    def read(self) -> Iterator[None]:
        with self._cond:
            while self._writing:
                self._cond.wait()
            self._readers += 1
        try:
            yield
        finally:
            with self._cond:
                self._readers -= 1
                if not self._readers:
                    self._cond.notify_all()

    @contextmanager
    def write(self) -> Iterator[None]:
        with self._cond:
            while self._writing:
                self._cond.wait()
            self._writing = True
            while self._readers:
                self._cond.wait()
        try:
            yield
        finally:
            with self._cond:
                self._writing = False
                self._cond.notify_all()


def _file_stamp(path: Path) -> tuple | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _has_rows(cursor: duckdb.DuckDBPyConnection) -> bool:
    chunk = cursor.fetch_df_chunk(1)
    return chunk is not None and len(chunk) > 0


def _execute(cursor: duckdb.DuckDBPyConnection, sql: str, params: Sequence[object]) -> None:
    if params:
        cursor.execute(sql, list(params))
    else:
        cursor.execute(sql)  # no parameters: a ? inside the SQL's text stays text


class DuckDbWarehouse(Warehouse):
    """A DuckDB file, read through one private connection (see the module's notes)."""

    dialect = "duckdb"

    def __init__(
        self,
        path: Path,
        *,
        timezone: str | None = None,
        limits: ServingLimits | None = None,
        locked: bool = False,
        read_only: bool = True,
    ):
        if locked and not read_only:
            raise ValueError("A locked warehouse is read-only.")
        self.path = Path(path)
        self.timezone = timezone
        self.limits = limits
        self.locked = locked
        self.read_only = read_only
        self.catalog = self.path.stem
        self._connection: duckdb.DuckDBPyConnection | None = None
        self._opened: tuple | None = None
        self._lock = _ReadWriteLock()
        self._open_lock = threading.Lock()
        self._given = False
        self._retired = False

    @classmethod
    def from_connection(cls, connection: duckdb.DuckDBPyConnection, path: Path | None = None) -> DuckDbWarehouse:
        """Wraps a connection someone else opened and closes (older code and tests)."""
        warehouse = cls(path or Path("warehouse.duckdb"), read_only=False)
        warehouse._connection, warehouse._given = connection, True
        row = connection.execute("select current_database()").fetchone()
        warehouse.catalog = row[0] if row else warehouse.catalog
        return warehouse

    # ---- opening ----------------------------------------------------------------

    def _settings(self) -> list[str]:
        """The time zone and limits, checked: they come from a bundle or a setting,
        and run before the lock."""
        from .project import is_zone

        statements = []
        if self.timezone:
            if not ZONE.match(str(self.timezone)) or not is_zone(self.timezone):
                raise ProjectError(f"{self.timezone!r} isn't a time zone. Time zones look like Europe/London or UTC.")
            statements.append(f"SET GLOBAL TimeZone='{self.timezone}'")
        if self.limits is not None:
            memory, threads = str(self.limits.memory_limit), self.limits.threads
            if not MEMORY.match(memory):
                raise ProjectError(f"{memory!r} isn't a memory size. Sizes look like 512MB or 2GB.")
            if not isinstance(threads, int) or isinstance(threads, bool) or not 1 <= threads <= 256:
                raise ProjectError(f"threads must be a whole number from 1 to 256, not {threads!r}.")
            statements.append(f"SET GLOBAL memory_limit='{memory}'")
            statements.append(f"SET GLOBAL threads={threads}")
        return statements

    def _one_select(self, text: str) -> None:
        """Serving runs exactly one SELECT per call."""
        if not self.read_only:
            return
        statements = duckdb.extract_statements(text)
        if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
            raise ProjectError("Only one SELECT statement can run here.")

    def _open(self) -> duckdb.DuckDBPyConnection:
        if not self.path.exists():
            raise ProjectError("No warehouse yet. Run `ml build` first.")
        stamp = _file_stamp(self.path)
        if self.read_only:
            connection = duckdb.connect(":memory:")
            try:
                for statement in self._settings():
                    connection.execute(statement)
                path = self.path.as_posix().replace("'", "''")  # rule 17; DuckDB takes / on Windows too
                # TYPE duckdb: any other file type would load an extension before the lock.
                connection.execute(f"ATTACH '{path}' AS {_quote(self.catalog)} (TYPE duckdb, READ_ONLY)")
                connection.execute(f"USE {_quote(self.catalog)}")
                if self.locked:
                    for statement in LOCK_STATEMENTS:
                        connection.execute(statement)
            except BaseException:
                connection.close()
                raise
        else:
            connection = duckdb.connect(str(self.path))
            for statement in self._settings():
                connection.execute(statement)
        self._opened = stamp
        return connection

    def _ready(self) -> duckdb.DuckDBPyConnection:
        """The connection, reopened first if the file changed since it was opened."""
        if self._given:
            return self._connection
        if self._retired:
            raise ProjectError("This build connection was closed for a later step, so it can't run queries. "
                               "Ask the build for a new one (BuildContext.warehouse() or serving_connection()).")
        with self._open_lock:
            current = self._connection
            if current is not None and self.read_only and _file_stamp(self.path) != self._opened:
                current = None  # reopened below, once the queries in flight are done
            if current is not None:
                return current
        with self._lock.write():
            with self._open_lock:
                if self._connection is not None and (not self.read_only or _file_stamp(self.path) == self._opened):
                    return self._connection
                if self._connection is not None:
                    self._connection.close()
                    self._connection = None
                self._connection = self._open()
                return self._connection

    def stamp(self) -> object:
        return _file_stamp(self.path)

    # ---- running ----------------------------------------------------------------

    @contextmanager
    def cursor(self, timeout: float | None = None) -> Iterator[duckdb.DuckDBPyConnection]:
        """A cursor on the warehouse for one query, with the timeout armed: `timeout`
        seconds, else the limits' own."""
        if timeout is None and self.limits is not None:
            timeout = self.limits.timeout_seconds
        while True:
            connection = self._ready()
            with self._lock.read():
                if connection is not self._connection and not self._given:
                    continue  # reopened meanwhile; take the new one
                cursor = connection.cursor()
                try:
                    cursor.execute(f"USE {_quote(self.catalog)}")
                    timer, fired = None, threading.Event()
                    if timeout:

                        def stop(cursor=cursor) -> None:
                            fired.set()
                            cursor.interrupt()

                        timer = threading.Timer(timeout, stop)
                        timer.daemon = True
                        timer.start()
                    try:
                        yield cursor
                    except duckdb.InterruptException:
                        if fired.is_set():
                            raise timeout_error(timeout) from None
                        raise
                    finally:
                        if timer is not None:
                            timer.cancel()
                finally:
                    cursor.close()
            return

    def query(
        self,
        sql: str,
        params: Sequence[object] = (),
        limits: ServingLimits | None = None,
        *,
        metrics: Sequence[str] = (),
    ) -> pd.DataFrame:
        self._one_select(sql)
        with self.cursor(limits.timeout_seconds if limits is not None else None) as cursor:
            _execute(cursor, sql, params)
            if limits is None or not limits.max_rows:
                return cursor.df()
            frames, count = [], 0
            while count < limits.max_rows:
                chunk = cursor.fetch_df_chunk(1)
                if chunk is None or (len(chunk) == 0 and frames):
                    break
                frames.append(chunk)
                count += len(chunk)
                if len(chunk) == 0:
                    break
            frame = frames[0] if len(frames) == 1 else pd.concat(frames, ignore_index=True)
            return frame.iloc[: limits.max_rows].reset_index(drop=True)

    def stream(
        self,
        sql: str,
        params: Sequence[object] = (),
        batch_rows: int = 10_000,
        limits: ServingLimits | None = None,
    ) -> Iterator[pd.DataFrame]:
        """Yields the rows in frames. The read lock is held only while DuckDB runs
        and hands a chunk over, never while a frame is out with the consumer: a
        slow or stalled download never holds up a reopen (a build swapped a file
        in), and the same thread can query between frames. If the file was
        swapped meanwhile, the download stops with a message; the timeout runs
        from the start, so a stalled consumer still ends with truncated "time"."""
        self._one_select(sql)
        batch_rows = max(int(batch_rows), 1)
        cap = limits.max_rows if limits is not None and limits.max_rows else None
        timeout = limits.timeout_seconds if limits is not None else (self.limits.timeout_seconds if self.limits else None)
        vectors = max(1, -(-batch_rows // 2048))  # DuckDB hands rows over 2,048 at a time
        pending: list[pd.DataFrame] = []
        columns: list[str] = []
        sent, truncated = 0, None
        state: dict = {"connection": None, "cursor": None}
        timer, fired = None, threading.Event()

        def under_lock(work):
            """Runs work(cursor) under the read lock, on the connection the
            download started on."""
            with self._lock.read():
                if not self._given and state["connection"] is not self._connection:
                    raise ProjectError("The build changed while this download ran, so it stopped. Download it again.")
                return work(state["cursor"])

        try:
            while True:  # start: like cursor(), without keeping the lock
                connection = self._ready()
                with self._lock.read():
                    if connection is not self._connection and not self._given:
                        continue  # reopened meanwhile; take the new one
                    cursor = connection.cursor()
                    state.update(connection=connection, cursor=cursor)
                    cursor.execute(f"USE {_quote(self.catalog)}")
                    if timeout:

                        def stop(cursor=cursor) -> None:
                            fired.set()
                            cursor.interrupt()

                        timer = threading.Timer(timeout, stop)
                        timer.daemon = True
                        timer.start()
                    _execute(cursor, sql, params)
                    columns = [d[0] for d in cursor.description or []]
                break
            while truncated is None:
                chunk = under_lock(lambda c: c.fetch_df_chunk(vectors))
                more = chunk is not None and len(chunk) > 0
                if more:
                    pending.append(chunk)
                while pending and (sum(len(f) for f in pending) >= batch_rows or not more):
                    frame = pd.concat(pending, ignore_index=True) if len(pending) > 1 else pending[0]
                    out, rest = frame.iloc[:batch_rows], frame.iloc[batch_rows:]
                    pending = [rest] if len(rest) else []
                    if cap is not None and sent + len(out) >= cap:
                        beyond = len(out) > cap - sent or bool(pending) or (more and under_lock(_has_rows))
                        out = out.iloc[: cap - sent].reset_index(drop=True)
                        if beyond:
                            out.attrs["truncated"] = "rows"
                        sent += len(out)
                        truncated = "rows" if beyond else "done"
                        break
                    sent += len(out)
                    yield out.reset_index(drop=True)
                if truncated is not None:
                    yield out
                    return
                if not more:
                    break
        except duckdb.InterruptException:
            if not fired.is_set():
                raise
            truncated = "time"  # the time ran out: the download ends with what came
        finally:
            if timer is not None:
                timer.cancel()
            cursor = state["cursor"]
            if cursor is not None:
                try:
                    with self._lock.read():
                        cursor.close()
                except Exception:  # its connection was closed by a reopen
                    pass
        if truncated == "time" or sent == 0:
            frame = pd.concat(pending, ignore_index=True) if pending else pd.DataFrame(columns=columns)
            if truncated:
                frame.attrs["truncated"] = truncated
            yield frame.reset_index(drop=True)

    def cache_key(self) -> str:
        return f"duckdb:{self.path.as_posix()}:{_file_stamp(self.path)}"

    def write_table(self, schema: str, name: str, frame: pd.DataFrame) -> None:
        """Stores a DataFrame as <schema>.<name>, replacing it (builds only)."""
        if self.read_only:
            raise ProjectError("This warehouse is open read-only.")
        with self.cursor() as cursor:
            cursor.execute(f"create schema if not exists {_quote(schema)}")
            cursor.register("ml_frame", frame)
            try:
                cursor.execute(f"create or replace table {_quote(schema)}.{_quote(name)} as select * from ml_frame")
            finally:
                cursor.unregister("ml_frame")

    def retire(self) -> None:
        """Closes it for good: a build closes its connections between steps, and one
        reopened later would sit beside the writer DuckDB allows (or dbt) and fail."""
        self.close()
        self._retired = True

    def close(self) -> None:
        if self._given:
            return
        with self._lock.write():
            with self._open_lock:
                if self._connection is not None:
                    self._connection.close()
                    self._connection = None

    def __del__(self) -> None:  # a forgotten warehouse still lets its file go
        try:
            if self._connection is not None and not self._given:
                self._connection.close()
        except Exception:
            pass


# ---- serving --------------------------------------------------------------------


def open_warehouse(
    target: Target,
    *,
    timezone: str | None = None,
    limits: ServingLimits | None = None,
    locked: bool = False,
    credentials: SnowflakeSettings | None = None,
) -> Warehouse:
    """The warehouse that serves a target's last build. On Snowflake it reads as the
    reader identity (SNOWFLAKE_READER_*, else SNOWFLAKE_*; 2.1), unless the caller
    passes its own credentials."""
    if target.type == "duckdb":
        return DuckDbWarehouse(target.path, timezone=timezone, limits=limits or ServingLimits(), locked=locked)
    if target.type == "snowflake":
        from .targets import has_reader_variables, reader_settings

        require_snowflake(build=False)
        if credentials is not None:
            settings, variables = credentials, None
        else:
            settings = reader_settings(target)
            variables = "SNOWFLAKE_READER_" if has_reader_variables(os.environ) else "SNOWFLAKE_"
        return SnowflakeWarehouse(settings, timezone=timezone, limits=limits or ServingLimits(), locked=locked,
                                  stamp_path=target.build_info, variables=variables)
    raise ProjectError(f"Serving {target.type} targets isn't built yet in this branch.")


def open_bundle_warehouse(
    info: dict,
    folder: Path,
    *,
    timezone: str | None = None,
    limits: ServingLimits | None = None,
    locked: bool = True,
    credentials: SnowflakeSettings | None = None,
) -> Warehouse:
    """The warehouse that serves a bundle (Workspace.for_bundle): its DuckDB file,
    or, for a Snowflake build, the schema it was built into, read with the reader's
    credentials. Those come from the server, never from bundle.json, and must name
    the account, database and schema the bundle was built for (2.1)."""
    from .bundle import check_target

    warehouse = info.get("warehouse") if isinstance(info.get("warehouse"), dict) else {}
    kind = warehouse.get("type")
    zone = timezone or info.get("timezone") or "UTC"
    if kind == "duckdb":
        return DuckDbWarehouse(Path(folder) / str(warehouse["file"]), timezone=zone, limits=limits or ServingLimits(),
                               locked=locked)
    if kind == "snowflake":
        check_target(info, credentials)
        require_snowflake(build=False)
        return SnowflakeWarehouse(credentials, timezone=zone, limits=limits or ServingLimits(), locked=locked,
                                  stamp_path=Path(folder) / "bundle.json", variables=None)
    raise ProjectError(f"Serving {kind} bundles isn't built yet in this branch.")


# ---- building -------------------------------------------------------------------


class BuildContext(ABC):
    """What one `ml build` builds into, for one target.

    dbt.py takes the environment and arguments dbt needs from it; the predictions,
    @model code and the checks query `warehouse()`; and `finish()` makes the build
    current, only after every step has passed."""

    def __init__(self, project: Project, target: Target, *, today: date, timezone: str, partial: bool = False):
        self.project = project
        self.target = target
        self.today = today
        self.timezone = timezone
        self.partial = partial
        self.folder = target.building  # the build's own files until finish()
        self.vars: dict = {}  # more dbt --vars next to ml_today (hook 2: calendar.dbt_vars, D11)
        self.exports: list[dict] = []  # what the exports step made, for build.json (hook 9, D30)

    @property
    def manifest(self) -> Path:
        """Where the built metrics wait for finish()."""
        return self.folder / "semantic_manifest.json"

    @property
    def build_info(self) -> Path:
        return self.folder / "build.json"

    @property
    def dbt_manifest(self) -> Path:
        """Where dbt's own manifest.json waits for finish() (hook 10, D27.6)."""
        return self.folder / "dbt_manifest.json"

    @property
    def lineage(self) -> Path:
        """Where lineage.write puts lineage.json for this build (the target's
        building/ folder); finish() moves it in with the rest."""
        return self.folder / "lineage.json"

    @property
    def catalog(self) -> Path:
        """Where catalog.write puts catalog.json for this build (hook 5; it is
        target.building / "catalog.json"); finish() moves it in with the rest."""
        return self.folder / "catalog.json"

    @property
    def react(self) -> Path:
        """The folder react.compile_all fills with this build's compiled dashboards
        (hook 8); finish() moves it in as the target's react/ folder."""
        return self.folder / "react"

    @property
    def warehouse_path(self) -> Path | None:
        """DuckDB: the file dbt builds into (ML_WAREHOUSE_PATH)."""
        return None

    @property
    def raw_path(self) -> Path | None:
        """DuckDB: the raw store dbt attaches (ML_RAW_PATH)."""
        return None

    @abstractmethod
    def warehouse(self) -> Warehouse:
        """A read-write connection for the predictions and @model code. Close it
        before dbt runs again."""

    def serving_connection(self) -> Warehouse:
        """A locked, read-only connection over this build's warehouse, as serving
        opens one (2.7.6), without serving's limits: the check step runs every
        metric over all the data on it, and the metrics, SQL blocks and values_sql
        (D27.9), so a SQL block can't read files or reach the network in a build
        either. close() and finish() close it; build.py closes it before dbt runs
        again (hook 7) and before the exports write (hook 9)."""
        raise ProjectError(f"Checking {self.target.type} builds isn't built yet in this branch.")

    def final_manifest(self, manifest: dict) -> dict:
        """The built metrics as they will be served. The same, except on atomic
        Snowflake builds, which point them at the schemas the swap renames (D23)."""
        return manifest

    @abstractmethod
    def write_table(self, schema: str, name: str, frame: pd.DataFrame) -> None:
        """Stores a prediction or @model output."""

    @abstractmethod
    def finish(self) -> None:
        """Makes this build the current one."""


class DuckDbBuild(BuildContext):
    """Builds a new DuckDB file in the target's building/ folder.

    A full build starts from an empty file; a partial one (--select, --exclude)
    from a copy of the current build. Leftovers of an earlier failed build are
    removed first. A failed build leaves the current one untouched."""

    def __init__(self, project: Project, target: Target, *, today: date, timezone: str, partial: bool = False):
        super().__init__(project, target, today=today, timezone=timezone, partial=partial)
        self._warehouse: DuckDbWarehouse | None = None
        self._serving: DuckDbWarehouse | None = None
        building = self.warehouse_path
        for folder in (self.folder, building.parent):
            folder.mkdir(parents=True, exist_ok=True)
        leftovers = [building, building.with_name(building.name + ".wal"), self.manifest, self.build_info, self.lineage,
                     self._old_wal, self.dbt_manifest, self.catalog, self.react]
        for kept in [_previous(path) for path in leftovers]:  # a swap that couldn't undo left the only old copy
            if kept.exists():
                raise ProjectError(
                    f"{kept.as_posix()} is the only copy of a file an earlier build couldn't put back. "
                    "Copy it back by hand (or delete it if the file in data/ is right), then build again."
                )
        for leftover in leftovers:
            _remove(leftover)
        if partial:
            if not (target.path.exists() and target.manifest.exists() and target.build_info.exists()):
                raise ProjectError(
                    f"Nothing built yet for target {target.name}. "
                    "Run a full ml build first; --select builds part of an existing build."
                )
            if wal_of(target.path).exists():  # the copy would miss what the log holds
                raise ProjectError(wal_message(project, target.path, "--select builds from a copy of the warehouse, "
                                                                     "which would miss what that file holds. Run ml build without --select, or "))
            shutil.copy2(target.path, building)
        ensure_raw_store(target.raw_path)

    @property
    def warehouse_path(self) -> Path:
        return self.target.building_warehouse

    @property
    def _old_wal(self) -> Path:
        """Where the served file's leftover .wal waits during the swap: next to the
        new file, so moving it never crosses a disk."""
        return self.target.building_warehouse.with_name(self.target.path.name + ".wal.old")

    @property
    def raw_path(self) -> Path:
        return self.target.raw_path

    def warehouse(self) -> DuckDbWarehouse:
        self._close_serving()  # DuckDB: one writer, or readers
        if self._warehouse is None:
            self._warehouse = DuckDbWarehouse(self.warehouse_path, timezone=self.timezone, read_only=False)
        return self._warehouse

    def serving_connection(self) -> DuckDbWarehouse:
        if self._serving is None:
            if self._warehouse is not None:  # the writer lets go first
                self._warehouse.retire()
                self._warehouse = None
            self._serving = DuckDbWarehouse(self.warehouse_path, timezone=self.timezone, limits=None, locked=True)
        return self._serving

    def _close_serving(self) -> None:
        if self._serving is not None:
            self._serving.retire()  # an engine still holding it gets an error, never a second connection
            self._serving = None

    def close(self) -> None:
        self._close_serving()
        if self._warehouse is not None:
            self._warehouse.retire()
            self._warehouse = None

    def write_table(self, schema: str, name: str, frame: pd.DataFrame) -> None:
        self.warehouse().write_table(schema, name, frame)

    def finish(self) -> None:
        """Moves the warehouse, then the metrics, lineage.json and dbt's manifest
        (when the build wrote them) and build.json into place. Each was made next to
        where it goes, so no move crosses a disk; if one fails anyway, the ones
        already moved go back."""
        self.close()
        target = self.target
        moves = [(self.warehouse_path, target.path), (self.manifest, target.manifest)]
        if self.lineage.exists():
            moves.append((self.lineage, target.folder / "lineage.json"))
        if self.dbt_manifest.exists():
            moves.append((self.dbt_manifest, target.dbt_manifest))
        if self.catalog.exists():
            moves.append((self.catalog, target.folder / "catalog.json"))
        if self.react.is_dir():
            moves.append((self.react, target.folder / "react"))
        moves.append((self.build_info, target.build_info))
        # A .wal next to the served file belongs to the file being replaced (a writer
        # that died before a checkpoint); left there, DuckDB would replay it into the
        # new file and refuse to open it. It goes with the old file, and comes back
        # if the swap is undone.
        wal, kept = wal_of(target.path), self._old_wal
        if wal.exists():
            try:
                oscompat.replace(wal, kept)
            except OSError as error:
                raise ProjectError(f"{wal.as_posix()} couldn't be moved aside ({error.strerror or error}). "
                                   "Nothing was changed.") from None
        try:
            swap(moves)
        except BaseException:
            if kept.exists() and not wal.exists():
                oscompat.replace(kept, wal)
            raise
        try:
            kept.unlink(missing_ok=True)
        except OSError:
            pass  # the next build deletes it


# ---- a dbt project people already had (existing.py) -------------------------------


def _columns_of(rows) -> set[tuple[str, str]]:
    return {(str(schema).lower(), str(name).lower()) for schema, name in rows}


def empty_warehouse() -> DuckDbWarehouse:
    """A DuckDB in memory with nothing in it: enough to turn metrics into SQL without data."""
    return DuckDbWarehouse.from_connection(duckdb.connect(":memory:"))


def fails_on(own: Path, sql: str, catalog: str) -> str | None:
    """Why a metric's SQL can't work on the tables in `own`, the project's own DuckDB file,
    opened read-only under the name (`catalog`) the SQL uses; None when it runs, or when the
    file can't tell (the model isn't built there, or is a view over something else)."""
    with duckdb.connect(":memory:") as connection:
        try:
            path = own.resolve().as_posix().replace("'", "''")
            connection.execute(f"ATTACH '{path}' AS {_quote(catalog)} (TYPE duckdb, READ_ONLY)")
            connection.execute(f"select * from ({sql}) q limit 1").fetchall()
        except (duckdb.BinderException, duckdb.ConversionException) as error:
            return str(error).strip().splitlines()[0]
        except duckdb.Error:
            return None
    return None


def tables_in(own: Path) -> set[tuple[str, str]]:
    """(schema, name) of every table and view in a DuckDB file, lower case, opened read-only."""
    with _open_own(own) as connection:
        found = set()
        for kind in ("table", "view"):
            found |= _columns_of(connection.execute(f"select schema_name, {kind}_name from duckdb_{kind}s() "
                                                    "where database_name = current_database() and not internal").fetchall())
        return found


def describe_tables(own: Path, tables: Sequence[tuple[str, str]]) \
        -> dict[tuple[str, str], tuple[dict[str, str], dict[str, int], str | None]]:
    """For each of `tables` that is in the DuckDB file: its columns with their types, how many
    values each text column has, and a column whose value is different on every row, if there is
    one. Reads the file, never writes to it."""
    found = {}
    with _open_own(own) as connection:
        for schema, name in tables:
            relation = f"{_quote(schema)}.{_quote(name)}"
            try:
                columns = {str(row[0]): str(row[1]) for row in connection.execute(f"describe select * from {relation}").fetchall()}
                text = [c for c, kind in columns.items() if kind.upper().startswith(("VARCHAR", "BOOL", "ENUM"))]
                keys = [c for c in columns if c.lower() == "id" or c.lower().endswith("_id")]
                counts = ", ".join(["count(*)", *(f"count(distinct {_quote(c)})" for c in [*text, *keys])])
                rows, *distinct = connection.execute(f"select {counts} from {relation}").fetchone()
            except duckdb.Error:  # not built yet, or a view over something that's gone
                continue
            unique = [key for key, count in zip(keys, distinct[len(text):]) if rows and count == rows]
            found[(schema.lower(), name.lower())] = (columns, dict(zip(text, distinct)), unique[0] if unique else None)
    return found


def _open_own(own: Path) -> duckdb.DuckDBPyConnection:
    try:
        return duckdb.connect(str(own), read_only=True)
    except duckdb.Error as error:
        if "lock" in str(error).lower():
            raise ProjectError(f"{own.name} is open in another program, which keeps ml from reading it. "
                               "Close it there, then try again.") from None
        raise ProjectError(f"{own.name} can't be read: {str(error).splitlines()[0]}") from None


def link_tables(building: Path, own: Path, alias: str, built: set[tuple[str, str]], shown: str) -> set[tuple[str, str]]:
    """A view in the file being built for each table of `own`, the project's own DuckDB file,
    that dbt doesn't build itself (`built`, lower case). `own` is attached read-only, under the
    alias dbt's profile gives it. Returns the (schema, table) names, lower case."""
    linked: set[tuple[str, str]] = set()
    with duckdb.connect(str(building)) as connection:
        path = own.resolve().as_posix().replace("'", "''")
        try:
            connection.execute(f"ATTACH '{path}' AS {_quote(alias)} (TYPE duckdb, READ_ONLY)")
        except duckdb.Error as error:
            text = str(error)
            if "lock" in text.lower():
                raise ProjectError(f"{shown} is open in another program, which keeps ml from reading it. "
                                   "Close it there, then run ml build again.") from None
            raise ProjectError(f"{shown} can't be read: {text.splitlines()[0]}") from None
        listed = "select schema_name, {0}_name from duckdb_{0}s() where database_name = ? and not internal"
        theirs = [row for kind in ("table", "view") for row in connection.execute(listed.format(kind), [alias]).fetchall()]
        mine = _columns_of(connection.execute(listed.format("table"), [building.stem]).fetchall())
        for schema, name in sorted(theirs):
            key = (schema.lower(), name.lower())
            if key in built or key in mine or name.endswith(("__dbt_tmp", "__dbt_backup")):
                continue
            here = f"{_quote(building.stem)}.{_quote(schema)}"
            try:
                connection.execute(f"create schema if not exists {here}")
                connection.execute(f"create or replace view {here}.{_quote(name)} as "
                                   f"select * from {_quote(alias)}.{_quote(schema)}.{_quote(name)}")
            except duckdb.Error:  # a view of theirs over something that's gone: only a problem if a model reads it
                continue
            linked.add(key)
    return linked


def unreadable_views(building: Path, relations: Sequence[tuple[str, str]]) -> list[tuple[str, str]]:
    """Those of `relations` (schema, name) that are views and can't be read the way serving
    reads: from this file alone, locked."""
    if not relations:
        return []
    warehouse = DuckDbWarehouse(building, limits=None, locked=True)
    try:
        frame = warehouse.sql("select schema_name, view_name from duckdb_views() "
                              f"where database_name = '{warehouse.catalog}' and not internal")
        views = _columns_of(frame.itertuples(index=False))
        found = []
        for schema, name in relations:
            if (schema.lower(), name.lower()) not in views:
                continue
            try:
                warehouse.sql(f"select * from {_quote(schema)}.{_quote(name)} limit 0")
            except (ProjectError, duckdb.Error):
                found.append((schema, name))
        return found
    finally:
        warehouse.close()


def wal_of(path: Path) -> Path:
    """DuckDB's write-ahead log for a database file."""
    return path.with_name(path.name + ".wal")


def wal_message(project: Project, path: Path, why: str) -> str:
    try:
        shown = path.relative_to(project.root).as_posix()
    except ValueError:
        shown = path.as_posix()
    return (f"{shown}.wal is next to the warehouse: a program has it open, or one stopped while writing to it. "
            f"{why}close that program (or delete the .wal file if nothing has the warehouse open) and try again.")


def _previous(path: Path) -> Path:
    return path.with_name(path.name + ".previous")


def swap(moves: list[tuple[Path, Path]]) -> None:
    """Replaces each destination with its new file, in order. The files being
    replaced are kept (as hard links, so serving never sees a gap) until every
    move has worked. After any failure, Ctrl+C included, every file goes back:
    the old ones into place, the new ones back to where they were made."""
    kept: dict[Path, Path] = {}  # destination -> kept copy of what it held
    done: list[tuple[Path, Path]] = []  # (source, destination) already moved
    current: tuple[Path, Path] | None = None
    try:
        for source, destination in moves:
            current = (source, destination)
            destination.parent.mkdir(parents=True, exist_ok=True)
            if destination.exists():
                keep = _previous(source)
                _remove(keep)
                if destination.is_dir():  # a folder (react/) is moved aside: a moment without it
                    oscompat.replace(destination, keep)
                else:
                    try:
                        os.link(destination, keep)
                    except OSError:
                        shutil.copy2(destination, keep)
                kept[destination] = keep
            oscompat.replace(source, destination)
            done.append((source, destination))
            current = None
    except BaseException as error:
        if current is not None and current not in done and not current[0].exists():
            done.append(current)  # stopped after the move but before it was noted: it happened
        stranded: list[tuple[Path, Path | None]] = []  # files that couldn't be put back, and their old copies
        for source, destination in reversed(done):
            keep = kept.get(destination)
            try:
                oscompat.replace(destination, source)  # the new file back where it was made
                if keep is not None:
                    oscompat.replace(keep, destination)  # and the old one back in place
                kept.pop(destination, None)
            except OSError:
                stranded.append((destination, kept.pop(destination, None)))  # its copy stays, for whoever recovers it
        for destination, keep in kept.items():  # copies of files that were never replaced
            if keep.is_dir() and not destination.exists():
                oscompat.replace(keep, destination)  # a folder moved aside before its move failed
            else:
                _remove(keep)
        if stranded:
            what = f"{error.strerror or error}: {getattr(error, 'filename', '')}" if isinstance(error, OSError) else "stopped"
            listed = "; ".join(f"{d.as_posix()} (its old file is kept at {k.as_posix()})" if k else d.as_posix()
                               for d, k in stranded)
            raise ProjectError(
                f"The new build couldn't be put in place ({what}), and these files couldn't be put back: {listed}. "
                "Copy each kept file back by hand; the next build leaves them alone until you do."
            ) from None
        if isinstance(error, oscompat.FileInUseError):  # Windows: D19.4's sentence names the file and the fix
            raise ProjectError(f"{error} Everything was put back as it was.") from None
        if isinstance(error, OSError):
            raise ProjectError(
                f"The new build couldn't be put in place ({error.strerror or error}: {getattr(error, 'filename', '')}). "
                "Everything was put back as it was."
            ) from None
        raise
    for keep in kept.values():
        _remove(keep)


def _remove(path: Path) -> None:
    """Deletes a file or a folder, if there is one."""
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def ensure_raw_store(path: Path | None) -> None:
    """dbt attaches data/raw.duckdb read-only, and attaching a missing file fails,
    so an empty one is made when there is none."""
    if path is None or path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    duckdb.connect(str(path)).close()


def begin_build(project: Project, target: Target, *, today: date, timezone: str, partial: bool = False,
                atomic: bool | None = None) -> BuildContext:
    """The context one build (or one command that runs dbt) writes through. `atomic`
    (Snowflake): None for the target's setting; False for commands that run dbt in
    place rather than build, such as ml test and ml dbt (D29), which mustn't copy
    and swap the schemas."""
    if target.type == "duckdb":
        return DuckDbBuild(project, target, today=today, timezone=timezone, partial=partial)
    if target.type == "snowflake":
        require_snowflake(build=True)
        return SnowflakeBuild(project, target, today=today, timezone=timezone, partial=partial, atomic=atomic)
    raise ProjectError(f"Building {target.type} targets isn't built yet in this branch.")


# ---- Snowflake (track P4; contract 2.1 and 2.9) -------------------------------------------
#
# Only this module imports the connector (rule 5), and only inside these functions,
# when a Snowflake target is used (rule 12). Nothing here was run against Snowflake:
# the tests use fake connections, with every real one blocked.

# 2.2's sentence, so ml build, ml ingest and serving say the same.
SNOWFLAKE_EXTRA = "Snowflake targets need the snowflake extra. Re-run the installer with ML_EXTRAS=snowflake."
# Names ml writes into SQL. Databases and schemas: a Snowflake name that needs no quotes
# (2.1); tables and columns: letters, digits and _. Every one is upper-cased, as Snowflake
# stores unquoted names, so dbt's source() and MetricFlow, which read them unquoted, find them.
_SCHEMA_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,254}\Z")
_COLUMN_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,254}\Z")
# A word in SQL (letters in any script, digits, _ and $); the scanner below finds the words
# outside strings, quoted names and comments.
_WORD = re.compile(r"[^\W\d][\w$]*")
# Snowflake's codes: a statement STATEMENT_TIMEOUT_IN_SECONDS stopped, and one that was cancelled.
_TIMEOUT_ERRNO = 630
_CANCELLED_ERRNO = 604
# No usable warehouse (none set, or suspended without auto-resume): not the SQL's fault.
_WAREHOUSE_ERRNOS = frozenset({606})
# The role may not do this (SELECT on a table, CREATE TABLE): grants, not the SQL.
_PRIVILEGE_ERRNOS = frozenset({3001})
# A session that is gone (sign-in lost, closed, expired, removed): it is closed, and a
# serving query runs once more on a fresh one.
_SESSION_ERRNOS = frozenset({250001, 250002, 250003, 390111, 390112, 390114})
# Words Snowflake reserves: a table or column ml writes can't be named one (they go into
# DDL unquoted, upper case).
_RESERVED = frozenset("""
    ACCOUNT ALL ALTER AND ANY AS BETWEEN BY CASE CAST CHECK COLUMN CONNECT CONNECTION CONSTRAINT CREATE CROSS
    CURRENT CURRENT_DATE CURRENT_TIME CURRENT_TIMESTAMP CURRENT_USER DATABASE DELETE DISTINCT DROP ELSE EXISTS
    FALSE FOLLOWING FOR FROM FULL GRANT GROUP GSCLUSTER HAVING ILIKE IN INCREMENT INNER INSERT INTERSECT INTO IS
    ISSUE JOIN LATERAL LEFT LIKE LOCALTIME LOCALTIMESTAMP MINUS NATURAL NOT NULL OF ON OR ORDER ORGANIZATION
    QUALIFY REGEXP REVOKE RIGHT RLIKE ROW ROWS SAMPLE SCHEMA SELECT SET SOME START TABLE TABLESAMPLE THEN TO
    TRIGGER TRUE TRY_CAST UNION UNIQUE UPDATE USING VALUES VIEW WHEN WHENEVER WHERE WITH
""".split())
STAGING_SUFFIX = "__ML_NEW"
# Values bound per INSERT batch: under the connector's CLIENT_STAGE_ARRAY_BINDING_THRESHOLD
# (65,280), above which it would send them through a stage, which is what the INSERT path
# is there to avoid.
_INSERT_VALUES = 60_000


class SnowflakeQueryError(DatabaseError):
    """A query Snowflake refused. A DatabaseError, so what servers and builds catch
    for DuckDB's refusals (a missing table, a bad cast) catches Snowflake's too."""


def require_snowflake(build: bool = False) -> None:
    """The snowflake extra is installed: the connector, and for builds dbt's adapter."""
    import importlib.util

    for module in ("snowflake.connector", *(("dbt.adapters.snowflake",) if build else ())):
        try:
            found = importlib.util.find_spec(module)
        except (ImportError, ValueError):
            found = None
        if found is None:
            raise ProjectError(SNOWFLAKE_EXTRA)


def _connector_major() -> int:
    import snowflake.connector

    try:
        return int(str(snowflake.connector.__version__).split(".")[0])
    except (AttributeError, ValueError):
        return 5


def _default_connect(**kwargs):
    try:
        import snowflake.connector
    except ImportError:
        raise ProjectError(SNOWFLAKE_EXTRA) from None
    return snowflake.connector.connect(**kwargs)


def _connector_errors():
    """The connector's error classes, or None without the extra."""
    try:
        from snowflake.connector import errors
    except ImportError:
        return None
    return errors


def _message(error: BaseException | None) -> str:
    """A connector error on one line, without its code prefix, then the code."""
    if error is None:
        return ""
    text = " ".join(line.strip() for line in str(error).splitlines() if line.strip())
    text = re.sub(r"^\d{6}(?: \(\w+\))?: ", "", text).rstrip(".")
    errno = getattr(error, "errno", None)
    code = f" (Snowflake error {errno:06d})" if isinstance(errno, int) and not isinstance(errno, bool) and errno > 0 else ""
    return (text or type(error).__name__)[:1000] + code


def _errno(error: BaseException) -> object:
    return getattr(error, "errno", None)


def _is_timeout(error: BaseException) -> bool:
    return _errno(error) == _TIMEOUT_ERRNO


def _is_cancelled(error: BaseException) -> bool:
    return not _is_timeout(error) and (_errno(error) == _CANCELLED_ERRNO or getattr(error, "sqlstate", None) == "57014")


def _session_gone(error: BaseException) -> bool:
    """The network or the session failed, not the SQL. A timeout or a cancellation
    isn't, whichever class the connector raises it as: running it again would repeat
    what Snowflake (or someone) stopped."""
    if _is_timeout(error) or _is_cancelled(error):
        return False
    errors = _connector_errors()
    if errors is not None:
        reauthenticate = getattr(errors, "ReauthenticationRequest", None)  # "the session cannot be renewed"
        if reauthenticate is not None and isinstance(error, reauthenticate):
            return True
        if isinstance(error, (errors.OperationalError, errors.InterfaceError)):
            return True
    return _errno(error) in _SESSION_ERRNOS or str(getattr(error, "sqlstate", None) or "").startswith("08")


def _alive(connection) -> bool:
    try:
        return not connection.is_closed()
    except Exception:
        return False


def _broken(connection, error: BaseException) -> bool:
    """Whether a connection is closed rather than reused after this error."""
    if isinstance(error, GeneratorExit):
        return not _alive(connection)  # a download its reader stopped: the session is fine
    if not isinstance(error, Exception) or not _alive(connection):
        return True  # Ctrl+C and the like leave the session in an unknown state
    return _session_gone(error)


def _close_quietly(thing) -> None:
    try:
        thing.close()
    except Exception:
        pass


def _skip_blank(sql: str, i: int, parentheses: bool = False) -> int:
    """The index after blanks and comments (--, // and /* */) from i, and opening
    parentheses too when asked. A loop, not a regular expression: nothing here can
    backtrack, whatever the text."""
    n = len(sql)
    while i < n:
        c = sql[i]
        if c.isspace() or (parentheses and c == "("):
            i += 1
        elif sql.startswith(("--", "//"), i):
            end = sql.find("\n", i)
            i = n if end < 0 else end + 1
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            i = n if end < 0 else end + 2
        else:
            break
    return i


def _scan(sql: str) -> tuple[bool, bool]:
    """One pass over the SQL, outside strings, quoted names and comments: whether it
    defines an anonymous procedure (WITH p AS PROCEDURE (…) … CALL p(), which starts
    with WITH but isn't a SELECT), and whether anything but blanks, comments and
    semicolons follows a semicolon (a second statement). Strings are Snowflake's: ''
    and a backslash both escape, and $$ … $$."""
    i, n = 0, len(sql)
    previous = ""
    while i < n:
        c = sql[i]
        if c == "'":
            i += 1
            while i < n and sql[i] != "'" or (i + 1 < n and sql[i:i + 2] == "''"):
                i += 2 if sql[i] in "\\'" else 1
            i += 1
        elif c == '"':
            end = sql.find('"', i + 1)
            i = n if end < 0 else end + 1
        elif sql.startswith("$$", i):
            end = sql.find("$$", i + 2)
            i = n if end < 0 else end + 2
        elif sql.startswith(("--", "//", "/*"), i):
            i = _skip_blank(sql, i)
        elif c == ";":
            j = i + 1
            while True:
                j = _skip_blank(sql, j)
                if j < n and sql[j] == ";":
                    j += 1
                    continue
                break
            return False, j < n
        elif c.isalpha() or c == "_":
            word = _WORD.match(sql, i)
            i = word.end()
            text = word.group().lower()
            if previous == "as" and text == "procedure":
                after = _skip_blank(sql, i)
                if after < n and sql[after] == "(":
                    return True, False
            previous = text
        else:
            if not c.isspace():
                previous = ""
            i += 1
    return False, False


def _one_select(sql: str) -> None:
    """Serving runs one SELECT (or WITH … SELECT) per call. Snowflake enforces the rest:
    MULTI_STATEMENT_COUNT=1 refuses a second statement, and the reader's role refuses
    writes (2.9)."""
    text = str(sql)
    first = _WORD.match(text, _skip_blank(text, 0, parentheses=True))
    procedure, second = _scan(text)
    if first is None or first.group().lower() not in ("select", "with") or second or procedure:
        raise ProjectError("Only one SELECT statement can run here.")


def normalize(frame: pd.DataFrame, metrics: Sequence[str] = ()) -> pd.DataFrame:
    """A Snowflake result shaped like DuckDB's: Snowflake returns unquoted names in
    upper case, small integers as int8 to int64, big NUMBERs as Decimal objects and
    NUMBER(p, s>0) as float64, so columns are lower-cased and metrics made float64."""
    frame = frame.rename(columns=lambda column: str(column).lower())
    for name in metrics:
        if name in frame.columns:
            frame[name] = frame[name].astype("float64")
    return frame


def _fetch_frame(cursor, rows: int | None) -> pd.DataFrame:
    if rows is None:
        return cursor.fetch_pandas_all(date_as_object=False)
    frames, count = [], 0
    for batch in cursor.fetch_pandas_batches(date_as_object=False):
        frames.append(batch)
        count += len(batch)
        if count >= rows:
            break
    if not frames:
        return pd.DataFrame(columns=[str(d[0]) for d in (cursor.description or [])])
    frame = frames[0] if len(frames) == 1 else pd.concat(frames, ignore_index=True)
    return frame.iloc[:rows].reset_index(drop=True)


def _rechunk(batches: Iterator[pd.DataFrame], size: int) -> Iterator[pd.DataFrame]:
    """Frames of exactly `size` rows (the last may be smaller), whatever the batches."""
    pending: list[pd.DataFrame] = []
    count = 0
    for batch in batches:
        if not len(batch):
            continue
        pending.append(batch)
        count += len(batch)
        while count >= size:
            frame = pd.concat(pending, ignore_index=True) if len(pending) > 1 else pending[0]
            yield frame.iloc[:size].reset_index(drop=True)
            rest = frame.iloc[size:]
            pending, count = ([rest] if len(rest) else []), len(rest)
    if pending:
        yield (pd.concat(pending, ignore_index=True) if len(pending) > 1 else pending[0]).reset_index(drop=True)


class SnowflakeWarehouse(Warehouse):
    """A Snowflake database and schema, read through a small pool of connections.

    - At most `settings.pool` connections (default 4, the cloud's per-tenant query
      limit), each signed in on first need and running one query at a time: a page's
      20 or so queries take turns on them instead of signing in for each (2.9).
      A download (`stream`) signs in a session of its own, so a reader that pauses
      never holds one of these.
    - Every session has QUERY_TAG, the settings' STATEMENT_TIMEOUT_IN_SECONDS, one
      statement per execute, weeks from Monday, the project's TIMEZONE and ? marks
      bound by the server (snowflake.session_parameters).
    - Results look like DuckDB's (`normalize`); a result whose download dropped is
      loaded again once, without running the query again.
    - Serving (read_only) runs one SELECT per call. `locked` (bundles, the cloud)
      means the same here: on Snowflake the reader's role is the lock (2.9). A
      serving query whose session expired or dropped runs once more on a new one.
    - Snowflake stops a statement after the settings' statement_timeout; a call's
      `limits` can shorten it for that query, never lengthen it. The ServingLimits a
      warehouse is made with are kept for callers, but their DuckDB timeout and
      memory limits don't apply here: the cloud passes its query timeout as
      statement_timeout.
    - Errors: a timeout says so; a cancelled query, a lost session or a missing
      warehouse is a ProjectError; anything else Snowflake refused is a
      SnowflakeQueryError, which is a DatabaseError like DuckDB's.
    - The data changes with a build: `stamp_path` names a file each build replaces
      (the target's build.json, or a bundle's bundle.json), so caches can tell.
    - `variables` is where the settings came from ("SNOWFLAKE_READER_", "SNOWFLAKE_",
      or None when the caller made them), so a message names the variable to fix.
    """

    dialect = "snowflake"

    def __init__(
        self,
        settings: SnowflakeSettings,
        *,
        timezone: str | None = None,
        limits: ServingLimits | None = None,
        locked: bool = False,
        read_only: bool = True,
        connect=None,
        stamp_path: Path | None = None,
        variables: str | None = "SNOWFLAKE_",
    ):
        if locked and not read_only:
            raise ValueError("A locked warehouse is read-only.")
        if settings is None:
            raise ProjectError("Serving a Snowflake build needs the reader's credentials.")
        self.settings = settings
        self.timezone = timezone
        self.limits = limits
        self.locked = locked
        self.read_only = read_only
        self.stamp_path = Path(stamp_path) if stamp_path is not None else None
        self.variables = variables
        self.size = max(1, int(settings.pool or 1))
        self.signed_in = 0  # sign-ins so far
        self._connect = connect
        self._kwargs: dict | None = None
        self._cond = threading.Condition(threading.Lock())
        self._idle: list = []
        self._open = 0  # connections signed in, idle or busy (not counting downloads')
        self._downloads = threading.BoundedSemaphore(self.size)  # downloads at once, each on its own session
        self._generation = 0  # close() moves it on: connections from before are closed when they come back

    # ---- signing in, and the pool -----------------------------------------------------

    def _sign_in(self):
        from . import snowflake

        if self._kwargs is None:
            major = 5 if self._connect is not None else _connector_major()
            self._kwargs = snowflake.connect_kwargs(self.settings, timezone=self.timezone, connector_major=major,
                                                    variables=self.variables)
        snowflake.warn_password(self.settings)
        try:
            connection = (self._connect or _default_connect)(**self._kwargs)
        except ProjectError:
            raise
        except Exception as error:
            check = f"Check the {self.variables}* variables" if self.variables else "Check the reader's credentials"
            raise ProjectError(f"Snowflake refused the sign-in as {snowflake.who(self.settings)} to "
                               f"{self.settings.account}: {_message(error)}. {check} (docs/snowflake.md).") from None
        with self._cond:
            self.signed_in += 1
        return connection

    def _acquire(self) -> tuple[object, int]:
        with self._cond:
            while True:
                while self._idle:
                    connection = self._idle.pop()
                    if _alive(connection):
                        return connection, self._generation
                    self._open -= 1
                if self._open < self.size:
                    self._open += 1
                    generation = self._generation
                    break
                self._cond.wait()
        try:
            connection = self._sign_in()
        except BaseException:
            with self._cond:
                self._open -= 1
                self._cond.notify()
            raise
        return connection, generation

    def _release(self, connection, generation: int, broken: bool) -> None:
        with self._cond:
            keep = not broken and generation == self._generation and _alive(connection)
            if keep:
                self._idle.append(connection)
            else:
                self._open -= 1
            self._cond.notify()
        if not keep:
            _close_quietly(connection)

    def _forget_idle(self) -> None:
        """A session expired or dropped: the idle ones, signed in as long ago, likely did too."""
        with self._cond:
            idle, self._idle = self._idle, []
            self._open -= len(idle)
            self._cond.notify_all()
        for connection in idle:
            _close_quietly(connection)

    @contextmanager
    def _connection(self) -> Iterator[object]:
        connection, generation = self._acquire()
        broken = False
        try:
            yield connection
        except BaseException as error:
            broken = _broken(connection, error)
            raise
        finally:
            self._release(connection, generation, broken)

    # ---- running ----------------------------------------------------------------------

    def _timeout(self, limits: ServingLimits | None) -> float | None:
        """A call's own timeout: never longer than the settings' statement_timeout."""
        if limits is None or not limits.timeout_seconds:
            return None
        return float(min(limits.timeout_seconds, self.settings.statement_timeout))

    def _execute(self, cursor, sql: str, params: Sequence[object], timeout: float | None) -> None:
        options = {"timeout": timeout} if timeout else {}
        if params:
            cursor.execute(sql, list(params), **options)
        else:
            cursor.execute(sql, **options)  # no parameters: a ? inside a string stays text

    def _fetch(self, cursor, rows: int | None) -> pd.DataFrame:
        from .snowflake import CHUNK_ERROR

        try:
            return _fetch_frame(cursor, rows)
        except Exception as error:
            sfqid = getattr(cursor, "sfqid", None)
            if not sfqid or CHUNK_ERROR not in str(error):
                raise
            # The query ran; only downloading its result failed (connector 5.x doesn't
            # retry that). query_result() loads the stored result again. Once.
            again = cursor.query_result(sfqid)
            return _fetch_frame(again if hasattr(again, "fetch_pandas_all") else cursor, rows)

    def _batches(self, cursor) -> Iterator[pd.DataFrame]:
        """The result's batches. A dropped download is loaded again once, and the rows
        already read are skipped."""
        from .snowflake import CHUNK_ERROR

        pulled, retried = 0, False
        batches = iter(cursor.fetch_pandas_batches(date_as_object=False))
        while True:
            try:
                batch = next(batches)
            except StopIteration:
                return
            except Exception as error:
                sfqid = getattr(cursor, "sfqid", None)
                if retried or not sfqid or CHUNK_ERROR not in str(error):
                    raise
                retried = True
                again = cursor.query_result(sfqid)
                batches = iter((again if hasattr(again, "fetch_pandas_batches") else cursor)
                               .fetch_pandas_batches(date_as_object=False))
                skip = pulled
                while skip:
                    try:
                        batch = next(batches)
                    except StopIteration:
                        return
                    if len(batch) <= skip:
                        skip -= len(batch)
                        continue
                    batch, skip = batch.iloc[skip:].reset_index(drop=True), 0
                    pulled += len(batch)
                    yield batch
                continue
            pulled += len(batch)
            yield batch

    def _raise(self, error: Exception, timeout: float | None):
        """Raises what a caller should see for a connector error."""
        from .snowflake import who

        if _is_timeout(error):
            raise timeout_error(timeout or self.settings.statement_timeout) from None
        if _is_cancelled(error):
            raise ProjectError(f"Snowflake cancelled this query: {_message(error)}.") from None
        if _session_gone(error):
            raise ProjectError(f"The connection to Snowflake as {who(self.settings)} was lost: {_message(error)}. "
                               "Try again; if it keeps happening, check the network (docs/snowflake.md).") from None
        if _errno(error) in _WAREHOUSE_ERRNOS:
            raise ProjectError(f"Snowflake has no warehouse to run this query: {_message(error)}. Check that "
                               f"{self.settings.warehouse} exists, can resume, and that the role may use it.") from None
        if _errno(error) in _PRIVILEGE_ERRNOS:
            raise ProjectError(f"Snowflake didn't let {who(self.settings)} (role {self.settings.role or 'default'}) "
                               f"do this: {_message(error)}. docs/snowflake.md has the grants each role needs.") from None
        errors = _connector_errors()
        if errors is not None and isinstance(error, errors.Error):
            raise SnowflakeQueryError(_message(error)) from None
        raise error

    def query(
        self,
        sql: str,
        params: Sequence[object] = (),
        limits: ServingLimits | None = None,
        *,
        metrics: Sequence[str] = (),
    ) -> pd.DataFrame:
        """Runs one statement with ? marks bound by Snowflake. `limits`, when given,
        shortens this query's timeout and returns at most limits.max_rows rows."""
        if self.read_only:
            _one_select(sql)
        timeout = self._timeout(limits)
        rows = limits.max_rows if limits is not None and limits.max_rows else None
        for attempt in (1, 2):
            try:
                with self._connection() as connection:
                    cursor = connection.cursor()
                    try:
                        self._execute(cursor, sql, params, timeout)
                        frame = self._fetch(cursor, rows)
                    finally:
                        _close_quietly(cursor)
                return normalize(frame, metrics)
            except ProjectError:
                raise
            except Exception as error:
                if attempt == 1 and self.read_only and _session_gone(error):
                    self._forget_idle()  # a SELECT runs again safely, on a new session
                    continue
                self._raise(error, timeout)
        raise AssertionError("unreachable")  # pragma: no cover

    def run(self, sql: str, metrics: Sequence[str] = ()) -> pd.DataFrame:
        return self.query(sql, (), None, metrics=metrics)

    def sql(self, text: str, params: Sequence[object] = ()) -> pd.DataFrame:
        return self.query(text, params)

    def stream(
        self,
        sql: str,
        params: Sequence[object] = (),
        batch_rows: int = 10_000,
        limits: ServingLimits | None = None,
    ) -> Iterator[pd.DataFrame]:
        """Frames of at most batch_rows rows (downloads), on a session of the
        download's own, closed at the end. It stops after limits.max_rows rows, or
        when the statement times out; then the last frame's attrs["truncated"] says
        "rows" or "time"."""
        if self.read_only:
            _one_select(sql)
        size = max(int(batch_rows), 1)
        cap = limits.max_rows if limits is not None and limits.max_rows else None
        timeout = self._timeout(limits)
        sent, columns = 0, []
        self._downloads.acquire()
        try:
            connection = self._sign_in()
        except BaseException:
            self._downloads.release()
            raise
        try:
            try:
                cursor = connection.cursor()
                try:
                    self._execute(cursor, sql, params, timeout)
                    columns = [str(d[0]).lower() for d in (cursor.description or [])]
                    chunks = _rechunk(self._batches(cursor), size)
                    frame = next(chunks, None)
                    while frame is not None:
                        following = next(chunks, None)
                        frame = normalize(frame)
                        if cap is not None and sent + len(frame) >= cap:
                            beyond = sent + len(frame) > cap or following is not None
                            frame = frame.iloc[: cap - sent].reset_index(drop=True)
                            if beyond:
                                frame.attrs["truncated"] = "rows"
                            sent += len(frame)
                            yield frame
                            return
                        sent += len(frame)
                        yield frame
                        frame = following
                finally:
                    _close_quietly(cursor)
            except ProjectError:
                raise
            except Exception as error:
                if not _is_timeout(error):
                    self._raise(error, timeout)
                empty = pd.DataFrame(columns=columns)
                empty.attrs["truncated"] = "time"
                yield empty
                return
            if sent == 0:
                yield pd.DataFrame(columns=columns)
        finally:
            _close_quietly(connection)
            self._downloads.release()

    def stamp(self) -> object:
        return _file_stamp(self.stamp_path) if self.stamp_path is not None else None

    def cache_key(self) -> str:
        s = self.settings
        return f"snowflake:{s.account}:{s.database}.{s.schema}:{s.user}:{s.role}:{self.stamp()}"

    # ---- writing (builds) -------------------------------------------------------------

    def write_table(self, schema: str, name: str, frame: pd.DataFrame) -> None:
        """Replaces <database>.<schema>.<name> with a DataFrame (2.9): write_pandas into
        <NAME>__ML_NEW, then one `create or replace … copy grants as select *`, which
        readers see all at once, then the staging table goes. Where stages or PUT are
        blocked, the same staging table is filled with INSERTs instead."""
        if self.read_only:
            raise ProjectError("This warehouse is open read-only.")
        database = self.settings.database
        where = f"{database}.{schema}.{name}".upper()
        staged: BaseException | None = None
        try:
            with self._connection() as connection:
                try:
                    store_with_write_pandas(connection, database, schema, name, frame)
                    return
                except _StagingFailed as failed:
                    staged = failed.error
                store_with_insert(connection, database, schema, name, frame)
        except ProjectError:
            raise
        except Exception as error:
            if _session_gone(error) or _is_timeout(error) or _is_cancelled(error):
                self._raise(error, None)  # the connection, a timeout or a cancel: not the grants
            first = f" Loading it through a stage failed first: {_message(staged)}." if staged is not None else ""
            raise ProjectError(
                f"Snowflake refused to write {where}: {_message(error)}.{first} The builder's role needs CREATE TABLE "
                f"on {f'{database}.{schema}'.upper()} (and CREATE STAGE and CREATE FILE FORMAT there for the faster "
                f"path), or CREATE SCHEMA on {str(database).upper()}; docs/snowflake.md has the grants."
            ) from None

    def statements(self) -> _Statements:
        """snowswap's connection (D23.4): runs DDL and SHOW statements one at a time on
        this pool's sessions and returns their rows as dicts. A session lost while a
        statement ran raises snowswap.Uncertain, so the swap checks what happened
        before it runs one again."""
        if self.read_only:
            raise ProjectError("This warehouse is open read-only.")
        return _Statements(self)

    def close(self) -> None:
        with self._cond:
            idle, self._idle = self._idle, []
            self._open -= len(idle)
            self._generation += 1  # connections in use close when they come back
            self._cond.notify_all()
        for connection in idle:
            _close_quietly(connection)

    def __del__(self) -> None:  # a forgotten warehouse still signs its sessions out
        try:
            for connection in self._idle:
                _close_quietly(connection)
        except Exception:
            pass


class _Statements:
    """One statement per call on a SnowflakeWarehouse's pool (snowswap's `conn`)."""

    def __init__(self, warehouse: SnowflakeWarehouse):
        self.warehouse = warehouse
        self.log: list[str] = []  # every statement, in order

    def execute(self, sql: str) -> list[dict]:
        from .snowswap import Uncertain

        self.log.append(sql)
        warehouse = self.warehouse
        try:
            with warehouse._connection() as connection:
                cursor = connection.cursor()
                try:
                    cursor.execute(sql)
                    names = [str(column[0]).lower() for column in (getattr(cursor, "description", None) or [])]
                    rows = cursor.fetchall() if names else []
                finally:
                    _close_quietly(cursor)
            return [dict(zip(names, row)) for row in rows]
        except ProjectError:
            raise
        except Exception as error:
            if _session_gone(error):
                warehouse._forget_idle()  # the idle sessions likely went with it
                raise Uncertain(_message(error)) from None
            if _is_timeout(error) or _is_cancelled(error) or _errno(error) in _WAREHOUSE_ERRNOS:
                warehouse._raise(error, None)  # a timeout, a cancel, no warehouse: said as such
            errors = _connector_errors()
            if errors is not None and isinstance(error, errors.Error):
                # A refusal, a missing privilege (3001) included: snowswap tells it from a lost session
                # (a SHOW it may skip, a statement whose failure it says plainly).
                raise SnowflakeQueryError(_message(error)) from None
            raise


class _StagingFailed(Exception):
    """write_pandas itself failed: the stage, PUT or COPY. The INSERT path may still work."""

    def __init__(self, error: BaseException):
        super().__init__(str(error))
        self.error = error


def _upper_name(name: object, what: str, pattern: re.Pattern) -> str:
    if not isinstance(name, str) or not pattern.match(name):
        rule = "letters, digits, _ and $" if pattern is _SCHEMA_NAME else "letters, digits and _"
        raise ProjectError(f"{str(name)[:80]!r} can't be a {what} name on Snowflake. Use {rule}, starting with a letter or _.")
    upper = name.upper()
    if upper in _RESERVED:
        raise ProjectError(f"{name} can't be a {what} name on Snowflake, which reserves the word. Rename it.")
    return upper


def _table_name(table: object) -> str:
    name = _upper_name(table, "table", _COLUMN_NAME)
    if name.endswith(STAGING_SUFFIX):
        raise ProjectError(f"{table} can't be a table name on Snowflake: ml uses names ending in "
                           f"{STAGING_SUFFIX.lower()} while it writes a table. Rename it.")
    return name


def _columns(frame: pd.DataFrame) -> list[str]:
    names = [_upper_name(str(column), "column", _COLUMN_NAME) for column in frame.columns]
    if not names:
        raise ProjectError("A table needs at least one column.")
    twice = sorted({name for name in names if names.count(name) > 1})
    if twice:
        raise ProjectError(f"Two columns would both be {twice[0]} on Snowflake, which stores names in upper case. Rename one.")
    return names


def _sql_type(series: pd.Series) -> str:
    if pd.api.types.is_bool_dtype(series):
        return "BOOLEAN"
    if pd.api.types.is_integer_dtype(series):
        return "NUMBER(38, 0)"
    if pd.api.types.is_float_dtype(series):
        return "FLOAT"
    if pd.api.types.is_datetime64_any_dtype(series):
        return "TIMESTAMP_TZ" if getattr(series.dtype, "tz", None) is not None else "TIMESTAMP_NTZ"
    sample = series.dropna()
    if len(sample) and all(isinstance(v, date) and not isinstance(v, datetime) for v in sample):
        return "DATE"
    return "VARCHAR"


def _python(value: object) -> object:
    """A value the connector binds: None for every kind of missing (None, NaN, NaT and
    pandas' NA), plain Python for numpy scalars and timestamps."""
    if value is None or value is pd.NA or value is pd.NaT:
        return None
    if isinstance(value, pd.Timestamp):
        return value.to_pydatetime()
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):  # numpy scalars
        value = value.item()
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def store_with_insert(connection, database: str, schema: str, table: str, frame: pd.DataFrame) -> int:
    """The INSERT path (2.9's fallback): the same staging table and replace, filled
    with bound INSERTs. It needs only CREATE TABLE and no PUT, so it works where uploads
    to a stage are blocked; fine for prediction-sized tables."""
    where = f"{_upper_name(database, 'database', _SCHEMA_NAME)}.{_upper_name(schema, 'schema', _SCHEMA_NAME)}"
    name = _table_name(table)
    staging, target = f"{where}.{name}{STAGING_SUFFIX}", f"{where}.{name}"
    columns = _columns(frame)
    types = [_sql_type(frame.iloc[:, i]) for i in range(len(columns))]
    rows = [tuple(_python(v) for v in row) for row in frame.itertuples(index=False, name=None)]
    cursor = connection.cursor()
    try:
        cursor.execute(f"create schema if not exists {where}")
        cursor.execute(f"create or replace transient table {staging} ("
                       + ", ".join(f"{c} {t}" for c, t in zip(columns, types)) + ")")
        if rows:
            insert = f"insert into {staging} ({', '.join(columns)}) values ({', '.join('?' for _ in columns)})"
            step = max(1, _INSERT_VALUES // len(columns))
            for start in range(0, len(rows), step):
                cursor.executemany(insert, rows[start:start + step])
        cursor.execute(f"create or replace table {target} copy grants as select * from {staging}")
        cursor.execute(f"drop table if exists {staging}")
    finally:
        _close_quietly(cursor)
    return len(rows)


def store_with_write_pandas(connection, database: str, schema: str, table: str, frame: pd.DataFrame) -> int:
    """The bulk path: write_pandas into a staging table (a temporary stage, PUT of
    Parquet, COPY INTO), then the real table replaced from it in one CREATE OR REPLACE,
    which readers see all at once. write_pandas's own overwrite=True would DROP the
    table, then RENAME the new one in, leaving a moment with no table. Unquoted
    upper-case names, so dbt's source() and MetricFlow find the table and columns."""
    from snowflake.connector.pandas_tools import write_pandas

    database_sql = _upper_name(database, "database", _SCHEMA_NAME)
    schema_sql = _upper_name(schema, "schema", _SCHEMA_NAME)
    name = _table_name(table)
    staging = f"{name}{STAGING_SUFFIX}"
    data = frame.copy()
    data.columns = _columns(frame)
    cursor = connection.cursor()
    try:
        cursor.execute(f"create schema if not exists {database_sql}.{schema_sql}")
        try:
            result = write_pandas(
                connection,
                data,
                table_name=staging,
                database=database_sql,
                schema=schema_sql,
                auto_create_table=True,
                overwrite=True,
                quote_identifiers=False,  # unquoted, so Snowflake stores upper-case names
                use_logical_type=True,
                table_type="transient",  # rebuilt every build: no fail-safe storage needed
            )
        except Exception as error:
            raise _StagingFailed(error) from error
        if not getattr(result, "success", True):
            raise _StagingFailed(RuntimeError(f"write_pandas didn't load every chunk: {getattr(result, 'copy_results', '')}"))
        target, source = f"{database_sql}.{schema_sql}.{name}", f"{database_sql}.{schema_sql}.{staging}"
        cursor.execute(f"create or replace table {target} copy grants as select * from {source}")
        cursor.execute(f"drop table if exists {source}")
    finally:
        _close_quietly(cursor)
    return int(getattr(result, "nrows", len(frame)))


class SnowflakeBuild(BuildContext):
    """Builds a Snowflake target (contract 2.9; all or nothing by Part 11's D23).

    All or nothing (`atomic`, the default): before the first dbt command that reads
    or writes data, the build checks the warehouse (snowswap.preflight) and copies
    each schema it writes (<S>__ML_B<ID>, <S>__ML_B<ID>_PREDICTIONS, ...: zero-copy
    clones, or empty ones on a first build); dbt (SNOWFLAKE_SCHEMA), the
    predictions (write_table) and the check step's sessions then use the copies.
    finish() swaps them in, the main schema last, then moves the built metrics
    (naming the final schemas: final_manifest), lineage.json, dbt's manifest,
    catalog.json, the compiled dashboards and build.json into data/targets/<name>/.
    A failure before the swap drops the copies (changes(), which build.py calls
    after a failure): nothing changed.

    In place (`atomic: false`, 2.9): dbt builds each model in the target's schema
    and each prediction replaces its table in <SCHEMA>_PREDICTIONS, so a failed
    build can leave some new tables next to old ones, and says so (changes()).

    Either way a partial build (--select, --exclude) needs no earlier build on this
    machine (2.3; a cloud run starts from a fresh checkout): the copies, like the
    schemas built in place, hold the current tables. It signs in as the builder
    (SNOWFLAKE_*, never the reader), checked before anything runs, so a missing
    variable is one message up front. Commands that run dbt in place outside a
    build (ml test, ml dbt; D29) pass atomic=False."""

    def __init__(self, project: Project, target: Target, *, today: date, timezone: str, partial: bool = False,
                 settings: SnowflakeSettings | None = None, connect=None, atomic: bool | None = None, say=None):
        super().__init__(project, target, today=today, timezone=timezone, partial=partial)
        from . import snowswap
        from .targets import builder_settings, schema_names

        self.settings = settings if settings is not None else builder_settings(target)
        self.atomic = bool(self.settings.atomic if atomic is None else atomic)
        self.say = say or _say
        self.wrote = False  # dbt or a prediction replaced a table in place (dbt.run_dbt and write_table say so)
        self.maybe_wrote = False  # dbt or a write started on a table and stopped: it may have replaced it
        self.names = schema_names(self.settings) if self.atomic else None
        self.build_id = snowswap.new_id()
        self.plan: snowswap.SwapPlan | None = None  # the (final, copy) pairs, once the copies exist
        self.state = "building"  # then preparing, prepared, swapping, swapped; or stopped or interrupted
        self._connect = connect
        self._warehouse: SnowflakeWarehouse | None = None
        self._serving: SnowflakeWarehouse | None = None
        self._ddl: SnowflakeWarehouse | None = None
        self._preparing = False
        self._touched = False  # the copies were being made: a failure has some to drop
        self._ending: str | None = None  # what a stop during the swap left, for build.py's last line
        self._abandoned: str | None = None
        self.folder.mkdir(parents=True, exist_ok=True)
        leftovers = [self.manifest, self.build_info, self.lineage, self.dbt_manifest, self.catalog, self.react]
        for kept in [_previous(path) for path in leftovers]:  # a swap that couldn't undo left the only old copy
            if kept.exists():
                raise ProjectError(
                    f"{kept.as_posix()} is the only copy of a file an earlier build couldn't put back. "
                    "Copy it back by hand (or delete it if the file in the target's folder is right), then build again."
                )
        for leftover in leftovers:
            _remove(leftover)
        if self.atomic:  # dbt's --vars: the override of ref (D23.3 step 3) and the final schema's name
            self.vars = {"ml_atomic": True, "ml_schema": self.names.main}
        else:
            snowswap.remove_ref_macro(project)

    @property
    def build_schema(self) -> str:
        """The schema dbt builds into: the main schema's copy in an atomic build."""
        if self.atomic:
            return self.names.build(self.build_id)
        return str(self.settings.schema)

    def schema_for(self, schema: str) -> str:
        """Where this build writes the tables of `schema` (a final name, such as
        target.predictions_schema or an export's, D30): its copy in an atomic build,
        made now if no earlier step planned it; else `schema` itself."""
        if not self.atomic:
            return schema
        from . import snowswap

        if self.plan is None:
            self._prepare()
        final = str(schema).upper()
        if self.plan.build_of(final) is None:
            problems = snowswap.preflight(self._statements(), self.settings, None, schemas=[final])
            if problems:
                raise ProjectError(snowswap.refusal(self._where(), problems))
            self._touched = True
            self.plan = snowswap.add_schema(self._statements(), self.plan, final, role=self.settings.role)
        return self.plan.build_of(final)

    def changes(self) -> str | None:
        """What a failed build left, in a sentence, or None when its error says it
        (build.py ends with this instead of "Nothing was changed."; it calls this
        only after a failure). An atomic build that failed before its swap drops its
        copies here (D23.3 step 8)."""
        if self.atomic:
            if self.state in ("building", "preparing", "prepared"):
                return self.abandon()
            if self.state in ("interrupted", "done"):  # stopped in the swap, or after it while tidying up
                return self._ending
            if self.state == "swapped":
                return (f"The new build's data is already in {self._where()} (its schemas were swapped in), but its "
                        "metrics weren't put in place, so ml dev serves the last build's metrics on it. Build again.")
            return None  # stopped half-way: the swap's message says what moved and how to undo it
        where = f"{self.settings.database}.{self.settings.schema}".upper()
        if self.wrote:
            return (f"Some tables in {where} were already rebuilt; ml dev still serves the last build's metrics. "
                    "Fix the problem and build again.")
        if self.maybe_wrote:
            return (f"Some tables in {where} may already have been rebuilt; ml dev still serves the last build's "
                    "metrics. Fix the problem and build again.")
        return None

    def abandon(self) -> str:
        """Step 8: drops this build's copies, unless ML_KEEP_FAILED_BUILD is set, and
        says what still serves. Safe to call twice."""
        if self._abandoned is not None:
            return self._abandoned
        from . import snowswap

        served = _served_since(self.target.build_info, self.timezone)
        text = (f"Nothing was changed: {self._where()} still serves the build from {served}." if served
                else f"Nothing was changed in {self._where()}.")
        if self._touched:
            database, main = self.names.database, self.names.main
            try:
                statements = self._statements()
                if _truthy(os.environ.get("ML_KEEP_FAILED_BUILD")):
                    kept = snowswap.list_build(statements, database, main, self.build_id)
                    if kept:
                        text += (f" The failed build is kept in {snowswap.listed(kept)} for a look "
                                 "(ML_KEEP_FAILED_BUILD); a later build drops it after a day.")
                else:
                    snowswap.discard_build(statements, database, main, self.build_id)
            except Exception as error:  # noqa: BLE001 - the copies are this build's; the next one drops them
                text += (f" Its copies ({self.names.build(self.build_id)}…) couldn't be dropped "
                         f"({snowswap.first_line(error)}); a later build drops them after a day.")
            finally:
                self.close()
        self._abandoned = text
        return text

    def before_dbt(self, args: Sequence[str]) -> None:
        """dbt.run_dbt calls this before each dbt command: an atomic build makes its
        copies before the first command that reads or writes data (after hook 2 wrote
        the generated models, and after dbt deps)."""
        from . import snowswap

        if not self.atomic or self.plan is not None or self._preparing:
            return
        command = next((str(a) for a in args if not str(a).startswith("-")), "")
        if command not in snowswap.NO_PREPARE:
            self._prepare()

    def _prepare(self) -> None:
        """Steps 0 to 3 of D23.3: the ref override, dbt parse with the copy's schema,
        the preflight, the plan, the copies."""
        from . import exports, snowswap
        from .dbt import run_dbt

        project, where = self.project, self._where()
        self._preparing = True
        try:
            own = snowswap.own_ref_macros(project)
            if own:
                raise ProjectError(snowswap.refusal(where, [
                    f"{path} defines a ref macro, and all-or-nothing builds need that name for theirs (D23). "
                    f"Rename yours, or {snowswap.OFF}." for path in own]))
            snowswap.write_ref_macro(project)
            run_dbt(self, ["parse"])
            manifest = _read_json_file(project.dbt_target / "manifest.json")
            semantic = _read_json_file(project.dbt_manifest)
            folder = snowswap.pipeline_folder(project)
            # dbt's manifest says which exports named a schema: the semantic one fills in the copy's. A
            # schema that isn't a name, or that ml keeps its own tables in, is refused at its line by the
            # exports step, before the swap (D30.2); it gets no copy.
            also = [self.names.custom(spec.schema) for spec in exports.specs(semantic, manifest)
                    if spec.schema and exports.usable_schema(spec.schema)]
            plan = snowswap.plan(self.settings, self.build_id, manifest, also=also)
            statements = self._statements()
            problems = snowswap.ref_override_problems(manifest, folder)
            problems += snowswap.preflight(statements, self.settings, manifest, schemas=[f for f, _ in plan.schemas],
                                           folder=folder, build_id=self.build_id)
            if problems:
                raise ProjectError(snowswap.refusal(where, problems))
            self.state = "preparing"
            self._touched = True
            snowswap.prepare(statements, plan, self.say, role=self.settings.role)
            self.plan = plan
            self.state = "prepared"
        finally:
            self._preparing = False

    def _where(self) -> str:
        if self.names is not None:
            return f"{self.names.database}.{self.names.main}"
        return f"{self.settings.database}.{self.settings.schema}".upper()

    def _statements(self):
        if self._ddl is None:
            self._ddl = SnowflakeWarehouse(self.settings, timezone=self.timezone, read_only=False, connect=self._connect)
        return self._ddl.statements()

    def _session_settings(self) -> SnowflakeSettings:
        """The settings sessions sign in with: in an atomic build, with the copy as the
        current schema, so SQL that names a table without its schema reads the build."""
        if self.atomic and self.plan is not None:
            return replace(self.settings, schema=self.build_schema)
        return self.settings

    def dbt_env(self, env: dict[str, str]) -> dict[str, str]:
        """dbt's environment for this build (dbt.dbt_env calls it last): the builder's
        settings as SNOWFLAKE_* (SNOWFLAKE_SCHEMA is the copy's in an atomic build), its
        secrets as DBT_ENV_SECRET_*, no other secret."""
        from . import snowflake

        settings = replace(self.settings, schema=self.build_schema) if self.atomic else self.settings
        return snowflake.dbt_env(settings, env)

    def final_manifest(self, manifest: dict) -> dict:
        """The built metrics as served: an atomic build's name the final schemas
        (D23.3 step 7); an in-place build's are served as built."""
        if self.atomic and self.plan is not None:
            from . import snowswap

            return snowswap.rewrite_manifest(manifest, self.plan)
        return manifest

    def warehouse(self) -> SnowflakeWarehouse:
        if self._warehouse is None:
            self._warehouse = SnowflakeWarehouse(self._session_settings(), timezone=self.timezone, read_only=False,
                                                 connect=self._connect)
        return self._warehouse

    def serving_connection(self) -> SnowflakeWarehouse:
        """The check step's connection: one SELECT per call, as serving runs. It is
        the builder's identity, which only a build (customer code already) uses."""
        if self._serving is None:
            self._serving = SnowflakeWarehouse(self._session_settings(), timezone=self.timezone, locked=True,
                                               connect=self._connect)
        return self._serving

    def write_table(self, schema: str, name: str, frame: pd.DataFrame) -> None:
        schema = self.schema_for(schema)  # an atomic build writes into its copy
        self.maybe_wrote = True  # the replace is atomic, but a failure after it (dropping the staging table) is possible
        self.warehouse().write_table(schema, name, frame)
        self.wrote = True

    def close(self) -> None:
        for warehouse in (self._warehouse, self._serving, self._ddl):
            if warehouse is not None:
                warehouse.close()
        self._warehouse = self._serving = self._ddl = None

    def finish(self) -> None:
        """An atomic build swaps its copies in first (D23.3 steps 5 and 6; dbt's manifest
        kept with the build names the final schemas too). Then the built metrics,
        lineage.json, dbt's manifest, catalog.json and the compiled React dashboards
        (when the build made them) and build.json move into the target's folder, as
        DuckDbBuild moves them, each put back if one fails."""
        self.close()
        finished = True
        if self.atomic:
            from . import snowswap

            if self.plan is None:
                raise ProjectError("This build made no copy of its schemas, so there is nothing to swap in. Build again.")
            folder = snowswap.pipeline_folder(self.project)
            problems = snowswap.views_naming_copies(_read_json_file(self.dbt_manifest), self.plan, folder)
            if problems:  # before the swap: nothing moved, the copies go
                raise ProjectError(snowswap.refusal(self._where(), problems, "can't be swapped in"))
            snowswap.rewrite_manifest_file(self.dbt_manifest, self.plan)
            statements = self._statements()
            self.state = "swapping"
            started = time.monotonic()
            try:
                moved = snowswap.swap_in(statements, self.plan, self.say)
            except snowswap.SwapStopped:
                self.state = "stopped"  # its message says what moved and how to undo it; the copies stay
                raise
            except BaseException as error:
                if getattr(error, "swap_nothing_moved", False):
                    self.state = "prepared"  # nothing moved, for certain: the copies go, as after any failure
                else:  # a stop with what moved said through `say`, or one nothing could tell: the copies stay
                    self.state = "interrupted"
                    self._ending = getattr(error, "swap_ending", None) or (
                        f"The swap stopped and what moved couldn't be told, so the build's copies stay. Compare the "
                        f"schemas of {self._where()} (show schemas), then build again.")
                raise
            self.state = "swapped"
            finished = snowswap.keep_or_drop(statements, self.plan, moved, self.say, time.monotonic() - started)
            self.close()
        target = self.target
        moves = [(self.manifest, target.manifest)]
        if self.lineage.exists():
            moves.append((self.lineage, target.folder / "lineage.json"))
        if self.dbt_manifest.exists():
            moves.append((self.dbt_manifest, target.dbt_manifest))
        if self.catalog.exists():
            moves.append((self.catalog, target.folder / "catalog.json"))
        if self.react.is_dir():
            moves.append((self.react, target.folder / "react"))
        moves.append((self.build_info, target.build_info))
        swap(moves)
        if self.atomic:
            self.state = "done"
            if not finished:  # Ctrl+C while tidying up: the new build is whole, and now served
                self._ending = ("The new build is in place; it was stopped while keeping the previous one, so some of "
                                "what it replaced keeps its copy's name until a later build drops it.")
                raise KeyboardInterrupt


def _say(line: str) -> None:
    print(line, flush=True)  # the jobs runner reads stdout and stderr through pipes: keep their order


def _truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in ("1", "true", "yes", "on")


def _read_json_file(path: Path) -> dict:
    import json

    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _served_since(path: Path, zone: str) -> str | None:
    """When the build that serves was made, for "still serves the build from 18 Dec,
    11:40" (D23.1), in the project's zone; None without one."""
    info = _read_json_file(path)
    try:
        built = datetime.fromisoformat(str(info["built_at"]).replace("Z", "+00:00"))
    except (KeyError, TypeError, ValueError):
        return None
    if built.tzinfo is not None:
        try:
            from zoneinfo import ZoneInfo

            built = built.astimezone(ZoneInfo(zone))
        except Exception:  # noqa: BLE001 - a zone this machine doesn't know: its own clock's
            pass
    return f"{built.day} {built:%b}, {built:%H:%M}"
