{#- Hours from 2020-01-01 to a year after ml_today(), worked out here as the daily
    spine does: dbt.date_spine would run a query while compiling. -#}
{%- set first = modules.datetime.date(2020, 1, 1) -%}
{%- set today = modules.datetime.date.fromisoformat((var("ml_today", modules.datetime.date.today().isoformat()) | string)[:10]) -%}
{%- set hours = ((today - first).days + 366) * 24 -%}
-- MetricFlow's hourly time spine (Part 11, D11.9): cumulative and offset metrics by
-- hour need one. Clock hours, like the daily spine's days.
select cast({{ dbt.dateadd("hour", "generated_number - 1", "cast('2020-01-01 00:00:00' as " ~ dbt.type_timestamp() ~ ")") }} as {{ dbt.type_timestamp() }}) as ts_hour
from ({{ dbt.generate_series(hours) }}) as series
