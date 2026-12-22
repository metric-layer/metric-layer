-- Where dbt snapshots are stored: with the raw data, outside builds, because each ml build
-- replaces the warehouse (docs/dbt-steps.md). ml snapshot takes them; builds never do.
--
--   DuckDB:    the attached raw store, data/raw.duckdb (schema main_snapshots)
--   Snowflake: <SCHEMA>_SNAPSHOTS, which builds never replace
--
-- pipeline/dbt_project.yml already stores every snapshot there, so a snapshot in YAML needs
-- no database or schema. A snapshot written in SQL can pass these two macros to its config
-- call, as database=ml_snapshot_database() and schema=ml_snapshot_schema().
--
-- dbt adds the target's schema to a custom one: "snapshots" becomes main_snapshots on DuckDB
-- and <SCHEMA>_SNAPSHOTS on Snowflake.

{% macro ml_snapshot_database() -%}
  {%- if target.type == 'duckdb' -%}raw{%- else -%}{{ target.database }}{%- endif -%}
{%- endmacro %}

{% macro ml_snapshot_schema() -%}snapshots{%- endmacro %}
