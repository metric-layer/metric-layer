"""Builds of a dbt project people already had, which `ml init` set ml up beside
(`profiles: generate` in ml.yml; Project.adopted).

ml never changes their files, so what their project needs is arranged around it:

- **Their own DuckDB file** (`warehouse: sources_from`). A DuckDB project's raw tables usually
  sit in the file dbt builds into, and ml builds into a file of its own. So dbt gets their file
  attached read-only, and each table in it that dbt doesn't build (sources, snapshots, tables a
  model names outright) gets a view of the same name in the new build. Nothing is copied and
  their file is never written.
- **Seeds that stand in for sources.** A project like Jaffle Shop loads its sources with
  `dbt seed`. dbt sees no link between the two, so those seeds run first.
- **Models that are views over files or over their database.** Serving opens ml's file alone,
  locked, so a view that reads anything else couldn't be read. The ones metrics read, time
  spines included, are kept as tables, made by dbt's own connection (its extensions, secrets
  and attached databases).
- **A metric that doesn't work.** In a project ml made, it fails the build. Here it may be old
  and none of ml's business, so it is left out, by name, and the rest are served.
- **Number formats and labels.** dbt has no number formats, so metrics that don't set
  `config.meta.format` get one from their kind and name: a ratio shown as a whole number would
  read 0. Dimensions without a label get one from their name.
"""

from __future__ import annotations

import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Mapping

from .files import ProjectError, plain

if TYPE_CHECKING:
    from .engine import Engine
    from .project import Project
    from .targets import Target
    from .warehouse import BuildContext

RAW_ATTACH = {"path": "{{ env_var('ML_RAW_PATH') }}", "alias": "raw", "read_only": True}
SEED = "resource_type:seed,{}"  # one seed for dbt, and nothing else that has its name
TAKEN_ALIASES = {"raw", "main", "temp", "system", "memory"}
SHOWN = 6  # names listed before "and 12 more"


def listed(names: list[str], limit: int = SHOWN) -> str:
    """"a, b and c", or "a, b, c and 12 more"."""
    names = list(names)
    if len(names) > limit:
        return f"{', '.join(names[:limit])} and {len(names) - limit} more"
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1] if names else ""


# ---- their own DuckDB file ----------------------------------------------------------------


def own_file(project: Project, target: Target, env: Mapping[str, str] | None = None) -> Path | None:
    """The DuckDB file the project's own dbt builds, from `sources_from` (relative to ml.yml)."""
    from .dbtprofile import render

    value = target.settings.get("sources_from") if target.type == "duckdb" else None
    if not value:
        return None
    own = project.root / str(render(value, os.environ if env is None else env, "ml.yml, sources_from")).strip()
    for made, what in ((target.path, "the file ml builds"), (target.raw_path, "the file ml keeps ingested data in")):
        if made is not None and own.resolve() == Path(made).resolve():
            raise ProjectError(f"ml.yml: sources_from names {what}, {_shown(project, own)}, so a build would replace your data. "
                               "Give ml another file, like path: data/ml.duckdb under warehouse:, or name your own in sources_from.")
    return own


def own_alias(target: Target, own: Path) -> str:
    """What their file is attached as: its own name, as dbt knows it, so a source with
    `database: shop` still finds it; another when something else has that name."""
    name = own.stem
    others = {str(entry.get("alias") or "").lower() for entry in (target.settings.get("profile") or {}).get("attach") or []
              if isinstance(entry, Mapping)}
    taken = TAKEN_ALIASES | others | {target.path.stem.lower()}
    while name.lower() in taken:
        name += "_dbt"
    return name


def attachments(project: Project, target: Target) -> list[dict]:
    """The databases dbt attaches in a profile ml writes: the ingested data, unless this is a
    project without any (a catalog named raw would clash with a schema of that name), then the
    project's own attachments, then its own file, read-only."""
    if not project.adopted:
        return [dict(RAW_ATTACH)]
    from . import ingest

    found = [dict(RAW_ATTACH)] if ingest.find_sources(project) else []
    # read-only, whatever the profile says: ml never writes to a database of theirs
    found += [_read_only(plain(entry)) for entry in (target.settings.get("profile") or {}).get("attach") or []
              if isinstance(entry, Mapping)]
    own = own_file(project, target)
    if own is not None and own.is_file():
        # in quotes: dbt writes the alias into SQL as it is, and a file can be called jaffle-shop.duckdb
        found.append({"path": own.resolve().as_posix(), "alias": _quoted(own_alias(target, own)), "read_only": True})
    return found


