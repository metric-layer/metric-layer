"""All-or-nothing builds and ingests on Snowflake (contract Part 11, D23 and D22.7; track PP-swap).

A build copies each schema it writes (a zero-copy clone, or an empty schema the
first time), dbt and the predictions write into the copies, and when every step
has passed each copy is swapped in with one `alter schema … swap with …`, the
main schema last. What a swap replaced is kept as <name>__ML_PREV until the next
build, or dropped. A failure before the swap drops the copies: nothing changed.

The Snowflake BuildContext (warehouse.SnowflakeBuild) calls this module, so
build.py is the same for both warehouses:

  step  what                                            called from
  0     preflight: read-only SHOW checks                the first dbt command that reads data
  1, 2  name the build; copy each schema and its grants  the same moment (prepare)
  3     the ref override for views (ml_ref.sql)          the same moment (write_ref_macro)
  4     dbt and the predictions write into the copies   dbt_env() and write_table()
  5, 6  swap, then keep or drop what was replaced       finish() (swap)
  7     the served metrics name the final schemas       final_manifest() (rewrite_manifest)
  8     a failure before 5 drops the copies             changes(), after the failure (discard)

`swap_raw` does the same for one ingested source (D22.7): copy, load, check, swap.

Only warehouse.py and rawstore.py import the connector (2.0 rule 5). Every function
here takes `conn`, whose execute(sql) runs one statement and returns its rows as
dicts keyed by lower-case column names (SnowflakeWarehouse.statements()), and
raises Uncertain when the session was lost while a statement ran. Every name that
reaches SQL matches IDENTIFIER first (3.5.3); nothing from a file is spliced into
DDL. Nothing here has run against Snowflake: the tests record the SQL on a fake
connection (A19, AR39), and docs/snowflake.md has the manual check (V35).
"""

from __future__ import annotations

import json
import re
import secrets
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Iterable, Mapping, Sequence

from .files import ProjectError

if TYPE_CHECKING:
    from .project import Project
    from .targets import SchemaNames, SnowflakeSettings

IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_$]{0,254}\Z")
# A privilege or an object kind as SHOW GRANTS prints it (CREATE TABLE, MATERIALIZED_VIEW).
_WORDS = re.compile(r"^[A-Z][A-Z_ ]{0,62}[A-Z]\Z")
LEFTOVER_AGE = timedelta(hours=24)  # a copy older than this belongs to a build that crashed
RETRIES = 3  # a swap statement that fails is tried again this many times
OFF = "set atomic: false"
# dbt commands that read no relation: the copies aren't needed for them (D29.6's deps first).
NO_PREPARE = frozenset({"deps", "clean", "debug", "parse", "ls", "list", "init"})
VIEWS = ("view",)
# Kinds that hold their query's names, like views, but that ml can't point at the final schemas.
STORED_QUERIES = {"materialized_view": "materialized view", "dynamic_table": "dynamic table"}
REF_FILE = Path("ml") / "ml_ref.sql"  # under the project's first macro path
REF_NOTE = "Written by ml build for all-or-nothing Snowflake builds (D23). Edit your models, not this file."
REF_HEADER = "{#- " + REF_NOTE + " -#}\n"
_REF_DEFINITION = re.compile(r"{%-?\s*macro\s+ref\s*\(")
_SAFE_PATH = re.compile(r"^[A-Za-z0-9_./-]{0,200}\Z")
# What a clone doesn't carry over intact, as preflight looks for it in each schema of a build.
_KINDS = (
    ("tasks", "tasks", "a clone suspends them"),
    ("pipes", "pipes", "a clone doesn't keep them loading"),
    ("streams", "streams", "a clone's streams start over"),
    ("external tables", "external tables", "a clone doesn't copy them"),
    ("hybrid tables", "hybrid tables", "a clone doesn't copy them"),
    ("stages", "named internal stages", "a clone doesn't copy them"),
)


class Uncertain(Exception):
    """The session was lost while a statement ran: it may or may not have run."""


class SwapStopped(ProjectError):
    """The swap moved some schemas and couldn't finish (D23.3 step 5, AR29). The
    message says which moved and how to undo them; `undo` holds the statements and
    `moved` the schemas that hold the new build, for the cloud's banner (D23.5)."""

    def __init__(self, message: str, undo: Sequence[str], moved: Sequence[str]):
        super().__init__(message)
        self.undo = list(undo)
        self.moved = list(moved)


class ChecksFailed(ProjectError):
    """swap_raw: the source's data checks failed on the copy; nothing was swapped."""

    def __init__(self, problems: Sequence[str]):
        super().__init__("\n".join(problems))
        self.problems = list(problems)


@dataclass(frozen=True)
class SwapPlan:
    database: str
    schemas: tuple[tuple[str, str], ...]  # (final, build) pairs, main schema last
    keep_previous: bool

    @property
    def main(self) -> str:
        return self.schemas[-1][0]

    def build_of(self, final: str) -> str | None:
        return next((build for f, build in self.schemas if f == str(final).upper()), None)


# ---- names ---------------------------------------------------------------------------------


def new_id() -> str:
    """8 hexadecimal characters naming one build's or one ingest's copies."""
    return secrets.token_hex(4).upper()


def names_for(settings: SnowflakeSettings) -> SchemaNames:
    from .targets import schema_names

    return schema_names(settings)


def _name(name: object, what: str = "name") -> str:
    """A database, schema or role name for SQL, unquoted and upper case: Snowflake
    stores an unquoted name upper case (3.5.3)."""
    text = str(name or "")
    if not IDENTIFIER.match(text):
        raise ProjectError(f"{text[:80]!r} isn't a {what} ml can use in SQL: letters, digits, _ and $, "
                           "starting with a letter or _.")
    return text.upper()


def _stored(name: object, what: str = "role") -> str:
    """A name as SHOW prints it (as stored), quoted so its case is kept."""
    text = str(name or "")
    if not IDENTIFIER.match(text):
        raise ProjectError(f"{text[:80]!r} isn't a {what} name ml can use in SQL.")
    return f'"{text}"'


def _build_id(text: object) -> str:
    value = str(text or "").upper()
    if not re.fullmatch(r"[0-9A-F]{8}", value):
        raise ProjectError(f"{str(text)[:20]!r} isn't a build id: 8 hexadecimal characters.")
    return value


