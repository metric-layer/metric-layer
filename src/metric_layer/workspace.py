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

import hashlib
import inspect
import json
import os
import re
import stat
import tempfile
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, ClassVar, Mapping

from . import oscompat
from .dialects import quote_alias
from .files import MAX_TEXT_FILE, NAME_RULE, FileError, ProjectError, safe_segment, suggestion
from .planner import DIMENSION_NAME, UNSAFE, is_name
from .project import friendly_title
from .warehouse import DuckDbWarehouse, ServingLimits, Warehouse, open_bundle_warehouse, open_warehouse

if TYPE_CHECKING:
    from .catalog import Catalog
    from .dashboards import Dashboard
    from .engine import Engine
    from .project import Project
    from .targets import DbtCloudSettings, SnowflakeSettings, Target

__all__ = [
    "DashboardInfo", "DashboardStore", "DashboardVersion", "FileStore", "LayeredStore", "MetricOverrides",
    "SaveContext", "ServingLimits", "VersionConflict", "Workspace", "DIMENSION_NAME", "UNSAFE", "NAME",
    "MAX_VALUES", "MAX_PICKS", "read_dashboard_file",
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
        handle = oscompat.open_no_follow(path)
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


class FileStore(DashboardStore):
    """dashboards/, with any folders inside it: one .yml file per dashboard, named after
    the dashboard. A folder only sorts them: the name is the file's own, so a dashboard
    keeps its address when its file moves, and no two may share one."""

    def __init__(self, folder: Path, label: str | None = None, read_only: bool = False, origin: str = "file"):
        self.folder = Path(folder)
        self.label = label or self.folder.name
        self.read_only = read_only
        self.origin = origin
        self._lock = threading.Lock()

    def paths(self, strict: bool = False) -> list[Path]:
        """The dashboards as every reader sees them (ml dev, ml build, ml bundle):
        the *.yml entries of the folder and of the folders in it, no hidden ones
        (editor locks, macOS ._ files), named by the one file-name rule. A folder or
        link named like a dashboard is listed, so its problem shows (reading it says
        what it is); a link to a folder isn't followed. `strict` refuses what no
        bundle can carry instead of leaving it out, and two files of one name (ml build)."""
        found = []
        for current, folders, files in os.walk(self.folder):
            here = Path(current)
            listed = [name for name in (*files, *folders) if name.endswith(".yml") and not name.startswith(".")]
            inside = [name for name in folders if not name.endswith(".yml") and not name.startswith(".")]
            for name in (*listed, *inside):
                if strict and not safe_segment(name):
                    raise ProjectError(f"{self._shown(here)}/{name!r} can't be a dashboard's file name: {NAME_RULE}")
            found += [here / name for name in listed if safe_segment(name)]
            folders[:] = [name for name in inside if safe_segment(name)]  # where the walk goes on
        # By name, then the one nearest the top. (Windows sorts paths without case.)
        found.sort(key=lambda path: (path.name, len(path.parts), path.as_posix()))
        if strict:
            for first, second in zip(found, found[1:], strict=False):
                if first.name == second.name:
                    raise ProjectError(self._twice([first, second]))
        return found

    def _shown(self, path: Path) -> str:
        """A path as messages name it, from the project's folder."""
        inside = path.relative_to(self.folder).as_posix()
        return self.label if inside == "." else f"{self.label}/{inside}"

    def _twice(self, paths: list[Path]) -> str:
        return (f"{' and '.join(self._shown(path) for path in paths)} have the same name, and a dashboard is known by "
                "its file's name. Rename one of them.")

    def _named(self, name: str) -> list[Path]:
        # Only files already in the folder, so a name can never reach another path.
        return [path for path in self.paths() if path.stem == name]

    def path(self, name: str) -> Path | None:
        """The file of a dashboard, in whichever folder it is."""
        return next(iter(self._named(name)), None)

    def names(self) -> list[str]:
        return list(dict.fromkeys(path.stem for path in self.paths()))

    def read(self, name: str, version: int | None = None) -> str | None:
        found = self._named(name)
        if not found:
            return None
        where = self._shown(found[0])
        if len(found) > 1:
            raise FileError(where, 1, self._twice(found))
        return read_dashboard_file(found[0], where).decode("utf-8")

    def write(self, name: str, text: str, context: SaveContext | None = None) -> None:
        self.check_writable(name)
        if not NAME.match(name):
            raise ProjectError(f"{name!r} can't be a dashboard file name.")
        with self._lock:
            self.folder.mkdir(parents=True, exist_ok=True)
            path = self.path(name) or self.folder / f"{name}.yml"  # saved over where it is; a new one at the top
            # A new file of our own (O_EXCL), never a path someone planted a link at.
            handle, partial = tempfile.mkstemp(dir=path.parent, prefix=f".{name}.yml.", suffix=".saving")
            try:
                with os.fdopen(handle, "w", encoding="utf-8", newline="") as out:
                    out.write(text)  # the text's own line endings
                try:  # the file's own mode, or what a new file gets here (mkstemp makes it 0600)
                    os.chmod(partial, path.stat().st_mode & 0o777 if path.exists() else oscompat.new_file_mode())
                except OSError:
                    pass
                oscompat.replace(partial, path)  # a reader sees the old file or the new one, never half
            except BaseException:
                Path(partial).unlink(missing_ok=True)
                raise
        return None

    def where(self, name: str) -> str:
        path = self.path(name)
        return self._shown(path) if path else f"{self.label}/{name}.yml"

    def info(self, name: str) -> DashboardInfo:
        return DashboardInfo(name=name, origin=self.origin, editable=not self.read_only, version=None)

    def check_writable(self, name: str) -> None:
        if self.read_only:
            raise ProjectError(f"{self.where(name)} is read-only here. Change the file in the repo instead.")
        found = self._named(name)
        if len(found) > 1:
            raise ProjectError(self._twice(found))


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


# ---- metric settings applied over a build (Part 12, 12.3.2) ------------------------------


OVERRIDE_KEYS = ("format", "decimals", "currency", "featured", "category")


@dataclass(frozen=True)
class MetricOverrides:
    """Metric settings the cloud applies over a build while a pull request that
    makes them is open ("Apply now", 12.3.2). Locally there are none. P7's formats
    and PD5+'s curation read them first; the result cache keys on `id`."""

    settings: Mapping[str, Mapping[str, object]] = field(default_factory=dict)  # metric (or "*") -> {"format": "percent", "decimals": 1}
    notes: Mapping[str, str] = field(default_factory=dict)  # metric -> "Applied now by Ada Lovelace · pull request #14"
    id: str = ""  # a hash of settings; "" when empty; part of cache keys
    EMPTY: ClassVar[MetricOverrides]

    def __post_init__(self) -> None:
        settings = {str(metric): dict(values) for metric, values in self.settings.items()}
        for metric, values in settings.items():
            unknown = sorted(set(values) - set(OVERRIDE_KEYS))
            if unknown:
                raise ValueError(f"{metric}: {unknown[0]} can't be overridden (only {', '.join(OVERRIDE_KEYS)}).")
        if settings and not self.id:
            text = json.dumps(settings, sort_keys=True, separators=(",", ":"), default=str)
            object.__setattr__(self, "id", hashlib.sha256(text.encode("utf-8")).hexdigest()[:16])
        # Read-only all the way down: one instance (EMPTY above all) is shared by every workspace.
        object.__setattr__(self, "settings", MappingProxyType({m: MappingProxyType(v) for m, v in settings.items()}))
        object.__setattr__(self, "notes", MappingProxyType(dict(self.notes)))

    def __bool__(self) -> bool:
        return bool(self.settings)


MetricOverrides.EMPTY = MetricOverrides()


# ---- the workspace ---------------------------------------------------------------


def project_files(project: Project) -> dict[str, Path]:
    """The files the pages name, wherever ml.yml puts them: where a bookmark and a forecast are set,
    ml.yml itself, and the jobs."""
    return {"catalog": Path(project.catalog_file), "predictions": Path(project.predictions) / "predictions.yml",
            "project": Path(project.root) / "ml.yml", "jobs": Path(project.root) / "jobs.yml"}


def _project_folders(project: Project) -> dict[str, str]:
    """The folders a page of many files names, each ending in /: the dbt project, and its models. One
    that isn't there, or is the project's own folder, has no name to show."""
    from .dbtprofile import first_path

    pipeline = Path(project.pipeline)
    models = pipeline / first_path(pipeline, "model-paths", "models")
    named = {key: _inside(project.root, path) for key, path in (("pipeline", pipeline), ("models", models)) if path.is_dir()}
    return {key: f"{name}/" for key, name in named.items() if name != "."}


def _inside(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return path.as_posix()


class _State:
    """What workspaces made by with_*() share: the engine and its caches."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.engine: Engine | None = None
        self.stamp: object = None
        self.values: dict[tuple, tuple[list[str], float]] = {}  # (name, search, limit) -> (values, when read)
        self.build_info: dict | None = None
        self.build_info_stamp: object = None


def _stamp(path: Path) -> tuple | None:
    try:
        info = path.stat()
    except OSError:
        return None
    return (info.st_ino, info.st_size, info.st_mtime_ns)


class Workspace:
    """The metrics, the warehouse and the dashboards the tools work on.

    Every query a workspace runs goes through its warehouse (rule 21): the
    engine's metric SQL, values and picks, and every route that reads data.
    `kind` is the warehouse type (duckdb, snowflake, dbt_cloud), which picks the
    engine (engines.py). `manifest` is the metrics file the engine reads:
    semantic_manifest.json, or for dbt Cloud the sync's sl_snapshot.json; the
    caches empty when it changes. The with_*() methods return a copy that shares
    the engine and caches and keeps every other field."""

    def __init__(
        self,
        manifest: Path,
        warehouse: Warehouse | Path | None,
        store: DashboardStore,
        name: str = "",
        locked: bool = False,
        timezone: str | None = None,
        build_info: dict | None = None,
        limits: ServingLimits | None = None,
        *,
        kind: str | None = None,
        credentials: SnowflakeSettings | DbtCloudSettings | None = None,
        folder: Path | None = None,
        overrides: MetricOverrides | None = None,
        explores: Any = None,
        default_refresh: str | None = None,
        calendar: Any = None,
    ):
        self.manifest = Path(manifest)
        if isinstance(warehouse, Warehouse):
            if locked and not getattr(warehouse, "locked", False):
                raise ValueError("locked=True needs a locked warehouse; this one isn't.")
            self.warehouse: Warehouse | None = warehouse
        elif warehouse is None:
            self.warehouse = None  # dbt Cloud: metrics come from its API, not a warehouse
        else:
            self.warehouse = DuckDbWarehouse(Path(warehouse), timezone=timezone, limits=limits or ServingLimits(), locked=locked)
        self.kind = kind or (getattr(self.warehouse, "dialect", None) or "duckdb")
        self.store = store
        self.name = name
        self.locked = locked
        self.timezone = timezone
        self.limits = limits or ServingLimits()
        self.credentials = credentials
        self.folder = Path(folder) if folder is not None else None  # a bundle's folder
        self.overrides = overrides if overrides is not None else MetricOverrides.EMPTY
        self.explores = explores  # an ExploreStore (12.2.3), or None
        self.default_refresh = default_refresh  # a dbt Cloud environment's result reuse (NEW-1.7)
        if calendar is None:
            from .calendar import CALENDAR

            calendar = CALENDAR
        self.calendar = calendar  # the project's calendar.Calendar (Part 11, D11): fiscal periods
        self._build_info = build_info
        self._build_info_file: Path | None = None
        self._not_built: str | None = None
        self._state = _State()
        self._title = ""
        # The files and folders the pages name (GET /project's `files`), as paths in the project's folder.
        self.files = {"catalog": "catalog.yml", "predictions": "predictions/predictions.yml"}

    @property
    def title(self) -> str:
        """The project's name as the page shows it: ml.yml's title:, else the name made readable."""
        return self._title or friendly_title(self.name or "")

    @classmethod
    def for_project(cls, project: Project, target: Target | None = None, locked: bool = False) -> Workspace:
        target = target or project.target()
        zone = project.zone()
        try:
            label = project.dashboards.relative_to(project.root).as_posix()
        except ValueError:
            label = project.dashboards.as_posix()
        credentials, metrics = None, target.manifest
        if target.type == "dbt_cloud":  # no warehouse here: dbt Cloud's API, with the sync's snapshot
            from .targets import dbt_cloud_settings

            credentials, metrics, warehouse = dbt_cloud_settings(target), target.snapshot, None
        else:
            warehouse = open_warehouse(target, timezone=zone, locked=locked)
        workspace = cls(metrics, warehouse, FileStore(project.dashboards, label), project.name,
                        locked=locked, timezone=zone, kind=target.type, credentials=credentials,
                        calendar=project.calendar)
        workspace._title = project.title
        workspace.files = {**{key: _inside(project.root, path) for key, path in project_files(project).items()},
                           **_project_folders(project)}
        workspace._build_info_file = target.folder / "sync.json" if target.type == "dbt_cloud" else target.build_info
        if target.path is not None and target.path.exists() and not target.manifest.exists():
            workspace._not_built = "Built with an older ml. Run ml build once."
        return workspace

    @classmethod
    def for_bundle(
        cls,
        folder: Path,
        store: DashboardStore | None = None,
        locked: bool = True,
        credentials: SnowflakeSettings | DbtCloudSettings | None = None,
        verify: bool = False,
        limits: ServingLimits | None = None,
        warehouse: Warehouse | None = None,
    ) -> Workspace:
        """A folder made by `ml bundle`. Locked unless asked otherwise, because a
        bundle holds someone else's SQL.

        `warehouse` serves the bundle instead of opening its DuckDB file (N21: the
        cloud's query worker). `credentials` are the Snowflake reader's settings or
        dbt Cloud's. A dbt Cloud bundle has no warehouse, so passing one for it is
        refused, and so are dbt Cloud settings for a DuckDB or Snowflake bundle."""
        from .bundle import DASHBOARDS, MANIFEST, SNAPSHOT, check_compatible, check_target, read_bundle
        from .targets import DbtCloudSettings

        folder = Path(folder)
        info = read_bundle(folder, verify=verify)
        check_compatible(info)
        kind = info["warehouse"]["type"]
        if kind == "dbt_cloud" and warehouse is not None:
            raise ProjectError("This bundle reads metrics from dbt Cloud, which has no warehouse to pass.")
        if kind != "dbt_cloud" and isinstance(credentials, DbtCloudSettings):
            raise ProjectError(f"dbt Cloud settings can't serve a {kind} bundle.")
        check_target(info, credentials)
        limits = limits or ServingLimits()
        zone = info.get("timezone") or "UTC"
        if warehouse is not None:
            if warehouse.dialect != kind:
                raise ProjectError(f"This bundle was built for {kind}; the warehouse given is {warehouse.dialect}.")
        elif kind != "dbt_cloud":
            warehouse = open_bundle_warehouse(info, folder, timezone=zone, limits=limits, locked=locked,
                                              credentials=credentials)
        store = store or FileStore(folder / DASHBOARDS, label=DASHBOARDS, read_only=True, origin="repo")
        metrics = folder / (SNAPSHOT if kind == "dbt_cloud" else MANIFEST)  # what the engine reads; caches follow it
        from . import calendar

        recorded = info.get("calendar")  # ml.yml's calendar as the build recorded it, a Calendar payload
        fiscal = calendar.from_payload(recorded) if recorded is not None else None
        return cls(metrics, warehouse, store, str(info.get("project") or ""), locked=locked,
                   timezone=zone, build_info=info, limits=limits, kind=kind, credentials=credentials, folder=folder,
                   calendar=fiscal)

    def _copy(self, **changes: Any) -> Workspace:
        other = object.__new__(type(self))  # a subclass stays one
        other.__dict__.update(self.__dict__)
        other.__dict__.update(changes)
        return other

    def with_store(self, store: DashboardStore) -> Workspace:
        """The same workspace with another dashboard store; shares the engine and caches."""
        return self._copy(store=store)

    def with_overrides(self, overrides: MetricOverrides | None) -> Workspace:
        """The same workspace with metric settings applied over the build (12.3.2)."""
        return self._copy(overrides=overrides if overrides is not None else MetricOverrides.EMPTY)

    def with_explores(self, store: Any) -> Workspace:
        """The same workspace with a store for saved explores (12.2.3)."""
        return self._copy(explores=store)

    def _data_stamp(self) -> tuple:
        """Changes when the metrics or the data served change."""
        return (_stamp(self.manifest), self.warehouse.cache_key() if self.warehouse is not None else None)

    def engine(self) -> Engine:
        from . import engines

        if self._not_built and not self.manifest.exists():
            raise ProjectError(self._not_built)
        state = self._state
        with state.lock:
            stamp = self._data_stamp()
            if state.engine is None or stamp[0] != (state.stamp or (None,))[0]:
                state.engine = engines.create(self)
                try:
                    state.engine.calendar = self.calendar  # D11.6 rule 5 reads it; an engine may not take it
                except AttributeError:
                    pass
            if stamp != state.stamp:
                state.values = {}
                state.stamp = stamp
            return state.engine

    def catalog(self) -> Catalog:
        """The metric catalog (D25): catalog.json, or one built from the metrics."""
        from . import catalog

        return catalog.load(self)

    def today(self, as_of: date | None = None) -> date:
        """Today for date ranges: `as_of`, else ML_NOW's day, else ML_TODAY, else
        today in the workspace's zone (the project's, or the bundle's)."""
        if as_of is not None:
            return as_of
        if os.environ.get("ML_NOW"):  # a fixed now fixes today too, as calendar.now reads it first
            return self.now().date()
        from .project import today_override

        fixed = today_override(os.environ)
        if fixed is not None:
            return fixed
        from zoneinfo import ZoneInfo

        from .project import computer_zone

        return datetime.now(ZoneInfo(self.timezone or computer_zone())).date()

    def now(self) -> datetime:
        """Now in the workspace's zone (calendar.now): ML_NOW, else noon of ML_TODAY,
        else the clock. Hours, minutes and seconds count from it (Part 11, D11)."""
        from .calendar import now
        from .project import computer_zone

        return now(self.timezone or computer_zone()).replace(microsecond=0)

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
                state.build_info = json.loads(path.read_text(encoding="utf-8")) if stamp else {}
            except (OSError, ValueError):
                state.build_info = {}
            state.build_info_stamp = stamp
        return state.build_info or {}

    # ---- values and filters -----------------------------------------------------------

    def _query(self, sql: str, params: list[object]):
        if self.warehouse is None:
            raise ProjectError(f"Serving {self.kind} isn't built yet in this branch.")
        return self.warehouse.query(sql, params)

    def _values_sql(self, name: str) -> str:
        if not is_name(name):
            raise ProjectError(f"{str(name)[:80]!r} isn't a dimension name.")
        engine = self.engine()
        column = quote_alias(name, self.warehouse.dialect if self.warehouse is not None else "duckdb")
        return f"select distinct cast({column} as varchar) as v from ({engine.compile([], [name])}) q where {column} is not null"

    def values(self, name: str, search: str | None = None, limit: int | None = None, max_age: float | None = None) -> list[str]:
        """Values of a dimension in the warehouse, sorted: at most `limit` (200),
        those containing `search` when given. Check the name first: it is asked for
        without a metric, so the engine can't check it. A list is kept until the
        next build, or for at most `max_age` seconds (a person's filter-values
        window, 12.4.8). An engine with its own values (dbt Cloud) answers itself."""
        if not isinstance(name, str) or not is_name(name):  # before any engine sees it, its own values included
            raise ProjectError(f"{str(name)[:80]!r} isn't a dimension name.")
        limit = MAX_VALUES if limit is None else max(1, min(int(limit), MAX_VALUES))
        engine = self.engine()  # empties the cache when a build changed the metrics or the warehouse
        own = getattr(engine, "values", None)
        if callable(own):
            return list(own(name, search=search, limit=limit))
        key = (name, search or "", limit)
        state = self._state
        with state.lock:
            cache = state.values  # the cache of the build this query reads
        cached = cache.get(key)
        if cached is not None and (max_age is None or time.monotonic() - cached[1] <= max_age):
            return list(cached[0])
        sql = f"select v from ({self._values_sql(name)}) d"
        params: list[object] = []
        if search:  # escape '!': escape '\' is an unterminated string on Snowflake
            sql += " where v ilike ? escape '!'"
            params.append("%" + re.sub(r"([!%_])", r"!\1", search) + "%")
        sql += f" order by v limit {int(limit)}"  # a whole number, checked above: no parameter Snowflake refuses here
        found = [str(v) for v in self._query(sql, params)["v"]]
        with state.lock:
            if state.values is cache and state.stamp == self._data_stamp():
                cache[key] = (found, time.monotonic())  # never a list from before a build into the new cache
        return found

    def known(self, name: str, picks: list[str]) -> set[str]:
        """Which of the picked values the warehouse holds: one bound query. An
        engine with its own values (dbt Cloud, which has no warehouse here)
        answers itself through its known(name, picks)."""
        if not picks:
            return set()
        if not isinstance(name, str) or not is_name(name):
            raise ProjectError(f"{str(name)[:80]!r} isn't a dimension name.")
        engine = self.engine()
        own = getattr(engine, "known", None)
        if callable(own):
            return {str(v) for v in own(name, list(picks))}
        marks = ", ".join("?" for _ in picks)
        found = self._query(f"select v from ({self._values_sql(name)}) d where v in ({marks})", list(picks))
        return {str(v) for v in found["v"]}

    def where(self, metric: str, filters: Mapping[str, list[str]] | None, where: Mapping | None = None,
              dates: tuple | None = None) -> list[str]:
        """Filter clauses for one metric, written by filters.where_clauses: each
        name is a category dimension or an entity that names a thing (brand:
        `{{ Entity('brand') }}`, its values its keys; 2.4.4), never one that
        identifies single rows (fact); each value must be one the warehouse holds.
        Every name is written by the engine's template() and every text value by
        its literal(), so no text from outside reaches MetricFlow's templates.
        A metric condition in `where` is read over `dates` ((start, end); D13.5),
        and the clauses' `notes` say what it left out, for the caller to show.
        Tools and servers call this; they never write filter text themselves."""
        from . import filters as filtering

        engine = self.engine()
        return filtering.where_clauses(self, metric, filters, where, template=engine.template, literal=engine.literal,
                                       dates=dates)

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
        if self.warehouse is not None:
            self.warehouse.close()
