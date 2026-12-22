{#- The 28 days up to ml_today(), on the project's clock: ml build passes the zone as
    ml_timezone (plain dbt: UTC). Their first instant and their hours are worked out
    here, so the SQL only adds hours to one instant: 672 hours, one less or more when
    the clocks change inside the 28 days. -#}
{%- set zone = modules.pytz.timezone(var("ml_timezone", "UTC")) -%}
{%- set today = modules.datetime.date.fromisoformat((var("ml_today", modules.datetime.date.today().isoformat()) | string)[:10]) -%}
{%- set first_day = today - modules.datetime.timedelta(days=27) -%}
{%- set after_day = today + modules.datetime.timedelta(days=1) -%}
{%- set first = zone.localize(modules.datetime.datetime(first_day.year, first_day.month, first_day.day)) -%}
{%- set after = zone.localize(modules.datetime.datetime(after_day.year, after_day.month, after_day.day)) -%}
{%- set hours = ((after - first).total_seconds() // 3600) | int -%}
{%- set tz_type = 'timestamp_tz' if target.type == 'snowflake' else 'timestamptz' -%}
{%- set at = dbt.dateadd("hour", "h.i", "cast('" ~ first.astimezone(modules.pytz.utc).strftime('%Y-%m-%dT%H:%M:%SZ') ~ "' as " ~ tz_type ~ ")") -%}
-- Synthetic hourly site visits (Part 11, D11.9): one row per brand and hour for the
-- 28 days up to ml_today(), the project's today (3,360 rows). visit_at is an instant
-- ({{ tz_type }}; on Snowflake with the project zone's offset, which Snowflake truncates
-- days and hours by), so a fall-back night has its two 01:00 hours. Values are
-- deterministic, like fct_marketing's: busiest in the afternoon, quiet at night, a
-- scale per brand. dbt's cross-database macros make the same file build on DuckDB
-- and Snowflake.
with hours as (
    select generated_number - 1 as i
    from ({{ dbt.generate_series(hours) }}) as series
)

select
    row_number() over (order by h.i, b.brand_id) as visit_id,
    {% if target.type == 'snowflake' %}convert_timezone('{{ zone.zone }}', {{ at }}){% else %}{{ at }}{% endif %} as visit_at,
    b.brand_name,
    -- 12 to 61 a brand-hour, times the hour of the day (0.3 at 03:00 to 1.3 at 15:00)
    cast(round((12 + mod(h.i * 7 + b.brand_id * 13, 50))
               * (0.8 + 0.5 * sin(2 * pi() * (mod(h.i, 24) - 9) / 24.0))
               * (0.6 + b.brand_id * 0.28)) as integer) as visits
from hours h
cross join {{ ref('dim_brands') }} b