def _words(text: object, what: str) -> str:
    value = str(text or "").strip().upper()
    if not _WORDS.match(value):
        raise ProjectError(f"{str(text)[:60]!r} isn't a {what} ml knows how to grant.")
    return value


def listed(names: Sequence[str]) -> str:
    names = list(names)
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def _created(row: Mapping | None) -> datetime | None:
    value = (row or {}).get("created_on")
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)
    return None


# ---- what SHOW says ------------------------------------------------------------------------


def _schemas(conn: Any, database: str, prefix: str) -> dict[str, dict]:
    """The database's schemas whose names start with `prefix` (SHOW's STARTS WITH is
    exact and case-sensitive; unquoted names are stored upper case)."""
    rows = conn.execute(f"show schemas in database {database} starts with '{prefix}'")
    return {str(row.get("name")): row for row in rows if row.get("name")}


def _shown(conn: Any, sql: str) -> list[dict] | None:
    """A SHOW command's rows, or None when Snowflake refuses it to this role (SHOW
    GRANTS on a role or a database can need more than the builder has): the check
    that needed it is then left to the statement it guards."""
    from .warehouse import DatabaseError

    try:
        return conn.execute(sql)
    except DatabaseError:
        return None


def _roles(conn: Any, role: str, limit: int = 50) -> set[str]:
    """The role and every role granted to it, directly or through others: what it
    can act as (a swap needs ownership of both schemas, held or inherited). Roles
    whose grants can't be shown add nothing."""
    found, queue = {role}, [(role, False)]
    while queue and len(found) <= limit:
        current, stored = queue.pop()
        rows = _shown(conn, f"show grants to role {_stored(current) if stored else current}") or []
        for row in rows:
            if str(row.get("granted_on", "")).upper() == "ROLE" and str(row.get("privilege", "")).upper() == "USAGE":
                name = str(row.get("name") or "")
                if name and name not in found and IDENTIFIER.match(name):
                    found.add(name)
                    queue.append((name, True))
    return found


def _objects(conn: Any, database: str, schema: str) -> set[str]:
    return {str(row.get("name")) for row in conn.execute(f"show objects in schema {database}.{schema}") if row.get("name")}


# ---- step 0: the preflight ----------------------------------------------------------------


def preflight(conn: Any, settings: SnowflakeSettings, dbt_manifest: dict | None,
              *, schemas: Sequence[str] | None = None, folder: str = "pipeline/") -> list[str]:
    """What stops an all-or-nothing build of this target, as sentences that name the
    fix; empty when nothing does. Read-only: SHOW commands only (D23.3 step 0). The
    cloud's credentials test runs it without a manifest (D23.5).

    - the builder's role owns <S> and every existing schema of the build (held or
      inherited: Snowflake swaps only schemas the role owns), and may create schemas;
    - those schemas hold no tasks, pipes, streams, external or hybrid tables or named
      internal stages, and no grant ml can't replay (to a share, an application);
    - with dbt's manifest (parsed with the build's schema): everything builds under
      <S>, views read no other schema of the build, and the project has no ref macro.

    `schemas` are the build's schemas (plan()'s); by default <S>, <S>_PREDICTIONS and,
    with a manifest, every schema dbt builds into. `folder`: the dbt project's, for
    the file names messages give."""
    try:
        return _preflight(conn, settings, dbt_manifest, schemas=schemas, folder=folder)
    except Exception as error:  # noqa: BLE001 - said plainly; a bug goes on as it is
        raise plainly(error, "checking the build's schemas (SHOW commands)") from None


def _preflight(conn: Any, settings: SnowflakeSettings, dbt_manifest: dict | None,
               *, schemas: Sequence[str] | None = None, folder: str = "pipeline/") -> list[str]:
    names = names_for(settings)
    database, role = names.database, _name(settings.role, "role")
    if schemas is None:
        schemas = swap_set(names, dbt_manifest) if dbt_manifest is not None else [names.predictions, names.main]
    wanted = [_name(s, "schema") for s in schemas]
    problems = list(manifest_problems(names, dbt_manifest, wanted, folder)) if dbt_manifest is not None else []
    present = _schemas(conn, database, names.main)
    existing = [s for s in ([names.main] + [s for s in wanted if s != names.main]) if s in present]
    roles = _roles(conn, role)
    for schema in existing:
        owner = str(present[schema].get("owner") or "")
        if owner not in roles:
            problems.append(
                f"{role} doesn't own {database}.{schema} ({owner or 'another role'} does), and Snowflake swaps only "
                f"schemas the role owns. Run: grant ownership on schema {database}.{schema} to role {role} "
                f"copy current grants; or {OFF}.")
    grants = _shown(conn, f"show grants on database {database}")
    if grants is not None and not any(
            str(row.get("privilege", "")).upper() in ("CREATE SCHEMA", "OWNERSHIP")
            and str(row.get("granted_to", "")).upper() == "ROLE" and str(row.get("grantee_name")) in roles
            for row in grants):
        problems.append(f"{role} can't create schemas in {database}, and an all-or-nothing build copies each schema "
                        f"there. Run: grant create schema on database {database} to role {role}; or {OFF}.")
    for schema in existing:
        for show, label, why in _KINDS:
            rows = _shown(conn, f"show {show} in schema {database}.{schema}")
            if rows is None:  # refused: an account without the feature (hybrid tables) has none
                continue
            if show == "stages":
                rows = [r for r in rows if str(r.get("type", "")).upper().startswith("INTERNAL")]
            found = sorted(str(r.get("name")) for r in rows if r.get("name"))
            if found:
                shown = listed(found[:5]) + (f" and {len(found) - 5} more" if len(found) > 5 else "")
                problems.append(f"{database}.{schema} holds {label} ({shown}), and {why}, so swapping the schema "
                                f"would break them. Move them to another schema, or {OFF}.")
        for row in conn.execute(f"show grants on schema {database}.{schema}"):
            privilege = str(row.get("privilege", "")).upper()
            kind = str(row.get("granted_to", "")).upper()
            grantee = str(row.get("grantee_name") or "")
            if privilege == "OWNERSHIP":
                continue
            if kind not in ("ROLE", "DATABASE_ROLE"):
                problems.append(f"{database}.{schema} is granted to {kind.lower().replace('_', ' ')} {grantee} "
                                f"({privilege}), and a swap replays only grants to roles. Grant it again after each "
                                f"build, or {OFF}.")
            elif not all(IDENTIFIER.match(part) for part in grantee.split(".", 1 if kind == "DATABASE_ROLE" else 0)):
                problems.append(f"{database}.{schema} is granted to {kind.lower().replace('_', ' ')} {grantee!r}, a name "
                                f"ml can't write into a grant (letters, digits, _ and $ only). Rename the role, or {OFF}.")
    return list(dict.fromkeys(problems))


