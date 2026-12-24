{#- The first instant of the sample, on the project's clock: ml build passes the zone as
    ml_timezone (plain dbt: UTC). Hours are added to this one instant. -#}
{%- set days = 800 -%}
{%- set zone = modules.pytz.timezone(var("ml_timezone", "UTC")) -%}
{%- set today = modules.datetime.date.fromisoformat((var("ml_today", modules.datetime.date.today().isoformat()) | string)[:10]) -%}
{%- set first_day = today - modules.datetime.timedelta(days=days - 1) -%}
{%- set first = zone.localize(modules.datetime.datetime(first_day.year, first_day.month, first_day.day)) -%}
{%- set tz_type = 'timestamp_tz' if target.type == 'snowflake' else 'timestamptz' -%}
{%- set at = dbt.dateadd("hour", "day_number * 24 + hour_of_day", "cast('" ~ first.astimezone(modules.pytz.utc).strftime('%Y-%m-%dT%H:%M:%SZ') ~ "' as " ~ tz_type ~ ")") -%}
-- A made-up online store: one row per order, for the {{ days }} days up to today.
-- Four brands, four channels. Replace this file with your own orders and every
-- metric, forecast and dashboard keeps working.
--
-- Nothing here is random: each number is arithmetic on the day, the brand, the
-- channel and the order, so the store looks the same on every computer and every
-- warehouse. Orders grow over time, dip midweek and rise before the holidays, and
-- in the last five weeks Sockadoodle's refunds climb, so there is something to find.
with days as (
    select
        generated_number - 1 as day_number,
        cast({{ dbt.dateadd("day", "generated_number - 1", "cast('" ~ first_day.isoformat() ~ "' as date)") }} as date) as order_date
    from ({{ dbt.generate_series(days) }}) as series
),

calendar as (
    select
        day_number,
        order_date,
        {{ days }} - 1 - day_number as days_ago,
        cast({{ dbt.datediff("cast('2024-01-01' as date)", "order_date", "day") }} as bigint) as day_index, -- a Monday
        dayofyear(order_date) as year_day
    from days
),

daily as (
    -- how many orders each brand gets from each channel on each day
    select
        calendar.*,
        brands.brand_id,
        brands.brand_name,
        brands.typical_order,
        channels.channel_id,
        channels.channel_name,
        cast(round(
            brands.daily_orders * channels.share_of_orders
            * (0.7 + calendar.day_index / 900.0)                              -- steady growth
            * case mod(calendar.day_index, 7)                                  -- Monday is 0
                when 0 then 1.08 when 1 then 1.00 when 2 then 0.95 when 3 then 0.94
                when 4 then 0.97 when 5 then 1.03 else 1.12 end
            * (1 + 0.2 * exp(0 - power((calendar.year_day - 342) / 18.0, 2)))  -- the holidays, busiest around 8 Dec
            * (0.88 + mod(calendar.day_index * 7919 + brands.brand_id * 104729 + channels.channel_id * 1299709, 1009) / 4204.0)
        ) as integer) as orders
    from calendar
    cross join {{ ref('sample_brands') }} as brands
    cross join {{ ref('sample_channels') }} as channels
),

numbered as (
    select
        daily.*,
        series.generated_number as order_in_day,
        -- a well-mixed number from 1 to 2,147,483,646 for each order
        mod((daily.day_index * 1000003 + daily.brand_id * 15485863 + daily.channel_id * 32452843
            + series.generated_number * 49979687), 2147483647) as seed
    from daily
    inner join ({{ dbt.generate_series(400) }}) as series
        on series.generated_number <= daily.orders
),

mixed as (
    select
        *,
        mod(seed * 48271, 2147483647) as mix_1,
        mod(mod(seed * 48271, 2147483647) * 69621, 2147483647) as mix_2,
        mod(mod(seed * 69621, 2147483647) * 48271, 2147483647) as mix_3
    from numbered
),

orders as (
    select
        *,
        -- orders come between 07:00 and 22:00, most of them in the afternoon
        cast(7 + floor((mod(mix_1, 1000) + mod(mix_2, 1000)) / 133.4) as integer) as hour_of_day,
        -- from 0.4 to 1.6 times the brand's typical order, in dollars and cents
        cast(typical_order * (0.4 + mod(mix_2, 10007) / 8339.0) as decimal(10, 2)) as amount,
        -- one order in 25 is refunded; one in 8 for Sockadoodle by the end of its bad patch
        mod(floor(mix_3 / 97) + mix_1, 10000) < case
            when brand_name = 'Sockadoodle' and days_ago < 35 then 400 + (35 - days_ago) * 30
            else 340 + brand_id * 25 end as is_refunded
    from mixed
)

select
    row_number() over (order by day_number, hour_of_day, seed, brand_id, channel_id) as order_id,
    {% if target.type == 'snowflake' %}convert_timezone('{{ zone.zone }}', {{ at }}){% else %}{{ at }}{% endif %} as ordered_at,
    order_date,
    brand_name,
    channel_name,
    amount,
    case when is_refunded then amount else 0 end as refunded_amount
from orders
