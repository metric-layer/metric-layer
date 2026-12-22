-- Ad spend converted into every currency at that day's ECB reference rate: one
-- row per marketing row and currency. With US dollars picked (the default) it
-- equals spend, since the rate is 1.
select
    {{ dbt.concat(["cast(marketing.fact_id as " ~ dbt.type_string() ~ ")", "'-'", "rates.currency"]) }} as spend_fx_id,
    marketing.date,
    marketing.brand_name,
    marketing.channel_name,
    rates.currency,
    marketing.ad_spend * rates.usd_rate as spend_converted
from {{ ref('fct_marketing') }} as marketing
inner join {{ ref('fct_exchange_rates') }} as rates
    on rates.date = marketing.date