def manifest_problems(names: SchemaNames, dbt_manifest: dict, schemas: Sequence[str],
                      folder: str = "pipeline/") -> list[str]:
    """Preflight's offline half, from dbt's manifest: every model and seed builds
    under <S>; a view reads no other schema of the build and no source in one (a
    source keeps its full name, which the swap changes); materialized views and
    dynamic tables read none at all; snapshots aren't stored under the build's
    name; sources under the build's name are schemas the build copies; and the
    project defines no ref macro of its own (ml's override needs the name).
    `folder` is the dbt project's folder, for the file names messages give."""
    from .predictions import GENERATED

    problems: list[str] = []
    finals = {str(s).upper() for s in schemas}
    nodes = dbt_manifest.get("nodes") or {}
    sources = dbt_manifest.get("sources") or {}
    marked = names.main + "__ML_B"
    project = str((dbt_manifest.get("metadata") or {}).get("project_name") or "<project>")

    def file_of(node: Mapping) -> str:
        return folder + str(node.get("original_file_path") or node.get("path") or node.get("name"))

    def table_fix(node: Mapping) -> str:
        path = Path(str(node.get("original_file_path") or ""))
        if path.parts[:len(GENERATED.parts)] == GENERATED.parts:  # ml writes these: config goes in dbt_project.yml
            return (f"Make ml's prediction models tables: under models: {project}: in dbt_project.yml, add "
                    f"{GENERATED.parts[-1]}: {{+materialized: table}}.")
        return "Make it a table: {{ config(materialized='table') }}."

    def where(node: Mapping) -> tuple[str, str]:
        return str(node.get("database") or "").upper(), str(node.get("schema") or "").upper()

    def building(node: Mapping) -> bool:
        return (node.get("resource_type") in ("model", "seed")
                and (node.get("config") or {}).get("materialized") != "ephemeral")

    for node in nodes.values():
        if not isinstance(node, dict):
            continue
        database, schema = where(node)
        final = names.final(schema)
        if building(node):
            under = final == names.main or final.startswith(names.main + "_")
            outside = (final == names.snapshots or final.startswith(names.custom("RAW_"))
                       or final.endswith("__ML_PREV") or "__ML_I" in final or final.endswith("__ML_DEV"))
            if database != names.database or not under or outside:
                problems.append(
                    f"{file_of(node)} builds {node.get('name')} into {database}.{final}, outside the schemas an "
                    f"all-or-nothing build of {names.database}.{names.main} swaps ({names.main} and {names.main}_<NAME>). "
                    f"Build it under {names.main} (dbt's custom schemas do), or {OFF}.")
        elif node.get("resource_type") == "snapshot" and schema.startswith(marked):
            problems.append(
                f"{file_of(node)} stores {node.get('name')} in {schema}, a name made from this build's own schema "
                f"({{{{ target.schema }}}}), which an all-or-nothing build renames. Store it with "
                f"ml_snapshot_schema(), or var('ml_schema') ~ '_snapshots'.")
    for source in sources.values():
        if not isinstance(source, dict):
            continue
        database, schema = where(source)
        if schema.startswith(marked) and names.final(schema) not in finals:
            problems.append(
                f"{file_of(source)}: source {source.get('source_name')} reads {names.final(schema)} through "
                f"{schema}, a name made from this build's own schema ({{{{ target.schema }}}}), which an "
                f"all-or-nothing build doesn't copy. Name the schema with var('ml_schema') or in full, or {OFF}.")
    def parents(node: Mapping, via: str | None, seen: set) -> Iterable[tuple[dict, str | None]]:
        """Each relation a node reads, with the ephemeral model it is read through:
        dbt inlines an ephemeral model's SQL, full names and all."""
        for parent_id in (node.get("depends_on") or {}).get("nodes") or []:
            parent = nodes.get(parent_id) or sources.get(parent_id)
            if not isinstance(parent, dict) or parent_id in seen:
                continue
            seen.add(parent_id)
            if parent.get("resource_type") == "model" and (parent.get("config") or {}).get("materialized") == "ephemeral":
                yield from parents(parent, via or str(parent.get("name")), seen)
            else:
                yield parent, via

    for node in nodes.values():
        if not isinstance(node, dict) or node.get("resource_type") != "model":
            continue
        kind = (node.get("config") or {}).get("materialized")
        if kind not in VIEWS and kind not in STORED_QUERIES:
            continue
        database, schema = where(node)
        for parent, via in parents(node, None, set()):
            p_database, p_schema = where(parent)
            p_final = names.final(p_schema)
            if p_database != names.database or p_final not in finals:
                continue  # outside the build: its full name stays right after the swap
            is_source = parent.get("resource_type") == "source"
            if kind in VIEWS and not is_source and via is None and (p_database, p_schema) == (database, schema):
                continue  # the same schema: ml's ref override names it without database and schema
            what = f"the source {parent.get('source_name')}.{parent.get('name')} in {p_final}" if is_source else p_final
            if via is not None:
                what += f" (through the ephemeral model {via})"
            other = "a schema of this build" if (is_source or via or kind not in VIEWS or p_final == names.final(schema)) \
                else "another schema of this build"
            label = "a view" if kind in VIEWS else f"a {STORED_QUERIES[kind]}"
            problems.append(f"{file_of(node)} is {label} that reads {what}, {other}. After the swap it would read "
                            f"the old data. {table_fix(node)}")
    root = str((dbt_manifest.get("metadata") or {}).get("project_name") or "")
    for macro in (dbt_manifest.get("macros") or {}).values():
        if (isinstance(macro, dict) and macro.get("name") == "ref" and (not root or macro.get("package_name") == root)
                and Path(str(macro.get("original_file_path") or "")).as_posix().split("/")[-2:] != list(REF_FILE.parts)):
            problems.append(f"{file_of(macro)} defines a ref macro, and all-or-nothing builds need that name for "
                            f"theirs (D23). Rename yours, or {OFF}.")
    return list(dict.fromkeys(problems))


