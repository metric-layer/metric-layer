"""The ml command.

Every command and flag is defined here; each command's `run(args)` lives in the
module that owns it (contract 2.0.1), and is imported only when that command runs,
so `ml --version` and `ml jobs` stay quick.

Exit codes: 0 done; 1 a problem in the project or a failed step; 2 a bad command
line (and `ml run`'s "this commit can't run this job", through UsageError); 130
stopped with Ctrl+C. Problems the user can fix (ProjectError) print as plain
messages on stderr. Anything else is a bug in ml and keeps its traceback.
"""

from __future__ import annotations

import argparse
import importlib
import sys

from . import __version__
from .files import ProjectError

# The commands that run the project's own Python, and so may re-run themselves in
# the project's environment (delegate.py; Part 11's rule 20 adds test, freshness,
# snapshot, dbt and export).
DELEGATED = ("build", "ingest", "run", "test", "freshness", "snapshot", "dbt", "export")


def _days(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"--last takes a number of days, not {text!r}") from None
    if not 1 <= value <= 999:
        raise argparse.ArgumentTypeError("--last must be 1 to 999")
    return value


def _rows(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"--limit takes a number of rows, not {text!r}") from None
    if value < 0:
        raise argparse.ArgumentTypeError("--limit can't be negative")
    return value


