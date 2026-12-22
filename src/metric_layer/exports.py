"""Saved-query exports to tables and CSV downloads (contract Part 11, D30).

A stub from F0-seams-11 that keeps today's behaviour: no exports. `ml build` asks
specs() whether an exports step applies and calls run_for_build() (hook 9); a
returned line becomes its own numbered step. PP-export owns this module from that
commit on (extensions.py imports it at start, for its routes).
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterator, Literal

from .files import FileError, ProjectError

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target
    from .warehouse import BuildContext

# Tests of the stub's own behaviour run while this is here; the owning track deletes it
# when it fills the module (F0-seams-11).
STUB = "F0-seams-11"

NAME = re.compile(r"[a-z_][a-z0-9_]{0,62}")  # an export's name and alias (D30.2), matched whole


@dataclass(frozen=True)
class ExportSpec:
    name: str
    saved_query: str
    export_as: Literal["table", "view"]
    schema: str | None  # as the file writes it; None for the target's own schema
    alias: str
    dates: str | None  # config.meta.ml_dates
    file: str  # the saved query's file, as messages name it ("" when unknown)
    line: int  # the export's line in it (0 when unknown)
    label: str | None = None  # the saved query's, for the Exports view
    description: str | None = None
    lines: dict = field(default_factory=dict, compare=False, hash=False)  # name, alias, export_as, schema, ml_dates

    def line_of(self, key: str) -> int:
        """The line of one of the export's settings, else the export's own."""
        return self.lines.get(key) or self.line


def specs(manifest: dict | None, dbt_manifest: dict | None = None, *, project: Project | None = None) -> list[ExportSpec]:
    """The exports the semantic manifest's saved queries ask for, in their order.

    dbt writes less to semantic_manifest.json than D30 needs: no config.meta (so no
    ml_dates), no file, and an export without `schema` gets the target's schema
    filled in. dbt's own manifest.json, when given, adds those: ml_dates, the file,
    and whether `schema` was written (its unrendered_config). With `project`, each
    export's line is read from that file."""
    queries = (manifest or {}).get("saved_queries")
    if not isinstance(queries, list):
        return []
    nodes = _dbt_saved_queries(dbt_manifest)
    files: dict[str, object] = {}  # path -> the loaded file, read once
    found: list[ExportSpec] = []
    for query in queries:
        if not isinstance(query, dict) or not isinstance(query.get("name"), str):
            continue
        name = query["name"]
        node = nodes.get(name)
        meta = _mapping(_mapping(node).get("config")).get("meta")
        dates = _mapping(meta).get("ml_dates")
        written = {str(e.get("name")): _mapping(e.get("unrendered_config"))
                   for e in _mapping(node).get("exports") or [] if isinstance(e, dict)}
        shared = _mapping(_mapping(node).get("config")).get("schema")  # the saved query's own, for all its exports
        path = _mapping(node).get("original_file_path")
        file, loaded = "", None
        if isinstance(path, str) and path and project is not None:
            where = project.pipeline / path
            file = _shown(project, where)
            if file not in files:
                files[file] = _load(where, file)
            loaded = files[file]
        elif isinstance(path, str):
            file = path.replace("\\", "/")
        for export in query.get("exports") or []:
            if not isinstance(export, dict):
                continue
            config = _mapping(export.get("config"))
            export_name = str(export.get("name") or "")
            lines = _export_lines(loaded, name, export_name)
            if node is not None:  # what the files wrote; without it, an unset schema is the target's own
                schema = written.get(export_name, {}).get("schema") or shared
            else:
                schema = config.get("schema_name")
            found.append(ExportSpec(
                name=export_name,
                saved_query=name,
                export_as="view" if config.get("export_as") == "view" else "table",
                schema=str(schema) if isinstance(schema, str) and schema else None,
                alias=str(config.get("alias") or export_name),
                dates=dates if isinstance(dates, str) and dates.strip() else None,
                file=file,
                line=lines.get("name", 0),
                label=query.get("label") if isinstance(query.get("label"), str) else None,
                description=query.get("description") if isinstance(query.get("description"), str) else None,
                lines=lines,
            ))
    return found


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _dbt_saved_queries(dbt_manifest: dict | None) -> dict[str, dict]:
    """dbt's manifest.json saved_queries, by name (its keys are unique ids)."""
    nodes = _mapping(_mapping(dbt_manifest).get("saved_queries"))
    return {node["name"]: node for node in nodes.values() if isinstance(node, dict) and isinstance(node.get("name"), str)}


def _shown(project: Project, path: Path) -> str:
    """A path for a message: a file in a part from another repository by that
    repository (D21.5), any other relative to the project, with / (rule 17)."""
    from . import buildinfo

    if project.parts:
        from . import parts

        return parts.display(path, project)
    return buildinfo.relative(project, path)


def _load(path: Path, file: str) -> object:
    """A YAML file with its lines, or None when it can't be read (dbt read it, so that's rare)."""
    from .files import load_yaml

    try:
        return load_yaml(path.read_text(encoding="utf-8"), file)
    except (OSError, UnicodeDecodeError, FileError):
        return None


def _export_lines(loaded: object, query: str, export: str) -> dict[str, int]:
    """The lines of an export in its file: its `- name:`, and its config's alias,
    export_as and schema; with the saved query's config.meta.ml_dates. {} when the
    file or the export isn't found."""
    from .files import line_of, lines_of

    for each in _mapping(loaded).get("saved_queries") or []:
        if not isinstance(each, dict) or each.get("name") != query:
            continue
        found = {}
        meta = _mapping(_mapping(each.get("config")).get("meta"))
        if "ml_dates" in lines_of(meta):
            found["ml_dates"] = line_of(meta, "ml_dates")
        for item in each.get("exports") or []:
            if isinstance(item, dict) and item.get("name") == export:
                found["name"] = line_of(item, "name")
                config = _mapping(item.get("config"))
                for key in ("alias", "export_as", "schema"):
                    if key in lines_of(config):
                        found[key] = line_of(config, key)
                return found
        found["name"] = line_of(each, "name")
        return found
    return {}


