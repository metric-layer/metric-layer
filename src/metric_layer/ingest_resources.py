"""What a source's dlt resources allow, and the cursor ml gives them for one load
(contract Part 11, D22.3 and D22.4; track PP-ingest). Imported only by `ml ingest`'s
child process (it imports dlt).

- A **backfill** (`ml ingest SOURCE --start DATE [--end DATE]`) loads a date range: each
  resource gets a bounded cursor (`initial_value` = the first day, `end_value` = the day
  after the last, since dlt's end is exclusive), and dlt leaves the incremental state
  alone, so the next daily load continues where it was (V32: verified with dlt 1.33).
- A **lookback** (`lookback: 3d`, or `--lookback 7d`) re-reads a window on every load
  through dlt's `lag`: days for a date cursor, seconds for a timestamp cursor.
- The **history floor** (`start:`) is the `initial_value` of a source's very first load.

The cursor ml sets replaces the resource's own (`apply_hints(incremental=...)`), keeping
everything else the resource declared (its last-value function, key, row order).
Both kinds of reload need `merge` with a primary key, so a day loaded twice replaces
its rows; the messages are D22.3's.
"""

from __future__ import annotations

import inspect
import math
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Iterable
from zoneinfo import ZoneInfo

__all__ = ["Resource", "backfill_problem", "bounded", "lagged", "read_resources", "with_floor"]

DATE_TYPES = ("date",)
TIMESTAMP_TYPES = ("timestamp", "time")
NUMBER_TYPES = ("bigint", "double", "decimal", "wei")


@dataclass
class Resource:
    resource: object  # dlt's DltResource
    table: str  # the table it loads (or its name, when the table name is dynamic)
    disposition: str  # "merge", "append" or "replace"
    keyed: bool  # it has a primary key
    incremental: object | None  # the dlt Incremental it declares, or None
    cursor: str | None  # "date", "timestamp", "number" or "unknown"


def _incremental(resource) -> object | None:
    """The resource's declared incremental: a parameter default (the template's
    `def rates(day=dlt.sources.incremental("date"))`) or a hint (`incremental=` in the
    decorator, or apply_hints). None when it has none."""
    from dlt.extract import Incremental
    from dlt.extract.incremental import IncrementalResourceWrapper

    hinted = resource.incremental
    if isinstance(hinted, Incremental):
        return hinted
    if getattr(hinted, "incremental", None) is not None:
        return hinted.incremental
    try:  # dlt keeps the function on the resource's pipe; a refactor there only turns backfills off
        parameter = IncrementalResourceWrapper.get_incremental_arg(inspect.signature(resource._pipe.gen))
    except Exception:  # noqa: BLE001
        return None
    return parameter.default if parameter is not None and isinstance(parameter.default, Incremental) else None


def _cursor_kind(incremental, columns: dict) -> str:
    hint = (columns.get(incremental.cursor_path) or {}).get("data_type")
    if hint in DATE_TYPES:
        return "date"
    if hint in TIMESTAMP_TYPES:
        return "timestamp"
    if hint in NUMBER_TYPES:
        return "number"
    value = incremental.initial_value
    if isinstance(value, datetime):
        return "timestamp"
    if isinstance(value, date):
        return "date"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return "number"
    if isinstance(value, str):
        text = value.strip()
        try:
            date.fromisoformat(text)
            return "date"
        except ValueError:
            pass
        try:
            datetime.fromisoformat(text.replace("Z", "+00:00"))
            return "timestamp"
        except ValueError:
            return "unknown"
    return "unknown"


def read_resources(source) -> list[Resource]:
    """Every selected resource of a dlt source (or the one resource a file defines)."""
    resources: Iterable = source.resources.selected.values() if hasattr(source, "resources") else [source]
    found = []
    for resource in resources:
        schema = resource.compute_table_schema()
        columns = schema.get("columns") or {}
        disposition = schema.get("write_disposition") or "append"
        keyed = any(column.get("primary_key") for column in columns.values())
        incremental = _incremental(resource)
        cursor = _cursor_kind(incremental, columns) if incremental is not None else None
        table = schema.get("name") or resource.name
        found.append(Resource(resource, str(table), str(disposition), keyed, incremental, cursor))
    return found


