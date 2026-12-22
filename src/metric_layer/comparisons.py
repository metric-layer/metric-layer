"""Comparisons on charts and in tables (contract Part 11, D12; 2.4.3).

    - line: [gross_adds, spend]
      compare: page                  # none (default) | page | previous_period | previous_year
    - bar: spend
      by: channel__group_name
      compare: previous_year
    - table:
        - {metric: gross_adds, compare: page}
        - spend
      by: brand__name

`compare` on a line, area, column or bar, and a table column `{metric, compare}`,
make a file need version 2. `page` follows the page's Compare menu: the request's
compare, else the file's own `compare:` at the top. The default is none, so a file
without the key shows what it showed before.

The comparison range comes only from `ranges.compare()` (2.4.3's two rules). It runs
through the same engine as the block, with the block's filters, time dimension and
grain, as more queries whose purpose is "compare" (one per chart grain; a table's
rows and its total). What each block gets (D12.4):

- line, area, column: a series `<key>@previous` for each metric, `{"of": <key>,
  "compare": true, "label": "Gross adds · previous 10 weeks"}`, drawn as a dashed,
  lighter line in the metric's colour (web/overlays/compare.js). The i-th bucket of
  the range pairs with the i-th bucket of the comparison range (`ranges.buckets`), and
  its row gets the partner's value (`<key>@previous`), the change (`<key>@change`)
  and the partner period (`@previous`). A bucket with no partner gets none: on 31 Mar,
  this_month compares days 1 to 28 with February, so 29 to 31 have no comparison.
  The block's "compare" holds how, the label, the range and the comparison's
  partial periods. A chart whose x is a dimension pairs its values instead.
- bar: each row's `previous` and `change`, drawn as a tick on the bar.
- table: the column's "compare" ({how, label}) and kind "change" (web/cells/change.js
  draws the change under the value); rows and the total get `<key>@previous` and
  `<key>@change`. The total's comparison comes from the engine, never from adding rows.

Predicted series never get a comparison line (2.4.2 rule 12). A predicted bar or
table column compares only when the file names previous_period or previous_year, and
then with the actual metric over the comparison range, never an older forecast.
Small multiples (`split:`, P7) get a comparison in each panel.

The change follows 2.4.3: (current − previous) / |previous|, empty when the previous
value is 0 or missing; for percent metrics the difference in points.

Refused, on the line of `compare`: `by` (or `right_by`) on a line, area or column
(split: gives one chart per value, each with its comparison), a stacked chart
(stack: true or percent, and right_stack), and more than 4 metrics.

Hours compare hour by hour and fiscal periods period by period, with the `now` and
the calendar the block's settings carry; each compare query is bounded by the
comparison range (`within`), as the block's own queries are by the block's range.
"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Callable, NoReturn, Sequence

from . import dashboard_api as api
from . import dashboards, ranges
from .files import FileError, check_keys, suggestion

HOWS = ("none", "page", "previous_period", "previous_year")
CHARTS = ("line", "area", "column")
TYPES = (*CHARTS, "bar")
MAX_METRICS = 4
PREVIOUS = "@previous"  # a row's partner period; after a key, the partner's value
CHANGE = "@change"
COLUMN_KEYS = ("metric", "compare", "label")
WITH_BY = ("compare and {key} can't be used together on {a} {kind}. "
           "Use split: for one chart per value, each with its comparison.")


# ---- the format -----------------------------------------------------------------------------------


def _how(value: object, fail: Callable[[str], NoReturn]) -> str:
    if not isinstance(value, str) or value not in HOWS:
        fail(f"compare is one of: {', '.join(HOWS)}.{suggestion(str(value), list(HOWS))}")
    return value


def _article(kind: str) -> str:
    return "an" if kind[:1] in "aeiou" else "a"


def _names(value: object) -> list[str]:
    listed = [value] if isinstance(value, str) else value if isinstance(value, list) else []
    return [name for name in listed if isinstance(name, str)]


def _option(kind: str) -> Callable[[object, dict, str], str]:
    """The parser of `compare` on one block type. It runs after the block's own keys
    are read, so `by`, `stack` and the metrics are known to be well formed."""

    def parse(value: object, item: dict, file: str) -> str:
        line = item.get("__lines__", {}).get("compare", item.get("__line__", 1))

        def fail(message: str) -> NoReturn:
            raise FileError(file, line, message)

        how = _how(value, fail)
        if how == "none" or kind not in CHARTS:
            return how
        for key in ("by", "right_by"):
            if key in item:
                fail(WITH_BY.format(key=key, a=_article(kind), kind=kind))
        for key in ("stack", "right_stack"):
            stack = item.get(key)
            if stack is True or stack == "percent":
                shown = "true" if stack is True else "percent"
                fail(f"compare can't be used on a chart with {key}: {shown}. Use {key}: false.")
        count = len(dict.fromkeys([*_names(item.get(kind)), *_names(item.get("right"))]))
        if count > MAX_METRICS:
            fail(f"compare works on charts of at most {MAX_METRICS} metrics. This {kind} has {count}.")
        return how

    return parse


def _column(entry: dict, file: str) -> dict:
    """A table column {metric: gross_adds, compare: page, label: …}. It stays a metric
    column, so the table queries, sorts and totals it as before; the page draws it
    with the change once the comparison is on. Its label is "" when the file gives
    none, which the payload reads as the metric's own label (the column must differ
    from a plain metric name to be kept)."""
    lines = entry.get("__lines__", {})
    start = entry.get("__line__", 1)

    def fail(key: str, message: str) -> NoReturn:
        raise FileError(file, lines.get(key, start), message)

    check_keys(entry, COLUMN_KEYS, fail)
    if "metric" not in entry:
        fail("compare", "A compared column names its metric, like {metric: gross_adds, compare: page}.")
    metric = entry["metric"]
    if not isinstance(metric, str) or not metric:
        fail("metric", "metric is a metric, like gross_adds.")
    how = _how(entry["compare"], lambda message: fail("compare", message))
    label = entry.get("label")
    if isinstance(label, (dict, list)):
        fail("label", "label is text, like Gross adds.")
    if isinstance(label, date):
        label = label.isoformat()
    return {"kind": "metric", "key": metric, "metric": metric, "label": "" if label is None else str(label),
            "compare": how}


# ---- what a block runs with ----------------------------------------------------------------------


def _how_of(run: api.BlockRun, own: object) -> str:
    """none, previous_period or previous_year: the block's own, or the page's for
    `page` (the request's compare, else the file's)."""
    if own in (None, "none"):
        return "none"
    return run.settings.compare if own == "page" else str(own)


def _compared(run: api.BlockRun, how: str, shown: ranges.DateRange | None = None) -> ranges.DateRange | None:
    """The comparison range, or None with the note that says why there is none."""
    s = run.settings
    try:
        found = ranges.compare(shown or s.range, how, s.today, now=s.now, calendar=s.calendar)
    except ranges.RangeError as error:
        run.added_notes.append(str(error))
        return None
    if found is None:
        run.added_notes.append(ranges.OPEN_RANGE)
    return found


def _range(compared: ranges.DateRange, timed: bool) -> dict:
    """The comparison range as payloads say it: its days, its instants when it is
    `timed` (a range of hours or with written times, or a chart by the hour), and its
    fiscal period's name."""
    found = {"start": api._iso(compared.start), "end": api._iso(compared.end)}
    if compared.start_at is not None and compared.end_at is not None and timed:
        found.update(startAt=compared.start_at.isoformat(), endAt=compared.end_at.isoformat())
    found.update(ranges.extras(compared))
    return found


