-- Each day's revenue converted into every currency at that day's ECB reference rate:
-- one row per day, channel and currency. US dollars convert at 1 on every day, even one
-- before the first rate, so with US dollars picked (the default) this always equals
-- revenue; another currency has a row only for days with a rate.
with daily as (
    select
        paid_on as date,
        channel_id,
        sum(amount) as revenue
    from {{ ref('fct_transactions') }}
    group by paid_on, channel_id
)

select
    {{ dbt.concat(["cast(daily.date as " ~ dbt.type_string() ~ ")", "'-'", "cast(daily.channel_id as " ~ dbt.type_string() ~ ")", "'-'", "currencies.code"]) }} as revenue_by_currency_id,
    daily.date,
    daily.channel_id,
    currencies.code as currency,
    daily.revenue * coalesce(rates.usd_rate, 1) as revenue_converted
from daily
cross join {{ ref('dim_currencies') }} as currencies
left join {{ ref('fct_exchange_rates') }} as rates
    on rates.date = daily.date
    and rates.currency = currencies.code
where rates.usd_rate is not null
    or currencies.code = 'USD'
