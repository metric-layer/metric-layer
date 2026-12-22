"""Data checks on what a load brought (contract Part 11, D22.2 and D22.5; track PP-ingest).

Each check in ingestion/<source>.yml becomes one `select count(*)` over the source's
raw table, with quoted identifiers (dlt's snake_case names) and bound values; an
`expression` is the file's own condition, wrapped as `where not (<expression>)`.
`ml ingest` runs them in its child process right after a source's load and before
the new data replaces the old (DuckDB: in the copy of data/raw.duckdb). An error-level
failure fails the source, so nothing changes; a warning is printed and recorded.

The checks reach the database through a `Target`-agnostic adapter (`Tables`), so the
same code runs on DuckDB and on Snowflake.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Protocol, Sequence

from .files import suggestion
from .ingest_settings import Check, SourceSettings

__all__ = ["CheckResult", "Tables", "check_line", "compile_check", "run_checks"]


class Tables(Protocol):
    """What the checks need from the database the source was loaded into."""

    placeholder: str  # "?" (DuckDB) or "%s" (Snowflake)

    def columns(self, table: str) -> list[str] | None:
        """The table's columns, or None when the source has no such table."""

    def table(self, table: str) -> str:
        """The source's table, qualified and quoted."""

    def other_table(self, source: str, table: str) -> str | None:
        """Another source's raw table, qualified and quoted, or None when it doesn't exist."""

    def other_columns(self, source: str, table: str) -> list[str] | None:
        ...

    def column(self, name: str) -> str:
        """A column name, quoted."""

    def count(self, sql: str, params: Sequence[object]) -> int:
        ...


@dataclass(frozen=True)
class CheckResult:
    check: Check
    passed: bool
    message: str  # "rates.rate has 2 rows below 0"

    @property
    def warning(self) -> bool:
        return not self.passed and self.check.severity == "warn"


class SettingsMistake(Exception):
    """A check that names a table or column the data doesn't have: the file's mistake,
    with its line."""

    def __init__(self, file: str, line: int, message: str):
        super().__init__(f"{file}, line {line}\n{message}")
        self.file, self.line, self.message = file, line, message


def _plural(count: int, word: str) -> str:
    return f"{count:,} {word}{'' if count == 1 else 's'}"


def _shown(values: Sequence[object], limit: int = 5) -> str:
    shown = ", ".join(str(v) for v in values[:limit])
    return shown + (f" and {len(values) - limit} more" if len(values) > limit else "")


def compile_check(check: Check, tables: Tables) -> tuple[str, list[object]]:
    """The check as one `select count(*)` and its bound values. For min_rows the count
    is the table's rows; for every other kind it counts what fails."""
    table, column, mark = tables.table(check.table), tables.column, tables.placeholder
    value = check.value
    if check.kind == "not_null":
        condition = " or ".join(f"{column(c)} is null" for c in value)
        return f"select count(*) from {table} where {condition}", []
    if check.kind == "unique":
        key = ", ".join(column(c) for c in value)
        return (f"select count(*) from (select {key} from {table} group by {key} having count(*) > 1) as ml_keys", [])
    if check.kind == "accepted_values":
        marks = ", ".join(mark for _ in value["values"])
        return (f"select count(*) from {table} where {column(value['column'])} is not null "
                f"and {column(value['column'])} not in ({marks})", list(value["values"]))
    if check.kind == "range":
        parts, params = [], []
        if "min" in value:
            parts.append(f"{column(value['column'])} < {mark}")
            params.append(value["min"])
        if "max" in value:
            parts.append(f"{column(value['column'])} > {mark}")
            params.append(value["max"])
        return f"select count(*) from {table} where {' or '.join(parts)}", params
    if check.kind == "min_rows":
        return f"select count(*) from {table}", []
    if check.kind == "relationship":
        source, other, other_column = value["to"].split(".")
        target = tables.other_table(source, other)
        return (f"select count(*) from {table} where {column(value['column'])} is not null "
                f"and {column(value['column'])} not in (select {column(other_column)} from {target} "
                f"where {column(other_column)} is not null)", [])
    if check.kind == "expression":
        return f"select count(*) from {table} where not ({value})", []
    raise ValueError(f"{check.kind} has no SQL")  # min_new_rows is counted by the load itself


