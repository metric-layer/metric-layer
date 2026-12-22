{#- The day count is worked out here, in Jinja, from the same ml_today variable
    the ml_today() macro reads (a string from ml build, or a date or timestamp when
    plain dbt is given one in YAML): dbt.date_spine would run a query while compiling, which
    needs a connection to the warehouse. -#}
{%- set first = modules.datetime.date(2020, 1, 1) -%}
{%- set today = modules.datetime.date.fromisoformat((var("ml_today", modules.datetime.date.today().isoformat()) | string)[:10]) -%}
{%- set days = (today - first).days + 366 -%}
-- MetricFlow time spine: a dense daily calendar MetricFlow uses to reason about
-- time grains (day/week/month/quarter/year), from 2020-01-01 to a year after
-- ml_today(), so any date filter resolves. dbt's cross-database macros make the
-- same file build on DuckDB and Snowflake. ml_fiscal_columns() (macros/ml_calendar.sql)
-- adds the first day of each day's fiscal month, quarter and year, from ml.yml's
-- calendar: (calendar months, quarters and years without one).
with calendar_days as (
    select cast({{ dbt.dateadd("day", "generated_number - 1", "cast('2020-01-01' as date)") }} as date) as date_day
    from ({{ dbt.generate_series(days) }}) as series
)
select date_day, {{ ml_fiscal_columns('date_day') }}
from calendar_days