# ---- where an export lands, and what is refused before anything is written ---------------------


def final_schema(spec: ExportSpec, target: Target) -> str:
    """Where an export lands, as served (D30.2): without `schema`, the target's own
    (main on DuckDB, <SCHEMA> on Snowflake); with `schema: x`, DuckDB's x or Snowflake's
    <SCHEMA>_X, so environments never overwrite each other's exports (U71)."""
    if target.type == "snowflake":
        from .targets import schema_names

        names = schema_names(target)
        return names.custom(spec.schema.upper()) if spec.schema else names.main
    return spec.schema or "main"


def final_table(spec: ExportSpec, target: Target) -> str:
    return spec.alias.upper() if target.type == "snowflake" else spec.alias


def relation(spec: ExportSpec, target: Target) -> str:
    """exports.kpis_weekly; ML_PROD_EXPORTS.KPIS_WEEKLY on Snowflake."""
    return f"{final_schema(spec, target)}.{final_table(spec, target)}"


NAME_RULE = "Use lowercase letters, digits and _, starting with a letter or _, at most 63 characters."


def problems(found: list[ExportSpec], dbt_manifest: dict | None, target: Target) -> list[FileError]:
    """What D30.2 refuses before anything is written, each at its file and line: names
    and aliases, ml_dates that isn't a range, two exports writing one relation, and an
    export writing a relation that a dbt model, seed or snapshot already uses."""
    from . import ranges

    errors: list[FileError] = []
    taken = _dbt_relations(dbt_manifest, target)
    writes: dict[tuple[str, str], ExportSpec] = {}
    for spec in found:
        bad = len(errors)
        if not NAME.fullmatch(spec.name):
            errors.append(FileError(spec.file, spec.line, f"{spec.name or '(empty)'} can't be an export's name. {NAME_RULE}"))
        if not NAME.fullmatch(spec.alias):
            errors.append(FileError(spec.file, spec.line_of("alias"), f"{spec.alias} can't be an export's alias. {NAME_RULE}"))
        if spec.schema is not None and not NAME.fullmatch(spec.schema):
            errors.append(FileError(spec.file, spec.line_of("schema"), f"{spec.schema} can't be an export's schema. {NAME_RULE}"))
        if spec.dates is not None:
            try:
                ranges.parse(spec.dates)
            except ProjectError as error:
                errors.append(FileError(spec.file, spec.line_of("ml_dates"), f"ml_dates: {error}"))
        if len(errors) > bad:
            continue  # its relation can't be named
        key = (final_schema(spec, target).lower(), final_table(spec, target).lower())
        where = relation(spec, target)
        if key in writes:
            errors.append(FileError(spec.file, spec.line_of("alias"), f"{spec.name} would write {where}, which the export "
                                                                       f"{writes[key].name} already writes. Give it another alias."))
        elif key in taken:
            kind, owner = taken[key]
            errors.append(FileError(spec.file, spec.line_of("alias"), f"{spec.name} would write {where}, which the {kind} "
                                                                       f"{owner} already uses. Give it another alias."))
        writes.setdefault(key, spec)
    return errors


def _dbt_relations(dbt_manifest: dict | None, target: Target) -> dict[tuple[str, str], tuple[str, str]]:
    """(schema, name) in lower case -> (kind, node name) for each relation dbt's models,
    seeds and snapshots write. An all-or-nothing Snowflake build's manifest names its
    copies; each counts as the final schema it stands for."""
    names = None
    if target.type == "snowflake":
        from .targets import schema_names

        try:
            names = schema_names(target)
        except ProjectError:
            names = None
    found: dict[tuple[str, str], tuple[str, str]] = {}
    for node in _mapping(_mapping(dbt_manifest).get("nodes")).values():
        if not isinstance(node, dict) or node.get("resource_type") not in ("model", "seed", "snapshot"):
            continue
        if _mapping(node.get("config")).get("materialized") == "ephemeral":
            continue
        schema, name = node.get("schema"), node.get("alias") or node.get("name")
        if not isinstance(schema, str) or not isinstance(name, str):
            continue
        if names is not None:
            schema = names.final(schema)
        found.setdefault((schema.lower(), name.lower()), (str(node["resource_type"]), str(node.get("name") or name)))
    return found



def run_for_build(project: Project, target: Target, ctx: BuildContext, engine: Any, say: Callable[[str], None]) -> str | None:
    """Writes each export's table into the build (hook 9): the step's line, or None."""
    return None


def run(args: Any) -> None:
    raise ProjectError("ml export isn't built yet in this branch.")


def list_exports(ws: Any) -> dict:
    return {"exports": []}


def stream_csv(ws: Any, name: str, limits: Any) -> Iterator[bytes]:
    raise ProjectError("Exports aren't built yet in this branch.")


def check(project: Project) -> list[FileError]:
    """For ml check: the exports of the last build of the project's default target,
    checked as a build checks them before it writes (D30.2). Nothing to check before
    the first build."""
    target = project.target()
    semantic, dbt = _read_json(target.manifest), _read_json(target.dbt_manifest)
    if semantic is None:
        return []
    return problems(specs(semantic, dbt, project=project), dbt, target)


def _read_json(path: Path) -> dict | None:
    import json

    try:
        found = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return found if isinstance(found, dict) else None