def _read_only(entry: dict) -> dict:
    options = entry.get("options")
    if isinstance(options, dict):  # said once: dbt-duckdb refuses it in both places
        entry["options"] = {key: value for key, value in options.items() if str(key).lower() != "read_only"}
    return {**entry, "read_only": True}


VARIABLE = re.compile(r"""env_var\(\s*['"]([A-Za-z_][A-Za-z0-9_]*)['"]""")


def masked(context: Any, text: str) -> str:
    """dbt's output with the value of each variable the project's profile reads shown as
    $NAME. dbt hides only DBT_ENV_SECRET_* itself."""
    project, target = getattr(context, "project", None), getattr(context, "target", None)
    if not getattr(project, "adopted", False) or target is None:
        return text
    names = set(VARIABLE.findall(json.dumps(plain(dict(target.settings)), default=str)))
    for name, value in sorted(((name, os.environ.get(name) or "") for name in names), key=lambda pair: -len(pair[1])):
        if len(value) >= 4:  # shorter ones, like 1 or dev, are in every line
            for shown in _spellings(value):
                text = text.replace(shown, f"${name}")
    return text


def _spellings(value: str) -> list[str]:
    """A value as an error may show it, longest first: as it is, as a path on Windows (a \\ for
    each /) or with / for each \\, and each of those inside quotes, where a \\ is written twice."""
    found = {value, value.replace("/", "\\"), value.replace("\\", "/")}
    found |= {each.replace("\\", "\\\\") for each in found}
    return sorted(found, key=len, reverse=True)


def _external(node: Mapping) -> bool:
    """A source dbt-duckdb reads from a file or a plugin, not from a table."""
    config = node.get("config") if isinstance(node.get("config"), Mapping) else {}
    places = (node.get("meta"), node.get("source_meta"), config.get("meta"), config, node)
    return any(isinstance(place, Mapping) and (place.get("external_location") or place.get("plugin")) for place in places)


def _name(node: Mapping) -> tuple[str, str]:
    table = node.get("identifier") or node.get("alias") or node.get("name") or ""
    return str(node.get("schema") or "").lower(), str(table).lower()


def needed_tables(manifest: Mapping, catalog: str, own: set[str] = frozenset()) -> dict[tuple[str, str], str]:
    """(schema, table) -> what it is ("source" or "snapshot") for each table models read that
    dbt itself doesn't build in `catalog` (or in a database called one of `own`)."""
    nodes = manifest.get("nodes") or {}
    read = {key for node in nodes.values() if node.get("resource_type") == "model"
            for key in (node.get("depends_on") or {}).get("nodes") or []}
    databases = {catalog.lower(), *(name.lower() for name in own)}
    found = {}
    for key, source in (manifest.get("sources") or {}).items():
        meta = {**(source.get("source_meta") or {}), **(source.get("meta") or {})}
        if key in read and not _external(source) and not meta.get("ml_ingestion") \
                and str(source.get("database") or "").lower() in databases:
            found[_name(source)] = "source"
    for key, node in nodes.items():
        if key in read and node.get("resource_type") == "snapshot" and str(node.get("database") or "").lower() in databases:
            found[_name(node)] = "snapshot"
    from .predictions import SOURCE

    return {name: kind for name, kind in found.items() if name[0] != SOURCE}


def built_tables(manifest: Mapping) -> set[tuple[str, str]]:
    """(schema, table) of everything a build makes: each model and seed, and the saved
    queries' exports, which their own database may hold from dbt."""
    built = {_name(node) for node in (manifest.get("nodes") or {}).values() if node.get("resource_type") in ("model", "seed")
             and (node.get("config") or {}).get("materialized") != "ephemeral"}
    for query in (manifest.get("saved_queries") or {}).values():
        for export in query.get("exports") or []:
            config = export.get("config") or {}
            built.add((str(config.get("schema_name") or "main").lower(), str(config.get("alias") or export.get("name")).lower()))
    return built