def _kind(info: Any) -> str:
    return "points" if getattr(info, "format", None) == "percent" else "ratio"


def _query(run: api.BlockRun, metrics: Sequence[str], group_by: Sequence[str], compared: ranges.DateRange,
           time: str) -> Any:
    """The comparison range through the same engine, filters and time dimension.
    `within` bounds the query by the comparison's own instants (hours), as the
    block's own queries are bounded by the block's range."""
    metrics = list(dict.fromkeys(metrics))
    return run.query("compare", metrics, list(group_by), start=compared.start, end=compared.end,
                     where=api._where(run, metrics), time=time, within=compared)


def _split(block: Any) -> list[str]:
    """The block's small-multiples dimensions (P7's `split`), or []."""
    extra = getattr(block, "extra", None) or {}
    split = extra.get("split") if isinstance(extra, dict) else None
    return [split] if isinstance(split, str) else [d for d in split or [] if isinstance(d, str)]


def _panel_key(panel: dict) -> tuple:
    value = panel.get("value")
    return tuple(value) if isinstance(value, (list, tuple)) else (value,)


def _rows(result: dict) -> list[dict]:
    rows = result.get("rows")
    return [row for row in rows if isinstance(row, dict)] if isinstance(rows, list) else []


# ---- line, area and column -----------------------------------------------------------------------