# ---- step 1: the plan ------------------------------------------------------------------------


def swap_set(names: SchemaNames, dbt_manifest: dict, also: Iterable[str] = ()) -> list[str]:
    """The schemas a build swaps (D23.2), main last: <S>_PREDICTIONS when the
    project has predictions or @model outputs (ml's source), the export schemas
    (`also`), every schema dbt builds a model or a seed into, and <S>. Not raw
    schemas, snapshots or dbt's test-failure schemas."""
    from .predictions import SOURCE

    nodes = (dbt_manifest or {}).get("nodes") or {}
    built = set()
    for node in nodes.values():
        if (isinstance(node, dict) and node.get("resource_type") in ("model", "seed")
                and (node.get("config") or {}).get("materialized") != "ephemeral"):
            built.add(names.final(str(node.get("schema") or "")))
    sources = (dbt_manifest or {}).get("sources") or {}
    predictions = any(isinstance(s, dict) and s.get("source_name") == SOURCE for s in sources.values())
    order = ([names.predictions] if predictions else []) + [_name(s, "schema") for s in also] + sorted(built)
    under = [s for s in order if s != names.main and s.startswith(names.main + "_")]
    return [*dict.fromkeys(under), names.main]


def plan(settings: SnowflakeSettings, build_id: str, dbt_manifest: dict, *, also: Iterable[str] = ()) -> SwapPlan:
    """The build's (final, copy) pairs, main last: <S> -> <S>__ML_B<ID>, and
    <S>_<X> -> <S>__ML_B<ID>_<X> (D23.3 step 1). `also`: more final schemas to
    swap (the exports')."""
    names = names_for(settings)
    pairs = tuple((final, names.build(build_id, final)) for final in swap_set(names, dbt_manifest, also))
    return SwapPlan(names.database, pairs, bool(settings.keep_previous))


def with_schema(plan: SwapPlan, final: str) -> SwapPlan:
    """The plan with one more schema of <S>, swapped before the main one (a schema a
    later step writes, such as an export's that dbt never built)."""
    if plan.build_of(final) is not None:
        return plan
    main, main_build = plan.schemas[-1]
    final = _name(final, "schema")
    if not final.startswith(main + "_"):
        raise ProjectError(f"{final} isn't one of {main}'s schemas, so an all-or-nothing build can't write it.")
    build = f"{main_build}{final[len(main):]}"
    return SwapPlan(plan.database, (*plan.schemas[:-1], (final, _name(build, "schema")), plan.schemas[-1]),
                    plan.keep_previous)


# ---- step 2: the copies ----------------------------------------------------------------------


def prepare(conn: Any, plan: SwapPlan, say: Callable[[str], None], *, role: str | None = None,
            now: datetime | None = None) -> None:
    """Steps 1 and 2: drops copies older than a day (a crashed build's), then copies
    each schema of the plan: a zero-copy clone of one that exists, with its schema
    grants replayed (a clone keeps its objects' grants and future grants, not the
    schema's own) and its objects compared, or an empty schema. A failure drops the
    copies made so far."""
    started = time.monotonic()
    database = plan.database
    present = _schemas(conn, database, plan.main)
    _drop_old_copies(conn, database, plan.main, present, _id_of(plan), now)
    cloned, created, made = [], [], []
    try:
        for final, build in plan.schemas:
            copy_schema(conn, database, final, build, present, role=role, made=made)
            (cloned if final in present else created).append(final)
    except BaseException as error:
        for build in reversed(made):
            _drop_quietly(conn, database, build)
        converted = plainly(error, "copying the build's schemas")
        if converted is error:
            raise
        raise converted from None
    say(f"  · {_copied_text(plan, cloned, created)} · {time.monotonic() - started:.1f} s")


def copy_schema(conn: Any, database: str, final: str, build: str, present: Mapping[str, dict], *,
                role: str | None = None, made: list[str] | None = None) -> None:
    """One schema's copy: a clone with the schema's grants and its objects checked,
    or an empty schema when `final` doesn't exist yet."""
    if build in present:
        raise ProjectError(f"{database}.{build} already exists: another build has the same name. Build again.")
    if final not in present:
        conn.execute(f"create schema {database}.{build}")
        if made is not None:
            made.append(build)
        return
    conn.execute(f"create schema {database}.{build} clone {database}.{final}")
    if made is not None:
        made.append(build)
    replay_grants(conn, database, final, build)
    skipped = sorted(_objects(conn, database, final) - _objects(conn, database, build))
    if skipped:
        who = _name(role, "role") if role else "the builder's role"
        it = "it" if len(skipped) == 1 else "them"
        raise ProjectError(f"The clone of {final} skipped {listed(skipped)}, which {who} can't read; swapping would "
                           f"hide {it}. Grant {who} select on {it}, or move {it} to another schema.")


def replay_grants(conn: Any, database: str, source: str, copy: str) -> list[str]:
    """Grants `source`'s schema privileges (all but OWNERSHIP) on `copy` to the same
    roles, and the future grants the clone lacks: a swap moves every grant with its
    schema, so this is what keeps the reader's access (D23.3 step 2). Returns the
    statements run."""
    run: list[str] = []
    for row in conn.execute(f"show grants on schema {database}.{source}"):
        privilege = _words(row.get("privilege"), "privilege")
        if privilege == "OWNERSHIP":
            continue
        statement = f"grant {privilege} on schema {database}.{copy} to {_grantee(row.get('granted_to'), row.get('grantee_name'))}"
        if str(row.get("grant_option", "")).lower() == "true":
            statement += " with grant option"
        conn.execute(statement)
        run.append(statement)

    def future(schema: str) -> list[tuple]:
        return [(_words(r.get("privilege"), "privilege"), _words(r.get("grant_on"), "object kind"),
                 str(r.get("grant_to") or r.get("granted_to") or ""), str(r.get("grantee_name") or ""),
                 str(r.get("grant_option", "")).lower() == "true")
                for r in conn.execute(f"show future grants in schema {database}.{schema}")]

    have = set(future(copy))
    for item in future(source):
        if item in have:
            continue  # the clone kept it (the documented case)
        privilege, kind, granted_to, grantee, option = item
        plural = kind.replace("_", " ") + "S"
        statement = f"grant {privilege} on future {plural} in schema {database}.{copy} to {_grantee(granted_to, grantee)}"
        if option:
            statement += " with grant option"
        conn.execute(statement)
        run.append(statement)
    return run


