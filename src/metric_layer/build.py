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
from .files import ProjectError, UsageError
from .lock import project_lock
from .models import discover, run_models
from .predictions import SOURCE, load_predictions, run_predictions, write_dbt_files
from .project import Project
from .warehouse import BuildContext, begin_build

if TYPE_CHECKING:
    from .targets import Target

# The dbt selector for every model downstream of a prediction or an @model output:
# both are tables in the source predictions.
AFTER_PREDICTIONS = [f"source:{SOURCE}+"]
# No leading "-": dbt would read it as a flag (--exclude=--empty built an empty warehouse).
SELECTOR = re.compile(r"^[A-Za-z0-9_.:+*@/,][A-Za-z0-9_.:+*@/,-]*\Z")
MAX_SELECTORS = 20
NOTHING_CHANGED = "Nothing was changed."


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
) -> dict:
    """Builds the project for a target and returns what build.json records."""
    env = os.environ if env is None else env
    select, exclude = check_selectors("--select", select), check_selectors("--exclude", exclude)
    target = target or project.target(env=env)
    started = time.monotonic()
    swapping = False
    try:
        with project_lock(project, "ml build"):
            context = None
            try:
                context = begin_build(
                    project, target, today=project.today(env), timezone=project.zone(env), partial=bool(select or exclude)
                )
                info = _steps(project, target, context, select, exclude, say, env, started)
                swapping = True  # from here on, a failure may have changed something
                context.finish()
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
        if swapping:
            error.after_swap = True  # the swap says itself what was put back
        elif NOTHING_CHANGED not in str(error):
            error.args = (f"{error}\n{NOTHING_CHANGED}",)
        raise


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
        paths += [context.manifest, context.build_info, context.lineage]
    for path in paths:
        for leftover in (path, path.with_name(path.name + ".wal")):
            try:
                leftover.unlink(missing_ok=True)
            except OSError:
                pass


def _steps(project, target, context: BuildContext, select, exclude, say, env, started) -> dict:
    running = [1, "pipeline"]  # the step a failure belongs to, for its ✗ line (2.4.9)
    try:
        return _run_steps(project, target, context, select, exclude, say, env, started, running)
    except BaseException:
        if running:
            say(f"  ✗ {running[0]}/3  {running[1]}")
        raise


def _run_steps(project, target, context: BuildContext, select, exclude, say, env, started, running: list) -> dict:
    steps: list[dict] = []

    def step(number: int, name: str, detail: str) -> None:
        steps.append({"name": name, "detail": detail})
        say(f"  ✓ {number}/3  {name:<12} {detail}")
        running[:] = [number + 1, ("predictions", "check")[number - 1]] if number < 3 else []

    ingest.prepare_for_build(project, target, say)
    running[:] = [2, "predictions"]  # the predictions' files are read first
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
    running[:] = [1, "pipeline"]

    # 1. pipeline
    (project.dbt_target / "partial_parse.msgpack").unlink(missing_ok=True)
    selection = ["--select", *select] if select else []
    counts = run_dbt(context, ["build", *selection, "--exclude", *AFTER_PREDICTIONS, *exclude])
    dbt_manifest = _read_json(project.dbt_target / "manifest.json")
    ingest.check_pipeline(project, target, dbt_manifest)
    if select or exclude:
        flags = " ".join([*(["--select", *select] if select else []), *(["--exclude", *exclude] if exclude else [])])
        step(1, "pipeline", f"{counts.get('model', 0)} of {_model_total(dbt_manifest)} models ({flags})")
    else:
        step(1, "pipeline", _counts(counts))

    # 2. predictions
    from .engine import Engine

    written, results = [], []
    if predictions or models:
        warehouse = context.warehouse()
        if predictions:
            from .warehouse import DatabaseError

            engine = Engine(project.dbt_manifest, warehouse)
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
        _close(context)  # dbt needs the file to itself
    # The models that read predictions belong to this step: one per prediction is
    # generated (it makes the prediction a metric), and any others are the project's own.
    counts = run_dbt(context, ["build", "--select", *AFTER_PREDICTIONS])
    own = counts.get("model", 0) - len(predictions)
    if own > 0:
        written.append(f"{own} pipeline model{'' if own == 1 else 's'} built on them")
    step(2, "predictions", ", ".join(written) or "none in predictions/")

    # 3. check
    metrics, data, dashboards = _check(project, context, dbt_manifest)
    checked = _checked_files(project)  # in the check step, so a bad file name fails it with its ✗ line
    plural = "" if len(dashboards) == 1 else "s"
    step(3, "check", f"{len(metrics)} metrics run, {len(dashboards)} dashboard{plural} valid")
    _close(context)

    lineage.write(project, target, dbt_manifest)
    info = buildinfo.collect(
        project,
        target,
        today=context.today,
        timezone=context.timezone,
        metrics=metrics,
        dashboards=[{"name": d.name, "title": d.title, "file": d.file, "sha256": digest} for d, digest in dashboards],
        predictions=[r.info() for r in results],
        data=data,
        ingestion=ingest.build_info(project, target),
        steps=steps,
        seconds=time.monotonic() - started,
        env=env,
        checked=checked,
    )
    buildinfo.write(context.build_info, info)
    shutil.copy2(project.dbt_manifest, context.manifest)
    return info


