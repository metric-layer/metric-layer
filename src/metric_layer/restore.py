"""`ml bundle --restore DIR`: a bundle as this project's current build (contract Part 11,
D29.7; track PP-steps).

The cloud's runner restores the build an environment serves before a job whose steps need
one (`jobs.effects(...).needs_build`: tests, snapshots of models, partial builds on
DuckDB, exports), and a pull request's preview restores its base's build (D27.6).

It reads the bundle with `read_bundle(verify=True)`, checks that this ml can serve it, that
it is a build of this project for a target of the same type (on Snowflake, the same
account, database and schema), then puts its files in place by copy and swap, under the
project lock, as a build would: the warehouse file (DuckDB), the metrics, lineage.json,
catalog.json and react/ when the bundle has them, dbt's manifest (as the target's
dbt_manifest.json and as data/state/manifest.json, which state: selectors compare with),
and a build.json made from bundle.json plus `restored_from`. Files of an earlier build the
bundle doesn't have go, so nothing of another build is served beside this one.
"""

from __future__ import annotations

import hashlib
import json
import shutil
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .files import ProjectError

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target

FOLDER = "restore"  # target.building/restore/: the staged files, next to where they go


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _build_info(project: Project, target: Target, folder: Path, info: dict) -> dict:
    """build.json for the restored build: bundle.json's facts, the dashboards and the
    files ml bundle compares with (so the same files bundle again), and where it came
    from."""
    from . import buildinfo
    from .bundle import CATALOG_FILE, DASHBOARDS, FORMATS, QUERIES
    from .workspace import FileStore

    built = {key: value for key, value in info.items() if key not in ("format", "files", "bundled_at")}
    built["target"] = {"name": target.name, "type": target.type, "label": target.label}
    dashboards, packed = [], FileStore(folder / DASHBOARDS)
    for entry in info.get("dashboards") or []:
        file = packed.path(Path(str(entry.get("file"))).stem)
        dashboards.append({**entry, "sha256": _sha256(file)} if file and file.is_file() else dict(entry))
    built["dashboards"] = dashboards
    checked = {}
    for name in info.get("files") or {}:
        if name == FORMATS:
            checked[buildinfo.relative(project, project.formats_file)] = _sha256(folder / name)
        elif name == CATALOG_FILE:
            checked[buildinfo.relative(project, project.catalog_file)] = _sha256(folder / name)
        elif name.startswith(f"{QUERIES}/"):
            checked[buildinfo.relative(project, project.queries / Path(name).name)] = _sha256(folder / name)
    built["checked"] = checked
    built.setdefault("steps", [])
    built["restored_from"] = {"bundled_at": info.get("bundled_at"), "git": info.get("git")}
    return built