def _grantee(kind: object, name: object) -> str:
    kind = str(kind or "").upper()
    if kind == "ROLE":
        return f"role {_stored(name)}"
    if kind == "DATABASE_ROLE":
        parts = str(name or "").split(".")
        if len(parts) != 2:
            raise ProjectError(f"{str(name)[:80]!r} isn't a database role name ml can use in SQL.")
        return f"database role {_stored(parts[0], 'database')}.{_stored(parts[1])}"
    raise ProjectError(f"A grant to {kind.lower() or 'something'} {str(name)[:80]} can't be replayed onto the "
                       f"build's copy (only grants to roles). Grant it again after each build, or {OFF}.")


def _copied_text(plan: SwapPlan, cloned: Sequence[str], created: Sequence[str]) -> str:
    order = [plan.main] + [f for f, _ in plan.schemas[:-1]]
    cloned = [f for f in order if f in cloned]
    created = [f for f in order if f in created]
    parts = []
    if cloned:
        parts.append(f"copied {listed(cloned)} ({'a zero-copy clone' if len(cloned) == 1 else 'zero-copy clones'})")
    if created:
        parts.append(f"started {listed(created)} empty ({'first build' if not cloned else 'new'})")
    return "; ".join(parts)


def _id_of(plan: SwapPlan) -> str:
    main, build = plan.schemas[-1]
    return build[len(main) + len("__ML_B"):][:8]


def _drop_old_copies(conn: Any, database: str, main: str, present: Mapping[str, dict], own: str,
                     now: datetime | None) -> list[str]:
    """Drops this schema's build copies that are older than a day: what a build that
    crashed left (a newer one may be another machine's build, still running)."""
    pattern = re.compile(rf"^{re.escape(main)}__ML_B([0-9A-F]{{8}})(_[A-Z0-9_$]+)?\Z")
    now = now or datetime.now(timezone.utc)
    dropped = []
    for name, row in present.items():
        found = pattern.match(name)
        created = _created(row)
        if found and found.group(1) != own and created is not None and now - created > LEFTOVER_AGE:
            conn.execute(f"drop schema if exists {database}.{name} cascade")
            dropped.append(name)
    return dropped


def _drop_quietly(conn: Any, database: str, schema: str) -> bool:
    try:
        conn.execute(f"drop schema if exists {database}.{schema} cascade")
        return True
    except Exception:  # noqa: BLE001 - best effort; a later build drops it after a day
        return False


# ---- steps 5 and 6: the swap ---------------------------------------------------------------


def swap(conn: Any, plan: SwapPlan, say: Callable[[str], None], *,
         sleep: Callable[[float], None] | None = None) -> None:
    """Step 5: swaps each copy in, the main schema last (`alter schema X swap with
    X'`, or `alter schema X' rename to X` when X doesn't exist yet). A statement that
    fails is tried again, three times, each time after checking whether it ran (a
    lost connection may hide that it did). If the swap can't finish it raises
    SwapStopped, which names what moved and the statements that undo it; if nothing
    moved, the error itself (the copies can then go, as for any failure).

    Step 6: what was replaced (now under the copy's name) becomes X__ML_PREV, after
    dropping an older one, or is dropped without keep_previous; then this build's
    other schemas (dbt's test failures) go. Step 6 never fails the build: the new
    build is in place by then."""
    try:
        _swap(conn, plan, say, sleep or time.sleep)
    except Exception as error:  # noqa: BLE001 - SwapStopped and ProjectErrors pass as they are
        converted = plainly(error, "swapping the build in")
        if converted is error:
            raise
        raise converted from None


def _swap(conn: Any, plan: SwapPlan, say: Callable[[str], None], sleep: Callable[[float], None]) -> None:
    started = time.monotonic()
    moved = _swap_pairs(conn, plan.database, list(plan.schemas), "build", sleep)
    seconds = time.monotonic() - started
    swapped = [final for final, _, was_swap in moved if was_swap]
    kept, trouble = [], []
    for final, build, was_swap in moved:
        if not was_swap:
            continue  # renamed into place: nothing was replaced
        previous = f"{final}__ML_PREV"
        try:
            conn.execute(f"drop schema if exists {plan.database}.{previous} cascade")
            if plan.keep_previous:
                conn.execute(f"alter schema {plan.database}.{build} rename to {plan.database}.{previous}")
                kept.append(previous)
            else:
                conn.execute(f"drop schema if exists {plan.database}.{build} cascade")
        except Exception as error:  # noqa: BLE001 - the new build is in; this is housekeeping
            trouble.append(f"  ! What {final} held before stays as {build} ({first_line(error)}); "
                           "a later build drops it after a day.")
    renamed = {build for _, build, _ in moved}
    try:
        others = [n for n in _schemas(conn, plan.database, f"{plan.main}__ML_B{_id_of(plan)}") if n not in renamed]
    except Exception:  # noqa: BLE001
        others = []
    for name in others:  # this build's own extra schemas (dbt's test failures), never swapped
        _drop_quietly(conn, plan.database, name)
    order = [plan.main] + [f for f, _ in plan.schemas[:-1]]
    shown = [f for f in order if any(f == m[0] for m in moved)]
    verb = "swapped in" if swapped else "put"
    text = f"  · {verb} {listed(shown)}{' in place' if not swapped else ''} · {seconds:.1f} s"
    if swapped:
        main_kept = f"{plan.main}__ML_PREV"
        if kept:
            text += f"; the previous build is kept as {main_kept if main_kept in kept else listed(kept)}"
        elif not plan.keep_previous:
            text += "; the previous build was dropped"
    say(text)
    for line in trouble:
        say(line)


