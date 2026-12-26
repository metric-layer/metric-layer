"""`ml ingest`: loads raw data with dlt (contract 2.2, track P3).

Each file in ingestion/ is one dlt source, named after the file. `ml ingest` runs
the sources into the raw store (rawstore.py): data/raw.duckdb for DuckDB targets,
which dbt attaches read-only as `raw`, or the target's database on Snowflake.
`ml build` never calls an API: it reads what the last ingest stored.

How a run stays safe (2.2's safeguards):

- It holds the project lock, so a build and an ingest never overlap.
- DuckDB: every source runs into a copy of data/raw.duckdb, and the copy is
  swapped in only when every source passed. A failed run changes nothing.
- Snowflake, with the target's atomic on (the default): each source loads a
  clone of its raw schema, swapped in when its own checks pass
  (snowswap.swap_raw, D22.7). A failed source changes nothing; sources that
  passed before it keep their new rows.
- dlt's working folder, data/dlt/pipelines/<source>, is wiped before each run,
  so the raw store is the only state (a kept folder can skip days for good).
- dlt runs in a child process (`python -m metric_layer.ingest --child ...`): it
  installs signal handlers and keeps process-wide state, and the child's exit
  releases the DuckDB lock. The child turns dlt's telemetry off and keeps its
  working files under data/. It prints one JSON line per source on stdout;
  dlt's logs go to stderr, whose tail the parent shows when a source fails.

What `ml build` asks of this module (so build.py is never edited here):

- `prepare_for_build`, before the pipeline step: a source with no data yet gets
  its offline sample (DuckDB), or the build stops; then pipeline/models/ingestion/
  _sources.yml is written from the tables the raw store really holds.
- `check_pipeline`, after the pipeline step: a view that reads raw data is
  refused, because dashboards read the warehouse without data/raw.duckdb.
- `build_info`: what build.json and bundle.json record about each source.
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import traceback
from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Iterable, Iterator, Mapping, Sequence

import yaml

from . import oscompat
from .files import ProjectError, UsageError, suggestion

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target

# A source's name is its file's name: a DuckDB schema, a Snowflake schema's suffix,
# dlt's pipeline and dataset name. 2.2's rule, narrowed to the names dlt keeps as
# they are: its snake_case naming turns `a__b` into `a_b` and `a_` into `ax`, and ml
# would then look for data under the other name (and two files could share one).
# Reserved: DuckDB's and ml's own schemas, and `snapshots`, where `ml snapshot`
# keeps its tables (D29).
SOURCE_NAME = re.compile(r"^[a-z](?:_?[a-z0-9])*\Z")
MAX_SOURCE_NAME = 40
RESERVED = ("main", "predictions", "raw", "ml", "information_schema", "snapshots")
NAME_RULE = (
    "Source names are the file's name: lowercase letters and digits, words joined by single _, "
    f"starting with a letter, at most {MAX_SOURCE_NAME} characters, and not "
    f"{', '.join(RESERVED)}, pg_… or …_staging."
)
SOURCES_FILE = "_sources.yml"
NOTE = "Written by ml build from the ingested data. Edit ingestion/, not this file.\n"
HEADER = "# " + NOTE
TAIL_LINES = 15  # of the child's output, shown when a source fails
NOTHING_CHANGED = "Nothing was changed."
# A Snowflake raw schema dlt keeps as it is (its snake_case naming, upper-cased there).
RAW_SCHEMA = re.compile(r"^[A-Z](?:_?[A-Z0-9])*\Z")
NO_FOLDER = "No ingestion/ folder. Add one with a dlt source, like ingestion/my_api.py. See docs/ingestion.md."
# Part 11's flags of `ml ingest` (D22): the ingestion track after this one builds them.
MAX_BACKFILL_DAYS = 3660  # D22.3 (the cloud's BACKFILL_MAX_DAYS)
DEV_STORE = Path("dev") / "raw.duckdb"  # under data/: --dev's scratch store (D22.6)
DEV_SUFFIX = "__ML_DEV"  # Snowflake: --dev's transient schema, <SCHEMA>_RAW_<SOURCE>__ML_DEV
PYTHON = "python"  # the kind of a source that is a Python file


@dataclass(frozen=True)
class SourceFile:
    """A source in ingestion/, found without importing it."""

    name: str  # the file's name: exchange_rates
    path: Path  # ingestion/exchange_rates.py (or the file of another kind of source)
    samples: Path  # ingestion/samples/exchange_rates/, which may not exist
    sample_tables: dict[str, Path] = field(default_factory=dict)  # table -> CSV file
    kind: str = PYTHON  # "python", or a kind registered with register_source_kind (Part 12: "lake")

    @property
    def has_sample(self) -> bool:
        return bool(self.sample_tables)


@dataclass(frozen=True)
class SourceResult:
    source: str
    ok: bool
    tables: dict[str, dict]  # {"rates": {"new": 90, "total": 2580}}
    replaced_sample: bool
    seconds: float
    error: str | None  # one line; for a source that raised, the tail of its output follows
    warnings: tuple[str, ...] = ()  # "rates: 0 new rows (min_new_rows 1)": printed, recorded, and in ml run's events
    report: dict = field(default_factory=dict, compare=False)  # the child's whole report (checks, freshness, ...)


@dataclass(frozen=True)
class SourceKind:
    """Another kind of source (Part 12, 12.5.3): `find(project)` lists its sources (in
    the parent, cheaply, importing no source code); `make(project, source, settings,
    credentials, limits)` builds the dlt source inside ml ingest's child process."""

    kind: str
    find: Callable[[Project], list[SourceFile]]
    make: Callable[..., object]


_kinds: dict[str, SourceKind] = {}
_registrants: set[str] = set()  # modules the child imports first, so their registrations exist there too


def register_source_kind(kind: str, find: Callable[[Project], list[SourceFile]], make: Callable[..., object]) -> None:
    """Adds a kind of source besides ingestion/<source>.py (Part 12's lake sources).
    The registering module is imported again in the child process, so it must register
    at import, cheaply."""
    if kind == PYTHON or kind in _kinds:
        raise ValueError(f"The source kind {kind} is already registered.")
    caller = sys._getframe(1).f_globals.get("__name__", "")
    if caller in ("", "__main__"):
        raise ValueError("Register source kinds from an importable module: ml ingest's child imports it again.")
    _kinds[kind] = SourceKind(kind, find, make)
    _registrants.add(caller)


# Part 12's kinds of source, as modules (12.5.3): each registers its kind and its settings keys
# when imported. find_sources() and ingest_settings.parse() import them first, so ml ingest, ml
# build, ml freshness and the child process all know them. CC4: lake sources, an
# ingestion/<source>.yml with lake:.
SOURCE_KIND_MODULES = ("lake",)


def load_kinds() -> None:
    """Imports SOURCE_KIND_MODULES, once each (Python keeps a module it has imported). A module
    that is missing or broken fails here, loudly."""
    for name in SOURCE_KIND_MODULES:
        importlib.import_module(f"{__package__}.{name}")


def registrant_modules() -> list[str]:
    """Modules that registered a source kind or settings keys: the child imports them."""
    from .ingest_settings import registrant_modules as settings_modules

    return sorted({*_registrants, *settings_modules()} - {"__main__"})


# ---- sources: found by file name, never imported here -----------------------------


def check_name(name: str) -> str | None:
    """Why `name` can't be a source's name, or None."""
    if not SOURCE_NAME.match(name) or len(name) > MAX_SOURCE_NAME:
        return NAME_RULE
    if name in RESERVED or name.startswith("pg_") or name.endswith("_staging"):
        return NAME_RULE
    return None


def find_sources(project: Project) -> list[SourceFile]:
    """Every source in ingestion/, in name order, with its sample files. Files
    starting with _ hold shared code and are skipped. No source is imported (the
    kinds' own modules are: SOURCE_KIND_MODULES)."""
    load_kinds()
    folder = project.ingestion
    if not folder.is_dir():
        return []
    found = []
    for path in sorted(folder.glob("*.py")):
        if path.name.startswith(("_", ".")) or not path.is_file():  # shared code; hidden files (._x.py)
            continue
        name = path.stem
        problem = check_name(name)
        if problem:
            raise ProjectError(f"{_relative(project, path)} can't be a source. {problem}")
        samples = folder / "samples" / name
        found.append(SourceFile(name, path, samples, _sample_tables(project, samples)))
    for kind in _kinds.values():
        for source in kind.find(project):
            problem = check_name(source.name)
            if problem:
                raise ProjectError(f"{_relative(project, source.path)} can't be a source. {problem}")
            clash = next((other for other in found if other.name == source.name), None)
            if clash is not None:
                raise ProjectError(f"{source.name} is defined twice: {_relative(project, clash.path)} and "
                                   f"{_relative(project, source.path)}. Keep one.")
            if source.kind != kind.kind:
                source = SourceFile(source.name, source.path, source.samples, source.sample_tables, kind.kind)
            found.append(source)
    return sorted(found, key=lambda source: source.name)


def _sample_tables(project: Project, folder: Path) -> dict[str, Path]:
    from .rawstore import TABLE_NAME

    if not folder.is_dir():
        return {}
    tables = {}
    for csv in sorted(folder.glob("*.csv")):
        if csv.name.startswith("."):  # hidden files, like macOS's ._rates.csv
            continue
        if not TABLE_NAME.match(csv.stem):
            raise ProjectError(
                f"{_relative(project, csv)} can't be a sample table. Name each sample after its table as dlt "
                "names it: lowercase letters and digits, words joined by single _, like rates.csv."
            )
        tables[csv.stem] = csv
    return tables


def _relative(project: Project, path: Path) -> str:
    try:
        return path.relative_to(project.root).as_posix()
    except ValueError:
        return path.as_posix()


def _pick(project: Project, found: list[SourceFile], names: Sequence[str] | None) -> list[SourceFile]:
    if not project.ingestion.is_dir():
        raise ProjectError(NO_FOLDER)
    if not found:
        raise ProjectError(
            f"No sources in {_relative(project, project.ingestion)}/. Add a dlt source, like "
            "ingestion/my_api.py. See docs/ingestion.md."
        )
    if not names:
        return found
    by_name = {s.name: s for s in found}
    chosen = []
    for name in dict.fromkeys(names):  # each once, in the order given
        if name not in by_name:
            raise ProjectError(f"No source named {name} in ingestion/.{suggestion(name, list(by_name))}")
        chosen.append(by_name[name])
    return chosen


# ---- ml ingest --------------------------------------------------------------------


