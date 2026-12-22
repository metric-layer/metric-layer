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
import re
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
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
    child: bool = False  # a transformer: it loads for its parent's rows, so the parent's range bounds it


DATE_TEXT = re.compile(r"^\d{4}-\d{2}-\d{2}\Z")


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


def _shape(value: object) -> str | None:
    """The cursor type a value's shape says, as dlt reads it (it picks lag's unit so)."""
    if isinstance(value, datetime):
        return "timestamp"
    if isinstance(value, date):
        return "date"
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return "number"
    if isinstance(value, str):
        text = value.strip()
        if DATE_TEXT.match(text):
            return "date"
        try:
            datetime.fromisoformat(text.replace("Z", "+00:00"))
            return "timestamp"
        except ValueError:
            return "unknown"
    return None


def _cursor_kind(incremental, columns: dict) -> str:
    """The initial value's shape first (what dlt goes by), else the column's type hint."""
    shape = _shape(incremental.initial_value)
    if shape is not None:
        return shape
    hint = (columns.get(incremental.cursor_path) or {}).get("data_type")
    if hint in DATE_TYPES:
        return "date"
    if hint in TIMESTAMP_TYPES:
        return "timestamp"
    if hint in NUMBER_TYPES:
        return "number"
    return "unknown"


def _schema(resource) -> dict:
    """The resource's table schema; a resource with dynamic hints (a table name taken
    from each row) has none until it runs, so its static hints stand in."""
    try:
        return resource.compute_table_schema()
    except Exception:  # noqa: BLE001 - dlt's DataItemRequiredForDynamicTableHints, and anything like it
        hints = getattr(resource, "_hints", None) or {}
        disposition = hints.get("write_disposition")
        key = hints.get("primary_key")
        return {"name": resource.name, "write_disposition": disposition if isinstance(disposition, str) else "append",
                "columns": {} if not key or callable(key) else {
                    name: {"primary_key": True} for name in ([key] if isinstance(key, str) else key)}}


def read_resources(source) -> list[Resource]:
    """Every selected resource of a dlt source (or the one resource a file defines)."""
    resources: Iterable = source.resources.selected.values() if hasattr(source, "resources") else [source]
    found = []
    for resource in resources:
        schema = _schema(resource)
        columns = schema.get("columns") or {}
        disposition = schema.get("write_disposition") or "append"
        if isinstance(disposition, dict):
            disposition = disposition.get("disposition") or "append"
        keyed = any(column.get("primary_key") for column in columns.values())
        incremental = _incremental(resource)
        cursor = _cursor_kind(incremental, columns) if incremental is not None else None
        table = schema.get("name") or resource.name
        try:
            child = bool(resource._pipe.has_parent)
        except Exception:  # noqa: BLE001
            child = False
        found.append(Resource(resource, str(table), str(disposition), keyed, incremental, cursor, child))
    return found


def _merge_problem(source: str, item: Resource, what: str = "a backfill") -> str | None:
    if item.disposition == "replace":
        return (f"{source}.{item.table} replaces all its rows on each load. "
                f"Use ml ingest {source} --full-refresh instead.")
    if item.disposition != "merge" or not item.keyed:
        return (f"{source}.{item.table} appends rows, so {what} could load days twice. "
                'Give it a primary_key and write_disposition="merge".')
    return None


def _cursor_problem(source: str, item: Resource) -> str | None:
    if item.incremental is None:
        return (f"{source}.{item.table} has no incremental cursor ml can set. Declare it as a parameter, "
                'like def rates(day=dlt.sources.incremental("date")). See docs/ingestion.md.')
    if item.cursor == "number":
        return f"{source}.{item.table} counts with a number, so --start and --end, which are dates, don't apply."
    if item.cursor == "unknown":
        return (f"{source}.{item.table}'s cursor {item.incremental.cursor_path} has no type ml can tell, so its "
                "days can't be set. Give it a date or timestamp initial_value, like initial_value=\"2025-01-01\".")
    if item.incremental.initial_value is None:
        return (f"{source}.{item.table}'s cursor {item.incremental.cursor_path} has no initial_value, so ml can't tell "
                'how its days are written. Give it one, like initial_value="2025-01-01".')
    return None