def _step(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"--from-step takes a step number, not {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError("--from-step starts at 1")
    return value


def _dev(args: argparse.Namespace) -> None:
    """`ml dev`: the Starlette server (devserver/). The job flags are the
    scheduler's (W-2), which refuses them until P5-jobs-11 fills it."""
    from .devserver import run, scheduler

    scheduler.check_args(args)
    run(args)


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="ml", description="A data project: pipeline, metrics, predictions, dashboards.")
    root.add_argument("--version", action="version", version=f"ml {__version__}")
    commands = root.add_subparsers(dest="command", required=True, metavar="command")

    def command(name: str, run: str, help: str) -> argparse.ArgumentParser:  # noqa: A002
        sub = commands.add_parser(name, help=help, description=help)
        sub.set_defaults(run=run)
        return sub

    def target(sub: argparse.ArgumentParser) -> None:
        sub.add_argument("--target", metavar="NAME", help="the target in ml.yml to use (default: ML_TARGET, then ml.yml)")

    def selection(sub: argparse.ArgumentParser, what: str) -> None:
        sub.add_argument("--select", nargs="+", action="extend", metavar="SELECTOR", help=f"only these dbt {what}")
        sub.add_argument("--exclude", nargs="+", action="extend", metavar="SELECTOR", help=f"leave these dbt {what} out")

    demo = command("demo", "scaffold:demo", "try ml with a sample project")
    demo.add_argument("name", nargs="?", metavar="NAME", help="folder to create (default: demo)")
    demo.add_argument("--open", action="store_true", help="also build it and open it in a browser (Ctrl+C stops it)")
    demo.add_argument("--git", action="store_true", help="also make it a git repository, with a first commit")

    init = command("init", "init:run", "start your own project, new or on your dbt project")
    init.add_argument("path", nargs="?", metavar="NAME",
                      help="a folder to create for a new project, or your dbt project's folder (default: here)")
    fresh = init.add_argument_group("for a new project")
    fresh.add_argument("--git", action="store_true", help="also make it a git repository, with a first commit")
    fresh.add_argument("--dbt-cloud", action="store_true", help="read the metrics from dbt Cloud")
    init = init.add_argument_group("for a dbt project you already have")
    init.add_argument("--dashboards", action="store_true", help="also write a first dashboard, dashboards/overview.yml")
    init.add_argument("--duckdb", action="store_true", help="build on DuckDB, a file here, whatever the dbt profile says")
    init.add_argument("--profiles-dir", metavar="DIR", help="the folder of profiles.yml (default: as dbt finds it)")
    init.add_argument("--profile", metavar="NAME", help="the dbt profile to use (default: the one dbt_project.yml names)")
    init.add_argument("--target", dest="dbt_target", metavar="NAME", help="the output of that profile to use, as in dbt")
    init.add_argument("--vars", metavar="YAML", help="dbt vars to keep in ml.yml, like '{start_date: 2024-01-01}'")
    init.add_argument("--yes", action="store_true", help="write a missing time spine or first metrics without asking")

    build = command("build", "build:run", "run the pipeline and the predictions, then check everything")
    build.add_argument("--bundle", metavar="DIR", help="then pack the build into DIR for hosting")
    target(build)
    build.add_argument("--select", nargs="+", action="extend", metavar="SELECTOR",
                       help="build only these dbt models (from a copy of the last build)")
    build.add_argument("--exclude", nargs="+", action="extend", metavar="SELECTOR", help="leave these dbt models out")
    build.add_argument("--test", action="store_true", help="run dbt's tests on the new build; swap it in only if they pass")

    bundle = command("bundle", "bundle:run", "pack the last build into a folder for hosting, without rebuilding")
    bundle.add_argument("dir", metavar="DIR", help="folder to write (with --restore: the bundle to restore)")
    target(bundle)
    bundle.add_argument("--restore", action="store_true", help="make the bundle in DIR this project's current build")

    ingest = command("ingest", "ingest:run", "load raw data from the sources in ingestion/")
    ingest.add_argument("sources", nargs="*", metavar="SOURCE", help="sources to load (default: all)")
    ingest.add_argument("--full-refresh", action="store_true", help="drop each source's data and state first")
    target(ingest)
    ingest.add_argument("--start", metavar="DATE", help="backfill from DATE (one source)")
    ingest.add_argument("--end", metavar="DATE", help="backfill up to DATE (one source)")
    ingest.add_argument("--lookback", metavar="DURATION", help="reload this much recent data, like 7d")
    ingest.add_argument("--dev", action="store_true", help="try a source into a scratch store; changes nothing")
    ingest.add_argument("--keep", action="store_true", help="with --dev: keep the scratch store afterwards")

    sync = command("sync", "parts:run", "fetch the parts that live in other repositories and write ml.lock")
    sync.add_argument("parts", nargs="*", metavar="PART", help="parts to fetch (default: all)")
    sync.add_argument("--check", action="store_true", help="change nothing; fail if ml.lock is out of date")

    test = command("test", "dbtsteps:run_test", "run dbt's tests against the current build")
    target(test)
    selection(test, "tests")

    freshness = command("freshness", "dbtsteps:run_freshness", "check how fresh the sources are")
    freshness.add_argument("sources", nargs="*", metavar="SOURCE", help="sources to check (default: all)")
    target(freshness)

    snapshot = command("snapshot", "dbtsteps:run_snapshot", "take dbt snapshots, kept outside builds")
    target(snapshot)
    selection(snapshot, "snapshots")

    dbt = command("dbt", "dbtsteps:run_dbt_command", "run one of the dbt commands ml allows")
    target(dbt)  # also after the command's own arguments: `ml dbt COMMAND [ARGS ...] [--target NAME]` (D29.5)
    dbt.add_argument("dbt_command", metavar="COMMAND", help="compile, ls, docs, parse, debug or run-operation")
    dbt.add_argument("dbt_args", nargs=argparse.REMAINDER, metavar="ARGS", help="the command's own arguments")

    export = command("export", "exports:run", "run the saved-query exports again on the current build")
    export.add_argument("names", nargs="*", metavar="NAME", help="exports to run (default: all)")
    target(export)

    run = command("run", "jobs:run", "run a job from jobs.yml")
    run.add_argument("job", nargs="?", metavar="JOB", help="the job's name in jobs.yml")
    target(run)
    run.add_argument("--events", metavar="PATH", help="also write JSON lines about each step to PATH")
    run.add_argument("--from-step", type=_step, default=1, metavar="N", help="start at step N (1-based)")
    run.add_argument("--job-file", metavar="PATH", help="run the job in this JSON file instead of jobs.yml")

    jobs = command("jobs", "jobs:run_list", "list the jobs in jobs.yml and when they run")
    jobs.add_argument("--json", action="store_true", help="print the parsed file as JSON")

    query = command("query", "query_command:run", "read metrics through the metric engine")
    query.add_argument("metrics", nargs="+", metavar="METRIC", help="metric names, like revenue")
    query.add_argument("--by", nargs="+", action="extend", default=[], metavar="DIM", help="dimensions, like brand__name")
    query.add_argument("--grain", metavar="GRAIN", help="group by time: day, week, month, quarter or year")
    dates = query.add_mutually_exclusive_group()
    dates.add_argument("--dates", metavar="PHRASE", help="a date range, like last_10_weeks or this_month")
    dates.add_argument("--last", type=_days, metavar="N", help="only the last N days (1 to 999)")
    query.add_argument("--as-of", metavar="DATE", help="resolve the dates as if today were DATE")
    query.add_argument("--filter", action="append", metavar="DIM=VALUE", help="keep only this value (repeat for more)")
    query.add_argument("--limit", type=_rows, metavar="N", help="at most N rows")
    query.add_argument("--sql", action="store_true", help="print the SQL instead of running it")
    query.add_argument("--format", choices=["table", "csv", "json"], help="how to print the rows (default: table)")
    target(query)
    query.add_argument("--where", metavar="JSON", help='a filter tree, like {"any": [...]}')
    query.add_argument("--output", metavar="PATH", help="write the rows to a UTF-8 file")
    query.add_argument("--order", nargs="+", action="extend", metavar="COLUMN", help="sort by these columns (-COLUMN: descending)")
    query.add_argument("--plan", action="store_true", help="print how the query runs")

    dev = command("dev", "cli:_dev", "serve the dashboards locally")
    dev.add_argument("projects", nargs="*", metavar="PROJECT", help="project folders (default: the one here)")
    dev.add_argument("--port", type=int, default=4000, metavar="N")
    dev.add_argument("--open", action="store_true", help="open the page in a browser")
    target(dev)
    dev.add_argument("--bundle", metavar="DIR", help="serve a bundle, locked, as the cloud does")
    dev.add_argument("--no-mcp", action="store_true", help="don't serve MCP at /mcp")
    dev.add_argument("--schedule", action="store_true", help="also run jobs.yml's schedules")
    dev.add_argument("--environment", metavar="NAME", help="the jobs.yml environment to run (default: local)")
    dev.add_argument("--on-commit", action="store_true", help="also run jobs on each new commit")
    dev.add_argument("--catch-up", action="store_true", help="run a schedule missed while ml was stopped, once")

    schedule = command("schedule", "scheduler:run", "run jobs.yml's schedules on this computer, without the web server")
    schedule.add_argument("--project", metavar="PATH", help="the project folder (default: the one here)")
    schedule.add_argument("--environment", metavar="NAME", help="the jobs.yml environment to run (default: local)")
    schedule.add_argument("--on-commit", action="store_true", help="also run jobs on each new commit")
    schedule.add_argument("--catch-up", action="store_true", help="run a schedule missed while ml was stopped, once")
    schedule.add_argument("--once", action="store_true", help="run what is due now, then stop")

    mcp = command("mcp", "mcp_server:run", "let an AI client read metrics and save dashboards")
    mcp.add_argument("--project", metavar="PATH", help="the project folder (default: the one here)")
    target(mcp)

    targets = command("targets", "targets:run", "list the targets and where each setting comes from")
    targets.add_argument("--json", action="store_true")
    target(targets)

    metrics = command("metrics", "listing:metrics", "list the metrics")
    metrics.add_argument("--format", choices=["table", "json"], default="table")
    target(metrics)
    metrics.add_argument("--search", metavar="TEXT", help="only metrics matching these words")
    metrics.add_argument("--tag", nargs="+", action="extend", metavar="TAG", help="only metrics with these tags")
    metrics.add_argument("--featured", action="store_true", help="only featured metrics")
    metrics.add_argument("--category", metavar="NAME", help="only metrics in this category")
    metrics.add_argument("--kind", metavar="KIND", help="only metrics of this kind: simple, ratio, derived, cumulative, conversion")

    dashboards = command("dashboards", "listing:dashboards", "list the dashboards and whether each is valid")
    dashboards.add_argument("--format", choices=["table", "json"], default="table")

    check = command("check", "listing:check", "check every file against the last build, without building")
    target(check)

    fmt = command("format", "yamlformat:run", "format ml's YAML and dbt's semantic YAML")
    fmt.add_argument("paths", nargs="*", metavar="PATH", help="files or folders (default: every YAML file ml reads)")
    fmt.add_argument("--check", action="store_true", help="change nothing; fail if a file would change")
    fmt.add_argument("--diff", action="store_true", help="print a diff of each change")

    preview = command("preview", "preview:run", "show a model's first rows")
    preview.add_argument("model", nargs="?", metavar="MODEL", help="the model (default: list the models)")
    preview.add_argument("--limit", type=int, default=20, metavar="N", help="at most N rows (default: 20)")
    preview.add_argument("--format", choices=["table", "csv", "json"], default="table")
    target(preview)

    completion = command("completion", "completion:run", "show commands, metrics and dates while you type")
    completion.add_argument("shell", choices=["zsh"], help="the shell you use")

    generate = command("generate", "generate:run", "write staging models, semantic models and marts")
    kinds = generate.add_subparsers(dest="generate", required=True, metavar="what")
    models = kinds.add_parser("models", help="staging and semantic models from ingested tables")
    models.add_argument("tables", nargs="*", metavar="SOURCE.TABLE", help="the tables (default: ask)")
    models.add_argument("--all", action="store_true", help="every ingested table")
    models.add_argument("--key", metavar="COL", help="the primary key column")
    models.add_argument("--time", metavar="COL", help="the time column")
    models.add_argument("--dimension", nargs="+", action="extend", metavar="COL", help="dimension columns")
    models.add_argument("--sum", nargs="+", action="extend", metavar="COL", help="columns to sum as measures")
    mart = kinds.add_parser("mart", help="a mart from a model and its relationships")
    mart.add_argument("model", metavar="MODEL", help="the model the mart starts from")
    mart.add_argument("--depth", type=int, choices=[1, 2], default=1, help="joins to follow (default: 1)")
    mart.add_argument("--semantic", action="store_true", help="also write its semantic model")
    for sub in (models, mart):
        sub.set_defaults(run="generate:run")
        sub.add_argument("--yes", action="store_true", help="write without asking")
        sub.add_argument("--diff", action="store_true", help="print what would change, write nothing")
        sub.add_argument("--replace", action="store_true", help="replace files ml generated before")

    dbt_cloud = command("dbt-cloud", "dbtcloud.sync:run", "work with dbt Cloud's Semantic Layer")
    clouds = dbt_cloud.add_subparsers(dest="dbt_cloud_command", required=True, metavar="what")
    cloud_sync = clouds.add_parser("sync", help="fetch the metrics of a dbt Cloud environment")
    cloud_sync.set_defaults(run="dbtcloud.sync:run")
    target(cloud_sync)
    cloud_sync.add_argument("--timeout", type=int, default=900, metavar="SECONDS", help="give up after this long (default: 900)")
    cloud_sync.add_argument("--no-lineage", action="store_true", help="skip lineage (the Discovery API)")
    return root