def link(project: Project, target: Target, building: Path, manifest: Mapping) -> set[tuple[str, str]]:
    """Views of their own tables in a DuckDB file ml makes; the names, lower case. Nothing
    when ml.yml names no file of theirs, or it isn't there."""
    from .warehouse import link_tables

    own = own_file(project, target)
    if own is None or not own.is_file():
        return set()
    return link_tables(building, own, own_alias(target, own), built_tables(manifest), _shown(project, own))


def their_tables(project: Project, target: Target) -> set[tuple[str, str]]:
    """(schema, table) of everything in their own DuckDB file."""
    from .warehouse import tables_in

    own = own_file(project, target) if project.adopted else None
    return tables_in(own) if own is not None and own.is_file() else set()


def writes_files(manifest: Mapping) -> list[tuple[str, str]]:
    """Models that name the file they write (dbt-duckdb's `external` with a `location`). The
    ones that don't name one go to ml's folder (dbt.write_profile's external_root)."""
    found = []
    for node in (manifest.get("nodes") or {}).values():
        config = node.get("config") or {}
        if node.get("resource_type") == "model" and config.get("materialized") == "external" and config.get("location"):
            found.append((str(node.get("name")), str(config["location"])))
    return sorted(found)


def seeds_for_sources(manifest: Mapping) -> list[str]:
    """Seeds that make a table the project also declares as a source: they run before the
    models, which dbt doesn't know read them."""
    sources = {_name(node) for node in (manifest.get("sources") or {}).values()}
    return sorted(str(node.get("name")) for node in (manifest.get("nodes") or {}).values()
                  if node.get("resource_type") == "seed" and _name(node) in sources)


def missing_tables(missing: Mapping[tuple[str, str], str], own: str | None, disabled_seeds: list[str]) -> str:
    """The sentence for tables models read that ml can't find."""
    names = [".".join(name) for name in sorted(missing)]
    many = len(names) != 1
    where = f"{'are' if many else 'is'}n't in {own}" if own else f"{'are' if many else 'is'}n't in any database ml knows of"
    text = f"Your models read {len(names)} table{'s' if many else ''} that {where}: {listed(names)}."
    if disabled_seeds:
        text += (f"\nThis project has seeds with {'those names' if many else 'that name'}, turned off. If a variable turns them on, "
                 "put it in ml.yml, like:\n  dbt:\n    vars: {load_source_data: true}")
    elif any(kind == "snapshot" for kind in missing.values()):
        text += "\nTake snapshots with your own dbt snapshot, then run ml build again."
    elif own:
        text += "\nLoad them the way you do for dbt, then run ml build again."
    else:
        text += "\nIf they are in a DuckDB file of yours, name it in ml.yml: warehouse: sources_from: your.duckdb."
    return text


def disabled_seeds(manifest: Mapping, missing: Mapping[tuple[str, str], str]) -> list[str]:
    found = []
    for key, versions in (manifest.get("disabled") or {}).items():
        for node in versions if isinstance(versions, list) else [versions]:
            if str(key).startswith("seed.") and isinstance(node, Mapping) and _name(node)[1] in {table for _, table in missing}:
                found.append(str(node.get("name")))
    return sorted(set(found))


def prepare(project: Project, target: Target, ctx: BuildContext, say: Callable[[str], None]) -> None:
    """Before a build's first dbt build: reads the project, puts views of their tables in the
    new file, and loads the seeds that stand in for sources. DuckDB only: on Snowflake every
    schema is within reach."""
    if target.type != "duckdb":
        return
    from . import calendar, dbtsteps
    from .dbt import run_dbt

    ctx.vars = {**ctx.vars, **calendar.dbt_vars(project)}  # as the build's own dbt commands have them, so they reuse this read
    run = dbtsteps._dbt(ctx, ["parse"], results=None)
    if run.code != 0:
        raise dbtsteps._failed("dbt couldn't read the project", run)
    ctx.parsed = True  # the build's first dbt command reuses this read
    manifest = json.loads((project.dbt_target / "manifest.json").read_text(encoding="utf-8"))
    own = own_file(project, target)
    shown = _shown(project, own) if own is not None else None
    linked = link(project, target, Path(ctx.warehouse_path), manifest)
    if linked:
        say(f"  · reading {len(linked)} table{'s' * (len(linked) != 1)} from {shown}, which ml never writes to")
    for name, location in writes_files(manifest):
        say(f"  ! {name} writes the file {location}, as it does with your own dbt")
    present = built_tables(manifest) | linked
    needed = needed_tables(manifest, target.path.stem, {own_alias(target, own)} if own is not None else set())
    missing = {name: kind for name, kind in needed.items() if name not in present}
    hooks = any(str(key).startswith("operation.") for key in manifest.get("nodes") or {})
    if missing and not hooks and not getattr(ctx, "partial", False):  # an on-run-start hook may make them
        raise ProjectError(missing_tables(missing, shown, disabled_seeds(manifest, missing)))
    seeds = [] if getattr(ctx, "partial", False) else seeds_for_sources(manifest)
    ctx.seeded = Counter()
    ctx.seeds = seeds
    if seeds:
        ctx.seeded = run_dbt(ctx, ["seed", "--select", *(SEED.format(name) for name in seeds)])