def _chart(run: api.BlockRun, result: dict) -> None:
    block = run.block
    how = _how_of(run, (getattr(block, "extra", None) or {}).get("compare"))
    if how == "none":
        return
    engine = run.ws.engine()
    series = [entry for entry in result.get("series") or [] if isinstance(entry, dict)]
    targets = [entry for entry in series if not entry.get("compare") and not entry.get("predicted")
               and entry.get("value") is None and entry.get("metric") in engine.metrics
               and not engine.metrics[entry["metric"]].predicted]  # rule 12: never a predicted series
    if not targets:
        return
    compared = _compared(run, how)
    if compared is None:
        return
    s = run.settings
    time = getattr(block, "time", None) or run.dashboard.time
    split = _split(block)
    panels = [panel for panel in result.get("panels") or [] if isinstance(panel, dict)] if split else []
    # Each place the chart has rows: the chart itself, or each small multiple.
    places = [(_panel_key(panel), panel) for panel in panels] if panels else [((), result)]
    found: dict = {"how": how, "label": f"vs {compared.label}",
                   "range": _range(compared, ranges.timed(s.range) or s.grain in ranges.SUBDAY)}
    if isinstance(result.get("x"), dict):  # a chart along a dimension: its values pair, not periods
        _pair_values(run, result, targets, compared, time, split, places)
    else:
        found["partial"], added = _pair_periods(run, result, targets, compared, time, split, places)
        if added and panels:  # the status line counts every panel's rows
            for key in ("rowCount", "rows"):
                if isinstance(result.get(key), int) and not isinstance(result.get(key), bool):
                    result[key] += added
        elif added:
            result["rowCount"] = len(_rows(result))
    entries = []
    for entry in targets:
        info = engine.metrics[entry["metric"]]
        entries.append({"key": f"{entry['key']}{PREVIOUS}", "metric": entry["metric"], "of": entry["key"],
                        "compare": True, "label": f"{entry.get('label') or info.label} · {compared.label}",
                        "predicted": False, "axis": entry.get("axis") or "left", "type": "line", "stack": False,
                        "changeKind": _kind(info)})
    lists = [result.setdefault("series", [])]
    lists += [panel["series"] for panel in panels if isinstance(panel.get("series"), list)]
    for listed in {id(each): each for each in lists}.values():  # panels may share the block's list
        keys = {each.get("key") for each in listed if isinstance(each, dict)}
        listed.extend(dict(entry) for entry in entries if entry["key"] not in keys)
    result["compare"] = found


