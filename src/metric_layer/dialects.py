"""SQL dialects: which MetricFlow renderer compiles metrics for a warehouse.

MetricFlow only compiles here. It is given a client that names the dialect and
refuses to run anything; the engine runs the SQL itself, through warehouse.py.
DuckDB is built; Snowflake is track P4's, which fills it in here so that it never
edits engine.py.
"""

from __future__ import annotations

from .files import ProjectError

DIALECTS = ("duckdb", "snowflake")


def renderer(dialect: str):
    """MetricFlow's SQL plan renderer for a dialect."""
    if dialect == "duckdb":
        from metricflow.sql.render.duckdb_renderer import DuckDbSqlPlanRenderer

        return DuckDbSqlPlanRenderer()
    if dialect == "snowflake":
        raise ProjectError("Compiling metrics for Snowflake isn't built yet in this branch.")
    raise ProjectError(f"ml doesn't know the SQL dialect {dialect}. It knows: {', '.join(DIALECTS)}.")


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


def compile_client(dialect: str):
    """The client MetricFlow is given: it names the dialect and runs nothing."""
    from metricflow.protocols.sql_client import SqlClient

    plan_renderer, engine_type = renderer(dialect), sql_engine(dialect)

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
