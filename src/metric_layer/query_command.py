"""`ml query`: reads metrics through the engine and prints them (contract 2.0.1).

    ml query gross_adds spend --by brand__name --dates last_30_days
    gross_adds, spend by brand__name · Last 30 days (19 Nov – 18 Dec)
      brand__name   gross_adds       spend
      Ember             67,123  $1,766,482

Dates are any phrase of 2.4.1 (or --last N days), resolved as of --as-of; filters
are DIM=VALUE (repeat for more values); --order sorts by result columns, blanks
last; --format csv or json puts only the data on stdout (2.0 rule 14) and
--output writes it to a UTF-8 file. Numbers in the table follow 2.4.6.

The module isn't called query.py: a submodule named `query` would replace the
package's `query` function, which @model code imports with
`from metric_layer import model, query`, in any process that loaded it.
"""

from __future__ import annotations

import csv
import io
import json
import sys
from datetime import date
from pathlib import Path

from .files import ProjectError, UsageError, suggestion
from .terminal import paint

SYMBOLS = {"USD": "$", "EUR": "€", "GBP": "£", "JPY": "¥"}


def format_number(value: object, info, compact: bool = False) -> str:
    """A number as 2.4.6 shows it in tables: counts 1,234 (2 decimals under 100),
    currency $1,234 (2 decimals under 1,000), percent 12.5%; a metric's own
    `decimals` wins. compact shortens big numbers: $18.9M, 12K."""
    if value is None or value != value:  # None or NaN
        return ""
    number = float(value)
    kind = getattr(info, "format", "count")
    decimals = getattr(info, "decimals", None)
    if kind == "percent":
        return f"{number * 100:.{1 if decimals is None else decimals}f}%"
    prefix, suffix = "", ""
    if kind == "currency":
        code = _currency(info)
        symbol = SYMBOLS.get(code)
        prefix = symbol if symbol else f"{code} "
    if compact and abs(number) >= 1_000:
        for size, letter in ((1e9, "B"), (1e6, "M"), (1e3, "K")):
            if abs(number) >= size:
                return f"{'-' if number < 0 else ''}{prefix}{abs(number) / size:.1f}{letter}".replace(".0" + letter, letter)
    if decimals is None:
        if kind == "currency":
            decimals = 2 if abs(number) < 1_000 else 0
        else:
            decimals = 2 if abs(number) < 100 and not number.is_integer() else 0
    text = f"{abs(number):,.{decimals}f}"
    return f"{'-' if number < 0 else ''}{prefix}{text}{suffix}"


def _currency(info) -> str:
    currency = getattr(info, "currency", None)
    if isinstance(currency, str) and currency:
        return currency.upper()
    if isinstance(currency, dict) and currency.get("default"):
        return str(currency["default"]).upper()
    return "USD"


def _parse_filters(items: list[str] | None) -> dict[str, list[str]]:
    """Each --filter through Part 11's filters.parse_cli (PD2 adds D13's operators
    behind it); repeating a dimension picks more of its values."""
    from . import filters

    found: dict[str, object] = {}
    for item in items or []:
        name, values = filters.parse_cli(item)
        if not isinstance(values, list) or not isinstance(found.get(name, []), list):  # an operator (D13.3)
            if name in found:
                raise UsageError(f"--filter gives {name} twice with an operator. Use --where for more than one "
                                 f"condition on it.")
            found[name] = values
            continue
        picked = found.setdefault(name, [])
        picked += [value for value in values if value not in picked]
    return found


def _orders(items: list[str] | None) -> list[str]:
    """--order -spend,brand__name or --order -spend --order brand__name."""
    found = []
    for item in items or []:
        found += [part.strip() for part in str(item).split(",") if part.strip()]
    return found


def _as_of(text: str | None) -> date | None:
    from . import ranges

    if not text:
        return None
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise UsageError(f"--as-of takes a date like 2026-12-18, not {text[:40]}.") from None
    if not ranges.FIRST_DAY <= day <= ranges.LAST_DAY:
        raise UsageError(f"--as-of must be from {ranges.FIRST_DAY} to {ranges.LAST_DAY}.")
    return day


NO_PLAN = ("The query plan isn't available for dbt Cloud environments: dbt Cloud plans queries on its side. "
           "Show SQL has the SQL.")  # NEW-1.13, on an engine without plans


