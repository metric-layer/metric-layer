-- Marketing and traffic: one row per day and channel. Only channels that show ads or posts
-- have impressions and clicks, and only paid ones have a cost.
select
    sample_day_id as traffic_id,
    date_day,
    channel_id,
    impressions,
    clicks,
    visits,
    marketing_cost
from {{ ref('sample_days') }}
