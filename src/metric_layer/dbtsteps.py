"""dbt tests, source freshness, snapshots and other dbt commands (contract Part 11, D29;
track PP-steps).

- `ml test` runs dbt's data and unit tests against the current build. DuckDB: on a scratch
  copy, data/building/test/<the warehouse's file name> (DuckDB names the catalog after the
  file), with the raw store attached read-only, so ml dev is untouched and store_failures
  writes only into the copy, deleted afterwards. Snowflake: in place, as the builder.
- `ml build --test` runs the same tests on the new build, after the check step and before
  the swap (hook 7, `test_build`); a failing test stops the build and nothing changes.
- `ml freshness` runs dbt's `source freshness` (DuckDB: an empty scratch database with the
  raw store attached read-only) and writes data/freshness.json.
- `ml snapshot` takes dbt snapshots, which live with the raw data, outside builds: DuckDB
  through rawstore.transaction (a copy of data/raw.duckdb, swapped in only if every snapshot
  passed), with the profile output whose `raw` attach is writable, `snapshot`; Snowflake in
  <SCHEMA>_SNAPSHOTS. Builds never take snapshots (they exclude them, F-5).
- `ml dbt COMMAND` runs the dbt commands ml allows (D29.5), with the same profile, target and
  --vars as builds; the others are refused with their fix.
- `prepare_pipeline` (hook 2) runs `dbt deps` when the project's packages changed, and checks
  where snapshots are stored and that the snapshots a build reads were taken.

Every dbt command runs in its own process through dbt.py's helpers (the dbt next to ml, the
build's environment and arguments), under the project lock.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, Sequence

from .files import FileError, ProjectError, UsageError

if TYPE_CHECKING:
    from .project import Project
    from .targets import Target
    from .warehouse import BuildContext

NOTHING_CHANGED = "Nothing was changed."
TEST_NEEDS_BUILD = "Nothing built yet for target {target}. Run ml build first; ml test checks the current build."
DBT_NEEDS_BUILD = "Nothing built yet for target {target}. Run ml build first; ml dbt {command} reads the current build."
RUN_OPERATION_DUCKDB = ("run-operation changes the warehouse outside a build, and the next ml build replaces the file. "
                        "Use an on-run-end hook in dbt_project.yml instead.")
SNAPSHOT_MISPLACED = "{name} is stored in {where}, which the next ml build replaces. Store it with the raw data: {fix}"
# When dbt_project.yml stores every snapshot with the raw data (the template's), and when it doesn't (ml init's).
SNAPSHOT_FIX_DEFAULTS = "leave out its database and schema; pipeline/dbt_project.yml sets them for every snapshot."
SNAPSHOT_FIX_VALUES = ("database \"{{ 'raw' if target.type == 'duckdb' else target.database }}\", target_schema "
                       "\"{{ var('ml_schema', target.schema) }}_snapshots\" (in a SQL snapshot's config: "
                       "database=ml_snapshot_database(), target_schema=ml_snapshot_schema()).")
SNAPSHOTS_THEIRS = ("The snapshots of a dbt project you already had stay with your own dbt: take them with your own "
                    "dbt snapshot. ml build reads them and never writes to them.")
SNAPSHOT_UNTAKEN = "{name} hasn't been taken yet. Run ml snapshot first."
SNAPSHOT_NEEDS_BUILD = ("{name} snapshots the model {model}, which needs a current build. Run ml build first; "
                        "snapshots of sources don't need one.")
NO_SNAPSHOT_OUTPUT = ("pipeline/profiles.yml has no `snapshot` output, which ml snapshot writes the raw store "
                      "through. Copy it from a new project's profiles.yml (ml init NAME), see docs/dbt-steps.md.")
FRESHNESS_FILE = "freshness.json"
NOT_LOADED_LINE = "hasn't been loaded yet"
NOT_LOADED = "{names} {verb} been loaded yet. Run ml ingest."
TAIL = 25  # lines of dbt's output kept with an error


# ---- running dbt outside a build -------------------------------------------------------------------


class _Scratch:
    """What dbt.py needs to run dbt for a command outside a build on DuckDB: a copy of
    the current build (or an empty file) in target.building/<purpose>/, keeping the
    warehouse's file name, with the raw store (or the given copy of it) attached. The
    folder goes when the command ends."""

    def __init__(self, project: Project, target: Target, purpose: str, *, copy_build: bool,
                 raw_path: Path | None = None):
        from . import calendar
        from .warehouse import ensure_raw_store

        self.project, self.target = project, target
        self.today, self.timezone = project.today(), project.zone()
        self.vars = dict(calendar.dbt_vars(project))
        self.folder = target.building / purpose
        shutil.rmtree(self.folder, ignore_errors=True)
        self.folder.mkdir(parents=True, exist_ok=True)
        self.warehouse_path = self.folder / target.path.name
        self.raw_path = raw_path if raw_path is not None else target.raw_path
        if copy_build:
            shutil.copy2(target.path, self.warehouse_path)
        ensure_raw_store(self.raw_path)

    def close(self) -> None:
        shutil.rmtree(self.folder, ignore_errors=True)


def has_build(target: Target) -> bool:
    """True when the target has a current build to test or copy."""
    if target.type != "duckdb":
        return target.manifest.exists() and target.build_info.exists()
    return target.path.exists() and target.manifest.exists() and target.build_info.exists()


def _check_copyable(project: Project, target: Target, what: str) -> None:
    from .warehouse import wal_message, wal_of

    if target.type == "duckdb" and wal_of(target.path).exists():  # a copy would miss what the log holds
        raise ProjectError(wal_message(project, target.path, f"{what} works on a copy of the warehouse, which would miss "
                                                             "what that file holds. "))


def _context(project: Project, target: Target, purpose: str, *, copy_build: bool, raw_path: Path | None = None):
    """A context to run dbt in: a scratch DuckDB (see _Scratch), or the Snowflake
    target in place, as the builder."""
    if target.type == "dbt_cloud":
        raise ProjectError(f"{target.name} reads metrics from dbt Cloud, which runs dbt itself. ml {purpose} runs on a "
                           "warehouse target, like local or snowflake.")
    if target.type == "duckdb":
        if copy_build:
            _check_copyable(project, target, f"ml {purpose}")
        return _Scratch(project, target, purpose, copy_build=copy_build, raw_path=raw_path)
    from . import calendar
    from .warehouse import begin_build

    # In place, never copied and swapped (D23): these commands test, read or snapshot, not build.
    context = begin_build(project, target, today=project.today(), timezone=project.zone(), partial=True, atomic=False)
    context.vars = {**context.vars, **calendar.dbt_vars(project)}
    return context


def write_sources(project: Project, target: Target, note: bool = True) -> dict:
    """dbt can't parse a model that reads an ingested source until
    pipeline/models/ingestion/_sources.yml names it. ml build writes that file before dbt
    runs (ingest.prepare_for_build); the commands here that parse the project write it the
    same way, from what the raw store holds, so they work after ml ingest and before the
    first build. They load no samples (that would change data/raw.duckdb): a source
    without data is left out, with a note. Returns {source: rawstore.SourceData}."""
    from . import ingest

    sources = ingest.find_sources(project)
    if not sources:
        ingest.write_sources(project, target, {})
        return {}
    ingest.check_profile(project, target)
    held = ingest.inventory(project, target, sources)
    for source in sources:
        if note and not held[source.name].has_data:
            print(f"  · {source.name} has no data yet, so dbt can't read it. Run ml ingest {source.name} first, "
                  "or ml build to use its offline sample.", file=sys.stderr, flush=True)
    ingest.write_sources(project, target, held)
    return dict(held)


def _close(context) -> None:
    close = getattr(context, "close", None)
    if callable(close):
        close()


@dataclass
class _Run:
    code: int
    lines: list[str]
    results: dict = field(default_factory=dict)  # run_results.json or sources.json, {} when dbt wrote none

    def tail(self, count: int = TAIL) -> str:
        return "\n".join(self.lines[-count:])


def _dbt(context, args: list[str], *, results: str | None = "run_results.json", output: str | None = None,
         echo: bool = False, fresh: bool = True) -> _Run:
    """Runs one dbt command in its own process, with the build's profile, --vars and
    environment, and returns its exit code, output and results file. `output` names
    another profile output (`snapshot`); `echo` passes dbt's output through instead
    of keeping it; `fresh=False` reuses what dbt read a moment ago, in the same build."""
    from .dbt import dbt_args, dbt_env, dbt_executable, state_args

    project = context.project
    base = dbt_args(context)
    if output is not None:
        base = _with_output(context, base, output)
    if args[:1] == ["deps"]:  # dbt deps takes neither --target-path nor --target
        base = _without(base, ("--target-path", "--target"))
    elif args[:1] == ["debug"]:  # nor does dbt debug take --target-path
        base = _without(base, ("--target-path",))
    if args[:1] != ["deps"] and fresh:
        # dbt's partial parsing can count a changed metric twice ("dbt found two metrics with the
        # name"), which is why builds delete its file before their first dbt command; so does
        # every dbt command here, hook 2's parse included (it runs before the build's delete).
        (project.dbt_target / "partial_parse.msgpack").unlink(missing_ok=True)
    command = [str(dbt_executable()), *args, *state_args(context, args), *base]
    written = project.dbt_target / results if results else None
    if written is not None:
        written.unlink(missing_ok=True)  # a stale file would speak for this run
    if echo:
        done = subprocess.run(command, cwd=str(project.pipeline), env=dbt_env(context), text=True, encoding="utf-8",
                              errors="replace")
        lines: list[str] = []
    else:
        done = subprocess.run(command, cwd=str(project.pipeline), env=dbt_env(context), capture_output=True,
                              text=True, encoding="utf-8", errors="replace")
        from .existing import masked

        lines = masked(context, done.stdout + done.stderr).strip().splitlines()
    found: dict = {}
    if written is not None:
        try:
            found = json.loads(written.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            found = {}
    return _Run(done.returncode, lines, found if isinstance(found, dict) else {})


def _without(args: list[str], flags: Sequence[str]) -> list[str]:
    """args less each of these flags and its value."""
    out, skip = [], False
    for arg in args:
        if skip:
            skip = False
        elif arg in flags:
            skip = True
        else:
            out.append(arg)
    return out


def _with_output(context, args: list[str], output: str) -> list[str]:
    """dbt_args with another output of the profile: the template's profiles.yml has a
    `snapshot` output whose raw attach is writable (F-9); a profile ml writes (ml init
    projects) gets one written next to it."""
    args = list(args)
    if "--target" in args:  # a profile ml wrote: data/dbt/profiles.yml, one output per target
        import yaml

        folder = Path(args[args.index("--profiles-dir") + 1])
        document = yaml.safe_load((folder / "profiles.yml").read_text(encoding="utf-8"))
        name = next(iter(document))
        outputs = document[name]["outputs"]
        chosen = dict(outputs[args[args.index("--target") + 1]])
        if output == "snapshot":
            chosen["attach"] = [{**attach, "read_only": False} if attach.get("alias") == "raw" else attach
                                for attach in chosen.get("attach") or []]
        written = folder / output
        written.mkdir(parents=True, exist_ok=True)
        document[name] = {"target": output, "outputs": {output: chosen}}
        (written / "profiles.yml").write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8", newline="\n")
        args[args.index("--profiles-dir") + 1] = written.as_posix()
        args[args.index("--target") + 1] = output
        return args
    _check_output(context.project, output)
    return args + ["--target", output]


def _check_output(project: Project, output: str) -> None:
    import yaml

    from .dbt import profile_name

    path = project.pipeline / "profiles.yml"
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        outputs = (document.get(profile_name(project)) or {}).get("outputs") or {}
    except (OSError, ValueError, AttributeError, yaml.YAMLError):
        outputs = {}
    if output not in outputs:
        raise ProjectError(NO_SNAPSHOT_OUTPUT)


def _manifest(project: Project) -> dict:
    """dbt's manifest.json from the last dbt command (written to the target folder)."""
    try:
        found = json.loads((project.dbt_target / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return found if isinstance(found, dict) else {}


def _failed(what: str, run: _Run) -> ProjectError:
    tail = run.tail()
    return ProjectError(f"{what}:\n{tail}" if tail else f"{what}.")


def _say(line: str = "") -> None:
    """Prints a line at once: errors go to stderr, and in a pipe they must not pass it."""
    print(line, flush=True)


def _plural(count: int, word: str, many: str | None = None) -> str:
    return f"{count:,} {word if count == 1 else (many or word + 's')}"


def _seconds(value: object) -> str:
    try:
        return f"{float(value):.1f} s"
    except (TypeError, ValueError):
        return "0.0 s"


def _built_at(project: Project, target: Target) -> str:
    """"18 Dec, 11:40": when the current build was made, in the project's zone."""
    try:
        info = json.loads(target.build_info.read_text(encoding="utf-8"))
        moment = datetime.fromisoformat(str(info.get("built_at")))
    except (OSError, ValueError, TypeError):
        return "an earlier build"
    from zoneinfo import ZoneInfo

    local = moment.astimezone(ZoneInfo(project.zone()))
    return f"{local.day} {local:%b}, {local:%H:%M}"


# ---- dbt deps and the checks before a build's dbt (hook 2) ------------------------------------------


def _project_yaml(project: Project) -> dict:
    import yaml

    try:
        found = yaml.safe_load((project.pipeline / "dbt_project.yml").read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return {}
    return found if isinstance(found, dict) else {}


def _packages_file(project: Project) -> Path | None:
    """packages.yml or dependencies.yml when it lists packages."""
    import yaml

    for name in ("packages.yml", "dependencies.yml"):
        path = project.pipeline / name
        try:
            found = yaml.safe_load(path.read_text(encoding="utf-8")) if path.is_file() else None
        except (OSError, ValueError, yaml.YAMLError):
            return path  # dbt says what is wrong with it
        if isinstance(found, dict) and found.get("packages"):
            return path
    return None


def _install_path(project: Project) -> Path:
    return project.pipeline / str(_project_yaml(project).get("packages-install-path") or "dbt_packages")


def deps_needed(project: Project) -> bool:
    """dbt deps is due when the project lists packages and they aren't installed, or
    the packages file or package-lock.yml changed since they were (D29.6)."""
    packages = _packages_file(project)
    if packages is None:
        return False
    installed = _install_path(project)
    if not installed.is_dir():
        return True
    if project.adopted:  # their packages, as they installed them: ml only fills in what isn't there
        return False
    newest = max(path.stat().st_mtime for path in (packages, project.pipeline / "package-lock.yml") if path.exists())
    return installed.stat().st_mtime < newest


def _installed_packages(project: Project) -> list[str]:
    """"dbt_utils 1.3.0" for each package in package-lock.yml."""
    import yaml

    try:
        found = yaml.safe_load((project.pipeline / "package-lock.yml").read_text(encoding="utf-8")) or {}
    except (OSError, ValueError, yaml.YAMLError):
        return []
    names = []
    entries = found.get("packages") if isinstance(found, dict) else None
    for entry in entries if isinstance(entries, list) else []:
        if not isinstance(entry, dict):
            continue
        if entry.get("package"):
            names.append(f"{str(entry['package']).split('/')[-1]} {entry.get('version', '')}".strip())
        elif entry.get("git"):
            names.append(f"{str(entry['git']).rstrip('/').split('/')[-1].removesuffix('.git')} {entry.get('revision', '')}".strip())
        elif entry.get("local"):
            names.append(Path(str(entry["local"])).name)
        elif entry.get("name"):
            names.append(str(entry["name"]))
    return names


def ensure_deps(context, say: Callable[[str], None]) -> None:
    """Runs dbt deps when deps_needed, and says what it installed."""
    project = context.project
    if not deps_needed(project):
        return
    started = time.monotonic()
    installed = _install_path(project)
    lock = project.pipeline / "package-lock.yml"
    before = lock.read_bytes() if lock.is_file() else None
    try:
        run = _dbt(context, ["deps"], results=None)
    except BaseException:
        shutil.rmtree(installed, ignore_errors=True)  # half installed: the next build runs deps again
        raise
    finally:
        if project.adopted and lock.is_file() and lock.read_bytes() != before:
            # dbt writes a lock file, or writes over one another dbt made. In people's own
            # project ml leaves it as it was.
            lock.unlink() if before is None else lock.write_bytes(before)
    if run.code != 0:
        # dbt deps empties and remakes the folder before it installs: a newer, half-full folder
        # would look installed to deps_needed, so it goes, and the next build runs deps again.
        shutil.rmtree(installed, ignore_errors=True)
        raise _failed("dbt deps failed (it needs the network the first time a package is installed)", run)
    if installed.is_dir():
        os.utime(installed)  # newer than the lock file dbt just wrote, so the next build skips deps
    names = _installed_packages(project)
    listed = f" ({', '.join(names)})" if names else ""
    say(f"  · dbt deps: {_plural(len(names), 'package')}{listed} · {time.monotonic() - started:.1f} s")


SNAPSHOTS_KEY = re.compile(r"^snapshots[ \t]*:", re.MULTILINE)
# Where dbt reads YAML properties, snapshots: included, besides snapshot-paths.
YAML_PATHS = (("model-paths", "models"), ("seed-paths", "seeds"), ("analysis-paths", "analyses"),
              ("macro-paths", "macros"), ("test-paths", "tests"))


def _snapshot_files(project: Project) -> bool:
    """True when the dbt project defines snapshots: a file in its snapshot-paths (default
    snapshots/), or a YAML file in its other paths with a snapshots: key, which dbt reads too."""
    config = _project_yaml(project)

    def folders(key: str, default: str) -> list[Path]:
        value = config.get(key) or [default]
        return [project.pipeline / str(folder) for folder in (value if isinstance(value, list) else [value])]

    for root in folders("snapshot-paths", "snapshots"):
        if root.is_dir() and any(path.suffix in (".sql", ".yml", ".yaml") for path in root.rglob("*") if path.is_file()):
            return True
    for key, default in YAML_PATHS:
        for root in folders(key, default):
            for path in root.rglob("*") if root.is_dir() else ():
                if path.suffix not in (".yml", ".yaml") or not path.is_file():
                    continue
                try:
                    if SNAPSHOTS_KEY.search(path.read_text(encoding="utf-8", errors="replace")):
                        return True
                except OSError:
                    continue
    return False


def prepare_pipeline(project: Project, target: Target, ctx: BuildContext, say: Callable[[str], None]) -> None:
    """Hook 2, before a build's first dbt command: dbt deps when the packages changed
    (D29.6), then, when the project has snapshots, where they are stored and whether
    the ones the build reads were taken (D29.4)."""
    ensure_deps(ctx, say)
    if project.adopted and target.type == "duckdb":  # their snapshots are in their own file, read like sources
        from . import existing

        existing.prepare(project, target, ctx, say)
        return
    if not _snapshot_files(project):
        return
    run = _dbt(ctx, ["parse"], results=None)
    if run.code != 0:
        raise _failed("dbt couldn't parse the project", run)
    manifest = _manifest(project)
    errors = snapshot_problems(project, target, manifest)
    if errors:
        raise errors[0]
    if not getattr(ctx, "partial", False):  # a partial build may not build the models that read it
        _check_taken(project, target, manifest)


def snapshot_problems(project: Project, target: Target, manifest: dict) -> list[FileError]:
    """Snapshots stored where a build would replace them, each with its file and line:
    on DuckDB they belong in the raw store, on Snowflake in <SCHEMA>_SNAPSHOTS."""
    problems = []
    for node in _snapshots(manifest):
        database, schema = str(node.get("database") or ""), str(node.get("schema") or "")
        if target.type == "duckdb":
            ok = database == "raw"
        elif target.type == "snowflake":  # <SCHEMA>_SNAPSHOTS, D22.7's user suffix included (D23's names)
            from .targets import schema_names

            names = schema_names(target)
            ok = schema.upper() == names.snapshots and database.upper() == names.database
            if project.adopted and not ok:  # a dbt project ml works beside takes its own, where it always did
                ok = not (schema.upper() == names.main or schema.upper().startswith(f"{names.main}_"))
        else:
            ok = True
        if not ok:
            file, line = _where(project, node)
            fix = SNAPSHOT_FIX_DEFAULTS if _has_snapshot_defaults(project) else SNAPSHOT_FIX_VALUES
            problems.append(FileError(file, line, SNAPSHOT_MISPLACED.format(name=node.get("name"),
                                                                            where=f"{database}.{schema}", fix=fix)))
    return problems


def _has_snapshot_defaults(project: Project) -> bool:
    """True when dbt_project.yml sets a database for the project's snapshots (the template does)."""
    config = _project_yaml(project)
    snapshots = config.get("snapshots") if isinstance(config.get("snapshots"), dict) else {}
    own = snapshots.get(str(config.get("name") or "")) if isinstance(snapshots, dict) else None
    return isinstance(own, dict) and "+database" in own


def _snapshots(manifest: dict) -> list[dict]:
    return [node for key, node in (manifest.get("nodes") or {}).items()
            if isinstance(node, dict) and str(key).startswith("snapshot.")]


def _where(project: Project, node: dict) -> tuple[str, int]:
    """The node's file, as people see it (pipeline/snapshots/brands.yml), and its line."""
    relative = str(node.get("original_file_path") or node.get("path") or "").replace("\\", "/")  # dbt's \ on Windows
    path = project.pipeline / relative
    shown = f"{project.pipeline.name}/{relative}" if relative else project.pipeline.name
    line = 1
    try:
        name = re.escape(str(node.get("name")))
        for number, text in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
            if re.search(rf"name:\s*['\"]?{name}['\"]?\s*$", text) or re.search(rf"snapshot\s+{name}\b", text):
                line = number
                break
    except OSError:
        pass
    return shown, line


def _check_taken(project: Project, target: Target, manifest: dict) -> None:
    """A build whose models read a snapshot never taken stops before dbt (D29.4). On
    DuckDB the raw store says which snapshots exist."""
    if target.type != "duckdb" or target.raw_path is None or not target.raw_path.exists():
        return
    snapshots = {key: node for key, node in (manifest.get("nodes") or {}).items() if str(key).startswith("snapshot.")}
    read = [key for node in (manifest.get("nodes") or {}).values() if str(node.get("resource_type")) == "model"
            for key in (node.get("depends_on") or {}).get("nodes") or [] if key in snapshots]
    if not read:
        return
    existing = _raw_tables(target.raw_path)
    for key in dict.fromkeys(read):
        node = snapshots[key]
        relation = (str(node.get("schema") or ""), str(node.get("alias") or node.get("name") or ""))
        if relation not in existing:
            raise ProjectError(SNAPSHOT_UNTAKEN.format(name=node.get("name")))


def _raw_tables(path: Path) -> set[tuple[str, str]]:
    """(schema, table) of every table in a DuckDB raw store."""
    from .warehouse import DuckDbWarehouse

    store = DuckDbWarehouse(path, read_only=True)
    try:
        frame = store.sql("select table_schema, table_name from information_schema.tables "
                          f"where table_catalog = '{store.catalog}'")
        return {(str(schema), str(name)) for schema, name in frame.itertuples(index=False)}
    finally:
        store.close()


# ---- tests (D29.2) -------------------------------------------------------------------------


@dataclass
class TestReport:
    passed: int = 0
    warned: list[str] = field(default_factory=list)  # "unique_x: 3 duplicate rows"
    failed: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)  # tests that couldn't run

    @property
    def ok(self) -> bool:
        return not self.failed and not self.errors

    def line(self) -> str:
        """"24 passed, 1 warning": the build's step line."""
        parts = [f"{self.passed:,} passed"]
        if self.warned:
            parts.append(_plural(len(self.warned), "warning"))
        if self.failed:
            parts.append(f"{len(self.failed):,} failed")
        if self.errors:
            parts.append(f"{len(self.errors):,} couldn't run")
        return ", ".join(parts)

    def lines(self) -> list[str]:
        """ml test's lines: what passed, then each warning and failure."""
        out = [f"  ✓ {_plural(self.passed, 'test')} passed"] if self.passed or not (self.warned or self.failed or self.errors) else []
        for mark, label, details in (("!", _plural(len(self.warned), "warning"), self.warned),
                                     ("✗", f"{len(self.failed):,} failed", self.failed),
                                     ("✗", f"{len(self.errors):,} couldn't run", self.errors)):
            for index, detail in enumerate(details):
                head = f"  {mark} {label:<12}" if index == 0 else " " * 16
                out.append(f"{head}{detail}")
        return out

    def summary(self) -> str:
        """The last line when something failed: "1 test failed."."""
        parts = []
        if self.failed:
            parts.append(f"{_plural(len(self.failed), 'test')} failed.")
        if self.errors:
            parts.append(f"{_plural(len(self.errors), 'test')} couldn't run.")
        return " ".join(parts)


def _report(run: _Run, manifest: dict) -> TestReport:
    report = TestReport()
    nodes = {**(manifest.get("nodes") or {}), **(manifest.get("unit_tests") or {})}
    for result in run.results.get("results") or []:
        if not isinstance(result, dict):
            continue
        key = str(result.get("unique_id") or "")
        if key.split(".")[0] not in ("test", "unit_test"):
            continue
        node = nodes.get(key) or {}
        name = str(node.get("name") or key.split(".")[-1])
        status = str(result.get("status") or "")
        failures = result.get("failures")
        if status == "pass":
            report.passed += 1
            continue
        if isinstance(failures, int) and status in ("warn", "fail"):
            duplicate = ((node.get("test_metadata") or {}).get("name") == "unique")
            what = ("duplicate row" if duplicate else "row") if failures == 1 else ("duplicate rows" if duplicate else "rows")
            detail = f"{name}: {failures:,} {what}"
        else:
            message = str(result.get("message") or status).strip().splitlines()
            detail = f"{name}: {message[0] if message else status}"
        if status == "warn":
            report.warned.append(detail)
        elif status == "fail":
            report.failed.append(detail)
        elif status != "skipped":
            report.errors.append(detail)
    return report


def run_tests(context, select: Sequence[str] = (), exclude: Sequence[str] = ()) -> TestReport:
    """dbt test on the context's warehouse, read from its results."""
    args = ["test", *(["--select", *select] if select else []), *(["--exclude", *exclude] if exclude else [])]
    run = _dbt(context, args)
    report = _report(run, _manifest(context.project))
    if run.code != 0 and report.ok:  # dbt stopped before running the tests: a parse or profile error
        raise _failed("dbt couldn't run the tests", run)
    return report


def _untaken_with_tests(project: Project, target: Target, manifest: dict) -> list[str]:
    """Snapshots with tests that weren't taken yet (DuckDB: not in the raw store, nor in the
    database of a dbt project ml works beside). Their tests read a table that isn't there,
    so they wait for the snapshot."""
    nodes = {str(node.get("unique_id")): node for node in _snapshots(manifest)}
    if target.type != "duckdb" or not nodes:
        return []
    tested = {key for node in (manifest.get("nodes") or {}).values() if str(node.get("resource_type")) == "test"
              for key in (node.get("depends_on") or {}).get("nodes") or [] if key in nodes}
    if not tested:
        return []
    taken = _raw_tables(target.raw_path) if target.raw_path is not None and target.raw_path.exists() else set()
    if project.adopted:
        from . import existing

        taken |= existing.their_tables(project, target)
    return sorted(str(nodes[key].get("name")) for key in tested
                  if (str(nodes[key].get("schema") or ""), str(nodes[key].get("alias") or nodes[key].get("name") or ""))
                  not in taken)


def _untaken_note(project: Project, name: str) -> str:
    return (f"  · {name} hasn't been taken yet, so its tests didn't run. "
            f"Run {'dbt snapshot in your own project' if project.adopted else 'ml snapshot'}.")


def test_refusal(project: Project, target: Target) -> str | None:
    """Why `ml build --test` can't run for this target, said before anything is
    built; None when it can."""
    if target.type == "dbt_cloud":
        return f"{target.name} reads metrics from dbt Cloud, which runs dbt's tests itself."
    return None


def test_build(project: Project, target: Target, ctx: BuildContext, say: Callable[[str], None]) -> str | None:
    """Hook 7, `ml build --test`: dbt's tests on the new build before it is swapped in
    (DuckDB: the building file; Snowflake: where it builds). A failing test stops the
    build; warnings don't. Returns the step's line."""
    untaken = _untaken_with_tests(project, target, _manifest(project))  # dbt build just wrote the manifest
    for name in untaken:
        say(_untaken_note(project, name))
    report = run_tests(ctx, (), untaken)
    if not report.ok:
        details = "\n".join(report.failed + report.errors)
        raise ProjectError(f"{report.summary()} The build wasn't swapped in.\n{details}")
    for warning in report.warned:
        from .jobs import warn

        warn(warning)
    return report.line() if report.passed or report.warned else "no tests"


def run_test(args: Any) -> None:
    """`ml test [--select SELECTOR ...] [--exclude SELECTOR ...] [--target NAME]`."""
    from .build import check_selectors
    from .lock import project_lock
    from .project import find_project

    select, exclude = check_selectors("--select", args.select or ()), check_selectors("--exclude", args.exclude or ())
    project = find_project(fetch_parts=True)  # runs the project's code (D21.4)
    target = project.target(args.target)
    if target.type == "duckdb" and not has_build(target):  # Snowflake tests what the warehouse holds (D29.7)
        raise ProjectError(TEST_NEEDS_BUILD.format(target=target.name))
    with project_lock(project, "ml test"):
        built = f", the build from {_built_at(project, target)}" if target.build_info.exists() else ""
        _say(f"\n  Testing {project.name} ({target.label}){built}\n")
        context = _context(project, target, "test", copy_build=True)
        try:
            write_sources(project, target)
            ensure_deps(context, _say)
            untaken: list[str] = []
            if target.type == "duckdb" and _snapshot_files(project) and _dbt(context, ["parse"], results=None).code == 0:
                untaken = _untaken_with_tests(project, target, _manifest(project))
            for name in untaken:
                _say(_untaken_note(project, name))
            report = run_tests(context, select, [*exclude, *untaken])
        finally:
            _close(context)
    for line in report.lines():
        _say(line)
    from .jobs import warn

    for warning in report.warned:  # a job's step_finished carries them (D29.8)
        warn(warning)
    if not report.ok:
        raise ProjectError(f"{report.summary()} {NOTHING_CHANGED}")
    if not (report.passed or report.warned):
        _say("\n  No tests here. Add data tests to your models' YAML (docs/dbt-steps.md).\n")
        return
    _say("\n  Ready.\n")


# ---- freshness (D29.3) -----------------------------------------------------------------------


def _period(criterion: object) -> str | None:
    """{"count": 4, "period": "day"} as "4 days"; None when unset."""
    if not isinstance(criterion, dict) or not criterion.get("count") or not criterion.get("period"):
        return None
    count = int(criterion["count"])
    return f"{count} {criterion['period']}{'s' * (count != 1)}"


def _age(seconds: float) -> str:
    hours = seconds / 3600
    if hours < 1:
        minutes = max(int(seconds // 60), 1)
        return f"{minutes} minute{'s' * (minutes != 1)}"
    if hours < 48:
        return f"{int(hours)} hour{'s' * (int(hours) != 1)}"
    days = int(hours // 24)
    return f"{days} day{'s' * (days != 1)}"


@dataclass
class FreshnessResult:
    source: str  # "exchange_rates.rates"
    status: str  # "pass", "warn" or "error"
    newest: str | None  # ISO time of the newest row or load
    age_seconds: float | None
    warn_after: dict | None
    error_after: dict | None
    line: str  # what ml freshness prints
    detail: str = ""  # the line without its mark and name: "loaded 30 hours ago · warn after 24 hours"
    unloaded: bool = False  # an ingested source ml ingest hasn't loaded: no data, or only its offline sample


def _freshness(run: _Run, manifest: dict, project: Project) -> list[FreshnessResult]:
    sources = manifest.get("sources") or {}
    found = []
    for result in run.results.get("results") or []:
        if not isinstance(result, dict):
            continue
        key = str(result.get("unique_id") or "")
        node = sources.get(key) or {}
        name = f"{node.get('source_name', key.split('.')[-2] if key.count('.') >= 3 else key)}.{node.get('name', key.split('.')[-1])}"
        raw = str(result.get("status") or "")
        status = {"pass": "pass", "warn": "warn"}.get(raw, "error")
        criteria = result.get("criteria") or {}
        warn_after, error_after = criteria.get("warn_after"), criteria.get("error_after")
        age = result.get("max_loaded_at_time_ago_in_s")
        newest = result.get("max_loaded_at")
        if status == "error" and raw != "error":  # dbt couldn't check it
            message = str(result.get("error") or result.get("message") or raw).strip().splitlines()
            detail = f"couldn't be checked: {message[0] if message else raw}"
            line = f"  ✗ {name:<20} {detail}"
        else:
            mark = {"pass": "✓", "warn": "!", "error": "✗"}[status]
            loaded_at_field = (node.get("loaded_at_field") or (node.get("config") or {}).get("loaded_at_field"))
            if isinstance(age, (int, float)) and loaded_at_field:
                try:
                    shown = datetime.fromisoformat(str(newest).replace("Z", "+00:00"))
                    day = f"{shown.day} {shown:%b}"
                except ValueError:
                    day = str(newest)[:10]
                days = int(age // 86400)
                what = f"newest row {day} ({'less than a day' if days < 1 else _plural(days, 'day')} old)"
            elif isinstance(age, (int, float)):
                what = f"loaded {_age(age)} ago"
            else:
                what = "no rows"
            limit = _period(error_after) if status == "error" else _period(warn_after) or _period(error_after)
            which = "error after" if status == "error" or not _period(warn_after) else "warn after"
            detail = what + (f" · {which} {limit}" if limit else "")
            line = f"  {mark} {name:<20} {detail}"
        found.append(FreshnessResult(name, status, str(newest) if newest else None,
                                     float(age) if isinstance(age, (int, float)) else None,
                                     warn_after if isinstance(warn_after, dict) and warn_after.get("count") else None,
                                     error_after if isinstance(error_after, dict) and error_after.get("count") else None,
                                     line, detail))
    return found


def check_freshness(project: Project, target: Target, sources: Sequence[str] = (),
                    say: Callable[[str], None] = print) -> list[FreshnessResult]:
    """dbt source freshness for the sources that set it (all, or these), recorded in
    data/freshness.json. DuckDB: an empty scratch database with the raw store attached
    read-only, since freshness reads only sources."""
    context = _context(project, target, "freshness", copy_build=False)
    try:
        held = write_sources(project, target, note=False)
        unloaded = _unloaded(project, held, sources)
        if any(not held[name].has_data for name in unloaded):
            results = []  # dbt can't parse a model that reads a source with no data, so it isn't asked
        else:
            ensure_deps(context, say)
            if project.adopted and target.type == "duckdb":  # sources in their own DuckDB file
                from . import existing

                if _dbt(context, ["parse"], results=None).code == 0:
                    existing.link(project, target, context.warehouse_path, _manifest(project))
            selection = [f"source:{name}" for name in sources]
            skipped = [f"source:{name}" for name in unloaded]  # a sample's dates would say nothing
            run = _dbt(context, ["source", "freshness", *(["--select", *selection] if selection else []),
                                 *(["--exclude", *skipped] if skipped else [])], results="sources.json")
            results = _freshness(run, _manifest(project), project)
            if run.code != 0 and not results and not any(
                    "Nothing to do" in line or "does not match any enabled nodes" in line for line in run.lines):
                raise _failed("dbt couldn't check freshness", run)
    finally:
        _close(context)
    results += [FreshnessResult(name, "error", None, None, None, None, f"  ✗ {name:<20} {NOT_LOADED_LINE}",
                                NOT_LOADED_LINE, unloaded=True) for name in unloaded]
    if results:
        _write_freshness(project, target, results)
    return results


def _unloaded(project: Project, held: dict, sources: Sequence[str]) -> list[str]:
    """Ingested sources ml ingest hasn't loaded, whose freshness can't be told: those with
    no data at all, and those holding only their offline sample that set freshness (or
    were asked for by name)."""
    from . import ingest_settings

    found = []
    for name, data in sorted(held.items()):
        if not data.has_data:
            found.append(name)
        elif data.sample and (name in sources or (not sources and ingest_settings.load(project, name).freshness)):
            found.append(name)
    return found


def _write_freshness(project: Project, target: Target, results: list[FreshnessResult]) -> None:
    document = {"checked_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                "sources": [{"source": r.source, "status": r.status, "newest": r.newest, "age_seconds": r.age_seconds,
                             "warn_after": r.warn_after, "error_after": r.error_after} for r in results]}
    path = target.folder / FRESHNESS_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f".{path.name}.partial")
    partial.write_text(json.dumps(document, indent=2), encoding="utf-8", newline="\n")
    from . import oscompat

    oscompat.replace(partial, path)


def run_freshness(args: Any) -> None:
    """`ml freshness [SOURCE ...] [--target NAME]`."""
    from .lock import project_lock
    from .project import find_project

    project = find_project(fetch_parts=True)  # runs the project's code (D21.4)
    target = project.target(args.target)
    for name in args.sources or ():
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,199}", name):
            raise UsageError(f'"{name}" isn\'t a source name.')
    with project_lock(project, "ml freshness"):
        results = check_freshness(project, target, args.sources or (), _say)
    if not results:
        _say("\n  No source sets freshness, so there is nothing to check. Add freshness: to a source "
             "(docs/dbt-steps.md).\n")
        return
    _say(f"\n  Freshness of {_plural(len(results), 'source')} ({target.label})\n")
    for result in results:
        _say(result.line)
    stale = [r for r in results if r.status == "error" and not r.unloaded]
    unloaded = [r.source for r in results if r.unloaded]
    if unloaded:
        names = unloaded[0] if len(unloaded) == 1 else ", ".join(unloaded[:-1]) + " and " + unloaded[-1]
        sentence = NOT_LOADED.format(names=names, verb="hasn't" if len(unloaded) == 1 else "haven't")
        stale_part = f"{_plural(len(stale), 'source is', 'sources are')} stale, and " if stale else ""
        raise ProjectError(stale_part + sentence)
    if stale:
        raise ProjectError(f"{_plural(len(stale), 'source is', 'sources are')} stale. {NOTHING_CHANGED}")
    warned = [r for r in results if r.status == "warn"]
    from .jobs import warn

    for result in warned:  # a job's step_finished carries them (D29.8)
        warn(f"{result.source}: {result.detail}")
    _say("\n  " + (f"{_plural(len(warned), 'source is', 'sources are')} getting stale; none is past its error limit.\n"
                   if warned else "Every source is fresh.\n"))


# ---- snapshots (D29.4) -------------------------------------------------------------------------


def _relation(node: dict) -> tuple[str, str, str]:
    return str(node.get("database") or ""), str(node.get("schema") or ""), str(node.get("alias") or node.get("name") or "")


def _counts(path: Path, relations: list[tuple[str, str, str]]) -> dict[tuple, tuple[int, int]]:
    """(rows, closed rows) of each snapshot table in a DuckDB raw store; (0, 0) when missing."""
    from .warehouse import DuckDbWarehouse

    found: dict[tuple, tuple[int, int]] = {}
    store = DuckDbWarehouse(path, read_only=True)
    try:
        tables = {(str(s), str(n)) for s, n in store.sql(
            "select table_schema, table_name from information_schema.tables "
            f"where table_catalog = '{store.catalog}'").itertuples(index=False)}
        for relation in relations:
            _, schema, name = relation
            if (schema, name) not in tables:
                found[relation] = (0, 0)
                continue
            quoted = ".".join('"' + part.replace('"', '""') + '"' for part in (store.catalog, schema, name))
            frame = store.sql(f"select count(*), count(dbt_valid_to) from {quoted}")
            found[relation] = (int(frame.iloc[0, 0]), int(frame.iloc[0, 1]))
    finally:
        store.close()
    return found


def take_snapshots(project: Project, target: Target, select: Sequence[str] = (), exclude: Sequence[str] = (),
                   say: Callable[[str], None] = print) -> int:
    """dbt snapshot, into the raw store (DuckDB: a copy swapped in only if every
    snapshot passed) or <SCHEMA>_SNAPSHOTS (Snowflake). Returns how many ran."""
    from . import rawstore

    if project.adopted:
        if _snapshot_files(project):
            raise ProjectError(SNAPSHOTS_THEIRS)
        return 0
    selection = [*(["--select", *select] if select else []), *(["--exclude", *exclude] if exclude else [])]
    if target.type == "dbt_cloud":
        _context(project, target, "snapshot", copy_build=False)  # says why not
    built = has_build(target)
    if target.type == "duckdb" and built:
        _check_copyable(project, target, "ml snapshot")
    with rawstore.transaction(project, target) as copy:
        context = (_context(project, target, "snapshot", copy_build=built, raw_path=copy) if target.type == "duckdb"
                   else _context(project, target, "snapshot", copy_build=False))
        try:
            write_sources(project, target)
            ensure_deps(context, say)
            run = _dbt(context, ["parse"], results=None)
            if run.code != 0:
                raise _failed("dbt couldn't parse the project", run)
            manifest = _manifest(project)
            problems = snapshot_problems(project, target, manifest)
            if problems:
                raise problems[0]
            nodes = _snapshots(manifest)
            if not nodes:
                return 0
            if target.type == "duckdb" and not built:  # snapshots of models need a current build
                chosen = _selected(context, "snapshot", selection) if selection else None
                for node in nodes if chosen is None else [n for n in nodes if str(n.get("unique_id")) in chosen]:
                    model = next((key for key in (node.get("depends_on") or {}).get("nodes") or []
                                  if str(key).startswith(("model.", "seed."))), None)
                    if model is not None:
                        raise ProjectError(SNAPSHOT_NEEDS_BUILD.format(name=node.get("name"),
                                                                       model=model.split(".")[-1]))
            relations = {str(node.get("unique_id")): _relation(node) for node in nodes}
            before = _counts(copy, list(relations.values())) if copy is not None else {}
            run = _dbt(context, ["snapshot", *selection], output="snapshot" if target.type == "duckdb" else None)
            after = _counts(copy, list(relations.values())) if copy is not None and run.code == 0 else {}
        finally:
            _close(context)
        ran, failed = 0, []
        for result in run.results.get("results") or []:
            if not isinstance(result, dict) or not str(result.get("unique_id", "")).startswith("snapshot."):
                continue
            key = str(result["unique_id"])
            name = key.split(".")[-1]
            seconds = _seconds(result.get("execution_time"))
            if result.get("status") != "success":
                message = str(result.get("message") or result.get("status")).strip().splitlines()
                failed.append(name)
                say(f"  ✗ {name:<18} {message[0] if message else 'failed'}")
                continue
            ran += 1
            relation = relations.get(key)
            if relation in before and relation in after:
                rows0, closed0 = before[relation]
                rows1, closed1 = after[relation]
                detail = f"{_plural(rows1 - rows0, 'new version')}, {closed1 - closed0:,} closed"
            else:
                rows = (result.get("adapter_response") or {}).get("rows_affected")
                detail = f"{_plural(int(rows), 'row')} changed" if isinstance(rows, int) else "taken"
            say(f"  ✓ {name:<18} {detail} · {seconds}")
        if failed or (run.code != 0 and not ran):
            if not failed:
                raise _failed("dbt couldn't take the snapshots", run)
            raise ProjectError(f"{_plural(len(failed), 'snapshot')} failed. {NOTHING_CHANGED}")
    return ran


def _selected(context, kind: str, selection: list[str]) -> set[str] | None:
    """The unique_ids of the resources of a kind that dbt selects, or None when dbt
    couldn't say (then every one counts)."""
    run = _dbt(context, ["ls", "--resource-type", kind, "--output", "json", "--output-keys", "unique_id", *selection],
               results=None)
    if run.code != 0:
        return None
    found = set()
    for line in run.lines:
        try:
            entry = json.loads(line.strip()) if line.strip().startswith("{") else None
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("unique_id"):
            found.add(str(entry["unique_id"]))
    return found


def run_snapshot(args: Any) -> None:
    """`ml snapshot [--select SELECTOR ...] [--exclude SELECTOR ...] [--target NAME]`."""
    from .build import check_selectors
    from .lock import project_lock
    from .project import find_project

    select, exclude = check_selectors("--select", args.select or ()), check_selectors("--exclude", args.exclude or ())
    project = find_project(fetch_parts=True)  # runs the project's code (D21.4)
    target = project.target(args.target)
    with project_lock(project, "ml snapshot"):
        where = "data/raw.duckdb" if target.type == "duckdb" else target.label
        _say(f"\n  Taking snapshots into {where} ({target.label})\n")
        ran = take_snapshots(project, target, select, exclude, _say)
    if not ran:
        _say("  No snapshots here. Add one under pipeline/snapshots/ (docs/dbt-steps.md).\n")
        return
    _say("\n  Ready. Builds read the new versions.\n")


# ---- ml dbt (D29.5) ----------------------------------------------------------------------------

# What each dbt command takes on the command line (steps take less: jobs.DBT_COMMANDS).
DBT_CLI = {"compile": ("select", "exclude"), "ls": ("select", "exclude", "resource-type", "output"),
           "docs generate": (), "parse": (), "debug": (), "run-operation": ("args",)}
LS_OUTPUTS = ("name", "path", "json", "selector")
RESOURCE_TYPE = re.compile(r"^[a-z_]{1,40}\Z")


def dbt_command(command: str, arguments: Sequence[str]) -> tuple[str, list[str]]:
    """(the dbt command, its arguments as dbt gets them), or UsageError with D29.5's fix."""
    from . import jobs

    rest = list(arguments)
    if command == "docs":
        if rest[:1] != ["generate"]:
            raise UsageError("ml dbt docs runs only as ml dbt docs generate.")
        command, rest = "docs generate", rest[1:]
    if command == "list":
        command = "ls"
    if command in jobs.DBT_REFUSED:
        if command == "source" and rest[:1] != ["freshness"]:
            raise UsageError(f"ml dbt source isn't a dbt command ml runs. It runs {jobs.STEP_TAKES['dbt']}.")
        raise UsageError(jobs.DBT_REFUSED[command])
    if command in jobs.DBT_UNAVAILABLE:
        raise UsageError(f"ml dbt {command} isn't available through ml.")
    if command not in DBT_CLI:
        raise UsageError(f'"{command}" isn\'t a dbt command ml runs. It runs {jobs.STEP_TAKES["dbt"]}.')
    allowed = DBT_CLI[command]
    out: list[str] = []
    positional: list[str] = []
    index = 0
    while index < len(rest):
        token = rest[index]
        if not token.startswith("--"):
            positional.append(token)
            index += 1
            continue
        name, equals, value = token.partition("=")
        flag = name[2:]
        if flag not in allowed:
            takes = " and ".join(f"--{option}" for option in allowed) if allowed else "no flags"
            raise UsageError(f"ml dbt {command} takes {takes}; {name} isn't one of them.")
        values = [value] if equals else []
        index += 1
        while not equals and index < len(rest) and not rest[index].startswith("--"):
            values.append(rest[index])
            index += 1
            if flag in ("args", "output"):
                break
        if not values:
            raise UsageError(f"{name} needs a value.")
        if flag in ("select", "exclude"):
            for selector in values:
                if not jobs.SELECTOR.match(selector):
                    raise UsageError(f'"{selector}" isn\'t a dbt selector. {jobs.SELECTOR_RULE}')
        elif flag == "resource-type" and not all(RESOURCE_TYPE.match(v) for v in values):
            raise UsageError("--resource-type takes dbt's resource types, like model or snapshot.")
        elif flag == "output" and values[0] not in LS_OUTPUTS:
            raise UsageError(f"--output is {', '.join(LS_OUTPUTS)}.")
        elif flag == "args":
            try:
                jobs._dbt_args_json(values[0])  # the steps' rule: a JSON object of at most 4 KB
            except ValueError as error:
                raise UsageError(str(error)) from None
        out += [name, *values]
    if command == "run-operation":
        if len(positional) != 1 or not jobs.MACRO_NAME.match(positional[0]):
            raise UsageError("ml dbt run-operation takes one macro, like ml dbt run-operation grant_reporting "
                             "--args '{\"role\": \"BI\"}'.")
        return command, [positional[0], *out]
    if positional:
        raise UsageError(f"ml dbt {command} takes no names; use --select to choose models.")
    return command, out


def run_dbt_command(args: Any) -> None:
    """`ml dbt COMMAND [ARGS ...] [--target NAME]` (D29.5)."""
    from .lock import project_lock
    from .project import find_project

    command, arguments = dbt_command(args.dbt_command, args.dbt_args or [])
    project = find_project(fetch_parts=True)  # runs the project's code (D21.4)
    target = project.target(args.target)
    if command == "run-operation" and target.type == "duckdb":
        raise ProjectError(RUN_OPERATION_DUCKDB)
    needs_build = command in ("compile", "docs generate") and target.type == "duckdb"
    if needs_build and not has_build(target):
        raise ProjectError(DBT_NEEDS_BUILD.format(target=target.name, command=command))
    copy = needs_build or (command == "debug" and target.type == "duckdb" and has_build(target))
    with project_lock(project, f"ml dbt {command}"):
        context = _context(project, target, "dbt", copy_build=copy)
        try:
            # Every other command parses the project. ls and parse need no connection (D29.5):
            # on Snowflake, listing the raw schemas would sign in, so they read the file as it is.
            if command != "debug" and (target.type == "duckdb" or command not in ("ls", "parse")):
                write_sources(project, target)
            ensure_deps(context, _say)
            run = _dbt(context, [*command.split(), *arguments], results=None, echo=True)
        finally:
            _close(context)
    if run.code != 0:
        raise ProjectError(f"dbt {command} failed. Its output is above.")


# ---- ml check ---------------------------------------------------------------------------------


def check(project: Project) -> list[FileError]:
    """Problems for ml check: snapshots stored where the next build would replace them,
    from the last build's dbt manifest."""
    try:
        target = project.target()
    except ProjectError:
        return []
    path = target.dbt_manifest
    try:
        manifest = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError):
        return []
    return snapshot_problems(project, target, manifest if isinstance(manifest, dict) else {})
