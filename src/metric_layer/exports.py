"""Saved-query exports to tables and CSV downloads (contract Part 11, D30).

A dbt saved query with an `exports:` block becomes a table or view in the warehouse
at every build (hook 9, after the check and before the swap), and again with
`ml export` on the current build; ml runs it through the same engine as every
metric. GET /exports lists what the served build wrote, and GET
/exports/{name}.csv streams one as CSV (registered at start, extensions.py).
"""

from __future__ import annotations

import functools
import json
import logging
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from .files import FileError, ProjectError, suggestion

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target
    from .warehouse import BuildContext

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
# Schemas ml keeps its own tables in (D23's names): predictions and @model output, snapshots, and
# ingestion's raw data. An export's `schema:` may not name one, nor carry __ml, the mark of
# ml's copies (<S>__ML_B…, __ML_DEV, __ML_PREV).
OWN_SCHEMAS = ("predictions", "snapshots", "raw")
OWN_MARK = "__ml"


def usable_schema(schema: str | None) -> bool:
    """Whether an export may name this `schema:` (None: the target's own). PP-swap's
    prepare plans a copy only for these."""
    if schema is None:
        return True
    lower = schema.lower()
    return (bool(NAME.fullmatch(schema)) and lower not in OWN_SCHEMAS and not lower.startswith("raw_")
            and OWN_MARK not in lower)


def problems(found: list[ExportSpec], dbt_manifest: dict | None, target: Target) -> list[ProjectError]:
    """What D30.2 refuses before anything is written, each at its file and line: names
    and aliases (one name per export; no word Snowflake reserves for a table, so a
    project that builds locally builds there too), a schema ml keeps its own tables in,
    ml_dates that isn't a range, two exports writing one relation, and an export writing
    a relation that a dbt model, seed, snapshot or source in the warehouse already uses."""
    from . import ranges
    from .warehouse import _RESERVED

    errors: list[ProjectError] = []
    taken = _dbt_relations(dbt_manifest, target)
    writes: dict[tuple[str, str], ExportSpec] = {}
    named: dict[str, ExportSpec] = {}
    for spec in found:
        bad = len(errors)
        if not NAME.fullmatch(spec.name):
            errors.append(_error(spec, "name", f"{spec.name or '(empty)'} can't be an export's name. {NAME_RULE}"))
        elif spec.name in named:  # the name is its key: the download's path, build.json, ml export NAME
            other = named[spec.name]
            errors.append(_error(spec, "name", f"{spec.name} is already the name of an export of "
                                               f"{other.saved_query}. Give this one another name."))
        named.setdefault(spec.name, spec)
        if not NAME.fullmatch(spec.alias):
            errors.append(_error(spec, "alias", f"{spec.alias} can't be an export's alias. {NAME_RULE}"))
        elif spec.alias.upper() in _RESERVED or OWN_MARK in spec.alias.lower():
            why = "Snowflake reserves the word" if spec.alias.upper() in _RESERVED else "ml names its own tables with __ml"
            errors.append(_error(spec, "alias", f"{spec.alias} can't name an export's table: {why}. "
                                                "Give it another alias."))
        if spec.schema is not None and not NAME.fullmatch(spec.schema):
            errors.append(_error(spec, "schema", f"{spec.schema} can't be an export's schema. {NAME_RULE}"))
        elif not usable_schema(spec.schema):
            errors.append(_error(spec, "schema", f"{spec.schema} can't be an export's schema: ml keeps its own "
                                                 f"tables in {final_schema(spec, target)}. Use another schema, like "
                                                 "exports."))
        if spec.dates is not None:
            try:
                ranges.parse(spec.dates)
            except ProjectError as error:
                errors.append(_error(spec, "ml_dates", f"ml_dates: {error}"))
        if len(errors) > bad:
            continue  # its relation can't be named
        key = (final_schema(spec, target).lower(), final_table(spec, target).lower())
        where = relation(spec, target)
        if key in writes:
            errors.append(_error(spec, "alias", f"{spec.name} would write {where}, which the export "
                                                f"{writes[key].name} already writes. Give it another alias."))
        elif key in taken:
            kind, owner = taken[key]
            errors.append(_error(spec, "alias", f"{spec.name} would write {where}, which the {kind} "
                                                f"{owner} already uses. Give it another alias."))
        writes.setdefault(key, spec)
    return errors


def _error(spec: ExportSpec, key: str, message: str) -> ProjectError:
    """A refusal at the export's file and the line of one of its settings; a plain
    sentence when the file isn't known (a manifest from without dbt's)."""
    line = spec.line_of(key)
    if spec.file and line:
        return FileError(spec.file, line, message)
    return ProjectError(f"{spec.file}: {message}" if spec.file else message)


