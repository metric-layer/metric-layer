"""The workspace: the metrics, the warehouse and the dashboards that the page,
`ml query`, MCP and the cloud's chat all work on.

A workspace is made for a project (`for_project`: ml dev, ml query, ml mcp) or
for a bundle (`for_bundle`: the cloud serves each build that way, locked). Its
dashboards live in a `DashboardStore`: a folder of files here, the repo's files
plus saved ones in the cloud (`LayeredStore`), or the cloud's own database.

The engine reloads when the built metrics change, and the warehouse reopens when
a build swaps a new file in, so a long-running `ml dev` or `ml mcp` serves each
new build without a restart.

Every value that reaches a filter is checked against the warehouse with a bound
query; MetricFlow only ever sees names and values ml has checked (rule 3 of 2.0).
"""

from __future__ import annotations

import inspect
import json
import os
import re
import stat
import tempfile
import threading
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Mapping

from .files import MAX_TEXT_FILE, NAME_RULE, FileError, ProjectError, safe_segment, suggestion
from .planner import DIMENSION_NAME, LINE_BREAK_REFUSED, UNSAFE, filter_clause, has_line_break, is_name, unsafe
from .warehouse import DuckDbWarehouse, ServingLimits, Warehouse, open_warehouse

if TYPE_CHECKING:
    from .dashboards import Dashboard
    from .engine import Engine
    from .project import Project
    from .targets import SnowflakeSettings, Target

__all__ = [
    "DashboardInfo", "DashboardStore", "DashboardVersion", "FileStore", "LayeredStore", "SaveContext",
    "read_dashboard_file",
    "ServingLimits", "VersionConflict", "Workspace", "DIMENSION_NAME", "UNSAFE", "NAME", "MAX_VALUES", "MAX_PICKS",
]

NAME = re.compile(r"^[a-z0-9_-]+\Z")  # dashboard names: safe as file names and in URLs
MAX_VALUES = 200  # values listed at a time
MAX_PICKS = 200  # values picked in one filter


# ---- saving, versions and who saved --------------------------------------------------


@dataclass(frozen=True)
class SaveContext:
    author: str | None = None  # "ana@acme.com", "Claude for ana@acme.com"
    source: str = "ai"  # "ai" | "mcp" | "web" | "restore" | "repo"
    message: str | None = None
    restored_from: int | None = None  # source "restore": the version restored
    git_sha: str | None = None  # source "repo": the commit an editable copy came from
    base_version: int | None = None  # the version the editor started from; a stale one raises VersionConflict


class VersionConflict(ProjectError):
    """Raised by a store's write, under its own lock, when someone saved meanwhile."""

    def __init__(self, current: int, message: str | None = None):
        super().__init__(message or f"Someone saved version {current} while you were editing. Reload to see it.")
        self.current = current


@dataclass(frozen=True)
class DashboardVersion:
    version: int  # 1, 2, 3…
    created_at: str
    author: str | None
    source: str  # "ai" | "mcp" | "web" | "restore" | "file" | "repo"
    message: str | None


@dataclass(frozen=True)
class DashboardInfo:
    name: str
    origin: str  # "file" | "repo" | "cloud"
    editable: bool
    version: DashboardVersion | None  # the current one, for stores with history


class DashboardStore(ABC):
    """Where dashboards are read and saved, by name, as YAML text. The default is
    a folder of files; the hosted service implements this over its database."""

    @abstractmethod
    def names(self) -> list[str]:
        """Every dashboard's name, sorted."""

    @abstractmethod
    def read(self, name: str, version: int | None = None) -> str | None:
        """The dashboard's YAML text (the current version, or `version`), or None."""

    @abstractmethod
    def write(self, name: str, text: str, context: SaveContext | None = None) -> DashboardVersion | None:
        """Saves a dashboard that has passed the checks, replacing one of that name.
        Stores with history return the new version."""

    def where(self, name: str) -> str:
        """What error messages call the dashboard, so they can say which line."""
        return name

    def info(self, name: str) -> DashboardInfo:
        return DashboardInfo(name=name, origin="file", editable=True, version=None)

    def versions(self, name: str) -> list[DashboardVersion]:
        """Saved versions, newest first; [] for stores without history."""
        return []

    def check_writable(self, name: str) -> None:
        """Raises ProjectError, with the fix, when `name` can't be saved here."""