def _swap_pairs(conn: Any, database: str, pairs: list[tuple[str, str]], what: str,
                sleep: Callable[[float], None], outcome: str = "") -> list[tuple[str, str, bool]]:
    """Moves each (final, copy) pair in order; returns (final, copy, swapped) for each.
    See swap()."""
    names = {final for final, _ in pairs} | {build for _, build in pairs}
    prefix = _common_prefix(names)
    present = _schemas(conn, database, prefix)
    before: dict[str, tuple[bool, datetime | None]] = {}
    for final, build in pairs:
        if build not in present:
            raise ProjectError(f"{database}.{build}, the {what}'s copy of {final}, is gone, so nothing was swapped.")
        before[final] = (final in present, _created(present[build]))
    moved: list[tuple[str, str, bool]] = []
    failures = 0
    pending = list(pairs)
    while pending:
        final, build = pending[0]
        existed, copy_created = before[final]
        statement = (f"alter schema {database}.{final} swap with {database}.{build}" if existed
                     else f"alter schema {database}.{build} rename to {database}.{final}")
        try:
            conn.execute(statement)
        except BaseException as error:  # Ctrl+C too: what moved is said either way
            interrupted = isinstance(error, (KeyboardInterrupt, SystemExit))
            state = _moved(conn, database, final, build, existed, copy_created)
            if state is True:  # it ran: the error came after (a lost reply)
                moved.append((final, build, existed))
                pending.pop(0)
                if not interrupted or not pending:
                    continue  # a stop after the last statement: the swap is whole
                state = False  # the next statement never ran
            elif not interrupted:
                failures += 1
                if failures <= RETRIES:
                    sleep(min(2.0 ** (failures - 1), 8.0))
                    continue
            stopped = _stopped(database, moved, pending, state, error, what)
            if interrupted:
                if stopped is not None:
                    error.swap_ending = str(stopped)  # type: ignore[attr-defined]
                    error.swap_undo = stopped.undo  # type: ignore[attr-defined]
                raise
            if stopped is None:  # nothing moved: the copies can go, as for any failure before the swap
                converted = plainly(error, f"swapping {final} in", outcome)
                if converted is error:
                    raise
                raise converted from None
            raise stopped from None
        moved.append((final, build, existed))
        pending.pop(0)
    return moved


def _moved(conn: Any, database: str, final: str, build: str, existed: bool,
           copy_created: datetime | None) -> bool | None:
    """Whether a swap statement that failed had run anyway: the schema named `final`
    now has the copy's creation time (a swap moves names, not schemas), or a rename
    left only `final`. None when that can't be checked."""
    try:
        present = _schemas(conn, database, _common_prefix({final, build}))
    except BaseException:  # noqa: BLE001 - still no connection
        return None
    if not existed:
        return final in present and build not in present
    if final not in present or build not in present or copy_created is None:
        return None
    return _created(present[final]) == copy_created


def _stopped(database: str, moved: list[tuple[str, str, bool]], pending: list[tuple[str, str]],
             state: bool | None, error: BaseException, what: str) -> SwapStopped | None:
    """The error for a swap that couldn't finish, or None when nothing moved and
    nothing is in doubt (the caller re-raises the error as it was)."""
    if not moved and state is not None:
        return None
    undo = [f"alter schema {database}.{final} swap with {database}.{build};" if was_swap
            else f"alter schema {database}.{final} rename to {database}.{build};"
            for final, build, was_swap in reversed(moved)]
    interrupted = isinstance(error, (KeyboardInterrupt, SystemExit))
    new = [final for final, _, _ in moved]
    old = [final for final, _ in pending]
    where = "half-way" if new else "before it was clear what moved"
    lines = [f"The swap was stopped {where} (Ctrl+C)." if interrupted else f"The swap stopped {where}: {first_line(error)}."]
    if new:
        lines.append(f"{listed(new)} {'has' if len(new) == 1 else 'have'} the new {what}; {listed(old)} "
                     f"{'still has' if len(old) == 1 else 'still have'} the previous one, so readers may see the two "
                     f"mixed until you undo it or {'build' if what == 'build' else 'ingest'} again.")
    if state is None and pending:
        final, build = pending[0]
        lines.append(f"Whether {final} moved{' too' if new else ''} couldn't be checked: if it holds the new {what} "
                     f"(its creation time is {build}'s before the swap; show schemas in database {database} "
                     f"starts with '{final}'), {'also ' if new else ''}run alter schema {database}.{final} swap with "
                     f"{database}.{build}; to undo it.")
    if undo:
        lines.append("To undo what moved, run:")
        lines += [f"  {line}" for line in undo]
    lines.append(f"The {what}'s copies stay as they are; a later {what} drops them after a day.")
    return SwapStopped("\n".join(lines), undo, new)


def _common_prefix(names: Iterable[str]) -> str:
    names = sorted(names)
    first, last = names[0], names[-1]
    size = 0
    while size < min(len(first), len(last)) and first[size] == last[size]:
        size += 1
    prefix = first[:size]
    return prefix if IDENTIFIER.match(prefix or "-") else first[:1]


def plainly(error: BaseException, doing: str, outcome: str = "") -> BaseException:
    """A connection lost or a statement Snowflake refused, as the ProjectError a build
    and an ingest end with (2.9: never blamed on the SQL); anything else unchanged.
    `doing` says when ("swapping ML_PROD in"); `outcome`, what that left."""
    from .warehouse import DatabaseError

    after = f" {outcome}" if outcome else ""
    if isinstance(error, Uncertain):
        return ProjectError(f"The connection to Snowflake was lost while {doing} ({first_line(error)}).{after} Try "
                            "again; if it keeps happening, check the network (docs/snowflake.md).")
    if isinstance(error, DatabaseError) and not isinstance(error, ProjectError):
        return ProjectError(f"Snowflake refused a statement while {doing}: {first_line(error)}.{after} "
                            "docs/snowflake.md has the grants all-or-nothing builds need; or set atomic: false.")
    return error


def first_line(error: BaseException) -> str:
    lines = [line.strip() for line in str(error).splitlines() if line.strip()]
    return (lines[0] if lines else type(error).__name__)[:300]


def add_schema(conn: Any, plan: SwapPlan, final: str, *, role: str | None = None) -> SwapPlan:
    """with_schema, with the new schema's copy made now (a schema a later step writes
    that dbt didn't, such as an export's, D30.2)."""
    extended = with_schema(plan, final)
    if extended is plan:
        return plan
    final = _name(final, "schema")
    try:
        copy_schema(conn, plan.database, final, extended.build_of(final), _schemas(conn, plan.database, final),
                    role=role)
    except Exception as error:  # noqa: BLE001
        raise plainly(error, f"copying {final}") from None
    return extended


