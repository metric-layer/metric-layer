"""The ml command: setup, build, query, dev and mcp.

Problems the user can fix (ProjectError) print as plain messages. Anything else
is a bug in ml and keeps its traceback.
"""

from __future__ import annotations

import argparse
import sys
from datetime import date, timedelta
from pathlib import Path

from . import __version__
from .project import ProjectError, find_project


def _setup(args: argparse.Namespace) -> None:
    from .scaffold import create_project

    root = create_project(Path(args.name))
    print(f"\n  New ml project in {root.name}/")
    print("    ml.yml        the warehouse, and where each part lives")
    print("    pipeline/     dbt: 2 sample tables, 4 models, 3 metrics")
    print("    predictions/  predictions.yml: a forecast of gross_adds")
    print("    dashboards/   growth.yml")
    print(f"\n  Next: cd {args.name} && ml build\n")


def _build(args: argparse.Namespace) -> None:
    from .build import build
    from .bundle import check_target, write_bundle

    project = find_project()
    if args.bundle:
        check_target(project, Path(args.bundle))  # before the build, not after it
    print(f"\n  Building {project.name}\n")
    build(project)
    if args.bundle:
        info = write_bundle(project, Path(args.bundle))
        metrics, dashboards = len(info["metrics"]), len(info["dashboards"])
        print(f"\n  Bundle in {args.bundle}: {metrics} metric{'s' * (metrics != 1)}, "
              f"{dashboards} dashboard{'s' * (dashboards != 1)}.")
    print("\n  Ready. Run ml dev to see it.\n")


def _query(args: argparse.Namespace) -> None:
    import pandas as pd

    from .engine import Engine

    project = find_project()
    engine = Engine(project.manifest, project.warehouse)
    group_by = list(args.by)
    if args.grain:
        group_by.insert(0, f"metric_time__{args.grain}")
    today = date.today()
    start, end = (today - timedelta(days=args.last - 1), today) if args.last else (None, None)
    options = dict(start=start, end=end, order_by=group_by, limit=args.limit)
    if args.sql:
        print(engine.compile(args.metrics, group_by, **options))
        return
    frame = engine.query(args.metrics, group_by, **options)
    if not len(frame):
        print("No rows.")
        return
    for name in args.metrics:
        frame[name] = frame[name].map(lambda value, f=engine.metrics[name].format: _format(value, f))
    with pd.option_context("display.max_rows", 500, "display.width", 160):
        print("\n" + frame.to_string(index=False) + "\n")


def _format(value: object, kind: str) -> str:
    if value is None or value != value:  # None or NaN
        return ""
    number = float(value)
    if kind == "currency":
        return f"${number:,.2f}"
    if kind == "percent":
        return f"{number:.1%}"
    return f"{number:,.0f}" if abs(number) >= 100 else f"{number:,.2f}".rstrip("0").rstrip(".")


def _dev(args: argparse.Namespace) -> None:
    from .server import serve

    serve(find_project(), port=args.port)


def _mcp(args: argparse.Namespace) -> None:
    from .mcp_server import find_for_mcp, serve

    serve(find_for_mcp())


def parser() -> argparse.ArgumentParser:
    root = argparse.ArgumentParser(prog="ml", description="A local data project: pipeline, metrics, predictions, dashboards.")
    root.add_argument("--version", action="version", version=f"ml {__version__}")
    commands = root.add_subparsers(dest="command", required=True)

    setup = commands.add_parser("setup", help="create a new project with sample data")
    setup.add_argument("name", help="folder to create")
    setup.set_defaults(run=_setup)

    build = commands.add_parser("build", help="run the pipeline and the predictions, then check everything")
    build.add_argument("--bundle", metavar="DIR", help="then copy the warehouse, metrics and dashboards to DIR")
    build.set_defaults(run=_build)

    query = commands.add_parser("query", help="read metrics through the metric engine")
    query.add_argument("metrics", nargs="+", help="metric names, like gross_adds")
    query.add_argument("--by", nargs="*", default=[], help="dimensions, like brand__name")
    query.add_argument("--grain", choices=["day", "week", "month", "quarter", "year"], help="split by time")
    query.add_argument("--last", type=int, metavar="DAYS", help="only the last N days")
    query.add_argument("--limit", type=int, help="at most N rows")
    query.add_argument("--sql", action="store_true", help="print the SQL instead of running it")
    query.set_defaults(run=_query)

    dev = commands.add_parser("dev", help="serve the dashboards locally")
    dev.add_argument("--port", type=int, default=4000)
    dev.set_defaults(run=_dev)

    mcp = commands.add_parser("mcp", help="let an AI client read metrics and save dashboards")
    mcp.set_defaults(run=_mcp)
    return root


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        args.run(args)
    except ProjectError as error:
        print(f"\n  {str(error).replace(chr(10), chr(10) + '  ')}\n", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
