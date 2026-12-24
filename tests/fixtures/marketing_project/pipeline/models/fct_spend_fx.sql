-- Ad spend converted into every currency at that day's ECB reference rate: one
-- row per marketing row and currency. US dollars convert at 1 on every day, even
-- one before the first rate, so with US dollars picked (the default) this always
-- equals spend; another currency has a row only for days with a rate.
select
    {{ dbt.concat(["cast(marketing.fact_id as " ~ dbt.type_string() ~ ")", "'-'", "currencies.code"]) }} as spend_fx_id,
    marketing.date,
    marketing.brand_name,
    marketing.channel_name,
    currencies.code as currency,
    marketing.ad_spend * coalesce(rates.usd_rate, 1) as spend_converted
from {{ ref('fct_marketing') }} as marketing
cross join {{ ref('dim_currencies') }} as currencies
left join {{ ref('fct_exchange_rates') }} as rates
    on rates.date = marketing.date
    and rates.currency = currencies.code
where rates.usd_rate is not null
    or currencies.code = 'USD'
