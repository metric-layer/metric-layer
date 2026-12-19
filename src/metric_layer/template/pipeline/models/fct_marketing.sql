-- Synthetic daily marketing fact: one row per (day, brand, channel) for the
-- 120 days up to ml_today(), the project's today. Values are deterministic
-- (hash-based) so the demo looks the same on every clone, with a gentle weekly
-- seasonality + per-brand scale so the charts have shape. No external data required.
with dates as (
    select cast(gs as date) as date
    from generate_series(
        {{ ml_today() }} - interval 119 day,
        {{ ml_today() }},
        interval 1 day
    ) as t(gs)
),

grid as (
    select
        d.date,
        b.brand_name,
        c.channel_name,
        c.group_name,
        hash(b.brand_name || '|' || c.channel_name || '|' || d.date::varchar) as h,
        -- 1.0 +/- weekly wave, higher on weekdays
        (1.0 + 0.35 * sin(2 * pi() * dayofyear(d.date) / 7.0)) as wave,
        -- brands have different baseline scale
        (0.6 + (b.brand_id * 0.28)) as brand_scale
    from dates d
    cross join {{ ref('dim_brands') }} b
    cross join {{ ref('dim_channels') }} c
)

select
    row_number() over () as fact_id,
    date,
    brand_name,
    channel_name,
    group_name,
    -- gross adds: base 40-240 scaled by brand + weekly wave
    greatest(1, round((40 + (h % 200)) * wave * brand_scale))::integer as gross_adds,
    -- billings: gross adds * average order value ($28-$68)
    round((40 + (h % 200)) * wave * brand_scale * (28 + ((h / 200) % 40)))::integer as gross_billings,
    -- ad spend: gross adds * CPA ($12-$42) -> implied cpa lands in that range
    round((40 + (h % 200)) * wave * brand_scale * (12 + ((h / 97) % 30)))::integer as ad_spend
from grid