def _shown(project: Project, path: Path) -> str:
    from .buildinfo import relative

    return relative(project, path)


VAR_WITHOUT_DEFAULT = re.compile(r"""\bvar\(\s*['"]([A-Za-z_][A-Za-z0-9_.]*)['"]\s*\)""")
VAR_THAT_CAN_BE_MISSING = re.compile(r"""\bvar(?:\(\s*['"]([A-Za-z_][A-Za-z0-9_.]*)['"]\s*,|\.has_var\(\s*['"]([A-Za-z_][A-Za-z0-9_.]*)['"])""")
REQUIRED_VAR = re.compile(r"Required var '([^']+)' not found")


def vars_without_values(manifest: Mapping, package: str, known: Mapping[str, Any]) -> list[str]:
    """Vars the project's own models read with no default and nobody gives a value. dbt reads a
    project without them and stops only when it builds. `known` is dbt_project.yml's vars
    (one level of packages below) and ml.yml's."""
    names = set(known)
    for value in known.values():
        if isinstance(value, Mapping):
            names |= set(value)
    found: set[str] = set()
    for node in [*(manifest.get("nodes") or {}).values(), *(manifest.get("macros") or {}).values()]:
        if isinstance(node, Mapping) and node.get("package_name") == package:
            code = str(node.get("raw_code") or node.get("macro_sql") or "")
            found |= set(VAR_WITHOUT_DEFAULT.findall(code))
            names |= {name for pair in VAR_THAT_CAN_BE_MISSING.findall(code) for name in pair if name}
    return sorted(found - names)


def build_hint(output: str) -> str:
    """What to do about a failed dbt command, when it's something ml.yml settles; "" otherwise."""
    found = REQUIRED_VAR.search(output)
    return f"\nGive the var {found.group(1)} a value in ml.yml, like:\n  dbt:\n    vars: {{{found.group(1)}: …}}" if found else ""


# ---- models serving couldn't read -----------------------------------------------------------


def keep_readable(project: Project, target: Target, ctx: BuildContext, say: Callable[[str], None]) -> None:
    """After a dbt build: a view metrics read that needs more than ml's own file (a Parquet
    file, their database, an extension) becomes a table, made in dbt's own connection. Time
    spines count too. One that can't be kept is said, and its metrics are left out later."""
    if target.type != "duckdb":
        return
    from .warehouse import unreadable_views

    manifest = json.loads(project.dbt_manifest.read_text(encoding="utf-8"))
    views = unreadable_views(Path(ctx.warehouse_path), sorted(_read_by_metrics(manifest)))
    if not views:
        return
    setup = _start_hooks(project)
    kept = views if _keep(ctx, target, views, setup) is None else []
    if not kept:  # one of them can't be: the others still can
        for view in views:
            why = _keep(ctx, target, [view], setup)
            if why is None:
                kept.append(view)
            else:
                say(f"  ! {view[1]} reads data outside ml's file and couldn't be kept as a table: {why}\n"
                    "    Make it a table in your project, with {{ config(materialized='table') }}, for its metrics to work.")
    if kept:
        many = len(kept) != 1
        say(f"  · {listed([name for _, name in kept])} {'read' if many else 'reads'} data outside ml's file, "
            f"so ml keeps {'each' if many else 'it'} as a table")


