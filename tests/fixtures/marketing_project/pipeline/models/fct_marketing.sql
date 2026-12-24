-- Synthetic daily marketing fact: one row per (day, brand, channel) for the
-- 800 days up to ml_today(), the project's today: a little over two years, so
-- that every range has a whole period before it to compare with. Values are deterministic
-- (arithmetic on the ids and the date) so the demo looks the same on every clone
-- and every warehouse, with a gentle weekly seasonality and a per-brand scale so
-- the charts have shape. No external data required. dbt's cross-database macros
-- (generate_series, dateadd, datediff) make the same file build on DuckDB and
-- Snowflake.
with dates as (
    select cast({{ dbt.dateadd("day", "1 - generated_number", ml_today()) }} as date) as date
    from ({{ dbt.generate_series(800) }}) as series
),

grid as (
    select
        d.date,
        b.brand_name,
        c.channel_name,
        c.group_name,
        -- a deterministic number from 0 to 1,000,002 for each day, brand and channel
        mod(b.brand_id * 7919 + c.channel_id * 104729
            + {{ dbt.datediff("cast('2020-01-01' as date)", "d.date", "day") }} * 31337, 1000003) as h,
        -- 1.0 +/- weekly wave, higher on weekdays; counted from one fixed day, so each
        -- weekday keeps its height from one year to the next
        (1.0 + 0.35 * sin(2 * pi() * {{ dbt.datediff("cast('2020-01-01' as date)", "d.date", "day") }} / 7.0)) as wave,
        -- brands have different baseline scale
        (0.6 + (b.brand_id * 0.28)) as brand_scale
    from dates d
    cross join {{ ref('dim_brands') }} b
    cross join {{ ref('dim_channels') }} c
)

select
    row_number() over (order by date, brand_name, channel_name) as fact_id,
    date,
    brand_name,
    channel_name,
    group_name,
    -- gross adds: base 40-239 scaled by brand + weekly wave
    cast(greatest(1, round((40 + mod(h, 200)) * wave * brand_scale)) as integer) as gross_adds,
    -- billings: gross adds * average order value ($28-$67)
    cast(round((40 + mod(h, 200)) * wave * brand_scale * (28 + mod(floor(h / 200), 40))) as integer) as gross_billings,
    -- ad spend: gross adds * CPA ($12-$41) -> implied cpa lands in that range
    cast(round((40 + mod(h, 200)) * wave * brand_scale * (12 + mod(floor(h / 97), 30))) as integer) as ad_spend
from grid