def run(args) -> None:
    """`ml query METRIC ... [--by DIM ...] [--grain G] [--dates PHRASE | --last N]
    [--as-of DATE] [--filter DIM=VALUE ...] [--where JSON] [--order COLUMN ...]
    [--limit N] [--sql | --plan] [--format table|csv|json] [--output PATH] [--target NAME]`."""
    from . import ranges

    grain = args.grain
    if grain and grain not in ranges.GRAINS:  # ranges' list, never one of our own (Part 11's item 9)
        raise UsageError(f"--grain must be one of: {', '.join(ranges.GRAINS)}.{suggestion(grain, list(ranges.GRAINS))}")
    output = getattr(args, "output", None)
    form = args.format or ("json" if output and str(output).lower().endswith(".json") else "csv" if output else "table")
    if output and form == "table":
        raise UsageError("--output writes csv or json. Add --format csv or --format json.")
    as_of = _as_of(args.as_of)
    phrase = None
    if args.dates:
        try:
            phrase = ranges.parse(args.dates)
        except ranges.RangeError as error:
            raise UsageError(str(error)) from None
    elif args.last:
        phrase = ranges.parse(f"last_{args.last}_days")
    picked = _parse_filters(args.filter)
    where_text = getattr(args, "where", None)
    tree = None
    if where_text:
        try:
            tree = json.loads(where_text)
        except ValueError:
            raise UsageError('--where takes a JSON filter tree, like \'{"any": [...]}\'.') from None
    orders = _orders(getattr(args, "order", None))

    from .project import find_project
    from .workspace import Workspace

    project = find_project()
    target = project.target(args.target)
    if target.type == "snowflake":  # where it reads, as whom, and where each setting came from (2.1)
        from .targets import describe

        print(f"  {describe(target, reader=True)}", file=sys.stderr)
    workspace = Workspace.for_project(project, target)
    try:
        _query(workspace, args, grain, form, output, as_of, phrase, picked, tree, orders)
    finally:
        workspace.close()


def _query(workspace, args, grain, form, output, as_of, phrase, picked, tree, orders) -> None:
    from . import filters, ranges, summary

    engine = workspace.engine()
    if getattr(args, "plan", False) and not getattr(getattr(engine, "capabilities", None), "plan", True):
        raise ProjectError(NO_PLAN)  # before anything is asked of the engine (NEW-1.13)
    metrics = list(dict.fromkeys(args.metrics))
    for name in metrics:
        engine.check_metric(name)
    by = list(dict.fromkeys(args.by))
    group_by = ([f"metric_time__{grain}"] if grain else []) + by
    today = workspace.today(as_of)
    found = ranges.resolve(phrase, today, now=workspace.now(), calendar=workspace.calendar) \
        if phrase is not None else None
    actual = not any(engine.metrics[m].predicted for m in metrics)
    if found is not None and actual:  # dates that look ahead too: what happened is their part up to now
        found = found.past or found
    start = found.start if found else None
    end = found.end if found else None
    if actual:  # actuals end today, as of --as-of (2.4.2 rule 2)
        if (end is None or end > today) and (start is None or start <= today):
            end = today
    where: dict[str, list[str]] = {}
    clause_notes: list[str] = []  # what --where's metric conditions say (D13.5)
    for name in metrics:
        try:
            where[name] = filters.tool_clauses(workspace, name, picked, tree, (start, end), clause_notes)
        except TypeError:
            raise ProjectError("ml query --where isn't built yet in this branch.") from None
        except ProjectError as error:
            if len(metrics) > 1 and "can't be filtered" in str(error):
                raise ProjectError(f"{error} Query {name} on its own, without that filter.") from error
            raise
    options = dict(start=start, end=end, where=where, order_by=orders or group_by, limit=args.limit,
                   **(ranges.instants(found, start, end) if found is not None else {}))
    if getattr(args, "plan", False):
        _print_plan(engine, metrics, group_by, options, form)
        return
    if args.sql:
        print(engine.compile(metrics, group_by, **options))
        return
    if filters.nothing_passes(where, metrics):  # no value passed a metric condition: no query (D13.5)
        import pandas as pd

        frame = pd.DataFrame(columns=[*group_by, *metrics])
    else:
        frame = engine.query(metrics, group_by, **options)
    notes = clause_notes + [n for n in frame.attrs.get("notes", []) if n not in clause_notes]
    columns = [c for c in frame.columns]
    at = columns.index(group_by[0]) if grain and group_by[0] in columns else None  # the period column
    rows = [[(ranges.period_key(value, grain, workspace.timezone) or _plain(value)) if i == at else _plain(value)
             for i, value in enumerate(row)] for row in frame.itertuples(index=False)]
    sentence = summary.query_summary(engine, metrics, group_by, grain=grain, range=found, filters=picked,
                                     where=tree, order_by=orders, limit=args.limit)
    if form == "csv":
        text = io.StringIO()
        writer = csv.writer(text, lineterminator="\n")
        writer.writerow(columns)
        writer.writerows([["" if v is None else v for v in row] for row in rows])
        _emit(text.getvalue(), output, len(rows))
    elif form == "json":
        data = {"metrics": metrics, "by": group_by,
                "range": {"phrase": found.phrase, "label": found.label, "start": _day(found.start),
                          "end": _day(found.end)} if found else None,
                "columns": columns, "rows": [dict(zip(columns, row)) for row in rows], "notes": notes,
                "summary": sentence}
        _emit(json.dumps(data, ensure_ascii=False, indent=2) + "\n", output, len(rows))
    else:
        print(_heading(metrics, grain, by, found, workspace))
        if not rows:
            print("  No rows.")
        else:  # the table names periods that have names (Q1 FY27); CSV and JSON keep their first day
            named = ranges.labels([row[at] for row in rows], grain, workspace.calendar, workspace.timezone) \
                if at is not None else {}
            shown = [[named.get(v, v) if i == at else v for i, v in enumerate(row)] for row in rows] if named else rows
            print(_table(engine, columns, shown, metrics))
    for note in notes:
        print(f"  {note}", file=sys.stderr if form != "table" else sys.stdout)


