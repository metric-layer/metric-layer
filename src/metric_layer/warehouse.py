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
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Iterator, Sequence

import duckdb
import pandas as pd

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


def timeout_error(seconds: float) -> ProjectError:
    shown = f"{seconds:g}"
    return ProjectError(f"This query took longer than {shown} s, so it was stopped. Narrow the dates or the split.")


class Warehouse(ABC):
    """Runs SQL for the engine and for the checks; knows nothing about metrics."""

    dialect: str = "duckdb"

    @abstractmethod
    def run(self, sql: str, metrics: Sequence[str] = ()) -> pd.DataFrame:
        """Runs one compiled metric query. `metrics` names the metric columns, so a
        warehouse whose results need it (Snowflake) can cast them."""

    @abstractmethod
    def sql(self, text: str, params: Sequence[object] = ()) -> pd.DataFrame:
        """Runs one statement with bound parameters (values, picks, SQL blocks)."""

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
                path = str(self.path).replace("'", "''")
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
    def cursor(self) -> Iterator[duckdb.DuckDBPyConnection]:
        """A cursor on the warehouse for one query, with the timeout armed."""
        while True:
            connection = self._ready()
            with self._lock.read():
                if connection is not self._connection and not self._given:
                    continue  # reopened meanwhile; take the new one
                cursor = connection.cursor()
                try:
                    cursor.execute(f"USE {_quote(self.catalog)}")
                    timer, fired = None, threading.Event()
                    if self.limits is not None and self.limits.timeout_seconds:

                        def stop(cursor=cursor) -> None:
                            fired.set()
                            cursor.interrupt()

                        timer = threading.Timer(self.limits.timeout_seconds, stop)
                        timer.daemon = True
                        timer.start()
                    try:
                        yield cursor
                    except duckdb.InterruptException:
                        if fired.is_set():
                            raise timeout_error(self.limits.timeout_seconds) from None
                        raise
                    finally:
                        if timer is not None:
                            timer.cancel()
                finally:
                    cursor.close()
            return

    def run(self, sql: str, metrics: Sequence[str] = ()) -> pd.DataFrame:
        self._one_select(sql)
        with self.cursor() as cursor:
            return cursor.execute(sql).df()

    def sql(self, text: str, params: Sequence[object] = ()) -> pd.DataFrame:
        self._one_select(text)
        with self.cursor() as cursor:
            return cursor.execute(text, list(params)).df()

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

    @property
    def manifest(self) -> Path:
        """Where the built metrics wait for finish()."""
        return self.folder / "semantic_manifest.json"

    @property
    def build_info(self) -> Path:
        return self.folder / "build.json"

    @property
    def lineage(self) -> Path:
        """Where lineage.write puts lineage.json for this build (the target's
        building/ folder); finish() moves it in with the rest."""
        return self.folder / "lineage.json"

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
        """A connection for the predictions, @model code and the checks. Close it
        before dbt runs again."""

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
        building = self.warehouse_path
        for folder in (self.folder, building.parent):
            folder.mkdir(parents=True, exist_ok=True)
        leftovers = [building, building.with_name(building.name + ".wal"), self.manifest, self.build_info, self.lineage,
                     self._old_wal]
        for kept in [_previous(path) for path in leftovers]:  # a swap that couldn't undo left the only old copy
            if kept.exists():
                raise ProjectError(
                    f"{kept.as_posix()} is the only copy of a file an earlier build couldn't put back. "
                    "Copy it back by hand (or delete it if the file in data/ is right), then build again."
                )
        for leftover in leftovers:
            leftover.unlink(missing_ok=True)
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
        if self._warehouse is None:
            self._warehouse = DuckDbWarehouse(self.warehouse_path, timezone=self.timezone, read_only=False)
        return self._warehouse

    def close(self) -> None:
        if self._warehouse is not None:
            self._warehouse.close()
            self._warehouse = None

    def write_table(self, schema: str, name: str, frame: pd.DataFrame) -> None:
        self.warehouse().write_table(schema, name, frame)

    def finish(self) -> None:
        """Moves the warehouse, then the metrics, lineage.json (when the build wrote
        one) and build.json into place. Each was made next to where it goes, so no
        move crosses a disk; if one fails anyway, the ones already moved go back."""
        self.close()
        target = self.target
        moves = [(self.warehouse_path, target.path), (self.manifest, target.manifest)]
        if self.lineage.exists():
            moves.append((self.lineage, target.folder / "lineage.json"))
        moves.append((self.build_info, target.build_info))
        # A .wal next to the served file belongs to the file being replaced (a writer
        # that died before a checkpoint); left there, DuckDB would replay it into the
        # new file and refuse to open it. It goes with the old file, and comes back
        # if the swap is undone.
        wal, kept = wal_of(target.path), self._old_wal
        if wal.exists():
            try:
                os.replace(wal, kept)
            except OSError as error:
                raise ProjectError(f"{wal.as_posix()} couldn't be moved aside ({error.strerror or error}). "
                                   "Nothing was changed.") from None
        try:
            swap(moves)
        except BaseException:
            if kept.exists() and not wal.exists():
                os.replace(kept, wal)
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
                keep.unlink(missing_ok=True)
                try:
                    os.link(destination, keep)
                except OSError:
                    shutil.copy2(destination, keep)
                kept[destination] = keep
            os.replace(source, destination)
            done.append((source, destination))
            current = None
    except BaseException as error:
        if current is not None and current not in done and not current[0].exists():
            done.append(current)  # stopped after the move but before it was noted: it happened
        stranded: list[tuple[Path, Path | None]] = []  # files that couldn't be put back, and their old copies
        for source, destination in reversed(done):
            keep = kept.get(destination)
            try:
                os.replace(destination, source)  # the new file back where it was made
                if keep is not None:
                    os.replace(keep, destination)  # and the old one back in place
                kept.pop(destination, None)
            except OSError:
                stranded.append((destination, kept.pop(destination, None)))  # its copy stays, for whoever recovers it
        for keep in kept.values():  # copies of files that were never replaced
            keep.unlink(missing_ok=True)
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
        keep.unlink(missing_ok=True)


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