def _merge_problem(source: str, item: Resource) -> str | None:
    if item.disposition == "replace":
        return (f"{source}.{item.table} replaces all its rows on each load. "
                f"Use ml ingest {source} --full-refresh instead.")
    if item.disposition != "merge" or not item.keyed:
        return (f"{source}.{item.table} appends rows, so a backfill could load days twice. "
                'Give it a primary_key and write_disposition="merge".')
    return None


def _cursor_problem(source: str, item: Resource) -> str | None:
    if item.incremental is None:
        return (f"{source}.{item.table} has no incremental cursor ml can set. Declare it as a parameter, "
                'like def rates(day=dlt.sources.incremental("date")). See docs/ingestion.md.')
    if item.cursor == "number":
        return f"{source}.{item.table} counts with a number, so --start and --end, which are dates, don't apply."
    if item.cursor == "unknown":
        return (f"{source}.{item.table}'s cursor {item.incremental.cursor_path} has no type ml can tell, so --start "
                "and --end can't be set. Give it a date or timestamp initial_value, or a data_type hint.")
    return None


def backfill_problem(source: str, resources: list[Resource]) -> str | None:
    """Why the source can't be backfilled (D22.3), or None. Every resource must load by a
    date or timestamp cursor, and merge on a primary key."""
    for item in resources:
        problem = _merge_problem(source, item) or _cursor_problem(source, item)
        if problem:
            return problem
    return None


def lookback_problem(source: str, resources: list[Resource]) -> str | None:
    """A lookback re-reads rows, so every resource with a cursor must merge on a key
    (D22.4); a source with no cursor at all has nothing to look back over."""
    cursors = [item for item in resources if item.incremental is not None]
    if not cursors:
        return _cursor_problem(source, resources[0]) if resources else None
    for item in cursors:
        problem = _merge_problem(source, item)
        if problem:
            return problem.replace("so a backfill could load days twice", "so a lookback would load days twice")
    return None


def _value_like(example: object, day: date, zone: str, kind: str) -> object:
    """A cursor value for the start of `day`, shaped like the resource's own initial value."""
    if kind == "timestamp":
        moment = datetime.combine(day, time(), tzinfo=ZoneInfo(zone))
        return moment if isinstance(example, datetime) else moment.isoformat()
    return day if isinstance(example, date) and not isinstance(example, datetime) else day.isoformat()


def _rebuilt(incremental, **changes):
    from dlt.extract import Incremental

    settings = {name: getattr(incremental, name, None) for name in (
        "cursor_path", "initial_value", "last_value_func", "primary_key", "end_value", "row_order",
        "allow_external_schedulers", "on_cursor_value_missing", "lag", "range_start", "range_end")}
    settings.update(changes)
    return Incremental(**{key: value for key, value in settings.items() if value is not None})


def _apply(item: Resource, incremental) -> None:
    """Gives the resource this cursor; later changes start from it, so they add up."""
    item.resource.apply_hints(incremental=incremental)
    item.incremental = incremental


def bounded(item: Resource, first: date, last: date, zone: str) -> None:
    """A backfill of first..last, both inclusive (dlt's end is exclusive)."""
    incremental = item.incremental
    start = _value_like(incremental.initial_value, first, zone, item.cursor)
    end = _value_like(incremental.initial_value, last + timedelta(days=1), zone, item.cursor)
    _apply(item, _rebuilt(incremental, initial_value=start, end_value=end, lag=None))


def lagged(item: Resource, window: timedelta) -> None:
    """Re-read `window` on this load: dlt's lag, in days for a date cursor (rounded up),
    in seconds for a timestamp cursor."""
    lag = math.ceil(window / timedelta(days=1)) if item.cursor == "date" else window.total_seconds()
    _apply(item, _rebuilt(item.incremental, lag=lag))


def with_floor(item: Resource, first: date, zone: str) -> None:
    """The very first load starts at `first` (the settings' start:), not the resource's own initial value."""
    if item.cursor not in ("date", "timestamp"):
        return
    start = _value_like(item.incremental.initial_value, first, zone, item.cursor)
    _apply(item, _rebuilt(item.incremental, initial_value=start))