def _dbt_relations(dbt_manifest: dict | None, target: Target) -> dict[tuple[str, str], tuple[str, str]]:
    """(schema, name) in lower case -> (kind, node name) for each relation dbt's models,
    seeds and snapshots write, and each source in the warehouse's own database (a
    DuckDB project's raw data lives in another file). An all-or-nothing Snowflake
    build's manifest names its copies; each counts as the final schema it stands for."""
    names = None
    if target.type == "snowflake":
        from .targets import schema_names

        try:
            names = schema_names(target)
        except ProjectError:
            names = None
        database = str(target.settings.get("database") or "")
    else:
        database = target.path.stem if target.path is not None else ""
    found: dict[tuple[str, str], tuple[str, str]] = {}
    nodes = [n for n in _mapping(_mapping(dbt_manifest).get("nodes")).values() if isinstance(n, dict)
             and n.get("resource_type") in ("model", "seed", "snapshot")
             and _mapping(n.get("config")).get("materialized") != "ephemeral"]
    sources = [n for n in _mapping(_mapping(dbt_manifest).get("sources")).values() if isinstance(n, dict)
               and not (database and isinstance(n.get("database"), str) and n["database"].lower() != database.lower())]
    for node in nodes + sources:
        kind = str(node.get("resource_type") or "source")
        schema = node.get("schema")
        name = node.get("identifier") or node.get("name") if kind == "source" else node.get("alias") or node.get("name")
        if not isinstance(schema, str) or not isinstance(name, str):
            continue
        if names is not None:
            schema = names.final(schema)
        owner = f"{node.get('source_name')}.{node.get('name')}" if kind == "source" else str(node.get("name") or name)
        found.setdefault((schema.lower(), name.lower()), (kind, owner))
    return found


# ---- writing them: the build's step and ml export --------------------------------------------------


@dataclass
class _Planned:
    """One export, planned before anything is written: its request, its dates, how
    many requests it runs as, and the one statement that makes it in the warehouse
    (None when ml joins the parts itself). `probe` is that statement over this
    build's data (a view on an all-or-nothing Snowflake build names the final
    schemas instead); `order` is engine.query's column order."""

    spec: ExportSpec
    metrics: list[str]
    group_by: list[str]
    options: dict
    dates: dict | None
    parts: int
    sql: str | None
    probe: str | None = None
    order: tuple[str, ...] = ()


def run_for_build(project: Project, target: Target, ctx: BuildContext, engine: Any, say: Callable[[str], None]) -> str | None:
    """Hook 9 (D30.2): writes every export into the build, after the check (and
    --test's tests) and before the swap, so an export is part of the same
    all-or-nothing build: DuckDB writes into the building file, Snowflake into the
    build's schemas. `engine` reads this build. Returns the step's line ("1 table:
    exports.kpis_weekly (65 rows)"), or None for a project without exports."""
    # A dbt project people already had: the metrics this build kept, without the ones that don't
    # work (existing.settle_metrics), which --test's dbt has written back since.
    semantic = _read_json(ctx.manifest if project.adopted else project.dbt_manifest)
    dbt_manifest = _read_json(project.dbt_target / "manifest.json")
    found = specs(semantic, dbt_manifest, project=project)
    if not found:
        return None
    if dbt_manifest is None:  # dbt build always writes it; without it an unset schema can't be told apart
        raise ProjectError("dbt didn't write pipeline/target/manifest.json, which exports read. Build again.")
    if not project.adopted:
        _refuse(problems(found, dbt_manifest, target))
    views = None
    if getattr(ctx, "atomic", False) and any(spec.export_as == "view" for spec in found):
        from .engine import Engine

        # A view keeps its SQL, so it names the final schemas (D23's rewritten manifest, which
        # build.py wrote before this step): it stays right after the swap.
        views = Engine(ctx.manifest, ctx.warehouse())
    if project.adopted:
        planned = _plan_theirs(found, semantic, dbt_manifest, target, engine, views, ctx, project, say)
    else:
        planned = _plan_all(found, semantic, engine, views, today=ctx.today, zone=ctx.timezone, calendar=project.calendar)
    written = [_write(ctx, target, item, engine) for item in planned]
    ctx.exports.extend(written)
    return _step_line(written) if written else None


def _plan_theirs(found: list[ExportSpec], semantic: dict | None, dbt_manifest: dict, target: Target, engine: Any, views: Any,
                 ctx: BuildContext, project: Project, say: Callable[[str], None]) -> list[_Planned]:
    """The exports of a dbt project people already had (`ml init`): one ml can't write is left
    out, by name, rather than failing a build of everything else."""
    planned, kept = [], []
    for spec in found:
        try:
            _refuse(problems([*kept, spec], dbt_manifest, target))
            planned += _plan_all([spec], semantic, engine, views, today=ctx.today, zone=ctx.timezone, calendar=project.calendar)
        except ProjectError as error:
            say(f"  ! the export {spec.name} is left out: {str(getattr(error, 'message', error)).splitlines()[0]}")
            continue
        kept.append(spec)
    return planned


def _refuse(errors: list[ProjectError]) -> None:
    if errors:
        raise errors[0]


def _plan_all(found: list[ExportSpec], semantic: dict | None, engine: Any, views: Any, *, today: date, zone: str,
              calendar: Any) -> list[_Planned]:
    """Every export planned, and refused when it can't be written, before the first is."""
    from .calendar import now

    queries = {q["name"]: q for q in _mapping(semantic).get("saved_queries") or []
               if isinstance(q, dict) and isinstance(q.get("name"), str)}
    moment = now(zone)
    return [_plan(spec, queries.get(spec.saved_query) or {}, engine, views, today, moment, calendar) for spec in found]


