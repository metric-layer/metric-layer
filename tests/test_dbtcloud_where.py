"""dbt Cloud's writer of text values into where templates, metric_layer/dbtcloud/where.py
(contract Part 12, NEW-1.5's literal(), NEW-1.10's Filters tests): a quote is
doubled where the warehouse behind dbt Cloud doubles it and refused where it
escapes with a backslash; every value obeys literals.py's shared rules first
(Jinja delimiters, backslashes, line breaks, with their sentences), then this
writer's own: at most 500 characters and no control characters."""

from __future__ import annotations

import pytest
from conftest import JINJA_VALUES, SAFE_ODD_VALUES

from metric_layer.dbtcloud.where import dialect_name, literal
from metric_layer.files import ProjectError

DOUBLING = ("SNOWFLAKE", "POSTGRES", "REDSHIFT", "TRINO", "DUCKDB")
JINJA = "Values with {{ or {% can't be used as filters."
BACKSLASH = "Values with a backslash can't be used as filters."
LINE_BREAK = "Values with a line break can't be used as filters."
# Every character str.splitlines() splits on (checked below).
LINE_BREAKS = ("\n", "\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029")
NOT_A_VALUE = "{} can't be used as a filter value through dbt Cloud."


def refused(value: str, dialect: str | None) -> str:
    """literal()'s refusal, as its sentence."""
    with pytest.raises(ProjectError) as caught:
        literal(value, dialect)
    return str(caught.value)


@pytest.mark.parametrize("dialect", [spelled for name in DOUBLING for spelled in (name, name.lower(), name.title())])
def test_a_quote_is_doubled_where_the_warehouse_doubles_it(dialect):
    assert literal("O'Brien", dialect) == "'O''Brien'"
    assert literal("it's 'quoted'", dialect) == "'it''s ''quoted'''"
    assert literal("Aurora", dialect) == "'Aurora'"


@pytest.mark.parametrize(("dialect", "name"), (("BIGQUERY", "BigQuery"), ("bigquery", "BigQuery"),
                                               ("DATABRICKS", "Databricks"), ("Databricks", "Databricks")))
def test_a_quote_is_refused_where_the_warehouse_escapes_with_a_backslash(dialect, name):
    assert refused("O'Brien", dialect) == (f"Values with a quote, like O'Brien, can't be filtered on {name} "
                                           "through dbt Cloud yet.")
    long = "O'Brien and " + "x" * 100  # the sentence shows the first 40 characters
    assert refused(long, dialect) == (f"Values with a quote, like {long[:40]}, can't be filtered on {name} "
                                      "through dbt Cloud yet.")
    assert literal("Aurora", dialect) == "'Aurora'"  # without a quote, nothing to escape


def test_a_quote_on_a_warehouse_ml_doesnt_know():
    assert refused("O'Brien", "ORACLE") == ("Values with a quote, like O'Brien, can't be filtered on Oracle "
                                            "through dbt Cloud yet.")
    for dialect in ("", None):
        assert refused("O'Brien", dialect) == ("Values with a quote, like O'Brien, can't be filtered on "
                                               "an unknown warehouse through dbt Cloud yet.")


@pytest.mark.parametrize("dialect", ("SNOWFLAKE", "BIGQUERY"))
def test_a_backslash_is_refused(dialect):
    for value in ("a\\b", "\\", "O\\'Brien"):
        assert refused(value, dialect) == BACKSLASH


def test_the_line_breaks_are_every_one_splitlines_knows():
    assert {chr(code) for code in range(0x10000) if len(f"a{chr(code)}b".splitlines()) == 2} == set(LINE_BREAKS)


@pytest.mark.parametrize("dialect", ("SNOWFLAKE", "BIGQUERY"))
@pytest.mark.parametrize("line_break", LINE_BREAKS, ids=[f"U+{ord(ch):04X}" for ch in LINE_BREAKS])
def test_each_line_break_is_refused(line_break, dialect):
    assert refused(f"Aurora{line_break}Bolt", dialect) == LINE_BREAK
    assert refused(line_break, dialect) == LINE_BREAK


@pytest.mark.parametrize("dialect", ("SNOWFLAKE", "DUCKDB", "BIGQUERY"))
@pytest.mark.parametrize("value", JINJA_VALUES)
def test_template_delimiters_are_refused(value, dialect):
    assert refused(value, dialect) == JINJA


@pytest.mark.parametrize(("value", "sentence"), (
    ("\x01", "'\\x01' can't be used as a filter value through dbt Cloud."),
    ("a\x00b", "'a\\x00b' can't be used as a filter value through dbt Cloud."),
    ("tab\there", "'tab\\there' can't be used as a filter value through dbt Cloud."),
    ("unit\x1fseparator", "'unit\\x1fseparator' can't be used as a filter value through dbt Cloud."),
    ("O'Brien\x1b", "\"O'Brien\\x1b\" can't be used as a filter value through dbt Cloud."),
), ids=("x01", "x00", "tab", "x1f", "quote-x1b"))
def test_control_characters_are_refused(value, sentence):
    for dialect in ("SNOWFLAKE", "BIGQUERY"):
        assert refused(value, dialect) == sentence


def test_at_most_500_characters():
    assert literal("x" * 500, "SNOWFLAKE") == "'" + "x" * 500 + "'"
    assert literal("é" * 500, "SNOWFLAKE") == "'" + "é" * 500 + "'"  # characters, not bytes
    assert literal("O'" + "x" * 498, "SNOWFLAKE") == "'O''" + "x" * 498 + "'"
    assert refused("x" * 501, "SNOWFLAKE") == "'" + "x" * 40 + "' can't be used as a filter value through dbt Cloud."
    assert refused("y" * 5000, "DUCKDB") == NOT_A_VALUE.format("'" + "y" * 40 + "'")


def test_the_shared_rules_come_first():
    assert refused("O'Brien {{ x }}", "BIGQUERY") == JINJA
    assert refused("x" * 600 + "\\", "SNOWFLAKE") == BACKSLASH
    assert refused("\x01\n", "SNOWFLAKE") == LINE_BREAK
    # then the length and control characters, before the quote
    assert refused("O'" + "x" * 600, "BIGQUERY") == NOT_A_VALUE.format("\"O'" + "x" * 38 + "\"")


@pytest.mark.parametrize("value", SAFE_ODD_VALUES)
def test_safe_odd_values_pass_on_snowflake(value):
    assert literal(value, "SNOWFLAKE") == "'" + value.replace("'", "''") + "'"


def test_safe_odd_values_as_written():
    assert [literal(value, "SNOWFLAKE") for value in SAFE_ODD_VALUES] == ["'O''Brien'", "'50% off'", "'#1 brand'",
                                                                          "'a } b { c'"]
    # without a quote they pass on BigQuery too
    assert [literal(value, "BIGQUERY") for value in SAFE_ODD_VALUES if "'" not in value] == ["'50% off'",
                                                                                            "'#1 brand'",
                                                                                            "'a } b { c'"]


def test_dialect_names():
    assert [dialect_name(d) for d in ("SNOWFLAKE", "bigquery", "Databricks", "postgres", "REDSHIFT", "trino",
                                      "DUCKDB")] == ["Snowflake", "BigQuery", "Databricks", "Postgres", "Redshift",
                                                     "Trino", "DuckDB"]
    assert dialect_name("oracle") == "Oracle"
    assert dialect_name(None) == dialect_name("") == "an unknown warehouse"
