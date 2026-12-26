-- Customers, one row each: the plan they pay for, the channel that brought them, and the day
-- they left, if they did.
select
    customer_id,
    customer_name,
    country,
    plan,
    price,
    channel_id,
    started_on,
    cancelled_on
from {{ ref('sample_customers') }}