def _pair_periods(run: api.BlockRun, result: dict, targets: list[dict], compared: ranges.DateRange, time: str,
                  split: list[str], places: list[tuple[tuple, dict]]) -> tuple[dict, int]:
    """Pairs the range's buckets with the comparison's, in order, metric by metric
    at the grain each is shown by. Returns the comparison's partial periods and how
    many rows were added."""
    engine = run.ws.engine()
    s = run.settings
    shown_grain = result.get("grain") or s.grain
    cut = bool(result.get("truncated"))
    groups: dict[str, list[dict]] = {}
    for entry in targets:
        groups.setdefault(api._grain_for(engine, [entry["metric"]], s.grain, time), []).append(entry)
    partial: dict = {}
    labels: dict = {}
    added = 0
    for grain, entries in sorted(groups.items(), key=lambda item: item[0] != shown_grain):
        metrics = [e["metric"] for e in entries]
        column = f"{time}__{grain}"
        frame = _query(run, metrics, [column, *split], compared, time)
        values: dict[tuple, dict] = {}
        for _, record in frame.iterrows() if len(frame) else ():
            at = (*(api._text(record[d]) for d in split), api._period(record[column], grain, run.ws))
            values[at] = {m: api._number(record[m]) for m in metrics if m in record}
        try:
            own = ranges.buckets(s.range, grain, s.today, now=s.now, calendar=s.calendar)
            theirs = ranges.buckets(compared, grain, s.today, now=s.now, calendar=s.calendar)
        except ranges.RangeError as error:
            run.added_notes.append(str(error))
            continue
        pairs = _pairs(own, theirs, grain, s.range, compared)
        for _, bucket in pairs:
            if bucket.partial or bucket.to_date:
                partial[bucket.key] = bucket.payload()
        for place, holder in places:
            added += _fill(holder, entries, pairs, values, place, engine, grain == shown_grain, cut)
        labels.update(ranges.labels([b.key for b in (*own, *theirs)], grain, s.calendar, run.ws.timezone))
    if labels:
        result["labels"] = {**labels, **(result.get("labels") or {})}
    return partial, added


def _pairs(own: list, theirs: list, grain: str, shown: ranges.DateRange, compared: ranges.DateRange) -> list:
    """Each period with its partner: the i-th with the i-th (D12.3), except hours,
    minutes and seconds compared whole days away on the clock (today with the same
    hours yesterday, a year back), which meet the same time of day: after a clock
    change the i-th hour isn't the same hour, and an hour one day hasn't (the second
    01:00 of a fall-back night) meets nothing."""
    days = _days_apart(shown, compared) if grain in ranges.SUBDAY else None
    if days is None:
        return list(zip(own, theirs))
    by_clock: dict = {}
    for bucket in theirs:
        clock = bucket.start_at.replace(tzinfo=None, fold=0) + timedelta(days=days)
        by_clock.setdefault((clock, bucket.start_at.fold), bucket)
    found = []
    for bucket in own:
        partner = by_clock.get((bucket.start_at.replace(tzinfo=None, fold=0), bucket.start_at.fold))
        if partner is not None:
            found.append((bucket, partner))
    return found


def _days_apart(shown: ranges.DateRange, compared: ranges.DateRange) -> int | None:
    """Whole days between a range and its comparison on the zone's clock, or None."""
    if shown.start_at is None or compared.start_at is None:
        return None
    gap = shown.start_at.replace(tzinfo=None, fold=0) - compared.start_at.replace(tzinfo=None, fold=0)
    return gap.days if gap.days > 0 and not gap.seconds and not gap.microseconds else None


def _fill(holder: dict, entries: list[dict], pairs: list, values: dict, place: tuple, engine, first: bool,
          cut: bool) -> int:
    """One chart's (or panel's) rows: the partner's value, the change and the partner
    period on each paired row, and a row for a paired period the range has no row
    for (an empty day), unless the chart was cut at its row limit. Returns how many
    rows it added."""
    rows = _rows(holder)
    keys = [e["key"] for e in holder.get("series") or [] if isinstance(e, dict) and e.get("key")]
    keys += [f"{e['key']}{PREVIOUS}" for e in entries]
    for row in rows:
        for entry in entries:
            row.setdefault(f"{entry['key']}{PREVIOUS}", None)
            row.setdefault(f"{entry['key']}{CHANGE}", None)
    by_period = {row.get("period"): row for row in rows}
    last = max((p for p in by_period if isinstance(p, str)), default=None)
    added = 0
    for mine, theirs in pairs:
        found = values.get((*place, theirs.key), {})
        row = by_period.get(mine.key)
        if row is None:
            if not any(found.get(e["metric"]) is not None for e in entries):
                continue
            if cut and last is not None and mine.key > last:
                continue
            row = {"period": mine.key, **{key: None for key in dict.fromkeys(keys)}}
            by_period[mine.key] = row
            rows.append(row)
            added += 1
        if first or PREVIOUS not in row:
            row[PREVIOUS] = theirs.key
        for entry in entries:
            info = engine.metrics[entry["metric"]]
            previous = found.get(entry["metric"])
            row[f"{entry['key']}{PREVIOUS}"] = previous
            row[f"{entry['key']}{CHANGE}"] = api._change(row.get(entry["key"]), previous, info.format)[0]
    if added:
        rows.sort(key=lambda row: ranges.period_order(row.get("period")))
        holder["rows"] = rows
    return added


