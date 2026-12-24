{#- The first instant of the sample, on the project's clock: ml build passes the zone as
    ml_timezone (plain dbt: UTC). Hours are added to this one instant. -#}
{%- set zone = modules.pytz.timezone(var("ml_timezone", "UTC")) -%}
{%- set first = zone.localize(modules.datetime.datetime(2020, 1, 1)) -%}
{%- set tz_type = 'timestamp_tz' if target.type == 'snowflake' else 'timestamptz' -%}
{%- set day_number = dbt.datediff("cast('2020-01-01' as date)", "paid_on", "day") -%}
{%- set at = dbt.dateadd("hour", "(" ~ day_number ~ ") * 24 + hour_of_day", "cast('" ~ first.astimezone(modules.pytz.utc).strftime('%Y-%m-%dT%H:%M:%SZ') ~ "' as " ~ tz_type ~ ")") -%}
-- Every payment, one row each: the sale (New), a renewal every four weeks after it (Renewal), and
-- now and then a pack of extra credits (Add-on). Four weeks later is the same weekday, so revenue
-- has the same week as sales. Replace this with your own payments and every metric, forecast and
-- dashboard keeps working.
with due as (
    select
        customers.customer_id,
        customers.channel_id,
        customers.price,
        customers.cancelled_on,
        series.generated_number - 1 as renewal_number,
        cast({{ dbt.dateadd("day", "(series.generated_number - 1) * 28", "customers.started_on") }} as date) as paid_on
    from {{ ref('dim_customers') }} as customers
    cross join ({{ dbt.generate_series(300) }}) as series
    where (series.generated_number - 1) * 28 <= {{ dbt.datediff("customers.started_on", ml_today(), "day") }}
),

subscriptions as (
    select
        customer_id,
        channel_id,
        cancelled_on,
        paid_on,
        case when renewal_number = 0 then 'New' else 'Renewal' end as transaction_type,
        cast(price as decimal(10, 2)) as amount,
        mod((customer_id * 1000003 + renewal_number * 15485863), 2147483647) as seed
    from due
    where paid_on <= {{ ml_today() }}
        and (cancelled_on is null or paid_on < cancelled_on)
),

add_ons as (
    -- after one payment in ten, one to three weeks later
    select
        customer_id,
        channel_id,
        cancelled_on,
        cast({{ dbt.dateadd("day", "cast(7 * (1 + mod(floor(seed / 11), 3)) as integer)", "paid_on") }} as date) as paid_on,
        'Add-on' as transaction_type,
        cast(case mod(floor(seed / 7), 4) when 0 then 5 when 1 then 10 when 2 then 10 else 25 end as decimal(10, 2)) as amount,
        seed + 1 as seed
    from subscriptions
    where mod(seed, 10) = 0
),

payments as (
    select customer_id, channel_id, paid_on, transaction_type, amount, seed from subscriptions
    union all
    select customer_id, channel_id, paid_on, transaction_type, amount, seed from add_ons
    where paid_on <= {{ ml_today() }}
        and (cancelled_on is null or paid_on < cancelled_on)
),

mixed as (
    select
        *,
        mod(seed * 48271, 2147483647) as mix_1,
        mod(mod(seed * 48271, 2147483647) * 69621, 2147483647) as mix_2
    from payments
),

timed as (
    select
        *,
        -- payments come between 07:00 and 22:00, most of them in the afternoon
        cast(7 + floor((mod(mix_1, 1000) + mod(mix_2, 1000)) / 133.4) as integer) as hour_of_day,
        mod(floor(mix_2 / 97) + mix_1, 1000) < 22 as is_refunded
    from mixed
)

select
    row_number() over (order by paid_on, hour_of_day, seed, customer_id, transaction_type) as transaction_id,
    {% if target.type == 'snowflake' %}convert_timezone('{{ zone.zone }}', {{ at }}){% else %}{{ at }}{% endif %} as paid_at,
    paid_on,
    customer_id,
    channel_id,
    transaction_type,
    case when is_refunded then 'Refunded' else 'Paid' end as status,
    amount,
    case when is_refunded then amount else 0 end as refunded_amount
from timed