def read_text(store: DashboardStore, name: str, version: int | None = None) -> str | None:
    """Reads from any store: one whose read() takes only a name keeps working,
    because a version is asked for only when the store keeps versions."""
    if version is None:
        return store.read(name)
    if not store.versions(name):
        raise ProjectError(f"{name} has no saved versions here.")
    return store.read(name, version)


def write_text(store: DashboardStore, name: str, text: str, context: SaveContext | None = None) -> DashboardVersion | None:
    """Saves through any store; one whose write() takes no context keeps working."""
    try:
        parameters = inspect.signature(store.write).parameters
    except (TypeError, ValueError):
        parameters = {}
    if context is not None and len(parameters) >= 3 or "context" in parameters:
        return store.write(name, text, context)
    return store.write(name, text)


def read_dashboard_file(path: Path, where: str) -> bytes:
    """A dashboard file's bytes, checked as every reader checks them (ml build,
    ml dev, ml mcp, bundles): a regular file, never through a link (it could point
    anywhere), at most MAX_TEXT_FILE bytes, UTF-8 text. Its problems are FileErrors
    on line 1, in the words the dashboard API uses, so a listing shows them."""
    try:
        handle = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    except OSError as error:
        if path.is_symlink():
            raise FileError(where, 1, "This is a link. ml reads only regular files here, so copy the file in instead.") from None
        if isinstance(error, IsADirectoryError):
            raise FileError(where, 1, "This is a folder, not a file.") from None
        raise FileError(where, 1, f"This file can't be read: {error.strerror or type(error).__name__}.") from None
    with os.fdopen(handle, "rb") as file:
        status = os.fstat(file.fileno())
        if stat.S_ISDIR(status.st_mode):
            raise FileError(where, 1, "This is a folder, not a file.")
        if not stat.S_ISREG(status.st_mode):
            raise FileError(where, 1, "This isn't a regular file.")
        if status.st_size > MAX_TEXT_FILE:
            raise FileError(where, 1, f"This file is {status.st_size:,} bytes; a dashboard can be at most "
                                      f"{MAX_TEXT_FILE:,}. Split it into smaller dashboards.")
        try:
            data = file.read(MAX_TEXT_FILE + 1)
        except OSError as error:
            raise FileError(where, 1, f"This file can't be read: {error.strerror or type(error).__name__}.") from None
    if len(data) > MAX_TEXT_FILE:  # it grew while being read
        raise FileError(where, 1, f"This file is over {MAX_TEXT_FILE:,} bytes; a dashboard can be at most that. "
                                  "Split it into smaller dashboards.")
    try:
        data.decode("utf-8")
    except UnicodeDecodeError:
        raise FileError(where, 1, "This file isn't UTF-8 text. Save it as UTF-8.") from None
    return data


_umask_lock = threading.Lock()


def _new_file_mode() -> int:
    """0666 less this process's umask, as open() would give a new file."""
    with _umask_lock:
        mask = os.umask(0o022)
        os.umask(mask)
    return 0o666 & ~mask