def _read_by_metrics(manifest: Mapping) -> set[tuple[str, str]]:
    """(schema, table) of every semantic model's table and every time spine."""
    config = manifest.get("project_configuration") or {}
    places = [*(manifest.get("semantic_models") or []), *(config.get("time_spines") or [])]
    found = {(str(place["node_relation"].get("schema_name")), str(place["node_relation"]["alias"])) for place in places
             if (place.get("node_relation") or {}).get("alias")}
    for older in config.get("time_spine_table_configurations") or []:  # a spine without YAML, "db"."schema"."table"
        parts = [part.strip('"') for part in str(older.get("location") or "").split(".")]
        if len(parts) >= 2:
            found.add((parts[-2], parts[-1]))
    return found


def _keep(ctx: BuildContext, target: Target, views: list[tuple[str, str]], setup: list[str]) -> str | None:
    """Turns views into tables of the same name; why not, or None when it worked."""
    from . import dbtsteps

    catalog, statements = target.path.stem, list(setup)
    for schema, name in views:
        view, table = _quoted(catalog, schema, name), _quoted(catalog, schema, f"{name}__ml_table")
        statements += [f"create or replace table {table} as select * from {view}", f"drop view {view}",
                       f"alter table {table} rename to {_quoted(name)}"]
    run = dbtsteps._dbt(ctx, ["run-operation", "run_query", "--args", json.dumps({"sql": ";\n".join(statements)})],
                        results=None, fresh=False)
    if run.code == 0:
        return None
    lines = [re.sub(r"^\d\d:\d\d:\d\d\s+", "", line).strip() for line in run.lines]
    return next((line for line in lines if re.search(r"\bError: ", line)), lines[-1] if lines else "dbt didn't say why")


HOOK_SQL = re.compile(r"^\s*(attach|load|install|set|pragma|create\s+(or\s+replace\s+)?(temp(orary)?\s+)?(secret|macro|function))\b", re.I)


def _start_hooks(project: Project) -> list[str]:
    """The SQL of the on-run-start hooks dbt has just run that set up a connection (attached
    databases, extensions, secrets, settings): run-operation runs no hooks, and a view may
    need them. Hooks that write aren't repeated."""
    from .build import _read_json

    found = []
    nodes = _read_json(project.dbt_target / "manifest.json").get("nodes") or {}
    for result in _read_json(project.dbt_target / "run_results.json").get("results") or []:
        key = str(result.get("unique_id") or "")
        if key.startswith("operation.") and "on-run-start" in ((nodes.get(key) or {}).get("tags") or []):
            found += [part.strip() for part in str(result.get("compiled_code") or "").split(";") if HOOK_SQL.match(part)]
    return found


def _quoted(*parts: str) -> str:
    return ".".join('"' + part.replace('"', '""') + '"' for part in parts)


# ---- metrics that don't work, and number formats --------------------------------------------


def settle_metrics(project: Project, engine: Engine, manifest: dict, dbt_manifest: dict,
                   say: Callable[[str], None]) -> bool:
    """Runs every metric once and leaves out the ones that fail, by name; gives the rest a
    number format when they set none. Changes the built metrics (`manifest`, and
    `dbt_manifest`'s) in place and returns whether it did. Raises when no metric works."""
    from .build import _first_line, _metric_file
    from .warehouse import DatabaseError

    failed: dict[str, str] = {}
    for name in engine.metrics:
        try:
            engine.ranges[name] = engine.time_range(name)
        except (ProjectError, DatabaseError) as error:
            failed[name] = _first_line(error)
    if failed and len(failed) == len(engine.metrics):
        name, why = next(iter(failed.items()))
        raise ProjectError(f"None of your {len(failed)} metrics runs. The first:\n"
                           f"{_metric_file(project, dbt_manifest, name)}: {name}. {why}")
    engine.left_out = failed
    if failed:
        many = len(failed) != 1
        say(f"  ! {len(failed)} metric{'s' if many else ''} {'don' if many else 'doesn'}'t work, so ml leaves "
            f"{'them' if many else 'it'} out. The other {len(engine.metrics) - len(failed)} are served.")
        for name, why in list(failed.items())[:SHOWN]:
            say(f"      {name} ({_metric_file(project, dbt_manifest, name)}): {why}")
        if len(failed) > SHOWN:
            say(f"      and {len(failed) - SHOWN} more")
        manifest["metrics"] = [m for m in manifest.get("metrics") or [] if m.get("name") not in failed]
        manifest["saved_queries"] = [q for q in manifest.get("saved_queries") or [] if not _uses(q, failed)]
        for kind in ("metrics", "saved_queries"):
            nodes = dbt_manifest.get(kind)
            if isinstance(nodes, dict):
                dbt_manifest[kind] = {key: node for key, node in nodes.items()
                                      if (node.get("name") not in failed if kind == "metrics" else not _uses(node, failed))}
    changed = [add_formats(manifest), add_labels(manifest), bool(failed)]
    return any(changed)