def _heading(metrics: list[str], grain: str | None, by: list[str], found, workspace) -> str:
    """`gross_adds by brand__name · Last 30 days (19 Nov – 18 Dec)`."""
    from . import ranges

    text = paint(", ".join(metrics), "metric")
    split = ([grain] if grain else []) + by
    if split:
        text += paint(" by ", "quiet") + ", ".join(split)
    if found is not None:
        start, end = found.start, found.end
        info = workspace.build_info() or {}
        data = info.get("data") if isinstance(info.get("data"), dict) else None
        if data and (start is None or end is None):
            try:
                start = start or date.fromisoformat(str(data.get("first")))
                end = end or date.fromisoformat(str(data.get("last")))
            except ValueError:
                pass
        label = found.label
        if found.phrase.startswith(("between_", "on_")) or start is None or end is None or start > end:
            text += paint(f" · {label}", "quiet")
        else:
            text += paint(f" · {label} ({ranges.span(start, end, found.today)})", "quiet")
    return text


def _table(engine, columns: list[str], rows: list[list], metrics: list[str]) -> str:
    """Two-space indent, text left, numbers right. In a terminal the column names are
    quiet and the numbers strong."""
    shown = []
    for row in rows:
        cells = []
        for column, value in zip(columns, row):
            info = engine.metrics.get(column) if column in metrics else None
            cells.append(format_number(value, info) if info is not None else ("" if value is None else str(value)))
        shown.append(cells)
    widths = [max(len(str(c)), *(len(r[i]) for r in shown)) for i, c in enumerate(columns)]
    right = [column in metrics for column in columns]

    def line(cells: list[str], heading: bool = False) -> str:
        padded = [c.rjust(w) if r else c.ljust(w) for c, w, r in zip(cells, widths, right)]
        padded[-1] = padded[-1].rstrip()
        if heading:
            return "  " + paint("   ".join(padded), "quiet")
        return "  " + "   ".join(paint(c, "strong") if r else c for c, r in zip(padded, right)).rstrip()

    return "\n".join([line([str(c) for c in columns], heading=True), *(line(cells) for cells in shown)])


def _emit(text: str, output: str | None, count: int) -> None:
    """Data to stdout, or to a UTF-8 file with a line for people on stderr."""
    if not output:
        sys.stdout.write(text)
        return
    path = Path(output)
    try:
        path.write_text(text, encoding="utf-8", newline="")
    except OSError as error:
        raise ProjectError(f"ml query couldn't write {output} ({error.strerror or error}).") from None
    print(f"  ✓ Wrote {count} row{'s' * (count != 1)} to {output}", file=sys.stderr)


def _print_plan(engine, metrics: list[str], group_by: list[str], options: dict, form: str) -> None:
    """--plan: each MetricFlow request with the query plan view's text (Part 12's
    12.5.2 item 3), or the plan trees as JSON."""
    from . import queryplan

    requests = engine.requests(metrics, group_by, **options)
    trees = []
    for part, explained in requests:
        context = queryplan.PlanContext(labels={m: engine.metrics[m].label for m in part.metrics},
                                        expressions={}, relations={},
                                        ml_where={c: "exact days" if "TimeDimension(" in c else "a filter"
                                                  for c in part.where})
        trees.append((part, queryplan.tree(explained.plan, context)))
    if form == "json":
        print(json.dumps([{"metrics": list(part.metrics), "groupBy": list(part.group_by), "plan": tree}
                          for part, tree in trees], indent=2))
        return
    for i, (part, tree) in enumerate(trees, 1):
        print(f"  {i} of {len(trees)}: {', '.join(part.metrics)}")
        lines = queryplan.render_text(tree)
        for line in lines or ["(the query plan view isn't built yet in this branch)"]:
            print(f"    {line}")


def _day(value) -> str | None:
    return value.isoformat() if value is not None else None


def _plain(value: object) -> object:
    """A frame's cell as plain JSON: dates as YYYY-MM-DD, NaN as None, numpy as Python."""
    import pandas as pd

    if value is None:
        return None
    try:
        if pd.isna(value):
            return None
    except (TypeError, ValueError):
        pass
    if isinstance(value, pd.Timestamp):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if hasattr(value, "item"):  # numpy scalars
        value = value.item()
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return value
