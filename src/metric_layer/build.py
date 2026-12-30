"""`ml build` in three steps:

1. pipeline: every dbt model that doesn't read a prediction.
2. predictions: each prediction in predictions/predictions.yml (and each @model function)
   writes its table, then dbt builds the models that read those tables, which is
   what makes each prediction a metric.
3. check: every metric runs at its base grain, every dashboard names real metrics,
   and every default a metric or a dashboard names is in the data.

Everything is built into a new DuckDB file in data/building/ and moved into place
only when every step has passed, then the built metrics and build.json after it.
DuckDB allows one writer at a time, so this lets `ml dev` keep serving the
previous build meanwhile, and a failed build changes nothing.

`--select` and `--exclude` build part of the pipeline: from a copy of the current
build, dbt builds only the selected models, then the predictions and the checks
run in full, because predictions read metrics, which may span models.

Two more things every build does:

- It holds the project lock, so `ml ingest` and another build can't run at the
  same time.
- It deletes dbt's partial_parse.msgpack before its first dbt command. With
  metrics defined under models, dbt's partial parsing can count a metric twice
  after an edit ("dbt found two metrics with the name cpa"); the first command
  then parses in full and the second reuses that fresh parse.

The hooks, in this order (contract Part 11, F-5; each module is its track's, and a
stub keeps today's behaviour until the track fills it):

 1  lock; copy for partial builds
 2  prepare: plans.write_dbt_files, dbtsteps.prepare_pipeline, calendar.dbt_vars into --vars
 3  dbt steps, each with --exclude-resource-type snapshot; plan models build with the
    prediction models (they read the predictions source)
 4  predictions, then plans.run (its text joins the predictions line)
 5  lineage.write and catalog.write
 6  the check step, on BuildContext.serving_connection(), with curation.check
 7  with --test: dbtsteps.test_build
 8  react.compile_all
 9  exports.run_for_build
10  keep dbt's manifest.json as dbt_manifest.json, swapped with the build
11  the swap: the metrics pass through ctx.final_manifest(), then ctx.finish()

A hook that returns a line in steps 7 to 9 is a numbered step of its own
(`4/5  tests`, `5/5  exports`); the count grows only when a step applies.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Mapping, Sequence

from . import buildinfo, ingest, lineage
from .dashboards import check_dashboard, parse_dashboard
from .dbt import run_dbt
from .files import FileError, ProjectError, UsageError
from .lock import project_lock
from .models import discover, run_models
from .predictions import SOURCE, load_predictions, run_predictions, write_dbt_files
from .project import Project
from .warehouse import BuildContext, begin_build

if TYPE_CHECKING:
    from .targets import Target

# The dbt selector for every model downstream of a prediction or an @model output:
# both are tables in the source predictions (and so are plans, D26).
AFTER_PREDICTIONS = [f"source:{SOURCE}+"]
# Builds never take snapshots: they live outside builds (D29.4).
NO_SNAPSHOTS = ["--exclude-resource-type", "snapshot"]
# Nor run the tests on snapshots, which --exclude-resource-type keeps: excluded by this
# selector, they go with their snapshot (dbt's indirect selection). ml test runs them.
SNAPSHOTS = "resource_type:snapshot"
# No leading "-": dbt would read it as a flag (--exclude=--empty built an empty warehouse).
SELECTOR = re.compile(r"^[A-Za-z0-9_.:+*@/,][A-Za-z0-9_.:+*@/,-]*\Z")
MAX_SELECTORS = 20
NOTHING_CHANGED = "Nothing was changed."


def dbt_cloud_refusal(target: Target) -> str:
    """ml build on a dbt Cloud target (Part 12, NEW-1.2)."""
    return (f"{target.name} reads metrics from dbt Cloud, which builds your project. "
            "Run ml dbt-cloud sync to fetch its metrics.")


def check_selectors(flag: str, selectors: Sequence[str]) -> list[str]:
    """dbt node selectors from the command line or jobs.yml. They reach dbt as
    separate arguments, never through a shell."""
    selectors = list(selectors or [])
    if len(selectors) > MAX_SELECTORS:
        raise UsageError(f"{flag} takes at most {MAX_SELECTORS} selectors.")
    for selector in selectors:
        if not isinstance(selector, str) or not SELECTOR.match(selector):
            raise UsageError(
                f'"{selector}" isn\'t a dbt selector. Selectors use letters, digits and _ . : + * @ / , - (not first)'
            )
    return selectors


def _counts(counts) -> str:
    parts = [(counts.get("model", 0), "model"), (counts.get("seed", 0), "sample table"), (counts.get("test", 0), "test")]
    return ", ".join(f"{n} {word}{'' if n == 1 else 's'}" for n, word in parts if n)


def build(
    project: Project,
    say: Callable[[str], None] = print,
    *,
    target: Target | None = None,
    select: Sequence[str] = (),
    exclude: Sequence[str] = (),
    env: Mapping[str, str] | None = None,
    test: bool = False,
) -> dict:
    """Builds the project for a target and returns what build.json records."""
    env = os.environ if env is None else env
    select, exclude = check_selectors("--select", select), check_selectors("--exclude", exclude)
    target = target or project.target(env=env)
    if target.type == "dbt_cloud":
        raise ProjectError(dbt_cloud_refusal(target))
    if test:
        from . import dbtsteps

        refusal = dbtsteps.test_refusal(project, target)  # before the build, not after it
        if refusal:
            raise ProjectError(refusal)
    started = time.monotonic()
    swapping = False
    context = None
    try:
        with project_lock(project, "ml build"):  # hook 1
            try:
                context = begin_build(
                    project, target, today=project.today(env), timezone=project.zone(env), partial=bool(select or exclude)
                )
                info = _steps(project, target, context, select, exclude, say, env, started, test)
                swapping = True  # from here on, a failure may have changed something
                context.finish()  # hook 11
                return info
            except OSError as error:  # a full disk: what this build wrote goes, so it frees the space
                if swapping:
                    raise
                _discard(context, target)
                where = f": {error.filename}" if getattr(error, "filename", None) else ""
                raise ProjectError(f"The build couldn't write its files ({error.strerror or error}{where}).") from None
            finally:
                if not swapping and context is not None:
                    _close(context)
    except ProjectError as error:
        changed = _changes(context)
        if swapping:
            error.after_swap = True  # the swap says itself what was put back
            if changed:  # files went back; tables a Snowflake build rebuilt in place didn't
                error.args = (f"{error}\n{changed}",)
        elif changed:  # a Snowflake build that already wrote in place says so instead (2.9, rule 10)
            error.changed = True
            error.args = (f"{error}\n{changed}",)
        elif NOTHING_CHANGED not in str(error):
            error.args = (f"{error}\n{NOTHING_CHANGED}",)
        raise
    except KeyboardInterrupt as stop:
        if _changes(context):
            stop.ending = _changes(context)  # run() prints it instead of "Nothing was changed."
        raise


def _changes(context: BuildContext | None) -> str | None:
    """What a failed build already changed, in a sentence, or None (2.9): only a
    build that writes in place (Snowflake) can have changed something before its swap."""
    changes = getattr(context, "changes", None)
    return changes() if callable(changes) else None


def _close(context: BuildContext) -> None:
    close = getattr(context, "close", None)
    if close is not None:
        close()


def _discard(context: BuildContext | None, target: Target) -> None:
    """Deletes what a failed build wrote (its copy of the warehouse, its staged files)."""
    if context is not None:
        _close(context)
    paths = [target.building_warehouse] if target.building_warehouse is not None else []
    if context is not None:
        paths += [context.manifest, context.build_info, context.lineage, context.dbt_manifest, context.catalog]
        shutil.rmtree(context.react, ignore_errors=True)
    for path in paths:
        for leftover in (path, path.with_name(path.name + ".wal")):
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass


class _Steps:
    """The numbered lines: 3, plus each later step that applies. `running` is the
    step a failure belongs to, numbered, for its ✗ line (2.4.9)."""

    def __init__(self, say: Callable[[str], None]):
        self.say = say
        self.total = 3
        self.lines: list[dict] = []
        self.running: tuple[int, str] | None = (1, "pipeline")

    def start(self, number: int | None, name: str = "") -> None:
        """The step that runs now (a later one: number None, the next line's)."""
        self.running = (number or len(self.lines) + 1, name)

    def done(self, name: str, detail: str) -> None:
        self.lines.append({"name": name, "detail": detail})
        self.say(f"  ✓ {len(self.lines)}/{max(self.total, len(self.lines))}  {name:<12} {detail}")
        self.running = None

    def failed(self) -> None:
        if self.running is not None:
            number, name = self.running
            self.say(f"  ✗ {number}/{max(self.total, number)}  {name}")


def _steps(project, target, context: BuildContext, select, exclude, say, env, started, test=False) -> dict:
    steps = _Steps(say)
    try:
        return _run_steps(project, target, context, select, exclude, env, started, test, steps)
    except BaseException:
        steps.failed()
        raise


def _run_steps(project, target, context: BuildContext, select, exclude, env, started, test, steps: _Steps) -> dict:
    from . import calendar, catalog, curation, dbtsteps, existing, exports, parts, plans, react
    from .engine import Engine
    from .warehouse import DatabaseError

    say = steps.say

    # 2. prepare
    ingest.prepare_for_build(project, target, say)
    steps.start(2, "predictions")  # the predictions' files are read first
    predictions = load_predictions(project)
    models = discover(project)
    tables = [p.name for p in predictions] + [m.output for m in models]
    twice = sorted({name for name in tables if tables.count(name) > 1})
    if twice:
        raise ProjectError(
            f"Two predictions or @model functions both make the table {SOURCE}.{twice[0]}. "
            "Rename one of them."
        )
    write_dbt_files(project, predictions, [m.output for m in models], target)
    plans.write_dbt_files(project)
    steps.start(1, "pipeline")
    dbtsteps.prepare_pipeline(project, target, context, say)
    context.vars = {**context.vars, **calendar.dbt_vars(project)}

    # 3. dbt: the pipeline
    if not getattr(context, "parsed", False):  # an adopted project was read a moment ago, by prepare_pipeline
        (project.dbt_target / "partial_parse.msgpack").unlink(missing_ok=True)
    selection = ["--select", *select] if select else []
    seeds = [existing.SEED.format(name) for name in getattr(context, "seeds", ())]  # loaded already: an adopted project's sources
    counts = run_dbt(context, ["build", *selection, "--exclude", *AFTER_PREDICTIONS, *exclude, *seeds, SNAPSHOTS, *NO_SNAPSHOTS])
    counts.update(getattr(context, "seeded", {}))
    if seeds:  # their tests, which leaving them out of the build left out too
        counts.update(run_dbt(context, ["test", "--select", *seeds]))
    if project.adopted:
        existing.keep_readable(project, target, context, say)
    dbt_manifest = _read_json(project.dbt_target / "manifest.json")
    ingest.check_pipeline(project, target, dbt_manifest)
    # The later steps that apply, counted now so every line shows the same total;
    # a counted step always prints its line (none, when it had nothing to do).
    counted = {"tests": bool(test), "react": bool(react.dashboards(project)),
               "exports": bool(exports.specs(_read_json(project.dbt_manifest)))}
    steps.total += sum(counted.values())
    if select or exclude:
        flags = " ".join([*(["--select", *select] if select else []), *(["--exclude", *exclude] if exclude else [])])
        steps.done("pipeline", f"{counts.get('model', 0)} of {_model_total(dbt_manifest)} models ({flags})")
    else:
        steps.done("pipeline", _counts(counts))

    # 4. predictions, then plans, then the models that read them
    steps.start(2, "predictions")
    written, results = [], []
    warehouse = context.warehouse()
    engine = _Lazy(lambda: Engine(project.dbt_manifest, warehouse))  # parsed only if predictions or plans use it
    for prediction in predictions:
        try:
            done = run_predictions(project, [prediction], engine, context)
        except DatabaseError as error:  # its metric fails when it runs: a typo in expr, a bad cast
            raise ProjectError(f"{_metric_file(project, dbt_manifest, prediction.metric)}: {prediction.metric} "
                               f"fails when it runs, so {prediction.name} can't be predicted. "
                               f"{_first_line(error)}") from None
        for result in done:
            error = f", held-out error {result.error:.1%}" if result.error is not None else ""
            written.append(f"{result.prediction.name} ({result.rows:,} rows{error})")
            results.append(result)
    if models:
        written += [f"{m.output} ({rows:,} rows)" for m, rows in run_models(project, models, context)]
    planned = plans.run(project, engine, context)
    _close(context)  # dbt needs the file to itself
    # The models that read predictions belong to this step: one per prediction is
    # generated (it makes the prediction a metric), and any others are the project's own.
    counts = run_dbt(context, ["build", "--select", *AFTER_PREDICTIONS, "--exclude", SNAPSHOTS, *NO_SNAPSHOTS])
    if project.adopted:
        existing.keep_readable(project, target, context, say)
    own = counts.get("model", 0) - len(predictions)
    if own > 0:
        written.append(f"{own} pipeline model{'' if own == 1 else 's'} built on them")
    detail = ", ".join(written) or "none in predictions/"
    steps.done("predictions", f"{detail} · {planned}" if planned else detail)

    # 5. lineage and the catalog, then 6. the check, on a locked connection over the new build
    steps.start(3, "check")
    engine = Engine(project.dbt_manifest, context.serving_connection())
    if project.adopted:
        engine = _settled(project, engine, dbt_manifest, context, say)
    lineage.write(project, target, dbt_manifest)
    catalog.write(project, target, dbt_manifest, engine)
    metrics, data, dashboards = _check(project, context, engine, dbt_manifest)
    curation.check(project, engine)
    checked = _checked_files(project)  # in the check step, so a bad file name fails it with its ✗ line
    plural = "" if len(dashboards) == 1 else "s"
    steps.done("check", f"{len(metrics)} metric{'' if len(metrics) == 1 else 's'} run, {len(dashboards)} dashboard{plural} valid")
    for note in calendar.spine_notes(engine):  # D11.4: hours without an hourly time spine
        say(f"    ! {note}")

    # 10 and 11's files, kept now: what was checked is what is served, even though
    # dbt parses the project again for its tests (hook 7). The metrics go through
    # final_manifest (atomic Snowflake builds point them at the schemas the swap
    # renames); dbt's own manifest is kept with the build (D27.6).
    manifest = _read_json(project.dbt_manifest)
    final = context.final_manifest(manifest)
    if final is manifest:  # unchanged: the same bytes dbt wrote
        shutil.copy2(project.dbt_manifest, context.manifest)
    else:
        context.manifest.write_text(json.dumps(final), encoding="utf-8", newline="\n")
    dbt_graph = project.dbt_target / "manifest.json"
    if dbt_graph.is_file():
        shutil.copy2(dbt_graph, context.dbt_manifest)
    _close(context)  # dbt (hook 7) needs the file to itself; the exports open the writer (hook 9)

    # 7 to 9: the steps only some builds have
    if test:
        steps.start(None, "tests")
        line = dbtsteps.test_build(project, target, context, say)
        steps.done("tests", line or "none")
    steps.start(None, "react")
    line = react.compile_all(project, context)
    if line or counted["react"]:
        steps.done("react", line or "none")
    steps.start(None, "exports")
    exporting = _Lazy(lambda: Engine(project.dbt_manifest, context.warehouse()))  # queries and writes on one connection
    line = exports.run_for_build(project, target, context, exporting, say)
    if line or counted["exports"]:
        steps.done("exports", line or "none")
    steps.running = None
    _close(context)

    info = buildinfo.collect(
        project,
        target,
        today=context.today,
        timezone=context.timezone,
        metrics=metrics,
        dashboards=[_dashboard_entry(project, d, digest) for d, digest in dashboards],
        predictions=[r.info() for r in results],
        data=data,
        ingestion=ingest.build_info(project, target),
        steps=steps.lines,
        seconds=time.monotonic() - started,
        env=env,
        checked=checked,
        parts=parts.info(project),
        exports=list(context.exports),
    )
    # 11. build.json waits in the build's folder with the rest; finish() moves them
    # in after the warehouse.
    buildinfo.write(context.build_info, info)
    return info


def _settled(project: Project, engine, dbt_manifest: dict, context: BuildContext, say: Callable[[str], None]):
    """The engine over the metrics of a dbt project people already had, once the ones that
    don't work are left out and the rest have number formats (existing.settle_metrics)."""
    from . import existing
    from .engine import Engine

    built = _read_json(project.dbt_manifest)
    engine.ranges, engine.left_out = {}, {}
    if not existing.settle_metrics(project, engine, built, dbt_manifest, say):
        return engine
    project.dbt_manifest.write_text(json.dumps(built), encoding="utf-8", newline="\n")
    if dbt_manifest:
        (project.dbt_target / "manifest.json").write_text(json.dumps(dbt_manifest), encoding="utf-8", newline="\n")
    settled = Engine(project.dbt_manifest, context.serving_connection())
    settled.ranges, settled.left_out = engine.ranges, engine.left_out
    return settled


class _Lazy:
    """An engine made on first use, so a build that doesn't need one never parses
    the metrics for it."""

    def __init__(self, make: Callable[[], object]):
        self._make, self._made = make, None

    def __getattr__(self, name: str):
        if self._made is None:
            self._made = self._make()
        return getattr(self._made, name)


def _check(project: Project, context: BuildContext, engine=None, dbt_manifest: dict | None = None):
    """Step 3: every metric runs at its base grain (which also finds the data's
    first and last day), every default is in the data, every dashboard is valid.
    It runs on the build's serving connection, locked like serving (D27.9)."""
    from .engine import Engine
    from .warehouse import DatabaseError
    from .workspace import FileStore, Workspace, read_dashboard_file

    from . import calendar

    warehouse = context.serving_connection()
    engine = engine or Engine(project.dbt_manifest, warehouse)
    engine.calendar = project.calendar  # Part 11, D11.6 rule 5 in dashboard files
    for problem in calendar.spine_problems(project, json.loads(project.dbt_manifest.read_text(encoding="utf-8"))):
        raise problem  # D11.4: a fiscal calendar needs the spine's fiscal columns
    workspace = Workspace(project.dbt_manifest, warehouse, FileStore(project.dashboards), project.name,
                          timezone=context.timezone, locked=True, calendar=project.calendar)
    metrics, first, last = [], None, None
    for name, info in engine.metrics.items():
        try:
            ran = getattr(engine, "ranges", {})  # an adopted project's metrics have just been run
            found = ran[name] if name in ran else engine.time_range(name)
        except DatabaseError as error:  # a metric dbt never runs: a typo in expr, a bad cast
            raise ProjectError(f"{_metric_file(project, dbt_manifest, name)}: {name} fails when it runs. "
                               f"{_first_line(error)}") from None
        # The data's range: running totals and offsets have values past the data's last day.
        if found and not info.predicted and not info.needs_time:
            first = found[0] if first is None else min(first, found[0])
            last = found[1] if last is None else max(last, found[1])
        if info.one_of:
            dimension, default = info.one_of["dimension"], info.one_of["default"]
            if dimension not in engine.dimensions(name):
                raise ProjectError(f"{name}: one_of names {dimension}, which isn't a dimension of {name}.")
            try:
                known = workspace.known(dimension, [default])
            except DatabaseError as error:
                raise ProjectError(f"{_metric_file(project, dbt_manifest, name)}: the values of {dimension} "
                                   f"can't be read. {_first_line(error)}") from None
            if default not in known:
                raise ProjectError(f"{name}: the one_of default {default} isn't a value of {dimension}.")
        metrics.append({"name": name, "label": info.label, "format": info.format, "predicted": info.predicted})
    dashboards = []
    for path in FileStore(project.dashboards).paths(strict=True):  # the files ml dev and bundles see
        file = _shown(project, path)
        raw = read_dashboard_file(path, file)  # read once: what is checked is what build.json's hash names
        dashboard = parse_dashboard(raw.decode("utf-8"), path.stem, file)
        try:
            check_dashboard(dashboard, engine, workspace=workspace)
        except FileError as error:
            gone = next((name for name in getattr(engine, "left_out", ()) if f"No metric named {name}." in error.message), None)
            if gone is None:
                raise
            raise FileError(error.file, error.line, f"{gone} is one of the metrics ml left out, because it doesn't work. "
                                                    "Take it off this dashboard, or fix it in your dbt project.") from None
        dashboards.append((dashboard, hashlib.sha256(raw).hexdigest()))
    data = {"first": first.isoformat(), "last": last.isoformat()} if first else None
    return metrics, data, dashboards


def _dashboard_entry(project: Project, dashboard, digest: str) -> dict:
    """build.json's dashboards[] entry. From a part, it says so and names the file
    inside that repository (D21.5)."""
    entry = {"name": dashboard.name, "title": dashboard.title, "file": dashboard.file, "sha256": digest, "kind": "blocks"}
    if "dashboards" in project.parts:
        from . import parts
        from .workspace import FileStore

        path = FileStore(project.dashboards).path(dashboard.name) or project.dashboards / f"{dashboard.name}.yml"
        entry.update(part="dashboards", file=parts.repo_file(project, "dashboards", path))
    return entry


def _checked_files(project: Project) -> dict[str, str]:
    """formats.yml, catalog.yml and queries/*.sql as this build saw them: ml bundle
    packs them only while they are the same (their sha256), as it does dashboards."""
    from .bundle import _query_files

    found = {}
    files = [path for path in (project.formats_file, project.catalog_file) if path.is_file()]
    for path in files + _query_files(project):
        found[buildinfo.relative(project, path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def _metric_file(project: Project, dbt_manifest: dict | None, name: str) -> str:
    """The YAML file a metric is defined in, from dbt's manifest."""
    for node in ((dbt_manifest or {}).get("metrics") or {}).values():
        if isinstance(node, dict) and node.get("name") == name and node.get("original_file_path"):
            return _shown(project, project.pipeline / str(node["original_file_path"]))
    return _shown(project, project.pipeline)


def _shown(project: Project, path: Path) -> str:
    """A path for a message: a file in a part from another repository by that
    repository (D21.5), any other relative to the project."""
    if project.parts:
        from . import parts

        return parts.display(path, project)
    return buildinfo.relative(project, path)


def _first_line(error: BaseException) -> str:
    lines = [line.strip() for line in str(error).splitlines() if line.strip()]
    return (lines[0] if lines else type(error).__name__)[:300]


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _model_total(dbt_manifest: dict) -> int:
    """Models the pipeline step builds in a full build: all but those downstream of
    a prediction."""
    children = dbt_manifest.get("child_map", {})
    queue = [key for key in dbt_manifest.get("sources", {}) if key.split(".")[2:3] == [SOURCE]]
    after: set[str] = set()
    while queue:
        for child in children.get(queue.pop(), []):
            if child not in after:
                after.add(child)
                queue.append(child)
    nodes = dbt_manifest.get("nodes", {})
    return sum(1 for key, node in nodes.items() if node.get("resource_type") == "model" and key not in after)


def run(args) -> None:
    """`ml build [--bundle DIR] [--target NAME] [--select SELECTOR ...] [--exclude SELECTOR ...] [--test]`"""
    from .bundle import check_folder
    from .project import find_project

    check_selectors("--select", args.select or ())  # a bad command line says so before anything else
    check_selectors("--exclude", args.exclude or ())
    project = find_project(fetch_parts=True)
    target = project.target(args.target)
    if target.type == "dbt_cloud":
        raise ProjectError(dbt_cloud_refusal(target))
    if args.bundle:
        check_folder(project, Path(args.bundle))  # before the build, not after it
    where = "" if target.name == "local" else f" ({target.label})"
    print(f"\n  Building {project.name}{where}\n")
    if target.type == "snowflake":  # where it builds, as whom, and where each setting came from (2.1)
        from .targets import describe

        print(f"  {describe(target)}\n")
    built = False
    try:
        with project_lock(project, "ml build"):  # held through the bundle, so it packs this build
            build(project, target=target, select=args.select or (), exclude=args.exclude or (),
                  test=bool(getattr(args, "test", False)))
            built = True
            if args.bundle:
                _bundle(project, args, target)
    except KeyboardInterrupt as stop:
        said = ("The new build is in place; the bundle wasn't written." if built
                else getattr(stop, "ending", None) or NOTHING_CHANGED)
        print(f"\n  Stopped. {said}\n", file=sys.stderr)
        raise
    except ProjectError as error:  # the lock was busy, or the build failed before its swap: nothing changed
        if (not built and not getattr(error, "after_swap", False) and not getattr(error, "changed", False)
                and NOTHING_CHANGED not in str(error)):
            error.args = (f"{error}\n{NOTHING_CHANGED}",)
        raise
    print("\n  Ready. Run ml dev to see it.\n")


def _bundle(project: Project, args, target) -> None:
    from .bundle import write_bundle

    notes: list[str] = []
    info = write_bundle(project, Path(args.bundle), target, notes)
    metrics, dashboards = len(info["metrics"]), len(info["dashboards"])
    print(f"\n  Bundle in {args.bundle}: {metrics} metric{'s' * (metrics != 1)}, "
          f"{dashboards} dashboard{'s' * (dashboards != 1)}.")
    for note in notes:
        print(f"  ! {note}")
