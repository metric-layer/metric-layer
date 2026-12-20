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
import os
import importlib.util
import sys
from pathlib import Path

from . import __version__
from .files import ProjectError

# The commands that run the project's own Python, and so may re-run themselves in
# the project's environment (delegate.py).
DELEGATED = ("build", "ingest", "run")
GRAIN_CHOICES = ["day", "week", "month", "quarter", "year"]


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
    """`ml dev`: the Starlette server (devserver/), or today's server until that lands."""
    if importlib.util.find_spec(f"{__package__}.devserver") is not None:
        importlib.import_module(f"{__package__}.devserver").run(args)
        return
    for flag, value in (("--bundle", args.bundle), ("--no-mcp", args.no_mcp)):
        if value:
            raise ProjectError(f"ml dev {flag} isn't built yet in this branch.")
    if len(args.projects) > 1:
        raise ProjectError("Serving several projects isn't built yet in this branch.")
    from .project import find_project
    from .server import serve

    project = find_project(Path(args.projects[0]) if args.projects else None)
    if args.target:
        project.target(args.target)  # an unknown name fails here, naming --target
        os.environ["ML_TARGET"] = args.target  # today's server takes its target from the environment
    if args.open:
        import webbrowser

        webbrowser.open(f"http://localhost:{args.port}")
    serve(project, port=args.port)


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

    setup = command("setup", "scaffold:run", "create a new project with sample data")
    setup.add_argument("name", help="folder to create")
    setup.add_argument("--empty", action="store_true", help="only what a project needs, with no sample data")
    setup.add_argument("--git", action="store_true", help="also run git init and make a first commit")

    init = command("init", "init:run", "use ml inside an existing dbt project")
    init.add_argument("path", nargs="?", metavar="PATH", help="the dbt project folder (default: here)")
    init.add_argument("--dashboards", action="store_true", help="also write dashboards/overview.yml")

    build = command("build", "build:run", "run the pipeline and the predictions, then check everything")
    build.add_argument("--bundle", metavar="DIR", help="then pack the build into DIR for hosting")
    target(build)
    build.add_argument("--select", nargs="+", action="extend", metavar="SELECTOR",
                       help="build only these dbt models (from a copy of the last build)")
    build.add_argument("--exclude", nargs="+", action="extend", metavar="SELECTOR", help="leave these dbt models out")

    bundle = command("bundle", "bundle:run", "pack the last build into a folder for hosting, without rebuilding")
    bundle.add_argument("dir", metavar="DIR", help="folder to write")
    target(bundle)

    ingest = command("ingest", "ingest:run", "load raw data from the sources in ingestion/")
    ingest.add_argument("sources", nargs="*", metavar="SOURCE", help="sources to load (default: all)")
    ingest.add_argument("--full-refresh", action="store_true", help="drop each source's data and state first")
    target(ingest)

    run = command("run", "jobs:run", "run a job from jobs.yml")
    run.add_argument("job", nargs="?", metavar="JOB", help="the job's name in jobs.yml")
    target(run)
    run.add_argument("--events", metavar="PATH", help="also write JSON lines about each step to PATH")
    run.add_argument("--from-step", type=_step, default=1, metavar="N", help="start at step N (1-based)")
    run.add_argument("--job-file", metavar="PATH", help="run the job in this JSON file instead of jobs.yml")

    jobs = command("jobs", "jobs:run_list", "list the jobs in jobs.yml and when they run")
    jobs.add_argument("--json", action="store_true", help="print the parsed file as JSON")

    query = command("query", "query_command:run", "read metrics through the metric engine")
    query.add_argument("metrics", nargs="+", metavar="METRIC", help="metric names, like gross_adds")
    query.add_argument("--by", nargs="+", action="extend", default=[], metavar="DIM", help="dimensions, like brand__name")
    query.add_argument("--grain", choices=GRAIN_CHOICES, help="split by time")
    dates = query.add_mutually_exclusive_group()
    dates.add_argument("--dates", metavar="PHRASE", help="a date range, like last_10_weeks or this_month")
    dates.add_argument("--last", type=_days, metavar="N", help="only the last N days (1 to 999)")
    query.add_argument("--as-of", metavar="DATE", help="resolve the dates as if today were DATE")
    query.add_argument("--filter", action="append", metavar="DIM=VALUE", help="keep only this value (repeat for more)")
    query.add_argument("--limit", type=_rows, metavar="N", help="at most N rows")
    query.add_argument("--sql", action="store_true", help="print the SQL instead of running it")
    query.add_argument("--format", choices=["table", "csv", "json"], help="how to print the rows (default: table)")
    target(query)

    dev = command("dev", "cli:_dev", "serve the dashboards locally")
    dev.add_argument("projects", nargs="*", metavar="PROJECT", help="project folders (default: the one here)")
    dev.add_argument("--port", type=int, default=4000, metavar="N")
    dev.add_argument("--open", action="store_true", help="open the page in a browser")
    target(dev)
    dev.add_argument("--bundle", metavar="DIR", help="serve a bundle, locked, as the cloud does")
    dev.add_argument("--no-mcp", action="store_true", help="don't serve MCP at /mcp")

    mcp = command("mcp", "mcp_server:run", "let an AI client read metrics and save dashboards")
    mcp.add_argument("--project", metavar="PATH", help="the project folder (default: the one here)")
    target(mcp)

    targets = command("targets", "targets:run", "list the targets and where each setting comes from")
    targets.add_argument("--json", action="store_true")
    target(targets)

    metrics = command("metrics", "listing:metrics", "list the metrics")
    metrics.add_argument("--format", choices=["table", "json"], default="table")
    target(metrics)

    dashboards = command("dashboards", "listing:dashboards", "list the dashboards and whether each is valid")
    dashboards.add_argument("--format", choices=["table", "json"], default="table")

    check = command("check", "listing:check", "check every file against the last build, without building")
    target(check)
    return root


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    args = parser().parse_args(argv)
    try:
        if args.command in DELEGATED:
            from .delegate import maybe_reexec

            maybe_reexec(argv)
        module, function = args.run.split(":")
        getattr(importlib.import_module(f"{__package__}.{module}"), function)(args)
    except ProjectError as error:
        print(f"\n  {str(error).replace(chr(10), chr(10) + '  ')}\n", file=sys.stderr)
        return getattr(error, "exit_code", 1)
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
