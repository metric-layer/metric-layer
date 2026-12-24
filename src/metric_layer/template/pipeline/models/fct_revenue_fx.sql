-- Each day's revenue converted into every currency at that day's ECB reference rate:
-- one row per day, brand, channel and currency. US dollars convert at 1 on every day,
-- even one before the first rate, so with US dollars picked (the default) this always
-- equals revenue; another currency has a row only for days with a rate.
with daily as (
    select
        order_date as date,
        brand_name,
        channel_name,
        sum(amount) as revenue
    from {{ ref('fct_orders') }}
    group by order_date, brand_name, channel_name
)

select
    {{ dbt.concat(["cast(daily.date as " ~ dbt.type_string() ~ ")", "'-'", "daily.brand_name", "'-'", "daily.channel_name", "'-'", "currencies.code"]) }} as revenue_fx_id,
    daily.date,
    daily.brand_name,
    daily.channel_name,
    currencies.code as currency,
    daily.revenue * coalesce(rates.usd_rate, 1) as revenue_converted
from daily
cross join {{ ref('dim_currencies') }} as currencies
left join {{ ref('fct_exchange_rates') }} as rates
    on rates.date = daily.date
    and rates.currency = currencies.code
where rates.usd_rate is not null
    or currencies.code = 'USD'