def _plan(spec: ExportSpec, query: dict, engine: Any, views: Any, today: date, moment: Any, calendar: Any) -> _Planned:
    from . import ranges

    dates, start, end = None, None, None
    if spec.dates:  # ml's one addition (D30.2): resolved on the build's today, an exact day filter
        try:
            found = ranges.resolve(spec.dates, today, now=moment, calendar=calendar)
        except ProjectError as error:
            raise _error(spec, "ml_dates", f"ml_dates: {error}") from None
        start, end = found.start, found.end
        dates = {"phrase": spec.dates, "start": _iso(start), "end": _iso(end)}
    metrics, group_by, options = _request(query, start, end)
    sql = probe = None
    try:
        plan = engine.plan(metrics, group_by, **options)
        if not plan.merged:  # one MetricFlow request: written inside the warehouse, no rows through Python
            sql = probe = _as_served(engine.compile(metrics, group_by, **options), plan)
            if views is not None and spec.export_as == "view":
                sql = _as_served(views.compile(metrics, group_by, **options), plan)
    except ProjectError as error:
        raise _error(spec, "name", f"{spec.name}: {error}") from None
    if sql is None and spec.export_as == "view":
        raise _error(spec, "export_as", _split_message(spec, plan))
    return _Planned(spec, metrics, group_by, options, dates, len(plan.parts), sql, probe,
                    (*plan.group_by, *plan.metrics))


def _iso(day: date | None) -> str | None:
    return day.isoformat() if day is not None else None


# dbt's object syntax in a saved query's group_by and order_by
_OBJECT = re.compile(
    r"^\s*(?:Metric|Dimension|TimeDimension|Entity)\(\s*'([^']+)'\s*(?:,\s*'([^']+)'\s*)?\)"
    r"(?:\.grain\(\s*'([^']+)'\s*\))?(?:\.descending\(\s*(True|False)\s*\))?\s*\Z")


def _name(text: object) -> tuple[str, bool]:
    """A group_by or order_by item as the planner names it, and whether it sorts
    descending: TimeDimension('metric_time', 'week') -> metric_time__week,
    Dimension('brand__name') -> brand__name, Metric('spend').descending(True) ->
    spend, descending. A plain name stays ("-spend" sorts descending)."""
    found = _OBJECT.match(str(text))
    if found is None:
        name = str(text).strip()
        return (name[1:], True) if name.startswith("-") else (name, False)
    grain = found[2] or found[3]
    return (f"{found[1]}__{grain}" if grain else found[1]), found[4] == "True"


def _request(query: dict, start: date | None, end: date | None) -> tuple[list[str], list[str], dict]:
    """The engine request a saved query asks for, as P7-api's run_saved_query builds
    it (sqlblocks, 2.4.10): its metrics, group_by and where, order_by and limit, with
    ml_dates' days as start and end. Exports use P7-api's function itself once it is
    on main; until then this reads the same semantic manifest the same way. dbt's
    order_by objects (Metric('spend').descending(True)) become the planner's names."""
    params = _mapping(query.get("query_params"))
    metrics = [str(m) for m in params.get("metrics") or []]
    group_by = [_name(g)[0] for g in params.get("group_by") or []]
    where = params.get("where")
    filters = where.get("where_filters") if isinstance(where, dict) else where
    clauses = [str(f.get("where_sql_template") if isinstance(f, dict) else f) for f in filters or []]
    options: dict[str, Any] = {"start": start, "end": end, "where": clauses, "time": "metric_time"}
    order = [("-" if descending else "") + name for name, descending in (_name(o) for o in params.get("order_by") or [])]
    # Without an order of its own, rows go by the group-by columns, time first as listed: a table
    # (and its download) reads in that order on DuckDB, and a split one is sorted the same way.
    options["order_by"] = order or list(group_by)
    limit = params.get("limit")
    if isinstance(limit, int) and not isinstance(limit, bool):
        options["limit"] = limit
    return metrics, group_by, options


def _as_served(sql: str, plan: Any) -> str:
    """One request's statement, cut as engine.query cuts its rows: periods that start
    after the range's last day go (engine._within: a week stored by week, shown by
    month), and limit 0 means no rows (MetricFlow reads it as no limit). The names
    are result columns the planner checked, unquoted like the engine's own wrapper."""
    from .ranges import GRAINS

    if plan.end is not None:
        columns = [c for c in plan.group_by if c.rpartition("__")[0] == plan.time and c.rpartition("__")[2] in GRAINS]
        if columns:
            kept = " and ".join(f"({c} is null or cast({c} as date) <= date '{plan.end.isoformat()}')" for c in columns)
            sql = f"select * from (\n{sql}\n) in_range\nwhere {kept}"
    if plan.limit == 0:
        sql = f"select * from (\n{sql}\n) limited\nlimit 0"
    return sql


GRAIN_ORDER = ("hour", "day", "week", "month", "quarter", "year")
GRAIN_WORDS = {"hour": "hourly", "day": "daily", "week": "weekly", "month": "monthly", "quarter": "quarterly",
               "year": "yearly"}
MAX_JOINED_ROWS = 1_000_000  # D30.2: a split export, joined by ml and written through write_table


def _split_message(spec: ExportSpec, plan: Any) -> str:
    """Why a view can't hold this saved query: ml joins or cuts its rows itself."""
    grains = sorted({p.grain for p in plan.parts if p.grain},
                    key=lambda g: GRAIN_ORDER.index(g) if g in GRAIN_ORDER else len(GRAIN_ORDER))
    if len(plan.parts) > 1 and len(grains) > 1:
        how = f"mixes {_and([GRAIN_WORDS.get(g, g) for g in grains])} metrics"
    elif len(plan.parts) > 1:
        how = f"runs as {_number(len(plan.parts))} queries that ml joins"
    else:
        how = "has a running total that ml cuts to its data"
    return f"{spec.saved_query} {how}, so it can't be a view. Use export_as: table."