class FileStore(DashboardStore):
    """dashboards/*.yml: one file per dashboard, named after the dashboard."""

    def __init__(self, folder: Path, label: str | None = None, read_only: bool = False, origin: str = "file"):
        self.folder = Path(folder)
        self.label = label or self.folder.name
        self.read_only = read_only
        self.origin = origin
        self._lock = threading.Lock()

    def paths(self, strict: bool = False) -> list[Path]:
        """The dashboards as every reader sees them (ml dev, ml build, ml bundle):
        the *.yml entries, no hidden ones (editor locks, macOS ._ files), named by
        the one file-name rule. A folder or link named like a dashboard is listed,
        so its problem shows (reading it says what it is). `strict` refuses a name
        no bundle can carry instead of leaving it out (ml build)."""
        if not self.folder.is_dir():
            return []
        found = []
        for path in sorted(self.folder.glob("*.yml")):
            if path.name.startswith("."):
                continue
            if not safe_segment(path.name):
                if strict:
                    raise ProjectError(f"{self.label}/{path.name!r} can't be a dashboard's file name: {NAME_RULE}")
                continue
            found.append(path)
        return found

    def names(self) -> list[str]:
        return [path.stem for path in self.paths()]

    def read(self, name: str, version: int | None = None) -> str | None:
        # Only names already in the folder, so a name can never reach another path.
        if name not in self.names():
            return None
        return read_dashboard_file(self.folder / f"{name}.yml", self.where(name)).decode("utf-8")

    def write(self, name: str, text: str, context: SaveContext | None = None) -> None:
        self.check_writable(name)
        if not NAME.match(name):
            raise ProjectError(f"{name!r} can't be a dashboard file name.")
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            path = self.folder / f"{name}.yml"
            # A new file of our own (O_EXCL), never a path someone planted a link at.
            handle, partial = tempfile.mkstemp(dir=self.folder, prefix=f".{name}.yml.", suffix=".saving")
            try:
                with os.fdopen(handle, "w", encoding="utf-8", newline="") as out:
                    out.write(text)
                try:  # the file's own mode, or what a new file gets here (mkstemp makes it 0600)
                    os.chmod(partial, path.stat().st_mode & 0o777 if path.exists() else _new_file_mode())
                except OSError:
                    pass
                os.replace(partial, path)  # a reader sees the old file or the new one, never half
            except BaseException:
                Path(partial).unlink(missing_ok=True)
                raise
        return None

    def where(self, name: str) -> str:
        return f"{self.label}/{name}.yml"

    def info(self, name: str) -> DashboardInfo:
        return DashboardInfo(name=name, origin=self.origin, editable=not self.read_only, version=None)

    def check_writable(self, name: str) -> None:
        if self.read_only:
            raise ProjectError(f"{self.where(name)} is read-only here. Change the file in the repo instead.")


class LayeredStore(DashboardStore):
    """The cloud's view: the repo's dashboards, read-only, plus saved ones. A saved
    dashboard with a repo dashboard's name is hidden: the repo wins."""

    def __init__(self, repo: DashboardStore, cloud: DashboardStore):
        self.repo, self.cloud = repo, cloud

    def names(self) -> list[str]:
        return sorted(set(self.repo.names()) | set(self.cloud.names()))

    def _from_repo(self, name: str) -> bool:
        return name in self.repo.names()

    def read(self, name: str, version: int | None = None) -> str | None:
        if self._from_repo(name):
            return read_text(self.repo, name, version)
        return read_text(self.cloud, name, version)

    def write(self, name: str, text: str, context: SaveContext | None = None) -> DashboardVersion | None:
        self.check_writable(name)
        return write_text(self.cloud, name, text, context)

    def where(self, name: str) -> str:
        return self.repo.where(name) if self._from_repo(name) else self.cloud.where(name)

    def info(self, name: str) -> DashboardInfo:
        if self._from_repo(name):
            return DashboardInfo(name=name, origin="repo", editable=False, version=None)
        return self.cloud.info(name)

    def versions(self, name: str) -> list[DashboardVersion]:
        return [] if self._from_repo(name) else self.cloud.versions(name)

    def check_writable(self, name: str) -> None:
        if self._from_repo(name):
            raise ProjectError(
                f"{name} comes from the repo ({self.repo.where(name)}), so it can't be changed here. "
                f"Save it under another name, like {name}_copy, or change the file in the repo."
            )
        self.cloud.check_writable(name)


# ---- the workspace ---------------------------------------------------------------