def run(args: argparse.Namespace) -> None:
    """`ml ingest [SOURCE ...] [--full-refresh] [--start DATE [--end DATE]] [--lookback DURATION]
    [--dev [--keep]] [--target NAME]`."""
    from .lock import project_lock
    from .project import find_project

    project = find_project(fetch_parts=True)
    target = project.target(args.target)
    if target.type == "dbt_cloud":
        from .build import dbt_cloud_refusal

        raise ProjectError(dbt_cloud_refusal(target))
    sources = list(args.sources or [])
    options = check_options(project, target, sources, start=getattr(args, "start", None),
                            end=getattr(args, "end", None), lookback=getattr(args, "lookback", None),
                            dev=bool(getattr(args, "dev", False)), keep=bool(getattr(args, "keep", False)),
                            full_refresh=bool(args.full_refresh))
    chosen = _pick(project, find_sources(project), sources)  # a missing folder or source says so before the heading
    try:
        with _stopped_by_signals(), project_lock(project, "ml ingest"):
            print(f"\n  {_heading(project, target, chosen, options)}\n")
            if target.type == "snowflake":  # where, as whom, and where each setting came from (2.1)
                from .targets import describe

                print(f"  {describe(target, reader=True)}\n")
            results = ingest(project, target, sources or None, args.full_refresh, start=options.start,
                             end=options.end, lookback=options.lookback, dev=options.dev, keep=options.keep)
    except KeyboardInterrupt:
        said = (
            "On Snowflake, sources that finished before the stop keep their new rows."
            if target.type == "snowflake" and not options.dev else NOTHING_CHANGED
        )
        sys.stdout.flush()
        print(f"\n  Stopped. {said}\n", file=sys.stderr)
        raise
    if not all(r.ok for r in results):
        sys.stdout.flush()  # the ✗ line before the message, when both go to one log
        if options.dev:
            raise ProjectError("The trial failed. Nothing else was changed.")
        raise ProjectError(_nothing_changed(project, target, results))
    print(f"\n  {_closing(project, target, chosen, options)}\n")


@contextmanager
def _stopped_by_signals() -> Iterator[None]:
    """SIGTERM and SIGHUP (a job's timeout, a closed terminal) stop `ml ingest` the
    way Ctrl+C does: the child is stopped and the copy thrown away. Only the main
    thread can set handlers; elsewhere this does nothing."""

    def stop(signum, frame):
        raise KeyboardInterrupt

    saved = {}
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGTERM", "SIGHUP", "SIGBREAK"):  # SIGBREAK: oscompat.terminate_tree's Ctrl+Break on Windows
            number = getattr(signal, name, None)
            if number is not None:
                saved[number] = signal.signal(number, stop)
    try:
        yield
    finally:
        for number, handler in saved.items():
            signal.signal(number, handler)


def _where(project: Project, target: Target) -> str:
    if target.type == "duckdb":
        return _relative(project, target.raw_path)
    database, _ = target.raw_location("x")
    return f"{database}, one schema per source ({raw_schema(target, 'x')[:-1]}<SOURCE>)"


def dev_schemas(target: Target, env: Mapping[str, str] | None = None) -> tuple[str | None, str | None]:
    """D22.7's (user suffix, raw_from) for a Snowflake target, both None unless the
    target's schema comes from ml.yml: any SNOWFLAKE_SCHEMA turns them off, so they
    never reach a cloud environment."""
    if target.type != "snowflake" or target.origins.get("schema") != "ml.yml":
        return None, None
    env = os.environ if env is None else env
    suffix = None
    if target.settings.get("schema_suffix") == "user":
        import getpass

        try:
            name = env.get("ML_USER") or getpass.getuser()
        except (OSError, KeyError):
            name = "user"
        suffix = re.sub(r"_+", "_", re.sub(r"[^A-Za-z0-9]", "_", name)).strip("_").upper()[:32].strip("_") or "USER"
    raw_from = str(target.settings["raw_from"]).upper() if target.settings.get("raw_from") else None
    return suffix, raw_from


def raw_schema(target: Target, source: str, *, reading: bool = False, dev: bool = False,
               env: Mapping[str, str] | None = None) -> str:
    """The schema of a source's raw tables (2.2's naming, with D22.7). DuckDB: the
    source's name, in data/raw.duckdb. Snowflake: <SCHEMA>_RAW_<SOURCE>, where SCHEMA
    gains _<USER> with schema_suffix: user; a raw_from target *reads* (reading=True)
    <RAW_FROM>_RAW_<SOURCE>; --dev loads <...>_RAW_<SOURCE>__ML_DEV. Target.raw_location
    names its schema with this rule too."""
    if target.type != "snowflake":
        return source
    schema = target.settings.get("schema")
    if not schema:
        raise ProjectError(f"Target {target.name} has no schema. Set SNOWFLAKE_SCHEMA, or schema: under the "
                           "target in ml.yml.")
    suffix, raw_from = dev_schemas(target, env)
    if reading and raw_from:
        return f"{raw_from}_RAW_{source}".upper()
    name = f"{schema}_{suffix}_RAW_{source}".upper() if suffix else f"{schema}_RAW_{source}".upper()
    return name + DEV_SUFFIX if dev else name


RAW_FROM_REFUSAL = ("This target reads raw data from {raw_from} (raw_from in ml.yml), so ml ingest would change "
                    "another environment's data. Ingest there, or try the source with --dev.")


def check_raw_schemas(target: Target, names: Iterable[str]) -> None:
    """Snowflake: dlt names a source's schema with its snake_case naming, so a raw
    schema it would rename (a $, a doubled or trailing _) would hold the data under
    a name ml never looks for. 2.1 allows such target schemas; ingestion doesn't."""
    for name in names:
        for schema in {raw_schema(target, name), raw_schema(target, name, reading=True)}:
            if not RAW_SCHEMA.match(schema):
                raise ProjectError(
                    f"Target {target.name} would keep {name}'s raw data in {schema}, a name dlt changes. "
                    "To ingest, give the target a schema of letters and digits joined by single _ "
                    "(SNOWFLAKE_SCHEMA, or schema: in ml.yml)."
                )


@dataclass(frozen=True)
class Options:
    """One run's flags, checked (D22.3, D22.4, D22.6)."""

    start: date | None = None
    end: date | None = None
    lookback: str | None = None  # as given: 7d
    dev: bool = False
    keep: bool = False


def check_options(project: Project, target: Target, sources: Sequence[str], *, start=None, end=None,
                  lookback=None, dev: bool = False, keep: bool = False, full_refresh: bool = False) -> Options:
    """The flags' rules. A bad command line is a UsageError (exit 2); a run that can't be
    done (several sources for a backfill, a raw_from target) a ProjectError."""
    from .ingest_settings import parse_lookback

    def day(text, flag: str) -> date:
        if isinstance(text, date):
            return text
        try:
            return date.fromisoformat(str(text))
        except ValueError:
            raise UsageError(f"{flag} takes a date like 2025-01-01, not {text}.") from None

    first = day(start, "--start") if start is not None else None
    last = day(end, "--end") if end is not None else None
    if last is not None and first is None:
        raise UsageError("--end goes with --start: ml ingest SOURCE --start DATE --end DATE.")
    if keep and not dev:
        raise UsageError("--keep goes with --dev: it keeps the trial schema on Snowflake.")
    if first is not None:
        if len(sources) != 1:
            raise ProjectError("--start backfills one source at a time. Name one, like "
                               "ml ingest exchange_rates --start 2025-01-01.")
        if full_refresh:
            raise UsageError("--full-refresh reloads everything; --start loads a range. Use one of them.")
        if lookback:
            raise UsageError("--lookback re-reads recent days on a daily load; a backfill (--start) loads its "
                             "whole range already.")
        if dev:
            raise UsageError("--dev tries a source as a daily load would; leave out --start.")
        last = last or project.today()
        if last < first:
            raise UsageError(f"--end {last} is before --start {first}.")
        if (last - first).days + 1 > MAX_BACKFILL_DAYS:
            raise UsageError(f"A backfill loads at most {MAX_BACKFILL_DAYS:,} days; split the range.")
    lookback = str(lookback) if lookback not in (None, "") else None  # ml run's steps pass text like "7d"
    if lookback:
        try:
            parse_lookback(lookback, "--lookback")
        except ProjectError as error:
            raise UsageError(str(error)) from None
    if target.type == "snowflake" and not dev:
        _, raw_from = dev_schemas(target)
        if raw_from:
            raise ProjectError(RAW_FROM_REFUSAL.format(raw_from=raw_from))
    return Options(first, last, lookback, dev, keep)


def _range_text(first: date, last: date) -> str:
    """1 Jan – 30 Jun 2025; 1 – 18 Dec 2026; 30 Dec 2025 – 2 Jan 2026."""
    if first == last:
        return f"{first.day} {first:%b} {first.year}"
    if first.year != last.year:
        return f"{first.day} {first:%b} {first.year} – {last.day} {last:%b} {last.year}"
    if first.month != last.month:
        return f"{first.day} {first:%b} – {last.day} {last:%b} {last.year}"
    return f"{first.day} – {last.day} {last:%b} {last.year}"


def _heading(project: Project, target: Target, chosen: list[SourceFile], options: Options) -> str:
    names = chosen[0].name if len(chosen) == 1 else f"{len(chosen)} sources"
    if options.start is not None:
        return f"Backfilling {names}, {_range_text(options.start, options.end)} ({target.label})"
    if options.dev:
        return f"Trying {names} in {_dev_where(project, target, chosen)} (nothing else changes)"
    return f"Ingesting into {_where(project, target)} ({target.label})"


def _dev_where(project: Project, target: Target, chosen: list[SourceFile]) -> str:
    if target.type == "duckdb":
        return (project.data / DEV_STORE).relative_to(project.root).as_posix()
    database, _ = target.raw_location(chosen[0].name)
    if len(chosen) == 1:
        return f"{database}.{raw_schema(target, chosen[0].name, dev=True)}"
    return f"{database}, schemas {raw_schema(target, 'x', dev=True)[:-len('X' + DEV_SUFFIX)]}<SOURCE>{DEV_SUFFIX}"


def _closing(project: Project, target: Target, chosen: list[SourceFile], options: Options) -> str:
    if not options.dev:
        return "Ready. Run ml build to use the new data."
    if target.type == "duckdb":
        return f"Inspect {_dev_where(project, target, chosen)} with DuckDB; the next --dev run replaces it."
    if options.keep:
        return f"Kept {_dev_where(project, target, chosen)}; drop it when you're done."
    return "The trial schema was dropped."


def ingest(
    project: Project,
    target: Target,
    sources: list[str] | None = None,
    full_refresh: bool = False,
    say: Callable[[str], None] = print,
    *,
    start: date | None = None,
    end: date | None = None,
    lookback: str | None = None,
    dev: bool = False,
    keep: bool = False,
) -> list[SourceResult]:
    """Runs the sources (all, in name order, by default) and returns a result for
    each that ran: it stops at the first failure. DuckDB: the raw store changes
    only if every source passed (and never with dev). Problems found before anything
    runs (the folder, a name, the flags, the source-file contract, a missing secret, a
    backfill the source can't take) raise ProjectError. `start`/`end` backfill one
    source (D22.3); `lookback` re-reads a window on this load (D22.4); `dev` tries the
    sources in a scratch store (D22.6)."""
    from . import ingest_settings, rawstore
    from .files import FileError
    from .lock import project_lock

    chosen = _pick(project, find_sources(project), sources)
    options = check_options(project, target, [s.name for s in chosen] if start is not None else (sources or []),
                            start=start, end=end, lookback=lookback, dev=dev, keep=keep, full_refresh=full_refresh)
    try:  # every settings file is read before anything runs, so its mistakes stop the run first
        settings = {s.name: ingest_settings.load(project, s.name) for s in chosen}
    except FileError as error:
        raise ProjectError(f"{error}\n{NOTHING_CHANGED}") from None
    if target.type == "snowflake":
        from .targets import builder_settings

        rawstore.require_snowflake_extra()
        builder_settings(target)  # every missing SNOWFLAKE_* variable is named before anything runs
        check_raw_schemas(target, [s.name for s in chosen])
    arguments = _child_arguments(options, full_refresh)
    with project_lock(project, "ml ingest"):
        _wipe_working_folders(project, [s.name for s in chosen])
        if options.dev:
            store = None
            if target.type == "duckdb":
                store = project.data / DEV_STORE
                store.parent.mkdir(parents=True, exist_ok=True)
                for leftover in (store, store.with_name(store.name + ".wal")):
                    leftover.unlink(missing_ok=True)
            return _run_child(project, target, chosen, store, arguments, set(), say, "dev")
        try:
            with rawstore.transaction(project, target) as copy:
                held, had = [], set()
                if copy is not None:
                    previous = rawstore.inventory(copy, [s.name for s in chosen])
                    had = {name for name, data in previous.items() if data.has_data and not data.sample}
                    held = rawstore.drop_samples(copy, [s.name for s in chosen])
                mode = "backfill" if options.start is not None else "load"
                results = _run_child(project, target, chosen, copy, arguments, set(held), say, mode)
                if not all(r.ok for r in results):
                    raise _Failed(results)
                if copy is not None:
                    _record(project, copy, results, settings, had, say, mode)
                for result in results:  # Snowflake: the child decided (it has the connection)
                    if result.report.get("start_note"):
                        say(f"    {result.report['start_note']}")
        except _Failed as failed:
            return failed.results
    return results