def _check(project: Project, context: BuildContext, dbt_manifest: dict | None = None):
    """Step 3: every metric runs at its base grain (which also finds the data's
    first and last day), every default is in the data, every dashboard is valid."""
    from .engine import Engine
    from .warehouse import DatabaseError
    from .workspace import FileStore, Workspace, read_dashboard_file

    warehouse = context.warehouse()
    engine = Engine(project.dbt_manifest, warehouse)
    workspace = Workspace(project.dbt_manifest, warehouse, FileStore(project.dashboards), project.name,
                          timezone=context.timezone)
    metrics, first, last = [], None, None
    for name, info in engine.metrics.items():
        try:
            found = engine.time_range(name)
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
        file = buildinfo.relative(project, path)
        raw = read_dashboard_file(path, file)  # read once: what is checked is what build.json's hash names
        dashboard = parse_dashboard(raw.decode("utf-8"), path.stem, file)
        check_dashboard(dashboard, engine, workspace=workspace)
        dashboards.append((dashboard, hashlib.sha256(raw).hexdigest()))
    data = {"first": first.isoformat(), "last": last.isoformat()} if first else None
    return metrics, data, dashboards


def _checked_files(project: Project) -> dict[str, str]:
    """formats.yml and queries/*.sql as this build saw them: ml bundle packs them
    only while they are the same (their sha256), as it does dashboards."""
    from .bundle import _query_files

    found = {}
    for path in ([project.formats_file] if project.formats_file.is_file() else []) + _query_files(project):
        found[buildinfo.relative(project, path)] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def _metric_file(project: Project, dbt_manifest: dict | None, name: str) -> str:
    """The YAML file a metric is defined in, from dbt's manifest."""
    for node in ((dbt_manifest or {}).get("metrics") or {}).values():
        if isinstance(node, dict) and node.get("name") == name and node.get("original_file_path"):
            return buildinfo.relative(project, project.pipeline / str(node["original_file_path"]))
    return buildinfo.relative(project, project.pipeline)


def _first_line(error: BaseException) -> str:
    lines = [line.strip() for line in str(error).splitlines() if line.strip()]
    return (lines[0] if lines else type(error).__name__)[:300]


def _read_json(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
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
    """`ml build [--bundle DIR] [--target NAME] [--select SELECTOR ...] [--exclude SELECTOR ...]`"""
    from .bundle import check_folder
    from .project import find_project

    check_selectors("--select", args.select or ())  # a bad command line says so before anything else
    check_selectors("--exclude", args.exclude or ())
    project = find_project()
    target = project.target(args.target)
    if args.bundle:
        check_folder(project, Path(args.bundle))  # before the build, not after it
    where = "" if target.name == "local" else f" ({target.label})"
    print(f"\n  Building {project.name}{where}\n")
    built = False
    try:
        with project_lock(project, "ml build"):  # held through the bundle, so it packs this build
            build(project, target=target, select=args.select or (), exclude=args.exclude or ())
            built = True
            if args.bundle:
                _bundle(project, args, target)
    except KeyboardInterrupt:
        said = "The new build is in place; the bundle wasn't written." if built else NOTHING_CHANGED
        print(f"\n  Stopped. {said}\n", file=sys.stderr)
        raise
    except ProjectError as error:  # the lock was busy, or the build failed before its swap: nothing changed
        if not built and not getattr(error, "after_swap", False) and NOTHING_CHANGED not in str(error):
            error.args = (f"{error}\n{NOTHING_CHANGED}",)
        raise
    print("\n  Ready. Run ml dev to see it.\n")


def _bundle(project: Project, args, target) -> None:
    from .bundle import write_bundle

    info = write_bundle(project, Path(args.bundle), target)
    metrics, dashboards = len(info["metrics"]), len(info["dashboards"])
    print(f"\n  Bundle in {args.bundle}: {metrics} metric{'s' * (metrics != 1)}, "
          f"{dashboards} dashboard{'s' * (dashboards != 1)}.")
