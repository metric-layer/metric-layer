"""The one writer of text values into filter templates (contract Part 12, 12.1.4
item 1; Part 11's rule 22).

MetricFlow renders a filter's whole where text through Jinja, so quoting alone
can't make a value safe: `{{ "%c"|format(39) }} or 1=1 or {{ "%c"|format(39) }}`
has no quote and no backslash and still renders as `'' or 1=1 or ''`. Every text
value written into a where template (2.4.4's filters, D13's operators, entity
filters, D13.5's metric conditions, the dbt Cloud writer) obeys check_value first,
and the MetricFlow engines write it with literal(). Complete in F0-seams-11, then
frozen. Imports nothing heavy.
"""

from __future__ import annotations

from .files import ProjectError

JINJA_MARKS = ("{{", "{%", "{#", "}}", "%}", "#}")
DOUBLED_QUOTES = {"duckdb", "snowflake", "postgres", "redshift", "trino"}
# Every character str.splitlines() splits on: MetricFlow re-indents a long where
# text with Jinja's indent, which changes the value (2.7.5; the f0-core review, G129).
LINE_BREAKS = frozenset("\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")
LINE_BREAK_REFUSED = "Values with a line break can't be used as filters."


def check_value(value: str) -> None:
    """The rules every text value obeys before it is written into a where template."""
    if any(mark in value for mark in JINJA_MARKS):
        raise ProjectError("Values with {{ or {% can't be used as filters.")
    if "\\" in value:  # 2.7.5: breaks Snowflake's quoting
        raise ProjectError("Values with a backslash can't be used as filters.")
    if any(ch in LINE_BREAKS for ch in value):
        raise ProjectError(LINE_BREAK_REFUSED)


def literal(value: str, dialect: str = "duckdb") -> str:
    """`value` as a quoted SQL string for `dialect`, quotes doubled: 'O''Brien'."""
    check_value(value)
    if "'" in value and dialect.lower() not in DOUBLED_QUOTES:
        raise ProjectError(f"Values with a quote, like {value[:40]}, can't be filtered on {dialect} yet.")
    return "'" + value.replace("'", "''") + "'"