class _State:
    """What workspaces made by with_store() share: the engine and its caches."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.engine: Engine | None = None
        self.stamp: object = None
        self.values: dict[tuple, list[str]] = {}
        self.build_info: dict | None = None
        self.build_info_stamp: object = None


def _stamp(path: Path) -> tuple | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_ino, info.st_size, info.st_mtime_ns)


class Workspace:
    """The metrics, the warehouse and the dashboards the tools work on."""

    def __init__(
        self,
        manifest: Path,
        warehouse: Warehouse | Path,
        store: DashboardStore,
        name: str = "",
        locked: bool = False,
        timezone: str | None = None,
        build_info: dict | None = None,
        limits: ServingLimits | None = None,
    ):
        self.manifest = Path(manifest)
        if isinstance(warehouse, Warehouse):
            if locked and not getattr(warehouse, "locked", False):
                raise ValueError("locked=True needs a locked warehouse; this one isn't.")
            self.warehouse = warehouse
        else:
            self.warehouse = DuckDbWarehouse(Path(warehouse), timezone=timezone, limits=limits or ServingLimits(), locked=locked)
        self.store = store
        self.name = name
        self.locked = locked
        self.timezone = timezone
        self.limits = limits or ServingLimits()
        self._build_info = build_info
        self._build_info_file: Path | None = None
        self._not_built: str | None = None
        self._state = _State()

    @classmethod
    def for_project(cls, project: Project, target: Target | None = None, locked: bool = False) -> Workspace:
        target = target or project.target()
        zone = project.zone()
        try:
            label = str(project.dashboards.relative_to(project.root))
        except ValueError:
            label = str(project.dashboards)
        warehouse = open_warehouse(target, timezone=zone, locked=locked)
        workspace = cls(target.manifest, warehouse, FileStore(project.dashboards, label), project.name,
                        locked=locked, timezone=zone)
        workspace._build_info_file = target.build_info
        if target.path is not None and target.path.exists() and not target.manifest.exists():
            workspace._not_built = "Built with an older ml. Run ml build once."
        return workspace

    @classmethod
    def for_bundle(
        cls,
        folder: Path,
        store: DashboardStore | None = None,
        locked: bool = True,
        credentials: SnowflakeSettings | None = None,
        verify: bool = False,
        limits: ServingLimits | None = None,
    ) -> Workspace:
        """A folder made by `ml bundle`. Locked unless asked otherwise, because a
        bundle holds someone else's SQL."""
        from .bundle import DASHBOARDS, MANIFEST, check_compatible, check_target, read_bundle

        folder = Path(folder)
        info = read_bundle(folder, verify=verify)
        check_compatible(info)
        check_target(info, credentials)
        limits = limits or ServingLimits()
        zone = info.get("timezone") or "UTC"
        kind = info["warehouse"]["type"]
        if kind != "duckdb":
            raise ProjectError(f"Serving {kind} bundles isn't built yet in this branch.")
        warehouse = DuckDbWarehouse(folder / info["warehouse"]["file"], timezone=zone, limits=limits, locked=locked)
        store = store or FileStore(folder / DASHBOARDS, label=DASHBOARDS, read_only=True, origin="repo")
        return cls(folder / MANIFEST, warehouse, store, str(info.get("project") or ""), locked=locked,
                   timezone=zone, build_info=info, limits=limits)

    def with_store(self, store: DashboardStore) -> Workspace:
        """The same workspace with another dashboard store; shares the engine and caches."""
        other = object.__new__(Workspace)
        other.__dict__.update(self.__dict__)
        other.store = store
        return other

    def engine(self) -> Engine:
        from .engine import Engine

        if self._not_built and not self.manifest.exists():
            raise ProjectError(self._not_built)
        state = self._state
        with state.lock:
            stamp = (_stamp(self.manifest), self.warehouse.stamp())
            if state.engine is None or stamp[0] != (state.stamp or (None,))[0]:
                state.engine = Engine(self.manifest, self.warehouse)
            if stamp != state.stamp:
                state.values = {}
                state.stamp = stamp
            return state.engine

    def today(self, as_of: date | None = None) -> date:
        """Today for date ranges: `as_of`, else ML_TODAY, else today in the
        workspace's zone (the project's, or the bundle's)."""
        if as_of is not None:
            return as_of
        from .project import today_override

        fixed = today_override(os.environ)
        if fixed is not None:
            return fixed
        from zoneinfo import ZoneInfo

        from .project import computer_zone

        return datetime.now(ZoneInfo(self.timezone or computer_zone())).date()

    def build_info(self) -> dict:
        """build.json of the build being served (bundle.json for a bundle), or {}."""
        if self._build_info is not None:
            return self._build_info
        path = self._build_info_file
        if path is None:
            return {}
        state = self._state
        stamp = _stamp(path)
        if stamp != state.build_info_stamp:
            try:
                state.build_info = json.loads(path.read_text()) if stamp else {}
            except (OSError, ValueError):
                state.build_info = {}
            state.build_info_stamp = stamp
        return state.build_info or {}

    # ---- values and filters -----------------------------------------------------------

    def _values_sql(self, name: str) -> str:
        if not is_name(name):
            raise ProjectError(f"{str(name)[:80]!r} isn't a dimension name.")
        engine = self.engine()
        return f'select distinct cast("{name}" as varchar) as v from ({engine.compile([], [name])}) q where "{name}" is not null'

    def values(self, name: str, search: str | None = None, limit: int | None = None) -> list[str]:
        """Values of a dimension in the warehouse, sorted: at most `limit` (200),
        those containing `search` when given. Check the name first: it is asked for
        without a metric, so the engine can't check it."""
        limit = MAX_VALUES if limit is None else max(1, min(int(limit), MAX_VALUES))
        key = (name, search or "", limit)
        state = self._state
        self.engine()  # empties the cache when a build changed the metrics or the warehouse
        with state.lock:
            cache = state.values  # the cache of the build this query reads
        if key in cache:
            return list(cache[key])
        sql = f"select v from ({self._values_sql(name)}) d"
        params: list[object] = []
        if search:
            sql += " where v ilike ? escape '\\'"
            params.append("%" + re.sub(r"([%_\\])", r"\\\1", search) + "%")
        sql += " order by v limit ?"
        params.append(limit)
        found = [str(v) for v in self.warehouse.sql(sql, params)["v"]]
        with state.lock:
            if state.values is cache and state.stamp == (_stamp(self.manifest), self.warehouse.stamp()):
                cache[key] = found  # never a list from before a build into the new cache
        return found

    def known(self, name: str, picks: list[str]) -> set[str]:
        """Which of the picked values the warehouse holds: one bound query."""
        if not picks:
            return set()
        marks = ", ".join("?" for _ in picks)
        found = self.warehouse.sql(f"select v from ({self._values_sql(name)}) d where v in ({marks})", picks)
        return {str(v) for v in found["v"]}

    def where(self, metric: str, filters: Mapping[str, list[str]]) -> list[str]:
        """Filter clauses for one metric: each dimension must apply to it and each
        value must be one the warehouse holds, so no text from outside reaches
        MetricFlow's templates."""
        engine = self.engine()
        clauses = []
        for dimension, values in filters.items():
            usable = [d for d in engine.dimensions(metric) if d not in engine.time_dimensions]
            if dimension not in usable or not is_name(dimension):
                raise ProjectError(f"{metric} can't be filtered by {dimension}.{suggestion(str(dimension), usable)}")
            values = [str(v) for v in values]
            if len(values) > MAX_PICKS:
                raise ProjectError(f"Pick at most {MAX_PICKS} values of {dimension}; {len(values)} were picked.")
            found = self.known(dimension, values)  # bound parameters: any text is safe here
            for value in values:
                if value not in found:
                    raise ProjectError(f"{value!r} isn't a value of {dimension}.")
                if "\\" in value:
                    raise ProjectError(f"{value!r} has a backslash, which can't be used in a filter.")
                if unsafe(value):
                    raise ProjectError(f"{value!r} holds template text ({{{{, {{% or {{#), which can't be used in a filter.")
                if has_line_break(value):
                    raise ProjectError(LINE_BREAK_REFUSED)
            if values:
                clauses.append(filter_clause(dimension, values))
        return clauses

    # ---- dashboards ---------------------------------------------------------------------

    def dashboard(self, name: str, version: int | None = None) -> Dashboard:
        """One dashboard, read and checked against the metrics."""
        from .dashboards import check_dashboard, parse_dashboard

        text = read_text(self.store, name, version)
        if text is None:
            raise ProjectError(f"No dashboard named {name}.{suggestion(str(name), self.store.names())}")
        dashboard = parse_dashboard(text, name, self.store.where(name))
        check_dashboard(dashboard, self.engine())
        return dashboard

    def dashboards(self) -> list[Dashboard]:
        """Every dashboard, read but not checked. A broken file raises its error."""
        from .dashboards import parse_dashboard

        return [parse_dashboard(self.store.read(n) or "", n, self.store.where(n)) for n in self.store.names()]

    def close(self) -> None:
        self.warehouse.close()
