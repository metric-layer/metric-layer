-- Orders (PD2's fixture, tests/test_filters.py): 400 orders over the 60 days up to
-- ml_today(), each with a brand, a channel, an amount in whole currency units (a
-- number dimension; every 50th order has none) and whether it was paid (a
-- boolean). Deterministic, like the template's facts.
with ids as (
    select generated_number as order_id
    from ({{ dbt.generate_series(400) }}) as series
)

select
    i.order_id,
    cast({{ dbt.dateadd("day", "0 - mod(i.order_id * 7, 60)", ml_today()) }} as date) as order_date,
    b.brand_name,
    c.channel_name,
    case when mod(i.order_id, 50) = 0 then null else mod(i.order_id * 37, 300) end as amount,
    mod(i.order_id, 3) <> 0 as is_paid
from ids i
join {{ ref('dim_brands') }} b on b.brand_id = 1 + mod(i.order_id, 5)
join {{ ref('dim_channels') }} c on c.channel_id = 1 + mod(i.order_id * 3, 8)