def _pair_values(run: api.BlockRun, result: dict, targets: list[dict], compared: ranges.DateRange, time: str,
                 split: list[str], places: list[tuple[tuple, dict]]) -> None:
    """A chart along a dimension: each value with the same value over the comparison range."""
    engine = run.ws.engine()
    x = result["x"].get("name")
    if not isinstance(x, str):
        return
    metrics = [e["metric"] for e in targets]
    frame = _query(run, metrics, [x, *split], compared, time)
    values: dict[tuple, dict] = {}
    for _, record in frame.iterrows() if len(frame) else ():
        at = (*(api._text(record[d]) for d in split), api._text(record[x]))
        values[at] = {m: api._number(record[m]) for m in metrics if m in record}
    for place, holder in places:
        for row in _rows(holder):
            found = values.get((*place, row.get("x")), {})
            for entry in targets:
                info = engine.metrics[entry["metric"]]
                previous = found.get(entry["metric"])
                row[f"{entry['key']}{PREVIOUS}"] = previous
                row[f"{entry['key']}{CHANGE}"] = api._change(row.get(entry["key"]), previous, info.format)[0]


# ---- bar ---------------------------------------------------------------------------------------


def _target(run: api.BlockRun, metric: str, own: object, how: str):
    """What a bar or a table column compares: (the range it shows, or None for the
    block's; the metric compared), or False when it has none. An actual metric compares
    itself over the block's range. A predicted one compares only when the file names a
    comparison, and then its days ahead with the actual metric (2.4.2 rule 12)."""
    engine = run.ws.engine()
    info = engine.metrics[metric]
    if not info.predicted:
        return None, metric
    if own in (None, "none", "page") or how == "none":
        return False
    if info.predicts not in engine.metrics:
        return False
    shown = None
    if not getattr(run.block, "dates", None):  # the days ahead, as the block shows them
        start, end = api._forecast_window(run, metric)
        shown = api._days_ahead(start, end, run.settings.today)
        if shown is None:
            return False
    return shown, info.predicts


def _label(run: api.BlockRun, compared: ranges.DateRange, actual: bool) -> str:
    if actual:
        return f"vs actual {ranges.span(compared.start, compared.end, run.settings.today)}"
    return f"vs {compared.label}"


def _bar(run: api.BlockRun, result: dict) -> None:
    block = run.block
    own = (getattr(block, "extra", None) or {}).get("compare")
    how = _how_of(run, own)
    if how == "none" or not block.metrics:
        return
    engine = run.ws.engine()
    metric = block.metrics[0]
    if metric not in engine.metrics:
        return
    info = engine.metrics[metric]
    chosen = _target(run, metric, own, how)
    if chosen is False:
        return
    shown, target = chosen
    compared = _compared(run, how, shown)
    if compared is None:
        return
    time = getattr(block, "time", None) or run.dashboard.time
    split = _split(block)
    panels = [panel for panel in result.get("panels") or [] if isinstance(panel, dict)] if split else []
    places = [(_panel_key(panel), panel) for panel in panels] if panels else [((), result)]
    by = block.by
    frame = _query(run, [target], [by, *split], compared, time)
    values: dict[tuple, object] = {}
    for _, record in frame.iterrows() if len(frame) else ():
        values[(*(api._text(record[d]) for d in split), api._text(record[by]))] = api._number(record[target])
    for place, holder in places:
        for row in _rows(holder):
            name = row.get("x") if "x" in row and by not in row else row.get(by)
            previous = values.get((*place, name))
            row["previous"] = previous
            row["change"] = api._change(row.get(metric), previous, info.format)[0]
    result["compare"] = {"how": how, "label": _label(run, compared, target != metric),
                         "range": _range(compared, ranges.timed(shown or run.settings.range)),
                         "changeKind": _kind(info)}


