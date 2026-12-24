{#- Hours from 2020-01-01 to a year after ml_today(), worked out here as the daily
    spine does: dbt.date_spine would run a query while compiling. -#}
{%- set first = modules.datetime.date(2020, 1, 1) -%}
{%- set today = modules.datetime.date.fromisoformat((var("ml_today", modules.datetime.date.today().isoformat()) | string)[:10]) -%}
{%- set hours = ((today - first).days + 366) * 24 -%}
{%- set zone = var("ml_timezone", "UTC") | replace("'", "") -%}
{%- set tz_type = 'timestamp_tz' if target.type == 'snowflake' else 'timestamptz' -%}
{%- set at = dbt.dateadd("hour", "generated_number - 1", "cast('2020-01-01T00:00:00Z' as " ~ tz_type ~ ")") -%}
-- MetricFlow's hourly time spine (Part 11, D11.9): running totals and offsets by hour
-- need one. Its hours are instants, like fct_transactions', so a fall-back night has
-- both 01:00s and a spring-forward night no 02:00. On Snowflake each hour carries the
-- project zone's offset, which Snowflake truncates by.
select {% if target.type == 'snowflake' %}convert_timezone('{{ zone }}', {{ at }}){% else %}{{ at }}{% endif %} as ts_hour
from ({{ dbt.generate_series(hours) }}) as series