def _too_big(spec: ExportSpec, rows: int, parts: int) -> str:
    what = (f"An export that joins {_number(parts)} queries" if parts > 1
            else "An export with a running total that ml cuts to its data")
    return f"{spec.name} would have {rows:,} rows. {what} can hold at most {MAX_JOINED_ROWS:,}."


def _number(count: int) -> str:
    return {2: "two", 3: "three", 4: "four", 5: "five", 6: "six"}.get(count, f"{count:,}")


def _and(words: list[str]) -> str:
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def _plural(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def _write(ctx: BuildContext, target: Target, item: _Planned, engine: Any) -> dict:
    """Writes one export and returns its entry for build.json (D30.3)."""
    from .warehouse import DatabaseError

    spec = item.spec
    final, table = final_schema(spec, target), final_table(spec, target)
    try:
        if item.sql is not None:
            database, schema = _location(ctx, target, final)
            where = ".".join(_ident(target, part) for part in (database, schema, table) if part)
            warehouse = ctx.warehouse()
            # MetricFlow's columns, put in engine.query's order (group-by columns, then metrics),
            # read from this build's data: a view's final names may not hold this build yet.
            found = [str(c) for c in warehouse.query(f"select * from (\n{item.probe}\n) probe limit 0").columns]
            columns, sql = _in_order(item.sql, item.order, found)
            grants = " copy grants" if target.type == "snowflake" else ""

            def write() -> None:
                _make_room(ctx, target, database, schema, table, spec.export_as)
                _execute(ctx, target, f"create or replace {spec.export_as} {where}{grants} as\n{sql}")

            _wrote(ctx, write)
            rows = None if spec.export_as == "view" else int(warehouse.query(f"select count(*) as n from {where}").iloc[0, 0])
        else:  # ml joins the parts: a frame, written like a prediction (2.9)
            frame = engine.query(item.metrics, item.group_by, **item.options)
            if len(frame) > MAX_JOINED_ROWS:
                raise _error(spec, "name", _too_big(spec, len(frame), item.parts))
            database, schema = _location(ctx, target, final)
            _wrote(ctx, lambda: _make_room(ctx, target, database, schema, table, "table"))
            ctx.write_table(final, table, frame)
            rows, columns = len(frame), [str(c) for c in frame.columns]
    except DatabaseError as error:
        first = next((line.strip() for line in str(error).splitlines() if line.strip()), type(error).__name__)
        raise _error(spec, "name", f"{spec.name} couldn't be written to {final}.{table}: {first[:300]}") from None
    return {"name": spec.name, "saved_query": spec.saved_query, "as": spec.export_as, "schema": final,
            "relation": f"{final}.{table}", "rows": rows, "columns": columns, "dates": item.dates,
            "label": spec.label, "description": spec.description}


def _location(ctx: BuildContext, target: Target, final: str) -> tuple[str | None, str]:
    """Where this run writes an export of the schema `final`, made if missing:
    (None, the schema) in DuckDB's building file; on Snowflake (database, the schema's
    copy) in an all-or-nothing build (made if no earlier step planned it), else
    (database, the schema itself)."""
    if target.type == "snowflake":
        schema = ctx.schema_for(final)
        database = str(ctx.settings.database).upper()
        if not getattr(ctx, "atomic", False):  # in place: the schema may not be there yet
            _execute(ctx, target, f"create schema if not exists {database}.{schema}")
        return database, schema
    _execute(ctx, target, f"create schema if not exists {_quoted(final)}")
    return None, final


def _ident(target: Target, name: str) -> str:
    """DuckDB's names quoted; Snowflake's upper case and checked (NAME, OWN_SCHEMAS)."""
    return name if target.type == "snowflake" else _quoted(name)


def _quoted(name: str) -> str:
    return '"' + str(name).replace('"', '""') + '"'


def _make_room(ctx: BuildContext, target: Target, database: str | None, schema: str, table: str, kind: str) -> None:
    """Neither DuckDB nor Snowflake replaces a view with a table, or a table with a
    view: an export that changed export_as drops what the last build made first, as
    dbt's materializations do. In an all-or-nothing build that is the copy."""
    if target.type == "snowflake":
        sql = f"select table_type from {database}.information_schema.tables where table_schema = ? and table_name = ?"
    else:
        sql = ("select table_type from information_schema.tables where table_catalog = current_database() "
               "and table_schema = ? and table_name = ?")
    found = ctx.warehouse().query(sql, [schema, table])
    kinds = {str(value).upper() for value in found.iloc[:, 0]} if len(found) else set()
    where = ".".join(_ident(target, part) for part in (database, schema, table) if part)
    if kind == "table" and "VIEW" in kinds:
        _execute(ctx, target, f"drop view {where}")
    elif kind == "view" and "BASE TABLE" in kinds:
        _execute(ctx, target, f"drop table {where}")


def _in_order(sql: str, order: tuple[str, ...], found: list[str]) -> tuple[list[str], str]:
    """The columns in engine.query's order (the group-by columns, then the metrics, then
    any other MetricFlow added) and the statement that selects them so."""
    from .planner import is_name

    lower = {column.lower(): column for column in found}
    wanted = [lower[name.lower()] for name in order if name.lower() in lower]
    columns = wanted + [column for column in found if column not in wanted]
    if columns == found or not all(is_name(column) for column in columns):
        return found, sql
    return columns, f"select {', '.join(columns)} from (\n{sql}\n) in_order"


def _execute(ctx: BuildContext, target: Target, statement: str) -> None:
    warehouse = ctx.warehouse()
    if target.type == "snowflake":
        warehouse.statements().execute(statement)
        return
    with warehouse.cursor() as cursor:
        cursor.execute(statement)


def _wrote(ctx: BuildContext, write: Callable[[], None]) -> None:
    """A write in place (a Snowflake target that isn't all-or-nothing) is said if a
    later step fails, as the build says it for predictions (2.9)."""
    if hasattr(ctx, "maybe_wrote") and not getattr(ctx, "atomic", True):
        ctx.maybe_wrote = True
        write()
        ctx.wrote = True
    else:
        write()


def _step_line(written: list[dict]) -> str:
    """"1 table: exports.kpis_weekly (65 rows)"; "2 tables, 1 view: …" """
    tables = sum(1 for entry in written if entry["as"] == "table")
    kinds = [_plural(tables, "table")] if tables else []
    if len(written) > tables:
        kinds.append(_plural(len(written) - tables, "view"))
    items = [f"{e['relation']} ({_plural(e['rows'], 'row')})" if e["rows"] is not None else e["relation"] for e in written]
    return f"{', '.join(kinds)}: {', '.join(items)}"


# ---- ml export -------------------------------------------------------------------------------------

NEEDS_BUILD = "Nothing built yet for target {target}. Run ml build first; ml export writes into the current build."


def run(args: Any) -> None:
    """`ml export [NAME ...] [--target NAME]` (D30.1): writes the exports again on the
    current build without rebuilding, so a relative range like last_13_weeks moves
    with today. DuckDB: into a copy of the build, swapped in once every export is
    written; Snowflake: each export replaced in place with `create or replace …
    copy grants` (atomic per table)."""
    from .lock import project_lock
    from .project import find_project

    project = find_project(fetch_parts=True)  # it runs the project's metrics, which parts may hold (D21.4)
    target = project.target(getattr(args, "target", None))
    if target.type == "dbt_cloud":
        raise ProjectError(f"{target.name} reads metrics from dbt Cloud, which runs saved queries' exports itself. "
                           "ml export runs on a warehouse target, like local or snowflake.")
    with project_lock(project, "ml export"):
        export(project, target, list(getattr(args, "names", None) or []), _say)


def export(project: Project, target: Target, names: list[str], say: Callable[[str], None]) -> list[dict]:
    """ml export's work, under the project's lock: the entries it wrote."""
    import time

    from .engine import Engine
    from .warehouse import begin_build, wal_message, wal_of

    if not _has_build(target):
        raise ProjectError(NEEDS_BUILD.format(target=target.name))
    semantic, dbt_manifest = _read_json(target.manifest), _read_json(target.dbt_manifest)
    if dbt_manifest is None:
        raise ProjectError(f"The current build of {target.name} has no copy of dbt's manifest, which exports read "
                           "(an older ml made it). Run ml build first; ml export writes into the current build.")
    found = specs(semantic, dbt_manifest, project=project)
    chosen = _chosen(found, names, target)
    _refuse(problems(found, dbt_manifest, target))
    if target.type == "duckdb" and wal_of(target.path).exists():  # the copy would miss what the log holds
        raise ProjectError(wal_message(project, target.path, "ml export works on a copy of the warehouse, which would "
                                                             "miss what that file holds. "))
    say(f"\n  Exporting from the build of {_built_at(project, target)} ({target.label})\n")
    today, zone = project.today(), project.zone()
    ctx = begin_build(project, target, today=today, timezone=zone, partial=True, atomic=False)
    written: list[dict] = []
    try:
        engine = Engine(target.manifest, ctx.warehouse())  # the build as served: the final schema names
        planned = _plan_all(chosen, semantic, engine, None, today=today, zone=zone, calendar=project.calendar)
        width = max(len(spec.name) for spec in chosen) + 1
        for item in planned:
            started = time.monotonic()
            entry = _write(ctx, target, item, engine)
            written.append(entry)
            say(_result_line(entry, width, time.monotonic() - started, today))
        info = _recorded_info(target, [spec.name for spec in found], written)
        if target.type == "duckdb":  # waits in the copy's folder for the swap
            _stage(ctx, target, info)
    except BaseException as error:
        _drop(ctx, target)
        if isinstance(error, ProjectError):
            error.args = (f"{error}\n{_what_changed(target, written)}",)
        raise
    # The swap says itself what moved and what was put back (as ml build's does), so nothing
    # is added to its message and nothing it put back is deleted.
    _finish(ctx, target, info)
    say(f"\n  Done. {_plural(len(written), 'export')} written.")
    return written


def _has_build(target: Target) -> bool:
    if target.type == "duckdb":
        return target.path.exists() and target.manifest.exists() and target.build_info.exists()
    return target.manifest.exists() and target.build_info.exists()


def _chosen(found: list[ExportSpec], names: list[str], target: Target) -> list[ExportSpec]:
    if not found:
        raise ProjectError(f"The current build of {target.name} has no exports. A saved query gets them under exports: "
                           "(docs/exports.md); then run ml build.")
    known = [spec.name for spec in found]
    for name in names:
        if name not in known:
            close = suggestion(name, known)
            raise ProjectError(f"No export named {name}.{close}" + ("" if close else f" The current build has: "
                                                                                     f"{', '.join(known)}."))
    wanted = set(names)
    return [spec for spec in found if spec.name in wanted] if names else found


def _built_at(project: Project, target: Target) -> str:
    """"18 Dec, 11:40": when the current build was made, in the project's zone."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    try:
        moment = datetime.fromisoformat(str((_read_json(target.build_info) or {}).get("built_at")))
        local = moment.astimezone(ZoneInfo(project.zone()))
    except (ValueError, TypeError, KeyError):
        return "an earlier build"
    return f"{local.day} {local:%b}, {local:%H:%M}"


def _result_line(entry: dict, width: int, seconds: float, today: date) -> str:
    """"  ✓ kpis_weekly   table exports.kpis_weekly · 65 rows · last_13_weeks (21 Sep – 18 Dec) · 0.6 s" """
    from . import ranges

    parts = [f"{entry['as']} {entry['relation']}"]
    if entry["rows"] is not None:
        parts.append(_plural(entry["rows"], "row"))
    dates = entry.get("dates")
    if dates:
        start, end = dates.get("start"), dates.get("end")
        shown = f" ({ranges.span(date.fromisoformat(start), date.fromisoformat(end), today)})" if start and end else ""
        parts.append(f"{dates['phrase']}{shown}")
    parts.append(f"{seconds:.1f} s")
    return f"  ✓ {entry['name']:<{width}}  " + " · ".join(parts)


def _recorded_info(target: Target, order: list[str], written: list[dict]) -> dict:
    """build.json with this run's entries in place of the build's, in the build's order."""
    info = _read_json(target.build_info) or {}
    entries = {e["name"]: e for e in info.get("exports") or [] if isinstance(e, dict) and isinstance(e.get("name"), str)}
    entries.update({entry["name"]: entry for entry in written})
    info["exports"] = [entries[n] for n in order if n in entries] + [e for n, e in entries.items() if n not in order]
    return info


def _stage(ctx: BuildContext, target: Target, info: dict) -> None:
    """DuckDB: build.json and the metrics wait next to the copy, for finish() to swap in
    with the warehouse (the build's other files stay as they are)."""
    import shutil

    from . import buildinfo

    buildinfo.write(ctx.build_info, info)
    shutil.copy2(target.manifest, ctx.manifest)


def _finish(ctx: BuildContext, target: Target, info: dict) -> None:
    """DuckDB: the copy swapped in. Snowflake: the exports were replaced in place, so
    only build.json changes, replaced on its own."""
    from . import buildinfo, oscompat

    if target.type == "duckdb":
        ctx.finish()
        return
    ctx.close()
    staged = target.build_info.with_name(target.build_info.name + ".new")
    buildinfo.write(staged, info)
    oscompat.replace(staged, target.build_info)


def _drop(ctx: BuildContext, target: Target) -> None:
    """A failed ml export: DuckDB's copy goes; nothing was swapped in."""
    close = getattr(ctx, "close", None)
    if close is not None:
        close()
    if target.type != "duckdb":
        return
    building = target.building_warehouse
    for path in (building, building.with_name(building.name + ".wal"), ctx.manifest, ctx.build_info):
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass


def _what_changed(target: Target, written: list[dict]) -> str:
    if target.type == "duckdb" or not written:
        return "Nothing was changed."
    names = _and([entry["name"] for entry in written])
    return (f"{names} {'was' if len(written) == 1 else 'were'} written already (each export is replaced on its own); "
            "the others weren't.")


def _say(line: str = "") -> None:
    print(line, flush=True)


# ---- serving: GET /exports and the CSV download (D30.3) -------------------------------------------

LOG = logging.getLogger("metric_layer.exports")
BATCH_ROWS = 10_000  # rows per chunk of a download
LIMIT_VARIABLES = {"rows": "EXPORT_DOWNLOAD_MAX_ROWS", "bytes": "EXPORT_DOWNLOAD_MAX_BYTES",
                   "seconds": "EXPORT_DOWNLOAD_SECONDS"}  # the cloud's settings (11.6.4)


@dataclass(frozen=True)
class Limits:
    """What one download may send (D30.3): rows, bytes and seconds. The cloud sets
    them with EXPORT_DOWNLOAD_MAX_ROWS, EXPORT_DOWNLOAD_MAX_BYTES and
    EXPORT_DOWNLOAD_SECONDS (11.6.4); ml dev reads the same variables."""

    rows: int = 1_000_000
    bytes: int = 100 * 1024 * 1024
    seconds: int = 300

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Limits:
        import os

        env = os.environ if env is None else env
        values = {}
        for key, variable in LIMIT_VARIABLES.items():
            text = str(env.get(variable) or "").strip()
            if not text:
                continue
            if not text.isdigit() or int(text) <= 0:
                raise ProjectError(f"{variable} must be a whole number above 0, not {text[:40]!r}.")
            values[key] = int(text)
        return cls(**values)

    def payload(self) -> dict:
        return {"rows": self.rows, "bytes": self.bytes, "seconds": self.seconds}


def list_exports(ws) -> dict:
    """GET /exports (D30.3): the served build's exports as build.json (bundle.json)
    recorded them, each with its download and the file its saved query is in (null when the
    build doesn't say), and what one download may send."""
    entries = _recorded(ws)
    files = _query_files(ws) if entries else {}
    return {"exports": [{**entry, "file": files.get(entry.get("saved_query")), "download": f"/exports/{entry['name']}.csv"}
                        for entry in entries],
            "limits": Limits.from_env().payload()}


def _query_files(ws) -> dict[str, str]:
    """Each saved query's file, as the catalog names a metric's (pipeline/models/exports.yml), from
    the dbt manifest beside the served build."""
    from .catalog import _file

    try:
        path = Path(ws.manifest).parent / "dbt_manifest.json"
        found = _manifest_files(path, path.stat().st_mtime_ns)
    except (AttributeError, OSError, TypeError, ValueError):  # a build without one
        return {}
    return {name: file for name, original in found.items() if (file := _file(original))}


@functools.lru_cache(maxsize=16)
def _manifest_files(path: Path, stamp: int) -> dict[str, str]:
    """The manifest is large and changes with a build only, so it is read once for each."""
    nodes = _dbt_saved_queries(json.loads(path.read_text(encoding="utf-8")))
    return {name: str(node["original_file_path"]) for name, node in nodes.items() if node.get("original_file_path")}


def _recorded(ws) -> list[dict]:
    read = getattr(ws, "build_info", None)
    info = read() if callable(read) else {}
    return [entry for entry in _mapping(info).get("exports") or []
            if isinstance(entry, dict) and isinstance(entry.get("name"), str) and NAME.fullmatch(entry["name"])]


_SERVED_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_$]{0,254}")  # a recorded schema or table: DuckDB's or Snowflake's


