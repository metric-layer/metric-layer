"""How ml writes text values into dbt Cloud's where templates (contract Part 12,
NEW-1.5).

ml writes every where template sent to dbt Cloud itself: names come from the
synced snapshot and match DIMENSION_NAME, the template text is fixed
(`{{ Dimension('brand__name') }} in ('Aurora', 'Bolt')`), and every text value goes
through literal() here. dbt Cloud renders the same templates on its side, so a
value obeys the shared rules first (literals.check_value: Jinja delimiters,
backslashes, line breaks; 12.1.4 item 1), then this writer's own: at most 500
characters, no control characters, and a quote only where the warehouse behind
dbt Cloud escapes quotes by doubling them.
"""

from __future__ import annotations

from .. import literals
from ..files import ProjectError

# Warehouses whose SQL strings escape a quote by doubling it: 'O''Brien'. BigQuery
# and Databricks escape with backslashes, which literals refuses everywhere.
# DUCKDB is the fake server's (fake.py): dbt Cloud itself doesn't offer it.
DOUBLED_QUOTES = {"SNOWFLAKE", "POSTGRES", "REDSHIFT", "TRINO", "DUCKDB"}
MAX_VALUE = 500
NAMES = {"BIGQUERY": "BigQuery", "DATABRICKS": "Databricks", "SNOWFLAKE": "Snowflake", "POSTGRES": "Postgres",
         "REDSHIFT": "Redshift", "TRINO": "Trino", "DUCKDB": "DuckDB"}


def dialect_name(dialect: str | None) -> str:
    """The warehouse behind dbt Cloud as people write it: SNOWFLAKE -> Snowflake."""
    text = str(dialect or "").upper()
    return NAMES.get(text) or (text.title() if text else "an unknown warehouse")


def literal(value: str, dialect: str) -> str:
    """`value` as a quoted SQL string for the warehouse behind dbt Cloud."""
    value = str(value)
    literals.check_value(value)
    if len(value) > MAX_VALUE or any(ord(ch) < 32 for ch in value):
        raise ProjectError(f"{value[:40]!r} can't be used as a filter value through dbt Cloud.")
    if "'" in value and str(dialect or "").upper() not in DOUBLED_QUOTES:
        raise ProjectError(f"Values with a quote, like {value[:40]}, can't be filtered on "
                           f"{dialect_name(dialect)} through dbt Cloud yet.")
    return "'" + value.replace("'", "''") + "'"