def _target_after_dbt_args(args: argparse.Namespace) -> None:
    """`ml dbt COMMAND [ARGS ...] --target NAME`: the target is ml's, not dbt's, so
    it comes out of the arguments passed to dbt (dbt's own --target never reaches
    dbt: ml's profiles name the targets)."""
    rest, index = [], 0
    while index < len(args.dbt_args):
        item = args.dbt_args[index]
        if item == "--target" and index + 1 < len(args.dbt_args):
            args.target, index = args.dbt_args[index + 1], index + 2
            continue
        if item.startswith("--target="):
            args.target, index = item.split("=", 1)[1], index + 1
            continue
        rest.append(item)
        index += 1
    args.dbt_args = rest


def _order_values(argv: list[str]) -> list[str]:
    """`ml query ... --order -spend`: argparse reads a value starting with - as a
    flag, so each item after --order, up to the next --flag, is passed as
    --order=ITEM (12.2.6). Only --order, and only for ml query."""
    if not argv or argv[0] != "query" or "--order" not in argv:
        return argv
    out: list[str] = []
    index = 0
    while index < len(argv):
        if argv[index] != "--order":
            out.append(argv[index])
            index += 1
            continue
        items = []
        index += 1
        while index < len(argv) and not argv[index].startswith("--"):
            items.append(argv[index])
            index += 1
        out += [f"--order={item}" for item in items] if items else ["--order"]
    return out


