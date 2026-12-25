{#- Every day from the launch to today: 1 January 2023, or two years ago when today is set early. -#}
{%- set today = modules.datetime.date.fromisoformat((var("ml_today", modules.datetime.date.today().isoformat()) | string)[:10]) -%}
{%- set launch = [modules.datetime.date(2023, 1, 1), today - modules.datetime.timedelta(days=730)] | min -%}
{%- set days = (today - launch).days + 1 -%}
{#- The Tuesday seven weeks ago, or up to six days before it. -#}
{%- set written_up = 49 + (today.weekday() - 1) % 7 -%}
-- Made-up traffic: how many people saw My Business, visited it and bought a subscription, for
-- each day and channel since it launched. The models in marts/ read this folder the way they would
-- read your own tables: point them at yours, delete the folder, and every metric keeps working.
--
-- Nothing here is random: each number is arithmetic on the day and the channel, so the
-- business looks the same on every computer and every warehouse. What there is to find:
--   - A week has a shape. Monday is the biggest day, Tuesday to Thursday are about the same,
--     Friday dips a little and the weekend a lot. Spending follows it, and so do sales.
--   - Social is struggling: for eight weeks its ads have cost more and sold less.
--   - Video is taking off: it started five months ago, and each sale costs less every week.
--   - Seven weeks ago a newsletter wrote about My Business: three big days, with no ads.
with days as (
    select
        generated_number - 1 as day_index,
        {{ days }} - generated_number as days_ago,
        mod(generated_number - 1 + {{ launch.weekday() }}, 7) as weekday,   -- 0 is Monday
        cast({{ dbt.dateadd("day", "generated_number - 1", "cast('" ~ launch.isoformat() ~ "' as date)") }} as date) as date_day
    from ({{ dbt.generate_series(days) }}) as series
),

told as (
    -- what happens to each channel, as numbers from 0 to 1
    select
        days.*,
        channels.*,
        case when channels.channel_name = 'Social' and channels.medium = 'Paid' and days.days_ago < 56
            then (56 - days.days_ago) / 56.0 else 0 end as trouble,
        case when channels.channel_name <> 'Video' then 1.0
            when days.days_ago >= 150 then 0.0
            else (150 - days.days_ago) / 150.0 end as takeoff
    from days
    cross join {{ ref('sample_channels') }} as channels
),

shaped as (
    select
        *,
        (0.08 + day_index / 1500.0)                                                                  -- steady growth
        * case weekday when 0 then 1.30 when 1 then 1.10 when 2 then 1.09 when 3 then 1.10
            when 4 then 0.97 when 5 then 0.60 else 0.56 end                                           -- the shape of a week
        * (0.94 + mod(day_index * 7919 + channel_id * 1299709, 1009) / 8400.0)                       -- good days and bad days
        * takeoff
        * case when channel_name not in ('Direct', 'Referral') then 1.0
            when days_ago = {{ written_up }} then 3.4 when days_ago = {{ written_up - 1 }} then 2.5
            when days_ago = {{ written_up - 2 }} then 1.7 else 1.0 end as size,                      -- the newsletter
        mod(day_index * 104729 + channel_id * 15485863, 1013) / 1013.0 as luck
    from told
),

seen as (
    select
        *,
        cast(round(impressions * size) as integer) as day_impressions,
        cast(round(impressions * size * click_rate * (0.96 + luck * 0.08)) as integer) as day_clicks
    from shaped
),

visited as (
    select
        *,
        cast(coalesce(round(day_clicks * 0.94), round(visits * size)) as integer) as day_visits
    from seen
),

sold as (
    select
        *,
        cast(floor(day_visits * conversion * (1 - 0.58 * trouble) * (0.35 + 0.65 * takeoff) + 0.3 + luck * 0.4) as integer) as day_sales
    from visited
)

select
    day_index * 10 + channel_id as traffic_id,
    date_day,
    channel_id,
    day_impressions as impressions,
    day_clicks as clicks,
    day_visits as visits,
    day_sales as sales,
    cast(coalesce(round(day_clicks * cost_per_click * (1 + 0.8 * trouble), 2), day_sales * cost_per_sale) as decimal(12, 2)) as marketing_cost
from sold
where takeoff > 0