def _child_arguments(options: Options, full_refresh: bool) -> list[str]:
    arguments = []
    if full_refresh:
        arguments.append("--full-refresh")
    if options.start is not None:
        arguments += ["--start", options.start.isoformat(), "--end", options.end.isoformat()]
    if options.lookback:
        arguments += ["--lookback", options.lookback]
    if options.dev:
        arguments.append("--dev")
    if options.keep:
        arguments.append("--keep")
    for module in registrant_modules():
        arguments += ["--import", module]
    return arguments


def _record(project: Project, copy: Path, results: list[SourceResult], settings: dict, had: set[str],
            say: Callable[[str], None], mode: str) -> None:
    """Writes each load's checks, freshness and reload facts into the copy (_ml.loads),
    for build.json (D22.8), and says once when start: no longer applies (D22.4)."""
    from . import rawstore

    recorded = rawstore.load_records(copy)
    rows = []
    for result in results:
        if result.source == PROCESS or not result.ok:
            continue
        rule = settings.get(result.source)
        report = result.report
        start_text = rule.start_text if rule is not None else None
        before = recorded.get(result.source) or {}
        # Once per change of start: after the first load (D22.4); a backfill keeps no state, so it says nothing.
        if mode == "load" and not report.get("first") and start_text and before.get("start") != start_text:
            say(f"    start applies only to the first load of {result.source}; to load older days, run "
                f"ml ingest {result.source} --start {rule.start.isoformat()}.")
        rows.append({
            "source": result.source,
            "backfill": bool(report.get("backfill")),
            "lookback_days": report.get("lookback_days") if mode == "load" else before.get("lookback_days"),
            "checks": report.get("checks") or {"passed": 0, "warned": 0, "warnings": []},
            "freshness": report.get("freshness"),
            "start": _start_recorded(report, start_text, before, mode != "load"),
        })
    rawstore.record_loads(copy, rows)


class _Failed(Exception):
    """A source failed: leaves the transaction so the copy is thrown away."""

    def __init__(self, results: list[SourceResult]):
        super().__init__("a source failed")
        self.results = results


def _wipe_working_folders(project: Project, names: Iterable[str]) -> None:
    """2.2's safeguard 3: dlt's local state must never outrank the raw store's."""
    for name in names:
        shutil.rmtree(project.data / "dlt" / "pipelines" / name, ignore_errors=True)


def _nothing_changed(project: Project, target: Target, results: list[SourceResult]) -> str:
    if target.type != "duckdb":
        failed = next((r for r in results if not r.ok and r.source != PROCESS), None)
        landed = failed.report.get("landed") if failed is not None else None
        if landed is True:
            # atomic: false: dlt loaded in place, so the checks ran after the load (D22.7).
            return (f"The new rows are already in {raw_schema(target, failed.source)} because atomic is off; "
                    "fix the source and ingest again.")
        loaded = [r.source for r in results if r.ok and r.source != PROCESS]
        kept = f"{', '.join(loaded)} kept {'its' if len(loaded) == 1 else 'their'} new rows"
        if landed == "maybe":  # the ✗ line says the swap couldn't be confirmed
            return f"{kept}. Nothing else was changed." if loaded else "Nothing else was changed."
        if not loaded:
            return NOTHING_CHANGED
        if _swaps(target):  # each source's clone is swapped in when its own checks pass (D22.7)
            return (f"{kept}: on Snowflake each source is swapped in when its own checks pass. Nothing else was "
                    "changed; fix the failing source and run ml ingest again.")
        return (f"Snowflake loads in place, so {kept}. Fix the failing source and run ml ingest again.")
    from . import rawstore

    names = [s.name for s in find_sources(project)]
    held = {name: data for name, data in rawstore.inventory(target.raw_path, names).items() if data.has_data}
    times = [data.loaded_at for data in held.values() if data.loaded_at]
    where = _relative(project, target.raw_path)
    if not times:
        return f"Nothing was changed: {where} has no ingested data yet."
    when = _when(project, max(times))
    if all(data.sample for data in held.values()):
        samples = "samples" if len(held) > 1 else "sample"
        return f"Nothing was changed: {where} still has only the offline {samples} (loaded {when})."
    return f"Nothing was changed: {where} still has the data from {when}."


def _when(project: Project, moment: datetime) -> str:
    """17 Dec, 16:31 in the project's zone (with the year when it isn't this year)."""
    from zoneinfo import ZoneInfo

    try:
        local = moment.astimezone(ZoneInfo(project.zone()))
    except Exception:  # an unknown zone already failed elsewhere; show UTC rather than fail here
        local = moment
    year = "" if local.year == datetime.now(local.tzinfo).year else f" {local.year}"
    return f"{local.day} {local:%b}{year}, {local:%H:%M}"


# ---- the child process: the parent's side ------------------------------------------


def child_env(project: Project, base: dict[str, str] | None = None) -> dict[str, str]:
    """The child's environment (2.2's safeguards 4 and 5): telemetry off, dlt's
    working files under data/dlt, the project's .dlt/ folder for settings and
    secrets, and UTF-8 text. Everything else, SOURCES__* included, passes through."""
    from .oscompat import child_env as os_child_env

    env = dict(os.environ if base is None else base)
    env.update({
        "RUNTIME__DLTHUB_TELEMETRY": "false",
        "DLT_DATA_DIR": (project.data / "dlt").as_posix(),
        "DLT_PROJECT_DIR": project.root.as_posix(),
    })
    env.setdefault("RUNTIME__LOG_LEVEL", "WARNING")
    return os_child_env(env)  # UTF-8 text (rule 16), no IANA TZ on Windows (rule 19)


def child_command(project: Project, target: Target, *arguments: str) -> list[str]:
    """`python -P -m metric_layer.ingest --child ...`: -P keeps the project's own
    files (a secrets.py, a dlt.py at its root) from shadowing the modules ml imports."""
    return [sys.executable, "-P", "-m", "metric_layer.ingest", "--child",
            "--project", project.root.as_posix(), "--target", target.name, *arguments]