def restore(project: Project, folder: Path, target: Target | None = None) -> dict:
    """Makes the bundle in `folder` this project's current build for `target` (the
    default target when None). Returns bundle.json. Takes the project lock."""
    from .bundle import (
        CATALOG,
        DBT_MANIFEST,
        LINEAGE,
        MANIFEST,
        REACT,
        BundleError,
        check_compatible,
        check_target,
        read_bundle,
    )
    from . import buildinfo
    from .lock import project_lock
    from .warehouse import swap, wal_message, wal_of

    folder = Path(folder)
    target = target or project.target()
    info = read_bundle(folder, verify=True)
    check_compatible(info)
    built_for = str(info.get("project") or "")
    if built_for != project.name:
        raise BundleError(f"This bundle is a build of {built_for[:80]}; this project is {project.name}. "
                          "Restore a bundle of this project.")
    kind = (info.get("warehouse") or {}).get("type")
    if kind == "dbt_cloud" or target.type == "dbt_cloud":
        raise BundleError("ml bundle --restore restores warehouse builds; a dbt Cloud environment syncs again instead.")
    if kind != target.type:
        raise BundleError(f"This bundle was built for a {kind} target; {target.name} is a {target.type} target.")
    if kind == "snowflake":
        from .targets import builder_settings

        check_target(info, builder_settings(target))
    if kind == "duckdb":
        name = str((info.get("warehouse") or {}).get("file") or "")
        if name != target.path.name:  # DuckDB names the catalog after the file, and compiled SQL uses it
            raise BundleError(f"This bundle's warehouse is {name}; target {target.name} builds {target.path.name}. "
                              "Make the warehouse paths match, or rebuild.")
    files = info.get("files") or {}
    with project_lock(project, "ml bundle --restore"):
        if kind == "duckdb" and wal_of(target.path).exists():  # DuckDB would replay it into the restored file
            raise ProjectError(wal_message(project, target.path, "Restoring would leave that file's changes behind, so "))
        stage = target.building / FOLDER
        kept = sorted(stage.glob("*.previous")) if stage.is_dir() else []
        if kept:  # a restore whose swap couldn't undo left the only copy of an old file here
            raise ProjectError(f"{buildinfo.relative(project, kept[0])} is the only copy of a file an earlier restore "
                               "couldn't put back. Copy it back by hand (or delete it if the file it replaced is right), "
                               "then restore again.")
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir(parents=True)
        try:
            moves: list[tuple[Path, Path]] = []

            def staged(name: str, destination: Path) -> None:
                source = folder / name
                copy = stage / name.replace("/", "__")
                if source.is_dir():
                    shutil.copytree(source, copy)
                else:
                    shutil.copy2(source, copy)
                moves.append((copy, destination))

            if kind == "duckdb":
                staged(target.path.name, target.path)
            staged(MANIFEST, target.manifest)
            optional = {LINEAGE: target.folder / "lineage.json", CATALOG: target.folder / "catalog.json"}
            for name, destination in optional.items():
                if name in files:
                    staged(name, destination)
            if any(name.startswith(f"{REACT}/") for name in files):
                staged(REACT, target.folder / REACT)
            state = project.data / "state" / "manifest.json"
            if DBT_MANIFEST in files:
                staged(DBT_MANIFEST, target.dbt_manifest)
                copy = stage / "state_manifest.json"
                shutil.copy2(folder / DBT_MANIFEST, copy)
                moves.append((copy, state))
            build_json = stage / "build.json"
            build_json.write_text(json.dumps(_build_info(project, target, folder, info), indent=2),
                                  encoding="utf-8", newline="\n")
            moves.append((build_json, target.build_info))
            swap(moves)  # all or nothing; it raises ProjectError when it can't
        except OSError as error:
            where = f": {error.filename}" if getattr(error, "filename", None) else ""
            raise ProjectError(f"The bundle couldn't be restored ({error.strerror or error}{where}). "
                               "Nothing was changed.") from None
        finally:
            _clear(stage)
        # What an earlier build left that this one doesn't have
        stale = [path for name, path in optional.items() if name not in files]
        stale += [target.folder / REACT] if not any(n.startswith(f"{REACT}/") for n in files) else []
        stale += [target.dbt_manifest, state] if DBT_MANIFEST not in files else []
        left = []
        for path in stale:
            try:
                if path.is_dir():
                    shutil.rmtree(path)
                else:
                    path.unlink(missing_ok=True)
            except OSError:
                left.append(buildinfo.relative(project, path))
        if left:
            raise ProjectError(f"The bundle was restored, but {', '.join(left)} from an earlier build couldn't be "
                               "removed. Delete it by hand: the restored build doesn't have it.")
    return info


def _clear(stage: Path) -> None:
    """Removes the staged files. A swap that couldn't undo leaves the only copy of an old
    file there, as NAME.previous, and names it: those stay for whoever puts them back."""
    if not stage.is_dir():
        return
    if not any(stage.glob("*.previous")):
        shutil.rmtree(stage, ignore_errors=True)
        return
    for path in stage.iterdir():
        if path.name.endswith(".previous"):
            continue
        if path.is_dir():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)


def _when(project: Project, text: object) -> str:
    try:
        moment = datetime.fromisoformat(str(text))
    except ValueError:
        return "an earlier build"
    from zoneinfo import ZoneInfo

    local = moment.astimezone(ZoneInfo(project.zone()))
    return f"{local.day} {local:%b}, {local:%H:%M}"


def run(args: Any) -> None:
    """`ml bundle --restore DIR [--target NAME]`."""
    from . import buildinfo
    from .project import find_project

    project = find_project()
    target = project.target(args.target)
    info = restore(project, Path(args.dir), target)
    git = info.get("git") or {}
    commit = f" ({git.get('repo') or 'git'}@{str(git.get('sha'))[:7]})" if git.get("sha") else ""
    place = buildinfo.relative(project, target.folder)
    print(f"\n  ✓ Restored the build of {_when(project, info.get('built_at'))}{commit} into {place}/.\n")