def stream_csv(ws, name: str, limits: Limits | None = None) -> Iterator[bytes]:
    """GET /exports/{name}.csv (D30.3): the export as UTF-8 CSV with a header row.
    The relation comes only from the build's list, so no text from the request
    reaches the SQL: `select * from "<schema>"."<table>"`, with quoted, checked
    names, read through the served warehouse's stream() in chunks of 10,000 rows. At
    most limits.rows rows and limits.bytes bytes within limits.seconds; then the
    last line says the file was cut. A name the build doesn't list raises NotFound,
    and a warehouse that can't read the relation a ProjectError, here: the first
    chunk is read before this returns. The rest come as the iterator is read, and
    the download is logged when it ends."""
    from .dashboard_api import NotFound, clip

    limits = limits or Limits.from_env()
    entries = _recorded(ws)
    entry = next((e for e in entries if e["name"] == name), None)
    if entry is None:
        known = [e["name"] for e in entries]
        listed = f" The build has: {', '.join(known)}." if known else " The build has none."
        raise NotFound(f"No export named {clip(name)}.{suggestion(str(name), known)}{listed}",
                       [k for k in known if suggestion(str(name), [k])])
    parts = str(entry.get("relation") or "").split(".")
    if len(parts) != 2 or not all(_SERVED_NAME.fullmatch(part) for part in parts):
        raise ProjectError(f"The build's record of {name} names no table ml can read. Build again.")
    warehouse = getattr(ws, "warehouse", None)
    if warehouse is None:
        raise ProjectError(f"{name} can't be downloaded here: this project reads no warehouse.")
    sql = "select * from " + ".".join(_quoted(part) for part in parts)
    chunks = _Chunks(ws, warehouse, sql, entry, limits)
    chunks.start()
    return chunks