# ---- step 8: a failed build ----------------------------------------------------------------


def discard(conn: Any, plan: SwapPlan) -> None:
    """Step 8: drops every copy of this build (and anything else made under its
    name, such as dbt's test-failure schemas): the live schemas never changed."""
    discard_build(conn, plan.database, plan.main, _id_of(plan))


def list_build(conn: Any, database: str, main: str, build_id: str) -> list[str]:
    """The schemas named <main>__ML_B<build_id>…: one build's copies."""
    prefix = f"{_name(main, 'schema')}__ML_B{_build_id(build_id)}"
    return sorted(_schemas(conn, _name(database, "database"), prefix))


def discard_build(conn: Any, database: str, main: str, build_id: str) -> list[str]:
    """Drops the schemas named <main>__ML_B<build_id>…; returns their names."""
    prefix = f"{_name(main, 'schema')}__ML_B{_build_id(build_id)}"
    dropped = []
    for name in _schemas(conn, _name(database, "database"), prefix):
        conn.execute(f"drop schema if exists {database}.{name} cascade")
        dropped.append(name)
    return dropped


# ---- step 7: the served metrics -------------------------------------------------------------


def rewrite_manifest(manifest: dict, plan: SwapPlan) -> dict:
    """A copy of a manifest (MetricFlow's semantic_manifest.json or dbt's
    manifest.json) whose relations name the final schemas instead of the build's
    copies: every node_relation's schema_name and relation_name, a node's schema
    and relation_name, a time spine's location (D23.3 step 7), so MetricFlow, ml dev,
    bundles, the cloud and dbt's --defer read <S> after the swap."""
    finals = {build.upper(): final for final, build in plan.schemas}

    def schema(value: object) -> object:
        return finals.get(value.upper(), value) if isinstance(value, str) else value

    def relation(value: object) -> object:
        if not isinstance(value, str):
            return value
        parts = re.findall(r'"(?:[^"]|"")*"|[^.]+', value)
        if len(parts) < 2:
            return value
        index = len(parts) - 2
        part = parts[index]
        quoted = part.startswith('"')
        bare = part[1:-1].replace('""', '"') if quoted else part
        final = finals.get(bare.upper())
        if final is None:
            return value
        parts[index] = f'"{final}"' if quoted else final
        return ".".join(parts)

    def walk(value: object) -> object:
        if isinstance(value, dict):
            out = {}
            for key, item in value.items():
                if key in ("schema", "schema_name") and isinstance(item, str):
                    out[key] = schema(item)
                elif key in ("relation_name", "location") and isinstance(item, str):
                    out[key] = relation(item)
                else:
                    out[key] = walk(item)
            return out
        if isinstance(value, list):
            return [walk(item) for item in value]
        return value

    return walk(manifest)


def rewrite_manifest_file(path: Path, plan: SwapPlan) -> None:
    """rewrite_manifest on a JSON file, in place (dbt's manifest kept with the build)."""
    if not path.is_file():
        return
    data = json.loads(path.read_text(encoding="utf-8"))
    path.write_text(json.dumps(rewrite_manifest(data, plan)), encoding="utf-8", newline="\n")


# ---- step 3: views ---------------------------------------------------------------------------

# Snowflake resolves an unqualified name in a view in the view's own schema, at query
# time, so a view whose same-schema references carry no database and schema reads the
# swapped-in tables. dbt 1.5+ lets the root project override ref (dbt's docs rename a
# database the same way). Parsing (execute false) and every build that isn't atomic get
# dbt's own ref unchanged.
_REF_MACRO = """\
{header}{{%- macro ref() -%}}
  {{%- set version = kwargs.get('version') or kwargs.get('v') -%}}
  {{%- if varargs | length > 1 -%}}
    {{%- set relation = builtins.ref(varargs[0], varargs[1], version=version) -%}}
  {{%- else -%}}
    {{%- set relation = builtins.ref(varargs[0], version=version) -%}}
  {{%- endif -%}}
  {{%- if not execute or not var('ml_atomic', false) or model is not defined or model.resource_type != 'model' -%}}
    {{{{ return(relation) }}}}
  {{%- endif -%}}
  {{%- if relation.schema is none or relation.database is none -%}}
    {{{{ return(relation) }}}}
  {{%- endif -%}}
  {{%- set root = target.schema | upper -%}}
  {{%- set schema = relation.schema | upper -%}}
  {{%- set inside = (relation.database | upper) == (target.database | upper)
                   and (schema == root or schema.startswith(root ~ '_')) -%}}
  {{%- set kind = config.get('materialized') -%}}
  {{%- if not inside or kind not in ('view', 'materialized_view', 'dynamic_table') -%}}
    {{{{ return(relation) }}}}
  {{%- endif -%}}
  {{%- if kind == 'view' and schema == (this.schema | upper) and (relation.database | upper) == (this.database | upper) -%}}
    {{{{ return(relation.include(database=false, schema=false)) }}}}
  {{%- endif -%}}
  {{%- set final = (var('ml_schema', root) | upper) ~ schema[root | length:] -%}}
  {{%- set label = 'a view' if kind == 'view' else ('a materialized view' if kind == 'materialized_view' else 'a dynamic table') -%}}
  {{%- set other = 'another schema' if kind == 'view' else 'a schema' -%}}
  {{%- set fix = '{{{{' ~ " config(materialized='table') " ~ '}}}}' -%}}
  {{{{ exceptions.raise_compiler_error('{folder}' ~ model.original_file_path ~ ' is ' ~ label ~ ' that reads ' ~ final ~ ', ' ~ other ~ ' of this build. After the swap it would read the old data. Make it a table: ' ~ fix ~ '.') }}}}
{{%- endmacro %}}
"""


def _macro_folders(project: Project) -> list[Path]:
    """The project's macro paths (dbt_project.yml's macro-paths, default macros)."""
    import yaml

    try:
        config = yaml.safe_load((project.pipeline / "dbt_project.yml").read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError, yaml.YAMLError):
        config = {}
    paths = config.get("macro-paths") if isinstance(config, dict) else None
    paths = [p for p in paths if isinstance(p, str)] if isinstance(paths, list) else []
    safe = [p for p in paths if _SAFE_PATH.match(p) and ".." not in Path(p).parts and not Path(p).is_absolute()]
    return [project.pipeline / p for p in (safe or ["macros"])]


