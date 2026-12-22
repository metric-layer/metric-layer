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

Snowflake is track P4's: it adds `SnowflakeWarehouse` and its build here.
"""

from __future__ import annotations

import os
import re
import shutil
import threading
from abc import ABC, abstractmethod
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date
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
    """The warehouse that serves a target's last build."""
    if target.type == "duckdb":
        return DuckDbWarehouse(target.path, timezone=timezone, limits=limits or ServingLimits(), locked=locked)
    raise ProjectError(f"Serving {target.type} targets isn't built yet in this branch.")


def open_bundle_warehouse(
    info: dict,
    folder: Path,
    *,
    timezone: str,
    limits: ServingLimits,
    locked: bool = True,
    credentials: SnowflakeSettings | None = None,
) -> Warehouse:
    """The warehouse that serves a bundle (Workspace.for_bundle): its DuckDB file,
    or the reader's Snowflake connection once P4 fills that half (2.9; N3)."""
    kind = info["warehouse"]["type"]
    if kind == "duckdb":
        return DuckDbWarehouse(folder / info["warehouse"]["file"], timezone=timezone, limits=limits, locked=locked)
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


def begin_build(project: Project, target: Target, *, today: date, timezone: str, partial: bool = False) -> BuildContext:
    if target.type == "duckdb":
        return DuckDbBuild(project, target, today=today, timezone=timezone, partial=partial)
    raise ProjectError(f"Building {target.type} targets isn't built yet in this branch.")
