"""Bundles: a build packed into one folder, so another machine can serve it
without the project, dbt or the project's Python code.

`ml bundle DIR` makes one from the last successful build without rebuilding;
`ml build --bundle DIR` builds, then does the same. The cloud's runner runs the
job, then `ml bundle`, and uploads the folder; its API checks it, then opens it
with `Workspace.for_bundle`, locked.

Format 1:

    bundle/
      bundle.json              what is in it, with every file's size and sha256
      semantic_manifest.json   the built metrics
      dashboards/*.yml
      queries/*.sql            named SQL queries, when the project has them
      formats.yml              number format rules, when the project has them
      lineage.json             the Metrics catalog's lineage, when the build wrote it
      warehouse.duckdb         DuckDB targets only

The warehouse keeps its own file name, because DuckDB names the database after
the file and the compiled SQL refers to that name. A Snowflake bundle has no
warehouse file and holds no secret: the server brings the reader's credentials.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from . import __version__, buildinfo
from .files import MAX_TEXT_FILE, WAREHOUSE_FILE, ProjectError, safe_segment

if TYPE_CHECKING:
    from .project import Project
    from .targets import SnowflakeSettings, Target

FORMAT = 1
FILE = "bundle.json"
MANIFEST = "semantic_manifest.json"
DASHBOARDS = "dashboards"
QUERIES = "queries"
FORMATS = "formats.yml"
LINEAGE = "lineage.json"
_WAREHOUSE = WAREHOUSE_FILE
# Size caps, checked before anything is parsed (3.6.7 verifies bundles inside a
# request, within 2.8's 400 MB unpacked). The warehouse has the cloud's own cap.
MAX_BUNDLE_JSON = 8 * 1024 * 1024
MAX_METRICS_FILE = 32 * 1024 * 1024  # semantic_manifest.json, lineage.json
# What bundle.json says, in this order; build.json supplies most of it.
ORDER = ("format", "ml_version", "built_at", "bundled_at", "project", "timezone", "today", "git", "environment",
         "paths", "target", "warehouse", "metrics", "dashboards", "predictions", "data", "ingestion", "files")


class BundleError(ProjectError):
    pass


IGNORED = (".DS_Store",)  # what Finder leaves in a folder someone opened


def _entries(folder: Path) -> list[tuple[str, os.stat_result]]:
    """Every file, folder and link under `folder`, relative, without following links."""
    found = []
    for root, folders, files in os.walk(folder, followlinks=False):
        for name in folders + files:
            if name in IGNORED:
                continue
            path = Path(root) / name
            found.append((path.relative_to(folder).as_posix(), path.lstat()))
    return found


def bundle_file(name: str, warehouse_file: str | None) -> bool:
    """Whether `name` is a file `ml bundle` writes: nothing else may be listed (a
    listed .wal next to the warehouse would be replayed into it)."""
    path = PurePosixPath(name)
    if name in (MANIFEST, FORMATS, LINEAGE) or (warehouse_file is not None and name == warehouse_file):
        return True
    if len(path.parts) == 2 and path.parts[0] == DASHBOARDS and path.suffix == ".yml":
        return True
    return len(path.parts) == 2 and path.parts[0] == QUERIES and path.suffix == ".sql"


def _made_by_ml(folder: Path) -> str | None:
    """None when the folder holds an earlier bundle and nothing else; otherwise the
    first thing that isn't one."""
    try:
        if (folder / FILE).stat().st_size > MAX_BUNDLE_JSON:
            return FILE
        info = json.loads((folder / FILE).read_bytes().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        return FILE
    if not isinstance(info, dict):
        return FILE
    if info.get("format") == FORMAT and isinstance(info.get("files"), dict):
        warehouse = info.get("warehouse") if isinstance(info.get("warehouse"), dict) else {}
        listed = {str(name) for name in info["files"] if bundle_file(str(name), warehouse.get("file"))}
    elif isinstance(info.get("warehouse"), str):  # a bundle made by ml 0.1
        listed = {info["warehouse"], MANIFEST} | {f"{DASHBOARDS}/{p.name}" for p in (folder / DASHBOARDS).glob("*.yml")}
    else:
        return FILE
    allowed = {FILE, DASHBOARDS} | listed | {str(PurePosixPath(name).parent) for name in listed}
    for name, info_ in _entries(folder):
        if stat.S_ISLNK(info_.st_mode) or name not in allowed:
            return name
    return None


def check_folder(project: Project, folder: Path) -> Path:
    """Refuses a folder that holds anything but an earlier bundle, before a build
    starts, because the bundle replaces the whole folder."""
    folder = Path(folder).resolve()
    if folder == project.root or folder in project.root.parents:
        raise ProjectError(f"--bundle {folder} would replace the project itself. Pick a new folder, like ./bundle.")
    if folder.is_file():
        raise ProjectError(f"--bundle {folder} is a file. Pick a folder.")
    if folder.is_dir() and any(folder.iterdir()):
        if not (folder / FILE).is_file():
            raise ProjectError(
                f"--bundle {folder} has files in it and isn't a bundle (no {FILE}).\n"
                "ml replaces only a folder it made itself. Pick a new or empty folder."
            )
        stranger = _made_by_ml(folder)
        if stranger is not None:
            raise ProjectError(
                f"--bundle {folder} holds {stranger}, which isn't part of a bundle.\n"
                "ml replaces only a folder it made itself. Pick a new or empty folder."
            )
    return folder


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_bundle(project: Project, folder: Path, target: Target | None = None) -> dict:
    """Copies the last build's warehouse, metrics and files into a fresh folder."""
    from .lock import project_lock

    target = target or project.target()
    with project_lock(project, "ml bundle"):  # no build swaps files in while they're copied
        return _write(project, check_folder(project, folder), target)


def _write(project: Project, folder: Path, target: Target) -> dict:
    built = buildinfo.read(target.build_info)
    missing = not target.manifest.exists() or (target.type == "duckdb" and not target.path.exists())
    if built is None or missing:
        raise ProjectError(f"Nothing built yet for target {target.name}. Run ml build first.")
    if target.type == "duckdb":
        from .warehouse import wal_message, wal_of

        if wal_of(target.path).exists():  # the copy would miss what the log holds
            raise ProjectError(wal_message(project, target.path, "A bundle would miss what that file holds, so "))
    dashboards = _built_dashboards(project, built)

    partial = folder.with_name(f".{folder.name}.partial")
    if partial.exists():
        shutil.rmtree(partial)
    copies: list[tuple[Path, str]] = [(target.manifest, MANIFEST)]
    if target.type == "duckdb":
        copies.append((target.path, target.path.name))
    copies += [(project.root / d["file"], f"{DASHBOARDS}/{Path(d['file']).name}") for d in dashboards]
    copies += [(path, f"{QUERIES}/{path.name}") for path in _query_files(project)]
    if project.formats_file.is_file():
        copies.append((project.formats_file, FORMATS))
    _same_as_built(project, built, copies)
    if (target.folder / LINEAGE).is_file():
        copies.append((target.folder / LINEAGE, LINEAGE))
    checked = {f"{DASHBOARDS}/{Path(d['file']).name}": d.get("sha256") for d in dashboards}
    checked.update({name: (built.get("checked") or {}).get(buildinfo.relative(project, source))
                    for source, name in copies if name == FORMATS or name.startswith(f"{QUERIES}/")})
    try:
        return _copy(project, folder, partial, copies, checked, built, dashboards)
    except OSError as error:  # a full disk: nothing half-written stays
        shutil.rmtree(partial, ignore_errors=True)
        where = f": {error.filename}" if getattr(error, "filename", None) else ""
        raise ProjectError(f"The bundle couldn't be written ({error.strerror or error}{where}). "
                           f"{folder.name} was left as it was.") from None


def _same_as_built(project: Project, built: dict, copies: list[tuple[Path, str]]) -> None:
    """formats.yml and queries/*.sql go out only as the last build saw them."""
    seen = built.get("checked") or {}
    here = set()
    for source, name in copies:
        if name != FORMATS and not name.startswith(f"{QUERIES}/"):
            continue
        file = buildinfo.relative(project, source)
        here.add(file)
        if file not in seen:
            raise ProjectError(f"{file} isn't in the last build. Run ml build, then ml bundle.")
        if _sha256(source) != seen[file]:
            raise ProjectError(f"{file} changed since the last build. Run ml build, then ml bundle.")
    for file in sorted(set(seen) - here):
        raise ProjectError(f"{file} was deleted since the last build. Run ml build, then ml bundle.")


def _copy(project: Project, folder: Path, partial: Path, copies, checked, built, dashboards) -> dict:
    (partial / DASHBOARDS).mkdir(parents=True)
    files = {}
    for source, name in copies:
        cap = _cap(name)
        if cap is not None and source.stat().st_size > cap:
            shutil.rmtree(partial)
            raise ProjectError(f"{buildinfo.relative(project, source)} is {source.stat().st_size:,} bytes; "
                               f"a bundle carries at most {cap:,} there.")
        destination = partial / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        files[name] = {"bytes": destination.stat().st_size, "sha256": _sha256(destination)}
        if name in checked and files[name]["sha256"] != checked[name]:  # saved while this ran
            shutil.rmtree(partial)
            raise ProjectError(f"{source.relative_to(project.root)} changed while it was bundled. Run ml build, then ml bundle.")

    info = {key: value for key, value in built.items() if key not in ("steps", "seconds", "checked")}
    info.update(
        format=FORMAT,
        ml_version=__version__,
        bundled_at=buildinfo.now(),
        dashboards=[{"name": d["name"], "title": d["title"], "file": d["file"]} for d in dashboards],
        files=files,
    )
    info = {key: info[key] for key in ORDER if key in info} | {k: v for k, v in info.items() if k not in ORDER}
    (partial / FILE).write_text(json.dumps(info, indent=2) + "\n")
    if folder.exists():
        shutil.rmtree(folder)
    partial.rename(folder)
    return info


def _cap(name: str) -> int | None:
    """The most bytes a bundle's file may have, or None (the warehouse)."""
    if name in (MANIFEST, LINEAGE):
        return MAX_METRICS_FILE
    if name == FORMATS or name.startswith((f"{DASHBOARDS}/", f"{QUERIES}/")):
        return MAX_TEXT_FILE
    return None


def _built_dashboards(project: Project, built: dict) -> list[dict]:
    """The dashboards the build checked, as it saw them: a file changed or added
    since then would go out unchecked."""
    from .workspace import FileStore

    listed = built.get("dashboards") or []
    files = {d.get("file") for d in listed}
    for path in FileStore(project.dashboards).paths(strict=True):  # what the build listed, the same way
        file = buildinfo.relative(project, path)
        if file not in files:
            raise ProjectError(f"{file} isn't in the last build. Run ml build, then ml bundle.")
    for dashboard in listed:
        path = project.root / dashboard["file"]
        digest = _sha256(path) if path.is_file() else None
        if digest is None or digest != dashboard.get("sha256"):  # a build without hashes counts as changed
            raise ProjectError(f"{dashboard['file']} changed since the last build. Run ml build, then ml bundle.")
    return listed


def _plain(name: object) -> bool:
    """A relative path inside the bundle: each part one safe file name (the rule
    the build and ml bundle use), no `..`, no links."""
    if not isinstance(name, str) or not name or "\\" in name or name.startswith("/"):
        return False
    parts = PurePosixPath(name).parts
    return bool(parts) and all(safe_segment(part) for part in parts) and "/".join(parts) == name


def _query_files(project: Project) -> list[Path]:
    """queries/*.sql, as a bundle carries them; a name a bundle can't carry is refused, never skipped."""
    if not project.queries.is_dir():
        return []
    found = []
    for path in sorted(project.queries.glob("*.sql")):
        if path.name.startswith(".") or not path.is_file():
            continue
        if not safe_segment(path.name):
            from .files import NAME_RULE

            raise ProjectError(f"queries/{path.name!r} can't go in a bundle: {NAME_RULE}")
        found.append(path)
    return found


def read_bundle(folder: Path, verify: bool = False) -> dict:
    """Reads bundle.json and checks it. A bundle comes from a build of someone
    else's code, so every name must be a plain file inside the folder; `verify`
    also recomputes every sha256."""
    folder = Path(folder)
    path = folder / FILE
    if not path.is_file():
        raise BundleError(f"{folder} isn't a bundle: it has no {FILE}. Make one with ml bundle DIR.")
    size = path.stat().st_size
    if size > MAX_BUNDLE_JSON:  # before parsing: JSON takes many times its size in memory
        raise BundleError(f"{FILE} is {size:,} bytes; it can be at most {MAX_BUNDLE_JSON:,}. Make the bundle again.")
    try:
        info = json.loads(path.read_bytes().decode("utf-8"))
    except json.JSONDecodeError as error:
        raise BundleError(f"{path} isn't valid JSON (line {error.lineno}). Make the bundle again.") from None
    except (ValueError, RecursionError):  # not UTF-8, nested too deep, a number too long
        raise BundleError(f"{path} isn't valid JSON. Make the bundle again.") from None
    if not isinstance(info, dict):
        raise BundleError(f"{path} isn't a bundle file. Make the bundle again.")
    _check_format(info)
    zone = info.get("timezone")
    if zone is not None:
        from .project import is_zone

        if not is_zone(zone):
            raise BundleError(f"{FILE}: timezone {str(zone)[:40]!r} isn't a time zone. Make the bundle again.")
    warehouse = info.get("warehouse")
    if not isinstance(warehouse, dict) or warehouse.get("type") not in ("duckdb", "snowflake"):
        raise BundleError(f"{FILE}: warehouse must say its type, duckdb or snowflake. Make the bundle again.")
    files = info.get("files")
    if not isinstance(files, dict):
        raise BundleError(f"{FILE} lists no files. Make the bundle again.")
    needed = [MANIFEST]
    if warehouse["type"] == "duckdb":
        name = warehouse.get("file")
        if not isinstance(name, str) or not _WAREHOUSE.match(name):
            raise BundleError(f"{FILE}: {name} isn't a plain file name. Make the bundle again.")
        needed.append(name)
    for name in needed:
        if name not in files:
            raise BundleError(f"{FILE} doesn't list {name}. Make the bundle again.")
    for name in files:
        if not _plain(name):
            raise BundleError(f"{FILE}: {str(name)[:80]} isn't a plain file name. Make the bundle again.")
        if not bundle_file(name, warehouse.get("file") if warehouse["type"] == "duckdb" else None):
            raise BundleError(f"{FILE}: {str(name)[:80]} isn't a file a bundle holds. Make the bundle again.")
    # Everything in the folder must be a plain file or folder that bundle.json lists:
    # an unlisted file could be served (a dashboard) or replayed (a .wal next to the warehouse).
    listed = set(files) | {FILE}
    parents = {DASHBOARDS} | {str(parent) for name in files for parent in PurePosixPath(name).parents if str(parent) != "."}
    seen = set()
    for name, facts in _entries(folder):
        if stat.S_ISDIR(facts.st_mode) and name in parents:
            continue
        if not stat.S_ISREG(facts.st_mode) or name not in listed:
            what = "a link" if stat.S_ISLNK(facts.st_mode) else "not listed in it"
            raise BundleError(f"{FILE}: {name} is {what}. Make the bundle again.")
        if facts.st_nlink > 1:
            raise BundleError(f"{FILE}: {name} is a hard link. Make the bundle again.")
        seen.add(name)
    for name, facts in files.items():
        file = folder / name
        if name not in seen:
            raise BundleError(f"{FILE}: {name} is missing. Upload it again.")
        if not isinstance(facts, dict) or file.stat().st_size != facts.get("bytes"):
            raise BundleError(f"{FILE}: {name} doesn't match its size. Upload it again.")
        cap = _cap(name)
        if cap is not None and facts["bytes"] > cap:
            raise BundleError(f"{FILE}: {name} is {facts['bytes']:,} bytes; a bundle carries at most {cap:,} there. "
                              "Make the bundle again with smaller files.")
        if verify and _sha256(file) != facts.get("sha256"):
            raise BundleError(f"{FILE}: {name} doesn't match its sha256. Upload it again.")
    return info


def _check_format(info: dict) -> None:
    found = info.get("format")
    if type(found) is not int or found != FORMAT:
        shown = found if type(found) is int else 0
        raise BundleError(f"This bundle is format {shown}; this ml reads format {FORMAT}. Build it again with ml 0.2.0 or later.")


def _version(text: object) -> tuple[int, int] | None:
    match = re.match(r"^(\d{1,6})\.(\d{1,6})(?!\d)", str(text or "")[:40])
    return (int(match.group(1)), int(match.group(2))) if match else None


def check_compatible(info: dict) -> None:
    """Refuses a bundle this ml can't serve: another format, or a newer ml."""
    _check_format(info)
    made, ours = _version(info.get("ml_version")), _version(__version__)
    if made is None:
        raise BundleError(f"{FILE} doesn't say which ml made it. Make the bundle again.")
    if made > ours:
        raise BundleError(f"This bundle was made by ml {str(info.get('ml_version'))[:20]}; this is ml {__version__}. Upgrade ml to serve it.")


def check_target(info: dict, credentials: SnowflakeSettings | None) -> None:
    """A Snowflake bundle must match the reader that serves it; the reader's
    settings come from the server, never from bundle.json."""
    warehouse = info.get("warehouse") or {}
    if warehouse.get("type") != "snowflake":
        return
    if credentials is None:
        raise BundleError("This build is on Snowflake; serving it needs the reader's credentials.")
    built = (str(warehouse.get("account") or ""), str(warehouse.get("database") or ""), str(warehouse.get("schema") or ""))
    serves = (credentials.account, credentials.database, credentials.schema)
    if built[0].upper() != str(serves[0]).upper():
        raise BundleError(f"This build was made for the account {built[0]}; this environment serves {serves[0]}.")
    if tuple(x.upper() for x in built[1:]) != tuple(str(x).upper() for x in serves[1:]):
        raise BundleError(
            f"This build was made for {built[1]}.{built[2]}; this environment serves {serves[1]}.{serves[2]}."
        )


def run(args) -> None:
    """`ml bundle DIR [--target NAME]`: bundles the last build without rebuilding."""
    from .project import find_project

    project = find_project()
    info = write_bundle(project, Path(args.dir), project.target(args.target))
    metrics, dashboards = len(info["metrics"]), len(info["dashboards"])
    print(f"\n  Bundle in {args.dir}: {metrics} metric{'s' * (metrics != 1)}, "
          f"{dashboards} dashboard{'s' * (dashboards != 1)}.\n")
