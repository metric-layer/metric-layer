{%- set names = ["Maya", "Liam", "Sofia", "Noah", "Priya", "Lucas", "Emma", "Mateo", "Chloe", "Ethan", "Aisha", "Oliver", "Nina",
                 "Daniel", "Grace", "Hugo", "Leila", "Owen", "Zoe", "Marcus", "Ivy", "Theo", "Hana", "Jack", "Ruby", "Omar", "Ella",
                 "Felix", "Nora", "Caleb", "Lena"] -%}
-- Made-up customers: one for every sale in sample_traffic, with a name, a country and a plan.
-- Plans renew every four weeks, so a customer leaves on a day a payment was due. Customers from
-- Referral and Email stay longest, those from Social leave soonest: predictions/customer_ltv finds that.
with joined as (
    select
        days.date_day as started_on,
        days.channel_id,
        row_number() over (order by days.date_day, days.channel_id, series.generated_number) as customer_id
    from {{ ref('sample_traffic') }} as days
    inner join ({{ dbt.generate_series(100) }}) as series
        on series.generated_number <= days.sales
),

mixed as (
    select
        *,
        mod(customer_id * 48271, 2147483647) as mix_1,
        mod(mod(customer_id * 48271, 2147483647) * 69621, 2147483647) as mix_2,
        mod(mod(customer_id * 69621, 2147483647) * 48271, 2147483647) as mix_3
    from joined
),

planned as (
    select
        mixed.*,
        plans.plan,
        plans.price,
        -- how many times they pay before they leave: from the plan's churn, and how well customers of
        -- their channel stay; whoever has stayed a while is a little less likely to go
        cast(1 + floor(0.72 * channels.stays * power(ln((mod(mix_2, 9973) + 1) / 9974.0) / ln(1 - plans.churn), 1.12)) as integer) as payments
    from mixed
    inner join {{ ref('sample_plans') }} as plans
        on mod(mixed.mix_1, 100) >= plans.from_percent
        and mod(mixed.mix_1, 100) < plans.to_percent
    inner join {{ ref('sample_channels') }} as channels
        on channels.channel_id = mixed.channel_id
),

dated as (
    select
        *,
        cast({{ dbt.dateadd("day", "payments * 28", "started_on") }} as date) as leaves_on
    from planned
)

select
    customer_id,
    case mod(mix_3, {{ names | length }}){% for name in names %} when {{ loop.index0 }} then '{{ name }}'{% endfor %} end
        || ' ' || substr('ABCDEFGHJKLMNPRSTVWY', cast(mod(floor(mix_3 / 31), 20) as integer) + 1, 1) || '.' as customer_name,
    case
        when mod(floor(mix_2 / 7), 100) < 54 then 'United States'
        when mod(floor(mix_2 / 7), 100) < 70 then 'United Kingdom'
        when mod(floor(mix_2 / 7), 100) < 82 then 'Canada'
        when mod(floor(mix_2 / 7), 100) < 92 then 'Australia'
        else 'Germany'
    end as country,
    plan,
    price,
    channel_id,
    started_on,
    case when leaves_on <= {{ ml_today() }} then leaves_on end as cancelled_on
from dated
