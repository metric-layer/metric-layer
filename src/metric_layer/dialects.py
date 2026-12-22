"""SQL dialects: which MetricFlow renderer compiles metrics for a warehouse.

MetricFlow only compiles here. It is given a client that names the dialect and
refuses to run anything; the engine runs the SQL itself, through warehouse.py.

The SQL for a dialect also needs the manifest dbt wrote for that warehouse:
MetricFlow takes every table name from it (`"warehouse"."main"."fct_marketing"` on
DuckDB, `ANALYTICS.ML_DEV.fct_marketing` on Snowflake), so ml builds the manifest
with dbt against the same target it serves.

Hours, minutes and seconds on DuckDB (Part 11, D11.6, V27): DATE_TRUNC cuts a
timestamptz on the session's clock, so the two 01:00 hours of a fall-back night
become one. TIME_BUCKET cuts the instant instead, on hours aligned to the project's
zone (a half-hour zone such as Asia/Kolkata moves them by its offset). A plain
timestamp is clock time already: it is cut on the clock, and its repeated hour
stays one, as the data can't tell the two apart. Snowflake's DATE_TRUNC keeps a
TIMESTAMP_TZ's own offset, so it needs nothing.

What differs on Snowflake (contract 2.9): DATEADD instead of INTERVAL arithmetic
in cumulative and offset metrics, dayofweekiso instead of isodow, and unquoted
names, which Snowflake folds to upper case (the warehouse lower-cases result
columns again, and sets WEEK_START=1 and the project's TIMEZONE on its sessions).
SQL that ml writes around MetricFlow's names those columns with `quote_alias`.
"""

from __future__ import annotations

from .files import ProjectError

DIALECTS = ("duckdb", "snowflake")


_BUCKETS = {"hour": "HOUR", "minute": "MINUTE", "second": "SECOND"}


def renderer(dialect: str, zone: str | None = None):
    """MetricFlow's SQL plan renderer for a dialect. On DuckDB, hours, minutes and
    seconds are cut with TIME_BUCKET, aligned to `zone` (the project's)."""
    if dialect == "duckdb":
        return _duckdb(zone)
    if dialect == "snowflake":
        from metricflow.sql.render.snowflake import SnowflakeSqlPlanRenderer

        return SnowflakeSqlPlanRenderer()
    raise ProjectError(f"ml doesn't know the SQL dialect {dialect}. It knows: {', '.join(DIALECTS)}.")


def _duckdb(zone: str | None):
    from metricflow.sql.render.duckdb_renderer import DuckDbSqlExpressionRenderer, DuckDbSqlPlanRenderer
    from metricflow.sql.render.expr_renderer import SqlExpressionRenderResult

    minutes = _minutes_past_the_hour(zone)

    class Expressions(DuckDbSqlExpressionRenderer):
        def visit_date_trunc_expr(self, node):  # noqa: D102 (MetricFlow's visitor)
            unit = _BUCKETS.get(node.time_granularity.value)
            if unit is None:
                return super().visit_date_trunc_expr(node)
            self._validate_granularity_for_engine(node.time_granularity)
            arg = self.render_sql_expr(node.arg)
            offset = ""
            if unit == "HOUR" and minutes:  # an instant's hours start at :30 UTC in Kolkata; clock time's at :00
                offset = f", INTERVAL (CASE WHEN typeof({arg.sql}) LIKE '%TIME ZONE%' THEN {minutes} ELSE 0 END) MINUTE"
            return SqlExpressionRenderResult(sql=f"TIME_BUCKET(INTERVAL 1 {unit}, {arg.sql}{offset})",
                                             bind_parameter_set=arg.bind_parameter_set)

    class Plans(DuckDbSqlPlanRenderer):
        EXPR_RENDERER = Expressions()

    return Plans()


def _minutes_past_the_hour(zone: str | None) -> int:
    """Where the zone's hours start, in minutes past a UTC hour: 30 in Asia/Kolkata
    (+05:30) and America/St_Johns (-03:30), 0 in most zones."""
    if not zone:
        return 0
    from datetime import datetime
    from zoneinfo import ZoneInfo

    offset = datetime.now(ZoneInfo(zone)).utcoffset()
    return int(offset.total_seconds() // 60) % 60 if offset is not None else 0


def sql_engine(dialect: str):
    from metricflow.protocols.sql_client import SqlEngine

    if dialect == "duckdb":
        return SqlEngine.DUCKDB
    if dialect == "snowflake":
        return SqlEngine.SNOWFLAKE
    raise ProjectError(f"ml doesn't know the SQL dialect {dialect}. It knows: {', '.join(DIALECTS)}.")


def quote_alias(name: str, dialect: str) -> str:
    """A column of MetricFlow's SQL, quoted as the warehouse spells it. MetricFlow
    writes its aliases unquoted, which Snowflake folds to upper case (brand__name is
    BRAND__NAME there) and DuckDB keeps as written. The name must match the linear
    name pattern, so the quotes hold nothing but the name."""
    from .planner import is_name

    if not is_name(name):
        raise ProjectError(f"{str(name)[:80]!r} isn't a column name ml writes.")
    if dialect == "duckdb":
        return '"' + name + '"'
    if dialect == "snowflake":
        return '"' + name.upper() + '"'
    raise ProjectError(f"ml doesn't know the SQL dialect {dialect}. It knows: {', '.join(DIALECTS)}.")


def compile_client(dialect: str, zone: str | None = None):
    """The client MetricFlow is given: it names the dialect and runs nothing."""
    from metricflow.protocols.sql_client import SqlClient

    plan_renderer, engine_type = renderer(dialect, zone), sql_engine(dialect)

    class CompileOnly(SqlClient):
        @property
        def sql_engine_type(self):
            return engine_type

        @property
        def sql_plan_renderer(self):
            return plan_renderer

        def query(self, *args, **kwargs):
            raise NotImplementedError("the engine runs SQL itself")

        execute = dry_run = render_bind_parameter_key = query

        def close(self) -> None:
            pass

    return CompileOnly()