def _validate(check: Check, settings: SourceSettings, tables: Tables) -> None:
    file = settings.file or f"ingestion/{settings.source}.yml"
    known = tables.columns(check.table)
    if known is None:
        raise SettingsMistake(file, check.line, f"{settings.source} has no table {check.table}."
                                                f"{suggestion(check.table, _all_tables(tables))}")
    named = list(check.value) if check.kind in ("not_null", "unique") else (
        [check.value["column"]] if isinstance(check.value, dict) and "column" in check.value else [])
    for name in named:
        if name not in known:
            raise SettingsMistake(file, check.line, f"{check.table} has no column {name}.{suggestion(name, known)}")
    if check.kind == "relationship":
        source, other, other_column = check.value["to"].split(".")
        columns = tables.other_columns(source, other)
        if columns is None:
            raise SettingsMistake(file, check.line, f"No raw table {source}.{other} for {check.value['to']}: "
                                                    f"ingest {source} first, or fix the name.")
        if other_column not in columns:
            raise SettingsMistake(file, check.line, f"{source}.{other} has no column {other_column}."
                                                    f"{suggestion(other_column, columns)}")


def _all_tables(tables: Tables) -> list[str]:
    names = getattr(tables, "names", None)
    return list(names()) if callable(names) else []


def _message(check: Check, count: int) -> str:
    value, table = check.value, check.table
    if check.kind == "not_null":
        what = f"no {value[0]}" if len(value) == 1 else f"a null in {', '.join(value)}"
        return f"{table} has {_plural(count, 'row')} with {what}"
    if check.kind == "unique":
        key = value[0] if len(value) == 1 else f"({', '.join(value)})"
        return f"{table} has {_plural(count, key + ' value')} that appear more than once" if len(value) == 1 else (
            f"{table} has {_plural(count, 'key')} {key} that appear more than once")
    if check.kind == "accepted_values":
        return f"{table}.{value['column']} has {_plural(count, 'row')} outside {_shown(value['values'])}"
    if check.kind == "range":
        where = (f"outside {value['min']} to {value['max']}" if "min" in value and "max" in value
                 else f"below {value['min']}" if "min" in value else f"above {value['max']}")
        return f"{table}.{value['column']} has {_plural(count, 'row')} {where}"
    if check.kind == "min_rows":
        return f"{table} has {_plural(count, 'row')}, fewer than {value:,}"
    if check.kind == "min_new_rows":
        return f"{table}: {_plural(count, 'new row')} (min_new_rows {value:,})"
    if check.kind == "relationship":
        return f"{table}.{value['column']} has {_plural(count, 'value')} missing from {value['to']}"
    return f"{table} has {_plural(count, 'row')} where {value} isn't true"


def run_checks(settings: SourceSettings, tables: Tables, new_rows: dict[str, int],
               log: Callable[[str], None] = lambda line: None,
               skip_missing_others: bool = False) -> list[CheckResult]:
    """Every check of the source, in the file's order. Raises SettingsMistake for a
    check naming a table or column that doesn't exist. With skip_missing_others (a
    --dev store holds only the sources being tried), a relationship to another source's
    table that isn't there is a warning instead."""
    results = []
    for check in settings.checks:
        if skip_missing_others and check.kind == "relationship":
            source, other, _ = check.value["to"].split(".")
            if tables.other_columns(source, other) is None:
                warning = Check(check.table, check.kind, check.value, "warn", check.name, check.line)
                results.append(CheckResult(warning, False, f"{check.table}: relationship to {check.value['to']} "
                                                           f"not checked: this trial store has no {source} data"))
                continue
        _validate(check, settings, tables)
        if check.kind == "min_new_rows":
            count = new_rows.get(check.table, 0)
            passed = count >= check.value
        else:
            sql, params = compile_check(check, tables)
            log(f"check {check.describe()} on {check.table}: {sql}")
            count = tables.count(sql, params)
            passed = count >= check.value if check.kind == "min_rows" else count == 0
        results.append(CheckResult(check, passed, "" if passed else _message(check, count)))
    return results


def check_line(result: CheckResult, file: str | None) -> str:
    """`rates.rate has 2 rows below 0 (range, ingestion/exchange_rates.yml, line 14)`."""
    where = f"{file}, line {result.check.line}" if file else f"line {result.check.line}"
    return f"{result.message} ({result.check.describe()}, {where})"