def _run_child(
    project: Project,
    target: Target,
    chosen: list[SourceFile],
    copy: Path | None,
    options: list[str],
    held: set[str],
    say: Callable[[str], None],
    mode: str = "load",
) -> list[SourceResult]:
    """Runs the chosen sources in one child process. `mode` is "load", "backfill" or
    "dev" (how each result is printed); `options` are the child's flags."""
    arguments = ["--lifeline", *options]
    if copy is not None:
        arguments += ["--into", copy.as_posix()]
    arguments += [s.name for s in chosen]

    width = max(len(s.name) for s in chosen) + 3
    waiting = [s.name for s in chosen]
    results: list[SourceResult] = []
    tails = _Tails()
    # The child's stdin is its lifeline: this process never writes to it, and the
    # child ends at once when it closes, however this process ends (killed, a
    # closed terminal), so a child never outlives the lock it ran under.
    process = subprocess.Popen(
        child_command(project, target, *arguments), cwd=str(project.root), env=child_env(project),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8", errors="replace", **oscompat.popen_kwargs(),
    )
    reader = threading.Thread(target=tails.collect, args=(process.stderr,), daemon=True)
    reader.start()
    code = None
    try:
        for line in process.stdout:
            report = _parse(line)
            if report is None:
                continue
            if report.get("before"):  # the contract or a missing secret, found before anything ran
                _finish(process)
                raise ProjectError(f"{_redact(str(report.get('error')))}\n{NOTHING_CHANGED}")
            tail = []
            if not report.get("ok"):
                reader.join(timeout=5)  # the child ends after a failure: wait for the end of its log
                tail = tails.last(report["source"])
            result = _result(report, held, tail)
            results.append(result)
            if result.source in waiting:
                waiting.remove(result.source)
            _say_result(result, width, say, mode)
            if not result.ok or not waiting:
                break
        code = _finish(process)
    except BaseException:
        _stop(process)
        raise
    finally:
        reader.join(timeout=5)
        for stream in (process.stdin, process.stdout, process.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass
    if all(r.ok for r in results) and waiting:
        # The child ended before it reported a source: it was killed, crashed, or a
        # source called sys.exit(). Never a pass, whatever its exit code.
        error = f"the ingest process stopped before {waiting[0]} finished (exit code {code})" + _lines(tails.last(None))
        results.append(SourceResult(waiting[0], False, {}, False, 0.0, error))
        _say_result(results[-1], width, say)
    elif all(r.ok for r in results) and code:
        error = f"the ingest process failed after its last source (exit code {code})" + _lines(tails.last(None))
        results.append(SourceResult(PROCESS, False, {}, False, 0.0, error))
        _say_result(results[-1], width, say)
    return results


def _lines(lines: list[str]) -> str:
    return "".join(f"\n{line}" for line in lines)


def _finish(process: subprocess.Popen, grace: float = 30) -> int | None:
    """Waits for the child, which ends by itself after its last report; one that hangs is stopped.
    Its lifeline stays open meanwhile: closed now, the child could end by it (exit code 3) before it
    ends by itself, and a load that worked would count as failed."""
    try:
        return process.wait(timeout=grace)
    except subprocess.TimeoutExpired:
        _stop(process)
        return process.returncode


MARK = "[ml ingest] source "  # the child writes it to stderr before each source runs
PROCESS = "*"  # a result about the ingest process itself, after every source reported


class _Tails:
    """The child's stderr, kept per source (the lines after each MARK line), with
    the secrets URLs can carry taken out."""

    def __init__(self) -> None:
        self.lines: dict[str | None, deque] = {None: deque(maxlen=TAIL_LINES)}
        self.current: str | None = None

    def collect(self, stream) -> None:
        for line in stream:
            line = line.rstrip("\n")
            if line.startswith(MARK):
                self.current = line[len(MARK):].strip()
                self.lines[self.current] = deque(maxlen=TAIL_LINES)
                continue
            if line.strip():
                line = _redact(line)
                self.lines[self.current].append(line)
                if self.current is not None:
                    self.lines[None].append(line)

    def last(self, source: str | None) -> list[str]:
        return list(self.lines.get(source) or self.lines[None])


def _stop(process: subprocess.Popen, grace: float = 10) -> None:
    """Stops the child and everything it started (its process group): politely, then
    for good. Another Ctrl+C, SIGTERM or SIGHUP meanwhile can't cut this short and
    leave the child running."""
    if process.poll() is not None:
        return
    saved = {}
    if threading.current_thread() is threading.main_thread():
        for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
            number = getattr(signal, name, None)
            if number is not None:
                saved[number] = signal.signal(number, signal.SIG_IGN)
    try:
        try:
            process.stdin.close()  # the lifeline
        except (OSError, ValueError):
            pass
        oscompat.terminate_tree(process, grace)
    finally:
        if process.poll() is None:
            oscompat.terminate_tree(process, 0)
        for number, handler in saved.items():
            signal.signal(number, handler)


def _parse(line: str) -> dict | None:
    line = line.strip()
    if not line.startswith("{"):
        return None
    try:
        report = json.loads(line)
    except ValueError:
        return None
    return report if isinstance(report, dict) and isinstance(report.get("source"), str) else None


def _result(report: dict, held: set[str], tail: list[str]) -> SourceResult:
    source = report["source"]
    error = _redact(str(report.get("error") or "failed"))
    if not report.get("ok") and report.get("kind") == "source":
        error += _lines(tail)
    tables = report.get("tables") if isinstance(report.get("tables"), dict) else {}
    warnings = tuple(_redact(str(w)) for w in report.get("warnings") or [] if isinstance(w, str))
    return SourceResult(
        source=source,
        ok=bool(report.get("ok")),
        tables=tables,
        replaced_sample=bool(report.get("ok")) and source in held,
        seconds=float(report.get("seconds") or 0),
        error=None if report.get("ok") else error,
        warnings=warnings,
        report=report,
    )


def _say_result(result: SourceResult, width: int, say: Callable[[str], None], mode: str = "load") -> None:
    if not result.ok:
        first, *rest = (result.error or "failed").splitlines() or ["failed"]
        name = "" if result.source == PROCESS else f"{result.source:<{width}}"
        say(f"  ✗ {name}{first}")
        for line in rest:
            say(f"      {line}")
        for warning in result.warnings:
            say(f"    ! {warning}")
        return
    report = result.report
    loaded = report.get("loaded") if isinstance(report.get("loaded"), dict) else {}
    notes = report.get("notes") if mode == "load" and isinstance(report.get("notes"), dict) else {}
    parts = []
    for table, counts in result.tables.items():
        new, total = int(counts.get("new", 0)), int(counts.get("total", 0))
        if mode == "backfill":
            replacing = ", replacing the offline sample" if result.replaced_sample else ""
            parts.append(f"{table}: {_rows(int(loaded.get(table, 0)))} loaded{replacing}")
        elif mode == "dev":
            parts.append(f"{table}: {_rows(total)}")
        elif notes.get(table):  # the kind's own words (12.5.3): "2 new files, 1,204 rows"
            replacing = ", replacing the offline sample" if result.replaced_sample else ""
            parts.append(f"{table}: {notes[table]}{replacing}")
        elif result.replaced_sample:
            parts.append(f"{table}: {_rows(total)}, replacing the offline sample")
        else:
            parts.append(f"{table}: {new:,} new row{'' if new == 1 else 's'}, {total:,} in all")
    extras = []
    if report.get("lookback_text") and mode == "load":
        extras.append(f"lookback {report['lookback_text']}")
    checks = report.get("checks") if isinstance(report.get("checks"), dict) else None
    if checks and (checks.get("passed") or checks.get("warned")):
        warned = int(checks.get("warned") or 0)
        extras.append(f"checks: {int(checks.get('passed') or 0)} passed" + (f", {warned} warned" if warned else ""))
    tables = (" · " if notes else "; ").join(parts)  # a kind's words read as the contract's lake line
    line = " · ".join([tables or 'no tables', *extras, f"{result.seconds:.1f} s"])
    say(f"  ✓ {result.source:<{width}}{line}")
    for warning in result.warnings:
        say(f"    ! {warning}")
    for swapped in report.get("swapped") or []:  # an all-or-nothing Snowflake load: its clone went in (D22.7)
        say(f"    {_redact(str(swapped))}")
    if mode == "backfill":
        last = report.get("continues_from")
        moved = f": the next ml ingest continues from {_short_day(last)}" if last else ""
        say(f"    The incremental state didn't move{moved}.")
    if mode == "dev" and isinstance(report.get("preview"), dict):
        _say_preview(report["preview"], say)


def _short_day(value: object) -> str:
    """18 Dec (with the year when it isn't this year), from a date or timestamp's text."""
    try:
        day = date.fromisoformat(str(value)[:10])
    except ValueError:
        return str(value)
    return f"{day.day} {day:%b}" + ("" if day.year == date.today().year else f" {day.year}")


def _say_preview(preview: dict, say: Callable[[str], None]) -> None:
    """--dev: each table's columns, its first two rows and how many more (D22.6)."""
    width = max((len(table) for table in preview), default=0) + 3
    for table, shown in preview.items():
        columns = shown.get("columns") or []
        say("")
        say(f"    {table:<{width}}" + " · ".join(f"{name} ({kind})" for name, kind in columns))
        for row in shown.get("rows") or []:
            say(f"    {'':<{width}}" + "   ".join(str(cell) for cell in row))
        more = int(shown.get("total") or 0) - len(shown.get("rows") or [])
        if more > 0:
            say(f"    {'':<{width}}… {_rows(more).replace(' row', ' more row')}")


def _rows(count: int) -> str:
    return f"{count:,} row{'' if count == 1 else 's'}"


# Where secrets travel in a URL: its query string (?api_key=…) and its user:password@.
URL = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^\s/@?#]+@)?([^\s?#]*)(\?[^\s#]*)?")


def _redact(text: str) -> str:
    """Text with every URL's query string and user:password@ part replaced by …, so
    an API key in a request never reaches the terminal or a cloud log."""

    def keep(match: re.Match) -> str:
        scheme, userinfo, rest, query = match.groups()
        return scheme + ("…@" if userinfo else "") + rest + ("?…" if query else "")

    return URL.sub(keep, text)


# ---- the child process: its own side ----------------------------------------------


class _Refused(Exception):
    """A source that can't run, said in one line. `kind` tells the parent how to show
    it; `before` means nothing ran yet, so the parent says so and stops."""

    def __init__(self, kind: str, message: str, before: bool = False):
        super().__init__(message)
        self.kind = kind
        self.before = before


def _child(argv: list[str]) -> None:
    """The child's whole life. It ends with os._exit: a thread a source left running
    must not keep it (and the parent, and the lock) waiting."""
    parser = argparse.ArgumentParser(prog="python -m metric_layer.ingest")
    parser.add_argument("--child", action="store_true", required=True)
    parser.add_argument("--project", required=True)
    parser.add_argument("--target", required=True)
    parser.add_argument("--into", help="the DuckDB file to load (DuckDB targets)")
    parser.add_argument("--full-refresh", action="store_true")
    parser.add_argument("--list", action="store_true", help="print what the raw schemas hold (Snowflake)")
    parser.add_argument("--lifeline", action="store_true", help="end when stdin closes (the parent is gone)")
    parser.add_argument("--start", type=date.fromisoformat, help="a backfill's first day")
    parser.add_argument("--end", type=date.fromisoformat, help="a backfill's last day")
    parser.add_argument("--lookback", help="re-read this window on this load, like 7d")
    parser.add_argument("--dev", action="store_true", help="a trial load (D22.6)")
    parser.add_argument("--keep", action="store_true", help="--dev on Snowflake: keep the trial schema")
    parser.add_argument("--import", dest="imports", action="append", default=[],
                        help="a module that registers source kinds or settings keys")
    parser.add_argument("sources", nargs="+")
    args = parser.parse_args(argv)

    out = _claim_stdout()  # stdout carries only our JSON lines; prints from sources go to stderr
    if args.lifeline:
        _watch_lifeline()
    code = 1
    try:
        code = _child_main(args, out)
    except BaseException:  # noqa: BLE001 - reported in the log; the parent sees no report and says so
        traceback.print_exc()
    finally:
        for stream in (out, sys.stderr):
            try:
                stream.flush()
            except (OSError, ValueError):
                pass
        os._exit(code)


def _watch_lifeline() -> None:
    def watch() -> None:
        try:
            while sys.stdin.buffer.read(4096):
                pass
        except (OSError, ValueError):
            pass
        os._exit(3)

    threading.Thread(target=watch, name="ml-ingest-lifeline", daemon=True).start()


def _child_main(args: argparse.Namespace, out) -> int:
    def emit(report: dict) -> None:
        out.write(json.dumps(report) + "\n")
        out.flush()

    _quiet_dlt()
    from .project import load_project

    project = load_project(Path(args.project))
    target = project.target(args.target)
    files = {s.name: s for s in find_sources(project)}
    if args.list:
        emit({"source": "*", "inventory": _list_snowflake(project, target, args.sources)})
        return 0
    _shared_code(project)
    for module in args.imports:  # their kinds and settings keys exist here too
        importlib.import_module(module)
    files = {s.name: s for s in find_sources(project)}

    made = {}
    for name in args.sources:  # every source is made and checked before any runs
        if name not in files:
            emit({"source": name, "ok": False, "before": True, "kind": "name",
                  "error": f"No source named {name} in ingestion/."})
            return 1
        try:
            plan = _plan(project, args, name)
            source = _make_source(project, files[name], plan.settings, plan)
            _refuse_reloads(name, source, plan)
            made[name] = (source, plan)
        except _Refused as refused:
            emit({"source": name, "ok": False, "before": refused.before, "kind": refused.kind,
                  "error": str(refused), "seconds": 0})
            return 1
    for name, (source, plan) in made.items():
        print(f"{MARK}{name}", file=sys.stderr, flush=True)
        report = _run_source(project, target, name, source, args.into, plan)
        emit(report)
        if not report["ok"]:
            return 1
    return 0


def _plan(project: Project, args: argparse.Namespace, name: str) -> _Plan:
    """The source's settings (ingestion/<source>.yml) and this run's flags."""
    from . import ingest_settings
    from .files import FileError

    today = project.today()
    try:
        settings = ingest_settings.load(project, name, today)
        lookback = ingest_settings.parse_lookback(args.lookback, "--lookback") if args.lookback else settings.lookback
    except FileError as error:
        raise _Refused("settings", str(error), before=True) from None
    except ProjectError as error:
        raise _Refused("settings", str(error), before=True) from None
    return _Plan(settings=settings, zone=project.zone(), today=today, full_refresh=args.full_refresh,
                 start=args.start, end=args.end, lookback=lookback, dev=args.dev, keep=args.keep)


def _refuse_reloads(name: str, source, plan: _Plan) -> None:
    """A backfill or a lookback reloads rows, which only works on resources that load by
    a date or timestamp cursor and merge on a primary key (D22.3, D22.4)."""
    from . import ingest_resources as resources

    items = resources.read_resources(source)
    problem = None
    if plan.start is not None:
        problem = resources.backfill_problem(name, items)
    elif plan.lookback is not None:
        problem = resources.lookback_problem(name, items, plan.lookback)
    if problem:
        raise _Refused("contract", problem, before=True)


def _claim_stdout():
    """A private copy of stdout for the JSON lines; file descriptor 1 then points
    at stderr, so print() in a source, and anything a library writes, goes to the log."""
    out = os.fdopen(os.dup(1), "w", encoding="utf-8")
    sys.stdout.flush()
    os.dup2(2, 1)
    sys.stdout = sys.stderr
    return out


def _quiet_dlt() -> None:
    """2.2's safeguard 4: no telemetry and no ~/.dlt/.anonymous_id. The variable
    stops the sends; replacing the tracker stops the id file, which dlt writes
    before it checks the setting. A dlt refactor must not break ml, hence the try."""
    os.environ["RUNTIME__DLTHUB_TELEMETRY"] = "false"
    try:
        track = importlib.import_module("dlt.pipeline.track")  # never dlt.pipeline.track as an attribute
        track.dlthub_telemetry_track = lambda *args, **kwargs: None
    except Exception:  # noqa: BLE001
        pass


def _shared_code(project: Project) -> None:
    """What a source may import from ingestion/: `from _helpers import x`, or
    `from ._helpers import x` (sources are modules of the package ml_ingestion,
    which is that folder). The folder goes last on sys.path, so a source named like
    a library it uses (stripe.py importing stripe) still gets the library."""
    import types

    folder = str(project.ingestion)
    package = types.ModuleType(PACKAGE)
    package.__path__ = [folder]
    sys.modules.setdefault(PACKAGE, package)
    if folder not in sys.path:
        sys.path.append(folder)


PACKAGE = "ml_ingestion"


def _credentials(source: str, env: Mapping[str, str] | None = None) -> dict[str, str]:
    """SOURCES__<SOURCE>__CREDENTIALS__<KEY> variables, as {KEY: value}: what a
    registered kind's make() gets (a .dlt/secrets.toml entry reaches it through dlt)."""
    env = os.environ if env is None else env
    prefix = f"SOURCES__{source.upper()}__CREDENTIALS__"
    return {key[len(prefix):]: value for key, value in env.items() if key.startswith(prefix) and value}


def _make_source(project: Project, file: SourceFile, settings=None, plan: _Plan | None = None):
    """Imports the file (registered in sys.modules first: dlt's decorators need it)
    and returns its one source, called with its defaults and settings. A source of a
    registered kind is made by that kind's make(), with this run's flags in its limits."""
    from dlt.common.configuration.exceptions import ConfigFieldMissingException
    from dlt.extract import DltResource, DltSource, SourceFactory

    if file.kind != PYTHON:
        kind = _kinds.get(file.kind)
        if kind is None:
            raise _Refused("source", f"No source kind {file.kind} is registered in this process.")
        try:
            return kind.make(project, file, settings, _credentials(file.name), _limits(plan))
        except ConfigFieldMissingException as error:
            raise _Refused("secret", _missing(file.name, error), before=True) from None
        except _Refused:
            raise
        except ProjectError as error:
            raise _Refused("contract", str(error), before=True) from None
        except BaseException as error:  # noqa: BLE001
            raise _failure(project, file.name, error) from None

    where = _relative(project, file.path)
    module_name = f"{PACKAGE}.{file.name}"
    spec = importlib.util.spec_from_file_location(module_name, file.path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException as error:  # noqa: BLE001 - SystemExit too: a source that exits never passes
        raise _failure(project, file.name, error) from None

    def here(value) -> bool:
        return getattr(value, "__module__", None) == module_name

    values = list({id(v): v for v in vars(module).values()}.values())  # an object bound to two names counts once
    levels = [
        [v for v in values if isinstance(v, SourceFactory) and here(v)],
        [v for v in values if isinstance(v, DltSource)],
        [v for v in values if isinstance(v, DltResource) and here(v)],
    ]
    found = next((level for level in levels if level), [])
    if not found:
        raise _Refused("contract", f"{where} has no dlt source. Name helper files with a leading _ "
                                   "(like _helpers.py) so ml skips them.", before=True)
    if len(found) > 1:
        names = ", ".join(sorted(str(getattr(v, "name", "?")) for v in found))
        raise _Refused("contract", f"{where} defines {len(found)} dlt sources ({names}). Keep one per file: "
                                   "the file name is the source name.", before=True)
    chosen = found[0]
    if not isinstance(chosen, SourceFactory):
        return chosen
    try:
        return chosen()
    except ConfigFieldMissingException as error:
        raise _Refused("secret", _missing(file.name, error), before=True) from None
    except TypeError as error:
        if "required" in str(error) and "argument" in str(error):
            raise _Refused("contract", f"{where}: {error}. Give every argument of the source a default, "
                                       "or read it from settings.", before=True) from None
        raise _failure(project, file.name, error) from None
    except BaseException as error:  # noqa: BLE001
        raise _failure(project, file.name, error) from None


def _limits(plan: _Plan | None) -> dict:
    """What a registered kind's make() gets as `limits`: this run's flags under "run", so a
    kind can refuse what doesn't apply to it in its own words (Part 12, 12.5.3: a lake table
    that loads new files refuses --start)."""
    return {"run": {
        "start": plan.start if plan else None,  # a backfill's first day (a date), or None
        "end": plan.end if plan else None,  # and its last, inclusive
        "lookback": plan.lookback if plan else None,  # a timedelta: --lookback, else the settings' lookback:
        "full_refresh": bool(plan and plan.full_refresh),
        "dev": bool(plan and plan.dev),
    }}


def _failure(project: Project, name: str, error: BaseException) -> _Refused:
    """A source that failed while it was made: said like a failed run (an HTTP error
    shows only its host), with its own traceback in the log."""
    kind, message = describe(project, name, error)
    if kind == "source":
        _print_innermost(error)
    return _Refused(kind, message, before=kind == "secret")


def _print_innermost(error: BaseException) -> None:
    """The source's own exception, ending at its line: dlt's wrappers would fill the tail."""
    sys.stderr.write(_redact("".join(traceback.format_exception(innermost(error), chain=False))))
    sys.stderr.flush()


def _missing(source: str, error) -> str:
    fields = list(getattr(error, "fields", None) or [])
    name = fields[0] if fields else "a setting"
    variable = f"SOURCES__{source.upper()}__{str(name).upper()}"
    place = ".dlt/secrets.toml" if _is_secret(error, name) else ".dlt/config.toml"
    return f"{source} needs {name}. Set {variable}, or add it to {place}."


def _is_secret(error, field: str) -> bool:
    """Whether the missing argument was declared = dlt.secrets.value (else dlt.config.value)."""
    try:
        from dlt.common.configuration.specs.base_configuration import is_secret_hint

        config = getattr(error, "config", None)
        hints = config.get_resolvable_fields() if config is not None else {}
        return bool(is_secret_hint(hints[field])) if field in hints else True
    except Exception:  # noqa: BLE001 - when dlt can't say, a key is the likely case
        return True



def snowflake_credentials(target: Target, env: dict[str, str] | None = None) -> dict:
    """dlt's Snowflake credentials from the builder identity (SNOWFLAKE_*), which
    owns the raw schemas. Never written to a file or a command line."""
    from .targets import builder_settings

    env = os.environ if env is None else env
    settings = builder_settings(target, env)
    credentials = {
        "host": settings.account,
        "username": settings.user,
        "database": settings.database,
        "warehouse": settings.warehouse,
        "role": settings.role,
    }
    if settings.authenticator == "key_pair":
        credentials["private_key"] = settings.private_key
        if settings.private_key_passphrase:
            credentials["private_key_passphrase"] = settings.private_key_passphrase
    elif settings.authenticator in ("pat", "password"):
        credentials["password"] = settings.token if settings.authenticator == "pat" else settings.password
    elif settings.authenticator == "oauth":
        credentials["authenticator"] = "oauth"
        credentials["token"] = settings.token
    else:  # workload_identity: the provider (OIDC, AWS, AZURE, GCP) and, for OIDC, a token
        credentials["authenticator"] = settings.authenticator
        if env.get("SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER"):
            credentials["workload_identity_provider"] = env["SNOWFLAKE_WORKLOAD_IDENTITY_PROVIDER"]
        if settings.token:
            credentials["token"] = settings.token
    return credentials


def _counts(pipeline) -> dict[str, int]:
    """Rows in each data table of the pipeline's schema, at its destination."""
    try:
        tables = pipeline.default_schema.data_table_names() if pipeline.default_schema_name else []
    except Exception:  # noqa: BLE001 - no schema yet: nothing loaded
        return {}
    found: dict[str, int] = {}
    if not tables:
        return found
    with pipeline.sql_client() as client:
        for table in tables:
            try:
                rows = client.execute_sql(f"select count(*) from {client.make_qualified_table_name(table)}")
            except Exception:  # noqa: BLE001 - a table dlt knows but never created
                continue
            found[table] = int(rows[0][0]) if rows else 0
    return found


def _destination(project: Project, target: Target, name: str, into: str | None, dev: bool = False,
                 dataset: str | None = None):
    """dlt's destination and dataset for a source (2.2's naming table, D22.7): `dataset`,
    an all-or-nothing load's clone, else the raw schema. ml names Snowflake schemas
    itself (`…__ML_DEV`, `…__ML_I<id>`), so dlt must not rewrite them: its snake_case
    naming collapses __ (verified with dlt 1.33)."""
    import dlt

    schema = dataset or raw_schema(target, name, dev=dev)
    if target.type == "duckdb":
        if not into:
            raise _Refused("source", "the child needs --into for a DuckDB target")
        return dlt.destinations.duckdb(into), schema
    return dlt.destinations.snowflake(credentials=snowflake_credentials(target),
                                      enable_dataset_name_normalization=False), schema


FREEZE = {"tables": "freeze", "columns": "freeze", "data_type": "freeze"}  # schema: freeze (D22.2)


@dataclass
class _Plan:
    """What one run asks of a source beyond loading what's new (D22)."""

    settings: object  # ingest_settings.SourceSettings
    zone: str
    today: date
    full_refresh: bool = False
    start: date | None = None  # a backfill's first day
    end: date | None = None  # and its last (inclusive)
    lookback: timedelta | None = None  # --lookback, else the settings' lookback:
    dev: bool = False
    keep: bool = False


class _DltTables:
    """ingest_checks.Tables over dlt's SQL client, for the dataset just loaded."""

    def __init__(self, pipeline, target: Target, client):
        self.pipeline, self.target, self.client = pipeline, target, client
        self.schema = pipeline.default_schema
        self.placeholder = "%s" if target.type == "snowflake" else "?"

    def names(self) -> list[str]:
        return list(self.schema.data_table_names())

    def columns(self, table: str) -> list[str] | None:
        if table.startswith("_dlt_") or table not in self.schema.tables:
            return None
        return list(self.schema.get_table_columns(table))

    def table(self, table: str) -> str:
        return self.client.make_qualified_table_name(table)

    def column(self, name: str) -> str:
        return self.client.escape_column_name(name)

    def other_table(self, source: str, table: str) -> str:
        schema = raw_schema(self.target, source, reading=True)
        if self.target.type == "duckdb":
            return f"{self.column(schema)}.{self.column(table)}"
        database, _ = self.target.raw_location(source)
        return f"{self.column(database)}.{self.column(schema)}.{self.column(table)}"

    def other_columns(self, source: str, table: str) -> list[str] | None:
        schema = raw_schema(self.target, source, reading=True)
        upper = self.target.type == "snowflake"
        mark = self.placeholder
        rows = self.client.execute_sql(
            f"select column_name from information_schema.columns where table_schema = {mark} and table_name = {mark}",
            schema.upper() if upper else schema, table.upper() if upper else table)
        return [str(row[0]).lower() for row in rows or []] or None

    def count(self, sql: str, params) -> int:
        rows = self.client.execute_sql(sql, *params)
        return int(rows[0][0]) if rows else 0


def _loaded(pipeline) -> dict[str, int]:
    """Rows this run loaded into each data table (dlt's normalize counts)."""
    info = pipeline.last_trace.last_normalize_info if pipeline.last_trace else None
    counts = info.row_counts if info else {}
    return {table: int(rows) for table, rows in counts.items() if not table.startswith("_dlt_")}


def _continues_from(pipeline) -> str | None:
    """The latest incremental position the source keeps (a backfill leaves it alone)."""
    values = []

    def walk(node) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if key == "incremental" and isinstance(value, dict):
                    values.extend(c["last_value"] for c in value.values()
                                  if isinstance(c, dict) and c.get("last_value") is not None)
                else:
                    walk(value)

    walk(pipeline.state.get("sources") or {})
    return str(max(values, key=str)) if values else None


def _age(newest, today: date, now: datetime) -> timedelta:
    if isinstance(newest, datetime):
        moment = newest if newest.tzinfo else newest.replace(tzinfo=timezone.utc)
        return max(now - moment, timedelta(0))
    if isinstance(newest, date):
        return timedelta(days=max((today - newest).days, 0))
    return timedelta(0)


def _freshness(tables: _DltTables, plan: _Plan, loaded_tables: Iterable[str]) -> tuple[dict | None, str | None]:
    """After a load: how new the newest row is. Past warn_after or error_after it is a
    warning: ml freshness is what stops a job on stale data (D29.1)."""
    from .ingest_settings import age_text, duration_text

    rule = plan.settings.freshness
    if rule is None:
        return None, None
    now = datetime.now(timezone.utc)
    newest, where = None, None
    if rule.column == "loaded_at":
        newest, where = now, plan.settings.source
    else:
        for table in loaded_tables:
            if rule.column in (tables.columns(table) or []):
                rows = tables.client.execute_sql(f"select max({tables.column(rule.column)}) from {tables.table(table)}")
                value = rows[0][0] if rows else None
                if value is not None and (newest is None or str(value) > str(newest)):
                    newest, where = value, table
    record = {"column": rule.column, "newest": newest.isoformat() if hasattr(newest, "isoformat") else newest,
              "warn_after": rule.warn_text, "error_after": rule.error_text}
    if newest is None:
        return record, f"{plan.settings.source}: no {rule.column} values yet (freshness)"
    age = _age(newest, plan.today, now)
    late = next(((word, limit) for word, limit in (("error", rule.error_after), ("warn", rule.warn_after))
                 if limit is not None and age > limit), None)
    if late is None:
        return record, None
    shown = newest.date() if isinstance(newest, datetime) and rule.column != "loaded_at" else newest
    when = f"{shown.day} {shown:%b}" if hasattr(shown, "day") else str(shown)
    return record, f"{where}: newest row {when} ({age_text(age)} old) · {late[0]} after {duration_text(late[1])}"


def _days(window: timedelta) -> int | float:
    """A window in days, as build.json records it: 3, or 0.5 for 12 hours."""
    days = window / timedelta(days=1)
    return int(days) if days == int(days) else round(days, 4)


def _cell(value) -> str:
    text = value.isoformat() if hasattr(value, "isoformat") else str(value)
    return text if len(text) <= 40 else text[:39] + "…"


def _preview(tables: _DltTables, loaded_tables: Iterable[str], totals: dict[str, int]) -> dict:
    """--dev: each table's columns with their types, and its first two rows (D22.6)."""
    shown = {}
    for table in loaded_tables:
        columns = [(name, str(column.get("data_type") or "?")) for name, column in
                   tables.schema.get_table_columns(table).items() if not name.startswith("_dlt_")]
        if not columns:
            continue
        names = ", ".join(tables.column(name) for name, _ in columns)
        rows = tables.client.execute_sql(f"select {names} from {tables.table(table)} order by 1 desc limit 2")
        shown[table] = {"columns": columns, "rows": [[_cell(v) for v in row] for row in rows or []],
                        "total": totals.get(table, 0)}
    return shown


def _run_source(project: Project, target: Target, name: str, source, into: str | None, plan: _Plan) -> dict:
    from .ingest_checks import SettingsMistake

    started = time.monotonic()
    report: dict = {"source": name, "ok": False}
    made: list = []  # the dlt pipeline, once made (--dev on Snowflake drops its schema at the end)
    try:
        if _swaps(target, plan):
            _load_swapped(project, target, name, source, plan, report, made)
        else:
            _load(project, target, name, source, into, plan, report, made)
    except SettingsMistake as mistake:
        report.update(ok=False, kind="settings", error=str(mistake))
    except _Refused as refused:
        report.update(ok=False, kind=refused.kind, error=str(refused))
    except BaseException as error:  # noqa: BLE001 - SystemExit too: every failure is reported, with the log's tail
        report["ok"] = False
        frozen = _freeze_refusal(plan, error)
        if frozen:
            report.update(kind="settings", error=frozen)
        else:
            kind, message = describe(project, name, error)
            if kind == "source":
                _print_innermost(error)
            report.update(kind=kind, error=message)
    finally:
        if plan.dev and target.type == "snowflake" and not plan.keep and made:
            _drop_dev_schema(made[0])
    report["seconds"] = round(time.monotonic() - started, 1)
    return report


def _swaps(target: Target, plan: _Plan | None = None) -> bool:
    """D22.7: on Snowflake with atomic on (the default, D23; SNOWFLAKE_ATOMIC too) a load
    goes into a clone of the source's raw schema, swapped in only when its checks pass.
    A --dev trial loads its own schema in place."""
    if target.type != "snowflake" or (plan is not None and plan.dev):
        return False
    from .targets import builder_settings

    return bool(builder_settings(target).atomic)


def _raw_warehouse(settings):
    """The builder's connection snowswap runs its statements on (tests give a fake account's)."""
    from .warehouse import SnowflakeWarehouse

    return SnowflakeWarehouse(settings, read_only=False)


def _load_swapped(project: Project, target: Target, name: str, source, plan: _Plan, report: dict, made: list) -> None:
    """An all-or-nothing load (D22.7, PP-swap's snowswap.swap_raw): dlt loads a clone of
    the raw schema (its state travels inside the clone), the checks and the last load's
    facts go there, and the clone is swapped in only when the checks passed. Any failure
    drops the clone, so the raw schema never changed; the error the load raised is
    reported as any source's."""
    from . import snowswap
    from .targets import builder_settings

    settings = builder_settings(target)
    raised: list[BaseException] = []
    said: list[str] = []

    def load(dataset: str) -> None:
        try:
            _load(project, target, name, source, None, plan, report, made, dataset=dataset)
        except BaseException as error:
            raised.append(error)
            raise

    def checks(dataset: str) -> list[str]:
        return [str(report["error"])] if report.get("kind") == "check" else []

    warehouse = _raw_warehouse(settings)
    try:
        snowswap.swap_raw(warehouse.statements(), settings, name, load, checks, said.append)
    except BaseException as error:  # noqa: BLE001
        if raised and error is raised[-1]:
            raise  # the source's own failure: the clone is gone, and the error is reported as usual
        report["ok"] = False
        if isinstance(error, snowswap.ChecksFailed):
            return  # the clone is gone; the check's line says why
        report.update(kind="swap", error=str(error) if isinstance(error, ProjectError) else
                      f"{type(error).__name__}: {error}")
        if isinstance(error.__context__, snowswap.SwapStopped):
            report["landed"] = "maybe"  # the swap ran and couldn't be confirmed: the message says so
        return
    finally:
        warehouse.close()
    report["swapped"] = [line.strip() for line in said if line.strip()]


def _load(project: Project, target: Target, name: str, source, into: str | None, plan: _Plan, report: dict,
          made: list, dataset: str | None = None) -> None:
    """Loads the source and runs its checks, filling `report`. `dataset` is the clone an
    all-or-nothing Snowflake load goes into (default: the source's raw schema)."""
    import dlt

    from . import ingest_resources as resources
    from .ingest_checks import check_line, run_checks

    swapped = dataset is not None
    destination, dataset = _destination(project, target, name, into, plan.dev, dataset=dataset)
    pipeline = dlt.pipeline(
        pipeline_name=name,
        destination=destination,
        dataset_name=dataset,
        pipelines_dir=(project.data / "dlt" / "pipelines").as_posix(),
    )
    made.append(pipeline)
    if plan.dev and target.type == "snowflake":
        _drop_dev_schema(pipeline)  # a trial starts empty, even after a --keep
    before, previous = {}, {}
    if not plan.full_refresh:
        pipeline.sync_destination()  # the state and schema the raw store holds: what "new" is measured against
        before = _counts(pipeline)
        if target.type == "snowflake" and not plan.dev:
            previous = _snowflake_facts(pipeline)
    # The first load is the one with no cursor state yet: rows from a backfill (which keeps no state) don't count.
    first = plan.full_refresh or _continues_from(pipeline) is None
    report["first"] = first
    items = None
    if plan.start is not None or plan.lookback is not None or (first and plan.settings.start is not None):
        items = resources.read_resources(source)
    if plan.start is not None:
        for item in items:
            resources.bounded(item, plan.start, plan.end, plan.zone)
    else:
        if first and plan.settings.start is not None:
            report["floor"] = any([resources.with_floor(item, plan.settings.start, plan.zone)
                                   for item in items if item.incremental is not None])
        if plan.lookback is not None:
            for item in items:
                if item.incremental is not None:
                    resources.lagged(item, plan.lookback)
            report["lookback_days"] = _days(plan.lookback)
            report["lookback_text"] = _lookback_text(plan.lookback)
    report["backfill"] = _qualifies(name, source, items)
    contract = FREEZE if plan.settings.schema == "freeze" and before else None
    pipeline.run(source, refresh="drop_sources" if plan.full_refresh else None, schema_contract=contract)
    noted = _notes(source)
    if noted["tables"]:
        report["notes"] = noted["tables"]
    # In place (atomic: false), the rows stay from here on; a clone's land only when it is swapped in.
    report["landed"] = target.type != "duckdb" and not swapped
    after = _counts(pipeline)
    # New rows are those the table didn't have: a merge that rewrites rows adds none.
    tables = {table: {"new": total if plan.full_refresh else max(total - before.get(table, 0), 0), "total": total}
              for table, total in after.items()}
    report.update(tables=tables, loaded=_loaded(pipeline))
    load_info = pipeline.last_trace.last_load_info if pipeline.last_trace else None
    load_ids = [str(i) for i in (getattr(load_info, "loads_ids", None) or [])]
    with pipeline.sql_client() as client:
        adapter = _DltTables(pipeline, target, client)
        results = run_checks(plan.settings, adapter, {t: v["new"] for t, v in tables.items()},
                             skip_missing_others=plan.dev, totals=after, load_ids=load_ids)
        freshness, stale = _freshness(adapter, plan, tables)
        if plan.dev:
            report["preview"] = _preview(adapter, tables, after)
    warnings = [r.message for r in results if r.warning] + ([stale] if stale else [])
    report.update(checks={"passed": sum(r.passed for r in results), "warned": sum(r.warning for r in results),
                          "warnings": warnings}, warnings=noted["warnings"] + warnings, freshness=freshness)
    if plan.start is not None:
        report["continues_from"] = _continues_from(pipeline)
    failed = [r for r in results if not r.passed and r.check.severity == "error"]
    if failed:
        more = f" (and {len(failed) - 1} more)" if len(failed) > 1 else ""
        report.update(kind="check", error=f"check failed: {check_line(failed[0], plan.settings.file)}{more}")
    else:
        report["ok"] = True
        if target.type == "snowflake" and not plan.dev:
            report["start_note"] = _start_note(name, plan, first, previous)
            _record_snowflake(pipeline, _facts(report, plan, first, previous))


def _notes(source) -> dict:
    """A kind's own words for its tables in the ingest line, and its warnings (Part 12,
    12.5.3): a source may have ml_notes() -> {"tables": {table: text}, "warnings": [text]},
    asked once its load ran. Lake sources say "2 new files, 1,204 rows" and
    "no files match page_views/*.parquet". A kind whose notes fail still loads."""
    ask = getattr(source, "ml_notes", None)
    try:
        said = ask() if callable(ask) else None
    except Exception:  # noqa: BLE001 - words about a load never fail it
        said = None
    said = said if isinstance(said, dict) else {}
    tables = said.get("tables") if isinstance(said.get("tables"), dict) else {}
    warnings = said.get("warnings") if isinstance(said.get("warnings"), list) else []
    return {"tables": {str(table): str(text) for table, text in tables.items() if text},
            "warnings": [str(text) for text in warnings if text]}


def _qualifies(name: str, source, items) -> bool:
    """Whether the source can be backfilled (D22.8's backfill); never fails a load."""
    from . import ingest_resources as resources

    try:
        items = items if items is not None else resources.read_resources(source)
        return bool(items) and resources.backfill_problem(name, items) is None
    except Exception:  # noqa: BLE001
        return False


def _lookback_text(window: timedelta) -> str:
    from .ingest_settings import duration_text

    return duration_text(window)


def _freeze_refusal(plan: _Plan, error: BaseException) -> str | None:
    """schema: freeze refused a change: one line with the settings line, without the row
    (dlt's message quotes the offending data item)."""
    found = next((item for item in _chain(error) if type(item).__name__ == "DataValidationError"), None)
    if found is None:
        return None
    table = getattr(found, "table_name", None) or "a table"
    column = getattr(found, "column_name", None)
    entity = getattr(found, "schema_entity", None) or "change"
    what = f"a new column {column} in {table}" if column and entity == "columns" else (
        f"a new table {table}" if entity == "tables" else f"a changed type in {table}" + (f".{column}" if column else ""))
    file = plan.settings.file or f"ingestion/{plan.settings.source}.yml"
    return (f"{file}, line {plan.settings.line('schema')}\nschema: freeze refused {what}. "
            "Allow it with schema: evolve for one load, then freeze again.")


def _facts(report: dict, plan: _Plan, first: bool, previous: dict) -> dict:
    """What a load records for build.json (D22.8), and the start: it applied."""
    return {"source": report["source"], "backfill": bool(report.get("backfill")),
            "lookback_days": report.get("lookback_days") if plan.start is None else previous.get("lookback_days"),
            "checks": report.get("checks") or {"passed": 0, "warned": 0, "warnings": []},
            "freshness": report.get("freshness"),
            "start": _start_recorded({**report, "first": first}, plan.settings.start_text, previous,
                                     plan.start is not None)}


def _start_recorded(report: dict, start_text: str | None, previous: dict, backfill: bool) -> str | None:
    """The start: a load leaves on record (both warehouses): the one it began at when the
    floor applied; the one before when nothing applied it (a backfill, or a first load
    whose cursor couldn't take it); otherwise today's, once the start note has been said."""
    if report.get("floor"):
        return start_text
    if report.get("first") or backfill:
        return previous.get("start")
    return start_text


def _start_note(name: str, plan: _Plan, first: bool, previous: dict) -> str | None:
    """The one-time note when start: changed after the first load (D22.4)."""
    text = plan.settings.start_text
    if plan.start is not None or first or not text or previous.get("start") == text:
        return None
    return (f"start applies only to the first load of {name}; to load older days, run "
            f"ml ingest {name} --start {plan.settings.start.isoformat()}.")


SNOWFLAKE_FACTS = "_ml_loads"  # Snowflake: each raw schema keeps its source's last-load facts here


def _snowflake_facts(pipeline) -> dict:
    try:
        with pipeline.sql_client() as client:
            rows = client.execute_sql(f"select facts from {client.make_qualified_table_name(SNOWFLAKE_FACTS)}")
        return json.loads(rows[0][0]) if rows else {}
    except Exception:  # noqa: BLE001 - none yet
        return {}


def _record_snowflake(pipeline, facts: dict) -> None:
    """Snowflake keeps D22.8's facts in the source's raw schema (the parent has no
    connection); _list_snowflake reads them back for build.json."""
    with pipeline.sql_client() as client:
        table = client.make_qualified_table_name(SNOWFLAKE_FACTS)
        client.execute_sql(f"create table if not exists {table} (facts varchar)")
        client.execute_sql(f"delete from {table}")
        client.execute_sql(f"insert into {table} (facts) values (%s)", json.dumps(facts, default=str))


def _drop_dev_schema(pipeline) -> None:
    """Snowflake --dev: the transient schema, and dlt's staging schema beside it, go at the end."""
    try:
        with pipeline.sql_client() as client:
            client.drop_dataset()
            with client.with_staging_dataset():
                client.drop_dataset()
    except Exception as error:  # noqa: BLE001 - the run's result stands; say what's left
        print(f"The trial schema couldn't be dropped: {error}", file=sys.stderr)


CONTROL_FLOW = (StopIteration, StopAsyncIteration, GeneratorExit)


def _chain(error: BaseException) -> list[BaseException]:
    """The error and what it came from. A StopIteration context is dlt moving on to its
    next generator (inside its own except), not what went wrong, so the walk ends there."""
    found, seen = [], set()
    while error is not None and id(error) not in seen:
        seen.add(id(error))
        found.append(error)
        error = error.__cause__ or error.__context__
        if isinstance(error, CONTROL_FLOW):
            break
    return found


def innermost(error: BaseException) -> BaseException:
    """The exception the source itself raised: the last one dlt wrapped."""
    chain = _chain(error)
    return next((item for item in reversed(chain) if not type(item).__module__.startswith("dlt.")), chain[-1])


def describe(project: Project, name: str, error: BaseException) -> tuple[str, str]:
    """(kind, one line) for a failed run: what the API answered, a host that
    couldn't be reached, a missing secret, or the exception the source raised.
    URLs keep only their host and path (_redact)."""
    from urllib.parse import urlsplit

    chain = _chain(error)
    for item in chain:
        if type(item).__name__ == "ConfigFieldMissingException":
            return "secret", _missing(name, item)
    for item in chain:
        response = getattr(item, "response", None)
        status = getattr(response, "status_code", None)
        if isinstance(status, int) and status >= 400:
            reason = str(getattr(response, "reason", "") or "").strip()
            host = urlsplit(str(getattr(response, "url", "") or "")).hostname or "the API"
            return "http", f"the API answered {status}{' ' + reason if reason else ''} ({host})"
    for item in chain:
        kind = type(item).__name__
        if kind in ("ConnectionError", "ConnectTimeout", "ReadTimeout", "Timeout", "SSLError"):
            request = getattr(item, "request", None)
            host = urlsplit(str(getattr(request, "url", "") or "")).hostname
            return "http", f"couldn't reach {host or 'the API'} ({kind})"
    inner = innermost(error)
    text = _redact(str(inner).strip().splitlines()[0]) if str(inner).strip() else ""
    where = f"ingestion/{name}.py"
    return "source", f"{where} failed: {type(inner).__name__}: {text}" if text else f"{where} failed: {type(inner).__name__}"


def _list_snowflake(project: Project, target: Target, names: list[str]) -> dict:
    """What each source's raw schema holds on Snowflake, through dlt's client (the
    builder identity): {source: {"tables": {table: rows}, "loaded_at": epoch}}."""
    import dlt

    found = {}
    for name in names:
        schema = raw_schema(target, name, reading=True)
        pipeline = dlt.pipeline(
            pipeline_name=name,
            destination=dlt.destinations.snowflake(credentials=snowflake_credentials(target)),
            dataset_name=schema,
            pipelines_dir=(project.data / "dlt" / "pipelines").as_posix(),
        )
        with pipeline.sql_client() as client:
            rows = client.execute_sql(
                "select table_name, row_count from information_schema.tables "
                "where table_schema = %s and table_type = 'BASE TABLE'", schema.upper())
            tables = {str(t).lower(): int(n or 0) for t, n in rows or []
                      if not str(t).lower().startswith(("_dlt_", SNOWFLAKE_FACTS))}
            loaded = None
            if tables:
                try:
                    done = client.execute_sql(
                        f"select max(inserted_at) from {client.make_qualified_table_name('_dlt_loads')} where status = 0")
                    loaded = done[0][0].timestamp() if done and done[0][0] else None
                except Exception:  # noqa: BLE001
                    loaded = None
        found[name] = {"tables": tables, "loaded_at": loaded, "facts": _snowflake_facts(pipeline) if tables else {}}
    return found


# ---- what ml build calls ------------------------------------------------------------

_inventories: dict[tuple[str, str], dict] = {}  # (project, target) -> the last inventory, for build_info
_facts_listed: dict[tuple[str, str], dict] = {}  # Snowflake: (project, target) -> {source: its last load's facts}


def inventory(project: Project, target: Target, sources: list[SourceFile] | None = None):
    """{source: rawstore.SourceData} for every source in ingestion/."""
    from . import rawstore

    names = [s.name for s in (find_sources(project) if sources is None else sources)]
    if target.type == "duckdb":
        found = rawstore.inventory(target.raw_path, names)
    elif not names:
        found = {}
    else:
        rawstore.require_snowflake_extra()
        check_raw_schemas(target, names)
        listed = _child_list(project, target, names)
        _facts_listed[(project.root.as_posix(), target.name)] = {
            name: dict(listed.get(name, {}).get("facts") or {}) for name in names}
        found = {
            name: rawstore.SourceData(
                dict(listed.get(name, {}).get("tables") or {}), False,
                datetime.fromtimestamp(listed[name]["loaded_at"], timezone.utc)
                if listed.get(name, {}).get("loaded_at") else None)
            for name in names
        }
    _inventories[(project.root.as_posix(), target.name)] = found
    return found


def _child_list(project: Project, target: Target, names: list[str]) -> dict:
    done = subprocess.run(child_command(project, target, "--list", *names), cwd=str(project.root),
                          env=child_env(project), stdin=subprocess.DEVNULL, capture_output=True,
                          text=True, encoding="utf-8", errors="replace")
    for line in done.stdout.splitlines():
        report = _parse(line)
        if report and isinstance(report.get("inventory"), dict):
            return report["inventory"]
    lines = [_redact(line) for line in done.stderr.splitlines() if line.strip()][-TAIL_LINES:]
    raise ProjectError("The raw schemas on Snowflake couldn't be listed:\n" + "\n".join(lines))


def prepare_for_build(project: Project, target: Target, say: Callable[[str], None]) -> list[str]:
    """Before the pipeline step: every source in ingestion/ must have data. One
    without any gets its offline sample (DuckDB), loaded into a copy of the raw
    store that is swapped in; otherwise the build stops. Then the dbt sources
    are written from what the raw store holds. Returns the sources loaded from
    samples by this call."""
    from . import rawstore

    sources = find_sources(project)
    if not sources:
        write_sources(project, target, {})
        return []
    check_profile(project, target)
    held = inventory(project, target, sources)
    empty = [s for s in sources if not held[s.name].has_data]
    for source in empty:
        if source.kind == PYTHON and not _mentions_dlt(source):  # most likely shared code named without its leading _
            raise ProjectError(f"{_relative(project, source.path)} has no dlt source. Name helper files with a "
                               "leading _ (like _helpers.py) so ml skips them.")
        if target.type != "duckdb" or not source.has_sample:
            _, raw_from = dev_schemas(target)
            if raw_from:
                raise ProjectError(f"{source.name} has no data in {raw_schema(target, source.name, reading=True)} "
                                   f"yet. Ingest it in the environment that owns {raw_from}.")
            raise ProjectError(
                f"{source.name} has no data yet. Run ml ingest {source.name} first (it needs the network)."
            )
    loaded = []
    if empty:
        with rawstore.transaction(project, target) as copy:
            rawstore.load_samples(copy, {s.name: s.sample_tables for s in empty})
        for source in empty:
            say(f"  · {source.name} has no data yet, so this build uses its offline sample.")
            say(f"    {_sample_hint(source)}")
            loaded.append(source.name)
        held = inventory(project, target, sources)
    write_sources(project, target, held)
    return loaded


ATTACH_SNIPPET = """\
      attach:
        - path: "{{ env_var('ML_RAW_PATH', '../data/raw.duckdb') }}"
          alias: raw
          read_only: true"""


def check_profile(project: Project, target: Target) -> None:
    """A project with sources that builds with its own pipeline/profiles.yml (DuckDB)
    must attach the raw store as `raw`, or no model can read it. Profiles ml writes
    always do. A profile ml can't read is left for dbt to report."""
    from .dbt import profile_name

    if target.type != "duckdb" or project.profiles != "pipeline":
        return
    path = project.pipeline / "profiles.yml"
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        profile = document[profile_name(project)]
        name = profile.get("target") or "default"
        output = profile["outputs"][name]
    except (OSError, ValueError, yaml.YAMLError, KeyError, TypeError, AttributeError):
        return
    attached = output.get("attach") if isinstance(output, dict) else None
    if isinstance(attached, list) and any(isinstance(a, dict) and a.get("alias") == "raw" for a in attached):
        return
    raise ProjectError(
        f"{_relative(project, path)} doesn't attach the ingested data, so models can't read ingestion/'s sources. "
        f"Add this under outputs: {name}:\n{ATTACH_SNIPPET}"
    )


def _mentions_dlt(source: SourceFile) -> bool:
    """Whether the file even names dlt. ml build never imports a source (that's ml
    ingest's job), so this cheap look is how it tells a helper file from a source."""
    try:
        text = source.path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return True  # unreadable: let the no-data message stand
    return re.search(r"\bdlt\b", text) is not None


def _sample_hint(source: SourceFile) -> str:
    if source.name == "exchange_rates":
        return "Run ml ingest for the European Central Bank's latest rates."
    return f"Run ml ingest {source.name} for its live data."


def write_sources(project: Project, target: Target, held: dict) -> Path | None:
    """Writes pipeline/models/ingestion/_sources.yml from what the raw store holds,
    or removes the folder when no source has data. ml build owns the folder: a file
    without ml's header is refused, never deleted. Hidden files (Finder's .DS_Store)
    go with the folder."""
    folder = project.generated("ingestion")
    if folder.exists():
        for path in sorted(folder.rglob("*")):
            hidden = any(part.startswith(".") for part in path.relative_to(folder).parts)
            if path.is_file() and not hidden and not _written_by_ml(path):
                raise ProjectError(
                    f"{_relative(project, path)} wasn't written by ml build. ml build owns "
                    f"{_relative(project, folder)}/: move your file elsewhere."
                )
        shutil.rmtree(folder)
        from .predictions import _drop_empty

        _drop_empty(project, folder.parent)
    from . import ingest_settings

    entries = [_source_entry(target, name, data, ingest_settings.load(project, name).freshness)
               for name, data in sorted(held.items()) if data.has_data]
    if not entries:
        return None
    folder.mkdir(parents=True)
    path = folder / SOURCES_FILE
    text = HEADER + yaml.safe_dump({"version": 2, "sources": entries}, sort_keys=False, width=120)
    with open(path, "w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
    return path


def _written_by_ml(path: Path) -> bool:
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read(len(HEADER)) == HEADER
    except OSError:
        return False


def _source_entry(target: Target, name: str, data, freshness=None) -> dict:
    """One source of _sources.yml. Snowflake schemas are written out (raw_schema): a
    raw_from target reads another environment's schemas, and an atomic build's dbt
    runs under a scratch schema name (D23), so `{{ target.schema }}` can't name them.
    `freshness` (D22.2's rule) becomes dbt's, for ml freshness (D29.3). These settings sit
    under `config`: dbt 2 refuses them beside the name."""
    database, _ = target.raw_location(name)
    schema = raw_schema(target, name, reading=True)
    config: dict = {"meta": {"ml_ingestion": True, "sample": bool(data.sample)}}
    if freshness is not None:
        rule = {}
        if freshness.warn_after is not None:
            rule["warn_after"] = _dbt_period(freshness.warn_after)
        if freshness.error_after is not None:
            rule["error_after"] = _dbt_period(freshness.error_after)
        config["freshness"] = rule
        if freshness.column == "loaded_at":  # when ml loaded the rows: dlt's load table (dbt 1.10 and later)
            loads = f"{database}.{schema}._dlt_loads" if target.type == "duckdb" else (
                f"{database}.{schema}._DLT_LOADS")
            config["loaded_at_query"] = f"select max(inserted_at) from {loads} where status = 0"
        else:  # dbt's freshness takes only a timestamp: a date column (the template's) counts from its
            # midnight UTC, and a timestamp keeps its moment (DuckDB's epoch reads a naive time as UTC, as dbt does)
            column = freshness.column
            config["loaded_at_field"] = (f"to_timestamp(epoch({column}))" if target.type == "duckdb"
                                         else f"cast({column} as timestamp_ntz)")
    return {"name": name, "database": database, "schema": schema, "config": config,
            "tables": [{"name": table} for table in sorted(data.tables)]}


def _dbt_period(delta: timedelta) -> dict:
    """dbt's {count, period} for a warn_after or error_after."""
    seconds = int(delta.total_seconds())
    for period, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds % size == 0:
            return {"count": seconds // size, "period": period}
    return {"count": max(seconds // 60, 1), "period": "minute"}


def check_pipeline(project: Project, target: Target, dbt_manifest: dict) -> None:
    """After the pipeline step: refuses a view that reads raw data (an ingested
    source, a snapshot, anything in the `raw` catalog), directly or through other
    views and ephemeral models. The engine and the cloud read the warehouse without
    data/raw.duckdb, so such a view would fail when a dashboard reads it."""
    nodes = dbt_manifest.get("nodes") or {}
    sources = dbt_manifest.get("sources") or {}
    raw_catalog = "raw"

    def raw_reason(key: str) -> str | None:
        """Why this upstream relation is raw data, or None."""
        node = sources.get(key)
        if node is not None:
            meta = node.get("meta") or {}
            if meta.get("ml_ingestion") or str(node.get("database") or "").lower() == raw_catalog:
                return f"the ingested source {node.get('source_name') or key.split('.')[-2]}"
            return None
        node = nodes.get(key) or {}
        if str(node.get("database") or "").lower() == raw_catalog and node.get("resource_type") in (
            "snapshot", "model", "seed"
        ):
            kind = "snapshot" if node.get("resource_type") == "snapshot" else "table"
            return f"the raw {kind} {node.get('name') or key.split('.')[-1]}"
        return None

    def materialized(node: dict) -> str:
        return str((node.get("config") or {}).get("materialized") or "").lower()

    def reads_raw(key: str, seen: set) -> tuple[str, list[str]] | None:
        """(what it reads, the views on the way) for a view or an ephemeral model."""
        for parent in ((nodes.get(key) or {}).get("depends_on") or {}).get("nodes") or []:
            if parent in seen:
                continue
            seen.add(parent)
            reason = raw_reason(parent)
            if reason:
                return reason, []
            node = nodes.get(parent) or {}
            if node.get("resource_type") == "model" and materialized(node) in ("view", "ephemeral"):
                found = reads_raw(parent, seen)
                if found:
                    return found[0], [node.get("name") or parent.split(".")[-1], *found[1]]
        return None

    for key, node in sorted(nodes.items()):
        if node.get("resource_type") != "model" or materialized(node) != "view":
            continue
        found = reads_raw(key, set())
        if not found:
            continue
        reason, through = found
        via = f" (through {', '.join(through)})" if through else ""
        raise _view_refused(project, node, f"{reason}{via}")

    # SQL that names raw.<source>.<table> itself leaves no trace in the manifest: bind
    # every view of the new warehouse the way dashboards read it, without raw attached.
    if target.type == "duckdb":
        from . import rawstore

        for schema, view in rawstore.views_reading_raw(target.building_warehouse):
            node = next((n for n in nodes.values() if n.get("resource_type") == "model"
                         and str(n.get("schema") or "").lower() == schema.lower()
                         and str(n.get("alias") or n.get("name") or "").lower() == view.lower()), None)
            raise _view_refused(project, node or {"name": view, "path": f"{schema}.{view}"}, "the raw catalog")


def _view_refused(project: Project, node: dict, reason: str) -> ProjectError:
    path = node.get("original_file_path")
    file = _relative(project, project.pipeline / path) if path else f"The view {node.get('path') or node.get('name')}"
    return ProjectError(
        f"{file} reads {reason} but is a view.\n"
        "Make it a table, for example with {{ config(materialized='table') }}: "
        "dashboards read the warehouse without data/raw.duckdb."
    )


def build_info(project: Project, target: Target) -> list[dict]:
    """build.json's ingestion[] (2.2, D22.8): each source with data, whether it is still
    its sample, when it was loaded, its tables' rows, and what its last load recorded
    (whether it can be backfilled, its lookback, its checks and freshness). DuckDB reads
    the raw store again (cheap); Snowflake reuses what prepare_for_build listed (the raw
    schemas can't change while the build holds the project lock)."""
    from . import ingest_settings, rawstore
    from .files import FileError

    found = _inventories.get((project.root.as_posix(), target.name)) if target.type != "duckdb" else None
    if found is None:
        found = inventory(project, target)
    records = (rawstore.load_records(target.raw_path) if target.type == "duckdb" and target.raw_path
               else _facts_listed.get((project.root.as_posix(), target.name), {}))
    entries = []
    for name, data in sorted(found.items()):
        if not data.has_data:
            continue
        try:
            rule = ingest_settings.load(project, name)
        except (FileError, ProjectError):
            rule = ingest_settings.SourceSettings(name)
        record = {} if data.sample else records.get(name, {})
        lookback = record.get("lookback_days")
        if lookback is None and rule.lookback is not None:
            lookback = _days(rule.lookback)
        freshness = record.get("freshness")
        if freshness is None and rule.freshness is not None:
            freshness = {"column": rule.freshness.column, "newest": None, "warn_after": rule.freshness.warn_text,
                         "error_after": rule.freshness.error_text}
        entries.append({
            "source": name,
            "sample": data.sample,
            "loaded_at": data.loaded_at.isoformat() if data.loaded_at else None,
            "tables": dict(sorted(data.tables.items())),
            "backfill": bool(record.get("backfill", False)),
            "lookback_days": lookback,
            "checks": record.get("checks") or {"passed": 0, "warned": 0, "warnings": []},
            "freshness": freshness,
        })
    return entries


if __name__ == "__main__":
    # `python -m` runs this file as __main__, a second copy of the module: hand over to
    # metric_layer.ingest itself, where modules imported with --import register their kinds.
    importlib.import_module("metric_layer.ingest")._child(sys.argv[1:])