def backfill_problem(source: str, resources: list[Resource]) -> str | None:
    """Why the source can't be backfilled (D22.3), or None. Every resource must merge
    on a primary key and (unless it loads for a parent's rows) load by a date or
    timestamp cursor with an initial value showing how its days are written."""
    for item in resources:
        problem = _merge_problem(source, item) or (None if item.child else _cursor_problem(source, item))
        if problem:
            return problem
    return None


def lookback_problem(source: str, resources: list[Resource], window: timedelta) -> str | None:
    """A lookback re-reads rows, so every resource with a cursor must merge on a key
    (D22.4); the cursor must count in days or time (hours need a timestamp cursor); a
    source with no cursor at all has nothing to look back over."""
    cursors = [item for item in resources if item.incremental is not None]
    if not cursors:
        return _cursor_problem(source, resources[0]) if resources else None
    for item in cursors:
        problem = _merge_problem(source, item, "a lookback")
        if problem:
            return problem
        if item.cursor == "number":
            return f"{source}.{item.table} counts with a number, so a lookback in days or hours doesn't apply."
        if item.cursor == "unknown":
            return (f"{source}.{item.table}'s cursor {item.incremental.cursor_path} has no type ml can tell, so a "
                    "lookback can't be set. Give it a date or timestamp initial_value.")
        if item.cursor == "date" and window % timedelta(days=1):
            return f"{source}.{item.table} loads by day, so its lookback is in days, like 3d."
    return None


def _value_like(example: object, day: date, zone: str) -> object:
    """The start of `day` (midnight in the project's zone) written the way the resource's
    own initial value is: a date or datetime object, an ISO date, or a timestamp string
    in the example's own layout and offset (dlt compares strings as text)."""
    instant = datetime.combine(day, time(), tzinfo=ZoneInfo(zone))
    if isinstance(example, datetime):
        return instant.astimezone(example.tzinfo) if example.tzinfo else instant.astimezone(timezone.utc).replace(tzinfo=None)
    if isinstance(example, date):
        return day
    text = str(example).strip()
    if DATE_TEXT.match(text):
        return day.isoformat()
    parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    moment = instant.astimezone(parsed.tzinfo or timezone.utc)
    separator = text[10] if len(text) > 10 else "T"
    out = moment.strftime(f"%Y-%m-%d{separator}%H:%M:%S")
    fraction = re.match(r"\.(\d+)", text[19:])
    if fraction:
        out += "." + f"{moment.microsecond:06d}"[:len(fraction.group(1))].ljust(len(fraction.group(1)), "0")
    if text.endswith("Z"):
        out += "Z"
    elif parsed.tzinfo is not None:
        offset = moment.strftime("%z")
        out += offset if re.search(r"[+-]\d{4}\Z", text) else f"{offset[:3]}:{offset[3:]}"
    return out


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
    """A backfill of first..last, both inclusive: dlt's start closed, its end open at the
    day after `last`, whatever the resource itself declared."""
    if item.child or item.incremental is None:
        return
    example = item.incremental.initial_value
    _apply(item, _rebuilt(item.incremental, initial_value=_value_like(example, first, zone),
                          end_value=_value_like(example, last + timedelta(days=1), zone), lag=None,
                          range_start="closed", range_end="open"))


def lagged(item: Resource, window: timedelta) -> None:
    """Re-read `window` on this load: dlt's lag, in days for a date cursor, in seconds for
    a timestamp cursor (lookback_problem has refused anything else)."""
    lag = int(window / timedelta(days=1)) if item.cursor == "date" else window.total_seconds()
    _apply(item, _rebuilt(item.incremental, lag=lag, range_start="closed"))


def with_floor(item: Resource, first: date, zone: str) -> bool:
    """The very first load starts at `first` (the settings' start:), not at the resource's
    own initial value. False when the cursor can't take it (no initial value to copy)."""
    if item.cursor not in ("date", "timestamp") or item.incremental.initial_value is None:
        return False
    _apply(item, _rebuilt(item.incremental, initial_value=_value_like(item.incremental.initial_value, first, zone)))
    return True
