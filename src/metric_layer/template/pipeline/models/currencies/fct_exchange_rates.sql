-- One row per calendar day and currency: the latest ECB reference rate on or
-- before that day, in units of the currency per US dollar. The ECB publishes on
-- business days only, so weekends and holidays carry the previous rate forward,
-- with no limit: after the last rate (the offline sample's end, or an API
-- outage) the rates stay flat. Only the currencies in seeds/currencies.csv.
--
-- Portable SQL: dbt's own cross-database macros (dateadd, datediff,
-- generate_series) and ml_today(), the project's today.
with rates as (
    select
        cast(raw_rates.date as date) as rate_date,
        raw_rates.quote as currency,
        raw_rates.rate as rate
    from {{ source('exchange_rates', 'rates') }} as raw_rates
    inner join {{ ref('dim_currencies') }} as currencies
        on currencies.code = raw_rates.quote
),

periods as (
    -- each rate holds from its day until the currency's next rate
    select
        rate_date,
        currency,
        rate,
        lead(rate_date) over (partition by currency order by rate_date) as next_rate_date
    from rates
),

bounds as (
    select min(rate_date) as first_day
    from rates
),

days as (
    select
        cast({{ dbt.dateadd('day', 'series.generated_number - 1', 'bounds.first_day') }} as date) as date_day
    from ({{ dbt.generate_series(20000) }}) as series
    cross join bounds
    where series.generated_number - 1 <= {{ dbt.datediff('bounds.first_day', ml_today(), 'day') }}
)

select
    {{ dbt.concat(["cast(days.date_day as " ~ dbt.type_string() ~ ")", "'-'", "periods.currency"]) }} as exchange_rate_id,
    days.date_day as date,
    periods.currency,
    periods.rate as usd_rate,
    periods.rate_date
from days
inner join periods
    on periods.rate_date <= days.date_day
    and (periods.next_rate_date is null or days.date_day < periods.next_rate_date)