def pipeline_folder(project: Project) -> str:
    """The dbt project's folder as messages name files in it: "pipeline/"."""
    try:
        text = project.pipeline.relative_to(project.root).as_posix()
    except ValueError:
        return ""
    return f"{text}/" if text not in ("", ".") and _SAFE_PATH.match(text) else ""


def _written_by_ml(path: Path) -> bool:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read(len(REF_HEADER)) == REF_HEADER
    except OSError:
        return False


def write_ref_macro(project: Project) -> Path:
    """Step 3: writes <first macro path>/ml/ml_ref.sql (git-ignored, header-marked, like
    the generated model folders) and returns its path."""
    path = _macro_folders(project)[0] / REF_FILE
    if path.exists() and not _written_by_ml(path):
        raise ProjectError(f"{path.relative_to(project.root).as_posix()} wasn't written by ml build. ml build owns "
                           "that file: move yours elsewhere.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(_REF_MACRO.format(header=REF_HEADER, folder=pipeline_folder(project)), encoding="utf-8",
                    newline="\n")
    return path


def remove_ref_macro(project: Project) -> None:
    """Deletes ml's ref override, when ml wrote it (a build that isn't atomic)."""
    for folder in _macro_folders(project):
        path = folder / REF_FILE
        if path.is_file() and _written_by_ml(path):
            path.unlink(missing_ok=True)


def own_ref_macros(project: Project) -> list[str]:
    """The project's own files that define a macro named ref (D23.3 step 0): ml's
    override needs the name, and dbt refuses two."""
    found = []
    for macros in _macro_folders(project):
        ours = macros / REF_FILE
        if not macros.is_dir():
            continue
        for path in sorted(macros.rglob("*.sql")):
            if path == ours:
                continue
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if _REF_DEFINITION.search(text):
                found.append(path.relative_to(project.root).as_posix())
    return found


def refusal(where: str, problems: Sequence[str]) -> str:
    """The message for a build the preflight stops."""
    if len(problems) == 1:
        return f"An all-or-nothing build of {where} can't start: {problems[0]}"
    return f"An all-or-nothing build of {where} can't start:\n" + "\n".join(f"- {p}" for p in problems)


# ---- D22.7: an ingest ---------------------------------------------------------------------------


def swap_raw(conn: Any, settings: SnowflakeSettings, source: str, load: Callable[[str], None],
             checks: Callable[[str], list[str]], say: Callable[[str], None], *,
             sleep: Callable[[float], None] | None = None, now: datetime | None = None,
             copy_id: str | None = None) -> None:
    """An all-or-nothing load of one source (D22.7): clones <S>_RAW_<SOURCE> to
    <S>_RAW_<SOURCE>__ML_I<ID> (or creates it empty on the first load) with the
    schema's grants, calls load(copy) (dlt with that dataset name: its state travels
    inside the clone; ml passes enable_dataset_name_normalization=False, or dlt would
    rewrite the __), runs checks(copy), and only when they return no problem swaps the
    copy in and drops the old schema and dlt's staging one. Any failure drops the
    copy: nothing changed (ChecksFailed when the checks said why)."""
    try:
        _swap_raw(conn, settings, source, load, checks, say, sleep=sleep or time.sleep, now=now, copy_id=copy_id)
    except Exception as error:  # noqa: BLE001
        converted = plainly(error, f"loading {source} all or nothing", "Nothing was changed.")
        if converted is error:
            raise
        raise converted from None


def _swap_raw(conn: Any, settings: SnowflakeSettings, source: str, load: Callable[[str], None],
              checks: Callable[[str], list[str]], say: Callable[[str], None], *,
              sleep: Callable[[float], None] = time.sleep, now: datetime | None = None,
              copy_id: str | None = None) -> None:
    names = names_for(settings)
    database, role = names.database, _name(settings.role, "role")
    raw = names.raw(_name(source, "source"))
    copy = names.ingest_copy(source, copy_id or new_id())
    staging = copy + "_STAGING"
    present = _schemas(conn, database, raw)
    now = now or datetime.now(timezone.utc)
    for name, row in present.items():  # the copies of an ingest that crashed
        created = _created(row)
        if names.ingest_id_of(source, name) and name not in (copy, staging) and created and now - created > LEFTOVER_AGE:
            conn.execute(f"drop schema if exists {database}.{name} cascade")
    if raw in present:
        owner = str(present[raw].get("owner") or "")
        if owner not in _roles(conn, role):
            raise ProjectError(
                f"{role} doesn't own {database}.{raw} ({owner or 'another role'} does), and Snowflake swaps only "
                f"schemas the role owns. Run: grant ownership on schema {database}.{raw} to role {role} copy current "
                f"grants; or {OFF}.")
    started = time.monotonic()
    made: list[str] = []
    try:
        copy_schema(conn, database, raw, copy, present, role=role, made=made)
        load(copy)
        problems = [p for p in (checks(copy) or []) if p]
        if problems:
            raise ChecksFailed(problems)
        moved = _swap_pairs(conn, database, [(raw, copy)], "ingest", sleep, "Nothing was changed.")
    except SwapStopped as stopped:
        # One schema: either the new rows went in (the copy now holds the old ones) or
        # nothing changed. Either way the copy can go.
        for name in (copy, staging):
            _drop_quietly(conn, database, name)
        raise ProjectError(f"{database}.{raw} may or may not have the new rows: the swap couldn't be confirmed "
                           f"({str(stopped).splitlines()[0]}). Run ml ingest again; the source loads from wherever "
                           "its data now is.") from None
    except BaseException as error:
        for name in (copy, staging):
            _drop_quietly(conn, database, name)
        converted = plainly(error, f"loading {raw} all or nothing", "Nothing was changed.")
        if converted is error:
            raise
        raise converted from None
    for name in ((copy, staging) if moved and moved[0][2] else (staging,)):
        _drop_quietly(conn, database, name)  # the old raw schema, and dlt's staging copy
    verb = "swapped in" if moved and moved[0][2] else "put in place"
    say(f"  · {verb} {raw} · {time.monotonic() - started:.1f} s")
