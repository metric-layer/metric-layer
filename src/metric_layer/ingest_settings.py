"""A source's settings: the optional ingestion/<source>.yml next to ingestion/<source>.py
(contract Part 11, D22.2; track PP-ingest).

```yaml
version: 1
start: -400d          # the history floor of the very first load (a date, or -<n>d)
lookback: 3d          # re-read the last 3 days on every load (<n>d, or <n>h for a timestamp cursor)
schema: evolve        # or freeze: refuse new tables, new columns, changed types
freshness: {column: date, warn_after: 4d, error_after: 7d}
checks:               # run on the new data before it replaces the old
  - table: rates
    not_null: [date, base, quote, rate]
```

Every key is optional and every mistake names the file and the line. Other tracks add
keys with `register_keys` (Part 12, 12.5.3: lake sources), so this file never changes
for them. Reading a settings file runs no code and opens no database.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Callable, Mapping, Sequence

from .files import FileError, ProjectError, check_keys, items, line_of, load_yaml, plain, suggestion

if TYPE_CHECKING:
    from .project import Project

__all__ = [
    "CHECK_KINDS", "Check", "Freshness", "SourceSettings", "duration_text", "load", "register_keys", "settings_path",
]

KEYS = ("version", "start", "lookback", "schema", "freshness", "checks")
CHECK_KINDS = (
    "not_null", "unique", "accepted_values", "range", "min_rows", "min_new_rows", "relationship", "expression",
)
CHECK_KEYS = ("table", "severity", "name", *CHECK_KINDS)
FRESHNESS_KEYS = ("column", "warn_after", "error_after")
SEVERITIES = ("error", "warn")
# dlt's snake_case names: what a table or column of ingested data is called.
IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,127}\Z")
RELATIONSHIP = re.compile(r"^([a-z][a-z0-9_]*)\.([a-z_][a-z0-9_]*)\.([a-z_][a-z0-9_]*)\Z")
DURATION = re.compile(r"^([1-9][0-9]{0,4})([mhd])\Z")
RELATIVE_START = re.compile(r"^-([1-9][0-9]{0,4})d\Z")
UNITS = {"m": timedelta(minutes=1), "h": timedelta(hours=1), "d": timedelta(days=1)}
UNIT_WORDS = {"m": "minute", "h": "hour", "d": "day"}
MAX_LOOKBACK = timedelta(days=90)
MIN_LOOKBACK = timedelta(hours=1)
MAX_EXPRESSION = 2000  # characters


@dataclass(frozen=True)
class Check:
    """One rule on the new data. `value` is the kind's value, as the file gives it."""

    table: str
    kind: str
    value: object
    severity: str  # "error" or "warn"
    name: str | None
    line: int

    def describe(self) -> str:
        """`range, ingestion/exchange_rates.yml, line 14`, for messages."""
        return self.name or self.kind


@dataclass(frozen=True)
class Freshness:
    column: str  # a date or timestamp column, or loaded_at (when ml loaded the rows)
    warn_after: timedelta | None
    error_after: timedelta | None
    warn_text: str | None  # as written, for build.json: "4d"
    error_text: str | None
    line: int


@dataclass(frozen=True)
class SourceSettings:
    source: str
    file: str | None = None  # "ingestion/exchange_rates.yml", or None when the source has none
    start: date | None = None  # the history floor, resolved against today
    start_text: str | None = None  # as written: "-400d" or "2025-01-01"
    lookback: timedelta | None = None
    lookback_text: str | None = None
    schema: str = "evolve"
    freshness: Freshness | None = None
    checks: tuple[Check, ...] = ()
    extra: Mapping[str, object] = field(default_factory=dict)  # registered keys -> their parsed values
    lines: Mapping[str, int] = field(default_factory=dict)  # key -> line

    def line(self, key: str) -> int:
        return self.lines.get(key, 1)


@dataclass(frozen=True)
class _Keys:
    keys: tuple[str, ...]
    parse: Callable[[str, object, str, int], object]  # (key, value, file, line) -> parsed value; FileError on a mistake
    check: Callable[[SourceSettings], None] | None


_registered: list[_Keys] = []


def register_keys(keys: Sequence[str], parse: Callable[[str, object, str, int], object],
                  check: Callable[[SourceSettings], None] | None = None) -> None:
    """Adds top-level keys to ingestion/<source>.yml (Part 12, 12.5.3). `parse(key,
    value, file, line)` turns a key's YAML value into what `SourceSettings.extra[key]`
    holds, raising FileError for a mistake; `check(settings)` then sees the whole
    file (keys that only make sense together). A key is registered once."""
    taken = set(KEYS) | {key for entry in _registered for key in entry.keys}
    clash = [key for key in keys if key in taken]
    if clash:
        raise ValueError(f"{clash[0]} is already a setting of ingestion/<source>.yml.")
    _registered.append(_Keys(tuple(keys), parse, check))