class _Chunks:
    """A download's CSV, chunk by chunk. start() reads the first chunk before the
    answer goes out (the query, the sign-in and the first rows), so a failure there is
    an error answer, not a 200 with an empty file. A HEAD request reads no more and
    isn't logged as a download; any other end is (2.4.10, D30.3)."""

    def __init__(self, ws, warehouse, sql: str, entry: dict, limits: Limits):
        self.state: dict = {"head": False}
        self._chunks = _csv(ws, warehouse, sql, entry, limits, self.state)
        self._first: bytes | None = None
        self._entry = entry

    def start(self) -> None:
        from .warehouse import DatabaseError

        try:
            self._first = next(self._chunks)
        except StopIteration:
            self._first = b""
        except DatabaseError as error:
            first = next((line.strip() for line in str(error).splitlines() if line.strip()), type(error).__name__)
            raise ProjectError(f"{self._entry['name']} can't be read from the warehouse ({first[:200]}). "
                               "Build again.") from None

    def __iter__(self) -> Iterator[bytes]:
        return self

    def __next__(self) -> bytes:
        if self._first is not None:
            first, self._first = self._first, None
            if first:
                return first
        return next(self._chunks)

    def head(self) -> None:
        """A HEAD request: its answer has no body, so the read stops here, unlogged."""
        self.state["head"] = True
        self.close()

    def close(self) -> None:
        self._chunks.close()