def main(argv: list[str] | None = None) -> int:
    from . import oscompat

    oscompat.configure_console()  # first: ✓ and · must never fail in a pipe (D19.3)
    argv = _order_values(list(sys.argv[1:] if argv is None else argv))
    if argv[:2] == ["completion", "--words"]:  # completion.zsh asks this while a person types
        from .completion import words

        return words(argv[2:])
    if argv[:1] == ["setup"]:  # until 0.4.2; not in --help
        from .scaffold import RETIRED

        print("\n  " + RETIRED.replace("\n", "\n  ").replace("  \n", "\n") + "\n", file=sys.stderr)
        return 2
    args = parser().parse_args(argv)
    if args.command == "dbt":
        _target_after_dbt_args(args)
    try:
        if args.command in DELEGATED:
            from .delegate import maybe_reexec

            maybe_reexec(argv)
        module, function = args.run.split(":")
        getattr(importlib.import_module(f"{__package__}.{module}"), function)(args)
    except ProjectError as error:
        try:
            sys.stdout.flush()  # what the command printed comes before its error, in a pipe or a CI log too
        except (OSError, ValueError, AttributeError):  # a closed pipe or no console: the error still prints
            pass
        print(f"\n  {str(error).replace(chr(10), chr(10) + '  ')}\n", file=sys.stderr)
        return getattr(error, "exit_code", 1)
    except KeyboardInterrupt:
        return 130
    except OSError as error:  # Windows' 260-character limit, said as docs/windows.md says it (D19.4)
        message = oscompat.path_too_long(error)
        if message is None:
            raise
        print(f"\n  {message}\n", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