def registrant_modules() -> set[str]:
    """Modules that registered keys: ml ingest's child imports them too."""
    found = set()
    for entry in _registered:
        found.add(entry.parse.__module__)
        if entry.check is not None:
            found.add(entry.check.__module__)
    return found


def settings_path(project: Project, source: str):
    return project.ingestion / f"{source}.yml"


def load(project: Project, source: str, today: date | None = None) -> SourceSettings:
    """The settings of one source; defaults when it has no file."""
    path = settings_path(project, source)
    if not path.is_file():
        return SourceSettings(source)
    file = path.relative_to(project.root).as_posix()
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        raise FileError(file, 1, "This file isn't UTF-8 text. Save it as UTF-8.") from None
    except OSError as error:
        raise ProjectError(f"{file} can't be read: {error.strerror or error}.") from None
    return parse(text, source, file, today or project.today())


def parse(text: str, source: str, file: str, today: date) -> SourceSettings:
    """Reads one settings file's text (`file` is what errors call it)."""
    from .ingest import load_kinds

    load_kinds()  # Part 12's kinds register their keys (lake:, tables:) before any file is read
    _refuse_duplicates(text, file)
    raw = load_yaml(text, file)
    if raw is None:
        return SourceSettings(source, file)
    if isinstance(raw, dict):  # a key left empty (lookback:) is a key not set
        raw = {key: value for key, value in raw.items() if value is not None or key.startswith("__")}
    if not isinstance(raw, dict):
        raise FileError(file, 1, f"{file} holds settings: key: value lines, like lookback: 3d.")
    lines = raw.get("__lines__", {})

    def fail(key: str, message: str):
        raise FileError(file, lines.get(key, 1), message)

    extra_keys = {key: entry for entry in _registered for key in entry.keys}
    check_keys(raw, (*KEYS, *extra_keys), fail)
    if raw.get("version", 1) != 1:
        fail("version", "version must be 1.")

    start, start_text = _start(raw.get("start"), today, fail) if "start" in raw else (None, None)
    lookback = lookback_text = None
    if "lookback" in raw:
        lookback_text = str(raw["lookback"])
        lookback = _duration(raw["lookback"], "lookback", fail, units="hd")
        if not MIN_LOOKBACK <= lookback <= MAX_LOOKBACK:
            fail("lookback", "lookback must be between 1 hour and 90 days, like 3d or 12h.")
    schema = raw.get("schema", "evolve")
    if schema not in ("evolve", "freeze"):
        fail("schema", f"schema must be evolve or freeze, not {schema}.{suggestion(str(schema), ['evolve', 'freeze'])}")
    freshness = _freshness(raw["freshness"], file, lines.get("freshness", 1)) if "freshness" in raw else None
    checks = _checks(raw["checks"], file, lines.get("checks", 1)) if "checks" in raw else ()
    extra = {}
    for key, value in items(raw):
        if key in extra_keys:
            extra[key] = extra_keys[key].parse(key, plain(value), file, lines.get(key, 1))
    settings = SourceSettings(
        source=source, file=file, start=start, start_text=start_text, lookback=lookback, lookback_text=lookback_text,
        schema=schema, freshness=freshness, checks=tuple(checks), extra=extra, lines=dict(lines),
    )
    for entry in _registered:
        if entry.check is not None and any(key in raw for key in entry.keys):
            entry.check(settings)
    return settings


def _refuse_duplicates(text: str, file: str) -> None:
    """A key given twice would silently drop the first (two checks: blocks, say)."""
    import yaml

    from .files import LineLoader

    try:
        loader = LineLoader(text)
        try:
            root = loader.get_single_node()
        finally:
            loader.dispose()
    except yaml.YAMLError:
        return  # load_yaml reports it, with its line
    stack = [root] if root is not None else []
    while stack:
        node = stack.pop()
        if isinstance(node, yaml.MappingNode):
            seen: dict = {}
            for key, value in node.value:
                if isinstance(key, yaml.ScalarNode):
                    line = key.start_mark.line + 1
                    if key.value in seen:
                        raise FileError(file, line, f"Duplicate key {key.value} on lines {seen[key.value]} and {line}.")
                    seen[key.value] = line
                stack.append(value)
        elif isinstance(node, yaml.SequenceNode):
            stack.extend(node.value)