def _csv(ws, warehouse, sql: str, entry: dict, limits: Limits, state: dict) -> Iterator[bytes]:
    import time

    from .warehouse import ServingLimits

    rows = sent = 0
    header, cut, failed = True, None, None
    began = time.monotonic()
    frames = warehouse.stream(sql, (), BATCH_ROWS, ServingLimits(timeout_seconds=limits.seconds, max_rows=limits.rows))
    try:
        for frame in frames:
            data = _text(frame, header)
            if sent + len(data) > limits.bytes:  # whole rows up to the budget, then the cut line
                count = _rows_within(frame, header, limits.bytes - sent)
                data, cut = _text(frame.iloc[:count], header), "bytes"
                rows += count
                sent += len(data)
                yield data
                break
            rows += len(frame)
            sent += len(data)
            header = False
            yield data
            cut = frame.attrs.get("truncated") or cut
            if not cut and time.monotonic() - began > limits.seconds:  # a warehouse that only times the query
                cut = "time"
                break
        if cut:
            yield _cut_line(cut, entry, limits, time.monotonic() - began)
    except BaseException as error:  # the client went away, or the read failed
        failed = type(error).__name__
        raise
    finally:
        close = getattr(frames, "close", None)
        if close is not None:
            close()  # the warehouse's cursor and session go now, not when the generator is collected
        if not state.get("head"):
            # Every download is logged (2.4.10, D30.3); the cloud's handler adds the tenant,
            # the environment and the user or key.
            LOG.info("export downloaded: %s, %s rows, %s bytes%s", entry["name"], rows, sent,
                     f", cut ({cut})" if cut else (f", stopped ({failed})" if failed else ""),
                     extra={"export": entry["name"], "relation": entry.get("relation"), "rows": rows, "bytes": sent,
                            "cut": cut, "stopped": failed, "project": getattr(ws, "name", "")})