def _uses(saved_query: Mapping, metrics: Mapping[str, str]) -> bool:
    return any(str(name) in metrics for name in (saved_query.get("query_params") or {}).get("metrics") or [])


PERCENT_WORDS = {"pct", "percent", "percentage", "rate", "share", "margin"}
CHANGE_WORDS = {"growth", "change", "delta", "mom", "yoy", "wow", "qoq"}
MONEY_WORDS = {"revenue", "sales", "spend", "spent", "cost", "costs", "price", "amount", "billing", "billings", "mrr", "arr",
               "gmv", "profit", "income", "usd", "dollars", "cogs", "ltv", "cac", "cpa", "aov", "tax", "refunded", "payment"}
COUNT_WORDS = {"count", "number", "num", "n", "orders", "users", "customers"}


def guess_format(name: str, kind: str, agg: str | None = None, expr: str | None = None) -> str | None:
    """How a metric's numbers read best when nobody said: `percent`, `currency`, `number`
    (decimals kept), or None for ml's default, whole numbers."""
    words = [word for word in re.split(r"[^a-z0-9]+", name.lower()) if word]
    found = set(words)
    times_100 = re.search(r"\*\s*100(\.0*)?\b|\b100(\.0*)?\s*\*", expr or "") is not None
    if agg in ("count", "count_distinct", "sum_boolean"):
        return None
    if found & CHANGE_WORDS:
        return "number"  # a difference or a rate: the name doesn't say which
    if found & PERCENT_WORDS:
        return "number" if times_100 or kind not in ("ratio", "derived") else "percent"
    if found & COUNT_WORDS and agg == "sum":
        return None
    if found & MONEY_WORDS or name.lower().startswith("average_order_value"):
        return "currency"
    if kind in ("ratio", "derived") or agg in ("average", "median", "percentile"):
        return "number"
    return None


def add_formats(manifest: dict) -> bool:
    """config.meta.format for each metric without one. A metric's own always wins."""
    changed = False
    for metric in manifest.get("metrics") or []:
        config = metric.get("config") if isinstance(metric.get("config"), dict) else {}
        meta = config.get("meta") if isinstance(config.get("meta"), dict) else {}
        if meta.get("format"):
            continue
        params = metric.get("type_params") or {}
        aggregation = (params.get("metric_aggregation_params") or {}).get("agg")
        found = guess_format(str(metric.get("name") or ""), str(metric.get("type") or ""), aggregation, params.get("expr"))
        if found:
            metric["config"] = {**config, "meta": {**meta, "format": found}}
            changed = True
    return changed


# Dimension names that say nothing without their entity: "Customer type", not "Type".
VAGUE = {"name", "type", "kind", "status", "category", "code", "title", "group", "segment", "tier", "source", "date", "state"}


def add_labels(manifest: dict) -> bool:
    """A label for each dimension without one: "Ordered at", and "Customer type" for a
    customer's `type`. A label the project gives always wins."""
    changed = False
    for model in manifest.get("semantic_models") or []:
        entities = model.get("entities") or []
        primary = model.get("primary_entity") or next((e.get("name") for e in entities if e.get("type") == "primary"), None)
        thing = re.sub(r"_(id|key|sk|pk)$", "", str(primary or model.get("name") or ""))
        for dimension in model.get("dimensions") or []:
            name = str(dimension.get("name") or "")
            if dimension.get("label") or not name:
                continue
            words = f"{thing}_{name}" if name.lower() in VAGUE and thing else name
            dimension["label"] = " ".join(words.replace("_", " ").split()).capitalize()
            changed = True
    return changed