# ---- table -------------------------------------------------------------------------------------


def _table(run: api.BlockRun, result: dict) -> None:
    block = run.block
    asked = [c for c in getattr(block, "columns", None) or () if c.get("kind") == "metric" and "compare" in c]
    if not asked:
        return
    engine = run.ws.engine()
    s = run.settings
    time = getattr(block, "time", None) or run.dashboard.time
    by = list(result.get("by") or [])
    payloads = {c.get("key"): c for c in result.get("columns") or [] if isinstance(c, dict)}
    groups: dict[tuple, list[tuple[dict, str]]] = {}
    ranges_of: dict[tuple, tuple[ranges.DateRange | None, ranges.DateRange]] = {}
    for column in asked:
        payload = payloads.get(column["key"])
        if payload is None or column["metric"] not in engine.metrics:
            continue
        payload["compare"] = None
        how = _how_of(run, column["compare"])
        if how == "none":
            continue
        chosen = _target(run, column["metric"], column["compare"], how)
        if chosen is False:
            continue
        window, target = chosen
        place = (how, window.start if window else None, window.end if window else None)
        if place not in ranges_of:
            ranges_of[place] = (_compared(run, how, window), window or s.range)
        if ranges_of[place][0] is not None:
            groups.setdefault(place, []).append((column, target))
    rows = _rows(result)
    totals = result.get("totals") if isinstance(result.get("totals"), dict) else None
    for place, columns in groups.items():
        compared, window = ranges_of[place]
        targets = [target for _, target in columns]
        frame = _query(run, targets, by, compared, time)
        values: dict[tuple, dict] = {}
        for _, record in frame.iterrows() if len(frame) else ():
            ident = tuple(api._text(record[d]) for d in by)
            values[ident] = {m: api._number(record[m]) for m in targets if m in record}
        whole: dict = {}
        if totals is not None and by:
            total = _query(run, targets, [], compared, time)
            whole = {m: api._number(total[m].iloc[0]) for m in targets if len(total) and m in total}
        for column, target in columns:
            key, info = column["key"], engine.metrics[column["metric"]]
            for row in rows:
                previous = values.get(tuple(row.get(d) for d in by), {}).get(target)
                row[f"{key}{PREVIOUS}"] = previous
                row[f"{key}{CHANGE}"] = api._change(row.get(key), previous, info.format)[0]
            if totals is not None and by:
                totals[f"{key}{PREVIOUS}"] = whole.get(target)
                totals[f"{key}{CHANGE}"] = api._change(totals.get(key), whole.get(target), info.format)[0]
            payload = payloads[key]
            payload["kind"] = "change"  # web/cells/change.js: the value, and the change under it
            payload["compare"] = {"how": place[0], "label": _label(run, compared, target != column["metric"]),
                                  "range": _range(compared, ranges.timed(window)), "changeKind": _kind(info)}


# ---- registration ------------------------------------------------------------------------------


def _register() -> None:
    if any(getattr(function, "__module__", None) == __name__ for _, function in api.ENRICHERS):
        return  # imported again (a reload): registered once
    for kind in TYPES:
        dashboards.register_option(kind, "compare", _option(kind))
    dashboards.register_column("compare", _column)
    api.register_enricher(CHARTS, _chart)
    api.register_enricher("bar", _bar)
    api.register_enricher("table", _table)


_register()