def _start(value: object, today: date, fail) -> tuple[date, str]:
    if isinstance(value, datetime):
        return value.date(), value.date().isoformat()
    if isinstance(value, date):
        return value, value.isoformat()
    text = str(value).strip()
    relative = RELATIVE_START.match(text)
    if relative:
        return today - timedelta(days=int(relative.group(1))), text
    try:
        return date.fromisoformat(text), text
    except ValueError:
        fail("start", f"start must be a date like 2025-01-01, or a number of days back like -400d, not {text}.")


def _duration(value: object, key: str, fail, units: str = "mhd") -> timedelta:
    text = str(value).strip()
    match = DURATION.match(text)
    if not match or match.group(2) not in units:
        example = {"hd": "3d or 12h", "mhd": "30m, 12h or 4d"}[units]
        fail(key, f"{key} must be a number of {_unit_list(units)}, like {example}, not {text}.")
    return int(match.group(1)) * UNITS[match.group(2)]


def parse_lookback(text: str, what: str = "lookback") -> timedelta:
    """A lookback window from text like 7d or 12h (1 hour to 90 days); ProjectError otherwise."""
    def fail(key: str, message: str):
        raise ProjectError(message)

    window = _duration(text, what, fail, units="hd")
    if not MIN_LOOKBACK <= window <= MAX_LOOKBACK:
        raise ProjectError(f"{what} must be between 1 hour and 90 days, like 3d or 12h.")
    return window


def _unit_list(units: str) -> str:
    words = [UNIT_WORDS[unit] + "s" for unit in units]
    return " or ".join([", ".join(words[:-1]), words[-1]]) if len(words) > 2 else " or ".join(words)


def age_text(delta: timedelta) -> str:
    """How old something is, in its largest unit: 5 days, 3 hours, 12 minutes."""
    seconds = max(int(delta.total_seconds()), 0)
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds >= size:
            count = seconds // size
            return f"{count} {unit}{'' if count == 1 else 's'}"
    return "less than a minute"


def duration_text(delta: timedelta) -> str:
    """3 days, 12 hours, 30 minutes."""
    seconds = int(delta.total_seconds())
    for unit, size in (("day", 86400), ("hour", 3600), ("minute", 60)):
        if seconds % size == 0:
            count = seconds // size
            return f"{count} {unit}{'' if count == 1 else 's'}"
    return f"{seconds} seconds"


def _freshness(raw: object, file: str, line: int) -> Freshness:
    if not isinstance(raw, dict):
        raise FileError(file, line, "freshness is a mapping: column, warn_after and error_after.")
    lines = raw.get("__lines__", {})

    def fail(key: str, message: str):
        raise FileError(file, lines.get(key, line), message)

    check_keys(raw, FRESHNESS_KEYS, fail)
    column = raw.get("column")
    if not isinstance(column, str) or not IDENTIFIER.match(column):
        fail("column", "freshness needs a column: a date or timestamp column of the source's data, or loaded_at.")
    warn = _duration(raw["warn_after"], "warn_after", fail) if "warn_after" in raw else None
    error = _duration(raw["error_after"], "error_after", fail) if "error_after" in raw else None
    if warn is None and error is None:
        fail("column", "freshness needs warn_after, error_after or both, like warn_after: 4d.")
    if warn is not None and error is not None and error < warn:
        fail("error_after", "error_after must be at least warn_after.")
    return Freshness(column, warn, error, str(raw["warn_after"]) if warn else None,
                     str(raw["error_after"]) if error else None, line_of(raw, None, line))


def _checks(raw: object, file: str, line: int) -> list[Check]:
    if not isinstance(raw, list):
        raise FileError(file, line, "checks is a list: each item names a table and one check, like - table: rates.")
    return [_check(item, file, line) for item in raw]


def _check(item: object, file: str, list_line: int) -> Check:
    if not isinstance(item, dict):
        raise FileError(file, list_line, "Each check is a mapping with a table and one check, like not_null: [date].")
    line = line_of(item, None, list_line)
    lines = item.get("__lines__", {})

    def fail(key: str, message: str):
        raise FileError(file, lines.get(key, line), message)

    check_keys(item, CHECK_KEYS, fail)
    table = item.get("table")
    if not isinstance(table, str) or not IDENTIFIER.match(table):
        fail("table", "Each check needs the table it checks, like table: rates.")
    kinds = [key for key, _ in items(item) if key in CHECK_KINDS]
    if len(kinds) != 1:
        named = ", ".join(kinds) if kinds else "none"
        raise FileError(file, line, f"Each check has exactly one kind ({', '.join(CHECK_KINDS)}); this one has {named}.")
    kind = kinds[0]
    severity = item.get("severity", "error")
    if severity not in SEVERITIES:
        fail("severity", f"severity must be error or warn, not {severity}.")
    name = item.get("name")
    if name is not None and (not isinstance(name, str) or not name.strip() or "\n" in name):
        fail("name", "name is one line of text.")
    value = _check_value(kind, plain(item[kind]), lambda message: fail(kind, message))
    return Check(table, kind, value, severity, name, lines.get(kind, line))


