-- Where dbt snapshots are stored: with the raw data, outside builds, because each ml build
-- replaces the warehouse (docs/dbt-steps.md). ml snapshot takes them; builds never do.
--
--   DuckDB:    the attached raw store, data/raw.duckdb (schema main_snapshots)
--   Snowflake: <SCHEMA>_SNAPSHOTS, which builds never replace
--
-- pipeline/dbt_project.yml already stores every snapshot there, so a snapshot in YAML needs
-- no database or schema. A snapshot written in SQL can pass these two macros to its config
-- call, as database=ml_snapshot_database() and target_schema=ml_snapshot_schema().
--
-- The schema is named from the var ml_schema, which an all-or-nothing Snowflake build sets to
-- the schema it swaps into place, else from the target's schema; as a target_schema, dbt
-- uses it as it is.

{% macro ml_snapshot_database() -%}
  {%- if target.type == 'duckdb' -%}raw{%- else -%}{{ target.database }}{%- endif -%}
{%- endmacro %}

{% macro ml_snapshot_schema() -%}{{ var('ml_schema', target.schema) }}_snapshots{%- endmacro %}
