"""`ml query`: reads metrics through the engine and prints them (track P1-api).

The module isn't called query.py: a submodule named `query` would replace the
package's `query` function, which @model code imports with
`from metric_layer import model, query`, in any process that loaded it.
"""

from __future__ import annotations

from .files import ProjectError, UsageError, suggestion


def _format(value: object, kind: str) -> str:
    if value is None or value != value:  # None or NaN
        return ""
    number = float(value)
    if kind == "currency":
        return f"${number:,.2f}"
    if kind == "percent":
        return f"{number:.1%}"
    return f"{number:,.0f}" if abs(number) >= 100 else f"{number:,.2f}".rstrip("0").rstrip(".")


def run(args) -> None:
    """`ml query METRIC ... [--by DIM ...] [--grain G] [--last N] [--limit N] [--sql] [--target NAME]`."""
    import pandas as pd

    from . import ranges
    from .project import find_project
    from .workspace import Workspace

    for flag, value in (("--dates", args.dates), ("--as-of", args.as_of), ("--filter", args.filter),
                        ("--where", getattr(args, "where", None)), ("--output", getattr(args, "output", None)),
                        ("--order", getattr(args, "order", None)), ("--plan", getattr(args, "plan", False))):
        if value:
            raise ProjectError(f"ml query {flag} isn't built yet in this branch.")
    if args.grain and args.grain not in ranges.GRAINS:  # ranges' list, never one of our own (P1-api item 9)
        raise UsageError(f"--grain must be one of: {', '.join(ranges.GRAINS)}.{suggestion(args.grain, list(ranges.GRAINS))}")
    if args.format not in (None, "table"):
        raise ProjectError(f"ml query --format {args.format} isn't built yet in this branch.")

    project = find_project()
    workspace = Workspace.for_project(project, project.target(args.target))
    engine = workspace.engine()
    group_by = list(args.by)
    if args.grain:
        group_by.insert(0, f"metric_time__{args.grain}")
    start = end = None
    if args.last:
        span = ranges.resolve(f"last_{args.last}_days", workspace.today())
        start, end = span.start, span.end
    options = dict(start=start, end=end, order_by=group_by, limit=args.limit)
    if args.sql:
        print(engine.compile(args.metrics, group_by, **options))
        return
    frame = engine.query(args.metrics, group_by, **options)
    if not len(frame):
        print("No rows.")
        return
    for name in dict.fromkeys(args.metrics):
        frame[name] = frame[name].map(lambda value, f=engine.metrics[name].format: _format(value, f))
    with pd.option_context("display.max_rows", 500, "display.width", 160):
        print("\n" + frame.to_string(index=False) + "\n")