def _text(frame: Any, header: bool) -> bytes:
    """Rows as CSV: commas and quotes quoted, blanks empty, days as 2026-12-18, and
    whole numbers without a decimal point."""
    return _whole_numbers(frame).to_csv(index=False, header=header, lineterminator="\n").encode("utf-8")


def _whole_numbers(frame: Any) -> Any:
    """Float columns whose values in these rows are all whole numbers, as integers:
    DuckDB hands a HUGEINT sum over as a float, which would print as 16633.0."""
    changed = None
    for index in range(frame.shape[1]):
        values = frame.iloc[:, index]
        if values.dtype.kind != "f":
            continue
        present = values.dropna()
        if not len(present) or not (present % 1 == 0).all() or present.abs().max() >= 2 ** 53:
            continue
        changed = frame.copy() if changed is None else changed
        changed.isetitem(index, values.astype("Int64"))
    return frame if changed is None else changed


def _rows_within(frame: Any, header: bool, budget: int) -> int:
    """How many of the frame's first rows fit in `budget` bytes (a field may hold a
    line break, so rows are counted, not lines)."""
    low, high = 0, len(frame)
    while low < high:
        middle = (low + high + 1) // 2
        if len(_text(frame.iloc[:middle], header)) <= budget:
            low = middle
        else:
            high = middle - 1
    return low


def _cut_line(cut: str, entry: dict, limits: Limits, seconds: float) -> bytes:
    """The file's last line when a limit stopped it, one quoted field."""
    where = entry.get("relation") or entry["name"]
    if cut == "time":  # the warehouse's own query timeout may come first, so the time it took is said
        took = f"{seconds / 60:.0f} minutes" if seconds >= 90 else f"{max(1, round(seconds))} seconds"
        text = f"Cut here: this download ran out of time after {took}. Read {where} in the warehouse for the whole table."
    else:
        if cut == "rows":
            limit = f"{limits.rows:,} rows"
        elif limits.bytes >= 1024 * 1024:
            limit = f"{limits.bytes / 1024 / 1024:,.0f} MB"
        else:
            limit = f"{limits.bytes:,} bytes"
        text = f"Cut here: a download stops at {limit}. Read {where} in the warehouse for the whole table."
    return ('"' + text.replace('"', '""') + '"\n').encode("utf-8")


def download(ws, name: str):
    """GET /exports/{name}.csv's route: the CSV, streamed, as an attachment. A name the
    build doesn't list (404) or a warehouse that can't read it (422) is an error
    answer, before any row."""
    from starlette.responses import StreamingResponse

    class Download(StreamingResponse):
        async def __call__(self, scope, receive, send) -> None:
            if scope.get("method") == "HEAD":  # Starlette serves GET's routes for HEAD too
                chunks.head()
                await send({"type": "http.response.start", "status": self.status_code, "headers": self.raw_headers})
                await send({"type": "http.response.body", "body": b"", "more_body": False})
                return
            await super().__call__(scope, receive, send)

    chunks = stream_csv(ws, name)
    return Download(chunks, media_type="text/csv; charset=utf-8", headers={
        "Content-Disposition": f'attachment; filename="{name}.csv"', "Cache-Control": "no-store"})


# ---- ml check ---------------------------------------------------------------------------------------


def check(project: Project) -> list[ProjectError]:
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


def _register() -> None:
    from . import dashboard_api
    from .dashboard_api import Route

    # Explorers and above (U71): the cloud checks `explore` for both, so Viewers see no exports.
    dashboard_api.register_route(Route("GET", "/exports", list_exports, "local and cloud", "explore"))
    dashboard_api.register_route(Route("GET", "/exports/{name}.csv", download, "local and cloud", "explore"))


_register()
