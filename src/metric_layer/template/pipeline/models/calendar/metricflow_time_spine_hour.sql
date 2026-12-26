-- One row per hour, 2020 to 2035, for metrics stored by the hour: payments are. Each row is an
-- instant, so the days the clocks change have 23 and 25. Snowflake cuts hours by the offset each
-- row carries, so there it carries the project's time zone.
{% set type = 'timestamp_tz' if target.type == 'snowflake' else 'timestamptz' -%}
{% set hour = dbt.dateadd("hour", "generated_number - 1", "cast('2020-01-01T00:00:00Z' as " ~ type ~ ")") -%}
select
    {% if target.type == 'snowflake' -%}
    convert_timezone('{{ var("ml_timezone", "UTC") }}', {{ hour }}) as ts_hour
    {%- else -%}
    {{ hour }} as ts_hour
    {%- endif %}
from ({{ dbt.generate_series(5844 * 24) }}) as series