def _columns(value: object, fail) -> list[str]:
    columns = [value] if isinstance(value, str) else value
    if not isinstance(columns, list) or not columns or not all(isinstance(c, str) and IDENTIFIER.match(c) for c in columns):
        fail("Give a list of columns, like [date, quote].")
    return list(columns)


def _column(value: dict, fail) -> str:
    column = value.get("column")
    if not isinstance(column, str) or not IDENTIFIER.match(column):
        fail("Name the column, like column: rate.")
    return column


def _scalar(value: object) -> bool:
    return isinstance(value, (str, int, float, date, bool))


def _check_value(kind: str, value: object, fail) -> object:
    if kind in ("not_null", "unique"):
        return _columns(value, fail)
    if kind in ("min_rows", "min_new_rows"):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            fail(f"{kind} is a whole number of rows, like {kind}: 1.")
        return value
    if kind == "expression":
        if not isinstance(value, str) or not value.strip():
            fail("expression is one SQL condition, like rate > 0.")
        if ";" in value:
            fail("expression is one condition, without ;.")
        if len(value) > MAX_EXPRESSION:
            fail(f"expression is at most {MAX_EXPRESSION} characters.")
        return value.strip()
    if not isinstance(value, dict):
        fail({"accepted_values": "accepted_values is a mapping: column and values.",
              "range": "range is a mapping: column, and min, max or both.",
              "relationship": "relationship is a mapping: column and to: <source>.<table>.<column>."}[kind])
    if kind == "accepted_values":
        if set(value) - {"column", "values"}:
            fail(f"accepted_values takes column and values, not {sorted(set(value) - {'column', 'values'})[0]}.")
        values = value.get("values")
        if not isinstance(values, list) or not values or not all(_scalar(v) for v in values):
            fail("Give the accepted values as a list, like values: [USD].")
        if any(isinstance(v, bool) for v in values):
            fail("YAML reads yes, no, on, off, true and false as true or false: write such a value in quotes, "
                 "like values: ['NO'].")
        return {"column": _column(value, fail), "values": values}
    if kind == "range":
        if set(value) - {"column", "min", "max"}:
            fail(f"range takes column, min and max, not {sorted(set(value) - {'column', 'min', 'max'})[0]}.")
        bounds = {key: value[key] for key in ("min", "max") if value.get(key) is not None}
        if not bounds:
            fail("range needs min, max or both, like min: 0.")
        for key, bound in bounds.items():
            if isinstance(bound, bool) or not isinstance(bound, (int, float, date)):
                fail(f"{key} is a number or a date, without quotes, like {key}: 0 or {key}: 2025-01-01.")
        if len(bounds) == 2 and type(bounds["min"]) is not type(bounds["max"]) and not (
                isinstance(bounds["min"], (int, float)) and isinstance(bounds["max"], (int, float))):
            fail("min and max are both numbers or both dates.")
        if len(bounds) == 2 and bounds["min"] > bounds["max"]:
            fail("min is above max.")
        return {"column": _column(value, fail), **bounds}
    # relationship
    if set(value) - {"column", "to"}:
        fail(f"relationship takes column and to, not {sorted(set(value) - {'column', 'to'})[0]}.")
    target = value.get("to")
    if not isinstance(target, str) or not RELATIONSHIP.match(target):
        fail("to names a raw table's column: <source>.<table>.<column>, like to: currencies.codes.code.")
    return {"column": _column(value, fail), "to": target}


def check(project: Project) -> list[FileError]:
    """Every settings file's problems, for `ml check` (P5-rest): each file is read in
    full and its first mistake reported; a settings file whose source doesn't exist
    is one too. Opens no database and runs no source."""
    problems: list[FileError] = []
    folder = project.ingestion
    if not folder.is_dir():
        return problems
    from . import ingest

    try:
        known = {source.name for source in ingest.find_sources(project)}
    except ProjectError as error:  # a source file ml can't use: say that, not that every settings file is alone
        return [error if isinstance(error, FileError) else FileError("ingestion/", 1, str(error))]
    for path in sorted(folder.glob("*.yml")):
        if path.name.startswith((".", "_")):
            continue
        file = path.relative_to(project.root).as_posix()
        if path.stem not in known:
            problems.append(FileError(file, 1, f"{file} has no source: add ingestion/{path.stem}.py, "
                                               "or remove the file."))
            continue
        try:
            load(project, path.stem)
        except FileError as error:
            problems.append(error)
        except ProjectError as error:
            problems.append(FileError(file, 1, str(error)))
    return problems
