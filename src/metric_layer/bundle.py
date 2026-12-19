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
import re
import shutil
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

from . import __version__, buildinfo
from .files import ProjectError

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
_WAREHOUSE = re.compile(r"^[A-Za-z0-9_.-]+\.duckdb$")
_PART = re.compile(r"^[A-Za-z0-9_.-]+$")
# What bundle.json says, in this order; build.json supplies most of it.
ORDER = ("format", "ml_version", "built_at", "bundled_at", "project", "timezone", "today", "git", "environment",
         "paths", "target", "warehouse", "metrics", "dashboards", "predictions", "data", "ingestion", "files")


class BundleError(ProjectError):
    pass


def check_folder(project: Project, folder: Path) -> Path:
    """Refuses a folder that holds anything but an earlier bundle, before a build
    starts, because the bundle replaces the whole folder."""
    folder = Path(folder).resolve()
    if folder == project.root or folder in project.root.parents:
        raise ProjectError(f"--bundle {folder} would replace the project itself. Pick a new folder, like ./bundle.")
    if folder.is_file():
        raise ProjectError(f"--bundle {folder} is a file. Pick a folder.")
    if folder.is_dir() and any(folder.iterdir()) and not (folder / FILE).is_file():
        raise ProjectError(
            f"--bundle {folder} has files in it and isn't a bundle (no {FILE}).\n"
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
    from .dashboards import load_all

    target = target or project.target()
    folder = check_folder(project, folder)
    built = buildinfo.read(target.build_info)
    missing = not target.manifest.exists() or (target.type == "duckdb" and not target.path.exists())
    if built is None or missing:
        raise ProjectError(f"Nothing built yet for target {target.name}. Run ml build first.")
    dashboards = load_all(project)

    partial = folder.with_name(f".{folder.name}.partial")
    if partial.exists():
        shutil.rmtree(partial)
    (partial / DASHBOARDS).mkdir(parents=True)
    copies: list[tuple[Path, str]] = [(target.manifest, MANIFEST)]
    if target.type == "duckdb":
        copies.append((target.path, target.path.name))
    copies += [(project.root / d.file, f"{DASHBOARDS}/{Path(d.file).name}") for d in dashboards]
    if project.queries.is_dir():
        copies += [(path, f"{QUERIES}/{path.name}") for path in sorted(project.queries.glob("*.sql")) if _PART.match(path.name)]
    if project.formats_file.is_file():
        copies.append((project.formats_file, FORMATS))
    if (target.folder / LINEAGE).is_file():
        copies.append((target.folder / LINEAGE, LINEAGE))
    files = {}
    for source, name in copies:
        destination = partial / name
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source, destination)
        files[name] = {"bytes": destination.stat().st_size, "sha256": _sha256(destination)}

    info = {key: value for key, value in built.items() if key not in ("steps", "seconds")}
    info.update(
        format=FORMAT,
        ml_version=__version__,
        bundled_at=buildinfo.now(),
        dashboards=[{"name": d.name, "title": d.title, "file": d.file} for d in dashboards],
        files=files,
    )
    info = {key: info[key] for key in ORDER if key in info} | {k: v for k, v in info.items() if k not in ORDER}
    (partial / FILE).write_text(json.dumps(info, indent=2) + "\n")
    if folder.exists():
        shutil.rmtree(folder)
    partial.rename(folder)
    return info


def _plain(name: object) -> bool:
    """A relative path inside the bundle: plain parts, no `..`, no links."""
    if not isinstance(name, str) or not name or "\\" in name or name.startswith("/"):
        return False
    parts = PurePosixPath(name).parts
    return all(_PART.match(part) and part not in (".", "..") for part in parts)


def read_bundle(folder: Path, verify: bool = False) -> dict:
    """Reads bundle.json and checks it. A bundle comes from a build of someone
    else's code, so every name must be a plain file inside the folder; `verify`
    also recomputes every sha256."""
    folder = Path(folder)
    path = folder / FILE
    if not path.is_file():
        raise BundleError(f"{folder} isn't a bundle: it has no {FILE}. Make one with ml bundle DIR.")
    try:
        info = json.loads(path.read_text())
    except json.JSONDecodeError as error:
        raise BundleError(f"{path} isn't valid JSON (line {error.lineno}). Make the bundle again.") from error
    if not isinstance(info, dict):
        raise BundleError(f"{path} isn't a bundle file. Make the bundle again.")
    found = info.get("format")
    if found != FORMAT:
        raise BundleError(
            f"This bundle is format {found if isinstance(found, int) else 0}; this ml reads format {FORMAT}. "
            "Build it again with ml 0.2.0 or later."
        )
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
    root = folder.resolve()
    for name, facts in files.items():
        if not _plain(name):
            raise BundleError(f"{FILE}: {name} isn't a plain file name. Make the bundle again.")
        file = folder / name
        if file.is_symlink() or not file.is_file() or root not in file.resolve().parents:
            raise BundleError(f"{FILE}: {name} is missing. Upload it again.")
        if not isinstance(facts, dict) or file.stat().st_size != facts.get("bytes"):
            raise BundleError(f"{FILE}: {name} doesn't match its size. Upload it again.")
        if verify and _sha256(file) != facts.get("sha256"):
            raise BundleError(f"{FILE}: {name} doesn't match its sha256. Upload it again.")
    return info


def _version(text: object) -> tuple[int, int] | None:
    match = re.match(r"^(\d+)\.(\d+)", str(text or ""))
    return (int(match.group(1)), int(match.group(2))) if match else None


def check_compatible(info: dict) -> None:
    """Refuses a bundle this ml can't serve: another format, or a newer ml."""
    if info.get("format") != FORMAT:
        found = info.get("format")
        raise BundleError(
            f"This bundle is format {found if isinstance(found, int) else 0}; this ml reads format {FORMAT}. "
            "Build it again with ml 0.2.0 or later."
        )
    made, ours = _version(info.get("ml_version")), _version(__version__)
    if made is not None and ours is not None and made > ours:
        raise BundleError(f"This bundle was made by ml {info.get('ml_version')}; this is ml {__version__}. Upgrade ml to serve it.")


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
    if tuple(x.upper() for x in built) != tuple(str(x).upper() for x in serves):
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
